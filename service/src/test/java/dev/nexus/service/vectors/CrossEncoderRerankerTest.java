// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.FileTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-188 bead nexus-9o6y2.3 — model-free unit seams of the local cross-encoder
 * reranker (the ~91MB ONNX is absent on CI; the real-inference path is covered
 * by {@link CrossEncoderRerankerInferenceTest}, gated on artifact presence —
 * same split as Bge768EmbedderMathTest / Bge768ParityTest, RDR-160 P1 S1).
 */
class CrossEncoderRerankerTest {

    // ── Live availability (nexus-yuh4a) ─────────────────────────────────────

    @Test
    void availableTracksTheFilesOnDiskLive_andReportsPresenceNotLoadability(@TempDir Path dir) throws Exception {
        Path model = dir.resolve("onnx/model.onnx");
        Path tokenizer = dir.resolve("onnx/tokenizer.json");
        var reranker = new CrossEncoderReranker(model.toString(), tokenizer.toString());

        assertThat(reranker.available()).as("neither file").isFalse();

        Files.createDirectories(model.getParent());
        Files.writeString(model, "m");
        assertThat(reranker.available()).as("model only: a half install is not available").isFalse();

        Files.writeString(tokenizer, "t");
        assertThat(reranker.available()).as("both files appeared after construction: read live from the files")
                .isTrue();

        Files.delete(model);
        assertThat(reranker.available()).as("a file removed again: flips back").isFalse();
    }

    @Test
    void filesThatFailToLoadReadUnavailableUntilTheyChange(@TempDir Path dir) throws Exception {
        // nexus-vk1l1: present files that cannot load read true until a rerank tries them; after the
        // failed load they read false for as long as the files are the ones that failed, and true again
        // once either file is replaced, so a re-provision is picked up without a restart.
        Path model = dir.resolve("model.onnx");
        Path tokenizer = dir.resolve("tokenizer.json");
        Files.writeString(model, "not an onnx model");
        Files.writeString(tokenizer, "not a tokenizer");
        var reranker = new CrossEncoderReranker(model.toString(), tokenizer.toString());
        assertThat(reranker.available()).as("never tried: presence is all it knows").isTrue();

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a"), null))
                .isInstanceOf(RerankUpstreamException.class)
                .hasMessageContaining("failed to initialise");
        assertThat(reranker.available()).as("the files that failed to load are still there").isFalse();
        assertThatThrownBy(() -> reranker.rerank("q", List.of("a"), null))
                .as("every rerank retries the load, whatever available() says")
                .isInstanceOf(RerankUpstreamException.class);
        assertThat(reranker.available()).as("the same files failed again").isFalse();

        Files.writeString(model, "a re-provisioned model of another size");
        assertThat(reranker.available()).as("the model was replaced: worth another try").isTrue();

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a"), null))
                .isInstanceOf(RerankUpstreamException.class);
        assertThat(reranker.available()).as("the replacement failed too").isFalse();

        Files.writeString(tokenizer, "a re-provisioned tokenizer, longer than before");
        assertThat(reranker.available()).as("the tokenizer was replaced").isTrue();

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a"), null))
                .isInstanceOf(RerankUpstreamException.class);
        assertThat(reranker.available()).isFalse();
        Files.setLastModifiedTime(model, FileTime.fromMillis(Files.getLastModifiedTime(model).toMillis() + 60_000));
        assertThat(reranker.available()).as("same size, new mtime: a same-size replacement still counts").isTrue();
    }

    @Test
    void availableIsTrueWhenNoRerankerDeclaresOtherwise_theInterfaceDefault() {
        Reranker voyageLike = new Reranker() {
            @Override public String modelToken() { return "rerank-2.5"; }
            @Override public List<Scored> rerank(String q, List<String> d, Integer k) { return List.of(); }
        };
        assertThat(voyageLike.available()).isTrue();
    }

    @Test
    void sendsTextOffMachineIsTrueForAnyRerankerThatDoesNotSayOtherwise_theInterfaceDefaultFailsClosed() {
        // RDR-243 Q4: a future off-machine reranker that forgets to declare itself must be treated as one, so the
        // fused stage still keeps sensitive rows out of it. A local reranker has to say it stays on the machine.
        Reranker undeclared = new Reranker() {
            @Override public String modelToken() { return "some-future-remote-reranker"; }
            @Override public List<Scored> rerank(String q, List<String> d, Integer k) { return List.of(); }
        };
        assertThat(undeclared.sendsTextOffMachine()).isTrue();
    }

