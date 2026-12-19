// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciRedRemedy.Decision;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Choice;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Remedy;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.OptionalDouble;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-enew7 step 2: what the remedy decides ({@link PciRedRemedy}), what the anchor says of it ({@link PciCatalog}), and what
 * the router reads of it ({@link PciExactRoute}). Pure; the substrate half is {@code PciRedRemedyIntegrationTest}.
 */
class PciRedRemedyTest {

    static final Instant AT = Instant.parse("2026-12-05T10:00:00Z");
    static final PciCatalog.Anchor BUILT = new PciCatalog.Anchor(AT, 110_000, 900_000_000L, PciCatalog.ORIGIN_BUILT, 4242L);
    static final String QID = "0123456789abcdef";

    @AfterEach
    void reset() {
        PciRedRemedyPolicy.resetForTests();
    }

    // -- the choice point ----------------------------------------------------------------------------------------

    /**
     * Sam chose option 1 of ask canary-remedy-pick: a read-only production read decides the remedy. The read (T2
     * conexus/canary-1-87-pci-read-2026-12-06) found code__1-87's leaf at (16,64) with ring recall 0.954 at ef 600 and 0.966 at
     * ef 1000, document-vector recall 1.0, and exact routing at 565 ms p50 warm (14.3 s for the cold first query). REBUILD ships; its
     * numbers moved from (32,200) to (16,200) after the partial-index planner measurement (pci-held-red): the planner skips
     * (32,200) on a partial index in a leaf of 455,000 rows (110,000 of them the index's), and uses (16,200).
     */
    @Test
    void theChoicePoint_shipsRebuildAt16And200_byDefault() {
        assertThat(PciRedRemedyPolicy.REMEDY).as("shipping a remedy is changing this constant, and nothing else").isEqualTo(Remedy.REBUILD);
        assertThat(PciRedRemedyPolicy.current().remedy()).isEqualTo(Remedy.REBUILD);
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        Decision d = PciRedRemedy.decide(PciRedRemedyPolicy.current(), BUILT);
        assertThat(d.kind()).isEqualTo(Decision.Kind.REBUILD);
        assertThat(d.params()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(PciRedRemedy.decide(PciRedRemedyPolicy.current(), null).reason()).as("no anchor: nothing to rebuild").isEqualTo("no_anchor");
    }

    @Test
    void noRemedy_isStillAChoiceATestCanPin() {
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciRedRemedy.decide(PciRedRemedyPolicy.current(), BUILT)).isEqualTo(Decision.NONE);
        assertThat(PciRedRemedy.decide(PciRedRemedyPolicy.current(), null)).as("no anchor: still nothing").isEqualTo(Decision.NONE);
    }

