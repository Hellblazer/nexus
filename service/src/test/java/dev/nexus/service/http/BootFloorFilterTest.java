// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.TestHttp;
import dev.nexus.service.datamove.BootFloor;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34): the route boundary of the boot floor. While the floor is closed every collection-scoped route answers 503
 * {@code boot_floor} (a typed refusal naming what is missing, with {@code Retry-After}), before its handler runs; the routes that name no collection keep
 * serving. Every path of {@code CollectionSelectors.ROUTES} (the census the route boundary already keeps equal to the router) must be refused, so a new
 * collection route cannot escape the floor.
 */
class BootFloorFilterTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private HttpServer server;
    private final HttpClient client = TestHttp.client();
    private final AtomicReference<BootFloor> floor = new AtomicReference<>();
    private final List<String> reached = new ArrayList<>();

    @BeforeEach
    void start() throws Exception {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var ctx = server.createContext("/", exchange -> {
            reached.add(exchange.getRequestURI().getPath());
            byte[] ok = "{\"ok\":true}".getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, ok.length);
            exchange.getResponseBody().write(ok);
            exchange.close();
        });
        ctx.getFilters().add(new BootFloorFilter(floor::get));
        server.start();
    }

    @AfterEach
    void stop() {
        server.stop(0);
    }

    private HttpResponse<String> call(String method, String path) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + server.getAddress().getPort() + path)
            .method(method, method.equals("GET") ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString("{}"));
        return client.send(b.build(), HttpResponse.BodyHandlers.ofString());
    }

    private static BootFloor closed(String... missing) {
        return () -> BootFloor.State.refused(List.of(missing));
    }

    @Test
    void aClosedFloorRefusesEveryCollectionRouteOfTheCensus_beforeTheHandler() throws Exception {
        floor.set(closed("gate3_latch", "name_key_drop_move"));
        int examined = 0;
        for (String path : CollectionSelectors.ROUTES.keySet()) {
            var r = call(CollectionSelectors.ROUTES.get(path).where() == CollectionSelectors.Where.QUERY ? "GET" : "POST", path);
            assertThat(r.statusCode()).as("%s while the floor is closed", path).isEqualTo(503);
            assertThat(r.headers().firstValue("Retry-After")).as("%s names when to ask again", path).isPresent();
            JsonNode body = MAPPER.readTree(r.body());
            assertThat(body.path("reason").asText()).as(path).isEqualTo("boot_floor");
            assertThat(body.path("missing").toString()).as(path).isEqualTo("[\"gate3_latch\",\"name_key_drop_move\"]");
            examined++;
        }
        assertThat(examined).as("non-vacuity: the census is not empty").isGreaterThan(50);
        assertThat(reached).as("no handler ran").isEmpty();
    }

    @Test
    void aClosedFloorRefusesTheRoutesThatReadCollectionTablesWithoutNamingOne() throws Exception {
        floor.set(closed("readiness_unreadable"));
        for (String path : List.of("/v1/catalog/search", "/v1/catalog/documents/list", "/v1/vectors/count", "/v1/taxonomy/topics/list",
                "/v1/telemetry/relevance/query", "/v1/telemetry/search/stats", "/v1/telemetry/hook_failures/list", "/v1/chash/lookup",
                "/v1/tenant/export/begin")) {
            assertThat(call("POST", path).statusCode()).as(path).isEqualTo(503);
        }
        assertThat(reached).isEmpty();
    }

    /** The telemetry import routes write relevance_log and search_telemetry, both stamp-move driving tables (RDR-229 P4.0 fix round r2). */
    @Test
    void aClosedFloorRefusesTheTelemetryImportRoutes_whichWriteStampMoveTables() throws Exception {
        floor.set(closed("gate3_latch"));
        for (String path : List.of("/v1/telemetry/import", "/v1/telemetry/import_batch")) {
            assertThat(call("POST", path).statusCode()).as("%s while the floor is closed", path).isEqualTo(503);
        }
        assertThat(reached).as("no handler ran").isEmpty();
        floor.set(() -> BootFloor.State.HELD);
        assertThat(call("POST", "/v1/telemetry/import").statusCode()).as("served once the floor holds").isEqualTo(200);
    }

    /**
     * The table of stamp-move driving tables ({@code p31-checks.tsv}) against the refused prefixes. The route table cannot be turned into this by
     * code: a handler reaches its tables through repositories, so no list of route to table exists to read. What can be held is the audited map below
     * (the route family of the repository that writes each table, and the exact telemetry routes, read from the handlers), checked two ways: every table of the tsv has an entry, so a table added to the
     * tsv without its writer audited fails here, and every route named is behind the floor.
     */
    @Test
    void everyStampMoveDrivingTableHasAnAuditedWriterRoute_behindTheFloor() throws Exception {
        Map<String, List<String>> writers = Map.ofEntries(
            Map.entry("catalog_collections", List.of("/v1/catalog")),
            Map.entry("catalog_documents", List.of("/v1/catalog")),
            Map.entry("catalog_document_chunks", List.of("/v1/catalog")),
            Map.entry("chunks", List.of("/v1/vectors")),
            Map.entry("chunk_orphaned_at", List.of("/v1/vectors")),
            Map.entry("taxonomy_centroids", List.of("/v1/taxonomy")),
            Map.entry("taxonomy_meta", List.of("/v1/taxonomy")),
            Map.entry("topics", List.of("/v1/taxonomy")),
            Map.entry("topic_assignments", List.of("/v1/taxonomy")),
            Map.entry("document_aspects", List.of("/v1/aspects")),
            Map.entry("document_highlights", List.of("/v1/aspects")),
            Map.entry("aspect_extraction_queue", List.of("/v1/aspects")),
            Map.entry("chash_remap", List.of("/v1/remap")),
            Map.entry("pdf_pipeline", List.of("/v1/pipeline")),
            Map.entry("reembed_jobs", List.of("/v1/vectors/reembed")),
            Map.entry("gc_audit", List.of("/v1/vectors")),
            Map.entry("canary_query_ring", List.of("/v1/vectors")),
            Map.entry("hook_failures", List.of("/v1/telemetry/hook_failures/record")),
            Map.entry("relevance_log", List.of("/v1/telemetry/relevance/log", "/v1/telemetry/import", "/v1/telemetry/import_batch")),
            Map.entry("search_telemetry", List.of("/v1/telemetry/search/batch", "/v1/telemetry/import", "/v1/telemetry/import_batch")));
        List<String> tables;
        try (var in = BootFloorFilterTest.class.getClassLoader().getResourceAsStream("db/rdr229/p31-checks.tsv")) {
            tables = new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).lines()
                .filter(l -> !l.isBlank() && !l.startsWith("#")).map(l -> l.split("\t")[0]).filter(t -> !t.equals("table")).distinct().toList();
        }
        assertThat(tables).as("non-vacuity: the tsv names its tables").hasSizeGreaterThan(15);
        assertThat(writers.keySet()).as("every stamp-move driving table has an audited writer route").containsAll(tables);
        writers.forEach((table, routes) -> routes.forEach(route ->
            assertThat(BootFloorFilter.scoped(route)).as("%s writes %s and must be behind the floor", route, table).isTrue()));
    }

    @Test
    void aClosedFloorKeepsServingTheRoutesThatNameNoCollection() throws Exception {
        floor.set(closed("gate3_latch"));
        List<String> served = List.of("/health", "/livez", "/version", "/v1/status", "/v1/_whoami", "/v1/tuples/out", "/v1/memory/get",
            "/v1/plans/list", "/v1/t1/put", "/v1/telemetry/tier_writes/record", "/v1/telemetry/agent_dispatches/list",
            "/v1/catalog/rdr229_completion_counts", "/v1/admin/chunks-leaves", "/v1/admin/storage", "/v1/requests/abc",
            "/v1/schema/chash-conformance");
        for (String path : served) {
            assertThat(call("GET", path).statusCode()).as("%s keeps serving", path).isEqualTo(200);
        }
        assertThat(reached).containsExactlyElementsOf(served);
    }

    @Test
    void aHeldFloorAndAnEngineWithNoFloorServeEverything() throws Exception {
        floor.set(() -> BootFloor.State.HELD);
        assertThat(call("GET", "/v1/catalog/collections/list").statusCode()).isEqualTo(200);
        floor.set(null);
        assertThat(call("GET", "/v1/catalog/collections/list").statusCode()).as("no floor bound: a test engine, never Main").isEqualTo(200);
    }

    @Test
    void theFloorLiftsInTheRunningProcess_theSameRouteAnswersAfterItHolds() throws Exception {
        floor.set(closed("name_key_drop_move"));
        assertThat(call("GET", "/v1/catalog/collections/list").statusCode()).isEqualTo(503);
        floor.set(() -> BootFloor.State.HELD);
        assertThat(call("GET", "/v1/catalog/collections/list").statusCode()).isEqualTo(200);
    }
}
