// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import java.util.Set;

/**
 * What a {@code board-read} credential may call (nexus-kp0xx): three GET routes of the memory handler, each for
 * one project, {@code threads} (the board) or {@code asks} (the answer records), given exactly once as a query
 * parameter. {@code nx ask list} reads both projects through {@code /v1/memory/all}; {@code nx ask show} reads one
 * answer record through {@code /v1/memory/get}; {@code /v1/memory/list} is the title summary of a project.
 *
 * <p>Everything else is refused, and the refusal is made on the parsed request, not on a substring of it:
 * <ul>
 *   <li>a method other than GET, a path other than the three (exact, after URL decoding);</li>
 *   <li>a missing, blank, repeated or other project: the memory handler reads the LAST of a repeated parameter and
 *       the key as decoded ({@code pr%6Fject}), so this parses the query the way the handler does and refuses a
 *       key given twice rather than guess which one the handler will see;</li>
 *   <li>{@code /get} by {@code id}: a row id names a row in any project, and the project parameter is then ignored
 *       by the handler;</li>
 *   <li>a parameter the route does not take. The handler ignores unknown keys, so a key outside the route's own
 *       set could only be a probe or a future route's parameter on an older reading of this guard.</li>
 * </ul>
 */
final class BoardReadGuard {

    static final String PATH_LIST = "/v1/memory/list";
    static final String PATH_GET = "/v1/memory/get";
    static final String PATH_ALL = "/v1/memory/all";

    /** The projects a board-read credential reads: the threads board and the ask answer records. */
    static final Set<String> PROJECTS = Set.of("threads", "asks");

    private static final Map<String, Set<String>> PARAMS_BY_PATH = Map.of(
        PATH_LIST, Set.of("project", "agent", "limit"),
        PATH_GET, Set.of("project", "title"),
        PATH_ALL, Set.of("project", "title_kinds"));

    /** The 403 body of a refused request: it names the scope, so a client can say why a write failed. */
    static final String REFUSAL_BODY = "{\"error\":\"forbidden: a 'board-read' credential is read-only: it may only GET "
        + "/v1/memory/list, /v1/memory/get and /v1/memory/all for the projects threads and asks\"}";

    private BoardReadGuard() {
    }

    /** True when a board-read bearer may make this request. */
    static boolean admits(String method, URI uri) {
        if (!"GET".equals(method)) {
            return false;
        }
        String path = uri.getPath();
        Set<String> allowed = path == null ? null : PARAMS_BY_PATH.get(path);
        if (allowed == null) {
            return false;
        }
        Map<String, String> params = parseOnce(uri.getRawQuery());
        if (params == null || !allowed.containsAll(params.keySet())) {
            return false;
        }
        String project = params.get("project");
        if (project == null || !PROJECTS.contains(project)) {   // Set.of(...).contains(null) throws
            return false;
        }
        // /get takes the title with the project; the id form is not on this route's list above, and a get with no
        // title is the handler's 400, not a read.
        return !PATH_GET.equals(path) || (params.get("title") != null && !params.get("title").isBlank());
    }

    /** True when a board-read bearer may POST this tuple route (no query string). */
    static boolean admitsTupleRoute(String method, URI uri) {
        return false;
    }

    /** What {@code AuthFilter} admits: the memory routes of {@link #admits} and the tuple routes. */
    static boolean admitsRequest(String method, URI uri) {
        return admits(method, uri);
    }

    /** True when the body of a {@code /rd} or {@code /wait} names only what a board-read bearer may read. */
    static boolean admitsTupleBody(String op, Map<String, Object> body) {
        return false;
    }

    /**
     * The query as the memory handler reads it (keys and values URL-decoded as UTF-8), or null when it cannot be
     * read the same way for sure: a key given more than once, or an escape that does not decode.
     */
    private static Map<String, String> parseOnce(String rawQuery) {
        Map<String, String> params = new HashMap<>();
        if (rawQuery == null || rawQuery.isBlank()) {
            return params;
        }
        try {
            for (String pair : rawQuery.split("&")) {
                int eq = pair.indexOf('=');
                String key = URLDecoder.decode(eq < 0 ? pair : pair.substring(0, eq), StandardCharsets.UTF_8);
                String value = eq < 0 ? "" : URLDecoder.decode(pair.substring(eq + 1), StandardCharsets.UTF_8);
                if (params.put(key, value) != null) {
                    return null;
                }
            }
        } catch (IllegalArgumentException malformedEscape) {
            return null;
        }
        return params;
    }
}
