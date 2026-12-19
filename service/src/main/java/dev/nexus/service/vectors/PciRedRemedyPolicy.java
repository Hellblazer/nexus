// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;

/**
 * What the engine does for an index whose red-canary REINDEX re-measured still red (nexus-enew7 step 2), in one place like
 * {@link PciCanaryPolicy} and {@link PciReindexPolicy}: changing the remedy, or a number it uses, is a change to this file
 * and no other. Nothing here reads configuration.
 *
 * <p><b>The choice point is {@link #REMEDY}.</b> It is {@link Remedy#REBUILD}, set by marlowe under Sam's option 1 of ask
 * {@code canary-remedy-pick} ("bob runs a read-only check; I set the switch from what it shows"), from a read-only production
 * read (T2 {@code conexus/canary-1-87-pci-read-2026-12-06}). Sam did not choose REBUILD; the read measured the canary only at the
 * current (16,64), never under a remedy's settings. The read: the leaf of {@code code__1-87}, about 110,847 rows, sat at (16,64) with
 * ring recall 0.954 at ef 600 and 0.966 at ef 1000 on 10 of the ring's 32 queries (7 red at both, minimum 0.825 and 0.875), where the
 * ring holds served search vectors; recall over the document vectors was 1.0; and exact routing cost 565 ms p50 warm (14.3 s for the cold
 * first query), so {@link Remedy#EXACT_ROUTE} was not chosen. No canary ran at any remedy's settings, because a rebuild is a write.
 * Setting {@link #REMEDY} is the whole change; {@link Remedy#NONE} is the earlier behaviour (the anchor records
 * {@code red_unfixed} and the engine stops rebuilding the index) and stays selectable through
 * {@link #overrideForTests}.
 *
 * <ul>
 *   <li>{@link Remedy#REBUILD}: rebuild at {@link #REBUILD_M} and {@link #REBUILD_EF_CONSTRUCTION}
 *       ({@link PciBuilderSession.Pass#rebuildAt}), record the parameters in the anchor, and re-measure. Green ends it; red
 *       again is held as {@code red_unfixed} with the reason {@code rebuild_exhausted}, visible today only in the engine log
 *       ({@code pci_red_after_reindex} WARN) and in the anchor. Whether the rebuild cures the production ring is unmeasured. When the
 *       re-measure reads {@code unmeasured index_not_used} (the planner does not use the rebuilt graph, which depends on the
 *       pair; the whole-leaf runs also varied with size and dimension, and whether the share of the leaf the partial index covers
 *       matters is not separated, see {@code PciRedRemedyPlannerMeasurementTest}), the index is put back at the anchor's
 *       earlier build or the build's own 16/64 and, unless it then reads green, held with the reason
 *       {@code rebuild_unused_rolled_back}. A green read after the rollback is most likely build variance (a fresh graph at the same
 *       numbers), not the earlier numbers curing it. That hold lifts on the collection's growth (10%) or a rebuild, not on a new red
 *       query, so the remedy is not tried again at the same size; a hold of any other reason also lifts on a new red query. A rollback hold
 *       that names a pair other than the pair the remedy would now try for this index (the stronger of the anchor's build and the policy's
 *       on each number; an engine cut moved the policy's) is stale and does not hold: the remedy is tried once at that pair, at the next
 *       red-canary pass after the 24 hour floor if the canary still reads red ({@link PciReindexPolicy#redUnfixedHolds}). A rollback that cannot run
 *       (a lock timeout, a lost connection, an ended pass) leaves the index unused and unmeasured, so {@link PciReindexPolicy}'s
 *       {@code REBUILD_ROLLBACK} trigger retries it a day later and then once a day per engine run, with no REINDEX first. The retry passes
 *       no prior build (the rebuild's anchor holds none), so it restores 16/64. The trigger fires for any recorded build above the build's own
 *       pair, so an index a failed rollback left at a pair the policy has since left is rolled back too. Its 24 hour floor is in memory, so a restart resets it. Each REINDEX the remedy runs (the rebuild, the rollback) counts in
 *       {@code maintenance.reindexes} and {@code last_reindex_at}.
 *   <li>{@link Remedy#EXACT_ROUTE}: record an {@code exact_route} in the anchor ({@link PciExactRoute}), so the search router
 *       sends a statement over this collection exact up to {@link #EXACT_ROUTE_MAX_ROWS} rows. A collection over that bound
 *       records {@code red_unfixed} with the reason {@code too_large_for_exact}.
 * </ul>
 *
 * <p>A {@code red_unfixed} recorded before a remedy was configured lifts until the remedy records an outcome (a reason, a
 * build or a route) ({@link PciReindexPolicy#redUnfixedHolds}), so the red-canary REINDEX the remedy runs inside can happen; the
 * 24 hour floor still gates retries, and what the remedy then writes holds it again. A rebuild that lost to a lock or
 * a deadlock is not held at all and is tried at the next red-canary REINDEX.
 *
 * <p><b>What the evidence does not say.</b>
 * <ul>
 *   <li>The tests' red comes from a weak build (m 4, ef_construction 8). Production's index was built at the defaults and stayed red
 *       after its REINDEX, so the fixture does not model production's failure. The default-path test runs the rebuild at 16/200 on
 *       8000 rows; the tests of the rollback mechanism pin (32,200) through {@link #overrideForTests}, a pair the planner skips on that
 *       fixture (a rollback to 16/64, which usually reads green there and was red in one of the runs observed; a red read is held, which
 *       the tests accept); the tests that assert a cure rebuild at 16/100.</li>
 *   <li><b>Why 16/200 and not 32/200.</b> {@code PciRedRemedyPlannerMeasurementTest} with the measured index partial over a share of
 *       its leaf: 110,000 rows in a 455,000 row leaf (24%; two runs, which agreed) and 29,000 rows in a 374,000 row leaf (7.8%; one run), 1024
 *       dimensions, synthetic data, the canary's own EXPLAIN check at ef 600. (32,200) reads {@code index_not_used} in both cells; (24,200) reads
 *       it at 24% (one run) and is used at 7.8% (one run); the three m=16 pairs run (16/64, 16/100, 16/200) are used in both (16/100 in one run). The cells differ in target
 *       rows and leaf rows as well as in share, so the share is not separated as the cause, and the mechanism is not measured (that
 *       pgvector's cost model prices a higher m or a larger ef_search above a scan on a partial index is a hypothesis nothing here
 *       checked). At 24% 16/200 read recall min 1.0 and mean 1.0 in both runs against min 0.975 and 0.9625 and mean 0.9972 and 0.9959
 *       at 16/64, where 16/64 was already green: synthetic data, not evidence that 16/200 clears production's off-manifold ring, which
 *       is unmeasured at any pair. It built in 252.9 s and 250.2 s against 157.3 s and 157.1 s for 16/64. (T2 {@code nexus/pci-partial-index-planner-measurement-2026-12-15}.) The rollback
 *       can still fire at a size or share not measured; it is the safety for a pair the planner skips. A rebuild the planner uses
 *       that still reads red is held as {@code rebuild_exhausted}, below.</li>
 *   <li>History, for a pair no longer shipped: planner use at 32/200 with the index over the whole leaf (ef 600, synthetic data): used
 *       at 50,000 rows at 768 and 1024 dimensions and at 110,000 rows at 1024; not used at 20,000 rows at either dimension nor at
 *       110,000 rows at 768. 16/64 is used at all six. These whole-leaf runs did not carry over to the partial index. The 110
 *       thousand row measurement timed {@code CREATE INDEX}, not {@code ALTER INDEX} and {@code REINDEX}, through the test helper,
 *       which sets no {@code maintenance_work_mem}, so the builder's {@code PciBuildMemory} value was not in play.</li>
 *   <li>The 50,000 row bound is extrapolated from 110,000 rows. A routed collection's router probe counts up to the bound plus one
 *       rows on every search (not measured), and its canary reads unmeasured from then on. With {@code NX_SEARCH_EXACT_MAX_ROWS=0} a
 *       routed collection still routes. At 110,000 rows {@link Remedy#EXACT_ROUTE} always ends {@code too_large_for_exact}.</li>
 *   <li>{@link Remedy#REBUILD} costs two builds in the pass: the default REINDEX, then the remedy's; a third when the planner skips the
 *       rebuilt index (the rollback). A held index is judged again on 10% growth, so a growing collection can pay them again. A
 *       {@code rebuild_exhausted} hold (production's likely outcome if 16/200 does not cure its ring) lifts on a new red query as well,
 *       which costs a REINDEX a day at most, not a rebuild: the index is already at the target.</li>
 *   <li>"No size cost" was measured at 1024 dimensions only.</li>
 *   <li>The router's route check compares the anchor's own fields, not the live relfilenode, so a rebuilt index can keep routing
 *       until its anchor is rewritten. The answer stays correct (exact); it is slower than the graph.</li>
 * </ul>
 */
