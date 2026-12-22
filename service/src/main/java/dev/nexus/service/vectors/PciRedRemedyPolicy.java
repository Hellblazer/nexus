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
 *       red-canary pass after the 24 hour floor if the canary still reads red ({@link PciReindexPolicy#redUnfixedHolds}). A {@code rebuild_exhausted} hold stands
 *       on the same terms: it is stale when the remedy has a pair to build for the index now (a released engine's 16/200 anchor has: 16/400). A rollback that cannot run
 *       (a lock timeout, a lost connection, an ended pass) leaves the index unused and unmeasured, so {@link PciReindexPolicy}'s
 *       {@code REBUILD_ROLLBACK} trigger retries it a day later and then once a day per engine run, with no REINDEX first. The retry restores the
 *       anchor's {@code prior_build} (16/64 when it holds none). The trigger fires for any recorded build that is not a build's own pair
 *       ({@link PciRedRemedy#remedied}), so an index a failed rollback left at a pair the policy has since left is rolled back too. Its 24 hour floor is in memory, so a restart resets it. Each REINDEX the remedy runs (the rebuild, the rollback) counts in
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
 *       after its REINDEX, so the fixture does not model production's failure. The default-path test runs the rebuild at the policy's
 *       16/400 on 8000 rows; the tests of the rollback mechanism pin (32,200) through {@link #overrideForTests}, a pair the planner skips on that
 *       fixture (a rollback to the pair the index had, which usually reads green there and was red in one of the runs observed; a red read is held, which
 *       the tests accept); the tests that assert a cure rebuild at a pair they pin.</li>
 *   <li><b>Why 16/400, and what is not measured.</b> A remedy is never weaker than the build it replaces
 *       ({@link PciRedRemedy#weakerThanABuild}, enforced by {@link Choice}), and a build is 16/200 (Sam, 2026-12-21;
 *       {@link PciBuilderSession#NEW_BUILD_M}). The remedy stays at m=16 because the planner used an m=16 partial index wherever it was
 *       measured and skipped a larger m in some cells. 1024 dimensions, ef 600, local PG17 (T2 {@code nexus/astra-pci-split-20261221} and
 *       {@code nexus/astra-pci-reset-20261221}): 16/64 and 16/200 used in 3 of 3 cells (16/128 in the 2 it ran in), 24/200 used in 3 of 6
 *       (skipped at 30,000 rows of a 125,000 row leaf, at 12,000 of 20,000 and at 12,000 of 50,000), 32/200 used in 1 of 3 (the 125,000 row
 *       cell; skipped at 12,000 of 20,000 and at 12,000 of 50,000). At 768 dimensions in the 12,000 of 50,000 cell all four pairs, 16/64
 *       included, got a sequential scan, so that cell says nothing about any pair. A skipped rebuild is rolled back and held
 *       ({@code rebuild_unused_rolled_back}): three builds in one pass and no cure. The 400 is {@code ef_construction} doubled from 200 to sit
 *       above every build pair at m=16, not a measured optimum; it is no term in pgvector's cost estimate (m and ef_search are). The
 *       measurement of 16/64, 16/200 and 16/400 (T2 {@code nexus/pci-16-400-remedy-measurement-2026-12-21}, {@code PciRedRemedyPlannerMeasurementTest}):
 *       30,000 rows in a 125,000 row leaf, in a 50,000 row leaf (1024 dimensions) and in a 50,000 row leaf (768 dimensions), 16/400 used in all
 *       three, recall 1.0000 and no top-1 miss, builds 1.25 to 1.33 times the 16/200 build. Every one of those cells is green at 16/200 as
 *       well, so they show that the planner uses the rebuild and what it costs; <b>whether 16/400 cures a red index is unmeasured, and so is
 *       its cold-read cost</b> (16/200 reads about 18% more blocks on a cold first query than 16/128, T2 {@code nexus/astra-pci-cold-20261221}).
 *       An index already at 16/400 that reads red again is held as {@code rebuild_exhausted} and not rebuilt again.</li>
 *   <li><b>The remedy never changes an index's m.</b> An anchor that records an {@code m} above the policy's (an operator's 32/200 adopted
 *       from its reloptions, or an earlier engine's 32/200 remedy) is held {@code rebuild_exhausted} when its canary reads red, as the
 *       released engine holds it: it is not raised to 32/400 and not rebuilt at a lower m. {@link PciRedRemedy#rebuildTarget}.</li>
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
 *       {@code rebuild_exhausted} hold (production's likely outcome if 16/400 does not cure its ring) lifts on a new red query as well,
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
     * The HNSW {@code m} of the rebuild: a build's ({@link PciBuilderSession#NEW_BUILD_M}), so the remedy is never weaker than the build
     * it replaces and stays at the m the planner used in every measured cell (see the class comment).
     */
    static final int REBUILD_M = 16;

    /** The HNSW {@code ef_construction} of the rebuild, above a build's ({@link PciBuilderSession#NEW_BUILD_EF_CONSTRUCTION}, 200). */
    static final int REBUILD_EF_CONSTRUCTION = 400;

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
            if (PciRedRemedy.isBuildPair(rebuildAt)) {
                throw new IllegalArgumentException("a rebuild target must not be a pair a build records, or weaker than the legacy build (m "
                    + PciBuilderSession.LEGACY_BUILD_M + ", ef_construction " + PciBuilderSession.LEGACY_BUILD_EF_CONSTRUCTION + "), got " + rebuildAt);
            }
            if (exactMaxRows < 1 || exactMaxRows > PgSession.SEARCH_EXACT_MAX_ROWS_MAX) {
                throw new IllegalArgumentException("exactMaxRows must be in 1.." + PgSession.SEARCH_EXACT_MAX_ROWS_MAX);
            }
        }

        /**
         * This choice's remedy with the policy's numbers, which are never weaker than a build's on either number
         * ({@link PciRedRemedy#weakerThanABuild}): a remedy that replaces an index with a weaker graph is a downgrade the canary cannot see.
         * The constructor does not hold tests to that: the 8000 row fixtures use {@code PciRedRemedyFixtureSupport#STRONG}, 16/150, which
         * reads green there and is weaker than a build's 16/200; the shipped choice always comes through here.
         */
        static Choice of(Remedy remedy) {
            var pair = new PciCatalog.BuildParams(REBUILD_M, REBUILD_EF_CONSTRUCTION);
            if (PciRedRemedy.weakerThanABuild(pair)) {
                throw new IllegalArgumentException("the remedy's pair " + pair + " is weaker on m or ef_construction than a build's ("
                    + PciRedRemedy.NEW_BUILD + ", " + PciRedRemedy.BUILT_PAIRS + ")");
            }
            return new Choice(remedy, pair, EXACT_ROUTE_MAX_ROWS);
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
