// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ChashRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The fixtures the quarantine lifecycle test classes share: the latched store, the tenant and collection names, and the row, registry and audit helpers.
 * Split out of {@code QuarantineCollectionLifecycleTest} to keep it under the test file cap.
 */
abstract class QuarantineLifecycleFixture extends AtomicWriteTestBase {

    static final String DELETE_OP = "collection_delete_quarantine";
    static final String SIBLING_DELETE_OP = "quarantine_collection_delete";
    static final String RETAG_OP = "quarantine_retag";

    PgVectorRepository vectors;
    ChashRepository chashRepo;

    @BeforeAll
    void wire() throws Exception {
        // RDR-229 P4.0 stage B: the store is latched. A rename is the one-row rename (past the latch only), and a quarantine row is its origin's by
        // the origin's registry id, which is what a quarantine move writes (origin_collection_id) and what qrow writes below
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            LatchedRename.latch(DSL.using(su, SQLDialect.POSTGRES), false);   // production shape: the chunk name keys stay until P4.1
        }
        repo = new CatalogRepository(tenantScope, () -> true, LatchedRename.guard());
        vectors = new PgVectorRepository(tenantScope, embedder, embedder, () -> true);
        chashRepo = new ChashRepository(tenantScope, () -> true, LatchedRename.guard());
    }

    // ── fixtures ─────────────────────────────────────────────────────────────

    String newTenant() {
        return "qcl" + seq.incrementAndGet();
    }

    String col(String tag) {
        return "knowledge__" + tag + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
    }

    static String reaperSibling(String origin) {
        return "quarantine-" + origin;
    }

    void register(String tenant, String collection) throws Exception {
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), tenant, collection);
        }
    }

    /**
     * The sibling the client derives from the origin's catalog ROW: {@code quarantine-<content_type>__<row owner>
     * __<model>__<version>}. The fixture registry rows carry no model_version, so the name's own version segment
     * stands in for it, as in {@code QuarantineRestoreIntegrationTest}; the engine matches the sibling by its
     * registered attributes and never builds this name.
     */
    String rowDerivedSibling(String tenant, String origin) throws Exception {
        try (Connection su = pg.createConnection("")) {
            String owner = DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.OWNER_ID)
                .from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(origin)))
                .fetchOne(0, String.class);
            assertThat(owner).as("fixture: the origin has a catalog row").isNotNull();
            String[] seg = origin.split("__");
            return "quarantine-" + seg[0] + "__" + owner + "__" + seg[2] + "__" + seg[3];
        }
    }

    void setOwner(String tenant, String collection, String owner) throws Exception {
        try (Connection su = pg.createConnection("")) {
            int n = DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.OWNER_ID, owner)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(collection)))
                .execute();
            assertThat(n).isEqualTo(1);
        }
    }

    /** One quarantined chunk in {@code sibling}; {@code originTag} null means an untagged row (the reaper's older shape). */
    String qrow(String tenant, String sibling, String seed, String originTag) throws Exception {
        String hex = Chash.ofText(sibling + "/" + seed).toHex();
        var meta = new java.util.LinkedHashMap<String, Object>();
        meta.put("title", seed);
        meta.put("quarantined_at", "2026-09-01T00:00:00Z");
        if (originTag != null) {
            meta.put("origin_collection", originTag);
            // a move writes the origin's registry id beside its label; an origin with no registry row has none to write
            Long originId = registryId(tenant, originTag);
            if (originId != null) meta.put("origin_collection_id", originId);
        }
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, sibling);
            // RDR-225: the vector is as wide as the sibling's registered model (a sibling registered under
            // another model, as the other-model case does, is 768-wide).
            int dim = switch (PgContainerHelper.collectionModel(ctx, tenant, sibling)) {
                case "minilm-l6-v2-384" -> 384;
                case "bge-base-en-v15-768" -> 768;
                default -> 1024;
            };
            PgContainerHelper.insertChunks(ctx, tenant, sibling, List.of(hex), List.of(seed + " text"),
                List.of(new float[dim]), List.of(meta));
        }
        return hex;
    }

    /** A quarantined chunk of an origin that had no registry row when it was quarantined: the label, and the id key as the JSON null marker. */
    String qrowNullMarked(String tenant, String sibling, String seed, String originTag) throws Exception {
        String hex = Chash.ofText(sibling + "/" + seed).toHex();
        var meta = new java.util.LinkedHashMap<String, Object>();
        meta.put("title", seed);
        meta.put("quarantined_at", "2026-09-01T00:00:00Z");
        meta.put("origin_collection", originTag);
        meta.put("origin_collection_id", null);
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, sibling);
            PgContainerHelper.insertChunks(ctx, tenant, sibling, List.of(hex), List.of(seed + " text"), List.of(new float[384]), List.of(meta));
        }
        return hex;
    }

    Long registryId(String tenant, String name) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(name)))
                .fetchAny(CATALOG_COLLECTIONS.COLLECTION_ID);
        }
    }

    int count(String tenant, String collection) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchCount(CHUNKS,
                CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection)));
        }
    }

    boolean registered(String tenant, String collection) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchExists(CATALOG_COLLECTIONS,
                CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(collection)));
        }
    }

    String tag(String tenant, String collection, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection"))
                .from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection))
                    .and(CHUNKS.CHASH.eq(Chash.fromHex(hex).toBytes())))
                .fetchOne(0, String.class);
        }
    }

    String quarantinedAt(String tenant, String collection, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_at"))
                .from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection))
                    .and(CHUNKS.CHASH.eq(Chash.fromHex(hex).toBytes())))
                .fetchOne(0, String.class);
        }
    }

    List<Map<String, Object>> audit(String tenant, String operation) {
        return repo.listGcAudit(tenant, null, operation, 500, 0);
    }

    static Map<String, Object> only(List<Map<String, Object>> rows, String collection) {
        var hit = rows.stream().filter(r -> collection.equals(r.get("collection"))).toList();
        assertThat(hit).as("exactly one audit row for " + collection + " in " + rows).hasSize(1);
        return hit.get(0);
    }

    @SuppressWarnings("unchecked")
    static List<String> chashes(Map<String, Object> row) {
        return (List<String>) row.get("chashes");
    }

    @SuppressWarnings("unchecked")
    static Map<String, Object> details(Map<String, Object> row) {
        return (Map<String, Object>) row.get("details");
    }
}
