// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.HikariPoolMXBean;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import javax.sql.DataSource;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Proxy;
import java.net.SocketTimeoutException;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.IntFunction;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * nexus-lyfv5: a pooled connection whose backend is gone fails at the tenant stamp, the first traffic on
 * it (HikariCP does not validate a connection returned within its alive-bypass window). {@link TenantScope}
 * borrows again and stamps again; nothing from the work onwards is ever run twice.
 *
 * <p>Pure unit test: scripted connections, no Postgres. A scripted connection that reports a lost-connection
 * SQLSTATE then behaves as HikariCP's proxy does after it evicts: {@code isClosed} is true and every other
 * transaction call throws.
 */
class TenantScopeStaleConnectionTest {

    /** Permits for the test constructor; the pool size it derives is half of this. */
    private static final int PERMITS = 6;
    private static final int POOL_SIZE = PERMITS / 2;

    /** One scripted physical connection. Statement execution 1 is the stamp; later ones belong to the work. */
    private static final class Scripted {
        final List<String> calls = new ArrayList<>();
        SQLException atStamp;
        SQLException atWork;
        SQLException atCommit;
        SQLException atBegin;
        private int executions;
        private boolean evicted;

        static Scripted healthy() {
            return new Scripted();
        }

        static Scripted failingStamp(SQLException e) {
            var s = new Scripted();
            s.atStamp = e;
            return s;
        }

        private void fail(SQLException e) throws SQLException {
            String state = e.getSQLState();
            evicted = state != null && (state.startsWith("08") || state.startsWith("57P"));
            throw e;
        }

        private Object execute(Class<?> returnType) throws SQLException {
            executions++;
            SQLException failure = executions == 1 ? atStamp : atWork;
            if (failure != null) {
                fail(failure);
            }
            return defaultValue(returnType);
        }

        Connection connection() {
            InvocationHandler statement = (proxy, method, args) -> switch (method.getName()) {
                case "execute", "executeQuery", "executeUpdate" -> execute(method.getReturnType());
                default -> defaultValue(method.getReturnType());
            };
            Object stmt = Proxy.newProxyInstance(TenantScopeStaleConnectionTest.class.getClassLoader(),
                new Class<?>[] {PreparedStatement.class}, statement);
            InvocationHandler conn = (proxy, method, args) -> {
                switch (method.getName()) {
                    case "prepareStatement":
                        return stmt;
                    case "isClosed":
                        return evicted;
                    case "close":
                        calls.add("close");
                        return null;
                    case "setAutoCommit":
                        calls.add("setAutoCommit(" + args[0] + ")");
                        refuseIfEvicted();
                        if (Boolean.FALSE.equals(args[0]) && atBegin != null) {
                            fail(atBegin);
                        }
                        return null;
                    case "commit":
                        calls.add("commit");
                        refuseIfEvicted();
                        if (atCommit != null) {
                            fail(atCommit);
                        }
                        return null;
                    case "rollback":
                        calls.add("rollback");
                        refuseIfEvicted();
                        return null;
                    default:
                        return defaultValue(method.getReturnType());
                }
            };
            return (Connection) Proxy.newProxyInstance(TenantScopeStaleConnectionTest.class.getClassLoader(),
                new Class<?>[] {Connection.class}, conn);
        }

        private void refuseIfEvicted() throws SQLException {
            if (evicted) {
                throw new SQLException("Connection is closed");
            }
        }
    }

    /** A DataSource that hands out the scripted connections in borrow order. */
    private static final class Script {
        final List<Scripted> borrowed = new ArrayList<>();
        private final IntFunction<Scripted> byBorrow;

        Script(IntFunction<Scripted> byBorrow) {
            this.byBorrow = byBorrow;
        }

        /** The first {@code bad.length} borrows return {@code bad}, every later one a healthy connection. */
        static Script of(Scripted... bad) {
            return new Script(n -> n < bad.length ? bad[n] : Scripted.healthy());
        }

