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
 * (readiness complete, the real one-row catalog rename) and brings its store to the latched state with {@link #latch} (the name-key drop move: every foreign key onto the registry dropped, then the latch row; the chunk name keys stay, as in production until P4.1). The one-row rename keeps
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

    /**
     * Brings {@code su}'s store to the latched state a one-row rename needs: the registry name keys dropped (the name-key drop move, whose
     * {@code on_complete} drops the foreign keys onto {@code catalog_collections}), the foreign keys on the chunks' collection name dropped too, and the
     * latch row written. {@link #latch(DSLContext, boolean) latch(su, false)} is the shape production reaches (the chunk name keys stay until P4.1);
     * the one-argument form is the unit store's shorter way. Idempotent. Superuser context.
     */
    public static void latch(DSLContext su) {
        latch(su, true);
    }

    /**
     * {@link #latch(DSLContext)}, optionally keeping the foreign keys that reference the chunks' name key ({@code fk_catalog_chunks_chunk} and its kin). A
     * real latched install still has them (they stay until P4.1: {@code Rdr229SwapMove} adds the id keys beside them), and {@code CatalogRepository.deleteCollection}
     * names {@code fk_catalog_chunks_chunk}, so a test that deletes a collection after it renamed one latches with {@code dropChunkKeys} false.
     */
    public static void latch(DSLContext su, boolean dropChunkKeys) {
        RegistryRenameSupport.dropForeignKeysOntoTheRegistry(su);
        for (var key : CHUNKS.getKeys()) {
            if (!dropChunkKeys || !key.getFields().contains(CHUNKS.COLLECTION)) continue;
            for (var fk : key.getReferences()) {
                su.alterTable(fk.getTable()).dropConstraintIfExists(fk.getName()).execute();
            }
        }
        if (CompletionCheck.readLatch(su, CompletionCheck.GATE3).isEmpty()) {
            CompletionCheck.insertLatch(su, CompletionCheck.GATE3, "test-engine", false);
        }
        dev.nexus.service.db.RegistryLive.resetForTest();   // a decision cached while the latch row was absent is read again at once, not within the second
    }

    /**
     * Takes the latch row away again and clears the per-database latch decision cache ({@link RegistryLive#resetForTest}), for a class whose OTHER tests
     * need the store as it was before the latch and which latches around one rename test ({@link #latch}, the rename, then this in a finally). The foreign
     * keys {@link #latch} dropped stay dropped: nothing puts them back, and a test that needs them is on its own store. Superuser context.
     */
    public static void unlatch(DSLContext su) {
        su.deleteFrom(org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("nexus", "rdr229_gate_latch"))).execute();
        dev.nexus.service.db.RegistryLive.resetForTest();
    }

    /**
     * Brings {@code su}'s store to the latched state an HTTP route test needs: {@link #latch} plus the id arbiters the latched upserts infer their
     * {@code ON CONFLICT} target from (production latches gate 3 only after they exist). Idempotent. Superuser context.
     */
    public static void latchForService(DSLContext su) {
        latch(su, false);   // the chunk name keys stay, as in production until P4.1 (the merged default of latch(su) drops them: the retired-premise tests' shape)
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
