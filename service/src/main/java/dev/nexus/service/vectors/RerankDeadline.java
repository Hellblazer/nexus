// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;

/**
 * The time limit of one search's rerank (GH #1716): the earlier of the request's deadline (when the client sent
 * one) and the start of scoring plus a configured budget. Either part may be absent; with neither, the rerank
 * has no limit and {@link #bounded()} is false.
 *
 * <p>One instance is shared by every reranker call of a search ({@code RerankStage.applyUnion} makes one for the
 * vector rows and one or more for the lexical extras), so the budget is spent once, not once per call. It starts
 * on the first {@link #begin()}, which a reranker makes after its one-time model load, so the load is not
 * charged to the budget. {@link Reranker#newDeadline()} makes one; a direct caller that passes none gets a
 * fresh one per call.
 *
 * <p>All times are {@link System#nanoTime()}-style readings from the injected clock and are compared by
 * difference, so they may wrap. The request deadline is read once, normally at {@link #begin()}. A capped union with the scoring budget
 * disabled can read it earlier to determine whether a limit applies. {@link RequestDeadlineProbe#NONE} means the
 * request carries none.
 * The caller configures any completion check before scoring. The start and limit are set once under the lock by
 * the first {@link #begin()}.
 */
public final class RerankDeadline {

    /** {@link #limit()} when the configured budget is the earlier limit. */
    static final String LIMIT_BUDGET = "budget";
    /** {@link #limit()} when the request's deadline is the earlier limit. */
    static final String LIMIT_REQUEST_DEADLINE = "request_deadline";

    private final LongSupplier clock;
    private final long budgetMs;
    private final LongSupplier requestDeadline;
    private final int subBatchSize;

    private final Object lock = new Object();
    private volatile boolean begun;
    private boolean checkAfterScoring;
    private Long requestDeadlineAtUnion;
    private long startNanos;
    private boolean bounded;
    private long deadlineNanos;
    private String limit = LIMIT_BUDGET;

    /**
     * @param budgetMs        milliseconds from {@link #begin()}; zero or negative means no budget
     * @param requestDeadline the request's deadline in {@code clock} units, or {@link RequestDeadlineProbe#NONE}
     */
    RerankDeadline(LongSupplier clock, long budgetMs, LongSupplier requestDeadline, int subBatchSize) {
        this.clock = clock;
        this.budgetMs = budgetMs;
        this.requestDeadline = requestDeadline;
        this.subBatchSize = subBatchSize;
    }

    /**
     * Called before scoring an explicitly capped local union. Its scores must be ready before the limit,
     * including the last native run, which is allowed to finish and release its permit.
     */
    public boolean enforceCompletionIfBounded() {
        if (budgetMs <= 0) requestDeadlineAtUnion = requestDeadline.getAsLong();
        checkAfterScoring = budgetMs > 0 || requestDeadlineAtUnion != RequestDeadlineProbe.NONE;
        return checkAfterScoring;
    }

    /** Number of document pairs in a full native batch. */
    public int subBatchSize() {
        return subBatchSize;
    }

    /** Elapsed scoring time on the shared clock, including any admission wait. */
    public long scoringElapsedNanos() {
        return begun ? clock.getAsLong() - startNanos : 0L;
    }

    /**
     * Estimate how many batches remain affordable using the batch begun at the supplied elapsed time.
     * Leave 10% of the remaining time for variation when the full workload is projected to miss.
     */
    public int affordableBatches(int requested, long before) {
        if (!bounded) return requested;
        long now = clock.getAsLong();
        long elapsed = now - startNanos - before;
        if (elapsed <= 0L) return requested;
        long remaining = Math.max(0L, deadlineNanos - now);
        double affordable = (double) remaining / elapsed;
        return requested < affordable ? requested : (int) (affordable * 0.9);
    }

    /** The opt-in completion check, after scoring has returned its permit. */
    public void checkCompletedCall(int documents) {
        if (checkAfterScoring && expired()) {
            int batches = Math.ceilDiv(documents, subBatchSize);
            throw new RerankDeadlineExceededException(limit(), batches, batches, elapsedMs());
        }
    }

    /** Starts the clock on the first call; later calls change nothing. */
    void begin() {
        if (begun) return;
        synchronized (lock) {
            if (begun) return;
            long now = clock.getAsLong();
            long request = requestDeadlineAtUnion == null ? requestDeadline.getAsLong() : requestDeadlineAtUnion;
            boolean hasBudget = budgetMs > 0;
            boolean hasRequest = request != RequestDeadlineProbe.NONE;
            long budgetDeadline = hasBudget ? now + TimeUnit.MILLISECONDS.toNanos(budgetMs) : 0L;
            startNanos = now;
            bounded = hasBudget || hasRequest;
            boolean requestFirst = hasRequest && (!hasBudget || request - budgetDeadline < 0L);
            deadlineNanos = requestFirst ? request : budgetDeadline;
            limit = requestFirst ? LIMIT_REQUEST_DEADLINE : LIMIT_BUDGET;
            begun = true;
        }
    }

    /** True when a limit applies; false means the rerank may take as long as it takes. Call after {@link #begin()}. */
    boolean bounded() {
        return bounded;
    }

    /** True once the clock is at or past the limit. Never true when not {@link #bounded()}. */
    boolean expired() {
        return bounded && clock.getAsLong() - deadlineNanos >= 0L;
    }

    /** Nanoseconds left, never negative; meaningful only when {@link #bounded()}. */
    long remainingNanos() {
        return Math.max(0L, deadlineNanos - clock.getAsLong());
    }

    /** Which limit applies, {@code budget} or {@code request_deadline}: the earlier of the two. Call after {@link #begin()}. */
    String limit() {
        return limit;
    }

    /** Milliseconds since {@link #begin()}. */
    long elapsedMs() {
        return TimeUnit.NANOSECONDS.toMillis(clock.getAsLong() - startNanos);
    }
}
