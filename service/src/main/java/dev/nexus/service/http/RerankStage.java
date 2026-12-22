// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import dev.nexus.service.vectors.Reranker;
import dev.nexus.service.vectors.RerankDeadline;
import dev.nexus.service.vectors.RerankDeadlineExceededException;
import dev.nexus.service.vectors.RerankUpstreamException;
import dev.nexus.service.vectors.UpstreamAuthException;
import dev.nexus.service.vectors.UpstreamRateLimitedException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Function;

/**
 * RDR-188 bead nexus-9o6y2.2 — the fused rerank stage (R2 Option A) shared by
 * the five {@code /v1/vectors/*} search handlers.
 *
 * <p>Reranks rows ALREADY FETCHED under RLS inside the same request — no new
 * tenancy surface, one round trip preserved. The response is an object
 * envelope (only built when the caller opted in with {@code rerank=true}; the
 * bare-array shape of non-rerank responses is untouched):
 *
 * <pre>
 * success:  {"results": [rows reordered, each + "rerank_score"],
 *            "rerank_degraded": false, "rerank_model": "rerank-2.5"}
 * degraded: {"results": [rows in distance order],
 *            "rerank_degraded": true, "rerank_error": "&lt;reason&gt;"}
 * rate-limited degrade additionally carries a structured
 * {@code "rerank_retry_after_seconds": &lt;long&gt;} (nexus-n75jg, critic
 * finding 2 on the nexus-1vpal review) so a well-behaved client can pace
 * itself without parsing the free-text {@code rerank_error} reason. Absent
 * (never {@code null} on the wire — the key itself is omitted) for every
 * other degrade cause.
 * </pre>
 *
 * <p><strong>The degrade is LOUD and structured, never silent</strong> (the
 * locked RDR-188 invariant): any scoring failure — upstream outage, credential
 * rejection, invalid upstream payload, no reranker configured — returns the
 * distance-order rows WITH {@code rerank_degraded=true} and a reason. The
 * client surfaces that field (Gap 2's WARN-only invisibility must not reappear
 * one layer up). Caller errors ({@link IllegalArgumentException}, e.g. the
 * 1000-doc cap) propagate to the handler's 400 mapping — a bad request is not
 * a degrade.
 *
 * <p><strong>A local rerank that runs out of time degrades the same way</strong> (GH #1716): when the
 * cross-encoder reports that the earlier of the request deadline and the rerank budget passed
 * ({@link RerankDeadlineExceededException}), the result is the rows in the order they had before the rerank,
 * {@code rerank_degraded=true}, no {@code rerank_score} on any row, one {@code event=rerank_deadline_exceeded}
 * log line, and a 200, never a 503. The limit is one per search: {@link #applyUnion} shares it across its
 * vector call and extras calls, stops the later calls and drops the scores of the earlier ones, so scored and unscored rows are never ranked together.
 *
 * <p>Rows whose {@code content} is null/blank (reference-only chunks, RDR-169
 * G4) cannot be scored: they are excluded from the scoring call and rank below
 * every scored row, in their original relative order. The reranker's indices
 * refer to the filtered document list and are re-mapped to the original rows
 * here; an out-of-range/duplicate index from the scorer degrades loud rather
 * than corrupting the row mapping.
 *
 * <p><strong>Sensitive rows never reach a reranker that sends text off the machine</strong>
 * (RDR-243 Q4, nexus-rfvyy.8.4). A row whose {@code sensitive} flag is true (set by the
 * search routes' batched chunk-sensitivity lookup, which runs BEFORE this stage) is held
 * back from {@link Reranker#sendsTextOffMachine()} rerankers, i.e. the Voyage client; the
 * local cross-encoder sends nothing anywhere and still scores every row. Held rows use no
 * {@code maxCandidates} slot and carry no {@code rerank_score}.
 *
 * <p><strong>Merge order (slot-preserving)</strong>, written once here and pinned by
 * {@code VoyageRerankSensitivityTest}: a held row keeps the index it had in the input
 * list, which is vector (distance) order. The remaining slots, in index order, are filled
 * by the rows that were not held: first the scored rows by {@code rerank_score}
 * descending, then the unscored ones (textless, past {@code maxCandidates}, past the
 * scorer's {@code topK}) in input order. {@code topK} truncates after the merge. A held
 * row is therefore never demoted below reranked rows and never lost to the cut: a
 * sensitive top-1 hit stays top-1. The cost is ranking quality for the sensitive rows (they
 * rank by vector order alone), which RDR-243 Q4 accepts. {@code topK} is still forwarded to
 * the scorer unchanged: held rows only take slots, so the scorer is never asked for fewer
 * rows than the final cut needs.
 */
