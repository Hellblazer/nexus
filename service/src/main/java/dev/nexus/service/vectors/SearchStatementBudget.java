// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.function.IntSupplier;
import java.util.function.LongSupplier;

/**
 * The statement bound of one {@code /v1/vectors/search} request, shared by the HNSW walk and its exact re-run (search-503).
 *
 * <p>A search whose HNSW page comes back empty is run again exact (nexus-bq06h). Each statement got the whole
 * {@code statement_timeout}, so the call could take two bounds. This supplier is given to the statement runner as its
 * bound: the first call (when the transaction sets {@code statement_timeout}, after admission and the connection wait)
 * returns the whole bound and starts the clock; a later call returns what is left. A call with less than
 * {@link #FLOOR_MS} left throws {@link SpentException}, which refuses the re-run and is answered as the typed timeout.
 *
 * <p>Both repairs draw on it: the empty-page re-run, whose timeout or refusal answers the typed timeout, and the
 * short-page re-run (a page with rows, repaired best-effort under a savepoint), which a spent or cancelled budget leaves
 * as the first page, as any other failure of that repair does. One instance serves one request on one thread.
 */
final class SearchStatementBudget implements IntSupplier {

    /** Under this much left a re-run is not started: it could not finish a scan worth the answer. */
    static final int FLOOR_MS = 100;

    /** The budget is spent: not enough time is left to start the exact re-run. */
    static final class SpentException extends RuntimeException {
        SpentException(String message) {
            super(message);
        }
    }

    private final int boundMs;
    private final LongSupplier nanoClock;
    private boolean started;
    private boolean repairStarted;
    private long startNanos;

    SearchStatementBudget(int boundMs) {
        this(boundMs, System::nanoTime);
    }

    SearchStatementBudget(int boundMs, LongSupplier nanoClock) {
        this.boundMs = boundMs;
        this.nanoClock = nanoClock;
    }

    @Override
    public int getAsInt() {
        long now = nanoClock.getAsLong();
        if (!started) {
            started = true;
            startNanos = now;
            return boundMs;
        }
        long left = boundMs - (now - startNanos) / 1_000_000L;
        if (left < FLOOR_MS) {
            throw new SpentException("search statement bound of " + boundMs + " ms has " + Math.max(left, 0)
                                     + " ms left, under the " + FLOOR_MS + " ms floor for the exact re-run");
        }
        repairStarted = true;
        return (int) left;
    }

    /** True once a call after the first returned a bound: the exact repair (the re-run or its count) was started. */
    boolean repairStarted() {
        return repairStarted;
    }
}
