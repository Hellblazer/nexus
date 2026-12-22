// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.sql.SQLException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;

/**
 * swap-autovacuum, through the real worker, failure handler and registry rows on PostgreSQL, with a finisher the test writes that raises what
 * {@code on_complete} would and says who held the lock (the real finisher's read is {@link Rdr229SwapMovesAutovacuumIntegrationTest}). A clock the
 * test moves stands in for the backoff and for the 30 minutes of the ceiling.
 */
class DataMoveAutovacuumHandlerIntegrationTest extends DataMoveIntegrationBase {

    private static final AutovacuumBlockers.Hold HOLD = new AutovacuumBlockers.Hold("4242", "chunks_bge_000");

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    /** The holder the finisher reports on its next pass: null is a lock timeout nobody was read behind (counted). */
    private final AtomicReference<AutovacuumBlockers.Hold> holder = new AtomicReference<>(HOLD);
    private final AtomicReference<String> sqlstate = new AtomicReference<>("55P03");

    /** The test instance is the class's (one per class): what an earlier test set on the double is put back. */
    @BeforeEach
    void resetTheFinisherDouble() {
        holder.set(HOLD);
        sqlstate.set("55P03");
    }

    private MoveFinisher onComplete() {
        return c -> MoveFinisher.Result.report(new FailureHandler.Failure(c.move(), FailureHandler.Stage.ON_COMPLETE, null, "dm_test",
            "tenant_plain", null, 0, new SQLException("canceling statement due to lock timeout", sqlstate.get()),
            "on_complete of " + c.move().label() + " did not complete: sqlstate=" + sqlstate.get() + " canceling statement due to lock timeout",
            c.admin(), true, holder.get()));   // the double reports the hold whatever the sqlstate: the handler is what decides it is not an autovacuum failure
    }

