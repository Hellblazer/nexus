// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.Result;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.MANIFEST_QUALIFYING_HITS;
import static dev.nexus.service.jooq.nexus.Tables.MANIFEST_QUALIFYING_HITS_BY_ID;

/**
 * The repairs of a ranked vector statement whose HNSW walk came back short or empty: the exact re-run (nexus-bq06h), the
 * bounded manifest counts that tell a genuinely short page from a cut one (nexus-6pfgb.61, nexus-8ptg4), and their
 * counters. Moved unchanged out of {@link PgVectorRepository}.
 */
final class UnderReturnRepair {

    /** The repository's logger: these lines were logged there before the repairs had their own file. */
    private static final Logger log = LoggerFactory.getLogger(PgVectorRepository.class);

    /** SQLSTATE of a statement the server cancelled, here by {@code statement_timeout}. */
    private static final String QUERY_CANCELED = "57014";

    private UnderReturnRepair() {
    }

    /**
     * nexus-bq06h: run an index-ordered vector fetch and, if it returned NO
     * rows, run it AGAIN with index scans disabled for the transaction so the
     * filtered rows are ordered exactly. An HNSW scan under a selective filter
     * (one small collection on the shared index, a narrow metadata predicate)
     * can exhaust {@code hnsw.max_scan_tuples} admitting nothing and return
     * EMPTY, silently. Empty is the trigger, not "fewer than asked": a filter
     * that genuinely matches fewer rows than {@code nResults} is the common,
     * correct case and must not pay a second scan on every call
     * (substantive-critic, 2026-09-03). A short-but-non-empty starved result
     * is a known residual of this minimum fix for a chunk-row predicate (a manifest predicate's short page is
     * re-run, see the {@code rerunWhenShort} overload, nexus-6pfgb.61), as is the re-run's own
     * statement_timeout budget: a call that starves AND whose exact re-run is
     * slow can take up to two bounds, never unbounded. {@code /search} is the exception (search-503): its re-run, empty
     * page or short, draws on one {@link SearchStatementBudget}, so the whole call takes at most one bound.
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch) {
        return exactOnUnderReturn(ctx, nResults, fetch, null);
    }

    /**
     * As above; {@code rebindTimeoutMs}, when non-null, is consulted once just before the exact
     * re-run and its value becomes the statement bound for that re-run (a fan-out arm's remaining
     * request budget shrinks while its first attempt runs; nexus-tu8wp.1). It may throw to refuse
     * the re-run, which rolls the arm's transaction back.
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs) {
        return exactOnUnderReturn(ctx, nResults, fetch, rebindTimeoutMs, false);
    }

    /**
     * As above; {@code rerunWhenShort} (nexus-6pfgb.61, RDR-236 assumption A8) also re-runs a page that is
     * NON-EMPTY but holds fewer than {@code nResults} rows. It is set only for a statement that carries a manifest
     * predicate ({@code manifest_search_<dim>}): there the predicate runs inside the HNSW scan, which stops at
     * {@code hnsw.max_scan_tuples} (or its memory budget), so a rare label whose chunks rank past the cap yields the
     * ones the walk reached and silently drops the rest. A page that is short because the filter genuinely matches
     * fewer rows looks the same at this point, so a bounded manifest count tells them apart (nexus-8ptg4, {@link
     * #manifestQualifying}): if the chunks the predicate admits are no more than the rows already on the page, the
     * page is complete and the re-run is skipped. Otherwise the re-run is ONE exact statement over a collection the
     * router sent down the HNSW route (more than the router threshold, 20,000 rows by default), the same cost class
     * as the walk that came up short. Measured at 220,000 chunks: the re-run 3.6-4.0 s, the count 610 ms when the
     * filter admits a few chunks and under 12 ms when it admits more than the cap. Below the threshold route (a)'s
     * router already ran the exact plan and this is never reached. The route (b) functions have no router
     * (nexus-6pfgb.41): the planner picks the plan, so a short page can reach this on a small collection too, and then
     * the count, not the collection size, decides whether the re-run is paid.
     *
     * <p>The empty case keeps its contract (the re-run's failure propagates). The short-page re-run is a
     * REPAIR of a page that is already usable, so it runs under a savepoint and a failure of it (a statement timeout
     * on a very large collection, most likely) returns the page in hand and logs, instead of turning a partial
     * answer into an error. The one failure it does not absorb is a fan-out arm's deadline (nexus-8ptg4): with a
     * {@code rebindTimeoutMs}, a re-run (or manifest count) that the arm's bound cancels, or that the supplier refuses
     * because the budget is spent, propagates, so the fan-out marks the arm timed out instead of serving the short page.
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort) {
        return exactOnUnderReturn(ctx, nResults, fetch, rebindTimeoutMs, rerunWhenShort, null, null);
    }

    /**
     * As above; {@code tenant} and {@code collection} only name the statement in the short-page re-run's log lines,
     * so the cost of a re-run is attributable (they may be null). Package-visible so the failure path can be pinned
     * against a real transaction ({@code ShortPageRerunFailureTest}).
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection) {
        return exactOnUnderReturn(ctx, nResults, fetch, rebindTimeoutMs, rerunWhenShort, tenant, collection, null);
    }

    /**
     * As above; {@code qualifyingUpTo} (nexus-8ptg4) tells a page that is short because the filter genuinely matches
     * few rows from one the scan cut short. Given a cap it returns how many chunks the statement's manifest predicate
     * admits, counted only up to the cap, and it must never under-count (it may over-count). The short page is re-run
     * only if that count exceeds the rows already on the page; at or below it the page holds every qualifying chunk
     * and the O(collection) re-run has nothing to add. Null keeps the re-run unconditional. See {@link
     * #manifestQualifying}.
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection,
            java.util.function.IntUnaryOperator qualifyingUpTo) {
        R first = fetch.get();
        boolean empty = first.isEmpty();
        if (!empty && !(rerunWhenShort && first.size() < nResults)) {
            return first;
        }
        if (!empty) {
            return shortPageRerun(ctx, nResults, fetch, rebindTimeoutMs, first, tenant, collection, qualifyingUpTo);
        }
        if (qualifyingUpTo != null
                && manifestAdmitsNothing(ctx, nResults, rebindTimeoutMs, tenant, collection, qualifyingUpTo)) {
            // nexus-zk7rw (nexus-bq06h): the manifest admits no chunk at all, so the exact re-run, which can only return
            // rows the manifest admits, has nothing to find either; the empty page is the answer.
            return first;
        }
        PgSession.disableIndexScanForExactFallback(ctx);
        if (rebindTimeoutMs != null) {
            PgSession.setLocal(ctx, "statement_timeout", Integer.toString(rebindTimeoutMs.getAsInt()));
        }
        R exact = fetch.get();
        EXACT_FALLBACKS.incrementAndGet();
        log.info("event=vector_exact_fallback indexed_rows={} exact_rows={} n_results={}",
                 first.size(), exact.size(), nResults);
        return exact;
    }

    /** The exact re-run of a short, non-empty page; see {@link #exactOnUnderReturn}. */
    private static <R extends Result<? extends Record>> R shortPageRerun(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, R first, String tenant, String collection,
            java.util.function.IntUnaryOperator qualifyingUpTo) {
        java.sql.Savepoint[] taken = new java.sql.Savepoint[1];
        ctx.connection(conn -> taken[0] = conn.setSavepoint());
        // search-503: the single-statement search's budget bounds the repair like an arm's does, but its cancel or refusal
        // is not an arm deadline: the repair is best-effort, so the page in hand is served (the failure branch below).
        final boolean arm = rebindTimeoutMs != null && !(rebindTimeoutMs instanceof SearchStatementBudget);
        // True while the manifest count (not the re-run) is the statement in flight, so an arm deadline is counted
        // against the one that met it.
        boolean counting = false;
        try {
            if (qualifyingUpTo != null) {
                // nexus-8ptg4: ask the manifest, bounded, whether the page already holds every chunk the predicate
                // admits. The count runs BEFORE index scans are turned off, so it reads the manifest by its keys.
                counting = true;
                // nexus-h7kw2: the count has its own budget; one it spends answers "unknown" and the page re-runs.
                ShortPageCountBudget.Bound bound = ShortPageCountBudget.apply(ctx, rebindTimeoutMs);
                int hits = qualifyingHits(ctx, ShortPageCountBudget.watch(bound, qualifyingUpTo, tenant, collection),
                                          first.size() + 1, taken[0], arm && !bound.budgetBinds(),
                                          tenant, collection);
                ShortPageCountBudget.restore(ctx, bound);
                if (hits <= first.size()) {
                    SHORT_PAGE_SKIPS.incrementAndGet();
                    log.info("event=vector_short_page_complete tenant={} collection={} page_rows={} qualifying={} n_results={}",
                             tenant, collection, first.size(), hits, nResults);
                    ctx.connection(conn -> conn.releaseSavepoint(taken[0]));
                    return first;
                }
                counting = false;
            }
            PgSession.disableIndexScanForExactFallback(ctx);
            if (rebindTimeoutMs != null) {
                PgSession.setLocal(ctx, "statement_timeout", Integer.toString(rebindTimeoutMs.getAsInt()));
            }
            long start = System.nanoTime();
            R exact = fetch.get();
            SHORT_PAGE_RERUNS.incrementAndGet();
            log.info("event=vector_short_page_rerun tenant={} collection={} indexed_rows={} exact_rows={} n_results={} rerun_ms={}",
                     tenant, collection, first.size(), exact.size(), nResults, (System.nanoTime() - start) / 1_000_000);
            ctx.connection(conn -> conn.releaseSavepoint(taken[0]));
            return exact.size() >= first.size() ? exact : first;
        } catch (RuntimeException e) {
            if (arm && isArmDeadline(e)) {
                // nexus-8ptg4: a fan-out arm hands in a rebind supplier, and the bound it sets is the arm's remaining
                // request or fan-out budget. A re-run that bound cancelled, or that the supplier refused because the
                // budget was already spent, means the arm ran out of time, and the short page in hand is not that
                // arm's answer: it propagates, and the fan-out settles it as the arm timing out (settleArmFailure),
                // the same as a first attempt the bound cancels. The transaction is the arm's own and ends with it.
                // The count and the re-run keep separate counters: they cost different things and a bound that
                // cancels the count says the arm had no room for even the cheap statement.
                (counting ? SHORT_PAGE_COUNT_DEADLINES : SHORT_PAGE_RERUN_DEADLINES).incrementAndGet();
                log.warn("event={} tenant={} collection={} indexed_rows={} n_results={} error={}",
                         counting ? "vector_short_page_count_deadline" : "vector_short_page_rerun_deadline",
                         tenant, collection, first.size(), nResults, String.valueOf(e.getMessage()).replace('\n', ' '));
                throw e;
            }
            try {
                ctx.connection(conn -> {
                    conn.rollback(taken[0]);
                    conn.releaseSavepoint(taken[0]);
                });
            } catch (RuntimeException rollbackFailure) {
                // The transaction is unusable; the caller's own commit will surface it. Do not mask the cause.
                log.warn("event=vector_short_page_rerun_rollback_failed error={}", rollbackFailure.getMessage());
                throw e;
            }
            log.warn("event=vector_short_page_rerun_failed tenant={} collection={} indexed_rows={} n_results={} error={}",
                     tenant, collection, first.size(), nResults, String.valueOf(e.getMessage()).replace('\n', ' '));
            return first;
        }
    }

