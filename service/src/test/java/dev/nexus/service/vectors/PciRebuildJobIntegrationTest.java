// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.19): the operator's rebuild of the per-collection indexes the partitioned search's build gate leaves out, against a
 * real PostgreSQL ({@link PciRedRemedyFixtureSupport}'s fixture: one collection of 8000 rows, an index an operator or an older engine would
 * have built). The real {@code ALTER INDEX} and {@code REINDEX} run; the clock and the reconciler's pass are the test's.
 */
@Tag("integration")
class PciRebuildJobIntegrationTest extends PciRedRemedyFixtureSupport {

    /** Counts the calls of the rebuild and passes through to the real one, unless {@code failFirst} says the first fails with BUSY. */
    private static final class Rebuilds {
        int calls;
        boolean failFirst;
    }

    private Rebuilds script(Fixture fx, boolean failFirst) {
        var r = new Rebuilds();
        r.failFirst = failFirst;
        fx.reconciler.remedyRebuilderForTests((pass, leaf, idx, params) -> {
            boolean fail = r.failFirst && r.calls == 0;
            r.calls++;
            return fail ? PciBuilderSession.DdlOutcome.BUSY : pass.rebuildAt(leaf, idx, params);
        });
        return r;
    }

    private static boolean takenAsAnArm(Fixture fx) {
        return new PciPartitionIndexSet(fx.sweep).hasValidIdIndex(M384, fx.tenant, fx.collectionId);
    }

