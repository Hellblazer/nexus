// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Random;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-188 bead nexus-9o6y2.3 — REAL-inference gate for the local cross-encoder:
 * loads the ms-marco-MiniLM-L-6-v2 ONNX (~91MB, fp32) through onnxruntime-java +
 * the DJL tokenizer's PAIR encoding and asserts relevance ordering on obvious
 * query/document pairs.
 *
 * <p>This is the R4 verification that the official cross-encoder export runs on
 * onnxruntime-java (the bge lesson: fastembed's fused {@code SkipLayerNormalization}
 * export did NOT — RDR-160 CA-1). Skipped when the artifact is absent (a box that
 * has not provisioned it; same gating idiom as {@code Bge768ParityTest}). Service CI primes the model
 * ({@code .github/workflows/service-ci.yml}), so it runs for real there, on provisioned installs and on
 * dev boxes.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CrossEncoderRerankerInferenceTest {

    private CrossEncoderReranker reranker;
    private String modelPath;
    private String tokPath;

    @BeforeAll
    void setUp() {
        modelPath = System.getProperty("nexus.crossencoder.modelPath",
                CrossEncoderReranker.DEFAULT_MODEL_PATH);
        tokPath   = System.getProperty("nexus.crossencoder.tokenizerPath",
                CrossEncoderReranker.DEFAULT_TOKENIZER_PATH);

        boolean present = Files.isRegularFile(Path.of(modelPath)) && Files.isRegularFile(Path.of(tokPath));
        Assumptions.assumeTrue(present, () ->
                "cross-encoder inference gate SKIPPED: ms-marco-MiniLM ONNX not found.\n"
                + "  expected model:     " + modelPath + "\n"
                + "  expected tokenizer: " + tokPath + "\n"
                + "  Provision via `nx init` (RDR-188 P1.3), or set "
                + "-Dnexus.crossencoder.modelPath / -Dnexus.crossencoder.tokenizerPath.");

        reranker = new CrossEncoderReranker(modelPath, tokPath);
    }

    @AfterAll
    void tearDown() {
        if (reranker != null) reranker.close();
    }

    @Test
    void modelTokenIsMsMarcoMiniLm() {
        assertThat(reranker.modelToken()).isEqualTo("ms-marco-minilm-l6-v2");
    }

    @Test
    void ranksObviouslyRelevantDocumentFirst() {
        List<Reranker.Scored> out = reranker.rerank(
                "how do I bake sourdough bread",
                List.of(
                        "The Treaty of Westphalia in 1648 ended the Thirty Years' War in Europe.",
                        "Mix flour, water, and sourdough starter, let the dough ferment overnight, "
                                + "then shape and bake it in a hot dutch oven.",
                        "Quantum chromodynamics describes the strong interaction between quarks."),
                null);

        assertThat(out).hasSize(3);
        assertThat(out.get(0).index()).isEqualTo(1);
        // Ordered by score descending, all three input indices present exactly once.
        assertThat(out).extracting(Reranker.Scored::relevanceScore)
                .isSortedAccordingTo((a, b) -> Double.compare(b, a));
        assertThat(out).extracting(Reranker.Scored::index).containsExactlyInAnyOrder(0, 1, 2);
    }

    @Test
    void topKReturnsOnlyTheBestDocument() {
        List<Reranker.Scored> out = reranker.rerank(
                "what is the capital of France",
                List.of("Paris is the capital and largest city of France.",
                        "A capital gains tax is levied on profit from the sale of an asset.",
                        "The recipe calls for two cups of rice."),
                1);

        assertThat(out).hasSize(1);
        assertThat(out.get(0).index()).isEqualTo(0);
    }

    @Test
    void longDocumentIsTruncatedNotFatal() {
        // > 512 tokens: the tokenizer truncates the PAIR; scoring must succeed.
        String longDoc = "bread baking oven flour ".repeat(400);
        List<Reranker.Scored> out = reranker.rerank(
                "how do I bake bread", List.of(longDoc, "unrelated tax law text"), null);

        assertThat(out).hasSize(2);
    }

    // ── Sub-batching gives the one-shot scores (GH #1716) ────────────────────

    /** Largest one-shot vs sub-batched logit difference accepted (observed 0.0 on arm64). */
    private static final double TOLERANCE = 1e-5;

    /** Code-like text of about {@code targetWords} words, from a seeded generator. */
    private static String codeText(Random rnd, int targetWords) {
        String[] vocab = {"public", "static", "void", "return", "if", "else", "for", "while", "int", "String",
                "List", "Map", "new", "null", "this", "private", "final", "class", "import", "throws",
                "scoreBatch", "session", "tensor", "logits", "encode", "batch", "query", "document", "rerank",
                "{", "}", "(", ")", ";", "=", "==", "+", "[", "]", "i", "j", "n", "len", "maxLen"};
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < targetWords; i++) {
            sb.append(vocab[rnd.nextInt(vocab.length)]).append(i % 9 == 8 ? "\n" : " ");
        }
        return sb.toString();
    }

    /** Scores in input order: {@code rerank} returns them sorted, so put each back at its input index. */
    private static double[] scoresByIndex(CrossEncoderReranker r, String query, List<String> docs) {
        double[] out = new double[docs.size()];
        for (Reranker.Scored s : r.rerank(query, docs, null)) {
            out[s.index()] = s.relevanceScore();
        }
        return out;
    }

    @Test
    void subBatchedScoresMatchTheOneShotRunOnMixedLengthsWithAPartialLastBatch() {
        Random rnd = new Random(1716);
        // 70 documents = two full sub-batches of 32 and a partial one of 6. Lengths run from a few tokens
        // to past the 512-token cap, shuffled so each sub-batch pads to a different maximum.
        int[] words = {3, 12, 40, 90, 200, 380, 700, 900};
        java.util.ArrayList<String> docs = new java.util.ArrayList<>();
        for (int i = 0; i < 70; i++) {
            docs.add(codeText(rnd, words[rnd.nextInt(words.length)]));
        }
        String query = "where does the batch scorer pad the tensor and run the session";

        // Sub-batch size 1000 (the request cap) is the old one-shot run: every pair in one tensor.
        var oneShot = new CrossEncoderReranker(modelPath, tokPath, CrossEncoderReranker.MAX_DOCS_PER_REQUEST, true);
        // The PRODUCTION constructor: this is the path the engine takes, so its defaults are under test.
        var batched = new CrossEncoderReranker(modelPath, tokPath);
        try {
            double[] ref = scoresByIndex(oneShot, query, docs);
            double[] got = scoresByIndex(batched, query, docs);

            double maxDelta = 0;
            for (int i = 0; i < ref.length; i++) {
                maxDelta = Math.max(maxDelta, Math.abs(ref[i] - got[i]));
            }
            System.out.println("rerank sub-batch identity: n=" + ref.length + " maxAbsDelta=" + maxDelta);

            assertThat(oneShot.sessionRunCount()).as("one-shot reference is one run").isEqualTo(1);
            assertThat(batched.sessionRunCount())
                    .as("production path: 70 documents are 32 + 32 + 6, three session runs").isEqualTo(3);
            assertThat(maxDelta).as("max |one-shot - sub-batched| logit").isLessThanOrEqualTo(TOLERANCE);
            // Order is compared only where the one-shot scores are further apart than twice the tolerance:
            // a near-tie may swap on another CPU without either run being wrong.
            for (int i = 0; i < ref.length; i++) {
                for (int j = 0; j < ref.length; j++) {
                    if (ref[i] - ref[j] > 2 * TOLERANCE) {
                        assertThat(got[i]).as("doc %d must still outscore doc %d", i, j).isGreaterThan(got[j]);
                    }
                }
            }
        } finally {
            oneShot.close();
            batched.close();
        }
    }

    // ── One permit per sub-batch, on the real model (GH #1716) ───────────────

    /** Records, for each acquire, how many session runs had started, and checks holds never overlap. */
    private static final class RecordingGate implements PermitScopedReranker.Gate {
        final CrossEncoderReranker reranker;
        final java.util.List<String> events = new java.util.ArrayList<>();
        final java.util.List<String> asked = new java.util.ArrayList<>();
        final int refuseAt;
        int acquires;
        int open;
        int maxOpen;

        RecordingGate(CrossEncoderReranker reranker, int refuseAt) {
            this.reranker = reranker;
            this.refuseAt = refuseAt;
        }

        @Override
        public PermitScopedReranker.Held acquire(int subBatch, int subBatches) {
            acquires++;
            asked.add(subBatch + "/" + subBatches);
            if (acquires == refuseAt) {
                events.add("refused-at-runs=" + reranker.sessionRunCount());
                throw LocalOnnxAdmission.admissionTimeoutException("interactive rerank", 10_000);
            }
            events.add("acquire-at-runs=" + reranker.sessionRunCount());
            open++;
            maxOpen = Math.max(maxOpen, open);
            return () -> {
                events.add("release-at-runs=" + reranker.sessionRunCount());
                open--;
            };
        }
    }

    private static java.util.List<String> documents(int n) {
        Random rnd = new Random(1716);
        java.util.ArrayList<String> docs = new java.util.ArrayList<>();
        for (int i = 0; i < n; i++) {
            docs.add(codeText(rnd, 20 + rnd.nextInt(60)));
        }
        return docs;
    }

    @Test
    void eachSubBatchTakesItsOwnPermitAndGivesItBackBeforeTheNextOne() {
        var r = new CrossEncoderReranker(modelPath, tokPath);
        try {
            var gate = new RecordingGate(r, -1);
            // 70 documents: sub-batches of 32, 32 and 6.
            assertThat(r.rerank("where is the batch padded", documents(70), null, gate)).hasSize(70);

            assertThat(gate.events).as("acquire, run, release, three times, never two at once").containsExactly(
                    "acquire-at-runs=0", "release-at-runs=1",
                    "acquire-at-runs=1", "release-at-runs=2",
                    "acquire-at-runs=2", "release-at-runs=3");
            assertThat(gate.asked).as("each acquire names its sub-batch").containsExactly("1/3", "2/3", "3/3");
            assertThat(gate.maxOpen).isEqualTo(1);
            assertThat(gate.open).isZero();
        } finally {
            r.close();
        }
    }

    @Test
    void aRefusedSecondPermitEndsTheRerankWithTheTypedExceptionAfterOneRun() {
        var r = new CrossEncoderReranker(modelPath, tokPath);
        try {
            var gate = new RecordingGate(r, 2);

            assertThatThrownBy(() -> r.rerank("where is the batch padded", documents(70), null, gate))
                    .as("the typed admission exception, not a RerankUpstreamException the fused stage degrades on")
                    .isInstanceOf(OnnxAdmissionTimeoutException.class);
            assertThat(r.sessionRunCount()).as("only the first sub-batch ran").isEqualTo(1);
            assertThat(gate.open).as("its permit was given back").isZero();
        } finally {
            r.close();
        }
    }

    @Test
    void throughTheAdmissionWrapperAWideRerankLeavesEveryPermitBack() {
        var r = new CrossEncoderReranker(modelPath, tokPath);
        try {
            var admission = new LocalOnnxAdmission(1, 600_000);
            var wrapped = new AdmissionControlledReranker(r, admission, true);

            assertThat(wrapped.rerank("where is the batch padded", documents(70), null)).hasSize(70);

            assertThat(r.sessionRunCount()).isEqualTo(3);
            assertThat(admission.inFlightCount()).isZero();
            assertThat(admission.queueLength()).isZero();
        } finally {
            r.close();
        }
    }

    /**
     * GH #1716, the lexical path: {@code corpus=all} with {@code lexical=true} sends every lexical-only row
     * through {@code RerankStage.applyUnion} in calls of up to 1000 rows with no {@code maxCandidates}. Built
     * as production builds it ({@code BootPlan.buildReranker}, the wrapper, a real admission gate), 1000
     * short extras must cost ceil(1000/32) session runs of at most 32 pairs, score every row, and leave
     * every permit back. Short documents keep it to seconds: the point is the run count, not the token cap.
     */
    @Test
    void aThousandLexicalOnlyExtrasThroughTheProductionWiringRunInSubBatchesOf32() {
        var plan = BootPlan.decide(new LocalModelProbe.Presence(false, false, false, "bge", List.of("/m/bge.onnx"),
                true, "ce", List.of()), EmbeddingProfile.BGE);
        var admission = new LocalOnnxAdmission(2, 600_000);
        var ce = new CrossEncoderReranker(modelPath, tokPath);
        try {
            Reranker built = plan.buildReranker(() -> { throw new AssertionError("no Voyage here"); },
                    () -> ce, admission);
            List<java.util.Map<String, Object>> extras = new java.util.ArrayList<>();
            for (int i = 0; i < VoyageReranker.MAX_DOCS_PER_REQUEST; i++) {
                var row = new java.util.LinkedHashMap<String, Object>();
                row.put("id", "x" + i);
                row.put("content", "lexical hit number " + i + " about the batch");
                extras.add(row);
            }

            var envelope = new dev.nexus.service.http.RerankStage(built).applyUnion(
                    "where is the batch padded", List.of(), extras, null, null,
                    VoyageReranker.MAX_DOCS_PER_REQUEST);

            @SuppressWarnings("unchecked")
            var results = (List<java.util.Map<String, Object>>) envelope.get("results");
            assertThat(envelope.get("rerank_degraded")).as("%s", envelope.get("rerank_error")).isEqualTo(false);
            assertThat(results).hasSize(1000);
            assertThat(results).allSatisfy(row -> assertThat(row.get("rerank_score")).isInstanceOf(Number.class));
            assertThat(ce.sessionRunCount()).as("ceil(1000/32) runs, none wider than 32 pairs")
                    .isEqualTo((1000 + CrossEncoderReranker.SUB_BATCH_SIZE - 1) / CrossEncoderReranker.SUB_BATCH_SIZE);
            assertThat(admission.inFlightCount()).as("every sub-batch permit given back").isZero();
            assertThat(admission.queueLength()).isZero();
        } finally {
            ce.close();
        }
    }
}