public final class RerankStage {

    private static final Logger log = LoggerFactory.getLogger(RerankStage.class);

    /**
     * Env var: how many lexical-only extras one rerank scores on a local reranker (GH #1716): {@link #applyUnion}'s
     * extras, and the rows of {@link #applySkipping} left after the skip.
     */
    static final String MAX_LEXICAL_EXTRAS_ENV = "NX_RERANK_MAX_LEXICAL_EXTRAS";

    /**
     * Default for {@link #MAX_LEXICAL_EXTRAS_ENV}. A provisional figure: the scoring cost of the local
     * cross-encoder is per document and a 1000-extra rerank took 24.4 s on a Mac, so the cap bounds the rows,
     * and the number is to be set from a measurement.
     */
    static final int DEFAULT_MAX_LEXICAL_EXTRAS = 150;

    private final Reranker reranker;   // null = no reranker configured (degrade loud)
    /** Zero: every lexical extra is scored. Otherwise the cap on scorable extras, applied to a local reranker only. */
    private final int maxLexicalExtras;

    /** A stage that scores every lexical extra. */
    public RerankStage(Reranker reranker) {
        this(reranker, 0);
    }

    /**
     * @param maxLexicalExtras the most lexical-only extras {@link #applyUnion} scores when {@code reranker} is
     *                         local (sends no text off the machine); zero or negative scores them all
     */
    public RerankStage(Reranker reranker, int maxLexicalExtras) {
        this.reranker = reranker;
        this.maxLexicalExtras = Math.max(0, maxLexicalExtras);
    }

    /**
     * Env-injectable resolver for {@link #MAX_LEXICAL_EXTRAS_ENV}: unset or blank is
     * {@link #DEFAULT_MAX_LEXICAL_EXTRAS}; zero means uncapped; a negative value or one that is not an integer
     * is refused loudly, never coerced to a default.
     */
    static int maxLexicalExtrasFromEnv(Function<String, String> env) {
        String raw = env.apply(MAX_LEXICAL_EXTRAS_ENV);
        if (raw == null || raw.isBlank()) {
            return DEFAULT_MAX_LEXICAL_EXTRAS;
        }
        int parsed;
        try {
            parsed = Integer.parseInt(raw.trim());
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(MAX_LEXICAL_EXTRAS_ENV + " must be an integer, got: " + raw, e);
        }
        if (parsed < 0) {
            throw new IllegalArgumentException(
                    MAX_LEXICAL_EXTRAS_ENV + " must be zero (uncapped) or positive, got: " + parsed);
        }
        return parsed;
    }

    /**
     * Build the rerank response envelope for {@code rows}.
     *
     * @param query the search query text (the rerank query)
     * @param rows  result rows from the repository, in distance order
     * @param topK  optional cap; applied to the final list on both the success
     *              and the degraded path (the caller sized its consumer for topK)
     */
    Map<String, Object> apply(String query, List<Map<String, Object>> rows, Integer topK) {
        return apply(query, rows, topK, null);
    }

    /**
     * {@link #apply(String, List, Integer)} with a cap on the rows SCORED.
     *
     * <p>{@code maxCandidates} (request field {@code rerank_max_candidates}) bounds the
     * scoring cost, which is per document and the dominant cost of the local cross-encoder
     * (Sam, 2026-10-08, T2 nexus/search-latency-local-mode-2026-10-08: about 3.5 to 4.9 s of
     * a 4 to 5 s CLI search scored all 135 candidates). Only the first {@code maxCandidates}
     * rows with text, in the order the caller handed them (distance order), reach the
     * scorer. Every other row stays in the result, after the scored rows and in its
     * original relative order, with no {@code rerank_score}, so the result count and the
     * response shape are unchanged. {@code null} scores every row (today's behaviour); a
     * value at or above the number of scorable rows is the same thing. Textless rows do
     * not use up a slot. Distinct from {@code topK}, which bounds what comes BACK, not
     * what is scored.
     *
     * @throws IllegalArgumentException {@code maxCandidates} is not positive
     */
    Map<String, Object> apply(String query, List<Map<String, Object>> rows, Integer topK,
                              Integer maxCandidates) {
        return apply(query, rows, topK, maxCandidates, null, null, null, 0);
    }

