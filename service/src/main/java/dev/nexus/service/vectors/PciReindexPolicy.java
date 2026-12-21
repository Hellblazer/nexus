// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.List;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalLong;

/**
 * The REINDEX triggers' thresholds and bounds in one place (RDR-230 Technical Design 3 and 8; Open Question 4: the
 * numbers are tuned from the {@code event=pci_canary} log and changed by an engine cut, so changing one is a change to
 * this file and no other). Nothing here reads configuration.
 *
 * <p>The values are the ones Sam confirmed on 2026-11-14 (T2 {@code nexus_rdr/230-thresholds-2026-11-14}, ask
 * {@code rdr230-thresholds}, nexus-4lnn1.1.9): the drafted values stand, plus a floor on the red-canary trigger
 * ({@link #RED_CANARY_MIN_QUERIES}).
 */
final class PciReindexPolicy {

    private PciReindexPolicy() { }

    /** Size rule for a per-collection index: bytes per row now over bytes per row at the anchor (or the install reference). */
    static final double SIZE_RATIO = 1.4;

    /** Size rule for a leaf's own HNSW index: bytes per row over the install reference for its dimension (P2.3). */
    static final double LEAF_SIZE_RATIO = 1.5;

    /** Deletes since build: {@code max(0, anchor.rows + written_since - rows_now)} as a fraction of {@code rows_now}. */
    static final double DELETES_SINCE_BUILD_FRACTION = 0.25;

    /** Bulk delete: {@code rows_now} fell by at least this fraction since this engine's previous check. */
    static final double BULK_DELETE_FRACTION = 0.10;

    /** The most REINDEX statements one pass runs, one at a time, largest index first. */
    static final int MAX_PER_PASS = 2;

    /** A red-canary REINDEX of one index runs at most once in this long; also how long red_after_reindex holds. */
    static final Duration RED_REINDEX_MIN_INTERVAL = Duration.ofHours(24);

    /**
     * A red result triggers a REINDEX only when the run had at least this many ring queries (Sam, 2026-11-14): a red
     * below it is recorded and shown and triggers nothing. It is the canary's own sample size
     * ({@link PciCanaryPolicy#MAX_QUERIES}), so a run that had ten queries had all it can use.
     */
    static final int RED_CANARY_MIN_QUERIES = PciCanaryPolicy.MAX_QUERIES;

    /** The dimension at which the install reference has a built-in value when no anchor says otherwise. */
    static final int FALLBACK_DIMENSION = 1024;

    /**
     * Bytes per row of a fresh build at {@link #FALLBACK_DIMENSION}: 8.2 KB, the 8 KB page each element takes at that
     * dimension (RDR-227 A3, measured on fresh builds).
     */
    static final double FALLBACK_BYTES_PER_ROW = 8_200.0;

    /**
     * The install reference for {@code dimension}: the median bytes per row over the anchors in
     * {@code anchorsAtDimension} whose origin is {@code built} (an adopted anchor is a snapshot of an index of unknown
     * age, not a build figure) and that the remedy did not rebuild (an index rebuilt at stronger parameters is bigger per row at
     * some dimensions, and is not the build the reference stands for; a new build, nexus-w47y6.1, counts: its bytes per row at ef_construction 200 are
     * taken to be a legacy build's (one 8 KiB page per element at 1024 dimensions, measured at m=16 only), which was measured at 1024 dimensions only, and the median over a mix of the two moves with the mix). The caller passes the anchors of this install's indexes at that dimension; an anchor
     * with no rows or no bytes carries no ratio and is skipped. With none left, {@link #FALLBACK_BYTES_PER_ROW} at
     * {@link #FALLBACK_DIMENSION}, and empty at any other dimension (the rule that needs it is then inactive).
     *
     * @param dimension          the embedding dimension the anchors belong to
     * @param anchorsAtDimension anchors of indexes at that dimension, any origin
     */
    static OptionalDouble installReference(int dimension, Collection<PciCatalog.Anchor> anchorsAtDimension) {
        List<Double> perRow = new ArrayList<>();
        for (PciCatalog.Anchor a : anchorsAtDimension) {
            // A graph the remedy rebuilt at other parameters (nexus-enew7) is not a build's size.
            if (PciCatalog.ORIGIN_BUILT.equals(a.origin()) && a.rows() > 0 && a.bytes() > 0 && !PciRedRemedy.remedied(a)) {
                perRow.add((double) a.bytes() / a.rows());
            }
        }
        if (perRow.isEmpty()) {
            return dimension == FALLBACK_DIMENSION ? OptionalDouble.of(FALLBACK_BYTES_PER_ROW) : OptionalDouble.empty();
        }
        Collections.sort(perRow);
        int n = perRow.size();
        double median = n % 2 == 1 ? perRow.get(n / 2) : (perRow.get(n / 2 - 1) + perRow.get(n / 2)) / 2.0;
        return OptionalDouble.of(median);
    }

