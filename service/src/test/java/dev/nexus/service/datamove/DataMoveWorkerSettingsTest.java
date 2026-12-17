// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Map;
import java.util.Set;

/** nexus-f3yqd.2.13: the parts of the worker that need no database: the sleep override's clamp and the in-memory states. */
class DataMoveWorkerSettingsTest {

    private static Integer override(String value) {
        Map<String, String> env = value == null ? Map.of() : Map.of(DataMoveWorker.SLEEP_ENV, value);
        return DataMoveWorker.Settings.fromEnv(env::get).sleepOverrideMs();
    }

    @Test
    void sleepOverride_isClampedToTheRegistrysBounds() {
        assertThat(override(null)).isNull();
        assertThat(override("")).isNull();
        assertThat(override("250")).isEqualTo(250);
        assertThat(override("0")).isEqualTo(0);
        assertThat(override("-5")).isEqualTo(0);
        assertThat(override("60000")).isEqualTo(60_000);
        assertThat(override("100000")).isEqualTo(60_000);
        assertThat(override("99999999999999")).isEqualTo(60_000);
        assertThat(override("fast")).as("not a number: ignored").isNull();
    }

    private static Integer threads(String value, boolean local) {
        Map<String, String> env = new java.util.HashMap<>();
        if (value != null) {
            env.put(DataMoveWorker.THREADS_ENV, value);
        }
        if (local) {
            env.put(DataMoveWorker.LOCAL_ENV, "1");
        }
        return DataMoveWorker.Settings.fromEnv(env::get).threadsOverride();
    }

    /** nexus-zzbtl: a local engine's worker count is 1 through 4, and anything it cannot read is 1. */
    @Test
    void threadsOverride_onALocalEngine_isClampedToOneThroughFour_andUnreadableIsOne() {
        assertThat(threads(null, true)).as("absent").isEqualTo(1);
        assertThat(threads("", true)).as("blank").isEqualTo(1);
        assertThat(threads("   ", true)).as("whitespace").isEqualTo(1);
        assertThat(threads("many", true)).as("not a number").isEqualTo(1);
        assertThat(threads("2.5", true)).as("not an integer").isEqualTo(1);
        assertThat(threads("0", true)).isEqualTo(1);
        assertThat(threads("-3", true)).isEqualTo(1);
        assertThat(threads("1", true)).isEqualTo(1);
        assertThat(threads("3", true)).isEqualTo(3);
        assertThat(threads(" 3 ", true)).as("surrounding whitespace is ignored").isEqualTo(3);
        assertThat(threads("4", true)).isEqualTo(4);
        assertThat(threads("9", true)).as("above the ceiling").isEqualTo(4);
        assertThat(threads("99999999999999", true)).as("beyond an int").isEqualTo(4);
    }

    /** nexus-zzbtl: a managed engine never has NX_ENGINE_LOCAL; the variable is not read there, whatever it says. */
    @Test
    void threadsOverride_onAnEngineThatIsNotLocal_isNeverSet() {
        assertThat(threads(null, false)).isNull();
        assertThat(threads("3", false)).as("NX_DATA_MOVE_THREADS without NX_ENGINE_LOCAL").isNull();
        assertThat(threads("4", false)).isNull();
        var env = Map.of(DataMoveWorker.THREADS_ENV, "3", DataMoveWorker.LOCAL_ENV, "0");
        assertThat(DataMoveWorker.Settings.fromEnv(env::get).threadsOverride()).as("NX_ENGINE_LOCAL is exactly 1").isNull();
    }

    @Test
    void threadsEnvAndLocalEnv_areTheNamesTheSupervisorSets() {
        assertThat(DataMoveWorker.THREADS_ENV).isEqualTo("NX_DATA_MOVE_THREADS");
        assertThat(DataMoveWorker.LOCAL_ENV).isEqualTo("NX_ENGINE_LOCAL");
    }

