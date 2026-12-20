// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantConstants;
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
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-271 (bead nexus-1gdv0.4.1): the engine half of opt-in read counting. {@code /get} and {@code /resolve}
 * count a read as a chosen read only when the caller sends {@code chosen=true}; the board-read credential and
 * {@code /search} never do; a fidelity import keeps the stored chosen pair when a row omits {@code chosen_count}.
 * Real PG through the real {@link NexusService}. A new file because MemoryHandlerTest is over its size cap.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class MemoryChosenCountTest {

    private static final String BOOT = "boot-chosen-count-test";
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String TENANT = "chosen-tenant";
    private static final String TS = "2026-01-02T03:04:05Z";

    PostgreSQLContainer<?> pg;
    HikariDataSource ds;
    NexusService service;
    int port;
    final HttpClient http = TestHttp.client();

    String token;
    String boardRead;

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

        token = postJson(BOOT, "/v1/tenants/create", Map.of("name", TENANT)).get("token").asText();
        boardRead = postJson(BOOT, "/v1/service-tokens/issue",
            Map.of("tenant", TENANT, "label", "lab-panel", "scope", "board-read")).get("token").asText();
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    // ── a: chosen=true counts, chosen absent or false does not ───────────────

    @Test
    void getById_chosenTrue_countsBothCounters_andSetsChosenAt() throws Exception {
        long id = put("a-id", "get-id", "body");
        var row = json(get(token, "/v1/memory/get?id=" + id + "&chosen=true"));
        assertThat(row.get("access_count").asInt()).isEqualTo(1);
        assertThat(row.get("chosen_count").asInt()).isEqualTo(1);
        assertThat(row.get("chosen_at").asText()).isNotEmpty();
        var stored = stored("a-id", "get-id");
        assertThat(stored.get("access_count").asInt()).isEqualTo(1);
        assertThat(stored.get("chosen_count").asInt()).isEqualTo(1);
        assertThat(stored.get("chosen_at").asText()).isEqualTo(row.get("chosen_at").asText());
    }

    @Test
    void getByTitle_chosenTrue_countsBothCounters() throws Exception {
        put("a-title", "get-title", "body");
        var row = json(get(token, "/v1/memory/get?project=a-title&title=get-title&chosen=true"));
        assertThat(row.get("chosen_count").asInt()).isEqualTo(1);
        assertThat(row.get("access_count").asInt()).isEqualTo(1);
        assertThat(stored("a-title", "get-title").get("chosen_count").asInt()).isEqualTo(1);
    }

    @Test
    void get_withoutChosenOrChosenFalse_countsAccessOnly() throws Exception {
        long id = put("a-plain", "plain", "body");
        var absent = json(get(token, "/v1/memory/get?project=a-plain&title=plain"));
        var explicit = json(get(token, "/v1/memory/get?id=" + id + "&chosen=false"));
        assertThat(absent.get("access_count").asInt()).isEqualTo(1);
        assertThat(absent.get("chosen_count").asInt()).isZero();
        assertThat(absent.get("chosen_at").asText()).isEmpty();
        assertThat(explicit.get("access_count").asInt()).isEqualTo(2);
        var stored = stored("a-plain", "plain");
        assertThat(stored.get("access_count").asInt()).isEqualTo(2);
        assertThat(stored.get("chosen_count").asInt()).isZero();
        assertThat(stored.get("chosen_at").asText()).isEmpty();
    }

    @Test
    void resolve_exactAndUniquePrefix_chosenTrue_count() throws Exception {
        put("a-res", "exact-title", "body");
        put("a-res", "zz-unique-prefix-title", "body");
        var exact = json(get(token, "/v1/memory/resolve?project=a-res&title=exact-title&chosen=true"));
        assertThat(exact.get("entry").get("chosen_count").asInt()).isEqualTo(1);
        assertThat(exact.get("entry").get("access_count").asInt()).isEqualTo(1);
        var prefix = json(get(token, "/v1/memory/resolve?project=a-res&title=zz-unique&chosen=true"));
        assertThat(prefix.get("entry").get("chosen_count").asInt()).isEqualTo(1);
        assertThat(prefix.get("entry").get("chosen_at").asText()).isNotEmpty();
        assertThat(stored("a-res", "exact-title").get("chosen_count").asInt()).isEqualTo(1);
        assertThat(stored("a-res", "zz-unique-prefix-title").get("chosen_count").asInt()).isEqualTo(1);
    }

    @Test
    void resolve_withoutChosen_countsAccessOnly() throws Exception {
        put("a-res-plain", "exact", "body");
        put("a-res-plain", "zz-unique-prefix", "body");
        json(get(token, "/v1/memory/resolve?project=a-res-plain&title=exact"));
        json(get(token, "/v1/memory/resolve?project=a-res-plain&title=zz-unique&chosen=false"));
        for (String title : List.of("exact", "zz-unique-prefix")) {
            var s = stored("a-res-plain", title);
            assertThat(s.get("access_count").asInt()).as(title).isEqualTo(1);
            assertThat(s.get("chosen_count").asInt()).as(title).isZero();
            assertThat(s.get("chosen_at").asText()).as(title).isEmpty();
        }
    }

    // ── b: the returned row equals the stored row ────────────────────────────

    @Test
    void returnedChosenCount_equalsTheStoredValue_afterRepeatedReads() throws Exception {
        put("b-eq", "eq", "body");
        JsonNode last = null;
        for (int i = 0; i < 3; i++) {
            last = json(get(token, "/v1/memory/get?project=b-eq&title=eq&chosen=true"));
        }
        var stored = stored("b-eq", "eq");
        assertThat(last.get("chosen_count").asInt()).isEqualTo(3).isEqualTo(stored.get("chosen_count").asInt());
        assertThat(last.get("access_count").asInt()).isEqualTo(stored.get("access_count").asInt());
        assertThat(last.get("chosen_at").asText()).isEqualTo(stored.get("chosen_at").asText());
    }

    // ── c: an ambiguous prefix counts nothing ────────────────────────────────

    @Test
    void resolve_ambiguousPrefix_chosenTrue_changesNoCandidate() throws Exception {
        put("c-amb", "dup-one", "body");
        put("c-amb", "dup-two", "body");
        var resp = json(get(token, "/v1/memory/resolve?project=c-amb&title=dup&chosen=true"));
        assertThat(resp.get("entry").isNull()).isTrue();
        assertThat(resp.get("candidates")).hasSize(2);
        for (String title : List.of("dup-one", "dup-two")) {
            var s = stored("c-amb", title);
            assertThat(s.get("chosen_count").asInt()).as(title).isZero();
            assertThat(s.get("access_count").asInt()).as(title).isZero();
        }
    }

    // ── d: anything but exactly true or false is a 400 and counts nothing ───

    @Test
    void chosen_otherValues_are400_andCountNothing() throws Exception {
        long id = put("d-bad", "bad", "body");
        for (String bad : List.of("TRUE", "1", "", "yes")) {
            for (String path : List.of(
                "/v1/memory/get?project=d-bad&title=bad&chosen=" + bad,
                "/v1/memory/get?id=" + id + "&chosen=" + bad,
                "/v1/memory/resolve?project=d-bad&title=bad&chosen=" + bad)) {
                var resp = get(token, path);
                assertThat(resp.statusCode()).as(path).isEqualTo(400);
                assertThat(resp.body()).as(path).contains("chosen must be true or false");
            }
        }
        var s = stored("d-bad", "bad");
        assertThat(s.get("access_count").asInt()).isZero();
        assertThat(s.get("chosen_count").asInt()).isZero();
    }

    // ── e: the board-read credential counts nothing ──────────────────────────

    @Test
    void boardRead_getByTitle_countsNeitherCounter_andChosenTrueIs403() throws Exception {
        put("threads", "board-probe", "a row to read");
        var before = stored("threads", "board-probe");
        var ok = get(boardRead, "/v1/memory/get?project=threads&title=board-probe");
        assertThat(ok.statusCode()).isEqualTo(200);
        assertThat(json(ok).get("chosen_count").asInt()).isZero();
        assertThat(get(boardRead, "/v1/memory/get?project=threads&title=board-probe&chosen=true").statusCode())
            .isEqualTo(403);
        assertThat(get(boardRead, "/v1/memory/get?id=" + before.get("id").asLong() + "&chosen=true").statusCode())
            .isEqualTo(403);
        assertThat(get(boardRead, "/v1/memory/get?id=" + before.get("id").asLong()).statusCode()).isEqualTo(403);
        var after = stored("threads", "board-probe");
        assertThat(after.get("access_count").asInt()).isEqualTo(before.get("access_count").asInt());
        assertThat(after.get("chosen_count").asInt()).isZero();
        assertThat(after.get("chosen_at").asText()).isEmpty();
    }

    // ── f: /search never counts a chosen read ────────────────────────────────

    @Test
    void search_withAChosenBodyField_raisesNoChosenCount() throws Exception {
        put("f-search", "needle-entry", "a needle in the haystack");
        var resp = send(token, "POST", "/v1/memory/search",
            Map.of("query", "needle", "project", "f-search", "chosen", true));
        assertThat(resp.statusCode()).isEqualTo(200);
        assertThat(MAPPER.readTree(resp.body())).hasSize(1);
        var s = stored("f-search", "needle-entry");
        assertThat(s.get("access_count").asInt()).isEqualTo(1);
        assertThat(s.get("chosen_count").asInt()).isZero();
        assertThat(s.get("chosen_at").asText()).isEmpty();
    }

    // ── g: import ────────────────────────────────────────────────────────────

    @Test
    void import_rowWithChosenPair_roundTrips() throws Exception {
        var resp = send(token, "POST", "/v1/memory/import", importRow("g-imp", "with-pair", 7, "2026-03-04T05:06:07Z", true));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        var s = stored("g-imp", "with-pair");
        assertThat(s.get("chosen_count").asInt()).isEqualTo(7);
        assertThat(s.get("chosen_at").asText()).isEqualTo("2026-03-04T05:06:07Z");
    }

    @Test
    void import_rowWithoutChosenCount_keepsStoredPair_andNewRowStoresZero() throws Exception {
        put("g-keep", "kept", "old body");
        seedChosen("g-keep", "kept", 5);
        var before = stored("g-keep", "kept");
        assertThat(before.get("chosen_count").asInt()).isEqualTo(5);

        var resp = send(token, "POST", "/v1/memory/import", importRow("g-keep", "kept", 0, null, false));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        var after = stored("g-keep", "kept");
        assertThat(after.get("content").asText()).isEqualTo("imported body");
        assertThat(after.get("chosen_count").asInt()).isEqualTo(5);
        assertThat(after.get("chosen_at").asText()).isEqualTo(before.get("chosen_at").asText()).isNotEmpty();

        var fresh = send(token, "POST", "/v1/memory/import", importRow("g-keep", "fresh", 0, null, false));
        assertThat(fresh.statusCode()).as(fresh.body()).isEqualTo(200);
        var f = stored("g-keep", "fresh");
        assertThat(f.get("chosen_count").asInt()).isZero();
        assertThat(f.get("chosen_at").asText()).isEmpty();
    }

    @Test
    void import_rowWithChosenCount_overwritesTheStoredPair_andNullChosenAtStoresNull() throws Exception {
        put("g-over", "over", "old body");
        seedChosen("g-over", "over", 5);
        var resp = send(token, "POST", "/v1/memory/import", importRow("g-over", "over", 2, null, true));
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        var s = stored("g-over", "over");
        assertThat(s.get("chosen_count").asInt()).isEqualTo(2);
        assertThat(s.get("chosen_at").asText()).isEmpty();
    }

    @Test
    void importBatch_roundTripsPairs_keepsStoredOnOmit_andMixedBatchLandsBoth() throws Exception {
        put("g-batch", "keep-me", "old body");
        seedChosen("g-batch", "keep-me", 5);
        put("g-batch", "overwrite-me", "old body");
        seedChosen("g-batch", "overwrite-me", 9);
        var keptBefore = stored("g-batch", "keep-me");

        var resp = send(token, "POST", "/v1/memory/import_batch", Map.of("rows", List.of(
            importRow("g-batch", "keep-me", 0, null, false),                         // omits: keeps 5
            importRow("g-batch", "overwrite-me", 3, "2026-04-05T06:07:08Z", true),   // carries: overwrites
            importRow("g-batch", "new-with", 4, "2026-05-06T07:08:09Z", true),       // new, carries
            importRow("g-batch", "new-without", 0, null, false))));                  // new, omits
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        assertThat(json(resp).get("imported").asInt()).isEqualTo(4);

        var kept = stored("g-batch", "keep-me");
        assertThat(kept.get("content").asText()).isEqualTo("imported body");
        assertThat(kept.get("chosen_count").asInt()).isEqualTo(5);
        assertThat(kept.get("chosen_at").asText()).isEqualTo(keptBefore.get("chosen_at").asText()).isNotEmpty();
        var over = stored("g-batch", "overwrite-me");
        assertThat(over.get("chosen_count").asInt()).isEqualTo(3);
        assertThat(over.get("chosen_at").asText()).isEqualTo("2026-04-05T06:07:08Z");
        var with = stored("g-batch", "new-with");
        assertThat(with.get("chosen_count").asInt()).isEqualTo(4);
        assertThat(with.get("chosen_at").asText()).isEqualTo("2026-05-06T07:08:09Z");
        var without = stored("g-batch", "new-without");
        assertThat(without.get("chosen_count").asInt()).isZero();
        assertThat(without.get("chosen_at").asText()).isEmpty();
    }

    @Test
    void import_chosenAtWithoutChosenCount_is400_onBothRoutes() throws Exception {
        var row = new java.util.LinkedHashMap<>(importRow("g-bad", "bad", 0, null, false));
        row.put("chosen_at", "2026-04-05T06:07:08Z");
        assertThat(send(token, "POST", "/v1/memory/import", row).statusCode()).isEqualTo(400);
        assertThat(send(token, "POST", "/v1/memory/import_batch", Map.of("rows", List.of(row))).statusCode())
            .isEqualTo(400);
        var notInt = new java.util.LinkedHashMap<>(importRow("g-bad", "bad", 0, null, false));
        notInt.put("chosen_count", "many");
        assertThat(send(token, "POST", "/v1/memory/import", notInt).statusCode()).isEqualTo(400);
        var badAt = new java.util.LinkedHashMap<>(importRow("g-bad", "bad", 1, "not-a-date", true));
        assertThat(send(token, "POST", "/v1/memory/import", badAt).statusCode()).isEqualTo(400);
        assertThat(send(token, "GET", "/v1/memory/all?project=g-bad", null).body()).isEqualTo("[]");
    }

    @Test
    void import_badChosenCountValues_are400_onBothRoutes() throws Exception {
        var cases = new java.util.LinkedHashMap<String, java.util.function.Consumer<Map<String, Object>>>();
        cases.put("negative", r -> r.put("chosen_count", -1));
        cases.put("null", r -> r.put("chosen_count", null));
        cases.put("above int range", r -> r.put("chosen_count", 2147483648L));
        cases.put("below int range", r -> r.put("chosen_count", -2147483649L));
        cases.put("huge", r -> r.put("chosen_count", new java.math.BigInteger("99999999999999999999")));
        cases.put("fraction", r -> r.put("chosen_count", 1.5));
        cases.put("string fraction", r -> r.put("chosen_count", "1.5"));
        cases.put("access_count above int range", r -> { r.put("chosen_count", 1); r.put("access_count", 4294967297L); });
        cases.put("access_count fraction", r -> r.put("access_count", 2.5));
        cases.put("chosen_at null without count", r -> r.put("chosen_at", null));
        for (var c : cases.entrySet()) {
            var row = new java.util.LinkedHashMap<>(importRow("g-bad2", "bad2", 0, null, false));
            c.getValue().accept(row);
            assertThat(send(token, "POST", "/v1/memory/import", row).statusCode()).as(c.getKey()).isEqualTo(400);
            assertThat(send(token, "POST", "/v1/memory/import_batch", Map.of("rows", List.of(row))).statusCode())
                .as(c.getKey() + " (batch)").isEqualTo(400);
        }
        assertThat(send(token, "GET", "/v1/memory/all?project=g-bad2", null).body()).isEqualTo("[]");
    }

    @Test
    void import_chosenAtBlankOrAbsent_withChosenCount_storesNull_onBothRoutes() throws Exception {
        for (String route : List.of("/v1/memory/import", "/v1/memory/import_batch")) {
            boolean batch = route.endsWith("_batch");
            for (String shape : List.of("blank", "absent")) {
                String project = "g-blank-" + (batch ? "b" : "s") + "-" + shape;
                put(project, "row", "old body");
                seedChosen(project, "row", 5);   // a stored non-NULL chosen_at, so a NULL write is visible
                assertThat(stored(project, "row").get("chosen_at").asText()).isNotEmpty();

                var row = new java.util.LinkedHashMap<>(importRow(project, "row", 3, null, true));
                if (shape.equals("blank")) row.put("chosen_at", ""); else row.remove("chosen_at");
                Object body = batch ? Map.of("rows", List.of(row)) : row;
                var resp = send(token, "POST", route, body);
                assertThat(resp.statusCode()).as(route + " " + shape + ": " + resp.body()).isEqualTo(200);
                var s = stored(project, "row");
                assertThat(s.get("chosen_count").asInt()).as(route + " " + shape).isEqualTo(3);
                assertThat(s.get("chosen_at").asText()).as(route + " " + shape).isEmpty();
            }
        }
    }

    @Test
    void importBatch_duplicateTitle_is400_inEitherGroup_andWritesNothing() throws Exception {
        var plain = importRow("g-dup", "dup", 0, null, false);
        var pair = importRow("g-dup", "dup", 4, "2026-04-05T06:07:08Z", true);
        var other = importRow("g-dup", "other", 0, null, false);
        for (var rows : List.of(
                List.of(plain, plain),        // same group, omitting
                List.of(pair, pair),          // same group, carrying
                List.of(plain, pair),         // across groups, omit first
                List.of(pair, other, plain))) {  // across groups, pair first, a bystander between
            var resp = send(token, "POST", "/v1/memory/import_batch", Map.of("rows", rows));
            assertThat(resp.statusCode()).as(resp.body()).isEqualTo(400);
            assertThat(resp.body()).contains("more than once");
        }
        assertThat(send(token, "GET", "/v1/memory/all?project=g-dup", null).body()).isEqualTo("[]");
    }

    // ── h: the full-row routes carry both keys, "" when NULL ─────────────────

    @Test
    void searchRoutesAndResolveCandidates_carryChosenCountAndChosenAt() throws Exception {
        put("h2-routes", "route-one", "zebra marker alpha");
        put("h2-routes", "route-two", "zebra marker beta");
        send(token, "POST", "/v1/memory/put",
            Map.of("project", "h2-routes", "title", "route-tagged", "content", "zebra marker gamma", "tags", "chosen-tag"));
        var glob = json(send(token, "POST", "/v1/memory/search_glob", Map.of("query", "zebra", "project_glob", "h2-routes*")));
        var byTag = json(send(token, "POST", "/v1/memory/search_by_tag", Map.of("query", "zebra", "tag", "chosen-tag")));
        var stale = json(get(token, "/v1/memory/flag_stale?project=h2-routes&idle_days=-1"));
        var resolve = json(get(token, "/v1/memory/resolve?project=h2-routes&title=route-"));
        var searched = json(send(token, "POST", "/v1/memory/search", Map.of("query", "zebra", "project", "h2-routes")));
        var paged = json(send(token, "POST", "/v1/memory/search",
            Map.of("query", "zebra", "project", "h2-routes", "limit", 10))).get("rows");
        for (var e : Map.of("search_glob", glob, "search_by_tag", byTag, "flag_stale", stale,
                "resolve candidates", resolve.get("candidates"), "search", searched, "search page", paged).entrySet()) {
            assertThat(e.getValue()).as(e.getKey() + " is not empty").isNotEmpty();
            for (JsonNode row : e.getValue()) {
                assertThat(row.has("chosen_count")).as(e.getKey()).isTrue();
                assertThat(row.has("chosen_at")).as(e.getKey()).isTrue();
            }
        }
    }

    @Test
    void fullRowRoutes_carryChosenCountAndChosenAt_emptyWhenNull() throws Exception {
        long id = put("h-keys", "keys", "findable body text");
        put("h-keys", "keys-q", "quarantined body text");
        try (Connection su = pg.createConnection("")) {
            assertThat(DSL.using(su, SQLDialect.POSTGRES).update(MEMORY)
                .set(MEMORY.QUARANTINED_AT, DSL.currentOffsetDateTime())
                .where(MEMORY.PROJECT.eq("h-keys")).and(MEMORY.TITLE.eq("keys-q")).execute()).isEqualTo(1);
        }
        for (String path : List.of("/v1/memory/get?id=" + id, "/v1/memory/get?project=h-keys&title=keys")) {
            var row = json(get(token, path));
            assertThat(row.has("chosen_count")).as(path).isTrue();
            assertThat(row.get("chosen_at").asText()).as(path).isEmpty();
        }
        var all = json(get(token, "/v1/memory/all?project=h-keys"));
        assertThat(all.get(0).get("chosen_count").asInt()).isZero();
        assertThat(all.get(0).get("chosen_at").asText()).isEmpty();
        var quarantined = json(get(token, "/v1/memory/quarantined?project=h-keys"));
        assertThat(quarantined).hasSize(1);
        assertThat(quarantined.get(0).get("chosen_count").asInt()).isZero();
        assertThat(quarantined.get(0).get("chosen_at").asText()).isEmpty();
        // /list stays a summary without counters.
        var list = json(get(token, "/v1/memory/list?project=h-keys"));
        assertThat(list.get(0).has("chosen_count")).isFalse();
    }

    // ── helpers ──────────────────────────────────────────────────────────────

    private static Map<String, Object> importRow(String project, String title, int chosenCount, String chosenAt,
                                                 boolean withPair) {
        var row = new java.util.LinkedHashMap<String, Object>();
        row.put("project", project);
        row.put("title", title);
        row.put("content", "imported body");
        row.put("timestamp", TS);
        row.put("access_count", 1);
        if (withPair) {
            row.put("chosen_count", chosenCount);
            row.put("chosen_at", chosenAt);
        }
        return row;
    }

    /** Give a stored row a chosen pair directly, so the keep-on-omit test starts from a known non-zero pair. */
    private void seedChosen(String project, String title, int count) throws Exception {
        try (Connection su = pg.createConnection("")) {
            assertThat(DSL.using(su, SQLDialect.POSTGRES).update(MEMORY)
                .set(MEMORY.CHOSEN_COUNT, count)
                .set(MEMORY.CHOSEN_AT, OffsetDateTime.parse("2026-02-03T04:05:06Z"))
                .where(MEMORY.PROJECT.eq(project)).and(MEMORY.TITLE.eq(title)).execute()).isEqualTo(1);
        }
    }

    /** The stored row, read through /all, which never counts a read. */
    private JsonNode stored(String project, String title) throws Exception {
        var rows = json(get(token, "/v1/memory/all?project=" + enc(project)));
        for (JsonNode r : rows) {
            if (title.equals(r.get("title").asText())) return r;
        }
        throw new AssertionError("no stored row " + project + "/" + title + " in " + rows);
    }

    private long put(String project, String title, String content) throws Exception {
        var resp = send(token, "POST", "/v1/memory/put", Map.of("project", project, "title", title, "content", content));
        assertThat(resp.statusCode()).as("seed %s/%s: %s", project, title, resp.body()).isEqualTo(200);
        return json(resp).get("id").asLong();
    }

    private static String enc(String s) {
        return URLEncoder.encode(s, StandardCharsets.UTF_8);
    }

    private String base() {
        return "http://127.0.0.1:" + port;
    }

    private JsonNode json(HttpResponse<String> resp) throws Exception {
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        return MAPPER.readTree(resp.body());
    }

    private HttpResponse<String> get(String bearer, String path) throws Exception {
        var req = TestHttp.request(base() + path).header("Authorization", "Bearer " + bearer).GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> send(String bearer, String method, String path, Object body) throws Exception {
        var pub = body == null ? HttpRequest.BodyPublishers.noBody()
            : HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body));
        var req = TestHttp.request(base() + path)
            .header("Authorization", "Bearer " + bearer)
            .header("Content-Type", "application/json")
            .method(method, pub)
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private JsonNode postJson(String bearer, String path, Object body) throws Exception {
        return json(send(bearer, "POST", path, body));
    }
}
