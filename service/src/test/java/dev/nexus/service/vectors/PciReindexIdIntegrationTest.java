// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciReindexIntegrationTest.ScriptedCanary;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.vectors.PciReindexIntegrationTest.ADMIN_PASS;
import static dev.nexus.service.vectors.PciReindexIntegrationTest.ADMIN_ROLE;
import static dev.nexus.service.vectors.PciReindexIntegrationTest.M384;
import static dev.nexus.service.vectors.PciReindexIntegrationTest.NONCE;
import static dev.nexus.service.vectors.PciReindexIntegrationTest.ON;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * The REINDEX of an id-predicate index (RDR-229 P3.4, P4.0 stage B) through {@link PciReindexPhase}, on a real Postgres. An id index's
 * REINDEX names its collection {@code "#id:<id>"} ({@link PciReindexState#collectionLabel}), a state key and not a registry label: the
 * canary's target is named by the label the pass read for the id, the red marker gets the index itself, and the fresh anchor is written
 * by the id. Its fixture is {@link PciReindexIntegrationTest}'s, held as a field (that class is at its size cap).
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@NoRedRemedy
class PciReindexIdIntegrationTest {

    final PciReindexIntegrationTest fx = new PciReindexIntegrationTest();

    @BeforeAll
    void startAll() throws Exception {
        fx.startAll();
    }

    @AfterAll
    void stopAll() {
        fx.stopAll();
    }

    @BeforeEach
    void captureLogs() {
        fx.captureLogs();
    }

    @AfterEach
    void removeTenants() throws Exception {
        fx.removeTenants();
    }

    /** A latched store's id index on a fresh tenant: the tenant, the collection's label, its id and the index as the snapshot reads it. */
    private record IdFixture(String tenant, String coll, long id, PciCatalog.Leaf leaf, PciCatalog.Index idx) {
        Map<String, String> labels() {
            return Map.of(PciCatalog.idKey(M384, tenant, id), coll);
        }

        PciReconcilePlanner.Reindex reindex(PciReconcilePlanner.Trigger trigger) {
            // as the reconciler makes it: the REINDEX names an id index's collection by its state key
            return new PciReconcilePlanner.Reindex(idx.name(), PciReindexState.collectionLabel(idx), trigger, 1000);
        }

        PciReindexState.Subject subject() {
            return new PciReindexState.Subject(leaf, 384, idx, new PciReconciler.IndexReading(null, 1000, 300, 0, Instant.now()));
        }
    }

    private IdFixture idIndex(String tag) throws Exception {
        String tenant = fx.newTenant(tag);
        String coll = PciReindexIntegrationTest.name(tag);
        fx.collection(tenant, coll, 300);
        long id = fx.asSuperuser(su -> CollectionIds.require(su, tenant, coll));
        try (var pass = new PciBuilderSession(fx.pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open()) {
            assertThat(pass.buildById(fx.leaf(tenant), 384, id)).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        PciCatalog.Leaf leaf = fx.leaf(tenant);
        var idx = leaf.indexes().stream().filter(i -> i.idParsed() && i.valid()).findFirst().orElseThrow();
        return new IdFixture(tenant, coll, id, leaf, idx);
    }

    private PciBuilderSession.Pass open() {
        return new PciBuilderSession(fx.pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open();
    }

    /** RDR-229 P3.4 (critic S2): an id index's REINDEX is re-measured with an id target once the canary follows the latch (not before); a still-red one is reported and marked. */
    @Test
    @Timeout(value = 300, unit = TimeUnit.SECONDS)
    void anIdIndexReindex_isReMeasuredWithAnIdTarget_onceTheCanaryFollowsTheLatch_andAStillRedOneIsReportedAndMarked() throws Exception {
        IdFixture f = idIndex("idremeasure");
        var canary = new ScriptedCanary();
        canary.state = State.RED;
        var schedule = new PciCanarySchedule(canary, Clock.systemUTC(), System::nanoTime);
        schedule.remeasure(new PciCanary.Target(PciReconciler.leafId(f.leaf()), f.tenant(), M384, f.coll(), f.idx().name(), f.id()), null);
        var reindex = f.reindex(PciReconcilePlanner.Trigger.RED_CANARY);
        List<Long> marked = new ArrayList<>();
        PciReindexPhase.RedMarker marker = (pass, l, index, at, queries) -> marked.add(index.collectionId());
        int before = canary.remeasuredTargets.size();

        // control: before the latch (the canary does not measure id indexes) the REINDEX is not re-measured
        var phase = new PciReindexPhase(new PciReindexState(), schedule, Clock.systemUTC(), (pass, l, dim, build, after) -> true, marker);
        phase.idCanaryWhen(() -> false);
        try (PciBuilderSession.Pass pass = open()) {
            assertThat(phase.reindexOne(pass, f.subject(), reindex, f.labels())).isTrue();
        }
        assertThat(canary.remeasuredTargets).as("not re-measured before the latch").hasSize(before);
        assertThat(marked).isEmpty();

        // latched: re-measured with the id target; still red, so reported and marked
        long reported = fx.logged("event=pci_red_after_reindex");
        phase.idCanaryWhen(() -> true);
        try (PciBuilderSession.Pass pass = open()) {
            assertThat(phase.reindexOne(pass, f.subject(), reindex, f.labels())).isTrue();
        }
        assertThat(canary.remeasuredTargets).hasSize(before + 1);
        assertThat(canary.remeasuredTargets.get(before)).as("an id target on the id index, named by the id's label, not the #id: key")
            .extracting(PciCanary.Target::collectionId, PciCanary.Target::index, PciCanary.Target::collection)
            .containsExactly(f.id(), f.idx().name(), f.coll());
        assertThat(fx.logged("event=pci_red_after_reindex")).as("the still-red re-measure of an id index is reported").isEqualTo(reported + 1);
        assertThat(marked).as("and marked red_unfixed, on the id index itself").containsExactly(f.id());
    }

    /** Latched, but the pass read no label for the id: the REINDEX runs; it is not re-measured (no #id: target) and nothing is marked. */
    @Test
    @Timeout(value = 300, unit = TimeUnit.SECONDS)
    void anIdIndexReindex_withNoLabelRead_runs_andIsNotReMeasured_andNothingIsMarked() throws Exception {
        IdFixture f = idIndex("idnolabel");
        var canary = new ScriptedCanary();
        canary.state = State.RED;
        var schedule = new PciCanarySchedule(canary, Clock.systemUTC(), System::nanoTime);
        schedule.remeasure(new PciCanary.Target(PciReconciler.leafId(f.leaf()), f.tenant(), M384, f.coll(), f.idx().name(), f.id()), null);
        int before = canary.remeasuredTargets.size();
        List<Long> marked = new ArrayList<>();
        var phase = new PciReindexPhase(new PciReindexState(), schedule, Clock.systemUTC(), (pass, l, dim, build, after) -> true,
            (pass, l, index, at, queries) -> marked.add(index.collectionId()));
        phase.idCanaryWhen(() -> true);
        long skipped = fx.logged("event=pci_canary_skipped stage=after_reindex");

        try (PciBuilderSession.Pass pass = open()) {
            assertThat(phase.reindexOne(pass, f.subject(), f.reindex(PciReconcilePlanner.Trigger.RED_CANARY), Map.of()))
                .as("the REINDEX itself finished").isTrue();
        }
        assertThat(canary.remeasuredTargets).as("no label: not re-measured").hasSize(before);
        assertThat(marked).as("no re-measure, no red_unfixed").isEmpty();
        assertThat(fx.logged("event=pci_canary_skipped stage=after_reindex")).isEqualTo(skipped + 1);
    }

    /**
     * The fresh anchor after an id index's REINDEX is written by the id through the reconciler's own anchor write, whether or not the
     * pass read a label for the id: the Build carries the id and the label or null, never the {@code #id:} key, and a Build with an id
     * and no label is not read as the leaf's own HNSW index (PciReconciler.writeAnchor's guard).
     */
    @Test
    @Timeout(value = 300, unit = TimeUnit.SECONDS)
    void anIdIndexReindex_writesItsFreshAnchorById_throughTheReconcilersAnchorWrite() throws Exception {
        IdFixture f = idIndex("idanchor");
        assertThat(fx.catalog.read().anchorById(M384, f.tenant(), f.id())).as("no anchor yet: the bare build wrote none").isEmpty();
        PciReconciler reconciler = fx.reconciler(ON, Clock.systemUTC(), new ScriptedCanary());
        var phase = new PciReindexPhase(new PciReindexState(), null, Clock.systemUTC(), reconciler::writeAnchor);

        try (PciBuilderSession.Pass pass = open()) {
            assertThat(phase.reindexOne(pass, f.subject(), f.reindex(PciReconcilePlanner.Trigger.SIZE), Map.of())).isTrue();
        }
        var anchor = fx.catalog.read().anchorById(M384, f.tenant(), f.id());
        assertThat(anchor).as("the REINDEX's fresh anchor, written by the id").isPresent();
        assertThat(anchor.get().rows()).as("counted by the id: the collection's rows").isEqualTo(300);
        assertThat(fx.logged("event=pci_anchor_not_written")).as("written at once, not owed").isZero();
    }
}
