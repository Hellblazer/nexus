// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.Rdr229P40bRoutes.Facts;
import dev.nexus.service.Rdr229P40bRoutes.NotRead;
import dev.nexus.service.Rdr229P40bRoutes.Prefix;
import dev.nexus.service.Rdr229P40bRoutes.Read;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.P41Step5Support;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.datamove.RenameReadiness;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.TokenStore;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 Phase R item (c) (nexus-p2m1x.35; Sam's choice 1 on ask rdr229-p41-route-census, 2026-12-14, local, no cloud): the engine's HTTP routes, called on a store migrated
 * past the drop (post5), the store {@link P41Step5Support#bootRealPost2} then {@link P41Step5Support#migrate} leaves: the stamped pre-drop store, the drop move's real
 * {@code on_complete}, the POST2 shape, then the real Liquibase tree applying step 4 and step 5. The rows a test seeds on the pre-drop store go through all of that, so the engine
 * answers over the data an install holds after the drop, not over empty tables.
 *
 * <p><b>The routes.</b> {@link Rdr229P40bRoutes#router()}: every {@code createContext} of the engine's sources and every {@code case} and {@code op.equals} route of its handler, read
 * from the sources and not from a list. A read route is any verb that reads: Sam's "call each read route once" covers the READ POST rows and the export flow as much as the GET rows. Each enumerated path lands in exactly one of five classes, and the test fails on a path that lands in none:
 * <ul>
 *   <li><b>GET called</b>: a GET row of {@code rdr229/p40b-routes.tsv} (the request, with its placeholders filled from the seeded rows, is the table's); each row is called once.</li>
 *   <li><b>POST called</b>: a READ POST row of the table, with its body filled from the seeded rows; and the tenant export, the one FLOW row, driven here as Stage B drives it (open a session,
 *       read the first page of each table, close it).</li>
 *   <li><b>GET probed</b>: a path the table classifies only as a family that reads no table of the drop list (T2 memory, plans, scratch, tuples, identity, group, the probes, the
 *       token admin): the table does not say which verb a path takes, so it is called with a bare GET, and a 405 moves it to the non-GET class.</li>
 *   <li><b>Not a read, listed and not called</b>: a write the table names as one, and a probed path that answered 405.</li>
 *   <li><b>Skipped, with the table's reason</b>: a route the table says answers 503 on this engine (no local embedder, no leaf sweep).</li>
 * </ul>
 *
 * <p><b>What fails it.</b> A call that answers 5xx; a GET, POST or flow row that answers otherwise than the control of the Stage B gate recorded, or whose answer lacks the text the table's check names; a body, or a line of the PostgreSQL server log after the first call, that names SQLSTATE 42703 (undefined column) or 42883
 * (undefined function) or says a column or function does not exist; a path that no class takes; and the floors below (measured on the first run, chas lab-m, 2026-12-14; see {@link #ENUMERATED_FLOOR}).
 * A route that fails at post5 is a P4.1 finding, never a reason to weaken this test.
 *
 * <p>The engine is {@link NexusService} over the store as {@code Rdr229RenameEngine} builds it (a vector repository with a fake 384-wide embedder behind {@code /v1/vectors}, the
 * tuple space bound, gate 3 latched, no boot floor), without the data-move worker and the completion check: the subject is the SQL of the routes, not the boot. {@code Rdr229P40StageBReadGateIntegrationTest}
 * calls the same rows at POST2 and POST5 over the fixture's shape, and compares each answer with the control's; this test calls them on the store the real changelogs leave.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41PostDropRouteCensusIntegrationTest {

    /** The tenant and owner of the Stage B gate's world, so the literals of {@code p40b-routes.tsv} ({@code owner_id=p40bgate}) name rows this store holds. */
    private static final String TENANT = "p40bgate";
    private static final String LIVE = "knowledge__p40bgate__minilm-l6-v2-384__v2";
    private static final String TOMB = "knowledge__p40bgate__minilm-l6-v2-384__v1";
    private static final String ROOT = "tok-root-p41-census-0123456789abcdefghijklm";
    private static final String TENANT_TOKEN = "tok-p40bgate-0-0123456789abcdefghijklmnopqrstuv";

    /** The first run (chas lab-m, 2026-12-14) measured the counts the floors are set from; a lower floor is Sam's call (the class javadoc names the owner and the incident). */
    /** Measured 387 enumerated, 121 GET rows, 138 GET paths (117 rows' and 21 bare probes'), 79 probed, 127 answering 2xx; with the POST rows and the export flow: 37 POST rows, 35 flow calls, 198 answering 2xx, 193 of 193 recorded rows as recorded. */
    static final int ENUMERATED_FLOOR = 380;
    static final int GET_ROWS_CALLED_FLOOR = 115;
    static final int GET_PATHS_CALLED_FLOOR = 130;
    static final int POST_ROWS_CALLED_FLOOR = 35;
    static final int EXPORT_FLOW_CALLS_FLOOR = 30;
    static final int PROBED_FLOOR = 70;
    static final int ANSWERED_2XX_FLOOR = 190;

    private static final Pattern SQLSTATE = Pattern.compile("\\b(42703|42883)\\b");
    private static final Pattern MISSING_NAME = Pattern.compile("(?i)(column|function)\\b[^\\n]{0,160}does not exist");

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private NexusService service;
    private final HttpClient http = TestHttp.client();
    private Facts facts;

    @BeforeAll
    void reachPost5AndServe() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            P41Step5Support.bootRealPost2(su, this::seedOnThePreDropStore);
            P41Step5Support.migrate(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            // the shape, asserted: every column of the POST5 drop list is gone, and the rows the seed wrote came through the drop
            int gone = 0;
            for (var c : Rdr229PostDropSchemaFixture.droppedBy(Shape.POST5)) {
                if (!PgCatalogProbes.tableExists(ctx, "nexus", c.table())) continue;   // aspect_extraction_queue is absent on the fixture
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", c.table(), c.column())).as("post5: %s.%s is dropped", c.table(), c.column()).isFalse();
                gone++;
            }
            assertThat(gone).as("non-vacuity: the dropped columns this check read").isGreaterThanOrEqualTo(17);
            assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT))).as("the seeded chunks survived the drop").isEqualTo(4);
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);   // an engine that reached step 5 has latched gate 3
            PgContainerHelper.seedServiceToken(ctx, ROOT, TenantConstants.DEFAULT_TENANT, TokenStore.ROOT_TOKEN_LABEL, TokenStore.SCOPE_ROOT, null, null);
            PgContainerHelper.seedServiceToken(ctx, TENANT_TOKEN, TENANT, "label-" + TENANT);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(14);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        var vectors = new dev.nexus.service.vectors.PgVectorRepository(new TenantScope(ds), new PgVectorRepositoryContractTest.FakeEmbedder(384),
            new PgVectorRepositoryContractTest.FakeEmbedder(384), () -> true);
        var templates = dev.nexus.service.tuples.TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L);
        service = new NexusService(0, ROOT, ds, null, vectors, null, null, templates, null, System::getenv,
            () -> dev.nexus.service.db.PgSession.startupPciSettings().enabled(), null, null, () -> true, RenameReadiness.ready());
        service.start();
        // the tenant's first catalog request runs its ghost sweep (RDR-204), which deletes a registry row that holds nothing: it runs here, before the empty tombstone is registered
        assertThat(call("GET", "/v1/_whoami", TENANT_TOKEN, null).statusCode()).isEqualTo(200);
        assertThat(call("GET", "/v1/catalog/stats", TENANT_TOKEN, null).statusCode()).isEqualTo(200);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            long liveId = CollectionIds.require(ctx, TENANT, LIVE);
            // the retired label, by id alone (the registry's text successor column is gone at post5): the live-tuple UNIQUE takes it because it is retired as it is inserted
            long tombId = ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, TOMB)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "p40bgate")
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "minilm-l6-v2-384").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, liveId)
                .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId();
            facts = Rdr229P40bRoutes.facts(su, new Rdr229LatchedStore.World(TENANT, LIVE, liveId, TOMB, tombId));
        }
    }

    /** The world {@code Rdr229LatchedStore#seedWorld} seeds, minus the tombstone (registered after the ghost sweep, by id), written on the stamped pre-drop store. */
    private void seedOnThePreDropStore(Connection su) throws Exception {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        PgContainerHelper.seedServiceToken(ctx, TENANT_TOKEN, TENANT, "label-" + TENANT);
        PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
        Rdr229RenameSeeds.full(ctx, TENANT, LIVE);
        long liveId = CollectionIds.require(ctx, TENANT, LIVE);
        byte[] orphan = ctx.select(CHUNKS.CHASH).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION.eq(LIVE))
            .andNotExists(ctx.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(CHUNKS.TENANT_ID)).and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(CHUNKS.CHASH)))
            .limit(1).fetchOne(CHUNKS.CHASH);
        assertThat(orphan).as("the seed holds a chunk without a manifest row to orphan").isNotNull();
        ctx.insertInto(CHUNK_ORPHANED_AT, CHUNK_ORPHANED_AT.TENANT_ID, CHUNK_ORPHANED_AT.COLLECTION, CHUNK_ORPHANED_AT.CHASH,
                CHUNK_ORPHANED_AT.ORPHANED_AT, CHUNK_ORPHANED_AT.EMBEDDING_MODEL, CHUNK_ORPHANED_AT.COLLECTION_ID)
            .values(TENANT, LIVE, orphan, OffsetDateTime.now(), PgContainerHelper.collectionModel(ctx, TENANT, LIVE), liveId)
            .execute();
    }

    @AfterAll
    void stop() {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    private HttpResponse<String> call(String method, String path, String token, String body) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + path).method(method,
            body == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(body));
        if (body != null) b.header("Content-Type", "application/json");
        if (token != null) b.header("Authorization", "Bearer " + token);
        return http.send(b.build(), HttpResponse.BodyHandlers.ofString());
    }

    /** One call of the census: the class it fell in, what was asked and what came back. */
    private record Called(String label, String how, int status, String body, int recorded) {
        String brief() {
            String b = body.length() > 240 ? body.substring(0, 240) + "..." : body;
            return label + " -> " + status + " " + b.replace('\n', ' ');
        }
    }

    @Test
    void everyRouteTheRouterDispatchesAnswersWithoutA5xxOrAMissingNameAtPost5() throws Exception {
        Rdr229P40bRoutes.Router router = Rdr229P40bRoutes.router();
        Set<String> enumerated = router.paths();
        Rdr229P40bRoutes.Table table = Rdr229P40bRoutes.table();

        Map<String, List<Read>> getRows = new TreeMap<>();
        List<Read> postRows = new ArrayList<>();
        List<Read> flowRows = new ArrayList<>();
        for (Read r : table.reads()) {
            switch (r.method()) {
                case "GET" -> getRows.computeIfAbsent(r.path(), k -> new ArrayList<>()).add(r);
                case "POST" -> postRows.add(r);
                case "FLOW" -> flowRows.add(r);
                default -> throw new IllegalStateException("a READ row of an unknown method: " + r.label());
            }
        }
        Set<String> readByPostOrFlow = new TreeSet<>();
        postRows.forEach(r -> readByPostOrFlow.add(r.path()));
        flowRows.forEach(r -> readByPostOrFlow.add(r.path()));
        assertThat(flowRows.stream().map(Read::path)).as("the one multi-step read the census drives by name").containsExactly("/v1/tenant/export");
        Map<String, NotRead> notReads = new TreeMap<>();
        table.notReads().forEach(n -> notReads.put(n.path(), n));

        Set<String> probed = new TreeSet<>();
        Map<String, String> nonGet = new TreeMap<>();
        Map<String, String> skipped = new TreeMap<>();
        List<String> unclassified = new ArrayList<>();
        for (String path : enumerated) {
            NotRead n = notReads.get(path);
            Prefix family = table.prefixes().stream().filter(p -> path.equals(p.prefix()) || path.startsWith(p.prefix() + "/")).findFirst().orElse(null);
            if (getRows.containsKey(path) || readByPostOrFlow.contains(path)) {
                continue;   // called: by GET, by POST, or by the export flow
            } else if (n != null && n.category().equals("gap")) {
                skipped.put(path, n.reason());
            } else if (n != null && (n.category().equals("write") || n.reason().toLowerCase().contains("write") || n.reason().toLowerCase().contains("a write"))) {
                nonGet.put(path, "a write: " + n.reason());
            } else if (n != null) {
                probed.add(path);   // admin or direct, and not a write: a read the table does not give a request for
            } else if (family != null) {
                if (family.category().equals("write") || family.reason().toLowerCase().contains("write")) {
                    nonGet.put(path, "a write family: " + family.reason());
                } else {
                    probed.add(path);
                }
            } else {
                unclassified.add(path);
            }
        }
        assertThat(unclassified).as("every dispatched path is a GET row, a POST or flow read, a named write, a skip with a reason, or in a family of the table").isEmpty();

        PgContainerHelper.serverLog(pg);   // warm the reader; the offset below is taken after it
        int logOffset = PgContainerHelper.serverLog(pg).length();
        List<Called> called = new ArrayList<>();
        for (var e : getRows.entrySet()) {
            for (Read row : e.getValue()) {
                String request = facts.expand(row.request());
                String token = row.path().startsWith("/v1/admin/") ? ROOT : TENANT_TOKEN;
                HttpResponse<String> r = call("GET", row.path() + (request.isEmpty() ? "" : "?" + request), token, null);
                called.add(new Called("GET " + row.path() + (request.isEmpty() ? "" : "?" + abbreviate(request)), "row", r.statusCode(), r.body(), row.expect()));
            }
        }
        int getRowsCalled = called.size();
        List<String> lacking = new ArrayList<>();
        for (Read row : postRows) {
            String request = facts.expand(row.request());
            HttpResponse<String> r = call("POST", row.path(), TENANT_TOKEN, request);
            called.add(new Called("POST " + row.path() + " " + abbreviate(request), "post", r.statusCode(), r.body(), row.expect()));
            if (row.check().startsWith("has:") && !r.body().contains(facts.expand(row.check().substring(4)))) {
                lacking.add("POST " + row.path() + " lacks \"" + facts.expand(row.check().substring(4)) + "\": " + called.get(called.size() - 1).brief());
            }
        }
        int postRowsCalled = postRows.size();
        called.addAll(exportFlow());
        int flowCalls = called.size() - getRowsCalled - postRowsCalled;
        List<Called> probes = new ArrayList<>();
        for (String path : probed) {
            String token = path.startsWith("/v1/admin/") || path.startsWith("/v1/tenants") || path.startsWith("/v1/service-tokens") ? ROOT : TENANT_TOKEN;
            HttpResponse<String> r = call("GET", path, token, null);
            if (r.statusCode() == 405) {
                nonGet.put(path, "answered 405 to a bare GET");
            } else {
                probes.add(new Called("GET " + path, "probe", r.statusCode(), r.body(), -1));
            }
        }
        called.addAll(probes);
        String log = PgContainerHelper.serverLog(pg);
        List<String> missingNames = Rdr229P40bRoutes.missingNameErrors(log, logOffset);

        List<String> fivexx = called.stream().filter(c -> c.status() >= 500).map(Called::brief).toList();
        List<String> named = called.stream().filter(c -> SQLSTATE.matcher(c.body()).find() || MISSING_NAME.matcher(c.body()).find()).map(Called::brief).toList();
        long ok2xx = called.stream().filter(c -> c.status() >= 200 && c.status() < 300).count();
        long asRecorded = called.stream().filter(c -> c.recorded() == c.status()).count();
        List<String> differs = called.stream().filter(c -> c.recorded() >= 0 && c.recorded() != c.status()).map(c -> c.brief() + " (the table records " + c.recorded() + ")").toList();
        Map<String, Integer> statuses = new TreeMap<>();
        called.forEach(c -> statuses.merge(String.valueOf(c.status()), 1, Integer::sum));
        Set<String> getPathsCalled = new TreeSet<>(getRows.keySet());
        probes.forEach(c -> getPathsCalled.add(c.label().substring(4)));
        Set<String> postPathsCalled = new TreeSet<>();
        postRows.forEach(r -> postPathsCalled.add(r.path()));

        System.err.printf("P41-ROUTE-CENSUS post5: enumerated=%d (contexts=%d factory_contexts=%d case_routes=%d) get_rows_called=%d get_paths_called=%d post_rows_called=%d post_paths_called=%d export_flow_calls=%d probed_bare=%d (of which 405 to non-GET=%d)"
                + " non_get_listed=%d skipped=%d answered_2xx=%d as_recorded=%d statuses=%s 5xx=%d body_names_missing=%d server_log_missing_names=%d%n",
            enumerated.size(), router.contexts(), router.factoryContexts(), router.caseRoutes(), getRowsCalled, getPathsCalled.size(), postRowsCalled, postPathsCalled.size(), flowCalls, probed.size(), probed.size() - probes.size(),
            nonGet.size(), skipped.size(), ok2xx, asRecorded, statuses, fivexx.size(), named.size(), missingNames.size());
        System.err.println("P41-ROUTE-CENSUS not GET or the read table drives by POST, listed and not called (" + nonGet.size() + "): " + Rdr229P40bRoutes.join(nonGet.entrySet().stream().map(e -> e.getKey() + "  [" + e.getValue() + "]").toList()));
        System.err.println("P41-ROUTE-CENSUS skipped (" + skipped.size() + "): " + Rdr229P40bRoutes.join(skipped.entrySet().stream().map(e -> e.getKey() + "  [" + e.getValue() + "]").toList()));
        System.err.println("P41-ROUTE-CENSUS probed bare, not 405 (" + probes.size() + "): " + Rdr229P40bRoutes.join(probes.stream().map(Called::brief).toList()));
        System.err.println("P41-ROUTE-CENSUS rows answering otherwise than the table records (" + differs.size() + "): " + Rdr229P40bRoutes.join(differs));

        assertThat(fivexx).as("routes answering 5xx at post5").isEmpty();
        assertThat(differs).as("rows of the table (GET, POST and the export flow) answering otherwise than the control of the Stage B gate recorded (the world of this store lines up with it)").isEmpty();
        assertThat(lacking).as("POST rows whose answer lacks the text the table's check names").isEmpty();
        assertThat(named).as("answers that name SQLSTATE 42703 or 42883, or a column or function that does not exist").isEmpty();
        assertThat(missingNames).as("lines of the PostgreSQL server log after the first call that say a column or function does not exist (42703, 42883)").isEmpty();
        assertThat(enumerated.size()).as("non-vacuity: routes enumerated from the router").isGreaterThanOrEqualTo(ENUMERATED_FLOOR);
        assertThat(getRowsCalled).as("non-vacuity: GET rows called").isGreaterThanOrEqualTo(GET_ROWS_CALLED_FLOOR);
        assertThat(getPathsCalled.size()).as("non-vacuity: distinct GET paths called (rows and bare probes)").isGreaterThanOrEqualTo(GET_PATHS_CALLED_FLOOR);
        assertThat(postRowsCalled).as("non-vacuity: POST read rows called").isGreaterThanOrEqualTo(POST_ROWS_CALLED_FLOOR);
        assertThat(flowCalls).as("non-vacuity: calls of the export flow (open, a page per table, close)").isGreaterThanOrEqualTo(EXPORT_FLOW_CALLS_FLOOR);
        assertThat(probed.size()).as("non-vacuity: paths probed with a bare GET").isGreaterThanOrEqualTo(PROBED_FLOOR);
        assertThat(ok2xx).as("non-vacuity: calls that answered 2xx (a world the seed does not reach answers 404 everywhere)").isGreaterThanOrEqualTo(ANSWERED_2XX_FLOOR);
    }

    /** The tenant export, a multi-step read: open a session, read the first page of each table it lists, close it. The page bodies are row bytes, so they are not kept. */
    private List<Called> exportFlow() throws Exception {
        List<Called> out = new ArrayList<>();
        HttpResponse<String> open = call("POST", "/v1/tenant/export", TENANT_TOKEN, "{}");
        out.add(new Called("POST /v1/tenant/export {}", "flow", open.statusCode(), open.body(), 200));
        if (open.statusCode() != 200) return out;
        var header = Rdr229P40bRoutes.MAPPER.readTree(open.body());
        String session = header.path("session_id").asText();
        try {
            for (var t : header.path("tables")) {
                String name = t.path("name").asText();
                HttpResponse<String> page = call("GET", "/v1/tenant/export/" + session + "/rows?table=" + Rdr229P40bRoutes.enc(name), TENANT_TOKEN, null);
                out.add(new Called("GET /v1/tenant/export/{session}/rows?table=" + name, "flow", page.statusCode(), "", 200));
            }
        } finally {
            HttpResponse<String> close = call("DELETE", "/v1/tenant/export/" + session, TENANT_TOKEN, null);
            out.add(new Called("DELETE /v1/tenant/export/{session}", "flow", close.statusCode(), close.body(), 200));
        }
        return out;
    }

    private static String abbreviate(String s) {
        return s.length() > 90 ? s.substring(0, 90) + "..." : s;
    }
}
