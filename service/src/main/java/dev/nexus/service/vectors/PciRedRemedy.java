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
        new PciCatalog.BuildParams(PciBuilderSession.LEGACY_BUILD_M, PciBuilderSession.LEGACY_BUILD_EF_CONSTRUCTION);

    /** The parameters a new build is made at and records in its anchor (nexus-w47y6.1). */
    static final PciCatalog.BuildParams NEW_BUILD =
        new PciCatalog.BuildParams(PciBuilderSession.NEW_BUILD_M, PciBuilderSession.NEW_BUILD_EF_CONSTRUCTION);

    /**
     * The pairs a build records in an anchor, besides {@link #LEGACY_BUILD} and weaker (which is every index with no field): 16/128, the
     * first new build of nexus-w47y6.1 (never released), and 16/200, the one it ships. 16/200 was also the pair of the remedy before this
     * change, so an anchor of a released engine's remedy reads as a build here (it is no longer owed a rollback, and a red canary raises it
     * to the remedy's pair). Literals, not {@link #NEW_BUILD}, so a later change of {@code NEW_BUILD} adds a row here and never reclassifies the
     * anchors already written as the remedy's. No rebuild target is in it, and none is weaker than any of its rows
     * ({@link #weakerThanABuild}, enforced by {@link PciRedRemedyPolicy.Choice}).
     */
    static final java.util.Set<PciCatalog.BuildParams> BUILT_PAIRS = java.util.Set.of(
        new PciCatalog.BuildParams(16, 128), new PciCatalog.BuildParams(16, 200));

    /**
     * Whether {@code params} is a pair a build recorded, not a remedy's: {@link #LEGACY_BUILD} or weaker, or a row of {@link #BUILT_PAIRS}. A
     * new build records its pair in the anchor (so the anchor is truthful and a rollback restores it), which makes a {@code build} field no
     * longer a mark of the remedy by itself.
     */
    static boolean isBuildPair(PciCatalog.BuildParams params) {
        return params.atOrBelow(LEGACY_BUILD) || BUILT_PAIRS.contains(params);
    }

    /**
     * Whether a rebuild at {@code target} would leave an index weaker than a build made by this engine on either number: weaker on
     * {@code m} or on {@code ef_construction} than {@link #LEGACY_BUILD} or any row of {@link #BUILT_PAIRS}. A remedy that is weaker than the build
     * it replaces is a downgrade the canary cannot see, so no {@link PciRedRemedyPolicy.Choice} may name one.
     */
    static boolean weakerThanABuild(PciCatalog.BuildParams target) {
        if (!target.atLeast(LEGACY_BUILD)) {
            return true;
        }
        for (PciCatalog.BuildParams built : BUILT_PAIRS) {
            if (!target.atLeast(built)) {
                return true;
            }
        }
        return false;
    }

    /**
     * What an adoption or a build's anchor writes as {@code build} for an index whose reloptions read {@code read}: the pair, unless it is
     * the legacy pair or weaker, which is "no field". An operator's 32/200 or 16/100 is recorded as it is, so {@link #decide} judges the index
     * by the pair it has and never rebuilds it at a lower {@code m} (the operator's rebuild job, which the route starts, does rebuild it to 16/200 when asked: RDR-270, nexus-w47y6.19); {@link #priorFor} keeps a rollback from rewriting it.
     */
    static PciCatalog.BuildParams recordable(PciCatalog.BuildParams read) {
        return read == null || read.atOrBelow(LEGACY_BUILD) ? null : read;
    }

    /**
     * The {@code prior_build} an anchor stamped from the index's own reloptions carries: the pair itself when it is not a build's pair,
     * so a rollback restores what the index already had and {@link PciReindexPolicy#rollbackOwed} finds nothing to restore. A build's pair
     * (16/200) needs none.
     */
    static PciCatalog.BuildParams priorFor(PciCatalog.BuildParams recorded) {
        return recorded != null && !isBuildPair(recorded) ? recorded : null;
    }

    /** {@code anchor} with {@code recorded} (from {@link #recordable}) as its {@code build} and the {@link #priorFor} pair as its {@code prior_build}. */
    static PciCatalog.Anchor stamped(PciCatalog.Anchor anchor, PciCatalog.BuildParams recorded) {
        return anchor.withBuildParams(recorded).withPriorBuild(priorFor(recorded));
    }

    /** What a rollback of this anchor's index restores: its {@code prior_build}, or the legacy pair when it holds none. */
    static PciCatalog.BuildParams rollbackPair(PciCatalog.Anchor anchor) {
        return anchor.priorBuild() != null ? anchor.priorBuild() : LEGACY_BUILD;
    }

    /**
     * The pair the REBUILD remedy would build for an index whose anchor records {@code has} ({@code null}: the legacy pair), or {@code null}
     * when there is none: the index is already at the policy's pair or above it on both numbers, or it records an {@code m} above the policy's.
     * The remedy never lowers an index's {@code m}, and it never raises it either: an index at 32/200, an operator's or an earlier engine's,
     * is held {@code rebuild_exhausted}, as the released engine does.
     */
    static PciCatalog.BuildParams rebuildTarget(PciCatalog.BuildParams has, PciRedRemedyPolicy.Choice choice) {
        if (has != null && has.m() > choice.rebuildAt().m()) {
            return null;
        }
        PciCatalog.BuildParams target = (has == null ? LEGACY_BUILD : has).max(choice.rebuildAt());
        return target.equals(has) ? null : target;
    }

    private static final Pattern EXHAUSTED_REASON = Pattern.compile("rebuild_exhausted m=(\\d{1,9}) ef_construction=(\\d{1,9})");

    /** The pair a {@code rebuild_exhausted} hold names, or empty for any other reason. */
    static Optional<PciCatalog.BuildParams> exhaustedPair(String reason) {
        if (reason == null) {
            return Optional.empty();
        }
        var m = EXHAUSTED_REASON.matcher(reason);
        if (!m.matches()) {
            return Optional.empty();
        }
        try {
            return Optional.of(new PciCatalog.BuildParams(Integer.parseInt(m.group(1)), Integer.parseInt(m.group(2))));
        } catch (IllegalArgumentException e) {
            return Optional.empty();
        }
    }

    /**
     * Whether the anchor records a {@code build} that is not a build's own pair ({@link #isBuildPair}): the remedy's rebuild, an earlier
     * engine's, or an operator's index adopted at its own pair. A new build's anchor records {@link #NEW_BUILD} and is not remedied, so it is
     * owed no rollback and still gets its first remedy when its canary reads red.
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
                PciCatalog.BuildParams target = rebuildTarget(has, choice);
                PciCatalog.BuildParams at = has == null ? LEGACY_BUILD : has;
                yield target == null
                    ? Decision.unfixable("rebuild_exhausted m=" + at.m() + " ef_construction=" + at.efConstruction())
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