    /**
     * What the trigger rules read of one valid, parsed per-collection index (RDR-230 Technical Design 3).
     *
     * @param name           the index name
     * @param collection     the collection it serves
     * @param dimension      the embedding dimension of its leaf
     * @param anchor         the anchor on the index
     * @param bytes          {@code pg_relation_size} now
     * @param rows           the collection's uncapped row count now
     * @param writtenSince   rows written after {@code anchor.builtAt()}
     * @param previousRows   the row count at this engine's previous check of the index; empty after a boot or a change
     *                       of holder
     * @param bulkPending    a bulk delete was seen on an earlier pass and its REINDEX has not run yet
     * @param canary         the canary's latest state for the index on this engine, or null when it has none
     * @param canaryQueries  the distinct ring queries that result had
     * @param lastRedReindexAt when the last red-canary REINDEX of the index finished, or null
     * @param backedOff      the index's REINDEX is in its failure backoff
     * @param reference      the install reference (bytes per row) for the index's dimension, for an adopted anchor
     * @param redQueries     {@link PciQueryRing#queryIds} of the queries that read red in the canary's latest run when it
     *                       was red, or null: what a {@code red_unfixed} in the anchor is compared with
     * @param canaryReason   {@link PciCanary.Result#reason} of the canary's latest result (set for an unmeasured one), or null.
     *                       {@code index_not_used} covers two causes, told apart by {@code canaryDetail}; any other reason is
     *                       an unmeasured index for a cause that is not the planner's
     * @param canaryDetail   {@link PciCanary.Result#detail} of that result, or null: {@link PciCanary#ROUTED_EXACT} when the router
     *                       sent the statement exact (the index is healthy and was not walked), otherwise for
     *                       {@code index_not_used} the plan's top node, which is the planner skipping the index
     */
    record Candidate(String name, String collection, int dimension, PciCatalog.Anchor anchor, long bytes, long rows,
                     long writtenSince, OptionalLong previousRows, boolean bulkPending, PciCanary.State canary,
                     int canaryQueries, Instant lastRedReindexAt, boolean backedOff, OptionalDouble reference,
                     java.util.List<String> redQueries, String canaryReason, String canaryDetail) {
        Candidate(String name, String collection, int dimension, PciCatalog.Anchor anchor, long bytes, long rows,
                  long writtenSince, OptionalLong previousRows, boolean bulkPending, PciCanary.State canary,
                  int canaryQueries, Instant lastRedReindexAt, boolean backedOff, OptionalDouble reference,
                  java.util.List<String> redQueries, String canaryReason) {
            this(name, collection, dimension, anchor, bytes, rows, writtenSince, previousRows, bulkPending, canary,
                canaryQueries, lastRedReindexAt, backedOff, reference, redQueries, canaryReason, null);
        }

        Candidate(String name, String collection, int dimension, PciCatalog.Anchor anchor, long bytes, long rows,
                  long writtenSince, OptionalLong previousRows, boolean bulkPending, PciCanary.State canary,
                  int canaryQueries, Instant lastRedReindexAt, boolean backedOff, OptionalDouble reference,
                  java.util.List<String> redQueries) {
            this(name, collection, dimension, anchor, bytes, rows, writtenSince, previousRows, bulkPending, canary,
                canaryQueries, lastRedReindexAt, backedOff, reference, redQueries, null, null);
        }

        Candidate(String name, String collection, int dimension, PciCatalog.Anchor anchor, long bytes, long rows,
                  long writtenSince, OptionalLong previousRows, boolean bulkPending, PciCanary.State canary,
                  int canaryQueries, Instant lastRedReindexAt, boolean backedOff, OptionalDouble reference) {
            this(name, collection, dimension, anchor, bytes, rows, writtenSince, previousRows, bulkPending, canary,
                canaryQueries, lastRedReindexAt, backedOff, reference, null, null, null);
        }
    }

