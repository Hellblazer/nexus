// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;

/**
 * A {@link Reranker} that scores in steps and can hold an ONNX admission permit one step at a time
 * (GH #1716).
 *
 * <p>{@link AdmissionControlledReranker} takes one {@link LocalOnnxAdmission} permit around a whole
 * {@link Reranker#rerank} call. For the local cross-encoder that call is every sub-batch of a wide rerank, so
 * a 296-candidate rerank held a permit for 7 s (12 to 17 s on a Linux lab host) while an interactive embed
 * waits at most {@code queryTimeoutMs} (10 s) for one: a 503 storm. A reranker that implements this interface
 * takes the permit from the {@link Gate} for each sub-batch only and gives it back before the next, so a waiter
 * queued behind it gets a permit within about one sub-batch. A reranker that does not implement it
 * ({@link VoyageReranker}) keeps one permit for the whole call.
 */
interface PermitScopedReranker extends Reranker {

    /** What the permit costs the caller: acquire it, and close the returned {@link Held} to give it back. */
    @FunctionalInterface
    interface Gate {

        /** Takes no permit and holds nothing: for a reranker used without admission control. */
        Gate UNGATED = () -> () -> { };

        /**
         * Waits for a permit and returns the hold on it.
         *
         * @throws OnnxAdmissionTimeoutException an interactive caller waited its whole timeout
         * @throws AdmissionInterruptedException the waiting thread was interrupted (its interrupt flag is set)
         */
        Held acquire();
    }

    /** A permit held for one step. Closing gives the permit back once; closing again does nothing. */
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
     * {@link Reranker#rerank} with the permit taken from {@code gate} for each step and given back after it.
     * A refused or interrupted {@link Gate#acquire} ends the whole rerank with that exception, as it came from
     * the gate: no partial scores return.
     */
    List<Scored> rerank(String query, List<String> documents, Integer topK, Gate gate);
}
