// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TokenStore;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpResponse;
import java.sql.Connection;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-6np86: {@code GET /v1/admin/storage} when the engine's database role is NOT a member of {@code pg_monitor}.
 * {@code pg_ls_waldir()} is refused to such a role, and the route must report WAL as unavailable with the reason and a
 * 200, not fail: database and relation sizes need no privilege and are still given.
 *
 * <p>The role is a test-local service role ({@code bootstrapServiceRole}: the same table grants as {@code nexus_svc}, none
 * of its role memberships), so this is the real refusal from the real server, not a stub. The precondition is asserted,
 * so the test cannot pass on a role that holds the privilege.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class StorageRouteWithoutMonitorTest {

    private static final Logger log = LoggerFactory.getLogger(StorageRouteWithoutMonitorTest.class);
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String ROOT = "tok-root-storage-nomonitor-0123456789ab";
    private static final String SVC_ROLE = "svc_storage_nomonitor_test";
    private static final String SVC_PASS = "svc_storage_nomonitor_test_pass";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private NexusService service;
    private final HttpClient http = TestHttp.client();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), ROOT, TenantConstants.DEFAULT_TENANT,
                TokenStore.ROOT_TOKEN_LABEL, TokenStore.SCOPE_ROOT, null, null);
            assertThat(PgCatalogProbes.hasRole(DSL.using(su, SQLDialect.POSTGRES), SVC_ROLE, "pg_monitor"))
                .as("the fixture role must not hold pg_monitor, or this test proves nothing").isFalse();
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(3);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        // the engine is told no data directory, so free space is unavailable for that reason, not a privilege one
        service = new NexusService(0, ROOT, ds, null, null, null, null, null, null, key -> null, () -> false);
        service.start();
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    @Test
    void aRoleWithoutPgMonitorReadsWalAsUnavailable_andStillAnswers200() throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + dev.nexus.service.http.StorageHandler.PATH)
            .header("Authorization", "Bearer " + ROOT);
        HttpResponse<String> resp = http.send(b.GET().build(), HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        JsonNode body = MAPPER.readTree(resp.body());
        log.info("admin storage without pg_monitor: {}", body.toPrettyString());

        JsonNode wal = body.path("wal");
        assertThat(wal.path("available").asBoolean()).isFalse();
        assertThat(wal.path("reason").asText()).contains("pg_monitor").contains("GRANT pg_monitor");
        assertThat(wal.has("bytes")).as("no figure when the read was refused").isFalse();

        // free space no longer reads the database at all: it follows NX_PG_DATA_DIR, which this engine was not given
        JsonNode free = body.path("free_space");
        assertThat(free.path("available").asBoolean()).isFalse();
        assertThat(free.path("reason").asText()).contains("NX_PG_DATA_DIR").doesNotContain("pg_monitor");

        // what needs no privilege is still served
        assertThat(body.path("databases")).isNotEmpty();
        assertThat(body.path("databases").get(0).path("size_bytes").asLong()).isPositive();
        assertThat(body.path("relations").path("available").asBoolean()).isTrue();
        assertThat(body.path("relations").path("rows")).isNotEmpty();
    }
}
