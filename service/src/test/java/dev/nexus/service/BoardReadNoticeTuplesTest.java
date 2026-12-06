// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 5 (bead nexus-mm7xj.5), the parts of the board-read admission that need a parked call, a second tenant
 * or the whole write-to-read path, through the real service over a real Postgres: the per-bearer limit of two parked
 * calls (the third gets 429 {@code BoardReadParkCap} with the empty probe shape; a call that returns at once is not
 * counted; a tenant token and a second board-read token are unaffected; {@code /park_stats} counts the refusals),
 * the tenant isolation of two board-read tokens, and the Minimum Viable Validation exactly as the RDR states it.
 * Each test makes its own tenant, so it sees only its own notices.
 */
class BoardReadNoticeTuplesTest extends MemoryNoticeHttpHarness {

    private static final String THREADS = "notice/memory/threads";
    private static final String ASKS = "notice/memory/asks";

    private final ExecutorService pool = Executors.newCachedThreadPool();

    @AfterAll
    void stopPool() {
        pool.shutdownNow();
    }

    /** A tenant with its own credential and one board-read credential; {@link #boardReadToo} issues another. */
    private record Fresh(String tenant, String tenantToken, String boardRead) {
    }

    private Fresh fresh(String stem) {
        String name = unique(stem);
        Resp created = call(BOOT, null, null, "POST", "/v1/tenants/create", Map.of("name", name));
        assertThat(created.status()).as(created.raw()).isEqualTo(200);
        String tenantToken = created.text("token");
        return new Fresh(name, tenantToken, boardReadToo(name, "panel"));
    }

    private String boardReadToo(String tenant, String label) {
        Resp issued = call(BOOT, null, null, "POST", "/v1/service-tokens/issue",
            Map.of("tenant", tenant, "label", label, "scope", "board-read"));
        assertThat(issued.status()).as(issued.raw()).isEqualTo(200);
        return issued.text("token");
    }

    private void putAs(Fresh f, String project, String title, String replaces) {
        Map<String, Object> body = new LinkedHashMap<>(Map.of("project", project, "title", title, "content", "c " + title));
        if (replaces != null) {
            body.put("replaces", replaces);
        }
        Resp r = call(f.tenantToken(), null, null, "POST", "/v1/memory/put", body);
        assertThat(r.status()).as("put %s/%s: %s", project, title, r.raw()).isEqualTo(200);
    }

    private void deleteAs(Fresh f, String project, String title) {
        Resp r = call(f.tenantToken(), null, null, "DELETE", "/v1/memory/delete?project=" + project + "&title=" + title, null);
        assertThat(r.status()).as("delete %s/%s: %s", project, title, r.raw()).isEqualTo(200);
    }

    private Resp rd(String bearer, String subspace, int timeoutS, Object since) {
        Map<String, Object> body = new LinkedHashMap<>(Map.of("subspace", subspace, "timeout_s", timeoutS, "n", 100));
        if (since != null) {
            body.put("since", since);
        }
        return call(bearer, null, null, "POST", "/v1/tuples/rd", body);
    }

    @SafeVarargs
    private Resp waitOn(String bearer, int timeoutS, Map<String, Object>... specs) {
        return call(bearer, null, null, "POST", "/v1/tuples/wait", Map.of("subspaces", List.of(specs), "timeout_s", timeoutS));
    }

    private CompletableFuture<Resp> async(java.util.function.Supplier<Resp> call) {
        return CompletableFuture.supplyAsync(call, pool);
    }

    private JsonNode parkStats() {
        Resp r = call(TENANT_TOKEN, null, null, "GET", "/v1/tuples/park_stats", null);
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        return r.json();
    }

    /** Polls the engine's park report until {@code global_in_use} is {@code expected} (a bound on a hang, not a sleep to pass). */
    private void awaitInUse(int expected) throws Exception {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(20);
        int seen = -1;
        while (System.nanoTime() < deadline) {
            seen = parkStats().get("global_in_use").asInt();
            if (seen == expected) {
                return;
            }
            Thread.sleep(25);
        }
        assertThat(seen).as("global_in_use after 20 s").isEqualTo(expected);
    }

