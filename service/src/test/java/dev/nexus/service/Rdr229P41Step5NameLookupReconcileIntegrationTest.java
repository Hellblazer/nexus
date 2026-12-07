// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_MODELS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.P41Step5Support;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; bob's review, 2026-12-06): {@code nexus.catalog_reconcile_commit}, which resolves a staged row's collection label to the registry id, called for real through
 * the repository on the store the real path leaves (step 5 applied), where a tombstone and a live row share a label. A staged row naming that label lands on the LIVE row's id; before the
 * name-lookup functions changeset the resolution was a scalar sub-select with no live predicate and the commit failed 21000.
 */
class Rdr229P41Step5NameLookupReconcileIntegrationTest extends CatalogReconcileTestBase {

    private static final String OWNER = "1.1";
    private static final String LABEL = "code__s5rc__minilm-l6-v2-384__v1";

    /** The store the real path leaves, not the head schema the base class migrates. */
    @Override
    void migrate() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            P41Step5Support.bootRealPost2(su);
            P41Step5Support.migrate(su);
        }
    }

    @BeforeAll
    void boot() throws Exception {
        migrate();
        connect(PgContainerHelper.SVC_USERNAME, PgContainerHelper.SVC_PASSWORD);   // the service role the real boot's grants block serves
    }

    @Test
    void aStagedRowNamingASharedLabel_landsOnTheLiveRowsId() throws Exception {
        String t = newTenant();
        long s = 9_800_001L;
        long tomb = 9_800_002L;
        long live = 9_800_003L;
        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            String model = ctx.select(EMBEDDING_MODELS.EMBEDDING_MODEL).from(EMBEDDING_MODELS).where(EMBEDDING_MODELS.DIMENSION.eq(384))
                .orderBy(EMBEDDING_MODELS.EMBEDDING_MODEL).limit(1).fetchOne(EMBEDDING_MODELS.EMBEDDING_MODEL);
            row(ctx, t, s, "code__s5rc-succ__" + model + "__v1", model, "s5rc-succ", null);
            row(ctx, t, tomb, LABEL, model, "s5rc-old", s);
            row(ctx, t, live, LABEL, model, "s5rc-live", null);
        }
        owner(t, OWNER, "/r");
        Map<String, Object> out = reconcile(t, OWNER, "r1", "partial", present(0, "a.py").set("physical_collection", LABEL));
        assertThat(actionOf(out, "a.py")).isEqualTo("created");
        // the document's id column only: the generated catalog_documents table still lists physical_collection, which step 4 dropped, so liveDoc's select of every column cannot run here
        Long filedUnder = scope.withTenant(t, ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(t)).and(CATALOG_DOCUMENTS.FILE_PATH.eq("a.py")).and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
            .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID));
        assertThat(filedUnder).as("the new document is filed under the live row of the label").isEqualTo(live);
    }

    private static void row(org.jooq.DSLContext ctx, String tenant, long id, String name, String model, String owner, Long successor) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, tenant).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "code").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live");
        if (successor != null) {
            insert.set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        }
        insert.execute();
    }
}
