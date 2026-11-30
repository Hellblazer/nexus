// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.ChunkKeyAllowlistActivity;
import dev.nexus.service.vectors.ChunkKeyCheckMode;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the runtime mode of the chunk-metadata allow-list on a booted service.
 * {@code NX_CHUNK_KEY_CHECK_MODE} is read at construction (unset is log-only, {@code enforce} enforces, an
 * unrecognised value fails the boot), ONE policy serves both the vector and the catalog handlers, and
 * {@code GET /v1/status} reports the mode and the refusals.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ChunkKeyCheckModeServiceTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String TOKEN = "tok-ckm-0123456789abcdef0123456789abcdef";
    private static final String SVC_ROLE = "svc_ckm";
    private static final String SVC_PASS = "svc_ckm_pass";
    private static final String TENANT = "ckm-tenant";
    private static final String COLLECTION = "knowledge__ckm-owner__voyage-context-3__v1";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    NexusService service;
    /** The mode the service booted with from the environment seam, read before any test's reset() runs. */
    ChunkKeyCheckMode bootedMode;
    HttpClient http;
    PgVectorRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "ckm-test");
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        repo = new PgVectorRepository(new TenantScope(svcDs), new FakeEmbedder(), new FakeEmbedder());
        ChunkKeyCheckMode.setEnvReaderForTests(name -> ChunkKeyCheckMode.ENV.equals(name) ? "enforce" : System.getenv(name));
        try {
            service = new NexusService(0, TOKEN, svcDs, new dev.nexus.service.vectors.EmbedderRouter(new FakeEmbedder(), "document"), repo);
        } finally {
            ChunkKeyCheckMode.setEnvReaderForTests(null);
        }
        bootedMode = service.chunkKeyCheckPolicy().mode();
        service.start();
        http = TestHttp.client();
        http.send(TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list")
            .header("Authorization", "Bearer " + TOKEN).GET().build(), HttpResponse.BodyHandlers.ofString());
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, COLLECTION);
        }
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void reset() {
        service.chunkKeyCheckPolicy().set(ChunkKeyCheckMode.ENFORCE);
        ChunkKeyAllowlistActivity.resetForTests();
    }

    @AfterEach
    void restoreEnv() {
        ChunkKeyCheckMode.setEnvReaderForTests(null);
    }

    private HttpResponse<String> post(String path, Object body) throws Exception {
        return http.send(TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN).header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body))).build(),
            HttpResponse.BodyHandlers.ofString());
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> status() throws Exception {
        var resp = http.send(TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/status").GET().build(),
            HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(200);
        return MAPPER.readValue(resp.body(), Map.class);
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> json(HttpResponse<String> r) throws Exception {
        return MAPPER.readValue(r.body(), Map.class);
    }

    private static String chash(String seed) {
        return Chash.ofText(seed).toHex();
    }

    private Map<String, Object> updateBody() {
        return Map.of("collection", COLLECTION, "ids", List.of(chash("ckm-1")),
            "metadatas", List.of(Map.of("title", "t")));
    }

    private Map<String, Object> writeManyBody() {
        String h = chash("ckm-wm");
        Map<String, Object> chunk = new LinkedHashMap<>();
        chunk.put("chash", h);
        chunk.put("text", "ckm-wm");
        chunk.put("metadata", Map.of("page_number", 1));
        Map<String, Object> doc = new LinkedHashMap<>();
        doc.put("doc_id", "1.1.1");
        doc.put("rows", List.of(Map.of("position", 0, "chash", h, "chunk_index", 0)));
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", COLLECTION);
        body.put("chunks", List.of(chunk));
        body.put("docs", List.of(doc));
        return body;
    }

    @Test
    void anEnforceEnvironmentBootsEnforce_andStatusReportsTheModeAndTheRefusals() throws Exception {
        // the @BeforeAll boot read enforce from the environment seam; reset() has since set the policy again, so the
        // assertion that can fail is on the mode captured straight after construction
        assertThat(bootedMode).isEqualTo(ChunkKeyCheckMode.ENFORCE);
        assertThat(service.chunkKeyCheckPolicy().mode()).isEqualTo(ChunkKeyCheckMode.ENFORCE);
        assertThat(status().get("chunk_key_check_mode")).isEqualTo("enforce");

        var r = post("/v1/vectors/update-metadata", updateBody());
        assertThat(r.statusCode()).as(r.body()).isEqualTo(422);
        assertThat(json(r).get("reason")).isEqualTo("chunk_metadata_key_refused");

        var s = status();
        assertThat(((Number) s.get("chunk_metadata_key_refused_total")).longValue()).isEqualTo(1);
        assertThat(((Number) s.get("chunk_metadata_key_would_refuse_total")).longValue()).isEqualTo(1);
        assertThat(((Number) s.get("chunk_metadata_key_checked_total")).longValue()).isEqualTo(1);
        assertThat(((Number) s.get("chunk_metadata_key_check_failed_total")).longValue()).isZero();
    }

    @Test
    void oneServicePolicyGovernsTheVectorAndTheCatalogHandlersAndStatusFollowsIt() throws Exception {
        var wm = post("/v1/catalog/manifest/write_many", writeManyBody());
        assertThat(wm.statusCode()).as(wm.body()).isEqualTo(422);
        assertThat(json(wm).get("reason")).isEqualTo("chunk_metadata_key_refused");
        assertThat(json(wm).get("route")).isEqualTo("manifest/write_many");

        service.chunkKeyCheckPolicy().set(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(status().get("chunk_key_check_mode")).isEqualTo("log-only");
        var um = post("/v1/vectors/update-metadata", updateBody());
        assertThat(um.statusCode()).as("log-only does not refuse: " + um.body()).isEqualTo(200);
        var wm2 = post("/v1/catalog/manifest/write_many", writeManyBody());
        assertThat(wm2.body()).as("log-only does not refuse on keys: " + wm2.body()).doesNotContain("chunk_metadata_key_refused");
        assertThat(((Number) status().get("chunk_metadata_key_refused_total")).longValue()).isEqualTo(1);
    }

    @Test
    void aBadModeValueFailsServiceConstruction() {
        ChunkKeyCheckMode.setEnvReaderForTests(name -> ChunkKeyCheckMode.ENV.equals(name) ? "off" : System.getenv(name));
        assertThatThrownBy(() -> new NexusService(0, TOKEN, svcDs, null, repo))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("NX_CHUNK_KEY_CHECK_MODE");
    }

    @Test
    void anUnsetModeBootsLogOnly_andAnExplicitEnforceBootsEnforce() throws Exception {
        ChunkKeyCheckMode.setEnvReaderForTests(name -> null);
        NexusService unset = new NexusService(0, TOKEN, svcDs, null, repo);
        try {
            assertThat(unset.chunkKeyCheckPolicy().mode()).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        } finally {
            unset.stop();
        }
        ChunkKeyCheckMode.setEnvReaderForTests(name -> ChunkKeyCheckMode.ENV.equals(name) ? "enforce" : null);
        NexusService enforce = new NexusService(0, TOKEN, svcDs, null, repo);
        try {
            assertThat(enforce.chunkKeyCheckPolicy().mode()).isEqualTo(ChunkKeyCheckMode.ENFORCE);
        } finally {
            enforce.stop();
        }
    }

    private static final class FakeEmbedder implements Embedder {
        @Override
        public String modelToken() {
            return "voyage-context-3";
        }

        @Override
        public List<float[]> embed(List<String> texts) {
            List<float[]> out = new ArrayList<>(texts.size());
            for (String ignored : texts) {
                float[] v = new float[1024];
                v[0] = 1f;
                out.add(v);
            }
            return out;
        }

        @Override
        public void close() {
        }
    }
}
