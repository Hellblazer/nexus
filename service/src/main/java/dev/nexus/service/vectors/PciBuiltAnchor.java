// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciBuilderSession.DdlOutcome;
import dev.nexus.service.vectors.PciCatalog.Index;
import dev.nexus.service.vectors.PciCatalog.Leaf;
import dev.nexus.service.vectors.PciReconcilePlanner.Build;
import dev.nexus.service.vectors.PciReconciler.IndexReading;
import org.jooq.exception.DataAccessException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;

/**
 * The anchor write of a built or REINDEXed index, apart from {@link PciReconciler} (which is at its size cap). Moved whole, no behaviour change
 * (nexus-zzbtl): the reconciler's {@code writeAnchor} delegates here.
 */
final class PciBuiltAnchor {

    private static final Logger log = LoggerFactory.getLogger(PciReconciler.class);

    private final PciAnchorLedger ledger;
    private final Clock clock;
    private final Duration countTimeout;
    private final PciReconciler.TenantBinder tenantBinder;
    private final Runnable refreshSweep;

    PciBuiltAnchor(PciAnchorLedger ledger, Clock clock, Duration countTimeout, PciReconciler.TenantBinder tenantBinder,
                   Runnable refreshSweep) {
        this.ledger = ledger;
        this.clock = clock;
        this.countTimeout = countTimeout;
        this.tenantBinder = tenantBinder;
        this.refreshSweep = refreshSweep;
    }

    /**
     * The anchor write of {@link PciReconciler#anchorAfterBuild}, for a built index (after a build) or a REINDEXed one
     * ({@code afterReindex}; {@link PciReindexPhase}). After a build a failure leaves the index with no anchor and the
     * next pass adopts it; after a REINDEX the old anchor is still there, so nothing adopts it, and the phase retries the
     * write at the start of the next pass and does not judge the index in between.
     *
     * @return whether the anchor was written
     */
    boolean write(PciBuilderSession.Pass pass, Leaf leaf, int dim, Build build, boolean afterReindex) {
        if (build.collection() == null && !build.byId()) {   // a leaf's own HNSW index (P2.3): its own anchor, the same retry
            return PciLeafIndexReads.anchorAfterReindex(pass, leaf, build.name(), clock, countTimeout);
        }
        String next = afterReindex ? "the next pass retries it" : "the next pass adopts it";
        Instant builtAt = clock.instant();
        Index index = build.byId() ? Index.byId(build.name(), true, build.collectionId(), null)
            : new Index(build.name(), true, build.collection());
        PciAnchorReads.Figures figures;
        try {
            figures = pass.transaction(tx -> PciLeafCounting.begin(tx, leaf, countTimeout, tenantBinder)
                ? PciAnchorReads.figures(tx, leaf, dim, build, PciReconciler.SIZE_LOCK_TIMEOUT) : null);
        } catch (DataAccessException e) {
            log.warn("event=pci_anchor_not_written origin=built index={} leaf={} reason=count_failed sqlstate={} "
                + "detail=\"the index stands; {}\"", build.name(), PciReconciler.leafId(leaf), e.sqlState(), next);
            return false;
        }
        if (figures == null) {
            log.warn("event=pci_anchor_not_written origin=built index={} leaf={} reason=count_skipped "
                + "detail=\"the tenant did not bind or the index is gone; {} if it exists\"", build.name(),
                PciReconciler.leafId(leaf), next);
            return false;
        }
        PciCatalog.Anchor previous = afterReindex ? ledger.anchor(leaf, build.name()) : null;   // nexus-enew7: the remedy's marks carry across
        PciCatalog.Anchor fresh = new PciCatalog.Anchor(builtAt, figures.rows(), figures.bytes(), PciCatalog.ORIGIN_BUILT);
        // nexus-w47y6.1: a build records the pair the built index has (read in the counting transaction, so a CREATE INDEX IF NOT EXISTS
        // that found an old index records its own pair), through the rule adoption uses; a REINDEX keeps the index's own reloptions, and the
        // previous anchor's (if any) are carried instead.
        // A REINDEX with no earlier anchor to carry from reads the pair from the index (its reloptions are unchanged), as a build does, so the
        // record of the build survives.
        var written = pass.write(leaf, index, afterReindex && previous != null
            ? ledger.carry(previous, fresh) : PciRedRemedy.stamped(fresh, PciRedRemedy.recordable(figures.build())));
        DdlOutcome outcome = written.outcome();
        if (outcome == DdlOutcome.DONE) {
            ledger.put(PciReconciler.leafId(leaf), build.name(), new IndexReading(written.anchor(), figures.bytes(), figures.rows(), 0, builtAt));
            log.info("event=pci_anchor_written origin=built index={} leaf={} rows={} bytes={}", build.name(),
                PciReconciler.leafId(leaf), figures.rows(), figures.bytes());
            ledger.carryRoute(pass, leaf, index, previous, figures.rows());
            refreshSweep.run();
            return true;
        }
        log.info("event=pci_anchor_not_written origin=built index={} leaf={} outcome={} detail=\"{}\"", build.name(),
            PciReconciler.leafId(leaf), outcome, next);
        return false;
    }
}
