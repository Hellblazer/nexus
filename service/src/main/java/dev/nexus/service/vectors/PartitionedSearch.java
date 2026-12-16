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
        private final PciIndexSet pci;
        private final String model;
        private final String tenant;
        private final List<SearchPartitionPlanner.Selected> selection;
        private final SearchPartitionDecision decision;
        private volatile SearchPartitionPlanner.Plan plan;

        Divert(PciIndexSet pci, String model, String tenant, CollectionSelector sel, List<String> names, SearchPartitionDecision decision) {
            this.pci = pci;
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
            plan = p;
            decision.decided(p.outcome(), selection.size());
            return p.outcome() == SearchPartitionPlanner.Outcome.PARTITIONED;
        }

        SearchPartitionPlanner.Plan plan() {
            return plan;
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

        Throwable failed = other.get();
        if (failed != null) {
            log.warn("event=search_partition_failed arms={} cause=\"{}\"", n, failed.toString());
            throw SearchFanoutFailures.of(failed);
        }
        List<String> timedOut = new ArrayList<>();
        List<String> unfinished = new ArrayList<>();
        Throwable timeoutCause = null;
        Throwable exhaustedCause = null;
        for (int i = 0; i < n; i++) {
            if (kind[i] == KIND_TIMEOUT) {
                timedOut.add(arms.get(i).collection());
                timeoutCause = timeoutCause == null ? cause[i] : timeoutCause;
            }
            if (!done[i]) {
                unfinished.add(arms.get(i).collection());
                if (kind[i] == KIND_EXHAUSTED && exhaustedCause == null) {
                    exhaustedCause = cause[i];
                }
            }
        }
        if (!timedOut.isEmpty()) {
            log.warn("event=search_partition_failed arms={} reason=search_statement_timeout collections={}", n, String.join(",", timedOut));
            throw new SearchStatementTimeoutException(tenant, nResults, searchBoundMs, collections, route, timedOut, timeoutCause);
        }
        if (!unfinished.isEmpty()) {
            log.warn("event=search_partition_failed arms={} reason=search_fanout_exhausted unfinished={}", n, unfinished.size());
            throw new SearchFanoutExhaustedException(tenant, nResults, collections.size(), unfinished, route, fanoutBudgetMs,
                exhaustedCause);
        }
        int wide = 0;
        for (int i = 0; i < n; i++) {
            PgVectorRepository.ArmPhases ph = runs[i].phases;
            if (arms.get(i).hasValidPci() && ph.walkedWide) {
                wide++;
            }
            log.debug("event=search_partition_arm collection={} exact={} walked_wide={} route={} statement_ms={}", arms.get(i).collection(),
                ph.exact, ph.walkedWide, ph.route, ph.statementNanos / 1_000_000L);
        }
        log.info("event=search_partitioned p={} l={} o={} arms={}", plan.pci(), wide, plan.outside(), n);
        return merge.drain();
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