final class PciRedRemedyPolicy {

    private PciRedRemedyPolicy() { }

    enum Remedy { NONE, REBUILD, EXACT_ROUTE }

    /** The choice point: what the engine does for an index the REINDEX left red. */
    static final Remedy REMEDY = Remedy.REBUILD;

    /**
     * The HNSW {@code m} of the rebuild (a build's is {@link PciBuilderSession#BUILD_M}), so the rebuild raises only
     * {@code ef_construction}. The planner used every m=16 pair measured on a partial index (see the class comment) and skipped
     * (32,200) in both cells and (24,200) in one, so 16/200 is the strongest of the three m=16 pairs run (16/64, 16/100, 16/200),
     * not the strongest pair the planner could use. Whether a higher {@code ef_construction} helps production's ring is unmeasured:
     * 16/64 already read green on the synthetic data. 16/200 built in 252.9 s and 250.2 s (two runs) on the 110,000 row partial index against 157.3 s and 157.1 s for
     * 16/64. Over a whole leaf of 110,000 rows at 1024 dimensions (history, {@code PciRedRemedyMeasurementTest}, qwent lab-m) (16,200)
     * built in 168.0 s and no pair cost index size (every pair is 859.4 MiB, one 8 KiB page per element at 1024 dimensions).
     */
    static final int REBUILD_M = 16;

