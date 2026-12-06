// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionIds;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, P41-R), the behaviour half of the {@code Gate3.never()} audit for {@code AspectQueueDrain}: the drain as the ENGINE
 * builds it ({@code NexusService.aspectQueueDrain(AdminConnection)}, the method {@code Main} calls, which hands the drain the service's own gate 3),
 * on a store the real engine took to the latched start and that is then shaped to POST5, reads each queued row's collection BY ID. The drain here is
 * not hand-built ({@code Rdr229P41PdfPipelineQueueReadsTest} builds its own under both gates); the engine's wiring gives it the gate, and on POST5 a
 * statement that still named {@code aspect_extraction_queue.collection} would fail 42703, so a drain on {@code Gate3.never()} could not do this.
 *
 * <p>The other three classes of the audit have their engine-wired post-drop evidence in {@code Rdr229P40StageBReadGateIntegrationTest} (the
 * {@code /v1/catalog}, {@code /v1/aspects} and {@code /v1/chash} READ rows of {@code rdr229/p40b-routes.tsv}, at the latched control, POST2 and POST5,
 * through the engine's routes: {@code CatalogRepository}, {@code AspectRepository}, {@code ChashRepository} as {@code NexusService} builds them).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41AspectQueueDrainEngineWiringIntegrationTest {

    private static final String TENANT = "p41aqdrain";
    private static final String LIVE = "knowledge__p41aqdrain__minilm-l6-v2-384__v2";
    private static final String TOMB = "knowledge__p41aqdrain__minilm-l6-v2-384__v1";
    private static final org.jooq.Table<?> QUEUE = DSL.table(DSL.name("nexus", "aspect_extraction_queue"));
    private static final ObjectMapper JSON = new ObjectMapper();

    private Rdr229LatchedStore store;
    private Rdr229LatchedStore.World world;

    @BeforeAll
    void reachTheLatchedStartAndSeed() throws Exception {
        store = Rdr229LatchedStore.reachServingWithTuples();
        world = store.seedWorld(TENANT, LIVE, TOMB);
        store.stopEngine();
        try (Connection su = store.superuser()) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            // a document with a home (the home wins) and one with none (the row's own collection id decides)
            ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "9.1.1")
                .set(CATALOG_DOCUMENTS.TITLE, "doc 9.1.1").set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, LIVE)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, world.liveId()).execute();
            ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "9.2.1")
                .set(CATALOG_DOCUMENTS.TITLE, "doc 9.2.1").execute();
            ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "9.3.1")
                .set(CATALOG_DOCUMENTS.TITLE, "doc 9.3.1").execute();
        }
        createRetiredQueue();
        enqueue("9.1.1", world.liveId(), "/q/1.md");
        enqueue("9.2.1", world.liveId(), "/q/2.md");
        enqueue("9.3.1", 987_654_321L, "/q/3.md");   // an id no registry row holds: skipped, left in the table
        try (Connection su = store.superuser()) {
            Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);
        }
        store.restartEngine();
        assertThat(Rdr229P40bRoutes.floorProblems(Rdr229P40bRoutes.awaitFloor(store, Duration.ofSeconds(90))))
            .as("the engine's boot floor holds on POST5").isEmpty();
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    @Test
    void theEngineBuiltDrainMovesEachRowByIdOnPost5_andLeavesTheOneWhoseIdNamesNothing() throws Exception {
        try (Connection su = store.superuser()) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("POST5: the chunk family's name column is gone").isFalse();
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "aspect_extraction_queue", "collection")).as("POST5: the queue's name column is gone").isFalse();
            assertThat(ctx.fetchCount(QUEUE)).as("three rows queued").isEqualTo(3);
        }
        NexusService service = store.engine().service();
        assertThat(store.engine().gate3Holds()).as("the engine's gate 3 holds (the service hands this gate to the drain)").isTrue();

        service.aspectQueueDrain(store.admin());          // the public method Main calls: the drain is built from the service's own tenant scope and gate 3
        var result = service.runAspectQueueDrain();       // the scheduled task's body

        assertThat(result).as("the engine-bound drain ran").isNotNull();
        assertThat(result.moved()).as("the two rows with a collection moved").isEqualTo(2);
        assertThat(result.rowsRetained()).as("the dangling row stays").isEqualTo(1);
        assertThat(tasks()).containsOnlyKeys("9.1.1", "9.2.1").containsEntry("9.1.1", LIVE).containsEntry("9.2.1", LIVE);
        try (Connection su = store.superuser()) {
            assertThat(DSL.using(su, SQLDialect.POSTGRES).fetchCount(QUEUE)).as("only the dangling row is left in the table").isEqualTo(1);
        }
        assertThat(service.aspectQueueDrainStatus()).isSameAs(result);
    }

    private void createRetiredQueue() throws Exception {
        try (Connection c = DriverManager.getConnection(store.container().getJdbcUrl(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD)) {
            c.setAutoCommit(true);
            var ctx = DSL.using(c, SQLDialect.POSTGRES);
            var collection = DSL.field(DSL.name("collection"), String.class);
            var collectionId = DSL.field(DSL.name("collection_id"), Long.class);
            ctx.createTable(QUEUE)
                .column(DSL.field(DSL.name("id"), SQLDataType.BIGINT.identity(true)))
                .column("tenant_id", SQLDataType.CLOB.nullable(false))
                .column("collection", SQLDataType.CLOB.nullable(false))
                .column("collection_id", SQLDataType.BIGINT)
                .column("source_path", SQLDataType.CLOB.nullable(false))
                .column("doc_id", SQLDataType.CLOB.nullable(false).defaultValue(""))
                .column("content_hash", SQLDataType.CLOB.nullable(false).defaultValue(""))
                .column("content", SQLDataType.CLOB.nullable(false).defaultValue(""))
                .column("status", SQLDataType.CLOB.nullable(false).defaultValue("pending"))
                .column("retry_count", SQLDataType.INTEGER.nullable(false).defaultValue(0))
                .column("enqueued_at", SQLDataType.TIMESTAMPWITHTIMEZONE.nullable(false))
                .column("next_retry_at", SQLDataType.TIMESTAMPWITHTIMEZONE)
                .column("last_attempt_at", SQLDataType.TIMESTAMPWITHTIMEZONE)
                .column("last_error", SQLDataType.CLOB)
                .constraint(DSL.constraint(DSL.name("aspect_queue_pk")).primaryKey(DSL.name("id")))
                .constraint(DSL.constraint(DSL.name("aspect_extraction_queue_collection_id_check"))
                    .check(DSL.field(DSL.nullif(collection, "").isNull()).eq(DSL.field(collectionId.isNull()))))
                .execute();
            ctx.createIndex(DSL.name("idx_aspect_queue_collection_id")).on(QUEUE, DSL.field(DSL.name("tenant_id")), collectionId).execute();
        }
    }

    /** One queued row on the pre-drop table: the name and the id both (the name/id CHECK ties them). */
    private void enqueue(String docId, long collectionId, String path) throws Exception {
        try (Connection su = store.superuser()) {
            DSL.using(su, SQLDialect.POSTGRES).insertInto(QUEUE, DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection")),
                    DSL.field(DSL.name("collection_id")), DSL.field(DSL.name("source_path")), DSL.field(DSL.name("doc_id")),
                    DSL.field(DSL.name("status")), DSL.field(DSL.name("enqueued_at")), DSL.field(DSL.name("content_hash")))
                .values(DSL.val(TENANT), DSL.val(collectionId == world.liveId() ? LIVE : "knowledge__p41aqdrain__gone"), DSL.val(collectionId), DSL.val(path), DSL.val(docId),
                    DSL.val("pending"), DSL.val(OffsetDateTime.now()), DSL.val("h-" + docId)).execute();
        }
    }

    /** doc_id to the collection each dispatched task names. */
    private Map<String, String> tasks() throws Exception {
        Map<String, String> out = new LinkedHashMap<>();
        try (Connection su = store.superuser()) {
            for (var body : DSL.using(su, SQLDialect.POSTGRES).select(TUPLES.BODY).from(TUPLES).where(TUPLES.SUBSPACE.eq("aspects")).fetch(TUPLES.BODY)) {
                var node = JSON.readTree(body);
                out.put(node.get("doc_id").asText(), node.get("collection").asText());
            }
        }
        return out;
    }
}
