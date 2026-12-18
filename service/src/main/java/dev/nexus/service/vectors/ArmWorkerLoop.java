// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.IntConsumer;

/**
 * The worker loop of a search fan-out, shared by {@code /search-per-collection} ({@link PgVectorRepository#searchPerCollection}) and the
 * partitioned {@code /search} ({@link PartitionedSearch}); moved out of {@link PgVectorRepository} unchanged in behaviour (RDR-270, nexus-w47y6.14).
 *
 * <p>{@code workers} virtual threads draw task slots {@code 0..tasks-1} from one cursor, in order, and run {@code body} on each. A worker stops
 * drawing when {@code failure} is set (a whole-request failure, or, for the partitioned search, the first arm failure) and once the fan-out's
 * wall budget is spent. A task already drawn runs to its end. The call returns only when every worker has: no arm outlives the request.
 */
final class ArmWorkerLoop {

    private ArmWorkerLoop() { }

    static void run(int workers, int tasks, long fanoutDeadlineNanos, AtomicReference<Throwable> failure, IntConsumer body) {
        AtomicInteger cursor = new AtomicInteger();
        try (var pool = Executors.newVirtualThreadPerTaskExecutor()) {
            for (int w = 0; w < workers; w++) {
                pool.submit(() -> {
                    // Stop launching new arms after a whole-request failure AND once the fan-out budget is spent.
                    while (failure.get() == null && fanoutDeadlineNanos - System.nanoTime() > 0L) {
                        int slot = cursor.getAndIncrement();
                        if (slot >= tasks) {
                            return;
                        }
                        body.accept(slot);
                    }
                });
            }
        }  // close() joins every worker: no arm outlives the request
    }
}