    /**
     * Whether the manifest predicate admits no chunk at all, asked of an EMPTY page before its exact re-run
     * (nexus-zk7rw, nexus-bq06h). The count is bounded at one: it stops at the first chunk the predicate admits. A count
     * of zero means the re-run, whose rows are a subset of what the count admits, would be empty too. A count that fails
     * for a reason other than a fan-out arm's deadline is "unknown" and the re-run runs, as it did before the count; the
     * arm's deadline propagates, as it does for a short page. The count runs under a savepoint so its failure does not
     * leave the transaction aborted for the re-run that follows.
     */
    private static boolean manifestAdmitsNothing(DSLContext ctx, int nResults,
                                                 java.util.function.IntSupplier rebindTimeoutMs, String tenant,
                                                 String collection,
                                                 java.util.function.IntUnaryOperator qualifyingUpTo) {
        java.sql.Savepoint[] taken = new java.sql.Savepoint[1];
        ctx.connection(conn -> taken[0] = conn.setSavepoint());
        try {
            ShortPageCountBudget.Bound bound = ShortPageCountBudget.apply(ctx, rebindTimeoutMs);
            int hits = qualifyingHits(ctx, ShortPageCountBudget.watch(bound, qualifyingUpTo, tenant, collection), 1,
                                      taken[0], rebindTimeoutMs != null && !bound.budgetBinds(), tenant, collection);
            ShortPageCountBudget.restore(ctx, bound);
            if (hits == 0) {
                SHORT_PAGE_SKIPS.incrementAndGet();
                log.info("event=vector_short_page_complete tenant={} collection={} page_rows=0 qualifying=0 n_results={}",
                         tenant, collection, nResults);
            }
            ctx.connection(conn -> conn.releaseSavepoint(taken[0]));
            return hits == 0;
        } catch (RuntimeException e) {
            if (rebindTimeoutMs != null && isArmDeadline(e)) {
                SHORT_PAGE_COUNT_DEADLINES.incrementAndGet();
                log.warn("event=vector_short_page_count_deadline tenant={} collection={} indexed_rows=0 n_results={} error={}",
                         tenant, collection, nResults, String.valueOf(e.getMessage()).replace('\n', ' '));
            }
            throw e;
        }
    }

