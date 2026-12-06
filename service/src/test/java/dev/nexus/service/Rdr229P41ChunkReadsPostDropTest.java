// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ManifestFill;
import dev.nexus.service.db.ManifestFillableCount;
import dev.nexus.service.db.ManifestForeignCollectionReads;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.ReaperRepository;
import java.sql.Connection;
import java.time.Duration;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.0 stage B, chunk package (nexus-p2m1x.34): the read paths of the chunk family run on the schema P4.1 leaves, with gate 3 held
 * (the only state in which the engine serves a collection route). Two stores, one per shape of {@link Rdr229PostDropSchemaFixture}: POST2 (the
 * chunk family has lost its name column; {@code superseded_by} and the other eleven name columns remain) and POST5 (all of them gone). Each is a
 * real booted store, seeded through its real schema BEFORE the shape (so the rows are the ones a drop leaves), then shaped by the fixture, then
 * read through the repositories. A read that still names a dropped column fails 42703, the red these tests start from.
 *
 * <p>Read paths only: the write routes and the manifest statement triggers still name the columns until P4.1 Phase C and A3b (the fixture's
 * class comment), so the surviving triggers of the manifest are dropped as {@link ImportTestEnv#dropStaleTriggers} does and the manifest legs
 * here are the diff's reads and its DELETE.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41ChunkReadsPostDropTest {

    private static final Gate3 LATCHED = () -> true;
    private static final String TENANT = "p41-chunk-reads";
    private static final String COLL = "knowledge__p41chunkreads__minilm-l6-v2-384__v1";
    private static final String DOC = "rn-doc-1";

    /**
     * The manifest writer asks the registry for the collection first ({@code CollectionRegistry.requireWritable} and
     * {@code requireForWriteIfPresent}), and the registry's row read still orders and filters by {@code catalog_collections.superseded_by}
     * (CollectionIdReads), which POST5 has dropped. That read is the registry package's (not the chunk package's), so the POST5 manifest
     * writes wait for it; the POST2 legs run the same chunk-package code with the chunk family's name columns gone.
     */
    private static final String REGISTRY_BLOCKED = "POST5: CollectionRegistry/CollectionIdReads still read catalog_collections.superseded_by (registry package)";

    /** One shaped store and the repositories over it. */
    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, TenantScope scope, CatalogRepository repo) {
        void close() {
            ds.close();
            pg.stop();
        }
    }

    private Store post2;
    private Store post5;

    @BeforeAll
    void startBoth() throws Exception {
        post2 = start(Shape.POST2);
        post5 = start(Shape.POST5);
    }

    @AfterAll
    void stopBoth() {
        if (post2 != null) post2.close();
        if (post5 != null) post5.close();
    }

    private static Store start(Shape shape) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            Rdr229RenameSeeds.full(ctx, TENANT, COLL);
            Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
            ImportTestEnv.dropStaleTriggers(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        var ds = new HikariDataSource(cfg);
        var scope = new TenantScope(ds);
        return new Store(pg, ds, scope, new CatalogRepository(scope, LATCHED, RenameGuard.open()));
    }

    private static long manifestRows(Store s) throws Exception {
        try (Connection su = s.pg().createConnection("")) {
            su.setAutoCommit(true);
            return DSL.using(su, SQLDialect.POSTGRES).fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT));
        }
    }

    /** The document's stored manifest rows, as the wire carries them (position, hex chash, chunk_index), read by the superuser by id columns only. */
    private static List<Map<String, Object>> sameRows(Store s) throws Exception {
        try (Connection su = s.pg().createConnection("")) {
            su.setAutoCommit(true);
            return DSL.using(su, SQLDialect.POSTGRES)
                .select(CATALOG_DOCUMENT_CHUNKS.POSITION, CATALOG_DOCUMENT_CHUNKS.CHASH, CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX)
                .from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(DOC))
                .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
                .fetch(r -> Map.<String, Object>of("position", r.value1(), "chash", HexFormat.of().formatHex(r.value2()),
                    "chunk_index", r.value3()));
        }
    }

    // ---- ReaperRepository ----------------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void reaperListsTheCollectionsThatHoldChunksOnPost2() {
        assertThat(new ReaperRepository(post2.scope(), LATCHED).collectionsWithChunks(TENANT, Duration.ofSeconds(20))).containsExactly(COLL);
    }

    @Test
    @Order(1)
    void reaperListsTheCollectionsThatHoldChunksOnPost5() {
        assertThat(new ReaperRepository(post5.scope(), LATCHED).collectionsWithChunks(TENANT, Duration.ofSeconds(20))).containsExactly(COLL);
    }

    // ---- ManifestForeignCollectionReads ---------------------------------------------------------------------------------

    @Test
    @Order(1)
    void foreignCollectionListReadsByIdOnPost2() {
        var page = new ManifestForeignCollectionReads(post2.repo()).list(TENANT, 10);
        assertThat(page.count()).as("the one document's manifest names its own collection").isZero();
    }

    @Test
    @Order(1)
    void foreignCollectionListReadsByIdOnPost5() {
        var page = new ManifestForeignCollectionReads(post5.repo()).list(TENANT, 10);
        assertThat(page.count()).isZero();
    }

    // ---- ManifestFill (a dry run: the pick reads, nothing is written) -----------------------------------------------------

    @Test
    @Order(1)
    void manifestFillDryRunScansTheManifestRowOnPost2() {
        var batch = new ManifestFill(post2.repo()).batch(TENANT, ManifestFillableCount.Kind.LABELS, null, 100, true);
        assertThat(batch.scanned()).as("the seeded manifest row is in the window").isEqualTo(1);
    }

    @Test
    @Order(1)
    void manifestFillDryRunScansTheManifestRowOnPost5() {
        var batch = new ManifestFill(post5.repo()).batch(TENANT, ManifestFillableCount.Kind.LABELS, null, 100, true);
        assertThat(batch.scanned()).isEqualTo(1);
    }

    // ---- ManifestReplace (through the manifest writer): the diff's reads, the chunk pre-lock, the orphan-record clear -------

    @Test
    @Order(1)
    void anUnchangedManifestRewriteReadsTheStoredRowsByIdOnPost2() throws Exception {
        var rows = sameRows(post2);
        assertThat(rows).as("fixture: the document's manifest has its seeded row").hasSize(1);
        post2.repo().writeManifest(TENANT, DOC, COLL, rows);
        assertThat(manifestRows(post2)).isEqualTo(1);
    }

    @Test
    @Order(1)
    @Disabled(REGISTRY_BLOCKED)
    void anUnchangedManifestRewriteReadsTheStoredRowsByIdOnPost5() throws Exception {
        var rows = sameRows(post5);
        assertThat(rows).hasSize(1);
        post5.repo().writeManifest(TENANT, DOC, COLL, rows);
        assertThat(manifestRows(post5)).isEqualTo(1);
    }

    @Test
    @Order(2)
    void anEmptyManifestRewriteLocksTheChunksByIdAndDeletesTheRowOnPost2() throws Exception {
        post2.repo().writeManifest(TENANT, DOC, COLL, List.of());
        assertThat(manifestRows(post2)).as("the delete leg ran: the document's manifest is empty").isZero();
    }

    @Test
    @Order(2)
    @Disabled(REGISTRY_BLOCKED)
    void anEmptyManifestRewriteLocksTheChunksByIdAndDeletesTheRowOnPost5() throws Exception {
        post5.repo().writeManifest(TENANT, DOC, COLL, List.of());
        assertThat(manifestRows(post5)).isZero();
    }

}
