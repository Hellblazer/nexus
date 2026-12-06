// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;

/**
 * Moved from {@code CatalogEngineDefects70Test#a3kbf_collectionMovePreservesTheDamagedCount} (RDR-229 P4.0 stage B): a collection rename must not
 * silently "fix" or further corrupt a damaged document's chunk count. The rename is the one-row rename now, which rewrites no document and keeps the
 * registry row's id, so the document stays on the renamed collection by its {@code physical_collection_id} with its count as it was. It has a store of
 * its own because latching a store drops the name foreign keys the other tests of that class run with.
 */
class CatalogDamagedCountOneRowRenameTest extends AtomicWriteTestBase {

    private static final String TENANT_D = "defects70-onerow-tenant";

    @BeforeAll
    void latched() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            LatchedRename.latch(DSL.using(su, SQLDialect.POSTGRES), false);   // production shape: the chunk name keys stay until P4.1
        }
        repo = new CatalogRepository(tenantScope, () -> true, LatchedRename.guard());
    }

    @Test
    void aRenamePreservesTheDamagedCount_andTheDocumentStaysOnTheRenamedCollectionById() throws Exception {
        String from = "code__defects70-recon6-a__voyage-code-3__v1";
        String to = "code__defects70-recon6-b__voyage-code-3__v1";
        long id;
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, TENANT_D, from);
            id = CollectionIds.require(ctx, TENANT_D, from);
            ctx.insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT_D)
                .set(CATALOG_DOCUMENTS.TUMBLER, "9006.1")
                .set(CATALOG_DOCUMENTS.TITLE, "damaged-9006.1")
                .set(CATALOG_DOCUMENTS.CONTENT_TYPE, "code")
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, from)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, id)
                .set(CATALOG_DOCUMENTS.CHUNK_COUNT, 11)
                .set(CATALOG_DOCUMENTS.METADATA, JSONB.valueOf("{}"))
                .set(CATALOG_DOCUMENTS.FILE_PATH, "")
                .set(CATALOG_DOCUMENTS.CORPUS, "")
                .set(CATALOG_DOCUMENTS.HEAD_HASH, "")
                .setNull(CATALOG_DOCUMENTS.INDEXED_AT)
                .set(CATALOG_DOCUMENTS.SOURCE_URI, "file:///defects70/damaged/9006.1.md")
                .execute();
        }

        repo.renameCollection(TENANT_D, from, to);

        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            assertThat(CollectionIds.require(ctx, TENANT_D, to)).as("the registry row took the new label and kept its id").isEqualTo(id);
            assertThat(ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT_D).and(CATALOG_DOCUMENTS.TUMBLER.eq("9006.1")))
                .fetchOne(0, Long.class)).as("the document stays on the collection by its id").isEqualTo(id);
        }
        var doc = repo.getDocument(TENANT_D, "9006.1");
        assertThat(doc.get("chunk_count"))
            .as("a collection rename is not a repair: the gap must survive it, visibly")
            .isEqualTo(11);
    }
}
