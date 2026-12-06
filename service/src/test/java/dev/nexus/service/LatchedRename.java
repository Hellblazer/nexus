// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.RenameReadiness.Missing;
import dev.nexus.service.db.CollectionOneRowRename;
import dev.nexus.service.db.RenameGuard;
import org.jooq.DSLContext;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2): what a repository-level test needs for a collection rename now that the name path is retired. The only
 * rename that runs is the one-row rename, and it runs only past the gate 3 latch, so a test that renames builds its repository with {@link #guard()}
 * (readiness complete, the real one-row catalog rename) and brings its store to the latched state with {@link #latch} (the name-key drop move as far as
 * a unit store needs it: every foreign key keyed on a registry name or a chunk's collection name dropped, then the latch row). The one-row rename keeps
 * the registry row's id, writes no tombstone for the old label, and rewrites no child row: a test that asserts any of those on the old behaviour is
 * asserting the retired name path.
 */
public final class LatchedRename {

    private LatchedRename() {
    }

    /** An enforcing guard whose readiness is complete, with the production one-row catalog rename (its own latched gate). */
    public static RenameGuard guard() {
        return new RenameGuard(() -> Missing.NONE, new CollectionOneRowRename(() -> true));
    }

    /** Brings {@code su}'s store to the latched state a one-row rename needs. Idempotent. Superuser context. */
    public static void latch(DSLContext su) {
        latch(su, false);
    }

    /**
     * The latched state with the manifest's name key onto the chunk, {@code fk_catalog_chunks_chunk}, left in place. The name-key drop move
     * ({@code NameKeyDropMove}) drops only the keys onto the registry; this key stays until P4.1, and the engine's collection delete and
     * {@code purge_trash} defer it by name ({@code SET CONSTRAINTS nexus.fk_catalog_chunks_chunk DEFERRED}), which raises when it is gone. A test that
     * deletes a collection from a latched store latches with this form.
     */
    public static void latchKeepingTheManifestChunkKey(DSLContext su) {
        latch(su, true);
    }

    private static void latch(DSLContext su, boolean keepManifestChunkKey) {
        RegistryRenameSupport.dropForeignKeysOntoTheRegistry(su);
        for (var key : CHUNKS.getKeys()) {
            if (!key.getFields().contains(CHUNKS.COLLECTION)) continue;
            for (var fk : key.getReferences()) {
                if (keepManifestChunkKey && MANIFEST_CHUNK_KEY.equals(fk.getName())) continue;
                su.alterTable(fk.getTable()).dropConstraintIfExists(fk.getName()).execute();
            }
        }
        if (CompletionCheck.readLatch(su, CompletionCheck.GATE3).isEmpty()) {
            CompletionCheck.insertLatch(su, CompletionCheck.GATE3, "test-engine", false);
        }
    }

    private static final String MANIFEST_CHUNK_KEY = "fk_catalog_chunks_chunk";
}
