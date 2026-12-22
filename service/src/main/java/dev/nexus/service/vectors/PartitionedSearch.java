// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.List;
import java.util.PriorityQueue;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BooleanSupplier;

/**
 * RDR-270 (nexus-w47y6.14): the partitioned {@code /v1/vectors/search}. When the router has sent a multi-collection search to the walk, the
 * planner ({@link SearchPartitionPlanner}) may answer {@code partitioned}: one arm per selected collection, each its own single-collection
 * statement (a PCI arm walks that collection's index), merged by {@link PgVectorRepository#MERGE_ORDER} and cut to {@code n_results}.
 *
 * <p>{@link Divert} is the hook the search statement calls once the probe has chosen the walk, inside the still-open transaction: when the
 * outcome is {@code partitioned} the statement returns without running and its transaction closes, so the request thread holds no connection
 * while the arms run; any other outcome lets the statement go on in the same transaction, with no second probe or connection.
 *
 * <p>{@link #run} runs the arms through the same worker loop, arm gate and three-way statement bound as {@code /search-per-collection}, and
 * answers either the page or one of two typed 503s: {@link SearchStatementTimeoutException} when an arm's own search bound cut its statement
 * (naming those arms), or {@link SearchFanoutExhaustedException} when the permits, the fan-out budget or the request budget ran out before
 * an arm finished (naming the collections not yet finished). No partial page is served. When both occur the statement timeout wins: it is
 * the one a retry will not cure.
 */
final class PartitionedSearch {

    private PartitionedSearch() { }

    private static final Logger log = LoggerFactory.getLogger(PartitionedSearch.class);

    /** How an arm's statement is routed: by the router's probe, walking the arm's own index, or exact (the test-only mode). */
    enum Route { ROUTER, HNSW, EXACT }

    /** One arm's statement, as the repository runs it: it takes the arm gate's permit and bounds the statement itself. */
    @FunctionalInterface
    interface ArmStatement {
        List<PgVectorRepository.Candidate> run(SearchPartitionPlanner.Arm arm, Route route, PgVectorRepository.ArmRun run,
                                               long requestDeadlineNanos, long fanoutDeadlineNanos);
    }

    /** The router-time hook: plan, record the decision, and say whether the statement is to be given up for the partition. */
    static final class Divert implements BooleanSupplier {
        private final PciPartitionIndexSet pci;
        private final String model;
        private final String tenant;
        private final List<SearchPartitionPlanner.Selected> selection;
        private final SearchPartitionDecision decision;
        private volatile SearchPartitionPlanner.Plan plan;

        Divert(PciIndexSet pci, String model, String tenant, CollectionSelector sel, List<String> names, SearchPartitionDecision decision) {
            this.pci = new PciPartitionIndexSet(pci);   // the build gate (nexus-w47y6.19): an arm sees only an index built at m 16, ef_construction >= 200
            this.model = model;
            this.tenant = tenant;
            this.selection = names.stream().map(n -> {
                Long id = sel.idOf(n);
                return new SearchPartitionPlanner.Selected(n, id == null ? -1L : id);
            }).toList();
            this.decision = decision;
        }

        @Override
        public boolean getAsBoolean() {
            SearchPartitionPlanner.Plan p = SearchPartitionPlanner.plan(SearchPartitionSettings.enabled(), model, tenant, selection,
                pci.requiredSet(model, tenant), pci);
            java.util.SortedMap<String, Integer> gated = gatedBuilds();
            if (p.outcome() == SearchPartitionPlanner.Outcome.PARTITIONED && !gated.isEmpty()) {
                // A collection of this search (or of the leaf's required set) has an index the build gate leaves out. It still exists, so an
                // arm for its collection would let Postgres pick it: neither today's statement nor anything D4 measured. The whole request
                // takes today's single statement, and the decision line says which builds shut it (reviewer F1, nexus-w47y6.19).
                p = SearchPartitionPlanner.Plan.of(SearchPartitionPlanner.Outcome.GATE_SHUT);
            }
            plan = p;
            decision.decided(p.outcome(), selection.size(), gated);
            return p.outcome() == SearchPartitionPlanner.Outcome.PARTITIONED;
        }

        SearchPartitionPlanner.Plan plan() {
            return plan;
        }

