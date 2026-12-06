package dev.nexus.service;

import dev.nexus.service.db.CollectionIds;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.TenantConstants;
import org.testcontainers.containers.PostgreSQLContainer;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-152 bead nexus-1di3r.1 — TaxonomyHandler chroma-free persist/read endpoint tests.
 *
 * <p>Proves the three new routes over the full service HTTP stack:
 * {@code GET /v1/taxonomy/rebuild/old_state}, {@code POST /v1/taxonomy/topics/persist_rebuild},
 * {@code POST /v1/taxonomy/topics/persist_discovered}. Asserts route wiring, JSON return-SHAPE
 * (snake_case keys the Python orchestrator reads), {@code JsonInclude.ALWAYS} keeping nullable
 * keys present, the REPLACE / existing-topics-guard semantics end-to-end, and auth.
 *
 * <p>Hermetic: embedded Postgres (Testcontainers), port 0, requires Docker.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TaxonomyPersistHandlerTest {

    private static final String TOKEN = "tax-persist-handler-test-token-abc123";
    private static final String SVC_ROLE = "svc_tax_persist_handler_test";
    private static final String SVC_PASS = "svc_tax_persist_handler_test_pass";
    private static final String TENANT = TenantConstants.DEFAULT_TENANT;

    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() {};
    private static final TypeReference<List<Map<String, Object>>> LIST_T = new TypeReference<>() {};

    PostgreSQLContainer<?> pg;
    NexusService service;
    HttpClient http;
    com.zaxxer.hikari.HikariDataSource svcDs;
    ObjectMapper mapper;

    @BeforeAll
    void startAll() throws Exception {
        mapper = new ObjectMapper();
        pg = PgContainerHelper.start();

        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(
                DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "test-bound");
        }

        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);

            // topic_assignments.doc_id enforces an FK to catalog_documents (nexus-b7v6i):
            // seed every doc_id this test uses as a tumbler under the default tenant.
            for (String tumbler : List.of(
                    "hd-disc-1", "hd-disc-2", "hd-rb-1", "hd-rb-2", "hd-rb-manual", "hd-os-manual")) {
                DSL.using(su, SQLDialect.POSTGRES).insertInto(CATALOG_DOCUMENTS)
                    .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT)
                    .set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
                    .set(CATALOG_DOCUMENTS.TITLE, "fixture: " + tumbler)
                    .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER).doNothing()
                    .execute();
            }
        }

        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);

        // RDR-229 P4.0 stage B: the store is latched (the id arbiters a latched upsert infers from, the name keys dropped, the latch row) and the
        // engine's rename readiness is complete: a collection rename is the registry's one-row rename, and this route's rename follows it as a no-op
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            CollectionRouteFixture.buildIdArbiters(ctx);
            LatchedRename.latch(ctx, false);   // production shape: the chunk name keys stay until P4.1
        }
        service = new NexusService(0, TOKEN, svcDs, null, null, null, null, null, null, System::getenv,
            () -> dev.nexus.service.db.PgSession.startupPciSettings().enabled(), null, null, () -> true,
            dev.nexus.service.datamove.RenameReadiness.ready());
        service.start();
        http = HttpClient.newHttpClient();

        // RDR-204 Phase 1 (bead nexus-ft04v.3): AuthFilter runs the per-tenant,
        // once-per-process ghost sweep on whichever request is TENANT's first
        // against this service instance -- several @Test methods below register
        // a collection via raw SQL and then POST to it; whichever runs first
        // (JUnit's default order is not declaration order) would have its POST
        // be that first request, letting the sweep delete the freshly
        // registered, still-chunkless collection out from under the write (see
        // BridgeAddressFieldsTest's identical fix). Burn the sweep here first,
        // once, for every @Test method uniformly.
        var warmup = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list"))
            .header("Authorization", "Bearer " + TOKEN)
            .GET().build();
        http.send(warmup, HttpResponse.BodyHandlers.ofString());
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (svcDs != null)   svcDs.close();
        if (pg != null)      pg.stop();
    }

    @Test
    void persistDiscovered_thenOldState_roundTripsShapeAndKeepsNullableKeys() throws Exception {
        String col = "knowledge__hpd";
        // RDR-194 P3d (nexus-tk070.p3d): topic_assignments_chunk_fk now requires
        // a matching nexus.chunks row for every doc_id this test assigns.
        seedChunk(col, hexChash("hd-disc-1"), 384);
        seedChunk(col, hexChash("hd-disc-2"), 384);
        var spec = Map.of(
            "label", "topic-a", "doc_count", 2, "terms", "[\"a\"]",
            "assigned_by", "hdbscan", "doc_ids", List.of(hexChash("hd-disc-1"), hexChash("hd-disc-2")));
        var body = mapper.writeValueAsString(Map.of("collection", col, "specs", List.of(spec)));

        var resp = post("/v1/taxonomy/topics/persist_discovered", body);
        assertThat(resp.statusCode()).isEqualTo(200);
        var ids = (List<?>) mapper.readValue(resp.body(), MAP_T).get("topic_ids");
        assertThat(ids).hasSize(1);

        // old_state read half: topic surfaces with all three keys (JsonInclude.ALWAYS).
        var os = mapper.readValue(
            get("/v1/taxonomy/rebuild/old_state?collection=" + col).body(), MAP_T);
        assertThat(os).containsOnlyKeys("old_topic_map", "manual_assignments");
        var topicMap = mapper.convertValue(os.get("old_topic_map"), LIST_T);
        assertThat(topicMap).hasSize(1);
        assertThat(topicMap.get(0)).containsOnlyKeys("id", "label", "review_status");
        assertThat(topicMap.get(0).get("label")).isEqualTo("topic-a");
        assertThat(topicMap.get(0).get("review_status")).isEqualTo("pending");
        // No manual assignments yet.
        assertThat(mapper.convertValue(os.get("manual_assignments"), LIST_T)).isEmpty();
    }

    @Test
    void persistDiscovered_existingGuard_returnsNoOp() throws Exception {
        String col = "knowledge__hpg";
        // RDR-204 Phase 1 (bead nexus-ft04v.7): topics_collection_fk is a REAL,
        // always-enforced FK now -- register the collection first.
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, col);
        }
        var spec = Map.of("label", "first", "doc_count", 0, "terms", "[]",
                          "assigned_by", "hdbscan", "doc_ids", List.of());
        post("/v1/taxonomy/topics/persist_discovered",
             mapper.writeValueAsString(Map.of("collection", col, "specs", List.of(spec))));

        // Second call must be a no-op (topics already exist).
        var spec2 = Map.of("label", "second", "doc_count", 0, "terms", "[]",
                           "assigned_by", "hdbscan", "doc_ids", List.of());
        var resp = post("/v1/taxonomy/topics/persist_discovered",
            mapper.writeValueAsString(Map.of("collection", col, "specs", List.of(spec2))));
        assertThat(resp.statusCode()).isEqualTo(200);
        assertThat((List<?>) mapper.readValue(resp.body(), MAP_T).get("topic_ids")).isEmpty();
    }

    @Test
    void persistRebuild_replaceSemanticsAndManualTransfer_endToEnd() throws Exception {
        String col = "knowledge__hrb";
        // RDR-194 P3d (nexus-tk070.p3d): topic_assignments_chunk_fk now requires
        // a matching nexus.chunks row for every doc_id this test assigns.
        seedChunk(col, hexChash("hd-rb-1"), 384);
        seedChunk(col, hexChash("hd-rb-2"), 384);
        seedChunk(col, hexChash("hd-rb-manual"), 384);
        // Seed an "old" topic via discover.
        var old = Map.of("label", "old", "doc_count", 1, "terms", "[]",
                         "assigned_by", "hdbscan", "doc_ids", List.of(hexChash("hd-rb-1")));
        post("/v1/taxonomy/topics/persist_discovered",
             mapper.writeValueAsString(Map.of("collection", col, "specs", List.of(old))));

        var specs = List.of(
            Map.of("label", "new-0", "doc_count", 2, "terms", "[\"x\"]",
                   "review_status", "pending", "assigned_by", "hdbscan",
                   "doc_ids", List.of(hexChash("hd-rb-1"), hexChash("hd-rb-2"))),
            Map.of("label", "new-1", "doc_count", 0, "terms", "[\"y\"]",
                   "review_status", "pending", "assigned_by", "hdbscan",
                   "doc_ids", List.of()));
        var body = mapper.writeValueAsString(Map.of(
            "collection", col, "specs", specs,
            "manual_transfers", Map.of(hexChash("hd-rb-manual"), 1)));

        var resp = post("/v1/taxonomy/topics/persist_rebuild", body);
        assertThat(resp.statusCode()).isEqualTo(200);
        var ids = (List<?>) mapper.readValue(resp.body(), MAP_T).get("topic_ids");
        assertThat(ids).hasSize(2);
        long secondId = ((Number) ids.get(1)).longValue();

        // Old topic gone, two new present, manual transfer applied to ids[1].
        var os = mapper.readValue(
            get("/v1/taxonomy/rebuild/old_state?collection=" + col).body(), MAP_T);
        var topicMap = mapper.convertValue(os.get("old_topic_map"), LIST_T);
        assertThat(topicMap).extracting(mm -> mm.get("label"))
            .containsExactlyInAnyOrder("new-0", "new-1");
        var manual = mapper.convertValue(os.get("manual_assignments"), LIST_T);
        assertThat(manual).hasSize(1);
        assertThat(manual.get(0).get("doc_id")).isEqualTo(hexChash("hd-rb-manual"));
        assertThat(((Number) manual.get(0).get("topic_id")).longValue()).isEqualTo(secondId);
    }

    @Test
    void oldState_missingCollectionParam_returns400() throws Exception {
        assertThat(get("/v1/taxonomy/rebuild/old_state").statusCode()).isEqualTo(400);
    }

    @Test
    void renameCollection_acceptsOldNewFields_andRepoints() throws Exception {
        // Contract guard (RDR-162 / nexus-pqatt): the rename_collection endpoint
        // takes "old"/"new" — the convention every other rename_collection handler
        // and every nexus HTTP client use. It was the lone "old_collection"/
        // "new_collection" outlier, which 400'd the cross-model ref-remap (the
        // first real caller). A test posting the wrong fields would 400; this one
        // posts the right fields and asserts the rename took effect end-to-end.
        // conformant names with their own owners: the registry's one-row rename keeps the tuple, and a tuple has one live collection, so the
        // non-conformant names the other tests here share (one tuple) could not be renamed to
        String oldCol = "knowledge__rnold__minilm-l6-v2-384__v1";
        String newCol = "knowledge__rnnew__minilm-l6-v2-384__v1";
        // RDR-229 P4.0 stage B: a collection rename is the registry's one-row rename (the id stays, the label moves, no topic or assignment row is
        // rewritten); the taxonomy route that follows it is a no-op that answers success with zero rows changed. The topic is on the collection's id,
        // so it resolves under the NEW label and not the old.
        seedChunk(oldCol, hexChash("rn-1"), 384);
        var spec = Map.of(
            "label", "rn-topic", "doc_count", 1, "terms", "[\"x\"]",
            "assigned_by", "hdbscan", "doc_ids", List.of(hexChash("rn-1")));
        assertThat(post("/v1/taxonomy/topics/persist_discovered",
            mapper.writeValueAsString(Map.of("collection", oldCol, "specs", List.of(spec))))
            .statusCode()).isEqualTo(200);
        var registryRename = post("/v1/catalog/collections/rename",
            mapper.writeValueAsString(Map.of("old_name", oldCol, "new_name", newCol)));
        assertThat(registryRename.statusCode()).as("setup: the registry's one-row rename: " + registryRename.body()).isEqualTo(200);

        // the route reads the "old"/"new" fields (the convention of every other rename_collection); a wrong-field body is the 400 below
        var resp = post("/v1/taxonomy/rename_collection",
            mapper.writeValueAsString(Map.of("old", oldCol, "new", newCol)));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        var counts = mapper.readValue(resp.body(), MAP_T);
        assertThat(((Number) counts.get("topics")).intValue()).as("nothing to rewrite: the topic is on the collection's id").isZero();

        // The topic resolves under the NEW label, not the old.
        var newState = mapper.convertValue(
            mapper.readValue(get("/v1/taxonomy/rebuild/old_state?collection=" + newCol).body(),
                MAP_T).get("old_topic_map"), LIST_T);
        assertThat(newState).hasSize(1);
        var oldState = mapper.convertValue(
            mapper.readValue(get("/v1/taxonomy/rebuild/old_state?collection=" + oldCol).body(),
                MAP_T).get("old_topic_map"), LIST_T);
        assertThat(oldState).isEmpty();
    }

    @Test
    void renameCollection_inTheOneRowRegime_refilesNothingAcrossModels_andRefusesAPairTheRegistryHasNotMoved() throws Exception {
        // RDR-225 (nexus-3wh8d.10 C1) had this route re-file a source collection's assignments under a target that holds the SAME chashes under the
        // TARGET's model (the RDR-162 cross-model ref-remap). That was the name path's work and it is retired (RDR-229 P4.0 stage B): from the latch
        // the route is the no-op that follows the registry's one-row rename, and a pair the registry has not renamed (two live collections, as a
        // cross-model remap names) is refused 409 rename_not_in_registry. Nothing is re-filed, under either model.
        String oldCol = "knowledge__rn-xm-old";
        String newCol = "knowledge__rn-xm-new";
        String oldModel = "voyage-code-3";
        String newModel = "bge-base-en-v15-768";
        seedChunk(oldCol, hexChash("rn-xm-1"), 1024, oldModel);
        seedChunk(newCol, hexChash("rn-xm-1"), 768, newModel);
        var spec = Map.of(
            "label", "rn-xm-topic", "doc_count", 1, "terms", "[\"x\"]",
            "assigned_by", "hdbscan", "doc_ids", List.of(hexChash("rn-xm-1")));
        assertThat(post("/v1/taxonomy/topics/persist_discovered",
            mapper.writeValueAsString(Map.of("collection", oldCol, "specs", List.of(spec))))
            .statusCode()).isEqualTo(200);
        assertThat(assignmentModels(oldCol)).containsExactly(oldModel);

        var resp = post("/v1/taxonomy/rename_collection",
            mapper.writeValueAsString(Map.of("old", oldCol, "new", newCol)));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(409);
        assertThat(mapper.readValue(resp.body(), MAP_T).get("reason")).isEqualTo("rename_not_in_registry");
        assertThat(assignmentModels(oldCol)).as("the assignment stays on the source with its own model").containsExactly(oldModel);
        assertThat(assignmentModels(newCol)).as("and nothing is filed under the target").isEmpty();
    }

    @Test
    void renameCollection_missingFields_returns400() throws Exception {
        // The wrong field names (the old outlier contract) must be rejected loud.
        assertThat(post("/v1/taxonomy/rename_collection",
            mapper.writeValueAsString(Map.of("old_collection", "a", "new_collection", "b")))
            .statusCode()).isEqualTo(400);
    }

    @Test
    void auth_401OnMissingToken() throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort()
                + "/v1/taxonomy/rebuild/old_state?collection=knowledge__x"))
            .header("X-Nexus-Tenant", TENANT)
            .GET().build();
        assertThat(http.send(req, HttpResponse.BodyHandlers.ofString()).statusCode()).isEqualTo(401);
    }

    // ── Helpers ─────────────────────────────────────────────────────────────────

    /**
     * Insert a minimal nexus.chunks row (RDR-194 P3d, nexus-tk070.p3d): every
     * topic_assignments row now requires a matching (tenant_id, source_collection,
     * doc_id) -> chunks(tenant_id, collection, chash) parent via
     * topic_assignments_chunk_fk. Also registers the collection (ON CONFLICT DO
     * NOTHING).
     */
    private void seedChunk(String collection, String chashHex, int dim) throws Exception {
        seedChunk(collection, chashHex, dim, dim == 384 ? "minilm-l6-v2-384" : "bge-base-en-v15-768");
    }

    private void seedChunk(String collection, String chashHex, int dim, String model) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            // RDR-204 nexus-ft04v.4/.5: routed through PgContainerHelper.insertCollection.
            // RDR-225: the collection's model fixes the width of its vectors, so the model is the one whose
            // dimension is `dim` (these collection names are not conformant, so the helper's name-derived
            // default would be the 768-wide model).
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, collection, model);
            DSL.using(su, SQLDialect.POSTGRES).insertInto(CHUNKS)
                .set(CHUNKS.TENANT_ID, TENANT)
                .set(CHUNKS.COLLECTION, collection)
                .set(CHUNKS.COLLECTION_ID, CollectionIds.idOf(TENANT, collection))
                .set(CHUNKS.CHASH, java.util.HexFormat.of().parseHex(chashHex))
                .set(CHUNKS.EMBEDDING_MODEL, model)
                .set(CHUNKS.CHUNK_TEXT, "persist-test chunk")
                .set(VectorSeeds.chunkEmbedding(dim), VectorSeeds.vec(dim, 0.1f))
                .onConflict(CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL).doNothing()
                .execute();
        }
    }

    private List<String> assignmentModels(String collection) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES)
                .select(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL).from(TOPIC_ASSIGNMENTS)
                .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(TENANT)).and(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION.eq(collection))
                .fetch(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL);
        }
    }

    /** Genuine 64-lowercase-hex sha256 chash — required for topic_assignments.doc_id
     *  (bytea since nexus-tk070.p3c; doc_ids/manual_transfers keys here flow into it
     *  via TaxonomyRepository.persistDiscoveredTopics/persistRebuildTopics). */
    private static String hexChash(String seed) {
        try {
            byte[] digest = java.security.MessageDigest.getInstance("SHA-256")
                .digest(seed.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            return java.util.HexFormat.of().formatHex(digest);
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private HttpResponse<String> get(String path) throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + path))
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> post(String path, String body) throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + path))
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(body))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }
}
