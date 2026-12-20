// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;

/**
 * RDR-188: scores {@code (query, document)} pairs for the fused rerank stage on
 * the {@code /v1/vectors/*} search handlers.
 *
 * <p>Implementations: {@link VoyageReranker} (cloud, rerank-2.5); the P1.3
 * server-side DJL/ONNX cross-encoder covers the no-Voyage local posture
 * (RDR-109/160 lineage — server-side rerank must never resurrect a client key
 * requirement).
 *
 * <p>Failure contract: upstream/scoring failure raises a typed exception
 * ({@link RerankUpstreamException}, or {@link UpstreamAuthException} for
 * credential rejection) — the handler converts it into a LOUD structured
 * degraded-rerank field on the response. Implementations never fall back to
 * input order silently.
 */
public interface Reranker {

    /** One reranked document: {@code index} into the input list, higher score = more relevant. */
    record Scored(int index, double relevanceScore) {
    }

    /** The model identifier reported in the response envelope (e.g. {@code "rerank-2.5"}). */
    String modelToken();

    /**
     * Whether this reranker has the files it needs on disk (nexus-yuh4a). NOT a promise that a rerank
     * would succeed: for {@link CrossEncoderReranker} it is true when its model and tokenizer files are
     * present, except files a load already failed on, which read false until either is replaced
     * (nexus-vk1l1). Read live on every call from those files, never a boot snapshot. A reranker that has no
     * file to lose (the Voyage client) is always true; whether its key is accepted only shows on a
     * request. Must be cheap and must not throw: {@code /v1/status} calls it.
     */
    default boolean available() {
        return true;
    }

    /**
     * Whether {@link #rerank} sends the documents' text to another machine (nexus-rfvyy.8.4, RDR-243 Q4). The
     * default is TRUE, so a reranker that does not say otherwise (a future remote one) is kept away from sensitive
     * rows; fail-open would send them. {@link VoyageReranker} is true; the local cross-encoder runs in this process
     * and overrides this to false. The fused rerank stage keeps sensitive rows out of a reranker for which this
     * is true.
     */
    default boolean sendsTextOffMachine() {
        return true;
    }

    /**
     * Rerank {@code documents} against {@code query}, returning
     * {@code (input index, relevance score)} pairs ordered by relevance
     * descending. With {@code topK} set, at most {@code topK} entries return.
     *
     * @throws IllegalArgumentException blank query, non-positive topK, or an
     *         implementation-specific document cap exceeded (never truncated)
     * @throws UpstreamAuthException    the scoring provider rejected the service's key
     * @throws RerankUpstreamException  any other scoring failure
     */
    List<Scored> rerank(String query, List<String> documents, Integer topK);

    /**
     * A time limit for one search's rerank, shared by every call that search makes (GH #1716), or null when
     * this reranker has no deadline. The stage makes one before its first call and passes it to each
     * {@link #rerank(String, List, Integer, RerankDeadline)}, so the budget is spent once per search.
     */
    default RerankDeadline newDeadline() {
        return null;
    }

    /**
     * {@link #rerank(String, List, Integer)} within a deadline the caller shares across calls. A reranker with
     * no deadline of its own ignores it.
     *
     * @param deadline from {@link #newDeadline()}, or null for a limit of this call alone
     */
    default List<Scored> rerank(String query, List<String> documents, Integer topK, RerankDeadline deadline) {
        return rerank(query, documents, topK);
    }
}
