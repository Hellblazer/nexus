// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TokenStore;
import dev.nexus.service.vectors.PciRebuildJob;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.19): {@code /v1/admin/pci-rebuild} through the real {@link NexusService} and its auth filter. The job's work is the
 * reconciler's ({@code PciRebuildJobIntegrationTest}); this class pins the route: root token only, one job at a time, the two modes, the stop,
 * the 503 of an engine that has no reconciler bound, the dry run that a body without {@code "dry_run": false} is, and the 409 of an engine that is
 * not the index builder (a request no pass will take is never answered 202).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class PciRebuildRouteTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String ROOT = "tok-root-pci-rebuild-0123456789abcdef";
    private static final String TENANT_TOKEN = "tok-tenant-pci-rebuild-0123456789abc";
    private static final String PATH = "/v1/admin/pci-rebuild";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private NexusService service;
    private final AtomicReference<String> builderState = new AtomicReference<>("ok");
    private final HttpClient http = TestHttp.client();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.seedServiceToken(dsl, ROOT, TenantConstants.DEFAULT_TENANT, TokenStore.ROOT_TOKEN_LABEL,
                TokenStore.SCOPE_ROOT, null, null);
            PgContainerHelper.seedServiceToken(dsl, TENANT_TOKEN, "t-pci-rebuild", "tenant-token");
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        service = new NexusService(0, ROOT, ds);
        service.start();
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    private HttpResponse<String> call(String method, String bearer, String body) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + PATH).header("Content-Type", "application/json");
        if (bearer != null) b.header("Authorization", "Bearer " + bearer);
        var publisher = body == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(body);
        return http.send(b.method(method, publisher).build(), HttpResponse.BodyHandlers.ofString());
    }

    private static JsonNode json(HttpResponse<String> r) throws Exception {
        return MAPPER.readTree(r.body());
    }

    @Test
    void theRoute_isTheOperatorsAndOneJobAtATime_andItsModesAreTwo() throws Exception {
        // no reconciler bound: an engine that is still starting
        service.pciRebuild(null, null);
        assertThat(call("POST", ROOT, "{}").statusCode()).as("not bound").isEqualTo(503);

        builderState.set("ok");
        service.pciRebuild(new PciRebuildJob(), builderState::get);

        assertThat(call("POST", null, "{}").statusCode()).as("no credential").isEqualTo(401);
        assertThat(call("POST", TENANT_TOKEN, "{}").statusCode()).as("a tenant token is no operator").isEqualTo(403);
        assertThat(call("GET", TENANT_TOKEN, null).statusCode()).isEqualTo(403);
        assertThat(call("PUT", ROOT, "{}").statusCode()).isEqualTo(405);
        assertThat(call("GET", ROOT, null).statusCode()).as("none requested yet").isEqualTo(404);
        assertThat(call("DELETE", ROOT, null).statusCode()).as("nothing to stop").isEqualTo(404);
        assertThat(call("POST", ROOT, "{\"dry_run\":\"yes\"}").statusCode()).isEqualTo(400);
        assertThat(call("POST", ROOT, "[1]").statusCode()).isEqualTo(400);
        assertThat(call("GET", ROOT, null).statusCode()).as("the refused requests left no job").isEqualTo(404);

        var first = call("POST", ROOT, "{\"dry_run\":true}");
        assertThat(first.statusCode()).isEqualTo(202);
        assertThat(json(first).get("created").asBoolean()).isTrue();
        assertThat(json(first).get("dry_run").asBoolean()).isTrue();
        assertThat(json(first).get("builder_state").asText()).as("the answer says which engine took it").isEqualTo("ok");
        String id = json(first).get("job_id").asText();

        var again = call("POST", ROOT, "{\"dry_run\":true}");
        assertThat(again.statusCode()).isEqualTo(202);
        assertThat(json(again).get("created").asBoolean()).as("the open job of the same mode is handed back").isFalse();
        assertThat(json(again).get("job_id").asText()).isEqualTo(id);

        // a body that does not say dry_run is false is a dry run: the same mode as the open job, so the same job
        var bare = call("POST", ROOT, "{}");
        assertThat(bare.statusCode()).isEqualTo(202);
        assertThat(json(bare).get("job_id").asText()).as("a bare POST is a dry run").isEqualTo(id);
        assertThat(call("POST", ROOT, null).statusCode()).as("an empty body is a dry run too").isEqualTo(202);

        var other = call("POST", ROOT, "{\"dry_run\":false}");
        assertThat(other.statusCode()).as("the other mode while one is open").isEqualTo(409);
        assertThat(json(other).get("job_id").asText()).isEqualTo(id);

        var report = call("GET", ROOT, null);
        assertThat(report.statusCode()).isEqualTo(200);
        assertThat(json(report).get("job_id").asText()).isEqualTo(id);
        assertThat(json(report).get("state").asText()).as("no pass has taken it yet").isEqualTo("requested");
        assertThat(json(report).get("dry_run").asBoolean()).isTrue();
        assertThat(json(report).get("builder_state").asText()).isEqualTo("ok");
        assertThat(json(report).get("target").get("m").asInt()).isEqualTo(16);
        assertThat(json(report).get("target").get("ef_construction").asInt()).isEqualTo(200);

        var stopped = call("DELETE", ROOT, null);
        assertThat(stopped.statusCode()).isEqualTo(200);
        assertThat(json(stopped).get("state").asText()).as("a job no pass took up stops at once").isEqualTo("stopped");
        assertThat(call("DELETE", ROOT, null).statusCode()).as("nothing open now").isEqualTo(404);

        var next = call("POST", ROOT, "{\"dry_run\":false}");
        assertThat(next.statusCode()).isEqualTo(202);
        assertThat(json(next).get("created").asBoolean()).isTrue();
        assertThat(json(next).get("dry_run").asBoolean()).as("a real rebuild is asked for in words").isFalse();
        assertThat(json(next).get("job_id").asText()).as("a new job, not the stopped one").isNotEqualTo(id);
        call("DELETE", ROOT, null);
    }

    /** An engine that is not the index builder never answers 202 for a job it will not run (reviewer F4, critic F2). */
    @Test
    void anEngineThatIsNotTheBuilder_refusesTheRequest_namingItsBuilderState() throws Exception {
        var fresh = new PciRebuildJob();
        service.pciRebuild(fresh, builderState::get);
        for (String state : new String[] {"unknown", "standby", "off", "auth_failed", "no_privilege"}) {
            builderState.set(state);
            var r = call("POST", ROOT, "{\"dry_run\":false}");
            assertThat(r.statusCode()).as("builder_state " + state).isEqualTo(409);
            assertThat(json(r).get("builder_state").asText()).isEqualTo(state);
            assertThat(json(r).get("error").asText()).isNotBlank();
            if (state.equals("unknown")) {
                assertThat(json(r).get("error").asText()).as("it says the first pass has not run, not that a peer holds the lock")
                    .contains("first index builder pass").doesNotContain("peer");
            }
        }
        assertThat(fresh.status()).as("a refused POST left no job behind to run later").isNull();
        assertThat(call("GET", ROOT, null).statusCode()).isEqualTo(404);
        builderState.set("ok");
    }
}
