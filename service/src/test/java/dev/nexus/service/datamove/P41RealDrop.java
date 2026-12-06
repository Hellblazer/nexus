// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import java.sql.Connection;
import java.sql.SQLException;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): runs the drop move's REAL {@code on_complete} ({@link P41DropMove#onComplete}) on a connection, so a
 * test in another package gets the schema step 2 leaves from the move itself and not from a copy of it. {@link MoveSql#runOnComplete} and
 * {@code onComplete()} are package-private; this is the one public seam, test-side only.
 */
public final class P41RealDrop {

    private P41RealDrop() { /* static */ }

    /** The store must be the stamped pre-drop store ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}); the recheck refuses otherwise (55P03). */
    public static void apply(Connection su) throws SQLException {
        MoveSql.runOnComplete(su, P41DropMove.onComplete());
    }
}
