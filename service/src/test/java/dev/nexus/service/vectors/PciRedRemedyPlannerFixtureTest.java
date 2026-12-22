// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class PciRedRemedyPlannerFixtureTest {

    private static final int CALIBRATED_FILLER = 345_000;
    private static final int CALIBRATED_FILLER_ROWS = 115_000;
    private static final PciCanary.Target TARGET = new PciCanary.Target(
        "nexus.leaf", "tenant", "model", "collection", "index", 1L);
    private static final PciCanary.Result USED = new PciCanary.Result(
        TARGET, "probe", PciCanary.State.GREEN, null, 10, 1.0, 1.0, 0, Instant.EPOCH, List.of(), null);
    private static final PciCanary.Result UNUSED = unused(PciPlanCheck.describePlan(
        "Seq Scan on chunks_leaf  (cost=0.00..100.00 rows=50 width=32)"));
    private static final Map<String, PciCanary.Result> ALL_USED = Map.of("16:64", USED, "16:200", USED, "32:200", USED);
    private static final Map<String, PciCanary.Result> BUILD_PAIRS_USED = Map.of("16:64", USED, "16:200", USED, "16:400", USED);

    @ParameterizedTest
    @MethodSource("calibratedGrowth")
    void calibratedFixturesPreserveTheRecordedPlannerChoices(List<Integer> growth) {
        assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, growth, CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, Map.of("16:64", USED, "16:200", USED))).doesNotThrowAnyException();
        // a larger m is reported, not asserted: the planner skipped it in some cells and used it in others
        for (var larger : List.of(USED, UNUSED)) {
            assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
                1024, growth, CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, Map.of("16:64", USED, "16:200", USED, "32:200", larger)))
                .doesNotThrowAnyException();
        }
    }

    private static Stream<Arguments> calibratedGrowth() {
        return Stream.of(Arguments.of(List.of(29_000)), Arguments.of(List.of(29_000, 110_000)), Arguments.of(List.of(110_000)));
    }

    @ParameterizedTest
    @ValueSource(strings = {"16:64", "16:200"})
    void calibratedFixtureStillRequiresBothSmallIndexes(String unusedPair) {
        var readings = new java.util.HashMap<>(Map.of("16:64", USED, "16:200", USED, "32:200", UNUSED));
        readings.put(unusedPair, UNUSED);
        assertThatThrownBy(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, List.of(110_000), CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, readings))
            .isInstanceOf(AssertionError.class).hasMessageContaining(unusedPair + " is used");
    }

    /** The cells 16/400 was measured in: used at 30,000 rows of a 125,000 or a 50,000 row leaf (1024 dimensions) and of a 50,000 row leaf (768). */
    @ParameterizedTest
    @MethodSource("measured400Cells")
    void theRemedysPairIsRequiredToBeUsedInTheCellsItWasMeasuredIn(int dim, int filler) {
        assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            dim, List.of(30_000), filler, filler, BUILD_PAIRS_USED)).doesNotThrowAnyException();
        var unused400 = Map.of("16:64", USED, "16:200", USED, "16:400", UNUSED);
        assertThatThrownBy(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(dim, List.of(30_000), filler, filler, unused400))
            .isInstanceOf(AssertionError.class).hasMessageContaining("16:400 is used");
    }

    private static Stream<Arguments> measured400Cells() {
        return Stream.of(Arguments.of(1024, 95_000), Arguments.of(1024, 20_000), Arguments.of(768, 20_000));
    }

    @Test
    void theRemedysPairIsNotAssertedInACellItWasNotMeasuredIn() {
        var unused400 = Map.of("16:64", USED, "16:200", USED, "16:400", UNUSED);
        assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, List.of(12_000), 38_000, 115_000, unused400)).doesNotThrowAnyException();
    }

    @Test
    void measurementClearsBothPgSessionOverridesOnAnAssertionFailure() {
        int configuredExactMaxRows = PgSession.startupSearchExactMaxRows();
        int configuredEf = PgSession.startupEfSearchFloor();
        int exactMaxRows = configuredExactMaxRows == 100 ? 101 : 100;
        int ef = configuredEf == 600 ? 601 : 600;
        var failure = new AssertionError("measurement failed");
        try {
            assertThatThrownBy(() -> PciRedRemedyPlannerMeasurementTest.withSearchOverrides(exactMaxRows, ef, () -> {
                assertThat(PgSession.searchExactMaxRows()).isEqualTo(exactMaxRows);
                assertThat(PgSession.efSearchFor(1)).isEqualTo(ef);
                throw failure;
            })).isSameAs(failure);
            org.assertj.core.api.SoftAssertions.assertSoftly(soft -> {
                soft.assertThat(PgSession.searchExactMaxRows()).as("exact routing threshold").isEqualTo(configuredExactMaxRows);
                soft.assertThat(PgSession.efSearchFor(1)).as("ef_search floor").isEqualTo(configuredEf);
            });
        } finally {
            PgSession.resetEfSearchFloorForTests();
            PgSession.resetSearchExactMaxRowsForTests();
        }
    }

    private static PciCanary.Result unused(String detail) {
        return new PciCanary.Result(
            TARGET, "probe", PciCanary.State.UNMEASURED, PciCanary.INDEX_NOT_USED, 10, null, null, 0, Instant.EPOCH, null, detail);
    }

    @ParameterizedTest
    @MethodSource("otherDistributions")
    void otherDistributionsCanReportAllIndexesUsed(int dim, List<Integer> growth, int filler, int fillerRows) {
        assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(dim, growth, filler, fillerRows, ALL_USED))
            .doesNotThrowAnyException();
    }

    private static Stream<Arguments> otherDistributions() {
        return Stream.of(
            Arguments.of(1024, List.of(30_000), 20_000, 115_000),
            Arguments.of(1024, List.of(12_000), 38_000, 115_000),
            Arguments.of(1024, List.of(110_000), 0, CALIBRATED_FILLER_ROWS),
            Arguments.of(768, List.of(110_000), CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS),
            Arguments.of(1024, List.of(110_000), CALIBRATED_FILLER - 1, CALIBRATED_FILLER_ROWS),
            Arguments.of(1024, List.of(110_000), CALIBRATED_FILLER, 172_500),
            Arguments.of(1024, List.of(30_000, 110_000), CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS));
    }

    @Test
    void selectedParameterSubsetCanBeMeasuredInACalibratedFixture() {
        assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, List.of(110_000), CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, Map.of("32:200", USED)))
            .doesNotThrowAnyException();
    }
}