    /**
     * The bounded qualifying count for a short page, or {@link Integer#MAX_VALUE} (unknown: re-run) when the count
     * itself failed for a reason other than the arm's deadline. A failed statement leaves the transaction aborted, so
     * the savepoint is rolled back after the failure is logged; if the rollback fails too, that failure escapes with the
     * count's failure attached as suppressed.
     */
    private static int qualifyingHits(DSLContext ctx, java.util.function.IntUnaryOperator qualifyingUpTo, int cap,
                                      java.sql.Savepoint taken, boolean fanOutArm, String tenant, String collection) {
        try {
            return qualifyingUpTo.applyAsInt(cap);
        } catch (RuntimeException e) {
            if (fanOutArm && isArmDeadline(e)) {
                throw e;
            }
            // Log the count's own failure first, so it is on record whatever the rollback does.
            log.warn("event=vector_short_page_count_failed tenant={} collection={} cap={} error={}",
                     tenant, collection, cap, String.valueOf(e.getMessage()).replace('\n', ' '));
            try {
                ctx.connection(conn -> conn.rollback(taken));
            } catch (RuntimeException rollbackFailure) {
                // The transaction is unusable and this failure escapes; the count's failure rides along as suppressed.
                rollbackFailure.addSuppressed(e);
                throw rollbackFailure;
            }
            return Integer.MAX_VALUE;
        }
    }

