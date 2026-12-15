// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import org.junit.jupiter.api.Test;

import java.net.URI;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 5 (bead nexus-mm7xj.5): defense in depth layer 2, the board-read check in {@link TupleHandler#handle},
 * proven independently of {@link AuthFilter} (the twin of {@code MemoryHandlerBoardReadGuardTest}). Over HTTP the
 * filter refuses every route but {@code /rd} and {@code /wait} first, so this block is the only judge of the body, and
 * of a principal whose credential hash is missing. The handler is built with a NULL repository: every 403 below is the
 * guard's, and a request the guard let through reaches the repository and comes back as a 500 (the control test).
 */
class TupleHandlerBoardReadGuardTest {

    private static final String THREADS_RD = "{\"subspace\":\"notice/memory/threads\",\"timeout_s\":0}";

    private static CapturingExchange dispatch(String scope, String hash, String method, String path, String body) throws Exception {
        var handler = new TupleHandler(null, null);
        var ex = new CapturingExchange(method, URI.create(path), body);
        RequestContext.set(new RequestContext.Principal("some-tenant", null, false, false, scope, hash));
        try {
            handler.handle(ex);
        } finally {
            RequestContext.clear();
        }
        return ex;
    }

    private static void assertRefused(CapturingExchange ex, String what) {
        assertThat(ex.status).as(what + ": " + ex.bodyString()).isEqualTo(403);
        assertThat(ex.bodyString()).as(what).contains("'board-read'");
    }

    @Test
    void aBoardReadPrincipal_isRefusedOnEveryOpButRdAndWait() throws Exception {
        for (String op : new String[] {"rdp", "out", "in", "inp", "ack", "nack", "renew", "release", "registry",
                                       "subspace_list", "subspace_stats", "park_stats", "x"}) {
            for (String method : new String[] {"POST", "GET"}) {
                assertRefused(dispatch("board-read", "hash-a", method, "/v1/tuples/" + op, THREADS_RD), method + " " + op);
            }
        }
    }

    @Test
    void anRdOrWaitBody_outsideTheNoticeSubspaces_isRefused() throws Exception {
        String[] rds = {
            "{\"subspace\":\"board/ci/x\",\"keys_pattern\":{}}",
            "{\"subspace\":\"notice/memory/secret\"}",
            "{\"subspace\":\"notice/memory/threads\",\"keys_pattern\":{\"project\":\"asks\"}}",
            "{\"subspace\":\"notice/memory/asks\",\"keys_pattern\":{\"project\":\"threads\"}}",
            "{\"keys_pattern\":{}}",
            "{}"};
        for (String body : rds) {
            assertRefused(dispatch("board-read", "hash-a", "POST", "/v1/tuples/rd", body), "rd " + body);
        }
        String[] waits = {
            "{\"subspaces\":[{\"subspace\":\"notice/memory/threads\"},{\"subspace\":\"notice/memory/secret\"}],\"timeout_s\":1}",
            "{\"subspaces\":[{\"subspace\":\"board/ci/x\"}]}",
            "{\"subspaces\":[{\"subspace\":\"notice/memory/threads\",\"announce\":{\"mode\":\"row\"}}]}",
            "{\"subspaces\":[{\"subspace\":\"notice/memory/threads\",\"announce\":null}]}",
            "{\"subspaces\":[]}",
            "{}"};
        for (String body : waits) {
            assertRefused(dispatch("board-read", "hash-a", "POST", "/v1/tuples/wait", body), "wait " + body);
        }
    }

    @Test
    void aBoardReadPrincipalWithNoCredentialHash_isRefused_evenWithAnAdmittedBody() throws Exception {
        assertRefused(dispatch("board-read", null, "POST", "/v1/tuples/rd", THREADS_RD), "rd with a null hash");
        assertRefused(dispatch("board-read", null, "POST", "/v1/tuples/wait",
            "{\"subspaces\":[{\"subspace\":\"notice/memory/asks\"}]}"), "wait with a null hash");
    }

    @Test
    void anAdmittedBody_isNotRefused_itReachesTheRepository() throws Exception {
        // Control: the 403s above come from the guard, not from a refusal the handler would give anyway.
        assertThat(dispatch("board-read", "hash-a", "POST", "/v1/tuples/rd", THREADS_RD).status).isEqualTo(500);
        assertThat(dispatch("board-read", "hash-a", "POST", "/v1/tuples/rd",
            "{\"subspace\":\"notice/memory/asks\",\"keys_pattern\":{\"project\":\"asks\"}}").status).isEqualTo(500);
        assertThat(dispatch("board-read", "hash-a", "POST", "/v1/tuples/wait",
            "{\"subspaces\":[{\"subspace\":\"notice/memory/threads\"},{\"subspace\":\"notice/memory/asks\"}]}").status)
            .isEqualTo(500);
    }

    @Test
    void aSessionStateBody_reachesTheRepository_andAnAnnounceOnItIsRefused() throws Exception {
        // RDR-265 Step 3: session/state is admitted with any keys_pattern; the 500 is the null repository, not a refusal.
        assertThat(dispatch("board-read", "hash-a", "POST", "/v1/tuples/rd",
            "{\"subspace\":\"session/state\",\"timeout_s\":0}").status).isEqualTo(500);
        assertThat(dispatch("board-read", "hash-a", "POST", "/v1/tuples/rd",
            "{\"subspace\":\"session/state\",\"keys_pattern\":{\"session\":\"wren\"}}").status).isEqualTo(500);
        assertThat(dispatch("board-read", "hash-a", "POST", "/v1/tuples/wait",
            "{\"subspaces\":[{\"subspace\":\"notice/memory/asks\"},{\"subspace\":\"session/state\"}]}").status)
            .isEqualTo(500);
        assertRefused(dispatch("board-read", "hash-a", "POST", "/v1/tuples/wait",
            "{\"subspaces\":[{\"subspace\":\"session/state\",\"announce\":{\"mode\":\"row\"}}]}"), "announce on session/state");
        assertRefused(dispatch("board-read", "hash-a", "POST", "/v1/tuples/wait",
            "{\"subspaces\":[{\"subspace\":\"session/state\"},{\"subspace\":\"board/x\"}]}"), "session/state with board/x");
        assertRefused(dispatch("board-read", "hash-a", "POST", "/v1/tuples/rd", "{\"subspace\":\"session/state/x\"}"),
            "a neighbour of session/state");
    }

    @Test
    void aTenantPrincipal_isNotRefusedByTheBoardReadCheck() throws Exception {
        for (String body : new String[] {"{\"subspace\":\"board/ci/x\"}", THREADS_RD}) {
            assertThat(dispatch("tenant", "hash-a", "POST", "/v1/tuples/rd", body).status).isNotEqualTo(403);
        }
        assertThat(dispatch("tenant", null, "POST", "/v1/tuples/rd", THREADS_RD).status)
            .as("a tenant principal's missing hash is no concern of the board-read check").isNotEqualTo(403);
        assertThat(dispatch("tenant", "hash-a", "POST", "/v1/tuples/wait",
            "{\"subspaces\":[{\"subspace\":\"board/ci/x\",\"announce\":{\"mode\":\"row\"}}]}").status).isNotEqualTo(403);
    }
}
