// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-265 Step 3 (bead nexus-9hs8z.3): a {@code board-read} credential may {@code rd} and {@code wait} on
 * {@code session/state}, beside the two notice subspaces of RDR-264 Step 5, and on nothing else. Through the real service
 * over a real Postgres, with the real {@code session/state} template: the admission (rd with no {@code keys_pattern}, wait
 * alone and beside the notice subspaces, the mixed wait, announce, the other tuple routes, the subspaces outside the set),
 * the per-bearer limit of two parked calls (RDR-264's, unchanged, counted over {@code session/state} too), and the Minimum
 * Viable Validation: a tenant token posts a session row with mode replace and nonce state, and a board-read token of that
 * tenant reads it, and a board-read token of another tenant does not. Each test makes its own tenant.
 */
class BoardReadSessionStateTest extends MemoryNoticeHttpHarness {

    private static final String STATE = "session/state";
    private static final String THREADS = "notice/memory/threads";
    private static final String ASKS = "notice/memory/asks";

    private final ExecutorService pool = Executors.newCachedThreadPool();

    @AfterAll
    void stopPool() {
        pool.shutdownNow();
    }

    /** A tenant with its own credential and one board-read credential. */
    private record Fresh(String tenant, String tenantToken, String boardRead) {
    }

    private Fresh fresh(String stem) {
        String name = unique(stem);
        Resp created = call(BOOT, null, null, "POST", "/v1/tenants/create", Map.of("name", name));
        assertThat(created.status()).as(created.raw()).isEqualTo(200);
        return new Fresh(name, created.text("token"), boardReadToo(name, "panel"));
    }

    private String boardReadToo(String tenant, String label) {
        Resp issued = call(BOOT, null, null, "POST", "/v1/service-tokens/issue",
            Map.of("tenant", tenant, "label", label, "scope", "board-read"));
        assertThat(issued.status()).as(issued.raw()).isEqualTo(200);
        return issued.text("token");
    }

    /** The session hook's write: {@code POST /v1/tuples/out}, mode replace, nonce {@code state}, the row keyed by the session. */
    private Resp postState(Fresh f, String session, String state) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("subspace", STATE);
        body.put("keys", Map.of("session", session));
        body.put("nonce", "state");
        body.put("mode", "replace");
        body.put("body", "{\"session\":\"" + session + "\",\"state\":\"" + state + "\",\"seen\":false,"
            + "\"since\":\"2026-01-01T00:00:00Z\",\"seq\":1}");
        Resp r = call(f.tenantToken(), null, null, "POST", "/v1/tuples/out", body);
        assertThat(r.status()).as("post state %s: %s", session, r.raw()).isEqualTo(200);
        return r;
    }

    private Resp rd(String bearer, String subspace, Object keysPattern, int timeoutS) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("subspace", subspace);
        if (keysPattern != null) {
            body.put("keys_pattern", keysPattern);
        }
        body.put("timeout_s", timeoutS);
        body.put("n", 100);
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

    private static void assertRefusedNamingBoardRead(Resp r, String what) {
        assertThat(r.status()).as("%s: %s", what, r.raw()).isEqualTo(403);
        assertThat(r.raw()).as(what).contains("'board-read'");
    }

    // ── admission ────────────────────────────────────────────────────────────

    @Test
    void rd_overSessionState_withNoKeysPattern_passes_andWithAnyKeysPattern() throws Exception {
        Fresh f = fresh("ss-rd");
        postState(f, "wren", "waiting");
        postState(f, "linda", "working");

        Resp all = rd(f.boardRead(), STATE, null, 0);
        assertThat(all.status()).as(all.raw()).isEqualTo(200);
        assertThat(all.json().get("tuples")).hasSize(2);

        Resp empty = rd(f.boardRead(), STATE, Map.of(), 0);
        assertThat(empty.status()).as(empty.raw()).isEqualTo(200);
        assertThat(empty.json().get("tuples")).hasSize(2);

        Resp one = rd(f.boardRead(), STATE, Map.of("session", "wren"), 0);
        assertThat(one.status()).as("a keys_pattern on session/state is not judged: %s", one.raw()).isEqualTo(200);
        assertThat(one.json().get("tuples")).hasSize(1);
        assertThat(bodyOf(one.json().get("tuples").get(0)).get("session").asText()).isEqualTo("wren");
    }

    @Test
    void wait_overSessionState_passes_andOverEachNoticeSubspaceWithItsProjectKeysPattern() throws Exception {
        Fresh f = fresh("ss-wait");
        postState(f, "wren", "needs");

        Resp alone = waitOn(f.boardRead(), 0, Map.of("subspace", STATE));
        assertThat(alone.status()).as(alone.raw()).isEqualTo(200);
        assertThat(alone.json().get("results").get(0).get("tuples")).hasSize(1);

        Resp threads = waitOn(f.boardRead(), 0, Map.of("subspace", THREADS, "keys_pattern", Map.of("project", "threads")));
        assertThat(threads.status()).as(threads.raw()).isEqualTo(200);
        Resp asks = waitOn(f.boardRead(), 0, Map.of("subspace", ASKS, "keys_pattern", Map.of("project", "asks")));
        assertThat(asks.status()).as(asks.raw()).isEqualTo(200);

        Resp all = waitOn(f.boardRead(), 0, Map.of("subspace", THREADS, "keys_pattern", Map.of("project", "threads")),
            Map.of("subspace", STATE), Map.of("subspace", ASKS, "keys_pattern", Map.of("project", "asks")));
        assertThat(all.status()).as(all.raw()).isEqualTo(200);
        assertThat(all.json().get("results")).as("only a subspace with rows answers: the one session row").hasSize(1);
        assertThat(all.json().get("results").get(0).get("subspace").asText()).isEqualTo(STATE);
    }

    @Test
    void aWaitMixingTheAdmittedSubspacesWithABoardSubspace_is403_namingBoardRead() throws Exception {
        Fresh f = fresh("ss-mix");
        Resp mixed = waitOn(f.boardRead(), 0, Map.of("subspace", THREADS), Map.of("subspace", STATE), Map.of("subspace", "board/x"));
        assertRefusedNamingBoardRead(mixed, "notice + session/state + board/x");
        assertRefusedNamingBoardRead(waitOn(f.boardRead(), 0, Map.of("subspace", "board/x"), Map.of("subspace", STATE)),
            "board/x first");
        assertRefusedNamingBoardRead(waitOn(f.boardRead(), 0, Map.of("subspace", STATE), Map.of("subspace", "board/x")),
            "board/x last");
    }

    @Test
    void anAnnounce_theOtherTupleRoutes_andASubspaceOutsideTheSet_are403_namingBoardRead() throws Exception {
        Fresh f = fresh("ss-refused");
        Map<String, Object> announce = Map.of("interval_s", 5, "max", 3, "subscriber", "panel");
        assertRefusedNamingBoardRead(waitOn(f.boardRead(), 0, Map.of("subspace", STATE, "announce", announce)),
            "announce on session/state");

        Map<String, Object> read = Map.of("subspace", STATE);
        for (String op : new String[] {"rdp", "out", "in", "inp", "ack", "nack", "renew", "release"}) {
            assertRefusedNamingBoardRead(call(f.boardRead(), null, null, "POST", "/v1/tuples/" + op, read), "/" + op);
        }
        Resp forged = call(f.boardRead(), null, null, "POST", "/v1/tuples/out", Map.of("subspace", STATE, "nonce", "state",
            "mode", "replace", "keys", Map.of("session", "forged"), "body", "{}"));
        assertRefusedNamingBoardRead(forged, "a board-read write to session/state");
        assertThat(rd(f.tenantToken(), STATE, null, 0).json().get("tuples")).as("the forged write stored nothing").isEmpty();

        for (String subspace : new String[] {"board/x", "session/state/x", "session/State", "session/", "session",
                                             "notice/session/state", "notice/memory/secret", "mailbox/x"}) {
            assertRefusedNamingBoardRead(rd(f.boardRead(), subspace, null, 0), "rd " + subspace);
            assertRefusedNamingBoardRead(waitOn(f.boardRead(), 0, Map.of("subspace", subspace)), "wait " + subspace);
        }
    }

    @Test
    void aTenantToken_stillReadsAnySubspace() throws Exception {
        Fresh f = fresh("ss-tenant");
        assertThat(rd(f.tenantToken(), "board/x", Map.of(), 0).status()).isEqualTo(200);
        assertThat(waitOn(f.tenantToken(), 0, Map.of("subspace", STATE), Map.of("subspace", "board/x")).status()).isEqualTo(200);
    }

    // ── the per-bearer limit, over session/state ─────────────────────────────

    @Test
    void aThirdParkedCall_overSessionState_getsA429BoardReadParkCap_andRDR264sLimitIsUnchanged() throws Exception {
        Fresh f = fresh("ss-cap");                         // no session rows: every call below parks
        int base = parkStats().get("global_in_use").asInt();
        long refusedBefore = parkStats().get("board_read_park_cap").asLong();

        var first = async(() -> rd(f.boardRead(), STATE, null, 20));
        var second = async(() -> waitOn(f.boardRead(), 20, Map.of("subspace", STATE), Map.of("subspace", THREADS)));
        awaitInUse(base + 2);

        Resp thirdRd = rd(f.boardRead(), STATE, null, 20);
        assertThat(thirdRd.status()).as(thirdRd.raw()).isEqualTo(429);
        assertThat(thirdRd.error()).isEqualTo("BoardReadParkCap");
        Resp thirdWait = waitOn(f.boardRead(), 20, Map.of("subspace", STATE));
        assertThat(thirdWait.status()).as(thirdWait.raw()).isEqualTo(429);
        assertThat(thirdWait.error()).isEqualTo("BoardReadParkCap");
        assertThat(parkStats().get("board_read_park_cap").asLong()).isEqualTo(refusedBefore + 2);
        assertThat(parkStats().get("global_in_use").asInt()).as("a refused call holds no slot").isEqualTo(base + 2);

        // The two parked calls are unaffected: a session post wakes both.
        postState(f, "wren", "needs");
        for (var p : List.of(first, second)) {
            Resp r = p.get(20, TimeUnit.SECONDS);
            assertThat(r.status()).as(r.raw()).isEqualTo(200);
        }
        awaitInUse(base);
    }

    // ── the Minimum Viable Validation ────────────────────────────────────────

    @Test
    void minimumViableValidation_aTenantPostsASessionRow_andABoardReadTokenReadsIt() throws Exception {
        Fresh a = fresh("ss-mvv-a");
        Fresh b = fresh("ss-mvv-b");

        Resp posted = postState(a, "wren", "waiting");
        Resp rd = rd(a.boardRead(), STATE, null, 0);
        assertThat(rd.status()).as(rd.raw()).isEqualTo(200);
        JsonNode tuples = rd.json().get("tuples");
        assertThat(tuples).hasSize(1);
        assertThat(tuples.get(0).get("id").asText()).isEqualTo(posted.text("id"));
        JsonNode row = bodyOf(tuples.get(0));
        assertThat(row.get("session").asText()).isEqualTo("wren");
        assertThat(row.get("state").asText()).isEqualTo("waiting");

        // Another tenant's board-read token sees nothing of A's board; its own row is its own.
        assertThat(rd(b.boardRead(), STATE, null, 0).json().get("tuples")).as("tenant B has no session rows").isEmpty();
        postState(b, "other", "working");
        JsonNode forB = rd(b.boardRead(), STATE, null, 0).json().get("tuples");
        assertThat(forB).hasSize(1);
        assertThat(bodyOf(forB.get(0)).get("session").asText()).isEqualTo("other");
        assertThat(rd(a.boardRead(), STATE, null, 0).json().get("tuples")).as("and A still sees only its own").hasSize(1);
    }

    @Test
    void aParkedWait_overSessionState_isWokenByASessionPost() throws Exception {
        Fresh f = fresh("ss-wake");
        int base = parkStats().get("global_in_use").asInt();
        var parked = async(() -> waitOn(f.boardRead(), 20, Map.of("subspace", STATE)));
        awaitInUse(base + 1);
        postState(f, "wren", "needs");
        Resp woke = parked.get(20, TimeUnit.SECONDS);
        assertThat(woke.status()).as(woke.raw()).isEqualTo(200);
        JsonNode tuples = woke.json().get("results").get(0).get("tuples");
        assertThat(tuples).hasSize(1);
        assertThat(bodyOf(tuples.get(0)).get("state").asText()).isEqualTo("needs");
    }
}
