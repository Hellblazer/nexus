// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.Optional;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): three registry and document reads that named a column P4.1 drops, run on the pre-drop store and on POST2 and
 * POST5 of {@link Rdr229PostDropSchemaFixture}, each asserting the answer and not a bare success:
 * <ul>
 *   <li>{@link CollectionSuccessor#of}: the live successor of a retired collection, read from {@code superseded_by_id} alone once the database is
 *       id-only (it selected {@code superseded_by}); the route boundary ({@code CollectionSelectorFilter}) asks it for every retired id.</li>
 *   <li>{@link CatalogSensitiveReads} and {@link CatalogSensitiveLocatorReads}: the document's collection label, from its
 *       {@code physical_collection_id} from gate 3 (they selected {@code catalog_documents.physical_collection}).</li>
 *   <li>{@code TrashPurgeRegistryReads#lockCollectionsOfAgedTombstones}: the collections of the aged tombstones, by id from gate 3 (it selected the
 *       name columns of {@code catalog_documents} and {@code catalog_document_chunks}).</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41StageBIdOnlyReadsPostDropTest {

    private static final Gate3 LATCHED = () -> true;
    private static final String TENANT = "p41-idonly-reads";
    private static final String RETIRED = "knowledge__p41idonlya__minilm-l6-v2-384__v1";
    private static final String SUCCESSOR = "knowledge__p41idonlyb__minilm-l6-v2-384__v1";
    private static final String SENSITIVE_DOC = "idonly-sensitive-doc";
    private static final String TRASHED_DOC = "idonly-trashed-doc";

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, CatalogRepository catalog, long retiredId, long successorId) {
        void close() {
            ds.close();
            pg.stop();
        }
    }

    private Store pre;
    private Store post2;
    private Store post5;

    @BeforeAll
    void startAll() throws Exception {
        pre = start(null);
        post2 = start(Shape.POST2);
        post5 = start(Shape.POST5);
    }

    @AfterAll
    void stopAll() {
        for (Store s : new Store[] {pre, post2, post5}) {
            if (s != null) s.close();
        }
    }

    private static Store start(Shape shape) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        long retiredId;
        long successorId;
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, RETIRED);
            PgContainerHelper.insertCollection(ctx, TENANT, SUCCESSOR);
            retiredId = CollectionIds.require(ctx, TENANT, RETIRED);
            successorId = CollectionIds.require(ctx, TENANT, SUCCESSOR);
            // the retired row names its successor by label and by id, both columns, as every pre-drop tombstone does
            ctx.update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, SUCCESSOR).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successorId)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_AT, OffsetDateTime.now())
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(retiredId)).execute();
            ctx.insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, SENSITIVE_DOC).set(CATALOG_DOCUMENTS.TITLE, SENSITIVE_DOC)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, successorId).set(CATALOG_DOCUMENTS.SENSITIVE, true)
                .set(CATALOG_DOCUMENTS.INDEXED_AT, OffsetDateTime.now().minusMinutes(1))
                .execute();
            ctx.insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, TRASHED_DOC).set(CATALOG_DOCUMENTS.TITLE, TRASHED_DOC)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, successorId)
                .set(CATALOG_DOCUMENTS.INDEXED_AT, OffsetDateTime.now().minusDays(3))
                .set(CATALOG_DOCUMENTS.DELETED_AT, OffsetDateTime.now().minusDays(2))
                .execute();
            if (shape != null) {
                Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
            }
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        var ds = new HikariDataSource(cfg);
        return new Store(pg, ds, new CatalogRepository(new TenantScope(ds), LATCHED, RenameGuard.open()), retiredId, successorId);
    }

    private static void successorOfARetiredRowIsItsSuccessorByIdAndNoRowIsLiveBeforeIt(Store s) {
        TenantScope scope = new TenantScope(s.ds());
        assertThat(CollectionSuccessor.of(scope, TENANT, s.retiredId()))
            .as("the retired collection's live successor, by id")
            .isEqualTo(Optional.of(new CollectionSuccessor.Successor(s.successorId(), SUCCESSOR)));
        assertThat(CollectionSuccessor.of(scope, TENANT, s.successorId()))
            .as("a live row names no successor").isEmpty();
    }

    private static void theSensitiveListsNameTheDocumentsCollection(Store s) {
        var sensitive = new CatalogSensitiveReads(s.catalog()).list(TENANT, 5);
        assertThat(sensitive.documents()).as("the sensitive list").extracting(CatalogSensitiveReads.Doc::tumbler, CatalogSensitiveReads.Doc::physicalCollection)
            .containsExactly(org.assertj.core.groups.Tuple.tuple(SENSITIVE_DOC, SUCCESSOR));
        var locators = new CatalogSensitiveLocatorReads(s.catalog()).list(TENANT, 5);
        assertThat(locators.documents()).as("the sensitive locators").extracting(CatalogSensitiveLocatorReads.Doc::tumbler, CatalogSensitiveLocatorReads.Doc::physicalCollection)
            .containsExactly(org.assertj.core.groups.Tuple.tuple(SENSITIVE_DOC, SUCCESSOR));
    }

    private static void thePurgeReadsTheAgedTombstonesCollectionsByIdAndLocksThem(Store s) {
        // the aged tombstone is in the successor's collection: reading its collections and locking them runs without a name column
        new TenantScope(s.ds()).withTenant(TENANT, ctx -> {
            TrashPurgeRegistryReads.lockCollectionsOfAgedTombstones(ctx, TENANT, DSL.val(OffsetDateTime.now().minusDays(1)), LATCHED);
            return null;
        });
    }

    @Test
    void preDrop_successorOf() {
        successorOfARetiredRowIsItsSuccessorByIdAndNoRowIsLiveBeforeIt(pre);
    }

    @Test
    void post2_successorOf() {
        successorOfARetiredRowIsItsSuccessorByIdAndNoRowIsLiveBeforeIt(post2);
    }

    @Test
    void post5_successorOf() {
        successorOfARetiredRowIsItsSuccessorByIdAndNoRowIsLiveBeforeIt(post5);
    }

    @Test
    void preDrop_sensitiveLists() {
        theSensitiveListsNameTheDocumentsCollection(pre);
    }

    @Test
    void post2_sensitiveLists() {
        theSensitiveListsNameTheDocumentsCollection(post2);
    }

    @Test
    void post5_sensitiveLists() {
        theSensitiveListsNameTheDocumentsCollection(post5);
    }

    @Test
    void preDrop_trashPurgeRegistryRead() {
        thePurgeReadsTheAgedTombstonesCollectionsByIdAndLocksThem(pre);
    }

    @Test
    void post2_trashPurgeRegistryRead() {
        thePurgeReadsTheAgedTombstonesCollectionsByIdAndLocksThem(post2);
    }

    @Test
    void post5_trashPurgeRegistryRead() {
        thePurgeReadsTheAgedTombstonesCollectionsByIdAndLocksThem(post5);
    }
}
