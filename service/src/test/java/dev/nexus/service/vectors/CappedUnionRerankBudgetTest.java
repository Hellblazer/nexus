// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.http.RerankStage;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.ToLongFunction;
import java.util.stream.IntStream;
import java.util.stream.Stream;

import static java.util.concurrent.TimeUnit.MILLISECONDS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class CappedUnionRerankBudgetTest {

    private static final long START = MILLISECONDS.toNanos(100_000);
    private final AtomicLong clock = new AtomicLong(START);
    private final List<List<String>> batches = new ArrayList<>();
    private LocalOnnxAdmission admission = new LocalOnnxAdmission(2, 600_000);

    @Test
    void wideLocalUnionRetainsScoresFromBothLegsWithinTheSharedBudget() {
        var primary = rows("p", 220);
        var extras = rows("x", 170);
        var stage = stage(30_000, RequestDeadlineProbe.NONE, 150, batch -> 4_100);

        var result = stage.applyUnion("q", primary, extras, null, 180, 1_000);

        assertThat(result.get("rerank_degraded")).isEqualTo(false);
        assertThat(batches.getFirst()).containsExactlyElementsOf(contents(primary.subList(0, 32)));
        assertThat(batches.stream().flatMap(List::stream)).doesNotHaveDuplicates();
        var ranked = results(result);
        int vectorScored = scored(ranked, "p");
        int lexicalScored = scored(ranked, "x");
        assertThat(vectorScored).isBetween(33, 179);
        assertThat(lexicalScored).isBetween(1, 149);
        assertThat(result.get("rerank_lexical_extras_unscored")).isEqualTo(170 - lexicalScored);
        assertThat(batches.stream().flatMap(List::stream).toList()).containsExactlyElementsOf(
                contents(fused(primary.subList(0, vectorScored), extras.subList(0, lexicalScored))));
        assertThat(ranked.stream().filter(row -> !row.containsKey("rerank_score")).toList()).containsExactlyElementsOf(
                fused(primary.subList(vectorScored, primary.size()), extras.subList(lexicalScored, extras.size())));
        assertThat(elapsedMs()).isLessThan(30_000);
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void fastUnionKeepsRankingTiesTextlessRowsOverflowAndTopK() {
        var primary = new ArrayList<>(rows("p", 60));
        primary.add(1, Map.of("id", "p-textless", "content", ""));
        var extras = new ArrayList<>(rows("x", 48));
        extras.add(3, Map.of("id", "x-textless", "content", " "));
        var unlimited = stage(0, RequestDeadlineProbe.NONE, 38, batch -> 100);
        var expected = unlimited.applyUnion("q", primary, extras, 88, 42, 1_000);
        var expectedBatches = List.copyOf(batches);
        batches.clear();
        var bounded = stage(30_000, RequestDeadlineProbe.NONE, 38, batch -> 100);

        assertThat(bounded.applyUnion("q", primary, extras, 88, 42, 1_000)).isEqualTo(expected);
        assertThat(batches).containsExactlyElementsOf(expectedBatches);
    }

    @Test
    void nativeFailureAfterTheProbeDiscardsAllScoresAndStopsLaterCalls() {
        var primary = rows("p", 50);
        var extras = rows("x", 48);
        var stage = stage(30_000, RequestDeadlineProbe.NONE, 40, batch -> {
            if (batch.getFirst().startsWith("x")) {
                throw new RerankUpstreamException("native scorer failed");
            }
            return 100;
        });

        var result = stage.applyUnion("q", primary, extras, 58, 40, 1_000);

        assertThat(result.get("rerank_degraded")).isEqualTo(true);
        assertThat(result.get("rerank_error")).isEqualTo("native scorer failed");
        assertThat(results(result)).containsExactlyElementsOf(fused(primary, extras).subList(0, 58));
        assertThat(batches).hasSize(3);
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void lastNativeBatchCrossingTheRequestDeadlineDiscardsEarlierScores() {
        var primary = rows("p", 20);
        var extras = rows("x", 10);
        var stage = stage(30_000, START + MILLISECONDS.toNanos(100), 10,
                batch -> batch.getFirst().startsWith("x") ? 90 : 10);

        var result = stage.applyUnion("q", primary, extras, null, 20, 1_000);

        assertThat(result.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) result.get("rerank_error")).contains("limit=request_deadline", "finished 1 of 1");
        assertThat(results(result)).containsExactlyElementsOf(fused(primary, extras));
        assertThat(batches).hasSize(2);
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void timeForOnlyTheProbeLeavesBothRemainingPrefixesInFusedTail() {
        var primary = rows("p", 35);
        var extras = rows("x", 10);
        var stage = stage(110, RequestDeadlineProbe.NONE, 10, batch -> 100);

        var result = stage.applyUnion("q", primary, extras, null, 35, 1_000);

        assertThat(result.get("rerank_degraded")).isEqualTo(false);
        assertThat(result.get("rerank_lexical_extras_unscored")).isEqualTo(10);
        assertThat(batches).hasSize(1);
        assertThat(scored(results(result), "p")).isEqualTo(32);
        assertThat(results(result).subList(32, 45))
                .containsExactlyElementsOf(fused(primary.subList(32, 35), extras));
    }

    @Test
    void boundedUnionRespectsSmallCallLimitsWithoutAFullProbe() {
        var stage = stage(30_000, RequestDeadlineProbe.NONE, 38, batch -> 100);

        var result = stage.applyUnion("q", rows("p", 50), rows("x", 40), null, 42, 15);

        assertThat(result.get("rerank_degraded")).isEqualTo(false);
        assertThat(result.get("rerank_lexical_extras_unscored")).isEqualTo(2);
        assertThat(batches).extracting(List::size).containsExactly(15, 15, 12, 15, 15, 8);
        assertThat(scored(results(result), "p")).isEqualTo(42);
        assertThat(scored(results(result), "x")).isEqualTo(38);
    }

    @Test
    void admissionTimeoutStillReachesTheHandlerForRetry() throws InterruptedException {
        admission = new LocalOnnxAdmission(1, 1);
        admission.acquireInterruptible();
        try {
            var stage = stage(30_000, RequestDeadlineProbe.NONE, 40, batch -> 100);

            assertThatThrownBy(() -> stage.applyUnion("q", rows("p", 50), rows("x", 40), null, 40, 1_000))
                    .isInstanceOf(OnnxAdmissionTimeoutException.class);
            assertThat(batches).isEmpty();
        } finally {
            admission.release();
        }
    }

    @Test
    void smallLexicalPoolRetainsABatchWhenBothLegsFit() {
        var stage = stage(350, RequestDeadlineProbe.NONE, 150, batch -> 100);
        var result = stage.applyUnion("q", rows("p", 180), rows("x", 7), null, 180, 1000);
        assertThat(scored(results(result), "x")).isEqualTo(7);
        assertThat(scored(results(result), "p")).isEqualTo(64);
        var lastBatch = stage(220, RequestDeadlineProbe.NONE, 150, batch -> 100)
                .applyUnion("q", rows("p", 180), rows("x", 10), null, 180, 1000);
        assertThat(scored(results(lastBatch), "p")).isEqualTo(32);
        assertThat(scored(results(lastBatch), "x")).isEqualTo(10);
    }

    @Test
    void shortPrimaryCanStillBoundALongLexicalLeg() {
        var stage = stage(350, RequestDeadlineProbe.NONE, 150, batch -> 100);
        var result = stage.applyUnion("q", rows("p", 20), rows("x", 150), null, 180, 1000);
        assertThat(result.get("rerank_degraded")).isEqualTo(false);
        assertThat(scored(results(result), "x")).isBetween(1, 64);
        assertThat(scored(results(result), "p")).isEqualTo(20);
    }

    @Test
    void referenceOnlyLegKeepsTheOtherLegsScoresAndWarning() {
        var stage = stage(350, RequestDeadlineProbe.NONE, 150, batch -> 100);
        var refs = List.of(Map.<String, Object>of("id", "ref"));
        var texts = rows("x", 7);
        var result = stage.applyUnion("q", refs, texts, null, 180, 1000);
        assertThat(result.get("rerank_degraded")).isEqualTo(true);
        assertThat(scored(results(result), "x")).isEqualTo(7);
        assertThat(results(result)).hasSize(8).endsWith(refs.getFirst());
        var other = stage.applyUnion("q", texts, refs, null, 180, 1000);
        assertThat(other.get("rerank_degraded")).isEqualTo(true);
        assertThat(scored(results(other), "x")).isEqualTo(7);
    }

    @Test
    void lexicalOnlyPoolUsesItsOwnFirstBatch() {
        var stage = stage(350, RequestDeadlineProbe.NONE, 150, batch -> 100);
        var result = stage.applyUnion("q", List.of(), rows("x", 150), null, 180, 1000);
        assertThat(scored(results(result), "x")).isEqualTo(96);
        assertThat(results(result)).hasSize(150);
        assertThat(result.get("rerank_lexical_extras_unscored")).isEqualTo(54);
    }

    @Test
    void tinyPrimaryDoesNotPredictFullLexicalBatchCost() {
        var stage = stage(350, RequestDeadlineProbe.NONE, 150, batch -> batch.size() < 32 ? 5 : 100);
        var result = stage.applyUnion("q", rows("p", 1), rows("x", 150), null, 180, 1000);
        assertThat(scored(results(result), "x")).isBetween(32, 96);
        assertThat(results(result)).hasSize(151);
    }

    @Test
    void fasterLexicalBatchesCanRecoverTheEntireCappedPoolAfterAShortVectorCall() {
        var stage = stage(350, RequestDeadlineProbe.NONE, 150, batch -> batch.getFirst().startsWith("p") ? 100 : 25);
        var result = stage.applyUnion("q", rows("p", 20), rows("x", 160), null, 180, 1000);
        assertThat(scored(results(result), "x")).isEqualTo(150);
        assertThat(result.get("rerank_lexical_extras_unscored")).isEqualTo(10);
        assertThat(elapsedMs()).isEqualTo(225);
        var slower = stage(350, RequestDeadlineProbe.NONE, 150, batch -> batch.getFirst().startsWith("p") ? 190 : 25);
        var recovered = slower.applyUnion("q", rows("p", 20), rows("x", 160), null, 180, 1000);
        assertThat(scored(results(recovered), "x")).isEqualTo(150);
        assertThat(scored(results(recovered), "p")).isEqualTo(20);
    }

    private RerankStage stage(long budgetMs, long requestDeadline, int maxExtras, ToLongFunction<List<String>> duration) {
        var local = new CrossEncoderReranker("model", "tokenizer", CrossEncoderReranker.SUB_BATCH_SIZE,
                false, budgetMs, clock::get, () -> requestDeadline);
        local.adoptScorerForTest((query, documents) -> (from, to) -> {
            var docs = List.copyOf(documents.subList(from, to));
            batches.add(docs);
            clock.addAndGet(MILLISECONDS.toNanos(duration.applyAsLong(docs)));
            float[] scores = new float[docs.size()];
            for (int i = 0; i < docs.size(); i++) scores[i] = Integer.parseInt(docs.get(i).substring(1)) % 7;
            return scores;
        });
        return new RerankStage(new AdmissionControlledReranker(local, admission, true), maxExtras);
    }

    private long elapsedMs() {
        return MILLISECONDS.convert(clock.get() - START, java.util.concurrent.TimeUnit.NANOSECONDS);
    }

    private static List<Map<String, Object>> rows(String prefix, int count) {
        return IntStream.range(0, count).mapToObj(i -> Map.<String, Object>of(
                "id", prefix + i, "content", prefix + i)).toList();
    }

    private static List<Map<String, Object>> fused(List<Map<String, Object>> primary, List<Map<String, Object>> extras) {
        return Stream.concat(primary.stream(), extras.stream()).toList();
    }

    private static List<String> contents(List<Map<String, Object>> rows) {
        return rows.stream().map(row -> (String) row.get("content")).toList();
    }

    private static int scored(List<Map<String, Object>> rows, String prefix) {
        return (int) rows.stream().filter(row -> row.containsKey("rerank_score") && ((String) row.get("id")).startsWith(prefix))
                .count();
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> results(Map<String, Object> envelope) {
        return (List<Map<String, Object>>) envelope.get("results");
    }
}
