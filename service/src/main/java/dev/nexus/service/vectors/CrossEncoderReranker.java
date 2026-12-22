// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ai.djl.huggingface.tokenizers.Encoding;
import ai.onnxruntime.OnnxTensor;
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtException;
import ai.onnxruntime.OrtSession;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.LongBuffer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.BiFunction;
import java.util.function.Function;
import java.util.function.LongSupplier;

/**
 * RDR-188 bead nexus-9o6y2.3 — LOCAL cross-encoder reranker for the no-Voyage
 * posture (RDR-109/160 lineage: server-side rerank must never resurrect a
 * client-side key requirement).
 *
 * <p>Clones {@link Bge768Embedder}'s substrate (DJL HuggingFace tokenizer +
 * onnxruntime-java {@link OrtSession}) for {@code cross-encoder/ms-marco-MiniLM-L-6-v2}
 * (~91MB fp32 ONNX): PAIR-encode {@code (query, document)}, feed
 * {@code input_ids}/{@code attention_mask} (+ {@code token_type_ids} iff the
 * model declares it), read the classifier head's logits — one raw score per
 * document, higher = more relevant (no sigmoid; ordering is all the fused
 * stage consumes). Mirrors the retiring Python {@code LocalCrossEncoder}
 * recipe ({@code cross_encoder.py}) with one deliberate difference: pairs are
 * truncated at {@value #MAX_SEQ_LEN} tokens (BERT's position-embedding bound)
 * instead of trusting every chunk to be short.
 *
 * <p><b>Lazy init, typed failure.</b> Unlike {@link Bge768Embedder} (local
 * mode's ONLY embedder — a missing model is rightly fatal at boot), the
 * reranker is optional capability: construction touches no I/O, and a missing
 * or unloadable artifact surfaces on first use as a typed
 * {@link RerankUpstreamException} naming the provisioning remedy — so the
 * fused stage degrades LOUD per request instead of failing engine boot, and an
 * engine that started before {@code nx init} provisioned the model picks it up
 * on the next rerank without a restart.
 *
 * <p>Model artifact: the OFFICIAL {@code cross-encoder/ms-marco-MiniLM-L-6-v2}
 * {@code onnx/model.onnx} export — standard ops, verified to run on
 * onnxruntime-java by {@code CrossEncoderRerankerInferenceTest} (the bge
 * lesson, RDR-160 CA-1: fused exports don't). The CLI provisions it to
 * {@link #DEFAULT_MODEL_PATH} (the client is the network-facing side; the
 * local service makes no outbound HTTP — same topology invariant as bge).
 *
 * <p>Thread-safe: {@link OrtSession} and {@link GatedTokenizer} are
 * documented thread-safe for inference/encode; init is double-checked-locked.
 */
public final class CrossEncoderReranker implements PermitScopedReranker {

    private static final Logger log = LoggerFactory.getLogger(CrossEncoderReranker.class);

    /** Canonical Java-read path (provisioned by the CLI, mirroring the bge flow).
     * Root resolved via {@link OnnxModelPaths} (nexus-ogccs): env override, then HOME —
     * matching where the provisioner actually writes, not the passwd entry. */
    public static final String DEFAULT_MODEL_PATH =
            OnnxModelPaths.root() + "/ms-marco-minilm-l6-v2/onnx/model.onnx";

    public static final String DEFAULT_TOKENIZER_PATH =
            OnnxModelPaths.root() + "/ms-marco-minilm-l6-v2/onnx/tokenizer.json";

    /** Same request-sanity cap as {@link VoyageReranker}: reject, never truncate. */
    public static final int MAX_DOCS_PER_REQUEST = 1000;

    /** BERT position-embedding bound for the (query, document) pair. */
    private static final int MAX_SEQ_LEN = 512;

    /**
     * Pairs per {@code session.run} (GH #1716). One run over every candidate needs an attention tensor of
     * {@code docs x heads x len x len} floats (296 x 12 x 512 x 512 x 4 bytes is 3.7 GB), so the run's peak
     * grows with the candidate count. Fixed sub-batches bound it, and each pads to its own longest pair.
     */
    static final int SUB_BATCH_SIZE = 32;

