// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;

/**
 * RDR-270 (nexus-w47y6.14), D1: the partitioned {@code /v1/vectors/search} ran out of fan-out before its arms finished. The arm-permit wait or
 * the fan-out wall budget ran out before an arm started, or cut an arm while it ran (and so did the request's own budget, which today's
 * per-collection route raises as {@link RequestDeadlineExceededException} instead). No partial page is served.
 *
 * <p>{@code VectorHandler} answers it with 503, the stable reason {@link #SEARCH_FANOUT_EXHAUSTED_REASON}, the collections not yet finished
 * (the running one included), the route {@code partitioned:<arms>} and a {@code Retry-After}. It is retryable, unlike
 * {@link SearchStatementTimeoutException}: permits free up as other requests finish. The reason is not additive on the wire (an old client
 * cannot take it unchanged), so it has its own entry in {@code docs/wire-contract-pending.md}, and the engine tag waits on the client release
 * that lists it (RDR-270 Step 5).
 */
public final class SearchFanoutExhaustedException extends RuntimeException {

    /** Names listed on the log line before it falls back to a count. */
    private static final int LOG_MAX_NAMES = 25;

    /** The {@code reason} on the 503 body. Part of the wire contract. */
    public static final String SEARCH_FANOUT_EXHAUSTED_REASON = "search_fanout_exhausted";

    private final String tenant;
    private final int nResults;
    private final int collectionCount;
    private final List<String> unfinished;
    private final String route;
    private final long budgetMs;
    private final Cut cut;

    /** Which budget cut the search: the fan-out's own wall budget (and the arm permits, whose wait it bounds), or the request's. */
    public enum Cut {
        FANOUT_BUDGET("fanout_budget"), REQUEST_BUDGET("request_budget");

        private final String wire;

        Cut(String wire) {
            this.wire = wire;
        }

        /** The {@code cut} value on the 503 body and the log line. */
        public String wire() {
            return wire;
        }
    }

    SearchFanoutExhaustedException(String tenant, int nResults, int collectionCount, List<String> unfinished, String route, long budgetMs,
                                   Cut cut, Throwable cause) {
        super(cut == Cut.REQUEST_BUDGET
              ? "the search ran out of its request budget before every collection finished; no partial page is served, retry"
              : "the search ran out of fan-out (arm permits or the " + budgetMs + " ms fan-out budget) before every collection finished; "
                + "no partial page is served, retry", cause);
        this.cut = cut;
        this.tenant = tenant;
        this.nResults = nResults;
        this.collectionCount = collectionCount;
        this.unfinished = List.copyOf(unfinished);
        this.route = route;
        this.budgetMs = budgetMs;
    }

    public String tenant() {
        return tenant;
    }

    public int nResults() {
        return nResults;
    }

    /** How many collections the search selected. */
    public int collectionCount() {
        return collectionCount;
    }

    /** The collections not yet finished when the search gave up, the running one included. */
    public List<String> unfinishedCollections() {
        return unfinished;
    }

    /** {@code partitioned:<arms>}. */
    public String route() {
        return route;
    }

    /** The fan-out wall budget in force, in milliseconds. */
    public long budgetMs() {
        return budgetMs;
    }

    /** Which budget cut the search. */
    public Cut cut() {
        return cut;
    }

    /** The {@code Retry-After} seconds: the shape the other retryable 503s use. */
    public long retryAfterSeconds() {
        return RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS;
    }

    /**
     * The 503 body: {@code error}, {@code reason}, {@code collection_count}, {@code route}, {@code collections} (the collections not yet
     * finished), {@code cut} ({@code fanout_budget} or {@code request_budget}, which budget ended the search) and, for a fan-out cut,
     * {@code bound_ms}, the fan-out budget in force. A request cut carries no {@code bound_ms}: the request's own budget is the caller's.
     */
    public java.util.Map<String, Object> body() {
        var out = new java.util.LinkedHashMap<String, Object>();
        out.put("error", getMessage());
        out.put("reason", SEARCH_FANOUT_EXHAUSTED_REASON);
        out.put("collection_count", collectionCount);
        out.put("route", route);
        out.put("collections", unfinished);
        out.put("cut", cut.wire());
        if (cut == Cut.FANOUT_BUDGET) {
            out.put("bound_ms", budgetMs);
        }
        return out;
    }

    /** The collections for the log line: up to LOG_MAX_NAMES (25) names, then a count of the rest. */
    public String collectionsLabel() {
        if (unfinished.size() <= LOG_MAX_NAMES) {
            return String.join(",", unfinished);
        }
        return String.join(",", unfinished.subList(0, LOG_MAX_NAMES)) + ",+" + (unfinished.size() - LOG_MAX_NAMES) + "_more";
    }
}
