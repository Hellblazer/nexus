// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.binding.Vector;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Choice;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Remedy;
import org.jooq.JSONB;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.random.RandomGenerator;
import java.util.stream.Collectors;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-enew7 step 2, against a real PostgreSQL in production's shape: an index the red-canary REINDEX leaves red, and what the
 * remedies ({@link PciRedRemedyPolicy}) do about it. The canary is the real one, over the serving statement path, measuring a
 * ring of query vectors that sit off the documents' manifold ({@link PciRedFixtureData}); nothing here is scripted but the clock.
 *
 * <p><b>How the index stays red after the REINDEX.</b> A REINDEX rebuilds at the options the index has, so an index built weak
 * (m {@value #WEAK_M}, ef_construction {@value #WEAK_EF_CONSTRUCTION}, made the way an operator or an older engine would) is
 * rebuilt weak, and the serving ef is pinned low ({@value #EF_FLOOR}) so that a few thousand rows leave a graph this weak room
 * to be wrong, as 110 thousand rows do at production's m 16 and ef 600. The first test says it plainly: the fixture's canary
 * reads red before and after the REINDEX, and green on a strong index of the same rows (the control).
 */
@Tag("integration")
class PciRedRemedyIntegrationTest extends PciIdIndexSupport {

    static final int DIM = 384;
    static final int ROWS = Integer.getInteger("enew7.rows", 8000);
    static final int WEAK_M = Integer.getInteger("enew7.weak.m", 4);
    static final int WEAK_EF_CONSTRUCTION = Integer.getInteger("enew7.weak.efc", 8);
    static final int EF_FLOOR = Integer.getInteger("enew7.ef", 40);
    static final double OFF_SHARE = Double.parseDouble(System.getProperty("enew7.share", "0.05"));
    static final PciSettings ON = new PciSettings(true, B, 600, 16);

    /**
     * The rebuild tests' target, set through the policy seam. Probed at this fixture's size (8000 rows, 384 dimensions, ef 40, 10
     * off-manifold queries): (16,100) reads green; (16,64) is pgvector's default, which the anchor records as no build; and
     * (20,80), (24,100) and (32,200) read {@code unmeasured index_not_used}, the planner pricing those graphs above a scan at
     * this size.
     */
    static final PciCatalog.BuildParams STRONG = new PciCatalog.BuildParams(16, 100);

    ListAppender<ILoggingEvent> appender;

    @BeforeEach
    void captureAndPin() {
        appender = new ListAppender<>();
        appender.start();
        for (Class<?> c : List.of(PciReconciler.class, PciBuilderSession.class, PciReindexPhase.class, PciAnchorLedger.class)) {
            var logger = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(c);
            logger.setLevel(Level.DEBUG);
            logger.addAppender(appender);
        }
        PgSession.overrideSearchExactMaxRowsForTests(100);   // the router sends the statement down HNSW, where an index can be used
        PgSession.overrideEfSearchFloorForTests(EF_FLOOR);
    }

    @AfterEach
    void unpin() {
        for (Class<?> c : List.of(PciReconciler.class, PciBuilderSession.class, PciReindexPhase.class, PciAnchorLedger.class)) {
            ((ch.qos.logback.classic.Logger) LoggerFactory.getLogger(c)).detachAppender(appender);
        }
        PgSession.resetEfSearchFloorForTests();
        PciRedRemedyPolicy.resetForTests();
    }

    long logged(String needle) {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(l -> l.contains(needle)).count();
    }

    // -- the fixture ---------------------------------------------------------------------------------------------

    /** The real clock, moved forward by the test (see PciReindexIntegrationTest: row stamps are the database's). */
    static final class MovingClock extends Clock {
        private volatile Instant now = Instant.now();

        void advance(Duration d) {
            now = now.plus(d);
        }

        @Override public java.time.ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override public Clock withZone(java.time.ZoneId zone) {
            return this;
        }

        @Override public Instant instant() {
            return now;
        }
    }

    /** Query text to vector; the repository embeds a query through this. */
    static final class QueryEmbedder implements Embedder {
        final Map<String, float[]> byText = new LinkedHashMap<>();

        @Override
        public List<float[]> embed(List<String> texts) {
            return texts.stream().map(t -> byText.get(t).clone()).toList();
        }
    }

    /** One tenant with one collection of {@link #ROWS} documents and the ring of off-manifold queries. */
    final class Fixture {
        final String tenant;
        final String collection;
        final String index;
        final String leaf;
        final List<float[]> docs;
        final String[] hex = new String[ROWS];
        final List<float[]> ring;
        final MovingClock clock = new MovingClock();
        final QueryEmbedder embedder = new QueryEmbedder();
        final PciIndexSweep sweep;
        final PgVectorRepository repo;
        final PciReconciler reconciler;
        final PciCanary canary;

        Fixture(String tag) throws Exception {
            this.tenant = newTenant(tag);
            this.collection = name(tag);
            this.index = PciCatalog.indexName(M384, tenant, collection);
            this.leaf = PciCatalogIntegrationTest.leafName(M384, tenant);
            var data = new PciRedFixtureData(DIM, 99);
            this.docs = data.documents(ROWS, 1, 0.5, 0.05);
            this.ring = data.offManifoldQueries(PciCanaryPolicy.MAX_QUERIES, 5, OFF_SHARE);
            for (int i = 0; i < ring.size(); i++) {
                embedder.byText.put("q" + i, ring.get(i));
            }
            insertDocuments();
            this.sweep = PciIndexSweep.create(svcDs, ON);
            this.repo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder, sweep,
                new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
            this.canary = new PciCanary((t, c) -> ring.stream()
                .map(v -> new PciQueryRingReader.RingEntry(M384, v, OffsetDateTime.now())).toList(), repo.canaryStatements());
            this.reconciler = new PciReconciler(catalog::read,
                new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON), sweep, ON, clock,
                PciReconciler.SET_LOCAL_TENANT, PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60),
                RandomGenerator.getDefault(), leafTenants -> 0, new PciCanarySchedule(canary, clock, System::nanoTime));
            this.canary.diagnoseRedWith(PciCanaryEfDiagnosis.anchors(reconciler.ledger));
        }

        private void insertDocuments() throws Exception {
            asSuperuser(su -> {
                PgContainerHelper.insertCollection(su, tenant, collection, M384);
                return null;
            });
            asSuperuser(su -> {
                for (int from = 0; from < ROWS; from += 250) {
                    var step = su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH,
                        CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_384, CHUNKS.METADATA);
                    for (int i = from; i < Math.min(ROWS, from + 250); i++) {
                        hex[i] = Chash.ofText(tenant + "/" + collection + "/" + i).toHex();
                        step = step.values(tenant, collection, Chash.fromHex(hex[i]).toBytes(), M384, "row " + i,
                            Vector.of(docs.get(i)), JSONB.jsonb("{}"));
                    }
                    step.onConflictDoNothing().execute();
                }
                // the search returns only chunks a catalog document owns
                for (int from = 0; from < ROWS; from += 4000) {
                    PgContainerHelper.ownChunks(su, tenant, collection, Arrays.copyOfRange(hex, from, Math.min(ROWS, from + 4000)));
                }
                return null;
            });
            stamp(tenant, collection);
            try (Connection su = pg.createConnection("")) {
                su.setAutoCommit(true);
                // Statistics, so the planner prices the partial HNSW index against the primary key (see PciIdCanaryIntegrationTest).
                for (String table : List.of("chunks", "catalog_documents", "catalog_document_chunks", "catalog_collections")) {
                    PgContainerHelper.analyzeTable(su, org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("nexus", table)));
                }
            }
        }

        /** The index an operator (or an older engine) would have built, at {@code m} and {@code efConstruction}, under the engine's name. */
        void buildIndex(int m, int efConstruction) throws Exception {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.createBuilderHnswIndexConcurrently(su, "nexus", leaf, index, "embedding_384", collection, m,
                    efConstruction);
            }
            assertThat(sweep.refresh()).isTrue();
        }

        void dropIndex() throws Exception {
            dropIndexNamed(PciRedRemedyIntegrationTest.this, index);
            assertThat(sweep.refresh()).isTrue();
        }

        PciCanary.Target target() {
            return new PciCanary.Target("nexus." + leaf, tenant, M384, collection, index);
        }

        PciCanary.Result measure() {
            return canary.run(target(), "probe");
        }

        PciCatalog.Anchor anchor() {
            return catalog.read().anchor(M384, tenant, collection).orElseThrow();
        }

        String reloptions() throws Exception {
            return reloptionsOf(PciRedRemedyIntegrationTest.this, index);
        }

        /** The exact top-{@code k} of query {@code i}, by brute force over the documents (cosine distance is 1 - dot on unit vectors). */
        Set<String> exactTop(int i, int k) {
            float[] q = ring.get(i);
            Integer[] order = new Integer[ROWS];
            double[] dist = new double[ROWS];
            for (int d = 0; d < ROWS; d++) {
                order[d] = d;
                double dot = 0;
                float[] v = docs.get(d);
                for (int x = 0; x < DIM; x++) {
                    dot += (double) v[x] * q[x];
                }
                dist[d] = 1 - dot;
            }
            Arrays.sort(order, (a, b) -> Double.compare(dist[a], dist[b]));
            return Arrays.stream(order).limit(k).map(d -> hex[d]).collect(Collectors.toSet());
        }

        /** Mean recall at {@code k} of the serving path (a real search) over the ring, against {@link #exactTop}. */
        double servedRecall(int k) {
            double sum = 0;
            for (int i = 0; i < ring.size(); i++) {
                Set<String> got = repo.searchWithTokens(tenant, "q" + i, List.of(collection), k, null, false).value().stream()
                    .map(r -> (String) r.get("id")).collect(Collectors.toSet());
                Set<String> exact = exactTop(i, k);
                sum += (double) got.stream().filter(exact::contains).count() / k;
            }
            return sum / ring.size();
        }

        /**
         * The passes that take a weak adopted index to a red-canary REINDEX: the first adopts it and measures it, the second reads
         * it; a day on, the third REINDEXes on the red canary and re-measures.
         */
        void reindexOnRed() {
            reconciler.reconcileOnce();
            reconciler.reconcileOnce();
            clock.advance(Duration.ofHours(25));
            reconciler.reconcileOnce();
        }

        PciCanary.Result latest() {
            return reconciler.canaryResults().get(index);
        }
    }

    // -- catalog reads, in the jOOQ DSL (the raw-SQL ratchet counts a string statement in a test) ------------------

    static void dropIndexNamed(PciIdIndexSupport support, String index) throws Exception {
        support.asSuperuser(su -> {
            // jOOQ renders DROP INDEX without the schema, so the index is found through the connection's search_path.
            su.select(DSL.function("set_config", org.jooq.impl.SQLDataType.VARCHAR, DSL.val("search_path"), DSL.val("nexus"),
                DSL.val(false))).fetch();
            su.dropIndex(DSL.name("nexus", index)).execute();
            return null;
        });
    }

    private static org.jooq.Table<?> pgClass() {
        return DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
    }

    static String reloptionsOf(PciIdIndexSupport support, String index) throws Exception {
        return support.asSuperuser(su -> su
            .select(DSL.function("array_to_string", org.jooq.impl.SQLDataType.VARCHAR, DSL.field(DSL.name("c", "reloptions")), DSL.val(",")))
            .from(pgClass()).where(DSL.field(DSL.name("c", "relname"), String.class).eq(index)).fetchOne(0, String.class));
    }

    static long indexBytes(PciIdIndexSupport support, String index) throws Exception {
        return support.asSuperuser(su -> su
            .select(DSL.function(DSL.name("pg_catalog", "pg_relation_size"), org.jooq.impl.SQLDataType.BIGINT,
                DSL.field(DSL.name("c", "oid"))))
            .from(pgClass()).where(DSL.field(DSL.name("c", "relname"), String.class).eq(index)).fetchOne(0, Long.class));
    }


    // -- the tests -----------------------------------------------------------------------------------------------

    /** The fixture itself: a weak index is red, a stronger one of the same rows is green, and a REINDEX leaves the weak one weak and red. */
    @Test
    void theFixture_aWeakIndexReadsRed_aStrongOneGreen_andTheRedCanaryReindexLeavesTheWeakOneRed() throws Exception {
        var fx = new Fixture("fixture");
        fx.buildIndex(16, 64);
        var control = fx.measure();
        assertThat(control.state()).as("control, same rows at production's build: " + PciCanary.line(control)).isEqualTo(State.GREEN);
        fx.dropIndex();

        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        var before = fx.measure();
        assertThat(before.state()).as(PciCanary.line(before)).isEqualTo(State.RED);

        fx.reindexOnRed();   // default policy: today's behaviour

        assertThat(logged("event=pci_reindex")).as("the REINDEX ran").isPositive();
        var after = fx.latest();
        assertThat(after.state()).as("red after the REINDEX: " + PciCanary.line(after)).isEqualTo(State.RED);
        assertThat(fx.reloptions()).as("a REINDEX keeps the weak options").contains("m=" + WEAK_M);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("recorded red_unfixed, as in step 1").isNotNull();
        assertThat(anchor.redUnfixed().reason()).as("no remedy ran: no reason").isNull();
        assertThat(anchor.buildParams()).as("adopted weak index: build params are read from reloptions").isEqualTo(
            new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION));
        assertThat(anchor.exactRoute()).isNull();
        assertThat(logged("pci_red_remedied")).isZero();
    }

    /** Remedy A: the red index is rebuilt at stronger options, they are recorded in the anchor, and the canary goes green. */
    @Test
    void remedyRebuild_rebuildsAtStrongerOptions_recordsThemInTheAnchor_andTheCanaryGoesGreen() throws Exception {
        var fx = new Fixture("rebuild");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.reindexOnRed();

        var after = fx.latest();
        assertThat(after.state()).as(PciCanary.line(after)).isEqualTo(State.GREEN);
        assertThat(fx.reloptions()).contains("m=16").contains("ef_construction=100");
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("a fixed index is not red_unfixed").isNull();
        assertThat(anchor.buildParams()).isEqualTo(STRONG);
        assertThat(anchor.origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
        assertThat(fx.servedRecall(40)).as("serving recall over the ring").isGreaterThanOrEqualTo(0.99);

        // the next day's passes leave it alone: it is green, and a green index is not rebuilt again
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
    }

    /** Remedy A that cannot help (the target is barely above the weak build) records the index as unfixable, with the reason. */
    @Test
    void remedyRebuild_thatLeavesItRed_recordsTheIndexUnfixable_withAReason_andDoesNotRebuildAgain() throws Exception {
        var fx = new Fixture("exhausted");
        var barely = new PciCatalog.BuildParams(WEAK_M + 1, 2 * (WEAK_M + 1));
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, barely, 1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var after = fx.latest();
        assertThat(after.state()).as(PciCanary.line(after)).isEqualTo(State.RED);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).isNotNull();
        assertThat(anchor.redUnfixed().reason()).startsWith("rebuild_exhausted").contains("m=" + barely.m());
        assertThat(anchor.buildParams()).isEqualTo(barely);
        assertThat(fx.reloptions()).contains("m=" + barely.m());
        long rebuilds = logged("event=pci_red_remedied") + logged("pci_red_after_reindex");
        assertThat(rebuilds).isEqualTo(1);

        // the hold of step 1 keeps it from being rebuilt every day: the same index, the same red queries
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(logged("pci_red_after_reindex")).as("no second REINDEX while the hold stands").isEqualTo(1);
    }

    /** Remedy B: a collection no larger than the bound is searched exactly, whatever the global bound; serving recall is exact. */
    @Test
    void remedyExactRoute_routesTheCollectionExact_recordsTheRoute_andServingRecallIsExact() throws Exception {
        var fx = new Fixture("route");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, new PciCatalog.BuildParams(16, 64), ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        double hnswRecall = fx.servedRecall(40);
        assertThat(hnswRecall).as("the graph, before the route").isLessThan(0.99);

        fx.reindexOnRed();

        var anchor = fx.anchor();
        assertThat(anchor.exactRoute()).as("the route is recorded").isNotNull();
        assertThat(anchor.exactRoute().maxRows()).isEqualTo(ROWS);
        assertThat(anchor.exactRoute().rows()).isEqualTo(ROWS);
        assertThat(anchor.redUnfixed()).as("a routed index is not red_unfixed").isNull();
        assertThat(logged("pci_red_remedied remedy=exact_route")).isEqualTo(1);
        assertThat(fx.reloptions()).as("the index is not rebuilt").contains("m=" + WEAK_M);
        assertThat(PgSession.searchExactMaxRows()).as("the global router bound is below this collection's size").isLessThan(ROWS);
        assertThat(fx.servedRecall(40)).as("served through the route").isEqualTo(1.0);
        var canaryNow = fx.measure();
        assertThat(canaryNow.state()).as(PciCanary.line(canaryNow)).isEqualTo(State.UNMEASURED);
        assertThat(canaryNow.reason()).isEqualTo("index_not_used");
    }

    /** Remedy B on a collection over the bound: unfixable, with the sizes named, and the statement still goes down the graph. */
    @Test
    void remedyExactRoute_overTheBound_recordsTheIndexUnfixable_andServesThroughTheGraph() throws Exception {
        var fx = new Fixture("toolarge");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, new PciCatalog.BuildParams(16, 64), ROWS - 1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var anchor = fx.anchor();
        assertThat(anchor.exactRoute()).isNull();
        assertThat(anchor.redUnfixed()).isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("too_large_for_exact rows=" + ROWS + " max_rows=" + (ROWS - 1));
        assertThat(fx.servedRecall(40)).as("still the graph").isLessThan(0.99);
    }

    /** A route belongs to the index it was recorded for: once the index is rebuilt (another relfilenode) the router reads none. */
    @Test
    void aRoute_endsWhenTheIndexIsRebuilt() throws Exception {
        var fx = new Fixture("routeends");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, new PciCatalog.BuildParams(16, 64), ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(fx.anchor()))).isEqualTo(ROWS);

        // a rebuild gives the index another relfilenode; the stored route names the old one
        var stale = fx.anchor();
        assertThat(stale.relfilenode()).isEqualTo(stale.exactRoute().relfilenode());
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(stale.withRelfilenode(stale.relfilenode() + 1)))).isZero();
    }
}