    /** Env var: milliseconds one search's rerank may take, from the start of scoring (GH #1716). Zero: no budget. */
    static final String DEADLINE_ENV = "NX_RERANK_DEADLINE_MS";

    /**
     * Default budget for one local rerank, in milliseconds. A 1000-candidate rerank measured 24.4 s on an arm64
     * Mac and an estimated 50 to 60 s on a 16-core Linux host, with no time bound before this.
     */
    static final long DEFAULT_DEADLINE_BUDGET_MS = 30_000L;

    private final String modelPath;
    private final String tokenizerPath;
    private final int subBatchSize;
    /** GH #1716: false (production) turns the session's CPU arena allocator off; see {@link #ensureInitialized}. */
    private final boolean cpuArena;

    /** GH #1716: milliseconds one rerank may take; zero or negative means no budget (the request deadline still applies). */
    private final long deadlineBudgetMs;
    private final LongSupplier clock;
    /** The request's deadline in {@code clock} units, or {@link RequestDeadlineProbe#NONE}. */
    private final LongSupplier requestDeadline;
    /** Test seam: when set, scores sub-batches with it instead of the ONNX session; see {@link #adoptScorerForTest}. */
    private volatile BiFunction<String, List<String>, SubBatchScorer> testScorer;

    /** Test observable (GH #1716): how many sub-batches, so how many {@code session.run} calls, have started. */
    private int sessionRuns;

    private final Object initLock = new Object();
    private volatile boolean initialized;
    private OrtEnvironment       ortEnv;
    private OrtSession           session;
    private GatedTokenizer       tokenizer;
    private boolean              wantsTokenTypeIds;
    /** nexus-vk1l1: {@link #fingerprint()} of the artifacts when init last failed, or null. */
    private volatile String      failedFingerprint;

    /**
     * Construct with the canonical artifact paths and the rerank budget from {@value #DEADLINE_ENV}. Touches no
     * I/O (lazy init).
     *
     * @throws IllegalArgumentException the variable is set and is not an integer
     */
    public CrossEncoderReranker() {
        this(DEFAULT_MODEL_PATH, DEFAULT_TOKENIZER_PATH, SUB_BATCH_SIZE, false,
                configuredBudgetMs(System::getenv), System::nanoTime, RequestDeadlineProbe::currentDeadlineNanos);
    }

    /** Construct with explicit paths (testing / non-default provisioning). Touches no I/O. */
    public CrossEncoderReranker(String modelPath, String tokenizerPath) {
        this(modelPath, tokenizerPath, SUB_BATCH_SIZE, false);
    }

    private static long configuredBudgetMs(Function<String, String> env) {
        long budgetMs = deadlineBudgetMsFromEnv(env);
        log.info("event=rerank_deadline_configured budget_ms={} env={}", budgetMs, DEADLINE_ENV);
        return budgetMs;
    }

    /**
     * Env-injectable resolver for the rerank budget: unset or blank is {@link #DEFAULT_DEADLINE_BUDGET_MS}; an
     * integer of zero or more is taken as it is, and zero turns the budget off. A negative value or one that is
     * not an integer is refused loudly, as the admission knobs are, never coerced to a default.
     */
    static long deadlineBudgetMsFromEnv(Function<String, String> env) {
        String raw = env.apply(DEADLINE_ENV);
        if (raw == null || raw.isBlank()) {
            return DEFAULT_DEADLINE_BUDGET_MS;
        }
        long parsed;
        try {
            parsed = Long.parseLong(raw.trim());
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(DEADLINE_ENV + " must be an integer, got: " + raw, e);
        }
        if (parsed < 0) {
            throw new IllegalArgumentException(
                    DEADLINE_ENV + " must be zero (no budget) or positive, got: " + parsed);
        }
        return parsed;
    }

    /**
     * Test and measurement seam (GH #1716): a sub-batch size (1000 or more is the old one-shot run) and
     * whether the session keeps its CPU arena.
     */
    CrossEncoderReranker(String modelPath, String tokenizerPath, int subBatchSize, boolean cpuArena) {
        this(modelPath, tokenizerPath, subBatchSize, cpuArena, DEFAULT_DEADLINE_BUDGET_MS, System::nanoTime,
                RequestDeadlineProbe::currentDeadlineNanos);
    }

