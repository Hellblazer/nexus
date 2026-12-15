// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;
import java.util.function.Supplier;

/**
 * A search statement ran into its time bound (SQLSTATE 57014, or the single-statement search's own budget spent before
 * its exact re-run) on {@code /v1/vectors/search}, {@code /hybrid-search} or one of the scoped routes (search-503).
 *
 * <p>{@code VectorHandler} answers it with 503, the stable reason {@code search_statement_timeout}, the bound, the
 * collection count and the route, and a {@code Retry-After}. The client does not resend it: the same statement runs to
 * the same bound again, so the remedy is a narrower search. It is not raised by the fan-out routes, which settle a
 * timeout per collection ({@code PgVectorRepository#settleArmFailure}).
 */
public final class SearchStatementTimeoutException extends RuntimeException {

    /** Names listed on the log line before it falls back to a count. */
    private static final int LOG_MAX_NAMES = 5;

    private final int boundMs;
    private final List<String> collections;
    private final String route;

    SearchStatementTimeoutException(int boundMs, List<String> collections, String route, Throwable cause) {
        super("the search statement hit its " + boundMs + " ms time bound; narrow the search "
              + "(fewer collections, a filter, a smaller n_results)", cause);
        this.boundMs = boundMs;
        this.collections = List.copyOf(collections);
        this.route = route;
    }

    /** The {@code statement_timeout} in force for the search, in milliseconds. */
    public int boundMs() {
        return boundMs;
    }

    /** The number of collections the statement covered. */
    public int collectionCount() {
        return collections.size();
    }

    /** The route label of the statement ({@code exact}, {@code hnsw@600}, {@code hybrid}, {@code scoped}). */
    public String route() {
        return route;
    }

    /** The collections for the log line: up to five names, then a count of the rest. */
    public String collectionsLabel() {
        if (collections.size() <= LOG_MAX_NAMES) {
            return String.join(",", collections);
        }
        return String.join(",", collections.subList(0, LOG_MAX_NAMES)) + ",+" + (collections.size() - LOG_MAX_NAMES)
               + "_more";
    }

    /** Whether {@code t} is a statement timeout: SQLSTATE 57014 in its cause chain, or the search budget spent. */
    static boolean isStatementTimeout(Throwable t) {
        int depth = 0;
        for (Throwable c = t; c != null && depth < 32; c = c.getCause(), depth++) {
            if (c instanceof SearchStatementBudget.SpentException) {
                return true;
            }
        }
        return "57014".equals(PgVectorRepository.firstSqlState(t));
    }

    /**
     * Run {@code body}; a statement timeout out of it is thrown as this type, with the bound, the collections and the
     * route (read after the failure, so it names the route the statement took). Any other failure is not touched.
     */
    static <T> T mapping(int boundMs, List<String> collections, Supplier<String> route, Supplier<T> body) {
        try {
            return body.get();
        } catch (SearchStatementTimeoutException e) {
            throw e;
        } catch (RuntimeException e) {
            if (isStatementTimeout(e)) {
                throw new SearchStatementTimeoutException(boundMs, collections, route.get(), e);
            }
            throw e;
        }
    }
}
