// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TokenHashing;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.SERVICE_TOKENS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-kp0xx: the {@code board-read} scope, end to end through the real {@link NexusService}. A board-read
 * credential reads the threads board and the ask answer records and nothing else: {@code GET /v1/memory/list},
 * {@code GET /v1/memory/get} and {@code GET /v1/memory/all} (the route {@code nx ask list} reads), each only for
 * project {@code threads} or {@code asks}, the project given once as a query parameter. Every other method, route,
 * project, a missing project and an {@code id} lookup is a 403. Model: {@link BoardCiTokenScopeTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class BoardReadTokenScopeTest {

    private static final String BOOT = "boot-board-read-scope-test";
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String TENANT_A = "br-tenant-a";
    private static final String TENANT_B = "br-tenant-b";

    PostgreSQLContainer<?> pg;
    HikariDataSource ds;
    NexusService service;
    int port;
    final HttpClient http = TestHttp.client();

    String tenantAToken;
    String tenantBToken;
    String boardReadA;
    String boardReadB;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), BOOT,
                TenantConstants.DEFAULT_TENANT, dev.nexus.service.db.TokenStore.ROOT_TOKEN_LABEL,
                dev.nexus.service.db.TokenStore.SCOPE_ROOT, null, null);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);

        TemplateRegistry registry = TemplateRegistry.loadAtBoot(
            null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L);
        service = new NexusService(0, BOOT, ds, null, null, null, null, registry);
        service.start();
        port = service.getPort();

        tenantAToken = postJsonAs(BOOT, "/v1/tenants/create", "{\"name\":\"" + TENANT_A + "\"}").get("token").asText();
        tenantBToken = postJsonAs(BOOT, "/v1/tenants/create", "{\"name\":\"" + TENANT_B + "\"}").get("token").asText();
        boardReadA = postJsonAs(BOOT, "/v1/service-tokens/issue",
            "{\"tenant\":\"" + TENANT_A + "\",\"label\":\"lab-panel\",\"scope\":\"board-read\"}").get("token").asText();
        boardReadB = postJsonAs(BOOT, "/v1/service-tokens/issue",
            "{\"tenant\":\"" + TENANT_B + "\",\"label\":\"lab-panel\",\"scope\":\"board-read\"}").get("token").asText();

        put(tenantAToken, "threads", "session-a", "thread content of A, the whole of it");
        put(tenantAToken, "asks", "answer-a", "{\"answer\":\"yes\"}");
        put(tenantAToken, "secret", "private-a", "not for the board");
        put(tenantBToken, "threads", "session-b", "thread content of B");
        put(tenantBToken, "asks", "answer-b", "{\"answer\":\"no\"}");
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    // ── the surface it CAN reach ─────────────────────────────────────────────

    @Test
    void list_threadsAndAsks_passWithTheProjectAsAQueryParameter() throws Exception {
        for (String project : new String[] {"threads", "asks"}) {
            var resp = get(boardReadA, "/v1/memory/list?project=" + project);
            assertThat(resp.statusCode()).as("list %s: %s", project, resp.body()).isEqualTo(200);
            JsonNode rows = MAPPER.readTree(resp.body());
            assertThat(rows.isArray()).isTrue();
            assertThat(rows).isNotEmpty();
            rows.forEach(r -> assertThat(r.get("project").asText()).isEqualTo(project));
        }
    }

    @Test
    void list_withTheLimitAndAgentParameters_passesAndReportsMatchingTotal() throws Exception {
        // The one pagination form /list has: limit (the newest N rows), with matching_total on each row. No offset.
        put(tenantAToken, "threads", "session-a2", "second thread of A");
        var resp = get(boardReadA, "/v1/memory/list?project=threads&limit=1");
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        JsonNode rows = MAPPER.readTree(resp.body());
        assertThat(rows).hasSize(1);
        assertThat(rows.get(0).get("matching_total").asInt()).isGreaterThanOrEqualTo(2);
        assertThat(get(boardReadA, "/v1/memory/list?project=threads&limit=10000&agent=nobody").statusCode())
            .isEqualTo(200);
    }

    @Test
    void list_rowsCarryNoContent_andGetReturnsTheWholeContent() throws Exception {
        JsonNode rows = MAPPER.readTree(get(boardReadA, "/v1/memory/list?project=threads").body());
        rows.forEach(r -> assertThat(r.has("content")).as("list rows are summaries").isFalse());
        var resp = get(boardReadA, "/v1/memory/get?project=threads&title=session-a");
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        assertThat(MAPPER.readTree(resp.body()).get("content").asText()).isEqualTo("thread content of A, the whole of it");
    }

    @Test
    void get_asksProject_passes_andTheTitleMayBePercentEncoded() throws Exception {
        put(tenantAToken, "asks", "answer with spaces/and slash", "{\"answer\":\"maybe\"}");
        String title = URLEncoder.encode("answer with spaces/and slash", StandardCharsets.UTF_8);
        var resp = get(boardReadA, "/v1/memory/get?project=asks&title=" + title);
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        assertThat(MAPPER.readTree(resp.body()).get("content").asText()).contains("maybe");
    }

    @Test
    void all_threadsAndAsks_pass_withAndWithoutTitleKinds() throws Exception {
        for (String project : new String[] {"threads", "asks"}) {
            var resp = get(boardReadA, "/v1/memory/all?project=" + project);
            assertThat(resp.statusCode()).as("all %s: %s", project, resp.body()).isEqualTo(200);
            JsonNode rows = MAPPER.readTree(resp.body());
            assertThat(rows).isNotEmpty();
            rows.forEach(r -> assertThat(r.has("content")).as("/all rows carry the content").isTrue());
        }
        assertThat(get(boardReadA, "/v1/memory/all?project=threads&title_kinds=rdr_status").statusCode()).isEqualTo(200);
    }

    // ── a write, whatever the path ───────────────────────────────────────────

    @Test
    void aWriteMethodOnAnAllowedPath_is403() throws Exception {
        for (String path : new String[] {"/v1/memory/list?project=threads", "/v1/memory/get?project=threads&title=session-a",
                                         "/v1/memory/all?project=threads"}) {
            for (String method : new String[] {"POST", "PUT", "DELETE", "PATCH"}) {
                var req = TestHttp.request(base() + path).header("Authorization", "Bearer " + boardReadA)
                    .header("Content-Type", "application/json")
                    .method(method, HttpRequest.BodyPublishers.ofString("{}")).build();
                assertThat(http.send(req, HttpResponse.BodyHandlers.ofString()).statusCode())
                    .as("%s %s", method, path).isEqualTo(403);
            }
        }
    }

    @Test
    void theWriteRoutes_are403_andWriteNothing() throws Exception {
        assertThat(sendAs(boardReadA, "POST", "/v1/memory/put", Map.of(
            "project", "threads", "title", "forged", "content", "x")).statusCode()).isEqualTo(403);
        assertThat(sendAs(boardReadA, "POST", "/v1/memory/put_or_merge", Map.of(
            "project", "threads", "title", "forged", "content", "x")).statusCode()).isEqualTo(403);
        assertThat(sendAs(boardReadA, "DELETE", "/v1/memory/delete?project=threads&title=session-a", Map.of())
            .statusCode()).isEqualTo(403);
        assertThat(sendAs(boardReadA, "POST", "/v1/memory/search", Map.of("query", "thread", "project", "threads"))
            .statusCode()).isEqualTo(403);
        assertThat(get(tenantAToken, "/v1/memory/get?project=threads&title=forged").statusCode())
            .as("nothing was written").isEqualTo(404);
        assertThat(get(tenantAToken, "/v1/memory/get?project=threads&title=session-a").statusCode()).isEqualTo(200);
    }

    // ── another GET route ────────────────────────────────────────────────────

    @Test
    void anotherGetRoute_is403() throws Exception {
        for (String path : new String[] {
            "/v1/memory/resolve?project=threads&title=session-a", "/v1/memory/projects?prefix=t",
            "/v1/memory/quarantined", "/v1/memory/summaries?project=threads", "/v1/memory/flag_stale?project=threads",
            "/v1/memory/get/", "/v1/memory/list/", "/v1/memory/listing?project=threads", "/v1/memory?project=threads",
            "/v1/_whoami", "/v1/tuples/registry", "/v1/tuples/subspace_list?prefix=board/", "/v1/catalog",
            "/v1/vectors", "/v1/service-tokens/list", "/v1/identity", "/v1/plans/list"}) {
            assertThat(get(boardReadA, path).statusCode()).as(path).isEqualTo(403);
        }
    }

    @Test
    void tuplesAndAdminAndMint_areRefused() throws Exception {
        assertThat(sendAs(boardReadA, "POST", "/v1/tuples/out", Map.of(
            "subspace", "board/ci/x", "keys", Map.of("topic", "x"), "dims", Map.of("from", "x"))).statusCode()).isEqualTo(403);
        var rdOther = sendAs(boardReadA, "POST", "/v1/tuples/rd", Map.of(
            "subspace", "board/ci/x", "keys_pattern", Map.of()));
        assertThat(rdOther.statusCode()).isEqualTo(403);
        assertThat(rdOther.body()).as("RDR-264 Step 5: the filter admits /rd, so the handler's own refusal names the scope")
            .contains("'board-read'");
        for (String route : new String[] {"/v1/tenants/create", "/v1/service-tokens/issue", "/v1/service-tokens/rotate",
                                          "/v1/service-tokens/revoke", "/v1/service-tokens/list"}) {
            assertThat(sendAs(boardReadA, "POST", route, Map.of("tenant", TENANT_A)).statusCode())
                .as("a board-read bearer on %s", route).isEqualTo(403);
        }
        assertThat(sendAs(boardReadA, "POST", "/v1/data-tokens/mint", Map.of("tenant", TENANT_A)).statusCode())
            .isEqualTo(403);
    }

    // ── a project other than threads and asks ────────────────────────────────

    @Test
    void anotherProject_is403_onEveryAllowedRoute() throws Exception {
        for (String project : new String[] {"secret", "Threads", "THREADS", "threads2", "thread", "threads/x", "asks-old",
                                            "identity/i1", " threads", "threads ", "*", "%", "_", ".", "default"}) {
            String p = URLEncoder.encode(project, StandardCharsets.UTF_8);
            assertThat(get(boardReadA, "/v1/memory/list?project=" + p).statusCode()).as("list %s", project).isEqualTo(403);
            assertThat(get(boardReadA, "/v1/memory/get?title=private-a&project=" + p).statusCode())
                .as("get %s", project).isEqualTo(403);
            assertThat(get(boardReadA, "/v1/memory/all?project=" + p).statusCode()).as("all %s", project).isEqualTo(403);
        }
        assertThat(get(tenantAToken, "/v1/memory/get?project=secret&title=private-a").statusCode())
            .as("the row exists: the refusal is the scope's").isEqualTo(200);
    }

    // ── a missing, blank, wildcard, repeated or disguised project ────────────

    @Test
    void aMissingOrBlankProject_is403_notDefaulted() throws Exception {
        for (String path : new String[] {
            "/v1/memory/list", "/v1/memory/list?", "/v1/memory/list?limit=5", "/v1/memory/list?project=",
            "/v1/memory/list?project", "/v1/memory/list?agent=x", "/v1/memory/get?title=session-a",
            "/v1/memory/get?project=&title=session-a", "/v1/memory/all", "/v1/memory/all?title_kinds=rdr_status"}) {
            assertThat(get(boardReadA, path).statusCode()).as(path).isEqualTo(403);
        }
    }

    @Test
    void aRepeatedOrEncodedProject_cannotSmuggleAnotherProject() throws Exception {
        for (String q : new String[] {
            "project=threads&project=secret", "project=secret&project=threads", "project=threads&pr%6Fject=secret",
            "pr%6Fject=secret&project=threads", "project=threads&project=threads", "PROJECT=threads", "project%00=threads",
            "project=threads%00secret", "project=threads%26project%3Dsecret", "project=%74hreads%0a",
            "project=threads&Project=secret"}) {
            var resp = get(boardReadA, "/v1/memory/list?" + q);
            assertThat(resp.statusCode()).as("list?%s: %s", q, resp.body()).isEqualTo(403);
            assertThat(get(boardReadA, "/v1/memory/all?" + q).statusCode()).as("all?%s", q).isEqualTo(403);
        }
    }

    @Test
    void anIdLookup_is403_evenWithAnAllowedProject() throws Exception {
        long secretId = idOf(tenantAToken, "secret", "private-a");
        for (String q : new String[] {"id=" + secretId, "id=" + secretId + "&project=threads",
                                      "project=threads&id=" + secretId, "project=threads&title=session-a&id=" + secretId}) {
            assertThat(get(boardReadA, "/v1/memory/get?" + q).statusCode()).as("get?%s", q).isEqualTo(403);
        }
    }

    @Test
    void anUnknownParameter_is403() throws Exception {
        assertThat(get(boardReadA, "/v1/memory/list?project=threads&access=silent").statusCode()).isEqualTo(403);
        assertThat(get(boardReadA, "/v1/memory/get?project=threads&title=session-a&x=1").statusCode()).isEqualTo(403);
        assertThat(get(boardReadA, "/v1/memory/all?project=threads&offset=1").statusCode()).isEqualTo(403);
    }

    // ── the tenant is the token's own ────────────────────────────────────────

    @Test
    void crossTenant_theTokenReadsOnlyItsOwnTenant() throws Exception {
        JsonNode rowsA = MAPPER.readTree(get(boardReadA, "/v1/memory/list?project=threads").body());
        List<String> titles = new ArrayList<>();
        rowsA.forEach(r -> titles.add(r.get("title").asText()));
        assertThat(titles).contains("session-a").doesNotContain("session-b");

        // The client's X-Nexus-Tenant header is never trusted: naming tenant B changes nothing.
        var spoof = TestHttp.request(base() + "/v1/memory/list?project=threads")
            .header("Authorization", "Bearer " + boardReadA).header("X-Nexus-Tenant", TENANT_B).GET().build();
        var spoofResp = http.send(spoof, HttpResponse.BodyHandlers.ofString());
        assertThat(spoofResp.statusCode()).isEqualTo(200);
        assertThat(spoofResp.body()).contains("session-a").doesNotContain("session-b");

        // B's row is not reachable by title under A's token; B's own token reaches it.
        assertThat(get(boardReadA, "/v1/memory/get?project=threads&title=session-b").statusCode()).isEqualTo(404);
        assertThat(get(boardReadB, "/v1/memory/get?project=threads&title=session-b").statusCode()).isEqualTo(200);
        assertThat(get(boardReadA, "/v1/memory/all?project=asks").body()).contains("answer-a").doesNotContain("answer-b");
    }

    // ── issuance ─────────────────────────────────────────────────────────────

    @Test
    void issue_operatorForAnyTenant_andTheResponseNamesTheScope() throws Exception {
        JsonNode r = postJsonAs(BOOT, "/v1/service-tokens/issue",
            "{\"tenant\":\"br-issue-any\",\"label\":\"lab-panel\",\"scope\":\"board-read\"}");
        assertThat(r.get("scope").asText()).isEqualTo("board-read");
        assertThat(scopeOfHash(r.get("token_hash").asText())).isEqualTo("board-read");
    }

    @Test
    void issue_aTenantForItsOwnTenant_butNotForAnother() throws Exception {
        String tok = postJsonAs(BOOT, "/v1/tenants/create", "{\"name\":\"br-self\"}").get("token").asText();
        var own = sendAs(tok, "POST", "/v1/service-tokens/issue", Map.of("tenant", "br-self", "scope", "board-read"));
        assertThat(own.statusCode()).as("self-tenant board-read issuance: %s", own.body()).isEqualTo(200);
        assertThat(scopeOfHash(MAPPER.readTree(own.body()).get("token_hash").asText())).isEqualTo("board-read");
        var cross = sendAs(tok, "POST", "/v1/service-tokens/issue", Map.of("tenant", TENANT_A, "scope", "board-read"));
        assertThat(cross.statusCode()).as("cross-tenant: %s", cross.body()).isEqualTo(403);
    }

    @Test
    void issue_aBoardReadBearerCannotIssueAnything_andAMintBearerCannotIssueIt() throws Exception {
        var viaBoardRead = sendAs(boardReadA, "POST", "/v1/service-tokens/issue",
            Map.of("tenant", TENANT_A, "scope", "board-read"));
        assertThat(viaBoardRead.statusCode()).isEqualTo(403);
        String mint = postJsonAs(BOOT, "/v1/service-tokens/issue",
            "{\"tenant\":\"br-mint\",\"scope\":\"mint\"}").get("token").asText();
        assertThat(sendAs(mint, "POST", "/v1/service-tokens/issue", Map.of("tenant", "br-mint", "scope", "board-read"))
            .statusCode()).isEqualTo(403);
    }

    @Test
    void issue_anUnknownScopeIsStillRefused() throws Exception {
        var resp = sendAs(BOOT, "POST", "/v1/service-tokens/issue", Map.of("tenant", TENANT_A, "scope", "board-reader"));
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(resp.body()).contains("board-read");
    }

    @Test
    void revoke_aTenantRevokesItsOwnBoardReadToken_andItStopsAtOnce() throws Exception {
        String tok = postJsonAs(BOOT, "/v1/tenants/create", "{\"name\":\"br-revoke\"}").get("token").asText();
        JsonNode issued = postJsonAs(tok, "/v1/service-tokens/issue", "{\"tenant\":\"br-revoke\",\"scope\":\"board-read\"}");
        String raw = issued.get("token").asText();
        assertThat(get(raw, "/v1/memory/list?project=threads").statusCode()).isEqualTo(200);
        var revoked = sendAs(tok, "POST", "/v1/service-tokens/revoke", Map.of("selector", issued.get("token_hash").asText()));
        assertThat(revoked.statusCode()).as(revoked.body()).isEqualTo(200);
        assertThat(get(raw, "/v1/memory/list?project=threads").statusCode()).isEqualTo(401);
    }

    // ── rotate: the nexus-r3ur5 mixed-scope collapse, for board-read ─────────

    @Test
    void rotate_aMixedScopeTenantWithNoScope_refuses409_andExpiresNothing() throws Exception {
        postJsonAs(BOOT, "/v1/service-tokens/issue", "{\"tenant\":\"br-rot-refuse\"}");
        JsonNode br = postJsonAs(BOOT, "/v1/service-tokens/issue", "{\"tenant\":\"br-rot-refuse\",\"scope\":\"board-read\"}");
        var resp = sendAs(BOOT, "POST", "/v1/service-tokens/rotate", Map.of("tenant", "br-rot-refuse"));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(409);
        JsonNode body = MAPPER.readTree(resp.body());
        List<String> scopes = new ArrayList<>();
        body.get("scopes").forEach(n -> scopes.add(n.asText()));
        assertThat(scopes).containsExactlyInAnyOrder("tenant", "board-read");
        try (Connection su = pg.createConnection("")) {
            var row = DSL.using(su, SQLDialect.POSTGRES).select(SERVICE_TOKENS.EXPIRES_AT)
                .from(SERVICE_TOKENS).where(SERVICE_TOKENS.TOKEN_HASH.eq(br.get("token_hash").asText())).fetchOne();
            assertThat(row.value1()).as("a refused rotate expires nothing").isNull();
        }
        assertThat(get(br.get("token").asText(), "/v1/memory/list?project=threads").statusCode()).isEqualTo(200);
    }

    @Test
    void rotate_withScopeBoardRead_rotatesOnlyThat_andTheReplacementIsBoardRead() throws Exception {
        JsonNode tenantTok = postJsonAs(BOOT, "/v1/service-tokens/issue", "{\"tenant\":\"br-rot-scope\"}");
        JsonNode br = postJsonAs(BOOT, "/v1/service-tokens/issue", "{\"tenant\":\"br-rot-scope\",\"scope\":\"board-read\"}");
        JsonNode rotated = postJsonAs(BOOT, "/v1/service-tokens/rotate",
            "{\"tenant\":\"br-rot-scope\",\"scope\":\"board-read\",\"grace_seconds\":300}");
        assertThat(rotated.get("scope").asText()).isEqualTo("board-read");
        String fresh = rotated.get("token").asText();
        assertThat(scopeOfHash(rotated.get("token_hash").asText())).isEqualTo("board-read");
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            assertThat(dsl.select(SERVICE_TOKENS.EXPIRES_AT).from(SERVICE_TOKENS)
                .where(SERVICE_TOKENS.TOKEN_HASH.eq(br.get("token_hash").asText())).fetchOne().value1())
                .as("the old board-read token grace-expires").isNotNull();
            assertThat(dsl.select(SERVICE_TOKENS.EXPIRES_AT).from(SERVICE_TOKENS)
                .where(SERVICE_TOKENS.TOKEN_HASH.eq(tenantTok.get("token_hash").asText())).fetchOne().value1())
                .as("the tenant-scope token is untouched").isNull();
        }
        assertThat(get(fresh, "/v1/memory/list?project=threads").statusCode()).isEqualTo(200);
        assertThat(sendAs(fresh, "POST", "/v1/memory/put", Map.of("project", "threads", "title", "t", "content", "c"))
            .statusCode()).as("the replacement is still read-only, not a tenant token").isEqualTo(403);
    }

    @Test
    void rotate_aSingleScopeBoardReadTenant_keepsTheScope() throws Exception {
        postJsonAs(BOOT, "/v1/service-tokens/issue", "{\"tenant\":\"br-rot-single\",\"scope\":\"board-read\"}");
        JsonNode rotated = postJsonAs(BOOT, "/v1/service-tokens/rotate", "{\"tenant\":\"br-rot-single\"}");
        assertThat(rotated.get("scope").asText()).isEqualTo("board-read");
        assertThat(scopeOfHash(rotated.get("token_hash").asText())).isEqualTo("board-read");
    }

    // ── the CHECK constraint (service-tokens-008) ────────────────────────────

    @Test
    void chkServiceTokensScope_acceptsBoardRead_stillRejectsUnknown() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES),
                "raw-chk-board-read-accept", "chk-board-read-tenant", "chk-probe", "board-read", null, null);
        }
        assertThat(scopeOfHash(TokenHashing.sha256Hex("raw-chk-board-read-accept")))
            .isEqualTo("board-read");
        assertThatThrownBy(() -> {
            try (Connection su = pg.createConnection("")) {
                su.setAutoCommit(true);
                PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES),
                    "raw-chk-unknown-scope-2", "chk-unknown-tenant-2", "chk-probe", "not-a-real-scope", null, null);
            }
        }).isInstanceOf(org.jooq.exception.DataAccessException.class);
        // The earlier scopes survive the constraint swap.
        for (String scope : new String[] {"tenant", "mint", "mint-locked", "board-ci"}) {
            try (Connection su = pg.createConnection("")) {
                su.setAutoCommit(true);
                PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES),
                    "raw-chk-keeps-" + scope, "chk-keeps-" + scope, "chk-probe", scope, null, null);
            }
        }
    }


    // ── a board-read read writes nothing (no access tracking) ────────────────

    @Test
    void aBoardReadRead_recordsNoAccess_whereATenantGetDoes() throws Exception {
        put(tenantAToken, "threads", "access-probe", "a row to read");
        var before = accessOf("threads", "access-probe");

        // Every read the credential has: /get, /all and /list.
        assertThat(get(boardReadA, "/v1/memory/get?project=threads&title=access-probe").statusCode()).isEqualTo(200);
        assertThat(get(boardReadA, "/v1/memory/all?project=threads").statusCode()).isEqualTo(200);
        assertThat(get(boardReadA, "/v1/memory/list?project=threads").statusCode()).isEqualTo(200);
        var afterBoardRead = accessOf("threads", "access-probe");
        assertThat(afterBoardRead).as("board-read reads leave access_count and last_accessed untouched").isEqualTo(before);

        // Control: the same /get as a tenant token does record an access, so the assertion above can fail.
        assertThat(get(tenantAToken, "/v1/memory/get?project=threads&title=access-probe").statusCode()).isEqualTo(200);
        var afterTenant = accessOf("threads", "access-probe");
        assertThat(afterTenant.accessCount()).isEqualTo(before.accessCount() + 1);
        assertThat(afterTenant.lastAccessed()).isNotEqualTo(before.lastAccessed());
    }

    @Test
    void aBoardReadGet_returnsTheRowAsStored_notWithAnIncrementedCount() throws Exception {
        put(tenantAToken, "asks", "access-shape", "{\"answer\":\"x\"}");
        var stored = accessOf("asks", "access-shape");
        JsonNode viaBoardRead = MAPPER.readTree(get(boardReadA, "/v1/memory/get?project=asks&title=access-shape").body());
        assertThat(viaBoardRead.get("access_count").asInt()).isEqualTo(stored.accessCount());
        JsonNode viaTenant = MAPPER.readTree(get(tenantAToken, "/v1/memory/get?project=asks&title=access-shape").body());
        assertThat(viaTenant.get("access_count").asInt()).isEqualTo(stored.accessCount() + 1);
    }

    // ── RDR-264 Step 5: rd and wait on the two notice subspaces ──────────────

    private static final List<String> NOTICE_SUBSPACES = List.of("notice/memory/threads", "notice/memory/asks");

    private HttpResponse<String> rdAs(String bearer, Object subspace, Object keysPattern, Object timeoutS) throws Exception {
        Map<String, Object> body = new java.util.LinkedHashMap<>();
        body.put("subspace", subspace);
        if (keysPattern != null) {
            body.put("keys_pattern", keysPattern);
        }
        if (timeoutS != null) {
            body.put("timeout_s", timeoutS);
        }
        return sendAs(bearer, "POST", "/v1/tuples/rd", body);
    }

    private static List<String> titlesOf(JsonNode tuples) throws Exception {
        List<String> titles = new ArrayList<>();
        for (JsonNode t : tuples) {
            JsonNode body = t.get("body");
            titles.add(MAPPER.readTree(body.isTextual() ? body.asText() : body.toString()).get("title").asText());
        }
        return titles;
    }

    @Test
    void rd_onEachNoticeSubspace_passes_andReturnsOnlyTheTokensTenantsNotices() throws Exception {
        for (String project : new String[] {"threads", "asks"}) {
            var resp = rdAs(boardReadA, "notice/memory/" + project, null, null);
            assertThat(resp.statusCode()).as("rd %s: %s", project, resp.body()).isEqualTo(200);
            JsonNode tuples = MAPPER.readTree(resp.body()).get("tuples");
            assertThat(tuples).as("the setup writes left notices for %s", project).isNotEmpty();
            assertThat(titlesOf(tuples)).doesNotContain("session-b", "answer-b");
            var matching = rdAs(boardReadA, "notice/memory/" + project, Map.of("project", project), 0);
            assertThat(matching.statusCode()).as("the matching keys_pattern: %s", matching.body()).isEqualTo(200);
            assertThat(MAPPER.readTree(matching.body()).get("tuples")).isNotEmpty();
        }
        assertThat(titlesOf(MAPPER.readTree(rdAs(boardReadA, "notice/memory/threads", null, null).body()).get("tuples")))
            .contains("session-a");
        assertThat(titlesOf(MAPPER.readTree(rdAs(boardReadB, "notice/memory/threads", null, null).body()).get("tuples")))
            .contains("session-b").doesNotContain("session-a");
    }

    @Test
    void wait_overBothNoticeSubspaces_passes_andReturnsTheNoticesOfBoth() throws Exception {
        var resp = sendAs(boardReadA, "POST", "/v1/tuples/wait", Map.of("subspaces", List.of(
            Map.of("subspace", "notice/memory/threads", "keys_pattern", Map.of("project", "threads")),
            Map.of("subspace", "notice/memory/asks")), "timeout_s", 0));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        Map<String, Integer> bySubspace = new java.util.HashMap<>();
        for (JsonNode r : MAPPER.readTree(resp.body()).get("results")) {
            bySubspace.merge(r.get("subspace").asText(), r.get("tuples").size(), Integer::sum);
        }
        assertThat(bySubspace.keySet()).containsExactlyInAnyOrderElementsOf(NOTICE_SUBSPACES);
        assertThat(bySubspace.values()).allSatisfy(n -> assertThat(n).isPositive());
    }

    @Test
    void rd_withAnEmptyKeysPattern_isTheSameAsAnAbsentOne() throws Exception {
        var absent = rdAs(boardReadA, "notice/memory/threads", null, 0);
        var empty = rdAs(boardReadA, "notice/memory/threads", Map.of(), 0);
        assertThat(absent.statusCode()).as(absent.body()).isEqualTo(200);
        assertThat(empty.statusCode()).as(empty.body()).isEqualTo(200);
        assertThat(titlesOf(MAPPER.readTree(empty.body()).get("tuples")))
            .isEqualTo(titlesOf(MAPPER.readTree(absent.body()).get("tuples"))).isNotEmpty();
    }

    @Test
    void rd_onAnotherSubspaceOrAnotherPattern_is403_naming_boardRead() throws Exception {
        Object[][] cases = {
            {"board/ci/x", null}, {"notice/memory/secret", null}, {"notice/memory/Threads", null},
            {"notice/memory/threads/x", null}, {"notice/memory/", null}, {"mailbox/x", null}, {"aspects", null},
            {"notice/memory/threads", Map.of("project", "asks")}, {"notice/memory/asks", Map.of("project", "threads")},
            {"notice/memory/threads", Map.of("project", "threads", "title", "session-a")},
            {"notice/memory/threads", Map.of("title", "session-a")}};
        for (Object[] c : cases) {
            var resp = rdAs(boardReadA, c[0], c[1], 0);
            assertThat(resp.statusCode()).as("rd %s %s: %s", c[0], c[1], resp.body()).isEqualTo(403);
            assertThat(resp.body()).as("rd %s %s", c[0], c[1]).contains("'board-read'");
        }
    }

    @Test
    void wait_withAnotherSubspace_orAnAnnounce_isA403_naming_boardRead() throws Exception {
        Map<String, Object> threads = Map.of("subspace", "notice/memory/threads");
        List<Object> bodies = List.of(
            Map.of("subspaces", List.of(threads, Map.of("subspace", "notice/memory/secret")), "timeout_s", 0),
            Map.of("subspaces", List.of(Map.of("subspace", "board/ci/x")), "timeout_s", 0),
            Map.of("subspaces", List.of(Map.of("subspace", "notice/memory/threads",
                "keys_pattern", Map.of("project", "asks"))), "timeout_s", 0),
            Map.of("subspaces", List.of(Map.of("subspace", "notice/memory/threads",
                "announce", Map.of("interval_s", 5, "max", 3, "subscriber", "x"))), "timeout_s", 0),
            Map.of("subspaces", List.of(threads, Map.of("subspace", "notice/memory/asks",
                "announce", Map.of("interval_s", 5, "max", 3))), "timeout_s", 0));
        for (Object body : bodies) {
            var resp = sendAs(boardReadA, "POST", "/v1/tuples/wait", body);
            assertThat(resp.statusCode()).as("wait %s: %s", body, resp.body()).isEqualTo(403);
            assertThat(resp.body()).as("wait %s", body).contains("'board-read'");
        }
    }

    @Test
    void everyOtherTuplesRoute_is403_andRdAndWaitOnlyWithPostAndNoQueryString() throws Exception {
        Map<String, Object> rd = Map.of("subspace", "notice/memory/threads");
        for (String op : new String[] {"rdp", "out", "in", "inp", "ack", "nack", "renew", "release", "registry",
                                       "subspace_list", "subspace_stats", "park_stats", "mailbox_peek", "x"}) {
            for (String method : new String[] {"POST", "GET"}) {
                var resp = "GET".equals(method) ? get(boardReadA, "/v1/tuples/" + op)
                    : sendAs(boardReadA, method, "/v1/tuples/" + op, rd);
                assertThat(resp.statusCode()).as("%s %s: %s", method, op, resp.body()).isEqualTo(403);
                assertThat(resp.body()).as("%s %s", method, op).contains("'board-read'");
            }
        }
        for (String route : new String[] {"/v1/tuples/rd", "/v1/tuples/wait"}) {
            assertThat(get(boardReadA, route).statusCode()).as("GET " + route).isEqualTo(403);
            assertThat(sendAs(boardReadA, "POST", route + "?x=1", rd).statusCode()).as("query on " + route).isEqualTo(403);
            assertThat(sendAs(boardReadA, "PUT", route, rd).statusCode()).as("PUT " + route).isEqualTo(403);
        }
    }

    @Test
    void anOutAttempt_writesNothing() throws Exception {
        var resp = sendAs(boardReadA, "POST", "/v1/tuples/out", Map.of("subspace", "board/ci/br-forged",
            "keys", Map.of("topic", "br-forged"), "dims", Map.of("from", "x")));
        assertThat(resp.statusCode()).isEqualTo(403);
        var probe = sendAs(tenantAToken, "POST", "/v1/tuples/rdp", Map.of("subspace", "board/ci/br-forged"));
        assertThat(MAPPER.readTree(probe.body()).get("tuples")).as("nothing was written").isEmpty();
    }

    @Test
    void aTimeoutAboveTheEnginesCap_is400_TimeoutTooLong_notABoardReadCap() throws Exception {
        var rd = rdAs(boardReadA, "notice/memory/threads", null, 100_000);
        assertThat(rd.statusCode()).as(rd.body()).isEqualTo(400);
        assertThat(MAPPER.readTree(rd.body()).get("error").asText()).isEqualTo("TimeoutTooLong");
        var wait = sendAs(boardReadA, "POST", "/v1/tuples/wait", Map.of(
            "subspaces", List.of(Map.of("subspace", "notice/memory/asks")), "timeout_s", 100_000));
        assertThat(wait.statusCode()).as(wait.body()).isEqualTo(400);
        assertThat(MAPPER.readTree(wait.body()).get("error").asText()).isEqualTo("TimeoutTooLong");
    }

    @Test
    void aTenantToken_isUnchanged_byTheBoardReadAdmission() throws Exception {
        assertThat(rdAs(tenantAToken, "notice/memory/threads", null, 0).statusCode()).isEqualTo(200);
        assertThat(rdAs(tenantAToken, "board/ci/x", Map.of(), 0).statusCode()).as("a tenant may read any subspace").isEqualTo(200);
        assertThat(sendAs(tenantAToken, "POST", "/v1/tuples/wait", Map.of("subspaces", List.of(
            Map.of("subspace", "notice/memory/threads"), Map.of("subspace", "board/ci/x")), "timeout_s", 0)).statusCode())
            .isEqualTo(200);
    }

    // ── every registered route, the encoded path ─────────────────────────────

    /** Paths whose context carries no auth filter: a scope never reaches them. */
    private static final java.util.Set<String> UNAUTHENTICATED_CONTEXTS = java.util.Set.of(
        "/health", "/livez", "/version", "/v1/status", "/v1/install-ping");

    @Test
    void everyRegisteredContextOutsideMemory_refusesABoardReadBearer() throws Exception {
        List<String> paths = registeredContextPaths();
        assertThat(paths).as("the scan of the createContext calls found the contexts").hasSizeGreaterThanOrEqualTo(30)
            .contains("/v1/catalog", "/v1/vectors", "/v1/service-tokens", "/v1/tuples", "/v1/memory", "/v1/plans",
                "/v1/admin/manifest-labels-check");
        int refused = 0;
        for (String path : paths) {
            if (UNAUTHENTICATED_CONTEXTS.contains(path) || path.equals("/v1/memory")) continue;
            // A conditionally registered context (the test-only tenant reset) is absent here: its 404 is not a pass.
            boolean conditional = path.equals(dev.nexus.service.http.TenantResetHandler.PATH);
            for (String target : new String[] {path, path + "/x"}) {
                for (String method : new String[] {"GET", "POST"}) {
                    var req = TestHttp.request(base() + target).header("Authorization", "Bearer " + boardReadA)
                        .header("Content-Type", "application/json")
                        .method(method, "GET".equals(method) ? HttpRequest.BodyPublishers.noBody()
                            : HttpRequest.BodyPublishers.ofString("{}")).build();
                    var resp = http.send(req, HttpResponse.BodyHandlers.ofString());
                    if (conditional && resp.statusCode() == 404) continue;
                    assertThat(resp.statusCode()).as("%s %s: %s", method, target, resp.body()).isEqualTo(403);
                    assertThat(resp.body()).as("%s %s names the scope", method, target).contains("'board-read'");
                    refused++;
                }
            }
        }
        assertThat(refused).as("non-vacuity: the loop refused requests").isGreaterThanOrEqualTo(100);
    }

    @Test
    void aPercentEncodedPath_isJudgedTheSameByBothLayers() throws Exception {
        // The filter and the handler both read the DECODED path (getRequestURI().getPath()), so %6C is the letter l in both.
        var plain = get(boardReadA, "/v1/memory/list?project=threads");
        var encoded = get(boardReadA, "/v1/memory/%6Cist?project=threads");
        assertThat(plain.statusCode()).isEqualTo(200);
        assertThat(encoded.statusCode()).as("the encoded list route is the list route: %s", encoded.body()).isEqualTo(200);
        assertThat(MAPPER.readTree(encoded.body())).isEqualTo(MAPPER.readTree(plain.body()));
        // Encoding grants nothing: another project and a write route stay refused, by the filter's rule.
        assertThat(get(boardReadA, "/v1/memory/%6Cist?project=secret").statusCode()).isEqualTo(403);
        assertThat(get(boardReadA, "/v1/memory/%61ll?project=secret").statusCode()).isEqualTo(403);
        assertThat(get(boardReadA, "/v1/memory/%67et?id=1").statusCode()).isEqualTo(403);
        assertThat(sendAs(boardReadA, "POST", "/v1/memory/%70ut", Map.of(
            "project", "threads", "title", "forged-encoded", "content", "x")).statusCode()).isEqualTo(403);
        assertThat(get(tenantAToken, "/v1/memory/get?project=threads&title=forged-encoded").statusCode())
            .as("nothing was written").isEqualTo(404);
        // An encoded slash and a dot segment do not reach another route either.
        assertThat(get(boardReadA, "/v1/memory/..%2Fcatalog?project=threads").statusCode()).isEqualTo(403);
        assertThat(get(boardReadA, "/v1/memory/list%2F?project=threads").statusCode()).isEqualTo(403);
    }

    // ── Helpers ───────────────────────────────────────────────────────────────

    /** The memory row's access columns, read straight from the table (superuser: not through any route). */
    private record Access(int accessCount, java.time.OffsetDateTime lastAccessed) {}

    private Access accessOf(String project, String title) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var row = DSL.using(su, SQLDialect.POSTGRES)
                .select(dev.nexus.service.jooq.nexus.Tables.MEMORY.ACCESS_COUNT, dev.nexus.service.jooq.nexus.Tables.MEMORY.LAST_ACCESSED)
                .from(dev.nexus.service.jooq.nexus.Tables.MEMORY)
                .where(dev.nexus.service.jooq.nexus.Tables.MEMORY.TENANT_ID.eq(TENANT_A)
                    .and(dev.nexus.service.jooq.nexus.Tables.MEMORY.PROJECT.eq(project))
                    .and(dev.nexus.service.jooq.nexus.Tables.MEMORY.TITLE.eq(title)))
                .fetchOne();
            assertThat(row).as("%s/%s exists", project, title).isNotNull();
            return new Access(row.value1(), row.value2());
        }
    }

    /**
     * Every path a {@code createContext} call in the engine registers, read from EVERY source file under
     * {@code service/src/main/java} that contains the call: a string literal, a {@code Handler.PATH} constant (resolved by
     * reflection), or a manifest check's path. An argument of any other shape fails the test, the four files known to
     * register must be among those found, and the number of call sites matched must equal the number of
     * {@code createContext(} occurrences, so a new registering file or a new call form cannot escape the sweep.
     */
    private static List<String> registeredContextPaths() throws Exception {
        java.nio.file.Path root = java.nio.file.Path.of("src", "main", "java");
        var call = java.util.regex.Pattern.compile("createContext\\(\\s*([^,]+?)\\s*,");
        var constant = java.util.regex.Pattern.compile("(?:[\\w.]*\\.)?(\\w+)\\.(PATH|MARKER_PATH)");
        var out = new java.util.LinkedHashSet<String>();
        var filesFound = new java.util.TreeSet<String>();
        int occurrences = 0;
        int matched = 0;
        try (var walk = java.nio.file.Files.walk(root)) {
            for (var src : walk.filter(f -> f.toString().endsWith(".java")).toList()) {
                String text = java.nio.file.Files.readString(src);
                int here = text.split("createContext\\(", -1).length - 1;
                if (here == 0) continue;
                filesFound.add(src.getFileName().toString());
                occurrences += here;
                var m = call.matcher(text);
                while (m.find()) {
                    matched++;
                    String arg = m.group(1);
                    if (arg.startsWith("\"") && arg.endsWith("\"")) {
                        out.add(arg.substring(1, arg.length() - 1));
                    } else if (arg.equals("check.path()")) {
                        for (var check : dev.nexus.service.db.ManifestCheck.values()) out.add(check.path());
                    } else {
                        var c = constant.matcher(arg);
                        assertThat(c.matches()).as("a createContext path argument of an unknown shape: %s in %s", arg, src).isTrue();
                        Class<?> cls = Class.forName("dev.nexus.service.http." + c.group(1));
                        out.add((String) cls.getField(c.group(2)).get(null));
                    }
                }
            }
        }
        assertThat(filesFound).as("the sweep found the files known to register contexts")
            .contains("NexusService.java", "TenantDataRoutes.java", "TenantImportWiring.java", "ManifestCheckWiring.java");
        assertThat(matched).as("every createContext( occurrence is a call site the sweep understood").isEqualTo(occurrences);
        return new ArrayList<>(out);
    }

    private String base() {
        return "http://127.0.0.1:" + port;
    }

    private void put(String bearer, String project, String title, String content) throws Exception {
        var resp = sendAs(bearer, "POST", "/v1/memory/put", Map.of("project", project, "title", title, "content", content));
        assertThat(resp.statusCode()).as("seed %s/%s: %s", project, title, resp.body()).isEqualTo(200);
    }

    private long idOf(String bearer, String project, String title) throws Exception {
        var resp = get(bearer, "/v1/memory/get?project=" + project + "&title=" + title);
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        return MAPPER.readTree(resp.body()).get("id").asLong();
    }

    private String scopeOfHash(String hash) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var rows = DSL.using(su, SQLDialect.POSTGRES).select(SERVICE_TOKENS.SCOPE).from(SERVICE_TOKENS)
                .where(SERVICE_TOKENS.TOKEN_HASH.eq(hash)).fetch(SERVICE_TOKENS.SCOPE);
            assertThat(rows).hasSize(1);
            return rows.get(0);
        }
    }

    private HttpResponse<String> sendAs(String bearer, String method, String path, Object body) throws Exception {
        var req = TestHttp.request(base() + path)
            .header("Authorization", "Bearer " + bearer)
            .header("Content-Type", "application/json")
            .method(method, HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body)))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> get(String bearer, String path) throws Exception {
        var req = TestHttp.request(base() + path).header("Authorization", "Bearer " + bearer).GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private JsonNode postJsonAs(String bearer, String path, String body) throws Exception {
        var req = TestHttp.request(base() + path)
            .header("Authorization", "Bearer " + bearer)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(body))
            .build();
        var resp = http.send(req, HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).as("POST %s -> %s", path, resp.body()).isEqualTo(200);
        return MAPPER.readTree(resp.body());
    }
}
