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

    /**
     * The worker count a CALL is given: the setting, held to the background-worker slots the cluster has free less the one the
     * coordinator needs to record a failure, never below 1.
     */
    @Test
    void effectiveThreads_isHeldToTheFreeWorkerSlotsLessOne_andNeverBelowOne() {
        assertThat(DataMoveWorker.effectiveThreads(3, 8)).isEqualTo(3);
        assertThat(DataMoveWorker.effectiveThreads(4, 5)).isEqualTo(4);
        assertThat(DataMoveWorker.effectiveThreads(3, 4)).as("one slot stays free for the coordinator").isEqualTo(3);
        assertThat(DataMoveWorker.effectiveThreads(3, 3)).isEqualTo(2);
        assertThat(DataMoveWorker.effectiveThreads(3, 2)).isEqualTo(1);
        assertThat(DataMoveWorker.effectiveThreads(4, 1)).isEqualTo(1);
        assertThat(DataMoveWorker.effectiveThreads(3, 0)).as("the preflight blocks a pass with no slot; never ask for none").isEqualTo(1);
        assertThat(DataMoveWorker.effectiveThreads(1, 8)).isEqualTo(1);
    }

    /** The stamp moves registered by the product's changeset, read from the changelog: the vetted list covers every one. */
    private static Set<String> registeredStampMoves() throws Exception {
        String xml;
        try (var in = DataMoveWorkerSettingsTest.class.getResourceAsStream("/db/changelog/vectors-070-collection-id-stamp-moves.xml")) {
            assertThat(in).as("the stamp moves' changeset is on the classpath").isNotNull();
            xml = new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
        }
        var found = new java.util.TreeSet<String>();
        var m = java.util.regex.Pattern.compile("VALUES \\('(rdr229-stamp-[a-z_0-9]+)'").matcher(xml);
        while (m.find()) {
            found.add(m.group(1));
        }
        return found;
    }

    @Test
    void theMovesThatMayRunOnSeveralWorkers_areTheStampMovesAndTheQuarantineBackfill_andNoOther() throws Exception {
        var stamps = registeredStampMoves();
        assertThat(stamps).as("the stamp moves the changeset registers (non-vacuity)").hasSize(16);
        for (String label : stamps) {
            assertThat(DataMoveWorker.threadSafeMove(label)).as(label).isTrue();
            if (label.equals("rdr229-stamp-catalog_documents")) {
                continue;   // its reruns run one worker: aRerunOfTheCatalogDocumentsStamp_runsOneWorker_...
            }
            assertThat(DataMoveWorker.threadSafeMove(label + "-rerun-1")).as(label + " rerun").isTrue();
            assertThat(DataMoveWorker.threadSafeMove(label + "-rerun-12")).as(label + " rerun").isTrue();
        }
        assertThat(DataMoveWorker.threadSafeMove("rdr229-quarantine-origin-id")).isTrue();
        var expected = new java.util.ArrayList<>(stamps);
        expected.add("rdr229-quarantine-origin-id");
        assertThat(DataMoveWorker.THREADED_MOVES).as("the list is exactly the stamp moves and the backfill")
            .containsExactlyInAnyOrderElementsOf(expected);

        // the reown move reads rows other chunks write (its header documents it), and the rest are not vetted
        assertThat(DataMoveWorker.threadSafeMove("rdr229-reown-repo-stems-from-curator")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-chunks-extra")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-chunks-rerun-")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-chunks-rerun-x")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-fkvalidate-topics")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-p41-idnn-chunk_orphaned_at")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-residue-catalog-documents")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("m-t3")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove(null)).isFalse();
    }

    /**
     * A CALL that failed for want of a background worker slot (53000, "could not register background process"), after some chunks
     * committed and with no worker error on record, is progress. The other class-53 codes are not a full slot pool: a full disk
     * (53100), an out of memory (53200) and too many connections (53300) take the ordinary failure path and count.
     */
    @Test
    void slotsBusyWithProgress_isALaunchThatGotNoSlot_withNoRecordedWorkerError_andMoreChunksDone() {
        var noSlot = launchError("53000", "could not register background process");
        assertThat(DataMoveWorker.slotsBusyWithProgress(noSlot, false, 4, 6)).isTrue();
        assertThat(DataMoveWorker.slotsBusyWithProgress(noSlot, false, 0, 1)).isTrue();
        assertThat(DataMoveWorker.slotsBusyWithProgress(launchError("53000", "could not start background process"), false, 4, 9))
            .as("a worker that exited at its start had a slot: it counts").isFalse();
        for (String other : new String[] {"53100", "53200", "53300", "53400", "40001", "57014"}) {
            assertThat(DataMoveWorker.slotsBusyWithProgress(launchError(other, "could not register background process"), false, 4, 9))
                .as(other + " is not a full slot pool").isFalse();
        }
        assertThat(DataMoveWorker.slotsBusyWithProgress(noSlot, false, 4, 4)).as("no chunk completed: an ordinary transient").isFalse();
        assertThat(DataMoveWorker.slotsBusyWithProgress(noSlot, true, 4, 9)).as("a chunk worker recorded it: the chunk's own failure").isFalse();
        assertThat(DataMoveWorker.slotsBusyWithProgress(new java.sql.SQLException("x", "53000"), false, 4, 9))
            .as("no server message").isFalse();
    }

    private static java.sql.SQLException launchError(String state, String message) {
        return new org.postgresql.util.PSQLException(
            new org.postgresql.util.ServerErrorMessage("SERROR\0C" + state + "\0M" + message + "\0\0"));
    }

    /**
     * What the status and {@code nx upgrade} read of a busy pass is MoveReasons' public phrase for the move's own full-slot wait,
     * with no sqlstate and no chunk counts: the text the client sees does not change from pass to pass.
     */
    @Test
    void theSlotsBusyReason_readsAsTheWaitForABackgroundWorkerSlot_inItsPublicForm() {
        String reason = DataMoveWorker.slotsBusyText("rdr229-stamp-chunks/t1/chunks_m0", 4, 40);

        assertThat(reason).contains("4 of 40 chunks").contains("rdr229-stamp-chunks/t1/chunks_m0");
        assertThat(MoveReasons.publicForm(reason)).isEqualTo("waiting for a background worker slot");
        assertThat(MoveReasons.publicForm(DataMoveWorker.slotsBusyText("rdr229-stamp-chunks/t1/chunks_m0", 5, 40)))
            .as("a later pass reads the same").isEqualTo(MoveReasons.publicForm(reason));
    }

    /**
     * A rerun of the catalog_documents stamp after vectors-078-4 fires the owner-to-collection trigger, which updates
     * {@code nexus.catalog_collections} rows other chunks' rows share: that one rerun runs one worker. The other reruns do not.
     */
    @Test
    void aRerunOfTheCatalogDocumentsStamp_runsOneWorker_theOtherRerunsMayRunSeveral() {
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-catalog_documents")).as("the first run precedes the trigger").isTrue();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-catalog_documents-rerun-1")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-catalog_documents-rerun-12")).isFalse();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-chunks-rerun-1")).isTrue();
        assertThat(DataMoveWorker.threadSafeMove("rdr229-stamp-catalog_collections-rerun-3")).isTrue();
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
