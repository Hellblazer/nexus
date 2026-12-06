// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.reembed;

import static dev.nexus.service.db.ReembedJobRepository.DONE;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.ReembedJobRepository.Job;
import dev.nexus.service.vectors.CollectionSelector;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the unlatched half of the re-embed gate (linda, 2026-12-06): a tombstone whose own name is the OLD label,
 * {@code superseded_by} the live label and {@code superseded_by_id} NULL (a registry row older than the stamp), beside the live pair of a job, on a store whose
 * gate 3 has not latched ({@link ReembedFixture}'s store and services). The danger is a live predicate that is id-only whatever the latch: it would read that
 * tombstone as live, so the target selection would pick it (it is registered with the HIGHEST version, which a live row would win by) and a lookup of the old
 * label would return it as a live collection.
 *
 * <p>The test asserts: the registry reads the tombstone as superseded by the live label (through {@code CatalogRepository.getCollection} and {@code
 * CollectionRegistry.lookup}); {@code CollectionSelector.of} is the name path unlatched; {@code TargetSelection.select} over the tenant's listing picks the
 * live target and not the tombstone; and a job over the live pair, picked up by one tick, finishes, supersedes its source by the live target, and leaves the
 * tombstone superseded by the label it named. What a job started over the tombstone itself does is printed, not asserted (it is not a case this gate pins).
 * On the stage B base it passes: it is the guard the merge needs, not a red.
 */
@Tag("integration")
class Rdr229P40StageBReembedRunnerTombstoneIntegrationTest extends ReembedFixture {

    @BeforeAll
    void liftTheSupersededCheck() {
        // the registry's superseded_by_id CHECK refuses a superseded row with no successor id; the changeset's own rollback is the state an upgraded install has
        su(ctx -> {
            P31CheckReplay.lift(ctx, P31CheckReplay.COLLECTIONS_SUPERSEDED);
            return null;
        });
    }

    @Test
    void theStaleIdTombstoneReadsSuperseded_isNotPickedAsTheTarget_andTheJobOverTheLivePairFinishes() {
        Fx fx = pair("tomb");
        seedDocs(fx, 2, 3);
        String owner = fx.tgt().split("__")[1];
        String tomb = CONTENT_TYPE + "__" + owner + "__" + MINI + "__v2";
        register(fx.tenant(), tomb);
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, fx.tgt())
            .setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.NAME.eq(tomb)).execute());
        List<String> failures = new ArrayList<>();

        // the registry reads the old label as superseded by the live label
        if (!fx.tgt().equals(supersededBy(fx, tomb))) {
            failures.add("the catalog reads the tombstone " + tomb + " as superseded_by '" + supersededBy(fx, tomb) + "', not " + fx.tgt());
        }
        var row = CollectionRegistry.lookup(scope, fx.tenant(), tomb);
        if (!fx.tgt().equals(row.supersededBy())) {
            failures.add("the registry lookup of the old label " + tomb + " reads superseded_by '" + row.supersededBy() + "' (a live row), not " + fx.tgt());
        }
        var selector = CollectionSelector.of(Gate3.never(), scope, fx.tenant(), tomb);
        if (selector.byId() || !selector.names().equals(List.of(tomb))) {
            failures.add("the unlatched selector of " + tomb + " is not the name path: byId " + selector.byId() + " names " + selector.names());
        }

        // the target selection over the tenant's listing: the live target wins, the higher-versioned tombstone does not
        var rows = catalog.listCollections(fx.tenant()).stream().map(TargetSelection.CollectionRow::fromMap).toList();
        var picked = TargetSelection.select(rows, CONTENT_TYPE, owner, MINI);
        if (!(picked instanceof TargetSelection.Live live) || !fx.tgt().equals(live.name())) {
            failures.add("the target selection picked " + picked + ", not the live " + fx.tgt() + " (the tombstone " + tomb + " is v2)");
        }

        // a job over the live pair, picked up by one tick
        int embeddedBefore = tgtEmbed.calls.get();
        Job started = startJob(fx, null, false);
        runner(fx, ONE_DOC_PER_BATCH).tick();
        Job done = job(fx, started.jobId());
        if (!DONE.equals(done.state()) || done.documentsMoved() != 2) {
            failures.add("the job is " + done.state() + " with " + done.documentsMoved() + " of 2 documents moved (failure_reason " + done.failureReason() + ")");
        }
        if (tgtEmbed.calls.get() - embeddedBefore != 6) {
            failures.add("the target embedder was called for " + (tgtEmbed.calls.get() - embeddedBefore) + " chunks, not 6");
        }
        if (!fx.tgt().equals(supersededBy(fx, tomb))) {
            failures.add("after the job the tombstone reads superseded_by '" + supersededBy(fx, tomb) + "', not " + fx.tgt());
        }
        if (!fx.tgt().equals(supersededBy(fx, fx.src())) && catalog.getCollection(fx.tenant(), fx.src()) != null) {
            failures.add("the source was neither superseded by the live target nor deleted: superseded_by '" + supersededBy(fx, fx.src()) + "'");
        }

        // information, not a pin: a job over the tombstone as its source
        String outcome;
        try {
            outcome = "started " + startJob(new Fx(fx.tenant(), fx.tag(), tomb, fx.tgt()), null, false).state();
        } catch (RuntimeException e) {
            outcome = "refused " + e.getClass().getSimpleName() + ": " + e.getMessage();
        }
        System.err.printf("p40b_reembed_tombstone failures=%d job_over_the_tombstone=%s%n", failures.size(), outcome);
        assertThat(failures).as("the re-embed runner beside a stale-id tombstone").isEmpty();
    }
}
