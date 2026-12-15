// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35.2): what a rollback of vectors-068 leaves behind when vectors-090's W-B name-from-id triggers are still applied.
 *
 * <p>vectors-068's rollbacks only DROP CONSTRAINT: the P3.1 NAME_ID CHECKs on every table, the id-only CHECKs on chunks and taxonomy_centroids,
 * and the registry's two (tenant_id, collection_id) keys. They drop no id column, so a vectors-090 trigger function, which reads only the
 * name column, the id column, the tenant and the registry, stays valid. Each function is guarded by {@code <id> IS NOT NULL}, so a NULL id is
 * a no-op in it. The reachable states of a 068 rollback beside live 090 triggers are therefore:
 * <ul>
 *   <li>the triggers stay, and a name-only write (NULL id), refused before by the NAME_ID CHECK, is stored as written, name kept, id NULL;</li>
 *   <li>an id-only write still gets the registry's name, so a writer that already moved to ids keeps working;</li>
 *   <li>a table that vectors-088's id-only CHECK guards (topics) keeps refusing a NULL id: 088 is above 068 and its rollback is separate.</li>
 * </ul>
 * A Liquibase rollbackCount/rollbackToDate runs the newest changeset first, so 090's own rollback (which drops its triggers) runs before
 * 068's anyway; only a targeted replay of 068's rollback reaches the state, and this test is that replay.
 *
 * <p>The premise ends when the P4.1 drop move registers (068's rollbacks then refuse with 55000) or when step 4 drops the 090 functions, so this
 * test retires with step 4's release.
 */
class Rdr229P41RollbackWithNameFromIdTriggersIntegrationTest {

    private static final String TENANT = "p41rb";
    private static final String MODEL = "minilm-l6-v2-384";
    private static final String NAME_A = "docs__p41rb-a__minilm-l6-v2-384__v1";
    private static final String NAME_B = "docs__p41rb-b__minilm-l6-v2-384__v1";
    private static final String DOC = "1.1.1";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeEach
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection s = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(s);
        }
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
        PgContainerHelper.insertCollection(ctx, TENANT, NAME_A, MODEL);
        PgContainerHelper.insertCollection(ctx, TENANT, NAME_B, MODEL);
        PgContainerHelper.insertCatalogDocument(ctx, TENANT, DOC);
    }

    @AfterEach
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private interface Action {
        void run() throws Exception;
    }

    private static String sqlState(Action a) {
        try {
            a.run();
        } catch (Exception e) {
            for (Throwable t = e; t != null; t = t.getCause()) {
                if (t instanceof SQLException se && se.getSQLState() != null) return se.getSQLState() + ": " + se.getMessage();
            }
            throw new AssertionError("failed without a SQLSTATE: " + e, e);
        }
        return "ok";
    }

    private Long registryId(String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private static byte[] chash(int k) {
        byte[] b = new byte[32];
        b[0] = (byte) (k + 1);
        b[31] = (byte) 0x5b;
        return b;
    }

    private static Vector vec() {
        float[] v = new float[384];
        v[0] = 1f;
        return Vector.of(v);
    }

    /** A chunk written under a name and an id, either of which may be left out (null). */
    private void chunk(int k, String name, Long id) {
        var s = ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, chash(k)).set(CHUNKS.EMBEDDING_MODEL, MODEL)
            .set(CHUNKS.EMBEDDING_384, vec()).set(CHUNKS.CHUNK_TEXT, "t" + k);
        if (name != null) s = s.set(CHUNKS.COLLECTION, name);
        if (id != null) s = s.set(CHUNKS.COLLECTION_ID, id);
        s.execute();
    }

    private void centroid(int k, String name, Long id) {
        var s = ctx.insertInto(TAXONOMY_CENTROIDS).set(TAXONOMY_CENTROIDS.TENANT_ID, TENANT).set(TAXONOMY_CENTROIDS.TOPIC_ID, (long) k)
            .set(TAXONOMY_CENTROIDS.LABEL, "l" + k).set(TAXONOMY_CENTROIDS.EMBEDDING_MODEL, MODEL).set(TAXONOMY_CENTROIDS.EMBEDDING_384, vec());
        if (name != null) s = s.set(TAXONOMY_CENTROIDS.COLLECTION, name);
        if (id != null) s = s.set(TAXONOMY_CENTROIDS.COLLECTION_ID, id);
        s.execute();
    }

    private void topic(String label, String name, Long id) {
        var s = ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, TENANT).set(TOPICS.LABEL, label).set(TOPICS.CREATED_AT, OffsetDateTime.now());
        if (name != null) s = s.set(TOPICS.COLLECTION, name);
        if (id != null) s = s.set(TOPICS.COLLECTION_ID, id);
        s.execute();
    }

    private String chunkName(int k) {
        return ctx.select(CHUNKS.COLLECTION).from(CHUNKS).where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.CHASH.eq(chash(k))).fetchOne(CHUNKS.COLLECTION);
    }

    private Long chunkId(int k) {
        return ctx.select(CHUNKS.COLLECTION_ID).from(CHUNKS).where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.CHASH.eq(chash(k)))
            .fetchOne(CHUNKS.COLLECTION_ID);
    }

    @Test
    void rollingBack068WithTheNameFromIdTriggersInPlaceLeavesNoTriggerError_aNullIdIsAcceptedAsWritten_andAnIdOnlyWriteStillGetsItsName() throws Exception {
        Long idA = registryId(NAME_A);
        Long idB = registryId(NAME_B);

        // premise, before the rollback: the triggers are in place and work, and a NULL id beside a name is refused (the NAME_ID CHECKs, 068's)
        chunk(1, null, idA);
        assertThat(chunkName(1)).as("premise: the 090 trigger fills the name of an id-only chunk").isEqualTo(NAME_A);
        assertThat(sqlState(() -> chunk(2, NAME_A, null))).as("premise: a chunk with a name and a NULL id").startsWith("23514").contains("chunks_collection_id_check");
        assertThat(sqlState(() -> centroid(2, NAME_A, null))).as("premise: a centroid with a name and a NULL id").startsWith("23514")
            .contains("taxonomy_centroids_collection_id_check");
        assertThat(sqlState(() -> topic("n", NAME_A, null))).as("premise: a topic with a name and a NULL id").startsWith("23514")
            .contains("topics_collection_id_check");
        assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "chunks_name_from_id")).as("premise: 090-1's function").isTrue();

        // the 068 rollbacks, newest first, as a Liquibase rollback of 068 alone would run them. 068-2 and 068-17 have an empty rollback and
        // are not replayable; 068-1 is last and fails on the id-twin foreign keys of vectors-072 that a rollback of 068 alone cannot get past
        // (it is not a 090 matter, and fails loud, not with a trigger error)
        List<String> ids = new ArrayList<>();
        for (int i = 1; i <= 19; i++) if (i != 2 && i != 17) ids.add("vectors-068-" + i);
        java.util.Collections.reverse(ids);
        int ok = 0;
        for (String id : ids) {
            String outcome = sqlState(() -> PgContainerHelper.replayChangesetRollback(su, P31CheckReplay.CHANGELOG, id));
            if (id.equals("vectors-068-1")) assertThat(outcome).as("068-1 fails on the vectors-072 foreign keys that depend on the registry keys")
                .startsWith("2BP01").contains("cannot drop constraint catalog_collections_tenant_collection_id");
            else {
                assertThat(outcome).as("the rollback of %s", id).isEqualTo("ok");
                ok++;
            }
        }
        assertThat(ok).as("non-vacuity: the 16 other replayable 068 rollbacks ran").isEqualTo(16);

        // the result: the triggers stay and are valid ...
        assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "chunks_name_from_id")).as("090-1's function is still there").isTrue();
        assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "taxonomy_centroids_name_from_id")).as("090-2's function is still there").isTrue();
        assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "topics_name_from_id")).as("090-7's function is still there").isTrue();

        // ... a NULL id beside a name is now accepted and stored as written (no 42703, no trigger error, name untouched, id NULL) ...
        assertThat(sqlState(() -> chunk(3, NAME_A, null))).as("a name-only chunk after the 068 rollback").isEqualTo("ok");
        assertThat(chunkName(3)).as("the trigger leaves the name of a NULL-id row").isEqualTo(NAME_A);
        assertThat(chunkId(3)).as("and does not invent an id").isNull();
        assertThat(sqlState(() -> centroid(3, NAME_B, null))).as("a name-only centroid after the 068 rollback").isEqualTo("ok");
        assertThat(ctx.select(TAXONOMY_CENTROIDS.COLLECTION_ID).from(TAXONOMY_CENTROIDS).where(TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT))
            .and(TAXONOMY_CENTROIDS.TOPIC_ID.eq(3L)).fetchOne(TAXONOMY_CENTROIDS.COLLECTION_ID)).isNull();
        assertThat(sqlState(() -> ctx.update(CHUNKS).set(CHUNKS.COLLECTION_ID, (Long) null).where(CHUNKS.TENANT_ID.eq(TENANT))
            .and(CHUNKS.CHASH.eq(chash(1))).execute())).as("an UPDATE that sets the id to NULL on a chunk after the 068 rollback").isEqualTo("ok");
        assertThat(chunkName(1)).as("the trigger leaves the name of a row whose id was cleared").isEqualTo(NAME_A);

        // ... and an id-only write still gets the registry's name, on INSERT and on an UPDATE that moves the id
        chunk(4, null, idB);
        assertThat(chunkName(4)).as("an id-only chunk after the 068 rollback still gets its name").isEqualTo(NAME_B);
        assertThat(sqlState(() -> ctx.update(CHUNKS).set(CHUNKS.COLLECTION_ID, idB).where(CHUNKS.TENANT_ID.eq(TENANT))
            .and(CHUNKS.CHASH.eq(chash(3))).execute())).isEqualTo("ok");
        assertThat(chunkName(3)).as("an UPDATE that gives a NULL-id row an id takes the registry's name for it").isEqualTo(NAME_B);

        // vectors-088's id-only CHECK on topics is above 068: its rollback is its own, and a topic with a NULL id is still refused
        assertThat(sqlState(() -> topic("m", NAME_A, null))).as("a topic with a NULL id after the 068 rollback (088-4's CHECK stays)")
            .startsWith("23514").contains("topics_collection_id_not_null");
        assertThat(sqlState(() -> topic("k", null, idA))).as("an id-only topic").isEqualTo("ok");
        assertThat(ctx.select(TOPICS.COLLECTION).from(TOPICS).where(TOPICS.TENANT_ID.eq(TENANT)).and(TOPICS.LABEL.eq("k")).fetchOne(TOPICS.COLLECTION))
            .as("the topic's name from its id").isEqualTo(NAME_A);
        // the other 090 shapes, after the rollback. A chunk child (catalog_document_chunks): its function reads the chunk of (tenant, id, chash,
        // model) FOR KEY SHARE and takes ITS name, so a chunk left under its old label (name A, id B, as a one-row rename leaves it, and now
        // writable because the id-only CHECK is gone) wins over the registry's label for B
        chunk(5, NAME_A, idB);
        childRow(5, 10, idB, null);
        assertThat(childName(10)).as("a chunk child written by id: the stored name of the chunk, not the registry's label for the id").isEqualTo(NAME_A);
        childRow(4, 11, idB, null);
        assertThat(childName(11)).as("a chunk child whose chunk is under the registry's label").isEqualTo(NAME_B);

        // a two-pair table (reembed_jobs): both pairs are filled from the registry by their own ids
        UUID job = UUID.nameUUIDFromBytes("p41rb-job".getBytes());
        ctx.insertInto(REEMBED_JOBS).set(REEMBED_JOBS.TENANT_ID, TENANT).set(REEMBED_JOBS.JOB_ID, job).set(REEMBED_JOBS.STATE, "planned")
            .set(REEMBED_JOBS.STARTED_AT, OffsetDateTime.now()).set(REEMBED_JOBS.UPDATED_AT, OffsetDateTime.now())
            .set(REEMBED_JOBS.SOURCE_COLLECTION_ID, idA).set(REEMBED_JOBS.TARGET_COLLECTION_ID, idB).execute();
        assertThat(reembedNames(job))
            .as("an id-only reembed job: each pair from its own id").containsExactly(NAME_A, NAME_B);

        // consequence (1) of the 090 header: a name BLANKED on a row that still has an id is restored from the registry (the trigger runs
        // before any CHECK), here on a topic and on one pair of the reembed job
        assertThat(sqlState(() -> ctx.update(TOPICS).set(TOPICS.COLLECTION, "").where(TOPICS.TENANT_ID.eq(TENANT)).and(TOPICS.LABEL.eq("k")).execute()))
            .as("a blanking UPDATE of an id-bearing topic").isEqualTo("ok");
        assertThat(ctx.select(TOPICS.COLLECTION).from(TOPICS).where(TOPICS.TENANT_ID.eq(TENANT)).and(TOPICS.LABEL.eq("k")).fetchOne(TOPICS.COLLECTION))
            .as("the blanked name is restored from the registry").isEqualTo(NAME_A);
        assertThat(sqlState(() -> ctx.update(REEMBED_JOBS).set(REEMBED_JOBS.SOURCE_COLLECTION, "").where(REEMBED_JOBS.TENANT_ID.eq(TENANT))
            .and(REEMBED_JOBS.JOB_ID.eq(job)).execute())).as("a blanking UPDATE of one pair").isEqualTo("ok");
        assertThat(reembedNames(job))
            .as("the blanked pair is restored, the other is as it was").containsExactly(NAME_A, NAME_B);
    }

    /** A catalog_document_chunks row for the chunk with chash(k), at position, written under the id (and the name, when given). */
    private void childRow(int k, int position, Long id, String name) {
        var s = ctx.insertInto(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, DOC)
            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, position).set(CATALOG_DOCUMENT_CHUNKS.CHASH, chash(k))
            .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, position).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, MODEL)
            .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, id);
        if (name != null) s = s.set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, name);
        s.execute();
    }

    private List<String> reembedNames(UUID job) {
        var r = ctx.select(REEMBED_JOBS.SOURCE_COLLECTION, REEMBED_JOBS.TARGET_COLLECTION).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(job)).fetchOne();
        return List.of(r.get(0, String.class), r.get(1, String.class));
    }

    private String childName(int position) {
        return ctx.select(CATALOG_DOCUMENT_CHUNKS.COLLECTION).from(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT))
            .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(DOC)).and(CATALOG_DOCUMENT_CHUNKS.POSITION.eq(position)).fetchOne(CATALOG_DOCUMENT_CHUNKS.COLLECTION);
    }
}
