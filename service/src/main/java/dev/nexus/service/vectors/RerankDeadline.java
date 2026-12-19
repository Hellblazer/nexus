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
 * difference, so they may wrap. The request deadline is read once, at {@link #begin()}, as
 * {@link RequestDeadlineProbe} does, and {@link RequestDeadlineProbe#NONE} means the request carries none.
 * Thread-safe: the fields are written once, under the lock, by the first {@link #begin()}.
 */
public final class RerankDeadline {

    /** {@link #limit()} when the configured budget is the earlier limit. */
    static final String LIMIT_BUDGET = "budget";
    /** {@link #limit()} when the request's deadline is the earlier limit. */
    static final String LIMIT_REQUEST_DEADLINE = "request_deadline";

    private final LongSupplier clock;
    private final long budgetMs;
    private final LongSupplier requestDeadline;

    private final Object lock = new Object();
    private volatile boolean begun;
    private long startNanos;
    private boolean bounded;
    private long deadlineNanos;
    private String limit = LIMIT_BUDGET;

    /**
     * @param budgetMs        milliseconds from {@link #begin()}; zero or negative means no budget
     * @param requestDeadline the request's deadline in {@code clock} units, or {@link RequestDeadlineProbe#NONE}
     */
    RerankDeadline(LongSupplier clock, long budgetMs, LongSupplier requestDeadline) {
        this.clock = clock;
        this.budgetMs = budgetMs;
        this.requestDeadline = requestDeadline;
    }

    /** Starts the clock on the first call; later calls change nothing. */
    void begin() {
        if (begun) return;
        synchronized (lock) {
            if (begun) return;
            long now = clock.getAsLong();
            long request = requestDeadline.getAsLong();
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
