// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.nexus.Routines;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Random;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-225 (nexus-3wh8d.15): the cardinality router's probe, {@code PgVectorRepository#probeSelectedRows}, counts
 * ONE model's partition of one tenant, and keeps an index scan on the leaf's primary-key prefix when the
 * selected collection is a large share of that leaf.
 *
 * <p>Why a plan pin. Before the table was partitioned by model, a collection was a small share of
 * the tenant's one leaf. Now a leaf holds one model, so a scope is about twice the fraction of it (the P0.2
 * harness critique, 2026-10-06: at a 55k-row scope in a 300k-row leaf the prototype's probe took a Seq Scan where
 * the single-leaf layout used the primary-key prefix scan). The probe reads at most {@code limit + 1} rows, so an
 * index scan on (tenant_id, collection) costs a few hundred index pages however large the leaf is, and a
 * sequential scan costs the pages of every row it walks before it has found {@code limit + 1} qualifying ones,
 * which is {@code (limit + 1) / share} rows. The fixture makes each scope 26 to 33 percent of its leaf and sets
 * the router threshold ({@link #LIMIT}) at the three scopes' sizes: just under, at, and just over.
 *
 * <p>The plan is read from EXPLAIN of the engine's own statement ({@code probeSelectedRowsQuery}, which
 * {@code probeSelectedRows} runs), through the bound-parameter path with the transaction's
 * {@code force_custom_plan}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class RouterProbeShapeIntegrationTest {

    private static final Logger LOG = LoggerFactory.getLogger(RouterProbeShapeIntegrationTest.class);

    static final String TENANT = "rps-tenant";
    static final String SVC_ROLE = "svc_rps";
    static final String SVC_PASS = "svc_rps_pass";
    static final String MODEL = "minilm-l6-v2-384";
    static final int DIM = 384;

    /** The router threshold under test: the probe counts at most LIMIT + 1 rows. */
    static final int LIMIT = 2000;
    static final int[] SCOPE_ROWS = {LIMIT * 9 / 10, LIMIT, LIMIT * 11 / 10};
    static final int OTHER_ROWS = 800;
    /** A second tenant whose scope is 88 percent of its leaf: the share at which a sequential scan wins most easily. */
    static final String HI_TENANT = "rps-tenant-hi";
    static final int HI_SCOPE_ROWS = LIMIT * 11 / 10;
    static final int HI_OTHER_ROWS = 300;
    String hiScope;
    String hiLeaf;

    /** How long {@link #vacuumUntilAllVisible} keeps re-VACUUMing before failing. */
    static final Duration VACUUM_DEADLINE = Duration.ofSeconds(120);
    static final List<String> PLANNER_COSTS = List.of("seq_page_cost", "random_page_cost", "cpu_tuple_cost",
        "cpu_index_tuple_cost", "cpu_operator_cost", "effective_cache_size", "plan_cache_mode");
    static final Table<?> PG_CLASS = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
    static final Table<?> PG_NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
    static final Field<Object> NS_OID = DSL.field(DSL.name("n", "oid"));
    static final Field<Object> REL_NAMESPACE = DSL.field(DSL.name("c", "relnamespace"));
    static final Field<String> NSPNAME = DSL.field(DSL.name("n", "nspname"), String.class);
    static final Field<String> RELNAME = DSL.field(DSL.name("c", "relname"), String.class);

    /** One line per VACUUM pass in {@link #startAll}: what the leaves looked like after it. */
    final List<String> vacuumPasses = new ArrayList<>();

    final List<String> scopes = new ArrayList<>();
    String other;
    int leafRows;

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope tenantScope;
    String leaf;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(3);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        tenantScope = new TenantScope(svcDs);
        seed();
        // A production leaf is vacuumed, which sets its visibility map: that is what lets the probe's index scan
        // answer from the index alone. A leaf that has only been inserted into and analyzed has no map, so every
        // index probe would also cost a heap fetch and the comparison would not be production's.
        // These commits follow the seed's, so they are on the same synchronous footing as it: see
        // syncSuperuser(). An async commit here would take a commit-log LSN group (32 xids) shared with the hi
        // leaf's last insert xids and could make those rows unhintable again until the WAL writer's next flush.
        try (Connection su = syncSuperuser()) {
            // nexus_svc has MAINTAIN on the table in production (grants-005-chunks-unify-maintain); the test's
            // per-class role gets the same grant.
            PgContainerHelper.grantMaintainOnChunks(su, SVC_ROLE);
            // ... and a leaf carries its own copy of the parent's privileges, which the engine's
            // partition-sync function copies.
            @SuppressWarnings("deprecation")
            int synced = Routines.partitionSyncAccess(DSL.using(su, SQLDialect.POSTGRES).configuration(),
                "nexus.chunks", true);
            assertThat(synced).as("the leaves took the parent's privileges").isPositive();
        }
        vacuumUntilAllVisible();
    }

    /**
     * VACUUM until both leaves are all-visible, and fail naming the cause if they never are.
     *
     * <p>A VACUUM that reports success has not necessarily set the visibility map. It marks a page all-visible only
     * when every row on it is hinted committed and older than the oldest snapshot open in this database, and it
     * cannot hint a row whose commit record has not been flushed yet. The test clusters commit asynchronously
     * ({@code synchronous_commit=off}), so the flush position trails the insert position by up to the WAL writer's
     * delay, longer under load. When the class VACUUMed before the hi tenant's commits (seeded last) were flushed,
     * none of that leaf's rows could be hinted (they share commit-log LSN groups with the commits that followed),
     * its {@code relallvisible} stayed 0 of 625 pages, and at an 88 percent share the planner rightly picked a Seq
     * Scan (a captured failure: Seq Scan at cost 665.63 after a VACUUM that returned vacuumed=true; a second VACUUM
     * 250 ms later set the map). {@link #seed} now commits synchronously, and this loop states the precondition the probe
     * pins are about, a VACUUMED leaf, rather than assuming it: a pass that leaves a page not-all-visible records the
     * WAL positions and any snapshot holder, and the next pass tries again.
     */
    private void vacuumUntilAllVisible() throws Exception {
        long deadline = System.nanoTime() + VACUUM_DEADLINE.toNanos();
        for (int pass = 1; ; pass++) {
            // One superuser connection serves the pass's reads; the VACUUM itself runs as the service role.
            try (Connection su = pg.createConnection("")) {
                DSLContext dsl = DSL.using(su, SQLDialect.POSTGRES);
                String before = walPosition(dsl);
                var vacuumed = tenantScope.vacuumAnalyze(List.of("nexus.chunks"));
                assertThat(vacuumed.get("nexus.chunks").vacuumed()).as("the leaf was vacuumed: %s", vacuumed).isTrue();
                Visibility lo = visibility(dsl, leaf);
                Visibility hi = visibility(dsl, hiLeaf);
                boolean done = lo.allVisible() && hi.allVisible();
                vacuumPasses.add("pass " + pass + ": " + lo + "; " + hi + "; WAL before it " + before
                    + (done ? "" : "; WAL after it " + walPosition(dsl) + "; " + horizonHolders(dsl)));
                LOG.info("event=router_probe_vacuum_pass {}", vacuumPasses.get(vacuumPasses.size() - 1));
                if (done) return;
            }
            if (System.nanoTime() > deadline) {
                throw new AssertionError("the leaves never became all-visible within " + VACUUM_DEADLINE
                    + " of VACUUM passes, so the probe pins would not be about a vacuumed leaf:"
                    + String.join("", vacuumPasses.stream().map(p -> System.lineSeparator() + "  " + p).toList()));
            }
            Thread.sleep(250);
        }
    }

    /** A leaf's page counts as the planner reads them from {@code pg_class}. */
    record Visibility(String relname, int relpages, float reltuples, int relallvisible) {
        boolean allVisible() {
            return relpages > 0 && relallvisible >= relpages;
        }

        @Override
        public String toString() {
            return relname + " relpages=" + relpages + " reltuples=" + reltuples + " relallvisible=" + relallvisible;
        }
    }

    private static Visibility visibility(DSLContext dsl, String relname) {
        var r = dsl
            .select(DSL.field(DSL.name("c", "relpages"), Integer.class),
                DSL.field(DSL.name("c", "reltuples"), Float.class),
                DSL.field(DSL.name("c", "relallvisible"), Integer.class))
            .from(PG_CLASS.join(PG_NAMESPACE).on(NS_OID.eq(REL_NAMESPACE)))
            .where(NSPNAME.eq("nexus").and(RELNAME.eq(relname)))
            .fetchOne();
        assertThat(r).as("leaf %s is in pg_class", relname).isNotNull();
        return new Visibility(relname, r.value1(), r.value2(), r.value3());
    }

    /**
     * The cluster's WAL insert, write and flush positions. A row whose commit record is past the flush position
     * cannot be hinted committed, so VACUUM leaves its page not-all-visible.
     */
    private static String walPosition(DSLContext dsl) {
        try {
            var r = dsl
                .select(DSL.function("pg_current_wal_insert_lsn", String.class),
                    DSL.function("pg_current_wal_lsn", String.class),
                    DSL.function("pg_current_wal_flush_lsn", String.class))
                .fetchOne();
            return "insert=" + r.value1() + " write=" + r.value2() + " flush=" + r.value3();
        } catch (Exception e) {
            return "WAL position unavailable: " + e;
        }
    }

    /**
     * Backends on the cluster whose snapshot or transaction could hold VACUUM's horizon back, each with its
     * database (only this class's database counts for its leaves; the rest are context), and any replication slot.
     */
    private static String horizonHolders(DSLContext dsl) {
        try {
            var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
            Field<String> xmin = DSL.field(DSL.name("a", "backend_xmin"), String.class);
            Field<String> xid = DSL.field(DSL.name("a", "backend_xid"), String.class);
            StringBuilder out = new StringBuilder("horizon holders (this database is ")
                .append(dsl.select(DSL.currentCatalog()).fetchOne(0, String.class)).append("):");
            dsl.select(DSL.field(DSL.name("a", "datname")), DSL.field(DSL.name("a", "pid")),
                    DSL.field(DSL.name("a", "backend_type")), DSL.field(DSL.name("a", "state")), xid, xmin,
                    DSL.field(DSL.name("a", "xact_start")),
                    DSL.left(DSL.field(DSL.name("a", "query"), String.class), 120))
                .from(a)
                .where(DSL.field(DSL.name("a", "pid"), Integer.class).ne(DSL.function("pg_backend_pid", Integer.class)))
                .and(xmin.isNotNull().or(xid.isNotNull()))
                .forEach(r -> out.append(" [").append(r.formatCSV(false).strip()).append(']'));
            var slots = DSL.table(DSL.name("pg_catalog", "pg_replication_slots")).as("s");
            dsl.select(DSL.field(DSL.name("s", "slot_name")), DSL.field(DSL.name("s", "xmin"), String.class))
                .from(slots)
                .forEach(r -> out.append(" slot[").append(r.formatCSV(false).strip()).append(']'));
            return out.toString();
        } catch (Exception e) {
            return "horizon holders unavailable: " + e;
        }
    }

    /**
     * What the planner costed the probe from, for a failure message: both leaves' {@code pg_class} pages and
     * statistics rows (an autovacuum ANALYZE shows in {@code last_autoanalyze}), the planner settings of the session
     * the probe runs in as {@code tenant}, and the VACUUM passes.
     */
    private String plannerInputs(String tenant) {
        StringBuilder out = new StringBuilder("planner inputs:");
        try (Connection su = pg.createConnection("")) {
            var s = DSL.table(DSL.name("pg_catalog", "pg_stat_user_tables")).as("s");
            DSL.using(su, SQLDialect.POSTGRES)
                .select(RELNAME, DSL.field(DSL.name("c", "relpages")), DSL.field(DSL.name("c", "reltuples")),
                    DSL.field(DSL.name("c", "relallvisible")), DSL.field(DSL.name("s", "n_live_tup")),
                    DSL.field(DSL.name("s", "n_dead_tup")), DSL.field(DSL.name("s", "last_vacuum")),
                    DSL.field(DSL.name("s", "last_autovacuum")), DSL.field(DSL.name("s", "last_analyze")),
                    DSL.field(DSL.name("s", "last_autoanalyze")), DSL.field(DSL.name("s", "autoanalyze_count")))
                .from(PG_CLASS.join(PG_NAMESPACE).on(NS_OID.eq(REL_NAMESPACE))
                    .leftJoin(s).on(DSL.field(DSL.name("s", "relid")).eq(DSL.field(DSL.name("c", "oid")))))
                .where(NSPNAME.eq("nexus").and(RELNAME.in(leaf, hiLeaf)))
                .orderBy(RELNAME)
                .forEach(r -> out.append(System.lineSeparator()).append("  ").append(r.intoMap()));
        } catch (Exception e) {
            out.append(" pg_class unavailable: ").append(e);
        }
        try {
            var settings = DSL.table(DSL.name("pg_catalog", "pg_settings")).as("g");
            Field<String> name = DSL.field(DSL.name("g", "name"), String.class);
            Field<String> setting = DSL.field(DSL.name("g", "setting"), String.class);
            String gucs = tenantScope.withTenant(tenant, ctx -> {
                PgSession.setSearchPlanCacheMode(ctx);
                return String.join(" ", ctx.select(name, setting).from(settings)
                    .where(name.in(PLANNER_COSTS).or(name.like("enable%")))
                    .orderBy(name)
                    .fetch(r -> r.value1() + "=" + r.value2()));
            });
            out.append(System.lineSeparator()).append("  settings: ").append(gucs);
        } catch (Exception e) {
            out.append(" settings unavailable: ").append(e);
        }
        vacuumPasses.forEach(p -> out.append(System.lineSeparator()).append("  vacuum ").append(p));
        return out.toString();
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    /**
     * A superuser connection whose commits are synchronous, for everything the class commits before its VACUUM.
     *
     * <p>The test clusters run {@code synchronous_commit=off}, so a commit returns before its WAL is flushed, and
     * VACUUM will not mark a page all-visible while any row on it was inserted by a commit still past the flush
     * position (PostgreSQL cannot set the row's committed hint bit until then). The commit log keeps one LSN per
     * group of 32 xids, so a later async commit in the group blocks the earlier rows too. A synchronous commit
     * flushes the WAL up to itself, so after the last of them every commit of this class's own, async or not, is
     * flushed and the rows can be hinted. Choosing this over a separate WAL flush: it needs no new statement, and
     * a plain connection setting is how production's default commit behaves anyway.
     *
     * <p>Order. Today the in-seed {@code ANALYZE} (on this synchronous connection, after the inserts) is also what
     * hints the rows: it reads every page and sets each row's committed hint once its commit is flushed. With every
     * commit before the VACUUM synchronous, VACUUM would hint them itself, so moving the ANALYZE is safe for the
     * class's own commits. What is not under the class's control is another session's async commit that lands in a
     * shared 32-xid group during the window (autovacuum's, or a neighbour on the shared cluster). That is what the
     * VACUUM loop in {@link #vacuumUntilAllVisible} is for.
     */
    private Connection syncSuperuser() throws Exception {
        Connection su = pg.createConnection("");
        try {
            su.setAutoCommit(true);
            DSL.using(su, SQLDialect.POSTGRES).set(DSL.name("synchronous_commit"), DSL.inline("on")).execute();
            return su;
        } catch (Exception e) {
            su.close();
            throw e;
        }
    }

    private void seed() throws Exception {
        try (Connection su = syncSuperuser()) {
            DSLContext dsl = DSL.using(su, SQLDialect.POSTGRES);
            Random rnd = new Random(225);
            for (int i = 0; i < SCOPE_ROWS.length; i++) {
                String coll = "knowledge__rps-scope" + i + "__minilm-l6-v2-384__v1";
                scopes.add(coll);
                PgContainerHelper.insertCollection(dsl, TENANT, coll);
                insertRows(dsl, TENANT, coll, SCOPE_ROWS[i], rnd);
            }
            other = "knowledge__rps-other__minilm-l6-v2-384__v1";
            PgContainerHelper.insertCollection(dsl, TENANT, other);
            insertRows(dsl, TENANT, other, OTHER_ROWS, rnd);
            hiScope = "knowledge__rps-hi__minilm-l6-v2-384__v1";
            PgContainerHelper.insertCollection(dsl, HI_TENANT, hiScope);
            insertRows(dsl, HI_TENANT, hiScope, HI_SCOPE_ROWS, rnd);
            String hiOther = "knowledge__rps-hi-other__minilm-l6-v2-384__v1";
            PgContainerHelper.insertCollection(dsl, HI_TENANT, hiOther);
            insertRows(dsl, HI_TENANT, hiOther, HI_OTHER_ROWS, rnd);
            hiLeaf = Routines.partitionName(dsl.configuration(), "chunks", MODEL, HI_TENANT);
            leafRows = OTHER_ROWS;
            for (int n : SCOPE_ROWS) leafRows += n;
            // This ANALYZE, on the synchronous connection, also hints the rows today: see syncSuperuser().
            PgContainerHelper.analyzeTable(su, CHUNKS);
            leaf = Routines.partitionName(dsl.configuration(), "chunks", MODEL, TENANT);
        }
    }

    private void insertRows(DSLContext dsl, String tenant, String coll, int n, Random rnd) {
        for (int from = 0; from < n; from += 300) {
            int to = Math.min(n, from + 300);
            List<String> hex = new ArrayList<>();
            List<String> texts = new ArrayList<>();
            List<float[]> vecs = new ArrayList<>();
            List<Map<String, Object>> metas = new ArrayList<>();
            for (int i = from; i < to; i++) {
                hex.add(dev.nexus.service.db.Chash.ofText(tenant + "/" + coll + "/" + i).toHex());
                texts.add("router probe fixture row " + i);
                float[] v = new float[DIM];
                double norm = 0;
                for (int k = 0; k < DIM; k++) { v[k] = (float) rnd.nextGaussian(); norm += v[k] * v[k]; }
                norm = Math.sqrt(norm);
                for (int k = 0; k < DIM; k++) v[k] /= (float) norm;
                vecs.add(v);
                metas.add(Map.of());
            }
            PgContainerHelper.insertChunks(dsl, tenant, coll, hex, texts, vecs, metas);
        }
    }

    private String planOf(String collection) {
        return planOf(TENANT, collection);
    }

    private String planOf(String tenant, String collection) {
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setSearchPlanCacheMode(ctx);
            return ctx.explain(PgVectorRepository.probeSelectedRowsQuery(
                ctx, DIM, CollectionSelector.byName(java.util.List.of(collection)), MODEL, tenant, LIMIT)).plan();
        });
    }

    /**
     * What decides between the index scan and the sequential scan here: the share of the leaf's pages the visibility map marks all-visible (an index
     * scan answers from the index alone only for those) and the sessions whose snapshot could have held VACUUM's horizon back while the fixture was
     * vacuumed. Read from the catalogs and shown in the failure message, so a failure on a loaded box says whether the vacuum set the map.
     */
    private String leafVisibility(String leafName) {
        return tenantScope.withTenant(HI_TENANT, ctx -> {
            var klass = DSL.table(DSL.name("pg_catalog", "pg_class"));
            var rows = ctx.select(DSL.field(DSL.name("relpages"), Integer.class), DSL.field(DSL.name("relallvisible"), Integer.class))
                .from(klass).where(DSL.field(DSL.name("relname"), String.class).eq(leafName)).fetch();
            var activity = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
            int holders = ctx.fetchCount(activity, DSL.field(DSL.name("backend_xmin")).isNotNull()
                .and(DSL.field(DSL.name("datname"), String.class).eq(DSL.function("current_database", String.class))));
            return "leaf " + leafName + " relpages/relallvisible=" + rows + ", sessions holding a snapshot in this database now: " + holders;
        });
    }

    @Test
    void probe_readsOneLeaf_byIndex_whenTheScopeIsMostOfTheLeaf() {
        String plan = planOf(HI_TENANT, hiScope);
        assertThat(plan)
            .as(() -> String.format("scope of %d rows in a leaf of %d: the probe reads that tenant's leaf by index. %s. "
                + "Plan:%n%s%n%s", HI_SCOPE_ROWS, HI_SCOPE_ROWS + HI_OTHER_ROWS, leafVisibility(hiLeaf), plan, plannerInputs(HI_TENANT)))
            .contains(hiLeaf)
            .doesNotContain("Seq Scan")
            .containsPattern("Index (Only )?Scan using \"?" + hiLeaf);
    }

    @Test
    void fixture_eachScopeIsMoreThanAQuarterOfItsLeaf() {
        int total = leafRows;
        for (int i = 0; i < SCOPE_ROWS.length; i++) {
            assertThat(SCOPE_ROWS[i] / (double) total)
                .as("scope %d is %d of %d leaf rows", i, SCOPE_ROWS[i], total).isGreaterThan(0.25);
        }
        int count = tenantScope.withTenant(TENANT, ctx -> ctx.fetchCount(CHUNKS));
        assertThat(count).as("the leaf holds the rows the share is computed from").isEqualTo(total);
    }

    @Test
    void probe_readsOneLeaf_byIndex_atScopesNearTheThreshold() {
        for (int i = 0; i < SCOPE_ROWS.length; i++) {
            String plan = planOf(scopes.get(i));
            assertThat(plan)
                .as("scope of %d rows: the probe reads the (model, tenant) leaf, planned to it. Plan:%n%s",
                    SCOPE_ROWS[i], plan)
                .contains(leaf)
                .doesNotContain("Subplans Removed")
                .doesNotContain("Append");
            final int rows = SCOPE_ROWS[i];
            assertThat(plan)
                .as(() -> String.format("scope of %d rows (%d percent of the leaf): an index scan on the primary-key "
                    + "prefix, not a sequential scan of the leaf. Plan:%n%s%n%s", rows, 100 * rows / leafRows, plan,
                    plannerInputs(TENANT)))
                .doesNotContain("Seq Scan")
                .containsPattern("Index (Only )?Scan using \"?" + leaf);
        }
    }

    /**
     * The probe, as the engine runs it, counts {@code min(scope, limit + 1)} rows at scopes just under, at and
     * just over the threshold.
     *
     * <p>No latency bound (nexus-3wh8d.35, review M4). This test used to assert a 100 ms p50, which could not
     * fail on the regression it named: at this scale (a leaf of about 100 pages) even a sequential scan finishes
     * in a few milliseconds. The EXPLAIN pins above are what fail on a sequential scan. Both cover a VACUUMED leaf
     * only. The state the cloud walk leaves every leaf in (loaded, analyzed, never vacuumed: the walk is one
     * transaction and cannot VACUUM) is measured on the PITR fork before and after a VACUUM
     * (docs/runbooks/rdr-225-cloud-deploy.md, § 7.2 and the .27 placeholders), not here.
     */
    @Test
    void probe_countsMinOfScopeAndLimitPlusOne_atScopesNearTheThreshold() {
        for (int i = 0; i < SCOPE_ROWS.length; i++) {
            final String coll = scopes.get(i);
            int counted = tenantScope.withTenant(TENANT, ctx -> {
                PgSession.setSearchPlanCacheMode(ctx);
                return PgVectorRepository.probeSelectedRowsQuery(
                    ctx, DIM, CollectionSelector.byName(java.util.List.of(coll)), MODEL, TENANT, LIMIT).fetchOne(0, Integer.class);
            });
            assertThat(counted).as("the probe counts min(scope, limit + 1) rows at scope %d", SCOPE_ROWS[i])
                .isEqualTo(Math.min(SCOPE_ROWS[i], LIMIT + 1));
        }
    }
}