    private static JsonNode bodyOf(JsonNode tuple) throws Exception {
        JsonNode b = tuple.get("body");
        return MAPPER.readTree(b.isTextual() ? b.asText() : b.toString());
    }

    private static Map<String, Object> cursorOf(JsonNode tuple) {
        return Map.of("created_at", tuple.get("created_at").asText(), "id", tuple.get("id").asText());
    }

    @SafeVarargs
    private static <T> List<T> listOf(T... items) {
        return List.of(items);
    }

    // ── the per-bearer limit ─────────────────────────────────────────────────

    @Test
    void aThirdParkedCall_getsA429BoardReadParkCap_withTheEmptyProbeShape_andOthersAreUnaffected() throws Exception {
        Fresh f = fresh("br-cap");
        putAs(f, "asks", "a-seed", null);                       // asks has a notice; threads has none
        int base = parkStats().get("global_in_use").asInt();
        long refusedBefore = parkStats().get("board_read_park_cap").asLong();

        var first = async(() -> rd(f.boardRead(), THREADS, 20, null));
        var second = async(() -> waitOn(f.boardRead(), 20, Map.of("subspace", THREADS)));
        awaitInUse(base + 2);

        // A call that returns at once is not counted, even with the bearer at its limit: its probe found a notice.
        Resp immediate = rd(f.boardRead(), ASKS, 20, null);
        assertThat(immediate.status()).as(immediate.raw()).isEqualTo(200);
        assertThat(immediate.json().get("tuples")).hasSize(1);
        Resp immediateWait = waitOn(f.boardRead(), 20, Map.of("subspace", ASKS));
        assertThat(immediateWait.status()).as(immediateWait.raw()).isEqualTo(200);
        assertThat(parkStats().get("board_read_park_cap").asLong()).as("an immediate return is not a refusal").isEqualTo(refusedBefore);

        Resp thirdRd = rd(f.boardRead(), THREADS, 20, null);
        assertThat(thirdRd.status()).as(thirdRd.raw()).isEqualTo(429);
        assertThat(thirdRd.error()).isEqualTo("BoardReadParkCap");
        assertThat(thirdRd.text("detail")).as("the detail names the two-call limit").contains("2");
        assertThat(thirdRd.json().get("tuples")).as("the empty probe shape of /rd").isNotNull().isEmpty();

        Resp thirdWait = waitOn(f.boardRead(), 20, Map.of("subspace", THREADS), Map.of("subspace", ASKS, "since",
            Map.of("created_at", "2999-01-01T00:00:00Z", "id", "00")));
        assertThat(thirdWait.status()).as(thirdWait.raw()).isEqualTo(429);
        assertThat(thirdWait.error()).isEqualTo("BoardReadParkCap");
        assertThat(thirdWait.json().get("results")).as("the empty probe shape of /wait").isNotNull().isEmpty();

        assertThat(parkStats().get("board_read_park_cap").asLong()).as("the park report counts the two refusals")
            .isEqualTo(refusedBefore + 2);
        assertThat(parkStats().get("global_in_use").asInt()).as("a refused call holds no slot").isEqualTo(base + 2);

        // A tenant token is not counted: three parked calls, the third parks. A second board-read token has its own two.
        var t1 = async(() -> rd(f.tenantToken(), THREADS, 20, null));
        var t2 = async(() -> rd(f.tenantToken(), THREADS, 20, null));
        var t3 = async(() -> rd(f.tenantToken(), THREADS, 20, null));
        awaitInUse(base + 5);
        String other = boardReadToo(f.tenant(), "panel-two");
        var o1 = async(() -> rd(other, THREADS, 20, null));
        var o2 = async(() -> rd(other, THREADS, 20, null));
        awaitInUse(base + 7);
        assertThat(rd(other, THREADS, 20, null).status()).as("the second bearer's own third call").isEqualTo(429);

        // The two calls already parked were unaffected: one commit to threads wakes every parked call.
        putAs(f, "threads", "wake", null);
        List<CompletableFuture<Resp>> parked = listOf(first, second, t1, t2, t3, o1, o2);
        for (var p : parked) {
            Resp r = p.get(20, TimeUnit.SECONDS);
            assertThat(r.status()).as(r.raw()).isEqualTo(200);
        }
        awaitInUse(base);

        // The count dropped with the slots: the first bearer parks again, and gives up at its own deadline with a 200.
        Resp since = rd(f.boardRead(), THREADS, 0, null);
        JsonNode last = since.json().get("tuples").get(since.json().get("tuples").size() - 1);
        Resp again = rd(f.boardRead(), THREADS, 1, cursorOf(last));
        assertThat(again.status()).as("a released bearer may park again: %s", again.raw()).isEqualTo(200);
        assertThat(again.json().get("tuples")).isEmpty();
    }