        Connection next() {
            Scripted s = byBorrow.apply(borrowed.size());
            borrowed.add(s);
            return s.connection();
        }

        DataSource dataSource() {
            InvocationHandler h = (proxy, method, args) -> switch (method.getName()) {
                case "getConnection" -> next();
                default -> defaultValue(method.getReturnType());
            };
            return (DataSource) Proxy.newProxyInstance(TenantScopeStaleConnectionTest.class.getClassLoader(),
                new Class<?>[] {DataSource.class}, h);
        }

        TenantScope scope() {
            return new TenantScope(dataSource(), PERMITS, 1_000);
        }
    }

    private static Object defaultValue(Class<?> type) {
        if (!type.isPrimitive() || type == void.class) return null;
        if (type == boolean.class) return false;
        if (type == float.class) return 0f;
        if (type == double.class) return 0d;
        if (type == long.class) return 0L;
        return 0;
    }

    private static SQLException sqlState(String state) {
        return new SQLException("scripted failure " + state, state);
    }

    private static List<String> statesIn(Throwable failure) {
        List<String> states = new ArrayList<>();
        for (Throwable t = failure; t != null; t = t.getCause()) {
            if (t instanceof SQLException s && s.getSQLState() != null) {
                states.add(s.getSQLState());
            }
        }
        return states;
    }

    @ParameterizedTest
    @ValueSource(strings = {"57P01", "57P02", "57P03", "08006", "08003"})
    void aLostConnectionAtTheStampIsRetriedAndTheWorkRunsOnce(String state) {
        var script = Script.of(Scripted.failingStamp(sqlState(state)));
        var runs = new AtomicInteger();

        String out = script.scope().withTenant("t1", ctx -> {
            runs.incrementAndGet();
            return "ok";
        });

        assertThat(out).isEqualTo("ok");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(2);
        assertThat(script.borrowed.get(1).calls).contains("commit", "close");
    }

    @Test
    void theEvictedConnectionIsClosedWithoutARollbackOrAnAutocommitRestore() {
        var dead = Scripted.failingStamp(sqlState("57P01"));

        Script.of(dead).scope().withTenant("t1", ctx -> "ok");

        assertThat(dead.calls).containsExactly("setAutoCommit(false)", "close");
    }

    @Test
    void aLostConnectionAtBeginIsRetried() {
        var dead = Scripted.healthy();
        dead.atBegin = sqlState("08006");
        var script = Script.of(dead);

        String out = script.scope().withTenant("t1", ctx -> "ok");

        assertThat(out).isEqualTo("ok");
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void theCallersSettingsAreAppliedAgainOnTheNewConnection() {
        var script = Script.of(Scripted.failingStamp(sqlState("57P01")));
        List<PgSession.GucBatch> batches = new ArrayList<>();

        script.scope().withTenant("t1", batches::add, ctx -> "ok");

        assertThat(batches).hasSize(2);
        assertThat(batches.get(1)).as("a fresh batch on the new connection").isNotSameAs(batches.get(0));
    }

    @Test
    void aFailureThatIsNotALostConnectionIsNotRetried() {
        var refused = Scripted.failingStamp(sqlState("42501"));
        var script = Script.of(refused);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> script.scope().withTenant("t1", ctx -> runs.incrementAndGet()));

        assertThat(statesIn(failure)).contains("42501");
        assertThat(runs).hasValue(0);
        assertThat(script.borrowed).hasSize(1);
        assertThat(refused.calls).contains("rollback", "setAutoCommit(true)", "close");
    }