    /**
     * The rerank of a {@code /hybrid-search} call whose client already holds some of the rows (GH #1716): the
     * default batched lexical leg asks for the lexical rows, and the rows the vector leg also returned are
     * dropped by the client when it merges, so scoring them is wasted work. A row whose {@code id} is in
     * {@code skipIds} is never sent to the scorer and, like an overflow row of {@code maxCandidates}, follows
     * every scored row unscored in its input order. {@code skipIds} is the client's opt in: with it, a local
     * reranker also scores at most {@link #MAX_LEXICAL_EXTRAS_ENV} of the remaining rows (the nearest by
     * distance, which is the order the rows arrive in), counted in {@code rerank_lexical_extras_unscored}
     * and one {@code event=rerank_lexical_extras_capped} log line; a reranker that sends text off the machine
     * honours the skip and is not capped. With {@code skipIds} null this is {@link #apply(String, List,
     * Integer, Integer)} exactly, so a client that does not send the field sees the behaviour it always did.
     *
     * @throws IllegalArgumentException {@code maxCandidates} is not positive
     */
    Map<String, Object> applySkipping(String query, List<Map<String, Object>> rows, Integer topK,
                                      Integer maxCandidates, java.util.Set<String> skipIds) {
        if (skipIds == null) {
            return apply(query, rows, topK, maxCandidates);
        }
        int cap = maxLexicalExtras > 0 && reranker != null && !reranker.sendsTextOffMachine() ? maxLexicalExtras : 0;
        return apply(query, rows, topK, maxCandidates, null, null, skipIds, cap);
    }

