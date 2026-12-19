// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.vectors.ChunkKeyAllowlistCheck;
import dev.nexus.service.vectors.OwnerlessWriteMode;
import dev.nexus.service.vectors.OwnerlessWritePolicy;
import dev.nexus.service.vectors.Reranker;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * GH #1716: {@link RerankStage#applyUnion} scores at most N lexical-only extras on a local reranker. The lexical
 * arm has no text score: it takes the rows its text gate admits in vector-distance order, and
 * {@code LexicalLeg.union} sorts the extras by {@code MERGE_ORDER}, which is distance. So the extras reach the
 * stage nearest first by vector distance among the text-gate matches, and the first N are the ones scored. The
 * rest keep the place an overflow row of {@code rerank_max_candidates} has, after every scored row and in input
 * order, and are counted in {@code rerank_lexical_extras_unscored} and one log event.
 */
class RerankStageLexicalCapTest {

    private ListAppender<ILoggingEvent> logs;
    private Logger stageLogger;

    @BeforeEach
    void captureStageLog() {
        stageLogger = (Logger) LoggerFactory.getLogger("dev.nexus.service.http.RerankStage");
        logs = new ListAppender<>();
        logs.start();
        stageLogger.addAppender(logs);
    }

    @AfterEach
    void releaseStageLog() {
        stageLogger.detachAppender(logs);
    }

    private List<String> cappedEvents() {
        return logs.list.stream().filter(e -> e.getLevel() == Level.INFO)
                .map(ILoggingEvent::getFormattedMessage)
                .filter(m -> m.contains("event=rerank_lexical_extras_capped")).toList();
    }

    /** Scores "v<n>" as 5000 - n and "x<n>" as 1000 - n, so a higher index always scores lower; records every call. */
    private static final class CountingReranker implements Reranker {
        final boolean local;
        final List<List<String>> calls = new ArrayList<>();

        CountingReranker(boolean local) {
            this.local = local;
        }

        @Override
        public String modelToken() {
            return "counting";
        }

        @Override
        public boolean sendsTextOffMachine() {
            return !local;
        }

        List<String> everyDocumentScored() {
            return calls.stream().flatMap(List::stream).toList();
        }

        @Override
        public List<Scored> rerank(String query, List<String> documents, Integer topK) {
            calls.add(List.copyOf(documents));
            List<Scored> out = new ArrayList<>();
            for (int i = 0; i < documents.size(); i++) {
                String d = documents.get(i);
                double n = Double.parseDouble(d.substring(1));
                out.add(new Scored(i, (d.charAt(0) == 'v' ? 5000 : 1000) - n));
            }
            out.sort((a, b) -> Double.compare(b.relevanceScore(), a.relevanceScore()));
            return out;
        }
    }