    /** The HNSW {@code ef_construction} of the rebuild (a new build's is {@link PciBuilderSession#NEW_BUILD_EF_CONSTRUCTION}, a legacy one's {@link PciBuilderSession#LEGACY_BUILD_EF_CONSTRUCTION}). */
    static final int REBUILD_EF_CONSTRUCTION = 200;

    /**
     * The most rows a collection can have for its route to be exact. Exact search costs about 8 microseconds a row, measured at
     * 110,000 rows (p50 897.5 ms, p95 1061.7 ms, against 16 to 20 ms for HNSW), so 50,000 rows is about 0.4 s a query
     * (extrapolated, not measured). Above that Remedy A applies: a 110 thousand row collection like the production one is the
     * rebuild's case, not the route's. The bound is below the router's own ceiling ({@link PgSession#SEARCH_EXACT_MAX_ROWS_MAX}).
     * It is a latency-for-correctness trade; the production read measured it at 565 ms p50 for the 110,847 row leaf and marlowe did not ship it.
     */
    static final int EXACT_ROUTE_MAX_ROWS = 50_000;

    /** One choice of remedy with the numbers it uses. */
    record Choice(Remedy remedy, PciCatalog.BuildParams rebuildAt, int exactMaxRows) {
        Choice {
            java.util.Objects.requireNonNull(remedy, "remedy");
            java.util.Objects.requireNonNull(rebuildAt, "rebuildAt");
            if (rebuildAt.atOrBelow(PciRedRemedy.NEW_BUILD) || PciRedRemedy.isBuildPair(rebuildAt)) {
                throw new IllegalArgumentException("a rebuild target must be stronger than the new build's (m "
                    + PciBuilderSession.BUILD_M + ", ef_construction " + PciBuilderSession.NEW_BUILD_EF_CONSTRUCTION + "), got " + rebuildAt);
            }
            if (exactMaxRows < 1 || exactMaxRows > PgSession.SEARCH_EXACT_MAX_ROWS_MAX) {
                throw new IllegalArgumentException("exactMaxRows must be in 1.." + PgSession.SEARCH_EXACT_MAX_ROWS_MAX);
            }
        }

        /** This choice's remedy with the policy's numbers. */
        static Choice of(Remedy remedy) {
            return new Choice(remedy, new PciCatalog.BuildParams(REBUILD_M, REBUILD_EF_CONSTRUCTION), EXACT_ROUTE_MAX_ROWS);
        }
    }

    private static volatile Choice override;

    /** The choice in force: {@link #REMEDY} with the policy's numbers, unless a test has set another. */
    static Choice current() {
        Choice o = override;
        return o != null ? o : Choice.of(REMEDY);
    }

    /** Test pin, in the way of {@code PgSession#overrideEfSearchFloorForTests}; pair with {@link #resetForTests}. */
    static void overrideForTests(Choice choice) {
        override = java.util.Objects.requireNonNull(choice, "choice");
    }

    static void resetForTests() {
        override = null;
    }
}
