// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_OWNERS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_RECONCILE_ROWS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_RECONCILE_RUNS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229LatchedStore;
import dev.nexus.service.jooq.nexus.Routines;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): {@code nexus.catalog_reconcile_commit} as the drop move's REAL {@code on_complete} defines it,
 * run on the POST5 shape, after {@code catalog_documents.physical_collection} is gone. Its own class and store, because POST5 drops the name
 * columns the other legs of {@link P41DropMoveStep2LegsIntegrationTest} read: the real on_complete, then
 * {@link Rdr229PostDropSchemaFixture#apply} for POST5 (steps 4 and 5, the chunk family already dropped by the move).
 *
 * <p>The body writes {@code catalog_documents.physical_collection_id} only; every {@code physical_collection} it names is a staging row's, resolved
 * to an id through {@code catalog_collections.name}. No W-B trigger is left to fill a name that has no column.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMovePost5ReconcileCommitIntegrationTest {

    private static final String M768 = "bge-base-en-v15-768";
    private static final String TENANT = "p41-rc5";
    private static final String OWNER = "1.7";

    private Rdr229LatchedStore store;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void bootDropAndShape() throws Exception {
        store = Rdr229LatchedStore.reach();   // the engine's own starting state: gate 3 latched, the name-key drop move complete
        store.stopEngine();   // the DDL below must not meet the engine's passes
        su = store.superuser();
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        assertThat(columnLive("chunks", "collection")).as("premise: the store is pre-drop").isTrue();
        su.setAutoCommit(false);
        try {
            MoveSql.runOnComplete(su, P41DropMove.onComplete());
            su.commit();
        } catch (Exception e) {
            su.rollback();
            throw e;
        } finally {
            su.setAutoCommit(true);
        }
        assertThat(columnLive("chunks", "collection")).as("the real on_complete ran (step 2)").isFalse();
        Rdr229PostDropSchemaFixture.apply(Rdr229PostDropSchemaFixture.Shape.POST5, su);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (store != null) {
            store.close();
        }
    }

    @Test
    void catalogReconcileCommitInsertsAndRepointsByIdOnPost5_andRefusesAnUnregisteredName() throws Exception {
        String a = "code__p41-rc5a__" + M768 + "__v1";
        String b = "code__p41-rc5b__" + M768 + "__v1";
        PgContainerHelper.insertCollection(ctx, TENANT, a);
        PgContainerHelper.insertCollection(ctx, TENANT, b);
        long aid = registryId(a);
        long bid = registryId(b);
        ctx.insertInto(CATALOG_OWNERS).set(CATALOG_OWNERS.TENANT_ID, TENANT).set(CATALOG_OWNERS.TUMBLER_PREFIX, OWNER)
            .set(CATALOG_OWNERS.NAME, "own-" + OWNER).set(CATALOG_OWNERS.OWNER_TYPE, "repo").set(CATALOG_OWNERS.REPO_ROOT, "/r")
            .set(CATALOG_OWNERS.NEXT_SEQ, 10L).execute();
        doc("1.7.1", "a.py", aid);   // the walk repoints it to b
        doc("1.7.3", "kept.py", aid);   // unchanged

        // non-vacuity: the column the pre-step-5 body wrote is gone, the staging name column the body reads is not
        assertThat(columnLive("catalog_documents", "physical_collection")).as("catalog_documents.physical_collection is dropped on POST5").isFalse();
        assertThat(columnLive("catalog_documents", "physical_collection_id")).as("the id column is the one that remains").isTrue();
        assertThat(columnLive("catalog_reconcile_rows", "physical_collection")).as("the staging rows keep the name the body resolves").isTrue();

        // the commit: one repoint, one unchanged, one insert
        String run = "run-p41-5-1";
        startRun(run, 3);
        staged(run, 1, "a.py", b, "H1");
        staged(run, 2, "kept.py", a, "H0");
        staged(run, 3, "n.py", a, "H0");
        JSONB outcome = commit(run);
        assertThat(outcome).as("the commit returned an outcome").isNotNull();
        assertThat(outcome.data()).contains("\"action\": \"updated\"").contains("\"action\": \"unchanged\"").contains("\"action\": \"created\"")
            .doesNotContain("\"action\": \"refused\"");
        assertThat(docCollectionId("1.7.1")).as("the update repointed the document to b").isEqualTo(bid);
        assertThat(docCollectionId("1.7.3")).as("an unchanged document keeps a").isEqualTo(aid);
        var created = ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.FILE_PATH.eq("n.py")).fetch();
        assertThat(created).as("the insert created exactly one row").hasSize(1);
        assertThat(created.get(0).value1()).as("the inserted document carries the registry id of a").isEqualTo(aid);

        // control: a staged name that has no registry row is refused with its reason; the registered row of the same run still commits
        String run2 = "run-p41-5-2";
        String ghost = "code__p41-rc5-unregistered__" + M768 + "__v1";
        startRun(run2, 4);
        staged(run2, 1, "a.py", b, "H1");
        staged(run2, 2, "kept.py", a, "H0");
        staged(run2, 3, "n.py", a, "H0");
        staged(run2, 4, "ghost.py", ghost, "H0");
        JSONB refused = commit(run2);
        assertThat(refused).isNotNull();
        assertThat(refused.data()).as("the unregistered name is refused with the registry text")
            .contains("\"action\": \"refused\"")
            .contains("unregistered_collection: physical_collection " + ghost + " has no registry row");
        assertThat(ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.FILE_PATH.eq("ghost.py"))))
            .as("no document was created for the refused row").isZero();
        assertThat(docCollectionId("1.7.3")).as("the other row of the run committed and kept its id").isEqualTo(aid);
    }

    /**
     * The registry id of a name, read from the table. {@code CollectionIds.require} is the engine's reader and still names
     * {@code catalog_collections.superseded_by}, which POST5 drops (stage B's, not this commit's).
     */
    private long registryId(String name) {
        Long id = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(0, Long.class);
        assertThat(id).as("registry row of %s", name).isNotNull();
        return id;
    }

    private JSONB commit(String run) {
        PgContainerHelper.setTenant(su, "nexus.tenant", TENANT, false);
        try {
            return Routines.catalogReconcileCommit(ctx.configuration(), OWNER, run);
        } finally {
            PgContainerHelper.setTenant(su, "nexus.tenant", null, false);
        }
    }

    private void startRun(String run, int expected) {
        ctx.insertInto(CATALOG_RECONCILE_RUNS).set(CATALOG_RECONCILE_RUNS.TENANT_ID, TENANT).set(CATALOG_RECONCILE_RUNS.RUN_ID, run)
            .set(CATALOG_RECONCILE_RUNS.OWNER_TUMBLER, OWNER).set(CATALOG_RECONCILE_RUNS.WALK, "complete")
            .set(CATALOG_RECONCILE_RUNS.EXPECTED_ROWS, expected).execute();
    }

    /** A document row by id alone: POST5 has no name column to set. */
    private void doc(String tumbler, String filePath, long collectionId) {
        ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, filePath).set(CATALOG_DOCUMENTS.CONTENT_TYPE, "code").set(CATALOG_DOCUMENTS.FILE_PATH, filePath)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, collectionId)
            .set(CATALOG_DOCUMENTS.HEAD_HASH, "H0").set(CATALOG_DOCUMENTS.SOURCE_URI, "file:///r/" + filePath)
            .set(CATALOG_DOCUMENTS.METADATA, JSONB.valueOf("{}")).execute();
    }

    private void staged(String run, int seq, String path, String physical, String head) {
        ctx.insertInto(CATALOG_RECONCILE_ROWS).set(CATALOG_RECONCILE_ROWS.TENANT_ID, TENANT).set(CATALOG_RECONCILE_ROWS.RUN_ID, run)
            .set(CATALOG_RECONCILE_ROWS.SEQ, seq).set(CATALOG_RECONCILE_ROWS.KIND, "present").set(CATALOG_RECONCILE_ROWS.FILE_PATH, path)
            .set(CATALOG_RECONCILE_ROWS.CONTENT_TYPE, "code").set(CATALOG_RECONCILE_ROWS.TITLE, path)
            .set(CATALOG_RECONCILE_ROWS.PHYSICAL_COLLECTION, physical).set(CATALOG_RECONCILE_ROWS.HEAD_HASH, head).execute();
    }

    private Long docCollectionId(String tumbler) {
        var r = ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne();
        assertThat(r).as("document %s exists", tumbler).isNotNull();
        return r.value1();
    }

    /** Whether the column is a live attribute in pg_attribute (not dropped), read from the catalog rather than information_schema. */
    private boolean columnLive(String table, String column) {
        return ctx.fetchExists(DSL.select(DSL.val(1))
            .from(DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("a", "attrelid"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq(table))
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq(column))
            .and(DSL.field(DSL.name("a", "attnum"), Short.class).gt((short) 0))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
    }
}