    /**
     * The bounded count of chunks a manifest predicate admits for {@link #exactOnUnderReturn}'s short-page check
     * (nexus-8ptg4): {@code manifest_qualifying_hits} (vectors-047, -052) over the statement's own collections, model,
     * tenant, chunk-row where and manifest predicate, counted only up to the cap it is given. It never under-counts, so
     * a page with as many rows as this count has every qualifying chunk. {@code queryText}, the text gate of a hybrid
     * statement's dense branch, is applied as {@code manifest_search_<dim>} applies it (nexus-zk7rw), so a page the gate
     * leaves short is not read as one the scan cap cut short; null (every other statement) applies none, which can only
     * raise the count. The route (b) and plain route (a) statements pass null.
     *
     * <p>{@code distinctChunks} says what grain the page it is compared with has. A route (a) page
     * ({@code manifest_search_<dim>}) is one row per chunk, so the count is of distinct (collection, chash) and a chunk
     * with several qualifying owners counts once (nexus-zk7rw). A route (b) page is one row per owner, so its count stays
     * a count of occurrences: a distinct count there could fall below the page and skip a re-run it needs. The distinct
     * count is {@link #distinctQualifying}'s: a read of at most the cap, widened to twice the cap only when that read
     * held repeats (nexus-h7kw2).
     */
    static java.util.function.IntUnaryOperator manifestQualifying(DSLContext ctx, CollectionSelector sel,
                                                                         PgVectorRepository.WherePlan wherePlan, String model,
                                                                         String tenant, boolean distinctChunks,
                                                                         String queryText) {
        ManifestPushdown.Plan m = wherePlan.manifest();
        // RDR-229 P3.5c: from gate 3 the count is manifest_qualifying_hits_by_id over the ids; its chunk_collection is the
        // registry's label, its chunk_collection_id the id, and the distinct key is (collection, chash) as before.
        java.util.function.IntFunction<Result<?>> read = sel.byId()
            ? fetchCap -> ctx.selectFrom(MANIFEST_QUALIFYING_HITS_BY_ID.call(
                sel.idArray(), wherePlan.containment(), wherePlan.jsonPath(), m.containment(), m.jsonPath(),
                fetchCap, model, tenant, queryText, wherePlan.excludeSensitive())).fetch()
            : fetchCap -> ctx.selectFrom(MANIFEST_QUALIFYING_HITS.call(
                sel.nameArray(), wherePlan.containment(), wherePlan.jsonPath(), m.containment(), m.jsonPath(),
                fetchCap, model, tenant, queryText, wherePlan.excludeSensitive())).fetch();
        if (!distinctChunks) {
            return cap -> read.apply(cap).size();
        }
        return cap -> distinctQualifying(cap, fetchCap -> {
            Result<?> rows = read.apply(fetchCap);
            List<String> keys = new ArrayList<>(rows.size());
            for (Record r : rows) {
                // by column name: the row is the name function's or its _by_id twin's, whose generated field constants differ
                keys.add(r.get("chunk_collection", String.class) + "/"
                         + java.util.HexFormat.of().formatHex(r.get("chunk_chash", byte[].class)));
            }
            return keys;
        });
    }

