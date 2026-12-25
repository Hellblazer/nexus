// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.function.Function;

/**
 * RDR-270 (nexus-w47y6.7): the one {@code event=search_partition_decision} line of a trigger search, written in a {@code finally}.
 *
 * <p>A trigger search is a multi-collection {@code /v1/vectors/search} that the router's whole-selection probe sent to the walk (router on,
 * not a {@code chash_allow} search). It is decided once, by {@link SearchPartitionPlanner}; a search below the threshold, with the router off,
 * or of one collection is not decided and logs nothing. The line carries the outcome, the wall-clock start of the search, its elapsed time,
 * the number of collections, and {@code build_gated}: how many valid per-collection indexes the build gate ({@link PciBuildGate}) left out,
 * with {@code gated_builds=<m>/<ef_construction>x<count>,...} when any. A failure after the decision, in the partition or in the single
 * statement it fell back to, makes the outcome {@code error}: the planner's word describes what the search chose, the line what became of it.
 */
final class SearchPartitionDecision {

    private static final Logger log = LoggerFactory.getLogger(SearchPartitionDecision.class);

    private final long startMs = System.currentTimeMillis();
    private final long startNanos = System.nanoTime();
    private volatile SearchPartitionPlanner.Outcome outcome;
    private volatile int collections;
    private volatile java.util.SortedMap<String, Integer> gated = java.util.Collections.emptySortedMap();

    /** Run {@code search} with a decision that is logged however it ends. */
    static <T> T around(Function<SearchPartitionDecision, T> search) {
        SearchPartitionDecision decision = new SearchPartitionDecision();
        try {
            return search.apply(decision);
        } catch (Throwable t) {
            decision.failed();
            throw t;
        } finally {
            decision.log();
        }
    }

    /** The planner has decided; from here the search is a trigger search and logs its line. */
    void decided(SearchPartitionPlanner.Outcome outcome, int collections) {
        decided(outcome, collections, java.util.Collections.emptySortedMap());
    }

    /**
     * As above; {@code gated} says how many valid per-collection indexes the build gate left out of this search ({@link PciBuildGate}), by the
     * build each was read at, so the arm counts of the line (and of {@code search_partitioned}) are explained (nexus-w47y6.19).
     */
    void decided(SearchPartitionPlanner.Outcome outcome, int collections, java.util.SortedMap<String, Integer> gated) {
        this.collections = collections;
        this.gated = gated;
        this.outcome = outcome;
    }

    /** The search threw after the decision (if it threw before one, there is no line). */
    void failed() {
        if (outcome != null) {
            outcome = SearchPartitionPlanner.Outcome.ERROR;
        }
    }

    private void log() {
        SearchPartitionPlanner.Outcome o = outcome;
        if (o != null) {
            java.util.SortedMap<String, Integer> g = gated;
            log.info("event=search_partition_decision outcome={} start_ms={} elapsed_ms={} collections={} build_gated={}{}", o.wire(),
                startMs, (System.nanoTime() - startNanos) / 1_000_000L, collections, g.values().stream().mapToInt(Integer::intValue).sum(),
                g.isEmpty() ? "" : " gated_builds=" + g.entrySet().stream().map(e -> e.getKey() + "x" + e.getValue())
                    .collect(java.util.stream.Collectors.joining(",")));
        }
    }
}
