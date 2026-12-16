// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.PgSession;
import dev.nexus.service.vectors.LeafRequiredSet;
import dev.nexus.service.vectors.PciCatalog;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.SearchPartitionSettings;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-270 Phase 1 Step 2 (nexus-w47y6.13): the engine-substrate tests of the Test Plan scenarios that come before "After-run
 * scenarios", for the partitioned {@code /v1/vectors/search}. The typed 503 scenarios are in {@link SearchPartitionTimeoutHttpTest}.
 * Each test names its scenario by the RDR's Test Plan order (TP1..TP20) or its residual bead, in one comment line.
 *
 * <p>The fixture is {@link PartitionSearchFixture}'s: the router threshold is 20 rows, a P collection holds 12 rows and an L
 * collection 30, so a selection of two P collections is over T and one of them is not. The test database has no HNSW index at all, so
 * every statement returns the exact answer whichever route it takes; what a test reads is the route the engine LOGS for each arm.
 *
 * <p>Fails against develop on purpose: develop never partitions, so it logs no {@code search_partition_decision} line. A test about a
 * path that must not change (TP1, TP18) carries a positive control that does partition, so it cannot pass on a search that logs nothing.
 * A test that pins a residual rule is revised if the residual is re-ruled.
 */
class PgVectorSearchPartitionIntegrationTest extends PartitionSearchFixture {

    /** 257 one-row collections, for the 256-collection bound. */
    static final List<String> MANY = new ArrayList<>();

    static {
        for (int i = 0; i < 257; i++) MANY.add(col("m" + i));
    }

    @BeforeAll
    void seedMany() throws Exception {
        for (String name : MANY) seed(name, 1);
    }

    private static List<String> p(int... idx) {
        return IntStream.of(idx).mapToObj(P::get).toList();
    }

    private static List<String> ids(List<Map<String, Object>> page) {
        return page.stream().map(r -> String.valueOf(r.get("id"))).toList();
    }

    private void assertOneDecision(String outcome, int collections) {
        assertThat(decisions()).as("exactly one search_partition_decision line per trigger search").hasSize(1);
        Map<String, String> d = kv(decisions().get(0));
        assertThat(d.get("outcome")).isEqualTo(outcome);
        assertThat(d.get("collections")).isEqualTo(Integer.toString(collections));
    }

    /** Runs a search that must partition, so a test about a path that must not change has a control that fails on a search that logs nothing. */
    private void assertPartitionsTheControl() {
        clearLog();
        open(p(0, 1, 2, 3));
        search(p(0, 1, 2, 3));
        assertOneDecision("partitioned", 4);
        clearLog();
    }

    // ---- log capture control -----------------------------------------------------------------------------------------

    /**
     * Control for every "no decision line" assertion in this class: the capture sees an engine line that develop already logs, so an
     * empty result means the engine logged nothing, not that the capture is blind.
     */
    @Test
    void theLogCapture_seesAnExistingEngineLine() {
        repo.searchPerCollection(TENANT, QUERY, p(0, 1), 5, 10, null, null, false);

        assertThat(lines("event=search_per_collection_arm_phases ")).hasSize(1);
    }

    // ---- TP1: two collections at most T ---------------------------------------------------------------------------

    /** TP1: a selection of at most T rows is one exact statement; it is below the trigger and logs no decision. */
    @Test
    void twoCollectionsAtMostT_noPartition_noDecisionLine() {
        open(p(0, 1));
        PgSession.overrideSearchExactMaxRowsForTests(2 * SMALL);
        List<Map<String, Object>> page = search(p(0, 1));

        assertThat(page).isNotEmpty();
        assertThat(decisions()).isEmpty();
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
        PgSession.overrideSearchExactMaxRowsForTests(T);
        assertPartitionsTheControl();
    }

    // ---- TP2, TP3: several PCI collections over T -----------------------------------------------------------------

