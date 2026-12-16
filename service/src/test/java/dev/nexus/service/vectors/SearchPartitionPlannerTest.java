// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciCatalog.Anchor;
import dev.nexus.service.vectors.PciCatalog.ExactRoute;
import dev.nexus.service.vectors.PciReconcilePlanner.Build;
import dev.nexus.service.vectors.PciReconcilePlanner.IdPlanInputs;
import dev.nexus.service.vectors.PciReconcilePlanner.RegistryRow;
import dev.nexus.service.vectors.SearchPartitionPlanner.Arm;
import dev.nexus.service.vectors.SearchPartitionPlanner.ArmKind;
import dev.nexus.service.vectors.SearchPartitionPlanner.Outcome;
import dev.nexus.service.vectors.SearchPartitionPlanner.Plan;
import dev.nexus.service.vectors.SearchPartitionPlanner.Selected;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.stream.IntStream;

import static dev.nexus.service.vectors.PciPlannerFixtures.B;
import static dev.nexus.service.vectors.PciPlannerFixtures.MODEL;
import static dev.nexus.service.vectors.PciPlannerFixtures.TENANT;
import static dev.nexus.service.vectors.PciPlannerFixtures.leaf;
import static dev.nexus.service.vectors.PciPlannerFixtures.settings;
import static dev.nexus.service.vectors.PciPlannerFixtures.valid;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 Phase 1 Step 2 (nexus-w47y6.13): the partition planner and the leaf's required set, with no database, no clock and no
 * logging. Each test names the RDR scenario or residual bead it pins; a test that pins a residual rule is revised if that residual
 * is re-ruled (plan audit r1, T2 nexus/rdr-270-plan-audit-2026-12-16-r1).
 *
 * <p>These tests fail against develop on purpose: the types they name are skeletons whose methods throw
 * {@link UnsupportedOperationException} until Step 3 (nexus-w47y6.14).
 */
class SearchPartitionPlannerTest {

    private static final Instant NOW = Instant.parse("2026-12-16T00:00:00Z");

    /** The in-memory PCI set of a test: which ids have a valid id index, and which carry an exact-route anchor. */
    private static final class Pci implements PciIndexSet {
        final Set<Long> valid = new HashSet<>();
        final Map<Long, Anchor> anchors = new HashMap<>();

        Pci valid(long... ids) {
            for (long id : ids) valid.add(id);
            return this;
        }

        /** An exact-route anchor that is current: its relfilenode is the one the route names. */
        Pci exactRoute(long id, int maxRows) {
            anchors.put(id, new Anchor(NOW, 12, 1024, PciCatalog.ORIGIN_BUILT, 7L, null, null,
                new ExactRoute(NOW, 7L, 12, maxRows)));
            return this;
        }

        @Override public boolean hasValidIndex(String model, String tenant, String collection) {
            return false;
        }

        @Override public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
            return valid.contains(collectionId);
        }