    @Test
    void theLocalCrossEncoderDeclaresThatItSendsNothingOffTheMachine() {
        assertThat(new CrossEncoderReranker().sendsTextOffMachine()).isFalse();
    }

    // ── Scoring/order seam (static, model-free) ──────────────────────────────

    @Test
    void toScoredSortsByLogitDescendingKeepingInputIndices() {
        var out = CrossEncoderReranker.toScored(new float[] {-2.5f, 7.25f, 0.5f}, null);

        assertThat(out).containsExactly(
                new Reranker.Scored(1, 7.25),
                new Reranker.Scored(2, 0.5),
                new Reranker.Scored(0, -2.5));
    }

    @Test
    void toScoredTruncatesToTopK() {
        var out = CrossEncoderReranker.toScored(new float[] {1f, 3f, 2f}, 2);

        assertThat(out).containsExactly(
                new Reranker.Scored(1, 3.0),
                new Reranker.Scored(2, 2.0));
    }

    @Test
    void flattenLogitsHandlesBothExportShapes() {
        // MS-MARCO cross-encoder exports declare logits as (batch, 1) or (batch,).
        assertThat(CrossEncoderReranker.flattenLogits(
                new float[][] {{0.5f}, {1.5f}}, 2)).containsExactly(0.5f, 1.5f);
        assertThat(CrossEncoderReranker.flattenLogits(
                new float[] {0.5f, 1.5f}, 2)).containsExactly(0.5f, 1.5f);
    }

    @Test
    void flattenLogitsRejectsShapeMismatch() {
        // A (batch, 2) classifier head or a wrong-cardinality output must degrade
        // loud (typed), never be silently reinterpreted as scores.
        assertThatThrownBy(() -> CrossEncoderReranker.flattenLogits(
                new float[][] {{0.5f, 0.7f}, {1.5f, 0.1f}}, 2))
                .isInstanceOf(RerankUpstreamException.class);
        assertThatThrownBy(() -> CrossEncoderReranker.flattenLogits(new float[] {0.5f}, 2))
                .isInstanceOf(RerankUpstreamException.class);
        assertThatThrownBy(() -> CrossEncoderReranker.flattenLogits("nonsense", 2))
                .isInstanceOf(RerankUpstreamException.class);
    }

    // ── Input validation (mirrors VoyageReranker semantics) ──────────────────

