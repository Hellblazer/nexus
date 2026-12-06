// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TupleRepository;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.io.TempDir;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-205 Phase 1 Step 4 (bead nexus-em75s.4) — proves the constructor-level
 * half of "the boot check refuses to start" (the other half — {@code
 * TemplateRegistry.loadAtBoot} itself refusing on a breach — is already
 * pinned by {@code TemplateRegistryTest}'s {@code bootCheckRefusesOnEquality}
 * / {@code bootCheckRefusesWhenLogTtlIsShorter}, bead nexus-em75s.3):
 *
 * <ol>
 *   <li>{@code NexusService} constructed WITH a {@link TemplateRegistry}
 *       (the widest constructor, the one {@code Main.java} calls AFTER
 *       {@code TemplateRegistry.loadAtBoot} has already passed its own boot
 *       check) wires {@code /v1/tuples} live.</li>
 *   <li>{@code NexusService} constructed WITHOUT one (every narrower
 *       overload — what every OTHER handler test in this package already
 *       uses) leaves {@code /v1/tuples} unregistered (404), never a
 *       partially-wired NPE.</li>
 * </ol>
 *
 * <p>{@code Main.java}'s own ordering — {@code loadAtBoot} runs, and on a
 * {@code TemplateRegistryException} the process exits BEFORE {@code
 * NexusService} is ever constructed — is a straight-line boot sequence with
 * no branching to unit-test independently of spawning the real process;
 * combined with (1) above (a registry that DID pass its boot check reaches
 * this constructor and wires the route) and the existing loadAtBoot
 * boot-check tests, the two together are the proof the bead requires.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TupleHandlerWiringTest {

    private static final String TOKEN = "tuple-wiring-test-token-xyz123";
    private static final String SVC_ROLE = "svc_tuple_wiring_test";
    private static final String SVC_PASS = "svc_tuple_wiring_test_pass";
    private static final String TENANT = TenantConstants.DEFAULT_TENANT;

    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() {
    };

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    NexusService withRegistry;
    NexusService withoutRegistry;
    NexusService withMaxLiveRowsCap;
    HttpClient http;
    ObjectMapper mapper;

    @BeforeAll
    void startAll(@TempDir Path extraTemplateDir) throws Exception {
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

        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(10);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);

        TemplateRegistry registry = TemplateRegistry.loadAtBoot(
                null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L);

        withRegistry = new NexusService(0, TOKEN, svcDs, null, null, null, null, registry);
        withRegistry.start();

        withoutRegistry = new NexusService(0, TOKEN, svcDs);
        withoutRegistry.start();

        // RDR-211 Phase 1 Step 1 (bead nexus-rplay.5): a test-only template
        // carrying max_live_rows, layered on the bundled resources the same
        // way TupleRepositoryTest's probe/<id> is -- none of the v1 resource
        // templates declares this field yet (Step 2's job), so the route-level
        // typed-error test needs its own registry to exercise it over HTTP.
        Files.writeString(extraTemplateDir.resolve("probe-maxrows.yaml"), """
                name: probe-maxrows/<room>
                keys:
                  - id
                id_from: keys
                take:
                  enabled: false
                retention_seconds: 3600
                max_live_rows: 1
                """, StandardCharsets.UTF_8);
        TemplateRegistry maxLiveRowsRegistry = TemplateRegistry.loadAtBoot(extraTemplateDir.toString(), null,
                NexusService.SWEEP_INTERVAL_HOURS * 3600L);
        withMaxLiveRowsCap = new NexusService(0, TOKEN, svcDs, null, null, null, null, maxLiveRowsRegistry);
        withMaxLiveRowsCap.start();

        http = TestHttp.client();
    }

    @AfterAll
    void stopAll() throws Exception {
        if (withRegistry != null) {
            withRegistry.stop();
        }
        if (withoutRegistry != null) {
            withoutRegistry.stop();
        }
        if (withMaxLiveRowsCap != null) {
            withMaxLiveRowsCap.stop();
        }
        if (svcDs != null) {
            svcDs.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    @Test
    void registryPresent_tuplesRouteLive() throws Exception {
        var resp = get(withRegistry, "/v1/tuples/registry");
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body).containsKey("digest");
        // 6, not 3: RDR-211 Phase 1 Step 2 (bead nexus-rplay.8) added board/<topic>,
        // lock/<resource>, queue/<name> beside mailbox (and the since-retired ledger and directory).
        // 7 since RDR-220 added board/ci/<topic>; 8 since RDR-235 E3 added aspects;
        // 7 again since nexus-onjvw retired ledger/<session_id>; 6 since nexus-hczdo.2.1 retired directory/<name>; 7 since RDR-264 added notice/memory/<project>;
        // 8 since nexus-9hs8z.1 added session/state (RDR-265).
        assertThat((java.util.List<?>) body.get("templates")).hasSize(8);
    }

    /**
     * nexus-em75s.36: {@code registry()}'s wire form omitted {@code dimensions}
     * entirely (a Phase 2 client could not learn a template's required dims) and
     * gave no hint that a key's value is pinned to a set. The digest stays a
     * SHA-256 hex string throughout -- unchanged in form, even though its value
     * necessarily differs from before this bead (the canonical map now folds in
     * {@code key_values}).
     */
    @Test
    @SuppressWarnings("unchecked")
    void registryPresent_templatesCarryDimensionsAndKeyValues() throws Exception {
        var resp = get(withRegistry, "/v1/tuples/registry");
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);

        assertThat((String) body.get("digest")).matches("[0-9a-f]{64}");

        var templates = (java.util.List<Map<String, Object>>) body.get("templates");
        // The retired ledger/<session_id> carried this test's dimensions-and-pinned-values
        // assertions (agent_type, the optional commit/t2_ref/verify dims, kind pinned to
        // {start, report}); aspects (a pinned key) and mailbox (a required dim) now carry them.
        Map<String, Object> aspects = templates.stream()
                .filter(t -> "aspects".equals(t.get("name")))
                .findFirst().orElseThrow();
        var keyValues = (Map<String, Object>) aspects.get("key_values");
        assertThat(keyValues).containsEntry("queue", java.util.List.of("aspects"));

        assertThat(templates.stream().map(t -> (String) t.get("name")))
                .as("the retired ledger and directory templates are gone from the wire registry")
                .doesNotContain("ledger/<session_id>", "directory/<name>");

        Map<String, Object> mailbox = templates.stream()
                .filter(t -> "mailbox/<address>".equals(t.get("name")))
                .findFirst().orElseThrow();
        var mailboxDims = (Map<String, Object>) mailbox.get("dimensions");
        assertThat(mailboxDims).containsKeys("from", "kind", "correlation_id", "address_kind");
        // mailbox pins no key value -- key_values is omitted entirely, not an empty map.
        assertThat(mailbox).doesNotContainKey("key_values");
    }

    /**
     * RDR-265 (nexus-9hs8z.1): {@code registry()}'s wire form carries {@code replace_restarts_clock}
     * for {@code session/state}, and for no other template (the key is present only when true).
     */
    @Test
    @SuppressWarnings("unchecked")
    void registryPresent_sessionStateShowsReplaceRestartsClock() throws Exception {
        var resp = get(withRegistry, "/v1/tuples/registry");
        assertThat(resp.statusCode()).isEqualTo(200);
        var templates = (java.util.List<Map<String, Object>>) mapper.readValue(resp.body(), MAP_T).get("templates");
        Map<String, Object> state = templates.stream()
                .filter(t -> "session/state".equals(t.get("name")))
                .findFirst().orElseThrow();
        assertThat(state).containsEntry("replace_restarts_clock", true);
        assertThat(templates.stream().filter(t -> t.containsKey("replace_restarts_clock")).count()).isEqualTo(1);
        Map<String, Object> queue = templates.stream()
                .filter(t -> "queue/<name>".equals(t.get("name")))
                .findFirst().orElseThrow();
        assertThat(queue).as("an existing template's wire entry is unchanged").doesNotContainKey("replace_restarts_clock");
    }

    @Test
    void registryAbsent_tuplesRouteNotRegistered() throws Exception {
        var resp = get(withoutRegistry, "/v1/tuples/registry");
        assertThat(resp.statusCode()).isEqualTo(404);
    }

    /**
     * nexus-rplay.17 (code-review-expert finding 1): {@code renderTemplate}'s own
     * javadoc says a client learns a template's shape SOLELY from this response --
     * before this fix it omitted {@code lock}, {@code max_live_rows}, and {@code
     * claim_log_ttl_seconds} entirely, so a Phase 2 client could never learn a
     * template carries the lock flag or either scale-limit ceiling. {@code lock} is
     * ALWAYS present (a boolean, never omitted, since {@code false} is a real
     * answer, not an absence); {@code max_live_rows}/{@code claim_log_ttl_seconds}
     * mirror {@code max_body_bytes}'s existing conditional -- present only when the
     * template declares one.
     */
    @Test
    @SuppressWarnings("unchecked")
    void registryPresent_retentionBySuffixRenderedOnlyWhereDeclared() throws Exception {
        var resp = get(withRegistry, "/v1/tuples/registry");
        assertThat(resp.statusCode()).isEqualTo(200);
        var templates = (java.util.List<Map<String, Object>>) mapper.readValue(resp.body(), MAP_T).get("templates");

        Map<String, Object> ci = templates.stream().filter(t -> "board/ci/<topic>".equals(t.get("name"))).findFirst().orElseThrow();
        assertThat(ci.get("retention_by_suffix")).as("RDR-252: --owner rows live 35 days")
            .isEqualTo(Map.of("--owner", 3_024_000));
        assertThat(ci.get("retention_seconds")).isEqualTo(259_200);
        Map<String, Object> mailbox = templates.stream().filter(t -> "mailbox/<address>".equals(t.get("name"))).findFirst().orElseThrow();
        assertThat(mailbox).doesNotContainKey("retention_by_suffix");
    }

    @Test
    @SuppressWarnings("unchecked")
    void registryPresent_lockAndScaleLimitFieldsRendered() throws Exception {
        var resp = get(withRegistry, "/v1/tuples/registry");
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);
        var templates = (java.util.List<Map<String, Object>>) body.get("templates");

        Map<String, Object> lock = templates.stream()
                .filter(t -> "lock/<resource>".equals(t.get("name")))
                .findFirst().orElseThrow();
        assertThat(lock.get("lock")).as("lock/<resource> declares lock: true").isEqualTo(true);
        assertThat(lock.get("claim_log_ttl_seconds")).as("lock.yaml's own 30-day override")
                .isEqualTo(2_592_000);

        Map<String, Object> board = templates.stream()
                .filter(t -> "board/<topic>".equals(t.get("name")))
                .findFirst().orElseThrow();
        assertThat(board.get("max_live_rows")).as("board.yaml's own ceiling").isEqualTo(500);
        assertThat(board.get("lock")).as("board never sets lock -- must render false, not be omitted "
                + "or a stale true").isEqualTo(false);

        Map<String, Object> queue = templates.stream()
                .filter(t -> "queue/<name>".equals(t.get("name")))
                .findFirst().orElseThrow();
        assertThat(queue.get("claim_log_ttl_seconds")).as("queue.yaml's own 30-day override")
                .isEqualTo(2_592_000);

        Map<String, Object> mailbox = templates.stream()
                .filter(t -> "mailbox/<address>".equals(t.get("name")))
                .findFirst().orElseThrow();
        assertThat(mailbox.get("lock")).as("mailbox declares no lock -- must render false").isEqualTo(false);
        assertThat(mailbox).as("mailbox declares neither optional scale-limit field")
                .doesNotContainKeys("max_live_rows", "claim_log_ttl_seconds");
    }

    /**
     * nexus-em75s.35 (RDR-205 review finding M5): {@code claim_id} is the ack/nack
     * credential — a reader that never won the claim must never be able to read it
     * off a probe/read response. Round-trips a real claim through {@code /out} then
     * {@code /in} (so the row's persisted {@code claim_id} column is genuinely set,
     * not null), then reads it back via {@code /rd} and asserts the rendered tuple
     * carries {@code claimant}/{@code claim_state} but has NO {@code claim_id} key at
     * all — not null, absent — while the claimant who actually won the claim still
     * receives the credential via {@code /in}'s own top-level {@code claim_id} field.
     */
    @SuppressWarnings("unchecked")
    @Test
    void rd_claimedTuple_omitsClaimIdKey_keepsClaimantAndClaimState() throws Exception {
        String to = "wire-shape-test-addr";
        String from = "wire-shape-test-sender";
        String claimant = "wire-shape-test-claimant";

        var outResp = post(withRegistry, "/v1/tuples/out", Map.of(
                "subspace", "mailbox/" + to,
                "keys", Map.of("to", to),
                "dims", Map.of("from", from),
                "body", "hello",
                "nonce", "wire-shape-test-nonce-1"));
        assertThat(outResp.statusCode()).isEqualTo(200);

        var inResp = post(withRegistry, "/v1/tuples/in", Map.of(
                "subspace", "mailbox/" + to,
                "keys_pattern", Map.of("to", to),
                "claimant", claimant,
                "lease_s", 60));
        assertThat(inResp.statusCode()).isEqualTo(200);
        var inJson = mapper.readValue(inResp.body(), MAP_T);
        // The actual credential DOES reach the claimant — via /in's own top-level
        // field, never via the tuple object itself.
        assertThat(inJson.get("claim_id")).isNotNull();

        var rdResp = post(withRegistry, "/v1/tuples/rd", Map.of(
                "subspace", "mailbox/" + to,
                "keys_pattern", Map.of("to", to)));
        assertThat(rdResp.statusCode()).isEqualTo(200);
        var rdJson = mapper.readValue(rdResp.body(), MAP_T);
        var tuples = (java.util.List<Map<String, Object>>) rdJson.get("tuples");
        assertThat(tuples).hasSize(1);
        Map<String, Object> tuple = tuples.get(0);
        assertThat(tuple).containsEntry("claim_state", "claimed");
        assertThat(tuple).containsEntry("claimant", claimant);
        assertThat(tuple).doesNotContainKey("claim_id");
    }

    // ── descending reads (nexus-kp5q3) ──────────────────────────────────────

    /**
     * {@code order:"desc"} on {@code /rd} and {@code /rdp} returns the newest rows
     * newest-first AND echoes {@code "order":"desc"} at the top level. The echo is
     * the capability signal: an engine that predates the field reads the body as a
     * map, ignores the unknown key and answers ascending without it, so a client
     * that sees no echo knows it did not get a descending read. An ascending read
     * carries no {@code order} key, byte-identical to before.
     */
    @SuppressWarnings("unchecked")
    @Test
    void rdAndRdp_orderDesc_returnsNewestFirstAndEchoesTheOrder() throws Exception {
        String to = "wire-order-" + java.util.UUID.randomUUID();
        for (int i = 0; i < 3; i++) {
            assertThat(post(withRegistry, "/v1/tuples/out", Map.of(
                    "subspace", "mailbox/" + to,
                    "keys", Map.of("to", to),
                    "dims", Map.of("from", "sender"),
                    "body", "m" + i,
                    "nonce", "order-nonce-" + i)).statusCode()).isEqualTo(200);
        }
        var ascJson = mapper.readValue(post(withRegistry, "/v1/tuples/rdp", Map.of(
                "subspace", "mailbox/" + to, "keys_pattern", Map.of("to", to), "n", 10)).body(), MAP_T);
        assertThat(ascJson).as("an ascending read carries neither order nor limit")
                .doesNotContainKeys("order", "limit");
        var asc = (java.util.List<Map<String, Object>>) ascJson.get("tuples");
        assertThat(asc).hasSize(3);

        for (String route : new String[] {"/v1/tuples/rdp", "/v1/tuples/rd"}) {
            var resp = post(withRegistry, route, Map.of(
                    "subspace", "mailbox/" + to, "keys_pattern", Map.of("to", to),
                    "n", 2, "order", "desc"));
            assertThat(resp.statusCode()).as(route).isEqualTo(200);
            var json = mapper.readValue(resp.body(), MAP_T);
            assertThat(json).as(route).containsEntry("order", "desc");
            assertThat(json).as(route + ": the limit the read ran with").containsEntry("limit", 2);
            var tuples = (java.util.List<Map<String, Object>>) json.get("tuples");
            assertThat(tuples.stream().map(t -> t.get("id")).toList())
                    .as(route + ": the newest two, newest first")
                    .containsExactly(asc.get(2).get("id"), asc.get(1).get("id"));
        }
    }

    /**
     * A descending read asking for more rows than the read cap echoes the cap it ran
     * with, so the client can tell "short because cap-trimmed" (limit &lt; n, page full
     * at the limit) from "short because the subspace ran out" (page below the limit).
     */
    @Test
    void rdp_orderDesc_echoesTheReadCapWhenNExceedsIt() throws Exception {
        var resp = post(withRegistry, "/v1/tuples/rdp", Map.of(
                "subspace", "mailbox/wire-order-cap", "keys_pattern", Map.of("to", "wire-order-cap"),
                "n", 1000, "order", "desc"));
        assertThat(resp.statusCode()).isEqualTo(200);
        var json = mapper.readValue(resp.body(), MAP_T);
        assertThat(json).containsEntry("order", "desc")
                .containsEntry("limit", dev.nexus.service.db.TupleRepository.DEFAULT_READ_MAX);
    }

    @Test
    void rdp_orderNotAscOrDesc_is400() throws Exception {
        var resp = post(withRegistry, "/v1/tuples/rdp", Map.of(
                "subspace", "mailbox/wire-order-bad", "keys_pattern", Map.of("to", "x"),
                "order", "sideways"));
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(resp.body()).contains("order");
    }

    // ── lease_s optional on /in and /inp (nexus-xapt8, scalability research) ──

    /**
     * mailbox.yaml declares {@code take.max_lease_seconds} but no {@code
     * take.default_lease_seconds} -- an omitted {@code lease_s} against it
     * must still refuse, not silently succeed with some fallback the
     * template never configured. Review fix (nexus-xapt8 fix round, code
     * review finding 2): this refusal must be BYTE-IDENTICAL to what an
     * omitted {@code lease_s} against ANY of today's three production
     * templates already produced before this bead -- HTTP 400 {@code
     * {"error":"lease_s required"}} ({@code TupleHandler}'s plain {@code
     * IllegalArgumentException} catch, not the typed {@code SchemaViolation}
     * shape an earlier draft of this fix used -- see {@code TupleRepository
     * #claimOnce}'s own comment on why). This branch is reachable by every
     * shipped template today, so it is a presently-observable contract, not
     * a hypothetical one. The happy-path "omitted lease_s uses the
     * template's own default" case needs a template WITH a default, which
     * none of the three production templates declare -- proved instead at
     * the repository layer against a test-only template (
     * {@code TupleRepositoryTest#inp_leaseSecondsOmitted_templateHasDefault_usesTemplateDefault}).
     */
    @Test
    void in_leaseSOmitted_mailboxHasNoDefault_illegalArgument400_matchesPreCommitShape() throws Exception {
        String to = "wire-lease-omitted-addr";
        assertThat(post(withRegistry, "/v1/tuples/out", Map.of(
                "subspace", "mailbox/" + to,
                "keys", Map.of("to", to),
                "dims", Map.of("from", "sender"),
                "nonce", "wire-lease-omitted-nonce")).statusCode()).isEqualTo(200);

        var inResp = post(withRegistry, "/v1/tuples/in", Map.of(
                "subspace", "mailbox/" + to,
                "keys_pattern", Map.of("to", to),
                "claimant", "wire-lease-omitted-claimant"));
        assertThat(inResp.statusCode()).isEqualTo(400);
        assertThat(inResp.body())
                .as("byte-identical to the pre-commit shape: flat {\"error\":\"lease_s required\"}, "
                        + "never the typed SchemaViolation envelope")
                .isEqualTo("{\"error\":\"lease_s required\"}")
                .doesNotContain("SchemaViolation");
    }

    // ── subspace_list paging (a scalability research pass over this design, nexus-xapt8) ────

    /**
     * The additive-paging contract's own wire-shape proof: no {@code limit}
     * param at all must render EXACTLY the pre-paging response shape -- no
     * {@code next_cursor} key present (not even {@code null}), so an old
     * client's JSON parse sees nothing new.
     */
    @Test
    void subspaceList_noLimitParam_omitsNextCursorKeyEntirely() throws Exception {
        String to = "wire-paging-nolimit-addr";
        assertThat(post(withRegistry, "/v1/tuples/out", Map.of(
                "subspace", "mailbox/" + to,
                "keys", Map.of("to", to),
                "dims", Map.of("from", "sender"),
                "nonce", "wire-paging-nolimit-nonce")).statusCode()).isEqualTo(200);

        var resp = get(withRegistry, "/v1/tuples/subspace_list?prefix=mailbox/" + to);
        assertThat(resp.statusCode()).isEqualTo(200);
        var json = mapper.readValue(resp.body(), MAP_T);
        assertThat(json).containsKey("subspaces").doesNotContainKey("next_cursor");
    }

    @SuppressWarnings("unchecked")
    @Test
    void subspaceList_withLimit_truncatesAndCarriesNextCursor() throws Exception {
        // mailbox/<address> is a SINGLE path segment after "mailbox/" -- no "/" inside
        // the prefix itself, or the address segment fails to resolve against the
        // template pattern (an earlier draft of this test used a trailing "/" and
        // every /out call 404'd as an unresolvable subspace).
        String prefix = "wire-paging-limit-" + java.util.UUID.randomUUID() + "-";
        for (int i = 0; i < 3; i++) {
            String to = prefix + "addr-" + i;
            assertThat(post(withRegistry, "/v1/tuples/out", Map.of(
                    "subspace", "mailbox/" + to,
                    "keys", Map.of("to", to),
                    "dims", Map.of("from", "sender"),
                    "nonce", "wire-paging-limit-nonce-" + i)).statusCode()).isEqualTo(200);
        }

        var page1 = get(withRegistry, "/v1/tuples/subspace_list?prefix=mailbox/" + prefix + "&limit=2");
        assertThat(page1.statusCode()).isEqualTo(200);
        var page1Json = mapper.readValue(page1.body(), MAP_T);
        var page1Subspaces = (java.util.List<Map<String, Object>>) page1Json.get("subspaces");
        assertThat(page1Subspaces).hasSize(2);
        String cursor = (String) page1Json.get("next_cursor");
        assertThat(cursor).as("a truncated page must carry a next_cursor").isNotNull();

        var page2 = get(withRegistry,
                "/v1/tuples/subspace_list?prefix=mailbox/" + prefix + "&limit=2&after="
                        + java.net.URLEncoder.encode(cursor, java.nio.charset.StandardCharsets.UTF_8));
        assertThat(page2.statusCode()).isEqualTo(200);
        var page2Json = mapper.readValue(page2.body(), MAP_T);
        var page2Subspaces = (java.util.List<Map<String, Object>>) page2Json.get("subspaces");
        assertThat(page2Subspaces).hasSize(1);
        assertThat(page2Json).doesNotContainKey("next_cursor");
    }

    private HttpResponse<String> get(NexusService svc, String path) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + svc.getPort() + path)
                .header("Authorization", "Bearer " + TOKEN)
                .header("X-Nexus-Tenant", TENANT)
                .GET()
                .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    // ── RDR-206 Phase 1 Step 2: the ack route's optional reply object ────────

    /** out + in against a fresh mailbox address, returning the claim id. */
    private String outAndClaim(String to, String claimant) throws Exception {
        assertThat(post(withRegistry, "/v1/tuples/out", Map.of(
                "subspace", "mailbox/" + to,
                "keys", Map.of("to", to),
                "dims", Map.of("from", "asker"),
                "body", "the request",
                "nonce", "nonce-" + to)).statusCode()).isEqualTo(200);
        var inResp = post(withRegistry, "/v1/tuples/in", Map.of(
                "subspace", "mailbox/" + to,
                "keys_pattern", Map.of("to", to),
                "claimant", claimant,
                "lease_s", 60));
        assertThat(inResp.statusCode()).isEqualTo(200);
        return (String) mapper.readValue(inResp.body(), MAP_T).get("claim_id");
    }

    @Test
    void ack_withNoReply_returnsANullReplyId() throws Exception {
        String to = "ack-noreply-addr";
        String claimId = outAndClaim(to, "ack-noreply-claimant");

        var resp = post(withRegistry, "/v1/tuples/ack", Map.of(
                "claim_id", claimId, "claimant", "ack-noreply-claimant"));
        assertThat(resp.statusCode()).isEqualTo(200);
        var json = mapper.readValue(resp.body(), MAP_T);
        assertThat(json.get("acked")).isEqualTo(Boolean.TRUE);
        assertThat(json).as("reply_id is present and null, never absent").containsKey("reply_id");
        assertThat(json.get("reply_id")).isNull();
    }

    @Test
    void ack_withAReply_writesItAndReturnsItsHexId() throws Exception {
        String to = "ack-reply-addr";
        String asker = "ack-reply-asker";
        String claimId = outAndClaim(to, "ack-reply-claimant");

        var resp = post(withRegistry, "/v1/tuples/ack", Map.of(
                "claim_id", claimId,
                "claimant", "ack-reply-claimant",
                "reply", Map.of(
                        "subspace", "mailbox/" + asker,
                        "keys", Map.of("to", asker),
                        "dims", Map.of("from", "answerer"),
                        "body", "the answer")));
        assertThat(resp.statusCode()).isEqualTo(200);
        var json = mapper.readValue(resp.body(), MAP_T);
        assertThat(json.get("acked")).isEqualTo(Boolean.TRUE);
        String replyId = (String) json.get("reply_id");
        assertThat(replyId).as("a 64-char lowercase hex id, the same shape out returns")
                .isNotNull().hasSize(64).matches("[0-9a-f]{64}");

        var rdResp = post(withRegistry, "/v1/tuples/rd", Map.of(
                "subspace", "mailbox/" + asker,
                "keys_pattern", Map.of("to", asker)));
        var tuples = (java.util.List<Map<String, Object>>) mapper.readValue(rdResp.body(), MAP_T)
                .get("tuples");
        assertThat(tuples).hasSize(1);
        assertThat(tuples.get(0).get("body")).isEqualTo("the answer");
        assertThat(tuples.get(0).get("id")).isEqualTo(replyId);
    }

    @Test
    void ack_withAReplyCarryingANonce_isRefusedAndLeavesTheRequestClaimed() throws Exception {
        String to = "ack-nonce-addr";
        String asker = "ack-nonce-asker";
        String claimId = outAndClaim(to, "ack-nonce-claimant");

        // The engine sets a reply's nonce to the id of the request it answers. A caller
        // supplying one is refused rather than ignored: silently dropping it would leave
        // the caller believing it had chosen the reply's identity. validateOut cannot
        // catch this -- it checks for a nonce that is MISSING -- and this is the only
        // layer where "absent" and "explicitly supplied" are still distinguishable.
        var resp = post(withRegistry, "/v1/tuples/ack", Map.of(
                "claim_id", claimId,
                "claimant", "ack-nonce-claimant",
                "reply", Map.of(
                        "subspace", "mailbox/" + asker,
                        "keys", Map.of("to", asker),
                        "dims", Map.of("from", "answerer"),
                        "body", "mine",
                        "nonce", "i-picked-this")));
        assertThat(resp.statusCode()).as("SchemaViolation maps to 400").isEqualTo(400);
        assertThat(resp.body()).contains("reply.nonce");

        // The request must still be there and STILL CLAIMED, i.e. not consumed. Read
        // through rd rather than the census, because rd shows the row's own claim state
        // and an ack that had gone through would have removed the row from this read
        // entirely (a consumed row is invisible to rd).
        var requestResp = post(withRegistry, "/v1/tuples/rd", Map.of(
                "subspace", "mailbox/" + to,
                "keys_pattern", Map.of("to", to)));
        var requestRows = (java.util.List<Map<String, Object>>) mapper
                .readValue(requestResp.body(), MAP_T).get("tuples");
        assertThat(requestRows).as("a refused reply must not have consumed the request")
                .hasSize(1);
        assertThat(requestRows.get(0).get("claim_state")).isEqualTo("claimed");

        var rdResp = post(withRegistry, "/v1/tuples/rd", Map.of(
                "subspace", "mailbox/" + asker,
                "keys_pattern", Map.of("to", asker)));
        assertThat((java.util.List<?>) mapper.readValue(rdResp.body(), MAP_T).get("tuples"))
                .as("no reply row").isEmpty();
    }

    @Test
    void ack_withANonObjectReply_isRefused() throws Exception {
        String to = "ack-badreply-addr";
        String claimId = outAndClaim(to, "ack-badreply-claimant");

        var resp = post(withRegistry, "/v1/tuples/ack", Map.of(
                "claim_id", claimId, "claimant", "ack-badreply-claimant",
                "reply", "not an object"));
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(resp.body()).contains("reply");
    }

    // ── RDR-206 Phase 1 Step 3: the renew route ──────────────────────────────

    @Test
    void renew_extendsTheLease_andReturnsAnIso8601Deadline() throws Exception {
        String to = "renew-ok-addr";
        String claimId = outAndClaim(to, "renew-ok-claimant");

        var resp = post(withRegistry, "/v1/tuples/renew", Map.of(
                "claim_id", claimId, "claimant", "renew-ok-claimant", "lease_s", 600));
        assertThat(resp.statusCode()).isEqualTo(200);
        String leaseUntil = (String) mapper.readValue(resp.body(), MAP_T).get("lease_until");
        assertThat(leaseUntil).as("MAPPER's JavaTimeModule renders an instant, not an epoch number")
                .isNotNull();
        var parsed = java.time.OffsetDateTime.parse(leaseUntil);

        // The claim's original lease was 60s; a 600s renew must land past that. Compared
        // against the ORIGINAL deadline rather than against a wall-clock guess, so the
        // assertion says nothing about how fast this box is.
        var rdResp = post(withRegistry, "/v1/tuples/rd", Map.of(
                "subspace", "mailbox/" + to, "keys_pattern", Map.of("to", to)));
        var rows = (java.util.List<Map<String, Object>>) mapper.readValue(rdResp.body(), MAP_T)
                .get("tuples");
        assertThat(rows).hasSize(1);
        assertThat(java.time.OffsetDateTime.parse((String) rows.get(0).get("lease_until")))
                .as("the row carries exactly what the route returned").isEqualTo(parsed);
        assertThat(rows.get(0).get("claim_state")).isEqualTo("claimed");
    }

    @Test
    void renew_aboveTheTemplateCap_is400() throws Exception {
        String to = "renew-cap-addr";
        String claimId = outAndClaim(to, "renew-cap-claimant");

        // mailbox.yaml caps max_lease_seconds at 900. Refused, never clamped.
        var resp = post(withRegistry, "/v1/tuples/renew", Map.of(
                "claim_id", claimId, "claimant", "renew-cap-claimant", "lease_s", 901));
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(resp.body()).contains("LeaseTooLong");
    }

    @Test
    void renew_requiresPost() throws Exception {
        assertThat(get(withRegistry, "/v1/tuples/renew").statusCode()).isEqualTo(405);
    }

    // ── RDR-211 Phase 1 Step 1 (bead nexus-rplay.2): the release route ───────

    @Test
    void release_endsTheClaimWithoutCountingAnAttempt_andReturnsReleasedTrue() throws Exception {
        String to = "release-ok-addr";
        String claimId = outAndClaim(to, "release-ok-claimant");

        var resp = post(withRegistry, "/v1/tuples/release", Map.of(
                "claim_id", claimId, "claimant", "release-ok-claimant"));
        assertThat(resp.statusCode()).isEqualTo(200);
        assertThat(mapper.readValue(resp.body(), MAP_T)).containsEntry("released", Boolean.TRUE);

        // The tuple is available again -- a fresh claimant can take it.
        var reclaim = post(withRegistry, "/v1/tuples/in", Map.of(
                "subspace", "mailbox/" + to,
                "keys_pattern", Map.of("to", to),
                "claimant", "release-ok-claimant-2",
                "lease_s", 60));
        assertThat(reclaim.statusCode()).isEqualTo(200);
        assertThat(mapper.readValue(reclaim.body(), MAP_T).get("claim_id")).isNotNull();
    }

    @Test
    void release_onANotLiveClaim_is404() throws Exception {
        String to = "release-notlive-addr";
        String claimId = outAndClaim(to, "release-notlive-claimant");
        // Consume the claim first, via ack, so it is no longer live.
        assertThat(post(withRegistry, "/v1/tuples/ack", Map.of(
                "claim_id", claimId, "claimant", "release-notlive-claimant")).statusCode())
                .isEqualTo(200);

        var resp = post(withRegistry, "/v1/tuples/release", Map.of(
                "claim_id", claimId, "claimant", "release-notlive-claimant"));
        assertThat(resp.body()).contains("ClaimNotFound");
    }

    @Test
    void release_byAnotherClaimant_isRefused() throws Exception {
        String to = "release-wrongowner-addr";
        String claimId = outAndClaim(to, "release-owner-claimant");

        var resp = post(withRegistry, "/v1/tuples/release", Map.of(
                "claim_id", claimId, "claimant", "release-someone-else"));
        assertThat(resp.body()).contains("ClaimOwnership");
    }

    @Test
    void release_requiresPost() throws Exception {
        assertThat(get(withRegistry, "/v1/tuples/release").statusCode()).isEqualTo(405);
    }

    // ── RDR-211 Phase 1 Step 1: the park-slot report route ───────────────────

    @Test
    @SuppressWarnings("unchecked")
    void parkStats_returnsCapsAndGaugesShape() throws Exception {
        var resp = get(withRegistry, "/v1/tuples/park_stats");
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body).containsKeys("max_global", "max_per_claimant", "global_in_use",
                "refused_global", "refused_claimant", "board_read_park_cap", "per_claimant");
        assertThat(((Number) body.get("max_global")).intValue())
                .isEqualTo(TupleRepository.DEFAULT_PARK_CAP_GLOBAL);
        assertThat(((Number) body.get("max_per_claimant")).intValue())
                .isEqualTo(TupleRepository.DEFAULT_PARK_CAP_PER_CLAIMANT);
        assertThat((Map<String, Object>) body.get("per_claimant")).isEmpty();
    }

    @Test
    void parkStats_requiresGet() throws Exception {
        assertThat(post(withRegistry, "/v1/tuples/park_stats", Map.of()).statusCode()).isEqualTo(405);
    }

    @Test
    void parkStats_registryAbsent_notRegistered() throws Exception {
        assertThat(get(withoutRegistry, "/v1/tuples/park_stats").statusCode()).isEqualTo(404);
    }

    // ── RDR-211 Phase 1 Step 1: the multiplexed wait route ───────────────────

    @Test
    @SuppressWarnings("unchecked")
    void wait_probeAcrossTwoSubspaces_returnsOnlyTheMatchingOne() throws Exception {
        String to = "wait-wire-mailbox-addr";
        assertThat(post(withRegistry, "/v1/tuples/out", Map.of(
                "subspace", "mailbox/" + to,
                "keys", Map.of("to", to),
                "dims", Map.of("from", "wait-wire-sender"),
                "body", "hello",
                "nonce", "wait-wire-nonce")).statusCode()).isEqualTo(200);

        var resp = post(withRegistry, "/v1/tuples/wait", Map.of(
                "subspaces", java.util.List.of(
                        Map.of("subspace", "mailbox/" + to, "keys_pattern", Map.of("to", to)),
                        Map.of("subspace", "mailbox/wait-wire-empty-addr",
                                "keys_pattern", Map.of("to", "wait-wire-empty-addr")))));
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);
        var results = (java.util.List<Map<String, Object>>) body.get("results");
        assertThat(results)
                .as("only the subspace that actually matched appears -- never an empty-tuples entry")
                .hasSize(1);
        assertThat(results.get(0).get("subspace")).isEqualTo("mailbox/" + to);
        var tuples = (java.util.List<Map<String, Object>>) results.get(0).get("tuples");
        assertThat(tuples).hasSize(1);
        assertThat(tuples.get(0).get("body")).isEqualTo("hello");
    }

    @Test
    void wait_requiresPost() throws Exception {
        assertThat(get(withRegistry, "/v1/tuples/wait").statusCode()).isEqualTo(405);
    }

    @Test
    void wait_missingSubspaces_is400() throws Exception {
        assertThat(post(withRegistry, "/v1/tuples/wait", Map.of()).statusCode()).isEqualTo(400);
    }

    @Test
    void wait_unknownSubspace_is404() throws Exception {
        var resp = post(withRegistry, "/v1/tuples/wait", Map.of(
                "subspaces", java.util.List.of(Map.of("subspace", "not-a-real-template/x"))));
        assertThat(resp.statusCode()).isEqualTo(404);
        assertThat(resp.body()).contains("UnknownSubspace");
    }

    // ── malformed since.created_at (code-review round, bead nexus-n36sw):
    // ── OffsetDateTime.parse's DateTimeParseException must map to 400, not the
    // ── generic catch-all's bare 500 -- readCursor's own path (rd/rdp, and a
    // ── wait spec with no per-subscriber announce) and readSinceWatermark's
    // ── (a per-subscriber announce spec) are separate parse call sites and
    // ── each needs its own pin. ─────────────────────────────────────────────

    @Test
    void rd_malformedSinceCreatedAt_is400() throws Exception {
        var resp = post(withRegistry, "/v1/tuples/rd", Map.of(
                "subspace", "mailbox/rd-since-malformed",
                "since", Map.of("created_at", "not-a-timestamp", "id", "00")));
        assertThat(resp.statusCode())
                .as("readCursor's OffsetDateTime.parse must 400 a malformed created_at, never a bare 500")
                .isEqualTo(400);
    }

    /**
     * Bead nexus-o9gt2 (shakeout F11): a cursor id that is not hex used to reach the client as the
     * JDK's raw "string length not even: 1". It is a 400 that names the field and says where the id
     * comes from.
     */
    @Test
    void rd_nonHexSinceId_is400_namingSinceIdAndWhereItComesFrom() throws Exception {
        for (String badId : new String[] {"0", "xyz", "abc"}) {
            var resp = post(withRegistry, "/v1/tuples/rd", Map.of(
                    "subspace", "mailbox/rd-since-badid",
                    "since", Map.of("created_at", "2026-01-01T00:00:00Z", "id", badId)));
            assertThat(resp.statusCode()).as("since.id=%s", badId).isEqualTo(400);
            assertThat(resp.body()).as("since.id=%s", badId)
                    .contains("since.id")
                    .contains("tuple id")
                    .contains("prior read")
                    .doesNotContain("string length not even");
        }
    }

    /**
     * Bead nexus-fzteh (shakeout F9): the same nonce with a different body is a 409 typed error naming
     * the existing id; the identical retry is a 200 with that same id.
     */
    @Test
    void out_sameNonceDifferentBody_is409NonceReuseConflict_identicalRetryIs200() throws Exception {
        Map<String, Object> first = Map.of("subspace", "board/fzteh-wire", "keys", Map.of("topic", "fzteh-wire"),
                "dims", Map.of("from", "s"), "body", "one", "nonce", "n-wire");
        var ok = post(withRegistry, "/v1/tuples/out", first);
        assertThat(ok.statusCode()).isEqualTo(200);
        String id = (String) mapper.readValue(ok.body(), MAP_T).get("id");

        var retry = post(withRegistry, "/v1/tuples/out", first);
        assertThat(retry.statusCode()).isEqualTo(200);
        assertThat(mapper.readValue(retry.body(), MAP_T).get("id")).isEqualTo(id);

        var changed = post(withRegistry, "/v1/tuples/out", Map.of("subspace", "board/fzteh-wire",
                "keys", Map.of("topic", "fzteh-wire"), "dims", Map.of("from", "s"), "body", "two", "nonce", "n-wire"));
        assertThat(changed.statusCode()).isEqualTo(409);
        var body = mapper.readValue(changed.body(), MAP_T);
        assertThat(body.get("error")).isEqualTo("NonceReuseConflict");
        assertThat((String) body.get("detail")).contains(id).contains("fresh nonce");
    }

    @Test
    void wait_malformedSinceWatermarkOnPerSubscriberAnnounce_is400() throws Exception {
        var resp = post(withRegistry, "/v1/tuples/wait", Map.of(
                "subspaces", java.util.List.of(Map.of(
                        "subspace", "board/wait-since-watermark-malformed",
                        "since", Map.of("created_at", "not-a-timestamp"),
                        "announce", Map.of("interval_s", 0, "max", 1, "subscriber", "session-malformed")))));
        assertThat(resp.statusCode())
                .as("readSinceWatermark's OffsetDateTime.parse must 400 a malformed created_at, never a bare 500")
                .isEqualTo(400);
    }

    // ── RDR-211 Phase 1 Step 1 (bead nexus-rplay.5): max_live_rows over HTTP ──

    @Test
    void out_pastMaxLiveRows_rendersTheTypedErrorCodeAndStatus() throws Exception {
        var first = post(withMaxLiveRowsCap, "/v1/tuples/out", Map.of(
                "subspace", "probe-maxrows/room-1", "keys", Map.of("id", "row-1")));
        assertThat(first.statusCode()).isEqualTo(200);

        var second = post(withMaxLiveRowsCap, "/v1/tuples/out", Map.of(
                "subspace", "probe-maxrows/room-1", "keys", Map.of("id", "row-2")));
        assertThat(second.statusCode()).isEqualTo(429);
        var body = mapper.readValue(second.body(), MAP_T);
        assertThat(body.get("error")).isEqualTo("MaxLiveRowsExceeded");
        assertThat((String) body.get("detail")).contains("probe-maxrows/room-1").contains("1");
    }

    private HttpResponse<String> post(NexusService svc, String path, Object body) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + svc.getPort() + path)
                .header("Authorization", "Bearer " + TOKEN)
                .header("X-Nexus-Tenant", TENANT)
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(mapper.writeValueAsString(body)))
                .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }
}