    // ── tenancy ──────────────────────────────────────────────────────────────

    @Test
    void twoTenantsWriteToThreads_eachBoardReadTokenReadsOnlyItsOwnNotices() throws Exception {
        Fresh a = fresh("br-iso-a");
        Fresh b = fresh("br-iso-b");
        putAs(a, "threads", "only-a", null);
        putAs(b, "threads", "only-b", null);
        putAs(b, "asks", "ask-b", null);

        JsonNode forA = rd(a.boardRead(), THREADS, 0, null).json().get("tuples");
        JsonNode forB = rd(b.boardRead(), THREADS, 0, null).json().get("tuples");
        assertThat(forA).hasSize(1);
        assertThat(bodyOf(forA.get(0)).get("title").asText()).isEqualTo("only-a");
        assertThat(forB).hasSize(1);
        assertThat(bodyOf(forB.get(0)).get("title").asText()).isEqualTo("only-b");
        assertThat(rd(a.boardRead(), ASKS, 0, null).json().get("tuples")).as("A has no ask notices, B's are not A's").isEmpty();
        Resp waitA = waitOn(a.boardRead(), 0, Map.of("subspace", THREADS), Map.of("subspace", ASKS));
        List<String> titles = new ArrayList<>();
        for (JsonNode r : waitA.json().get("results")) {
            for (JsonNode t : r.get("tuples")) {
                titles.add(bodyOf(t).get("title").asText());
            }
        }
        assertThat(titles).containsExactly("only-a");
    }

    // ── the Minimum Viable Validation, as the RDR states it ──────────────────

