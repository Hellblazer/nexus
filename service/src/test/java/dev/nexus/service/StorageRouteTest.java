// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantConstants;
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
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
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
 * connection the next borrower gets. Free space follows {@code NX_PG_DATA_DIR} and nothing else (the disk preflight's
 * contract): one engine is started with it at a temp directory, one with it unset, and each is asserted unconditionally,
 * on whatever host the test runs. A lock held on the largest relation makes relations unavailable and leaves the other
 * parts intact. The role without {@code pg_monitor} is {@link StorageRouteWithoutMonitorTest}.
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

    private static final Logger log = LoggerFactory.getLogger(StorageRouteTest.class);

    @TempDir
    static Path dataDir;

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    /** NX_PG_DATA_DIR points at {@link #dataDir}. */
    private NexusService service;
    /** NX_PG_DATA_DIR is unset. */
    private NexusService serviceWithoutDataDir;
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
        ds = pool(3);
        Map<String, String> withDir = Map.of(dev.nexus.service.db.LocalDiskPreflight.DATA_DIR_ENV, dataDir.toString());
        service = new NexusService(0, ROOT, ds, null, null, null, null, null, null, withDir::get, () -> false);
        service.start();
        serviceWithoutDataDir = new NexusService(0, ROOT, ds, null, null, null, null, null, null, Map.<String, String>of()::get,
            () -> false);
        serviceWithoutDataDir.start();
    }

    @AfterAll
    void stopAll() {
        if (serviceWithoutDataDir != null) serviceWithoutDataDir.stop();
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
        return get(service, bearer);
    }

    private HttpResponse<String> get(NexusService target, String bearer) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + target.getPort() + dev.nexus.service.http.StorageHandler.PATH);
        if (bearer != null) b.header("Authorization", "Bearer " + bearer);
        return http.send(b.GET().build(), HttpResponse.BodyHandlers.ofString());
    }

    private JsonNode rootBody() throws Exception {
        return rootBody(service);
    }

    private JsonNode rootBody(NexusService target) throws Exception {
        var resp = get(target, ROOT);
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
        log.info("admin storage sample: {}", body.toPrettyString());
        assertThat(keys(body)).as("databases_reason appears only when the databases could not be read")
            .containsExactly("read_at", "databases", "relations", "wal", "free_space");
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

        // both shapes of free_space, each unconditionally: NX_PG_DATA_DIR set, and unset. The fixture data directory holds
        // no pg_wal, so the optional wal_volume_reason is present (wal_volume is absent): a WAL volume the engine cannot
        // report is never dropped without a reason
        assertThat(keys(body.path("free_space")))
            .containsExactly("available", "exact", "path", "total_bytes", "usable_bytes", "free_bytes", "wal_volume_reason");
        assertThat(keys(rootBody(serviceWithoutDataDir).path("free_space"))).containsExactly("available", "reason");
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

        // Why relations are not pre-selected by the catalog's page counts: relpages is 0 until a VACUUM or ANALYZE, so a
        // freshly loaded table (this one, 3 MB) has none. Recorded here from the live server, not asserted (autovacuum may run).
        try (Connection su = pg.createConnection("")) {
            Long relpages = DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.field(DSL.name("c", "relpages"), SQLDataType.BIGINT))
                .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .where(DSL.field(DSL.name("c", "relname"), SQLDataType.VARCHAR).eq(PROBE_TABLE))
                .fetchOne(0, Long.class);
            log.info("probe table relpages={} total_bytes={} (relpages is 0 until a VACUUM or ANALYZE)", relpages,
                top.path("total_bytes").asLong());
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
    void withNxPgDataDirAtADirectoryFreeSpaceIsTheFileStoresOwnFigures() throws Exception {
        JsonNode free = rootBody().path("free_space");
        var store = Files.getFileStore(dataDir);
        assertThat(free.path("available").asBoolean()).as(free.toString()).isTrue();
        assertThat(free.path("exact").asBoolean()).isTrue();
        assertThat(free.path("path").asText()).isEqualTo(dataDir.toString());
        assertThat(free.path("total_bytes").asLong()).isEqualTo(store.getTotalSpace());
        assertThat(free.path("usable_bytes").asLong()).isPositive().isLessThanOrEqualTo(free.path("total_bytes").asLong());
        assertThat(free.path("free_bytes").asLong()).isGreaterThanOrEqualTo(free.path("usable_bytes").asLong());
        // the figures are live: the same filesystem, read twice, within a slack
        assertThat(free.path("usable_bytes").asLong())
            .isBetween(Math.max(0L, store.getUsableSpace() - (256L << 20)), store.getUsableSpace() + (256L << 20));
        assertThat(free.has("wal_volume")).as("no pg_wal under the data directory, so no second volume").isFalse();
        assertThat(free.path("wal_volume_reason").asText()).as("and it says why, not nothing")
            .contains(dataDir.resolve("pg_wal").toString()).contains("does not exist");
    }

    @Test
    void withNxPgDataDirUnsetFreeSpaceIsUnavailableWithAReasonNamingTheVariable_whateverHostTheTestRunsOn() throws Exception {
        JsonNode body = rootBody(serviceWithoutDataDir);
        JsonNode free = body.path("free_space");
        assertThat(free.path("available").asBoolean()).as(free.toString()).isFalse();
        assertThat(free.path("reason").asText()).contains("NX_PG_DATA_DIR").contains("unset").contains("bind-mounted");
        assertThat(free.has("path")).isFalse();
        assertThat(free.has("total_bytes")).isFalse();
        assertThat(free.has("free_bytes")).isFalse();
        // the other parts do not depend on it
        assertThat(body.path("wal").path("available").asBoolean()).isTrue();
        assertThat(body.path("relations").path("available").asBoolean()).isTrue();
    }

    @Test
    void aDataDirectoryTheEngineCannotSeeIsUnavailable_notAnEstimate() throws Exception {
        Map<String, String> env = Map.of(dev.nexus.service.db.LocalDiskPreflight.DATA_DIR_ENV, dataDir.resolve("no-such-dir").toString());
        var own = new NexusService(0, ROOT, ds, null, null, null, null, null, null, env::get, () -> false);
        own.start();
        try {
            JsonNode free = rootBody(own).path("free_space");
            assertThat(free.path("available").asBoolean()).isFalse();
            assertThat(free.path("reason").asText()).contains("cannot see as a directory");
            assertThat(free.path("path").asText()).isEqualTo(dataDir.resolve("no-such-dir").toString());
            assertThat(free.has("total_bytes")).isFalse();
        } finally {
            own.stop();
        }
    }

    // ── relations under a lock; the role not leaking ─────────────────────────

    @Test
    void aLockHeldOnTheLargestRelationMakesRelationsUnavailable_andTheOtherPartsAreIntact() throws Exception {
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            // ALTER TABLE ... ADD COLUMN takes ACCESS EXCLUSIVE and holds it to the end of the transaction, as LOCK TABLE
            // would, and is typed jOOQ DDL (the raw-SQL ratchet counts a literal LOCK TABLE).
            DSL.using(holder, SQLDialect.POSTGRES)
                .alterTable(DSL.table(DSL.name("nexus", PROBE_TABLE)))
                .addColumn(DSL.field(DSL.name("lock_probe"), SQLDataType.INTEGER)).execute();
            try {
                var resp = get(ROOT);
                assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
                JsonNode body = MAPPER.readTree(resp.body());
                assertThat(body.path("relations").path("available").asBoolean()).as(body.path("relations").toString()).isFalse();
                assertThat(body.path("relations").path("reason").asText()).contains("lock");
                assertThat(body.path("relations").has("rows")).isFalse();
                assertThat(body.path("databases")).isNotEmpty();
                assertThat(body.path("databases").get(0).path("size_bytes").asLong()).isPositive();
                assertThat(body.has("databases_reason")).isFalse();
                assertThat(body.path("wal").path("available").asBoolean()).as(body.path("wal").toString()).isTrue();
                assertThat(body.path("free_space").path("available").asBoolean()).isTrue();
            } finally {
                holder.rollback();
            }
        }
        // the lock is gone: relations read again
        assertThat(rootBody().path("relations").path("available").asBoolean()).isTrue();
    }

    @Test
    void aRelationsReadThatOutlastsItsBudgetIsUnavailable_andTheOtherPartsAreIntact() throws Exception {
        // a clock that is 60 s later at every look: the budget is gone before the first batch starts
        var calls = new java.util.concurrent.atomic.AtomicLong();
        var report = new dev.nexus.service.db.StorageReport(new dev.nexus.service.db.TenantScope(ds), key -> null,
            () -> calls.getAndIncrement() * 60_000_000_000L);
        var snapshot = report.read(TenantConstants.DEFAULT_TENANT);
        assertThat(snapshot.relations().available()).isFalse();
        assertThat(snapshot.relations().reason()).contains("budget").contains("could not be read now");
        assertThat(snapshot.relations().rows()).isEmpty();
        assertThat(snapshot.databases()).isNotEmpty();
        assertThat(snapshot.wal().available()).isTrue();
    }

    @Test
    void aBatchStartsOnlyWhenItsOwnStatementBoundStillFitsInTheBudget() throws Exception {
        long step = (dev.nexus.service.db.StorageReport.TOTAL_BOUND_MS
            - dev.nexus.service.db.StorageReport.STATEMENT_BOUND) * 1_000_000L / 2 + 1_000_000L;
        // the clock moves a little over half of (budget - one bound) at each look: the first batch's look is inside the
        // budget but leaves less than one statement bound, so it is not started; elapsed alone (under the budget) would have started it
        var calls = new java.util.concurrent.atomic.AtomicLong();
        var report = new dev.nexus.service.db.StorageReport(new dev.nexus.service.db.TenantScope(ds), key -> null,
            () -> calls.getAndIncrement() * 2 * step);
        var snapshot = report.read(TenantConstants.DEFAULT_TENANT);
        assertThat(2 * step / 1_000_000L).as("the first look is inside the budget").isLessThan(dev.nexus.service.db.StorageReport.TOTAL_BOUND_MS);
        assertThat(snapshot.relations().available()).isFalse();
        assertThat(snapshot.relations().reason()).contains("budget").contains("(0 done)");
        // and a read whose first look is early enough sizes every batch
        var early = new dev.nexus.service.db.StorageReport(new dev.nexus.service.db.TenantScope(ds), key -> null, () -> 0L);
        assertThat(early.read(TenantConstants.DEFAULT_TENANT).relations().available()).isTrue();
    }

    @Test
    void theRoutesWorstCaseIsUnderTheClientsReadTimeout() {
        long worstMs = 2 * dev.nexus.service.db.StorageReport.STATEMENT_BOUND        // databases: the 3D000 retry
            + dev.nexus.service.db.StorageReport.TOTAL_BOUND_MS                      // relations: the whole budget
            + dev.nexus.service.db.StorageReport.STATEMENT_BOUND;                    // WAL
        assertThat(worstMs).as("HttpTokenStore's client timeout is 30 s; the whole body is lost past it")
            .isLessThanOrEqualTo(20_000L);
    }

    // ── databases: the 3D000 retry and databases_reason ──────────────────────

    /** The pool with every statement whose text contains {@code fragment} failing, while {@code failures} lasts, with {@code sqlState}. */
    private static javax.sql.DataSource failing(javax.sql.DataSource real, String fragment, String sqlState,
                                                java.util.concurrent.atomic.AtomicInteger hits, int failures) {
        return (javax.sql.DataSource) java.lang.reflect.Proxy.newProxyInstance(javax.sql.DataSource.class.getClassLoader(),
            new Class<?>[] {javax.sql.DataSource.class}, (p, m, a) -> {
                Object out = invoke(real, m, a);
                if (!m.getName().equals("getConnection")) {
                    return out;
                }
                Connection conn = (Connection) out;
                return java.lang.reflect.Proxy.newProxyInstance(Connection.class.getClassLoader(),
                    new Class<?>[] {Connection.class}, (cp, cm, ca) -> {
                        Object r = invoke(conn, cm, ca);
                        if (cm.getName().equals("prepareStatement") && ca != null && ca[0] instanceof String text
                            && text.contains(fragment)) {
                            return java.lang.reflect.Proxy.newProxyInstance(java.sql.PreparedStatement.class.getClassLoader(),
                                new Class<?>[] {java.sql.PreparedStatement.class}, (sp, sm, sa) -> {
                                    if (sm.getName().startsWith("execute") && hits.incrementAndGet() <= failures) {
                                        throw new java.sql.SQLException("injected " + sqlState, sqlState);
                                    }
                                    return invoke(r, sm, sa);
                                });
                        }
                        return r;
                    });
            });
    }

    private static Object invoke(Object target, java.lang.reflect.Method m, Object[] args) throws Throwable {
        try {
            return m.invoke(target, args);
        } catch (java.lang.reflect.InvocationTargetException e) {
            throw e.getCause();
        }
    }

    private JsonNode bodyOver(javax.sql.DataSource source) throws Exception {
        var own = new NexusService(0, ROOT, source, null, null, null, null, null, null, Map.<String, String>of()::get, () -> false);
        own.start();
        try {
            return rootBody(own);
        } finally {
            own.stop();
        }
    }

    @Test
    void aDatabaseDroppedMidReadTwiceRunningIsAReasonAnd200_afterExactlyOneRetry() throws Exception {
        var hits = new java.util.concurrent.atomic.AtomicInteger();
        JsonNode body = bodyOver(failing(ds, "pg_database_size", "3D000", hits, Integer.MAX_VALUE));
        assertThat(hits.get()).as("the 3D000 race is retried once, then given up").isEqualTo(2);
        assertThat(body.path("databases")).isEmpty();
        assertThat(body.path("databases_reason").asText()).contains("dropped").contains("twice");
        assertThat(keys(body)).containsExactly("read_at", "databases", "databases_reason", "relations", "wal", "free_space");
        // the other parts do not depend on it
        assertThat(body.path("relations").path("available").asBoolean()).isTrue();
        assertThat(body.path("wal").path("available").asBoolean()).isTrue();
    }

    @Test
    void aDatabaseDroppedOnceIsSettledByTheRetry_soThereIsNoReason() throws Exception {
        var hits = new java.util.concurrent.atomic.AtomicInteger();
        JsonNode body = bodyOver(failing(ds, "pg_database_size", "3D000", hits, 1));
        assertThat(hits.get()).isEqualTo(2);
        assertThat(body.path("databases")).isNotEmpty();
        assertThat(body.has("databases_reason")).isFalse();
    }

    @Test
    void aStatementBoundOnTheDatabaseReadIsAReasonAnd200_andIsNotRetried() throws Exception {
        var hits = new java.util.concurrent.atomic.AtomicInteger();
        JsonNode body = bodyOver(failing(ds, "pg_database_size", "57014", hits, Integer.MAX_VALUE));
        assertThat(hits.get()).as("only the 3D000 race is retried").isEqualTo(1);
        assertThat(body.path("databases")).isEmpty();
        assertThat(body.path("databases_reason").asText()).contains("bound");
        assertThat(body.path("relations").path("available").asBoolean()).isTrue();
    }

    @Test
    void relationsAreSizedInBatchesAndStillRankedAcrossAllOfThem() throws Exception {
        // more relations than one batch hold, yet the largest overall is first: ranking is over every batch
        try (Connection su = pg.createConnection("")) {
            Long count = DSL.using(su, SQLDialect.POSTGRES)
                .selectCount().from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("ns"))
                .on(DSL.field(DSL.name("ns", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("ns", "nspname"), SQLDataType.VARCHAR).in("nexus", "t1"))
                .and(DSL.field(DSL.name("c", "relkind")).cast(SQLDataType.VARCHAR).in("r", "m"))
                .fetchOne(0, Long.class);
            assertThat(count).as("the product schema has more tables than one batch").isGreaterThan(
                dev.nexus.service.db.StorageReport.BATCH_SIZE);
        }
        JsonNode rows = rootBody().path("relations").path("rows");
        assertThat(rows).hasSize(dev.nexus.service.db.StorageReport.RELATION_LIMIT);
        assertThat(rows.get(0).path("name").asText()).isEqualTo(PROBE_TABLE);
    }

    @Test
    void thePgMonitorRoleEndsWithItsTransaction_soItNeverReachesTheNextBorrower() throws Exception {
        try (HikariDataSource one = pool(1)) {
            var scope = new dev.nexus.service.db.TenantScope(one);
            var snapshot = new dev.nexus.service.db.StorageReport(scope).read(TenantConstants.DEFAULT_TENANT);
            assertThat(snapshot.wal().available()).as("the privileged read ran").isTrue();
            // a pool of one: the next borrow is the very connection the privileged reads used
            String user = scope.withTenant(TenantConstants.DEFAULT_TENANT,
                ctx -> ctx.fetchValue(DSL.currentUser()));
            assertThat(user).isEqualTo(PgContainerHelper.SVC_USERNAME);
        }
    }
}