    /**
     * The trigger that fires for {@code c} at {@code now}, if any; a pure function of its arguments. When several fire
     * the label is the first of: bulk delete (its VACUUM must not be lost), red canary, rebuild rollback, deletes since
     * build, size.
     * An index with no rows has nothing to rebuild, and a backed-off one waits for its retry time, whatever the rules say.
     */
    static Optional<PciReconcilePlanner.Trigger> trigger(Candidate c, Instant now) {
        if (c.backedOff() || c.rows() <= 0) {
            return Optional.empty();
        }
        if (bulkDelete(c)) {
            return Optional.of(PciReconcilePlanner.Trigger.BULK_DELETE);
        }
        if (redCanary(c, now)) {
            return Optional.of(PciReconcilePlanner.Trigger.RED_CANARY);
        }
        if (rollbackOwed(c, now)) {
            return Optional.of(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK);
        }
        if (deletesSinceBuild(c)) {
            return Optional.of(PciReconcilePlanner.Trigger.DELETES_SINCE_BUILD);
        }
        if (size(c)) {
            return Optional.of(PciReconcilePlanner.Trigger.SIZE);
        }
        return Optional.empty();
    }

    /** {@code rows_now} fell by at least {@link #BULK_DELETE_FRACTION} since the previous check, or one is owed. */
    private static boolean bulkDelete(Candidate c) {
        return c.bulkPending() || bulkFall(c.previousRows(), c.rows());
    }

    /** Whether {@code rows} is at least {@link #BULK_DELETE_FRACTION} below the previous check's count (none: false). */
    static boolean bulkFall(OptionalLong previousRows, long rows) {
        if (previousRows.isEmpty() || previousRows.getAsLong() <= 0) {
            return false;
        }
        long previous = previousRows.getAsLong();
        return (double) (previous - rows) / previous >= BULK_DELETE_FRACTION;
    }

    /**
     * Red on at least {@link #RED_CANARY_MIN_QUERIES} queries, and not within a day of this index's last REINDEX or
     * build. The engine's memory of its last red-canary REINDEX ({@code lastRedReindexAt}) is lost on a restart or a change
     * of holder, so the day is also read from the anchor, which a REINDEX rewrites and which survives both: a persistent
     * red is not rebuilt on every restart. (An index built or adopted less than a day ago waits the same day.)
     */
    private static boolean redCanary(Candidate c, Instant now) {
        if (c.canary() != PciCanary.State.RED || c.canaryQueries() < RED_CANARY_MIN_QUERIES) {
            return false;
        }
        if (now.isBefore(c.anchor().builtAt().plus(RED_REINDEX_MIN_INTERVAL))) {
            return false;
        }
        // A red that a REINDEX did not cure is not rebuilt again while the index and the red queries are the same ones:
        // the anchor says so, so a restart or a change of holder keeps it.
        if (redUnfixedHolds(c.anchor(), c.redQueries(), c.rows())) {
            return false;
        }
        return c.lastRedReindexAt() == null
            || !now.isBefore(c.lastRedReindexAt().plus(RED_REINDEX_MIN_INTERVAL));
    }

