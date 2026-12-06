// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import org.junit.jupiter.api.Test;

import java.net.URI;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-kp0xx: defense in depth layer 2, the board-read guard at the top of {@link MemoryHandler#handle}, proven
 * independently of {@link AuthFilter}. Over HTTP the filter refuses first, so the handler's own block is unreachable
 * there; this test dispatches directly with a board-read principal in {@link RequestContext}, as a handler reached by
 * some other route would be.
 *
 * <p>The handler is built with a NULL repository and fence. The guard runs before either is touched, so a request the
 * guard let through would reach the repository, throw, and come back as a 500: every 403 below is the guard's, and
 * deleting the guard block turns each of them into a 500 (the last test shows an admitted request does reach the
 * repository, so that 500 is what a missing guard looks like).
 */
class MemoryHandlerBoardReadGuardTest {

    private static CapturingExchange dispatch(String scope, String method, String uri) throws Exception {
        var handler = new MemoryHandler(null, null, null);
        var ex = new CapturingExchange(method, URI.create(uri), "{\"project\":\"threads\",\"title\":\"t\",\"content\":\"c\"}");
        RequestContext.set(new RequestContext.Principal("some-tenant", null, false, false, scope, "test-credential-hash"));
        try {
            handler.handle(ex);
        } finally {
            RequestContext.clear();
        }
        return ex;
    }

    @Test
    void aBoardReadPrincipal_isRefusedOnEveryRouteOutsideTheSurface_withoutTouchingTheRepository() throws Exception {
        String[][] requests = {
            {"POST", "/v1/memory/put"},
            {"POST", "/v1/memory/put_or_merge"},
            {"GET", "/v1/memory/get?id=1"},
            {"GET", "/v1/memory/get?id=1&project=threads"},
            {"GET", "/v1/memory/all?project=secret"},
            {"GET", "/v1/memory/list?project=secret"},
            {"GET", "/v1/memory/list"},
            {"POST", "/v1/memory/1/restore"},
            {"DELETE", "/v1/memory/delete?project=threads&title=t"},
            {"POST", "/v1/memory/delete"},
            {"POST", "/v1/memory/search"},
            {"GET", "/v1/memory/resolve?project=threads&title=t"},
            {"POST", "/v1/memory/import"},
            {"POST", "/v1/memory/list?project=threads"},
        };
        for (String[] r : requests) {
            var ex = dispatch("board-read", r[0], r[1]);
            assertThat(ex.status).as("board-read direct dispatch %s %s", r[0], r[1]).isEqualTo(403);
            assertThat(ex.bodyString()).as("%s %s", r[0], r[1]).contains("'board-read'");
        }
    }

    @Test
    void anAdmittedRequest_isNotRefused_itReachesTheRepository() throws Exception {
        // Control: the surface the credential has passes the guard and then meets the null repository (a 500), so the
        // 403s above come from the guard and not from some other refusal the handler would give anyway.
        for (String uri : new String[] {"/v1/memory/list?project=threads", "/v1/memory/all?project=asks",
                                        "/v1/memory/get?project=threads&title=t"}) {
            var ex = dispatch("board-read", "GET", uri);
            assertThat(ex.status).as("admitted %s", uri).isEqualTo(500);
        }
    }

    @Test
    void aTenantPrincipal_isNotRefusedByTheBoardReadGuard() throws Exception {
        var ex = dispatch("tenant", "POST", "/v1/memory/put");
        assertThat(ex.status).as("a tenant write reaches the repository").isNotEqualTo(403);
    }
}
