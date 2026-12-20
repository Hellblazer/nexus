// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.CrossEncoderReranker;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.VoyageReranker;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.ConcurrentLinkedQueue;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-188 bead nexus-9o6y2.4 — Testcontainers integration suite for the fused
 * rerank stage: real pgvector rows under RLS, the REAL {@link VoyageReranker}
 * against a scripted fake Voyage upstream, the real HTTP surface end to end.
 *
 * <p>The contract locked here for the P2 client repoint:
 * <ul>
 *   <li><b>Success</b>: {@code {"results": [...], "rerank_degraded": false,
 *       "rerank_model": ...}}, rows REORDERED by relevance (the fixture's fake
 *       scores invert distance order, so a silently-skipped rerank cannot
 *       pass), each row carrying {@code rerank_score}.</li>
 *   <li><b>Degrade is LOUD and structured</b>: upstream 5xx-exhaustion and
 *       auth rejection both serve 200 with distance-order rows PLUS
 *       {@code rerank_degraded=true} + {@code rerank_error} — never a silent
 *       input-order fallback (the retired client anti-pattern), never a
 *       rerank-failure-poisons-search 5xx.</li>
 *   <li><b>Cross-encoder path</b>: with no Voyage anywhere server-side, the
 *       local scorer serves the same envelope (gated on the ~91MB artifact
 *       being provisioned; skips on CI).</li>
 *   <li><b>Legacy shape untouched</b>: no {@code rerank} field → bare array.</li>
 * </ul>
 *
 * <p>Hermetic + deterministic: Testcontainers pgvector, FakeEmbedder unit
 * vectors (exact distances), scripted upstream, port 0 everywhere, retry base
 * 10ms.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class RerankStageIntegrationTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {};

    private static final String TOKEN  = "rdr188-stage-token-0123456789abcdef";
    private static final String TENANT = "rdr188-tenant";

    private static final String COL = "knowledge__rdr188stage__voyage-context-3__v1";
    private static final String Q   = "tenant isolation policy";

    private static final String DOC_NEAR = "the tenant isolation policy guards every row";
    private static final String DOC_MID  = "tenant isolation policy enforcement in postgres";
    private static final String DOC_FAR  = "a tenant isolation policy for vector chunks";

    private static final String C1 = "10" + "0".repeat(62);   // distance 0.0 (nearest)
    private static final String C2 = "20" + "0".repeat(62);   // distance 0.2
    private static final String C3 = "30" + "0".repeat(62);   // distance 0.4 (farthest)

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    PgVectorRepository pgRepo;

    HttpServer fakeVoyage;
    final ConcurrentLinkedQueue<Object[]> voyageResponses = new ConcurrentLinkedQueue<>();
    volatile String lastVoyageRequest;   // body of the newest request the fake upstream saw

    NexusService svcVoyage;   // fused stage → real VoyageReranker → fake upstream
    NexusService svcNone;     // no reranker wired
    NexusService svcCross;    // local cross-encoder (test gated on artifact presence)
    HttpClient http;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(
                DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "rdr188-stage-test");
        }

        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername("nexus_svc");
        cfg.setPassword("nexus_svc_pass");
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);

        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(1024);
        embedder.register(Q,        1.0f, 0.0f);
        embedder.register(DOC_NEAR, 1.0f, 0.0f);
        embedder.register(DOC_MID,  0.8f, 0.6f);
        embedder.register(DOC_FAR,  0.6f, 0.8f);
        pgRepo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder);

        // Scripted fake Voyage /v1/rerank upstream (same idiom as VoyageRerankerTest).
        fakeVoyage = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        fakeVoyage.createContext("/v1/rerank", exchange -> {
            lastVoyageRequest = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
            Object[] scripted = voyageResponses.poll();
            int status = scripted == null ? 200 : (Integer) scripted[0];
            byte[] body = (scripted == null ? "{\"data\": []}" : (String) scripted[1])
                    .getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, body.length);
            try (OutputStream os = exchange.getResponseBody()) { os.write(body); }
        });
        fakeVoyage.start();
        String fakeUrl = "http://127.0.0.1:" + fakeVoyage.getAddress().getPort() + "/v1/rerank";

        svcVoyage = new NexusService(0, TOKEN, svcDs, null, pgRepo,
                new VoyageReranker("test-key", "rerank-2.5", fakeUrl, 10L, Optional.empty()));
        svcVoyage.start();
        svcNone = new NexusService(0, TOKEN, svcDs, null, pgRepo);
        svcNone.start();
        svcCross = new NexusService(0, TOKEN, svcDs, null, pgRepo, new CrossEncoderReranker());
        svcCross.start();
        http = HttpClient.newHttpClient();

        // RDR-204 Phase 1 (bead nexus-ft04v.3): AuthFilter runs the per-tenant,
        // once-per-process ghost sweep on whichever request is TENANT's first
        // against a given NexusService instance -- registering COL and then
        // making the upsert-chunks POST below THAT first request would let the
        // sweep find COL freshly registered with zero chunks and delete it
        // out from under the write (see BridgeAddressFieldsTest's identical
        // fix). Burn the sweep on svcVoyage with a harmless GET first, THEN
        // register COL, THEN upsert.
        var warmup = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + svcVoyage.getPort() + "/v1/catalog/collections/list"))
            .header("Authorization", "Bearer " + TOKEN)
            .GET().build();
        http.send(warmup, HttpResponse.BodyHandlers.ofString());

        // RDR-204 Phase 1 (bead nexus-ft04v.7): chunks_collection_fk is a REAL,
        // always-enforced FK now -- PgVectorRepository's stub-insert is retired.
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, COL);

            // Fixture rows: distances 0.0 / 0.2 / 0.4 → distance order C1, C2, C3.
            // RDR-223 P3.1 (nexus-z0o2p.23): seeded with substrate SQL, not the
            // upsert-chunks POST -- the engine refuses that route's ownerless writes
            // from Phase 3 on, and these chunks have no owner until ownChunks below.
            // The vectors are the same FakeEmbedder ones the route would have stored.
            PgContainerHelper.insertChunks(DSL.using(su, SQLDialect.POSTGRES), TENANT, COL,
                List.of(C1, C2, C3), List.of(DOC_NEAR, DOC_MID, DOC_FAR),
                List.of(Map.of(), Map.of(), Map.of()), embedder);
        }

        // RDR-192 Step 5 (nexus-wbfpw.10): search/hybrid-search now require a live
        // own-collection manifest owner (live(c)) -- these chunks have no manifest
        // row at all, so give them one.
        new TenantScope(svcDs).withTenant(TENANT, ctx -> {
            PgContainerHelper.ownChunks(ctx, TENANT, COL, C1, C2, C3);
            return null;
        });
    }

    @AfterAll
    void stopAll() {
        if (svcVoyage  != null) svcVoyage.stop();
        if (svcNone    != null) svcNone.stop();
        if (svcCross   != null) svcCross.stop();
        if (fakeVoyage != null) fakeVoyage.stop(0);
        if (svcDs      != null) svcDs.close();
        if (pg         != null) pg.stop();
    }

    @BeforeEach
    void clearScript() {
        voyageResponses.clear();
    }

    // ── Helpers ──────────────────────────────────────────────────────────────

    private HttpResponse<String> post(NexusService svc, String path, Object body) throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + svc.getPort() + path))
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body)))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private Map<String, Object> postOk(NexusService svc, String path, Object body) throws Exception {
        var resp = post(svc, path, body);
        assertThat(resp.statusCode()).as("%s (body: %s)", path, resp.body()).isEqualTo(200);
        return MAPPER.readValue(resp.body(), MAP_TYPE);
    }

    private void scriptVoyage(int status, String body) {
        voyageResponses.add(new Object[] {status, body});
    }

    private static String voyageScores(String entries) {
        return "{\"object\": \"list\", \"data\": [" + entries + "], "
                + "\"model\": \"rerank-2.5\", \"usage\": {\"total_tokens\": 7}}";
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> results(Map<String, Object> envelope) {
        return (List<Map<String, Object>>) envelope.get("results");
    }

    private static Map<String, Object> searchBody(Object... extra) {
        var body = new java.util.LinkedHashMap<String, Object>();
        body.put("query", Q);
        body.put("collections", List.of(COL));
        body.put("n_results", 3);
        for (int i = 0; i < extra.length; i += 2) body.put((String) extra[i], extra[i + 1]);
        return body;
    }

    // ── Success: reorder is real, not a passthrough ──────────────────────────

    @Test
    void voyageRerankReordersRowsAgainstDistanceOrder() throws Exception {
        // Fake scores INVERT distance order (farthest doc scored highest): a
        // stage that silently skipped reranking would return C1,C2,C3 and fail.
        scriptVoyage(200, voyageScores(
                "{\"index\": 2, \"relevance_score\": 0.95}, "
                + "{\"index\": 1, \"relevance_score\": 0.5}, "
                + "{\"index\": 0, \"relevance_score\": 0.05}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(env.get("rerank_model")).isEqualTo("rerank-2.5");
        List<Map<String, Object>> rows = results(env);
        assertThat(rows).extracting(r -> r.get("id")).containsExactly(C3, C2, C1);
        assertThat(rows).extracting(r -> r.get("rerank_score"))
                .containsExactly(0.95, 0.5, 0.05);
        // Distance survives on the rows (the client shows both signals).
        assertThat((Double) rows.get(2).get("distance")).isLessThan(1e-6);
    }

    @Test
    void rerankTopKTruncatesToBestScored() throws Exception {
        scriptVoyage(200, voyageScores("{\"index\": 2, \"relevance_score\": 0.9}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true, "rerank_top_k", 1));

        assertThat(results(env)).extracting(r -> r.get("id")).containsExactly(C3);
    }

    @SuppressWarnings("unchecked")
    private int voyageDocumentCount() throws Exception {
        return ((List<Object>) MAPPER.readValue(lastVoyageRequest, MAP_TYPE).get("documents")).size();
    }

    @Test
    void rerankMaxCandidatesLimitsTheDocumentsScoredAndKeepsEveryRow() throws Exception {
        // Cap 2 of 3 rows: only the 2 nearest reach the upstream scorer; the third
        // (C3, the farthest) stays in the response, unscored, behind the scored rows.
        scriptVoyage(200, voyageScores(
                "{\"index\": 1, \"relevance_score\": 0.9}, {\"index\": 0, \"relevance_score\": 0.2}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true, "rerank_max_candidates", 2));

        assertThat(voyageDocumentCount()).isEqualTo(2);
        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        List<Map<String, Object>> rows = results(env);
        assertThat(rows).extracting(r -> r.get("id")).containsExactly(C2, C1, C3);
        assertThat(rows.get(2)).doesNotContainKey("rerank_score");
    }

    @Test
    void searchPerCollectionHonoursRerankMaxCandidates() throws Exception {
        // The per-collection route calls the four-argument RerankStage.apply; dropping the
        // last argument there falls through to the three-argument overload and scores every
        // row, which only the document count at the upstream scorer shows.
        var perCollection = new java.util.LinkedHashMap<String, Object>();
        perCollection.put("query", Q);
        perCollection.put("collections", List.of(COL));
        perCollection.put("per_collection_k", 3);
        perCollection.put("limit", 10);
        perCollection.put("rerank", true);

        // Control: no cap, every one of the 3 rows reaches the scorer.
        scriptVoyage(200, voyageScores(
                "{\"index\": 2, \"relevance_score\": 0.95}, {\"index\": 1, \"relevance_score\": 0.5}, "
                + "{\"index\": 0, \"relevance_score\": 0.05}"));
        postOk(svcVoyage, "/v1/vectors/search-per-collection", perCollection);
        assertThat(voyageDocumentCount()).isEqualTo(3);

        // Cap 2 of 3: only 2 documents reach the scorer; the third row stays, unscored, last.
        perCollection.put("rerank_max_candidates", 2);
        scriptVoyage(200, voyageScores(
                "{\"index\": 1, \"relevance_score\": 0.9}, {\"index\": 0, \"relevance_score\": 0.2}"));
        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search-per-collection", perCollection);

        assertThat(voyageDocumentCount()).isEqualTo(2);
        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        List<Map<String, Object>> rows = results(env);
        assertThat(rows).extracting(r -> r.get("id")).containsExactly(C2, C1, C3);
        assertThat(rows.get(2)).doesNotContainKey("rerank_score");
    }

    @Test
    void rerankMaxCandidatesAboveTheRowCountScoresEveryRow() throws Exception {
        scriptVoyage(200, voyageScores(
                "{\"index\": 2, \"relevance_score\": 0.95}, {\"index\": 1, \"relevance_score\": 0.5}, "
                + "{\"index\": 0, \"relevance_score\": 0.05}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true, "rerank_max_candidates", 30));

        assertThat(voyageDocumentCount()).isEqualTo(3);
        assertThat(results(env)).extracting(r -> r.get("id")).containsExactly(C3, C2, C1);
    }

    @Test
    void rerankMaxCandidatesWithoutRerankOrBelowOneIsA400() throws Exception {
        var noRerank = post(svcVoyage, "/v1/vectors/search", searchBody("rerank_max_candidates", 2));
        assertThat(noRerank.statusCode()).isEqualTo(400);
        assertThat(noRerank.body()).contains("rerank_max_candidates");

        var zero = post(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true, "rerank_max_candidates", 0));
        assertThat(zero.statusCode()).isEqualTo(400);
        assertThat(zero.body()).contains("rerank_max_candidates");
    }

    @Test
    void hybridSearchDoesNotScoreTheRowsInRerankSkipIdsAndReturnsThemUnscoredLast() throws Exception {
        // GH #1716: the nearest row (C1) is one the caller holds already. Only C2 and C3 reach the scorer.
        scriptVoyage(200, voyageScores(
                "{\"index\": 1, \"relevance_score\": 0.9}, {\"index\": 0, \"relevance_score\": 0.2}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/hybrid-search",
                searchBody("rerank", true, "rerank_skip_ids", List.of(C1)));

        assertThat(voyageDocumentCount()).isEqualTo(2);
        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        List<Map<String, Object>> rows = results(env);
        assertThat(rows).extracting(r -> r.get("id")).containsExactly(C3, C2, C1);
        assertThat(rows.get(2)).doesNotContainKey("rerank_score");
    }

    @Test
    void hybridSearchWithEveryRowInRerankSkipIdsIsNotADegrade() throws Exception {
        // GH #1716: the caller holds every row, so nothing is scored and the scripted Voyage reply is never used.
        scriptVoyage(200, voyageScores("{\"index\": 0, \"relevance_score\": 0.9}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/hybrid-search",
                searchBody("rerank", true, "rerank_skip_ids", List.of(C1, C2, C3)));

        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(env).doesNotContainKey("rerank_error");
        assertThat(results(env)).extracting(r -> r.get("id")).containsExactlyInAnyOrder(C1, C2, C3);
        assertThat(results(env)).noneMatch(r -> r.containsKey("rerank_score"));
        assertThat(voyageResponses).as("no scorer call consumed the scripted reply").hasSize(1);
    }

    @Test
    void rerankSkipIdsWithoutRerankOrNotAListOfStringsIsA400() throws Exception {
        var noRerank = post(svcVoyage, "/v1/vectors/hybrid-search", searchBody("rerank_skip_ids", List.of(C1)));
        assertThat(noRerank.statusCode()).isEqualTo(400);
        assertThat(noRerank.body()).contains("rerank_skip_ids");

        var notAList = post(svcVoyage, "/v1/vectors/hybrid-search",
                searchBody("rerank", true, "rerank_skip_ids", C1));
        assertThat(notAList.statusCode()).isEqualTo(400);
        assertThat(notAList.body()).contains("rerank_skip_ids");

        var notStrings = post(svcVoyage, "/v1/vectors/hybrid-search",
                searchBody("rerank", true, "rerank_skip_ids", List.of(1, 2)));
        assertThat(notStrings.statusCode()).isEqualTo(400);
        assertThat(notStrings.body()).contains("rerank_skip_ids");
    }

    @Test
    void hybridSearchCarriesTheSameRerankEnvelope() throws Exception {
        scriptVoyage(200, voyageScores(
                "{\"index\": 2, \"relevance_score\": 0.9}, "
                + "{\"index\": 0, \"relevance_score\": 0.2}, "
                + "{\"index\": 1, \"relevance_score\": 0.1}"));

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/hybrid-search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(results(env).get(0).get("id")).isEqualTo(C3);
    }

    // ── Degrade: LOUD + structured, never silent, never a 5xx ────────────────

    @Test
    void upstreamExhaustionDegradesLoudWithDistanceOrderRows() throws Exception {
        scriptVoyage(500, "{}");
        scriptVoyage(500, "{}");
        scriptVoyage(500, "{}");

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true));

        // Falsify-by-deletion pin: these two keys ARE the loud-degrade contract —
        // remove either from the envelope and this test fails.
        assertThat(env).containsKey("rerank_degraded");
        assertThat(env).containsKey("rerank_error");
        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) env.get("rerank_error")).contains("500");

        List<Map<String, Object>> rows = results(env);
        assertThat(rows).extracting(r -> r.get("id")).containsExactly(C1, C2, C3);
        assertThat(rows.get(0)).doesNotContainKey("rerank_score");
    }

    @Test
    void sustainedRateLimitDegradesLoudInsteadOfFailingTheSearch() throws Exception {
        // nexus-1vpal: the reranker's budget-bounded 429 absorption ends in
        // the typed UpstreamRateLimitedException; the stage must DEGRADE
        // (rows in hand, served in distance order, loud reason carrying the
        // retry-after) — never propagate to the handler's whole-request 429
        // arm. Rate-limited reranking is a degraded search, not a broken one.
        for (int i = 0; i < 400; i++) {
            scriptVoyage(429, "{\"detail\": \"rate limited\"}");
        }

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) env.get("rerank_error")).contains("rate limiting");
        assertThat((String) env.get("rerank_error")).contains("retry after");
        // nexus-n75jg: the structured field must ALSO be present, not just
        // the free-text reason, so the client rate brake can engage.
        assertThat(env).containsKey("rerank_retry_after_seconds");
        // JSON round-trip through the real HTTP layer: a small value
        // deserializes as Integer, not Long (Jackson's generic-Object
        // mapping), so assert via Number rather than the engine's own type.
        assertThat(((Number) env.get("rerank_retry_after_seconds")).longValue()).isPositive();
        List<Map<String, Object>> rows = results(env);
        assertThat(rows).extracting(r -> r.get("id")).containsExactly(C1, C2, C3);
        assertThat(rows.get(0)).doesNotContainKey("rerank_score");
    }

    @Test
    void upstreamAuthRejectionDegradesLoudNotA502() throws Exception {
        // The embed path maps UpstreamAuthException → 502 (no results exist
        // without embedding). The rerank stage has rows in hand: the same auth
        // failure must degrade the STAGE loudly, not poison the whole search.
        scriptVoyage(401, "{\"detail\": \"bad key\"}");

        Map<String, Object> env = postOk(svcVoyage, "/v1/vectors/search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) env.get("rerank_error")).contains("401");
        assertThat(results(env)).hasSize(3);
    }

    @Test
    void noRerankerWiredDegradesLoud() throws Exception {
        Map<String, Object> env = postOk(svcNone, "/v1/vectors/search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) env.get("rerank_error")).contains("no reranker configured");
        assertThat(results(env)).extracting(r -> r.get("id")).containsExactly(C1, C2, C3);
    }

    // ── Local cross-encoder path (no Voyage anywhere server-side) ────────────

    @Test
    void crossEncoderPathReranksWithoutAnyVoyageKey() throws Exception {
        Assumptions.assumeTrue(
                Files.isRegularFile(Path.of(CrossEncoderReranker.DEFAULT_MODEL_PATH))
                && Files.isRegularFile(Path.of(CrossEncoderReranker.DEFAULT_TOKENIZER_PATH)),
                "cross-encoder ONNX not provisioned — run `nx init` (skips on CI)");

        Map<String, Object> env = postOk(svcCross, "/v1/vectors/search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(false);
        assertThat(env.get("rerank_model")).isEqualTo("ms-marco-minilm-l6-v2");
        List<Map<String, Object>> rows = results(env);
        assertThat(rows).hasSize(3);
        assertThat(rows).allSatisfy(r -> assertThat(r).containsKey("rerank_score"));
        // Scores must come back sorted descending (real inference order).
        for (int i = 1; i < rows.size(); i++) {
            assertThat(((Number) rows.get(i - 1).get("rerank_score")).doubleValue())
                    .isGreaterThanOrEqualTo(((Number) rows.get(i).get("rerank_score")).doubleValue());
        }
    }

    @Test
    void crossEncoderAbsentModelDegradesLoud() throws Exception {
        // Only meaningful when the artifact is NOT provisioned (the CI posture):
        // the lazy init must degrade the stage loud, not 500 the search.
        Assumptions.assumeTrue(
                !Files.isRegularFile(Path.of(CrossEncoderReranker.DEFAULT_MODEL_PATH)),
                "model provisioned locally — the absent-model posture is covered on CI");

        Map<String, Object> env = postOk(svcCross, "/v1/vectors/search",
                searchBody("rerank", true));

        assertThat(env.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) env.get("rerank_error")).contains("not found");
        assertThat(results(env)).hasSize(3);
    }

    // ── Legacy shape + caller errors ─────────────────────────────────────────

    @Test
    void withoutRerankFieldTheBareArrayShapeIsUnchanged() throws Exception {
        var resp = post(svcVoyage, "/v1/vectors/search", searchBody());
        assertThat(resp.statusCode()).isEqualTo(200);
        List<?> rows = MAPPER.readValue(resp.body(), List.class);
        assertThat(rows).hasSize(3);
    }

    @Test
    void rerankTopKWithoutRerankIsA400() throws Exception {
        var resp = post(svcVoyage, "/v1/vectors/search", searchBody("rerank_top_k", 2));
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(resp.body()).contains("rerank_top_k");
    }
}
