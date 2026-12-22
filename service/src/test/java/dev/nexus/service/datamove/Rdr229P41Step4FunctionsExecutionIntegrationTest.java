// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.ASSIGN_FROM_CHASHES_1024;
import static dev.nexus.service.jooq.nexus.Tables.ASSIGN_FROM_CHASHES_384;
import static dev.nexus.service.jooq.nexus.Tables.ASSIGN_FROM_CHASHES_768;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS_DOC_COUNT_DRIFT;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS_RECOUNT_DOC_COUNT;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgCatalogProbes.FunctionDefinition;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.VectorSeeds;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.datamove.Rdr229P41Step4ChangesetsIntegrationTest.Tbl;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35, P41-S4X): the SQL functions that read the registry by id run, by execution, on the store the real
 * drop move's {@code on_complete} and all eleven step-4 changesets leave. The static scanners (bob's pg_proc reader scan, the {@code Rdr229P41Step4FullWalk}
 * pin) read bodies; this runs them. A 42703 (undefined column) or a wrong count or assignment falsifies "neither reads a column step 4 drops".
 *
 * <p>Two stores are built the same way: the stamped pre-drop store, the drop move's REAL {@code on_complete} ({@link P41RealDrop#apply}, as
 * {@code ImportTestEnv.startPostDrop}), the POST2 shape on top (as the step-4 walk), then the same seed. Store R then has the drop move planted complete and
 * the real Liquibase migration applied (the eleven step-4 changesets). Store C, the control, is left before step 4. The same calls run on both, through the
 * generated routines as the production repository calls them, under the service role and a tenant GUC; both must give the hand-derived results below, so
 * each is checked against the geometry and against the other.
 *
 * <p>Functions and arms: {@code assign_from_chashes_384/768/1024}, each the own pass ({@code p_cross_collection=false}, assigned_by centroid, similarity
 * NULL, ON CONFLICT DO NOTHING) and the cross pass (true: nearest foreign centroid with its real similarity, assigned_by projection, ON CONFLICT DO UPDATE),
 * a re-run of each (the conflict clauses), the unregistered-collection refusal (23503 on the cross pass, no rows on the own pass) and a wrong-model refusal;
 * {@code topics_recount_doc_count}, dry run and real, for one tenant and for all tenants, over drift made by hand.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step4FunctionsExecutionIntegrationTest {

    private static final String SCHEMA = "nexus";
    private static final String TENANT = "p41x";
    private static final String OTHER_TENANT = "p41x-other";
    private static final int[] DIMS = {384, 768, 1024};
    /** The functions whose bodies the drop move's on_complete writes and this test executes. */
    private static final Set<String> SUBJECTS = Set.of(
        "assign_from_chashes_384(p_collection text, p_chashes text[], p_cross_collection boolean, p_embedding_model text, p_tenant text)",
        "assign_from_chashes_768(p_collection text, p_chashes text[], p_cross_collection boolean, p_embedding_model text, p_tenant text)",
        "assign_from_chashes_1024(p_collection text, p_chashes text[], p_cross_collection boolean, p_embedding_model text, p_tenant text)",
        "topics_recount_doc_count(p_tenant_id text, p_dry_run boolean)",
        "topics_doc_count_drift(p_tenant_id text)");

    /** One dim's seed: an own collection with two topics and centroids, a foreign collection with one, and three chunks of the own collection. */
    private record Seeded(int dim, String model, String own, String fgn, long ownId, long fgnId, long topicA, long topicB, long topicF,
                          Map<String, String> chashLabel) {
        String a() {
            return "own-A-" + dim;
        }

        String b() {
            return "own-B-" + dim;
        }

        String f() {
            return "fgn-F-" + dim;
        }
    }

    /** One store: its container, the superuser connection, the service-role pool and what was seeded. */
    private static final class Store {
        final String label;
        Connection su;
        DSLContext ctx;
        HikariDataSource svc;
        TenantScope scope;
        final Map<Integer, Seeded> seeded = new LinkedHashMap<>();
        final Map<Long, String> topicLabel = new TreeMap<>();
        long zTopic;
        long otherTopic;
        long otherCollectionId;
        String zCollection;
        String otherCollection;
        Map<String, FunctionDefinition> functionsAfterRealDrop;
        Map<String, FunctionDefinition> functionsAfterShape;
        Map<String, FunctionDefinition> functionsAfterMigrate;
        List<String> assignObserved;
        List<String> recountObserved;

        Store(String label) {
            this.label = label;
        }

        void close() throws Exception {
            if (svc != null) svc.close();
            if (su != null) su.close();
        }
    }

    private Store r;   // step 4 applied
    private Store c;   // control: the same store before step 4
    /** The one booted store both are copied from, past the real drop: the two were built by the same steps up to the shape. */
    private StoreClones stores;
    private Map<String, FunctionDefinition> functionsAfterRealDrop;

    @BeforeAll
    void bootBothStoresSeedThemAndApplyStep4ToOne() throws Exception {
        stores = StoreClones.boot(su -> {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            P41RealDrop.apply(su);   // the drop move's real on_complete: it writes the id-only bodies of the functions under test
            functionsAfterRealDrop = PgCatalogProbes.functionDefinitionsIn(DSL.using(su, SQLDialect.POSTGRES), SCHEMA);
        });
        r = boot("R");
        c = boot("C");
        // R only: the drop move is complete (as the step-4 walk plants it) and the real migration applies the eleven changesets over the seeded rows
        plantTheCompletedDropMove(r.ctx);
        migrate(r);
        r.functionsAfterMigrate = PgCatalogProbes.functionDefinitionsIn(r.ctx, SCHEMA);
        for (Store s : List.of(r, c)) {
            var cfg = new HikariConfig();
            cfg.setJdbcUrl(s.su.getMetaData().getURL());
            cfg.setUsername(PgContainerHelper.SVC_USERNAME);
            cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
            cfg.setMaximumPoolSize(4);
            cfg.setAutoCommit(true);
            s.svc = new HikariDataSource(cfg);
            s.scope = new TenantScope(s.svc);
        }
    }

    @AfterAll
    void stop() throws Exception {
        if (r != null) r.close();
        if (c != null) c.close();
        if (stores != null) stores.close();
    }

    private Store boot(String label) throws Exception {
        Store s = new Store(label);
        s.su = stores.copy();
        s.ctx = DSL.using(s.su, SQLDialect.POSTGRES);
        s.functionsAfterRealDrop = functionsAfterRealDrop;
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, s.su);
        s.functionsAfterShape = PgCatalogProbes.functionDefinitionsIn(s.ctx, SCHEMA);
        seed(s);
        return s;
    }

    // -- the steps: what R carries, what C lacks -----------------------------------------------------------------------

    @Test
    @Order(1)
    void storeRHasLostTheStep4Columns_andTheControlStillHasThem() {
        int checked = 0;
        for (Tbl t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) {
            for (String column : t.nameColumns()) {
                assertThat(PgCatalogProbes.columnExists(r.ctx, SCHEMA, t.table(), column)).as("R: %s.%s is gone", t.table(), column).isFalse();
                assertThat(PgCatalogProbes.columnExists(c.ctx, SCHEMA, t.table(), column)).as("control: %s.%s is still there", t.table(), column).isTrue();
                checked++;
            }
        }
        assertThat(checked).as("non-vacuity: every name column of the ten tables was checked on both stores").isEqualTo(12);
        // the id columns the functions read stay on both
        for (Store s : List.of(r, c)) {
            assertThat(PgCatalogProbes.columnExists(s.ctx, SCHEMA, "topics", "collection_id")).isTrue();
            assertThat(PgCatalogProbes.columnExists(s.ctx, SCHEMA, "taxonomy_centroids", "collection_id")).isTrue();
        }
        Set<String> listed = P41RestartChangesets.fromResource();
        assertThat(listed).as("non-vacuity: the eleven step-4 ids").hasSizeGreaterThanOrEqualTo(11);
        Map<String, String> rec = changelogExectypes(r.ctx);
        Map<String, String> control = changelogExectypes(c.ctx);
        for (String id : listed) {
            assertThat(rec.get(id)).as("R: %s is recorded as applied", id).isIn("EXECUTED", "MARK_RAN");
        }
        for (Tbl t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) {
            assertThat(listed).contains(t.changeset());
            assertThat(rec.get(t.changeset())).as("R: %s executed", t.changeset()).isEqualTo("EXECUTED");
            assertThat(control).as("control: %s is not recorded", t.changeset()).doesNotContainKey(t.changeset());
        }
        // the eleventh, the retired queue, passes at once where its table is absent and is recorded at the boot that first sees it, on the control too
        assertThat(listed).contains(Rdr229P41Step4ChangesetsIntegrationTest.QUEUE_CHANGESET);
    }

    @Test
    @Order(2)
    void theBodiesRunAreTheOnesTheRealOnCompleteLeft_untouchedByTheShapeAndByStep4() {
        for (String identity : SUBJECTS) {
            FunctionDefinition left = r.functionsAfterRealDrop.get(identity);
            assertThat(left).as("non-vacuity: %s exists after the real on_complete", identity).isNotNull();
            assertThat(r.functionsAfterShape.get(identity).definition()).as("%s after the POST2 shape", identity).isEqualTo(left.definition());
            if (identity.startsWith("assign_from_chashes_")) {
                // the one migrate also applies step 5's name-lookup changeset (vectors-095), which rewrites the live-label lookups of these three
                assertThat(r.functionsAfterMigrate.get(identity).definition()).as("%s after step 5's name-lookup rewrite", identity)
                    .isNotEqualTo(left.definition()).contains("ORDER BY (");
            } else {
                assertThat(r.functionsAfterMigrate.get(identity).definition()).as("%s after the eleven step-4 changesets", identity).isEqualTo(left.definition());
            }
            assertThat(c.functionsAfterShape.get(identity).definition()).as("%s on the control", identity).isEqualTo(left.definition());
        }
    }

    // -- assign_from_chashes_<dim>, both arms ----------------------------------------------------------------------------

    @Test
    @Order(3)
    void assignFromChashes_allThreeOverloads_bothArms_giveTheDerivedResults_onStoreR() {
        r.assignObserved = runAssign(r);
        assertThat(r.assignObserved).as("R (step 4 applied): what the functions returned and persisted").isEqualTo(expectedAssign(r));
    }

    @Test
    @Order(4)
    void assignFromChashes_allThreeOverloads_bothArms_giveTheDerivedResults_onTheControl() {
        c.assignObserved = runAssign(c);
        assertThat(c.assignObserved).as("control (before step 4): what the functions returned and persisted").isEqualTo(expectedAssign(c));
        assertThat(c.assignObserved).as("the control and store R agree line for line").isEqualTo(r.assignObserved);
        assertThat(r.assignObserved).as("non-vacuity: the run observed the eleven steps of every dim").hasSize(DIMS.length * 11);
    }

    // -- topics_recount_doc_count, dry run and real ----------------------------------------------------------------------

    @Test
    @Order(5)
    void topicsRecountDocCount_dryRunAndReal_correctExactlyTheDrift_onStoreR() {
        r.recountObserved = runRecount(r);
        assertThat(r.recountObserved).as("R (step 4 applied)").isEqualTo(expectedRecount(r));
    }

    @Test
    @Order(6)
    void topicsRecountDocCount_dryRunAndReal_correctExactlyTheDrift_onTheControl() {
        c.recountObserved = runRecount(c);
        assertThat(c.recountObserved).as("control (before step 4)").isEqualTo(expectedRecount(c));
        assertThat(c.recountObserved).as("the control and store R agree line for line").isEqualTo(r.recountObserved);
        assertThat(r.recountObserved).as("non-vacuity: drift rows were seen, dry and real").anyMatch(l -> l.startsWith("tenant real rows: ") && l.contains(" 99/1") && l.contains(" 0/3") && l.contains(" 5/0"));
    }

    // =====================================================================================================================
    // the scenario
    // =====================================================================================================================

    private List<String> runAssign(Store s) {
        List<String> log = new ArrayList<>();
        for (int dim : DIMS) {
            Seeded d = s.seeded.get(dim);
            String[] own = {hex(d, "c1"), hex(d, "c2"), ghost(dim)};
            String[] cross = {hex(d, "c1"), hex(d, "c2"), hex(d, "c3")};
            log.add(dim + " own rows: " + rows(d, call(s, d, d.own(), own, false, d.model())));
            log.add(dim + " after own: " + assignments(s, d) + " counts " + counts(s, d));
            log.add(dim + " cross rows: " + rows(d, call(s, d, d.own(), cross, true, d.model())));
            log.add(dim + " after cross: " + assignments(s, d) + " counts " + counts(s, d));
            log.add(dim + " rerun own rows: " + rows(d, call(s, d, d.own(), own, false, d.model())));
            log.add(dim + " rerun cross rows: " + rows(d, call(s, d, d.own(), cross, true, d.model())));
            log.add(dim + " after reruns: " + assignments(s, d) + " counts " + counts(s, d));
            log.add(dim + " unregistered own rows: " + rows(d, call(s, d, "code__p41x_nope__" + d.model() + "__v1", own, false, d.model())));
            log.add(dim + " unregistered cross: " + refusal(() -> call(s, d, "code__p41x_nope__" + d.model() + "__v1", cross, true, d.model())));
            log.add(dim + " wrong model cross: " + refusal(() -> call(s, d, d.own(), cross, true, "no-such-model")));
            log.add(dim + " after refusals: " + assignments(s, d) + " counts " + counts(s, d));
        }
        return log;
    }

    private List<String> expectedAssign(Store s) {
        List<String> log = new ArrayList<>();
        for (int dim : DIMS) {
            Seeded d = s.seeded.get(dim);
            String ownRows = "[c1>" + d.a() + ":null, c2>" + d.b() + ":null]";
            String crossRows = "[c1>" + d.f() + ":0.600, c2>" + d.f() + ":0.800, c3>" + d.f() + ":1.000]";
            String ownAssigned = "[c1>" + d.a() + ":centroid:null:own, c2>" + d.b() + ":centroid:null:own]";
            String allAssigned = "[c1>" + d.f() + ":projection:0.600:own, c1>" + d.a() + ":centroid:null:own, c2>" + d.f() + ":projection:0.800:own, c2>"
                + d.b() + ":centroid:null:own, c3>" + d.f() + ":projection:1.000:own]";
            String ownCounts = " counts [" + d.a() + "=1, " + d.b() + "=1, " + d.f() + "=0]";
            String allCounts = " counts [" + d.a() + "=1, " + d.b() + "=1, " + d.f() + "=3]";
            log.add(dim + " own rows: " + ownRows);
            log.add(dim + " after own: " + ownAssigned + ownCounts);
            log.add(dim + " cross rows: " + crossRows);
            log.add(dim + " after cross: " + allAssigned + allCounts);
            log.add(dim + " rerun own rows: " + ownRows);
            log.add(dim + " rerun cross rows: " + crossRows);
            log.add(dim + " after reruns: " + allAssigned + allCounts);
            log.add(dim + " unregistered own rows: []");
            log.add(dim + " unregistered cross: 23503");
            log.add(dim + " wrong model cross: 23503");
            log.add(dim + " after refusals: " + allAssigned + allCounts);
        }
        return log;
    }

    private List<String> runRecount(Store s) {
        List<String> log = new ArrayList<>();
        // after the assign scenario every doc_count is exact: nothing to correct
        log.add("exact, dry: " + recount(s, TENANT, true));
        log.add("exact, real: " + recount(s, TENANT, false));
        // drift made by hand, as a missed trigger would leave it: one topic over, one under, the unassigned one over
        Seeded d384 = s.seeded.get(384);
        setDocCount(s, d384.topicA(), 99);
        setDocCount(s, d384.topicF(), 0);
        setDocCount(s, s.zTopic, 5);
        setDocCount(s, s.otherTopic, 7);
        log.add("drift before: " + docCounts(s, List.of(d384.topicA(), d384.topicF(), s.zTopic, s.otherTopic)));
        log.add("tenant dry rows: " + recount(s, TENANT, true));
        log.add("after dry: " + docCounts(s, List.of(d384.topicA(), d384.topicF(), s.zTopic, s.otherTopic)));
        log.add("tenant real rows: " + recount(s, TENANT, false));
        log.add("after real: " + docCounts(s, List.of(d384.topicA(), d384.topicF(), s.zTopic, s.otherTopic)));
        log.add("drift function after real: " + drift(s, TENANT));
        log.add("tenant real again: " + recount(s, TENANT, false));
        // all tenants (p_tenant_id NULL), as the boot walk calls it: the other tenant's drift, which the tenant-scoped run left alone
        log.add("all-tenants dry: " + recountAll(s, true));
        log.add("after all-tenants dry: " + docCounts(s, List.of(s.otherTopic)));
        log.add("all-tenants real: " + recountAll(s, false));
        log.add("after all-tenants real: " + docCounts(s, List.of(s.otherTopic)));
        log.add("all-tenants real again: " + recountAll(s, false));
        return log;
    }

    private List<String> expectedRecount(Store s) {
        Seeded d = s.seeded.get(384);
        String a = d.topicA() + ":" + d.a() + "@" + d.own();
        String f = d.topicF() + ":" + d.f() + "@" + d.fgn();
        String z = s.zTopic + ":z-unassigned@" + s.zCollection;
        String o = s.otherTopic + ":other-unassigned@" + s.otherCollection;
        List<String> log = new ArrayList<>();
        log.add("exact, dry: []");
        log.add("exact, real: []");
        log.add("drift before: [" + d.topicA() + "=99, " + d.topicF() + "=0, " + s.zTopic + "=5, " + s.otherTopic + "=7]");
        log.add("tenant dry rows: [" + a + " 99/1, " + f + " 0/3, " + z + " 5/0]");
        log.add("after dry: [" + d.topicA() + "=99, " + d.topicF() + "=0, " + s.zTopic + "=5, " + s.otherTopic + "=7]");
        log.add("tenant real rows: [" + a + " 99/1, " + f + " 0/3, " + z + " 5/0]");
        log.add("after real: [" + d.topicA() + "=1, " + d.topicF() + "=3, " + s.zTopic + "=0, " + s.otherTopic + "=7]");
        log.add("drift function after real: []");
        log.add("tenant real again: []");
        log.add("all-tenants dry: [" + o + " 7/0]");
        log.add("after all-tenants dry: [" + s.otherTopic + "=7]");
        log.add("all-tenants real: [" + o + " 7/0]");
        log.add("after all-tenants real: [" + s.otherTopic + "=0]");
        log.add("all-tenants real again: []");
        return log;
    }

    // -- calls -----------------------------------------------------------------------------------------------------------

    /** The routine of the dim, called as the repository calls it: under the service role and the tenant GUC. Rows (chash hex, topic id, similarity). */
    private List<Object[]> call(Store s, Seeded d, String collection, String[] chashes, boolean cross, String model) {
        return s.scope.withTenant(TENANT, ctx -> {
            org.jooq.Table<?> fn = switch (d.dim()) {
                case 384 -> ASSIGN_FROM_CHASHES_384.call(collection, chashes, cross, model, TENANT);
                case 768 -> ASSIGN_FROM_CHASHES_768.call(collection, chashes, cross, model, TENANT);
                case 1024 -> ASSIGN_FROM_CHASHES_1024.call(collection, chashes, cross, model, TENANT);
                default -> throw new IllegalArgumentException("dim " + d.dim());
            };
            List<Object[]> out = new ArrayList<>();
            for (Record rec : ctx.selectFrom(fn).fetch()) {
                out.add(new Object[] {rec.get("chash", String.class), rec.get("topic_id", Long.class), rec.get("similarity", Double.class)});
            }
            return out;
        });
    }

    private String rows(Seeded d, List<Object[]> rows) {
        Map<String, String> sorted = new TreeMap<>();
        for (Object[] row : rows) {
            String label = d.chashLabel().getOrDefault((String) row[0], "?" + row[0]);
            sorted.put(label, label + ">" + topicName(d, (Long) row[1]) + ":" + sim((Double) row[2]));
        }
        return "[" + String.join(", ", sorted.values()) + "]";
    }

    private String topicName(Seeded d, long topicId) {
        return topicId == d.topicA() ? d.a() : topicId == d.topicB() ? d.b() : topicId == d.topicF() ? d.f() : "topic" + topicId;
    }

    private static String sim(Double v) {
        return v == null ? "null" : String.format(Locale.ROOT, "%.3f", v);
    }

    private String refusal(java.util.concurrent.Callable<Object> call) {
        try {
            call.call();
            return "no error";
        } catch (Exception e) {
            for (Throwable t = e; t != null; t = t.getCause()) {
                if (t instanceof SQLException sql && sql.getSQLState() != null) return sql.getSQLState();
            }
            return "error " + e;
        }
    }

    /** The assignment rows of the dim's chunks, read as the superuser: (chash label > topic : assigned_by : similarity : source collection). */
    private String assignments(Store s, Seeded d) {
        var table = DSL.table(DSL.name(SCHEMA, "topic_assignments"));
        var docId = DSL.field(DSL.name("doc_id"), byte[].class);
        var topic = DSL.field(DSL.name("topic_id"), Long.class);
        var by = DSL.field(DSL.name("assigned_by"), String.class);
        var similarity = DSL.field(DSL.name("similarity"), Double.class);
        var source = DSL.field(DSL.name("source_collection_id"), Long.class);
        var tenant = DSL.field(DSL.name("tenant_id"), String.class);
        List<String> out = new ArrayList<>();
        for (Record rec : s.ctx.select(docId, topic, by, similarity, source).from(table).where(tenant.eq(TENANT)).fetch()) {
            String label = d.chashLabel().get(HexFormat.of().formatHex(rec.get(docId)));
            if (label == null) continue;   // another dim's chunk
            out.add(label + ">" + topicName(d, rec.get(topic)) + ":" + rec.get(by) + ":" + sim(rec.get(similarity)) + ":"
                + (rec.get(source) == d.ownId() ? "own" : "src" + rec.get(source)));
        }
        java.util.Collections.sort(out);
        return "[" + String.join(", ", out) + "]";
    }

    private String counts(Store s, Seeded d) {
        List<String> out = new ArrayList<>();
        for (long id : new long[] {d.topicA(), d.topicB(), d.topicF()}) {
            out.add(topicName(d, id) + "=" + s.ctx.select(TOPICS.DOC_COUNT).from(TOPICS).where(TOPICS.ID.eq(id)).fetchOne(TOPICS.DOC_COUNT));
        }
        return "[" + String.join(", ", out) + "]";
    }

    private String recount(Store s, String tenant, boolean dryRun) {
        return s.scope.withTenant(tenant, ctx -> driftRows(s, ctx.selectFrom(TOPICS_RECOUNT_DOC_COUNT.call(tenant, dryRun)).fetch()));
    }

    private String recountAll(Store s, boolean dryRun) {
        return driftRows(s, s.ctx.selectFrom(TOPICS_RECOUNT_DOC_COUNT.call((String) null, dryRun)).fetch());
    }

    private String drift(Store s, String tenant) {
        return s.scope.withTenant(tenant, ctx -> driftRows(s, ctx.selectFrom(TOPICS_DOC_COUNT_DRIFT.call(tenant)).fetch()));
    }

    /** (topic id : label @ collection name  doc_count/actual_count), in the order the function returned them. */
    private String driftRows(Store s, org.jooq.Result<? extends Record> result) {
        List<String> out = new ArrayList<>();
        for (Record rec : result) {
            out.add(rec.get("topic_id", Long.class) + ":" + rec.get("label", String.class) + "@" + rec.get("collection", String.class) + " "
                + rec.get("doc_count", Integer.class) + "/" + rec.get("actual_count", Long.class));
        }
        return "[" + String.join(", ", out) + "]";
    }

    private void setDocCount(Store s, long topicId, int value) {
        s.ctx.update(TOPICS).set(TOPICS.DOC_COUNT, value).where(TOPICS.ID.eq(topicId)).execute();
    }

    private String docCounts(Store s, List<Long> ids) {
        List<String> out = new ArrayList<>();
        for (long id : ids) {
            out.add(id + "=" + s.ctx.select(TOPICS.DOC_COUNT).from(TOPICS).where(TOPICS.ID.eq(id)).fetchOne(TOPICS.DOC_COUNT));
        }
        return "[" + String.join(", ", out) + "]";
    }

    // -- seed ------------------------------------------------------------------------------------------------------------

    /**
     * Per dim: an own collection (chunks c1 (1,0), c2 (0,1), c3 (0.6,0.8); topics A with centroid (1,0) and B with (0,1)) and a foreign collection (topic F, centroid
     * (0.6,0.8)); every vector is a unit vector, so a similarity is a cosine one can write down. Then, for the recount: a topic with no assignment and a
     * stale count 5 (tenant TENANT), and one of the same kind with 7 in another tenant. Written by id alone, as an engine that has dropped the names writes.
     */
    private void seed(Store s) {
        DSLContext ctx = s.ctx;
        PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
        var now = OffsetDateTime.now();
        for (int dim : DIMS) {
            String model = switch (dim) {
                case 384 -> "minilm-l6-v2-384";
                case 768 -> "bge-base-en-v15-768";
                default -> "voyage-code-3";
            };
            String own = "code__p41x_own" + dim + "__" + model + "__v1";
            String fgn = "code__p41x_fgn" + dim + "__" + model + "__v1";
            PgContainerHelper.insertCollection(ctx, TENANT, own);
            PgContainerHelper.insertCollection(ctx, TENANT, fgn);
            String registered = PgContainerHelper.collectionModel(ctx, TENANT, own);
            assertThat(registered).as("the registry holds the model the dim's functions are called with").isEqualTo(model);
            long ownId = registryId(ctx, TENANT, own);
            long fgnId = registryId(ctx, TENANT, fgn);
            Map<String, String> labels = new LinkedHashMap<>();
            float[][] points = {{1f, 0f}, {0f, 1f}, {0.6f, 0.8f}};
            for (int k = 0; k < 3; k++) {
                String name = "c" + (k + 1);
                String hex = hexChash(dim + "-" + name);
                labels.put(hex, name);
                float[] v = new float[dim];
                v[0] = points[k][0];
                v[1] = points[k][1];
                ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.COLLECTION_ID, ownId).set(CHUNKS.CHASH, HexFormat.of().parseHex(hex))
                    .set(CHUNKS.EMBEDDING_MODEL, model).set(CHUNKS.CHUNK_TEXT, "seed " + hex).set(VectorSeeds.chunkEmbedding(dim), Vector.of(v)).execute();
            }
            long a = topic(ctx, ownId, "own-A-" + dim, 0, now);
            long b = topic(ctx, ownId, "own-B-" + dim, 0, now);
            long f = topic(ctx, fgnId, "fgn-F-" + dim, 0, now);
            centroid(ctx, ownId, a, model, dim, 1f, 0f);
            centroid(ctx, ownId, b, model, dim, 0f, 1f);
            centroid(ctx, fgnId, f, model, dim, 0.6f, 0.8f);
            s.seeded.put(dim, new Seeded(dim, model, own, fgn, ownId, fgnId, a, b, f, labels));
        }
        Seeded d384 = s.seeded.get(384);
        s.zCollection = d384.own();
        s.zTopic = topic(ctx, d384.ownId(), "z-unassigned", 0, now);
        s.otherCollection = "code__p41x_other__minilm-l6-v2-384__v1";
        PgContainerHelper.insertCollection(ctx, OTHER_TENANT, s.otherCollection);
        s.otherCollectionId = registryId(ctx, OTHER_TENANT, s.otherCollection);
        s.otherTopic = ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, OTHER_TENANT).set(TOPICS.COLLECTION_ID, s.otherCollectionId)
            .set(TOPICS.LABEL, "other-unassigned").set(TOPICS.CREATED_AT, now).set(TOPICS.DOC_COUNT, 0).returningResult(TOPICS.ID).fetchSingle().value1();
    }

    private static long topic(DSLContext ctx, long collectionId, String label, int docCount, OffsetDateTime now) {
        return ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, TENANT).set(TOPICS.COLLECTION_ID, collectionId).set(TOPICS.LABEL, label)
            .set(TOPICS.CREATED_AT, now).set(TOPICS.DOC_COUNT, docCount).returningResult(TOPICS.ID).fetchSingle().value1();
    }

    private static void centroid(DSLContext ctx, long collectionId, long topicId, String model, int dim, float x, float y) {
        float[] v = new float[dim];
        v[0] = x;
        v[1] = y;
        ctx.insertInto(TAXONOMY_CENTROIDS).set(TAXONOMY_CENTROIDS.TENANT_ID, TENANT).set(TAXONOMY_CENTROIDS.COLLECTION_ID, collectionId)
            .set(TAXONOMY_CENTROIDS.TOPIC_ID, topicId).set(TAXONOMY_CENTROIDS.LABEL, "centroid-" + topicId).set(TAXONOMY_CENTROIDS.EMBEDDING_MODEL, model)
            .set(VectorSeeds.centroidEmbedding(dim), Vector.of(v)).execute();
    }

    private static long registryId(DSLContext ctx, String tenant, String name) {
        return ctx.select(DSL.field(DSL.name("collection_id"), Long.class)).from(DSL.table(DSL.name(SCHEMA, "catalog_collections")))
            .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).and(DSL.field(DSL.name("name"), String.class).eq(name))
            .fetchSingle().value1();
    }

    private static String hex(Seeded d, String label) {
        return d.chashLabel().entrySet().stream().filter(e -> e.getValue().equals(label)).map(Map.Entry::getKey).findFirst().orElseThrow();
    }

    /** A well-formed chash no chunk carries. */
    private static String ghost(int dim) {
        return hexChash("ghost-" + dim);
    }

    private static String hexChash(String seed) {
        try {
            return HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(seed.getBytes(StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    // -- the migration ---------------------------------------------------------------------------------------------------

    private static Map<String, String> changelogExectypes(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        ctx.select(DSL.field(DSL.name("id"), String.class), DSL.field(DSL.name("exectype"), String.class)).from(DSL.table(DSL.name("public", "databasechangelog")))
            .fetch().forEach(row -> out.put(row.value1(), row.value2()));
        return out;
    }

    /** The drop move and the name-key drop move, both complete: step 5 (vectors-095, on the same restart list) applies at the one boot only with both. */
    private static void plantTheCompletedDropMove(DSLContext ctx) {
        P41Step5Support.plantTheCompletedDropMove(ctx);
    }

    private static void migrate(Store s) throws Exception {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(s.su.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }
}