    @Test
    void blankQueryAndBadTopKThrowWithoutTouchingModel(@TempDir Path tmp) {
        var rr = rerankerAt(tmp);
        assertThatThrownBy(() -> rr.rerank(" ", List.of("a"), null))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> rr.rerank(null, List.of("a"), null))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> rr.rerank("q", List.of("a"), 0))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void emptyDocumentsReturnEmptyWithoutTouchingModel(@TempDir Path tmp) {
        var rr = rerankerAt(tmp);
        assertThat(rr.rerank("q", List.of(), null)).isEmpty();
        assertThat(rr.rerank("q", null, null)).isEmpty();
    }

    @Test
    void moreThanMaxDocsThrowsNeverTruncates(@TempDir Path tmp) {
        List<String> docs = new ArrayList<>(
                Collections.nCopies(CrossEncoderReranker.MAX_DOCS_PER_REQUEST + 1, "d"));
        assertThatThrownBy(() -> rerankerAt(tmp).rerank("q", docs, null))
                .isInstanceOf(IllegalArgumentException.class);
    }

    // ── Missing-model posture: typed degrade, never a boot failure ───────────

    @Test
    void missingModelRaisesTypedRerankUpstreamExceptionWithRemedy(@TempDir Path tmp) {
        // Construction is cheap and touches no I/O (the engine boots before the
        // client may have provisioned the ~91MB artifact); the first rerank call
        // must fail TYPED with the provisioning remedy so the fused stage
        // degrades LOUD instead of 500ing the search.
        var rr = rerankerAt(tmp);

        assertThatThrownBy(() -> rr.rerank("q", List.of("a"), null))
                .isInstanceOf(RerankUpstreamException.class)
                .hasMessageContaining("not found")
                .hasMessageContaining("nx");
    }

    // ── Sub-batching (GH #1716) ──────────────────────────────────────────────

    /** Records the ranges it is asked for and scores row i as i, so order and coverage show in the output. */
    private static List<int[]> runSubBatches(int total, int size, float[][] outScores) throws Exception {
        List<int[]> calls = new ArrayList<>();
        outScores[0] = CrossEncoderReranker.scoreInSubBatches(total, size, (from, to) -> {
            calls.add(new int[]{from, to});
            float[] part = new float[to - from];
            for (int i = 0; i < part.length; i++) part[i] = from + i;
            return part;
        });
        return calls;
    }

    private static void assertBatches(int total, int size, int... expectedBounds) throws Exception {
        float[][] scores = new float[1][];
        List<int[]> calls = runSubBatches(total, size, scores);
        assertThat(calls).hasSize(expectedBounds.length / 2);
        for (int c = 0; c < calls.size(); c++) {
            assertThat(calls.get(c)).containsExactly(expectedBounds[2 * c], expectedBounds[2 * c + 1]);
        }
        assertThat(scores[0]).hasSize(total);
        for (int i = 0; i < total; i++) assertThat(scores[0][i]).isEqualTo((float) i);
    }

    @Test
    void fewerDocumentsThanOneSubBatchRunOnce() throws Exception {
        assertBatches(5, 32, 0, 5);
    }

    @Test
    void exactlyOneSubBatchRunsOnce() throws Exception {
        assertBatches(32, 32, 0, 32);
    }

    @Test
    void anExactMultipleOfTheSizeHasNoShortTail() throws Exception {
        assertBatches(96, 32, 0, 32, 32, 64, 64, 96);
    }

    @Test
    void aPartialLastSubBatchCoversTheRemainder() throws Exception {
        assertBatches(70, 32, 0, 32, 32, 64, 64, 70);
        assertBatches(33, 32, 0, 32, 32, 33);
    }

    @Test
    void theMostDocumentsARequestMayCarryCoverEveryIndexOnce() throws Exception {
        float[][] scores = new float[1][];
        List<int[]> calls = runSubBatches(CrossEncoderReranker.MAX_DOCS_PER_REQUEST,
                CrossEncoderReranker.SUB_BATCH_SIZE, scores);
        assertThat(calls).hasSize((CrossEncoderReranker.MAX_DOCS_PER_REQUEST + 31) / 32);
        assertThat(calls.stream().mapToInt(c -> c[1] - c[0]).sum()).isEqualTo(1000);
    }

    @Test
    void aSubBatchThatReturnsTheWrongNumberOfScoresIsRefusedNotMisaligned() {
        assertThatThrownBy(() -> CrossEncoderReranker.scoreInSubBatches(10, 4, (from, to) -> new float[1]))
                .isInstanceOf(RerankUpstreamException.class)
                .hasMessageContaining("[0,4)");
    }

    @Test
    void aFailureInOneSubBatchStopsTheRun() {
        List<Integer> seen = new ArrayList<>();
        assertThatThrownBy(() -> CrossEncoderReranker.scoreInSubBatches(100, 32, (from, to) -> {
            seen.add(from);
            if (from == 32) throw new IllegalStateException("boom");
            return new float[to - from];
        })).isInstanceOf(IllegalStateException.class);
        assertThat(seen).containsExactly(0, 32);
    }

    @Test
    void theProductionSubBatchSizeStaysInTheBoundedRange() {
        assertThat(CrossEncoderReranker.SUB_BATCH_SIZE).isBetween(16, 32);
    }

    @Test
    void theProductionConstructorSubBatchesAndTurnsTheCpuArenaOff() {
        var production = new CrossEncoderReranker("m", "t");
        assertThat(production.subBatchSize()).isEqualTo(CrossEncoderReranker.SUB_BATCH_SIZE);
        assertThat(production.cpuArena()).as("CPU arena kept").isFalse();
    }

    @Test
    void aNonPositiveSubBatchSizeIsRefused() {
        assertThatThrownBy(() -> new CrossEncoderReranker("m", "t", 0, false))
                .isInstanceOf(IllegalArgumentException.class);
    }

    private static CrossEncoderReranker rerankerAt(Path dir) {
        return new CrossEncoderReranker(
                dir.resolve("model.onnx").toString(),
                dir.resolve("tokenizer.json").toString());
    }

    // ── Shutdown refusal at tokenize (nexus-89lp5) ──────────────────────────

    @Test
    void aRefusedTokenizeDegradesAsShuttingDownNotAsAScoringFailure() {
        var gate = new OrtInitGate();
        var tok = new GatedTokenizer(gate, new GatedTokenizer.Codec() {
            @Override public ai.djl.huggingface.tokenizers.Encoding encode(String text) { return null; }
            @Override public ai.djl.huggingface.tokenizers.Encoding encode(String text, String pair) { return null; }
            @Override public void close() { }
        }, 100);
        assertThat(gate.quiesce(0)).as("shutdown has begun").isTrue();
        var reranker = new CrossEncoderReranker("unused-model", "unused-tokenizer");
        reranker.adoptTokenizerForTest(tok);

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a", "b"), null))
                .isInstanceOf(RerankUpstreamException.class)
                .hasMessageContaining("service is shutting down")
                .hasMessageNotContaining("scoring failed")
                .hasCauseInstanceOf(OrtInitGate.ShutdownInProgressException.class);
        assertThat(reranker.sessionRunCount()).as("no run began").isZero();
    }

    // ── Permit per sub-batch (GH #1716) ─────────────────────────────────────

    /** A gate that counts acquires and closes, and can refuse the Nth acquire. */
    private static final class CountingGate implements PermitScopedReranker.Gate {
        int acquires;
        int closes;
        final int refuseAt;
        final RuntimeException refusal;

        CountingGate(int refuseAt, RuntimeException refusal) {
            this.refuseAt = refuseAt;
            this.refusal = refusal;
        }

        @Override
        public PermitScopedReranker.Held acquire(int subBatch, int subBatches) {
            acquires++;
            if (acquires == refuseAt) throw refusal;
            return () -> closes++;
        }
    }

    private static CrossEncoderReranker rerankerWithAnEncodeThatCountsCalls(int[] encodes) {
        var tok = new GatedTokenizer(new OrtInitGate(), new GatedTokenizer.Codec() {
            @Override public ai.djl.huggingface.tokenizers.Encoding encode(String text) { return null; }
            @Override public ai.djl.huggingface.tokenizers.Encoding encode(String text, String pair) {
                encodes[0]++;
                throw new IllegalStateException("encode reached");
            }
            @Override public void close() { }
        }, 100);
        var reranker = new CrossEncoderReranker("unused-model", "unused-tokenizer");
        reranker.adoptTokenizerForTest(tok);
        return reranker;
    }

    @Test
    void aRefusedAdmissionIsNotWrappedIntoAScoringFailureAndNothingIsTokenized() {
        // RerankStage degrades on RerankUpstreamException; an admission refusal must reach the handler as the
        // typed 503, so the reranker rethrows it as it came.
        int[] encodes = {0};
        var reranker = rerankerWithAnEncodeThatCountsCalls(encodes);
        var refusal = LocalOnnxAdmission.admissionTimeoutException("interactive rerank", 10_000);
        var gate = new CountingGate(1, refusal);

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a", "b"), null, gate))
                .isSameAs(refusal)
                .isNotInstanceOf(RerankUpstreamException.class);
        assertThat(encodes[0]).as("a refused permit starts no work").isZero();
        assertThat(gate.closes).isZero();
    }

    @Test
    void anInterruptedAdmissionWaitIsNotWrappedEither() {
        int[] encodes = {0};
        var reranker = rerankerWithAnEncodeThatCountsCalls(encodes);
        var interrupted = new PermitScopedReranker.AdmissionInterruptedException(
                "interrupted awaiting local ONNX admission for rerank", new InterruptedException());
        var gate = new CountingGate(1, interrupted);

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a"), null, gate)).isSameAs(interrupted);
        assertThat(encodes[0]).isZero();
    }

    @Test
    void aSubBatchThatFailsAfterItsPermitGivesThePermitBack() {
        int[] encodes = {0};
        var reranker = rerankerWithAnEncodeThatCountsCalls(encodes);
        var gate = new CountingGate(Integer.MAX_VALUE, null);

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a", "b"), null, gate))
                .isInstanceOf(RerankUpstreamException.class).hasMessageContaining("encode reached");
        assertThat(encodes[0]).as("the first sub-batch got to its encode").isEqualTo(1);
        assertThat(gate.acquires).as("one permit taken").isEqualTo(1);
        assertThat(gate.closes).as("and given back").isEqualTo(1);
    }

    @Test
    void theThreeArgumentRerankRunsUngatedAndReachesTheFirstEncode() {
        int[] encodes = {0};
        var reranker = rerankerWithAnEncodeThatCountsCalls(encodes);

        assertThatThrownBy(() -> reranker.rerank("q", List.of("a"), null))
                .isInstanceOf(RerankUpstreamException.class);
        assertThat(encodes[0]).isEqualTo(1);
    }
}
