// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.Optional;

/**
 * The search router's reading of the anchor's {@code exact_route} (nexus-enew7, remedy B), apart from
 * {@link PgVectorRepository} so that file does not grow. The router sends a single-collection statement exact when the
 * collection holds at most {@code NX_SEARCH_EXACT_MAX_ROWS} rows; a collection whose index the REINDEX left red, and that the
 * engine recorded with an exact route, is sent exact up to the route's own, larger bound. The row count is the router's own
 * bounded probe, read live, so a collection that grew past the bound goes back to its graph with no write.
 */
final class PciExactRoute {

    private PciExactRoute() { }

    /**
     * The most rows the statement over this collection is sent exact for by the route, or 0 for none: the anchor carries an
     * {@code exact_route} and the index still has the relfilenode the route names (a rebuild ends it).
     */
    static int maxRows(Optional<PciCatalog.Anchor> anchor) {
        if (anchor == null || anchor.isEmpty()) {
            return 0;
        }
        PciCatalog.Anchor a = anchor.get();
        PciCatalog.ExactRoute route = a.exactRoute();
        return route != null && a.relfilenode() != null && a.relfilenode() == route.relfilenode() ? route.maxRows() : 0;
    }
}
