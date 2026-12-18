// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;

/**
 * The time limit of one rerank (GH #1716): the earlier of the request's deadline (when the client sent one)
 * and the start of scoring plus a configured budget. Either part may be absent; with neither, the rerank has
 * no limit and {@link #bounded()} is false.
 *
 * <p>All times are {@link System#nanoTime()}-style readings from the injected clock and are compared by
 * difference, so they may wrap. The request deadline is read once, as {@link RequestDeadlineProbe} does, and
 * {@link RequestDeadlineProbe#NONE} means the request carries none.
 */
final class RerankDeadline {

    private final LongSupplier clock;
    private final long startNanos;
    private final boolean bounded;
    private final long deadlineNanos;

    private RerankDeadline(LongSupplier clock, long startNanos, boolean bounded, long deadlineNanos) {
        this.clock = clock;
        this.startNanos = startNanos;
        this.bounded = bounded;
        this.deadlineNanos = deadlineNanos;
    }

    /**
     * @param budgetMs             milliseconds from now; zero or negative means no budget
     * @param requestDeadlineNanos the request's deadline, or {@link RequestDeadlineProbe#NONE}
     */
    static RerankDeadline start(LongSupplier clock, long budgetMs, long requestDeadlineNanos) {
        long now = clock.getAsLong();
        boolean hasBudget = budgetMs > 0;
        boolean hasRequest = requestDeadlineNanos != RequestDeadlineProbe.NONE;
        long budgetDeadline = hasBudget ? now + TimeUnit.MILLISECONDS.toNanos(budgetMs) : 0L;
        if (hasBudget && hasRequest) {
            return new RerankDeadline(clock, now, true,
                    requestDeadlineNanos - budgetDeadline < 0L ? requestDeadlineNanos : budgetDeadline);
        }
        if (hasBudget) return new RerankDeadline(clock, now, true, budgetDeadline);
        if (hasRequest) return new RerankDeadline(clock, now, true, requestDeadlineNanos);
        return new RerankDeadline(clock, now, false, 0L);
    }

    /** True when a limit applies; false means the rerank may take as long as it takes. */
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

    /** Milliseconds since the start of scoring. */
    long elapsedMs() {
        return TimeUnit.NANOSECONDS.toMillis(clock.getAsLong() - startNanos);
    }
}