    @Test
    void aTestChoice_isInForceUntilReset() {
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciRedRemedyPolicy.current().remedy()).isEqualTo(Remedy.NONE);
        PciRedRemedyPolicy.resetForTests();
        assertThat(PciRedRemedyPolicy.current().remedy()).isEqualTo(Remedy.REBUILD);
    }

    @Test
    void thePolicysNumbers_areInPgvectorsRange_andAboveTheBuildsOwn() {
        var p = Choice.of(Remedy.REBUILD).rebuildAt();   // the constructor refuses what pgvector refuses
        assertThat(p.m()).as("m stays at the build's: the planner skips a partial index at a higher m").isGreaterThanOrEqualTo(PciBuilderSession.BUILD_M);
        assertThat(p.efConstruction()).isGreaterThan(PciBuilderSession.LEGACY_BUILD_EF_CONSTRUCTION);
        assertThat(p.atOrBelow(PciRedRemedy.LEGACY_BUILD)).as("stronger than the build's own on ef_construction").isFalse();
        assertThat(p.efConstruction()).isGreaterThanOrEqualTo(2 * p.m());
    }

    // -- decide --------------------------------------------------------------------------------------------------

    @Test
    void rebuild_rebuildsAnIndexAtTheDefaults_andNotOneAlreadyAtOrAboveTheTarget() {
        Choice rebuild = Choice.of(Remedy.REBUILD);
        Decision first = PciRedRemedy.decide(rebuild, BUILT);
        assertThat(first.kind()).isEqualTo(Decision.Kind.REBUILD);
        assertThat(first.params()).isEqualTo(rebuild.rebuildAt());

        Decision weaker = PciRedRemedy.decide(rebuild, BUILT.withBuildParams(new PciCatalog.BuildParams(24, 100)));
        assertThat(weaker.kind()).as("below the target on either number: rebuilt at the target").isEqualTo(Decision.Kind.REBUILD);

        Decision again = PciRedRemedy.decide(rebuild, BUILT.withBuildParams(rebuild.rebuildAt()));
        assertThat(again.kind()).isEqualTo(Decision.Kind.UNFIXABLE);
        assertThat(again.reason()).startsWith("rebuild_exhausted").contains("m=" + rebuild.rebuildAt().m());

        assertThat(PciRedRemedy.decide(rebuild, null).reason()).isEqualTo("no_anchor");
    }

    @Test
    void exactRoute_routesACollectionUpToItsBound_andNamesTheBoundWhenItIsOver() {
        Choice exact = new Choice(Remedy.EXACT_ROUTE, Choice.of(Remedy.NONE).rebuildAt(), 110_000);
        Decision at = PciRedRemedy.decide(exact, BUILT);
        assertThat(at.kind()).as("rows == bound is in").isEqualTo(Decision.Kind.ROUTE);
        assertThat(at.maxRows()).isEqualTo(110_000);

        Decision over = PciRedRemedy.decide(exact, new PciCatalog.Anchor(AT, 110_001, 1, PciCatalog.ORIGIN_BUILT, 1L));
        assertThat(over.kind()).isEqualTo(Decision.Kind.UNFIXABLE);
        assertThat(over.reason()).isEqualTo("too_large_for_exact rows=110001 max_rows=110000");

        assertThat(PciRedRemedy.decide(exact, null).reason()).isEqualTo("no_anchor");
    }

    // -- the anchor ----------------------------------------------------------------------------------------------

    @Test
    void anAnchorWithNoRemedyField_writesTheTextItAlwaysWrote() {
        String text = BUILT.toJson();
        assertThat(text).doesNotContain("build").doesNotContain("exact_route").doesNotContain("reason");
        assertThat(PciCatalog.parseAnchor(text)).contains(BUILT);
    }

    @Test
    void theBuildParameters_andTheExactRoute_areAdditiveFieldsThatRoundTrip() {
        var route = new PciCatalog.ExactRoute(Instant.parse("2026-12-05T11:00:00.123456Z"), 4242L, 110_000L, 150_000);
        var anchor = BUILT.withBuildParams(new PciCatalog.BuildParams(32, 200)).withExactRoute(route);
        String text = anchor.toJson();

        assertThat(text).contains("\"build\":{\"m\":32,\"ef_construction\":200}")
            .contains("\"exact_route\":{\"at\":\"2026-12-05T11:00:00.123456Z\",\"relfilenode\":4242,\"rows\":110000,\"max_rows\":150000}");
        assertThat(PciCatalog.parseAnchor(text)).contains(anchor);
        assertThat(anchor.withRelfilenode(9L).buildParams()).as("carried through a stamp").isEqualTo(anchor.buildParams());
        assertThat(anchor.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID))).exactRoute())
            .as("carried through red_unfixed").isEqualTo(route);
        assertThat(anchor.sameFigures(BUILT)).as("figures are when, rows, bytes and origin").isTrue();
    }

    @Test
    void aMalformedRemedyField_readsAsNone_andNeverMakesTheAnchorUnparseable() {
        for (String bad : new String[] {"1", "\"x\"", "{}", "{\"m\":1,\"ef_construction\":200}", "{\"m\":32,\"ef_construction\":10}",
            "{\"m\":\"32\",\"ef_construction\":200}", "{\"m\":32}", "{\"m\":101,\"ef_construction\":1000}"}) {
            assertThat(PciCatalog.parseAnchor(BUILT.toJson().replace("}", ",\"build\":" + bad + "}"))).as(bad)
                .hasValueSatisfying(a -> assertThat(a.buildParams()).isNull());
        }
        for (String bad : new String[] {"1", "{}", "{\"at\":\"yesterday\",\"relfilenode\":1,\"rows\":1,\"max_rows\":1}",
            "{\"at\":\"2026-12-05T11:00:00Z\",\"relfilenode\":1,\"rows\":1,\"max_rows\":0}",
            "{\"at\":\"2026-12-05T11:00:00Z\",\"relfilenode\":-1,\"rows\":1,\"max_rows\":5}",
            "{\"at\":\"2026-12-05T11:00:00Z\",\"relfilenode\":1,\"rows\":1}"}) {
            assertThat(PciCatalog.parseAnchor(BUILT.toJson().replace("}", ",\"exact_route\":" + bad + "}"))).as(bad)
                .hasValueSatisfying(a -> assertThat(a.exactRoute()).isNull());
        }
        assertThatThrownBy(() -> new PciCatalog.BuildParams(32, 63)).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new PciCatalog.BuildParams(1, 64)).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void redUnfixedsReason_isOptional_roundTrips_andIsNotTakenFromTextThatCouldInjectJson() {
        var red = new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID), "rebuild_exhausted m=32 ef_construction=200");
        var anchor = BUILT.withRedUnfixed(red);

        assertThat(anchor.toJson()).contains("\"reason\":\"rebuild_exhausted m=32 ef_construction=200\"");
        assertThat(PciCatalog.parseAnchor(anchor.toJson())).contains(anchor);
        assertThat(BUILT.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID))).toJson())
            .as("no reason, no field: the text of the step 1 engine").doesNotContain("reason");
        assertThatThrownBy(() -> new PciCatalog.RedUnfixed(AT, 1, 1, List.of(QID), "a\"b")).isInstanceOf(IllegalArgumentException.class);
        // a reason in the stored text that this engine would refuse reads as none, and the field still reads
        String hostile = anchor.toJson().replace("rebuild_exhausted m=32 ef_construction=200", "x\\\"y");
        assertThat(PciCatalog.parseAnchor(hostile)).hasValueSatisfying(a -> {
            assertThat(a.redUnfixed()).isNotNull();
            assertThat(a.redUnfixed().reason()).isNull();
        });
    }

    @Test
    void theBuildParameters_compare_onBothNumbers_andTakeTheStrongerOfEach() {
        assertThat(new PciCatalog.BuildParams(32, 200).atLeast(new PciCatalog.BuildParams(32, 200))).isTrue();
        assertThat(new PciCatalog.BuildParams(32, 100).atLeast(new PciCatalog.BuildParams(32, 200))).isFalse();
        assertThat(new PciCatalog.BuildParams(16, 64).atOrBelow(new PciCatalog.BuildParams(16, 64))).isTrue();
        assertThat(new PciCatalog.BuildParams(16, 100).atOrBelow(new PciCatalog.BuildParams(16, 64))).isFalse();
        assertThat(new PciCatalog.BuildParams(40, 100).max(new PciCatalog.BuildParams(32, 200)))
            .isEqualTo(new PciCatalog.BuildParams(40, 200));
    }

    // -- the rebuild target (nexus-enew7 review round 1) -----------------------------------------------------------------

    @Test
    void aRebuildTarget_atOrBelowTheBuildsOwn_isRefused() {
        var none = Choice.of(Remedy.NONE).rebuildAt();
        for (var weak : List.of(new PciCatalog.BuildParams(16, 64), new PciCatalog.BuildParams(8, 64), new PciCatalog.BuildParams(4, 8),
            new PciCatalog.BuildParams(16, 40), new PciCatalog.BuildParams(16, 100), new PciCatalog.BuildParams(16, 128))) {
            assertThatThrownBy(() -> new Choice(Remedy.REBUILD, weak, 1000)).as(weak.toString())
                .isInstanceOf(IllegalArgumentException.class);
        }
        assertThat(new Choice(Remedy.REBUILD, new PciCatalog.BuildParams(16, 150), 1000).rebuildAt().efConstruction()).isEqualTo(150);
        assertThat(new Choice(Remedy.REBUILD, new PciCatalog.BuildParams(17, 64), 1000).rebuildAt().m()).isEqualTo(17);
        assertThat(none.atOrBelow(PciRedRemedy.LEGACY_BUILD)).isFalse();
    }

    @Test
    void aRebuild_neverWeakensEitherNumberOfWhatTheIndexHas() {
        Choice rebuild = Choice.of(Remedy.REBUILD);   // (16, 200)
        Decision d = PciRedRemedy.decide(rebuild, BUILT.withBuildParams(new PciCatalog.BuildParams(40, 100)));
        assertThat(d.kind()).isEqualTo(Decision.Kind.REBUILD);
        assertThat(d.params()).isEqualTo(new PciCatalog.BuildParams(40, 200));

        Decision stronger = PciRedRemedy.decide(rebuild, BUILT.withBuildParams(new PciCatalog.BuildParams(40, 300)));
        assertThat(stronger.kind()).as("already above the target on both: nothing to rebuild to").isEqualTo(Decision.Kind.UNFIXABLE);
        assertThat(stronger.reason()).isEqualTo("rebuild_exhausted m=40 ef_construction=300");
    }

    @Test
    void aRebuild_withNoBuildRecorded_neverDropsBelowTheDefaultsOnEitherNumber() {
        // (8, 200): m below the default 16, ef_construction above the default 64
        Decision d = PciRedRemedy.decide(new Choice(Remedy.REBUILD, new PciCatalog.BuildParams(8, 200), 1000), BUILT);
        assertThat(d.kind()).isEqualTo(Decision.Kind.REBUILD);
        assertThat(d.params()).isEqualTo(new PciCatalog.BuildParams(PciBuilderSession.BUILD_M, 200));
    }

    @Test
    void onlyTheOutcomesThatSayNothingAboutTheIndex_areRetryable() {
        for (var o : PciBuilderSession.DdlOutcome.values()) {
            boolean expected = o == PciBuilderSession.DdlOutcome.BUSY || o == PciBuilderSession.DdlOutcome.CONNECTION_LOST
                || o == PciBuilderSession.DdlOutcome.INACTIVE || o == PciBuilderSession.DdlOutcome.SKIPPED_MIGRATION;
            assertThat(PciRedRemedy.retryable(o)).as(o.name()).isEqualTo(expected);
        }
    }

    // -- the hold (nexus-enew7 review round 1) -----------------------------------------------------------------------------

    @Test
    void aHeldRedUnfixed_liftsOnceWhenARemedyIsConfigured_andNotUnderNone() {
        var red = new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID));
        var held = BUILT.withRedUnfixed(red);
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));   // the no-remedy hold is what this half pins
        assertThat(PciReindexPolicy.redUnfixedHolds(held, List.of(QID), 110_000)).as("under NONE: today's hold").isTrue();

        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.REBUILD));
        assertThat(PciReindexPolicy.redUnfixedHolds(held, List.of(QID), 110_000)).as("a remedy is due").isFalse();
        // what the remedy's own run wrote holds it again
        assertThat(PciReindexPolicy.redUnfixedHolds(BUILT.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID),
            "rebuild_exhausted m=32 ef_construction=200")), List.of(QID), 110_000)).isTrue();
        assertThat(PciReindexPolicy.redUnfixedHolds(held.withBuildParams(new PciCatalog.BuildParams(32, 200)), List.of(QID), 110_000))
            .isTrue();
        assertThat(PciReindexPolicy.redUnfixedHolds(held.withExactRoute(new PciCatalog.ExactRoute(AT, 4242L, 1L, 10)), List.of(QID),
            110_000)).isTrue();
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciReindexPolicy.redUnfixedHolds(held, List.of(QID), 110_000)).isTrue();
    }

    private static final String ROLLED_BACK = PciRedRemedy.ROLLED_BACK + " m=16 ef_construction=200";

    /**
     * A hold recorded by a rollback says the planner does not use the remedy's index at this size. A new red query does not change
     * that, so it does not lift the hold; the collection's growth (10%) does, as does a rebuild. Every other reason keeps the rule
     * that a red query the field does not list lifts it.
     */
    @Test
    void aRolledBackHold_liftsOnGrowth_notOnANewRedQuery() {
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.REBUILD));
        var rolledBack = BUILT.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID), ROLLED_BACK));
        String other = "fedcba9876543210";

        assertThat(PciReindexPolicy.redUnfixedHolds(rolledBack, List.of(QID, other), 110_000))
            .as("a new red query on the same graph and size").isTrue();
        assertThat(PciReindexPolicy.redUnfixedHolds(rolledBack, List.of(other), 120_999)).as("growth below 10%").isTrue();
        assertThat(PciReindexPolicy.redUnfixedHolds(rolledBack, List.of(QID, other), 121_000)).as("growth of 10%").isFalse();
        assertThat(PciReindexPolicy.redUnfixedHolds(rolledBack.withRelfilenode(7L), List.of(QID), 110_000)).as("rebuilt since").isFalse();
        assertThat(PciReindexPolicy.redUnfixedHolds(rolledBack, List.of(), 110_000)).as("no red query is known").isFalse();

        var exhausted = BUILT.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID),
            "rebuild_exhausted m=32 ef_construction=200"));
        assertThat(PciReindexPolicy.redUnfixedHolds(exhausted, List.of(QID, other), 110_000))
            .as("any other reason: a new red query is a new cause").isFalse();
    }

    private static PciReindexPolicy.Candidate unused(PciCatalog.Anchor anchor, java.time.Instant lastRed, String reason) {
        return unused(anchor, lastRed, reason, "top=\"Seq Scan\"", null);
    }

    private static PciReindexPolicy.Candidate unused(PciCatalog.Anchor anchor, java.time.Instant lastRed, String reason,
                                                     String detail, List<String> redQueries) {
        return new PciReindexPolicy.Candidate("pci_x", "c", 1024, anchor, 900_000_000L, 110_000, 0, java.util.OptionalLong.empty(),
            false, PciCanary.State.UNMEASURED, 10, lastRed, false, OptionalDouble.empty(), redQueries, reason, detail);
    }

    /**
     * An index the remedy rebuilt at its numbers that the canary reads unused is a rollback that did not land: it fires a day after
     * the anchor, and only for that reason, that policy and those numbers.
     */
    @Test
    void aRebuiltIndexTheCanaryReadsUnused_owesItsRollback_aDayOnAndNotOtherwise() {
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.REBUILD));
        var rebuilt = BUILT.withBuildParams(new PciCatalog.BuildParams(16, 200));
        var due = AT.plus(java.time.Duration.ofHours(25));

        assertThat(PciReindexPolicy.trigger(unused(rebuilt, null, PciCanary.INDEX_NOT_USED), due))
            .contains(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK);
        assertThat(PciReindexPolicy.trigger(unused(rebuilt, null, PciCanary.INDEX_NOT_USED), AT.plus(java.time.Duration.ofHours(23))))
            .as("the anchor is under a day old").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(rebuilt, due.minus(java.time.Duration.ofHours(1)), PciCanary.INDEX_NOT_USED), due))
            .as("the engine tried within the day").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(rebuilt, null, PciCanary.ERROR), due)).as("unmeasured for another reason").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(rebuilt, null, null), due)).as("no reason").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(BUILT, null, PciCanary.INDEX_NOT_USED), due))
            .as("never rebuilt by the remedy: a default build is not this rule's").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(BUILT.withBuildParams(PciRedRemedy.LEGACY_BUILD), null,
            PciCanary.INDEX_NOT_USED), due)).as("an index at the build's own numbers has no rebuild to roll back").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(BUILT.withBuildParams(new PciCatalog.BuildParams(16, 100)), null,
            PciCanary.INDEX_NOT_USED), due)).as("any build above the build's own numbers is a remedy's, whatever the policy says now")
            .contains(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK);
        assertThat(PciReindexPolicy.trigger(unused(rebuilt.withExactRoute(new PciCatalog.ExactRoute(AT, 4242L, 1L, 10)), null,
            PciCanary.INDEX_NOT_USED), due)).as("a routed index is unmeasured for the route").isEmpty();
        assertThat(PciReindexPolicy.trigger(unused(rebuilt, null, PciCanary.INDEX_NOT_USED, PciCanary.ROUTED_EXACT, null), due))
            .as("the router sent the statement exact: the index is healthy, not skipped").isEmpty();
        var held = rebuilt.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID),
            "rebuild_exhausted m=32 ef_construction=200"));
        assertThat(PciReindexPolicy.trigger(unused(held, null, PciCanary.INDEX_NOT_USED, "top=\"Seq Scan\"", List.of(QID)),
            due.plus(java.time.Duration.ofDays(30)))).as("a hold with red queries changes nothing")
            .contains(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK);
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciReindexPolicy.trigger(unused(rebuilt, null, PciCanary.INDEX_NOT_USED), due)).as("no remedy in force").isEmpty();
    }

    private static final Choice SIXTEEN_200 = new Choice(Remedy.REBUILD, new PciCatalog.BuildParams(16, 200), PciRedRemedyPolicy.EXACT_ROUTE_MAX_ROWS);

    private static PciCatalog.Anchor heldWith(String reason) {
        return BUILT.withRedUnfixed(new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID), reason));
    }

    /**
     * A hold that names the pair the planner skipped, when the policy's pair is another, predates the policy: it does not hold, so
     * the remedy tries the policy's pair once (its outcome writes a new hold). One at the policy's own pair holds.
     */
    @Test
    void aRolledBackHold_atAPairThePolicyHasLeft_isStale_andLiftsOnce() {
        PciRedRemedyPolicy.overrideForTests(SIXTEEN_200);
        assertThat(PciReindexPolicy.redUnfixedHolds(heldWith("rebuild_unused_rolled_back m=32 ef_construction=200"), List.of(QID), 110_000))
            .as("32/200 was skipped; the policy is 16/200 now").isFalse();
        assertThat(PciReindexPolicy.redUnfixedHolds(heldWith("rebuild_unused_rolled_back m=16 ef_construction=200"), List.of(QID), 110_000))
            .as("the policy's own pair was skipped").isTrue();
        assertThat(PciReindexPolicy.redUnfixedHolds(heldWith("rebuild_unused_rolled_back m=24 ef_construction=100"), List.of(QID), 110_000))
            .as("any other pair").isFalse();
    }

    @Test
    void aStaleRolledBackHold_isStillHeldWhenNoRemedyIsInForce_orTheReasonIsNotTheTriedPair() {
        var stale = heldWith("rebuild_unused_rolled_back m=32 ef_construction=200");
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciReindexPolicy.redUnfixedHolds(stale, List.of(QID), 110_000)).as("no REBUILD in force: nothing to retry").isTrue();
        PciRedRemedyPolicy.overrideForTests(SIXTEEN_200);
        // _unmeasured records the pair it restored, not the pair it tried; a rollback failure is rollbackOwed's; a malformed one is today's rule
        for (String reason : new String[] {"rebuild_unused_rolled_back_unmeasured m=16 ef_construction=64",
            "rebuild_unused_rolled_back_unmeasured m=32 ef_construction=200", "rebuild_unused_rollback_busy",
            "rebuild_unused_rolled_back", "rebuild_unused_rolled_back m=x ef_construction=200",
            "rebuild_unused_rolled_back m=32 ef_construction=200 extra", "rebuild_unused_rolled_back m=32  ef_construction=200"}) {
            assertThat(PciReindexPolicy.redUnfixedHolds(heldWith(reason), List.of(QID), 110_000)).as(reason).isTrue();
        }
    }

    @Test
    void aFreshHoldAtThePolicyPair_keepsTheRolledBackRule_growthLiftsIt() {
        PciRedRemedyPolicy.overrideForTests(SIXTEEN_200);
        var fresh = heldWith("rebuild_unused_rolled_back m=16 ef_construction=200");
        assertThat(PciReindexPolicy.redUnfixedHolds(fresh, List.of(QID, "fedcba9876543210"), 110_000)).isTrue();
        assertThat(PciReindexPolicy.redUnfixedHolds(fresh, List.of(QID), 121_000)).isFalse();
    }

    /** An index already above the policy's pair is rebuilt to its own stronger pair, so a hold at that pair is not stale (no daily retry loop). */
    @Test
    void aRolledBackHold_atThePairTheRemedyWouldTryForThisIndex_isNotStale() {
        PciRedRemedyPolicy.overrideForTests(SIXTEEN_200);
        var above = heldWith("rebuild_unused_rolled_back m=40 ef_construction=200").withBuildParams(new PciCatalog.BuildParams(40, 100));
        assertThat(PciRedRemedy.decide(PciRedRemedyPolicy.current(), above).params()).isEqualTo(new PciCatalog.BuildParams(40, 200));
        assertThat(PciReindexPolicy.redUnfixedHolds(above, List.of(QID), 110_000)).isTrue();
    }

    /** The hold's reason is written and read by one formatter: what the rollback writes, the staleness rule parses back. */
    @Test
    void theRolledBackReason_roundTrips_andOtherReasonsDoNotParse() {
        for (var pair : List.of(new PciCatalog.BuildParams(16, 200), new PciCatalog.BuildParams(32, 200), new PciCatalog.BuildParams(100, 1000))) {
            assertThat(PciRedRemedy.triedPair(PciRedRemedy.rolledBackReason(pair))).as(pair.toString()).contains(pair);
        }
        assertThat(PciRedRemedy.rolledBackReason(new PciCatalog.BuildParams(32, 200))).isEqualTo("rebuild_unused_rolled_back m=32 ef_construction=200");
        for (String other : new String[] {null, "", "rebuild_exhausted m=16 ef_construction=200", "rebuild_unused_rollback_busy",
            "rebuild_unused_rolled_back_unmeasured m=16 ef_construction=64", "rebuild_unused_rolled_back",
            "rebuild_unused_rolled_back m=1 ef_construction=200", "rebuild_unused_rolled_back m=16 ef_construction=200 "}) {
            assertThat(PciRedRemedy.triedPair(other)).as(String.valueOf(other)).isEmpty();
        }
    }

    /**
     * A rebuild that stands at a pair the policy has left (a rollback of it failed, at a day when the policy said 32/200) is still
     * owed its rollback: the index is unused whatever the policy is now.
     */
    @Test
    void aRebuildLeftAtAPairThePolicyHasLeft_stillOwesItsRollback() {
        PciRedRemedyPolicy.overrideForTests(SIXTEEN_200);
        var left = BUILT.withBuildParams(new PciCatalog.BuildParams(32, 200));
        var due = AT.plus(java.time.Duration.ofHours(25));
        assertThat(PciReindexPolicy.rollbackOwed(unused(left, null, PciCanary.INDEX_NOT_USED), due)).isTrue();
        assertThat(PciReindexPolicy.trigger(unused(left, null, PciCanary.INDEX_NOT_USED), due))
            .contains(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK);
        assertThat(PciReindexPolicy.rollbackOwed(unused(left, null, PciCanary.INDEX_NOT_USED), AT.plus(java.time.Duration.ofHours(23))))
            .as("the day floor still applies").isFalse();
        assertThat(PciReindexPolicy.rollbackOwed(unused(BUILT, null, PciCanary.INDEX_NOT_USED), due)).as("no build recorded").isFalse();
        assertThat(PciReindexPolicy.rollbackOwed(unused(BUILT.withBuildParams(PciRedRemedy.LEGACY_BUILD), null, PciCanary.INDEX_NOT_USED), due))
            .as("the build's own pair").isFalse();
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciReindexPolicy.rollbackOwed(unused(left, null, PciCanary.INDEX_NOT_USED), due)).as("no remedy in force").isFalse();
    }

    // -- a new build's own pair (nexus-w47y6.1) ---------------------------------------------------------------------

    private static final PciCatalog.Anchor NEW_BUILT = BUILT.withBuildParams(PciRedRemedy.NEW_BUILD);

    @Test
    void aNewBuildIsAt16And128_theLegacyMeaningStays16And64_andNeitherIsTheRemedys() {
        assertThat(PciRedRemedy.NEW_BUILD).isEqualTo(new PciCatalog.BuildParams(16, 128));
        assertThat(PciRedRemedy.LEGACY_BUILD).as("an anchor with no build field still means this").isEqualTo(new PciCatalog.BuildParams(16, 64));
        assertThat(PciBuilderSession.NEW_BUILD_EF_CONSTRUCTION).isEqualTo(128);
        assertThat(PciBuilderSession.LEGACY_BUILD_EF_CONSTRUCTION).isEqualTo(64);

        assertThat(PciRedRemedy.remedied(BUILT)).as("no build field").isFalse();
        assertThat(PciRedRemedy.remedied(NEW_BUILT)).as("a new build").isFalse();
        assertThat(PciRedRemedy.remedied(BUILT.withBuildParams(PciRedRemedy.LEGACY_BUILD))).isFalse();
        assertThat(PciRedRemedy.remedied(BUILT.withBuildParams(new PciCatalog.BuildParams(16, 200)))).isTrue();
        assertThat(PciRedRemedy.remedied(BUILT.withBuildParams(new PciCatalog.BuildParams(16, 100)))).as("an earlier policy's pair").isTrue();
        assertThat(PciRedRemedy.remedied(BUILT.withBuildParams(new PciCatalog.BuildParams(32, 200)))).isTrue();
    }

    @Test
    void aNewBuildsAnchor_roundTripsItsBuildField() {
        String text = NEW_BUILT.toJson();
        assertThat(text).contains("\"build\":{\"m\":16,\"ef_construction\":128}");
        assertThat(PciCatalog.parseAnchor(text)).hasValueSatisfying(a -> assertThat(a.buildParams()).isEqualTo(PciRedRemedy.NEW_BUILD));
    }

    /** It still gets its first remedy: the rebuild at the policy's 16/200, which is stronger than the 128 it has. */
    @Test
    void aNewBuild_stillGetsItsFirstRemedy_atThePolicysPair() {
        Decision d = PciRedRemedy.decide(PciRedRemedyPolicy.current(), NEW_BUILT);
        assertThat(d.kind()).isEqualTo(Decision.Kind.REBUILD);
        assertThat(d.params()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(PciRedRemedy.decide(PciRedRemedyPolicy.current(), NEW_BUILT.withBuildParams(new PciCatalog.BuildParams(16, 200))).reason())
            .as("a second remedy would not be stronger").startsWith("rebuild_exhausted");
    }

    @Test
    void aNewBuild_isOwedNoRollback_butARemedyRebuildIs() {
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.REBUILD));
        var due = AT.plus(java.time.Duration.ofHours(25));
        assertThat(PciReindexPolicy.rollbackOwed(unused(NEW_BUILT, null, PciCanary.INDEX_NOT_USED), due)).isFalse();
        assertThat(PciReindexPolicy.trigger(unused(NEW_BUILT, null, PciCanary.INDEX_NOT_USED), due)).isEmpty();
        assertThat(PciReindexPolicy.rollbackOwed(unused(NEW_BUILT.withBuildParams(new PciCatalog.BuildParams(16, 200)), null,
            PciCanary.INDEX_NOT_USED), due)).as("the remedy's own rebuild").isTrue();
    }

    /** A hold written before a remedy was configured lifts for a new build as for a legacy one: its anchor records no remedy outcome. */
    @Test
    void aNewBuildsRedHold_liftsWhenARemedyIsDue_asALegacyOneDoes() {
        var hold = new PciCatalog.RedUnfixed(AT, 4242L, 110_000, List.of(QID), null);
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.NONE));
        assertThat(PciReindexPolicy.redUnfixedHolds(NEW_BUILT.withRedUnfixed(hold), List.of(QID), 110_000)).as("no remedy: today's hold").isTrue();
        PciRedRemedyPolicy.overrideForTests(Choice.of(Remedy.REBUILD));
        assertThat(PciReindexPolicy.redUnfixedHolds(NEW_BUILT.withRedUnfixed(hold), List.of(QID), 110_000)).as("a remedy is due").isFalse();
        assertThat(PciReindexPolicy.redUnfixedHolds(BUILT.withRedUnfixed(hold), List.of(QID), 110_000)).as("as a legacy build").isFalse();
        assertThat(PciReindexPolicy.redUnfixedHolds(
            NEW_BUILT.withBuildParams(new PciCatalog.BuildParams(16, 200)).withRedUnfixed(hold), List.of(QID), 110_000))
            .as("the remedy already ran").isTrue();
    }

    @Test
    void theInstallReference_countsANewBuild_atTheSameBytesPerRow() {
        var legacy = new PciCatalog.Anchor(AT, 1000, 8_200_000L, PciCatalog.ORIGIN_BUILT, 1L);
        var fresh = new PciCatalog.Anchor(AT, 1000, 8_200_000L, PciCatalog.ORIGIN_BUILT, 2L).withBuildParams(PciRedRemedy.NEW_BUILD);
        var rebuilt = new PciCatalog.Anchor(AT, 1000, 16_400_000L, PciCatalog.ORIGIN_BUILT, 3L).withBuildParams(new PciCatalog.BuildParams(16, 200));

        assertThat(PciReindexPolicy.installReference(1024, List.of(fresh))).as("a new build alone is the reference, not the fallback")
            .hasValue(8_200.0);
        assertThat(PciReindexPolicy.installReference(384, List.of(fresh))).as("so it exists at a dimension with no fallback").hasValue(8_200.0);
        assertThat(PciReindexPolicy.installReference(1024, List.of(legacy, fresh, rebuilt))).hasValue(8_200.0);
        assertThat(PciReindexPolicy.installReference(384, List.of(rebuilt))).as("a remedy's rebuild is not").isEmpty();
    }

    @Test
    void theReloptionsAreReadIntoABuildPair_andOnlyAStrongerThanLegacyOneIsRecorded() {
        assertThat(PciAnchorReads.buildOf("{m=16,ef_construction=128}")).isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(PciAnchorReads.buildOf("{ef_construction=128}")).as("pgvector's default m").isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(PciAnchorReads.buildOf(null)).as("no options: pgvector's defaults").isEqualTo(PciRedRemedy.LEGACY_BUILD);
        assertThat(PciAnchorReads.buildOf("{fillfactor=50}")).isEqualTo(PciRedRemedy.LEGACY_BUILD);
        assertThat(PciAnchorReads.buildOf("{m=1,ef_construction=1}")).as("out of pgvector's range").isNull();
        assertThat(PciRedRemedy.recordable(PciRedRemedy.NEW_BUILD)).isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(PciRedRemedy.recordable(PciRedRemedy.LEGACY_BUILD)).as("legacy is no field").isNull();
        assertThat(PciRedRemedy.recordable(new PciCatalog.BuildParams(4, 8))).as("weaker than legacy: the defaults").isNull();
        for (var other : List.of(new PciCatalog.BuildParams(16, 100), new PciCatalog.BuildParams(16, 200), new PciCatalog.BuildParams(32, 64),
            new PciCatalog.BuildParams(32, 200))) {
            assertThat(PciRedRemedy.recordable(other)).as("not a pair the engine builds: " + other).isNull();
        }
        assertThat(PciRedRemedy.recordable(null)).isNull();
    }

    @Test
    void priorBuild_roundTripsAndIsCarried() {
        var a = BUILT.withBuildParams(new PciCatalog.BuildParams(16, 200)).withPriorBuild(PciRedRemedy.NEW_BUILD);
        assertThat(a.toJson()).contains("\"prior_build\":{\"m\":16,\"ef_construction\":128}");
        assertThat(PciCatalog.parseAnchor(a.toJson())).hasValueSatisfying(p -> assertThat(p.priorBuild()).isEqualTo(PciRedRemedy.NEW_BUILD));
        assertThat(a.withRelfilenode(9L).withRedUnfixed(null).priorBuild()).isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(new PciAnchorLedger(java.time.Clock.systemUTC(), d -> OptionalDouble.empty(), n -> false).carry(a, BUILT).priorBuild())
            .as("a REINDEX carries it").isEqualTo(PciRedRemedy.NEW_BUILD);
    }

    /** The classification is a table of the pairs a build has ever recorded, so a later bump of {@code NEW_BUILD} cannot reclassify 16/128 anchors. */
    @Test
    void theBuildPairs_areATable_thatHoldsTheNewBuild_andNoRebuildTarget() {
        assertThat(PciRedRemedy.isBuildPair(PciRedRemedy.NEW_BUILD)).as("NEW_BUILD must be in the table").isTrue();
        assertThat(PciRedRemedy.isBuildPair(new PciCatalog.BuildParams(16, 128))).as("16/128 stays a build's pair whatever NEW_BUILD is").isTrue();
        assertThat(PciRedRemedy.isBuildPair(PciRedRemedy.LEGACY_BUILD)).isTrue();
        assertThat(PciRedRemedy.isBuildPair(new PciCatalog.BuildParams(8, 32))).as("at or below 16/64").isTrue();
        assertThat(PciRedRemedy.isBuildPair(new PciCatalog.BuildParams(16, 100))).isFalse();
        assertThat(PciRedRemedy.isBuildPair(new PciCatalog.BuildParams(32, 64))).isFalse();
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isNotNull();
        assertThat(PciRedRemedy.isBuildPair(PciRedRemedyPolicy.current().rebuildAt())).as("no rebuild target is a build's pair").isFalse();
        for (var pair : PciRedRemedy.BUILT_PAIRS) {
            assertThatThrownBy(() -> new Choice(Remedy.REBUILD, pair, 1000)).as("a Choice at " + pair).isInstanceOf(IllegalArgumentException.class);
        }
    }

    // -- the router ----------------------------------------------------------------------------------------------

    @Test
    void theRouter_readsTheRouteOnlyWhileTheIndexIsTheOneItNames() {
        var route = new PciCatalog.ExactRoute(AT, 4242L, 110_000L, 150_000);
        assertThat(PciExactRoute.maxRows(Optional.of(BUILT.withExactRoute(route)))).isEqualTo(150_000);
        assertThat(PciExactRoute.maxRows(Optional.of(BUILT))).as("no route").isZero();
        assertThat(PciExactRoute.maxRows(Optional.empty())).isZero();
        assertThat(PciExactRoute.maxRows(null)).isZero();
        assertThat(PciExactRoute.maxRows(Optional.of(BUILT.withRelfilenode(7L).withExactRoute(route))))
            .as("the index was rebuilt since: the route is over").isZero();
        assertThat(PciExactRoute.maxRows(Optional.of(new PciCatalog.Anchor(AT, 1, 1, PciCatalog.ORIGIN_BUILT, null, null, null, route))))
            .as("an anchor not yet stamped with a relfilenode names no index").isZero();
    }

    // -- the bound's ceiling (found by the 110k measurement: a bound of Integer.MAX_VALUE wrapped the probe's limit negative) ---

    @Test
    void theRouterProbe_neverWrapsItsLimitNegative_whateverTheBound() {
        // RDR-229 P4.0 stage B: the probe selects by id only and resolves a by-name selector to ids in ctx
        // (PgVectorRepository.probeSelectedRowsQuery), so ctx must answer that registry read: label "c" is id 424242.
        var plain = org.jooq.impl.DSL.using(org.jooq.SQLDialect.POSTGRES);
        var cc = dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
        var ctx = org.jooq.impl.DSL.using(new org.jooq.tools.jdbc.MockConnection(exec -> {
            var r = plain.newResult(cc.NAME, cc.COLLECTION_ID);
            r.add(plain.newRecord(cc.NAME, cc.COLLECTION_ID).values("c", 424242L));
            return new org.jooq.tools.jdbc.MockResult[] {new org.jooq.tools.jdbc.MockResult(1, r)};
        }), org.jooq.SQLDialect.POSTGRES);
        for (int bound : new int[] {20_000, Integer.MAX_VALUE - 1, Integer.MAX_VALUE}) {
            String sql = ctx.renderInlined(PgVectorRepository.probeSelectedRowsQuery(ctx, 1024,
                CollectionSelector.byName(List.of("c")), "voyage-code-3", "t", bound));
            assertThat(sql).as("bound " + bound).contains(bound == 20_000 ? "fetch next 20001 rows" : "fetch next 2147483647 rows");
            assertThat(sql).as("non-vacuity: the probe selects the id the label resolved to").contains("424242");
        }
    }

    @Test
    void aRouteBound_aboveTheRoutersOwnCeiling_isRefusedByTheChoice_andReadsAsNoRouteFromTheAnchor() {
        int ceiling = dev.nexus.service.db.PgSession.SEARCH_EXACT_MAX_ROWS_MAX;
        assertThatThrownBy(() -> new Choice(Remedy.EXACT_ROUTE, Choice.of(Remedy.NONE).rebuildAt(), ceiling + 1))
            .isInstanceOf(IllegalArgumentException.class);
        assertThat(new Choice(Remedy.EXACT_ROUTE, Choice.of(Remedy.NONE).rebuildAt(), ceiling).exactMaxRows()).isEqualTo(ceiling);
        assertThatThrownBy(() -> new PciCatalog.ExactRoute(AT, 1L, 1L, ceiling + 1)).isInstanceOf(IllegalArgumentException.class);
        String hostile = BUILT.toJson().replace("}", ",\"exact_route\":{\"at\":\"2026-12-05T11:00:00Z\",\"relfilenode\":4242,"
            + "\"rows\":1,\"max_rows\":2147483647}}");
        assertThat(PciCatalog.parseAnchor(hostile)).hasValueSatisfying(a -> assertThat(a.exactRoute()).isNull());
    }

    // -- the install reference -----------------------------------------------------------------------------------

    @Test
    void theInstallReference_isTheDefaultBuildsSize_notAGraphRebuiltAtOtherParameters() {
        var plain = new PciCatalog.Anchor(AT, 1000, 8_200_000L, PciCatalog.ORIGIN_BUILT, 1L);
        var rebuilt = new PciCatalog.Anchor(AT, 1000, 16_400_000L, PciCatalog.ORIGIN_BUILT, 2L)
            .withBuildParams(new PciCatalog.BuildParams(32, 200));

        OptionalDouble ref = PciReindexPolicy.installReference(1024, List.of(plain, rebuilt, rebuilt));

        assertThat(ref).hasValue(8_200.0);
    }
}
