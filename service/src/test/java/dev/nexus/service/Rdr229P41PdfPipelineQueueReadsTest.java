// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.AspectQueueDrain;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.PdfStubMetadataReads;
import dev.nexus.service.db.PipelineRepository;
import dev.nexus.service.db.PipelineRepository.PipelineRef;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.TupleRepository;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 stage B (nexus-p2m1x.34), the pdf stub, pipeline and retired-queue reads: each read runs on the schema the engine meets
 * after P4.1's drops, where a statement that still names a dropped column fails 42703. The rows are seeded on the pre-drop store through
 * the real writers and typed inserts (name and id both there), then {@link Rdr229PostDropReadStore} shapes the store in place.
 *
 * <p>Order matters and is declared: the POST2 test runs first (the chunk family's name columns are gone: {@code chunks.collection},
 * {@code catalog_document_chunks.collection}), then the store moves to the POST5 shape (every other drop-list column gone) for the rest.
 *
 * <p>Each read is run under both gates ({@code Gate3.never()} and a latched one): from the latch on the id arm is the only arm, and a
 * read that still renders a name column under either gate is a read that cannot survive the drop. Assertions are on the rows and values
 * read back, never on the absence of an error.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41PdfPipelineQueueReadsTest {

    private static final String TENANT = "p41-pdfpipe";
    private static final String MODEL = "bge-base-en-v15-768";
    private static final String KNOW_A = "knowledge__p41pdf-a__" + MODEL + "__v1";
    private static final String KNOW_B = "knowledge__p41pdf-b__" + MODEL + "__v1";
    private static final String KNOW_Q = "knowledge__p41pdf-q__" + MODEL + "__v1";
    private static final String KNOW_H = "knowledge__p41pdf-h__" + MODEL + "__v1";
    private static final String NOBODY = "knowledge__p41pdf-nobody__" + MODEL + "__v1";
    private static final String STUB = "{\"title\":\"\",\"content_hash\":\"deadbeefcafe0123\"}";
    private static final String HEALTHY = "{\"title\":\"A Paper\",\"content_hash\":\"deadbeefcafe0123\"}";
    private static final Gate3 LATCHED = () -> true;
    private static final List<Gate3> GATES = List.of(Gate3.never(), LATCHED);
    private static final ObjectMapper JSON = new ObjectMapper();

    private static final org.jooq.Table<?> QUEUE = DSL.table(DSL.name("nexus", "aspect_extraction_queue"));

    private Rdr229PostDropReadStore store;
    private long seq;
    private long pipelineA;
    private long pipelineB;

    @BeforeAll
    void bootAndSeed() throws Exception {
        store = Rdr229PostDropReadStore.boot();
        store.su(ctx -> {
            for (String c : List.of(KNOW_A, KNOW_B, KNOW_Q, KNOW_H)) {
                PgContainerHelper.insertCollection(ctx, TENANT, c);
            }
            return null;
        });
        // a stub pdf in A beside a healthy control, and a stub in B: the stub reads must count A's one and name its document
        pdf(KNOW_A, "broken", STUB);
        pdf(KNOW_A, "fine", HEALTHY);
        pdf(KNOW_B, "other-broken", STUB);
        // the pipeline ledger, written by the real writer on the pre-drop schema (both columns filled)
        try (var pool = pool()) {
            var pipelines = new PipelineRepository(new TenantScope(pool));
            pipelineA = pipelines.create(TENANT, "hash-a", "/p/a.pdf", KNOW_A, true).pipelineId();
            pipelineB = pipelines.create(TENANT, "hash-b", "/p/b.pdf", KNOW_B, true).pipelineId();
        }
        // the retired queue table, kept by an install that held rows: created as the migration owner does, id column stamped and checked
        createRetiredQueue();
        // documents the drain reads for a home, and one without a home
        store.su(ctx -> {
            document(ctx, "9.1.1", KNOW_H);
            document(ctx, "9.2.1", null);
            document(ctx, "9.3.1", null);
            document(ctx, "9.4.1", KNOW_H);
            document(ctx, "9.6.1", null);
            return null;
        });
    }

    @AfterAll
    void stop() {
        if (store != null) store.close();
    }

    // ── POST2: the chunk family's name columns are gone ─────────────────────────────────────────────────

    @Test
    @Order(1)
    void theStubMetadataReadCountsAndNamesTheStubOnTheSchemaAfterStep2() throws Exception {
        store.toPost2();
        assertStubsRead();
        assertTheLabelFormOfTheStubStatementReads();
    }

    // ── POST5: every other drop-list column is gone ─────────────────────────────────────────────────────

    @Test
    @Order(2)
    void theStubMetadataReadStillCountsAndNamesTheStubOnTheSchemaAfterStep5() throws Exception {
        store.toPost5KeepingRegistryText();
        assertStubsRead();
        assertTheLabelFormOfTheStubStatementReads();
    }

    @Test
    @Order(3)
    void aPipelineRowIsFoundByItsDocumentAndReadWhole_withTheCollectionLabelOfItsId() throws Exception {
        for (Gate3 gate : GATES) {
            var repo = new PipelineRepository(scope(), gate);
            assertThat(repo.resolve(TENANT, PipelineRef.byDocument("hash-a", KNOW_A, "/p/a.pdf")))
                .as("a by-document ref narrows by the collection's id").isEqualTo(pipelineA);
            assertThat(repo.resolve(TENANT, PipelineRef.byDocument("hash-a", KNOW_B, "/p/a.pdf")))
                .as("the same bytes and path in another collection is another ref").isNull();
            Map<String, Object> row = repo.get(TENANT, PipelineRef.byId(pipelineB));
            assertThat(row).as("the whole row, read without naming a dropped column").isNotNull();
            assertThat(row).containsEntry("content_hash", "hash-b").containsEntry("pdf_path", "/p/b.pdf")
                .containsEntry("collection", KNOW_B).containsEntry("status", "running");
            assertThat(row.get("collection_id")).isEqualTo(idOf(KNOW_B));
            var all = repo.listPipelines(TENANT);
            assertThat(all).extracting(r -> r.get("collection")).containsExactly(KNOW_A, KNOW_B);
            assertThat(all).extracting(r -> r.get("content_hash")).containsExactly("hash-a", "hash-b");
        }
    }

    @Test
    @Order(4)
    void theCollectionDeleteRemovesOnlyTheRowsOfTheCollectionItNames() throws Exception {
        for (Gate3 gate : GATES) {
            var repo = new PipelineRepository(scope(), gate);
            assertThat(repo.deleteForCollection(TENANT, NOBODY)).as("a label no registry row holds names no rows").isZero();
            assertThat(repo.listPipelines(TENANT)).as("and removed none").hasSize(gate == GATES.get(0) ? 2 : 1);
            if (gate == GATES.get(0)) {
                assertThat(repo.deleteForCollection(TENANT, KNOW_B)).as("B's one pipeline row").isEqualTo(1);
                assertThat(repo.listPipelines(TENANT)).extracting(r -> r.get("collection")).containsExactly(KNOW_A);
            }
        }
    }

    // ── the retired queue drain ─────────────────────────────────────────────────────────────────────────

    @Test
    @Order(5)
    void theQueueDrainReadsEachRowsCollectionByIdUnderBothGates_andSkipsARowWhoseIdNamesNothing() throws Exception {
        long dangling = 987_654_321L;
        enqueue("9.1.1", idOf(KNOW_Q), "/q/1.md");          // a home (KNOW_H) wins over the row's own collection
        enqueue("9.2.1", idOf(KNOW_Q), "/q/2.md");          // no home: the row's own collection id, by its current registry label
        enqueue("9.3.1", dangling, "/q/3.md");              // no home and an id no registry row holds: skipped, left in the table
        for (Gate3 gate : GATES) {
            long skippedBefore = AspectQueueDrain.skippedNoLiveCollection();
            var result = drain(gate).run();
            if (gate == GATES.get(0)) {
                assertThat(result.moved()).as("the two rows with a collection moved").isEqualTo(2);
                assertThat(result.rowsRetained()).as("the dangling row stays").isEqualTo(1);
                assertThat(tasks()).containsOnlyKeys("9.1.1", "9.2.1").containsEntry("9.1.1", KNOW_H).containsEntry("9.2.1", KNOW_Q);
                assertThat(AspectQueueDrain.skippedNoLiveCollection()).isGreaterThan(skippedBefore);
            } else {
                // the second gate: two more rows, the dangling one still stays
                assertThat(result.moved()).as("a second run moves the two new rows").isEqualTo(2);
                assertThat(tasks()).containsOnlyKeys("9.1.1", "9.2.1", "9.4.1", "9.6.1")
                    .containsEntry("9.4.1", KNOW_H).containsEntry("9.6.1", KNOW_Q);
                assertThat(result.rowsRetained()).isEqualTo(1);
            }
            if (gate == GATES.get(0)) {
                enqueue("9.4.1", idOf(KNOW_Q), "/q/4.md");
                enqueue("9.6.1", idOf(KNOW_Q), "/q/6.md");
            }
        }
        int left = store.<Integer>su(ctx -> ctx.fetchCount(QUEUE));
        assertThat(left).as("only the dangling row is left in the table").isEqualTo(1);
    }

    // ── helpers ─────────────────────────────────────────────────────────────────────────────────────────

    private void assertStubsRead() {
        for (Gate3 gate : GATES) {
            var page = new PdfStubMetadataReads(new CatalogRepository(scope()), gate).read(TENANT, 10);
            var a = page.collections().stream().filter(c -> c.collection().equals(KNOW_A)).findFirst().orElseThrow();
            var b = page.collections().stream().filter(c -> c.collection().equals(KNOW_B)).findFirst().orElseThrow();
            assertThat(a.stubChunks()).as("A has one stub beside a healthy control").isEqualTo(1);
            assertThat(a.examples()).containsExactly("file:///stubs/broken.pdf");
            assertThat(b.stubChunks()).isEqualTo(1);
            assertThat(b.examples()).containsExactly("file:///stubs/other-broken.pdf");
            assertThat(a.timedOut()).isFalse();
        }
    }

    /** The public statement a plan test explains, by the collection's label: it names the collection by the registry's id. */
    private void assertTheLabelFormOfTheStubStatementReads() throws Exception {
        var rows = scope().withTenant(TENANT, ctx -> PdfStubMetadataReads.query(ctx, TENANT, KNOW_A, MODEL, 11).fetch());
        assertThat(rows).extracting(r -> r.value1()).containsExactly("file:///stubs/broken.pdf");
        assertThat(rows).extracting(r -> r.value2()).containsExactly(1);
        long bId = idOf(KNOW_B);
        var byId = scope().withTenant(TENANT, ctx -> PdfStubMetadataReads.queryById(ctx, TENANT, bId, MODEL, 11).fetch());
        assertThat(byId).extracting(r -> r.value1()).containsExactly("file:///stubs/other-broken.pdf");
    }

    private TenantScope scope() {
        return new TenantScope(store.servicePool());
    }

    private com.zaxxer.hikari.HikariDataSource pool() {
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(store.container().getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(2);
        cfg.setAutoCommit(true);
        return new com.zaxxer.hikari.HikariDataSource(cfg);
    }

    private long idOf(String collection) throws Exception {
        return store.su(ctx -> ctx.select(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.COLLECTION_ID)
            .from(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
            .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME.eq(collection))
            .fetchOne(0, Long.class));
    }

    private void pdf(String collection, String name, String chunkMetadata) throws Exception {
        byte[] chash = new byte[32];
        chash[0] = (byte) (++seq >> 8);
        chash[1] = (byte) seq;
        chash[31] = 1;
        String tumbler = "7." + seq + ".1";
        store.su(ctx -> {
            String model = PgContainerHelper.collectionModel(ctx, TENANT, collection);
            ctx.insertInto(CHUNKS)
                .set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.COLLECTION, collection).set(CHUNKS.CHASH, chash)
                .set(CHUNKS.EMBEDDING_MODEL, model).set(CHUNKS.CHUNK_TEXT, "stub")
                .set(CHUNKS.COLLECTION_ID, CollectionIds.idOf(TENANT, collection))
                .set(CHUNKS.METADATA, JSONB.valueOf(chunkMetadata))
                .set(CHUNKS.EMBEDDING_768, VectorSeeds.vec(768, 0.1f)).execute();
            ctx.insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
                .set(CATALOG_DOCUMENTS.TITLE, "doc " + tumbler).set(CATALOG_DOCUMENTS.CONTENT_TYPE, "pdf")
                .set(CATALOG_DOCUMENTS.FILE_PATH, "/stubs/" + name + ".pdf").set(CATALOG_DOCUMENTS.SOURCE_URI, "file:///stubs/" + name + ".pdf")
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, collection)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CollectionIds.idOf(TENANT, collection))
                .set(CATALOG_DOCUMENTS.METADATA, JSONB.valueOf("{}")).execute();
            ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, tumbler)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0)
                .set(CATALOG_DOCUMENT_CHUNKS.CHASH, chash).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, collection)
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, CollectionIds.idOf(TENANT, collection)).execute();
            return null;
        });
    }

    private static void document(DSLContext ctx, String tumbler, String home) {
        var insert = ctx.insertInto(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, "doc " + tumbler);
        if (home != null) {
            insert.set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, home)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CollectionIds.idOf(TENANT, home));
        }
        insert.execute();
    }

    /**
     * {@code nexus.aspect_extraction_queue} as an install that kept it holds it on the pre-drop schema: the columns of aspects-001-5 and -002,
     * the stamped {@code collection_id} with its name/id CHECK, and the supporting index the id-twin check requires of a kept table. Created
     * by the migration owner, so its grants are the migration's default privileges.
     */
    private void createRetiredQueue() throws Exception {
        try (Connection c = DriverManager.getConnection(store.container().getJdbcUrl(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD)) {
            c.setAutoCommit(true);
            var ctx = DSL.using(c, SQLDialect.POSTGRES);
            var id = DSL.field(DSL.name("id"), SQLDataType.BIGINT.identity(true));
            var collection = DSL.field(DSL.name("collection"), String.class);
            var collectionId = DSL.field(DSL.name("collection_id"), Long.class);
            ctx.createTable(QUEUE)
                .column(id)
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

    /** One queued row, by id only (the shaped table has no name column). */
    private void enqueue(String docId, long collectionId, String path) throws Exception {
        store.su(ctx -> ctx.insertInto(QUEUE, DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection_id")),
                DSL.field(DSL.name("source_path")), DSL.field(DSL.name("doc_id")), DSL.field(DSL.name("status")),
                DSL.field(DSL.name("enqueued_at")), DSL.field(DSL.name("content_hash")))
            .values(DSL.val(TENANT), DSL.val(collectionId), DSL.val(path), DSL.val(docId), DSL.val("pending"),
                DSL.val(OffsetDateTime.now()), DSL.val("h-" + docId))
            .execute());
    }

    private AspectQueueDrain drain(Gate3 gate) {
        var scope = scope();
        var tuples = new TupleRepository(scope, TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L));
        return new AspectQueueDrain(scope, tuples,
            new AspectQueueDrain.AdminCensus(new AdminConnection(store.container().getJdbcUrl(), DmlUtilsTestFixtures.ADMIN,
                DmlUtilsTestFixtures.ADMIN_PASSWORD)),
            () -> List.of(TENANT), gate);
    }

    /** doc_id to the collection each dispatched task names. */
    private Map<String, String> tasks() throws Exception {
        Map<String, String> out = new LinkedHashMap<>();
        for (var body : store.su(ctx -> ctx.select(TUPLES.BODY).from(TUPLES).where(TUPLES.SUBSPACE.eq("aspects")).fetch(TUPLES.BODY))) {
            var node = JSON.readTree(body);
            out.put(node.get("doc_id").asText(), node.get("collection").asText());
        }
        return out;
    }
}
