// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TokenStore;
import dev.nexus.service.tuples.TemplateRegistry;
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
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-253 Step 1 (nexus-hczdo.1.1): each {@code /v1/identity} route admits exactly the credential that needs it,
 * through the real {@link NexusService} (the auth filter and the real token scopes). The hook, {@code nx identity}
 * and the dispatcher hold the tenant credential; the MCP server holds the data credential and may renew, refresh,
 * end, send the fork row, make the pending bind and keep memberships, and (RDR-253 amendment, Sam 2026-11-19) create
 * a seat, promote or delegate for the identity its own token names (IdentityDataSelfServiceTest), and (Sam 2026-12-08,
 * ask i256-gone-scope option 1) record the {@code gone} verdict of a lapsed holder on its own host (IdentityGoneRouteTest), and
 * (Sam 2026-12-21) rename the seat its own token names (IdentityDataSelfServiceTest).
 * Purge is tenant-only, a data credential may not send take-over or clear (and releases an ephemeral identity only, IdentityDataReleaseTest), and a mint or
 * board-ci credential reaches none of it.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class IdentityCredentialRoutesTest {

    private static final String BOOT = "boot-identity-credential-test";
    private static final String TENANT_TOKEN = "identity-tenant-token";
    private static final String DATA_TOKEN = "identity-data-token";
    private static final String MINT_TOKEN = "identity-mint-token";
    private static final String BOARD_CI_TOKEN = "identity-board-ci-token";
    private static final String TENANT_NAME = "identity-credential-tenant";
    private static final ObjectMapper MAPPER = new ObjectMapper();

    PostgreSQLContainer<?> pg;
    HikariDataSource ds;
    NexusService service;
    int port;
    final HttpClient http = TestHttp.client();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.seedServiceToken(dsl, BOOT, TenantConstants.DEFAULT_TENANT,
                TokenStore.ROOT_TOKEN_LABEL, TokenStore.SCOPE_ROOT, null, null);
            PgContainerHelper.seedServiceToken(dsl, TENANT_TOKEN, TENANT_NAME, "tenant", TokenStore.SCOPE_TENANT, null, null);
            PgContainerHelper.seedServiceToken(dsl, DATA_TOKEN, TENANT_NAME, "data", TokenStore.SCOPE_DATA, null, null);
            PgContainerHelper.seedServiceToken(dsl, MINT_TOKEN, TENANT_NAME, "mint", TokenStore.SCOPE_MINT, null, null);
            PgContainerHelper.seedServiceToken(dsl, BOARD_CI_TOKEN, TENANT_NAME, "ci", TokenStore.SCOPE_BOARD_CI, null, null);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L);
        service = new NexusService(0, BOOT, ds, null, null, null, null, registry);
        service.start();
        port = service.getPort();
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    private HttpResponse<String> send(String bearer, String method, String path, Object body) throws Exception {
        return send(bearer, null, method, path, body);
    }

    private HttpResponse<String> send(String bearer, String identityToken, String method, String path, Object body) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + port + "/v1/identity" + path)
            .header("Authorization", "Bearer " + bearer).header("Content-Type", "application/json");
        if (identityToken != null) {
            b.header("X-Nexus-Identity-Token", identityToken);
        }
        var req = "GET".equals(method) ? b.GET().build()
            : b.method(method, HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body))).build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> json(HttpResponse<String> r) throws Exception {
        return MAPPER.readValue(r.body(), Map.class);
    }

    private static Map<String, Object> evidence(String session, int pid) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("session_id", session);
        m.put("host", "h1");
        m.put("pid", pid);
        m.put("started_at", 1000L + pid);
        m.put("proc_start", "2026-11-16T10:00:00Z");
        return m;
    }

    /** One route to try: its description, method, path and body, and the scopes that must reach it. */
    record Probe(String name, String method, String path, Object body, boolean dataAllowed) { }

    private static List<Probe> probes() {
        Map<String, Object> bind = evidence("probe", 7);
        List<Probe> p = new ArrayList<>();
        // RDR-253 amendment (Sam 2026-11-19): the data credential reaches seat create, delegated create and promote,
        // fenced by its identity token; with none, the fence answers 403 identity_token_required (admitted, not forbidden).
        p.add(new Probe("create seat", "POST", "", Map.of("kind", "seat", "name", "probe", "created_by", "sam"), true));
        // The MCP server's pending bind creates an ephemeral identity with its data credential.
        p.add(new Probe("create ephemeral", "POST", "", Map.of("kind", "ephemeral", "created_by", "session", "bind", bind), true));
        p.add(new Probe("delegated", "POST", "/delegated", Map.of("parent", "i999999", "bind", bind), true));
        // RDR-253 amendment (Sam 2026-12-21, nexus-gs54o): the data credential reaches rename for the seat its own token
        // names; an unknown name answers 404 unknown_name before the fence (admitted, not forbidden).
        p.add(new Probe("rename", "POST", "/rename", Map.of("old", "nobody", "new", "somebody"), true));
        p.add(new Probe("promote", "POST", "/i999999/promote", Map.of("name", "x"), true));
        // RDR-253 amendment (Sam 2026-12-08, ask i256-gone-scope option 1): the data credential reaches gone only, and
        // the handler fences it with a live identity token (with none: 403 identity_token_required, admitted).
        p.add(new Probe("gone", "POST", "/i999999/gone", Map.of("expected_generation", 1,
            "holder_gone", Map.of("host", "h1", "pid", 1, "started_at", 1)), true));
        p.add(new Probe("purge", "POST", "/i999999/purge", Map.of("operator", true), false));
        for (String event : new String[] {"takeover", "clear"}) {
            Map<String, Object> b = new LinkedHashMap<>(bind);
            b.put("event", event);
            b.put("expected_generation", 0);
            p.add(new Probe("bind " + event, "POST", "/i999999/bind", b, false));
        }
        // RDR-268 Step 8 (Sam 2026-12-18): release too, fenced by the identity's own token, its process and its kind.
        for (String event : new String[] {"start", "resume", "fork", "refresh", "end", "release"}) {
            Map<String, Object> b = new LinkedHashMap<>(bind);
            b.put("event", event);
            b.put("expected_generation", 0);
            p.add(new Probe("bind " + event, "POST", "/i999999/bind", b, true));
        }
        p.add(new Probe("renew", "POST", "/i999999/renew", Map.of("generation", 1), true));
        p.add(new Probe("show", "GET", "/i999999", null, true));
        p.add(new Probe("log", "GET", "/i999999/bindings", null, true));
        p.add(new Probe("alias", "GET", "/alias/nobody", null, true));
        p.add(new Probe("session", "GET", "/sessions/nobody", null, true));
        p.add(new Probe("by host", "GET", "/bindings?host=h1", null, true));
        p.add(new Probe("join", "POST", "/i999999/memberships", Map.of("group", "crew", "role", "member"), true));
        p.add(new Probe("leave", "DELETE", "/i999999/memberships/crew", null, true));
        p.add(new Probe("groups of", "GET", "/i999999/memberships", null, true));
        p.add(new Probe("roster", "GET", "/groups/crew", null, true));
        p.add(new Probe("work put", "POST", "/i999999/work", Map.of("kind", "wait", "ref", "x", "state", "running"), true));
        p.add(new Probe("work remove", "DELETE", "/i999999/work?kind=wait&ref=x", null, true));
        p.add(new Probe("work list", "GET", "/i999999/work", null, true));
        p.add(new Probe("history", "GET", "/bindings?host=h1&pid=1&proc_start=2026-11-16T10:00:00Z&history=1", null, true));
        p.add(new Probe("work owners", "GET", "/work?kind=wait&ref=x", null, true));
        return p;
    }

    /**
     * The status the probe got, with a 403 that is not the scope's refusal ({@code forbidden}) reported as 409: the
     * membership routes are fenced (RDR-253 Step 2), so a probe with no identity token is turned away by the fence
     * with a 403 {@code identity_token_required}, which says the credential was admitted.
     */
    private int admission(String bearer, Probe p) throws Exception {
        HttpResponse<String> r = send(bearer, p.method(), p.path(), p.body());
        boolean fence = r.statusCode() == 403 && !r.body().contains("\"forbidden\"");
        return fence ? 409 : r.statusCode();
    }

    @Test
    void eachRouteAdmitsExactlyTheCredentialsThatNeedIt() throws Exception {
        int examined = 0;
        List<String> wrong = new ArrayList<>();
        for (Probe p : probes()) {
            int tenant = admission(TENANT_TOKEN, p);
            int root = admission(BOOT, p);
            int data = admission(DATA_TOKEN, p);
            int mint = admission(MINT_TOKEN, p);
            int boardCi = admission(BOARD_CI_TOKEN, p);
            examined++;
            if (tenant == 403) wrong.add(p.name() + ": the tenant credential was refused");
            if (root == 403) wrong.add(p.name() + ": the root credential was refused");
            if (p.dataAllowed() && data == 403) wrong.add(p.name() + ": the data credential was refused");
            if (!p.dataAllowed() && data != 403) wrong.add(p.name() + ": the data credential got " + data + ", not 403");
            if (mint != 403) wrong.add(p.name() + ": a mint credential got " + mint);
            if (boardCi != 403) wrong.add(p.name() + ": a board-ci credential got " + boardCi);
        }
        assertThat(examined).as("non-vacuity: routes examined").isGreaterThanOrEqualTo(29);
        assertThat(wrong).isEmpty();
    }

    @Test
    void aMalformedCreateBodyFromAMintOrBoardCiCredentialIsRefusedNotParsed() throws Exception {
        for (String token : new String[] {MINT_TOKEN, BOARD_CI_TOKEN}) {
            var req = TestHttp.request("http://127.0.0.1:" + port + "/v1/identity")
                .header("Authorization", "Bearer " + token).header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString("{this is not json")).build();
            assertThat(http.send(req, HttpResponse.BodyHandlers.ofString()).statusCode()).as(token).isEqualTo(403);
        }
        var tenantReq = TestHttp.request("http://127.0.0.1:" + port + "/v1/identity")
            .header("Authorization", "Bearer " + TENANT_TOKEN).header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString("{this is not json")).build();
        assertThat(http.send(tenantReq, HttpResponse.BodyHandlers.ofString()).statusCode()).as("the tenant credential gets the 400").isEqualTo(400);
    }

    @Test
    void anUnauthenticatedCallIsRefused() throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + port + "/v1/identity/i1").GET().build();
        assertThat(http.send(req, HttpResponse.BodyHandlers.ofString()).statusCode()).isIn(401, 403);
    }

    @Test
    void theMcpServersCallsWorkOnTheDataCredentialAndPurgeStaysTenantOnly() throws Exception {
        var created = send(TENANT_TOKEN, "POST", "", Map.of("kind", "seat", "name", "credseat", "created_by", "sam"));
        assertThat(created.statusCode()).isEqualTo(200);
        String id = (String) json(created).get("id");

        // The hook binds with the tenant credential; the MCP server then renews, refreshes and ends with its own.
        Map<String, Object> start = new LinkedHashMap<>(evidence("s1", 11));
        start.put("event", "start");
        start.put("expected_generation", 0);
        var started = send(TENANT_TOKEN, "POST", "/" + id + "/bind", start);
        assertThat(started.statusCode()).isEqualTo(200);
        // The MCP server holds the token the bind returned and sends it on refresh and fork (RDR-253, Sam 2026-11-19,
        // option A: a data-credential refresh or fork needs the identity's own live token).
        String token = (String) json(started).get("identity_token");
        assertThat(send(DATA_TOKEN, "POST", "/" + id + "/renew", Map.of("generation", 1, "client_version", "7.99.0"))
            .statusCode()).isEqualTo(200);
        assertThat(send(DATA_TOKEN, token, "POST", "/" + id + "/bind", Map.of("event", "refresh", "expected_generation", 1))
            .statusCode()).isEqualTo(200);
        Map<String, Object> fork = new LinkedHashMap<>();
        fork.put("event", "fork");
        fork.put("expected_generation", 1);
        fork.put("session_id", "s1-fork");
        assertThat(send(DATA_TOKEN, token, "POST", "/" + id + "/bind", fork).statusCode()).isEqualTo(200);
        assertThat(send(DATA_TOKEN, "GET", "/sessions/s1-fork", null).statusCode()).isEqualTo(200);
        assertThat(send(DATA_TOKEN, "POST", "/" + id + "/bind", Map.of("event", "end", "expected_generation", 1))
            .statusCode()).isEqualTo(200);

        var viaData = send(DATA_TOKEN, "POST", "/" + id + "/purge", Map.of("operator", true));
        assertThat(viaData.statusCode()).isEqualTo(403);
        assertThat(send(TENANT_TOKEN, "POST", "/" + id + "/purge", Map.of("operator", true)).statusCode()).isEqualTo(200);
    }
}
