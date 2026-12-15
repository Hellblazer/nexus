// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

/**
 * What a {@code board-read} credential may call (nexus-kp0xx): three GET routes of the memory handler (and, since
 * RDR-264 Step 5, two tuple routes: see the last paragraph), each memory route for one project, {@code threads} (the board) or {@code asks} (the answer records), given exactly once as a query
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
 *
 * <p>RDR-264 Step 5 adds the two tuple routes {@code POST /v1/tuples/rd} and {@code /wait}, for the subspaces of
 * {@link #ADMITTED_SUBSPACES} only: the two notice subspaces and, since RDR-265 Step 3, {@code session/state}. The
 * route is judged by {@link #admitsRequest} (what {@code AuthFilter} calls) and the body by {@link #admitsTupleBody}
 * ({@code TupleHandler}, which reads it); {@link #admits} stays the memory routes' predicate, so
 * {@code MemoryHandler}'s own re-check is not widened.
 */
final class BoardReadGuard {

    static final String PATH_LIST = "/v1/memory/list";
    static final String PATH_GET = "/v1/memory/get";
    static final String PATH_ALL = "/v1/memory/all";

    /** The projects a board-read credential reads: the threads board and the ask answer records. */
    static final Set<String> PROJECTS = Set.of("threads", "asks");

    /** RDR-264 Step 5: the two tuple routes a board-read bearer may POST, with no query string. */
    static final String PATH_RD = "/v1/tuples/rd";
    static final String PATH_WAIT = "/v1/tuples/wait";
    private static final Set<String> TUPLE_ROUTES = Set.of(PATH_RD, PATH_WAIT);

    /** The subspace of the session states (RDR-265 Step 3): one row per Claude session, read by the board panel. */
    static final String SESSION_STATE_SUBSPACE = "session/state";

    /**
     * RDR-264 Step 5, widened by RDR-265 Step 3: the subspaces a board-read bearer may {@code rd} and {@code wait} on, each with
     * the key rule of its {@code keys_pattern}. A subspace is matched by string equality, never by template resolution. A
     * notice subspace carries the value of the {@code project} key its notices carry, and its {@code keys_pattern} may only be
     * absent, {@code null}, {@code {}} (all three mean no filter) or exactly {@code {"project": <that value>}}. An empty
     * rule (the {@code session/state} row) means the {@code keys_pattern} is not judged: a tenant's own session rows are all
     * the bearer can reach, whatever it filters on. This map is the one place the admitted set changes: one more row, not
     * another comparison.
     */
    private static final Map<String, Optional<String>> ADMITTED_SUBSPACES = Map.of(
        "notice/memory/threads", Optional.of("threads"),
        "notice/memory/asks", Optional.of("asks"),
        SESSION_STATE_SUBSPACE, Optional.empty());

    /** The subspaces a board-read bearer may {@code rd} and {@code wait} on. */
    static Set<String> admittedSubspaces() {
        return ADMITTED_SUBSPACES.keySet();
    }

    private static final Map<String, Set<String>> PARAMS_BY_PATH = Map.of(
        PATH_LIST, Set.of("project", "agent", "limit"),
        PATH_GET, Set.of("project", "title"),
        PATH_ALL, Set.of("project", "title_kinds"));

    /** The 403 body of a refused request: it names the scope, so a client can say why a write failed. */
    static final String REFUSAL_BODY = "{\"error\":\"forbidden: a 'board-read' credential is read-only: it may only GET "
        + "/v1/memory/list, /v1/memory/get and /v1/memory/all for the projects threads and asks, and POST "
        + "/v1/tuples/rd and /v1/tuples/wait on the subspaces notice/memory/threads, notice/memory/asks and session/state\"}";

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

    /** True when a board-read bearer may POST this tuple route: {@code /rd} or {@code /wait}, with no query string. */
    static boolean admitsTupleRoute(String method, URI uri) {
        String path = uri.getPath();
        return "POST".equals(method) && uri.getRawQuery() == null && path != null && TUPLE_ROUTES.contains(path);
    }

    /** What {@code AuthFilter} admits: the memory routes of {@link #admits} (which {@code MemoryHandler} also uses, and
     *  which stays memory only) and the two tuple routes. */
    static boolean admitsRequest(String method, URI uri) {
        return admits(method, uri) || admitsTupleRoute(method, uri);
    }

    /**
     * True when the body of {@code op} ({@code "/rd"} or {@code "/wait"}) names only what a board-read bearer may read: for
     * {@code /rd} the body's own subspace, for {@code /wait} every spec in {@code subspaces} (at least one), each under
     * {@link #admitsSubspaceAndPattern}, and no spec carrying an {@code announce} key (announce mode writes delivery rows, which
     * a read-only credential must not do; the raw key is judged, so {@code "announce": null} counts). {@code timeout_s} is the
     * repository's own check and is not judged here.
     */
    static boolean admitsTupleBody(String op, Map<String, Object> body) {
        if ("/rd".equals(op)) {
            return admitsSubspaceAndPattern(body);
        }
        if (!"/wait".equals(op) || !(body.get("subspaces") instanceof List<?> specs) || specs.isEmpty()) {
            return false;
        }
        for (Object spec : specs) {
            if (!(spec instanceof Map<?, ?> m) || m.containsKey("announce") || !admitsSubspaceAndPattern(m)) {
                return false;
            }
        }
        return true;
    }

    private static boolean admitsSubspaceAndPattern(Map<?, ?> spec) {
        if (!(spec.get("subspace") instanceof String subspace)) {
            return false;
        }
        Optional<String> projectRule = ADMITTED_SUBSPACES.get(subspace);
        if (projectRule == null) {
            return false;
        }
        if (projectRule.isEmpty()) {
            return true;
        }
        String project = projectRule.get();
        Object pattern = spec.get("keys_pattern");
        // Absent, null and {} all mean "no filter" to the repository, so they are admitted alike; a pattern with keys must be
        // exactly {"project": <this subspace's project>}.
        return pattern == null
            || (pattern instanceof Map<?, ?> m && (m.isEmpty() || (m.size() == 1 && project.equals(m.get("project")))));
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
