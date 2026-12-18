// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * nexus-00wsf residual, review round 2 (finding 4: {@code CrossEncoderReranker}
 * was outside admission control entirely — thread-capped via {@link
 * OnnxThreadPolicy} but free to stack an uncapped extra local-ONNX workload
 * on top of the embed admission budget).
 *
 * <p>Gates a local {@link Reranker} through the SAME shared {@link
 * LocalOnnxAdmission} instance the embed-path wrappers use — reranks and
 * embeds compete for one process-wide budget, not two independent ones, since
 * both are local-ONNX CPU-bound work on the same box. Always constructed
 * {@code interactive=true} in production: the local cross-encoder reranker is
 * only ever invoked from the search/query response path (never bulk
 * indexing), so it uses the bounded-timeout acquire, same rationale as query
 * embeds — see {@link AdmissionControlledEmbedder}'s javadoc for the
 * acquisition-policy split and the unmeasured-latency caveat, which applies
 * here identically.
 */
public final class AdmissionControlledReranker implements Reranker {

    private final Reranker          delegate;
    private final LocalOnnxAdmission admission;
    private final boolean           interactive;

    public AdmissionControlledReranker(Reranker delegate, LocalOnnxAdmission admission, boolean interactive) {
        this.delegate    = delegate;
        this.admission   = admission;
        this.interactive = interactive;
    }

    @Override
    public String modelToken() {
        return delegate.modelToken();
    }

    @Override
    public boolean available() {
        return delegate.available();
    }

    @Override
    public boolean sendsTextOffMachine() {
        return delegate.sendsTextOffMachine();
    }

    /** The wrapped reranker (test seam: the boot wiring test checks it can still sub-batch). */
    Reranker delegate() {
        return delegate;
    }

    /**
     * A {@link PermitScopedReranker} (the local cross-encoder, the only reranker wrapped in production) takes
     * a permit for each sub-batch, so a wide rerank never holds one across the whole call (GH #1716). Any
     * other delegate keeps one permit for the whole call. The semaphore is fair, so a waiter queued while a
     * sub-batch runs is served before the rerank's next acquire.
     */
    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK) {
        if (delegate instanceof PermitScopedReranker scoped) {
            return scoped.rerank(query, documents, topK, (subBatch, subBatches) ->
                    acquire("interactive rerank sub-batch " + subBatch + " of " + subBatches));
        }
        try (PermitScopedReranker.Held held = acquire("interactive rerank")) {
            return delegate.rerank(query, documents, topK);
        }
    }

    /**
     * One permit, by the interactive (bounded wait) or the blocking policy; close the result to release it.
     * The close gives the permit back once: a second close is a no-op, because the semaphore counts every
     * release and one extra would raise the cap on concurrent ONNX work for good (GH #1716).
     */
    private PermitScopedReranker.Held acquire(String what) {
        try {
            if (interactive) {
                if (!admission.tryAcquire(admission.queryTimeoutMs())) {
                    throw LocalOnnxAdmission.admissionTimeoutException(what, admission.queryTimeoutMs());
                }
            } else {
                admission.acquireInterruptible();
            }
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
            throw new PermitScopedReranker.AdmissionInterruptedException(
                    "interrupted awaiting local ONNX admission for " + what, ie);
        }
        AtomicBoolean released = new AtomicBoolean();
        return () -> {
            if (released.compareAndSet(false, true)) {
                admission.release();
            }
        };
    }
}
