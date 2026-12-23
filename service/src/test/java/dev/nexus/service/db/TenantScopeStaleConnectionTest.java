// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import dev.nexus.service.db.ScriptedConnections.ScriptedHikari;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import javax.sql.DataSource;
import java.net.SocketTimeoutException;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static dev.nexus.service.db.ScriptedConnections.statesIn;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * nexus-lyfv5: a pooled connection whose backend is gone fails at the tenant stamp, the first traffic on
 * it (HikariCP does not validate a connection returned within its alive-bypass window). {@link TenantScope}
 * borrows again and stamps again; nothing from the work onwards is ever run twice.
 *
 * <p>Pure unit test over {@link ScriptedConnections}.
 */
class TenantScopeStaleConnectionTest {

    /** Permits for the test constructor; the pool size it derives is half of this. */
    private static final int PERMITS = 6;
    private static final int POOL_SIZE = PERMITS / 2;

    private static TenantScope scope(Script script) {
        return new TenantScope(script.dataSource(), PERMITS, 1_000);
    }

    @ParameterizedTest
    @ValueSource(strings = {"57P01", "57P02", "57P03", "08006", "08003"})
    void aLostConnectionAtTheStampIsRetriedAndTheWorkRunsOnce(String state) {
        var script = Script.of(Scripted.failingFirstStatement(sqlState(state)));
        var runs = new AtomicInteger();

        String out = scope(script).withTenant("t1", ctx -> {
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
        var dead = Scripted.failingFirstStatement(sqlState("57P01"));

        scope(Script.of(dead)).withTenant("t1", ctx -> "ok");

        assertThat(dead.calls).containsExactly("setAutoCommit(false)", "close");
    }

    @Test
    void aLostConnectionAtBeginIsRetried() {
        var dead = Scripted.healthy();
        dead.atBegin = sqlState("08006");
        var script = Script.of(dead);

        String out = scope(script).withTenant("t1", ctx -> "ok");

        assertThat(out).isEqualTo("ok");
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void theCallersSettingsAreAppliedAgainOnTheNewConnection() {
        var script = Script.of(Scripted.failingFirstStatement(sqlState("57P01")));
        List<PgSession.GucBatch> batches = new ArrayList<>();

        scope(script).withTenant("t1", batches::add, ctx -> "ok");

        assertThat(batches).hasSize(2);
        assertThat(batches.get(1)).as("a fresh batch on the new connection").isNotSameAs(batches.get(0));
    }

    @Test
    void aFailureThatIsNotALostConnectionIsNotRetried() {
        var refused = Scripted.failingFirstStatement(sqlState("42501"));
        var script = Script.of(refused);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> scope(script).withTenant("t1", ctx -> runs.incrementAndGet()));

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
        var script = Script.of(Scripted.failingFirstStatement(silent));

        Throwable failure = catchThrowable(() -> scope(script).withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("08006");
        assertThat(script.borrowed).hasSize(1);
    }

    @Test
    void aLostConnectionInsideTheWorkIsNotRetried() {
        var dies = Scripted.healthy();
        dies.atLaterStatement = sqlState("57P01");
        var script = Script.of(dies);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> scope(script).withTenant("t1", ctx -> {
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

        Throwable failure = catchThrowable(() -> scope(script).withTenant("t1", ctx -> runs.incrementAndGet()));

        assertThat(statesIn(failure)).contains("08006");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(1);
        assertThat(dies.calls).containsExactly("setAutoCommit(false)", "commit", "close");
    }

    @Test
    void aFailedBorrowIsNotRetried() {
        // getConnection has already waited the whole connection timeout when it throws.
        var borrows = new AtomicInteger();
        java.lang.reflect.InvocationHandler h = (proxy, method, args) -> {
            if (method.getName().equals("getConnection")) {
                borrows.incrementAndGet();
                throw new SQLTransientConnectionException("Connection is not available", "08001");
            }
            return ScriptedConnections.defaultValue(method.getReturnType());
        };
        var ds = (DataSource) ScriptedConnections.proxy(DataSource.class, h);

        Throwable failure = catchThrowable(() -> new TenantScope(ds, PERMITS, 1_000).withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("08001");
        assertThat(borrows).hasValue(1);
    }

    @Test
    void retriesStopAtOneMoreThanThePoolSize() {
        var script = new Script(n -> Scripted.failingFirstStatement(sqlState("57P01")));
        var scope = scope(script);

        Throwable failure = catchThrowable(() -> scope.withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(script.borrowed).hasSize(POOL_SIZE + 1);
    }

    @Test
    void theCleanupWarningsNameTheTenant() {
        var broken = Scripted.healthy();
        broken.atCleanup = sqlState("42501");
        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(LostConnectionRetry.class);
        var logs = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        logs.start();
        logger.addAppender(logs);
        try {
            catchThrowable(() -> scope(Script.of(broken)).withTenant("tenant-7", ctx -> {
                throw new IllegalStateException("the work failed");
            }));
        } finally {
            logger.detachAppender(logs);
        }

        assertThat(logs.list).extracting(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage)
            .anyMatch(m -> m.startsWith("event=rollback_failed") && m.contains("tenant=tenant-7"))
            .anyMatch(m -> m.startsWith("event=restore_autocommit_failed") && m.contains("tenant=tenant-7"))
            .anyMatch(m -> m.startsWith("event=connection_close_failed") && m.contains("tenant=tenant-7"));
    }

    @Test
    void aHikariPoolIsSoftEvictedBeforeTheRetry() {
        var script = Script.of(Scripted.failingFirstStatement(sqlState("57P01")));
        var ds = new ScriptedHikari(script);

        String out = new TenantScope(ds).withTenant("t1", ctx -> "ok");

        assertThat(out).isEqualTo("ok");

        assertThat(ds.softEvictions).hasValue(1);
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void aHikariPoolGetsOneRetryOnly() {
        // Soft eviction has cleared every older connection, so a second failure is not a stale one.
        var script = new Script(n -> Scripted.failingFirstStatement(sqlState("57P01")));
        var ds = new ScriptedHikari(script);

        Throwable failure = catchThrowable(() -> new TenantScope(ds).withTenant("t1", ctx -> "ok"));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(ds.softEvictions).hasValue(1);
        assertThat(script.borrowed).hasSize(2);
    }
}
