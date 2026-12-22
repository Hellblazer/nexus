// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * The {@code maintenance} object of {@code GET /v1/status} {@code per_collection_indexes.this_engine} (RDR-230
 * Technical Design 7, bead nexus-4lnn1.1.5), as the reconciler holds it: values in memory, so the route runs no catalog
 * query (RDR-227's rule). The canary half is the canary's latest results; the REINDEX half is this engine's own counts
 * (Phase 2, nexus-4lnn1.1.10): on or off, the index in flight, when the last finished, how many.
 *
 * <p><b>Who may read what.</b> {@code GET /v1/status} is unauthenticated, so by Sam's rulings of 2026-10-19 and
 * 2026-11-06 it renders the counts of {@link Canary} and nothing else: no {@code pci_} name and no per-index list. The
 * entries ({@link Canary#indexes()}) are rendered only by the operator-only {@code GET /v1/admin/chunks-leaves}, as its
 * {@code canary_indexes} key ({@link Entry#wire()}). An entry is keyed by the opaque {@code pci_<24 hex>} name and has no
 * field that carries a collection, a tenant or a leaf name; the log lines carry those for operators.
 *
 * <p><b>Order and cap.</b> {@link #MAX_ENTRIES} entries: red first, then unmeasured (an index nobody could measure is
 * more worth a look than a green one), then green; newest {@code measured_at} first within a state, then index name.
 * The counts cover every result, not only the entries listed.
 *
 * @param reindex       {@code on} or {@code off}: REINDEX and the post-delete VACUUM are enabled
 * @param reindexing    the index being reindexed on the holder, or null. Held as the index name for the operator-only
 *                      views; the unauthenticated {@code GET /v1/status} must not render it (see {@code StatusHandler})
 * @param lastReindexAt when this engine last finished a reindex, or null
 * @param reindexes     reindexes this engine has finished since boot
 * @param canary        the canary's counts and entries
 */
public record PciMaintenanceStatus(String reindex, String reindexing, Instant lastReindexAt, int reindexes,
                                   int unanchored, Canary canary) {

    /** The most entries the list carries. */
    public static final int MAX_ENTRIES = 64;

    /**
     * @param green      indexes whose latest result on this engine is green
     * @param red        indexes whose latest result is red (a held index is among them: its canary state is still red, so
     *                   a client that reads only {@code red} still sees it)
     * @param unmeasured indexes whose latest result is unmeasured
     * @param held       red indexes whose anchor holds {@code red_unfixed} after a remedy ran (nexus-enew7 step 3): a remedy ran
     *                   and could not lift them. Counted over every entry, never above {@code red}: only a red entry has a held view
     * @param lastRunAt  the latest {@code measuredAt} of any result, or null when this engine has none
     * @param indexes    at most {@link #MAX_ENTRIES} entries, in the order above
     */
    public record Canary(int green, int red, int unmeasured, int held, Instant lastRunAt, List<Entry> indexes) { }

    /**
     * The held view of an index whose anchor holds {@code red_unfixed} (nexus-enew7 step 3; Sam, 2026-12-12: "show it as its own
     * state"): a remedy ran and could not lift the index. Operator-only, like the rest of the entry.
     *
     * @param at     when the index was held
     * @param remedy {@code rebuild}, {@code exact_route} or {@code unknown} (never {@code none}: that is a plain red): what ran (see
     *               {@link PciCatalog.RedUnfixed#remedyRan})
     * @param recall the canary's mean recall of the re-measure that held it, or null when the hold did not record one
     * @param reason why no remedy cured it ({@code rebuild_exhausted m=16 ef_construction=400}), or null when the hold records none
     */
    public record Held(Instant at, String remedy, Double recall, String reason) {
        /**
         * The held view of a hold, or null when there is none or no remedy ran: a hold with remedy {@code none} (step 1's, or a
         * REINDEX with no remedy in force) is a plain red, and under a remedy the engine runs the remedy at the next red REINDEX.
         */
        static Held of(PciCatalog.RedUnfixed red) {
            if (red == null || PciCatalog.RedUnfixed.REMEDY_NONE.equals(red.remedyRan())) {
                return null;
            }
            return new Held(red.at(), red.remedyRan(), red.recall(), red.reason());
        }

        Map<String, Object> wire() {
            var m = new LinkedHashMap<String, Object>();
            m.put("held", true);
            m.put("remedy", remedy);
            m.put("recall", decimal(recall, 4));
            m.put("at", at == null ? null : at.truncatedTo(ChronoUnit.SECONDS).toString());
            m.put("reason", reason);
            return m;
        }
    }

    /**
     * One index's latest canary result.
     *
     * @param index           the opaque {@code pci_<24 hex>} name
     * @param state           {@code green}, {@code red} or {@code unmeasured}
     * @param reason          for an unmeasured entry only: {@code no_queries}, {@code index_not_used} or {@code error}
     * @param queries         the distinct ring queries the run had (an unmeasured entry carries it too)
     * @param minRecall       null unless measured
     * @param meanRecall      null unless measured
     * @param top1Misses      queries with a top-1 miss; 0 unless measured
     * @param trigger         {@code after_build}, {@code vacuum}, {@code daily} or {@code after_reindex}
     * @param measuredAt      when the run ended
     * @param anchor          {@code built} or {@code adopted}, or null when the index carries no anchor this engine can
     *                        read
     * @param sizeRatio       bytes per row at the last row count over bytes per row at the anchor (a coherent pair: after
     *                        ingest that needed no recount the size is newer than the count); null for an adopted index (it is judged
     *                        against the install's reference, which Phase 2 builds), without a reading, or at zero rows
     * @param deletesSinceBuild {@code max(0, anchor.rows + written_since - rows_now) / rows_now}, the estimate of RDR-230
     *                        Technical Design 3; null without a reading or at zero rows
     * @param redAfterReindex the last red-canary REINDEX of the index re-measured red, and neither a later green run nor a
     *                        day has passed (a green run clears the flag; the 24 hour floor on the next red-canary
     *                        REINDEX stands either way; operator-only; never on the
     *                        unauthenticated status route)
     * @param held            the index reads red now and its anchor holds {@code red_unfixed} after a remedy ran (nexus-enew7
     *                        step 3: a remedy ran and could not lift it); null otherwise, a hold with remedy {@code none} included. Its {@code state} stays {@code red}: the 0.99 line is
     *                        unchanged, and the held view says why no remedy is in flight (operator-only)
     */
    public record Entry(String index, String state, String reason, int queries, Double minRecall, Double meanRecall,
                        int top1Misses, String trigger, Instant measuredAt, String anchor, Double sizeRatio,
                        Double deletesSinceBuild, boolean redAfterReindex, Held held) {

        /** An index that is not red is never held: a leftover {@code red_unfixed} on a green or unmeasured index is cleared on a later reconcile. */
        public Entry {
            if (!"red".equals(state)) {
                held = null;
            }
        }

        /** An entry that is not held. */
        public Entry(String index, String state, String reason, int queries, Double minRecall, Double meanRecall,
                     int top1Misses, String trigger, Instant measuredAt, String anchor, Double sizeRatio,
                     Double deletesSinceBuild, boolean redAfterReindex) {
            this(index, state, reason, queries, minRecall, meanRecall, top1Misses, trigger, measuredAt, anchor,
                sizeRatio, deletesSinceBuild, redAfterReindex, null);
        }

        /** An entry that is not {@code red_after_reindex}. */
        public Entry(String index, String state, String reason, int queries, Double minRecall, Double meanRecall,
                     int top1Misses, String trigger, Instant measuredAt, String anchor, Double sizeRatio,
                     Double deletesSinceBuild) {
            this(index, state, reason, queries, minRecall, meanRecall, top1Misses, trigger, measuredAt, anchor,
                sizeRatio, deletesSinceBuild, false);
        }

        /**
         * The entry as the {@code canary_indexes} element of {@code GET /v1/admin/chunks-leaves}: the fourteen keys in
         * the order of this record's components ({@code red_unfixed} is null unless the index is held). Times are whole seconds; recall is rounded to three places (the {@code red_unfixed} one to four, because a recall that is held is near the 0.99 line), the size
         * ratio to two and the delete fraction to three, as plain decimals; a value that is not finite is null.
         */
        public Map<String, Object> wire() {
            var m = new LinkedHashMap<String, Object>();
            m.put("index", index);
            m.put("state", state);
            m.put("reason", reason);
            m.put("queries", queries);
            m.put("min_recall", decimal(minRecall, 3));
            m.put("mean_recall", decimal(meanRecall, 3));
            m.put("top1_misses", top1Misses);
            m.put("trigger", trigger);
            m.put("measured_at", measuredAt == null ? null : measuredAt.truncatedTo(ChronoUnit.SECONDS).toString());
            m.put("anchor", anchor);
            m.put("size_ratio", decimal(sizeRatio, 2));
            m.put("deletes_since_build", decimal(deletesSinceBuild, 3));
            m.put("red_after_reindex", redAfterReindex);
            m.put("red_unfixed", held == null ? null : held.wire());
            return m;
        }
    }

    /** A number at {@code scale} places, or null for null, NaN or an infinity. */
    private static BigDecimal decimal(Double value, int scale) {
        if (value == null || value.isNaN() || value.isInfinite()) {
            return null;
        }
        return BigDecimal.valueOf(value).setScale(scale, RoundingMode.HALF_UP);
    }

    /** The canary half over {@code entries} (any order, any number), the reindex half off. */
    public static PciMaintenanceStatus phase1(List<Entry> entries) {
        return of(entries, false, null, null, 0, 0);
    }

    /**
     * The status over {@code entries} with the REINDEX half as this engine holds it.
     *
     * @param reindexOn      whether REINDEX and the post-delete VACUUM are enabled ({@code NX_SEARCH_PCI} and
     *                       {@code NX_SEARCH_PCI_REINDEX})
     * @param reindexing     the index in flight, or null
     * @param lastReindexAt  when this engine last finished a REINDEX, or null
     * @param reindexes      REINDEXes this engine has finished since boot
     * @param unanchored     leaf indexes whose size rule is inactive for want of an install reference
     */
    public static PciMaintenanceStatus of(List<Entry> entries, boolean reindexOn, String reindexing,
                                          Instant lastReindexAt, int reindexes, int unanchored) {
        int green = 0;
        int red = 0;
        int unmeasured = 0;
        int held = 0;
        Instant lastRun = null;
        for (Entry e : entries) {
            if (e.held() != null) {
                held++;
            }
            switch (e.state()) {
                case "green" -> green++;
                case "red" -> red++;
                default -> unmeasured++;
            }
            if (e.measuredAt() != null && (lastRun == null || e.measuredAt().isAfter(lastRun))) {
                lastRun = e.measuredAt();
            }
        }
        List<Entry> shown = entries.stream().sorted(ORDER).limit(MAX_ENTRIES).toList();
        return new PciMaintenanceStatus(reindexOn ? "on" : "off", reindexing, lastReindexAt, reindexes,
            unanchored, new Canary(green, red, unmeasured, held, lastRun, shown));
    }

    private static int rank(String state) {
        return switch (state) {
            case "red" -> 0;
            case "unmeasured" -> 1;
            default -> 2;
        };
    }

    private static final Comparator<Entry> ORDER = Comparator
        .comparingInt((Entry e) -> rank(e.state()))
        .thenComparing(Entry::measuredAt, Comparator.nullsLast(Comparator.reverseOrder()))
        .thenComparing(Entry::index);

    /**
     * One canary result as an entry.
     *
     * @param reading     what the reconciler last read of this index (its anchor, bytes, and the row counts), or null
     * @param sweepOrigin the origin of the anchor the router's set holds for the index, used when there is no reading
     * @param redAfterReindex whether the index's last red-canary REINDEX re-measured red and neither a green run nor a day
     *                    has passed since
     */
    static Entry entry(PciCanary.Result r, PciReconciler.IndexReading reading, Optional<String> sweepOrigin) {
        return entry(r, reading, sweepOrigin, false);
    }

    /** As above for an index whose last red-canary REINDEX may have re-measured red. */
    static Entry entry(PciCanary.Result r, PciReconciler.IndexReading reading, Optional<String> sweepOrigin,
                       boolean redAfterReindex) {
        String origin = reading != null ? reading.anchor().origin() : sweepOrigin.orElse(null);
        // The word is an operator-writable comment; only the two the engine writes are published.
        String anchor = PciCatalog.ORIGIN_BUILT.equals(origin) || PciCatalog.ORIGIN_ADOPTED.equals(origin) ? origin : null;
        return new Entry(r.target().index(), r.state().wire(), r.reason(), r.queries(), r.minRecall(), r.meanRecall(),
            r.top1Misses(), r.trigger(), r.at(), anchor, sizeRatio(anchor, reading), deletesSinceBuild(reading),
            redAfterReindex, reading == null ? null : Held.of(reading.anchor().redUnfixed()));
    }

    private static Double sizeRatio(String anchor, PciReconciler.IndexReading reading) {
        if (reading == null || !PciCatalog.ORIGIN_BUILT.equals(anchor)) {
            return null;
        }
        PciCatalog.Anchor a = reading.anchor();
        if (reading.rows() <= 0 || a.rows() <= 0 || a.bytes() <= 0) {
            return null;
        }
        // The size and the row count as of the last COUNT: the fresh size over a stale count would overstate it.
        return ((double) reading.countedBytes() / reading.rows()) / ((double) a.bytes() / a.rows());
    }

    private static Double deletesSinceBuild(PciReconciler.IndexReading reading) {
        if (reading == null || reading.rows() <= 0) {
            return null;
        }
        long deleted = Math.max(0, reading.anchor().rows() + reading.writtenSince() - reading.rows());
        return (double) deleted / reading.rows();
    }
}
