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
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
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
abstract class PciRedRemedyFixtureSupport extends PciIdIndexSupport {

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
     * those graphs above a scan at this size. STRONG is (16,150): green here, and weaker than a build's (16,200), which {@code Choice}'s
     * constructor lets a test pin because only {@code Choice.of}, the shipped choice, is held to the build's strength.
     */
    static final PciCatalog.BuildParams STRONG = new PciCatalog.BuildParams(16, 150);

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

        /** An {@code ALTER INDEX ... SET (m, ef_construction)} alone: the options change and the graph stays as it was. */
        void alterOptions(int m, int efConstruction) throws Exception {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.alterIndexHnswOptions(su, "nexus", index, m, efConstruction);
            }
        }

        /** Deletes the first {@code n} documents of the collection: the manifest rows that own them, then the chunks. */
        void deleteDocuments(int n) throws Exception {
            var chashes = Arrays.stream(hex, 0, n).map(h -> Chash.fromHex(h).toBytes()).toList();
            asSuperuser(su -> {
                su.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant))
                    .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION.eq(collection)).and(CATALOG_DOCUMENT_CHUNKS.CHASH.in(chashes)).execute();
                su.deleteFrom(CHUNKS).where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(collection))
                    .and(CHUNKS.CHASH.in(chashes)).execute();
                return null;
            });
        }

        void dropIndex() throws Exception {
            dropIndexNamed(PciRedRemedyFixtureSupport.this, index);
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
            return reloptionsOf(PciRedRemedyFixtureSupport.this, index);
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



    /** The options of an index as a set, so a test names exactly the two it expects ({@code contains} would match {@code m=160}). */
    static java.util.Set<String> optionSet(String reloptions) {
        return java.util.Set.of(reloptions.split(","));
    }

    /**
     * What an index put back at (16,64) or (16,100) on this fixture reads: usually green, red in one run observed (the graph build
     * varies, 2 queries of 10 read red in one run of several; that run was at ef 40, in 22bd67a7de before the ef 120 pin of 30f3f98dfb). Either way the planner uses it, so it is measured, and a red read is
     * held with the rollback's reason; what a test must not see is {@code unmeasured}, the planner still skipping it.
     */
    /**
     * The rollback ran and left the index held unless it read green: for a pair the planner skips on this fixture even after the rollback
     * (24/100 and up, 32/200), where the re-measure reads {@code unmeasured index_not_used} and the hold names the pair the rebuild tried.
     */
    static void assertRolledBack(Fixture fx) {
        var latest = fx.latest();
        var hold = fx.anchor().redUnfixed();
        if (latest.state() == State.GREEN) {
            assertThat(hold).as("green: cured, nothing held").isNull();
        } else {
            assertThat(hold).as("not green (" + PciCanary.line(latest) + "): held").isNotNull();
            assertThat(hold.reason()).startsWith(PciRedRemedy.ROLLED_BACK);
        }
    }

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
}
