// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.sun.net.httpserver.Filter;
import com.sun.net.httpserver.HttpExchange;
import dev.nexus.service.datamove.BootFloor;

import java.io.IOException;
import java.util.List;
import java.util.function.Supplier;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34): the route boundary of the boot floor ({@link BootFloor}). While the floor is closed, a request to a
 * collection-scoped route is answered 503 {@code boot_floor}, with {@code Retry-After}, before its handler runs; the body names what the floor waits
 * for and no collection or tenant. Every other route keeps serving (status, version, health, the tuple space, T2 memory and plans, the operator
 * observability routes, and the completion counts a doctor reads while the floor waits).
 *
 * <p><b>Why a filter at the route boundary and not a typed database error.</b> The refusal must come before any handler reads a collection table by
 * name or by id, and the engine has hundreds of such reads behind about a hundred routes; a refusal inside the repositories would have to be threaded
 * through each, and a read it missed would serve. One filter in the one filter list every authenticated context takes cannot miss a route that is
 * under a refused prefix. {@link CollectionSelectorFilter} is not that place: it acts only on the routes that name a collection in the request
 * ({@code CollectionSelectors.ROUTES}), and a route that reads collection tables without naming one ({@code /v1/catalog/search},
 * {@code /v1/tenant/export}) is as much behind the floor.
 *
 * <p><b>Which routes.</b> {@link #REFUSED_PREFIXES} lists the route families that read or write the collection-keyed tables, by path prefix on a
 * path-segment boundary; {@link #SERVING} lists the routes under a refused prefix that name no collection and stay up. A new route under a refused
 * prefix is behind the floor without anyone listing it, which is the safe direction; a route family added outside them serves, and
 * {@code BootFloorFilterTest} holds every path of {@code CollectionSelectors.ROUTES} under a prefix, so a collection route the census learns cannot
 * escape. An engine with no floor bound (a test engine; {@code Main} binds one before the listener starts, pinned by
 * {@code MainBootFloorWiringTest}) serves everything.
 */
public final class BootFloorFilter extends Filter {

    /** The route families that read or write collection-keyed tables. A prefix matches the path itself or the path followed by {@code /}. */
    static final List<String> REFUSED_PREFIXES = List.of(
        "/v1/vectors", "/v1/catalog", "/v1/taxonomy", "/v1/aspects", "/v1/chash", "/v1/remap", "/v1/pipeline",
        "/v1/telemetry/relevance", "/v1/telemetry/search", "/v1/telemetry/rename_collection", "/v1/telemetry/hook_failures",
        "/v1/telemetry/import", "/v1/telemetry/import_batch",
        "/v1/admin/chunk-keys", "/v1/tenant");

    /** The routes under a refused prefix that name no collection and are read while the floor waits. */
    static final List<String> SERVING = List.of("/v1/catalog/rdr229_completion_counts");

    private final Supplier<BootFloor> floor;

    /** @param floor read per request; null, or a supplier that returns null, binds no floor (everything serves) */
    public BootFloorFilter(Supplier<BootFloor> floor) {
        this.floor = floor;
    }

    @Override
    public String description() {
        return "refuses the collection-scoped routes with 503 boot_floor until the engine's boot floor holds";
    }

    /** Whether {@code path} is behind the floor. */
    static boolean scoped(String path) {
        return under(path, REFUSED_PREFIXES) && !under(path, SERVING);
    }

    private static boolean under(String path, List<String> prefixes) {
        for (String p : prefixes) {
            if (path.equals(p) || path.startsWith(p + "/")) {
                return true;
            }
        }
        return false;
    }

    @Override
    public void doFilter(HttpExchange exchange, Chain chain) throws IOException {
        BootFloor bound = floor.get();
        if (bound != null && scoped(exchange.getRequestURI().getPath())) {
            BootFloor.State state = bound.state();
            if (!state.held()) {
                exchange.getResponseHeaders().set("Retry-After", Integer.toString(BootFloor.RETRY_AFTER_SECONDS));
                HttpUtil.send(exchange, 503, state.refusalBody());
                return;
            }
        }
        chain.doFilter(exchange);
    }
}