        @Override public Optional<Anchor> anchorById(String model, String tenant, long collectionId) {
            return Optional.ofNullable(anchors.get(collectionId));
        }
    }

    private static List<Selected> selection(long... ids) {
        List<Selected> out = new ArrayList<>();
        for (long id : ids) out.add(new Selected("c" + id, id));
        return out;
    }

    private static Optional<LeafRequiredSet> snapshot(int cap, long... ids) {
        Set<Long> set = new HashSet<>();
        for (long id : ids) set.add(id);
        return Optional.of(new LeafRequiredSet(set, ids.length, cap, NOW));
    }

    private static Plan plan(List<Selected> selection, Optional<LeafRequiredSet> required, Pci pci) {
        return SearchPartitionPlanner.plan(true, MODEL, TENANT, selection, required, pci);
    }

    private static Arm armOf(Plan plan, long id) {
        return plan.arms().stream().filter(a -> a.collectionId() == id).findFirst()
            .orElseThrow(() -> new AssertionError("no arm for collection id " + id + " in " + plan.arms()));
    }

    // ---- classification (RDR Technical Design, Arms; Test Plan scenarios 2, 3, 4, 5) ----

    /** Test Plan 2: several PCI collections over T: one PCI arm each, forced onto its own index, Arms = N = P. */
    @Test
    void severalPciCollections_oneForcedPciArmEach_armsEqualNEqualP() {
        Plan plan = plan(selection(1, 2, 3, 4), snapshot(16, 1, 2, 3, 4), new Pci().valid(1, 2, 3, 4));

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
        assertThat(plan.arms()).hasSize(4);
        assertThat(plan.arms()).allSatisfy(a -> {
            assertThat(a.kind()).isEqualTo(ArmKind.PCI);
            assertThat(a.hasValidPci()).isTrue();
            assertThat(a.forceHnsw()).as("an arm without an anchor skips the router probe and walks its index").isTrue();
        });
        assertThat(plan.arms()).extracting(Arm::collection).containsExactlyInAnyOrder("c1", "c2", "c3", "c4");
        assertThat(plan.pci()).isEqualTo(4);
        assertThat(plan.outside()).isZero();
    }

    /** Test Plan 4 (research-26): a PCI whose anchor carries an exact route keeps today's route; the others are forced. */
    @Test
    void aPciWithAnExactRouteAnchor_isAnAnchoredArm_thatIsNotForced() {
        Plan plan = plan(selection(1, 2, 3), snapshot(16, 1, 2, 3), new Pci().valid(1, 2, 3).exactRoute(2, 1000));

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
        Arm anchored = armOf(plan, 2);
        assertThat(anchored.kind()).isEqualTo(ArmKind.ANCHORED);
        assertThat(anchored.hasValidPci()).as("an anchored arm still counts in P").isTrue();
        assertThat(anchored.forceHnsw()).as("research-26: the router decides, exact up to the anchor's bound").isFalse();
        assertThat(armOf(plan, 1).forceHnsw()).isTrue();
        assertThat(armOf(plan, 3).forceHnsw()).isTrue();
        assertThat(plan.pci()).isEqualTo(3);
    }

    /** Test Plan 5, nexus-w47y6.3: an outside-set collection with no PCI is its own single-collection arm; outcome partitioned, O counted. */
    @Test
    void anOutsideSetCollectionWithNoPci_getsItsOwnSingleCollectionArm_outcomePartitioned_notGateShut() {
        Plan plan = plan(selection(1, 2, 9), snapshot(16, 1, 2), new Pci().valid(1, 2));

        assertThat(plan.outcome()).as("nexus-w47y6.3: an outside-set collection never shuts the gate").isEqualTo(Outcome.PARTITIONED);
        Arm outside = armOf(plan, 9);
        assertThat(outside.kind()).isEqualTo(ArmKind.OUTSIDE_SET);
        assertThat(outside.hasValidPci()).isFalse();
        assertThat(outside.forceHnsw()).as("no PCI: the single-collection route decides (exact up to T, walkWide above)").isFalse();
        assertThat(plan.arms()).hasSize(3);
        assertThat(plan.pci()).isEqualTo(2);
        assertThat(plan.outside()).isEqualTo(1);
    }

    /** Technical Design, Collections outside the set: an outside-set collection that still has a valid PCI uses it. */
    @Test
    void anOutsideSetCollectionThatStillHasAValidPci_usesIt_andCountsInP() {
        Plan plan = plan(selection(1, 9), snapshot(16, 1), new Pci().valid(1, 9));

        Arm outside = armOf(plan, 9);
        assertThat(outside.kind()).isEqualTo(ArmKind.OUTSIDE_SET);
        assertThat(outside.hasValidPci()).isTrue();
        assertThat(outside.forceHnsw()).isTrue();
        assertThat(plan.pci()).as("P counts every arm with a valid PCI").isEqualTo(2);
        assertThat(plan.outside()).isZero();
    }

    /** Test Plan 6, nexus-w47y6.3: a quarantined (not live) collection with no PCI is outside the set; the gate stays open. */
    @Test
    void aQuarantinedCollectionOutsideTheSnapshot_leavesTheGateOpen() {
        // c3 is in the registry as quarantine, so the snapshot (live, unsuperseded) does not list it and it has no PCI.
        Plan plan = plan(selection(1, 2, 3), snapshot(16, 1, 2), new Pci().valid(1, 2));

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
        assertThat(armOf(plan, 3).kind()).isEqualTo(ArmKind.OUTSIDE_SET);
    }

    /**
     * nexus-w47y6.9: a collection building in this pass is not in the snapshot published at the end of the PREVIOUS pass. It is an
     * outside-set arm and the gate stays open; it shuts only on a failed, backed-off or no-slot build (those are snapshot members
     * without a valid PCI, the next test).
     */
    @Test
    void aCollectionBuildingInThisPass_isAnOutsideSetArm_andTheGateStaysOpen() {
        Plan plan = plan(selection(1, 2, 5), snapshot(16, 1, 2), new Pci().valid(1, 2));

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
        assertThat(armOf(plan, 5).kind()).isEqualTo(ArmKind.OUTSIDE_SET);
        assertThat(plan.outside()).isEqualTo(1);
    }

    // ---- the gate (Technical Design, Leaf gate; Test Plan 7, 8) ----

    /** Test Plan 7: a snapshot member with no valid PCI shuts the gate: no arms, today's single statement. */
    @Test
    void aSnapshotMemberWithNoValidPci_shutsTheGate() {
        Plan plan = plan(selection(1, 2, 3), snapshot(16, 1, 2, 3), new Pci().valid(1, 2));

        assertThat(plan.outcome()).isEqualTo(Outcome.GATE_SHUT);
        assertThat(plan.arms()).isEmpty();
    }

    /** The gate reads the whole snapshot, not just the selection: a member nobody selected still shuts it. */
    @Test
    void aSnapshotMemberThatThisSearchDidNotSelect_stillShutsTheGate() {
        Plan plan = plan(selection(1, 2), snapshot(16, 1, 2, 3), new Pci().valid(1, 2));

        assertThat(plan.outcome()).isEqualTo(Outcome.GATE_SHUT);
    }

    /** Test Plan 8: no snapshot (never computed) is outcome no_snapshot. */
    @Test
    void noSnapshot_isNoSnapshot_andPartitionsNothing() {
        Plan plan = plan(selection(1, 2, 3), Optional.empty(), new Pci().valid(1, 2, 3));

        assertThat(plan.outcome()).isEqualTo(Outcome.NO_SNAPSHOT);
        assertThat(plan.arms()).isEmpty();
    }

    /** Test Plan 19: a leaf whose qualifying collections exceed the cap takes today's statement, even when every PCI is valid. */
    @Test
    void aLeafWithMoreQualifyingCollectionsThanTheCap_isOverCap() {
        var over = Optional.of(new LeafRequiredSet(Set.of(1L, 2L, 3L, 4L), 5, 4, NOW));
        Plan plan = plan(selection(1, 2, 3, 4), over, new Pci().valid(1, 2, 3, 4));

        assertThat(plan.outcome()).isEqualTo(Outcome.OVER_CAP);
        assertThat(plan.arms()).isEmpty();
    }

    @Test
    void aLeafAtExactlyTheCap_isNotOverCap() {
        Plan plan = plan(selection(1, 2, 3, 4), snapshot(4, 1, 2, 3, 4), new Pci().valid(1, 2, 3, 4));

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
    }

    /** Technical Design, Off-switch: NX_SEARCH_PARTITION=off sends the search back to today's statement; nexus-w47y6.7 gives it an outcome. */
    @Test
    void theOffSwitch_isOutcomeOff_andPartitionsNothing() {
        Plan plan = SearchPartitionPlanner.plan(false, MODEL, TENANT, selection(1, 2), snapshot(16, 1, 2),
            new Pci().valid(1, 2));

        assertThat(plan.outcome()).isEqualTo(Outcome.OFF);
        assertThat(plan.arms()).isEmpty();
    }

    // ---- the arm count bound (Technical Design, Arm count bound; Test Plan 18; nexus-w47y6.4) ----

    private static Plan planOfN(int n, Optional<LeafRequiredSet> required, Pci pci) {
        long[] ids = IntStream.rangeClosed(1, n).mapToLong(i -> i).toArray();
        return plan(selection(ids), required, pci);
    }

    /** N = 256 is the bound: 256 arms, Arms = N = P + O. */
    @Test
    void exactly256Collections_arePartitioned_oneArmEach() {
        long[] ids = IntStream.rangeClosed(1, 256).mapToLong(i -> i).toArray();
        Plan plan = planOfN(256, snapshot(1000, ids), new Pci().valid(ids));

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
        assertThat(plan.arms()).hasSize(256);
        assertThat(plan.pci() + plan.outside()).as("Arms = N = P + O").isEqualTo(256);
        assertThat(SearchPartitionPlanner.MAX_ARMS).isEqualTo(256);
    }

    /** Test Plan 18, nexus-w47y6.4: more than 256 collections is today's single statement, whatever the gate would say. */
    @Test
    void moreThan256Collections_isOver256_evenWhenTheGateWouldBeOpen() {
        long[] ids = IntStream.rangeClosed(1, 257).mapToLong(i -> i).toArray();
        Plan plan = planOfN(257, snapshot(1000, ids), new Pci().valid(ids));

        assertThat(plan.outcome()).isEqualTo(Outcome.OVER_256);
        assertThat(plan.arms()).isEmpty();
    }

    /** Arms = N = P + O holds for a mixed selection. */
    @Test
    void armsEqualNEqualPPlusO_forAMixedSelection() {
        Pci pci = new Pci().valid(1, 2, 3, 9);
        Plan plan = plan(selection(1, 2, 3, 9, 10, 11), snapshot(16, 1, 2, 3), pci);

        assertThat(plan.outcome()).isEqualTo(Outcome.PARTITIONED);
        assertThat(plan.arms()).hasSize(6);
        assertThat(plan.pci()).isEqualTo(4);
        assertThat(plan.outside()).isEqualTo(2);
        assertThat(plan.pci() + plan.outside()).isEqualTo(plan.arms().size());
        assertThat(plan.arms().stream().map(Arm::collection).collect(Collectors.toSet())).hasSize(6);
    }

    // ---- outcome precedence (nexus-w47y6.7): over_256, no_snapshot, over_cap, gate_shut ----

    @Test
    void precedence_over256BeatsNoSnapshot() {
        Plan plan = planOfN(257, Optional.empty(), new Pci());

        assertThat(plan.outcome()).isEqualTo(Outcome.OVER_256);
    }

    @Test
    void precedence_over256BeatsOverCapAndGateShut() {
        Plan plan = planOfN(257, Optional.of(new LeafRequiredSet(Set.of(1L), 300, 16, NOW)), new Pci());

        assertThat(plan.outcome()).isEqualTo(Outcome.OVER_256);
    }

    @Test
    void precedence_overCapBeatsGateShut() {
        // A snapshot over its cap whose members have no PCI: the cap reading is the one that is reported.
        var over = Optional.of(new LeafRequiredSet(Set.of(1L, 2L, 3L), 5, 3, NOW));
        Plan plan = plan(selection(1, 2, 3), over, new Pci());

        assertThat(plan.outcome()).isEqualTo(Outcome.OVER_CAP);
    }

    @Test
    void precedence_noSnapshotBeatsGateShut() {
        // With no snapshot there is nothing to compare the PCI set against.
        Plan plan = plan(selection(1, 2), Optional.empty(), new Pci());

        assertThat(plan.outcome()).isEqualTo(Outcome.NO_SNAPSHOT);
    }

    /** nexus-w47y6.7: the decision line carries the outcome as a lower-case word; each of the seven is distinct. */
    @Test
    void theOutcomeWireWords_areTheDecisionLinesVocabulary() {
        assertThat(Outcome.PARTITIONED.wire()).isEqualTo("partitioned");
        assertThat(Outcome.GATE_SHUT.wire()).isEqualTo("gate_shut");
        assertThat(Outcome.NO_SNAPSHOT.wire()).isEqualTo("no_snapshot");
        assertThat(Outcome.OVER_CAP.wire()).isEqualTo("over_cap");
        assertThat(Outcome.OVER_256.wire()).isEqualTo("over_256");
        assertThat(Outcome.OFF.wire()).isEqualTo("off");
        assertThat(Outcome.ERROR.wire()).isEqualTo("error");
    }

    // ---- NX_SEARCH_PARTITION (Technical Design, Off-switch) ----

    @Test
    void theOffSwitch_defaultsToOn_andOnlyOffTurnsItOff() {
        assertThat(SearchPartitionSettings.parseEnabled(null)).isTrue();
        assertThat(SearchPartitionSettings.parseEnabled("")).isTrue();
        assertThat(SearchPartitionSettings.parseEnabled("on")).isTrue();
        assertThat(SearchPartitionSettings.parseEnabled("off")).isFalse();
        assertThat(SearchPartitionSettings.parseEnabled(" off ")).isFalse();
    }

    // ---- the required set (nexus-w47y6.11: the id-half candidates; nexus-w47y6.9; nexus-w47y6.8) ----

    private static final IdPlanInputs GATE2 = new IdPlanInputs(true, Set.of());

    private static RegistryRow liveWithId(String name, long id) {
        return new RegistryRow(name, "live", "", id);
    }

    private static Optional<LeafRequiredSet> required(Map<String, Integer> counts, List<RegistryRow> registry,
                                                      PciSettings settings, IdPlanInputs ids, PciCatalog.Index... indexes) {
        return LeafRequiredSet.of(leaf(indexes), counts, registry, settings, ids, NOW);
    }

    private static PciCatalog.Index validId(long id) {
        return new PciCatalog.Index(PciCatalog.indexNameById(MODEL, TENANT, id), true, null, null, null, null, id);
    }

    /** nexus-w47y6.11: a live, unsuperseded collection with an id and at least B rows is in the set. */
    @Test
    void theRequiredSet_holdsTheLiveUnsupersededCollectionsAtB() {
        var set = required(Map.of("a", B, "b", B + 1), List.of(liveWithId("a", 1), liveWithId("b", 2)), settings(16), GATE2);

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactlyInAnyOrder(1L, 2L);
        assertThat(set.get().qualifyingCount()).isEqualTo(2);
        assertThat(set.get().cap()).isEqualTo(16);
        assertThat(set.get().computedAt()).isEqualTo(NOW);
    }

    /** nexus-w47y6.11: below B, not live, superseded: none of them is required. */
    @Test
    void theRequiredSet_leavesOutBelowBNotLiveAndSuperseded() {
        var registry = List.of(liveWithId("ok", 1), liveWithId("small", 2),
            new RegistryRow("quarantined", "quarantine", "", 3L),
            new RegistryRow("old", "live", "ok", 4L));
        var counts = Map.of("ok", B, "small", B - 1, "quarantined", B, "old", B);

        var set = required(counts, registry, settings(16), GATE2);

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactly(1L);
    }

    /** nexus-w47y6.11: the name half would build this one; the id half needs a registry id, so it is not required. */
    @Test
    void theRequiredSet_leavesOutACollectionWithNoRegistryId() {
        var registry = List.of(liveWithId("ok", 1), new RegistryRow("noid", "live", ""));
        var set = required(Map.of("ok", B, "noid", B), registry, settings(16), GATE2);

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactly(1L);
    }

    /** nexus-w47y6.11: a collection with a null-id chunk row gets no id build (PciReconcilePlanner.java:351-356), so it is not required. */
    @Test
    void theRequiredSet_leavesOutACollectionWithANullIdRow() {
        var registry = List.of(liveWithId("ok", 1), liveWithId("unstamped", 2));
        var set = required(Map.of("ok", B, "unstamped", B), registry, settings(16), new IdPlanInputs(true, Set.of("unstamped")));

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactly(1L);
    }

    /** nexus-w47y6.11: the id half waits for gate 2; until it holds nothing is required, and no snapshot is published. */
    @Test
    void theRequiredSet_isNotComputedBeforeGate2() {
        var set = required(Map.of("a", B), List.of(liveWithId("a", 1)), settings(16), new IdPlanInputs(false, Set.of()));

        assertThat(set).isEmpty();
    }

    /** nexus-w47y6.11: a collection that already holds a valid id index and still qualifies stays in the set. */
    @Test
    void theRequiredSet_keepsACollectionThatAlreadyHasItsIdIndex() {
        var registry = List.of(liveWithId("done", 1), liveWithId("todo", 2));
        var set = required(Map.of("done", B, "todo", B), registry, settings(16), GATE2, validId(1));

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactlyInAnyOrder(1L, 2L);
    }

    /** nexus-w47y6.11: a valid id index below half of B is dropped by the plan, so its collection is not required. */
    @Test
    void theRequiredSet_leavesOutACollectionWhoseIndexTheNextPlanDrops() {
        var registry = List.of(liveWithId("ok", 1), liveWithId("shrunk", 2));
        var set = required(Map.of("ok", B, "shrunk", B / 2 - 1), registry, settings(16), GATE2, validId(2));

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactly(1L);
    }

    /**
     * nexus-w47y6.11, RDR Leaf gate: past the per-leaf cap the qualifying count is the whole number and the cap rides with it, so the
     * gate reads over_cap; a capped set does not stand for the leaf.
     */
    @Test
    void theRequiredSet_countsEveryQualifier_pastTheCap() {
        var registry = IntStream.rangeClosed(1, 6).mapToObj(i -> liveWithId("c" + i, i)).toList();
        Map<String, Integer> counts = new HashMap<>();
        registry.forEach(r -> counts.put(r.name(), B));

        var set = required(counts, registry, settings(4), GATE2);

        assertThat(set).isPresent();
        assertThat(set.get().qualifyingCount()).isEqualTo(6);
        assertThat(set.get().cap()).isEqualTo(4);
    }

    /**
     * nexus-w47y6.9: a collection that crosses B in this pass is in the snapshot the pass publishes at its end, whether or not its
     * build in the same pass won a slot (the snapshot lists the qualifiers; the gate then reads the index set). Shutting the gate
     * on a failed, backed-off or no-slot build is the planner's snapshot-member-without-PCI case above.
     */
    @Test
    void theRequiredSet_listsACollectionThatCrossesBInThisPass() {
        var registry = List.of(liveWithId("old", 1), liveWithId("new", 2));
        var set = required(Map.of("old", B, "new", B), registry, settings(16), GATE2, validId(1));

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).contains(2L);
    }

    /**
     * nexus-w47y6.11, the name-index carve-out ({@code PciReconcilePlanner.planWithIds}: {@code nameIndexed && (n == 0 || n * 2 >= b)}):
     * a collection that still has a name index is required below B, at B/2 rows and at zero rows (a counting failure is never a drop),
     * because gate 3 needs an id index for every collection with a valid name index. Below B/2 the name plan drops its index, and with
     * no name index the same counts are not required.
     */
    @Test
    void theRequiredSet_carvesOutACollectionWithAKeptNameIndex_belowB() {
        var registry = List.of(liveWithId("half", 1), liveWithId("zero", 2), liveWithId("under", 3),
            liveWithId("bareHalf", 4), liveWithId("bareZero", 5), liveWithId("big", 6));
        Map<String, Integer> counts = Map.of("half", B / 2, "under", B / 2 - 1, "bareHalf", B / 2, "big", B);

        var set = required(counts, registry, settings(16), GATE2, valid("half"), valid("zero"), valid("under"));

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).as("with a name index: B/2 rows and zero rows are in; one below B/2 is not; "
            + "without a name index neither B/2 nor zero rows is in").containsExactlyInAnyOrder(1L, 2L, 6L);
    }

    /**
     * nexus-w47y6.11: the required set and the planner's id builds are two implementations of one candidate filter, so they are held
     * together here. With budget to spare the set is exactly the build targets plus the collections already holding their id index;
     * under a cap that trims the builds, every build target is still in the set.
     */
    @Test
    void everyIdBuildThePlannerChooses_isInTheRequiredSet_andTheSetHoldsNothingElseWhenTheBudgetIsAmple() {
        var registry = List.of(liveWithId("big1", 1), liveWithId("big2", 2), liveWithId("big3", 3), liveWithId("big4", 4),
            liveWithId("nameHalf", 5), liveWithId("nameZero", 6), liveWithId("under", 7), liveWithId("done", 8),
            liveWithId("unstamped", 9), new RegistryRow("noid", "live", ""), new RegistryRow("quar", "quarantine", "", 10L),
            new RegistryRow("old", "live", "big1", 11L));
        Map<String, Integer> counts = new HashMap<>();
        counts.put("big1", B + 1);
        counts.put("big2", B);
        counts.put("big3", B);
        counts.put("big4", B);
        counts.put("nameHalf", B / 2);
        counts.put("under", B - 1);
        counts.put("done", B);
        counts.put("unstamped", B);
        counts.put("noid", B);
        counts.put("quar", B);
        counts.put("old", B);
        var leaf = leaf(valid("nameHalf"), valid("nameZero"), validId(8));
        var ids = new IdPlanInputs(true, Set.of("unstamped"));

        for (int cap : new int[] {16, 3}) {
            var settings = settings(cap);
            Set<Long> builds = PciReconcilePlanner.planWithIds(leaf, counts, registry, Set.of(), null, settings, ids).actions().stream()
                .filter(a -> a instanceof Build b && b.byId()).map(a -> ((Build) a).collectionId()).collect(Collectors.toSet());
            var set = LeafRequiredSet.of(leaf, counts, registry, settings, ids, NOW);

            assertThat(builds).as("non-vacuity at cap %d: the planner builds ids", cap).isNotEmpty();
            assertThat(set).isPresent();
            assertThat(set.get().collectionIds()).as("every id build target is required, at cap %d", cap).containsAll(builds);
            if (cap == 16) {
                Set<Long> expected = new HashSet<>(builds);
                expected.add(8L);
                assertThat(set.get().collectionIds()).as("nothing else is required: the build targets and the one already indexed")
                    .isEqualTo(expected);
            }
        }
    }
}
