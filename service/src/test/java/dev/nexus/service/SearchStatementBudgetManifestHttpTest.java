// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * search-503 -- the single-statement {@code /v1/vectors/search} with a manifest predicate (a {@code section_type}
 * filter) and one bound for the whole call.
 *
 * <p>Fixture: 1,100 chunks on a quarter circle, so the query (1, 0) ranks them in index order, in one document whose
 * manifest labels every chunk {@code body} except ranks 5 and 1,050 ({@code appendix-x}) and rank 1,060 ({@code
 * tail-x}). The scan cap is set to its engine minimum, 1,000 tuples, so the HNSW walk reads the nearest ~1,000
 * rows: it finds the rank-5 chunk and never the rank-1,050 one. A filter on {@code appendix-x} therefore gets a SHORT
 * page (one row, two qualify), and one on {@code tail-x} an EMPTY page. The router is off, so both walk HNSW, and the
 * service role is held to the index the way {@code ManifestSearchShortPageIntegrationTest} does it.
 *
 * <p>The timeouts are real: {@link SlowStatementDataSource} runs {@code pg_sleep} under the {@code statement_timeout}
 * the engine set.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class SearchStatementBudgetManifestHttpTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String TOKEN = "tok-search503m-0123456789abcdef00000";
    private static final String TENANT = "search503m";
    private static final String QUERY = "search503m query";
    private static final String COLLECTION = "docs__search503m__minilm-l6-v2-384__v1";
    private static final String MODEL = "minilm-l6-v2-384";
    private static final String DOC = "s5m-doc";
    private static final String HNSW_ROLE = "svc_search503m_hnsw";
    private static final String HNSW_PASS = "svc_search503m_hnsw_pass";
    private static final int N = 1_100;
    private static final int NEAR = 5;
    private static final int FAR = 1_050;
    private static final int TAIL = 1_060;

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    HikariDataSource hnswDs;
    SlowStatementDataSource slow;
    NexusService service;
    HttpClient http;

    private static String chash(int i) {
        return Chash.ofText("s5m-" + i).toHex();
    }

    private static String label(int g) {
        if (g == NEAR || g == FAR) return "appendix-x";
        if (g == TAIL) return "tail-x";
        return "body";
    }

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "search503m");
            PgContainerHelper.bootstrapServiceRole(su, HNSW_ROLE, HNSW_PASS);
            for (String guc : List.of("enable_seqscan", "enable_bitmapscan", "enable_sort", "enable_hashjoin")) {
                PgContainerHelper.setRolePlannerGuc(su, HNSW_ROLE, guc, "off");
            }
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(8);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        var hnswCfg = new HikariConfig();
        hnswCfg.setJdbcUrl(pg.getJdbcUrl());
        hnswCfg.setUsername(HNSW_ROLE);
        hnswCfg.setPassword(HNSW_PASS);
        hnswCfg.setMaximumPoolSize(4);
        hnswCfg.setAutoCommit(true);
        hnswDs = new HikariDataSource(hnswCfg);
        slow = new SlowStatementDataSource(hnswDs);

        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        embedder.register(QUERY, 1f, 0f);
        for (int g = 0; g < N; g++) {
            double theta = (Math.PI / 2.0) * g / (N - 1);
            embedder.register("s5m chunk " + g, (float) Math.cos(theta), (float) Math.sin(theta));
        }
        var seedRepo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext seed = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(seed, TENANT, COLLECTION);
            seed.insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT)
                .set(CATALOG_DOCUMENTS.TUMBLER, DOC)
                .set(CATALOG_DOCUMENTS.TITLE, "s5m.md")
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, COLLECTION)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CollectionIds.idOf(TENANT, COLLECTION))
                .set(CATALOG_DOCUMENTS.SOURCE_URI, "file:///s5m.md")
                .execute();
        }
        for (int from = 0; from < N; from += 500) {
            List<String> ids = new ArrayList<>();
            List<String> texts = new ArrayList<>();
            List<Map<String, Object>> metas = new ArrayList<>();
            for (int g = from; g < Math.min(N, from + 500); g++) {
                ids.add(chash(g));
                texts.add("s5m chunk " + g);
                metas.add(new LinkedHashMap<>());
            }
            seedRepo.upsertChunks(TENANT, COLLECTION, ids, texts, metas);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext seed = DSL.using(su, SQLDialect.POSTGRES);
            Long collectionId = CollectionIds.require(seed, TENANT, COLLECTION);
            for (int from = 0; from < N; from += 500) {
                var step = seed.insertInto(CATALOG_DOCUMENT_CHUNKS,
                    CATALOG_DOCUMENT_CHUNKS.TENANT_ID, CATALOG_DOCUMENT_CHUNKS.DOC_ID,
                    CATALOG_DOCUMENT_CHUNKS.POSITION, CATALOG_DOCUMENT_CHUNKS.CHASH,
                    CATALOG_DOCUMENT_CHUNKS.COLLECTION, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID,
                    CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE,
                    CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN);
                for (int g = from; g < Math.min(N, from + 500); g++) {
                    step = step.values(TENANT, DOC, g, HexFormat.of().parseHex(chash(g)), COLLECTION, collectionId,
                                       MODEL, label(g), true);
                }
                step.execute();
            }
            PgContainerHelper.analyzeTable(su, CHUNKS);
            PgContainerHelper.analyzeTable(su, CATALOG_DOCUMENT_CHUNKS);
            PgContainerHelper.analyzeTable(su, CATALOG_DOCUMENTS);
        }
        var repo = new PgVectorRepository(new TenantScope(slow.dataSource()), embedder, embedder);
        service = new NexusService(0, TOKEN, svcDs, null, repo);
        service.start();
        http = TestHttp.client();
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (hnswDs != null) hnswDs.close();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @AfterEach
    void reset() {
        slow.reset();
        PgVectorRepository.resetSearchBoundMsForTests();
        PgSession.resetScanBudgetForTests();
        PgSession.resetSearchExactMaxRowsForTests();
    }

    /** Router off (HNSW), the scan cut at 1,000 tuples, the bound 3 s. */
    private void capScanAndBound() {
        PgSession.overrideSearchExactMaxRowsForTests(0);
        PgSession.overrideScanBudgetForTests(1000, 100);
        PgVectorRepository.overrideSearchBoundMsForTests(3_000);
    }

    private HttpResponse<String> search(String sectionType) throws Exception {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("query", QUERY);
        body.put("collections", List.of(COLLECTION));
        body.put("n_results", 5);
        body.put("where", Map.of("section_type", sectionType));
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/vectors/search")
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body)))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    /** Non-vacuity: with nothing slow, the capped walk's page is the SHORT page the other tests depend on. */
    @Test
    void theFixtureGivesAShortPageThatIsRepairedToTwoRows() throws Exception {
        capScanAndBound();
        long before = PgVectorRepository.shortPageRerunCount();
        var r = search("appendix-x");
        assertThat(r.statusCode()).as(r.body()).isEqualTo(200);
        assertThat(MAPPER.readTree(r.body())).as("the re-run finds the rank-1,050 chunk too").hasSize(2);
        assertThat(PgVectorRepository.shortPageRerunCount() - before).isEqualTo(1);
    }

    /**
     * The walk takes 1.5 s of the 3 s bound and the repair of the short page would take 2.5 s. The repair is
     * best-effort: it gets what is left (about 1.5 s), is cancelled there, and the first page is served, so the call
     * stays inside one bound. With a fresh bound for the repair it ran to its end and the page held both rows after
     * about 4 s.
     */
    @Test
    void search_theShortPageRepairSharesTheOneBound_andServesTheFirstPageWhenCut() throws Exception {
        capScanAndBound();
        slow.slowWhen = sql -> sql.contains("manifest_search_384");
        slow.sleepsMs = new long[] {1_500, 2_500};

        var r = search("appendix-x");

        assertThat(r.statusCode()).as(r.body()).isEqualTo(200);
        JsonNode rows = MAPPER.readTree(r.body());
        assertThat(rows).as("the first page, not the repaired one").hasSize(1);
        assertThat(slow.matched.get()).as("the walk and the repair both ran").isEqualTo(2);
        assertThat(slow.statementTimeouts.get(slow.statementTimeouts.size() - 1))
            .as("the repair's bound is what the walk left of the 3 s, not a second 3 s").isLessThanOrEqualTo(1_500);
    }

    /**
     * Residual, pinned: an EMPTY page with a manifest predicate asks the manifest count first. With under the count's
     * own 1 s budget left of the bound, a count the remaining bound cancels is the request's timeout, and answers the
     * typed 503 (it used to be read as "unknown" and the page re-run).
     */
    @Test
    void search_anEmptyPageWhoseManifestCountIsCancelledByTheRemainingBoundIsTheTypedTimeout() throws Exception {
        capScanAndBound();
        slow.slowWhen = sql -> sql.contains("manifest_search_384") || sql.contains("manifest_qualifying_hits");
        slow.sleepsMs = new long[] {2_500, 1_000};

        var r = search("tail-x");

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(3_000);
        assertThat(slow.matched.get()).as("the walk, then the count that was cancelled").isEqualTo(2);
    }
}