    /**
     * The remedy's rebuild stands (the anchor records a {@code build} above a build's own pairs, {@link PciRedRemedy#remedied}: the
     * policy's pair, or one an earlier policy rebuilt at and a rollback that did not land left) and the canary reads the index unused
     * ({@code unmeasured index_not_used}): the rollback the remedy ran after that rebuild did not land (a lock timeout, a lost
     * connection, an ended pass, or the engine restarted between the two), so every search over the collection scans. The
     * rollback is tried again, under the red-canary trigger's own limits: a day since the anchor's {@code built_at} and since the
     * engine's last red-canary attempt on this index, which {@link PciReindexPhase} resets on every attempt, whether it lands or not.
     * No hold is read: a failed rollback may have written none (an ended pass writes nothing), and one it wrote does not matter. An
     * index with an {@code exact_route} is unmeasured for that reason, not this one, and neither is one the router sends exact
     * under {@code NX_SEARCH_EXACT_MAX_ROWS} (the canary reads {@code index_not_used} with detail {@code routed_exact}): its
     * rebuilt graph is healthy and only unwalked, and a rollback would throw it away.
     */
    static boolean rollbackOwed(Candidate c, Instant now) {
        PciRedRemedyPolicy.Choice choice = PciRedRemedyPolicy.current();
        if (choice.remedy() != PciRedRemedyPolicy.Remedy.REBUILD || c.canary() != PciCanary.State.UNMEASURED
            || !PciCanary.INDEX_NOT_USED.equals(c.canaryReason()) || PciCanary.ROUTED_EXACT.equals(c.canaryDetail())
            || c.anchor().exactRoute() != null
            || !PciRedRemedy.remedied(c.anchor())
            || PciRedRemedy.rollbackPair(c.anchor()).equals(c.anchor().buildParams())) {   // an adopted index at its own pair: nothing to restore
            return false;
        }
        if (now.isBefore(c.anchor().builtAt().plus(RED_REINDEX_MIN_INTERVAL))) {
            return false;
        }
        return c.lastRedReindexAt() == null || !now.isBefore(c.lastRedReindexAt().plus(RED_REINDEX_MIN_INTERVAL));
    }

    /** The collection's rows have grown by this fraction since a {@code red_unfixed} was recorded, and it no longer holds. */
    static final int RED_UNFIXED_GROWTH_PERCENT = 10;

    /**
     * Whether the anchor's {@code red_unfixed} still holds, so the red-canary trigger skips the index: the index has the
     * relfilenode the field names (which the anchor's own relfilenode is kept equal to by the rebuild check), every query
     * that reads red in the canary's latest run ({@code redQueries}, never empty) is among the ones the field lists, and
     * the collection's rows have not grown by {@value #RED_UNFIXED_GROWTH_PERCENT}% or more since. The window of the
     * newest ten queries moves with every new search, so the red set can shrink (the oldest red query left it) while the
     * graph is the same: that keeps the hold. A red query the field does not list is a new cause and lifts it, except under
     * the reason {@link PciRedRemedy#ROLLED_BACK}: that hold says the planner does not use the remedy's index at this size, which
     * a new red query does not change, so only growth (or a rebuild) lifts it, or a hold at a pair other
     * than the one the REBUILD remedy now targets ({@link #staleRolledBack}).
     * Growth is read from {@code rows}, the uncapped count the deletes rule also divides by ({@code PciReconciler}'s
     * reading: retaken at least every 24 h, and sooner on a delete, an update or a size that could change a verdict),
     * against the count recorded at the red. A rebuild, a new red query or that growth lifts it; a green run clears it.
     */
    static boolean redUnfixedHolds(PciCatalog.Anchor anchor, java.util.List<String> redQueries, long rows) {
        PciCatalog.RedUnfixed red = anchor.redUnfixed();
        if (remedyDue(anchor, red)) {
            return false;
        }
        return red != null && anchor.relfilenode() != null && anchor.relfilenode() == red.relfilenode()
            && redQueries != null && !redQueries.isEmpty()
            && (red.queries().containsAll(redQueries) || plannerSkipsRemedy(red))
            && !staleHold(anchor, red)
            && rows * 100 < red.rows() * (100 + RED_UNFIXED_GROWTH_PERCENT);
    }

    /** The hold records that the remedy's rebuild was unused by the planner and rolled back: a fact about the size, not the queries. */
    private static boolean plannerSkipsRemedy(PciCatalog.RedUnfixed red) {
        return red.reason() != null && red.reason().startsWith(PciRedRemedy.ROLLED_BACK);
    }

