// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciReconciler.PassReport;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Duration;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 Phase 1 Step 2 (nexus-w47y6.13): the required-set snapshot a reconciler pass publishes per leaf, and the read half that
 * serves it on another engine (Technical Design, Leaf gate). The pass runs against a real PostgreSQL in production's shape (the
 * fixtures of {@link PciIdIndexSupport}); the "other engine" is a second {@link PciIndexSweep} over the same database with a clock
 * of its own, which can only know what the catalog row says.
 *
 * <p>Fails against develop on purpose: no pass publishes a snapshot and {@link PciIndexSet#requiredSet} answers empty until Step 3
 * (nexus-w47y6.14), so each test fails at its first present-snapshot assertion.
 *
 * <p>Pinned rules: nexus-w47y6.8 (the row survives a restart, no_snapshot is only a never-computed leaf, a row older than its age
 * bound reads as absent), nexus-w47y6.9 (published at the pass's end, after its builds, and listing every qualifier whether or not its
 * build landed: a member with no valid index keeps the gate shut until a later pass builds it), nexus-w47y6.11 (the id-half
 * candidates). A test that pins one is revised if that residual is re-ruled.
 */
@Tag("integration")
class PciLeafRequiredSetSnapshotIntegrationTest extends PciIdIndexSupport {

    /** The sweep period of {@link #settings}: 600 s. The snapshot's age bound is 3 periods plus the catalog read bound (nexus-w47y6.8). */
    private static final Duration PERIOD = Duration.ofSeconds(600);

    private PciReconciler reconcilerAt(PciSettings s, Clock clock) {
        return reconcilerWith(s, clock, PciIndexSweep.create(svcDs, s));
    }

    /** A reconciler over {@code sweep}, the one the test then reads: the engine's own read half, which the pass refreshes. */
    private PciReconciler reconcilerWith(PciSettings s, Clock clock, PciIndexSweep sweep) {
        var builder = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, s);
        var r = new PciReconciler(catalog, builder, sweep, s, clock, PciReconciler.SET_LOCAL_TENANT,
            PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60));
        r.idBuildGate(() -> gate2);
        r.retireNameIndexesWhen(() -> gate3);
        r.buildIdIndexesFirstWhen(() -> pciOffLatch);
        r.idReadersPresent(() -> readers);
        return r;
    }

    /** Another engine: its own sweep over the same database, reading the catalog through the production reader, on a clock of its own. */
    private PciIndexSweep otherEngine(PciSettings s, Clock clock) {
        return new PciIndexSweep(() -> catalog.read(), s, clock, catalog.readBound());
    }

    private Duration ageBound() {
        return PERIOD.multipliedBy(3).plus(catalog.readBound());
    }

    private void setLifecycle(String tenant, String collection, String state) throws Exception {
        asSuperuser(su -> su.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, state)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(collection)).execute());
    }

    /**
     * Technical Design, Leaf gate: the pass publishes, per leaf, the qualifying set, the qualifying count and the cap, and the read half
     * on another engine reads them back. nexus-w47y6.9 and Test Plan 9: a collection that reaches B is built in that pass and the
     * snapshot published at the pass's end lists it. The order is pinned by {@link #theSnapshotIsPublishedAtThePassesEnd_notBeforeItsBuilds}
     * and the no-slot member by {@link #aLeafPastItsCap_publishesTheWholeQualifyingCount_andTheCap}; this test reads the end state.
     */
    @Test
    void thePassPublishesTheRequiredSet_atItsEnd_andAnotherEngineReadsItBack() throws Exception {
        String tenant = newTenant("snap");
        long a = collection(tenant, name("a"), B + 100);
        long b = collection(tenant, name("b"), B + 100);
        collection(tenant, name("small"), 10);
        gate2 = true;
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        PciSettings s = settings(16);

        var report = reconcilerAt(s, clock).reconcileOnce();

        assertThat(report.ranToEnd()).as("the pass ran to its end").isTrue();
        assertThat(validIdIndexed(tenant)).as("non-vacuity: both were built in this very pass").containsExactlyInAnyOrder(a, b);
        PciIndexSweep other = otherEngine(s, clock);
        assertThat(other.refresh()).isTrue();
        assertThat(other.hasValidIdIndex(M384, tenant, a)).isTrue();
        var set = other.requiredSet(M384, tenant);
        assertThat(set).as("the pass published a snapshot for this leaf").isPresent();
        assertThat(set.get().collectionIds()).as("the pass's own builds are in the set; the small collection is not")
            .containsExactlyInAnyOrder(a, b);
        assertThat(set.get().qualifyingCount()).isEqualTo(2);
        assertThat(set.get().cap()).isEqualTo(16);
        assertThat(set.get().computedAt()).as("the pass's clock reading, not the database's").isEqualTo(clock.instant());
    }

    /** nexus-w47y6.11: only the id-half candidates are required: a quarantined collection and one below B are not. */
    @Test
    void theSnapshotHoldsTheIdHalfCandidates_notTheNameHalfRule() throws Exception {
        String tenant = newTenant("idhalf");
        long live = collection(tenant, name("live"), B + 50);
        long quarantined = collection(tenant, name("quar"), B + 50);
        collection(tenant, name("tiny"), B - 1);
        setLifecycle(tenant, name("quar"), "quarantine");
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();

        reconcilerAt(s, clock).reconcileOnce();

        PciIndexSweep other = otherEngine(s, clock);
        other.refresh();
        var set = other.requiredSet(M384, tenant);
        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactly(live);
        assertThat(set.get().collectionIds()).doesNotContain(quarantined);
    }

    /** nexus-w47y6.11 and the cap: past the per-leaf cap the snapshot carries the whole qualifying count and the cap, so the gate reads over_cap. */
    @Test
    void aLeafPastItsCap_publishesTheWholeQualifyingCount_andTheCap() throws Exception {
        String tenant = newTenant("cap");
        long c1 = collection(tenant, name("c1"), B + 10);
        long c2 = collection(tenant, name("c2"), B + 20);
        long c3 = collection(tenant, name("c3"), B + 30);
        gate2 = true;
        PciSettings s = settings(2);
        var clock = new PciReconcilerIntegrationTest.MutableClock();

        reconcilerAt(s, clock).reconcileOnce();

        PciIndexSweep other = otherEngine(s, clock);
        other.refresh();
        Set<Long> built = validIdIndexed(tenant);
        Set<Long> noSlot = new HashSet<>(Set.of(c1, c2, c3));
        noSlot.removeAll(built);
        assertThat(built).as("non-vacuity: the cap's worth of id indexes was built in this pass").hasSize(2);
        assertThat(noSlot).as("the one qualifier that won no slot").hasSize(1);
        assertThat(other.hasValidIdIndex(M384, tenant, noSlot.iterator().next()))
            .as("a member that won no slot has no valid id index on the other engine either").isFalse();
        var set = other.requiredSet(M384, tenant);
        assertThat(set).isPresent();
        assertThat(set.get().qualifyingCount()).as("three qualify, whatever the cap built").isEqualTo(3);
        assertThat(set.get().cap()).isEqualTo(2);
    }

    private boolean builderRunningCreateIndex() {
        try {
            return asSuperuser(su -> su.fetchExists(DSL.selectOne()
                .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                .where(DSL.field(DSL.name("application_name"), String.class)
                    .eq(PciBuilderSession.builderApplicationName(NONCE)))
                .and(DSL.field(DSL.name("state"), String.class).eq("active"))
                .and(DSL.field(DSL.name("query"), String.class).likeIgnoreCase("CREATE INDEX%"))));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * nexus-w47y6.9, the order: the snapshot is published at the pass's end, after its builds. A build held open on the tenant's leaf
     * (a concurrent write holds {@code CREATE INDEX CONCURRENTLY}) is the pass part-way through its builds: the catalog row must not
     * be there yet, for the other engine's read or for anyone's. Once the pass ends the row is there and lists the collection. A pass
     * that published first would show the row mid-build, and the gate would be open on a member whose index is still being made.
     */
    @Test
    void theSnapshotIsPublishedAtThePassesEnd_notBeforeItsBuilds() throws Exception {
        String tenant = newTenant("order");
        long a = collection(tenant, name("a"), B + 100);
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        PciReconciler r = reconcilerAt(s, clock);
        r.reconcileOnce();   // gate 2 is false: the name index is built and no snapshot is published (see beforeGate2 below)
        gate2 = true;
        PciIndexSweep other = otherEngine(s, clock);
        PassReport ended;

        try (HeldWrite held = new HeldWrite(tenant)) {
            CompletableFuture<PassReport> pass = CompletableFuture.supplyAsync(r::reconcileOnce, async);
            await(this::builderRunningCreateIndex, "the id build's CREATE INDEX CONCURRENTLY");
            other.refresh();

            assertThat(pass).as("non-vacuity: the pass is part-way through its build").isNotDone();
            assertThat(validIdIndexed(tenant)).as("the build has not landed").isEmpty();
            assertThat(other.requiredSet(M384, tenant)).as("nothing is published before the pass's builds are done").isEmpty();

            held.close();
            ended = pass.get(60, TimeUnit.SECONDS);
        }

        assertThat(ended.ranToEnd()).isTrue();
        assertThat(validIdIndexed(tenant)).containsExactly(a);
        other.refresh();
        assertThat(other.requiredSet(M384, tenant)).as("published once the pass is over").isPresent();
        assertThat(other.requiredSet(M384, tenant).get().collectionIds()).containsExactly(a);
    }

    /** nexus-w47y6.8: the snapshot is a catalog row, so an engine that boots after the pass has it on its first read. */
    @Test
    void aFreshlyBootedEngine_readsTheSnapshotOnItsFirstRead() throws Exception {
        String tenant = newTenant("boot");
        long a = collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, clock).reconcileOnce();

        PciIndexSweep booted = otherEngine(s, clock);
        assertThat(booted.requiredSet(M384, tenant)).as("before its first read it knows nothing").isEmpty();
        booted.refresh();

        assertThat(booted.requiredSet(M384, tenant)).isPresent();
        assertThat(booted.requiredSet(M384, tenant).get().collectionIds()).containsExactly(a);
    }

    /** nexus-w47y6.8: no_snapshot is only a leaf no pass has computed yet; a leaf created after the last pass has none. */
    @Test
    void aLeafNoPassHasComputed_hasNoSnapshot() throws Exception {
        String done = newTenant("done");
        collection(done, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, clock).reconcileOnce();
        String fresh = newTenant("fresh");
        collection(fresh, name("z"), B + 10);

        PciIndexSweep other = otherEngine(s, clock);
        other.refresh();

        assertThat(other.requiredSet(M384, done)).as("non-vacuity: the computed leaf has one").isPresent();
        assertThat(other.requiredSet(M384, fresh)).as("never computed").isEmpty();
    }

    /**
     * nexus-w47y6.8: the row has a timestamp and expires like the index set, at 3 periods plus the read bound. The other engine's
     * own read is fresh at every step (it refreshes at its own clock); only the row's age changes.
     */
    @Test
    void aSnapshotOlderThanItsAgeBound_readsAsAbsent() throws Exception {
        String tenant = newTenant("age");
        collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var passClock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, passClock).reconcileOnce();
        var otherClock = new PciReconcilerIntegrationTest.MutableClock();
        PciIndexSweep other = otherEngine(s, otherClock);

        otherClock.advance(ageBound().minusSeconds(1));
        other.refresh();
        assertThat(other.requiredSet(M384, tenant)).as("one second inside the bound").isPresent();

        otherClock.advance(Duration.ofSeconds(2));
        other.refresh();
        assertThat(other.hasValidIdIndex(M384, tenant, idOf(tenant, name("a"))))
            .as("the engine's own read is fresh, so the index set still answers").isTrue();
        assertThat(other.requiredSet(M384, tenant)).as("one second past the bound: the row reads as absent").isEmpty();
    }

    /** Each pass replaces the leaf's snapshot: a collection that crosses B later is in the next one, with the next pass's time. */
    @Test
    void aLaterPassReplacesTheSnapshot() throws Exception {
        String tenant = newTenant("replace");
        long a = collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, clock).reconcileOnce();
        long b = collection(tenant, name("b"), B + 10);
        clock.advance(PERIOD);

        reconcilerAt(s, clock).reconcileOnce();

        PciIndexSweep other = otherEngine(s, clock);
        other.refresh();
        var set = other.requiredSet(M384, tenant);
        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactlyInAnyOrder(a, b);
        assertThat(set.get().computedAt()).isEqualTo(clock.instant());
    }

    /**
     * nexus-w47y6.11 (inferred, revise if re-ruled): the id half waits for gate 2, so a pass before it publishes nothing. The second
     * pass, with gate 2 held, is the non-vacuity control: the same leaf then has a snapshot.
     */
    @Test
    void beforeGate2_aPassPublishesNoSnapshot_afterIt_itDoes() throws Exception {
        String tenant = newTenant("nogate2");
        long a = collection(tenant, name("a"), B + 10);
        gate2 = false;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        var report = reconcilerAt(s, clock).reconcileOnce();
        assertThat(report.ranToEnd()).isTrue();
        PciIndexSweep other = otherEngine(s, clock);
        other.refresh();
        assertThat(other.requiredSet(M384, tenant)).isEmpty();

        gate2 = true;
        clock.advance(PERIOD);
        reconcilerAt(s, clock).reconcileOnce();
        other.refresh();

        assertThat(other.requiredSet(M384, tenant)).isPresent();
        assertThat(other.requiredSet(M384, tenant).get().collectionIds()).containsExactly(a);
    }

    /**
     * nexus-w47y6.9: the engine that publishes serves its own snapshot at the pass's end, not at its sweep's next tick. The sweep read at
     * boot found no row; the pass then builds and publishes. Without a refresh after the publish the planner's in-memory set stays at
     * no_snapshot for up to a sweep period (the 18 no_snapshot decisions of the chas shakedown). The sweep is never refreshed by the test
     * after the pass, and its clock does not move, so only the pass can have updated it.
     */
    @Test
    void thePassRefreshesItsOwnSweepAfterPublishing_soTheSnapshotIsServedAtOnce() throws Exception {
        String tenant = newTenant("ownsweep");
        long a = collection(tenant, name("a"), B + 100);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        PciIndexSweep own = otherEngine(s, clock);
        assertThat(own.refresh()).as("the boot read").isTrue();
        assertThat(own.requiredSet(M384, tenant)).as("the boot read found no snapshot").isEmpty();

        var report = reconcilerWith(s, clock, own).reconcileOnce();

        assertThat(report.ranToEnd()).isTrue();
        assertThat(validIdIndexed(tenant)).as("non-vacuity: the pass built the index and so published a member").containsExactly(a);
        var set = own.requiredSet(M384, tenant);
        assertThat(set).as("the planner's set already holds the snapshot the pass published, with no read after it").isPresent();
        assertThat(set.get().collectionIds()).containsExactly(a);
        assertThat(set.get().computedAt()).isEqualTo(clock.instant());
    }
}
