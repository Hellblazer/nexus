// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.RenameReadiness.Missing;
import dev.nexus.service.db.CollectionOneRowRename;
import dev.nexus.service.db.RenameGuard;
import org.jooq.DSLContext;

import javax.sql.DataSource;
import java.io.IOException;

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
        RegistryRenameSupport.dropForeignKeysOntoTheRegistry(su);
        for (var key : CHUNKS.getKeys()) {
            if (!key.getFields().contains(CHUNKS.COLLECTION)) continue;
            for (var fk : key.getReferences()) {
                su.alterTable(fk.getTable()).dropConstraintIfExists(fk.getName()).execute();
            }
        }
        if (CompletionCheck.readLatch(su, CompletionCheck.GATE3).isEmpty()) {
            CompletionCheck.insertLatch(su, CompletionCheck.GATE3, "test-engine", false);
        }
    }

    /**
     * The latched state as production leaves it before P4.1: the registry name keys dropped (the name-key drop move) and the latch row written, with
     * the chunk name keys still in place ({@code fk_catalog_chunks_chunk}, which {@code deleteCollection} defers by name). {@link #latch} drops those
     * too, as the rename tests need; a test that also deletes a collection takes this one. Idempotent. Superuser context.
     */
    public static void latchKeepingChunkKeys(DSLContext su) {
        RegistryRenameSupport.dropForeignKeysOntoTheRegistry(su);
        if (CompletionCheck.readLatch(su, CompletionCheck.GATE3).isEmpty()) {
            CompletionCheck.insertLatch(su, CompletionCheck.GATE3, "test-engine", false);
        }
        CollectionRouteFixture.buildIdArbiters(su);
    }

    /**
     * Brings {@code su}'s store to the latched state an HTTP route test needs: {@link #latch} plus the id arbiters the latched upserts infer their
     * {@code ON CONFLICT} target from (production latches gate 3 only after they exist). Idempotent. Superuser context.
     */
    public static void latchForService(DSLContext su) {
        latch(su);
        CollectionRouteFixture.buildIdArbiters(su);
    }

    /**
     * A service over {@code ds} that reads gate 3 as latched and the rename as ready (the state {@link #latchForService} gives the store), so a
     * rename route runs the one-row rename. The other constructor arguments are the three-argument constructor's defaults.
     */
    static NexusService latchedService(String token, DataSource ds) throws IOException {
        return new NexusService(0, token, ds, null, null, null, null, null, null, System::getenv,
            () -> dev.nexus.service.db.PgSession.startupPciSettings().enabled(), null, null, () -> true, () -> Missing.NONE);
    }

    /**
     * Registers {@code name} the way {@link PgContainerHelper#insertCollection(DSLContext, String, String)} does, then gives a row whose label is no
     * conformant name (its tuple is the name-blind one, content type unknown) an owner of its own. Every such row of a store shares one live tuple, the
     * rows a rename test seeds among them, and the one-row rename keeps the row's tuple and refuses it onto a tuple another live row holds; a real
     * install has none of these (its live-tuple unique index would not let them in).
     */
    public static void seed(DSLContext su, String tenant, String name) {
        PgContainerHelper.insertCollection(su, tenant, name);
        ownTuple(su, tenant, name);
    }

    /** {@link #seed(DSLContext, String, String)} under an explicit embedding model. */
    public static void seed(DSLContext su, String tenant, String name, String model) {
        PgContainerHelper.insertCollection(su, tenant, name, model);
        ownTuple(su, tenant, name);
    }

    private static void ownTuple(DSLContext su, String tenant, String name) {
        su.update(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
            .set(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.OWNER_ID, "own-" + name)
            .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME.eq(name))
            .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.CONTENT_TYPE.eq("unknown")).execute();
    }
}
