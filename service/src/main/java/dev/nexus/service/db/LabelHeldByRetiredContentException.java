// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.List;

/**
 * A label could not be given to a live collection because a RETIRED collection of that label still holds content (RDR-229 P4.1 step 5, nexus-p2m1x.35; ask
 * {@code p41-label-reuse-scope}, option A). From step 5 a tombstone and a live row may share a label, and a client that still holds the retired row's label
 * would then reach the new live row: so a label is reused only once its retired holders are emptied (no chunk, catalog document or topic under their ids).
 * Raised by {@link LabelReuseGuard} in the registering transaction, so nothing is written;
 * {@link dev.nexus.service.http.HttpUtil#sendTypedDbError} answers a typed 409 {@code label_held_by_retired_content}.
 */
public final class LabelHeldByRetiredContentException extends RuntimeException {

    /** The rule a collection import names for a live row it refused for this reason (a row of the batch report), and the {@code reason} of the 409 an upsert, a mint or a single import answers. */
    public static final String REASON = "label_held_by_retired_content";

    private final String label;
    private final List<Long> retiredCollectionIds;
    private final String contentTable;

    public LabelHeldByRetiredContentException(String label, List<Long> retiredCollectionIds, String contentTable) {
        super("the label '" + label + "' is held by a retired collection that still has content (" + contentTable + "); it can be given to a new collection "
            + "once that content is purged or moved out (retired collection ids " + retiredCollectionIds + ")");
        this.label = label;
        this.retiredCollectionIds = List.copyOf(retiredCollectionIds);
        this.contentTable = contentTable;
    }

    /** The label that was refused. */
    public String label() {
        return label;
    }

    /** The registry ids of the retired rows that bear the label. */
    public List<Long> retiredCollectionIds() {
        return retiredCollectionIds;
    }

    /** The first content table found holding a row under one of those ids ({@code chunks}, {@code catalog_documents} or {@code topics}). */
    public String contentTable() {
        return contentTable;
    }
}
