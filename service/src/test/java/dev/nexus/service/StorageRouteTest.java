// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.StorageReport;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.TokenStore;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.io.TempDir;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Random;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-6np86: {@code GET /v1/admin/storage} through the real {@link NexusService} and its {@code AuthFilter}, on a real
 * PostgreSQL, as {@code nexus_svc} (a NOINHERIT member of {@code pg_monitor}, as in production). The route is operator
 * only: no credential and an unknown one are 401, a tenant-bound token, a data token, a mint-locked token and a
 * mint-scoped one are refused (403), and only the root token reads, and a refusal names nothing.
 *
 * <p>The body's keys are pinned exactly (the client's doctor row and console panel rely on them). The sizes are checked
 * against a table the test makes the largest relation of the schema, so ordering and all three sizes are read, not just
 * present. WAL is read through {@code SET LOCAL ROLE pg_monitor}; a test pins that the role does not leak into the pooled
 * connection the next borrower gets. A database whose data directory is inside a container is the natural "not visible
 * to the engine" case; the visible case is the {@link StorageReport} test seam pointed at a real directory. The role
 * without {@code pg_monitor} is {@link StorageRouteWithoutMonitorTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class StorageRouteTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String ROOT = "tok-root-admin-storage-0123456789abcdef";
    private static final String TENANT_TOKEN = "tok-tenant-admin-storage-0123456789abcd";
    private static final String DATA_TOKEN = "tok-data-admin-storage-0123456789abcdefg";
    private static final String MINT_LOCKED_TOKEN = "tok-mintlocked-admin-storage-0123456789a";
    private static final String MINT_TOKEN = "tok-mint-admin-storage-0123456789abcdef";
    private static final String PROBE_TABLE = "storage_probe_big";
    private static final String PROBE_INDEX = "storage_probe_big_id_idx";
    private static final long SEED = 6086L;

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private NexusService service;
    private final HttpClient http = TestHttp.client();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.seedServiceToken(dsl, ROOT, TenantConstants.DEFAULT_TENANT, TokenStore.ROOT_TOKEN_LABEL,
                TokenStore.SCOPE_ROOT, null, null);
            PgContainerHelper.seedServiceToken(dsl, TENANT_TOKEN, "storage-tenant", "tenant-token");
            var later = java.time.OffsetDateTime.now().plusHours(1);
            PgContainerHelper.seedServiceToken(dsl, DATA_TOKEN, "storage-tenant", "data-token", TokenStore.SCOPE_DATA, later, null);
            PgContainerHelper.seedServiceToken(dsl, MINT_LOCKED_TOKEN, "storage-tenant", "mint-locked-token",
                TokenStore.SCOPE_MINT_LOCKED, null, null);
            PgContainerHelper.seedServiceToken(dsl, MINT_TOKEN, "storage-tenant", "mint-token",
                TokenStore.SCOPE_MINT, null, null);
            plantBigTable(dsl);
        }
        ds = pool(2);
        service = new NexusService(0, ROOT, ds);
        service.start();
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    private HikariDataSource pool(int size) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(size);
        cfg.setAutoCommit(true);
        return new HikariDataSource(cfg);
    }

    /** A table of about 3 MB of incompressible text with a btree on its id: the largest relation of a fresh product schema. */
    private static void plantBigTable(org.jooq.DSLContext dsl) {
        var table = DSL.table(DSL.name("nexus", PROBE_TABLE));
        var id = DSL.field(DSL.name("id"), SQLDataType.INTEGER);
        var payload = DSL.field(DSL.name("payload"), SQLDataType.VARCHAR);
        dsl.createTable(table).column(id).column(payload).execute();
        dsl.createIndex(PROBE_INDEX).on(table, id).execute();
        var random = new Random(SEED);
        String alphabet = "abcdefghijklmnopqrstuvwxyz0123456789";
        for (int batch = 0; batch < 15; batch++) {
            var insert = dsl.insertInto(table, id, payload);
            for (int i = 0; i < 100; i++) {
                var sb = new StringBuilder(2000);
                for (int c = 0; c < 2000; c++) sb.append(alphabet.charAt(random.nextInt(alphabet.length())));
                insert = insert.values(batch * 100 + i, sb.toString());
            }
            insert.execute();
        }
    }

    private HttpResponse<String> get(String bearer) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + dev.nexus.service.http.StorageHandler.PATH);
        if (bearer != null) b.header("Authorization", "Bearer " + bearer);
        return http.send(b.GET().build(), HttpResponse.BodyHandlers.ofString());
    }

    private JsonNode rootBody() throws Exception {
        var resp = get(ROOT);
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        return MAPPER.readTree(resp.body());
    }

    private static List<String> keys(JsonNode n) {
        var out = new ArrayList<String>();
        n.fieldNames().forEachRemaining(out::add);
        return out;
    }

    // ── authorization ────────────────────────────────────────────────────────

    @Test
    void noCredentialAndAnUnknownOneAre401() throws Exception {
        assertThat(get(null).statusCode()).isEqualTo(401);
        assertThat(get("tok-never-minted-0123456789abcdef0123").statusCode()).isEqualTo(401);
    }

    @Test
    void aTenantTokenAndADataTokenAre403_andARefusalNamesNothing() throws Exception {
        for (String token : List.of(TENANT_TOKEN, DATA_TOKEN)) {
            var r = get(token);
            assertThat(r.statusCode()).as(token).isEqualTo(403);
            assertThat(r.body()).contains("operator privilege required")
                .doesNotContain("databases").doesNotContain("relations").doesNotContain(PROBE_TABLE)
                .doesNotContain(pg.getDatabaseName());
        }
    }

    @Test
    void aMintLockedAndAMintScopedTokenAreRefused_beforeTheHandler() throws Exception {
        for (String token : List.of(MINT_LOCKED_TOKEN, MINT_TOKEN)) {
            var r = get(token);
            assertThat(r.statusCode()).as(token + " " + r.body()).isEqualTo(403);
            assertThat(r.body()).doesNotContain("databases").doesNotContain(PROBE_TABLE);
        }
    }

    @Test
    void aTenantTokenClaimingTheOperatorsTenantIsStillRefused() throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + dev.nexus.service.http.StorageHandler.PATH)
            .header("Authorization", "Bearer " + TENANT_TOKEN)
            .header("X-Nexus-Tenant", TenantConstants.DEFAULT_TENANT);
        var r = http.send(b.GET().build(), HttpResponse.BodyHandlers.ofString());
        assertThat(r.statusCode()).isEqualTo(403);
    }

    @Test
    void anyOtherMethodIs405() throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + dev.nexus.service.http.StorageHandler.PATH)
            .header("Authorization", "Bearer " + ROOT);
        var r = http.send(b.POST(java.net.http.HttpRequest.BodyPublishers.ofString("{}")).build(),
            HttpResponse.BodyHandlers.ofString());
        assertThat(r.statusCode()).isEqualTo(405);
    }

    // ── the body ─────────────────────────────────────────────────────────────

    @Test
    void theBodyCarriesExactlyTheDocumentedKeys() throws Exception {
        JsonNode body = rootBody();
        System.out.println("admin storage sample: " + body.toPrettyString());
        assertThat(keys(body)).containsExactly("read_at", "databases", "relations", "wal", "free_space");
        assertThat(body.path("read_at").asText()).matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z");

        JsonNode db = body.path("databases").get(0);
        assertThat(keys(db)).containsExactly("name", "size_bytes", "current");

        JsonNode relations = body.path("relations");
        assertThat(keys(relations)).containsExactly("available", "limit", "schemas", "rows");
        assertThat(keys(relations.path("rows").get(0)))
            .containsExactly("schema", "name", "kind", "table_bytes", "index_bytes", "total_bytes");

        JsonNode wal = body.path("wal");
        assertThat(wal.path("available").asBoolean()).as(wal.toString()).isTrue();
        assertThat(keys(wal)).containsExactly("available", "bytes", "segments");

        JsonNode free = body.path("free_space");
        assertThat(free.path("available").isBoolean()).isTrue();
        if (free.path("available").asBoolean()) {
            assertThat(keys(free)).containsExactly("available", "exact", "path", "total_bytes", "usable_bytes", "free_bytes");
        } else {
            assertThat(keys(free)).containsExactly("available", "reason", "path");
        }
    }

    @Test
    void theCurrentDatabaseIsListedOnceWithItsSize_andTemplatesAreNot() throws Exception {
        JsonNode dbs = rootBody().path("databases");
        var current = new ArrayList<JsonNode>();
        for (JsonNode d : dbs) {
            assertThat(d.path("name").asText()).doesNotStartWith("template");
            assertThat(d.path("size_bytes").asLong()).isPositive();
            if (d.path("current").asBoolean()) current.add(d);
        }
        assertThat(current).hasSize(1);
        assertThat(current.get(0).path("name").asText()).isEqualTo(pg.getDatabaseName());
        long previous = Long.MAX_VALUE;
        for (JsonNode d : dbs) {
            assertThat(d.path("size_bytes").asLong()).as("largest first").isLessThanOrEqualTo(previous);
            previous = d.path("size_bytes").asLong();
        }
    }

    @Test
    void theLargestRelationIsTheProbeTable_withTableIndexAndTotalSizesRead() throws Exception {
        JsonNode relations = rootBody().path("relations");
        assertThat(relations.path("available").asBoolean()).isTrue();
        assertThat(relations.path("limit").asInt()).isEqualTo(20);
        assertThat(relations.path("schemas")).extracting(JsonNode::asText).containsExactly("nexus", "t1");
        JsonNode rows = relations.path("rows");
        assertThat(rows.size()).isBetween(1, 20);

        JsonNode top = rows.get(0);
        assertThat(top.path("schema").asText()).isEqualTo("nexus");
        assertThat(top.path("name").asText()).isEqualTo(PROBE_TABLE);
        assertThat(top.path("kind").asText()).isEqualTo("table");
        assertThat(top.path("total_bytes").asLong()).as("3 MB of text is at least 1 MB on disk").isGreaterThan(1_000_000L);
        assertThat(top.path("table_bytes").asLong()).isPositive();
        assertThat(top.path("index_bytes").asLong()).as("the btree on id").isPositive();
        assertThat(top.path("total_bytes").asLong()).as("total includes heap and indexes")
            .isGreaterThanOrEqualTo(top.path("table_bytes").asLong() + top.path("index_bytes").asLong());

        // the figures are the server's own: the same functions on the same relation, read by the superuser
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            Field<Object> oid = DSL.field(DSL.name("c", "oid"));
            Long total = dsl.select(DSL.function(DSL.name("pg_catalog", "pg_total_relation_size"), SQLDataType.BIGINT, oid))
                .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .where(DSL.field(DSL.name("c", "relname"), SQLDataType.VARCHAR).eq(PROBE_TABLE))
                .fetchOne(0, Long.class);
            // autovacuum may add a free-space or visibility map page (8 KB each) between the two reads
            assertThat(top.path("total_bytes").asLong()).isBetween(total - 65_536L, total + 65_536L);
        }

        long previous = Long.MAX_VALUE;
        for (JsonNode r : rows) {
            assertThat(r.path("schema").asText()).isIn("nexus", "t1");
            assertThat(r.path("total_bytes").asLong()).as("largest first: " + r).isLessThanOrEqualTo(previous);
            previous = r.path("total_bytes").asLong();
        }
    }

    @Test
    void walIsReadThroughPgMonitor() throws Exception {
        JsonNode wal = rootBody().path("wal");
        assertThat(wal.path("available").asBoolean()).as(wal.toString()).isTrue();
        assertThat(wal.path("segments").asInt()).isPositive();
        assertThat(wal.path("bytes").asLong()).isPositive();
    }

    @Test
    void freeSpaceIsExactWhereTheDataDirectoryIsVisible_andUnavailableWithAReasonWhereItIsNot() throws Exception {
        String dataDirectory;
        try (Connection su = pg.createConnection("")) {
            dataDirectory = DSL.using(su, SQLDialect.POSTGRES)
                .fetchValue(DSL.function(DSL.name("pg_catalog", "current_setting"), String.class, DSL.val("data_directory")));
        }
        JsonNode free = rootBody().path("free_space");
        if (Files.exists(Path.of(dataDirectory))) {
            // an engine that shares the database host (the test runs on one): the FileStore's own figures
            assertThat(free.path("available").asBoolean()).as(free.toString()).isTrue();
            assertThat(free.path("exact").asBoolean()).isTrue();
            assertThat(free.path("total_bytes").asLong()).isPositive();
        } else {
            // the container's data directory is not on this host: not visible, said plainly, no figure invented
            assertThat(free.path("available").asBoolean()).as(free.toString()).isFalse();
            assertThat(free.path("reason").asText()).contains("not visible to the engine process");
            assertThat(free.path("path").asText()).isEqualTo(dataDirectory);
            assertThat(free.has("total_bytes")).isFalse();
            assertThat(free.has("free_bytes")).isFalse();
        }
    }

    // ── the reader: the visible-directory seam, and the role not leaking ─────────

    @Test
    void aVisibleDataDirectoryGivesTheFileStoresOwnFigures(@TempDir Path dir) throws Exception {
        try (HikariDataSource own = pool(2)) {
            var snapshot = new StorageReport(new TenantScope(own), real -> dir.toString()).read(TenantConstants.DEFAULT_TENANT);
            var free = snapshot.freeSpace();
            var store = Files.getFileStore(dir);
            assertThat(free.available()).as(free.toString()).isTrue();
            assertThat(free.path()).as("the database's own path, not the mapped one").isNotEqualTo(dir.toString());
            assertThat(free.totalBytes()).isEqualTo(store.getTotalSpace());
            assertThat(free.usableBytes()).isPositive().isLessThanOrEqualTo(free.totalBytes());
            assertThat(free.freeBytes()).isGreaterThanOrEqualTo(free.usableBytes());
        }
    }

    @Test
    void aDirectoryThatIsNotThereIsUnavailable_notAnEstimate(@TempDir Path dir) throws Exception {
        try (HikariDataSource own = pool(2)) {
            var snapshot = new StorageReport(new TenantScope(own), real -> dir.resolve("no-such-dir").toString())
                .read(TenantConstants.DEFAULT_TENANT);
            assertThat(snapshot.freeSpace().available()).isFalse();
            assertThat(snapshot.freeSpace().reason()).contains("not visible");
            assertThat(snapshot.freeSpace().totalBytes()).isNull();
        }
    }

    @Test
    void thePgMonitorRoleEndsWithItsTransaction_soItNeverReachesTheNextBorrower() throws Exception {
        try (HikariDataSource one = pool(1)) {
            var scope = new TenantScope(one);
            var snapshot = new StorageReport(scope).read(TenantConstants.DEFAULT_TENANT);
            assertThat(snapshot.wal().available()).as("the privileged read ran").isTrue();
            // a pool of one: the next borrow is the very connection the privileged reads used
            String user = scope.withTenant(TenantConstants.DEFAULT_TENANT,
                ctx -> ctx.fetchValue(DSL.currentUser()));
            assertThat(user).isEqualTo(PgContainerHelper.SVC_USERNAME);
        }
    }
}
