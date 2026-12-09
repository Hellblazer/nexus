// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_EXPIRE_CLIENT_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_EXPIRE_QUARANTINE;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.RegistryRenameSupport;
import dev.nexus.service.db.Chash;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A5, D2 (nexus-p2m1x.35): the four quarantine-expiry functions as the drop move's REAL {@code on_complete} leaves them
 * ({@code reaper_expire_quarantine}, {@code reaper_expire_client_quarantine}, {@code gc_expire_quarantine}, {@code gc_expire_quarantine_bounded}),
 * called with an origin label that a tombstone and a live row share. After step 5 a label can name two rows; the functions resolve the label to find the
 * origin's id, which decides whose manifest protects a quarantined chunk and whose id a row's tag must carry. They resolve it live first, so it is the live
 * holder's.
 *
 * <p>The tombstone is the older, physically FIRST row of the label, so a resolve with no order (the first row a plpgsql {@code SELECT INTO} finds) takes
 * it: the live holder's manifest row then protects nothing, and a row tagged with the live holder's id matches no origin.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class A5ReaperFunctionsPostDropIntegrationTest {

    private static final String TENANT = "a5rf-tenant";
    private static final String MODEL = "minilm-l6-v2-384";
    private static final String OLD = "2020-01-01T00:00:00Z";
    private static final String CUTOFF = "2999-01-01T00:00:00Z";
    private static final String OWNER_TAG = "origin_collection";
    private static final String ID_TAG = "origin_collection_id";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private String label;
    private long liveId;
    private String engineQuarantine;
    private String clientQuarantine;
    private String gcQuarantine;
    private String gcBoundedQuarantine;

    private static String hex(String s) {
        return Chash.ofText("a5rf " + s).toHex();
    }

    @BeforeAll
    void bootDropAndShareTheLabel() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);

        // from the latch the functions match a row by the origin's id (before it, by the label's text, where a shared label cannot be told apart)
        if (CompletionCheck.readLatch(ctx, CompletionCheck.GATE3).isEmpty()) {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
        }
        assertThat(CompletionCheck.readLatch(ctx, CompletionCheck.GATE3)).as("non-vacuity: gate 3 is latched").isPresent();
        // pre-drop, with every name column still there: two registrations (the tombstone-to-be first), the quarantine collections and the chunks
        label = "knowledge__a5rf__" + MODEL + "__v1";
        String live = "knowledge__a5rflive__" + MODEL + "__v1";
        engineQuarantine = "quarantine-knowledge__a5rfeq__" + MODEL + "__v1";
        clientQuarantine = "quarantine-knowledge__a5rfcq__" + MODEL + "__v1";
        gcQuarantine = "quarantine-knowledge__a5rfgq__" + MODEL + "__v1";
        gcBoundedQuarantine = "quarantine-knowledge__a5rfbq__" + MODEL + "__v1";
        for (String c : List.of(label, live, engineQuarantine, clientQuarantine, gcQuarantine, gcBoundedQuarantine)) {
            PgContainerHelper.insertCollection(ctx, TENANT, c);
        }
        liveId = idOf(live);
        String engineChunk = hex("engine"), clientChunk = hex("client"), gcChunk = hex("gc"), boundedChunk = hex("bounded");
        // the live holder's manifest names the engine's and the client's chunks, so they are protected from the expiry
        PgContainerHelper.insertChunks(ctx, TENANT, live, List.of(engineChunk, clientChunk), List.of("e", "c"),
            List.of(new float[384], new float[384]), List.of(Map.<String, Object>of(), Map.<String, Object>of()));
        PgContainerHelper.ownChunks(ctx, TENANT, live, engineChunk, clientChunk);
        PgContainerHelper.insertChunks(ctx, TENANT, engineQuarantine, List.of(engineChunk), List.of("e"), List.of(new float[384]),
            List.of(Map.<String, Object>of(OWNER_TAG, label, ID_TAG, liveId, "quarantined_by", "engine-reaper",
                "quarantined_at", OLD, "reaper_quarantined_at", OLD)));
        PgContainerHelper.insertChunks(ctx, TENANT, clientQuarantine, List.of(clientChunk), List.of("c"), List.of(new float[384]),
            List.of(Map.<String, Object>of(OWNER_TAG, label, ID_TAG, liveId, "quarantined_at", OLD)));
        // the gc functions take rows tagged with the origin's id; nothing of the origin names them
        PgContainerHelper.insertChunks(ctx, TENANT, gcQuarantine, List.of(gcChunk), List.of("g"), List.of(new float[384]),
            List.of(Map.<String, Object>of(OWNER_TAG, label, ID_TAG, liveId, "quarantined_at", OLD)));
        PgContainerHelper.insertChunks(ctx, TENANT, gcBoundedQuarantine, List.of(boundedChunk), List.of("b"), List.of(new float[384]),
            List.of(Map.<String, Object>of(OWNER_TAG, label, ID_TAG, liveId, "quarantined_at", OLD)));

        su.setAutoCommit(false);
        try {
            P41RealDrop.apply(su);
            su.commit();
        } catch (Exception e) {
            su.rollback();
            throw e;
        } finally {
            su.setAutoCommit(true);
        }
        assertThat(dev.nexus.service.PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the real on_complete ran").isFalse();

        // after the drop: the registry's name keys go (what step 5 swaps for the id key), the older row retires, and the newer takes the label
        RegistryRenameSupport.dropForeignKeysOntoTheRegistry(ctx);
        for (String key : List.of("catalog_collections_pk", "catalog_collections_tenant_name_model_uq")) {
            ctx.alterTable(DSL.table(DSL.name("nexus", "catalog_collections"))).dropConstraintIfExists(DSL.name(key)).execute();
        }
        long tomb = idOf(label);
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "retired-" + tomb)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, tomb)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tomb)).execute();
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, label)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(liveId)).execute();
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT), CATALOG_COLLECTIONS.NAME.eq(label)))
            .as("non-vacuity: the label is shared by a tombstone and the live holder").isEqualTo(2);
        assertThat(tomb).as("the tombstone is the older row").isLessThan(liveId);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    private long idOf(String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    @Test
    void reaperExpireQuarantineProtectsAChunkTheLiveHoldersManifestNames() {
        var r = ctx.selectFrom(REAPER_EXPIRE_QUARANTINE.call(TENANT, engineQuarantine, label, CUTOFF, 10)).fetchOne();

        assertThat(r.get(REAPER_EXPIRE_QUARANTINE.EXPIRED)).as("the live holder's manifest row names the chunk: nothing is deleted").isEqualTo(0L);
        assertThat(r.get(REAPER_EXPIRE_QUARANTINE.PROTECTED_COUNT)).isEqualTo(1L);
    }

    @Test
    void reaperExpireClientQuarantineProtectsAChunkTheLiveHoldersManifestNames() {
        var r = ctx.selectFrom(REAPER_EXPIRE_CLIENT_QUARANTINE.call(TENANT, clientQuarantine, label, CUTOFF, 10)).fetchOne();

        assertThat(r.get(REAPER_EXPIRE_CLIENT_QUARANTINE.EXPIRED)).as("the live holder's manifest row names the chunk: nothing is deleted").isEqualTo(0L);
        assertThat(r.get(REAPER_EXPIRE_CLIENT_QUARANTINE.PROTECTED_COUNT)).isEqualTo(1L);
    }

    @Test
    void gcExpireQuarantineTakesTheRowsTaggedWithTheLiveHoldersId() {
        var r = ctx.selectFrom(GC_EXPIRE_QUARANTINE.call(384, TENANT, gcQuarantine, label, CUTOFF, 1.0, 1000, true)).fetchOne();

        assertThat(r.get(GC_EXPIRE_QUARANTINE.EXPIRED)).as("the row's origin id is the live holder's, which the label resolves to").isEqualTo(1L);
    }

    @Test
    void gcExpireQuarantineBoundedTakesTheRowsTaggedWithTheLiveHoldersId() {
        var r = ctx.selectFrom(GC_EXPIRE_QUARANTINE_BOUNDED.call(384, TENANT, gcBoundedQuarantine, label, CUTOFF, 1.0, 1000, true, 10, false))
            .fetchOne();

        assertThat(r.get(GC_EXPIRE_QUARANTINE_BOUNDED.EXPIRED)).as("the row's origin id is the live holder's, which the label resolves to").isEqualTo(1L);
    }
}