    /** TP2: several collections with PCIs, over T in total: one PCI arm each, the arm count equal to N and logged. */
    @Test
    void severalPciCollectionsOverT_oneArmEach_armCountLogged() {
        open(p(0, 1, 2, 3));

        List<Map<String, Object>> page = search(p(0, 1, 2, 3));

        assertThat(page).isNotEmpty();
        assertOneDecision("partitioned", 4);
        assertThat(partitioned()).hasSize(1);
        Map<String, String> line = kv(partitioned().get(0));
        assertThat(line).containsEntry("p", "4").containsEntry("l", "0").containsEntry("o", "0").containsEntry("arms", "4");
        assertThat(arms()).hasSize(4);
    }

    /** TP3: each arm of a small PCI walks its own index: its phases record a walk, not an exact route. */
    @Test
    void smallPcisWalkTheirOwnIndex_eachArmRecordsAWalk() {
        open(p(0, 1, 2, 3));

        search(p(0, 1, 2, 3));

        assertThat(arms()).hasSize(4);
        for (String name : p(0, 1, 2, 3)) {
            assertThat(arm(name)).as("arm of %s (12 rows, at most T)", name)
                .containsEntry("exact", "false").containsEntry("walked_wide", "false");
        }
    }

    // ---- TP4: exact-route anchor -----------------------------------------------------------------------------------

    /**
     * TP4 (research-26): an arm whose PCI carries an exact-route anchor below its bound takes the exact route; every other arm walks.
     * The anchored collection holds LARGE (30) rows, over the router threshold T (20): without its anchor the router would send it to the
     * walk, as it does its two neighbours, so {@code exact=true} on it is the anchor's doing and a real choice.
     */
    @Test
    void anExactRouteAnchorBelowItsBound_takesTheExactRoute_theOtherArmsWalk() {
        List<String> selection = List.of(L.get(0), L.get(1), L.get(2));
        open(selection);
        pci.anchors.put(id(L.get(1)), new PciCatalog.Anchor(NOW, LARGE, 1024, PciCatalog.ORIGIN_BUILT, 7L, null, null,
            new PciCatalog.ExactRoute(NOW, 7L, LARGE, 1000)));

        search(selection);

        assertOneDecision("partitioned", 3);
        assertThat(arm(L.get(1))).as("30 rows is over T=20 and below the anchor's 1000: only the anchor sends it exact")
            .containsEntry("exact", "true");
        assertThat(arm(L.get(0))).as("no anchor: the router would walk it").containsEntry("exact", "false");
        assertThat(arm(L.get(2))).containsEntry("exact", "false");
        assertThat(kv(partitioned().get(0))).as("an anchored arm has a valid PCI: it counts in P").containsEntry("p", "3");
    }

    // ---- TP5, TP6, TP7, TP8, TP9: the gate ------------------------------------------------------------------------

    /** TP5, nexus-w47y6.3: an outside-set collection with no PCI is its own single-collection arm (exact up to T), outcome partitioned, O logged. */
    @Test
    void anOutsideSetCollectionBelowT_getsItsOwnExactArm_outcomePartitioned_oLogged() {
        open(p(0, 1, 2));

        search(p(0, 1, 2, 3));

        assertOneDecision("partitioned", 4);
        assertThat(kv(partitioned().get(0))).containsEntry("p", "3").containsEntry("l", "0").containsEntry("o", "1")
            .containsEntry("arms", "4");
        assertThat(arm(P.get(3))).as("the outside-set arm runs the single-collection route: 12 rows is exact").containsEntry("exact", "true");
        assertThat(arm(P.get(0))).containsEntry("exact", "false");
    }