        /**
         * The builds of the valid indexes the gate left out, among the selection and the leaf's required set, as {@code 32/200} (or
         * {@code unrecorded}), each with its count: why a collection that has an index reads as having none. Empty when none was left out.
         */
        private java.util.SortedMap<String, Integer> gatedBuilds() {
            java.util.SortedMap<String, Integer> out = new java.util.TreeMap<>();
            java.util.Set<Long> ids = new java.util.LinkedHashSet<>();
            selection.forEach(s -> ids.add(s.id()));
            pci.requiredSet(model, tenant).ifPresent(r -> ids.addAll(r.collectionIds()));
            for (long id : ids) {
                if (id >= 0 && pci.gatedOutById(model, tenant, id)) {
                    out.merge(pci.describeById(model, tenant, id), 1, Integer::sum);
                }
            }
            return out;
        }
    }

    private static final int KIND_OK = 0;
    private static final int KIND_TIMEOUT = 1;
    private static final int KIND_EXHAUSTED = 2;

    /**
     * Run {@code plan}'s arms and merge them: the page, best first.
     *
     * @param workers          arms of this request in flight at once
     * @param searchBoundMs    the per-statement search bound, the figure a typed timeout reports
     * @param fanoutBudgetMs   the aggregate wall budget of the arms, counted from now
     */
    static List<PgVectorRepository.Candidate> run(String tenant, int nResults, List<String> collections, SearchPartitionPlanner.Plan plan, int workers,
                    long requestDeadlineNanos, long fanoutBudgetMs, int searchBoundMs, ArmStatement statement) {
        final List<SearchPartitionPlanner.Arm> arms = plan.arms();
        final int n = arms.size();
        final String route = "partitioned:" + n;
        final long fanoutDeadlineNanos = System.nanoTime() + fanoutBudgetMs * 1_000_000L;
        final Route armRoute = SearchPartitionSettings.allArmsExact() ? Route.EXACT : null;
        final PgVectorRepository.ArmRun[] runs = new PgVectorRepository.ArmRun[n];
        final int[] kind = new int[n];
        final boolean[] done = new boolean[n];
        final Throwable[] cause = new Throwable[n];
        final AtomicReference<Throwable> other = new AtomicReference<>();
        final AtomicReference<Throwable> stop = new AtomicReference<>();
        final Merge merge = new Merge(nResults);

        ArmWorkerLoop.run(Math.max(1, Math.min(workers, n)), n, fanoutDeadlineNanos, stop, slot -> {
            SearchPartitionPlanner.Arm arm = arms.get(slot);
            PgVectorRepository.ArmRun run = new PgVectorRepository.ArmRun();
            runs[slot] = run;
            Route r = armRoute != null ? armRoute : arm.forceHnsw() ? Route.HNSW : Route.ROUTER;
            try {
                merge.offer(statement.run(arm, r, run, requestDeadlineNanos, fanoutDeadlineNanos));
                done[slot] = true;
            } catch (Throwable t) {
                kind[slot] = settle(t, run, other);
                cause[slot] = t;
                stop.compareAndSet(null, t);
            }
        });

        // The per-arm phase lines and the summary go out on every outcome (Technical Design, ArmPhases): the failures are the searches an
        // operator reads them for. An arm that never launched (a failure stopped the loop, or the budget ran out first) has no phases.
        int wide = 0;
        for (int i = 0; i < n; i++) {
            PgVectorRepository.ArmPhases ph = runs[i] == null ? null : runs[i].phases;
            if (ph == null) {
                continue;
            }
            if (arms.get(i).hasValidPci() && ph.walkedWide) {
                wide++;
            }
            log.info("event=search_partition_arm collection={} exact={} walked_wide={} route={} permit_wait_ms={} setup_ms={} probe_ms={} "
                + "statement_ms={} outcome={}", arms.get(i).collection(), ph.exact, ph.walkedWide, ph.route, ph.permitWaitNanos / 1_000_000L,
                ph.setupNanos / 1_000_000L, ph.probeNanos / 1_000_000L, ph.statementNanos / 1_000_000L, outcome(done[i], kind[i], cause[i]));
        }
        Throwable failed = other.get();
        List<String> timedOut = new ArrayList<>();
        List<String> unfinished = new ArrayList<>();
        Throwable timeoutCause = null;
        Throwable exhaustedCause = null;
        PgVectorRepository.ArmRun exhaustedRun = null;
        for (int i = 0; i < n; i++) {
            if (kind[i] == KIND_TIMEOUT) {
                timedOut.add(arms.get(i).collection());
                timeoutCause = timeoutCause == null ? cause[i] : timeoutCause;
            }
            if (!done[i]) {
                unfinished.add(arms.get(i).collection());
                if (kind[i] == KIND_EXHAUSTED && exhaustedCause == null) {
                    exhaustedCause = cause[i];
                    exhaustedRun = runs[i];
                }
            }
        }
        boolean failedSearch = failed != null || !unfinished.isEmpty();
        log.info("event=search_partitioned p={} l={} o={} arms={} outcome={}", plan.pci(), wide, plan.outside(), n, failedSearch ? "error" : "ok");
        if (failed != null) {
            log.warn("event=search_partition_failed arms={} cause=\"{}\"", n, failed.toString());
            throw SearchFanoutFailures.of(failed);
        }
        if (!timedOut.isEmpty()) {
            log.warn("event=search_partition_failed arms={} reason=search_statement_timeout collections={}", n, String.join(",", timedOut));
            throw new SearchStatementTimeoutException(tenant, nResults, searchBoundMs, collections, route, timedOut, timeoutCause);
        }
        if (!unfinished.isEmpty()) {
            SearchFanoutExhaustedException.Cut cut = cutOf(exhaustedCause, exhaustedRun);
            log.warn("event=search_partition_failed arms={} reason=search_fanout_exhausted cut={} unfinished={}", n, cut.wire(), unfinished.size());
            throw new SearchFanoutExhaustedException(tenant, nResults, collections.size(), unfinished, route, fanoutBudgetMs, cut,
                exhaustedCause);
        }
        return merge.drain();
    }