    private DataMoveWorker workerOn(MoveFinisher finisher) throws Exception {
        return worker(resetInstaller(), null, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)), finisher,
            true, clock);
    }

    /** The move the test works: {@link #cycle} waits out its backoff and no more, so the minutes that pass are those of a real run. */
    private String current;

    private void register(String label) {
        current = label;
        register(label, "tenant_plain", 50, 0, null, "stamp-template.sql", "verification-tenant-plain.sql", 1_000, "on-complete-chunks.sql");
    }

    private void cycle(DataMoveWorker w) {
        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(ctx(), current).orElseThrow()).plusSeconds(1));
        assertThat(w.runCycle()).as("the move is due and worked").isPositive();
    }

    private int retries(String label) {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(label)).fetchOne(0, Integer.class);
    }

    /** The messages of the engine's {@code event=} lines that {@code body} logged, in order. */
    private static List<String> events(Runnable body) {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.run();
            return new ArrayList<>(logs.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=data_move_")).toList());
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    private static long count(List<String> events, String name) {
        return events.stream().filter(e -> e.contains("event=" + name + " ")).count();
    }

    @Test
    void manyAutovacuumTimeouts_countNoStrike_andNameTheAutovacuumPid() throws Exception {
        register("av-many");
        var w = workerOn(onComplete());

        List<String> events = events(() -> {
            assertThat(w.runCycle()).isEqualTo(1);
            for (int i = 0; i < 5; i++) {
                cycle(w);   // 60 s apart after the first: six minutes in all, inside the ceiling
            }
        });

        assertThat(retries("av-many")).as("the row's count still goes up: the backoff reads it").isEqualTo(6);
        assertThat(count(events, "data_move_needs_operator")).as("six timeouts in a row, none a strike").isZero();
        assertThat(count(events, "data_move_blocked_by_autovacuum")).isEqualTo(6);
        assertThat(events).anyMatch(e -> e.contains("event=data_move_blocked_by_autovacuum label=\"av-many\" step=on_complete pids=\"4242\" relations=\"chunks_bge_000\""));
        var state = w.states().state("av-many").orElseThrow();
        assertThat(state.needsOperator()).isFalse();
        assertThat(state.reason()).contains("blocked_by_autovacuum pids=4242").doesNotContain("needs an operator");
    }

    @Test
    void theSameTimeoutsWithNoHolderRead_stillLatchAtThree() throws Exception {
        register("av-control");
        holder.set(null);
        var w = workerOn(onComplete());

        List<String> events = events(() -> {
            assertThat(w.runCycle()).isEqualTo(1);
            cycle(w);
            cycle(w);
        });

        assertThat(count(events, "data_move_needs_operator")).as("no holder found: counted as today").isEqualTo(1);
        assertThat(count(events, "data_move_blocked_by_autovacuum")).isZero();
        assertThat(w.states().state("av-control").orElseThrow().needsOperator()).isTrue();
    }

    @Test
    void twoStrikesThenAutovacuum_leavesTwo_andTheNextRealStrikeLatches() throws Exception {
        register("av-two");
        holder.set(null);
        var w = workerOn(onComplete());
        assertThat(w.runCycle()).isEqualTo(1);
        cycle(w);   // two real strikes
        holder.set(HOLD);
        List<String> events = events(() -> {
            cycle(w);
            cycle(w);
            cycle(w);
        });
        assertThat(count(events, "data_move_needs_operator")).as("autovacuum timeouts after two strikes do not make a third").isZero();
        assertThat(w.states().state("av-two").orElseThrow().needsOperator()).isFalse();

        holder.set(null);
        List<String> after = events(() -> cycle(w));
        assertThat(count(after, "data_move_needs_operator")).as("the third real strike").isEqualTo(1);
    }

    @Test
    void aStatementTimeoutIsNeverAnAutovacuumFailure() throws Exception {
        register("av-57014");
        sqlstate.set("57014");
        var w = workerOn(onComplete());
        List<String> events = events(() -> {
            assertThat(w.runCycle()).isEqualTo(1);
            cycle(w);
            cycle(w);
        });
        assertThat(count(events, "data_move_needs_operator")).as("57014 counts, whatever the finisher carried").isEqualTo(1);
        assertThat(count(events, "data_move_blocked_by_autovacuum")).isZero();
    }

    @Test
    void autovacuumRetriesAreSixtySecondsApart() throws Exception {
        register("av-cadence");
        var w = workerOn(onComplete());
        assertThat(w.runCycle()).isEqualTo(1);
        clock.advance(Duration.ofSeconds(59));
        assertThat(w.runCycle()).as("59 s after an autovacuum-only failure: not yet due").isZero();
        clock.advance(Duration.ofSeconds(2));
        assertThat(w.runCycle()).as("61 s: due").isEqualTo(1);
    }

    @Test
    void aRealStrikeKeepsTheLadder() throws Exception {
        register("av-ladder");
        holder.set(null);
        var w2 = workerOn(onComplete());
        assertThat(w2.runCycle()).as("the strike is worked at once").isPositive();
        clock.advance(Duration.ofSeconds(29));
        assertThat(w2.runCycle()).as("29 s after a real strike: the ladder's 30 s, not due").isZero();
        clock.advance(Duration.ofSeconds(2));
        assertThat(w2.runCycle()).as("31 s: due").isPositive();
        clock.advance(Duration.ofSeconds(59));
        assertThat(w2.runCycle()).as("the second strike waits 60 s, then the ladder doubles: still waiting at 59 s").isZero();
    }

    @Test
    void theCadenceAndTheMarkComeFromTheRow_soARestartedWorkerKeepsThem() throws Exception {
        register("av-restart");
        assertThat(workerOn(onComplete()).runCycle()).isEqualTo(1);
        assertThat(ctx().select(DSL.field(DSL.name("last_transient"), String.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq("av-restart")).fetchOne(0, String.class)).contains(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
        var restarted = workerOn(onComplete());   // a worker that has never seen the move: no memory of the chain
        clock.advance(Duration.ofSeconds(59));
        assertThat(restarted.runCycle()).as("the row says autovacuum, the cadence is 60 s").isZero();
        clock.advance(Duration.ofSeconds(2));
        assertThat(restarted.runCycle()).isEqualTo(1);
        assertThat(DataMoveRegistry.reload(ctx(), "av-restart").orElseThrow()).matches(MoveRetryPolicy::lastWasAutovacuum);
    }

    @Test
    void thePublicTextOfABlockedMoveSaysAutovacuum_andNamesNeitherPidNorLeaf() throws Exception {
        register("av-public");
        var w = workerOn(onComplete());
        assertThat(w.runCycle()).isEqualTo(1);
        String text = MoveReasons.publicForm(w.states().state("av-public").orElseThrow().reason());
        assertThat(text).contains("blocked by autovacuum").contains("on_complete did not complete").doesNotContain("4242").doesNotContain("chunks_bge_000");
    }

    @Test
    void thirtyMinutesOfAutovacuum_latchesTheMoveWithItsReason_andNotBefore() throws Exception {
        register("av-ceiling");
        var w = workerOn(onComplete());
        List<String> events = events(() -> {
            assertThat(w.runCycle()).isEqualTo(1);
            clock.advance(Duration.ofMinutes(29));
            assertThat(w.runCycle()).as("29 minutes after the first").isEqualTo(1);
        });
        assertThat(count(events, "data_move_needs_operator")).isZero();
        assertThat(w.states().state("av-ceiling").orElseThrow().needsOperator()).isFalse();

        List<String> latched = events(() -> {
            clock.advance(Duration.ofMinutes(2));
            assertThat(w.runCycle()).as("31 minutes after the first").isEqualTo(1);
        });
        assertThat(count(latched, "data_move_needs_operator")).isEqualTo(1);
        assertThat(latched).anyMatch(e -> e.contains("event=data_move_needs_operator") && e.contains("reason=\"blocked_by_autovacuum: "));
        var state = w.states().state("av-ceiling").orElseThrow();
        assertThat(state.needsOperator()).isTrue();
        assertThat(state.reason()).contains("blocked_by_autovacuum").contains("autovacuum_ceiling=30m").endsWith("; needs an operator");
        assertThat(MoveReasons.publicForm(state.reason())).as("what the doctor and the client read").contains("blocked by autovacuum for 30 minutes");

        List<String> again = events(() -> cycle(w));
        assertThat(count(again, "data_move_needs_operator")).as("once").isZero();
        assertThat(w.states().state("av-ceiling").orElseThrow().needsOperator()).isTrue();
    }

    @Test
    void twentyFiveAutovacuumRetriesInTwentyFiveMinutes_pageNothing_andAreNotListed() throws Exception {
        register("av-long");
        var w = workerOn(onComplete());
        List<String> events = events(() -> {
            assertThat(w.runCycle()).isEqualTo(1);
            for (int i = 0; i < 24; i++) {
                cycle(w);   // 61 s apart: 24 minutes and a half
            }
        });

        var row = DataMoveRegistry.reload(ctx(), "av-long").orElseThrow();
        assertThat(row.transientRetries()).as("the row's count went up with each").isEqualTo(25);
        assertThat(MoveRetryPolicy.avTotal(row)).isEqualTo(25);
        assertThat(count(events, "data_move_needs_operator")).as("the 20 rule does not count them").isZero();
        assertThat(w.states().state("av-long").orElseThrow().needsOperator()).isFalse();
        assertThat(MoveRetryPolicy.needsOperator(row)).as("not listed by the registry-row rule either").isFalse();
        assertThat(MoveRetryPolicy.backoff(row)).isEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY);
    }

    @Test
    void aRealStrikeAfterTwentyFiveAutovacuumRetries_waitsTheFirstRung_isNotPaged_andThreeStrikesLatch() throws Exception {
        register("av-then-strike");
        var w = workerOn(onComplete());
        assertThat(w.runCycle()).isEqualTo(1);
        for (int i = 0; i < 24; i++) {
            cycle(w);
        }
        holder.set(null);
        List<String> first = events(() -> cycle(w));

        var row = DataMoveRegistry.reload(ctx(), "av-then-strike").orElseThrow();
        assertThat(row.transientRetries()).isEqualTo(26);
        assertThat(MoveRetryPolicy.strikes(row)).as("one real failure in 26").isEqualTo(1);
        assertThat(MoveRetryPolicy.backoff(row)).as("the first rung of the ladder").isEqualTo(Duration.ofSeconds(30));
        assertThat(count(first, "data_move_needs_operator")).as("one strike does not page, whatever the row's count").isZero();
        assertThat(MoveRetryPolicy.needsOperator(row)).isFalse();
        assertThat(w.states().state("av-then-strike").orElseThrow().needsOperator()).isFalse();
        assertThat(MoveReasons.publicForm(w.states().state("av-then-strike").orElseThrow().reason())).startsWith("retry 26: ").doesNotContain("autovacuum");

        List<String> later = events(() -> {
            cycle(w);
            cycle(w);
        });
        assertThat(count(later, "data_move_needs_operator")).as("the third real strike latches it as ever").isEqualTo(1);
    }

    @Test
    void anAutovacuumFailureAfterAPageFromStrikes_isNotSaidToBeTheCeiling() throws Exception {
        register("av-after-page");
        holder.set(null);
        var w = workerOn(onComplete());
        assertThat(w.runCycle()).isEqualTo(1);
        cycle(w);
        cycle(w);   // three strikes: latched
        assertThat(w.states().state("av-after-page").orElseThrow().needsOperator()).isTrue();
        holder.set(HOLD);
        cycle(w);

        var state = w.states().state("av-after-page").orElseThrow();
        assertThat(state.needsOperator()).as("the page stands").isTrue();
        assertThat(MoveReasons.publicForm(state.reason())).contains("blocked by autovacuum").doesNotContain(" for 30 minutes");
    }
}
