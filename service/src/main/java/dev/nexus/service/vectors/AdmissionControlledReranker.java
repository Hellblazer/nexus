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
     * sub-batch runs is served before the rerank's next acquire. The gate also takes the rerank's remaining
     * time as a bound on the wait, so a rerank with a deadline does not queue past it.
     */
    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK) {
        return rerank(query, documents, topK, delegate.newDeadline());
    }

    @Override
    public RerankDeadline newDeadline() {
        return delegate.newDeadline();
    }

    @Override
    public List<Scored> rerank(String query, List<String> documents, Integer topK, RerankDeadline deadline) {
        if (delegate instanceof PermitScopedReranker scoped) {
            return scoped.rerank(query, documents, topK, new PermitScopedReranker.Gate() {
                @Override
                public PermitScopedReranker.Held acquire(int subBatch, int subBatches) {
                    return AdmissionControlledReranker.this.acquire(what(subBatch, subBatches), UNBOUNDED);
                }

                @Override
                public PermitScopedReranker.Held acquire(int subBatch, int subBatches, long maxWaitNanos) {
                    return AdmissionControlledReranker.this.acquire(what(subBatch, subBatches), maxWaitNanos);
                }

                private String what(int subBatch, int subBatches) {
                    return "interactive rerank sub-batch " + subBatch + " of " + subBatches;
                }
            }, deadline);
        }
        try (PermitScopedReranker.Held held = acquire("interactive rerank", UNBOUNDED)) {
            return delegate.rerank(query, documents, topK, deadline);
        }
    }

    /** The {@code maxWaitNanos} of an acquire with no limit of its own. */
    private static final long UNBOUNDED = Long.MAX_VALUE;

    /**
     * One permit, by the interactive (bounded wait) or the blocking policy; close the result to release it.
     * The close gives the permit back once: a second close is a no-op, because the semaphore counts every
     * release and one extra would raise the cap on concurrent ONNX work for good (GH #1716).
     *
     * @param maxWaitNanos the caller's own time limit on the wait, or {@link #UNBOUNDED}. When it is no longer
     *                     than the interactive timeout it ends the wait (a tie goes to the deadline), and the refusal is a
     *                     {@link PermitScopedReranker.WaitBudgetExpiredException}, not an admission timeout.
     */
    private PermitScopedReranker.Held acquire(String what, long maxWaitNanos) {
        try {
            if (interactive) {
                long waitMs = admission.queryTimeoutMs();
                boolean limitedByCaller = false;
                if (maxWaitNanos != UNBOUNDED) {
                    long limitMs = ceilMillis(maxWaitNanos);
                    if (limitMs <= waitMs) {
                        waitMs = limitMs;
                        limitedByCaller = true;
                    }
                }
                if (!admission.tryAcquire(waitMs)) {
                    if (limitedByCaller) {
                        throw new PermitScopedReranker.WaitBudgetExpiredException();
                    }
                    throw LocalOnnxAdmission.admissionTimeoutException(what, admission.queryTimeoutMs());
                }
            } else if (maxWaitNanos == UNBOUNDED) {
                admission.acquireInterruptible();
            } else if (!admission.tryAcquire(ceilMillis(maxWaitNanos))) {
                throw new PermitScopedReranker.WaitBudgetExpiredException();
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

    private static long ceilMillis(long nanos) {
        return nanos <= 0L ? 0L : (nanos + 999_999L) / 1_000_000L;
    }
}
