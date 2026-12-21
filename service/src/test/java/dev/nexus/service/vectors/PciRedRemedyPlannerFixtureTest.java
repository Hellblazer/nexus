// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.NullAndEmptySource;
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

    @ParameterizedTest
    @MethodSource("calibratedGrowth")
    void calibratedFixturesPreserveTheRecordedPlannerChoices(List<Integer> growth) {
        var expected = Map.of("16:64", USED, "16:200", USED, "32:200", UNUSED);
        assertThatCode(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, growth, CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, expected)).doesNotThrowAnyException();
        assertThatThrownBy(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, growth, CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, ALL_USED))
            .isInstanceOf(AssertionError.class).hasMessageContaining("32/200 reads index_not_used");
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

    @ParameterizedTest
    @NullAndEmptySource
    @ValueSource(strings = {PciCanary.ROUTED_EXACT, "top=\"\" scans=\"\"", "unrecognized"})
    void calibratedFixtureRequiresEvidenceFromThePlanner(String detail) {
        var readings = Map.of("16:64", USED, "16:200", USED, "32:200", unused(detail));
        assertThatThrownBy(() -> PciRedRemedyPlannerMeasurementTest.checkPartialIndexChoice(
            1024, List.of(110_000), CALIBRATED_FILLER, CALIBRATED_FILLER_ROWS, readings))
            .isInstanceOf(AssertionError.class).hasMessageContaining("32/200 reads index_not_used");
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