    /**
     * @param deadlineHit when not null, {@code [0]} is set to true if this call degraded because the local
     *                    rerank ran out of time (see {@link RerankDeadlineExceededException})
     * @param deadline    the time limit shared by every call of one search ({@link #applyUnion}), or null for
     *                    a limit of this call alone
     * @param skipIds     ids of rows that are not scored (see {@link #applySkipping}), or null for none
     * @param scoreCap    when positive, the most rows scored besides those in {@code skipIds}; the rows past it
     *                    are counted in {@code rerank_lexical_extras_unscored}
     */
    private Map<String, Object> apply(String query, List<Map<String, Object>> rows, Integer topK,
                                      Integer maxCandidates, boolean[] deadlineHit, RerankDeadline deadline,
                                      java.util.Set<String> skipIds, int scoreCap) {
        if (maxCandidates != null && maxCandidates < 1) {
            throw new IllegalArgumentException(
                    "rerank_max_candidates must be at least 1, got " + maxCandidates);
        }
        if (rows.isEmpty()) {
            return envelope(rows, false, null, null);
        }
        if (reranker == null) {
            return degrade(rows, topK, "no reranker configured");
        }

        // Exclude textless rows (reference-only chunks): docIndexToRowIndex maps
        // the reranker's filtered-list indices back to the original rows.
        // Sensitive rows are excluded the same way when the reranker sends text off the machine (Q4).
        boolean holdSensitive = reranker.sendsTextOffMachine();
        List<String> documents = new ArrayList<>(rows.size());
        List<Integer> docIndexToRowIndex = new ArrayList<>(rows.size());
        int heldWithText = 0;
        // GH #1716: the cap of the rows scored besides the skipped ones. maxCandidates keeps its own meaning and
        // the tighter of the two ends the scan; overflow is reported as the cap's only when the cap is the one
        // that ended it.
        int limit = scoreCap > 0 ? (maxCandidates == null ? scoreCap : Math.min(maxCandidates, scoreCap))
                                 : (maxCandidates == null ? Integer.MAX_VALUE : maxCandidates);
        boolean capEnds = scoreCap > 0 && (maxCandidates == null || scoreCap <= maxCandidates);
        int capOverflow = 0;
        for (int i = 0; i < rows.size(); i++) {
            if (documents.size() >= limit) {
                if (capEnds) capOverflow = scorableCount(unskipped(rows.subList(i, rows.size()), skipIds));
                break;
            }
            if (skipIds != null && rows.get(i).get("id") instanceof String id && skipIds.contains(id)) continue;
            Object content = rows.get(i).get("content");
            if (content instanceof String s && !s.isBlank()) {
                if (holdSensitive && isSensitive(rows.get(i))) {
                    heldWithText++;
                    continue;
                }
                documents.add(s);
                docIndexToRowIndex.add(i);
            }
        }
        if (documents.isEmpty()) {
            if (heldWithText > 0) {
                // Nothing left to score once the sensitive rows are withheld: no Voyage call is made.
                // Loud, with the true reason, never the textless message: the rows have text.
                return degrade(rows, topK, "no rerank performed: every rerankable row is sensitive and is "
                        + "withheld from the Voyage reranker (" + heldWithText + " of " + rows.size()
                        + " rows); results are in vector order");
            }
            if (skipIds != null && unskipped(rows, skipIds).isEmpty()) {
                // GH #1716: nothing is left to score because the client already holds every row, which is the
                // skip working, not a rerank that failed: the rows return in input order and the call is not a degrade.
                return envelope(truncate(rows, topK), false, null, null);
            }
            return degrade(rows, topK, "no rerankable content in result rows (all "
                    + rows.size() + " rows are reference-only/textless)");
        }

        List<Reranker.Scored> scored;
        try {
            scored = deadline == null
                    ? reranker.rerank(query, documents, topK)
                    : reranker.rerank(query, documents, topK, deadline);
            if (deadline != null) deadline.checkCompletedCall(documents.size());
        } catch (UpstreamRateLimitedException e) {
            // nexus-1vpal: Voyage is rate limiting and the reranker's bounded
            // budget could not absorb it. Rate-limited reranking is a DEGRADED
            // search, not a broken one — results still serve in distance
            // order, and the loud degrade reason carries the retry-after so
            // the client can pace itself. Deliberately NOT propagated to the
            // handler's whole-request 429 arm: a degrade path exists here.
            log.warn("event=rerank_degraded reason=upstream_rate_limited retry_after_s={} error=\"{}\"",
                     e.retryAfterSeconds(), e.getMessage());
            return degrade(rows, topK, "Voyage AI is rate limiting the reranker (retry after ~"
                    + e.retryAfterSeconds() + "s): " + e.getMessage(), e.retryAfterSeconds());
        } catch (RerankDeadlineExceededException e) {
            // GH #1716: a local rerank that ran out of its time (the earlier of the request deadline and the
            // rerank budget) is a degraded search, not a failed one: the rows return in the order they had
            // before the rerank, no row carries a score from the sub-batches that finished, and nothing is a 503.
            // The sub-batch counts are those of the call that ran out; elapsed_ms is from the start of the
            // search's scoring, and limit says whether the configured budget or the request deadline tripped.
            log.warn("event=rerank_deadline_exceeded limit={} call_sub_batches_done={} call_sub_batches={} "
                     + "elapsed_ms={} call_docs={}",
                     e.limit(), e.subBatchesDone(), e.subBatches(), e.elapsedMs(), documents.size());
            if (deadlineHit != null) deadlineHit[0] = true;
            return degrade(rows, topK, e.getMessage());
        } catch (RerankUpstreamException | UpstreamAuthException e) {
            log.warn("event=rerank_degraded reason=upstream_failure error=\"{}\"", e.getMessage());
            return degrade(rows, topK, e.getMessage());
        } catch (LinkageError e) {
            // nexus-lt84r: "cannot load" covers a native-load failure. A local reranker whose ONNX Runtime
            // native library will not load throws UnsatisfiedLinkError, or NoClassDefFoundError once the
            // class's static initialiser has failed. Both are Errors, not Exceptions, so they bypassed the
            // two arms above and became a 500 instead of a loud degrade. The rows still serve in distance
            // order, and nothing is sent to another provider in its place.
            log.warn("event=rerank_degraded reason=native_load_failed error=\"{}: {}\"",
                     e.getClass().getSimpleName(), e.getMessage());
            return degrade(rows, topK, "the local reranker cannot load its native runtime ("
                    + e.getClass().getSimpleName() + ": " + e.getMessage() + "); re-provision with `"
                    + dev.nexus.service.vectors.BootPlan.PROVISION_COMMAND + "` or check the engine's native library path");
        }

        boolean[] taken = new boolean[rows.size()];
        List<Map<String, Object>> ordered = new ArrayList<>(rows.size());   // rows not held back, best first
        for (Reranker.Scored s : scored) {
            if (s.index() < 0 || s.index() >= documents.size()) {
                log.warn("event=rerank_degraded reason=invalid_scorer_index index={} docs={}",
                         s.index(), documents.size());
                return degrade(rows, topK, "reranker returned invalid document index "
                        + s.index() + " for " + documents.size() + " scored documents");
            }
            int rowIndex = docIndexToRowIndex.get(s.index());
            if (taken[rowIndex]) {
                log.warn("event=rerank_degraded reason=duplicate_scorer_index index={}", s.index());
                return degrade(rows, topK, "reranker returned duplicate document index " + s.index());
            }
            taken[rowIndex] = true;
            Map<String, Object> row = new LinkedHashMap<>(rows.get(rowIndex));
            row.put("rerank_score", s.relevanceScore());
            ordered.add(row);
        }
        // Unscored rows (textless, beyond maxCandidates, or beyond the scorer's topK) rank below every
        // scored row, keeping their original relative order. Held-back sensitive rows are not in this
        // list: mergeHeld puts them back at their input slots.
        for (int i = 0; i < rows.size(); i++) {
            if (!taken[i] && !(holdSensitive && isSensitive(rows.get(i)))) ordered.add(rows.get(i));
        }
        if (capOverflow > 0) {
            log.info("event=rerank_lexical_extras_capped scored={} overflow={} cap={}",
                     documents.size(), capOverflow, scoreCap);
        }
        return envelope(truncate(mergeHeld(rows, holdSensitive, ordered), topK), false, reranker.modelToken(), null,
                        null, capOverflow);
    }

