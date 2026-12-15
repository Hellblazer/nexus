// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciCanary.Result;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciCanary.Target;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-230 Technical Design 7 (nexus-4lnn1.1.5): the maintenance status object's data half. The wire half is
 * {@code StatusHandlerTest}; the reconciler's use of it is {@code PciReconcilerIntegrationTest}.
 */
class PciMaintenanceStatusTest {

    private static final Instant T0 = Instant.parse("2026-10-20T08:00:00Z");

    private static String indexName(int n) {
        return String.format("pci_%024x", n);
    }

    private static Target target(int n) {
        return new Target("chunks_leaf_" + n, "tenant-" + n, "model", "collection-" + n, indexName(n));
    }

    private static Result result(int n, State state, Instant at) {
        boolean measured = state != State.UNMEASURED;
        return new Result(target(n), "daily", state, measured ? null : "no_queries", measured ? 10 : 2,
            measured ? 0.98 : null, measured ? 0.99 : null, state == State.RED ? 1 : 0, at, null, null);
    }

    private static PciMaintenanceStatus.Entry entryOf(int n, State state, Instant at) {
        return PciMaintenanceStatus.entry(result(n, state, at), null, Optional.empty());
    }

    private static PciReconciler.IndexReading reading(String origin, long anchorRows, long anchorBytes, long bytes,
                                                      long rows, long writtenSince) {
        return new PciReconciler.IndexReading(new PciCatalog.Anchor(T0, anchorRows, anchorBytes, origin), bytes, rows,
            writtenSince, T0);
    }

    /**
     * After ingest that needed no recount the index's size is newer than its row count. The operator's {@code size_ratio}
     * is taken from the size and the rows of the same count: the fresh size over the stale count would overstate it.
     */
    @Test
    void sizeRatio_isTakenFromTheSizeAndRowsOfTheLastCount_notFromAFreshSizeOverAStaleCount() {
        var anchor = new PciCatalog.Anchor(T0, 1000, 8_000_000, PciCatalog.ORIGIN_BUILT);
        // Counted at 1000 rows and 8,000,000 bytes; the index has since grown to 10,000,000 bytes with the rows uncounted.
        var skipped = new PciReconciler.IndexReading(anchor, 10_000_000, 1000, 0, T0, 8_000_000);
        var counted = new PciReconciler.IndexReading(anchor, 10_000_000, 1000, 0, T0);   // counted at 10,000,000

        var fromTheLastCount = PciMaintenanceStatus.entry(result(1, State.GREEN, T0), skipped, Optional.empty());
        var fresh = PciMaintenanceStatus.entry(result(1, State.GREEN, T0), counted, Optional.empty());

        assertThat(fromTheLastCount.sizeRatio()).as("not the overstated 1.25").isCloseTo(1.0,
            org.assertj.core.data.Offset.offset(1e-9));
        assertThat(fresh.sizeRatio()).as("a count taken now reads its own size").isCloseTo(1.25,
            org.assertj.core.data.Offset.offset(1e-9));
    }

    // -- test 5: an engine that never held the lock ---------------------------------------------------------

    @Test
    void anEngineWithNoResultsReportsZerosAndAnEmptyList_andTheReindexHalfIsOff() {
        var s = PciMaintenanceStatus.phase1(List.of());

        assertThat(s.reindex()).isEqualTo("off");
        assertThat(s.reindexing()).isNull();
        assertThat(s.lastReindexAt()).isNull();
        assertThat(s.reindexes()).isZero();
        assertThat(s.canary().green()).isZero();
        assertThat(s.canary().red()).isZero();
        assertThat(s.canary().unmeasured()).isZero();
        assertThat(s.canary().lastRunAt()).isNull();
        assertThat(s.canary().indexes()).isEmpty();
    }

    // -- test 3: the cap and the order -----------------------------------------------------------------------

