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
}