    /** {@code rows} without the ones whose id is in {@code skipIds}; every row when that is null. */
    private static List<Map<String, Object>> unskipped(List<Map<String, Object>> rows, java.util.Set<String> skipIds) {
        if (skipIds == null) return rows;
        List<Map<String, Object>> out = new ArrayList<>(rows.size());
        for (Map<String, Object> row : rows) {
            if (!(row.get("id") instanceof String id && skipIds.contains(id))) out.add(row);
        }
        return out;
    }

    /**
     * The rerank of a per-collection search with the lexical leg (nexus-xd2rc): {@code primary}, the
     * vector rows, is scored as {@link #apply(String, List, Integer, Integer)} scores it ({@code
     * maxCandidates} applies); {@code extras}, the lexical rows the vector rows do not hold, are scored in
     * their own calls of at most {@code maxDocsPerCall} rows and are NOT capped by {@code maxCandidates}:
     * a lexical-only hit can sit deep in distance order, and an unscored row lands in the tail a client
     * drops. They have their own cap (GH #1716, {@link #MAX_LEXICAL_EXTRAS_ENV}), applied on a local reranker
     * only: the first {@code maxLexicalExtras} scorable extras, which arrive nearest first by vector distance
     * among the text-gate matches (the lexical arm has no text score), are scored, and the
     * rest follow every scored row unscored in their input order, as an overflow row of
     * {@code maxCandidates} does, and are counted in the envelope's {@code rerank_lexical_extras_unscored} and in
     * one {@code event=rerank_lexical_extras_capped} log line. Both legs' scores come from one scorer for one query, so they are ordered against each other:
     * every scored row by {@code rerank_score} descending (ties keep the input order), then every unscored
     * row in its input order, then {@code topK}. A degrade in any call degrades the whole result, with the
     * first error and the largest retry-after.
     *
     * <p>When a local union has both candidate caps and a deadline, the first scoring batch estimates how
     * much of each leg will fit in the shared budget. Rows omitted by this estimate remain in the fused tail.
     * A scoring failure or actual deadline expiration returns the original fused order with no scores.
     */
    public Map<String, Object> applyUnion(String query, List<Map<String, Object>> primary,
                                   List<Map<String, Object>> extras, Integer topK, Integer maxCandidates,
                                   int maxDocsPerCall) {
        if (extras.isEmpty()) {
            return apply(query, primary, topK, maxCandidates);
        }
        List<Map<String, Object>> envelopes = new ArrayList<>();
        boolean[] deadlineHit = new boolean[1];
        // GH #1716: on a local reranker only the first maxLexicalExtras scorable extras (they arrive nearest first by
        // vector distance among the text-gate matches: the lexical arm has no text score)
        // reach the scorer. The rest are never sent: they take the place rerank_max_candidates gives an
        // overflow row, after every scored row and in their input order (see the unscored list below).
        int scoredExtras = extras.size();
        if (maxLexicalExtras > 0 && reranker != null && !reranker.sendsTextOffMachine()) {
            scoredExtras = scorableCutoff(extras, maxLexicalExtras);
        }
        // GH #1716: one time limit for the whole stage, so the vector call and the extras calls spend one budget.
        RerankDeadline deadline = reranker == null ? null : reranker.newDeadline();
        if (deadline != null && !reranker.sendsTextOffMachine() && maxCandidates != null && maxCandidates > 0
                && maxLexicalExtras > 0 && deadline.enforceCompletionIfBounded()) {
            return applyBoundedUnion(query, primary, extras, topK, maxCandidates, maxDocsPerCall, scoredExtras, deadline);
        }
        envelopes.add(apply(query, primary, null, maxCandidates, deadlineHit, deadline, null, 0));
        for (int from = 0; from < scoredExtras && !deadlineHit[0]; from += maxDocsPerCall) {
            envelopes.add(apply(query, extras.subList(from, Math.min(scoredExtras, from + maxDocsPerCall)),
                                null, null, deadlineHit, deadline, null, 0));
        }
        if (deadlineHit[0]) {
            // GH #1716: one call ran out of time, so no call's scores are used (rows scored in an earlier call
            // would otherwise rank above rows that were never scored) and no later call starts: every row
            // returns in its input order, the vector rows then the lexical extras.
            Map<String, Object> last = envelopes.getLast();
            return boundedUnionFallback(primary, extras, topK, (String) last.get("rerank_error"), null);
        }
        return mergeUnion(primary, extras, topK, scoredExtras, envelopes);
    }

