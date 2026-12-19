// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.Optional;
import java.util.regex.Pattern;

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

    /** The reason a rollback that landed leaves in {@code red_unfixed}, followed by the numbers the rebuild tried. */
    static final String ROLLED_BACK = "rebuild_unused_rolled_back";

    private static final Pattern ROLLED_BACK_REASON = Pattern.compile(
        Pattern.quote(ROLLED_BACK) + " m=(\\d{1,9}) ef_construction=(\\d{1,9})");

    /** The hold reason of a rollback that landed: {@link #ROLLED_BACK} and the pair the planner skipped. {@link #triedPair} reads it back. */
    static String rolledBackReason(PciCatalog.BuildParams tried) {
        return ROLLED_BACK + " m=" + tried.m() + " ef_construction=" + tried.efConstruction();
    }

    /**
     * The pair a {@link #rolledBackReason} names, or empty for any other reason: the {@code _unmeasured} variant (which records the pair
     * it restored, not the one it tried), a {@link #ROLLBACK_FAILED} reason, a reason that does not match exactly, or a pair pgvector
     * refuses.
     */
    static Optional<PciCatalog.BuildParams> triedPair(String reason) {
        if (reason == null) {
            return Optional.empty();
        }
        var m = ROLLED_BACK_REASON.matcher(reason);
        if (!m.matches()) {
            return Optional.empty();
        }
        try {
            return Optional.of(new PciCatalog.BuildParams(Integer.parseInt(m.group(1)), Integer.parseInt(m.group(2))));
        } catch (IllegalArgumentException e) {
            return Optional.empty();
        }
    }

    /** The reason of a rollback that could not run, followed by the outcome (for example {@code busy}). */
    static final String ROLLBACK_FAILED = "rebuild_unused_rollback_";

    /**
     * The parameters of a build made before nexus-w47y6.1: what an index with no {@code build} in its anchor is taken to have, and
     * what a rollback restores such an index to. Never raised: an existing index is not rewritten to {@link #NEW_BUILD}.
     */
    static final PciCatalog.BuildParams LEGACY_BUILD =
        new PciCatalog.BuildParams(PciBuilderSession.BUILD_M, PciBuilderSession.LEGACY_BUILD_EF_CONSTRUCTION);

    /** The parameters a new build is made at and records in its anchor (nexus-w47y6.1). */
    static final PciCatalog.BuildParams NEW_BUILD =
        new PciCatalog.BuildParams(PciBuilderSession.BUILD_M, PciBuilderSession.NEW_BUILD_EF_CONSTRUCTION);

    /**
     * The pairs a build has ever recorded in an anchor, besides {@link #LEGACY_BUILD} and weaker (which is every index with no field): 16/128,
     * the new build of nexus-w47y6.1. A literal, not {@link #NEW_BUILD}, so a later change of {@code NEW_BUILD} adds a row here and never
     * reclassifies the 16/128 anchors already written as the remedy's. No rebuild target is in it ({@link PciRedRemedyPolicy.Choice}).
     */
    static final java.util.Set<PciCatalog.BuildParams> BUILT_PAIRS =
        java.util.Set.of(new PciCatalog.BuildParams(PciBuilderSession.BUILD_M, 128));

    /**
     * Whether {@code params} is a pair a build recorded, not a remedy's: {@link #LEGACY_BUILD} or weaker, or a row of {@link #BUILT_PAIRS}. A
     * new build records its pair in the anchor (so the anchor is truthful and a rollback restores it), which makes a {@code build} field no
     * longer a mark of the remedy by itself.
     */
    static boolean isBuildPair(PciCatalog.BuildParams params) {
        return params.atOrBelow(LEGACY_BUILD) || BUILT_PAIRS.contains(params);
    }

    /**
     * What an adoption or a build's anchor writes as {@code build} for an index whose reloptions read {@code read}: the pair when it is
     * {@link #NEW_BUILD} (what the engine builds), else {@code null}. Any other pair, stronger or weaker than legacy, is no mark: an operator's
     * 32/64 or 16/100 is not the remedy's, so it is owed no rollback that would rewrite it, and one adopted at the legacy pair is "no field".
     */
    static PciCatalog.BuildParams recordable(PciCatalog.BuildParams read) {
        return NEW_BUILD.equals(read) ? read : null;
    }

    /**
     * Whether the engine's remedy rebuilt the index: its anchor records a {@code build} that is not a build's own pair
     * ({@link #isBuildPair}). A new build's anchor records {@link #NEW_BUILD} and is not remedied, so it is owed no rollback and
     * still gets its first remedy when its canary reads red.
     */
    static boolean remedied(PciCatalog.Anchor anchor) {
        return anchor.buildParams() != null && !isBuildPair(anchor.buildParams());
    }

    /**
     * Whether a failed rebuild says nothing about the index: the statement lost to a lock or a deadlock, or the pass ended. Such a
     * failure is tried again at the next red-canary REINDEX; any other holds the index as {@code red_unfixed}.
     */
    static boolean retryable(PciBuilderSession.DdlOutcome outcome) {
        return switch (outcome) {
            case BUSY, CONNECTION_LOST, INACTIVE, SKIPPED_MIGRATION -> true;
            default -> false;
        };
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
                // Never weaker than what the index already has on either number: a rebuild at the target's m with a lower
                // ef_construction (or the reverse) would make part of the graph worse.
                PciCatalog.BuildParams has = anchor.buildParams();
                PciCatalog.BuildParams target = (has == null ? LEGACY_BUILD : has).max(choice.rebuildAt());
                yield target.equals(has)
                    ? Decision.unfixable("rebuild_exhausted m=" + has.m() + " ef_construction=" + has.efConstruction())
                    : new Decision(Decision.Kind.REBUILD, target, 0, null);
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
