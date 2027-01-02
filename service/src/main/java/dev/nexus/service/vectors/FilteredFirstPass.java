// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.Result;
import org.jooq.impl.DSL;
import org.jooq.impl.DefaultDataType;
import org.jooq.impl.SQLDataType;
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
 * iterative scan on. That second walk runs under the planner's own settings, so the planner may rank it exact.
 *
 * <p>The first pass is the only bound that keeps the page. A {@code hnsw.max_scan_tuples} cap lets a walk past its cap
 * fill a page from candidates it had already visited instead of scanning on, and such a page can miss nearer rows.
 *
 * <p>Several collections. Here the planner is the cost: it estimates a few hundred rows where a metadata filter admits
 * thousands, prices ranking every row of the selection about level with the walk, and after churn takes that scan at
 * several times the walk's time. Its estimate is the same for a common filter and a rare one, so the engine reads the
 * share itself: {@link #SAMPLE_ROWS} rows of the leaf in chunk-hash order, which is a random sample, and how many of
 * them are in the selection and pass the filter. Only when the {@code hnsw.ef_search} candidates of one pass can be
 * expected to hold {@link #FILL_MARGIN} pages does the first pass turn the sequential scan, the bitmap scan and the
 * sort off. A page it then fills is served. A short page puts those settings back as the session had them and runs the
 * statement as it ran without a first pass. A rarer filter is not forced: its first pass runs under the planner's own
 * settings and a short page is repaired as for one collection, with one exception. When the sample expects the
 * iterative walk to fill the page within {@link #WALK_PASSES} passes and the first page already holds that share of it,
 * the statement walks on at once, without a count (the planner may rank that statement exact too). A walked page that
 * is still short is then counted: at or under the bound it is ranked exact, above it it is served.
 * {@code NX_SEARCH_MULTI_FIRST_PASS=off} ({@link SearchFirstPassSettings}) gives every search of several collections
 * the one-collection form.
 *
 * <p>One instance serves one statement on one thread.
 */
final class FilteredFirstPass {

    /** Leaf rows read to estimate what share of the index's candidates a filtered search of several collections keeps. */
    static final int SAMPLE_ROWS = 500;

    /**
     * How many pages the candidates of one pass must be expected to hold before the index is forced. Above 1 because
     * the sample is an estimate and counts rows the statement then drops (no live owner, sensitive, dead in the index).
     */
    static final int FILL_MARGIN = 2;

    /** How many passes of candidates the iterative walk may be expected to read to fill one page of several collections. */
    static final int WALK_PASSES = 4;

    /** Of {@code sampled} leaf rows, {@code matched} are in the selection and pass the filter. */
    record Sample(int sampled, int matched) {
        /** Whether {@code efSearch} candidates can be expected to hold {@link #FILL_MARGIN} pages of {@code nResults}. */
        boolean fills(int efSearch, int nResults) {
            return sampled > 0 && (long) matched * efSearch >= (long) FILL_MARGIN * nResults * sampled;
        }

        /** Whether the iterative walk can be expected to fill a page of {@code nResults} within {@link #WALK_PASSES} passes. */
        boolean walksOn(int efSearch, int nResults) {
            return sampled > 0 && (long) matched * efSearch * WALK_PASSES >= (long) nResults * sampled;
        }
    }

    /** The repository's logger, which carries the other search route lines. */
    private static final Logger log = LoggerFactory.getLogger(PgVectorRepository.class);

    private final PgVectorRepository.WherePlan wherePlan;
    private final int rowsBound;
    private final boolean severalCollections;
    /** How far the statement got, for the route label of the slow-statement and timeout lines. */
    private String stage = "first-pass";
    /** True once the empty-page exact repair of the statement that runs without a first pass was started. */
    private boolean repaired;

    private FilteredFirstPass(PgVectorRepository.WherePlan wherePlan, int rowsBound, boolean severalCollections) {
        this.wherePlan = wherePlan;
        this.rowsBound = rowsBound;
        this.severalCollections = severalCollections;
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
        return new FilteredFirstPass(wherePlan, bound, collections > 1 && SearchFirstPassSettings.multiEnabled());
    }

    /** The route label: the stage reached, then the {@code hnsw.ef_search} the walk ran at, then any exact repair. */
    String routeLabel(int efSearch) {
        return stage + "@ef" + efSearch + (repaired ? "+exact" : "");
    }

    /**
     * Read {@link #SAMPLE_ROWS} rows of the leaf in chunk-hash order and count those of the selection that pass the
     * filter. The hash is a SHA-256 of the text, so the lowest of them are a random sample of the leaf whatever the
     * filter is over; {@code idx_chunks_tenant_chash} reads them without a sort. The whole leaf is sampled, not the
     * selection, because the index returns the leaf's candidates and the selection is a filter on them like any other.
     */
    Sample sample(DSLContext ctx, int dim, CollectionSelector sel, String model, String tenant) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        final CollectionSelector byId = sel.byId() ? sel : IdOnly.selector(ctx, tenant, sel.names());
        var rows = ctx.select(ch.collectionId(), ch.metadata())
            .from(ch.table())
            .where(ch.embeddingModel().eq(model))
            .and(ch.tenantId().eq(tenant))
            .orderBy(ch.chash())
            .limit(SAMPLE_ROWS)
            .asTable("first_pass_sample");
        var collectionId = rows.field(ch.collectionId());
        var metadata = rows.field(ch.metadata());
        Condition admitted = byId.selectsNothing() ? DSL.falseCondition() : collectionId.eq(DSL.any(byId.idArray()));
        // The functions behind the operators the ranking statement applies: metadata @> p_where, metadata @@ p_where_path.
        if (wherePlan.containment() != null) {
            admitted = admitted.and(DSL.condition(DSL.function("jsonb_contains", SQLDataType.BOOLEAN,
                metadata, DSL.val(wherePlan.containment()))));
        }
        if (wherePlan.jsonPath() != null) {
            admitted = admitted.and(DSL.condition(DSL.function("jsonb_path_match_opr", SQLDataType.BOOLEAN,
                metadata, DSL.val(wherePlan.jsonPath()).cast(DefaultDataType.getDefaultDataType("jsonpath")))));
        }
        var counts = ctx.select(DSL.count(), DSL.count().filterWhere(admitted)).from(rows).fetchSingle();
        return new Sample(counts.value1(), counts.value2());
    }

    /**
     * Run the walk and repair a short page. Called inside the search's transaction, whose settings hold
     * {@code hnsw.iterative_scan} off.
     *
     * @param efSearch      the {@code hnsw.ef_search} the walk runs at
     * @param statement     the ranking statement, as prepared for the walk
     * @param sample        {@link #sample}, asked only for a search over several collections
     * @param countRows     the physical rows the collection holds, counted up to one past the bound it is given
     * @param timeoutMs     what is left of the request's statement bound; each call sets {@code statement_timeout}
     *                      and may throw to refuse a statement whose budget is spent
     * @param iterativeWalk the statement as it runs without a first pass, its empty-page repair included; it is given
     *                      what the repair must take its bound from
     */
    Result<? extends Record> run(DSLContext ctx, int nResults, int efSearch,
                                 Supplier<Result<? extends Record>> statement,
                                 IntUnaryOperator countRows, Supplier<Sample> sample, IntSupplier timeoutMs,
                                 Function<IntSupplier, Result<? extends Record>> iterativeWalk) {
        boolean walksOn = false;
        if (severalCollections) {
            Savepoint[] planner = new Savepoint[1];
            ctx.connection(conn -> planner[0] = conn.setSavepoint());
            // Before the sample too: it reads the hash index in order rather than sorting the leaf.
            PgSession.forceIndexOrderedWalk(ctx);
            Sample read = sample.get();
            if (read.fills(efSearch, nResults)) {
                return overSeveral(ctx, nResults, planner[0], statement, timeoutMs, iterativeWalk);
            }
            walksOn = read.walksOn(efSearch, nResults);
            log.debug("event=search_first_pass_not_forced sampled={} matched={} ef_search={} n_results={}",
                      read.sampled(), read.matched(), efSearch, nResults);
            ctx.connection(conn -> conn.rollback(planner[0]));
            rebind(ctx, timeoutMs);
        }
        Result<? extends Record> first = statement.get();
        if (first.size() >= nResults) {
            return first;
        }
        // Several collections only: both the leaf (the sample) and this query's own candidates (the page) say the walk
        // fills within WALK_PASSES passes, so walk on. Either one alone saying it does not leaves the count and repair.
        if (walksOn && (long) first.size() * WALK_PASSES >= nResults) {
            stage = "first-pass-rewalk";
            log.info("event=search_first_pass_short decision=walk_on first_rows={} n_results={}", first.size(), nResults);
            PgSession.resumeHnswIterativeScan(ctx);
            rebind(ctx, timeoutMs);
            Result<? extends Record> walked = iterativeWalk.apply(repairBound(timeoutMs));
            // repaired: the walk came back empty and its repair has already ranked the selection exact.
            if (walked.size() >= nResults || repaired) {
                return walked;
            }
            // The walk's own repair takes an empty page only; a short one can be a walk that spent its scan budget.
            rebind(ctx, timeoutMs);
            int counted = countRows.applyAsInt(rowsBound);
            boolean exact = counted <= rowsBound;
            log.info("event=search_first_pass_short decision={} walked_rows={} n_results={} counted_rows={} rows_bound={}",
                     exact ? "walk_on_exact" : "walk_on_short", walked.size(), nResults, counted, rowsBound);
            if (!exact) {
                return walked;
            }
            repaired = true;
            return rankExact(ctx, statement, timeoutMs);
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
        return rankExact(ctx, statement, timeoutMs);
    }

    /** {@code statement} with index scans off, so the rows the filter admits are ranked exact. */
    private static Result<? extends Record> rankExact(DSLContext ctx, Supplier<Result<? extends Record>> statement,
                                                      IntSupplier timeoutMs) {
        PgSession.disableIndexScanForExactFallback(ctx);
        rebind(ctx, timeoutMs);
        Result<? extends Record> ranked = statement.get();
        UnderReturnRepair.countExactFallback();
        return ranked;
    }

    private Result<? extends Record> overSeveral(DSLContext ctx, int nResults, Savepoint planner,
                                                 Supplier<Result<? extends Record>> statement, IntSupplier timeoutMs,
                                                 Function<IntSupplier, Result<? extends Record>> iterativeWalk) {
        Result<? extends Record> first = statement.get();
        if (first.size() >= nResults) {
            return first;
        }
        // Not "rewalk": the planner chooses what the next statement does, and may rank it exact.
        stage = "first-pass-replan";
        log.info("event=search_first_pass_short decision=replan first_rows={} n_results={}", first.size(), nResults);
        ctx.connection(conn -> conn.rollback(planner));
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