    private Map<String, Object> applyBoundedUnion(String query, List<Map<String, Object>> primary,
                                                  List<Map<String, Object>> extras, Integer topK, int maxCandidates,
                                                  int maxDocsPerCall, int lexicalEnd, RerankDeadline deadline) {
        if (maxDocsPerCall < 1) {
            throw new IllegalArgumentException("maxDocsPerCall must be positive");
        }
        List<Map<String, Object>> envelopes = new ArrayList<>();
        int batchSize = Math.min(deadline.subBatchSize(), maxDocsPerCall);
        int vectorCount = Math.min(maxCandidates, scorableCount(primary));
        int lexicalCount = scorableCount(extras.subList(0, lexicalEnd));
        // When a vector call must be split, use full native batches at its boundaries.
        int vectorCallSize = (maxDocsPerCall / batchSize) * batchSize;
        int vectorStart = 0;
        int probe = 0;
        int vectorLimit = vectorCount;
        try {
            // Only a full vector batch can size both legs. Short pools use the lexical probe below. Both legs keep their input prefixes.
            if (vectorCount >= batchSize && lexicalCount > 0) {
                probe = batchSize;
                vectorStart = scorableCutoff(primary, probe);
                scoreUnionCall(query, primary.subList(0, vectorStart), deadline, envelopes);
                int vectorTail = vectorCount - probe;
                int vectorBatches = Math.ceilDiv(vectorTail, batchSize);
                int lexicalBatches = lexicalBatchCount(extras, lexicalEnd, maxDocsPerCall, batchSize);
                int affordable = deadline.affordableBatches(vectorBatches + lexicalBatches, 0L);
                if (affordable < vectorBatches + lexicalBatches) {
                    // Divide the available native batches proportionally and use capacity the other leg cannot fill.
                    int vectorShare = (int) Math.round((double) affordable * vectorBatches / (vectorBatches + lexicalBatches));
                    int retainedVectorBatches = Math.clamp(vectorShare, Math.max(0, affordable - lexicalBatches),
                            // The probe already represents the vector pool. Reserve the next batch for lexical hits.
                            Math.min(Math.max(0, affordable - 1), vectorBatches));
                    vectorLimit = probe + Math.min(vectorTail, retainedVectorBatches * batchSize);
                    int lexicalLimit = lexicalCutoff(extras, lexicalEnd, maxDocsPerCall, batchSize,
                            affordable - retainedVectorBatches);
                    log.info("event=rerank_local_union_budget_capped vector_candidates={} vector_selected={} "
                                    + "lexical_candidates={} lexical_selected={}", vectorCount, vectorLimit,
                            lexicalCount, scorableCount(extras.subList(0, lexicalLimit)));
                    lexicalEnd = lexicalLimit;
                }
            }

            // Keep the primary tail in place before processing extras, including rows without text.
            int remainingVector = vectorLimit - probe;
            int consumed = vectorStart;
            while (remainingVector > 0) {
                int limit = remainingVector <= maxDocsPerCall ? remainingVector : vectorCallSize;
                var remainingRows = primary.subList(consumed, primary.size());
                int to = consumed + scorableCutoff(remainingRows, limit);
                scoreUnionCall(query, primary.subList(consumed, to), deadline, envelopes);
                consumed = to;
                remainingVector -= limit;
            }
            if (vectorCount == 0 && !primary.isEmpty()) {
                scoreUnionCall(query, primary, deadline, envelopes);
                consumed = primary.size();
            }
            envelopes.add(envelope(primary.subList(consumed, primary.size()), false, null, null));
            // A short or absent vector pool cannot predict a full lexical batch. Measure one in place.
            int lexicalStart = 0;
            if (vectorCount < batchSize && scorableCount(extras.subList(0, lexicalEnd)) > batchSize) {
                lexicalStart = lexicalCutoff(extras, lexicalEnd, maxDocsPerCall, batchSize, 1);
                long before = deadline.scoringElapsedNanos();
                for (int from = 0; from < lexicalStart; from += maxDocsPerCall) {
                    int to = from + Math.min(lexicalStart - from, maxDocsPerCall);
                    scoreUnionCall(query, extras.subList(from, to), deadline, envelopes);
                }
                var tail = extras.subList(lexicalStart, lexicalEnd);
                int remaining = lexicalBatchCount(tail, tail.size(), maxDocsPerCall, batchSize);
                int fit = deadline.affordableBatches(remaining, before);
                if (fit < remaining) {
                    lexicalEnd = lexicalStart + lexicalCutoff(tail, tail.size(), maxDocsPerCall, batchSize, fit);
                }
            }
            for (int from = lexicalStart; from < lexicalEnd; from += maxDocsPerCall) {
                int to = from + Math.min(lexicalEnd - from, maxDocsPerCall);
                scoreUnionCall(query, extras.subList(from, to), deadline, envelopes);
            }
        } catch (CappedUnionFailure e) {
            return boundedUnionFallback(primary, extras, topK, e.getMessage(), e.retryAfter);
        }
        return mergeUnion(primary, extras, topK, lexicalEnd, envelopes);
    }