    private static List<Map<String, Object>> rows(String prefix, int n) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("id", prefix + i);
            row.put("content", prefix + i);
            // The fixture order is the engine's: nearest first by vector distance among the text-gate matches
            // (LexicalLeg.union sorts the extras by MERGE_ORDER, which is distance). x0 is the nearest.
            row.put("distance", i / 1000.0);
            out.add(row);
        }
        return out;
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> results(Map<String, Object> envelope) {
        return (List<Map<String, Object>>) envelope.get("results");
    }

    private static List<String> ids(List<Map<String, Object>> rows) {
        return rows.stream().map(r -> (String) r.get("id")).toList();
    }

    private static List<String> idRange(String prefix, int from, int to) {
        List<String> out = new ArrayList<>();
        for (int i = from; i < to; i++) out.add(prefix + i);
        return out;
    }

    @Test
    void threeHundredExtrasWithACapOf150ScoreExactlyTheNearest150ByVectorDistanceInOrder() {
        var scorer = new CountingReranker(true);

        new RerankStage(scorer, 150).applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

        List<String> extrasScored = scorer.everyDocumentScored().stream().filter(d -> d.startsWith("x")).toList();
        assertThat(extrasScored).as("exactly 150 extras reach the scorer, the nearest by vector distance, in order")
                .containsExactlyElementsOf(idRange("x", 0, 150));
        assertThat(scorer.calls).as("one call for the vector rows and one for the 150 extras")
                .extracting(List::size).containsExactly(2, 150);
    }

    @Test
    void theCapAppliesAcrossTheCallsOfMaxDocsPerCall() {
        var scorer = new CountingReranker(true);

        new RerankStage(scorer, 150).applyUnion("q", rows("v", 2), rows("x", 300), null, null, 100);

        assertThat(scorer.calls).extracting(List::size).as("vector call, then extras in calls of 100 and 50")
                .containsExactly(2, 100, 50);
        assertThat(scorer.everyDocumentScored().stream().filter(d -> d.startsWith("x")).toList())
                .containsExactlyElementsOf(idRange("x", 0, 150));
    }

    @Test
    void theExtrasPastTheCapFollowEveryScoredRowUnscoredInFusedOrder() {
        var scorer = new CountingReranker(true);

        Map<String, Object> env = new RerankStage(scorer, 150)
                .applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

        List<Map<String, Object>> results = results(env);
        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(results).hasSize(302);
        assertThat(results.subList(0, 152)).as("every scored row first, by score").allMatch(r -> r.containsKey("rerank_score"));
        assertThat(ids(results.subList(0, 152))).containsExactly(
                java.util.stream.Stream.concat(
                        java.util.stream.Stream.of("v0", "v1"), idRange("x", 0, 150).stream()).toArray(String[]::new));
        assertThat(ids(results.subList(152, 302))).as("the overflow, in its input order")
                .containsExactlyElementsOf(idRange("x", 150, 300));
        assertThat(results.subList(152, 302)).noneMatch(r -> r.containsKey("rerank_score"));
    }

    @Test
    void aCapOfZeroOrLessScoresEveryExtra() {
        for (int cap : new int[]{0, -1}) {
            var scorer = new CountingReranker(true);

            Map<String, Object> env = new RerankStage(scorer, cap)
                    .applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

            assertThat(scorer.everyDocumentScored()).as("cap " + cap).hasSize(302);
            assertThat(results(env)).allMatch(r -> r.containsKey("rerank_score"));
        }
        var uncappedByTheOneArgumentConstructor = new CountingReranker(true);
        new RerankStage(uncappedByTheOneArgumentConstructor).applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);
        assertThat(uncappedByTheOneArgumentConstructor.everyDocumentScored()).hasSize(302);
    }

    @Test
    void aRerankerThatSendsTextOffTheMachineIsNotCapped() {
        var voyageLike = new CountingReranker(false);

        new RerankStage(voyageLike, 150).applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

        assertThat(voyageLike.everyDocumentScored()).as("the cap is for the local cross-encoder only").hasSize(302);
    }

    @Test
    void aRowWithoutTextUsesNoSlotOfTheCapJustAsInMaxCandidates() {
        var scorer = new CountingReranker(true);
        List<Map<String, Object>> extras = rows("x", 6);
        extras.get(1).put("content", null);   // a reference-only chunk: unscored whatever the cap

        Map<String, Object> env = new RerankStage(scorer, 3).applyUnion("q", rows("v", 1), extras, null, null, 1000);

        assertThat(scorer.everyDocumentScored().stream().filter(d -> d.startsWith("x")).toList())
                .containsExactly("x0", "x2", "x3");
        assertThat(ids(results(env))).containsExactly("v0", "x0", "x2", "x3", "x1", "x4", "x5");
    }

    @Test
    void theCapKnobDefaultsTo150AndZeroMeansUncapped() {
        assertThat(RerankStage.maxLexicalExtrasFromEnv(k -> null)).isEqualTo(150);
        assertThat(RerankStage.maxLexicalExtrasFromEnv(k -> "  ")).isEqualTo(150);
        assertThat(RerankStage.maxLexicalExtrasFromEnv(k -> " 40 ")).isEqualTo(40);
        assertThat(RerankStage.maxLexicalExtrasFromEnv(k -> "0")).as("zero is the explicit off value").isZero();
        assertThat(RerankStage.maxLexicalExtrasFromEnv(k -> {
            assertThat(k).isEqualTo("NX_RERANK_MAX_LEXICAL_EXTRAS");
            return "9";
        })).isEqualTo(9);
        assertThatThrownBy(() -> RerankStage.maxLexicalExtrasFromEnv(k -> "many"))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("NX_RERANK_MAX_LEXICAL_EXTRAS");
    }

    @Test
    void aNegativeCapIsRefusedAtBootNamingTheVariable() {
        assertThatThrownBy(() -> RerankStage.maxLexicalExtrasFromEnv(k -> "-3"))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("NX_RERANK_MAX_LEXICAL_EXTRAS").hasMessageContaining("-3");
    }

    // ── a capped rerank is visible: an envelope field and one log event ──

    @Test
    void whenTheCapBitesTheEnvelopeCountsTheUnscoredExtrasAndOneInfoEventSaysSo() {
        var scorer = new CountingReranker(true);

        Map<String, Object> env = new RerankStage(scorer, 150)
                .applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

        assertThat(env.get("rerank_lexical_extras_unscored")).isEqualTo(150);
        assertThat(env.get("rerank_degraded")).as("a capped rerank is not a degraded one").isEqualTo(false);
        assertThat(new ArrayList<>(env.keySet()).subList(0, 3))
                .as("the field sits next to rerank_degraded").containsExactly(
                        "results", "rerank_degraded", "rerank_lexical_extras_unscored");
        assertThat(cappedEvents()).hasSize(1);
        assertThat(cappedEvents().get(0)).contains("scored=150", "overflow=150", "cap=150");
    }

    @Test
    void whenTheCapDoesNotBiteThereIsNeitherTheFieldNorTheEvent() {
        Map<String, Object> exactlyAtTheCap = new RerankStage(new CountingReranker(true), 150)
                .applyUnion("q", rows("v", 2), rows("x", 150), null, null, 1000);
        Map<String, Object> voyageLike = new RerankStage(new CountingReranker(false), 150)
                .applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);
        Map<String, Object> uncapped = new RerankStage(new CountingReranker(true), 0)
                .applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

        assertThat(exactlyAtTheCap).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(voyageLike).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(uncapped).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(cappedEvents()).isEmpty();
    }

    // ── GH #1716 round 2: /hybrid-search with rerank_skip_ids (the default batched lexical leg) ──

    /** The hybrid rows of a batch: {@code dup} rows the vector leg also returned, nearest first, then lexical-only ones. */
    private static List<Map<String, Object>> hybridRows(int dup, int lexicalOnly) {
        List<Map<String, Object>> out = new ArrayList<>(rows("v", dup));
        out.addAll(rows("x", lexicalOnly));
        return out;
    }

    private static java.util.Set<String> ids(String prefix, int n) {
        return new java.util.HashSet<>(idRange(prefix, 0, n));
    }

    @Test
    void aSkippedRowIsNeverSentToTheScorerOnALocalOrAVoyageLikeReranker() {
        for (boolean local : new boolean[]{true, false}) {
            var scorer = new CountingReranker(local);

            new RerankStage(scorer, 150).applySkipping("q", hybridRows(40, 5), null, null, ids("v", 40));

            assertThat(scorer.everyDocumentScored()).as("local=" + local)
                    .containsExactlyElementsOf(idRange("x", 0, 5));
        }
    }

    @Test
    void skippedRowsComeBackAfterEveryScoredRowUnscoredInInputOrder() {
        var scorer = new CountingReranker(true);

        Map<String, Object> env = new RerankStage(scorer, 150)
                .applySkipping("q", hybridRows(3, 2), null, null, ids("v", 3));

        List<Map<String, Object>> results = results(env);
        assertThat(ids(results)).containsExactly("x0", "x1", "v0", "v1", "v2");
        assertThat(results.subList(0, 2)).allMatch(r -> r.containsKey("rerank_score"));
        assertThat(results.subList(2, 5)).noneMatch(r -> r.containsKey("rerank_score"));
        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(env).as("skipping is not the cap's overflow").doesNotContainKey("rerank_lexical_extras_unscored");
    }

    @Test
    void aLexicalOnlyRowBehindMoreThanTheCapOfSkippedRowsIsStillScored() {
        var scorer = new CountingReranker(true);
        // 200 vector duplicates come first in distance order, so x0..x9 sit at rows 200..209: past a cap of 150
        // counted over every row, inside it counted over the rows that are not skipped.
        Map<String, Object> env = new RerankStage(scorer, 150)
                .applySkipping("q", hybridRows(200, 10), null, null, ids("v", 200));

        assertThat(scorer.everyDocumentScored()).containsExactlyElementsOf(idRange("x", 0, 10));
        assertThat(ids(results(env).subList(0, 10))).containsExactlyElementsOf(idRange("x", 0, 10));
        assertThat(env).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(cappedEvents()).isEmpty();
    }

    @Test
    void theCapAppliesToTheRowsLeftAfterTheSkipAndIsReportedLikeTheUnionCap() {
        var scorer = new CountingReranker(true);

        Map<String, Object> env = new RerankStage(scorer, 150)
                .applySkipping("q", hybridRows(100, 300), null, null, ids("v", 100));

        assertThat(scorer.everyDocumentScored()).containsExactlyElementsOf(idRange("x", 0, 150));
        assertThat(env.get("rerank_lexical_extras_unscored")).isEqualTo(150);
        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(cappedEvents()).hasSize(1);
        assertThat(cappedEvents().get(0)).contains("scored=150", "overflow=150", "cap=150");
        List<Map<String, Object>> results = results(env);
        assertThat(results).hasSize(400);
        assertThat(ids(results.subList(0, 150))).containsExactlyElementsOf(idRange("x", 0, 150));
        assertThat(results.subList(150, 400)).noneMatch(r -> r.containsKey("rerank_score"));
    }

    @Test
    void withNoSkipIdsTheRowsAreScoredAsTheyAlwaysWereAndNoCapApplies() {
        var absent = new CountingReranker(true);
        Map<String, Object> envAbsent = new RerankStage(absent, 150).applySkipping("q", hybridRows(100, 300), null, null, null);
        var plain = new CountingReranker(true);
        Map<String, Object> envPlain = new RerankStage(plain, 150).apply("q", hybridRows(100, 300), null, null);

        assertThat(absent.everyDocumentScored()).as("absent field: every row, uncapped").hasSize(400);
        assertThat(plain.everyDocumentScored()).hasSize(400);
        assertThat(envAbsent).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(ids(results(envAbsent))).isEqualTo(ids(results(envPlain)));
        assertThat(cappedEvents()).isEmpty();
    }

    @Test
    void anEmptySkipListStillOptsInToTheCap() {
        var scorer = new CountingReranker(true);

        Map<String, Object> env = new RerankStage(scorer, 150)
                .applySkipping("q", rows("x", 300), null, null, java.util.Set.of());

        assertThat(scorer.everyDocumentScored()).hasSize(150);
        assertThat(env.get("rerank_lexical_extras_unscored")).isEqualTo(150);
    }

    @Test
    void aCapOfZeroOrAVoyageLikeRerankerSkipsRowsButNeverCapsThem() {
        var uncapped = new CountingReranker(true);
        Map<String, Object> envZero = new RerankStage(uncapped, 0)
                .applySkipping("q", hybridRows(100, 300), null, null, ids("v", 100));
        var voyageLike = new CountingReranker(false);
        Map<String, Object> envVoyage = new RerankStage(voyageLike, 150)
                .applySkipping("q", hybridRows(100, 300), null, null, ids("v", 100));

        assertThat(uncapped.everyDocumentScored()).hasSize(300);
        assertThat(voyageLike.everyDocumentScored()).as("Voyage: the skip saves cost, no cap").hasSize(300);
        assertThat(envZero).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(envVoyage).doesNotContainKey("rerank_lexical_extras_unscored");
    }

    @Test
    void maxCandidatesStillBoundsTheScoredRowsAndIsNotReportedAsTheCap() {
        var scorer = new CountingReranker(true);

        Map<String, Object> env = new RerankStage(scorer, 150)
                .applySkipping("q", hybridRows(50, 300), null, 10, ids("v", 50));

        assertThat(scorer.everyDocumentScored()).containsExactlyElementsOf(idRange("x", 0, 10));
        assertThat(env).doesNotContainKey("rerank_lexical_extras_unscored");
        assertThat(cappedEvents()).isEmpty();
    }

    @Test
    void aRowWithoutAnIdIsScoredNotSkippedAndATextlessSkippedRowIsHarmless() {
        var scorer = new CountingReranker(true);
        List<Map<String, Object>> input = hybridRows(2, 2);
        input.get(0).remove("id");           // no id: cannot be in the skip list
        input.get(1).put("content", null);   // skipped and textless

        Map<String, Object> env = new RerankStage(scorer, 150).applySkipping("q", input, null, null, java.util.Set.of("v1"));

        assertThat(scorer.everyDocumentScored()).containsExactlyInAnyOrder("v0", "x0", "x1");
        assertThat(results(env)).hasSize(4);
    }

    @Test
    void aCallWhoseRowsAreAllSkippedIsNotADegradeAndScoresNothing() {
        for (boolean local : new boolean[]{true, false}) {
            var scorer = new CountingReranker(local);

            Map<String, Object> env = new RerankStage(scorer, 150)
                    .applySkipping("q", hybridRows(5, 0), null, null, ids("v", 5));

            assertThat(env.get("rerank_degraded")).as("local=" + local).isEqualTo(false);
            assertThat(env).doesNotContainKey("rerank_error");
            assertThat(ids(results(env))).containsExactly("v0", "v1", "v2", "v3", "v4");
            assertThat(scorer.calls).isEmpty();
        }
    }

    @Test
    void textlessRowsLeftAfterTheSkipStillDegradeButSkippedRowsAloneDoNot() {
        var scorer = new CountingReranker(true);
        List<Map<String, Object>> input = hybridRows(2, 1);
        input.get(2).put("content", null);   // the one row left after the skip has no text

        Map<String, Object> env = new RerankStage(scorer, 150).applySkipping("q", input, null, null, ids("v", 2));

        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat(env.get("rerank_error")).asString().contains("textless");
    }

    @Test
    void aDegradeOfASkippingRerankReturnsEveryRowInInputOrder() {
        Reranker failing = new Reranker() {
            @Override public String modelToken() { return "failing"; }
            @Override public boolean sendsTextOffMachine() { return false; }
            @Override public List<Scored> rerank(String query, List<String> documents, Integer topK) {
                throw new dev.nexus.service.vectors.RerankUpstreamException("scorer down");
            }
        };

        Map<String, Object> env = new RerankStage(failing, 150)
                .applySkipping("q", hybridRows(2, 2), null, null, ids("v", 2));

        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat(ids(results(env))).containsExactly("v0", "v1", "x0", "x1");
    }

    // ── the production wiring: the handler's constructor applies the default cap ──

    @Test
    void theHandlerBuildsItsStageWithTheDefaultCapOf150WhenTheEnvIsUnset() {
        assumeTrue(System.getenv("NX_RERANK_MAX_LEXICAL_EXTRAS") == null,
                "NX_RERANK_MAX_LEXICAL_EXTRAS is set in this JVM, so the default cannot be observed here");
        var scorer = new CountingReranker(true);
        var handler = new VectorHandler(null, null, scorer, new OwnerlessWritePolicy(OwnerlessWriteMode.ENFORCE),
                null, new ChunkKeyAllowlistCheck());

        Map<String, Object> env = handler.rerankStage()
                .applyUnion("q", rows("v", 2), rows("x", 300), null, null, 1000);

        assertThat(scorer.everyDocumentScored().stream().filter(d -> d.startsWith("x")).count())
                .as("a handler built the production way caps the extras at the default").isEqualTo(150);
        assertThat(env.get("rerank_lexical_extras_unscored")).isEqualTo(150);
    }
}