    @Test
    void minimumViableValidation_aBoardReadTokenParksOnBothSubspaces_andTheReaderSeesEachCommit() throws Exception {
        Fresh f = fresh("br-mvv");
        putAs(f, "asks", "ask-1", null);                         // present before the reader starts: it deletes this later
        Resp tail = rd(f.boardRead(), ASKS, 0, null);
        JsonNode asksTail = tail.json().get("tuples");
        assertThat(asksTail).hasSize(1);
        Map<String, Object> asksCursor = cursorOf(asksTail.get(0));
        Map<String, Object> threadsCursor = null;                // threads is empty: no cursor yet

        // The reader parks one /wait on both subspaces.
        int base = parkStats().get("global_in_use").asInt();
        Map<String, Object> asksSpec = new LinkedHashMap<>(Map.of("subspace", ASKS, "since", asksCursor));
        var parked = async(() -> waitOn(f.boardRead(), 20, Map.of("subspace", THREADS), asksSpec));
        awaitInUse(base + 1);

        // Commit 1: a put to threads. The parked call returns within one second of it.
        putAs(f, "threads", "t-old", null);
        long committed = System.nanoTime();
        Resp woke = parked.get(20, TimeUnit.SECONDS);
        long returned = System.nanoTime();
        assertThat(woke.status()).as(woke.raw()).isEqualTo(200);
        assertThat(TimeUnit.NANOSECONDS.toMillis(returned - committed)).as("the wake after the first commit, in ms").isLessThan(1000);
        JsonNode firstTuples = tuplesOf(woke, THREADS);
        assertThat(firstTuples).hasSize(1);
        JsonNode upsert = bodyOf(firstTuples.get(0));
        assertThat(upsert.get("op").asText()).isEqualTo("upsert");
        assertThat(upsert.get("title").asText()).isEqualTo("t-old");
        assertThat(upsert.get("ts").asText()).as("full-precision ts, the stored row timestamp")
            .isEqualTo(rowTsOf(f, "threads", "t-old")).matches("\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\d\\.\\d{6}Z");
        threadsCursor = cursorOf(firstTuples.get(0));

        // Commit 2: a rename with replaces in threads: {delete old, upsert new}, one commit.
        putAs(f, "threads", "t-new", "t-old");
        Resp renamed = rd(f.boardRead(), THREADS, 5, threadsCursor);
        JsonNode renameTuples = renamed.json().get("tuples");
        assertThat(renameTuples).as("one commit, two notices: %s", renamed.raw()).hasSize(2);
        Map<String, JsonNode> byOp = new LinkedHashMap<>();
        for (JsonNode t : renameTuples) {
            byOp.put(bodyOf(t).get("op").asText() + ":" + bodyOf(t).get("title").asText(), bodyOf(t));
        }
        assertThat(byOp.keySet()).as("order is asserted across commits only").containsExactlyInAnyOrder("delete:t-old", "upsert:t-new");
        assertThat(byOp.get("upsert:t-new").get("ts").asText()).isEqualTo(rowTsOf(f, "threads", "t-new"));
        threadsCursor = cursorOf(renameTuples.get(renameTuples.size() - 1));

        // Commit 3: a delete in asks, read through a /wait over both subspaces from both cursors.
        deleteAs(f, "asks", "ask-1");
        Map<String, Object> threadsSpec = new LinkedHashMap<>(Map.of("subspace", THREADS, "since", threadsCursor));
        Resp deleted = waitOn(f.boardRead(), 5, threadsSpec, asksSpec);
        assertThat(deleted.status()).as(deleted.raw()).isEqualTo(200);
        assertThat(tuplesOf(deleted, THREADS)).as("nothing new in threads past its cursor").isEmpty();
        JsonNode askTuples = tuplesOf(deleted, ASKS);
        assertThat(askTuples).hasSize(1);
        assertThat(bodyOf(askTuples.get(0)).get("op").asText()).isEqualTo("delete");
        assertThat(bodyOf(askTuples.get(0)).get("title").asText()).isEqualTo("ask-1");

        // The same token's other calls are refused.
        Resp out = call(f.boardRead(), null, null, "POST", "/v1/tuples/out",
            Map.of("subspace", THREADS, "keys", Map.of("project", "threads", "nonce", "forged")));
        assertThat(out.status()).as(out.raw()).isEqualTo(403);
        Resp otherRd = rd(f.boardRead(), "notice/memory/secret", 0, null);
        assertThat(otherRd.status()).isEqualTo(403);
        assertThat(otherRd.raw()).contains("'board-read'");
        Resp announce = waitOn(f.boardRead(), 0, Map.of("subspace", THREADS, "announce",
            Map.of("interval_s", 5, "max", 3, "subscriber", "panel")));
        assertThat(announce.status()).as(announce.raw()).isEqualTo(403);
        assertThat(announce.raw()).contains("'board-read'");
    }

    private static JsonNode tuplesOf(Resp wait, String subspace) {
        for (JsonNode r : wait.json().get("results")) {
            if (subspace.equals(r.get("subspace").asText())) {
                return r.get("tuples");
            }
        }
        return MAPPER.createArrayNode();
    }

    private String rowTsOf(Fresh f, String project, String title) {
        java.time.OffsetDateTime t = scope.withTenant(f.tenant(), ctx -> ctx.select(dev.nexus.service.jooq.nexus.Tables.MEMORY.TIMESTAMP)
            .from(dev.nexus.service.jooq.nexus.Tables.MEMORY)
            .where(dev.nexus.service.jooq.nexus.Tables.MEMORY.TENANT_ID.eq(f.tenant()))
            .and(dev.nexus.service.jooq.nexus.Tables.MEMORY.PROJECT.eq(project))
            .and(dev.nexus.service.jooq.nexus.Tables.MEMORY.TITLE.eq(title))
            .fetchOne(dev.nexus.service.jooq.nexus.Tables.MEMORY.TIMESTAMP));
        return t == null ? null : TS.format(t);
    }
}
