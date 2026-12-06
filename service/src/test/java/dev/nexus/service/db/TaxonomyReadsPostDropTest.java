// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.CentroidRecord;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;
import java.util.stream.Stream;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, package sb-taxonomy): the taxonomy readers of the drop-list columns ({@code topics.collection},
 * {@code topic_assignments.source_collection}, {@code taxonomy_meta.collection}, {@code taxonomy_centroids.collection}) answer from the id
 * on the schema P4.1 leaves. The store is the real boot's ({@code bootPreDropStore}), seeded through the repositories BEFORE the drop (so every
 * row carries its name and its id, as a stamped install's rows do), then shaped by {@link Rdr229PostDropSchemaFixture}: POST2 drops the chunk
 * family's name columns ({@code topic_assignments.source_collection} among them), POST5 drops every one. The repositories are built with the
 * latch held ({@code () -> true}), the state every serving engine is in once the boot floor lifts, and the read tests run again with
 * {@link Gate3#never()}: the readers name a collection by its id whatever the latch says, so they need not wait for it.
 *
 * <p>What a result here shows: a read that still names a dropped column fails 42703 on the shape that dropped it. A read the gate already guarded
 * (the {@code CollectionKey} arms) renders no name while the latch holds, so it cannot go red here; it is changed for the typed reference it
 * carries, which stops compiling once the jOOQ classes are regenerated. Reads that go through the registry layer
 * ({@code CollectionRegistry}, {@code RegistryRowLocks}: the purge, prune and delete routes) name {@code catalog_collections.superseded_by}, which
 * POST5 drops, and that layer is another package's, so those routes are asserted on POST2 only.
 *
 * <p>The write columns of {@code topic_assignments} stay in the engine's statements until P4.1's A3b, so the mutating routes asserted here are
 * the ones that name no name column in a write (purge, prune, delete, purge by document). {@code topics_doc_count_recount_ins/del} are statement
 * triggers whose bodies name {@code source_collection} (Phase C redefines them); they are dropped here on the POST2 store, as
 * {@code ImportTestEnv} drops them, so a delete reaches its own statement.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TaxonomyReadsPostDropTest {

    private static final String TS = "2026-01-01T00:00:00Z";
    private static final String A = "docs__sbtaxa__minilm-l6-v2-384__v1";
    private static final String B = "docs__sbtaxb__minilm-l6-v2-384__v1";
    private static final String C = "docs__sbtaxc__minilm-l6-v2-384__v1";
    /** The tenant the read tests share; each mutating test owns one, so no test sees another's rows. */
    private static final String READS = "sbtax-reads";
    private static final String PURGE = "sbtax-purge";
    private static final String PRUNE = "sbtax-prune";
    private static final String DELETE = "sbtax-delete";
    private static final String DOC = "sbtax-doc";
    private static final String CENT = "sbtax-cent";
    /** POST5 only: one label held by a live row and a tombstone, another by two tombstones (a post-drop registry can hold both). */
    private static final String LABELS = "sbtax-label";
    private static final List<String> TENANTS = List.of(READS, PURGE, PRUNE, DELETE, DOC, CENT, LABELS);
    private static final String LX = "docs__sbtaxlx__minilm-l6-v2-384__v1";
    private static final String TX = "docs__sbtaxtx__minilm-l6-v2-384__v1";
    private static final String Y1 = "docs__sbtaxy1__minilm-l6-v2-384__v1";
    private static final String Y2 = "docs__sbtaxy2__minilm-l6-v2-384__v1";
    private static final String SUCC = "docs__sbtaxs__minilm-l6-v2-384__v1";
    private static final String Z = "docs__sbtaxz__minilm-l6-v2-384__v1";

    /** One seeded tenant: its two topics and three documents. {@code ta} is A's topic, {@code tb} is B's. */
    private record Seed(long ta, long tb, String d1, String d2, String d3) { }

    /** The ids of the {@link #LABELS} registry rows and the topics each owns ({@code null} on a shape that does not seed them). */
    private record LabelSeed(long lx, long tx, long y1, long y2, long succ, long lxTopic, long txTopic, long y1Topic, long y2Topic, long zTopic) { }

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, TaxonomyRepository latched, TaxonomyCentroidRepository latchedCentroids,
                         TaxonomyRepository unlatched, TaxonomyCentroidRepository unlatchedCentroids, Map<String, Seed> seeds, LabelSeed labels) {
        TaxonomyRepository repo(boolean latch) {
            return latch ? latched : unlatched;
        }

        TaxonomyCentroidRepository centroids(boolean latch) {
            return latch ? latchedCentroids : unlatchedCentroids;
        }
    }

    private final Map<Shape, Store> stores = new EnumMap<>(Shape.class);

    @BeforeAll
    void start() throws Exception {
        for (Shape shape : Shape.values()) {
            stores.put(shape, build(shape));
        }
    }

    @AfterAll
    void stop() {
        for (Store s : stores.values()) {
            s.ds().close();
            s.pg().stop();
        }
        for (String t : TENANTS) {
            CollectionRegistry.shared().evictTenant(t);
        }
    }

    private static HikariDataSource serviceDataSource(PostgreSQLContainer<?> pg) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        return new HikariDataSource(cfg);
    }

    private Store build(Shape shape) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        }
        Map<String, Seed> seeds = new java.util.LinkedHashMap<>();
        LabelSeed labelSeed = null;
        try (HikariDataSource seedDs = serviceDataSource(pg)) {
            var seedRepo = new TaxonomyRepository(new TenantScope(seedDs));
            var seedCentroids = new TaxonomyCentroidRepository(new TenantScope(seedDs));
            for (String tenant : shape == Shape.POST5 ? List.of(READS) : List.of(READS, PURGE, PRUNE, DELETE, DOC, CENT)) {
                seeds.put(tenant, seed(pg, seedRepo, seedCentroids, tenant));
            }
            if (shape == Shape.POST5) {
                labelSeed = seedLabels(pg, seedRepo, seedCentroids);
            }
        }
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
            if (labelSeed != null) {
                tombstoneSharingLabels(su, labelSeed);
            }
            if (shape == Shape.POST2) {
                // the two statement triggers whose bodies name the dropped topic_assignments.source_collection (Phase C's to redefine)
                PgContainerHelper.dropTrigger(su, DSL.table(DSL.name("nexus", "topic_assignments")), "trg_topic_assignments_doc_count_ins");
                PgContainerHelper.dropTrigger(su, DSL.table(DSL.name("nexus", "topic_assignments")), "trg_topic_assignments_doc_count_del");
            }
        }
        for (String t : TENANTS) {
            CollectionRegistry.shared().evictTenant(t);
        }
        var ds = serviceDataSource(pg);
        var scope = new TenantScope(ds);
        return new Store(pg, ds, new TaxonomyRepository(scope, () -> true), new TaxonomyCentroidRepository(scope, () -> true),
            new TaxonomyRepository(scope, Gate3.never()), new TaxonomyCentroidRepository(scope, Gate3.never()), seeds, labelSeed);
    }

    /**
     * The {@link #LABELS} tenant, before the drop: six live collections with a topic, a discover stamp and a centroid each (the successor and
     * {@link #Z} excepted where noted). {@link #tombstoneSharingLabels} then turns two of them into tombstones that bear another row's label.
     */
    private static LabelSeed seedLabels(PostgreSQLContainer<?> pg, TaxonomyRepository repo, TaxonomyCentroidRepository centroids) throws Exception {
        String t = LABELS;
        long lx;
        long tx;
        long y1;
        long y2;
        long succ;
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            for (String c : List.of(LX, TX, Y1, Y2, SUCC, Z)) {   // registered in this order: Y2's id is above Y1's
                PgContainerHelper.insertCollection(ctx, t, c);
            }
            lx = idOf(ctx, t, LX);
            tx = idOf(ctx, t, TX);
            y1 = idOf(ctx, t, Y1);
            y2 = idOf(ctx, t, Y2);
            succ = idOf(ctx, t, SUCC);
        }
        CollectionRegistry.shared().evictTenant(t);
        long lxTopic = repo.insertTopic(t, "lx-topic", null, LX, 0, TS, "lx");
        long txTopic = repo.insertTopic(t, "tx-topic", null, TX, 0, TS, "tx");
        long y1Topic = repo.insertTopic(t, "y1-topic", null, Y1, 0, TS, "y1");
        long y2Topic = repo.insertTopic(t, "y2-topic", null, Y2, 0, TS, "y2");
        long zTopic = repo.insertTopic(t, "z-topic", null, Z, 0, TS, "z");
        repo.recordDiscoverCount(t, LX, 11, TS);
        repo.recordDiscoverCount(t, TX, 99, TS);
        repo.recordDiscoverCount(t, Y1, 21, TS);
        repo.recordDiscoverCount(t, Y2, 22, TS);
        centroids.upsertCentroids(t, List.of(
            new CentroidRecord(LX, lxTopic, unit(0), "lx-centroid", 1), new CentroidRecord(TX, txTopic, unit(1), "tx-centroid", 1),
            new CentroidRecord(Y1, y1Topic, unit(2), "y1-centroid", 1), new CentroidRecord(Y2, y2Topic, unit(3), "y2-centroid", 1),
            new CentroidRecord(Z, zTopic, unit(4), "z-centroid", 1)));
        return new LabelSeed(lx, tx, y1, y2, succ, lxTopic, txTopic, y1Topic, y2Topic, zTopic);
    }

    private static long idOf(DSLContext ctx, String tenant, String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private static float[] unit(int axis) {
        float[] v = new float[384];
        v[axis] = 1f;
        return v;
    }

    /**
     * After the drop the registry key is the id and a tombstone releases its label: TX becomes a tombstone of LX bearing LX's label, and Y2
     * a tombstone of the successor bearing Y1's label, Y1 being one too (two tombstones of one label, Y2's id the higher).
     */
    private static void tombstoneSharingLabels(Connection su, LabelSeed ids) {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, ids.succ())
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(LABELS)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(ids.y1())).execute();
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, ids.succ()).set(CATALOG_COLLECTIONS.NAME, Y1)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(LABELS)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(ids.y2())).execute();
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, ids.lx()).set(CATALOG_COLLECTIONS.NAME, LX)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(LABELS)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(ids.tx())).execute();
    }

    /**
     * Collections A, B and C; documents d1 and d2 in A and d3 in C. Topic {@code ta} (collection A) holds d1 and d2 as 'hdbscan'; topic {@code tb}
     * (collection B) holds d1 (0.9) and d2 (0.7) projected from A and d3 (0.8) projected from C. Discover stamps for A (5 docs) and B (7); a
     * centroid for each topic.
     */
    private static Seed seed(PostgreSQLContainer<?> pg, TaxonomyRepository repo, TaxonomyCentroidRepository centroids, String t) throws Exception {
        String d1 = Chash.ofText(t + "-d1").toHex();
        String d2 = Chash.ofText(t + "-d2").toHex();
        String d3 = Chash.ofText(t + "-d3").toHex();
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            for (String c : List.of(A, B, C)) {
                PgContainerHelper.insertCollection(ctx, t, c);
            }
            PgContainerHelper.insertChunks(ctx, t, A, List.of(d1, d2), List.of("one", "two"), List.of(new float[384], new float[384]),
                List.of(Map.<String, Object>of(), Map.<String, Object>of()));
            PgContainerHelper.insertChunks(ctx, t, C, List.of(d3), List.of("three"), List.of(new float[384]), List.of(Map.<String, Object>of()));
        }
        CollectionRegistry.shared().evictTenant(t);
        long ta = repo.insertTopic(t, "ta-topic", null, A, 0, TS, "alpha");
        long tb = repo.insertTopic(t, "tb-topic", null, B, 0, TS, "beta");
        repo.assignTopic(t, d1, ta, "hdbscan", null, A, TS);
        repo.assignTopic(t, d2, ta, "hdbscan", null, A, TS);
        repo.assignTopic(t, d1, tb, "projection", 0.9, A, TS);
        repo.assignTopic(t, d2, tb, "projection", 0.7, A, TS);
        repo.assignTopic(t, d3, tb, "projection", 0.8, C, TS);
        repo.recordDiscoverCount(t, A, 5, TS);
        repo.recordDiscoverCount(t, B, 7, TS);
        float[] one = new float[384];
        one[0] = 1f;
        float[] two = new float[384];
        two[1] = 1f;
        centroids.upsertCentroids(t, List.of(new CentroidRecord(A, ta, one, "ta-centroid", 2), new CentroidRecord(B, tb, two, "tb-centroid", 3)));
        return new Seed(ta, tb, d1, d2, d3);
    }

    private Store store(Shape shape) {
        return stores.get(shape);
    }

    /** Both shapes, each with the latch held and with {@link Gate3#never()}: the readers answer the same either way. */
    static Stream<Arguments> modes() {
        return Stream.of(Shape.values()).flatMap(shape -> Stream.of(Arguments.of(shape, true), Arguments.of(shape, false)));
    }

    // -- the topic readers ---------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @MethodSource("modes")
    void topicReadsFilterAndLabelByTheCollectionId(Shape shape, boolean latched) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        var inA = s.repo(latched).getAllTopics(READS, A);
        assertThat(inA).as("the topics of A").hasSize(1);
        assertThat(inA.get(0)).containsEntry("id", seed.ta()).containsEntry("label", "ta-topic").containsEntry("collection", A);
        assertThat(s.repo(latched).getAllTopics(READS, null)).as("every topic").extracting(m -> m.get("collection")).containsExactlyInAnyOrder(A, B);
        assertThat(s.repo(latched).getAllTopics(READS, C)).as("a collection with no topic").isEmpty();
        assertThat(s.repo(latched).getUnreviewedTopics(READS, B, 10)).extracting(m -> m.get("id")).containsExactly(seed.tb());
        assertThat(s.repo(latched).getTopicById(READS, seed.tb()).orElseThrow()).containsEntry("collection", B);
        assertThat(s.repo(latched).getTopicsByIds(READS, List.of(seed.ta(), seed.tb()))).extracting(m -> m.get("collection"))
            .containsExactlyInAnyOrder(A, B);
        assertThat(s.repo(latched).getRootTopics(READS)).hasSize(2);
        assertThat(s.repo(latched).resolveLabel(READS, "tb-topic", B)).contains(seed.tb());
        assertThat(s.repo(latched).resolveLabel(READS, "tb-topic", A)).as("the label under another collection").isEmpty();
        assertThat(s.repo(latched).getDistinctCollections(READS)).containsExactly(A, B);
    }

    // -- the assignment readers ----------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @MethodSource("modes")
    void assignmentReadsNameTheSourceCollectionByItsId(Shape shape, boolean latched) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        var details = s.repo(latched).getAssignmentDetails(READS, List.of(seed.d1()));
        assertThat(details).as("d1's two assignments").hasSize(2);
        assertThat(details).extracting(m -> m.get("source_collection")).containsOnly(A);
        // the projection count reads the name column before gate 3 (an unstamped row has no id); the name columns of a dropped store are gone, and the drop needs the latch,
        // so an unlatched repository over a dropped shape is not a state an engine reaches: the count is read through the latched one
        assertThat(s.repo(true).getProjectionCountsByCollection(READS).stream()
            .collect(Collectors.toMap(m -> (String) m.get("source_collection"), m -> (Integer) m.get("count"))))
            .as("projection rows by source collection").isEqualTo(Map.of(A, 2, C, 1));
        assertThat(s.repo(latched).countDistinctSourceCollections(READS)).isEqualTo(2);
        assertThat(s.repo(latched).chunkGroundedIn(READS, seed.d1(), A)).contains(0.9);
        assertThat(s.repo(latched).chunkGroundedIn(READS, seed.d1(), C)).as("d1 is not projected from C").isEmpty();
        var top = s.repo(latched).topTopicsForCollection(READS, A, 5);
        assertThat(top).hasSize(1);
        assertThat(top.get(0)).containsEntry("label", "tb-topic").containsEntry("chunks", 2);
        assertThat(s.repo(latched).computeIcfRows(READS, 2)).extracting(m -> m.get("topic_id")).containsExactly(seed.tb());
    }

    // -- the analytics -------------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @MethodSource("modes")
    void analyticsGroupAndLabelBySourceCollectionId(Shape shape, boolean latched) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        var icf = s.repo(latched).computeIcfMapAtomic(READS);
        assertThat(icf).containsEntry("n_effective", 2);
        assertThat((List<?>) icf.get("rows")).hasSize(1);

        var hubs = s.repo(latched).detectHubsData(READS, 2);
        assertThat(hubs).as("tb is projected onto from two collections").hasSize(1);
        var hub = hubs.get(0);
        assertThat(hub).containsEntry("topic_id", seed.tb()).containsEntry("collection", B).containsEntry("df", 2)
            .containsEntry("total_chunks", 3).containsEntry("never_discovered_count", 1).containsEntry("is_stale", true);
        assertThat(((List<?>) hub.get("source_collections")).stream().map(Object::toString).toList()).containsExactlyInAnyOrder(A, A, C);

        var audit = s.repo(latched).auditCollectionData(READS, A, 5);
        assertThat(audit).containsEntry("collection", A);
        assertThat(((List<?>) audit.get("similarities")).stream().map(o -> ((Number) o).doubleValue()).toList()).containsExactly(0.7, 0.9);
        assertThat((List<?>) audit.get("hub_rows")).hasSize(1);

        var drift = s.repo(latched).linkDrift(READS, 10);
        assertThat(drift).containsEntry("projection_total", 1).containsEntry("drift_count", 1);
        var driftRows = (List<?>) drift.get("rows");
        assertThat(driftRows).hasSize(1);
        assertThat(((Map<?, ?>) driftRows.get(0)).get("collection")).isEqualTo(A);
    }

    // -- taxonomy_meta -------------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @MethodSource("modes")
    void discoverStampsAreReadByTheCollectionId(Shape shape, boolean latched) {
        Store s = store(shape);

        var stamps = s.repo(latched).getLastDiscoverStamps(READS, List.of(A, B, C));
        assertThat(stamps.stream().collect(Collectors.toMap(m -> (String) m.get("collection"), m -> (Integer) m.get("last_discover_doc_count"))))
            .as("C was never discovered").isEqualTo(Map.of(A, 5, B, 7));
        assertThat(s.repo(latched).getLastDiscoverDocCount(READS, A)).contains(5);
        assertThat(s.repo(latched).getLastDiscoverDocCount(READS, C)).isEmpty();
    }

    // -- taxonomy_centroids --------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @MethodSource("modes")
    void centroidReadsSelectByTheCollectionId(Shape shape, boolean latched) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        assertThat(s.centroids(latched).count(READS, A)).isEqualTo(1);
        assertThat(s.centroids(latched).count(READS, C)).isZero();
        assertThat(s.centroids(latched).count(READS, null)).isEqualTo(2);
        var own = s.centroids(latched).getByCollection(READS, B);
        assertThat(own).hasSize(1);
        assertThat(own.get(0).collection()).isEqualTo(B);
        assertThat(own.get(0).topicId()).isEqualTo(seed.tb());
        var foreign = s.centroids(latched).getForeignCentroids(READS, A);
        assertThat(foreign).as("every centroid outside A").extracting(CentroidRecord::collection).containsExactly(B);
        assertThat(s.centroids(latched).getForeignCentroids(READS, C)).as("C owns none, so both are foreign").hasSize(2);
    }

    // -- the routes that clear rows by collection (POST2: the registry layer they pass through names superseded_by) --------

    @Timeout(300)
    @Test
    void purgeCollectionClearsTheCollectionsRowsByItsId() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(PURGE);

        var counts = s.repo(true).purgeCollection(PURGE, A, TaxonomyRepository.PURGE_SCOPE_FULL);

        assertThat(counts).as("A's topic, its two assignments, the two projections from A, A's meta row")
            .containsEntry("topics", 1).containsEntry("assignments", 4).containsEntry("links", 0).containsEntry("meta", 1);
        assertThat(rows(s, PURGE, TOPICS, TOPICS.ID, TOPICS.TENANT_ID)).as("tb is left").containsExactly(seed.tb());
        assertThat(assignmentsOf(s, PURGE, seed.tb())).as("only the projection from C is left on tb").isEqualTo(1);
    }

    @Timeout(300)
    @Test
    void pruneProjectionBelowDeletesByTheSourceCollectionId() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(PRUNE);

        assertThat(s.repo(true).pruneProjectionBelow(PRUNE, "docs__sbtax", 0.75)).as("prefix mode: the 0.7 row from A").isEqualTo(1);
        assertThat(s.repo(true).pruneProjectionBelow(PRUNE, C, 0.85, true)).as("exact mode: the 0.8 row from C").isEqualTo(1);
        assertThat(s.repo(true).pruneProjectionBelow(PRUNE, A, 0.85, true)).as("exact mode: A's 0.9 row stays").isZero();
        assertThat(assignmentsOf(s, PRUNE, seed.tb())).as("d1's 0.9 projection is all that is left on tb").isEqualTo(1);
    }

    @Timeout(300)
    @Test
    void deleteTopicReturnsTheTopicsCollectionLabelAndRemovesItsAssignments() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(DELETE);

        assertThat(s.repo(true).deleteTopic(DELETE, seed.tb())).as("the label of the collection tb was filed under").contains(B);
        assertThat(rows(s, DELETE, TOPICS, TOPICS.ID, TOPICS.TENANT_ID)).containsExactly(seed.ta());
        assertThat(assignmentsOf(s, DELETE, seed.tb())).isZero();
        assertThat(s.repo(true).deleteTopic(DELETE, seed.tb())).as("a missing topic").isEmpty();
    }

    @Timeout(300)
    @Test
    void purgeAssignmentsForDocRemovesTheDocumentsRowsOfTheProjectsTopics() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(DOC);

        assertThat(s.repo(true).purgeAssignmentsForDoc(DOC, A, seed.d1())).as("d1 under ta, the topics of A").isEqualTo(1);
        assertThat(assignmentsOf(s, DOC, seed.ta())).as("ta keeps d2").isEqualTo(1);
        assertThat(assignmentsOf(s, DOC, seed.tb())).as("tb is another collection's: d1's projection stays").isEqualTo(3);
    }

    // -- which row a label names -----------------------------------------------------------------------------------------

    /**
     * A label held by a live row and a tombstone (the post-drop registry allows it) names the LIVE row: topics, discover stamp and centroids
     * are the live one's, and the tombstone's centroids are not foreign. A flipped ordering, or a dropped {@code .desc()} on the live-first
     * key, names the tombstone and every assertion below sees the other row's data.
     */
    @Timeout(300)
    @ParameterizedTest
    @MethodSource("latches")
    void aLabelHeldByALiveRowAndATombstoneNamesTheLiveRow(boolean latched) {
        Store s = store(Shape.POST5);
        LabelSeed ids = s.labels();

        var topics = s.repo(latched).getAllTopics(LABELS, LX);
        assertThat(topics).as("the live row's topic, not the tombstone's").extracting(m -> m.get("id")).containsExactly(ids.lxTopic());
        assertThat(topics.get(0)).containsEntry("collection", LX);
        assertThat(s.repo(latched).getLastDiscoverDocCount(LABELS, LX)).as("the live row's stamp (the tombstone's is 99)").contains(11);
        assertThat(s.repo(latched).getLastDiscoverStamps(LABELS, List.of(LX)).stream().map(m -> m.get("last_discover_doc_count")).toList())
            .containsExactly(11);
        assertThat(s.centroids(latched).count(LABELS, LX)).isEqualTo(1);
        assertThat(s.centroids(latched).getByCollection(LABELS, LX)).extracting(CentroidRecord::topicId).containsExactly(ids.lxTopic());
        assertThat(s.centroids(latched).getForeignCentroids(LABELS, LX))
            .as("outside the live row: the tombstones' centroids are not foreign, so only Z's is").extracting(CentroidRecord::collection)
            .containsExactly(Z);
    }

    /** A label held by two tombstones names the newest, the higher collection id. */
    @Timeout(300)
    @ParameterizedTest
    @MethodSource("latches")
    void aLabelHeldByTwoTombstonesNamesTheNewest(boolean latched) {
        Store s = store(Shape.POST5);
        LabelSeed ids = s.labels();
        assertThat(ids.y2()).as("premise: Y2 was registered after Y1").isGreaterThan(ids.y1());

        assertThat(s.repo(latched).getAllTopics(LABELS, Y1)).extracting(m -> m.get("id")).as("the newest tombstone's topic")
            .containsExactly(ids.y2Topic());
        assertThat(s.repo(latched).getLastDiscoverDocCount(LABELS, Y1)).as("the newest tombstone's stamp (the older's is 21)").contains(22);
        assertThat(s.centroids(latched).getByCollection(LABELS, Y1)).extracting(CentroidRecord::topicId).containsExactly(ids.y2Topic());
        assertThat(s.centroids(latched).count(LABELS, Y1)).isEqualTo(1);
    }

    static Stream<Arguments> latches() {
        return Stream.of(Arguments.of(true), Arguments.of(false));
    }

    // -- the centroid deletes (POST2: ExpectedCollectionIds/requireForWrite read catalog_collections.superseded_by, absent on POST5) --

    /**
     * {@code deleteByIds} and {@code purgeByCollection} find the collection's centroid rows by its id ({@code ownedBy}). They pass through
     * {@code CollectionRegistry.requireForWrite}, which names {@code catalog_collections.superseded_by}, so POST5 cannot run them; on POST2
     * the centroid name column still exists, so this asserts the behavior and cannot go red on a name reference.
     */
    @Timeout(300)
    @Test
    void centroidDeletesFindTheCollectionsRowsByItsId() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(CENT);

        assertThat(s.centroids(true).deleteByIds(CENT, A, List.of(seed.tb()))).as("tb's centroid is B's, not A's").isZero();
        assertThat(s.centroids(true).deleteByIds(CENT, A, List.of(seed.ta()))).as("ta's centroid, under A").isEqualTo(1);
        assertThat(s.centroids(true).count(CENT, A)).isZero();
        assertThat(s.centroids(true).count(CENT, B)).isEqualTo(1);
        assertThat(s.centroids(true).purgeByCollection(CENT, C)).as("C owns none").isZero();
        assertThat(s.centroids(true).purgeByCollection(CENT, B)).isEqualTo(1);
        assertThat(s.centroids(true).count(CENT, null)).as("none left").isZero();
        assertThat(s.centroids(false).purgeByCollection(CENT, "no-such-label")).as("a label no row holds names no rows").isZero();
    }

    // -- no class initializer depends on a drop-list column -----------------------------------------------------------------

    /**
     * A static initializer that resolves a jOOQ column (as {@code META_NAME_KEY} did, by the string name of {@code taxonomy_meta.collection})
     * throws when P4.1 regenerates the classes without it, and NexusService then cannot build the repository for any route. Building the
     * repositories and reading on POST5 (the tests above) runs their class initialization, but the regenerated classes do not exist here, so
     * this pins the cause: none of the five classes (the four taxonomy readers and {@code TaxonomyIdKey}) holds a jOOQ field, table or
     * condition in a static field.
     */
    @Test
    void noTaxonomyReaderHoldsAJooqColumnInAStaticField() {
        for (Class<?> c : List.of(TaxonomyRepository.class, TaxonomyAnalytics.class, TaxonomyRegistryReads.class, TaxonomyIdKey.class,
                TaxonomyCentroidRepository.class)) {
            for (var f : c.getDeclaredFields()) {
                if (!java.lang.reflect.Modifier.isStatic(f.getModifiers())) {
                    continue;
                }
                Class<?> t = f.getType().isArray() ? f.getType().getComponentType() : f.getType();
                assertThat(org.jooq.QueryPart.class.isAssignableFrom(t))
                    .as("%s.%s (%s) is a jOOQ query part in a static field", c.getSimpleName(), f.getName(), f.getType().getSimpleName()).isFalse();
            }
        }
    }

    // -- helpers -------------------------------------------------------------------------------------------------------

    private static <T> List<T> rows(Store s, String tenant, org.jooq.Table<?> table, org.jooq.Field<T> field, org.jooq.Field<String> tenantField) {
        try (Connection su = s.pg().createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(field).from(table).where(tenantField.eq(tenant)).orderBy(field).fetch(field);
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private static int assignmentsOf(Store s, String tenant, long topic) {
        try (Connection su = s.pg().createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchCount(TOPIC_ASSIGNMENTS,
                TOPIC_ASSIGNMENTS.TENANT_ID.eq(tenant).and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topic)));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }
}
