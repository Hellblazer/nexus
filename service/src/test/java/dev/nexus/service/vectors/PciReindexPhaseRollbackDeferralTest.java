// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciCanary.Result;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciCatalog.Index;
import dev.nexus.service.vectors.PciCatalog.Leaf;
import dev.nexus.service.vectors.PciReconcilePlanner.Trigger;
import dev.nexus.service.vectors.PciReconciler.IndexReading;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Choice;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Remedy;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Review I1 (nexus-p2m1x.35): a rollback retry of an id index the pass read no registry label for is deferred, and the deferral counts as
 * the remedy's attempt, so {@link PciReindexPolicy#rollbackOwed} waits its day instead of firing (and taking one of the pass's REINDEX
 * slots) every pass. No database: the deferral returns before the pass is used, and the trigger reads only the state and the policy.
 */
class PciReindexPhaseRollbackDeferralTest {

    static final Instant NOW = Instant.parse("2026-12-06T00:00:00Z");
    static final long ID = 7L;
    static final String NAME = PciCatalog.indexNameById("m", "t", ID);
    static final Index IDX = Index.byId(NAME, true, ID, null);
    static final Leaf LEAF = new Leaf("nexus", "chunks_x", "m", "t", List.of(IDX));

    @AfterEach
    void resetPolicy() {
        PciRedRemedyPolicy.resetForTests();
    }

    /** The canary reads the rebuilt index unused: the rollback did not land. */
    static final Function<String, Result> UNUSED = n -> new Result(new PciCanary.Target("nexus.chunks_x", "t", "m", "c", NAME, ID), "daily",
        State.UNMEASURED, PciCanary.INDEX_NOT_USED, 10, null, null, 0, NOW, null, "top=\"Seq Scan\"");

    static PciReindexPolicy.Candidate candidate(PciReindexState state, PciCatalog.Anchor anchor, Instant now) {
        var look = new PciReindexState.Look(LEAF, 1024, Map.of(NAME, new IndexReading(anchor, 8_000_000, 1000, 0, now)));
        List<PciReindexPolicy.Candidate> out = state.candidates(List.of(look), Set.of(), Set.of(NAME), UNUSED, now, new HashMap<>());
        assertThat(out).hasSize(1);
        return out.get(0);
    }

    @Test
    void aRollbackRetry_withNoLabelRead_isDeferred_andTheTriggerWaitsADayBeforeItFiresAgain() {
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.REBUILD));
        var rebuilt = new PciCatalog.Anchor(NOW.minus(Duration.ofDays(2)), 1000, 8_000_000, PciCatalog.ORIGIN_BUILT)
            .withBuildParams(PciRedRemedyPolicy.current().rebuildAt());
        var state = new PciReindexState();
        var phase = new PciReindexPhase(state, null, Clock.fixed(NOW, ZoneOffset.UTC), (pass, leaf, dim, build, after) -> {
            throw new AssertionError("a deferred rollback writes no anchor");
        });

        assertThat(PciReindexPolicy.trigger(candidate(state, rebuilt, NOW), NOW)).as("the rollback is owed").contains(Trigger.REBUILD_ROLLBACK);
        var reindex = new PciReconcilePlanner.Reindex(NAME, PciReindexState.collectionLabel(IDX), Trigger.REBUILD_ROLLBACK, 8_000_000);
        var subject = new PciReindexState.Subject(LEAF, 1024, IDX, new IndexReading(rebuilt, 8_000_000, 1000, 0, NOW));
        assertThat(phase.reindexOne(null, subject, reindex, Map.of())).as("no label read for the id: deferred, nothing ran").isFalse();

        Instant nextPass = NOW.plus(Duration.ofMinutes(1));
        assertThat(PciReindexPolicy.trigger(candidate(state, rebuilt, nextPass), nextPass))
            .as("the next pass does not fire it again: the deferral was the remedy's attempt").isEmpty();
        Instant dayOn = NOW.plus(Duration.ofHours(25));
        assertThat(PciReindexPolicy.trigger(candidate(state, rebuilt, dayOn), dayOn)).as("a day on it is owed again")
            .contains(Trigger.REBUILD_ROLLBACK);
    }
}
