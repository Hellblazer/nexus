// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;

/**
 * A {@link Reranker} that scores in steps and can hold an ONNX admission permit one step at a time
 * (GH #1716).
 *
 * <p>{@link AdmissionControlledReranker} used to take one {@link LocalOnnxAdmission} permit around a whole
 * {@link Reranker#rerank} call. For the local cross-encoder that call is every sub-batch of a wide rerank, so
 * a 296-candidate rerank held a permit for about 7 s (12 to 17 s on a Linux lab host) while an interactive
 * embed waits at most {@code queryTimeoutMs} (10 s) for one: a 503 storm. Permits are cores/2, so a few wide
 * reranks held them all. A reranker that implements this interface takes the permit from the {@link Gate} for
 * each sub-batch only and gives it back before the next. A queued embed then waits for the queue ahead of it,
 * counted in sub-batches (each slower than a lone one when runs share the CPU), not for whole reranks.
 *
 * <p>The trade: concurrent reranks now share the permits sub-batch by sub-batch, in arrival order, and past
 * the point where the queue outlasts the interactive timeout a rerank can fail late, after some of its
 * sub-batches ran, where before it failed at the start. {@code BootPlan.buildReranker} wraps only the local
 * cross-encoder in {@link AdmissionControlledReranker} (the Voyage reranker is not admission-gated at all), and
 * the cross-encoder implements this interface. The wrapper's one-permit branch is for a future local reranker
 * that does not.
 */
interface PermitScopedReranker extends Reranker {

    /** What the permit costs the caller: acquire it, and close the returned {@link Held} to give it back. */
    @FunctionalInterface
    interface Gate {

        /** Takes no permit and holds nothing: for a reranker used without admission control. */
        Gate UNGATED = (subBatch, subBatches) -> () -> { };

        /**
         * Waits for a permit and returns the hold on it.
         *
         * @param subBatch   which sub-batch the permit is for, counting from 1
         * @param subBatches how many sub-batches the rerank has; both go into the refusal message, so a
         *                   refusal at the start and one after some sub-batches read differently in the log

         * @throws OnnxAdmissionTimeoutException an interactive caller waited its whole timeout
         * @throws AdmissionInterruptedException the waiting thread was interrupted (its interrupt flag is set)
         */
        Held acquire(int subBatch, int subBatches);

        /**
         * {@link #acquire(int, int)} that gives up once {@code maxWaitNanos} have passed, so a rerank with a
         * deadline does not wait for a permit past it. A gate that cannot bound its wait ignores the limit.
         *
         * @throws WaitBudgetExpiredException the limit passed before a permit was free; no permit is held
         */
        default Held acquire(int subBatch, int subBatches, long maxWaitNanos) {
            return acquire(subBatch, subBatches);
        }
    }

    /**
     * The wait for a permit ended because the caller's own time limit passed, not because the admission queue
     * outlasted its interactive timeout (that is an {@link OnnxAdmissionTimeoutException}, a 503).
     */
    final class WaitBudgetExpiredException extends RuntimeException {

        private static final long serialVersionUID = 1L;

        WaitBudgetExpiredException() {
            super("the rerank's time limit passed while it waited for a local ONNX admission permit", null, false, false);
        }
    }

    /** A permit held for one step. Close it once, in a try-with-resources: that gives the permit back. */
    @FunctionalInterface
    interface Held extends AutoCloseable {
        @Override
        void close();
    }

    /** The thread was interrupted while it waited for a permit. */
    final class AdmissionInterruptedException extends RuntimeException {

        private static final long serialVersionUID = 1L;

        AdmissionInterruptedException(String message, InterruptedException cause) {
            super(message, cause);
        }
    }

    /**
     * {@link Reranker#rerank} with the permit taken from {@code gate} for each step and given back after it,
     * within {@code deadline}, which the caller shares across the calls of one search (GH #1716). A refused or
     * interrupted {@link Gate#acquire} ends the whole rerank with that exception, as it came from the gate: no
     * partial scores return. Abstract, so an implementor cannot drop the deadline by not overriding it.
     *
     * @param deadline from {@link Reranker#newDeadline()}, or null for a limit of this call alone
     */
    List<Scored> rerank(String query, List<String> documents, Integer topK, Gate gate, RerankDeadline deadline);

    /** {@link #rerank(String, List, Integer, Gate, RerankDeadline)} with a limit of this call alone. */
    default List<Scored> rerank(String query, List<String> documents, Integer topK, Gate gate) {
        return rerank(query, documents, topK, gate, newDeadline());
    }
}
