// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.sql.DataSource;
import java.net.SocketTimeoutException;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * nexus-lyfv5: what to do about a pooled connection whose server side is gone (a database restart, a
 * {@code pg_terminate_backend}). HikariCP does not validate a connection returned within its alive-bypass
 * window (500 ms), so the first statement on it is what finds out. The connection is discarded, the rest of
 * the pool soft-evicted, and the operation tried again on a fresh one, but only where nothing of the
 * caller's can have taken effect:
 * <ul>
 *   <li>{@link #borrow}: ready a connection (begin, stamp) before any of the caller's work;</li>
 *   <li>{@link #repeatable}: an operation that is safe to run again in full, whatever others did in between;</li>
 *   <li>{@link #writeOnce}: a write that must not run twice, on a connection that has just answered a probe;</li>
 *   <li>{@link #transaction}: a transaction whose first statement is a setting, retried while the work has
 *       not started.</li>
 * </ul>
 * A connection lost while a write is running leaves no retry unless a second run is harmless: whether the server
 * applied it is unknown.
 *
 * <p>A Hikari pool gets one retry, since soft eviction leaves no older connection to borrow. Any other
 * DataSource gives no such handle, so it is bounded at one more than the pool size.
 */
public final class LostConnectionRetry {

    private static final Logger log = LoggerFactory.getLogger(LostConnectionRetry.class);

    private LostConnectionRetry() {
    }

    /** Readies a borrowed connection, before any of the caller's work; must be safe to run again on another. */
    @FunctionalInterface
    public interface Preparation<T> {
        T prepare(Connection conn) throws SQLException;
    }

    /** A readied connection, which the caller now owns, and what readying it produced. */
    public record Borrowed<T>(Connection connection, T value) {
    }

    /**
     * Whether {@code sqlState} says the connection is gone: class 08, or 57P01, 57P02 and 57P03 (admin
     * shutdown, crash shutdown, cannot connect now).
     */
    public static boolean isLostConnectionState(String sqlState) {
        return sqlState != null && (sqlState.startsWith("08")
            || sqlState.equals("57P01") || sqlState.equals("57P02") || sqlState.equals("57P03"));
    }

    /** Whether a lost-connection SQLSTATE appears anywhere in {@code failure}'s cause chain. */
    public static boolean reportsLostConnection(Throwable failure) {
        int depth = 0;
        for (Throwable t = failure; t != null && depth < 16; t = t.getCause(), depth++) {
            if (t instanceof SQLException sql && isLostConnectionState(sql.getSQLState())) {
                return true;
            }
        }
        return false;
    }

    /**
     * Whether {@code failure} is worth a fresh connection: a lost-connection SQLSTATE anywhere in its cause
     * chain, and neither of the two waits that report one too. A socket read timeout arrives as 08006, and a
     * second attempt against a silent peer would wait out the network bound again (nexus-u9zkn). A borrow
     * that timed out carries the last connect failure's state, and has already waited the connection timeout.
     */
    public static boolean isLostConnection(Throwable failure) {
        int depth = 0;
        for (Throwable t = failure; t != null && depth < 16; t = t.getCause(), depth++) {
            if (t instanceof SocketTimeoutException || t instanceof SQLTransientConnectionException) {
                return false;
            }
        }
        return reportsLostConnection(failure);
    }

    /** {@link #borrow(DataSource, int, String, Preparation, Consumer)} with the default pool size and discard. */
    public static <T> Borrowed<T> borrow(DataSource dataSource, String site, Preparation<T> preparation)
            throws SQLException {
        return borrow(dataSource, TenantScope.DEFAULT_POOL_SIZE, site, preparation, conn -> discard(conn, site));
    }

    /**
     * Borrow a connection and ready it. A failure to borrow is thrown as it is and never retried.
     *
     * @param poolSize    bounds the retries on a DataSource that is not a Hikari pool
     * @param discard     ends a connection that could not be readied, whatever the reason
     */
    public static <T> Borrowed<T> borrow(DataSource dataSource, int poolSize, String site,
                                         Preparation<T> preparation, Consumer<Connection> discard)
            throws SQLException {
        for (int attempt = 1; ; attempt++) {
            Connection conn = dataSource.getConnection();
            boolean handedOver = false;
            try {
                Borrowed<T> ready = new Borrowed<>(conn, preparation.prepare(conn));
                handedOver = true;
                return ready;
            } catch (SQLException | RuntimeException e) {
                if (!retrying(dataSource, poolSize, site, attempt, e)) {
                    throw e;
                }
            } finally {
                if (!handedOver) {
                    discard.accept(conn);
                }
            }
        }
    }

    /**
     * Run a write that must not run twice: borrow a connection, have it answer {@code SELECT 1}, then run
     * {@code write} on it once. A pooled connection that is already dead fails the probe and is replaced; nothing
     * after the probe is retried. One round trip more than the write alone.
     *
     * @throws DataAccessException as jOOQ throws it for a borrow of its own, when no connection can be had
     */
    public static <T> T writeOnce(DataSource dataSource, String site, Function<DSLContext, T> write) {
        Borrowed<DSLContext> probed;
        try {
            probed = borrow(dataSource, TenantScope.DEFAULT_POOL_SIZE, site, conn -> {
                DSLContext ctx = DSL.using(conn, SQLDialect.POSTGRES);
                ctx.selectOne().fetch();
                return ctx;
            }, conn -> release(conn, site));   // autocommit: there is nothing to roll back
        } catch (SQLException e) {
            throw new DataAccessException("could not borrow a connection for " + site, e);
        }
        try {
            return write.apply(probed.value());
        } finally {
            release(probed.connection(), site);
        }
    }

    /**
     * Run {@code operation}, which borrows its own connection, and run it again if that connection turns out
     * to be lost. Only for an operation whose second run is harmless: the server may have applied the first and
     * another caller may have written since. A read qualifies. Setting fixed values is not enough for a write:
     * an upsert run again recreates a row deleted in between, or overwrites what replaced it.
     */
    public static <T> T repeatable(DataSource dataSource, String site, Supplier<T> operation) {
        return retryWhile(dataSource, site, () -> true, operation);
    }

    /**
     * Run {@code setup} then {@code work} in one transaction, and begin again if the connection turns out to be
     * lost before {@code work} started. {@code setup} must be safe to run again, and only a setup that sends a
     * statement can find a dead connection: with none, the work's first statement does, and nothing is retried.
     */
    public static <T> T transaction(DataSource dataSource, String site, Consumer<DSLContext> setup,
                                    Function<DSLContext, T> work) {
        boolean[] workStarted = {false};
        return retryWhile(dataSource, site, () -> !workStarted[0],
            () -> DSL.using(dataSource, SQLDialect.POSTGRES).transactionResult(cfg -> {
                DSLContext tx = DSL.using(cfg);
                setup.accept(tx);
                workStarted[0] = true;
                return work.apply(tx);
            }));
    }

    private static <T> T retryWhile(DataSource dataSource, String site, BooleanSupplier repeatable,
                                    Supplier<T> operation) {
        for (int attempt = 1; ; attempt++) {
            try {
                return operation.get();
            } catch (RuntimeException e) {
                if (!repeatable.getAsBoolean()
                        || !retrying(dataSource, TenantScope.DEFAULT_POOL_SIZE, site, attempt, e)) {
                    throw e;
                }
            }
        }
    }

    /** Whether to make another attempt after {@code failure}; soft-evicts the pool when the answer is yes. */
    private static boolean retrying(DataSource dataSource, int poolSize, String site, int attempt,
                                    Exception failure) {
        var pool = dataSource instanceof com.zaxxer.hikari.HikariDataSource hikari ? hikari.getHikariPoolMXBean() : null;
        int attempts = pool != null ? 2 : poolSize + 1;
        // An interrupted caller is being stopped, and an interrupt can close its socket (which reads as 08006).
        if (attempt >= attempts || Thread.currentThread().isInterrupted() || !isLostConnection(failure)) {
            return false;
        }
        log.warn("event=stale_connection_retry site={} attempt={} error=\"{}\"", site, attempt, failure.getMessage());
        if (pool != null) {
            pool.softEvictConnections();   // the other idle connections most likely went the same way
        }
        return true;
    }

    // ── ending a connection ────────────────────────────────────────────────

    /** Roll back, restore autocommit and return {@code conn}. */
    static void discard(Connection conn, String site) {
        discard(conn, site, null);
    }

    /** As {@link #discard(Connection, String)}, naming the tenant in any warning. */
    static void discard(Connection conn, String site, String tenant) {
        rollback(conn, site, tenant);
        release(conn, site, tenant);
    }

    /** Roll {@code conn} back, unless there is nothing left to roll back on. */
    static void rollback(Connection conn, String site, String tenant) {
        if (conn != null && !isClosed(conn)) {
            try {
                conn.rollback();
            } catch (SQLException e) {
                log.error("event=rollback_failed site={} tenant={}", site, orDash(tenant), e);
            }
        }
    }

    /** Restore the pool default and return {@code conn}. */
    static void release(Connection conn, String site) {
        release(conn, site, null);
    }

    /** As {@link #release(Connection, String)}, naming the tenant in any warning. */
    static void release(Connection conn, String site, String tenant) {
        // Two independent try-catch blocks so conn.close() is ALWAYS attempted
        // even if setAutoCommit throws (e.g. dead PG connection).
        if (!isClosed(conn)) {
            try {
                conn.setAutoCommit(true);  // restore pool default before return
            } catch (SQLException e) {
                log.warn("event=restore_autocommit_failed site={} tenant={}", site, orDash(tenant));
            }
        }
        try {
            conn.close();  // returns connection to HikariCP pool
        } catch (SQLException e) {
            log.warn("event=connection_close_failed site={} tenant={}", site, orDash(tenant));
        }
    }

    private static String orDash(String tenant) {
        return tenant == null ? "-" : tenant;
    }

    /**
     * True for a connection with nothing left to undo: HikariCP's proxy once it has evicted a broken
     * connection (every transaction call on it then throws "Connection is closed").
     */
    static boolean isClosed(Connection conn) {
        try {
            return conn.isClosed();
        } catch (SQLException e) {
            return false;   // unknown: let the caller's own call report what is wrong
        }
    }
}
