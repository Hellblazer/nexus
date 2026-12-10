// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import org.junit.jupiter.api.Test;

import java.net.URI;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-kp0xx: the board-read admission table, on the parsed request and without an engine. The end-to-end proof
 * (a real token, a real tenant) is {@code BoardReadTokenScopeTest}; this one pins the parameter forms a collector
 * calling the engine directly will use, and the forms an attacker would try.
 */
class BoardReadGuardTest {

    private static boolean admits(String method, String uri) {
        return BoardReadGuard.admits(method, URI.create(uri));
    }

    @Test
    void theCollectorForms_areAdmitted() {
        for (String project : new String[] {"threads", "asks"}) {
            assertThat(admits("GET", "/v1/memory/list?project=" + project)).as("list " + project).isTrue();
            assertThat(admits("GET", "/v1/memory/list?project=" + project + "&limit=500")).as("list limit").isTrue();
            assertThat(admits("GET", "/v1/memory/list?limit=10000&project=" + project + "&agent=halcyon")).isTrue();
            assertThat(admits("GET", "/v1/memory/all?project=" + project)).as("all " + project).isTrue();
            assertThat(admits("GET", "/v1/memory/all?project=" + project + "&title_kinds=rdr_status")).isTrue();
            assertThat(admits("GET", "/v1/memory/get?project=" + project + "&title=i12%2Fask-id%2Fabc")).as("get").isTrue();
            assertThat(admits("GET", "/v1/memory/get?title=x&project=" + project)).as("get, title first").isTrue();
        }
        assertThat(admits("GET", "/v1/memory/get?project=%74hreads&title=a%20b")).as("an encoded value decodes").isTrue();
    }