    private void scoreUnionCall(String query, List<Map<String, Object>> rows,
                                RerankDeadline deadline, List<Map<String, Object>> envelopes) {
        var result = apply(query, rows, null, null, null, deadline, null, 0);
        // A reference-only call has a warning but no failed inference. Keep the other leg eligible.
        if (Boolean.TRUE.equals(result.get("rerank_degraded")) && scorableCount(rows) > 0) {
            throw new CappedUnionFailure((String) result.get("rerank_error"),
                    (Long) result.get("rerank_retry_after_seconds"));
        }
        envelopes.add(result);
    }

    private static final class CappedUnionFailure extends RuntimeException {
        private static final long serialVersionUID = 1L;
        private final Long retryAfter;

        CappedUnionFailure(String reason, Long retryAfter) {
            super(reason, null, false, false);
            this.retryAfter = retryAfter;
        }
    }

    private static Map<String, Object> boundedUnionFallback(List<Map<String, Object>> primary,
            List<Map<String, Object>> extras, Integer topK, String reason, Long retryAfter) {
        List<Map<String, Object>> input = new ArrayList<>(primary.size() + extras.size());
        input.addAll(primary);
        input.addAll(extras);
        return envelope(truncate(input, topK), true, null, reason, retryAfter);
    }

    private static int lexicalBatchCount(List<Map<String, Object>> extras, int end, int callSize, int batchSize) {
        int batches = 0;
        for (int from = 0; from < end; from += callSize) {
            int to = from + Math.min(end - from, callSize);
            batches += Math.ceilDiv(scorableCount(extras.subList(from, to)), batchSize);
        }
        return batches;
    }

    private static int lexicalCutoff(List<Map<String, Object>> extras, int end, int callSize, int batchSize, int batches) {
        int from = 0;
        while (from < end && batches > 0) {
            int to = from + Math.min(end - from, callSize);
            var rows = extras.subList(from, to);
            int needed = Math.ceilDiv(scorableCount(rows), batchSize);
            if (needed > batches) return from + scorableCutoff(rows, batches * batchSize);
            batches -= needed;
            from = to;
        }
        return from;
    }

    private Map<String, Object> mergeUnion(List<Map<String, Object>> primary, List<Map<String, Object>> extras,
            Integer topK, int scoredExtras, List<Map<String, Object>> envelopes) {
        List<Map<String, Object>> overflow = extras.subList(scoredExtras, extras.size());
        List<Map<String, Object>> scored = new ArrayList<>();
        List<Map<String, Object>> unscored = new ArrayList<>();
        boolean degraded = false;
        String model = null;
        String error = null;
        Long retryAfter = null;
        for (Map<String, Object> env : envelopes) {
            @SuppressWarnings("unchecked")
            List<Map<String, Object>> results = (List<Map<String, Object>>) env.get("results");
            for (Map<String, Object> row : results) {
                (row.get("rerank_score") instanceof Number ? scored : unscored).add(row);
            }
            degraded |= Boolean.TRUE.equals(env.get("rerank_degraded"));
            if (model == null && env.get("rerank_model") instanceof String m) model = m;
            if (error == null && env.get("rerank_error") instanceof String e) error = e;
            if (env.get("rerank_retry_after_seconds") instanceof Long r) {
                retryAfter = retryAfter == null ? r : Math.max(retryAfter, r);
            }
        }
        unscored.addAll(overflow);
        scored.sort(java.util.Comparator.comparingDouble(
                (Map<String, Object> row) -> ((Number) row.get("rerank_score")).doubleValue()).reversed());
        boolean holdSensitive = reranker != null && reranker.sendsTextOffMachine();
        List<Map<String, Object>> ordered = new ArrayList<>(scored.size() + unscored.size());
        ordered.addAll(scored);
        for (Map<String, Object> row : unscored) {
            if (!(holdSensitive && isSensitive(row))) ordered.add(row);
        }
        // Held-back sensitive rows (never sent to Voyage, so never scored) return to their slots in the
        // input order, the vector rows then the lexical extras: the same merge as apply.
        List<Map<String, Object>> input = new ArrayList<>(primary.size() + extras.size());
        input.addAll(primary);
        input.addAll(extras);
        if (!overflow.isEmpty()) {
            log.info("event=rerank_lexical_extras_capped scored={} overflow={} cap={}",
                     scorableCount(extras.subList(0, scoredExtras)), overflow.size(), maxLexicalExtras);
        }
        return envelope(truncate(mergeHeld(input, holdSensitive, ordered), topK), degraded, model, error,
                        retryAfter, overflow.size());
    }

