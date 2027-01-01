// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.Result;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.function.IntSupplier;
import java.util.function.IntUnaryOperator;
import java.util.function.Supplier;

/**
 * nexus-qouqu.1.30 -- a filtered search of one collection walks the HNSW index's first pass only.
 *
 * <p>The metadata filter is applied after the index returns a row, so under a rare filter the iterative walk goes on
 * until the page fills or the index is spent, and under an absent one it visits the whole index before the empty page
 * is repaired by a second, exact statement. The statement therefore runs with {@code hnsw.iterative_scan} off: the
 * index returns only the {@code hnsw.ef_search} candidates it found first. The iterative walk returns exactly those
 * first, so a page they fill is the page it would have served. A short page is repaired here: a collection of at most
 * {@link PgSession#searchFilteredExactMaxRows()} physical rows is ranked exact, a larger one is walked again with the
 * iterative scan on.
 *
 * <p>The first pass is the only bound that keeps the page. A {@code hnsw.max_scan_tuples} cap lets a walk past its cap
 * fill a page from candidates it had already visited instead of scanning on, and such a page can miss nearer rows.
 *
 * <p>One instance serves one statement on one thread.
 */
final class FilteredFirstPass {

    /** The repository's logger, which carries the other search route lines. */
    private static final Logger log = LoggerFactory.getLogger(PgVectorRepository.class);

    private final int rowsBound;
    /** How far the statement got, for the route label of the slow-statement and timeout lines. */
    private String stage = "first-pass";

    private FilteredFirstPass(int rowsBound) {
        this.rowsBound = rowsBound;
    }

    /**
     * The first pass for a statement with {@code wherePlan}, or null when the statement walks as it did: it has no
     * chunk-row predicate, it carries a manifest predicate (whose short page has its own repair), the bound is 0, or
     * the cardinality router is off. The caller decides that the statement reads one collection.
     */
    static FilteredFirstPass of(PgVectorRepository.WherePlan wherePlan) {
        int bound = PgSession.searchFilteredExactMaxRows();
        if (bound <= 0 || PgSession.searchExactMaxRows() <= 0 || wherePlan.manifest() != null
                || (wherePlan.containment() == null && wherePlan.jsonPath() == null)) {
            return null;
        }
        return new FilteredFirstPass(bound);
    }

    /** The route label: the stage reached, then the {@code hnsw.ef_search} the walk ran at. */
    String routeLabel(int efSearch) {
        return stage + "@ef" + efSearch;
    }

    /**
     * Run the walk and repair a short page. Called inside the search's transaction, whose settings hold
     * {@code hnsw.iterative_scan} off.
     *
     * @param statement     the ranking statement, as prepared for the walk
     * @param countRows     the physical rows the collection holds, counted up to one past the bound it is given
     * @param timeoutMs     what is left of the request's statement bound; each call sets {@code statement_timeout}
     *                      and may throw to refuse a statement whose budget is spent
     * @param iterativeWalk the statement as it runs without a first pass, its empty-page repair included
     */
    Result<? extends Record> run(DSLContext ctx, int nResults, Supplier<Result<? extends Record>> statement,
                                 IntUnaryOperator countRows, IntSupplier timeoutMs,
                                 Supplier<Result<? extends Record>> iterativeWalk) {
        Result<? extends Record> first = statement.get();
        if (first.size() >= nResults) {
            return first;
        }
        stage = "first-pass-count";
        rebind(ctx, timeoutMs);
        int counted = countRows.applyAsInt(rowsBound);
        boolean exact = counted <= rowsBound;
        stage = exact ? "first-pass-exact" : "first-pass-rewalk";
        log.info("event=search_first_pass_short decision={} first_rows={} n_results={} counted_rows={} rows_bound={}",
                 exact ? "exact" : "rewalk", first.size(), nResults, counted, rowsBound);
        if (!exact) {
            PgSession.resumeHnswIterativeScan(ctx);
            rebind(ctx, timeoutMs);
            return iterativeWalk.get();
        }
        PgSession.disableIndexScanForExactFallback(ctx);
        rebind(ctx, timeoutMs);
        Result<? extends Record> ranked = statement.get();
        UnderReturnRepair.countExactFallback();
        return ranked;
    }

    private static void rebind(DSLContext ctx, IntSupplier timeoutMs) {
        PgSession.setLocal(ctx, "statement_timeout", Integer.toString(timeoutMs.getAsInt()));
    }
}