    /**
     * The count of distinct chunks a route (a) short page is compared with, counted up to {@code cap} (nexus-zk7rw,
     * nexus-h7kw2).
     * {@code readKeys} reads the first {@code n} qualifying (collection, chash) keys of the streaming
     * {@code manifest_qualifying_hits}, one per qualifying owner, so a chunk with several owners repeats. The function
     * cannot dedupe without reading every qualifying occurrence, so the count is made on the caller's side:
     * <ol>
     *   <li>Read {@code cap} keys. Fewer than {@code cap} means the function ran out, and the distinct count of what came
     *       back is exact.</li>
     *   <li>{@code cap} keys that are {@code cap} distinct chunks: the count is at least the cap, and that is the answer
     *       (the caller compares it with a page one row shorter than the cap).</li>
     *   <li>{@code cap} keys with repeats are fewer than {@code cap} chunks, which does not say whether more chunks
     *       follow. Only then read {@code 2 * cap}: fewer keys than that and the function has run out, so the distinct
     *       count is exact; a read that fills the bound saw a lower bound, and a lower bound under the cap is raised to
     *       the cap (an over-count, which only costs a re-run, never a skipped one).</li>
     * </ol>
     * The common page (a label whose chunks have one owner each) is decided by the first read; reading {@code 2 * cap}
     * eagerly cost +55% on a mid-sized label that re-runs anyway (nexus-zk7rw review r1). The price is on a page that
     * does widen, which now reads {@code cap} and then {@code 2 * cap}: at most twice what the eager read cost. A {@code cap} above half of
     * {@link Integer#MAX_VALUE} cannot be doubled and answers the cap.
     */
    static int distinctQualifying(int cap, java.util.function.IntFunction<List<String>> readKeys) {
        List<String> keys = readKeys.apply(cap);
        int distinct = new java.util.HashSet<>(keys).size();
        if (keys.size() < cap) {
            return distinct;
        }
        if (distinct >= cap || cap > Integer.MAX_VALUE / 2) {
            return cap;
        }
        QUALIFYING_WIDENS.incrementAndGet();
        int bound = 2 * cap;
        keys = readKeys.apply(bound);
        distinct = new java.util.HashSet<>(keys).size();
        return keys.size() < bound ? distinct : Math.max(distinct, cap);
    }

    /** Count of distinct-chunk counts whose first read held repeats and was widened to twice the cap (nexus-h7kw2). */
    private static final java.util.concurrent.atomic.AtomicLong QUALIFYING_WIDENS =
        new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long qualifyingWidenCount() {
        return QUALIFYING_WIDENS.get();
    }

