// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import dev.nexus.service.db.ScriptedConnections.ScriptedHikari;
import org.jooq.DSLContext;
import org.jooq.exception.DataAccessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.NullSource;
import org.junit.jupiter.params.provider.ValueSource;

import javax.sql.DataSource;
import java.net.SocketTimeoutException;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;
import java.util.function.Supplier;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static dev.nexus.service.db.ScriptedConnections.statesIn;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/** nexus-lyfv5: {@link LostConnectionRetry}, over {@link ScriptedConnections}. */
class LostConnectionRetryTest {

    // ── what counts as a lost connection ───────────────────────────────────

    @ParameterizedTest
    @ValueSource(strings = {"08000", "08001", "08003", "08006", "57P01", "57P02", "57P03"})
    void theLostConnectionStates(String state) {
        assertThat(LostConnectionRetry.isLostConnectionState(state)).isTrue();
    }

    @ParameterizedTest
    @NullSource
    @ValueSource(strings = {"57014", "57P04", "57P05", "40001", "42501", "53300", ""})
    void otherStatesAreNot(String state) {
        assertThat(LostConnectionRetry.isLostConnectionState(state)).isFalse();
    }

    @Test
    void theStateIsReadThroughTheWrappers() {
        var wrapped = new IllegalStateException("x", new DataAccessException("y", sqlState("57P01")));
        assertThat(LostConnectionRetry.isLostConnection(wrapped)).isTrue();
        assertThat(LostConnectionRetry.isLostConnection(new IllegalStateException("no SQL in it"))).isFalse();
    }

    @Test
    void aSocketReadTimeoutIsNotALostConnection() {
        var silent = new SQLException("I/O error", "08006", new SocketTimeoutException("Read timed out"));
        assertThat(LostConnectionRetry.isLostConnection(new DataAccessException("y", silent))).isFalse();
    }

    @Test
    void aBorrowThatTimedOutIsNotALostConnection() {
        // HikariCP gives its timeout the SQLSTATE of the last failed connect; the wait has already been spent.
        var timedOut = new SQLTransientConnectionException("Connection is not available", "08001");
        assertThat(LostConnectionRetry.isLostConnection(new DataAccessException("y", timedOut))).isFalse();
    }

    // ── repeatable: the whole operation runs again ─────────────────────────

    private static <T> Supplier<T> failingFirst(int failures, SQLException with, T then, AtomicInteger calls) {
        return () -> {
            if (calls.getAndIncrement() < failures) {
                throw new DataAccessException("scripted", with);
            }
            return then;
        };
    }

    @Test
    void repeatableRunsAgainAfterALostConnection() {
        var calls = new AtomicInteger();
        var ds = Script.of().dataSource();

        String out = LostConnectionRetry.repeatable(ds, "test", failingFirst(1, sqlState("57P01"), "ok", calls));

        assertThat(out).isEqualTo("ok");
        assertThat(calls).hasValue(2);
    }

    @Test
    void repeatableLeavesOtherFailuresAlone() {
        var calls = new AtomicInteger();
        var ds = Script.of().dataSource();

        Throwable failure = catchThrowable(() ->
            LostConnectionRetry.repeatable(ds, "test", failingFirst(1, sqlState("42501"), "ok", calls)));

        assertThat(statesIn(failure)).contains("42501");
        assertThat(calls).hasValue(1);
    }

    @Test
    void repeatableStopsAtOneMoreThanTheDefaultPoolSize() {
        var calls = new AtomicInteger();
        var ds = Script.of().dataSource();

        Throwable failure = catchThrowable(() ->
            LostConnectionRetry.repeatable(ds, "test", failingFirst(100, sqlState("57P01"), "ok", calls)));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(calls).hasValue(TenantScope.DEFAULT_POOL_SIZE + 1);
    }

    @Test
    void aHikariPoolIsSoftEvictedAndGivenOneRetry() {
        var calls = new AtomicInteger();
        var ds = new ScriptedHikari(Script.of());

        Throwable failure = catchThrowable(() ->
            LostConnectionRetry.repeatable(ds, "test", failingFirst(100, sqlState("57P01"), "ok", calls)));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(calls).hasValue(2);
        assertThat(ds.softEvictions).hasValue(1);
    }

    @Test
    void anInterruptedCallerIsNotRetried() {
        var calls = new AtomicInteger();
        var ds = Script.of().dataSource();
        Thread.currentThread().interrupt();
        try {
            catchThrowable(() ->
                LostConnectionRetry.repeatable(ds, "test", failingFirst(1, sqlState("08006"), "ok", calls)));
            assertThat(calls).hasValue(1);
        } finally {
            assertThat(Thread.interrupted()).as("the interrupt is left set").isTrue();
        }
    }

    // ── borrow: a connection readied before any of the caller's work ───────

    private static LostConnectionRetry.Preparation<String> touch() {
        return conn -> {
            conn.setAutoCommit(false);
            return "ready";
        };
    }

    @Test
    void borrowDiscardsTheDeadConnectionAndReadiesAnother() throws SQLException {
        var dead = Scripted.healthy();
        dead.atBegin = sqlState("57P01");
        var script = Script.of(dead);

        var borrowed = LostConnectionRetry.borrow(script.dataSource(), "test", touch());

        assertThat(borrowed.value()).isEqualTo("ready");
        assertThat(script.borrowed).hasSize(2);
        assertThat(dead.calls).containsExactly("setAutoCommit(false)", "close");
        assertThat(script.borrowed.get(1).calls).as("handed to the caller, not closed")
            .containsExactly("setAutoCommit(false)");
    }