    /** Test seam (GH #1716): the rerank budget, the clock and the request deadline are injected. */
    CrossEncoderReranker(String modelPath, String tokenizerPath, int subBatchSize, boolean cpuArena,
                         long deadlineBudgetMs, LongSupplier clock, LongSupplier requestDeadline) {
        if (subBatchSize <= 0) {
            throw new IllegalArgumentException("subBatchSize must be positive, got " + subBatchSize);
        }
        this.modelPath = modelPath;
        this.tokenizerPath = tokenizerPath;
        this.subBatchSize = subBatchSize;
        this.cpuArena = cpuArena;
        this.deadlineBudgetMs = deadlineBudgetMs;
        this.clock = clock;
        this.requestDeadline = requestDeadline;
    }

    /** Test observable (GH #1716): sub-batches started since construction (one {@code session.run} each). */
    synchronized int sessionRunCount() { return sessionRuns; }

    private synchronized void countSessionRun() { sessionRuns++; }

    /** Test observable (GH #1716): the pairs per run this reranker was built with. */
    int subBatchSize() { return subBatchSize; }

    /** Test observable (GH #1716): whether the session keeps the CPU arena. */
    boolean cpuArena() { return cpuArena; }

    @Override
    public String modelToken() {
        return "ms-marco-minilm-l6-v2";
    }

    /**
     * Read live (nexus-yuh4a): true once the session is loaded, else true only while BOTH the model
     * and the tokenizer are regular files on disk now, and they are not the files a load already
     * failed on (nexus-vk1l1). A failed init records the artifacts' size and mtime, taken before the
     * load; while both are unchanged this reads false, and replacing either file reads true again.
     * This only answers status: every rerank retries the load whatever this says, so a failure for a
     * reason outside the files (native memory, say) reads false only until a rerank loads them. A
     * replacement with the same size and mtime is not seen, and a native {@link Error} from ONNX
     * Runtime is not recorded. Stats only, no ONNX runtime, so a status poll stays cheap. Files never
     * tried still read true: presence is all that is known until a rerank loads them.
     */
    @Override
    public boolean available() {
        if (initialized) return true;
        if (!(Files.isRegularFile(Path.of(modelPath)) && Files.isRegularFile(Path.of(tokenizerPath)))) {
            return false;
        }
        String failed = failedFingerprint;
        return failed == null || !failed.equals(fingerprint());
    }

    /** The cross-encoder scores in this process (ONNX Runtime) and sends no text to another machine (RDR-243 Q4). */
    @Override
    public boolean sendsTextOffMachine() {
        return false;
    }

