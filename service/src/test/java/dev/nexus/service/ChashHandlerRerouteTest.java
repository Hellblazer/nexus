package dev.nexus.service;

import dev.nexus.service.db.CollectionIds;
import java.util.HexFormat;
import java.time.OffsetDateTime;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.Chash;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.testcontainers.containers.PostgreSQLContainer;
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
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-187 bead nexus-piwya.3 — /v1/chash/* wire-format coverage for the
 * reroute (the first end-to-end HTTP test of this surface; the .2 review
 * flagged that only repository-level coverage existed).
 *
 * <p>Pins the RDR-187 compatibility contract through the full stack
 * (HTTP → ChashHandler → ChashRepository → chunks tables):
 * <ol>
 *   <li>READ shapes are byte-compatible with the router era: lookup returns
 *       {@code {"rows":[{"collection","created_at"}],"chash"}} with
 *       second-precision UTC timestamps; registered_chashes / distinct
 *       collections / count / is_empty keep their keys</li>
 *   <li>RETIRED writes (upsert, upsert_many, import, delete_stale,
 *       delete_collection) answer 410 Gone with a body naming the
 *       retirement, and perform ZERO database work (nexus-piwya.11 — the
 *       no-op deprecation window closed with the nexus-piwya.9 DROP for the
 *       first four; delete_collection joined them at nexus-lgdel.l2, an
 *       orphan sweep finding zero production callers)</li>
 *   <li>validation still fails loud on the live routes: missing params 400,
 *       wrong method 405</li>
 *   <li>rename_collection is refused before the gate 3 latch (RDR-229 P4.0 stage B)</li>
 * </ol>
 *
 * <p>Hermetic: Testcontainers pgvector, port 0, requires Docker.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ChashHandlerRerouteTest {

    private static final String TOKEN = "chash-reroute-test-token-abc123";
    private static final String TENANT = dev.nexus.service.db.TenantConstants.DEFAULT_TENANT;

    private static final String COLL_384 = "wire-coll-384";
    private static final String COLL_768 = "wire-coll-768";
    private static final String MODEL_384 = "minilm-l6-v2-384";
    private static final String MODEL_768 = "bge-base-en-v15-768";

    private static final Chash MULTI = Chash.ofText("wire-multi");
    private static final Chash REF_ONLY = Chash.ofText("wire-ref-only");
    private static final Chash ABSENT = Chash.ofText("wire-absent");

    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() {};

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
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(
                DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "chash-reroute-test");

            // RDR-204 nexus-ft04v.4/.5: routed through PgContainerHelper.insertCollection.
            // RDR-225: a chunk carries its collection's model and a vector's width must be that model's
            // dimension, and these names carry no model token, so each registers under its model explicitly.
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, TENANT, COLL_384, MODEL_384);
            PgContainerHelper.insertCollection(ctx, TENANT, COLL_768, MODEL_768);
            chunk(su, 384, COLL_384, MULTI,    OffsetDateTime.parse("2026-07-02T08:00:01Z"));
            chunk(su, 768, COLL_768, MULTI,    OffsetDateTime.parse("2026-07-02T08:00:02Z"));
            chunk(su, 768, COLL_768, REF_ONLY, OffsetDateTime.parse("2026-07-02T08:00:03Z"));
        }

        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);

        service = new NexusService(0, TOKEN, svcDs);
        service.start();
        http = HttpClient.newHttpClient();
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (svcDs  != null) svcDs.close();
        if (pg     != null) pg.stop();
    }

    // ── READ shapes ──────────────────────────────────────────────────────────

    @Test
    @SuppressWarnings("unchecked")
    void lookup_wireShape_unchangedFromRouterEra() throws Exception {
        var resp = get("/v1/chash/lookup?chash=" + MULTI.toHex());
        assertThat(resp.statusCode()).isEqualTo(200);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body).containsOnlyKeys("rows", "chash");
        assertThat(body.get("chash")).isEqualTo(MULTI.toHex());
        List<Map<String, String>> rows = (List<Map<String, String>>) body.get("rows");
        assertThat(rows).hasSize(2);
        for (Map<String, String> row : rows) {
            assertThat(row).containsOnlyKeys("collection", "created_at");
            assertThat(row.get("created_at")).matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z");
        }
        assertThat(rows).extracting(r -> r.get("collection"))
            .containsExactlyInAnyOrder(COLL_384, COLL_768);
    }

    @Test
    @SuppressWarnings("unchecked")
    void lookup_unknownChash_emptyRows() throws Exception {
        var resp = get("/v1/chash/lookup?chash=" + ABSENT.toHex());
        assertThat(resp.statusCode()).isEqualTo(200);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat((List<Object>) body.get("rows")).isEmpty();
    }

    @Test
    @SuppressWarnings("unchecked")
    void readEndpoints_keysUnchanged() throws Exception {
        Map<String, Object> reg = mapper.readValue(
            get("/v1/chash/registered_chashes?collection=" + COLL_768).body(), MAP_T);
        assertThat(reg).containsOnlyKeys("chashes");
        assertThat((List<String>) reg.get("chashes"))
            .containsExactlyInAnyOrder(MULTI.toHex(), REF_ONLY.toHex());

        Map<String, Object> distinct = mapper.readValue(
            get("/v1/chash/distinct_collections").body(), MAP_T);
        assertThat(distinct).containsOnlyKeys("collections");
        assertThat((List<String>) distinct.get("collections"))
            .contains(COLL_384, COLL_768);

        Map<String, Object> count = mapper.readValue(
            get("/v1/chash/count_for_collection?collection=" + COLL_768).body(), MAP_T);
        assertThat(count).containsOnlyKeys("count");
        assertThat(count.get("count")).isEqualTo(2);

        Map<String, Object> empty = mapper.readValue(get("/v1/chash/is_empty").body(), MAP_T);
        assertThat(empty).containsOnlyKeys("empty");
        assertThat(empty.get("empty")).isEqualTo(false);
    }

    // ── RETIRED writes: 410 Gone + zero DB work (nexus-piwya.11) ─────────────

    @Test
    void upsert_isGone_withRetirementMessage() throws Exception {
        long before = chunkRowCount();
        var resp = post("/v1/chash/upsert",
            "{\"chash\":\"" + ABSENT.toHex() + "\",\"collection\":\"" + COLL_384 + "\"}");
        assertThat(resp.statusCode()).isEqualTo(410);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat((String) body.get("error"))
            .as("the 410 body must be self-diagnosing: name the retirement")
            .contains("RDR-187").contains("/v1/chash/upsert");
        assertThat(chunkRowCount()).as("no database work").isEqualTo(before);
        // The refused chash stays unresolvable — nothing was registered anywhere.
        Map<String, Object> lookup = mapper.readValue(
            get("/v1/chash/lookup?chash=" + ABSENT.toHex()).body(), MAP_T);
        assertThat((List<?>) lookup.get("rows")).isEmpty();
    }

    @Test
    void upsertMany_isGone() throws Exception {
        long before = chunkRowCount();
        var resp = post("/v1/chash/upsert_many",
            "{\"chashes\":[\"" + ABSENT.toHex() + "\",\"" + MULTI.toHex() + "\"]," +
            "\"collection\":\"" + COLL_384 + "\"}");
        assertThat(resp.statusCode()).isEqualTo(410);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat((String) body.get("error")).contains("RDR-187").contains("upsert_many");
        assertThat(chunkRowCount()).isEqualTo(before);
    }

    @Test
    void import_isGone() throws Exception {
        long before = chunkRowCount();
        var resp = post("/v1/chash/import",
            "{\"rows\":[{\"chash\":\"" + ABSENT.toHex() + "\",\"collection\":\"" + COLL_384 +
            "\",\"created_at\":\"2025-06-01T10:30:00Z\"}]}");
        assertThat(resp.statusCode()).isEqualTo(410);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat((String) body.get("error")).contains("RDR-187").contains("/v1/chash/import");
        assertThat(chunkRowCount()).isEqualTo(before);
    }

    @Test
    void deleteCollection_isGone() throws Exception {
        // nexus-lgdel.l2: delete_collection joins the retired-writes group —
        // an orphan sweep found zero production callers (the old client's
        // wrapper is deleted too). It was already a deprecated no-op that
        // never touched chunk content; the load-bearing assertion (content
        // survives) carries over unchanged, now against a 410 instead of a
        // 200 no-op body.
        long before = chunkRowCount();
        var resp = post("/v1/chash/delete_collection",
            "{\"collection\":\"" + COLL_768 + "\"}");
        assertThat(resp.statusCode()).isEqualTo(410);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat((String) body.get("error")).contains("delete_collection");
        assertThat(chunkRowCount())
            .as("the chash surface must NEVER escalate 'drop routing rows' into 'drop content'")
            .isEqualTo(before);
        // Content still resolves.
        Map<String, Object> lookup = mapper.readValue(
            get("/v1/chash/lookup?chash=" + REF_ONLY.toHex()).body(), MAP_T);
        assertThat((List<?>) lookup.get("rows")).hasSize(1);
    }

    @Test
    void deleteStale_isGone() throws Exception {
        long before = chunkRowCount();
        var resp = post("/v1/chash/delete_stale",
            "{\"chash\":\"" + MULTI.toHex() + "\",\"collection\":\"" + COLL_384 + "\"}");
        assertThat(resp.statusCode()).isEqualTo(410);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat((String) body.get("error")).contains("RDR-187").contains("delete_stale");
        assertThat(chunkRowCount()).isEqualTo(before);
    }

    // ── rename_collection before gate 3 ──────────────────────────────────────

    /**
     * RDR-229 P4.0 stage B (nexus-p2m1x.34): the re-home this route used to do is the retired name path (it moved chunks to another
     * collection's id and wrote the name column P4.1 drops). Before the gate 3 latch the route answers 409 {@code rename_refused} naming
     * the latch and touches nothing; past the latch it is a no-op that needs the registry rename first (pinned in
     * {@code CollectionRenameRefusalTest}, which latches its store).
     */
    @Test
    @SuppressWarnings("unchecked")
    void renameCollection_beforeGate3_isRefusedNamingTheLatch_andRehomesNothing() throws Exception {
        Chash renamed = Chash.ofText("wire-rename");
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, "wire-ren-src", MODEL_384);
            chunk(su, 384, "wire-ren-src", renamed, OffsetDateTime.parse("2026-07-02T08:00:04Z"));
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, "wire-ren-dst", MODEL_384);
        }
        var resp = post("/v1/chash/rename_collection",
            "{\"old\":\"wire-ren-src\",\"new\":\"wire-ren-dst\"}");
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(409);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body.get("reason")).isEqualTo("rename_refused");
        assertThat(body.get("missing")).isEqualTo("gate3_latch");

        Map<String, Object> lookup = mapper.readValue(
            get("/v1/chash/lookup?chash=" + renamed.toHex()).body(), MAP_T);
        List<Map<String, String>> rows = (List<Map<String, String>>) lookup.get("rows");
        assertThat(rows).extracting(r -> r.get("collection")).containsExactly("wire-ren-src");
    }

    // ── validation still fails loud during the window ────────────────────────

    @Test
    void validation_failsLoudOnLiveRoutes_and410WinsOnRetiredOnes() throws Exception {
        // Retired writes are 410 regardless of payload shape or method — the
        // route is gone; there is no validation tier left to reach.
        assertThat(post("/v1/chash/upsert",
            "{\"chash\":\"not-hex\",\"collection\":\"c\"}").statusCode()).isEqualTo(410);
        assertThat(post("/v1/chash/upsert_many",
            "{\"chashes\":[\"zz\"],\"collection\":\"c\"}").statusCode()).isEqualTo(410);
        assertThat(post("/v1/chash/import",
            "{\"rows\":[{\"chash\":\"beef\",\"collection\":\"c\"}]}").statusCode()).isEqualTo(410);
        assertThat(get("/v1/chash/upsert").statusCode()).isEqualTo(410);
        // delete_collection joined the retired group at nexus-lgdel.l2 — 410
        // regardless of payload shape, same as its siblings above.
        assertThat(post("/v1/chash/delete_collection", "{}").statusCode()).isEqualTo(410);
        // Live routes still validate loud.
        assertThat(get("/v1/chash/lookup").statusCode()).isEqualTo(400);
        assertThat(post("/v1/chash/lookup", "{}").statusCode()).isEqualTo(405);
    }

    // ── helpers ──────────────────────────────────────────────────────────────

    private void chunk(Connection su, int dim, String collection, Chash chash,
                       OffsetDateTime createdAt) throws Exception {
        // RDR-191 Phase 4 (repoint-batch lane F1): nexus.chunks_<dim> unified
        // into nexus.chunks -- table name is now fixed, dim selects the
        // target embedding_<dim> column instead.
        DSL.using(su, SQLDialect.POSTGRES).insertInto(CHUNKS)
            .set(CHUNKS.TENANT_ID, TENANT)
            .set(CHUNKS.COLLECTION, collection)
                .set(CHUNKS.COLLECTION_ID, CollectionIds.idOf(TENANT, collection))
            .set(CHUNKS.CHASH, HexFormat.of().parseHex(chash.toHex()))
            .set(CHUNKS.EMBEDDING_MODEL, dim == 384 ? MODEL_384 : MODEL_768)
            .set(CHUNKS.CHUNK_TEXT, "wire chunk " + chash.toHex().substring(0, 8))
            .set(VectorSeeds.chunkEmbedding(dim), VectorSeeds.vecXY(dim, 1f, 0f))
            .set(CHUNKS.CREATED_AT, createdAt)
            .execute();
    }

    /** Total chunk rows in the unified table — the no-op invariant. */
    private long chunkRowCount() throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchCount(CHUNKS);
        }
    }

    private HttpResponse<String> get(String path) throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + path))
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .GET()
            .build();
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
