// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * The decision of the remedy for an index whose red-canary REINDEX re-measured still red (nexus-enew7 step 2), a pure
 * function; {@link PciReindexPhase} carries it out and {@link PciRedRemedyPolicy} says which remedy is in force.
 */
final class PciRedRemedy {

    private PciRedRemedy() { }

    /**
     * What to do.
     *
     * @param kind     {@link Kind#NONE} (do nothing: today's {@code red_unfixed}), {@link Kind#REBUILD}, {@link Kind#ROUTE} or
     *                 {@link Kind#UNFIXABLE} (nothing can be done, and {@code reason} says why)
     * @param params   the rebuild's parameters, for {@link Kind#REBUILD}
     * @param maxRows  the route's bound, for {@link Kind#ROUTE}
     * @param reason   for {@link Kind#UNFIXABLE}: a short word and its figures, which the anchor's {@code red_unfixed} keeps
     */
    record Decision(Kind kind, PciCatalog.BuildParams params, int maxRows, String reason) {
        enum Kind { NONE, REBUILD, ROUTE, UNFIXABLE }

        static final Decision NONE = new Decision(Kind.NONE, null, 0, null);

        static Decision unfixable(String reason) {
            return new Decision(Kind.UNFIXABLE, null, 0, reason);
        }
    }

    /**
     * @param choice the remedy in force
     * @param anchor the index's anchor after the REINDEX that was re-measured red (its fresh one), or null when the engine
     *               holds none (the fresh anchor is owed): nothing is then judged
     */
    static Decision decide(PciRedRemedyPolicy.Choice choice, PciCatalog.Anchor anchor) {
        return switch (choice.remedy()) {
            case NONE -> Decision.NONE;
            case REBUILD -> {
                if (anchor == null) {
                    yield Decision.unfixable("no_anchor");
                }
                PciCatalog.BuildParams has = anchor.buildParams();
                yield has != null && has.atLeast(choice.rebuildAt())
                    ? Decision.unfixable("rebuild_exhausted m=" + has.m() + " ef_construction=" + has.efConstruction())
                    : new Decision(Decision.Kind.REBUILD, choice.rebuildAt(), 0, null);
            }
            case EXACT_ROUTE -> {
                if (anchor == null) {
                    yield Decision.unfixable("no_anchor");
                }
                yield anchor.rows() > choice.exactMaxRows()
                    ? Decision.unfixable("too_large_for_exact rows=" + anchor.rows() + " max_rows=" + choice.exactMaxRows())
                    : new Decision(Decision.Kind.ROUTE, null, choice.exactMaxRows(), null);
            }
        };
    }
}