    /**
     * TP5 and nexus-w47y6.9: an outside-set collection above T with no PCI (a collection whose build has not landed yet) walks the shared
     * leaf index wide on its own arm; the gate stays open, the others walk their PCIs.
     */
    @Test
    void anOutsideSetCollectionAboveT_walksWideOnItsOwnArm_theGateStaysOpen() {
        open(p(0, 1));

        search(List.of(P.get(0), P.get(1), L.get(0)));

        assertOneDecision("partitioned", 3);
        assertThat(arm(L.get(0))).containsEntry("exact", "false").containsEntry("walked_wide", "true");
        assertThat(arm(P.get(0))).containsEntry("exact", "false").containsEntry("walked_wide", "false");
        assertThat(kv(partitioned().get(0))).containsEntry("p", "2").containsEntry("o", "1");
    }

    /** TP5, Technical Design (Collections outside the set): an outside-set collection that still has a valid PCI uses it, below T too. */
    @Test
    void anOutsideSetCollectionWithAValidPci_walksItsIndex() {
        open(p(0, 1, 2));
        pci.valid.add(id(P.get(3)));

        search(p(0, 1, 2, 3));

        assertOneDecision("partitioned", 4);
        assertThat(arm(P.get(3))).containsEntry("exact", "false").containsEntry("walked_wide", "false");
        assertThat(kv(partitioned().get(0))).containsEntry("p", "4").containsEntry("o", "0");
    }

    /** TP6, nexus-w47y6.3: a quarantined collection with no PCI, in a leaf whose set members are indexed, leaves the gate open. */
    @Test
    void aQuarantinedCollectionWithNoPci_leavesTheGateOpen_thePartitionRuns() {
        open(p(0, 1));

        List<Map<String, Object>> page = search(List.of(P.get(0), P.get(1), Q));

        assertThat(page).isNotEmpty();
        assertOneDecision("partitioned", 3);
        assertThat(kv(partitioned().get(0))).containsEntry("o", "1");
    }

    /** TP7: a snapshot member with no valid PCI shuts the gate: today's single statement, outcome gate_shut, no partition. */
    @Test
    void aSnapshotMemberWithNoValidPci_shutsTheGate_todaysSingleStatement() {
        open(p(0, 1, 2));
        pci.valid.remove(id(P.get(2)));
        PgSession.overrideSearchExactMaxRowsForTests(1000);
        List<String> single = ids(search(p(0, 1, 2)));
        clearLog();
        PgSession.overrideSearchExactMaxRowsForTests(T);

        List<Map<String, Object>> page = search(p(0, 1, 2));

        assertOneDecision("gate_shut", 3);
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
        assertThat(ids(page)).as("the page is the single statement's").isEqualTo(single);
    }

    /** TP8: the first pass after a boot, before any snapshot exists: outcome no_snapshot, today's single statement. */
    @Test
    void noSnapshot_isNoSnapshot_todaysSingleStatement() {
        open(p(0, 1, 2));
        pci.snapshot = Optional.empty();

        List<Map<String, Object>> page = search(p(0, 1, 2));

        assertThat(page).isNotEmpty();
        assertOneDecision("no_snapshot", 3);
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
    }

    /** TP20: a leaf whose qualifying collections exceed the cap: today's single statement, outcome over_cap, no partition. */
    @Test
    void aLeafOverItsCap_isOverCap_todaysSingleStatement() {
        open(p(0, 1, 2));
        Set<Long> set = Set.of(id(P.get(0)), id(P.get(1)), id(P.get(2)));
        pci.snapshot = Optional.of(new LeafRequiredSet(set, 5, 3, NOW));

        List<Map<String, Object>> page = search(p(0, 1, 2));

        assertThat(page).isNotEmpty();
        assertOneDecision("over_cap", 3);
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
    }

    // ---- TP10: the decision line -----------------------------------------------------------------------------------

