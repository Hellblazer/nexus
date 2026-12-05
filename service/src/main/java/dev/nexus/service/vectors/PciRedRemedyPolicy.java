// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;

/**
 * What the engine does for an index whose red-canary REINDEX re-measured still red (nexus-enew7 step 2), in one place like
 * {@link PciCanaryPolicy} and {@link PciReindexPolicy}: changing the remedy, or a number it uses, is a change to this file
 * and no other. Nothing here reads configuration.
 *
 * <p><b>The choice point is {@link #REMEDY}.</b> It is {@link Remedy#NONE}, today's behaviour: the anchor records
 * {@code red_unfixed} and the engine stops rebuilding the index. A production read of the canary's per-query recall on
 * {@code pci_aaa60129} (the step 1 diagnosis lines) says which of the other two ships; setting {@link #REMEDY} is the whole
 * change.
 *
 * <ul>
 *   <li>{@link Remedy#REBUILD}: rebuild once at {@link #REBUILD_M} and {@link #REBUILD_EF_CONSTRUCTION}
 *       ({@link PciBuilderSession.Pass#rebuildAt}), record the parameters in the anchor, and re-measure. Green ends it; red
 *       again records {@code red_unfixed} with the reason {@code rebuild_exhausted}.
 *   <li>{@link Remedy#EXACT_ROUTE}: record an {@code exact_route} in the anchor ({@link PciExactRoute}), so the search router
 *       sends a statement over this collection exact up to {@link #EXACT_ROUTE_MAX_ROWS} rows. A collection over that bound
 *       records {@code red_unfixed} with the reason {@code too_large_for_exact}.
 * </ul>
 */
final class PciRedRemedyPolicy {

    private PciRedRemedyPolicy() { }

    enum Remedy { NONE, REBUILD, EXACT_ROUTE }

    /** The choice point: what the engine does for an index the REINDEX left red. */
    static final Remedy REMEDY = Remedy.NONE;

    /**
     * The HNSW {@code m} of the rebuild (the build's is {@link PciBuilderSession#BUILD_M}). Measured, 110,000 rows at 1024
     * dimensions, ef 600, seed 7 ({@code PciRedRemedyMeasurementTest}, qwent lab-m): the planner uses the (32,200) index (canary
     * green, mean recall 1.0); recall@100 1.0000 against 0.9968 at (16,64); p50 16.2 ms against 19.7 ms; no size cost, every pair
     * is 859.4 MiB (one 8 KiB page per element at 1024 dimensions); build 285.9 s against 103.4 s, 2.8 times today's, once. A higher
     * {@code m} is the knob that most improves connectivity for queries off the document manifold, which is what the production
     * red shows. The measured cheaper alternative is (16,200): 168.0 s, recall 1.0000. The synthetic data reads green even at the
     * defaults, so this measures cost and planner use, not efficacy on the production query ring.
     */
    static final int REBUILD_M = 32;

    /** The HNSW {@code ef_construction} of the rebuild (the build's is {@link PciBuilderSession#BUILD_EF_CONSTRUCTION}). */
    static final int REBUILD_EF_CONSTRUCTION = 200;

    /**
     * The most rows a collection can have for its route to be exact. Exact search costs about 8 microseconds a row, measured at
     * 110,000 rows (p50 897.5 ms, p95 1061.7 ms, against 16 to 20 ms for HNSW), so 50,000 rows is about 0.4 s a query
     * (extrapolated, not measured). Above that Remedy A applies: a 110 thousand row collection like the production one is the
     * rebuild's case, not the route's. The bound is below the router's own ceiling ({@link PgSession#SEARCH_EXACT_MAX_ROWS_MAX}).
     * It is a latency-for-correctness trade, and the production read and Sam decide whether the remedy ships.
     */
    static final int EXACT_ROUTE_MAX_ROWS = 50_000;

    /** One choice of remedy with the numbers it uses. */
    record Choice(Remedy remedy, PciCatalog.BuildParams rebuildAt, int exactMaxRows) {
        Choice {
            java.util.Objects.requireNonNull(remedy, "remedy");
            java.util.Objects.requireNonNull(rebuildAt, "rebuildAt");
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
