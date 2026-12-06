// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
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
import org.junit.jupiter.params.provider.EnumSource;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, package sb-taxonomy): the taxonomy readers of the drop-list columns ({@code topics.collection},
 * {@code topic_assignments.source_collection}, {@code taxonomy_meta.collection}, {@code taxonomy_centroids.collection}) answer from the id
 * on the schema P4.1 leaves. The store is the real boot's ({@code bootPreDropStore}), seeded through the repositories BEFORE the drop (so every
 * row carries its name and its id, as a stamped install's rows do), then shaped by {@link Rdr229PostDropSchemaFixture}: POST2 drops the chunk
 * family's name columns ({@code topic_assignments.source_collection} among them), POST5 drops every one. The repositories are built with the
 * latch held ({@code () -> true}), the state every serving engine is in once the boot floor lifts.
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
    private static final List<String> TENANTS = List.of(READS, PURGE, PRUNE, DELETE, DOC);

    /** One seeded tenant: its two topics and three documents. {@code ta} is A's topic, {@code tb} is B's. */
    private record Seed(long ta, long tb, String d1, String d2, String d3) { }

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, TaxonomyRepository repo, TaxonomyCentroidRepository centroids,
                         Map<String, Seed> seeds) { }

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
        try (HikariDataSource seedDs = serviceDataSource(pg)) {
            var seedRepo = new TaxonomyRepository(new TenantScope(seedDs));
            var seedCentroids = new TaxonomyCentroidRepository(new TenantScope(seedDs));
            for (String tenant : shape == Shape.POST5 ? List.of(READS) : TENANTS) {
                seeds.put(tenant, seed(pg, seedRepo, seedCentroids, tenant));
            }
        }
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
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
        return new Store(pg, ds, new TaxonomyRepository(scope, () -> true), new TaxonomyCentroidRepository(scope, () -> true), seeds);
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

    // -- the topic readers ---------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @EnumSource(Shape.class)
    void topicReadsFilterAndLabelByTheCollectionId(Shape shape) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        var inA = s.repo().getAllTopics(READS, A);
        assertThat(inA).as("the topics of A").hasSize(1);
        assertThat(inA.get(0)).containsEntry("id", seed.ta()).containsEntry("label", "ta-topic").containsEntry("collection", A);
        assertThat(s.repo().getAllTopics(READS, null)).as("every topic").extracting(m -> m.get("collection")).containsExactlyInAnyOrder(A, B);
        assertThat(s.repo().getAllTopics(READS, C)).as("a collection with no topic").isEmpty();
        assertThat(s.repo().getUnreviewedTopics(READS, B, 10)).extracting(m -> m.get("id")).containsExactly(seed.tb());
        assertThat(s.repo().getTopicById(READS, seed.tb()).orElseThrow()).containsEntry("collection", B);
        assertThat(s.repo().getTopicsByIds(READS, List.of(seed.ta(), seed.tb()))).extracting(m -> m.get("collection"))
            .containsExactlyInAnyOrder(A, B);
        assertThat(s.repo().getRootTopics(READS)).hasSize(2);
        assertThat(s.repo().resolveLabel(READS, "tb-topic", B)).contains(seed.tb());
        assertThat(s.repo().resolveLabel(READS, "tb-topic", A)).as("the label under another collection").isEmpty();
        assertThat(s.repo().getDistinctCollections(READS)).containsExactly(A, B);
    }

    // -- the assignment readers ----------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @EnumSource(Shape.class)
    void assignmentReadsNameTheSourceCollectionByItsId(Shape shape) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        var details = s.repo().getAssignmentDetails(READS, List.of(seed.d1()));
        assertThat(details).as("d1's two assignments").hasSize(2);
        assertThat(details).extracting(m -> m.get("source_collection")).containsOnly(A);
        assertThat(s.repo().getProjectionCountsByCollection(READS).stream()
            .collect(Collectors.toMap(m -> (String) m.get("source_collection"), m -> (Integer) m.get("count"))))
            .as("projection rows by source collection").isEqualTo(Map.of(A, 2, C, 1));
        assertThat(s.repo().countDistinctSourceCollections(READS)).isEqualTo(2);
        assertThat(s.repo().chunkGroundedIn(READS, seed.d1(), A)).contains(0.9);
        assertThat(s.repo().chunkGroundedIn(READS, seed.d1(), C)).as("d1 is not projected from C").isEmpty();
        var top = s.repo().topTopicsForCollection(READS, A, 5);
        assertThat(top).hasSize(1);
        assertThat(top.get(0)).containsEntry("label", "tb-topic").containsEntry("chunks", 2);
        assertThat(s.repo().computeIcfRows(READS, 2)).extracting(m -> m.get("topic_id")).containsExactly(seed.tb());
    }

    // -- the analytics -------------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @EnumSource(Shape.class)
    void analyticsGroupAndLabelBySourceCollectionId(Shape shape) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        var icf = s.repo().computeIcfMapAtomic(READS);
        assertThat(icf).containsEntry("n_effective", 2);
        assertThat((List<?>) icf.get("rows")).hasSize(1);

        var hubs = s.repo().detectHubsData(READS, 2);
        assertThat(hubs).as("tb is projected onto from two collections").hasSize(1);
        var hub = hubs.get(0);
        assertThat(hub).containsEntry("topic_id", seed.tb()).containsEntry("collection", B).containsEntry("df", 2)
            .containsEntry("total_chunks", 3).containsEntry("never_discovered_count", 1).containsEntry("is_stale", true);
        assertThat(((List<?>) hub.get("source_collections")).stream().map(Object::toString).toList()).containsExactlyInAnyOrder(A, A, C);

        var audit = s.repo().auditCollectionData(READS, A, 5);
        assertThat(audit).containsEntry("collection", A);
        assertThat(((List<?>) audit.get("similarities")).stream().map(o -> ((Number) o).doubleValue()).toList()).containsExactly(0.7, 0.9);
        assertThat((List<?>) audit.get("hub_rows")).hasSize(1);

        var drift = s.repo().linkDrift(READS, 10);
        assertThat(drift).containsEntry("projection_total", 1).containsEntry("drift_count", 1);
        var driftRows = (List<?>) drift.get("rows");
        assertThat(driftRows).hasSize(1);
        assertThat(((Map<?, ?>) driftRows.get(0)).get("collection")).isEqualTo(A);
    }

    // -- taxonomy_meta -------------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @EnumSource(Shape.class)
    void discoverStampsAreReadByTheCollectionId(Shape shape) {
        Store s = store(shape);

        var stamps = s.repo().getLastDiscoverStamps(READS, List.of(A, B, C));
        assertThat(stamps.stream().collect(Collectors.toMap(m -> (String) m.get("collection"), m -> (Integer) m.get("last_discover_doc_count"))))
            .as("C was never discovered").isEqualTo(Map.of(A, 5, B, 7));
        assertThat(s.repo().getLastDiscoverDocCount(READS, A)).contains(5);
        assertThat(s.repo().getLastDiscoverDocCount(READS, C)).isEmpty();
    }

    // -- taxonomy_centroids --------------------------------------------------------------------------------------------

    @Timeout(300)
    @ParameterizedTest
    @EnumSource(Shape.class)
    void centroidReadsSelectByTheCollectionId(Shape shape) {
        Store s = store(shape);
        Seed seed = s.seeds().get(READS);

        assertThat(s.centroids().count(READS, A)).isEqualTo(1);
        assertThat(s.centroids().count(READS, C)).isZero();
        assertThat(s.centroids().count(READS, null)).isEqualTo(2);
        var own = s.centroids().getByCollection(READS, B);
        assertThat(own).hasSize(1);
        assertThat(own.get(0).collection()).isEqualTo(B);
        assertThat(own.get(0).topicId()).isEqualTo(seed.tb());
        var foreign = s.centroids().getForeignCentroids(READS, A);
        assertThat(foreign).as("every centroid outside A").extracting(CentroidRecord::collection).containsExactly(B);
        assertThat(s.centroids().getForeignCentroids(READS, C)).as("C owns none, so both are foreign").hasSize(2);
    }

    // -- the routes that clear rows by collection (POST2: the registry layer they pass through names superseded_by) --------

    @Timeout(300)
    @Test
    void purgeCollectionClearsTheCollectionsRowsByItsId() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(PURGE);

        var counts = s.repo().purgeCollection(PURGE, A, TaxonomyRepository.PURGE_SCOPE_FULL);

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

        assertThat(s.repo().pruneProjectionBelow(PRUNE, "docs__sbtax", 0.75)).as("prefix mode: the 0.7 row from A").isEqualTo(1);
        assertThat(s.repo().pruneProjectionBelow(PRUNE, C, 0.85, true)).as("exact mode: the 0.8 row from C").isEqualTo(1);
        assertThat(s.repo().pruneProjectionBelow(PRUNE, A, 0.85, true)).as("exact mode: A's 0.9 row stays").isZero();
        assertThat(assignmentsOf(s, PRUNE, seed.tb())).as("d1's 0.9 projection is all that is left on tb").isEqualTo(1);
    }

    @Timeout(300)
    @Test
    void deleteTopicReturnsTheTopicsCollectionLabelAndRemovesItsAssignments() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(DELETE);

        assertThat(s.repo().deleteTopic(DELETE, seed.tb())).as("the label of the collection tb was filed under").contains(B);
        assertThat(rows(s, DELETE, TOPICS, TOPICS.ID, TOPICS.TENANT_ID)).containsExactly(seed.ta());
        assertThat(assignmentsOf(s, DELETE, seed.tb())).isZero();
        assertThat(s.repo().deleteTopic(DELETE, seed.tb())).as("a missing topic").isEmpty();
    }

    @Timeout(300)
    @Test
    void purgeAssignmentsForDocRemovesTheDocumentsRowsOfTheProjectsTopics() {
        Store s = store(Shape.POST2);
        Seed seed = s.seeds().get(DOC);

        assertThat(s.repo().purgeAssignmentsForDoc(DOC, A, seed.d1())).as("d1 under ta, the topics of A").isEqualTo(1);
        assertThat(assignmentsOf(s, DOC, seed.ta())).as("ta keeps d2").isEqualTo(1);
        assertThat(assignmentsOf(s, DOC, seed.tb())).as("tb is another collection's: d1's projection stays").isEqualTo(3);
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
