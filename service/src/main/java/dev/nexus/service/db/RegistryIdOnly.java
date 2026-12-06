// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the writers' name for "does the registry take its successor by {@code superseded_by_id} alone now?", the
 * switch of every writer of {@code catalog_collections.superseded_by} (and of the reads that drive those writes). While the column exists, a writer
 * sets the text and the id (the two-column reads still run); once it is gone, the id alone.
 *
 * <p>It is {@link RegistryLive#writeIdOnly}, the one decision, and nothing else: the {@code superseded_by} column is absent. The latch row and the
 * registry CHECK ({@value RegistryLive#SUPERSEDED_BY_CHECK}) are not the writers' signal: a hand downstep can leave the latch row there and the CHECK
 * gone while the column still stands, and writers that stopped writing the text then would make a new tombstone read as live to the readers that
 * still read it. Readers use {@link RegistryLive#readIdOnly}.
 */
public final class RegistryIdOnly {

    private RegistryIdOnly() { /* static */ }

    /** Whether the registry is written (and these writers' reads are made) by {@code superseded_by_id} alone, in {@code ctx}'s database. */
    public static boolean now(DSLContext ctx) {
        return RegistryLive.writeIdOnly(ctx);
    }
}