    /** Size and mtime of both artifacts, or null when either cannot be read. */
    private String fingerprint() {
        try {
            StringBuilder sb = new StringBuilder();
            for (String p : new String[]{modelPath, tokenizerPath}) {
                Path path = Path.of(p);
                sb.append(Files.size(path)).append(':')
                  .append(Files.getLastModifiedTime(path).toMillis()).append(';');
            }
            return sb.toString();
        } catch (IOException | RuntimeException e) {
            return null;
        }
    }

    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK) {
        return rerank(query, documents, topK, Gate.UNGATED);
    }

    /** A fresh deadline for one search's rerank: {@code deadlineBudgetMs} and the request deadline, started on first use. */
    @Override
    public RerankDeadline newDeadline() {
        return new RerankDeadline(clock, deadlineBudgetMs, requestDeadline, subBatchSize);
    }

    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK, RerankDeadline deadline) {
        return rerank(query, documents, topK, Gate.UNGATED, deadline);
    }

    /**
     * Takes one permit from {@code gate} for each sub-batch and gives it back before the next (GH #1716), so a
     * waiter queued at the gate is served after at most one sub-batch. A refused or interrupted acquire ends the
     * whole rerank with the gate's own exception (never wrapped into a {@link RerankUpstreamException}, which
     * the fused stage would degrade on), and no partial scores return.
     *
     * <p><b>Deadline (GH #1716).</b> The rerank has the earlier of the request's deadline and
     * {@code deadlineBudgetMs} from the start of scoring (after the one-time model load), shared by every call
     * of the search that passes the same {@link RerankDeadline}. Before each
     * sub-batch, with no permit held, it checks the clock; a passed deadline ends the rerank with a
     * {@link RerankDeadlineExceededException} and no further permit is taken. The wait for a sub-batch's permit
     * is bounded by the time left, so a rerank does not queue past its deadline either.
     */
    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK, Gate gate) {
        return rerank(query, documents, topK, gate, newDeadline());
    }

    /**
     * {@link #rerank(String, List, Integer, Gate)} within {@code deadline}, which the caller shares across the
     * calls of one search; the clock starts at the first call that gets here, after the model load. A null
     * {@code deadline} is a fresh one for this call alone.
     */
    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK, Gate gate,
                               RerankDeadline deadline) {
        if (query == null || query.isBlank()) {
            throw new IllegalArgumentException("rerank query must be non-blank");
        }
        if (topK != null && topK <= 0) {
            throw new IllegalArgumentException("rerank top_k must be positive, got " + topK);
        }
        if (documents == null || documents.isEmpty()) {
            return List.of();
        }
        if (documents.size() > MAX_DOCS_PER_REQUEST) {
            throw new IllegalArgumentException(
                    "rerank request has " + documents.size() + " documents; the local cross-encoder"
                    + " cap is " + MAX_DOCS_PER_REQUEST + " — refusing to silently truncate.");
        }
        if (testScorer == null) {
            ensureInitialized();
        }
        try {
            float[] logits = scoreBatch(query, documents, gate, deadline == null ? newDeadline() : deadline);
            return toScored(logits, topK);
        } catch (RerankUpstreamException | OnnxAdmissionTimeoutException | AdmissionInterruptedException e) {
            throw e;
        } catch (OrtInitGate.ShutdownInProgressException e) {
            // nexus-89lp5: a refused tokenize (each sub-batch's encode loop runs before its gated run)
            // degrades exactly like a refused or cancelled run (nexus-o5xyx.3).
            throw new RerankUpstreamException(
                    "local cross-encoder unavailable: service is shutting down", e);
        } catch (Exception e) {
            throw new RerankUpstreamException(
                    "local cross-encoder scoring failed: " + e.getMessage(), e);
        }
    }

    // ── Lazy init ─────────────────────────────────────────────────────────────

    private void ensureInitialized() {
        if (initialized) return;
        synchronized (initLock) {
            if (initialized) return;
            for (String[] req : new String[][]{
                    {modelPath, "cross-encoder ONNX model"}, {tokenizerPath, "cross-encoder tokenizer"}}) {
                if (!Files.isRegularFile(Path.of(req[0]))) {
                    throw new RerankUpstreamException(
                            "local cross-encoder unavailable: " + req[1] + " not found at " + req[0]
                            + ". Provision the ms-marco-MiniLM-L-6-v2 artifacts via `"
                            + BootPlan.PROVISION_COMMAND + "` (RDR-188 P1.3); an engine that loaded the local bge model "
                            + "picks them up on the next rerank, otherwise restart the engine.");
                }
            }
            // nexus-o5xyx.1: this init runs on a request thread, so a SIGTERM can land in
            // it long after boot. Hold process exit off until ORT init returns (see
            // OrtInitGate); once exit has begun, degrade this request loudly instead of
            // starting native init the JVM is about to tear down.
            OrtInitGate.Scope initScope;
            try {
                initScope = OrtInitGate.process().enter("cross-encoder");
            } catch (OrtInitGate.ShutdownInProgressException e) {
                throw new RerankUpstreamException(
                        "local cross-encoder unavailable: service is shutting down", e);
            }
            OrtSession          sess = null;
            GatedTokenizer      tok  = null;
            // nexus-vk1l1: taken before the load, so a file replaced while a load fails is not
            // recorded as the failed one.
            String attempted = fingerprint();
            try (var sessionOpts = new OrtSession.SessionOptions()) {
                // nexus-00wsf: the intra-op width of this SHARED session comes from one
                // resolver (OnnxThreadPolicy: ORT's own default unless an operator overrides);
                // concurrency is bounded by LocalOnnxAdmission, never by this number.
                var intraOp = OnnxThreadPolicy.intraOpThreads();
                if (intraOp.isPresent()) {
                    sessionOpts.setIntraOpNumThreads(intraOp.getAsInt());
                }
                // GH #1716: the default CPU arena keeps the high-water mark of its runs and never gives it
                // back, so one wide one-shot rerank pinned the process at tens of GB. Without it each run's
                // tensors go back to the allocator when the run ends. Measured on 296 pairs at the 512-token
                // cap in sub-batches of 32, two runs each, resident memory after the runs (JVM heap kept small):
                //   one request, arena on:     2.3 GB held for good on Linux x86_64 and on macOS arm64.
                //   one request, arena off:    Linux 0.33 GB (run peak 1.33 GB). macOS 2.6 GB at the end of
                //                              the run, then about 0.24 GB after 40 s idle.
                //   four concurrent, arena on: 5.2 GB held on both.
                //   four concurrent, arena off: Linux 0.41 GB (run peak 4.2 GB). macOS 5.0 GB still held 63 s
                //                              after the last run (2.8 GB after malloc_zone_pressure_relief),
                //                              and a run peak of 8.6 GB against 5.2 GB with the arena on.
                // So off frees the memory to the allocator, but macOS libmalloc keeps freed large blocks
                // until pressure relief, and arena off costs time on Linux (one request 17.4 s against
                // 12.4 s, four 39.6 s against 29.4 s; one run each); macOS showed no difference.
                if (!cpuArena) {
                    sessionOpts.setCPUArenaAllocator(false);
                }
                OrtEnvironment env = OrtEnvironment.getEnvironment();
                sess = env.createSession(modelPath, sessionOpts);
                // nexus-17jvq: through LocalTokenizers, never the DJL builder directly. Padded per batch in scoreBatch().
                tok = GatedTokenizer.build(tokenizerPath, MAX_SEQ_LEN);
                this.ortEnv = env;
                this.session = sess;
                this.tokenizer = tok;
                this.wantsTokenTypeIds = sess.getInputNames().contains("token_type_ids");
                this.failedFingerprint = null;
                this.initialized = true;
                log.info("event=cross_encoder_reranker_loaded model={} tokenizer={} token_type_ids={}",
                        modelPath, tokenizerPath, wantsTokenTypeIds);
            } catch (Exception e) {
                if (tok != null)  { try { tok.close();  } catch (Exception ignored) {} }
                if (sess != null) { try { sess.close(); } catch (Exception ignored) {} }
                failedFingerprint = attempted;
                log.warn("event=cross_encoder_reranker_init_failed model={} error={}", modelPath, e.toString());
                throw new RerankUpstreamException(
                        "local cross-encoder failed to initialise from " + modelPath + ": "
                        + e.getMessage() + ". Re-provision via `" + BootPlan.PROVISION_COMMAND
                        + "` (the artifact may be"
                        + " truncated or a fused export onnxruntime-java cannot run).", e);
            } finally {
                initScope.close();
            }
        }
    }

    // ── Inference ─────────────────────────────────────────────────────────────

    /** Scores {@code [from, to)} of the documents; the {@code to - from} logits come back in order. */
    @FunctionalInterface
    interface SubBatchScorer {
        float[] score(int from, int to) throws Exception;
    }

    /**
     * Run {@code scorer} over {@code [0, total)} in consecutive ranges of {@code size} (the last one may be
     * short) and join the results in order. Package-private: the model-free seam for the batching bounds.
     */
    static float[] scoreInSubBatches(int total, int size, SubBatchScorer scorer) throws Exception {
        float[] out = new float[total];
        for (int from = 0; from < total; from += size) {
            int to = Math.min(from + size, total);
            float[] part = scorer.score(from, to);
            if (part.length != to - from) {
                throw new RerankUpstreamException(
                        "cross-encoder sub-batch [" + from + "," + to + ") returned " + part.length + " scores");
            }
            System.arraycopy(part, 0, out, from, part.length);
        }
        return out;
    }

    /** Each sub-batch holds a permit from {@code gate} while it encodes and runs, and no longer. */
    private float[] scoreBatch(String query, List<String> documents, Gate gate, RerankDeadline deadline)
            throws Exception {
        var testScorerFactory = testScorer;
        SubBatchScorer scorer = testScorerFactory != null
                ? testScorerFactory.apply(query, documents)
                : (from, to) -> scoreSubBatch(query, documents.subList(from, to));
        return scoreGated(documents.size(), gate, deadline, scorer);
    }

    /**
     * Scores {@code [0, total)} in sub-batches of {@code subBatchSize}, each under a permit from {@code gate}
     * and within this rerank's deadline. Package-private: the model-free seam of the deadline tests.
     *
     * <p>The deadline is checked before each sub-batch's permit is taken, so the check holds nothing, and the
     * permit wait is bounded by what is left of the deadline. A wait that the deadline cut short and a check
     * that found the deadline passed both end the rerank with {@link RerankDeadlineExceededException}, naming
     * the sub-batches already scored (their scores are not returned).
     */
    float[] scoreGated(int total, Gate gate, RerankDeadline deadline, SubBatchScorer scorer) throws Exception {
        deadline.begin();
        int subBatches = (total + subBatchSize - 1) / subBatchSize;
        return scoreInSubBatches(total, subBatchSize, (from, to) -> {
            int done = from / subBatchSize;
            if (deadline.expired()) {
                throw deadlineExceeded(done, subBatches, deadline);
            }
            Held permit;
            try {
                permit = deadline.bounded()
                        ? gate.acquire(done + 1, subBatches, deadline.remainingNanos())
                        : gate.acquire(done + 1, subBatches);
            } catch (WaitBudgetExpiredException e) {
                throw deadlineExceeded(done, subBatches, deadline);
            }
            try (permit) {
                // The wait may have used up the time that was left: do not start a sub-batch past the deadline.
                if (deadline.expired()) {
                    throw deadlineExceeded(done, subBatches, deadline);
                }
                return scorer.score(from, to);
            }
        });
    }

    private static RerankDeadlineExceededException deadlineExceeded(int done, int subBatches, RerankDeadline deadline) {
        return new RerankDeadlineExceededException(deadline.limit(), done, subBatches, deadline.elapsedMs());
    }

    /**
     * One sub-batch: encode and pad it to its own longest pair, then run it. The encode loop runs before
     * the gated run (it touches no native ORT), so a refused tokenize degrades without opening one.
     */
    private float[] scoreSubBatch(String query, List<String> documents) throws Exception {
        int batchSize = documents.size();

        Encoding[] encodings = new Encoding[batchSize];
        int maxLen = 0;
        for (int i = 0; i < batchSize; i++) {
            // PAIR encoding — [CLS] query [SEP] document [SEP] — the cross-encoder
            // input contract (mirrors the Python client's (query, doc) encode_batch).
            encodings[i] = tokenizer.encode(query, documents.get(i));
            maxLen = Math.max(maxLen, (int) encodings[i].getIds().length);
        }
        maxLen = Math.min(maxLen, MAX_SEQ_LEN);
        maxLen = Math.max(maxLen, 1);

        long[] inputIdsFlat      = new long[batchSize * maxLen];
        long[] attentionMaskFlat = new long[batchSize * maxLen];
        long[] tokenTypeIdsFlat  = new long[batchSize * maxLen];

        for (int i = 0; i < batchSize; i++) {
            long[] ids   = encodings[i].getIds();
            long[] mask  = encodings[i].getAttentionMask();
            long[] types = encodings[i].getTypeIds();
            int seqLen = Math.min(ids.length, maxLen);
            int offset = i * maxLen;
            for (int j = 0; j < seqLen; j++) {
                inputIdsFlat[offset + j]      = ids[j];
                attentionMaskFlat[offset + j] = mask[j];
                tokenTypeIdsFlat[offset + j]  = types[j];
            }
        }

        long[] shape = {batchSize, maxLen};

        // nexus-o5xyx.3: each sub-batch's run sits in the OrtInitGate from tensor creation to tensor
        // release, and shutdown cancels it (see GatedRun). A run cancelled or refused by shutdown throws
        // ShutdownInProgressException, which ends the whole rerank (no later sub-batch starts) and
        // rerank() turns into a loud RerankUpstreamException.
        try (GatedRun run = GatedRun.open("cross-encoder-run")) {
            OnnxTensor inputIdsTensor      = null;
            OnnxTensor attentionMaskTensor = null;
            OnnxTensor tokenTypeIdsTensor  = null;
            try {
                inputIdsTensor      = OnnxTensor.createTensor(ortEnv, LongBuffer.wrap(inputIdsFlat), shape);
                attentionMaskTensor = OnnxTensor.createTensor(ortEnv, LongBuffer.wrap(attentionMaskFlat), shape);

                Map<String, OnnxTensor> inputs = new HashMap<>();
                inputs.put("input_ids", inputIdsTensor);
                inputs.put("attention_mask", attentionMaskTensor);
                if (wantsTokenTypeIds) {
                    tokenTypeIdsTensor = OnnxTensor.createTensor(ortEnv, LongBuffer.wrap(tokenTypeIdsFlat), shape);
                    inputs.put("token_type_ids", tokenTypeIdsTensor);
                }

                countSessionRun();
                try (OrtSession.Result result = session.run(inputs, run.options())) {
                    return flattenLogits(result.get(0).getValue(), batchSize);
                } catch (OrtException e) {
                    throw run.cancelledOr(e);
                }
            } finally {
                if (inputIdsTensor != null)      inputIdsTensor.close();
                if (attentionMaskTensor != null) attentionMaskTensor.close();
                if (tokenTypeIdsTensor != null)  tokenTypeIdsTensor.close();
            }
        }
    }

    /**
     * Flatten the classifier head's output to one logit per document.
     *
     * <p>MS-MARCO cross-encoder exports declare {@code logits} as {@code (batch, 1)}
     * or {@code (batch,)} (the Python client reshapes {@code (-1)} for the same
     * reason). Anything else — a multi-class head, a wrong cardinality — degrades
     * LOUD and typed, never gets silently reinterpreted as relevance scores.
     */
    // Package-private: model-free unit seam (CrossEncoderRerankerTest).
    static float[] flattenLogits(Object value, int expectedCount) {
        float[] flat;
        if (value instanceof float[][] twoD) {
            flat = new float[twoD.length];
            for (int i = 0; i < twoD.length; i++) {
                if (twoD[i].length != 1) {
                    throw new RerankUpstreamException(
                            "cross-encoder output row " + i + " has width " + twoD[i].length
                            + " (expected 1 logit per document)");
                }
                flat[i] = twoD[i][0];
            }
        } else if (value instanceof float[] oneD) {
            flat = oneD;
        } else {
            throw new RerankUpstreamException(
                    "cross-encoder output has unexpected type "
                    + (value == null ? "null" : value.getClass().getName()));
        }
        if (flat.length != expectedCount) {
            throw new RerankUpstreamException(
                    "cross-encoder returned " + flat.length + " scores for "
                    + expectedCount + " documents");
        }
        return flat;
    }

    /** Raw logits → {@link Scored} ordered by score descending, {@code topK}-truncated. */
    // Package-private: model-free unit seam (CrossEncoderRerankerTest).
    static List<Scored> toScored(float[] logits, Integer topK) {
        List<Scored> out = new ArrayList<>(logits.length);
        for (int i = 0; i < logits.length; i++) {
            out.add(new Scored(i, logits[i]));
        }
        out.sort(Comparator.comparingDouble(Scored::relevanceScore).reversed());
        return (topK != null && out.size() > topK) ? out.subList(0, topK) : out;
    }

    /**
     * Test seam (nexus-89lp5): mark the reranker loaded around a tokenizer, with no ONNX session, so a
     * model-free test can drive {@link #rerank} to its tokenize step. Nothing past tokenize is reachable.
     */
    void adoptTokenizerForTest(GatedTokenizer t) {
        synchronized (initLock) {
            this.tokenizer = t;
            this.initialized = true;
        }
    }

    /**
     * Test seam (GH #1716): mark the reranker loaded and score each sub-batch with the scorer that
     * {@code factory} builds for the call, so a model-free test drives {@link #rerank} through the real
     * validation, gate, deadline and top-k path. Not reachable from production code.
     */
    void adoptScorerForTest(BiFunction<String, List<String>, SubBatchScorer> factory) {
        this.testScorer = factory;
    }

    /** Release the native session/tokenizer (tests; production holds process lifetime). */
    public void close() {
        synchronized (initLock) {
            if (!initialized) return;
            try { session.close();   } catch (Exception ignored) {}
            try { tokenizer.close(); } catch (Exception ignored) {}
            // ortEnv is a JVM-level singleton; do not close it
            initialized = false;
        }
    }
}
