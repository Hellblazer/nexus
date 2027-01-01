// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.Result;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Savepoint;
import java.util.function.Function;
import java.util.function.IntSupplier;
import java.util.function.IntUnaryOperator;
import java.util.function.Supplier;

/**
 * nexus-qouqu.1.30 -- a filtered search walks the HNSW index's first pass before anything else.
 *
 * <p>One collection. The metadata filter is applied after the index returns a row, so under a rare filter the iterative walk goes on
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
 * <p>Several collections. Here the planner is the cost: it estimates a few hundred rows where a metadata filter admits
 * thousands, prices ranking every row of the selection about level with the walk, and after churn takes that scan at
 * several times the walk's time. The first pass therefore also turns the sequential scan, the bitmap scan and the sort
 * off. A page it fills is served. A short page puts those settings back as the session had them and runs the statement
 * as it ran without a first pass: the planner plans it again, and ranks a rare or absent filter exact where it takes
 * that to be cheaper. {@code NX_SEARCH_MULTI_FIRST_PASS=off} ({@link SearchFirstPassSettings}) gives such a search the
 * one-collection form above instead.
 *
 * <p>One instance serves one statement on one thread.
 */
final class FilteredFirstPass {

    /** The repository's logger, which carries the other search route lines. */
    private static final Logger log = LoggerFactory.getLogger(PgVectorRepository.class);

    private final int rowsBound;
    private final boolean forceIndex;
    /** How far the statement got, for the route label of the slow-statement and timeout lines. */
    private String stage = "first-pass";
    /** True once the empty-page exact repair of the statement that runs without a first pass was started. */
    private boolean repaired;

    private FilteredFirstPass(int rowsBound, boolean forceIndex) {
        this.rowsBound = rowsBound;
        this.forceIndex = forceIndex;
    }

    /**
     * The first pass for a statement over {@code collections} collections with {@code wherePlan}, or null when the
     * statement walks as it did: it has no chunk-row predicate, it carries a manifest predicate (whose short page has
     * its own repair), the bound is 0, or the cardinality router is off.
     */
    static FilteredFirstPass of(PgVectorRepository.WherePlan wherePlan, int collections) {
        int bound = PgSession.searchFilteredExactMaxRows();
        if (bound <= 0 || PgSession.searchExactMaxRows() <= 0 || wherePlan.manifest() != null
                || (wherePlan.containment() == null && wherePlan.jsonPath() == null)) {
            return null;
        }
        return new FilteredFirstPass(bound, collections > 1 && SearchFirstPassSettings.multiEnabled());
    }

    /** The route label: the stage reached, then the {@code hnsw.ef_search} the walk ran at, then any exact repair. */
    String routeLabel(int efSearch) {
        return stage + "@ef" + efSearch + (repaired ? "+exact" : "");
    }

    /**
     * Run the walk and repair a short page. Called inside the search's transaction, whose settings hold
     * {@code hnsw.iterative_scan} off.
     *
     * @param statement     the ranking statement, as prepared for the walk
     * @param countRows     the physical rows the collection holds, counted up to one past the bound it is given
     * @param timeoutMs     what is left of the request's statement bound; each call sets {@code statement_timeout}
     *                      and may throw to refuse a statement whose budget is spent
     * @param iterativeWalk the statement as it runs without a first pass, its empty-page repair included; it is given
     *                      what the repair must take its bound from
     */
    Result<? extends Record> run(DSLContext ctx, int nResults, Supplier<Result<? extends Record>> statement,
                                 IntUnaryOperator countRows, IntSupplier timeoutMs,
                                 Function<IntSupplier, Result<? extends Record>> iterativeWalk) {
        if (forceIndex) {
            return overSeveral(ctx, nResults, statement, timeoutMs, iterativeWalk);
        }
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
            return iterativeWalk.apply(repairBound(timeoutMs));
        }
        PgSession.disableIndexScanForExactFallback(ctx);
        rebind(ctx, timeoutMs);
        Result<? extends Record> ranked = statement.get();
        UnderReturnRepair.countExactFallback();
        return ranked;
    }

    private Result<? extends Record> overSeveral(DSLContext ctx, int nResults,
                                                 Supplier<Result<? extends Record>> statement, IntSupplier timeoutMs,
                                                 Function<IntSupplier, Result<? extends Record>> iterativeWalk) {
        Savepoint[] planner = new Savepoint[1];
        ctx.connection(conn -> planner[0] = conn.setSavepoint());
        PgSession.forceIndexOrderedWalk(ctx);
        Result<? extends Record> first = statement.get();
        if (first.size() >= nResults) {
            return first;
        }
        // Not "rewalk": the planner chooses what the next statement does, and may rank it exact.
        stage = "first-pass-replan";
        log.info("event=search_first_pass_short decision=replan first_rows={} n_results={}", first.size(), nResults);
        ctx.connection(conn -> conn.rollback(planner[0]));
        PgSession.resumeHnswIterativeScan(ctx);
        rebind(ctx, timeoutMs);
        return iterativeWalk.apply(repairBound(timeoutMs));
    }

    /** {@code timeoutMs}, noting that the exact repair took it: the repair reads it once, just before it runs. */
    private IntSupplier repairBound(IntSupplier timeoutMs) {
        return () -> {
            int left = timeoutMs.getAsInt();
            repaired = true;
            return left;
        };
    }

    private static void rebind(DSLContext ctx, IntSupplier timeoutMs) {
        PgSession.setLocal(ctx, "statement_timeout", Integer.toString(timeoutMs.getAsInt()));
    }
}
