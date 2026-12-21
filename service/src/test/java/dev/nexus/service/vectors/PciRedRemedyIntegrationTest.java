// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Choice;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Remedy;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-enew7 step 2, the remedies other than the rollback (the fixture is {@link PciRedRemedyFixtureSupport}): the fixture's own
 * control, the rebuild at stronger options, the hold, the exact route. {@link PciRedRemedyRollbackIntegrationTest} has the shipped
 * default and the rollback.
 */
@Tag("integration")
class PciRedRemedyIntegrationTest extends PciRedRemedyFixtureSupport {

    // -- the tests -----------------------------------------------------------------------------------------------

    /** The fixture itself: a weak index is red, a stronger one of the same rows is green, and a REINDEX leaves the weak one weak and red. */
    @Test
    void theFixture_aWeakIndexReadsRed_aStrongOneGreen_andTheRedCanaryReindexLeavesTheWeakOneRed_underNoRemedy() throws Exception {
        var fx = new Fixture("fixture");
        fx.buildIndex(16, 64);
        var control = fx.measure();
        assertThat(control.state()).as("control, same rows at production's build: " + PciCanary.line(control)).isEqualTo(State.GREEN);
        fx.dropIndex();

        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        var before = fx.measure();
        assertThat(before.state()).as(PciCanary.line(before)).isEqualTo(State.RED);

        PciRedRemedyPolicy.overrideForTests(NO_REMEDY);   // on purpose: this pins the unremedied path the remedies are measured against
        fx.reindexOnRed();

        assertThat(logged("event=pci_reindex")).as("the REINDEX ran").isPositive();
        var after = fx.latest();
        assertThat(after.state()).as("red after the REINDEX: " + PciCanary.line(after)).isEqualTo(State.RED);
        assertThat(fx.reloptions()).as("a REINDEX keeps the weak options").contains("m=" + WEAK_M);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("recorded red_unfixed, as in step 1").isNotNull();
        assertThat(anchor.redUnfixed().reason()).as("no remedy ran: no reason").isNull();
        // nexus-enew7 step 3: the 6-arg RedMarker path records the recall, remedy none; no remedy ran, so a plain red, not held
        assertThat(anchor.redUnfixed().remedy()).as("no remedy in force").isEqualTo("none");
        assertThat(anchor.redUnfixed().recall()).as("the mean recall of the re-measure that held it").isNotNull()
            .isEqualTo(after.meanRecall(), org.assertj.core.data.Offset.offset(1e-6));
        var canary = fx.reconciler.maintenance().canary();
        assertThat(canary.red()).isEqualTo(1);
        assertThat(canary.held()).as("a remedy did not run: not held").isZero();
        assertThat(canary.indexes().get(0).held()).isNull();
        assertThat(anchor.buildParams()).as("default mode: an adopted index at other options is recorded as it always was").isNull();
        assertThat(anchor.exactRoute()).isNull();
        assertThat(logged("pci_red_remedied")).isZero();

        long reindexes = fx.reconciler.reindexes();
        fx.dayOn();
        assertThat(fx.reconciler.reindexes()).as("the red_unfixed holds: the next day does not REINDEX it again").isEqualTo(reindexes);
    }