    @Test
    void theListIsCappedAt64_redFirst_thenUnmeasured_thenGreen_newestFirstWithinAState_andTheCountsCoverEveryResult() {
        var all = new ArrayList<PciMaintenanceStatus.Entry>();
        // 70 greens, 3 unmeasured and 5 reds, the reds spread through the input so input order cannot be what sorts.
        for (int n = 0; n < 70; n++) {
            all.add(entryOf(n, State.GREEN, T0.plusSeconds(n)));
            if (n % 14 == 0) {
                all.add(entryOf(1000 + n, State.RED, T0.plusSeconds(n)));
            }
            if (n % 25 == 0) {
                all.add(entryOf(2000 + n, State.UNMEASURED, T0.plusSeconds(n)));
            }
        }

        var s = PciMaintenanceStatus.phase1(all);

        assertThat(s.canary().indexes()).hasSize(64);
        assertThat(s.canary().red()).as("counts cover every result, not the 64 shown").isEqualTo(5);
        assertThat(s.canary().unmeasured()).isEqualTo(3);
        assertThat(s.canary().green()).isEqualTo(70);
        var states = s.canary().indexes().stream().map(PciMaintenanceStatus.Entry::state).toList();
        assertThat(states.subList(0, 5)).as("every red ahead of any other").containsOnly("red");
        assertThat(states.subList(5, 8)).containsOnly("unmeasured");
        assertThat(states.subList(8, 64)).containsOnly("green");
        var greens = s.canary().indexes().subList(8, 64);
        assertThat(greens.get(0).measuredAt()).as("newest first within a state").isEqualTo(T0.plusSeconds(69));
        assertThat(greens).extracting(PciMaintenanceStatus.Entry::measuredAt)
            .isSortedAccordingTo(java.util.Comparator.reverseOrder());
        assertThat(s.canary().lastRunAt()).isEqualTo(T0.plusSeconds(69));
    }

    @Test
    void entriesOfTheSameStateAndTimeAreOrderedByIndexName() {
        var s = PciMaintenanceStatus.phase1(List.of(entryOf(9, State.GREEN, T0), entryOf(3, State.GREEN, T0),
            entryOf(5, State.GREEN, T0)));

        assertThat(s.canary().indexes()).extracting(PciMaintenanceStatus.Entry::index)
            .containsExactly(indexName(3), indexName(5), indexName(9));
    }

    // -- test 2: an unmeasured entry carries its queries; test 4: no name ------------------------------------

    @Test
    void anUnmeasuredEntryCarriesItsQueriesAndNoRecall() {
        var e = entryOf(1, State.UNMEASURED, T0);

        assertThat(e.state()).isEqualTo("unmeasured");
        assertThat(e.reason()).isEqualTo("no_queries");
        assertThat(e.queries()).as("the ring's count of distinct queries, not zero").isEqualTo(2);
        assertThat(e.minRecall()).isNull();
        assertThat(e.meanRecall()).isNull();
        assertThat(e.top1Misses()).isZero();
        assertThat(e.trigger()).isEqualTo("daily");
    }

    @Test
    void anEntryIsKeyedByTheOpaqueIndexNameAndCarriesNothingElseThatNamesATenantOrACollection() {
        var e = entryOf(7, State.GREEN, T0);

        assertThat(e.index()).matches("^pci_[0-9a-f]{24}$");
        assertThat(e.toString()).doesNotContain("tenant-7").doesNotContain("collection-7").doesNotContain("chunks_leaf");
    }

    // -- the three anchor-derived fields -----------------------------------------------------------------------

    @Test
    void aBuiltIndexReportsItsOriginItsSizeRatioAndItsDeletesSinceBuild() {
        // Built with 1000 rows in 8,000,000 bytes (8000 per row). Now 8,800,000 bytes over 800 rows (11,000 per row):
        // ratio 1.375. 100 rows were written since the build: 1000 + 100 - 800 = 300 deleted, of the 800 now present.
        var e = PciMaintenanceStatus.entry(result(1, State.GREEN, T0),
            reading("built", 1000, 8_000_000, 8_800_000, 800, 100), Optional.empty());

        assertThat(e.anchor()).isEqualTo("built");
        assertThat(e.sizeRatio()).isCloseTo(1.375, org.assertj.core.data.Offset.offset(1e-9));
        assertThat(e.deletesSinceBuild()).isCloseTo(0.375, org.assertj.core.data.Offset.offset(1e-9));
    }

    @Test
    void deletesSinceBuildIsZeroWhenRowsOnlyGrew_notNegative() {
        var e = PciMaintenanceStatus.entry(result(1, State.GREEN, T0),
            reading("built", 1000, 8_000_000, 9_000_000, 1200, 200), Optional.empty());

        assertThat(e.deletesSinceBuild()).isZero();
    }

    @Test
    void anAdoptedIndexReportsItsOriginButNoSizeRatio_theInstallReferenceItWouldBeJudgedAgainstIsAPhase2Thing() {
        var e = PciMaintenanceStatus.entry(result(1, State.GREEN, T0),
            reading("adopted", 1000, 12_000_000, 12_000_000, 1000, 0), Optional.empty());

        assertThat(e.anchor()).isEqualTo("adopted");
        assertThat(e.sizeRatio()).isNull();
        assertThat(e.deletesSinceBuild()).isZero();
    }