    /** Adopts the index (the first pass reads it and writes its anchor), so the second is the one the job runs in. */
    private static void adopt(Fixture fx) {
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(fx.sweep.refresh()).as("the sweep reads the anchors the passes wrote").isTrue();
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> entries(Map<String, Object> status) {
        return (List<Map<String, Object>>) status.get("entries");
    }

    /** Sam's rule: no boot-time data migration. An index the gate leaves out stays as it is until an operator asks. */
    @Test
    void nothingIsRebuilt_untilAnOperatorAsks() throws Exception {
        var fx = new Fixture("rb-idle");
        var rebuilds = script(fx, false);
        fx.buildIndex(32, 200);

        for (int i = 0; i < 4; i++) {
            fx.reconciler.reconcileOnce();
        }

        assertThat(rebuilds.calls).isZero();
        assertThat(optionSet(fx.reloptions())).contains("m=32", "ef_construction=200");
        assertThat(fx.anchor().buildParams()).as("adopted at the pair it has").isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(takenAsAnArm(fx)).as("and the partitioned search does not take it").isFalse();
        assertThat(fx.reconciler.rebuildJob().status()).as("no job was ever requested").isNull();
    }

    @Test
    void anOperatorRequest_rebuildsA32x200Index_at16x200_andItBecomesAnArm() throws Exception {
        var fx = new Fixture("rb-32");
        var rebuilds = script(fx, false);
        fx.buildIndex(32, 200);
        adopt(fx);
        assertThat(takenAsAnArm(fx)).isFalse();

        var started = fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        var status = fx.reconciler.rebuildJob().status();
        assertThat(status).containsEntry("job_id", started.jobId()).containsEntry("state", "done").containsEntry("found", 1)
            .containsEntry("rebuilt", 1).containsEntry("failed", 0).containsEntry("remaining", 0);
        assertThat(entries(status)).hasSize(1);
        assertThat(entries(status).get(0)).containsEntry("index", fx.index).containsEntry("from", "32/200").containsEntry("outcome", "rebuilt");
        assertThat(rebuilds.calls).isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).as("the real ALTER INDEX and REINDEX ran").contains("m=16", "ef_construction=200");
        var anchor = fx.anchor();
        assertThat(anchor.buildParams()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(anchor.priorBuild()).as("no rollback to a 32/200 the planner may skip").isNull();
        assertThat(PciBuildGate.passes(java.util.Optional.of(anchor))).isTrue();
        assertThat(takenAsAnArm(fx)).as("the sweep read the new anchor at once").isTrue();
        assertThat(logged("event=pci_rebuild_job_started")).isEqualTo(1);
        assertThat(logged("event=pci_rebuild_index index=" + fx.index)).isEqualTo(1);
    }

    /** A second request after a finished one: the anchors say nothing is left, so no rebuild is called and the report says found 0. */
    @Test
    void aSecondRun_isANoOp() throws Exception {
        var fx = new Fixture("rb-twice");
        var rebuilds = script(fx, false);
        fx.buildIndex(32, 200);
        adopt(fx);
        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();
        assertThat(rebuilds.calls).isEqualTo(1);

        var second = fx.reconciler.rebuildJob().request(false);
        assertThat(second.created()).as("the first job is over: this is a new one").isTrue();
        fx.reconciler.reconcileOnce();

        var status = fx.reconciler.rebuildJob().status();
        assertThat(status).containsEntry("job_id", second.jobId()).containsEntry("state", "done").containsEntry("found", 0)
            .containsEntry("rebuilt", 0);
        assertThat(rebuilds.calls).as("no second rebuild").isEqualTo(1);
    }

    @Test
    void anIndexAlreadyAt16x200_isSkipped() throws Exception {
        var fx = new Fixture("rb-pass");
        var rebuilds = script(fx, false);
        fx.buildIndex(16, 200);
        adopt(fx);
        assertThat(takenAsAnArm(fx)).isTrue();

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        assertThat(fx.reconciler.rebuildJob().status()).containsEntry("state", "done").containsEntry("found", 0);
        assertThat(rebuilds.calls).isZero();
    }

    /** A 16/64 index (the legacy build) is adopted with no recorded build, which the gate leaves out; the job brings it to 16/200. */
    @Test
    void aLegacy16x64Index_withNoRecordedBuild_isRebuilt() throws Exception {
        var fx = new Fixture("rb-legacy");
        script(fx, false);
        fx.buildIndex(16, 64);
        adopt(fx);
        assertThat(fx.anchor().buildParams()).as("the legacy pair records no build").isNull();
        assertThat(takenAsAnArm(fx)).isFalse();

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        assertThat(entries(fx.reconciler.rebuildJob().status()).get(0)).containsEntry("from", "unrecorded").containsEntry("outcome", "rebuilt");
        assertThat(optionSet(fx.reloptions())).contains("m=16", "ef_construction=200");
        assertThat(takenAsAnArm(fx)).isTrue();
    }

    @Test
    void aDryRun_listsWhatItWouldRebuild_andChangesNothing() throws Exception {
        var fx = new Fixture("rb-dry");
        var rebuilds = script(fx, false);
        fx.buildIndex(32, 200);
        adopt(fx);

        fx.reconciler.rebuildJob().request(true);
        fx.reconciler.reconcileOnce();

        var status = fx.reconciler.rebuildJob().status();
        assertThat(status).containsEntry("state", "done").containsEntry("dry_run", true).containsEntry("found", 1)
            .containsEntry("would_rebuild", 1).containsEntry("rebuilt", 0).containsEntry("remaining", 0);
        assertThat(entries(status).get(0)).containsEntry("outcome", "would_rebuild").containsEntry("from", "32/200");
        assertThat(rebuilds.calls).isZero();
        assertThat(optionSet(fx.reloptions())).contains("m=32");
    }

    /** A rebuild that lost to a lock is reported and left alone; the next request rebuilds it (resumable by the anchors). */
    @Test
    void aFailedRebuild_isReported_theIndexStands_andTheNextRequestRetriesIt() throws Exception {
        var fx = new Fixture("rb-busy");
        var rebuilds = script(fx, true);
        fx.buildIndex(32, 200);
        adopt(fx);

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        var first = fx.reconciler.rebuildJob().status();
        assertThat(first).containsEntry("state", "done").containsEntry("found", 1).containsEntry("failed", 1).containsEntry("rebuilt", 0)
            .containsEntry("remaining", 0);
        assertThat(entries(first).get(0)).containsEntry("outcome", "failed:busy");
        assertThat(optionSet(fx.reloptions())).as("the index stands as it was").contains("m=32");
        assertThat(takenAsAnArm(fx)).isFalse();

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        assertThat(fx.reconciler.rebuildJob().status()).containsEntry("rebuilt", 1).containsEntry("failed", 0);
        assertThat(rebuilds.calls).isEqualTo(2);
        assertThat(optionSet(fx.reloptions())).contains("m=16", "ef_construction=200");
    }

    /** A job stopped before a pass takes it up rebuilds nothing. */
    @Test
    void aStoppedJob_rebuildsNothing() throws Exception {
        var fx = new Fixture("rb-stop");
        var rebuilds = script(fx, false);
        fx.buildIndex(32, 200);
        adopt(fx);

        fx.reconciler.rebuildJob().request(false);
        assertThat(fx.reconciler.rebuildJob().stop()).isTrue();
        fx.reconciler.reconcileOnce();

        assertThat(rebuilds.calls).isZero();
        assertThat(fx.reconciler.rebuildJob().status()).containsEntry("state", "stopped");
        assertThat(Set.of(optionSet(fx.reloptions()).toArray())).contains("m=32");
    }

    // -- the fix round: the pass budget, a failure after ALTER, the current anchor, the owed anchor ---------------------------------

    /**
     * The job holds the pass only for its budget: after it the run ends (the index it is on finishes), the job goes back to requested and the
     * next pass resumes from the anchors. Two indexes; the first rebuild advances the clock past the budget. Counts are the job's across both runs.
     */
    @Test
    void aRunThatOutlastsThePassBudget_endsThePass_andTheNextPassResumes_withoutDoublingTheCounts() throws Exception {
        var fx = new Fixture("rb-bud-a");
        var other = new Fixture("rb-bud-b");
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, idx, params) -> {
            calls[0]++;
            var outcome = pass.rebuildAt(leaf, idx, params);
            fx.clock.advance(PciReindexPhase.REBUILD_PASS_BUDGET.plusMinutes(1));   // that rebuild "took" longer than the budget
            return outcome;
        });
        fx.buildIndex(32, 200);
        other.buildIndex(32, 200);
        adopt(fx);

