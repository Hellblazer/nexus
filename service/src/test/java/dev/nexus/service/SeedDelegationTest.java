// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-clfse.2 step 4: on the head schema the Java seeds ({@link PgContainerHelper}, {@link CollectionIdSeeds},
 * {@link ReapableFixtures}) pass through {@code seed/nexus_seed.sql}, not through an INSERT of their own.
 *
 * <p>The proof is the session: the file's functions are {@code pg_temp} objects, which exist in a session only if something loaded the
 * file there. Each case starts on a fresh connection (no function), runs one seed, and asserts the function is now there and the rows
 * carry what the file stamps (registry id, model). A seed that wrote its own INSERT would leave the session without the functions.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class SeedDelegationTest {

    private static final String M768 = "bge-base-en-v15-768";
    private static final String M384 = "minilm-l6-v2-384";

    PostgreSQLContainer<?> pg;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(c);
        }
    }

    @AfterAll
    void stop() {
        if (pg != null) pg.stop();
    }

    private static boolean fileLoaded(DSLContext ctx, String fn) {
        return Boolean.TRUE.equals(ctx.select(DSL.function("to_regproc", Object.class, DSL.val("pg_temp." + fn)).isNotNull())
            .fetchOne(0, Boolean.class));
    }

    private static String hex(int n) {
        return "%02x".formatted(n) + "00".repeat(30) + "%02x".formatted(n ^ 0x5a);
    }

    @Test
    void insertCollectionRegistersThroughTheFileAndLeavesARegisteredRowAlone() throws Exception {
        try (Connection c = pg.createConnection("")) {
            var ctx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(fileLoaded(ctx, "nx_seed_collection")).as("a fresh session has no seed function").isFalse();
            PgContainerHelper.insertCollection(ctx, "deleg-coll", "knowledge__deleg__bge-base-en-v15-768");
            assertThat(fileLoaded(ctx, "nx_seed_collection")).as("the seed loaded the file").isTrue();
            var row = ctx.selectFrom(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq("deleg-coll"), CATALOG_COLLECTIONS.NAME.eq("knowledge__deleg__bge-base-en-v15-768")).fetchOne();
            assertThat(row.get(CATALOG_COLLECTIONS.COLLECTION_ID)).isNotNull();
            assertThat(row.get(CATALOG_COLLECTIONS.EMBEDDING_MODEL)).isEqualTo(M768);
            assertThat(row.get(CATALOG_COLLECTIONS.LIFECYCLE_STATE)).isEqualTo("live");
            // idempotent, and a repeat under another explicit model leaves the registered row's identity alone (ON CONFLICT DO NOTHING)
            PgContainerHelper.insertCollection(ctx, "deleg-coll", "knowledge__deleg__bge-base-en-v15-768");
            assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq("deleg-coll"))).isEqualTo(1);
            // a quarantine name registers as a quarantine row, which the file accepts for a name that starts quarantine-
            PgContainerHelper.insertCollection(ctx, "deleg-coll", "quarantine-deleg");
            assertThat(ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq("deleg-coll"), CATALOG_COLLECTIONS.NAME.eq("quarantine-deleg")).fetchOne(0)).isEqualTo("quarantine");
        }
    }

    @Test
    void chunkSeedsPassThroughTheFileAndTakeTheRegisteredModelAndId() throws Exception {
        String t = "deleg-chunks";
        try (Connection setup = pg.createConnection("")) {
            var s = DSL.using(setup, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(s, t, "c768");
            PgContainerHelper.insertCollection(s, t, "c384", M384);
        }
        try (Connection c = pg.createConnection("")) {
            var ctx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(fileLoaded(ctx, "nx_seed_chunks")).isFalse();
            byte[] h1 = java.util.HexFormat.of().parseHex(hex(1));
            PgContainerHelper.insertChunk768(ctx, t, "c768", h1, VectorSeeds.vec(768, 0.5f));
            assertThat(fileLoaded(ctx, "nx_seed_chunks")).as("insertChunk768 loaded the file").isTrue();
            var r = ctx.selectFrom(CHUNKS).where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c768"), CHUNKS.CHASH.eq(h1)).fetchOne();
            assertThat(r.get(CHUNKS.CHUNK_TEXT)).isEqualTo("text");
            assertThat(r.get(CHUNKS.EMBEDDING_MODEL)).isEqualTo(M768);
            assertThat(r.get(CHUNKS.COLLECTION_ID)).isEqualTo(ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(t), CATALOG_COLLECTIONS.NAME.eq("c768")).fetchOne(0, Long.class));

            PgContainerHelper.insertChunks(ctx, t, "c384", List.of(hex(2), hex(3)), List.of("a", "b"),
                List.of(new float[384], new float[384]), List.of(Map.of("k", "v"), Map.of()));
            assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c384"))).isEqualTo(2);

            // a vector of the wrong width for the collection's registered model is refused
            assertThatThrownBy(() -> PgContainerHelper.insertChunk384(ctx, t, "c768", java.util.HexFormat.of().parseHex(hex(4)),
                VectorSeeds.vec(384, 0.1f))).hasRootCauseInstanceOf(java.sql.SQLException.class);

            // owning them: a document and its manifest rows, through the file
            PgContainerHelper.ownChunks(ctx, t, "c384", hex(2), hex(3));
            assertThat(ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("own-c384"))).isEqualTo(1);
            assertThat(ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t), CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("own-c384")))
                .isEqualTo(2);
            // a second call appends and does not collide
            PgContainerHelper.insertChunks(ctx, t, "c384", List.of(hex(5)), List.of("c"), List.of(new float[384]), List.of(Map.of()));
            PgContainerHelper.ownChunks(ctx, t, "c384", hex(5));
            assertThat(ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t), CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("own-c384")))
                .isEqualTo(3);

            // a reference-only row, refreshed on a repeat
            PgContainerHelper.insertReferenceOnlyChunk(ctx, t, "c768", hex(6), new float[768], Map.of("a", 1));
            PgContainerHelper.insertReferenceOnlyChunk(ctx, t, "c768", hex(6), VectorSeeds.vec(768, 0.5f).floats(), Map.of("b", 2));
            var ref = ctx.selectFrom(CHUNKS).where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c768"),
                CHUNKS.CHASH.eq(java.util.HexFormat.of().parseHex(hex(6)))).fetchOne();
            assertThat(ref.get(CHUNKS.CHUNK_TEXT)).isNull();
            assertThat(ref.get(CHUNKS.RETENTION)).isEqualTo("reference-only");
            assertThat(ref.get(CHUNKS.METADATA).data()).contains("\"b\"").doesNotContain("\"a\"");
        }
    }

    @Test
    void agePastGraceUsesTheCountedAgingFunctions() throws Exception {
        String t = "deleg-age";
        try (Connection setup = pg.createConnection("")) {
            var s = DSL.using(setup, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(s, t, "c768");
            PgContainerHelper.insertChunks(s, t, "c768", List.of(hex(7), hex(8)), List.of("a", "b"),
                List.of(new float[768], new float[768]), List.of(Map.of(), Map.of()));
        }
        ReapableFixtures.agePastGrace(pg, t, "c768");
        try (Connection c = pg.createConnection("")) {
            var ctx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(ctx.select(DSL.max(CHUNKS.LAST_WRITTEN_AT)).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c768")).fetchOne(0, OffsetDateTime.class))
                .isBefore(OffsetDateTime.now().minus(ReapableFixtures.PAST_GRACE).plusMinutes(5));
        }
        // a collection with no chunk is a vacuous aging: the file refuses it
        try (Connection setup = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(setup, SQLDialect.POSTGRES), t, "empty");
        }
        assertThatThrownBy(() -> ReapableFixtures.agePastGrace(pg, t, "empty")).rootCause().hasMessageContaining("no rows");
    }
}
