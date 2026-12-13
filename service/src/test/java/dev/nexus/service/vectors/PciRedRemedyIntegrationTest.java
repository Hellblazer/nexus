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

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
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
 *
 * <p><b>Why the floor is {@value #EF_FLOOR} (nexus-p2m1x.35).</b> An HNSW build is not repeatable (pgvector draws each row's
 * level at random, serial or parallel), so a strong graph is green only as often as its walks clear the ring's hardest query.
 * When one does not, the miss is a cliff: that query's page reads recall 0.000, top-1 absent, at every ef below a threshold and
 * 1.000 from it on. Measured on chas and qwent over this fixture's rows and ring: at ef 40, (16,64) builds read red 19 times in
 * 380 (one query each, mean 0.94 to 0.98, the develop 838ac9c9d2 red's shape) and (16,100) once in 220; every red graph's
 * threshold was ef 80 or 100 (12 of 12), so strong builds at ef 60 and 80 still read red (2 in 120, 2 in 360). At 120 the strong
 * builds read green 240 of 240 and (4,8) red 80 of 80 at mean 0.30 to 0.82; at 160, green 240 of 240 and (4,8) red at means up to
 * 0.93. 120 is also the canary's widest page ({@link PciCanaryPolicy#EXACT_K}), so every page of a run walks at the same ef.
 */
@Tag("integration")
class PciRedRemedyIntegrationTest extends PciIdIndexSupport {

    static final int DIM = 384;
    static final int ROWS = Integer.getInteger("enew7.rows", 8000);
    static final int WEAK_M = Integer.getInteger("enew7.weak.m", 4);
    static final int WEAK_EF_CONSTRUCTION = Integer.getInteger("enew7.weak.efc", 8);
    static final int EF_FLOOR = Integer.getInteger("enew7.ef", 120);
    static final double OFF_SHARE = Double.parseDouble(System.getProperty("enew7.share", "0.05"));
    static final PciSettings ON = new PciSettings(true, B, 600, 16);

    /**
     * The rebuild tests' target, set through the policy seam. Probed at this fixture's size (8000 rows, 384 dimensions, 10
     * off-manifold queries) at ef 40, the floor before nexus-p2m1x.35: (16,100) reads green; (16,64) is pgvector's default, which the
     * anchor records as no build; and (20,80), (24,100) and (32,200) read {@code unmeasured index_not_used}, the planner pricing
     * those graphs above a scan at this size.
     */
    static final PciCatalog.BuildParams STRONG = new PciCatalog.BuildParams(16, 100);

    /** The no-remedy choice. The shipped default is REBUILD (nexus-enew7), so a test of the unremedied path says so. */
    static final Choice NO_REMEDY = Choice.of(Remedy.NONE);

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
        PgSession.resetSearchExactMaxRowsForTests();   // a pinned router bound leaks into later classes under reuseForks
        PciRedRemedyPolicy.resetForTests();
    }

    long logged(String needle) {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(l -> l.contains(needle)).count();
    }

    // -- the fixture ---------------------------------------------------------------------------------------------

    /** The gate the canary's id statements read: latched, as the serving engine's is once stage B serves. */
    static final dev.nexus.service.datamove.Gate3 LATCHED = () -> true;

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
        /** The collection's registry id: the fixture is a latched store (RDR-229 P4.0 stage B), whose index is the id-predicate one. */
        final long collectionId;
        final String index;
        final String leaf;
        final List<float[]> docs;
        final String[] hex = new String[ROWS];
        final PciRedFixtureData data;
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
            this.leaf = PciCatalogIntegrationTest.leafName(M384, tenant);
            this.data = new PciRedFixtureData(DIM, 99);
            this.docs = data.documents(ROWS, 1, 0.5, 0.05);
            this.ring = new ArrayList<>(data.offManifoldQueries(PciCanaryPolicy.MAX_QUERIES, 5, OFF_SHARE));
            for (int i = 0; i < ring.size(); i++) {
                embedder.byText.put("q" + i, ring.get(i));
            }
            insertDocuments();
            this.collectionId = asSuperuser(su -> su.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(collection))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
            this.index = PciCatalog.indexNameById(M384, tenant, collectionId);
            this.sweep = PciIndexSweep.create(svcDs, ON);
            this.repo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder, sweep,
                new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
            // stage B's search reads by the id; the canary measures the same index through the id twin, on a latched gate
            this.canary = new PciCanary((t, c) -> ring.stream()
                .map(v -> new PciQueryRingReader.RingEntry(M384, v, OffsetDateTime.now())).toList(), repo.canaryStatements(LATCHED));
            this.reconciler = new PciReconciler(catalog::read,
                new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON), sweep, ON, clock,
                PciReconciler.SET_LOCAL_TENANT, PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60),
                RandomGenerator.getDefault(), leafTenants -> 0, new PciCanarySchedule(canary, clock, System::nanoTime));
            this.reconciler.retireNameIndexesWhen(() -> true);   // gate 3 latched: the canary family is the id indexes
            this.reconciler.idReadersPresent(() -> true);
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
                PgContainerHelper.createBuilderHnswIdIndexConcurrently(su, "nexus", leaf, index, "embedding_384", collectionId, m,
                    efConstruction);
            }
            assertThat(sweep.refresh()).isTrue();
        }

        void dropIndex() throws Exception {
            dropIndexNamed(PciRedRemedyIntegrationTest.this, index);
            assertThat(sweep.refresh()).isTrue();
        }

        PciCanary.Target target() {
            return new PciCanary.Target("nexus." + leaf, tenant, M384, collection, index, collectionId);
        }

        PciCanary.Result measure() {
            return canary.run(target(), "probe");
        }

        PciCatalog.Anchor anchor() {
            return catalog.read().anchorById(M384, tenant, collectionId).orElseThrow();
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

        PciCatalog.Leaf pciLeaf() {
            return catalog.read().leaves().stream().filter(l -> M384.equals(l.model()) && tenant.equals(l.tenant())).findFirst()
                .orElseThrow();
        }

        PciCatalog.Index pciIndex() {
            return new PciCatalog.Index(index, true, null, null, null, null, collectionId);
        }

        PciBuilderSession.Pass openPass() {
            return new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open();
        }

        /** The engine's own REINDEX of the index, outside the reconciler: its next pass finds the index rebuilt. */
        PciBuilderSession.DdlOutcome handReindex() {
            try (var pass = openPass()) {
                return pass.reindex(pciLeaf(), pciIndex());
            }
        }

        /** One more row in the collection, so it has {@code ROWS + 1}. */
        void addRow() throws Exception {
            asSuperuser(su -> su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL,
                CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_384, CHUNKS.METADATA)
                .values(tenant, collection, Chash.fromHex(Chash.ofText(tenant + "/" + collection + "/extra").toHex()).toBytes(),
                    M384, "extra row", Vector.of(docs.get(0)), JSONB.jsonb("{}")).execute());
            stamp(tenant, collection);
        }

        PciCanary.Result latest() {
            return reconciler.canaryResults().get(index);
        }

        /** The canary's ring moves on: other served searches, other off-manifold queries (the red set can then differ). */
        void swapRing(long seed) {
            var fresh = data.offManifoldQueries(ring.size(), seed, OFF_SHARE);
            for (int i = 0; i < fresh.size(); i++) {
                ring.set(i, fresh.get(i));
                embedder.byText.put("q" + i, fresh.get(i));
            }
        }

        /** The red-canary REINDEX's passes: a day on, two passes (the canary's daily run, then the trigger reads it). */
        void dayOn() {
            clock.advance(Duration.ofHours(25));
            reconciler.reconcileOnce();
            reconciler.reconcileOnce();
        }

        /** The remedy's rebuild, scripted: {@code failAt} are the zero-based call numbers that end {@code outcome}, any other runs for real. */
        List<PciCatalog.BuildParams> scriptRebuilds(PciBuilderSession.DdlOutcome outcome, Set<Integer> failAt) {
            var seen = new ArrayList<PciCatalog.BuildParams>();
            reconciler.remedyRebuilderForTests((pass, leaf, idx, params) -> {
                int n = seen.size();
                seen.add(params);
                return failAt.contains(n) ? outcome : pass.rebuildAt(leaf, idx, params);
            });
            return seen;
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
    void theFixture_aWeakIndexReadsRed_aStrongOneGreen_andTheRedCanaryReindexLeavesTheWeakOneRed_underNoRemedy() throws Exception {
        var fx = new Fixture("fixture");
        fx.buildIndex(16, 64);
        var control = fx.measure();
        assertThat(control.state()).as("control, same rows at production's build: " + PciCanary.line(control)).isEqualTo(State.GREEN);
        fx.dropIndex();

        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        var before = fx.measure();
        assertThat(before.state()).as(PciCanary.line(before)).isEqualTo(State.RED);

        PciRedRemedyPolicy.overrideForTests(NO_REMEDY);   // on purpose: this pins the unremedied path the remedies are measured against
        fx.reindexOnRed();

        assertThat(logged("event=pci_reindex")).as("the REINDEX ran").isPositive();
        var after = fx.latest();
        assertThat(after.state()).as("red after the REINDEX: " + PciCanary.line(after)).isEqualTo(State.RED);
        assertThat(fx.reloptions()).as("a REINDEX keeps the weak options").contains("m=" + WEAK_M);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("recorded red_unfixed, as in step 1").isNotNull();
        assertThat(anchor.redUnfixed().reason()).as("no remedy ran: no reason").isNull();
        // nexus-enew7 step 3: the 6-arg RedMarker path records the recall, remedy none; no remedy ran, so a plain red, not held
        assertThat(anchor.redUnfixed().remedy()).as("no remedy in force").isEqualTo("none");
        assertThat(anchor.redUnfixed().recall()).as("the mean recall of the re-measure that held it").isNotNull()
            .isEqualTo(after.meanRecall(), org.assertj.core.data.Offset.offset(1e-6));
        var canary = fx.reconciler.maintenance().canary();
        assertThat(canary.red()).isEqualTo(1);
        assertThat(canary.held()).as("a remedy did not run: not held").isZero();
        assertThat(canary.indexes().get(0).held()).isNull();
        assertThat(anchor.buildParams()).as("default mode: an adopted index at other options is recorded as it always was").isNull();
        assertThat(anchor.exactRoute()).isNull();
        assertThat(logged("pci_red_remedied")).isZero();

        long reindexes = fx.reconciler.reindexes();
        fx.dayOn();
        assertThat(fx.reconciler.reindexes()).as("the red_unfixed holds: the next day does not REINDEX it again").isEqualTo(reindexes);
    }

    /** The options of an index as a set, so a test names exactly the two it expects ({@code contains} would match {@code m=160}). */
    static java.util.Set<String> optionSet(String reloptions) {
        return java.util.Set.of(reloptions.split(","));
    }

    /**
     * What an index put back at (16,64) or (16,100) on this fixture reads: usually green, red in one run observed (the graph build
     * varies, 2 queries of 10 read red in one run of several). Either way the planner uses it, so it is measured, and a red read is
     * held with the rollback's reason; what a test must not see is {@code unmeasured}, the planner still skipping it.
     */
    static void assertRolledBackAndMeasured(Fixture fx) {
        var latest = fx.latest();
        assertThat(latest.state()).as(PciCanary.line(latest)).isIn(State.GREEN, State.RED);
        var hold = fx.anchor().redUnfixed();
        if (latest.state() == State.GREEN) {
            assertThat(hold).as("green: cured, nothing held").isNull();
        } else {
            assertThat(hold).as("red: held").isNotNull();
            assertThat(hold.reason()).startsWith(PciRedRemedy.ROLLED_BACK);
        }
    }

    /**
     * The shipped default (nexus-enew7): no override, so {@link PciRedRemedyPolicy#REMEDY} is in force. An index that stays red after
     * its REINDEX is rebuilt once at the policy's (32,200). This fixture's 8000 rows are too few for the planner to use an index of m
     * 20 or more (see {@link #STRONG}), so the re-measure reads {@code unmeasured index_not_used} and the rebuild is rolled back to the
     * build's own (16,64), which on this fixture usually reads green (cured, nothing held) and was red in one run observed (held with the reason). Three REINDEXes are counted, each one a REINDEX: the
     * red-canary one, the rebuild, the rollback. Whether (32,200) cures is not asserted here; the (16,100) test below does that for a
     * target the planner uses at this size.
     */
    @Test
    void theShippedDefault_rebuildsOnceAt32And200_andRollsBackWhenThePlannerSkipsIt() throws Exception {
        var fx = new Fixture("default");
        assertThat(PciRedRemedyPolicy.current().remedy()).as("no override is set").isEqualTo(Remedy.REBUILD);
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isEqualTo(new PciCatalog.BuildParams(32, 200));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.reindexOnRed();

        String rebuild = "event=pci_red_remedy remedy=rebuild index=" + fx.index;
        assertThat(appender.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(l -> l.startsWith(rebuild) && l.endsWith(" m=32 ef_construction=200")).count())
            .as("the remedy rebuilt this index once, at the policy's numbers").isEqualTo(1);
        assertThat(logged("pci_red_remedy remedy=rebuild")).as("and no other index").isEqualTo(1);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).as("the planner skipped it: rolled back once").isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).as("back at the build's own numbers").containsExactlyInAnyOrder("m=16", "ef_construction=64");
        var anchor = fx.anchor();
        assertThat(anchor.buildParams()).as("the anchor records no build: the rollback restored what it had").isNull();
        assertThat(anchor.origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
        assertThat(anchor.exactRoute()).as("REBUILD records no route").isNull();
        assertRolledBackAndMeasured(fx);   // (16,64) usually reads green here: cured, nothing held; a red build is held
        assertThat(logged("pci_red_remedied remedy=rebuild_rolled_back")).isEqualTo(fx.latest().state() == State.GREEN ? 1 : 0);

        // maintenance.reindexes and last_reindex_at count every REINDEX the engine finished: the red-canary one, the rebuild, the rollback
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
        var status = fx.reconciler.maintenance();
        assertThat(status.reindexes()).isEqualTo(3);
        assertThat(status.lastReindexAt()).isEqualTo(fx.clock.instant());
    }

    /**
     * The rollback of the default path where the earlier parameters are still red, as production's (16,64) is: the index ends held as
     * {@code red_unfixed} with the reason, and a later pass does not rebuild it again ("once"). The seam makes the rollback's own
     * rebuild land on the weak parameters the fixture's red comes from.
     */
    @Test
    void aRollbackThatLeavesItRed_holdsTheIndexWithTheReason_andTheRemedyDoesNotRunAgain() throws Exception {
        var fx = new Fixture("rollbackred");
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> calls[0]++ == 0
            ? pass.rebuildAt(leaf, index, params)
            : pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION)));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(calls[0]).as("the rebuild and the rollback").isEqualTo(2);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=" + WEAK_M, "ef_construction=" + WEAK_EF_CONSTRUCTION);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("the index ends held").isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("rebuild_unused_rolled_back m=32 ef_construction=200");
        assertThat(anchor.buildParams()).isNull();
        assertThat(fx.reconciler.reindexes()).as("the red-canary REINDEX, the rebuild, the rollback").isEqualTo(3);

        // "once": a day on, the hold keeps the same index, the same red queries and the same size from being rebuilt again
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).as("no second rebuild").isEqualTo(2);
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_unused_rolled_back m=32 ef_construction=200");
    }

    /**
     * A rollback that loses to a lock leaves the index at the numbers the planner skips, and the hold says so. Nothing else would put it
     * back (its canary reads unmeasured, never red), so a day on the engine retries the rollback with no REINDEX first, at the build's
     * own numbers, and the index is green again and counted once more.
     */
    @Test
    void aRollbackThatCannotRun_leavesTheIndexRebuilt_holdsItWithTheOutcome_andIsRetriedADayLater() throws Exception {
        var fx = new Fixture("rollbackbusy");
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.BUSY, Set.of(1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(seen).as("the rebuild and one rollback attempt").hasSize(2);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=32", "ef_construction=200");
        assertThat(logged("event=pci_red_remedy_rollback_failed index=" + fx.index)).isEqualTo(1);
        assertThat(fx.anchor().redUnfixed()).isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_unused_rollback_busy");
        assertThat(fx.anchor().buildParams()).as("the anchor says what the index is").isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(fx.reconciler.reindexes()).as("the red-canary REINDEX and the rebuild").isEqualTo(2);
        assertThat(fx.latest().reason()).as("the canary reads it unused, not red").isEqualTo("index_not_used");

        fx.clock.advance(Duration.ofHours(1));
        fx.reconciler.reconcileOnce();
        assertThat(seen).as("the 24 hour floor holds the retry").hasSize(2);

        fx.dayOn();

        assertThat(logged("event=pci_red_remedy_rollback_retry index=" + fx.index)).isEqualTo(1);
        assertThat(seen).as("one more rebuild: the rollback").hasSize(3);
        assertThat(seen.get(2)).as("at the build's own numbers").isEqualTo(PciRedRemedy.DEFAULTS);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=64");
        assertThat(fx.anchor().buildParams()).as("the anchor records no build again").isNull();
        assertRolledBackAndMeasured(fx);   // the planner uses it now; a green read ends the failed rollback's hold
        assertThat(fx.reconciler.reindexes()).as("the retry's REINDEX counts").isEqualTo(3);

        fx.dayOn();
        assertThat(seen).as("it does not loop").hasSize(3);
    }

    /**
     * A rollback that keeps failing is tried once a day, not once a pass: each attempt, landed or not, restarts the red-canary
     * floor. Whether the failed attempt's ALTER landed before its REINDEX ended does not matter to the retry, which runs both
     * statements again.
     */
    @Test
    void aRollbackThatKeepsFailing_isRetriedOncePerDay_untilItLands() throws Exception {
        var fx = new Fixture("rollbackagain");
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.CONNECTION_LOST, Set.of(1, 2));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(seen).hasSize(2);

        fx.dayOn();
        assertThat(seen).as("the first retry fails too").hasSize(3);
        fx.clock.advance(Duration.ofHours(1));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(seen).as("not again within the day, though it failed").hasSize(3);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=32", "ef_construction=200");

        fx.dayOn();
        assertThat(seen).as("the next day it lands").hasSize(4);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=64");
        assertRolledBackAndMeasured(fx);
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
    }

    /**
     * A pass that ended during the rollback writes no hold either (nothing is live to write it). The retry does not read the hold,
     * so an index with none is retried all the same.
     */
    @Test
    void aRollbackThatLeftNoHold_isRetriedAllTheSame() throws Exception {
        var fx = new Fixture("rollbacknohold");
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.INACTIVE, Set.of(1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(seen).hasSize(2);
        try (var pass = fx.openPass()) {
            assertThat(fx.reconciler.ledger.clearRedUnfixed(pass, fx.pciLeaf(), fx.pciIndex())).as("the hold written is removed").isTrue();
        }
        assertThat(fx.anchor().redUnfixed()).as("as a dead pass leaves it: none").isNull();
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(32, 200));

        fx.dayOn();

        assertThat(seen).hasSize(3);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=64");
        assertThat(fx.anchor().buildParams()).isNull();
        assertRolledBackAndMeasured(fx);
    }

    /**
     * The rollback restores what the anchor says the index had before the rebuild, not the build's own numbers: an index an earlier
     * remedy run had put at (16,100) goes back to (16,100), and the anchor keeps recording it.
     */
    @Test
    void aRollback_restoresTheAnchorsEarlierBuild_notTheDefaults() throws Exception {
        var fx = new Fixture("rollbackprior");
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.BUSY, Set.of());
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        var adopted = fx.anchor();
        try (var pass = fx.openPass()) {
            assertThat(pass.write(fx.pciLeaf(), fx.pciIndex(), adopted.withBuildParams(STRONG), adopted.relfilenode()).outcome())
                .isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        assertThat(fx.anchor().buildParams()).as("the anchor records the earlier remedy's build").isEqualTo(STRONG);

        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();

        assertThat(seen).as("the rebuild at the target, then the rollback").containsExactly(new PciCatalog.BuildParams(32, 200), STRONG);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).as("not (16,64)").containsExactlyInAnyOrder("m=16", "ef_construction=100");
        assertThat(fx.anchor().buildParams()).as("the earlier build is recorded again").isEqualTo(STRONG);
        assertRolledBackAndMeasured(fx);
    }

    /**
     * A hold recorded by a rollback lifts on growth, not on a new red query: the planner skipping the remedy's index is a fact
     * about the size. The red set changes here (a different ring, and the index stays red), yet the remedy does not run again.
     */
    @Test
    void aRolledBackHold_doesNotLiftWhenTheRedSetChanges_soTheRemedyDoesNotRunAgain() throws Exception {
        var fx = new Fixture("rollbacknewred");
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> calls[0]++ == 0
            ? pass.rebuildAt(leaf, index, params)
            : pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION)));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        var held = fx.anchor().redUnfixed();
        assertThat(held).isNotNull();
        assertThat(held.reason()).startsWith(PciRedRemedy.ROLLED_BACK);
        assertThat(calls[0]).isEqualTo(2);

        fx.swapRing(6);
        fx.dayOn();
        fx.dayOn();

        var now = fx.latest();
        assertThat(now.state()).as("still red, on the new ring: " + PciCanary.line(now)).isEqualTo(State.RED);
        assertThat(held.queries().containsAll(PciQueryRing.queryIds(now.redQueries())))
            .as("the red set is not one the hold lists (else this test shows nothing)").isFalse();
        assertThat(calls[0]).as("no second rebuild: a new red query does not lift the hold").isEqualTo(2);
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo(held.reason());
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
        assertThat(fx.reconciler.reindexes()).as("the counter includes the remedy's rebuild: the red-canary REINDEX plus the rebuild").isEqualTo(2);
        assertThat(fx.reconciler.maintenance().reindexes()).isEqualTo(2);
        assertThat(fx.reconciler.maintenance().lastReindexAt()).isEqualTo(fx.clock.instant());
        assertThat(fx.servedRecall(40)).as("serving recall over the ring").isGreaterThanOrEqualTo(0.99);

        // the next day's passes leave it alone: it is green, and a green index is not rebuilt again
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
    }

    /**
     * Remedy A that cannot help: the rebuild runs at options that still read red (the seam below stands for a policy target that does
     * not cure; the policy itself refuses a target at or below the defaults) and the index is recorded unfixable, with the reason.
     */
    @Test
    void remedyRebuild_thatLeavesItRed_recordsTheIndexUnfixable_withAReason_andDoesNotRebuildAgain() throws Exception {
        var fx = new Fixture("exhausted");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> {
            calls[0]++;
            return pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M + 1, 2 * (WEAK_M + 1)));
        });
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var after = fx.latest();
        assertThat(after.state()).as(PciCanary.line(after)).isEqualTo(State.RED);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("rebuild_exhausted m=16 ef_construction=100");
        assertThat(fx.reloptions()).contains("m=" + (WEAK_M + 1));
        assertThat(calls[0]).isEqualTo(1);

        // the hold of step 1 keeps it from being rebuilt every day: the same index, the same red queries
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).as("no second rebuild while the hold stands").isEqualTo(1);
    }

    /**
     * nexus-enew7 step 3 (Sam, 2026-12-12: "A, show it as its own state"): the index the remedy could not lift reports held, with
     * the canary's mean recall at the hold, the remedy that ran and when; the 0.99 line is unchanged (its canary state reads red),
     * and the status counts it as held (a subset of red). The anchor's comment carries the two new fields.
     */
    @Test
    void aHeldIndex_reportsHeldNotPlainRed_withTheRecallTheRemedyAndWhenItWasHeld() throws Exception {
        var fx = new Fixture("held-view");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) ->
            pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M + 1, 2 * (WEAK_M + 1))));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var latest = fx.latest();
        assertThat(latest.state()).as(PciCanary.line(latest)).isEqualTo(State.RED);
        var red = fx.anchor().redUnfixed();
        assertThat(red).isNotNull();
        assertThat(red.remedy()).as("written next to the reason").isEqualTo("rebuild");
        assertThat(red.recall()).as("the mean recall of the re-measure that held it").isNotNull().isLessThan(0.99)
            .isEqualTo(latest.meanRecall(), org.assertj.core.data.Offset.offset(1e-6));

        var status = fx.reconciler.maintenance();
        assertThat(status.canary().held()).isEqualTo(1);
        assertThat(status.canary().red()).as("held is a subset of red: the 0.99 line is unchanged").isEqualTo(1);
        var entry = status.canary().indexes().get(0);
        assertThat(entry.state()).isEqualTo("red");
        assertThat(entry.held()).as("its own state, not a plain red").isNotNull();
        assertThat(entry.held().remedy()).isEqualTo("rebuild");
        assertThat(entry.held().recall()).isEqualTo(red.recall());
        assertThat(entry.held().at()).isEqualTo(red.at());
        assertThat(entry.held().reason()).isEqualTo("rebuild_exhausted m=16 ef_construction=100");
        var wire = entry.wire().get("red_unfixed");
        assertThat(wire).isInstanceOf(java.util.Map.class);
        assertThat(((java.util.Map<?, ?>) wire).get("held")).isEqualTo(true);
        assertThat(fx.anchor().toJson()).contains("\"recall\":").contains("\"remedy\":\"rebuild\"");
    }

    /** A rebuild that lost to a lock or a deadlock is not held: the normal 24 hour REINDEX floor decides when it is tried again. */
    @Test
    void aTransientRebuildFailure_isNotHeld_andTheRemedyIsTriedAgainAtTheNextRedReindex() throws Exception {
        var fx = new Fixture("busy");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) ->
            calls[0]++ == 0 ? PciBuilderSession.DdlOutcome.BUSY : pass.rebuildAt(leaf, index, params));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(fx.anchor().redUnfixed()).as("no hold").isNull();
        assertThat(logged("pci_red_remedy_retry")).isEqualTo(1);
        assertThat(logged("pci_red_after_reindex")).isZero();
        assertThat(fx.reloptions()).as("the index stands as the REINDEX left it").contains("m=" + WEAK_M);

        fx.clock.advance(Duration.ofHours(1));
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).as("the 24 hour floor still applies").isEqualTo(1);

        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).isEqualTo(2);
        assertThat(fx.latest().state()).isEqualTo(State.GREEN);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
    }

    /** A rebuild that failed for a reason of its own (not a lock, not an ended pass) is held, with the reason. */
    @Test
    void aDeterministicRebuildFailure_isHeld_withTheReasonRebuildFailed() throws Exception {
        var fx = new Fixture("failed");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> {
            calls[0]++;
            return PciBuilderSession.DdlOutcome.FAILED;
        });
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(fx.anchor().redUnfixed()).isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_failed");
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).isEqualTo(1);
    }

    /**
     * The remedy's ALTER INDEX takes the index's AccessExclusiveLock (pgvector registers m and ef_construction with that lock mode), so
     * it has its own short lock timeout: behind a holder of that lock it ends BUSY in a few seconds and leaves the options alone, and
     * does not wait for the holder as the build's own zero timeout would.
     */
    @Test
    void theAlterBehindALockedIndex_endsBusyWithinItsOwnTimeout_andLeavesTheOptions() throws Exception {
        var fx = new Fixture("lock");
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            // a rename takes the index's AccessExclusiveLock and holds it until the rollback
            var held = DSL.using(holder);
            // jOOQ renders ALTER INDEX without the schema, so the index is found through the connection's search_path
            held.select(DSL.function("set_config", org.jooq.impl.SQLDataType.VARCHAR, DSL.val("search_path"), DSL.val("nexus"),
                DSL.val(false))).fetch();
            held.alterIndex(DSL.name("nexus", fx.index)).renameTo(DSL.name(fx.index + "_held")).execute();
            long t0 = System.nanoTime();
            PciBuilderSession.DdlOutcome outcome;
            try (var pass = fx.openPass()) {
                outcome = pass.rebuildAt(fx.pciLeaf(), fx.pciIndex(), STRONG);
            }
            double secs = (System.nanoTime() - t0) / 1e9;
            holder.rollback();
            assertThat(outcome).isEqualTo(PciBuilderSession.DdlOutcome.BUSY);
            assertThat(secs).as("ALTER_LOCK_TIMEOUT, not the build's no-timeout wait").isBetween(1.5, 30.0);
        }
        assertThat(fx.reloptions()).contains("m=" + WEAK_M);
    }

    /** A held red_unfixed that predates the remedy reaches it once: under REBUILD ... */
    @Test
    void aHeldRedUnfixed_underRebuild_reachesTheRemedy() throws Exception {
        var fx = new Fixture("holdrb");
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        PciRedRemedyPolicy.overrideForTests(NO_REMEDY);   // a red_unfixed that predates the remedy: written under NONE
        fx.reindexOnRed();   // red_unfixed with no reason
        assertThat(fx.anchor().redUnfixed()).isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isNull();

        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.REBUILD, STRONG, 1));
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();

        assertThat(fx.latest().state()).isEqualTo(State.GREEN);
        assertThat(fx.anchor().buildParams()).isEqualTo(STRONG);
        assertThat(fx.anchor().redUnfixed()).isNull();
        assertThat(logged("pci_red_remedied remedy=rebuild")).isEqualTo(1);
    }

    /** ... and under EXACT_ROUTE. */
    @Test
    void aHeldRedUnfixed_underExactRoute_reachesTheRemedy() throws Exception {
        var fx = new Fixture("holdroute");
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        PciRedRemedyPolicy.overrideForTests(NO_REMEDY);   // a red_unfixed that predates the remedy: written under NONE
        fx.reindexOnRed();
        assertThat(fx.anchor().redUnfixed()).isNotNull();

        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();

        assertThat(fx.anchor().exactRoute()).isNotNull();
        assertThat(fx.anchor().redUnfixed()).isNull();
        assertThat(fx.servedRecall(40)).isEqualTo(1.0);
    }

    /** Remedy B: a collection no larger than the bound is searched exactly, whatever the global bound; serving recall is exact. */
    @Test
    void remedyExactRoute_routesTheCollectionExact_recordsTheRoute_andServingRecallIsExact() throws Exception {
        var fx = new Fixture("route");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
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
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS - 1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        var anchor = fx.anchor();
        assertThat(anchor.exactRoute()).isNull();
        assertThat(anchor.redUnfixed()).isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("too_large_for_exact rows=" + ROWS + " max_rows=" + (ROWS - 1));
        assertThat(fx.servedRecall(40)).as("still the graph").isLessThan(0.99);
    }

    /** An ordinary REINDEX writes a fresh anchor; the route is carried to it while the collection is within the route's bound. */
    @Test
    void aRoute_survivesAnOrdinaryReindex_whileTheCollectionIsWithinItsBound() throws Exception {
        var fx = new Fixture("routekeeps");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        var routed = fx.anchor();
        assertThat(routed.exactRoute()).isNotNull();

        assertThat(fx.handReindex()).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        fx.reconciler.reconcileOnce();

        var after = fx.anchor();
        assertThat(after.relfilenode()).as("the index was rebuilt").isNotEqualTo(routed.relfilenode());
        assertThat(after.exactRoute()).isNotNull();
        assertThat(after.exactRoute().relfilenode()).as("the route names the new storage").isEqualTo(after.relfilenode());
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(after))).isEqualTo(ROWS);
        assertThat(fx.servedRecall(40)).as("still served through the route").isEqualTo(1.0);
    }

    /** ... and ends with the REINDEX when the collection has grown past the bound. */
    @Test
    void aRoute_endsWithAReindex_whenTheCollectionIsPastItsBound() throws Exception {
        var fx = new Fixture("routeends");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(fx.anchor().exactRoute()).isNotNull();

        fx.addRow();   // ROWS + 1: past the route's bound
        assertThat(fx.handReindex()).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        fx.reconciler.reconcileOnce();

        var after = fx.anchor();
        assertThat(after.exactRoute()).isNull();
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(after))).isZero();
        assertThat(logged("pci_exact_route_ended")).isEqualTo(1);
        assertThat(fx.servedRecall(40)).as("back on the graph").isLessThan(0.99);
    }

    /** A route belongs to the index storage it names: the router reads none for an anchor whose relfilenode differs. */
    @Test
    void aRoute_isReadOnlyWhileTheAnchorNamesTheSameStorage() throws Exception {
        var fx = new Fixture("routestale");
        PciRedRemedyPolicy.overrideForTests(new Choice(Remedy.EXACT_ROUTE, STRONG, ROWS));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        var stale = fx.anchor();
        assertThat(stale.relfilenode()).isEqualTo(stale.exactRoute().relfilenode());
        assertThat(PciExactRoute.maxRows(java.util.Optional.of(stale.withRelfilenode(stale.relfilenode() + 1)))).isZero();
    }
}
