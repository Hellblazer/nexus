// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), Phase B: the drop move that {@link P41DropPass} registers. <b>SKELETON.</b> It carries only the names the Phase B
 * tests need to compile ({@link #LABEL}, {@link #changesetId}); the move's shape (driving table, template, verification, the Phase C
 * {@code on_complete} resource, {@code statement_timeout_ms} 1400) is linda's, written with the real pass. {@link NameKeyDropMove} is the model.
 */
public final class P41DropMove {

    /** The move's label. */
    public static final String LABEL = "rdr229-p41-drop";

    /** The first part of the row's {@code changeset_id}: {@code engine:rdr229-p41-drop:<engine version>}. */
    static final String CHANGESET_ID_PREFIX = "engine:" + LABEL + ":";

    private P41DropMove() { /* static */ }

    /** The {@code changeset_id} of the registered row; a blank version is a wiring defect. */
    public static String changesetId(String engineVersion) {
        if (engineVersion == null || engineVersion.isBlank()) {
            throw new IllegalArgumentException("the P4.1 drop move's changeset_id names the registering engine's version; none was given");
        }
        return CHANGESET_ID_PREFIX + engineVersion;
    }
}