    /**
     * A hold names a pair, and the REBUILD remedy would now try another for this index ({@link PciRedRemedy#rebuildTarget}: the stronger of the
     * anchor's build and the policy's on each number): an engine cut moved the pair after the hold was written, so the hold says nothing about
     * the new one and does not hold. The remedy runs once more, and its outcome writes a new hold. Two reasons name a pair: a rollback's
     * ({@code rebuild_unused_rolled_back m=<M> ef_construction=<E>}, the pair the planner skipped, stale when it is not the target) and
     * {@code rebuild_exhausted m=<M> ef_construction=<E>} (the pair the index stood at, stale whenever the remedy has a pair to build for it,
     * as an anchor of the released engine's 16/200 has: 16/400). Where the remedy has none ({@code rebuildTarget} is null: the index is at the
     * target or records an {@code m} above the policy's) no hold is stale. The {@code _unmeasured} variant records the pair it restored, not the
     * one it tried, a {@code rebuild_unused_rollback_} reason is {@link #rollbackOwed}'s, and a reason that does not parse keeps the rule above
     * ({@link PciRedRemedy#triedPair}). The lift is read by the red-canary trigger, so the retry runs at the next red-canary pass after
     * the 24 hour floor, and only if the canary still reads red.
     */
    private static boolean staleHold(PciCatalog.Anchor anchor, PciCatalog.RedUnfixed red) {
        PciRedRemedyPolicy.Choice choice = PciRedRemedyPolicy.current();
        if (choice.remedy() != PciRedRemedyPolicy.Remedy.REBUILD) {
            return false;
        }
        PciCatalog.BuildParams target = PciRedRemedy.rebuildTarget(anchor.buildParams(), choice);
        if (target == null) {
            return false;
        }
        var tried = PciRedRemedy.triedPair(red.reason());
        return tried.isPresent() ? !tried.get().equals(target) : PciRedRemedy.exhaustedPair(red.reason()).isPresent();
    }

    /**
     * A remedy is configured ({@link PciRedRemedyPolicy}) and the index's {@code red_unfixed} predates it: the anchor records no
     * remedy outcome (no rebuild's {@code build}, no {@code exact_route}, no reason). The hold lifts until the remedy records an outcome (a reason, a build or a route), and the 24 hour floor still gates retries, so the red-canary
     * REINDEX the remedy runs inside can happen; the remedy's own outcome, written by that run, holds it again. With no remedy
     * configured this is false and the hold is what it always was.
     */
    private static boolean remedyDue(PciCatalog.Anchor anchor, PciCatalog.RedUnfixed red) {
        return red != null && PciRedRemedyPolicy.current().remedy() != PciRedRemedyPolicy.Remedy.NONE
            && !PciRedRemedy.remedied(anchor) && anchor.exactRoute() == null && red.reason() == null;
    }

    /** {@code max(0, anchor.rows + written_since - rows_now)} is at least {@link #DELETES_SINCE_BUILD_FRACTION} of the rows. */
    private static boolean deletesSinceBuild(Candidate c) {
        long dead = Math.max(0, c.anchor().rows() + c.writtenSince() - c.rows());
        return (double) dead / c.rows() >= DELETES_SINCE_BUILD_FRACTION;
    }

    private static boolean size(Candidate c) {
        return c.rows() > 0 && sizeFires(c.anchor(), c.bytes(), c.rows(), c.reference());
    }

    /**
     * Bytes per row is at least {@link #SIZE_RATIO} times the reference: the anchor's own for an index this engine built,
     * the install reference for an adopted one (an adopted anchor is a snapshot of an index of unknown age). With no
     * reference the rule is off. {@code rows <= 0} is never a size.
     *
     * <p>Evaluated with a row count that can only be too small (ingest since the last count), this is an upper bound on
     * the rule: when it is false the true ratio is below the trigger too, so the count need not be retaken
     * ({@code PciReconciler#readAnchors}).
     */
    static boolean sizeFires(PciCatalog.Anchor a, long bytes, long rows, OptionalDouble reference) {
        if (rows <= 0) {
            return false;
        }
        boolean built = PciCatalog.ORIGIN_BUILT.equals(a.origin()) && a.rows() > 0 && a.bytes() > 0;
        OptionalDouble base = built ? OptionalDouble.of((double) a.bytes() / a.rows()) : reference;
        if (base.isEmpty() || base.getAsDouble() <= 0) {
            return false;
        }
        return ((double) bytes / rows) / base.getAsDouble() >= SIZE_RATIO;
    }
}