    /** Remedy A: the red index is rebuilt at stronger options, they are recorded in the anchor, and the canary goes green. */
    @Test
    void remedyRebuild_rebuildsAtStrongerOptions_recordsThemInTheAnchor_andTheCanaryGoesGreen() throws Exception {
        var fx = new Fixture("rebuild");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.reindexOnRed();

        var after = fx.latest();
        assertThat(after.state()).as(PciCanary.line(after)).isEqualTo(State.GREEN);
        assertThat(fx.reloptions()).contains("m=16").contains("ef_construction=150");
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("a fixed index is not red_unfixed").isNull();
        assertThat(anchor.buildParams()).isEqualTo(STRONG);
        assertThat(anchor.origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
        assertThat(fx.reconciler.reindexes()).as("the counter includes the remedy's rebuild: the red-canary REINDEX plus the rebuild").isEqualTo(2);
        assertThat(fx.reconciler.maintenance().reindexes()).isEqualTo(2);
        assertThat(fx.reconciler.maintenance().lastReindexAt()).isEqualTo(fx.clock.instant());
        assertThat(fx.servedRecall(40)).as("serving recall over the ring").isGreaterThanOrEqualTo(0.99);

        // the next day's passes leave it alone: it is green, and a green index is not rebuilt again
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
    }

    /**
     * Remedy A that cannot help: the rebuild runs at options that still read red (the seam below stands for a policy target that does
     * not cure; the policy itself refuses a target at or below the defaults) and the index is recorded unfixable, with the reason.
     */
    @Test
    void remedyRebuild_thatLeavesItRed_recordsTheIndexUnfixable_withAReason_andDoesNotRebuildAgain() throws Exception {
        var fx = new Fixture("exhausted");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> {
            calls[0]++;
            return pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M + 1, 2 * (WEAK_M + 1)));
        });
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var after = fx.latest();
        assertThat(after.state()).as(PciCanary.line(after)).isEqualTo(State.RED);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("rebuild_exhausted m=16 ef_construction=150");
        assertThat(fx.reloptions()).contains("m=" + (WEAK_M + 1));
        assertThat(calls[0]).isEqualTo(1);

        // the hold of step 1 keeps it from being rebuilt every day: the same index, the same red queries
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).as("no second rebuild while the hold stands").isEqualTo(1);
    }

    /**
     * nexus-enew7 step 3 (Sam, 2026-12-12: "A, show it as its own state"): the index the remedy could not lift reports held, with
     * the canary's mean recall at the hold, the remedy that ran and when; the 0.99 line is unchanged (its canary state reads red),
     * and the status counts it as held (a subset of red). The anchor's comment carries the two new fields.
     */
    @Test
    void aHeldIndex_reportsHeldNotPlainRed_withTheRecallTheRemedyAndWhenItWasHeld() throws Exception {
        var fx = new Fixture("held-view");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) ->
            pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M + 1, 2 * (WEAK_M + 1))));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var latest = fx.latest();
        assertThat(latest.state()).as(PciCanary.line(latest)).isEqualTo(State.RED);
        var red = fx.anchor().redUnfixed();
        assertThat(red).isNotNull();
        assertThat(red.remedy()).as("written next to the reason").isEqualTo("rebuild");
        assertThat(red.recall()).as("the mean recall of the re-measure that held it").isNotNull().isLessThan(0.99)
            .isEqualTo(latest.meanRecall(), org.assertj.core.data.Offset.offset(1e-6));

        var status = fx.reconciler.maintenance();
        assertThat(status.canary().held()).isEqualTo(1);
        assertThat(status.canary().red()).as("held is a subset of red: the 0.99 line is unchanged").isEqualTo(1);
        var entry = status.canary().indexes().get(0);
        assertThat(entry.state()).isEqualTo("red");
        assertThat(entry.held()).as("its own state, not a plain red").isNotNull();
        assertThat(entry.held().remedy()).isEqualTo("rebuild");
        assertThat(entry.held().recall()).isEqualTo(red.recall());
        assertThat(entry.held().at()).isEqualTo(red.at());
        assertThat(entry.held().reason()).isEqualTo("rebuild_exhausted m=16 ef_construction=150");
        var wire = entry.wire().get("red_unfixed");
        assertThat(wire).isInstanceOf(java.util.Map.class);
        assertThat(((java.util.Map<?, ?>) wire).get("held")).isEqualTo(true);
        assertThat(fx.anchor().toJson()).contains("\"recall\":").contains("\"remedy\":\"rebuild\"");
    }

    /** A rebuild that lost to a lock or a deadlock is not held: the normal 24 hour REINDEX floor decides when it is tried again. */
    @Test
    void aTransientRebuildFailure_isNotHeld_andTheRemedyIsTriedAgainAtTheNextRedReindex() throws Exception {
        var fx = new Fixture("busy");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) ->
            calls[0]++ == 0 ? PciBuilderSession.DdlOutcome.BUSY : pass.rebuildAt(leaf, index, params));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(fx.anchor().redUnfixed()).as("no hold").isNull();
        assertThat(logged("pci_red_remedy_retry")).isEqualTo(1);
        assertThat(logged("pci_red_after_reindex")).isZero();
        assertThat(fx.reloptions()).as("the index stands as the REINDEX left it").contains("m=" + WEAK_M);

        fx.clock.advance(Duration.ofHours(1));
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).as("the 24 hour floor still applies").isEqualTo(1);

        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).isEqualTo(2);
        assertThat(fx.latest().state()).isEqualTo(State.GREEN);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
    }

    /** A rebuild that failed for a reason of its own (not a lock, not an ended pass) is held, with the reason. */
    @Test
    void aDeterministicRebuildFailure_isHeld_withTheReasonRebuildFailed() throws Exception {
        var fx = new Fixture("failed");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> {
            calls[0]++;
            return PciBuilderSession.DdlOutcome.FAILED;
        });
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(fx.anchor().redUnfixed()).isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_failed");
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).isEqualTo(1);
    }

    /**
     * The remedy's ALTER INDEX takes the index's AccessExclusiveLock (pgvector registers m and ef_construction with that lock mode), so
     * it has its own short lock timeout: behind a holder of that lock it ends BUSY in a few seconds and leaves the options alone, and
     * does not wait for the holder as the build's own zero timeout would.
     */
    @Test
    void theAlterBehindALockedIndex_endsBusyWithinItsOwnTimeout_andLeavesTheOptions() throws Exception {
        var fx = new Fixture("lock");
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            // a rename takes the index's AccessExclusiveLock and holds it until the rollback
            var held = DSL.using(holder);
            // jOOQ renders ALTER INDEX without the schema, so the index is found through the connection's search_path
            held.select(DSL.function("set_config", org.jooq.impl.SQLDataType.VARCHAR, DSL.val("search_path"), DSL.val("nexus"),
                DSL.val(false))).fetch();
            held.alterIndex(DSL.name("nexus", fx.index)).renameTo(DSL.name(fx.index + "_held")).execute();
            long t0 = System.nanoTime();
            PciBuilderSession.DdlOutcome outcome;
            try (var pass = fx.openPass()) {
                outcome = pass.rebuildAt(fx.pciLeaf(), fx.pciIndex(), STRONG);
            }
            double secs = (System.nanoTime() - t0) / 1e9;
            holder.rollback();
            assertThat(outcome).isEqualTo(PciBuilderSession.DdlOutcome.BUSY);
            assertThat(secs).as("ALTER_LOCK_TIMEOUT, not the build's no-timeout wait").isBetween(1.5, 30.0);
        }
        assertThat(fx.reloptions()).contains("m=" + WEAK_M);
    }

    /** A held red_unfixed that predates the remedy reaches it once: under REBUILD ... */
    @Test
    void aHeldRedUnfixed_underRebuild_reachesTheRemedy() throws Exception {
        var fx = new Fixture("holdrb");
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        PciRedRemedyPolicy.overrideForTests(NO_REMEDY);   // a red_unfixed that predates the remedy: written under NONE
        fx.reindexOnRed();   // red_unfixed with no reason
        assertThat(fx.anchor().redUnfixed()).isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isNull();

        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();

        assertThat(fx.latest().state()).isEqualTo(State.GREEN);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
        assertThat(fx.anchor().redUnfixed()).isNull();
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
    }

    /** ... and under EXACT_ROUTE. */
    @Test
    void aHeldRedUnfixed_underExactRoute_reachesTheRemedy() throws Exception {
        var fx = new Fixture("holdroute");
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        PciRedRemedyPolicy.overrideForTests(NO_REMEDY);   // a red_unfixed that predates the remedy: written under NONE
        fx.reindexOnRed();
        assertThat(fx.anchor().redUnfixed()).isNotNull();

        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();

        assertThat(fx.anchor().exactRoute()).isNotNull();
        assertThat(fx.anchor().redUnfixed()).isNull();
        assertThat(fx.servedRecall(40)).isEqualTo(1.0);
    }

    /** Remedy B: a collection no larger than the bound is searched exactly, whatever the global bound; serving recall is exact. */
    @Test
    void remedyExactRoute_routesTheCollectionExact_recordsTheRoute_andServingRecallIsExact() throws Exception {
        var fx = new Fixture("route");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        double hnswRecall = fx.servedRecall(40);
        assertThat(hnswRecall).as("the graph, before the route").isLessThan(0.99);

        fx.reindexOnRed();

        var anchor = fx.anchor();
        assertThat(anchor.exactRoute()).as("the route is recorded").isNotNull();
        assertThat(anchor.exactRoute().maxRows()).isEqualTo(ROWS);
        assertThat(anchor.exactRoute().rows()).isEqualTo(ROWS);
        assertThat(anchor.redUnfixed()).as("a routed index is not red_unfixed").isNull();
        assertThat(logged("pci_red_remedied remedy=exact_route")).isEqualTo(1);
        assertThat(fx.reloptions()).as("the index is not rebuilt").contains("m=" + WEAK_M);
        assertThat(PgSession.searchExactMaxRows()).as("the global router bound is below this collection's size").isLessThan(ROWS);
        assertThat(fx.servedRecall(40)).as("served through the route").isEqualTo(1.0);
        var canaryNow = fx.measure();
        assertThat(canaryNow.state()).as(PciCanary.line(canaryNow)).isEqualTo(State.UNMEASURED);
        assertThat(canaryNow.reason()).isEqualTo("index_not_used");
    }

    /** Remedy B on a collection over the bound: unfixable, with the sizes named, and the statement still goes down the graph. */
    @Test
    void remedyExactRoute_overTheBound_recordsTheIndexUnfixable_andServesThroughTheGraph() throws Exception {
        var fx = new Fixture("toolarge");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS - 1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var anchor = fx.anchor();
        assertThat(anchor.exactRoute()).isNull();
        assertThat(anchor.redUnfixed()).isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("too_large_for_exact rows=" + ROWS + " max_rows=" + (ROWS - 1));
        assertThat(fx.servedRecall(40)).as("still the graph").isLessThan(0.99);
    }

    /** An ordinary REINDEX writes a fresh anchor; the route is carried to it while the collection is within the route's bound. */
    @Test
    void aRoute_survivesAnOrdinaryReindex_whileTheCollectionIsWithinItsBound() throws Exception {
        var fx = new Fixture("routekeeps");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        var routed = fx.anchor();
        assertThat(routed.exactRoute()).isNotNull();

        assertThat(fx.handReindex()).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        fx.reconciler.reconcileOnce();

        var after = fx.anchor();
        assertThat(after.relfilenode()).as("the index was rebuilt").isNotEqualTo(routed.relfilenode());
        assertThat(after.exactRoute()).isNotNull();
        assertThat(after.exactRoute().relfilenode()).as("the route names the new storage").isEqualTo(after.relfilenode());
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(after))).isEqualTo(ROWS);
        assertThat(fx.servedRecall(40)).as("still served through the route").isEqualTo(1.0);
    }

    /** ... and ends with the REINDEX when the collection has grown past the bound. */
    @Test
    void aRoute_endsWithAReindex_whenTheCollectionIsPastItsBound() throws Exception {
        var fx = new Fixture("routeends");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(fx.anchor().exactRoute()).isNotNull();

        fx.addRow();   // ROWS + 1: past the route's bound
        assertThat(fx.handReindex()).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        fx.reconciler.reconcileOnce();

        var after = fx.anchor();
        assertThat(after.exactRoute()).isNull();
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(after))).isZero();
        assertThat(logged("pci_exact_route_ended")).isEqualTo(1);
        assertThat(fx.servedRecall(40)).as("back on the graph").isLessThan(0.99);
    }

    /** A route belongs to the index storage it names: the router reads none for an anchor whose relfilenode differs. */
    @Test
    void aRoute_isReadOnlyWhileTheAnchorNamesTheSameStorage() throws Exception {
        var fx = new Fixture("routestale");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        var stale = fx.anchor();
        assertThat(stale.relfilenode()).isEqualTo(stale.exactRoute().relfilenode());
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(stale.withRelfilenode(stale.relfilenode() + 1)))).isZero();
    }
}