    /**
     * The index at which {@code rows} stop being scored when at most {@code max} scorable rows are: the same
     * rule {@code rerank_max_candidates} applies in {@link #apply(String, List, Integer, Integer)}, where a row
     * without text uses no slot and the rows from the first one past the cap on are not sent to the scorer.
     */
    private static int scorableCount(List<Map<String, Object>> rows) {
        int n = 0;
        for (Map<String, Object> row : rows) {
            if (row.get("content") instanceof String s && !s.isBlank()) n++;
        }
        return n;
    }

    private static int scorableCutoff(List<Map<String, Object>> rows, int max) {
        int scorable = 0;
        for (int i = 0; i < rows.size(); i++) {
            if (scorable >= max) return i;
            if (rows.get(i).get("content") instanceof String s && !s.isBlank()) scorable++;
        }
        return rows.size();
    }

    private static boolean isSensitive(Map<String, Object> row) {
        return Boolean.TRUE.equals(row.get("sensitive"));
    }

    /**
     * The slot-preserving merge (see the class comment): the result has {@code input.size()} rows; slot
     * {@code i} holds {@code input[i]} itself when that row is held back (sensitive, {@code hold} true),
     * otherwise the next row of {@code rest}, which is every row that was not held, best first. With
     * {@code hold} false there is nothing to place back and {@code rest} is returned as it is.
     */
    private static List<Map<String, Object>> mergeHeld(List<Map<String, Object>> input, boolean hold,
                                                       List<Map<String, Object>> rest) {
        if (!hold) return rest;
        List<Map<String, Object>> merged = new ArrayList<>(input.size());
        int next = 0;
        for (Map<String, Object> row : input) {
            merged.add(isSensitive(row) ? row : rest.get(next++));
        }
        return merged;
    }

    private Map<String, Object> degrade(List<Map<String, Object>> rows, Integer topK, String reason) {
        return degrade(rows, topK, reason, null);
    }

    /**
     * @param retryAfterSeconds structured rate-limit signal (nexus-n75jg);
     *                          {@code null} for every degrade cause OTHER
     *                          than {@link UpstreamRateLimitedException} —
     *                          the field is omitted from the wire envelope
     *                          entirely rather than emitted as a JSON null.
     */
    private Map<String, Object> degrade(List<Map<String, Object>> rows, Integer topK, String reason,
                                        Long retryAfterSeconds) {
        return envelope(truncate(rows, topK), true, null, reason, retryAfterSeconds);
    }

    private static Map<String, Object> envelope(List<Map<String, Object>> results,
                                                boolean degraded, String model, String error) {
        return envelope(results, degraded, model, error, null);
    }

    private static Map<String, Object> envelope(List<Map<String, Object>> results,
                                                boolean degraded, String model, String error,
                                                Long retryAfterSeconds) {
        return envelope(results, degraded, model, error, retryAfterSeconds, 0);
    }

    /**
     * @param lexicalExtrasUnscored lexical extras the local-rerank cap left out of scoring (GH #1716); the key
     *                              {@code rerank_lexical_extras_unscored} is omitted when zero, as
     *                              {@code rerank_error} is omitted when there is none, so a client that does not
     *                              read it sees the envelope it always did
     */
    private static Map<String, Object> envelope(List<Map<String, Object>> results,
                                                boolean degraded, String model, String error,
                                                Long retryAfterSeconds, int lexicalExtrasUnscored) {
        Map<String, Object> env = new LinkedHashMap<>();
        env.put("results", results);
        env.put("rerank_degraded", degraded);
        if (lexicalExtrasUnscored > 0) env.put("rerank_lexical_extras_unscored", lexicalExtrasUnscored);
        if (model != null) env.put("rerank_model", model);
        if (error != null) env.put("rerank_error", error);
        if (retryAfterSeconds != null) env.put("rerank_retry_after_seconds", retryAfterSeconds);
        return env;
    }

    private static List<Map<String, Object>> truncate(List<Map<String, Object>> rows, Integer topK) {
        return (topK != null && rows.size() > topK) ? rows.subList(0, topK) : rows;
    }
}