    @Test
    void aWriteMethod_isRefusedOnEveryAllowedPath() {
        for (String method : new String[] {"POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "get", "Get"}) {
            assertThat(admits(method, "/v1/memory/list?project=threads")).as(method).isFalse();
            assertThat(admits(method, "/v1/memory/get?project=threads&title=t")).as(method).isFalse();
            assertThat(admits(method, "/v1/memory/all?project=threads")).as(method).isFalse();
        }
    }

    @Test
    void anotherRoute_isRefused() {
        for (String path : new String[] {
            "/v1/memory/put", "/v1/memory/search", "/v1/memory/resolve", "/v1/memory/projects", "/v1/memory/quarantined",
            "/v1/memory/summaries", "/v1/memory/delete", "/v1/memory/list/", "/v1/memory/get/", "/v1/memory/all/",
            "/v1/memory/listing", "/v1/memory", "/v1/memory/", "/v1/memory/1/restore", "/v1/memory/../tuples/registry",
            "/v1/memory//list", "/v1/_whoami", "/v1/tuples/out", "/v1/catalog", "/v1/vectors", "/v1/memory/LIST"}) {
            assertThat(admits("GET", path + "?project=threads&title=t")).as(path).isFalse();
        }
    }

    @Test
    void anotherProject_isRefused() {
        for (String project : new String[] {"secret", "Threads", "THREADS", "threads2", "thread", "threads%2Fx", "asks-old",
                                            "identity%2Fi1", "%20threads", "threads%20", "*", "%25", "_", "default", ""}) {
            assertThat(admits("GET", "/v1/memory/list?project=" + project)).as("list " + project).isFalse();
            assertThat(admits("GET", "/v1/memory/all?project=" + project)).as("all " + project).isFalse();
            assertThat(admits("GET", "/v1/memory/get?title=t&project=" + project)).as("get " + project).isFalse();
        }
    }

    @Test
    void aMissingProject_isRefused_notDefaulted() {
        for (String query : new String[] {"", "?", "?limit=5", "?project", "?project=", "?agent=x", "?title=t",
                                          "?title_kinds=rdr_status", "?&", "?="}) {
            assertThat(admits("GET", "/v1/memory/list" + query)).as("list" + query).isFalse();
            assertThat(admits("GET", "/v1/memory/all" + query)).as("all" + query).isFalse();
            assertThat(admits("GET", "/v1/memory/get" + query)).as("get" + query).isFalse();
        }
    }

    @Test
    void aRepeatedOrDisguisedProject_isRefused() {
        for (String query : new String[] {
            "project=threads&project=threads", "project=threads&project=secret", "project=secret&project=threads",
            "project=threads&pr%6Fject=secret", "pr%6Fject=threads&project=threads", "project=threads&Project=threads",
            "project=threads&project%00=secret", "project=threads%00", "project=threads%0A", "project=thre%ads",
            "project=threads&%"}) {
            assertThat(admits("GET", "/v1/memory/list?" + rawSafe(query))).as(query).isFalse();
            assertThat(admits("GET", "/v1/memory/all?" + rawSafe(query))).as(query).isFalse();
        }
    }

    @Test
    void anIdLookup_isRefused_evenWithAnAllowedProject() {
        for (String query : new String[] {"id=1", "id=1&project=threads", "project=threads&id=1",
                                          "project=threads&title=t&id=1", "project=threads&title=t&%69d=1"}) {
            assertThat(admits("GET", "/v1/memory/get?" + query)).as(query).isFalse();
        }
    }

    @Test
    void aGetWithNoTitle_isRefused() {
        assertThat(admits("GET", "/v1/memory/get?project=threads")).isFalse();
        assertThat(admits("GET", "/v1/memory/get?project=threads&title=")).isFalse();
        assertThat(admits("GET", "/v1/memory/get?project=threads&title=%20")).isFalse();
    }

    @Test
    void aParameterTheRouteDoesNotTake_isRefused() {
        assertThat(admits("GET", "/v1/memory/list?project=threads&offset=10")).isFalse();
        assertThat(admits("GET", "/v1/memory/list?project=threads&title=x")).isFalse();
        assertThat(admits("GET", "/v1/memory/list?project=threads&access=silent")).isFalse();
        assertThat(admits("GET", "/v1/memory/get?project=threads&title=t&limit=5")).isFalse();
        assertThat(admits("GET", "/v1/memory/all?project=threads&limit=5")).isFalse();
        assertThat(admits("GET", "/v1/memory/all?project=threads&agent=x")).isFalse();
    }

    // ── RDR-264 Step 5: the two tuple routes ─────────────────────────────────

    private static boolean admitsRequest(String method, String uri) {
        return BoardReadGuard.admitsRequest(method, URI.create(uri));
    }

    @Test
    void aPostOnRdAndWait_withNoQueryString_isAdmitted() {
        for (String path : new String[] {"/v1/tuples/rd", "/v1/tuples/wait"}) {
            assertThat(admitsRequest("POST", path)).as(path).isTrue();
            assertThat(BoardReadGuard.admitsTupleRoute("POST", URI.create(path))).as("tuple predicate " + path).isTrue();
        }
    }

    @Test
    void rdAndWaitWithAQueryString_areRefused() {
        for (String path : new String[] {"/v1/tuples/rd", "/v1/tuples/wait"}) {
            for (String q : new String[] {"?x=1", "?", "?subspace=notice/memory/threads", "?project=threads"}) {
                assertThat(admitsRequest("POST", path + q)).as(path + q).isFalse();
            }
        }
    }

    @Test
    void anyMethodButPostOnRdAndWait_isRefused() {
        for (String path : new String[] {"/v1/tuples/rd", "/v1/tuples/wait"}) {
            for (String method : new String[] {"GET", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "post", "Post"}) {
                assertThat(admitsRequest(method, path)).as(method + " " + path).isFalse();
            }
        }
    }

    @Test
    void everyOtherTupleRoute_isRefused() {
        for (String path : new String[] {
            "/v1/tuples/rdp", "/v1/tuples/out", "/v1/tuples/in", "/v1/tuples/inp", "/v1/tuples/ack", "/v1/tuples/nack",
            "/v1/tuples/renew", "/v1/tuples/release", "/v1/tuples/registry", "/v1/tuples/subspace_list",
            "/v1/tuples/subspace_stats", "/v1/tuples/park_stats", "/v1/tuples/x", "/v1/tuples", "/v1/tuples/",
            "/v1/tuples/rd/", "/v1/tuples/wait/", "/v1/tuples/RD", "/v1/tuples/Wait", "/v1/tuples//rd",
            "/v1/tuples/../tuples/out", "/v1/tuples/rdx", "/v1/tuples/rd/x"}) {
            for (String method : new String[] {"POST", "GET"}) {
                assertThat(admitsRequest(method, path)).as(method + " " + path).isFalse();
            }
        }
    }

    @Test
    void theMemoryPredicate_staysMemoryOnly_soTheMemoryHandlerIsNotWidened() {
        // MemoryHandler calls admits() as its layer-2 check; a tuple route must not pass it there.
        assertThat(admits("POST", "/v1/tuples/rd")).isFalse();
        assertThat(admits("POST", "/v1/tuples/wait")).isFalse();
        assertThat(admitsRequest("GET", "/v1/memory/list?project=threads")).as("the memory routes stay admitted").isTrue();
        assertThat(admitsRequest("GET", "/v1/memory/list?project=secret")).isFalse();
    }

    private static Map<String, Object> rd(String subspace, Object keysPattern, boolean withPattern) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", subspace);
        if (withPattern) {
            m.put("keys_pattern", keysPattern);
        }
        m.put("n", 10);
        m.put("timeout_s", 5);
        return m;
    }

