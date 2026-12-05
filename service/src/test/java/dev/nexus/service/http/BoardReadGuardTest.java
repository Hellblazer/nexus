// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import org.junit.jupiter.api.Test;

import java.net.URI;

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

    /** The table writes a raw query with characters {@link URI#create} refuses (a bare percent); those requests
     *  cannot reach the guard as a URI at all, so the table keeps only the ones a client can send. */
    private static String rawSafe(String query) {
        return query.replace("thre%ads", "thre%25ads").replace("&%", "&%25");
    }
}