    /**
     * Whether {@code t} is a fan-out arm's deadline: the statement bound cancelling a statement (SQLSTATE 57014), or
     * the arm's budget refused in its typed shape ({@link PgVectorRepository.FanoutBudgetSpentException}, {@link
     * RequestDeadlineExceededException}), found anywhere in the cause chain.
     */
    private static boolean isArmDeadline(Throwable t) {
        int depth = 0;
        for (Throwable c = t; c != null && depth < 32; c = c.getCause(), depth++) {
            if (c instanceof PgVectorRepository.FanoutBudgetSpentException || c instanceof RequestDeadlineExceededException) {
                return true;
            }
            if (c instanceof java.sql.SQLException sql && QUERY_CANCELED.equals(sql.getSQLState())) {
                return true;
            }
        }
        return false;
    }

    /**
     * {@link #exactOnUnderReturn} combined with a generated function-table SELECT
     * (nexus-zrcj7). {@code fn}'s static type at every call site
     * ({@link PgVectorRepository#searchWithTokens}) is the switch-unified {@code Table<?>} the
     * combined-query dispatch idiom already uses (the combined-query routes) —
     * passing that wildcard-typed value as an ARGUMENT here (rather than closing over
     * it inside a {@code Supplier<R>} lambda passed directly to
     * {@link #exactOnUnderReturn}) lets Java's capture conversion bind a real type
     * parameter {@code R} at the call site, which a wildcard flowing through two
     * chained generic-method invocations cannot reliably do.
     */
    static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn) {
        return exactSelectFrom(ctx, nResults, fn, null);
    }

    static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs) {
        return exactSelectFrom(ctx, nResults, fn, rebindTimeoutMs, false);
    }

    static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort) {
        return exactSelectFrom(ctx, nResults, fn, rebindTimeoutMs, rerunWhenShort, null, null);
    }

    static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection) {
        return exactSelectFrom(ctx, nResults, fn, rebindTimeoutMs, rerunWhenShort, tenant, collection, null);
    }

    static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection,
            java.util.function.IntUnaryOperator qualifyingUpTo) {
        return exactOnUnderReturn(ctx, nResults, () -> ctx.selectFrom(fn).fetch(), rebindTimeoutMs, rerunWhenShort,
                                  tenant, collection, qualifyingUpTo);
    }

    /** Count of exact re-runs of a short, non-empty page that carried a manifest predicate (nexus-6pfgb.61). */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_RERUNS =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #exactFallbackCount()}. */
    public static long shortPageRerunCount() {
        return SHORT_PAGE_RERUNS.get();
    }

    /**
     * Count of short pages NOT re-run because the manifest count showed the page already held every qualifying chunk
     * (nexus-8ptg4).
     */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_SKIPS =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long shortPageSkipCount() {
        return SHORT_PAGE_SKIPS.get();
    }

    /** Count of short-page exact re-runs that hit a fan-out arm's deadline and failed the arm (nexus-8ptg4). */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_RERUN_DEADLINES =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long shortPageRerunDeadlineCount() {
        return SHORT_PAGE_RERUN_DEADLINES.get();
    }

    /**
     * Count of short-page manifest counts (or their bound rebind) that hit a fan-out arm's deadline and failed the arm
     * (nexus-8ptg4); apart from {@link #shortPageRerunDeadlineCount()}, which counts the re-run's.
     */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_COUNT_DEADLINES =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long shortPageCountDeadlineCount() {
        return SHORT_PAGE_COUNT_DEADLINES.get();
    }

    /** Count of exact re-runs (nexus-bq06h): an absorption counter, so the belt is measurable. */
    private static final java.util.concurrent.atomic.AtomicLong EXACT_FALLBACKS =
            new java.util.concurrent.atomic.AtomicLong();

    /** An exact re-run taken outside {@link #exactOnUnderReturn}: a first pass that came back short. */
    static void countExactFallback() {
        EXACT_FALLBACKS.incrementAndGet();
    }

    /** Package-visible for tests, same shape as {@code DeadlockRetry.retryAttemptCount()}. */
    public static long exactFallbackCount() {
        return EXACT_FALLBACKS.get();
    }
}