    @Test
    void aPreparationThatFailsForAnotherReasonRollsBackAndRestoresTheConnection() {
        var refused = Scripted.healthy();
        refused.atBegin = sqlState("42501");
        var script = Script.of(refused);

        Throwable failure = catchThrowable(() -> LostConnectionRetry.borrow(script.dataSource(), "test", touch()));

        assertThat(statesIn(failure)).contains("42501");
        assertThat(script.borrowed).hasSize(1);
        assertThat(refused.calls).containsExactly("setAutoCommit(false)", "rollback", "setAutoCommit(true)", "close");
    }

    @Test
    void anErrorInThePreparationStillDiscardsTheConnection() {
        var script = Script.of();

        catchThrowable(() -> LostConnectionRetry.borrow(script.dataSource(), "test", conn -> {
            throw new AssertionError("boom");
        }));

        assertThat(script.borrowed.get(0).calls).contains("close");
    }

    @Test
    void aCallersOwnDiscardIsUsedForEveryConnectionGivenUp() throws SQLException {
        var dead = Scripted.healthy();
        dead.atBegin = sqlState("57P01");
        List<Connection> discarded = new ArrayList<>();
        Consumer<Connection> discard = discarded::add;

        LostConnectionRetry.borrow(Script.of(dead).dataSource(), 3, "test", touch(), discard);

        assertThat(discarded).hasSize(1);
    }

    @Test
    void borrowNeverRetriesTheBorrowItself() {
        var borrows = new AtomicInteger();
        var ds = (DataSource) ScriptedConnections.proxy(DataSource.class, (proxy, method, args) -> {
            if (method.getName().equals("getConnection")) {
                borrows.incrementAndGet();
                throw new SQLException("refused", "08001");
            }
            return ScriptedConnections.defaultValue(method.getReturnType());
        });

        Throwable failure = catchThrowable(() -> LostConnectionRetry.borrow(ds, "test", touch()));

        assertThat(statesIn(failure)).contains("08001");
        assertThat(borrows).hasValue(1);
    }

    // ── writeOnce: a probe, then the write, once ───────────────────────────

    @Test
    void writeOnceRunsTheWriteOnAConnectionThatJustAnswered() {
        var script = Script.oneDeadConnection();
        var runs = new AtomicInteger();

        int out = LostConnectionRetry.writeOnce(script.dataSource(), "test", ctx -> runs.incrementAndGet());

        assertThat(out).isEqualTo(1);
        assertThat(script.borrowed).hasSize(2);
        assertThat(script.borrowed.get(1).statements).singleElement().asString().startsWith("select 1");
        assertThat(script.borrowed.get(1).calls).containsExactly("setAutoCommit(true)", "close");
    }

    @Test
    void writeOnceDoesNotRunAWriteAgain() {
        var script = Script.of(Scripted.failingLaterStatement(sqlState("08006")));
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> LostConnectionRetry.writeOnce(script.dataSource(), "test", ctx -> {
            runs.incrementAndGet();
            return ctx.selectOne().fetch();
        }));

        assertThat(statesIn(failure)).contains("08006");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(1);
        assertThat(script.borrowed.get(0).calls).contains("close");
    }

    @Test
    void writeOnceReportsAFailedBorrowAsJooqDoes() {
        var ds = (DataSource) ScriptedConnections.proxy(DataSource.class, (proxy, method, args) -> {
            if (method.getName().equals("getConnection")) {
                throw new SQLTransientConnectionException("Connection is not available");
            }
            return ScriptedConnections.defaultValue(method.getReturnType());
        });

        Throwable failure = catchThrowable(() -> LostConnectionRetry.writeOnce(ds, "test", ctx -> 1));

        assertThat(failure).isInstanceOf(DataAccessException.class)
            .hasCauseInstanceOf(SQLTransientConnectionException.class);
    }

    // ── transaction: retried only while the work has not started ───────────

    private static final Consumer<DSLContext> PROBE = ctx -> ctx.selectOne().fetch();

    @Test
    void aTransactionWhoseSetupLosesTheConnectionIsRunAgain() {
        var script = Script.oneDeadConnection();
        var runs = new AtomicInteger();

        int out = LostConnectionRetry.transaction(script.dataSource(), "test", PROBE, ctx -> runs.incrementAndGet());

        assertThat(out).isEqualTo(1);
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(2);
        assertThat(script.borrowed.get(1).calls).contains("commit", "close");
    }

    @Test
    void aTransactionIsNotRunAgainOnceItsWorkHasStarted() {
        var dies = Scripted.healthy();
        dies.atLaterStatement = sqlState("57P01");
        var script = Script.of(dies);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() -> LostConnectionRetry.transaction(script.dataSource(), "test", PROBE,
            ctx -> {
                runs.incrementAndGet();
                return ctx.selectOne().fetch();
            }));

        assertThat(statesIn(failure)).contains("57P01");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(1);
    }

    @Test
    void aTransactionIsNotRunAgainWhenItsCommitIsLost() {
        var dies = Scripted.healthy();
        dies.atCommit = sqlState("08006");
        var script = Script.of(dies);
        var runs = new AtomicInteger();

        Throwable failure = catchThrowable(() ->
            LostConnectionRetry.transaction(script.dataSource(), "test", PROBE, ctx -> runs.incrementAndGet()));

        assertThat(statesIn(failure)).contains("08006");
        assertThat(runs).hasValue(1);
        assertThat(script.borrowed).hasSize(1);
    }
}
