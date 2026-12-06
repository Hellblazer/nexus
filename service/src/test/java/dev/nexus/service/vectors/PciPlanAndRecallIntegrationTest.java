// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.EfSearchProbe;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
import java.util.stream.Collectors;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-227 Step 2 (nexus-43ulx.25): the planner's choice, the sampled plan check, and the recall the per-collection
 * index exists for. Runs through {@link PgVectorRepository#searchWithTokens}, the arm's own statement, as
 * {@code nexus_svc} (NOBYPASSRLS), so the settings batch, the bound {@code p_collections}, the router probe and the
 * custom plan are the production ones.
 *
 * <p><b>Fixture.</b> One leaf holds a target collection and two larger sibling collections. Every row is
 * {@code rho * q0 + sqrt(1 - rho^2) * w}, where {@code q0} is the topic direction, {@code rho} is the row's cosine to
 * it and {@code w} is a unit vector orthogonal to {@code q0} drawn from {@link #CLUSTERS} clusters. Siblings reach
 * {@code rho} 0.95 and the target stops at 0.75, so the siblings crowd the target out of the first rows the leaf walk
 * returns. The twelve queries are small perturbations of {@code q0}: own-topic queries for the target. The seed is
 * fixed; the data is the same on every run, and the leaf's incremental HNSW insert order is the one thing a run
 * does not repeat, which is why the crowd-out is asserted with a wide margin and measured over several runs.
 *
 * <p><b>What the recall rows prove, and what they do not.</b> They prove the arm reaches the collection's own index
 * (routing, the planner, the custom plan, no filter over a shared graph) and meets the recall target on THIS fixture.
 * They do not prove the RDR's claim at production scale: at 3000 rows of dimension 384 with {@code ef_search} 600 the
 * own-index walk examines a fifth of the index, which is near-exhaustive. Whether an index beats the ef 1000 remedy at
 * 25,000 to 60,000 rows of dimension 1024 is measured by nexus-43ulx.31 on production-shaped data, not here.
 *
 * <p><b>The crowd-out (order 1) on the id path.</b> The name statement walked the leaf's shared graph with a filter, and the
 * siblings crowded the target out (over 20 runs the leaf-walk worst query stayed at or below 0.79). The by-id statement
 * ({@code collection_id = ANY(...)}) on this fixture is planned as an exact read of the target's 3000 rows through the leaf's
 * id key ({@code <leaf>_cid_uq}) and a sort whenever no valid id index serves it, so the crowd-out cannot happen here: order 1
 * asserts recall 1.0 and that plan. Whether a much larger target with no id index would flip to the leaf walk is not measured
 * here; the plan with an id index at 110,000 rows is pinned by {@code PciRedRemedyMeasurementTest}.
 *
 * <p><b>The id predicate (RDR-229 P4.0 stage B, nexus-p2m1x.34).</b> The search selects a collection by its registry id whatever the
 * gate, and asks the router's set for the collection's id-predicate index ({@code PgVectorRepository.runPlainSearchStatement}). So the
 * fixture builds the index the builder builds on a latched store ({@code BUILD_BY_ID_TEMPLATE}, {@code WHERE collection_id = '<id>'}),
 * reads the sweep by the id, and a set that claims an index claims it by the id too. The plan pin (order 4) is the check that the
 * production statement's predicate is one the planner proves against that partial index.
 *
 * <p><b>Order matters.</b> The crowd-out is measured before the target's index exists, and the index tests build it.
 * Tests are ordered for that reason ({@code @Order}), and the first one asserts the leaf holds no
 * {@code pci_} index so the order cannot silently flip.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class PciPlanAndRecallIntegrationTest {

    static final String TENANT = "43ulx25-pci";
    static final String MODEL = "minilm-l6-v2-384";
    static final String TARGET = "knowledge__43ulx25-target__minilm-l6-v2-384__v1";
    static final String SIB_A = "knowledge__43ulx25-siba__minilm-l6-v2-384__v1";
    static final String SIB_B = "knowledge__43ulx25-sibb__minilm-l6-v2-384__v1";
    /** A second, small collection for the degraded and cadence cases; it never needs recall. */
    static final String SMALL = "knowledge__43ulx25-small__minilm-l6-v2-384__v1";

    static final int DIM = 384;
    static final long SEED = 2527L;
    static final int N_SIBLING = 8000;
    static final int N_TARGET = 3000;
    static final int N_SMALL = 1500;
    static final int CLUSTERS = 20;
    static final int QUERIES = 12;
    static final int[] KS = {40, 60, 80, 100, 120};
    /** The router threshold for this class: above it for every collection here, so every arm walks HNSW. */
    static final int ROUTER_T = 1000;
    static final double TARGET_RECALL = 0.99;
    static final Duration BOUND = Duration.ofSeconds(120);

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope scope;
    QueryEmbedder embedder;
    PciIndexSweep sweep;
    String leaf;
    String targetIndex;
    String smallIndex;
    long targetId;
    long smallId;

    /** chash hex to vector, target collection only: the exact baseline. */
    final Map<String, float[]> targetVectors = new LinkedHashMap<>();
    /** chash hex to vector, small collection: the exact baseline of the two-collection search. */
    final Map<String, float[]> smallVectors = new LinkedHashMap<>();
    final List<float[]> queries = new ArrayList<>();

    ListAppender<ILoggingEvent> checkLogs;
    Logger checkLogger;

    /** Query text to vector; the repository embeds a query through this. */
    static final class QueryEmbedder implements Embedder {
        final Map<String, float[]> byText = new LinkedHashMap<>();

        @Override
        public List<float[]> embed(List<String> texts) {
            return texts.stream().map(t -> byText.get(t).clone()).toList();
        }
    }

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        embedder = new QueryEmbedder();
        sweep = PciIndexSweep.create(svcDs, new PciSettings(true, 20_000, 600, 16));
        PgSession.overrideSearchExactMaxRowsForTests(ROUTER_T);
        seed();
        targetId = collectionId(TARGET);
        smallId = collectionId(SMALL);
        targetIndex = PciCatalog.indexNameById(MODEL, TENANT, targetId);
        smallIndex = PciCatalog.indexNameById(MODEL, TENANT, smallId);
    }

    @AfterAll
    void stopAll() {
        PgSession.resetSearchExactMaxRowsForTests();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void captureCheckLogs() {
        checkLogger = (Logger) LoggerFactory.getLogger(PciPlanCheck.class);
        checkLogs = new ListAppender<>();
        checkLogs.start();
        checkLogger.addAppender(checkLogs);
    }

    @AfterEach
    void releaseCheckLogs() {
        checkLogger.detachAppender(checkLogs);
        checkLogs.stop();
        PgSession.overrideSearchExactMaxRowsForTests(ROUTER_T);
    }

    // -- fixture ---------------------------------------------------------------------------------------------

    private static double dot(double[] a, double[] b) {
        double s = 0;
        for (int i = 0; i < a.length; i++) s += a[i] * b[i];
        return s;
    }

    private static double dot(float[] a, float[] b) {
        double s = 0;
        for (int i = 0; i < a.length; i++) s += (double) a[i] * b[i];
        return s;
    }

    private static double[] gauss(Random r) {
        double[] g = new double[DIM];
        for (int i = 0; i < DIM; i++) g[i] = r.nextGaussian();
        return g;
    }

    private static double[] orthTo(double[] v, double[] q) {
        double d = dot(v, q);
        double[] o = new double[v.length];
        for (int i = 0; i < v.length; i++) o[i] = v[i] - d * q[i];
        return o;
    }

    private static double[] normalize(double[] v) {
        double n = Math.sqrt(dot(v, v));
        double[] o = new double[v.length];
        for (int i = 0; i < v.length; i++) o[i] = v[i] / n;
        return o;
    }

    private static float[] toFloats(double[] v) {
        float[] f = new float[v.length];
        for (int i = 0; i < v.length; i++) f[i] = (float) v[i];
        return f;
    }

    private static byte[] sha256(String s) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Seed the three collections of the crowd-out and the small one, then ANALYZE the leaf and the manifest tables. */
    private void seed() throws Exception {
        Random rnd = new Random(SEED);
        double[] q0 = normalize(gauss(rnd));
        double[][] centres = new double[CLUSTERS][];
        for (int j = 0; j < CLUSTERS; j++) centres[j] = normalize(orthTo(gauss(rnd), q0));

        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            for (String c : List.of(TARGET, SIB_A, SIB_B, SMALL)) {
                PgContainerHelper.insertCollection(ctx, TENANT, c);
            }
            String model = PgContainerHelper.collectionModel(ctx, TENANT, TARGET);
            assertThat(model).isEqualTo(MODEL);
            leaf = PciCatalogIntegrationTest.leafName(MODEL, TENANT);

            insert(ctx, TARGET, N_TARGET, 0.45, 0.75, rnd, q0, centres, targetVectors);
            insert(ctx, SIB_A, N_SIBLING, 0.45, 0.95, rnd, q0, centres, null);
            insert(ctx, SIB_B, N_SIBLING, 0.45, 0.95, rnd, q0, centres, null);
            insert(ctx, SMALL, N_SMALL, 0.45, 0.75, rnd, q0, centres, smallVectors);

            PgContainerHelper.installTestObjects(su);
            // The leaf, and the manifest tables the search's ownership EXISTS joins (and the by-id twin's catalog_collections).
            // Left to autoanalyze they read reltuples=0 until it runs, and the plan the canary reads then depends on whether it
            // landed in the test's window (nexus-p2m1x.22; PciIdCanaryIntegrationTest). The deliberate index_not_used test
            // (order 17) is unaffected: its verdict is that the small collection's own index does not exist.
            for (String table : List.of(leaf, "catalog_documents", "catalog_document_chunks", "catalog_collections")) {
                PgContainerHelper.analyzeTable(su, DSL.table(DSL.name("nexus", table)));
            }
        }
        for (int i = 0; i < QUERIES; i++) {
            double[] pert = orthTo(gauss(rnd), q0);
            double[] q = new double[DIM];
            for (int d = 0; d < DIM; d++) q[d] = q0[d] + 0.025 * pert[d];
            float[] qf = toFloats(normalize(q));
            queries.add(qf);
            embedder.byText.put("q" + i, qf);
        }
    }

    private void insert(DSLContext ctx, String collection, int n, double rhoLo, double rhoHi, Random rnd,
                        double[] q0, double[][] centres, Map<String, float[]> keep) {
        String[] hex = new String[n];
        Long cid = CollectionIds.require(ctx, TENANT, collection);
        for (int from = 0; from < n; from += 500) {
            int to = Math.min(n, from + 500);
            var step = ctx.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH,
                CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_384, CHUNKS.COLLECTION_ID);
            for (int i = from; i < to; i++) {
                double rho = rhoLo + (rhoHi - rhoLo) * rnd.nextDouble();
                double[] m = centres[rnd.nextInt(CLUSTERS)];
                double[] g = orthTo(gauss(rnd), q0);
                double[] w = new double[DIM];
                for (int d = 0; d < DIM; d++) w[d] = m[d] + 0.5 * g[d] / Math.sqrt(DIM);
                w = normalize(orthTo(w, q0));
                double s = Math.sqrt(1 - rho * rho);
                double[] v = new double[DIM];
                for (int d = 0; d < DIM; d++) v[d] = rho * q0[d] + s * w[d];
                float[] fv = toFloats(normalize(v));
                byte[] chash = sha256(TENANT + "|" + collection + "|" + i);
                hex[i] = HexFormat.of().formatHex(chash);
                if (keep != null) keep.put(hex[i], fv);
                step = step.values(TENANT, collection, chash, MODEL, "t", Vector.of(fv), cid);
            }
            step.execute();
        }
        for (int from = 0; from < n; from += 4000) {
            PgContainerHelper.ownChunks(ctx, TENANT, collection, Arrays.copyOfRange(hex, from, Math.min(n, from + 4000)));
        }
    }

    // -- helpers ---------------------------------------------------------------------------------------------

    private List<Map<String, Object>> search(PgVectorRepository repo, String collection, int i, int k) {
        return repo.searchWithTokens(TENANT, "q" + i, List.of(collection), k, null, false).value();
    }

    private double recall(PgVectorRepository repo, int i, int k) {
        return recallOf(repo, "q" + i, queries.get(i), k);
    }

    /**
     * Recall at k of query vector {@code q}, searched by its embedder text {@code key} through the serving path,
     * against the exact top-k counted here in double precision. The serving path takes the nexus-bq06h empty-page
     * repair and the canary's statement does not: an HNSW walk that returned no row would read 0 to the canary and
     * near 1 here, a loud failure, not a flake.
     */
    private double recallOf(PgVectorRepository repo, String key, float[] q, int k) {
        Set<String> got = repo.searchWithTokens(TENANT, key, List.of(TARGET), k, null, false).value().stream()
            .map(r -> (String) r.get("id")).collect(Collectors.toSet());
        Set<String> exact = targetVectors.entrySet().stream()
            .sorted((a, b) -> Double.compare(1 - dot(a.getValue(), q), 1 - dot(b.getValue(), q)))
            .limit(k).map(Map.Entry::getKey).collect(Collectors.toSet());  // cosine distance is 1 - dot on unit vectors
        return (double) got.stream().filter(exact::contains).count() / k;
    }

    /** Recall per query at k. */
    private double[] recalls(PgVectorRepository repo, int k) {
        double[] r = new double[QUERIES];
        for (int i = 0; i < QUERIES; i++) r[i] = recall(repo, i, k);
        return r;
    }

    private static double mean(double[] v) {
        return Arrays.stream(v).average().orElseThrow();
    }

    private static double min(double[] v) {
        return Arrays.stream(v).min().orElseThrow();
    }

    /** A repository over the real sweep: its router set is what the catalog says. */
    private PgVectorRepository realRepo(PciPlanCheck check) {
        return new PgVectorRepository(scope, embedder, embedder, sweep, check);
    }

    /** A repository whose router set claims a valid index for every collection: serving ef, whatever exists. */
    private PgVectorRepository claimingRepo(PciPlanCheck check) {
        return new PgVectorRepository(scope, embedder, embedder, CLAIMS_EVERY, check);
    }

    /** Claims a valid index for every collection, by name and by id: stage B's id-only search asks by the id. */
    static final PciIndexSet CLAIMS_EVERY = new PciIndexSet() {
        @Override
        public boolean hasValidIndex(String model, String tenant, String collection) {
            return true;
        }

        @Override
        public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
            return true;
        }
    };

    /** The registry id of a collection of {@link #TENANT}. */
    private long collectionId(String collection) {
        try (Connection su = pg.createConnection("")) {
            var cc = dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
            Long id = DSL.using(su, SQLDialect.POSTGRES).select(cc.COLLECTION_ID).from(cc)
                .where(cc.TENANT_ID.eq(TENANT)).and(cc.NAME.eq(collection)).fetchOne(cc.COLLECTION_ID);
            assertThat(id).as("the registry id of " + collection).isNotNull();
            return id;
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private static PciPlanCheck neverSample() {
        return new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> {
            throw new AssertionError("the plan check must not sample here");
        });
    }

    /** Plans captured from the arm's own EXPLAIN. */
    static final class CapturingPlans implements PciPlanCheck.PlanSource {
        final List<String> plans = new CopyOnWriteArrayList<>();

        @Override
        public String plan(DSLContext ctx, org.jooq.Select<?> statement) {
            String plan = ctx.explain(statement).plan();
            plans.add(plan);
            return plan;
        }
    }

    /**
     * The statement {@link PciBuilderSession} sends, byte for byte in what it sets: the same operator class, the
     * same {@code WITH (m, ef_construction)}, the same predicate. A test index built any other way would be
     * measured for recall the builder does not produce.
     */
    static void buildIndexLikeTheBuilder(Connection su, String name, String collection) throws Exception {
        PgContainerHelper.createBuilderHnswIndexConcurrently(su, "nexus", PciCatalogIntegrationTest.leafName(MODEL, TENANT),
            name, PciCatalogIntegrationTest.column(MODEL), collection, PciBuilderSession.BUILD_M,
            PciBuilderSession.BUILD_EF_CONSTRUCTION);
    }

    /**
     * {@link #buildIndexLikeTheBuilder} on the id predicate: the builder's {@code BUILD_BY_ID_TEMPLATE}, the index a latched store's
     * reconciler builds and stage B's id-only search asks for.
     */
    static void buildIdIndexLikeTheBuilder(Connection su, String name, long collectionId) throws Exception {
        PgContainerHelper.createBuilderHnswIdIndexConcurrently(su, "nexus", PciCatalogIntegrationTest.leafName(MODEL, TENANT),
            name, PciCatalogIntegrationTest.column(MODEL), collectionId, PciBuilderSession.BUILD_M,
            PciBuilderSession.BUILD_EF_CONSTRUCTION);
    }

    private void buildIndex(String collection) throws Exception {
        long id = collectionId(collection);
        buildIndexNamed(PciCatalog.indexNameById(MODEL, TENANT, id), id);
    }

    private void buildIndexNamed(String name, long collectionId) throws Exception {
        try (Connection su = pg.createConnection("")) {
            buildIdIndexLikeTheBuilder(su, name, collectionId);
        }
    }

    private void ensureTargetIndex() throws Exception {
        if (!sweep.refresh() || !sweep.hasValidIdIndex(MODEL, TENANT, targetId)) {
            buildIndex(TARGET);
            assertThat(sweep.refresh()).isTrue();
        }
        assertThat(sweep.hasValidIdIndex(MODEL, TENANT, targetId)).as("the router's set sees the built index").isTrue();
    }

    private Boolean indexIsValid(String name) {
        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            return ctx.select(DSL.field(DSL.name("i", "indisvalid"), Boolean.class))
                .from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
                .where(DSL.field(DSL.name("c", "relname"), String.class).eq(name))
                .fetchOne(0, Boolean.class);
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    /** The leaf's own (unconditional) HNSW index on the 384 column. */
    private String leafHnswIndex() {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.field(DSL.name("indexname"), String.class))
                .from(DSL.table(DSL.name("pg_catalog", "pg_indexes")))
                .where(DSL.field(DSL.name("tablename"), String.class).eq(leaf))
                .and(DSL.field(DSL.name("indexdef"), String.class).likeIgnoreCase("%using hnsw%embedding_384%"))
                .and(DSL.field(DSL.name("indexdef"), String.class).notLike("% WHERE %"))
                .fetchOne(0, String.class);
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private static void await(String what, BooleanSupplier condition) throws InterruptedException {
        long deadline = System.nanoTime() + BOUND.toNanos();
        while (!condition.getAsBoolean()) {
            if (System.nanoTime() > deadline) {
                throw new AssertionError("timed out after " + BOUND + " waiting for " + what);
            }
            Thread.sleep(25);
        }
    }

    private List<String> checkMessages() {
        return checkLogs.list.stream().map(ILoggingEvent::getFormattedMessage).toList();
    }

    private void report(String label, PgVectorRepository repo) {
        for (int k : KS) {
            double[] r = recalls(repo, k);
            System.out.printf("PCI-RECALL %s k=%d mean=%.4f min=%.4f%n", label, k, mean(r), min(r));
        }
    }

    // -- 1. the crowd-out, before any index -----------------------------------------------------------------

    @Test
    @Order(1)
    void withNoIdIndex_theByIdStatementReadsTheTargetExactThroughTheIdKey_soTheCrowdOutCannotHappenHere() throws Exception {
        assertThat(sweep.refresh()).isTrue();
        assertThat(sweep.hasValidIdIndex(MODEL, TENANT, targetId))
            .as("no per-collection index yet: the statement has only the leaf to read").isFalse();
        assertThat(indexIsValid(targetIndex)).as("the target's index does not exist yet").isNull();
        String hnswIndex = leafHnswIndex();
        assertThat(hnswIndex).as("the leaf's own HNSW index exists: the walk the name statement took").isNotNull();
        String idKey = leaf + "_cid_uq";

        long hnswBefore = PgVectorRepository.routedHnswCount();
        long exactBefore = PgVectorRepository.routedExactCount();
        int mark = checkMessages().size();
        CapturingPlans plans = new CapturingPlans();
        // A set that claims the id index the leaf does not hold: the router sends the arm down HNSW at serving ef and samples
        // every arm, so each plan is the one the serving statement gets with no valid id index.
        PgVectorRepository noIdIndex = claimingRepo(new PciPlanCheck(1, plans));
        List<String> table = new ArrayList<>();
        for (int k : KS) {
            double[] r = recalls(noIdIndex, k);
            table.add(String.format("k=%d mean=%.4f min=%.4f", k, mean(r), min(r)));
            assertThat(min(r)).as("k=%d: an exact read, so every own-topic query is at recall 1.0 (seed %d)", k, SEED).isEqualTo(1.0);
        }
        System.out.println("PCI-NO-ID-INDEX seed=" + SEED + " exact-through-id-key " + String.join(" | ", table));

        assertThat(plans.plans).as("every arm was sampled").hasSize(KS.length * QUERIES).allSatisfy(plan -> assertThat(plan)
            .as("the target's rows are read through the id key and sorted").contains("Index Scan using " + idKey));
        assertThat(checkMessages().subList(mark, checkMessages().size())).anySatisfy(m -> assertThat(m)
            .contains("event=pci_plan_check").contains("used=false").contains("index=" + targetIndex).contains(idKey));
        assertThat(PgVectorRepository.routedHnswCount() - hnswBefore)
            .as("the router sent every arm down HNSW: the exact read is the planner's choice, not an exact route")
            .isEqualTo((long) KS.length * QUERIES);
        assertThat(PgVectorRepository.routedExactCount() - exactBefore).isZero();
    }

    @Test
    @Order(2)
    void noIndex_theWidestWalkReturnsRows() {
        // The walk must be the widest one, not merely a walk that returned rows: read hnsw.ef_search back from the
        // connection the statement is prepared on, as the router test does.
        var probe = new EfSearchProbe();
        PgVectorRepository none = new PgVectorRepository(new TenantScope(probe.wrap(svcDs)), embedder, embedder,
            PciIndexSet.NONE);
        long hnswBefore = PgVectorRepository.routedHnswCount();
        List<String> widest = new ArrayList<>();
        for (int k : KS) {
            assertThat(search(none, TARGET, 0, k)).as("no index, ef 1000 walk, k=%d", k).hasSize(k);
            double[] r = recalls(none, k);
            widest.add(String.format("k=%d mean=%.4f min=%.4f", k, mean(r), min(r)));
        }
        assertThat(search(none, SMALL, 0, 40)).hasSize(40);
        assertThat(probe.efSearchPerStatement()).as("every statement ran at hnsw.ef_search 1000")
            .isNotEmpty().containsOnly(Integer.toString(PgSession.EF_SEARCH_WIDEST));
        assertThat(PgVectorRepository.routedHnswCount() - hnswBefore)
            .as("every search walked HNSW, none was routed exact").isPositive();
        // Reported, not asserted: how much of the crowd-out the Step 1 remedy (ef 1000, no index) recovers on this fixture.
        System.out.println("PCI-WIDEST ef=" + PgSession.EF_SEARCH_WIDEST + " leaf-walk-ef-1000 "
            + String.join(" | ", widest));
    }

    // -- 2. the planner pin, the plan check, and recall with the index --------------------------------------

    @Test
    @Order(4)
    void explainPin_aValidIndexIsPlanned_andThePlanCheckLogsUsedTrue() throws Exception {
        ensureTargetIndex();
        assertThat(indexIsValid(targetIndex)).as("pg_index.indisvalid").isTrue();
        CapturingPlans plans = new CapturingPlans();
        PgVectorRepository repo = realRepo(new PciPlanCheck(1, plans));

        assertThat(search(repo, TARGET, 0, 60)).hasSize(60);

        assertThat(plans.plans).as("the arm explained its own statement once").hasSize(1);
        String plan = plans.plans.get(0);
        System.out.println("PCI-PLAN valid-index plan:\n" + plan);
        assertThat(plan).as("the planner scans the collection's own index: the id-predicate one (WHERE collection_id = '<id>'), which it "
            + "proves only when the statement's id is a constant or a custom-plan parameter").contains(targetIndex);
        assertThat(targetIndex).as("non-vacuity: the fixture's index is the id-predicate family").isEqualTo(PciCatalog.indexNameById(MODEL, TENANT, targetId));
        assertThat(plan).as("the SQL function is inlined: no Function Scan stands between the arm and the index")
            .doesNotContain("Function Scan");
        assertThat(checkMessages()).anySatisfy(m -> assertThat(m)
            .contains("event=pci_plan_check").contains("used=true")
            .contains("index=" + targetIndex).contains("collection=" + TARGET));
    }

    @Test
    @Order(5)
    void recallWithTheIndex_meetsTheTargetAtEveryK() throws Exception {
        ensureTargetIndex();
        long hnswBefore = PgVectorRepository.routedHnswCount();
        PgVectorRepository repo = realRepo(neverSample());
        List<String> table = new ArrayList<>();
        for (int ki = 0; ki < KS.length; ki++) {
            int k = KS[ki];
            double[] r = recalls(repo, k);
            table.add(String.format("k=%d mean=%.4f min=%.4f", k, mean(r), min(r)));
            assertThat(mean(r)).as("mean recall at k=%d with the index", k).isGreaterThanOrEqualTo(TARGET_RECALL);
            assertThat(min(r)).as("worst own-topic query at k=%d with the index", k)
                .isGreaterThanOrEqualTo(TARGET_RECALL);
        }
        System.out.println("PCI-INDEXED seed=" + SEED + " own-index " + String.join(" | ", table));
        assertThat(PgVectorRepository.routedHnswCount() - hnswBefore)
            .as("every search walked HNSW, not the exact route").isEqualTo((long) KS.length * QUERIES);
    }

    // -- 3. degraded paths: an index being built, an invalid index ------------------------------------------

    @Test
    @Order(3)
    void anIndexBeingBuilt_andAnInvalidOne_degradeToRows_andThePlanCheckReadsUsedFalse() throws Exception {
        String appName = "pciplan-build";
        java.util.concurrent.atomic.AtomicReference<CompletableFuture<Void>> buildRef =
            new java.util.concurrent.atomic.AtomicReference<>();
        Throwable failure = null;
        try {
            var activityApp = DSL.field(DSL.name("application_name"), String.class);
            var activityPid = DSL.field(DSL.name("pid"), Integer.class);
            var activityWait = DSL.field(DSL.name("wait_event_type"), String.class);
            var activity = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
            String hnswIndex = leafHnswIndex();

            try (Connection monitor = pg.createConnection(""); Connection blocker = pg.createConnection("")) {
                monitor.setAutoCommit(true);
                DSLContext asSuperuser = DSL.using(monitor, SQLDialect.POSTGRES);
                blocker.setAutoCommit(false);
                // A DELETE that matches nothing still holds ROW EXCLUSIVE on the leaf to the end of the transaction,
                // which a concurrent build waits out AFTER it has committed its (invalid) catalog entry.
                DSL.using(blocker, SQLDialect.POSTGRES).deleteFrom(DSL.table(DSL.name("nexus", leaf)))
                    .where(DSL.falseCondition()).execute();
                CompletableFuture<Void> build = CompletableFuture.runAsync(() -> {
                    try (Connection c = pg.createConnection("?ApplicationName=" + appName)) {
                        buildIdIndexLikeTheBuilder(c, targetIndex, targetId);
                    } catch (Exception e) {
                        throw new IllegalStateException(e);
                    }
                });
                buildRef.set(build);
                try {
                    java.util.function.Supplier<Integer> buildPid = () -> asSuperuser.select(activityPid).from(activity)
                        .where(activityApp.eq(appName)).and(activityWait.eq("Lock")).limit(1).fetchOne(0, Integer.class);
                    // A Lock wait alone is not enough: the build can wait on an earlier lock, before its invalid catalog
                    // entry is committed. The entry is committed once indexIsValid stops reading null.
                    await("the concurrent build to commit its invalid entry and wait on the blocker's lock",
                        () -> buildPid.get() != null && indexIsValid(targetIndex) != null);
                    Integer pid = buildPid.get();

                    // In flight: the catalog lists the index, and it is not valid.
                    assertThat(indexIsValid(targetIndex)).as("being built").isFalse();
                    assertThat(sweep.refresh()).isTrue();
                    assertThat(sweep.hasValidIdIndex(MODEL, TENANT, targetId)).as("never routed to while building").isFalse();
                    degradedArmsReturnRows("being built", hnswIndex);

                    Boolean terminated = asSuperuser
                        .select(DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, DSL.val(pid)))
                        .fetchOne(0, Boolean.class);
                    assertThat(terminated).isTrue();
                    await("the build statement to end", build::isDone);
                    assertThat(build).isCompletedExceptionally();
                    try (Connection su = pg.createConnection("")) {
                        PgContainerHelper.clearConcurrentIndexBuildLock(su);
                    }
                } finally {
                    // A failed assertion above must not let the build run on once the blocker lets go: end it first.
                    try {
                        terminateBackendsNamed(appName);
                    } catch (Exception e) {
                        System.out.println("PCI-CLEANUP could not end the build backend: " + e);
                    }
                    blocker.rollback();
                }
            }

            assertThat(indexIsValid(targetIndex)).as("the terminated build left an invalid index").isFalse();
            assertThat(sweep.refresh()).isTrue();
            assertThat(sweep.hasValidIdIndex(MODEL, TENANT, targetId)).isFalse();
            degradedArmsReturnRows("invalid", hnswIndex);
        } catch (Throwable t) {
            failure = t;
            throw t;
        } finally {
            cleanUpBuildTest(appName, buildRef.get(), failure);
        }
    }

    /**
     * A failure part-way must not leave the invalid index behind (the next tests would fail on "already exists"), and
     * the cleanup must not hide the failure: the build is ended and awaited before the DROP, so the DROP does not
     * meet a concurrent CREATE INDEX CONCURRENTLY ("deadlock detected"), and a cleanup failure is added to the
     * test's own failure as suppressed rather than replacing it.
     */
    private void cleanUpBuildTest(String appName, CompletableFuture<Void> build, Throwable primary) throws Exception {
        Throwable[] first = {primary};
        java.util.function.BiConsumer<String, Callable<?>> step = (what, action) -> {
            try {
                action.call();
            } catch (Exception e) {
                Exception wrapped = new IllegalStateException("cleanup: " + what, e);
                if (first[0] == null) {
                    first[0] = wrapped;
                } else {
                    first[0].addSuppressed(wrapped);
                }
            }
        };
        step.accept("end the build backend", () -> terminateBackendsNamed(appName));
        if (build != null) {
            step.accept("await the build statement", () -> {
                try {
                    build.get(BOUND.toSeconds(), java.util.concurrent.TimeUnit.SECONDS);
                } catch (java.util.concurrent.ExecutionException e) {
                    // The terminated statement ends exceptionally; that is the expected end.
                }
                return null;
            });
        }
        step.accept("clear the build's Liquibase lock", () -> {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.clearConcurrentIndexBuildLock(su);
            }
            return null;
        });
        step.accept("drop " + targetIndex, () -> {
            dropIfExists(targetIndex);
            return null;
        });
        if (primary == null && first[0] != null) {
            throw first[0] instanceof Exception e ? e : new IllegalStateException(first[0]);
        }
    }

    /** End every backend whose application_name is {@code appName}; none is not an error. */
    private Object terminateBackendsNamed(String appName) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var pid = DSL.field(DSL.name("pid"), Integer.class);
            DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, pid))
                .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                .where(DSL.field(DSL.name("application_name"), String.class).eq(appName))
                .and(pid.ne(DSL.function("pg_backend_pid", Integer.class)))
                .fetch();
        }
        return null;
    }

    private void dropIfExists(String index) throws Exception {
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.dropIndexIfExists(su, DSL.name("nexus", index));
        }
    }

    /**
     * With the TARGET collection's index not valid: the real router set sends the arm down the widest walk, a stale
     * set that still claims the index sends it down the serving walk, and both return rows. The second also
     * samples, and the planner skips an index that is not valid. With no valid id index the by-id statement on this
     * fixture reads the target exact through the leaf's id key ({@code <leaf>_cid_uq}) and sorts (order 1), not the
     * leaf's own HNSW index the name statement walked: the check reads used=false and names the id key, and the
     * stale arm's recall is 1.0.
     */
    private void degradedArmsReturnRows(String state, String hnswIndex) {
        int k = 40;
        String idKey = leaf + "_cid_uq";
        assertThat(search(realRepo(neverSample()), TARGET, 0, k)).as("%s: real set, ef 1000 walk", state).hasSize(k);

        int before = checkMessages().size();
        CapturingPlans plans = new CapturingPlans();
        PgVectorRepository stale = claimingRepo(new PciPlanCheck(1, plans));
        assertThat(search(stale, TARGET, 0, k)).as("%s: stale set, serving walk", state).hasSize(k);
        assertThat(plans.plans).hasSize(1);
        assertThat(plans.plans.get(0)).as("%s: the planner skips the index that is not valid and reads through the id key", state)
            .doesNotContain(targetIndex).contains("Index Scan using " + idKey);
        assertThat(checkMessages().subList(before, checkMessages().size())).anySatisfy(m -> assertThat(m)
            .contains("event=pci_plan_check").contains("used=false")
            .contains("index=" + targetIndex).contains("collection=" + TARGET)
            .as("a used=false line says what the planner chose instead").contains("top=\"")
            .contains(idKey));
        assertThat(min(recalls(claimingRepo(neverSample()), k))).as("%s: an exact read, recall 1.0 at k=%d", state, k).isEqualTo(1.0);
    }

    // -- 4. the sampling cadence ----------------------------------------------------------------------------

    @Test
    @Order(6)
    void theCheckSamplesOneIndexedHnswArmInN_andNothingElse() {
        AtomicInteger explains = new AtomicInteger();
        PciPlanCheck check = new PciPlanCheck(3, (ctx, q) -> {
            explains.incrementAndGet();
            return "stub plan";
        });
        PgVectorRepository claiming = claimingRepo(check);

        for (int i = 0; i < 7; i++) {
            assertThat(search(claiming, SMALL, i % QUERIES, 20)).hasSize(20);
        }
        assertThat(explains.get()).as("arms 3 and 6 of 7 are sampled, a counter and not a coin").isEqualTo(2);

        // Not counted: a collection with no valid index (the real set has none for SMALL), a statement over
        // several collections, and an arm the router sends exact.
        PgVectorRepository real = new PgVectorRepository(scope, embedder, embedder, PciIndexSet.NONE, check);
        for (int i = 0; i < 6; i++) {
            assertThat(search(real, SMALL, 0, 20)).hasSize(20);
        }
        for (int i = 0; i < 6; i++) {
            assertThat(claiming.searchWithTokens(TENANT, "q0", List.of(SMALL, TARGET), 20, null, false).value())
                .hasSize(20);
        }
        PgSession.overrideSearchExactMaxRowsForTests(100_000);
        for (int i = 0; i < 6; i++) {
            assertThat(search(claiming, SMALL, 0, 20)).hasSize(20);
        }
        assertThat(explains.get()).as("no sample from an unindexed, multi-collection or exact-routed arm").isEqualTo(2);

        PgSession.overrideSearchExactMaxRowsForTests(ROUTER_T);
        assertThat(search(claiming, SMALL, 0, 20)).hasSize(20);
        assertThat(search(claiming, SMALL, 0, 20)).hasSize(20);
        assertThat(explains.get()).as("the exact-routed arms did not advance the counter: the 9th sampled arm is sampled")
            .isEqualTo(3);
    }

    // -- 5. a failed EXPLAIN never fails the arm ------------------------------------------------------------

    @Test
    @Order(7)
    void aFailedExplainAbortsItsSavepointOnly_theArmStillReturnsRows() {
        AtomicInteger calls = new AtomicInteger();
        // A real error on the arm's own connection: after it the transaction is aborted (25P02 on the next
        // statement) unless the failure was rolled back to a savepoint.
        PciPlanCheck check = new PciPlanCheck(1, (ctx, q) -> {
            calls.incrementAndGet();
            ctx.select(DSL.field("1/0", Integer.class)).fetch();
            return "unreachable";
        });
        PgVectorRepository repo = claimingRepo(check);

        List<Map<String, Object>> rows = search(repo, SMALL, 0, 40);

        assertThat(calls.get()).as("the EXPLAIN ran and failed").isEqualTo(1);
        assertThat(rows).as("the arm's statement ran after the failed EXPLAIN").hasSize(40);
        assertThat(checkMessages()).anySatisfy(m -> assertThat(m)
            .contains("event=pci_plan_check_failed").contains("index=" + smallIndex).contains("collection=" + SMALL));
        assertThat(checkMessages()).noneMatch(m -> m.contains("event=pci_plan_check ") && m.contains("used="));

        // The next arm is sampled again and returns rows: a failure is not sticky.
        assertThat(search(repo, SMALL, 1, 40)).hasSize(40);
        assertThat(calls.get()).isEqualTo(2);
    }

    @Test
    @Order(8)
    void aPlanSourceThatThrowsOutsideSqlAlsoLeavesTheArmIntact() {
        PciPlanCheck check = new PciPlanCheck(1, (ctx, q) -> {
            throw new IllegalStateException("plan source broke");
        });
        assertThat(search(claimingRepo(check), SMALL, 0, 40)).hasSize(40);
        assertThat(checkMessages()).anySatisfy(m -> assertThat(m).contains("event=pci_plan_check_failed"));
    }

    @Test
    @Order(9)
    void theSamplingIntervalMustBePositive() {
        assertThatThrownBy(() -> new PciPlanCheck(0, (ctx, q) -> "")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new PciPlanCheck(-1, (ctx, q) -> "")).isInstanceOf(IllegalArgumentException.class);
    }
    // -- 6. the cadence a deployment gets: production() and the per-index triggers -----------------------------

    private static final class MutableClock extends Clock {
        private volatile Instant now;

        MutableClock(Instant now) {
            this.now = now;
        }

        void advance(Duration d) {
            now = now.plus(d);
        }

        @Override public java.time.ZoneId getZone() {
            return java.time.ZoneOffset.UTC;
        }

        @Override public Clock withZone(java.time.ZoneId zone) {
            return this;
        }

        @Override public Instant instant() {
            return now;
        }
    }

    private long planCheckLines() {
        return checkMessages().stream().filter(m -> m.contains("event=pci_plan_check ")).count();
    }

    @Test
    @Order(10)
    void theProductionCheck_explainsTheFirstArmOfAnIndexWithTheRealExplain_andNotTheNextOnes() throws Exception {
        ensureTargetIndex();
        PgVectorRepository repo = realRepo(PciPlanCheck.production());
        long before = planCheckLines();

        for (int i = 0; i < 4; i++) {
            assertThat(search(repo, TARGET, i, 40)).hasSize(40);
        }

        assertThat(planCheckLines() - before).as("four arms of one index in one quarter hour: the first only")
            .isEqualTo(1);
        assertThat(checkMessages()).anySatisfy(m -> assertThat(m)
            .contains("event=pci_plan_check").contains("used=true").contains("index=" + targetIndex));
    }

    @Test
    @Order(11)
    void eachIndexIsSampledOnItsFirstArm_thenOncePerInterval_andAnIndexTheSetRegainedAtOnce() {
        var clock = new MutableClock(Instant.parse("2026-10-10T08:00:00Z"));
        AtomicInteger explains = new AtomicInteger();
        PciPlanCheck check = new PciPlanCheck(1_000_000, Duration.ofMinutes(15), clock, (ctx, q) -> {
            explains.incrementAndGet();
            return "stub plan";
        });
        PgVectorRepository claiming = claimingRepo(check);

        for (int i = 0; i < 5; i++) {
            assertThat(search(claiming, SMALL, i, 20)).hasSize(20);
        }
        assertThat(explains.get()).as("five arms of SMALL: its first only").isEqualTo(1);

        assertThat(search(claiming, TARGET, 0, 20)).hasSize(20);
        assertThat(explains.get()).as("the first arm of a second index").isEqualTo(2);

        clock.advance(Duration.ofMinutes(16));
        assertThat(search(claiming, SMALL, 0, 20)).hasSize(20);
        assertThat(search(claiming, SMALL, 1, 20)).hasSize(20);
        assertThat(explains.get()).as("sixteen minutes on, one more arm of SMALL").isEqualTo(3);
    }

    @Test
    @Order(12)
    void aSampledArmsExplainIsNotCountedAsItsStatementTime() throws Exception {
        ensureTargetIndex();
        // 3000 ms of EXPLAIN against a 1500 ms bound: a slow 2-vCPU runner would have to take 1.5 s for one HNSW arm
        // for the statement time to reach the bound, where the old 1500/750 pair needed only 0.75 s.
        long sleepMillis = 3000;
        AtomicInteger explains = new AtomicInteger();
        PciPlanCheck slow = new PciPlanCheck(1, Duration.ofMinutes(15), Clock.systemUTC(), (ctx, q) -> {
            explains.incrementAndGet();
            try {
                Thread.sleep(sleepMillis);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException(e);
            }
            return ctx.explain(q).plan();
        });
        Logger repoLogger = (Logger) LoggerFactory.getLogger(PgVectorRepository.class);
        ListAppender<ILoggingEvent> repoLogs = new ListAppender<>();
        repoLogs.list = new CopyOnWriteArrayList<>();
        repoLogs.start();
        repoLogger.addAppender(repoLogs);
        try {
            realRepo(slow).searchPerCollection(TENANT, "q0", List.of(TARGET), 40, 40, null, null, false);
        } finally {
            repoLogger.detachAppender(repoLogs);
            repoLogs.stop();
        }

        assertThat(explains.get()).as("the arm was sampled, and the sample took over a second").isEqualTo(1);
        String phases = repoLogs.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.contains("event=search_per_collection_arm_phases")).findFirst().orElseThrow();
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("max_hnsw_statement_ms=(\\d+)").matcher(phases);
        assertThat(m.find()).as(phases).isTrue();
        assertThat(Long.parseLong(m.group(1)))
            .as("the arm's own statement, not the %d ms EXPLAIN that ran before it (%s)", sleepMillis, phases)
            .isLessThan(sleepMillis / 2);
    }

    /**
     * Retired: the name family's "an index under another hash is matched by the name the set holds" has no id counterpart, because no
     * production path makes an id-predicate index under a name other than {@link PciCatalog#indexNameById}. The one creator is
     * {@code PciBuilderSession.Pass.build} (PciBuilderSession.java:642-649): it names an id build {@code indexNameById(model, tenant, id)}
     * and refuses a name {@code isBuilderName} rejects; REINDEX and the remedy's rebuild keep the index's name (PciBuilderSession.java:934,
     * :987-996); {@code indexNameById} hashes only the model, the tenant, a domain tag and the id, with no configuration hash, unchanged
     * since RDR-229 P3.4 (b3798288fe); no changelog creates an id-predicate {@code pci_} index; a REINDEX leftover is read by
     * {@code leftoverCollectionId}. So {@code idOfBuilderIndex} (PciCatalog.java:1090-1117) leaves any other name unparsed by design:
     * this test pins that an operator's odd-named id index is not attributed and not routed to, and search still returns rows.
     */
    @Test
    @Order(13)
    void anIdIndexUnderANonBuilderName_staysUnparsed_andIsNotRouted() throws Exception {
        String odd = "pci_" + "0".repeat(24);
        assertThat(odd).isNotEqualTo(smallIndex);
        buildIndexNamed(odd, smallId);
        try {
            assertThat(sweep.refresh()).isTrue();
            assertThat(indexIsValid(odd)).as("the odd-named index is built and valid").isTrue();
            assertThat(sweep.hasValidIdIndex(MODEL, TENANT, smallId)).as("not the builder's name: not attributed to the id").isFalse();
            assertThat(sweep.validIdIndex(MODEL, TENANT, smallId)).isEmpty();
            assertThat(search(realRepo(neverSample()), SMALL, 0, 40)).as("no index routed: the widest walk still returns rows").hasSize(40);
        } finally {
            dropIfExists(odd);
            assertThat(sweep.refresh()).isTrue();
        }
    }

    private String pgvectorVersion() {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(DSL.field(DSL.name("extversion"), String.class))
                .from(DSL.table(DSL.name("pg_catalog", "pg_extension")))
                .where(DSL.field(DSL.name("extname"), String.class).eq("vector")).fetchOne(0, String.class);
        } catch (java.sql.SQLException e) {
            return "unknown (" + e.getClass().getSimpleName() + ")";
        }
    }

    // -- 14+. the recall canary (RDR-230 P1.3, nexus-4lnn1.1.4) -------------------------------------------------

    /** The gate the canary's id targets are read through: latched, as the reconciler's is when it makes an id target. */
    static final dev.nexus.service.datamove.Gate3 LATCHED = () -> true;

    /** An id target, as the reconciler makes one once gate 3 has latched: the fixture's indexes are the id-predicate ones. */
    private PciCanary.Target canaryTarget(String collection, String index) {
        return new PciCanary.Target("nexus." + leaf, TENANT, MODEL, collection, index, collectionId(collection));
    }

    /** The serving repository over the real sweep, with a real EXPLAIN source for the canary's forced plan check. */
    private PgVectorRepository canaryRepo() {
        return realRepo(new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
    }

    private static List<PciQueryRingReader.RingEntry> ringOf(List<float[]> vectors) {
        return vectors.stream()
            .map(v -> new PciQueryRingReader.RingEntry(MODEL, v, java.time.OffsetDateTime.now())).toList();
    }

    private PciCanary canary(PgVectorRepository repo, List<float[]> ring) {
        return new PciCanary((t, c) -> ringOf(ring), repo.canaryStatements(LATCHED));
    }

    private ListAppender<ILoggingEvent> captureCanaryLogs() {
        Logger l = (Logger) LoggerFactory.getLogger(PciCanary.class);
        var appender = new ListAppender<ILoggingEvent>();
        appender.start();
        l.addAppender(appender);
        return appender;
    }

    private static void releaseCanaryLogs(ListAppender<ILoggingEvent> appender) {
        ((Logger) LoggerFactory.getLogger(PciCanary.class)).detachAppender(appender);
        appender.stop();
    }

    /** Test 1: a fresh, correctly built index reads green, and the canary's figure is the one an independent count gives. */
    @Test
    @Order(14)
    void canary_isGreenOnAFreshIndex_andItsMeanIsTheIndependentlyCountedRecall() throws Exception {
        ensureTargetIndex();
        PgVectorRepository repo = canaryRepo();
        long hnswBefore = PgVectorRepository.routedHnswCount();
        List<float[]> ring = queries.subList(0, 10);

        PciCanary.Result r = canary(repo, ring).run(canaryTarget(TARGET, targetIndex), "after_build");

        assertThat(r.state()).as(PciCanary.line(r)).isEqualTo(PciCanary.State.GREEN);
        assertThat(r.queries()).isEqualTo(10);
        assertThat(r.top1Misses()).isZero();
        assertThat(r.minRecall()).isGreaterThanOrEqualTo(TARGET_RECALL);
        assertThat(PgVectorRepository.routedHnswCount() - hnswBefore)
            .as("fifty HNSW statements went through the serving path (the exact ones are counted apart)")
            .isGreaterThanOrEqualTo(50);
        // The same figure, counted from the fixture's own vectors through the existing search path.
        double sum = 0;
        for (int k : KS) {
            for (int i = 0; i < 10; i++) {
                sum += recall(repo, i, k);
            }
        }
        assertThat(r.meanRecall()).isCloseTo(sum / (10 * KS.length), org.assertj.core.data.Offset.offset(0.002));
        System.out.println("PCI-CANARY fresh-index " + PciCanary.line(r));
    }

    /** Test 2: the serving path forced to a degraded walk (the existing ef floor and scan budget seams) reads red. */
    @Test
    @Order(15)
    void canary_isRed_whenTheServingPathIsForcedToADegradedWalk() throws Exception {
        ensureTargetIndex();
        PgVectorRepository repo = canaryRepo();
        PciCanary canary = canary(repo, queries.subList(0, 10));
        assertThat(canary.run(canaryTarget(TARGET, targetIndex), "daily").state())
            .as("the same canary on the same index, undegraded, is green").isEqualTo(PciCanary.State.GREEN);
        PciCanary.Result r;
        PgSession.overrideEfSearchFloorForTests(1);
        PgSession.overrideScanBudgetForTests(30, 1);
        try {
            r = canary.run(canaryTarget(TARGET, targetIndex), "vacuum");
        } finally {
            PgSession.resetScanBudgetForTests();
            PgSession.resetEfSearchFloorForTests();
        }

        assertThat(r.state()).as(PciCanary.line(r)).isEqualTo(PciCanary.State.RED);
        assertThat(r.meanRecall()).isLessThan(0.99);
        assertThat(r.queries()).isEqualTo(10);
        assertThat(r.redSample()).as("a red run keeps its queries").hasSize(10);
        System.out.println("PCI-CANARY degraded " + PciCanary.line(r));
    }

    /** Test 3: two queries in the ring. */
    @Test
    @Order(16)
    void canary_isUnmeasuredNoQueries_withTwoRingQueries_andRunsNoStatement() throws Exception {
        ensureTargetIndex();
        PgVectorRepository repo = canaryRepo();
        long hnswBefore = PgVectorRepository.routedHnswCount();
        long exactBefore = PgVectorRepository.routedExactCount();

        PciCanary.Result r = canary(repo, queries.subList(0, 2)).run(canaryTarget(TARGET, targetIndex), "after_build");

        assertThat(r.state()).isEqualTo(PciCanary.State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("no_queries");
        assertThat(r.queries()).isEqualTo(2);
        assertThat(PciCanary.line(r)).contains("queries=2");
        assertThat(PgVectorRepository.routedHnswCount()).isEqualTo(hnswBefore);
        assertThat(PgVectorRepository.routedExactCount()).isEqualTo(exactBefore);
    }

    /**
     * Test 4: the planner does not use the index. The router set claims a valid index for the small collection and none
     * exists, so the statement walks the leaf; the plan is the planner's own.
     */
    @Test
    @Order(17)
    void canary_isUnmeasuredIndexNotUsed_whenThePlannerDoesNotUseTheIndex_andWarnsWithTheTopNode() throws Exception {
        assertThat(indexIsValid(smallIndex)).as("no index for the small collection: the planner has none to use").isNull();
        PgVectorRepository claiming = new PgVectorRepository(scope, embedder, embedder, CLAIMS_EVERY,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
        var logs = captureCanaryLogs();
        PciCanary.Result r;
        try {
            r = canary(claiming, queries.subList(0, 5)).run(canaryTarget(SMALL, smallIndex), "daily");
        } finally {
            releaseCanaryLogs(logs);
        }

        assertThat(r.state()).isEqualTo(PciCanary.State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("index_not_used");
        assertThat(r.queries()).isEqualTo(5);
        assertThat(logs.list).anySatisfy(e -> {
            assertThat(e.getLevel().toString()).isEqualTo("WARN");
            assertThat(e.getFormattedMessage()).contains("event=pci_canary_index_not_used")
                .contains("index=" + smallIndex).contains("top=\"").contains("scans=\"");
        });
        System.out.println("PCI-CANARY not-used " + logs.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.contains("index_not_used")).findFirst().orElse("?"));
    }

    /** Test 5: a canary statement takes a search permit. */
    @Test
    @Order(18)
    void canary_statementsTakeASearchPermit_andGiveItBack() throws Exception {
        ensureTargetIndex();
        PgVectorRepository repo = canaryRepo();
        int permits = PgVectorRepository.fanoutArmPermits(System.getenv(PgVectorRepository.FANOUT_ARM_PERMITS_ENV),
            scope.poolSize());
        scope.replaceFanoutArmGateForTests(1);
        java.util.concurrent.Semaphore gate = scope.fanoutArmGate(1);
        long hnswBefore = PgVectorRepository.routedHnswCount();
        try {
            gate.acquire();
            PciCanary shortWait = new PciCanary((t, c) -> ringOf(queries.subList(0, 5)),
                repo.canaryStatements(Duration.ofMillis(200), LATCHED));

            PciCanary.Result blocked = shortWait.run(canaryTarget(TARGET, targetIndex), "daily");

            assertThat(blocked.state()).as("the only permit is held: the statement waits and gives up")
                .isEqualTo(PciCanary.State.UNMEASURED);
            assertThat(blocked.reason()).isEqualTo("error");
            assertThat(PgVectorRepository.routedHnswCount()).as("no statement ran").isEqualTo(hnswBefore);
            gate.release();

            PciCanary.Result free = shortWait.run(canaryTarget(TARGET, targetIndex), "daily");

            assertThat(free.state()).as(PciCanary.line(free)).isEqualTo(PciCanary.State.GREEN);
            assertThat(gate.availablePermits()).as("every statement gave its permit back").isEqualTo(1);
        } finally {
            scope.replaceFanoutArmGateForTests(permits);
        }
    }

    /**
     * Test 6 (gate finding S4, the small-sample red rule): three queries, one of them far from the collection, on a
     * fresh index. The rule stands as written (three queries minimum, red on mean below 0.99 or any top-1 miss), and
     * the verdict on this fixture is NOT stable: the leaf's HNSW graph is one random draw per build (pgvector draws its
     * levels from the server's own random state, which no session can seed), and with two near queries and one far
     * one a single weak (query, k) cell moves a three-query mean across 0.99. Builds on chas lab-l (2026-11-05) read
     * green at 0.9988 and red at 0.9856 and 0.9843; Service CI on 589ce8150 (2026-11-08) read red at 0.9335 with the
     * far query at 0.7833, below the 0.95 floor this test once asserted. So the test pins what holds on every draw:
     * the verdict is the rule applied to the canary's own figures (the rule itself is pinned case by case in
     * PciCanaryTest), and the canary's mean and min are the ones a second count gives on the same index (its own
     * exact top-k and arithmetic; the HNSW retrieval is the same engine path). It pins no colour and no recall floor.
     * Canary sensitivity is test 2's and near-query index health is tests 1 and 5's; no test pins far-query recall,
     * which is a draw on this fixture. The canary's line prints first and every assert names it; every cell and the
     * pgvector version print before the counted-figure asserts, so a red in CI carries its own evidence. The first
     * cloud {@code queries=} readings decide whether one far query turns a healthy production index red.
     */
    @Test
    @Order(19)
    void canary_s4Pin_threeQueriesOneFar_freshIndex_verdictFollowsTheRule_andItsMeanIsTheIndependentlyCountedRecall()
        throws Exception {
        ensureTargetIndex();
        PgVectorRepository repo = canaryRepo();
        Random far = new Random(4242);
        float[] farQuery = toFloats(normalize(gauss(far)));
        embedder.byText.put("far", farQuery);
        List<float[]> ring = List.of(queries.get(0), queries.get(1), farQuery);

        PciCanary.Result r = canary(repo, ring).run(canaryTarget(TARGET, targetIndex), "after_build");

        System.out.println("PCI-CANARY S4 " + PciCanary.line(r));
        assertThat(r.queries()).isEqualTo(3);
        assertThat(r.state()).as(PciCanary.line(r)).isIn(PciCanary.State.GREEN, PciCanary.State.RED);
        boolean red = r.meanRecall() < 0.99 || r.top1Misses() > 0;
        assertThat(r.state() == PciCanary.State.RED).as("the rule, applied to " + PciCanary.line(r)).isEqualTo(red);
        // The same figures, counted from the fixture's own vectors through the existing search path.
        double sum = 0;
        double low = 1;
        StringBuilder cells = new StringBuilder();
        for (int k : KS) {
            double[] row = {recall(repo, 0, k), recall(repo, 1, k), recallOf(repo, "far", farQuery, k)};
            cells.append(" k").append(k).append('=').append(Arrays.toString(row));
            for (double c : row) {
                sum += c;
                low = Math.min(low, c);
            }
        }
        System.out.println("PCI-CANARY S4 cells" + cells + " pgvector=" + pgvectorVersion());
        // A row at the k-th distance can rank either side between the server's float distance and this count's
        // double one, in any of the 15 cells; the mean admits two such rows at the smallest k (2/40/15 = 0.0033).
        assertThat(r.meanRecall()).as("the canary's mean is the counted one")
            .isCloseTo(sum / (3 * KS.length), org.assertj.core.data.Offset.offset(0.004));
        // the min is one (query, k) cell, where a row at the k-th distance can rank either side between the
        // server's float distance and this count's double one: one row at the smallest k
        assertThat(r.minRecall()).as("the canary's min is the counted one")
            .isCloseTo(low, org.assertj.core.data.Offset.offset(1.0 / KS[0]));
    }

    /**
     * nexus-enew7: a canary statement reports the ef its settings batch set, and the ef diagnosis relies on it. On a real
     * indexed collection a page of 120 runs at the serving ef and a page of 1000 at the widest, with a plan that names the
     * index; the same collection with no valid index in the router's set walks at the widest ef whatever the page size, and
     * says so ({@code walkedWide}), which is what the diagnosis refuses to label as the serving ef.
     */
    @Test
    @Order(20)
    void canaryStatements_reportTheEfTheStatementRanWith() throws Exception {
        ensureTargetIndex();
        PciCanary.Target target = canaryTarget(TARGET, targetIndex);

        PciCanary.Statements statements = canaryRepo().canaryStatements(LATCHED);
        PciCanary.Leg serving = statements.hnsw(target, queries.get(0), 120, false);
        PciCanary.Leg wide = statements.hnsw(target, queries.get(0), PciCanaryEfDiagnosis.WIDE_PAGE, true);

        assertThat(serving.routedExact()).isFalse();
        assertThat(serving.efSearch()).as("the serving floor, not the widest").isEqualTo(PgSession.efSearchFor(120));
        assertThat(serving.walkedWide()).isFalse();
        assertThat(wide.routedExact()).isFalse();
        assertThat(wide.efSearch()).isEqualTo(PgSession.EF_SEARCH_WIDEST);
        // The widest page (WIDE_PAGE, 1000 rows) is a third of the 3000-row target: the planner reads the target exact through the
        // leaf's id key and sorts, which it prices under walking the id index for 1000 rows. PciRedRemedyMeasurementTest pins the id index for this
        // page on a 110,000-row collection, where a flip to the exact read would be a regression.
        assertThat(wide.plan()).as("the wide page over 3000 rows is an exact read through the id key, not the id index")
            .contains("Index Scan using " + leaf + "_cid_uq");

        PciCanary.Leg unindexed = new PgVectorRepository(scope, embedder, embedder, (m, t, c) -> false,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()))
            .canaryStatements(LATCHED).hnsw(target, queries.get(0), 120, false);
        assertThat(unindexed.walkedWide()).as("no valid index in the router's set: the single-collection rule").isTrue();
        assertThat(unindexed.efSearch()).as("a page of 120 at the widest ef: not the serving ef").isEqualTo(PgSession.EF_SEARCH_WIDEST);
    }

    // -- 21. two collections in one by-id statement ---------------------------------------------------------------

    /**
     * Critique S2 (nexus-p2m1x.35): a search over two collections is one by-id statement, {@code collection_id = ANY(a, b)}, which no
     * per-collection partial index serves. With both collections id-indexed, its recall at k=40 against the exact top 40 of the union
     * must still meet the target: multi-collection search keeps its recall on the id path.
     */
    @Test
    @Order(21)
    void twoCollectionsInOneByIdStatement_keepTheirRecall_againstTheExactUnion() throws Exception {
        ensureTargetIndex();
        buildIndex(SMALL);
        try {
            assertThat(sweep.refresh()).isTrue();
            assertThat(sweep.hasValidIdIndex(MODEL, TENANT, smallId)).as("both collections id-indexed").isTrue();
            Map<String, float[]> union = new LinkedHashMap<>(targetVectors);
            union.putAll(smallVectors);
            PgVectorRepository repo = realRepo(neverSample());
            int k = 40;
            double[] r = new double[QUERIES];
            for (int i = 0; i < QUERIES; i++) {
                float[] q = queries.get(i);
                Set<String> got = repo.searchWithTokens(TENANT, "q" + i, List.of(TARGET, SMALL), k, null, false).value().stream()
                    .map(row -> (String) row.get("id")).collect(Collectors.toSet());
                Set<String> exact = union.entrySet().stream()
                    .sorted((a, b) -> Double.compare(1 - dot(a.getValue(), q), 1 - dot(b.getValue(), q)))
                    .limit(k).map(Map.Entry::getKey).collect(Collectors.toSet());
                r[i] = (double) got.stream().filter(exact::contains).count() / k;
            }
            System.out.printf("PCI-TWO-COLLECTIONS k=%d mean=%.4f min=%.4f%n", k, mean(r), min(r));
            assertThat(mean(r)).as("mean recall at k=%d over TARGET and SMALL", k).isGreaterThanOrEqualTo(TARGET_RECALL);
            assertThat(min(r)).as("worst query at k=%d over TARGET and SMALL", k).isGreaterThanOrEqualTo(TARGET_RECALL);
        } finally {
            dropIfExists(smallIndex);
            assertThat(sweep.refresh()).isTrue();
        }
    }

}