    /**
     * TP10, nexus-w47y6.7: every trigger search logs exactly one search_partition_decision line, with outcome, start_ms and elapsed_ms;
     * each of the five outcomes is produced here.
     */
    @Test
    void everyTriggerSearchLogsOneDecisionLine_andEachOfTheFiveOutcomesIsProduced() {
        List<String> five = new ArrayList<>();
        List<String> selection = p(0, 1, 2, 3);

        open(selection);
        five.add(decideOnce(selection, "partitioned", 4));
        pci.valid.remove(id(P.get(0)));
        five.add(decideOnce(selection, "gate_shut", 4));
        pci.snapshot = Optional.empty();
        five.add(decideOnce(selection, "no_snapshot", 4));
        pci.valid.add(id(P.get(0)));
        pci.snapshot = Optional.of(new LeafRequiredSet(Set.of(id(P.get(0)), id(P.get(1))), 20, 16, NOW));
        five.add(decideOnce(selection, "over_cap", 4));
        five.add(decideOnce(MANY, "over_256", 257));

        assertThat(five).containsExactly("partitioned", "gate_shut", "no_snapshot", "over_cap", "over_256");
    }

    /** One search, one decision line with a wall-clock start and a non-negative elapsed time. */
    private String decideOnce(List<String> selection, String outcome, int collections) {
        clearLog();
        long before = System.currentTimeMillis();
        search(selection);
        long after = System.currentTimeMillis();
        assertOneDecision(outcome, collections);
        Map<String, String> d = kv(decisions().get(0));
        long start = Long.parseLong(d.get("start_ms"));
        long elapsed = Long.parseLong(d.get("elapsed_ms"));
        assertThat(start).as("start_ms is the wall-clock start of the search").isBetween(before - 1, after + 1);
        assertThat(elapsed).isGreaterThanOrEqualTo(0L);
        assertThat(start + elapsed).as("the search ended by the time it returned").isLessThanOrEqualTo(after + 2);
        return d.get("outcome");
    }

    // ---- TP11: A5, every arm exact ---------------------------------------------------------------------------------

    /**
     * TP11 (A5): with every arm exact, in the test-only mode, the page is identical, rows and order, to one exact statement over the
     * union.
     */
    @Test
    void everyArmExact_thePageIsIdenticalToOneExactStatementOverTheUnion() {
        open(p(0, 1, 2, 3));
        SearchPartitionSettings.overrideAllArmsExactForTests(true);
        List<Map<String, Object>> partitionedPage = search(p(0, 1, 2, 3));
        assertOneDecision("partitioned", 4);
        for (String name : p(0, 1, 2, 3)) {
            assertThat(arm(name)).as("the test-only mode runs every arm exact").containsEntry("exact", "true");
        }
        clearLog();
        SearchPartitionSettings.resetForTests();
        PgSession.overrideSearchExactMaxRowsForTests(1000);

        List<Map<String, Object>> single = search(p(0, 1, 2, 3));

        assertThat(single).hasSize(10);
        assertThat(ids(partitionedPage)).isEqualTo(ids(single));
        assertThat(partitionedPage.stream().map(r -> r.get("distance")).toList())
            .isEqualTo(single.stream().map(r -> r.get("distance")).toList());
        assertThat(decisions()).as("the control is below the trigger").isEmpty();
    }

    // ---- TP15: NX_SEARCH_PARTITION=off -----------------------------------------------------------------------------

    /** TP15, nexus-w47y6.7: NX_SEARCH_PARTITION=off is today's single statement, no partition, outcome off. */
    @Test
    void offSwitch_isTodaysSingleStatement_noPartition_outcomeOff() {
        open(p(0, 1, 2, 3));
        SearchPartitionSettings.overrideEnabledForTests(false);

        List<Map<String, Object>> page = search(p(0, 1, 2, 3));

        assertThat(page).isNotEmpty();
        assertOneDecision("off", 4);
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
    }

    // ---- TP16: a PCI dropped after planning -------------------------------------------------------------------------

    /** The first arm statement to run drops every PCI, as the sweep's next read could after the planner decided. */
    private void dropEveryPciWhenTheFirstArmStatementRuns() {
        slow.slowWhen = sql -> {
            if (isArmStatement(sql)) {
                pci.valid.clear();
            }
            return false;
        };
    }