    /** The outcome word of an arm's line. */
    private static String outcome(boolean done, int kind, Throwable cause) {
        if (done) {
            return "ok";
        }
        return switch (kind) {
            case KIND_TIMEOUT -> "statement_timeout";
            case KIND_EXHAUSTED -> "fanout_exhausted";
            default -> cause == null ? "unfinished" : "error";
        };
    }

    /**
     * Which budget cut an arm that ended exhausted: the request's (its budget was spent, or its bound cut the statement), else the fan-out's
     * (its budget or the arm-permit wait it bounds, or its bound cut the statement; the default when no arm failed, the loop having
     * stopped launching once the fan-out budget was spent).
     */
    private static SearchFanoutExhaustedException.Cut cutOf(Throwable t, PgVectorRepository.ArmRun run) {
        for (Throwable c = t, last = null; c != null && c != last; last = c, c = c.getCause()) {
            if (c instanceof RequestDeadlineExceededException) {
                return SearchFanoutExhaustedException.Cut.REQUEST_BUDGET;
            }
        }
        if (run != null && run.limiter == PgVectorRepository.Limiter.REQUEST && "57014".equals(PgVectorRepository.firstSqlState(t))) {
            return SearchFanoutExhaustedException.Cut.REQUEST_BUDGET;
        }
        return SearchFanoutExhaustedException.Cut.FANOUT_BUDGET;
    }

    /**
     * What an arm's failure is. A statement the arm's own SEARCH bound cut is a timeout; a spent fan-out budget, a spent request budget or
     * a statement cut by either budget's bound is exhaustion; anything else is the request's failure ({@code other}).
     */
    private static int settle(Throwable t, PgVectorRepository.ArmRun run, AtomicReference<Throwable> other) {
        for (Throwable c = t, last = null; c != null && c != last; last = c, c = c.getCause()) {
            if (c instanceof PgVectorRepository.FanoutBudgetSpentException || c instanceof RequestDeadlineExceededException) {
                return KIND_EXHAUSTED;
            }
        }
        if ("57014".equals(PgVectorRepository.firstSqlState(t))) {
            return run.limiter == PgVectorRepository.Limiter.SEARCH ? KIND_TIMEOUT : KIND_EXHAUSTED;
        }
        other.compareAndSet(null, t);
        return KIND_OK;
    }

    /** The best {@code limit} candidates of every arm, in a heap with the worst on top. */
    private static final class Merge {
        private final int limit;
        private final PriorityQueue<PgVectorRepository.Candidate> heap;

        Merge(int limit) {
            this.limit = limit;
            this.heap = new PriorityQueue<>(PgVectorRepository.MERGE_ORDER.reversed());
        }

        synchronized void offer(List<PgVectorRepository.Candidate> rows) {
            for (PgVectorRepository.Candidate c : rows) {
                if (heap.size() < limit) {
                    heap.add(c);
                } else if (PgVectorRepository.MERGE_ORDER.compare(c, heap.peek()) < 0) {
                    heap.poll();
                    heap.add(c);
                }
            }
        }

        synchronized List<PgVectorRepository.Candidate> drain() {
            List<PgVectorRepository.Candidate> out = new ArrayList<>(heap);
            out.sort(PgVectorRepository.MERGE_ORDER);
            return out;
        }
    }
}