        var job = fx.reconciler.rebuildJob();
        job.request(false);
        fx.reconciler.reconcileOnce();

        var first = job.status();
        assertThat(first).containsEntry("state", "requested").containsEntry("runs", 1).containsEntry("found", 2).containsEntry("rebuilt", 1)
            .containsEntry("remaining", 1);
        assertThat(calls[0]).as("the second index was left for the next pass").isEqualTo(1);
        assertThat(logged("event=pci_rebuild_job_interrupted")).isEqualTo(1);
        assertThat(logged("reason=pass_budget")).isEqualTo(1);

        fx.reconciler.reconcileOnce();

        assertThat(job.status()).containsEntry("state", "done").containsEntry("runs", 2).containsEntry("found", 2).containsEntry("rebuilt", 2)
            .containsEntry("failed", 0).containsEntry("remaining", 0);
        assertThat(entries(job.status())).as("one entry per index, not one per run").hasSize(2);
        assertThat(calls[0]).isEqualTo(2);
        assertThat(optionSet(fx.reloptions())).contains("m=16", "ef_construction=200");
        assertThat(optionSet(other.reloptions())).contains("m=16", "ef_construction=200");
    }

    /**
     * The REINDEX is reported failed after ALTER INDEX ran: the job's report says failed, the options stand at 16/200, the job does not write an
     * anchor for a build it did not finish, and the log says what may have changed (reviewer F6). The stand-in runs the real ALTER and REINDEX and
     * then reports FAILED, so the graph here is really the new one: the next pass sees the rebuilt graph (a new relfilenode) and anchors it at the
     * build its reloptions say (16/200), not the 32/200 the old anchor recorded, so the request in that pass finds nothing left and the search
     * takes it. With a graph that was not rebuilt the anchor would stay at 32/200 and the request would rebuild it.
     */
    @Test
    void aFailureAfterAlter_isReported_theJobWritesNoAnchorForIt_andTheLogSaysWhatMayHaveChanged() throws Exception {
        var fx = new Fixture("rb-alter");
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, idx, params) -> {
            calls[0]++;
            pass.rebuildAt(leaf, idx, params);   // ALTER and REINDEX both ran ...
            return PciBuilderSession.DdlOutcome.FAILED;   // ... and the pass reports the REINDEX as failed
        });
        fx.buildIndex(32, 200);
        adopt(fx);

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        var status = fx.reconciler.rebuildJob().status();
        assertThat(entries(status).get(0)).containsEntry("outcome", "failed:failed").containsEntry("from", "32/200");
        assertThat(status).containsEntry("failed", 1).containsEntry("rebuilt", 0);
        assertThat(optionSet(fx.reloptions())).as("the ALTER's options stand").contains("m=16", "ef_construction=200");
        assertThat(fx.anchor().buildParams()).as("the job writes no anchor for a rebuild it did not see finish")
            .isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(logged("the graph and the anchor are as they were")).isEqualTo(1);
        assertThat(logged("if the failure came after ALTER INDEX")).as("the line names what may have changed").isEqualTo(1);
        assertThat(logged("the index stands as it was")).as("the old, untrue wording").isZero();

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        assertThat(logged("event=pci_anchor_rebuilt_detected")).as("the pass saw the graph the failed run rebuilt").isEqualTo(1);
        assertThat(logged(" build=16/200")).as("the rebuild line names the build it records").isEqualTo(1);
        assertThat(fx.reconciler.rebuildJob().status()).as("the anchor records the build it has: nothing left").containsEntry("state", "done")
            .containsEntry("found", 0);
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(fx.anchor().priorBuild()).isNull();
        assertThat(fx.sweep.refresh()).isTrue();
        assertThat(takenAsAnArm(fx)).as("the gate opens without another request").isTrue();
        assertThat(calls[0]).as("no second rebuild").isEqualTo(1);
    }

    /**
     * The residual the docs name (reviewer N4): the job's ALTER succeeds, its REINDEX fails and keeps the old graph (the options read 16/200, the
     * graph is the 32/200 one, the anchor says 32/200), then the engine's own REINDEX runs before the next request (a bulk delete here). That
     * REINDEX builds at the options the index has now, 16/200, and its anchor carries the build the previous anchor recorded: 32/200. So the
     * index stays out of partitioned search, and the log line that said the options may already read 16/200 was true. The next request lists
     * it by the anchor, rebuilds it and the search takes it.
     */
    @Test
    void anEngineReindexAfterAFailedRebuild_keepsTheOldBuildInTheAnchor_untilTheNextRequestRebuildsIt() throws Exception {
        var fx = new Fixture("rb-engine");
        fx.buildIndex(32, 200);
        adopt(fx);
        fx.reconciler.remedyRebuilderForTests((pass, leaf, idx, params) -> {
            try {
                fx.alterOptions(params.m(), params.efConstruction());   // the ALTER ran ...
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
            return PciBuilderSession.DdlOutcome.FAILED;   // ... and the REINDEX failed, keeping the old graph
        });

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();
        assertThat(entries(fx.reconciler.rebuildJob().status()).get(0)).containsEntry("outcome", "failed:failed");
        assertThat(optionSet(fx.reloptions())).as("the options changed and the graph did not").contains("m=16", "ef_construction=200");
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(logged("event=pci_anchor_rebuilt_detected")).as("no new graph yet: nothing to detect").isZero();
        assertThat(logged("if the failure came after ALTER INDEX")).isEqualTo(1);

        fx.deleteDocuments(ROWS / 5);   // past the bulk-delete fraction: the engine REINDEXes the index itself
        fx.reconciler.reconcileOnce();

        assertThat(logged("trigger=bulk_delete")).as("the engine's own REINDEX ran").isGreaterThanOrEqualTo(1);
        assertThat(optionSet(fx.reloptions())).contains("m=16", "ef_construction=200");
        assertThat(fx.anchor().buildParams()).as("the engine's anchor carries the build the previous one recorded")
            .isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(logged("event=pci_anchor_rebuilt_detected")).as("the engine wrote this anchor itself").isZero();
        assertThat(fx.sweep.refresh()).isTrue();
        assertThat(takenAsAnArm(fx)).as("so the index stays out of partitioned search").isFalse();

        var rebuilds = script(fx, false);
        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        assertThat(entries(fx.reconciler.rebuildJob().status()).get(0)).containsEntry("from", "32/200").containsEntry("outcome", "rebuilt");
        assertThat(rebuilds.calls).isEqualTo(1);
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(fx.sweep.refresh()).isTrue();
        assertThat(takenAsAnArm(fx)).as("the next request brings it in").isTrue();
    }

    /**
     * An index rebuilt by someone else (a REINDEX that keeps its 32/200) is anchored afresh in the pass that sees it, after that pass's look:
     * a request that runs in the same pass still lists it and rebuilds it, rather than reporting found 0 while the gate leaves it out.
     */
    @Test
    void aGateFailingIndexRebuiltByHand_isListedByTheRequestInThePassThatSeesIt() throws Exception {
        var fx = new Fixture("rb-hand");
        var rebuilds = script(fx, false);
        fx.buildIndex(32, 200);
        adopt(fx);
        assertThat(fx.handReindex()).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        assertThat(optionSet(fx.reloptions())).contains("m=32", "ef_construction=200");

        fx.reconciler.rebuildJob().request(false);
        fx.reconciler.reconcileOnce();

        assertThat(logged("event=pci_anchor_rebuilt_detected")).isEqualTo(1);
        assertThat(logged(" build=32/200")).as("the rebuild line names the build it records").isEqualTo(1);
        var status = fx.reconciler.rebuildJob().status();
        assertThat(status).containsEntry("state", "done").containsEntry("found", 1).containsEntry("rebuilt", 1).containsEntry("failed", 0);
        assertThat(entries(status).get(0)).containsEntry("from", "32/200").containsEntry("outcome", "rebuilt");
        assertThat(rebuilds.calls).isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).contains("m=16", "ef_construction=200");
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(fx.sweep.refresh()).isTrue();
        assertThat(takenAsAnArm(fx)).isTrue();
    }

    private static PciReindexState.Look lookOf(Fixture fx) {
        var reading = new PciReconciler.IndexReading(fx.anchor(), 1000, ROWS, 0, fx.clock.instant());
        return new PciReindexState.Look(fx.pciLeaf(), DIM, Map.of(fx.index, reading));
    }

    /**
     * The job judges an index on the anchor the engine holds now, not the one the pass looked at (reviewer F2): a red-canary remedy that rebuilt
     * it at 16/400 earlier in the pass is left alone, never downgraded to 16/200, and an anchor that starts to pass between the listing and the
     * rebuild is skipped with the reason.
     */
    @Test
    void anIndexAnEarlierStepOfThePassRebuiltAt16x400_isNeverDowngraded() throws Exception {
        var fx = new Fixture("rb-remedy");
        fx.buildIndex(32, 200);
        adopt(fx);
        var look = lookOf(fx);
        var current = new java.util.concurrent.atomic.AtomicReference<>(PciRedRemedy.stamped(fx.anchor(), new PciCatalog.BuildParams(16, 400)));
        int[] calls = {0};
        PciReindexPhase.RemedyMarks marks = new PciReindexPhase.RemedyMarks() {
            @Override public PciCatalog.Anchor anchor(PciCatalog.Leaf leaf, String index) {
                return current.get();
            }

            @Override public boolean unfixed(PciBuilderSession.Pass pass, PciCatalog.Leaf leaf, PciCatalog.Index index, java.time.Instant at,
                                             List<String> queries, String reason) {
                return false;
            }

            @Override public void noteBuild(PciCatalog.Leaf leaf, String index, PciCatalog.BuildParams params, PciCatalog.BuildParams prior) { }

            @Override public boolean route(PciBuilderSession.Pass pass, PciCatalog.Leaf leaf, PciCatalog.Index index, java.time.Instant at, int maxRows) {
                return false;
            }
        };
        var phase = new PciReindexPhase(new PciReindexState(), null, fx.clock, (pass, l, dim, build, afterReindex) -> true,
            (pass, l, idx, at, ring) -> false, marks);
        phase.rebuilderForTests((pass, l, idx, params) -> {
            calls[0]++;
            return PciBuilderSession.DdlOutcome.DONE;
        });

        phase.rebuildJob().request(false);
        try (var pass = fx.openPass()) {
            phase.runRebuildJob(pass, List.of(look), java.util.Set.of(), 0);
        }
        assertThat(phase.rebuildJob().status()).as("the look says 32/200, the engine's anchor says 16/400: nothing to do").containsEntry("found", 0)
            .containsEntry("state", "done");
        assertThat(calls[0]).isZero();

        // listed as failing, then an earlier step of the same run makes it pass
        var reads = new int[] {0};
        PciReindexPhase.RemedyMarks flipping = new PciReindexPhase.RemedyMarks() {
            @Override public PciCatalog.Anchor anchor(PciCatalog.Leaf leaf, String index) {
                return reads[0]++ == 0 ? fx.anchor() : current.get();   // the listing reads the failing one, the rebuild the fresh one
            }

            @Override public boolean unfixed(PciBuilderSession.Pass pass, PciCatalog.Leaf leaf, PciCatalog.Index index, java.time.Instant at,
                                             List<String> queries, String reason) {
                return false;
            }

            @Override public void noteBuild(PciCatalog.Leaf leaf, String index, PciCatalog.BuildParams params, PciCatalog.BuildParams prior) { }

            @Override public boolean route(PciBuilderSession.Pass pass, PciCatalog.Leaf leaf, PciCatalog.Index index, java.time.Instant at, int maxRows) {
                return false;
            }
        };
        var phase2 = new PciReindexPhase(new PciReindexState(), null, fx.clock, (pass, l, dim, build, afterReindex) -> true,
            (pass, l, idx, at, ring) -> false, flipping);
        phase2.rebuilderForTests((pass, l, idx, params) -> {
            calls[0]++;
            return PciBuilderSession.DdlOutcome.DONE;
        });
        phase2.rebuildJob().request(false);
        try (var pass = fx.openPass()) {
            phase2.runRebuildJob(pass, List.of(look), java.util.Set.of(), 0);
        }
        assertThat(entries(phase2.rebuildJob().status())).hasSize(1);
        assertThat(entries(phase2.rebuildJob().status()).get(0)).containsEntry("outcome", "skipped:passes_gate").containsEntry("from", "16/400");
        assertThat(calls[0]).as("the rebuilder was never called").isZero();
        assertThat(optionSet(fx.reloptions())).as("and the index was not touched").contains("m=32");
    }

    /**
     * A rebuild whose fresh anchor was not written is retried by the job itself, so it does not wait on the reindex phase (reviewer F7). The
     * first write fails, the end-of-run retry lands, and the entry reads rebuilt.
     */
    @Test
    void anAnchorTheJobsRebuildOwes_isWrittenByTheJobItself() throws Exception {
        var fx = new Fixture("rb-owed");
        fx.buildIndex(32, 200);
        adopt(fx);
        var look = lookOf(fx);
        int[] writes = {0};
        var state = new PciReindexState();
        var phase = new PciReindexPhase(state, null, fx.clock, (pass, l, dim, build, afterReindex) -> ++writes[0] > 1);
        phase.rebuilderForTests((pass, l, idx, params) -> PciBuilderSession.DdlOutcome.DONE);   // no DDL: this pins the job's anchor handling

        phase.rebuildJob().request(false);
        try (var pass = fx.openPass()) {
            phase.runRebuildJob(pass, List.of(look), java.util.Set.of(), 0);
        }

        assertThat(phase.rebuildJob().status()).containsEntry("state", "done").containsEntry("rebuilt", 1);
        assertThat(entries(phase.rebuildJob().status()).get(0)).containsEntry("outcome", "rebuilt");
        assertThat(writes[0]).as("the write at the rebuild, then the job's own retry").isEqualTo(2);
        assertThat(state.owedAnchors()).as("no longer owed").isEmpty();
    }
}