    /**
     * TP16: a PCI dropped after planning: that arm walks wide and the request succeeds. One arm at a time (one permit), so the first arm
     * runs on the PCIs the plan saw and the later ones are checked after the drop.
     */
    @Test
    void aPciDroppedAfterPlanning_thatArmWalksWide_theRequestSucceeds() {
        open(List.of(L.get(0), L.get(1), L.get(2)));
        scope.replaceFanoutArmGateForTests(1);
        dropEveryPciWhenTheFirstArmStatementRuns();

        List<Map<String, Object>> page = search(List.of(L.get(0), L.get(1), L.get(2)));

        assertThat(page).isNotEmpty();
        assertOneDecision("partitioned", 3);
        int invalid = Integer.parseInt(kv(partitioned().get(0)).get("l"));
        assertThat(invalid).as("L counts the arms whose PCI went invalid after planning").isGreaterThanOrEqualTo(1);
        long wide = arms().stream().map(PartitionSearchFixture::kv).filter(m -> "true".equals(m.get("walked_wide"))).count();
        assertThat(wide).as("each of them walks the shared leaf index wide").isEqualTo(invalid);
    }

    /**
     * nexus-w47y6.6, ruling followed: the accepted RDR text (Technical Design, Arm count bound; Test Plan, "a PCI dropped after
     * planning: that arm walks wide") has an arm whose PCI is gone at arm time walk the shared leaf index wide, whatever the size of its
     * collection. A 12-row collection (at most T) is no exception: its arm keeps its {@code forceHnsw}, finds no PCI at arm time, skips
     * the router probe and walks wide, and the request succeeds.
     *
     * <p>Exact up to T for such an arm (a small collection should not walk a 400k-row shared index) is a defensible alternative, but it
     * would need an RDR amendment before this test could pin it.
     */
    @Test
    void aSmallArmWhosePciIsGoneAtArmTime_walksWide_theRequestSucceeds() {
        open(p(0, 1, 2));
        scope.replaceFanoutArmGateForTests(1);
        dropEveryPciWhenTheFirstArmStatementRuns();

        List<Map<String, Object>> page = search(p(0, 1, 2));

        assertThat(page).isNotEmpty();
        assertOneDecision("partitioned", 3);
        int invalid = Integer.parseInt(kv(partitioned().get(0)).get("l"));
        assertThat(invalid).isGreaterThanOrEqualTo(1);
        long wide = arms().stream().map(PartitionSearchFixture::kv).filter(m -> "true".equals(m.get("walked_wide"))).count();
        assertThat(wide).as("12 rows is at most T, and each arm whose PCI went away still walks the shared leaf index wide").isEqualTo(invalid);
        assertThat(arms().stream().map(PartitionSearchFixture::kv).filter(m -> "true".equals(m.get("exact"))).count())
            .as("none of them takes the exact route").isZero();
    }

    // ---- TP17: the request thread holds no connection --------------------------------------------------------------

    /** TP17: while arms run, the request thread holds no pooled connection: with one permit, a running arm's connection is the only active one. */
    @Test
    void whileArmsRun_theRequestThreadHoldsNoPooledConnection() {
        open(p(0, 1, 2, 3));
        scope.replaceFanoutArmGateForTests(1);
        List<Integer> active = new java.util.concurrent.CopyOnWriteArrayList<>();
        slow.slowWhen = sql -> {
            if (isArmStatement(sql)) {
                active.add(svcDs.getHikariPoolMXBean().getActiveConnections());
            }
            return false;
        };

        search(p(0, 1, 2, 3));

        assertThat(active).as("one statement per arm (a single statement would sample once)").hasSize(4);
        assertThat(active).as("only the running arm's connection is active").containsOnly(1);
    }

