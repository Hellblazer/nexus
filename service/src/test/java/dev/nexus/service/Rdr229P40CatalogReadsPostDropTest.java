// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.RegistryLive;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.List;
import java.util.Map;
import java.util.function.Function;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), package cat2: the catalog repository's reads at and above its
 * {@code listCollections}, run against the schemas P4.1 leaves ({@link Rdr229PostDropSchemaFixture}'s POST2, the chunk family's name
 * columns gone, then POST5, every name column and {@code catalog_collections.superseded_by} gone).
 *
 * <p>The repository is built with {@link Gate3#never()}: a read that still keeps a name arm behind the latch test renders that arm here and fails
 * with 42703 (the design's premise is that the floor serves no collection route before the latch, so the reads are unconditional and id-only,
 * and a name arm behind a guard is a defect once the column is gone). The store is seeded BEFORE the shape is applied (the fixture drops the
 * columns under the rows), every row stamped with its id as the engine's writers stamp it.
 *
 * <p>Every assertion reads a result (rows, labels, counts), never a bare 2xx. The reads whose statements live in a file outside this package
 * (the re-embed hold, the ghost sweep's quarantine hold, the registry's label upserts) are not exercised here: they stay red on this fixture
 * until their own package lands, and a test of them would say nothing about this one.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P40CatalogReadsPostDropTest {

    private static final String TENANT = "p40-cat2";
    private static final String SVC_ROLE = "svc_p40_cat2";
    private static final String SVC_PASS = "svc_p40_cat2_pass";
    private static final String LIVE = "knowledge__p40cat2live__minilm-l6-v2-384__v1";
    private static final String OLD = "knowledge__p40cat2old__minilm-l6-v2-384__v1";
    private static final String EMPTY = "knowledge__p40cat2empty__minilm-l6-v2-384__v1";
    private static final String ABS_PATH = "/abs/p40-cat2/doc.md";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private CatalogRepository repo;
    private long liveId;

    @BeforeAll
    void start() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            PgContainerHelper.installTestObjectsAfterProductSchema(su);   // the service role's changelog grants on nexus_test too
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            Rdr229RenameSeeds.full(ctx, TENANT, LIVE);
            liveId = CollectionIds.require(ctx, TENANT, LIVE);
            ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.FILE_PATH, ABS_PATH)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq("rn-doc-1")).execute();
            PgContainerHelper.insertCollection(ctx, TENANT, EMPTY);
            PgContainerHelper.insertCollection(ctx, TENANT, OLD);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, LIVE).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, liveId)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(OLD)).execute();
            return null;
        });
        var config = new HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new HikariDataSource(config);
        repo = new CatalogRepository(new TenantScope(svcDs), Gate3.never(), RenameGuard.open());
    }

    @AfterAll
    void stop() {
        RegistryLive.bind(Gate3.never());
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private <T> T su(Function<DSLContext, T> work) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private void shape(Shape shape) throws Exception {
        try (Connection c = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(shape, c);
        }
    }

    @Test @Order(1)
    void readsOnTheStoreBeforeAnyDrop() {
        assertReads();   // non-vacuity: the same assertions hold on the pre-drop store, so a red below is the shape and not the seed
    }

    @Test @Order(2)
    void readsAfterTheChunkFamilyNameColumnsDrop() throws Exception {
        shape(Shape.POST2);
        assertReads();
    }

    @Test @Order(3)
    void readsAfterEveryNameColumnAndSupersededByDrop() throws Exception {
        shape(Shape.POST5);
        RegistryLive.bind(() -> true);   // the latch always holds once superseded_by is gone: the process signal the engine binds
        assertReads();
    }

    private void assertReads() {
        // listCollections: the live filter keeps the rows with no successor, and a tombstone shows its successor's label (superseded_by from the id)
        List<Map<String, Object>> live = repo.listCollections(TENANT, null, "live");
        assertThat(live).extracting(r -> r.get("name")).containsExactlyInAnyOrder(LIVE, EMPTY);
        List<Map<String, Object>> all = repo.listCollections(TENANT, null, null);
        assertThat(all).extracting(r -> r.get("name")).containsExactlyInAnyOrder(LIVE, EMPTY, OLD);
        assertThat(all).filteredOn(r -> OLD.equals(r.get("name"))).singleElement().satisfies(r -> {
            assertThat(r.get("superseded_by")).as("a tombstone shows the label of its successor").isEqualTo(LIVE);
            assertThat(r.get("superseded_by_id")).isEqualTo(liveId);
        });
        assertThat(all).filteredOn(r -> LIVE.equals(r.get("name"))).singleElement()
            .satisfies(r -> assertThat(r.get("superseded_by")).as("a live row names no successor").isIn("", null));

        // collectionForTuple: the live row of the tuple
        assertThat(repo.collectionForTuple(TENANT, "knowledge", "p40cat2live", "minilm-l6-v2-384"))
            .as("the live collection of its tuple").isNotNull().containsEntry("name", LIVE);

        // the ten tables the registry reads by id: a collection holding rows is not empty, and the first table that holds them is named
        assertThat(repo.blockingTable(TENANT, LIVE)).as("the seeded collection holds rows").isPresent()
            .get().satisfies(b -> assertThat(b.table()).isEqualTo("chunks"));
        assertThat(repo.collectionIsEmpty(TENANT, LIVE)).isFalse();
        assertThat(repo.collectionIsEmpty(TENANT, EMPTY)).as("a registered collection with no rows").isTrue();
        assertThat(repo.collectionIsEmpty(TENANT, OLD)).as("a tombstone whose rows live at its successor").isTrue();

        // the re-home status: what still names the source, per table, read by id
        CatalogRepository.RehomeStatus status = repo.rehomeStatus(TENANT, LIVE);
        assertThat(status.remainingChunks()).as("the seed's four chunks").isEqualTo(4);
        assertThat(status.remainingDocuments()).isEqualTo(1);
        assertThat(status.remainingByTable()).containsEntry("chunks", 4).containsEntry("catalog_documents", 1)
            .containsEntry("catalog_document_chunks", 1).containsEntry("topics", 1).containsEntry("document_aspects", 2);

        // the document readers: the collection is the registry's label of the row's id
        assertThat(repo.distinctDocCollections(TENANT)).containsExactly(LIVE);
        assertThat(repo.collectionDocCountsIncludingDeleted(TENANT)).containsExactly(Map.entry(LIVE, 1L));
        assertThat(repo.docsWithAbsolutePaths(TENANT)).singleElement().satisfies(m -> {
            assertThat(m.get("file_path")).isEqualTo(ABS_PATH);
            assertThat(m.get("physical_collection")).isEqualTo(LIVE);
        });
        assertThat(repo.getDocument(TENANT, "rn-doc-1", false)).containsEntry("physical_collection", LIVE);
    }
}