    @Test
    void withNoReadingTheOriginComesFromTheSweepAndTheRatiosAreNull() {
        var anchor = new PciCatalog.Anchor(T0, 10, 10, "adopted");

        var e = PciMaintenanceStatus.entry(result(1, State.GREEN, T0), null, Optional.of(anchor.origin()));

        assertThat(e.anchor()).isEqualTo("adopted");
        assertThat(e.sizeRatio()).isNull();
        assertThat(e.deletesSinceBuild()).isNull();
        assertThat(entryOf(2, State.GREEN, T0).anchor()).as("no reading and no sweep anchor").isNull();
    }

    @Test
    void anOriginWordOtherThanBuiltOrAdoptedIsNotPublished() {
        var e = PciMaintenanceStatus.entry(result(1, State.GREEN, T0),
            reading("hand written by an operator", 1000, 8_000_000, 8_000_000, 1000, 0), Optional.empty());

        assertThat(e.anchor()).isNull();
    }

    @Test
    void zeroRowsGiveNoRatio_notADivisionByZero() {
        var empty = PciMaintenanceStatus.entry(result(1, State.GREEN, T0),
            reading("built", 0, 0, 100, 0, 0), Optional.empty());

        assertThat(empty.sizeRatio()).isNull();
        assertThat(empty.deletesSinceBuild()).isNull();
    }
    // -- nexus-enew7 step 3: a held red_unfixed is its own state ------------------------------------------------

    private static PciCatalog.RedUnfixed hold(String reason, Double recall, String remedy) {
        return new PciCatalog.RedUnfixed(T0.plusSeconds(90), 16421L, 1000L, List.of("0123456789abcdef"), reason, recall, remedy);
    }

    private static PciReconciler.IndexReading held(PciCatalog.RedUnfixed red) {
        var anchor = new PciCatalog.Anchor(T0, 1000, 8_000_000, "built", 16421L, red);
        return new PciReconciler.IndexReading(anchor, 8_000_000, 1000, 0, T0);
    }

    @Test
    void anIndexWhoseAnchorHoldsRedUnfixed_carriesAHeldViewWithTheHoldTimeRecallRemedyAndReason() {
        var e = PciMaintenanceStatus.entry(result(1, State.RED, T0),
            held(hold("rebuild_exhausted m=32 ef_construction=200", 0.9536, "rebuild")), Optional.empty());

        assertThat(e.held()).isNotNull();
        assertThat(e.held().at()).isEqualTo(T0.plusSeconds(90));
        assertThat(e.held().remedy()).isEqualTo("rebuild");
        assertThat(e.held().recall()).isEqualTo(0.9536);
        assertThat(e.held().reason()).isEqualTo("rebuild_exhausted m=32 ef_construction=200");
        assertThat(e.state()).as("the canary's own state is still red: the 0.99 line is unchanged").isEqualTo("red");
    }

    @Test
    void anIndexWithNoRedUnfixed_hasNoHeldView() {
        assertThat(entryOf(1, State.RED, T0).held()).isNull();
        var plain = new PciCatalog.Anchor(T0, 1000, 8_000_000, "built", 16421L);
        var e = PciMaintenanceStatus.entry(result(1, State.RED, T0),
            new PciReconciler.IndexReading(plain, 8_000_000, 1000, 0, T0), Optional.empty());
        assertThat(e.held()).isNull();
    }

    @Test
    void aCommentWrittenBeforeTheRemedyField_getsItsRemedyFromTheReasonsPrefix_andNoRemedyWhenThereIsNoReason() {
        assertThat(held(hold("rebuild_exhausted m=16 ef_construction=100", null, null)).anchor().redUnfixed().remedy()).isNull();
        var rebuilt = PciMaintenanceStatus.entry(result(1, State.RED, T0),
            held(hold("rebuild_exhausted m=16 ef_construction=100", null, null)), Optional.empty());
        var rolledBack = PciMaintenanceStatus.entry(result(1, State.RED, T0),
            held(hold("rebuild_unused_rolled_back m=32 ef_construction=200", null, null)), Optional.empty());
        var routed = PciMaintenanceStatus.entry(result(1, State.RED, T0),
            held(hold("too_large_for_exact rows=60000 max_rows=50000", null, null)), Optional.empty());
        var bare = PciMaintenanceStatus.entry(result(1, State.RED, T0), held(hold(null, null, null)), Optional.empty());

        assertThat(rebuilt.held().remedy()).isEqualTo("rebuild");
        assertThat(rolledBack.held().remedy()).isEqualTo("rebuild");
        assertThat(routed.held().remedy()).isEqualTo("exact_route");
        assertThat(bare.held()).as("step 1's hold: no remedy ran, so it is a plain red and not held").isNull();
        assertThat(bare.state()).isEqualTo("red");
    }