    /** The worker count a CALL is given: the setting, held to the background-worker slots the cluster has free, never below 1. */
    @Test
    void effectiveThreads_isHeldToTheFreeWorkerSlots_andNeverBelowOne() {
        assertThat(DataMoveWorker.effectiveThreads(3, 8)).isEqualTo(3);
        assertThat(DataMoveWorker.effectiveThreads(3, 3)).isEqualTo(3);
        assertThat(DataMoveWorker.effectiveThreads(3, 2)).isEqualTo(2);
        assertThat(DataMoveWorker.effectiveThreads(4, 1)).isEqualTo(1);
        assertThat(DataMoveWorker.effectiveThreads(3, 0)).as("the preflight blocks a pass with no slot; never ask for none").isEqualTo(1);
        assertThat(DataMoveWorker.effectiveThreads(1, 8)).isEqualTo(1);
    }

    private static DataMove move(String label) {
        return new DataMove(label, "t", "s", "t", 10, 0, 1000, "v", null, null, null, null, 0, null, null, DataMove.DEFAULT_VERIFY_STATEMENT_TIMEOUT_MS);
    }

    @Test
    void moveStates_keepTheTimeAMoveFirstWasBlockedForTheSameReason() {
        var clock = new Clock() {
            Instant now = Instant.parse("2026-11-16T00:00:00Z");

            @Override
            public java.time.ZoneId getZone() {
                return ZoneOffset.UTC;
            }

            @Override
            public Clock withZone(java.time.ZoneId zone) {
                return this;
            }

            @Override
            public Instant instant() {
                return now;
            }
        };
        var states = new MoveStates(clock);
        var m = move("a");
        states.blocked(m, "no slot");
        Instant first = clock.now;
        clock.now = first.plus(Duration.ofMinutes(1));
        states.blocked(m, "no slot");
        var same = states.state("a").orElseThrow();
        assertThat(same.since()).isEqualTo(first);
        assertThat(same.updatedAt()).isEqualTo(clock.now);
        clock.now = clock.now.plus(Duration.ofMinutes(1));
        states.blocked(m, "no install");
        assertThat(states.state("a").orElseThrow().since()).isEqualTo(clock.now);

        // nexus-f3yqd.2.17 (M3): a retry in flight is working, and the first blocked time survives it and the next block
        Instant firstBlocked = states.state("a").orElseThrow().firstBlockedAt();
        assertThat(firstBlocked).isEqualTo(first);
        clock.now = clock.now.plus(Duration.ofMinutes(1));
        states.working(m);
        var retrying = states.state("a").orElseThrow();
        assertThat(retrying.kind()).isEqualTo(MoveStates.Kind.WORKING);
        assertThat(retrying.reason()).isNull();
        assertThat(retrying.firstBlockedAt()).isEqualTo(firstBlocked);
        clock.now = clock.now.plus(Duration.ofMinutes(1));
        states.blocked(m, "no install");
        assertThat(states.state("a").orElseThrow().firstBlockedAt()).as("still one stretch of blocks").isEqualTo(firstBlocked);
        states.runsComplete(m);
        assertThat(states.state("a").orElseThrow().firstBlockedAt()).isNull();
        states.blocked(m, "again");
        assertThat(states.state("a").orElseThrow().firstBlockedAt()).as("a new stretch").isEqualTo(clock.now);

        // a CALL in flight is the worker's to report and goes with the move
        states.callStarted(m, "a/default", 4242);
        assertThat(states.call("a")).hasValueSatisfying(c -> {
            assertThat(c.runLabel()).isEqualTo("a/default");
            assertThat(c.pid()).isEqualTo(4242);
            assertThat(c.startedAt()).isEqualTo(clock.now);
        });
        states.callEnded(m);
        assertThat(states.call("a")).isEmpty();

        states.working(move("b"));
        states.callStarted(move("b"), "b", 1);
        states.retainOnly(Set.of("b"), Set.of());
        assertThat(states.call("b")).isPresent();
        assertThat(states.state("a")).isEmpty();
        assertThat(states.snapshot()).extracting(MoveStates.State::label).containsExactly("b");

        // a failed move stays until a move supersedes it; a paused or blocked one that is no longer open goes
        states.failed(move("f"), "bad");
        states.blocked(move("g"), "waiting");
        states.retainOnly(Set.of("b"), Set.of());
        assertThat(states.state("f")).isPresent();
        assertThat(states.state("g")).isEmpty();
        states.retainOnly(Set.of("b"), Set.of("f"));
        assertThat(states.state("f")).isEmpty();
    }
}