    // ---- TP18: chash_allow and one collection ----------------------------------------------------------------------

    /** TP18: a chash_allow search, or a search of one collection, is below the trigger: the path is unchanged and logs no decision. */
    @Test
    void chashAllowOrOneCollection_isUnchanged_noDecisionLine() {
        open(p(0, 1, 2, 3));
        byte[][] allow = IntStream.range(0, 6).mapToObj(i -> chash(TENANT + "|" + P.get(i % 2) + "|" + i))
            .map(h -> HexFormat.of().parseHex(h)).toArray(byte[][]::new);

        List<Map<String, Object>> filtered = repo.searchWithTokens(TENANT, QUERY, p(0, 1, 2, 3), 10, null, false, allow).value();
        List<Map<String, Object>> one = search(List.of(L.get(0)));

        assertThat(filtered).isNotEmpty();
        assertThat(one).isNotEmpty();
        assertThat(decisions()).isEmpty();
        assertThat(partitioned()).isEmpty();
        assertPartitionsTheControl();
    }

    // ---- TP19, nexus-w47y6.4: the 256 bound ------------------------------------------------------------------------

    /** TP19, nexus-w47y6.4: more than 256 collections on the batched route is today's single statement, outcome over_256. */
    @Test
    void moreThan256Collections_batchedRoute_isTodaysSingleStatement_outcomeOver256() {
        open(MANY, 1_000);   // within the cap, so the 256 bound is the only thing that can refuse

        List<Map<String, Object>> page = search(MANY);

        assertThat(page).as("today's statement still answers").isNotEmpty();
        assertOneDecision("over_256", 257);
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
    }

    /** nexus-w47y6.4: on the per-collection route the fallback is the route's own refusal, unchanged: 257 collections is a 400. */
    @Test
    void moreThan256Collections_perCollectionRoute_isRefusedAsToday() {
        assertThatThrownBy(() -> repo.searchPerCollection(TENANT, QUERY, MANY, 5, 10, null, null, false))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("at most 256");
        assertThat(decisions()).as("the per-collection route is not a trigger").isEmpty();
        // The batched route over the same names does log (non-vacuity of the decision line in this class).
        search(MANY);
        assertOneDecision("over_256", 257);
    }

    /** Technical Design, Arm count bound: N = 256 is the bound; every collection is an arm, Arms = N = P + O, logged. */
    @Test
    void exactly256Collections_arePartitioned_256ArmsLogged() {
        List<String> n256 = MANY.subList(0, 256);
        open(n256, 1_000);   // the leaf's per-leaf maximum: 256 qualifiers are within a cap of 1000, not of 16

        List<Map<String, Object>> page = search(n256);

        assertThat(page).isNotEmpty();
        assertOneDecision("partitioned", 256);
        assertThat(kv(partitioned().get(0))).containsEntry("p", "256").containsEntry("o", "0").containsEntry("arms", "256");
        assertThat(arms()).hasSize(256);
        assertThat(arms().stream().map(PartitionSearchFixture::kv).map(m -> m.get("collection")).collect(Collectors.toSet()))
            .hasSize(256);
    }

    // ---- nexus-w47y6.2: each arm's statement carries the timeout ---------------------------------------------------

    /** nexus-w47y6.2: every arm's statement carries the statement timeout, so search_statement_timeout is reachable from an arm. */
    @Test
    void eachArmStatementCarriesTheStatementTimeout() {
        PgVectorRepository.overrideSearchBoundMsForTests(3_000);
        open(p(0, 1, 2, 3));

        search(p(0, 1, 2, 3));

        assertOneDecision("partitioned", 4);
        assertThat(slow.statementTimeouts).as("one statement_timeout stamp per arm at least").hasSizeGreaterThanOrEqualTo(4);
        assertThat(slow.statementTimeouts).allSatisfy(ms -> assertThat(ms).isBetween(1, 3_000));
    }
}