    /** A hold with remedy none is not held under any reading of "a remedy ran and could not lift it". */
    @Test
    void aHoldWhoseRemedyIsNone_isNotHeld_whetherRecordedOrDerived_andIsNotCounted() {
        var recorded = PciMaintenanceStatus.entry(result(1, State.RED, T0), held(hold(null, 0.95, "none")), Optional.empty());
        var derived = PciMaintenanceStatus.entry(result(2, State.RED, T0), held(hold(null, null, null)), Optional.empty());
        var withRemedy = PciMaintenanceStatus.entry(result(3, State.RED, T0),
            held(hold("rebuild_exhausted m=32 ef_construction=200", 0.95, "rebuild")), Optional.empty());

        assertThat(recorded.held()).isNull();
        assertThat(derived.held()).isNull();
        var canary = PciMaintenanceStatus.phase1(List.of(recorded, derived, withRemedy)).canary();
        assertThat(canary.held()).isEqualTo(1);
        assertThat(canary.red()).isEqualTo(3);
    }

    /** A green or unmeasured index with a leftover red_unfixed (it is cleared on a later reconcile) is not held: held never exceeds red. */
    @Test
    void aGreenOrUnmeasuredIndexWithALeftoverRedUnfixed_isNotHeld_andHeldNeverExceedsRed() {
        var rebuild = held(hold("rebuild_exhausted m=32 ef_construction=200", 0.95, "rebuild"));
        var green = PciMaintenanceStatus.entry(result(1, State.GREEN, T0), rebuild, Optional.empty());
        var unmeasured = PciMaintenanceStatus.entry(result(2, State.UNMEASURED, T0), rebuild, Optional.empty());
        var red = PciMaintenanceStatus.entry(result(3, State.RED, T0), rebuild, Optional.empty());

        assertThat(green.held()).isNull();
        assertThat(unmeasured.held()).isNull();
        assertThat(red.held()).isNotNull();
        var only = PciMaintenanceStatus.phase1(List.of(green, unmeasured)).canary();
        assertThat(only.red()).isZero();
        assertThat(only.held()).isZero();
        var all = PciMaintenanceStatus.phase1(List.of(green, unmeasured, red)).canary();
        assertThat(all.held()).isEqualTo(1).isLessThanOrEqualTo(all.red());
    }

    /** An entry built by hand with a held view and a state that is not red cannot carry it. */
    @Test
    void anEntryThatIsNotRed_cannotCarryAHeldView() {
        var view = new PciMaintenanceStatus.Held(T0, "rebuild", 0.95, "rebuild_exhausted m=32 ef_construction=200");
        for (String state : new String[] {"green", "unmeasured"}) {
            var e = new PciMaintenanceStatus.Entry(indexName(1), state, null, 10, 0.9, 0.9, 0, "daily", T0, "built", null, null,
                false, view);
            assertThat(e.held()).as(state).isNull();
            assertThat(e.wire().get("red_unfixed")).as(state).isNull();
        }
        assertThat(PciMaintenanceStatus.phase1(List.of(new PciMaintenanceStatus.Entry(indexName(1), "green", null, 10, 0.9, 0.9,
            0, "daily", T0, "built", null, null, false, view))).canary().held()).isZero();
    }

    /** Held is a subset of red, counted over every entry, not only the 64 shown. */
    @Test
    void theCanaryCountsHeld_overEveryEntry_andRedStillCountsTheHeldOnes() {
        var entries = new ArrayList<PciMaintenanceStatus.Entry>();
        for (int n = 0; n < 70; n++) {
            entries.add(PciMaintenanceStatus.entry(result(n, State.RED, T0.plusSeconds(n)),
                n % 10 == 0 ? held(hold("rebuild_exhausted m=32 ef_construction=200", 0.95, "rebuild")) : null,
                Optional.empty()));
        }

        var canary = PciMaintenanceStatus.phase1(entries).canary();

        assertThat(canary.held()).isEqualTo(7);
        assertThat(canary.red()).as("a held index is red too: an older client that reads only red still sees it").isEqualTo(70);
        assertThat(canary.indexes()).hasSize(PciMaintenanceStatus.MAX_ENTRIES);
        assertThat(PciMaintenanceStatus.phase1(List.of(entryOf(1, State.RED, T0))).canary().held()).isZero();
    }
}