    @Test
    void aStampThatTimedOutOnTheSocketIsNotRetried() {
        // The stamp's network bound (nexus-u9zkn) reports 08006 too; a second attempt would wait it out again.
        var silent = new SQLException("An I/O error occurred while sending to the backend.", "08006",
            new SocketTimeoutException("Read timed out"));
        var script = Script.of(Scripted.failingStamp(silent));

        Throwable failure = catchThrowable(() -> script.scope().withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("08006");
        assertThat(script.borrowed).hasSize(1);
    }

    @Test
    void aLostConnectionInsideTheWorkIsNotRetried() {
        var dies = Scripted.healthy();
        dies.atWork = sqlState("57P01");
        var script = Script.of(dies);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> script.scope().withTenant("t1", ctx -> {
            runs.incrementAndGet();
            return ctx.selectOne().fetch();
        }));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(1);
        assertThat(dies.calls).containsExactly("setAutoCommit(false)", "close");
    }

    @Test
    void aLostConnectionAtCommitIsNotRetried() {
        var dies = Scripted.healthy();
        dies.atCommit = sqlState("08006");
        var script = Script.of(dies);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> script.scope().withTenant("t1", ctx -> runs.incrementAndGet()));

        assertThat(statesIn(failure)).contains("08006");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(1);
        assertThat(dies.calls).containsExactly("setAutoCommit(false)", "commit", "close");
    }

    @Test
    void aFailedBorrowIsNotRetried() {
        // getConnection has already waited the whole connection timeout when it throws.
        var borrows = new AtomicInteger();
        InvocationHandler h = (proxy, method, args) -> {
            if (method.getName().equals("getConnection")) {
                borrows.incrementAndGet();
                throw new SQLTransientConnectionException("Connection is not available", "08001");
            }
            return defaultValue(method.getReturnType());
        };
        var ds = (DataSource) Proxy.newProxyInstance(TenantScopeStaleConnectionTest.class.getClassLoader(),
            new Class<?>[] {DataSource.class}, h);

        Throwable failure = catchThrowable(() -> new TenantScope(ds, PERMITS, 1_000).withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("08001");
        assertThat(borrows).hasValue(1);
    }

    @Test
    void retriesStopAtOneMoreThanThePoolSize() {
        var script = new Script(n -> Scripted.failingStamp(sqlState("57P01")));
        var scope = script.scope();

        Throwable failure = catchThrowable(() -> scope.withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(script.borrowed).hasSize(POOL_SIZE + 1);
    }

    /** A HikariDataSource with no pool behind it: scripted connections, and a count of soft evictions. */
    private static final class ScriptedHikari extends HikariDataSource {
        private final Script script;
        final AtomicInteger softEvictions = new AtomicInteger();

        ScriptedHikari(Script script) {
            this.script = script;
        }

        @Override
        public Connection getConnection() {
            return script.next();
        }

        @Override
        public HikariPoolMXBean getHikariPoolMXBean() {
            return (HikariPoolMXBean) Proxy.newProxyInstance(TenantScopeStaleConnectionTest.class.getClassLoader(),
                new Class<?>[] {HikariPoolMXBean.class}, (proxy, method, args) -> {
                    if (method.getName().equals("softEvictConnections")) {
                        softEvictions.incrementAndGet();
                    }
                    return defaultValue(method.getReturnType());
                });
        }
    }

    @Test
    void aHikariPoolIsSoftEvictedBeforeTheRetry() {
        var script = Script.of(Scripted.failingStamp(sqlState("57P01")));
        var ds = new ScriptedHikari(script);

        String out = new TenantScope(ds).withTenant("t1", ctx -> "ok");

        assertThat(out).isEqualTo("ok");

        assertThat(ds.softEvictions).hasValue(1);
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void aHikariPoolGetsOneRetryOnly() {
        // Soft eviction has cleared every older connection, so a second failure is not a stale one.
        var script = new Script(n -> Scripted.failingStamp(sqlState("57P01")));
        var ds = new ScriptedHikari(script);

        Throwable failure = catchThrowable(() -> new TenantScope(ds).withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(ds.softEvictions).hasValue(1);
        assertThat(script.borrowed).hasSize(2);
    }
}