    @SafeVarargs
    private static Map<String, Object> waitBody(Map<String, Object>... specs) {
        return Map.of("subspaces", List.of(specs), "timeout_s", 5);
    }

    @Test
    void anRdBody_onTheTwoNoticeSubspaces_isAdmitted_withAbsentOrMatchingKeysPattern() {
        for (String project : new String[] {"threads", "asks"}) {
            String subspace = "notice/memory/" + project;
            assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(subspace, null, false))).as("absent " + project).isTrue();
            assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(subspace, null, true))).as("explicit null " + project).isTrue();
            assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(subspace, Map.of("project", project), true)))
                .as("matching project " + project).isTrue();
        }
    }

    @Test
    void anEmptyKeysPattern_isTheSameAsAnAbsentOne_onRdAndOnWait() {
        for (String project : new String[] {"threads", "asks"}) {
            String subspace = "notice/memory/" + project;
            assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(subspace, Map.of(), true))).as("rd {} " + project).isTrue();
            assertThat(BoardReadGuard.admitsTupleBody("/wait",
                waitBody(Map.of("subspace", subspace, "keys_pattern", Map.of())))).as("wait {} " + project).isTrue();
        }
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/secret", Map.of(), true)))
            .as("an empty pattern does not admit another subspace").isFalse();
    }

    @Test
    void anRdBody_onAnotherSubspace_isRefused_byExactStringEquality() {
        for (String subspace : new String[] {
            "notice/memory/secret", "notice/memory/", "notice/memory", "notice/memory/threads/x", "notice/memory/Threads",
            "notice/memory/threads ", " notice/memory/threads", "notice/memory/threads2", "notice/memory/thread",
            "notice//memory/threads", "Notice/memory/threads", "board/ci/x", "mailbox/x", "", "notice/memory/*",
            "notice/memory/threads\u0000", "notice/memory/<project>", "notice/session/state"}) {
            assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(subspace, null, false))).as("[" + subspace + "]").isFalse();
        }
        assertThat(BoardReadGuard.admitsTupleBody("/rd", new LinkedHashMap<>())).as("no subspace").isFalse();
        Map<String, Object> notAString = new LinkedHashMap<>();
        notAString.put("subspace", List.of("notice/memory/threads"));
        assertThat(BoardReadGuard.admitsTupleBody("/rd", notAString)).as("a subspace that is not a string").isFalse();
    }

    @Test
    void anRdBody_withAnotherProjectsKeysPattern_isRefused() {
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/threads", Map.of("project", "asks"), true))).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/asks", Map.of("project", "threads"), true))).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/threads", Map.of("project", "secret"), true))).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/threads", Map.of("project", "threads", "x", "y"), true)))
            .as("an extra key").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/threads", Map.of("title", "t"), true)))
            .as("another key").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/threads", Map.of("project", List.of("threads")), true)))
            .as("a project that is not a string").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd("notice/memory/threads", "threads", true)))
            .as("a keys_pattern that is not an object").isFalse();
    }

    @Test
    void aWaitBody_isAdmitted_onlyWhenEverySpecNamesANoticeSubspaceUnderTheSameRule() {
        Map<String, Object> threads = Map.of("subspace", "notice/memory/threads");
        Map<String, Object> asks = Map.of("subspace", "notice/memory/asks", "keys_pattern", Map.of("project", "asks"));
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(threads))).isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(threads, asks))).as("both subspaces").isTrue();

        Map<String, Object> other = Map.of("subspace", "notice/memory/secret");
        Map<String, Object> badPattern = Map.of("subspace", "notice/memory/threads", "keys_pattern", Map.of("project", "asks"));
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(threads, other))).as("a mixed wait").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(other, threads))).as("a mixed wait, other first").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(threads, badPattern))).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", Map.of("timeout_s", 5))).as("no subspaces").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", Map.of("subspaces", List.of()))).as("an empty list").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", Map.of("subspaces", "notice/memory/threads"))).as("not a list").isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", Map.of("subspaces", List.of("notice/memory/threads"))))
            .as("a spec that is not an object").isFalse();
    }

    @Test
    void aWaitSpec_carryingAnnounce_isRefused_whateverItsValue() {
        for (Object announce : new Object[] {Map.of("mode", "row"), Map.of(), "x", Boolean.TRUE, Boolean.FALSE}) {
            Map<String, Object> spec = new LinkedHashMap<>();
            spec.put("subspace", "notice/memory/threads");
            spec.put("announce", announce);
            assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(spec))).as("announce " + announce).isFalse();
        }
        Map<String, Object> nullAnnounce = new LinkedHashMap<>();
        nullAnnounce.put("subspace", "notice/memory/threads");
        nullAnnounce.put("announce", null);
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(nullAnnounce)))
            .as("the raw key, not the parsed value: announce: null is still an announce key").isFalse();
    }

    @Test
    void theBodyPredicate_judgesOnlyRdAndWait() {
        Map<String, Object> ok = rd("notice/memory/threads", null, false);
        assertThat(BoardReadGuard.admitsTupleBody("/rdp", ok)).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/out", ok)).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/in", ok)).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/x", ok)).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody(null, ok)).isFalse();
    }

    @Test
    void theRefusalBody_keepsItsFirstClauseAndNamesTheTupleRoutes() {
        assertThat(BoardReadGuard.REFUSAL_BODY)
            .startsWith("{\"error\":\"forbidden: a 'board-read' credential is read-only: it may only GET /v1/memory/list")
            .contains("/v1/tuples/rd").contains("/v1/tuples/wait")
            .contains("notice/memory/threads").contains("notice/memory/asks").contains("session/state");
    }

    // ── RDR-265 Step 3: session/state is the third admitted subspace, with no keys_pattern rule ──

    private static final String SESSION_STATE = "session/state";

    @Test
    void anRdBody_onSessionState_isAdmitted_withAnyKeysPatternOrNone() {
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(SESSION_STATE, null, false))).as("absent").isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(SESSION_STATE, null, true))).as("explicit null").isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(SESSION_STATE, Map.of(), true))).as("{}").isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(SESSION_STATE, Map.of("session", "wren"), true)))
            .as("one session's row").isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(SESSION_STATE, Map.of("project", "threads"), true)))
            .as("the notice rule does not apply here").isTrue();
    }

    @Test
    void aWaitBody_onSessionState_isAdmitted_aloneAndBesideTheNoticeSubspaces() {
        Map<String, Object> state = Map.of("subspace", SESSION_STATE);
        Map<String, Object> threads = Map.of("subspace", "notice/memory/threads", "keys_pattern", Map.of("project", "threads"));
        Map<String, Object> asks = Map.of("subspace", "notice/memory/asks");
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(state))).isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(threads, state, asks))).as("all three").isTrue();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(Map.of("subspace", SESSION_STATE, "keys_pattern",
            Map.of("session", "wren"))))).isTrue();
    }

    @Test
    void aWaitBody_mixingSessionStateWithAnotherSubspace_isRefused_inEveryOrder() {
        Map<String, Object> state = Map.of("subspace", SESSION_STATE);
        Map<String, Object> threads = Map.of("subspace", "notice/memory/threads");
        Map<String, Object> other = Map.of("subspace", "board/x");
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(threads, state, other))).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(other, state))).isFalse();
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(state, other))).isFalse();
    }

    @Test
    void sessionState_isMatchedByExactStringEquality_noNeighbourIsAdmitted() {
        for (String subspace : new String[] {
            "session/state/x", "session/state/", "session/State", "Session/state", "session/state ", " session/state",
            "session//state", "session/", "session", "session/stat", "session/states", "session/*", "session/<name>",
            "session/state\u0000", "notice/session/state", "ledger/session/state", "queue/session/state"}) {
            assertThat(BoardReadGuard.admitsTupleBody("/rd", rd(subspace, null, false))).as("rd [" + subspace + "]").isFalse();
            assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(Map.of("subspace", subspace))))
                .as("wait [" + subspace + "]").isFalse();
        }
    }

    @Test
    void aWaitSpec_onSessionState_carryingAnnounce_isRefused_andOnlyRdAndWaitAreJudged() {
        Map<String, Object> announce = new LinkedHashMap<>();
        announce.put("subspace", SESSION_STATE);
        announce.put("announce", Map.of("interval_s", 5, "max", 3, "subscriber", "panel"));
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(announce))).isFalse();
        announce.put("announce", null);
        assertThat(BoardReadGuard.admitsTupleBody("/wait", waitBody(announce))).as("announce: null").isFalse();
        Map<String, Object> ok = rd(SESSION_STATE, null, false);
        for (String op : new String[] {"/rdp", "/out", "/in", "/inp", "/ack", "/x"}) {
            assertThat(BoardReadGuard.admitsTupleBody(op, ok)).as(op).isFalse();
        }
    }

    @Test
    void theAdmittedSubspaces_areExactlySessionStateAndTheTwoNoticeSubspaces() {
        assertThat(BoardReadGuard.admittedSubspaces())
            .containsExactlyInAnyOrder("notice/memory/threads", "notice/memory/asks", SESSION_STATE);
    }

    /** The table writes a raw query with characters {@link URI#create} refuses (a bare percent); those requests
     *  cannot reach the guard as a URI at all, so the table keeps only the ones a client can send. */
    private static String rawSafe(String query) {
        return query.replace("thre%ads", "thre%25ads").replace("&%", "&%25");
    }
}
