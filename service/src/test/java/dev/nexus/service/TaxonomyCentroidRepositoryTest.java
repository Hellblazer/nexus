package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.UnregisteredCollectionException;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.AnnHit;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.CentroidRecord;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.within;

/**
 * RDR-156 bead nexus-t1hnc.2 — TaxonomyCentroidRepository pgvector contract suite.
 *
 * <p>The centroid store mirrors the {@code taxonomy__centroids} ChromaDB collection the
 * oracle ({@code catalog_taxonomy.py}) assumed: cosine ANN over precomputed centroid
 * vectors, returning {@code topic_id + similarity = 1 - cosine_distance}. It is the
 * service-backed replacement for the {@code chroma_client} in service-mode taxonomy
 * compute (assign_single / compute_assignments / discover_topics centroid upsert).
 *
 * <p>Contract pinned here:
 * <ul>
 *   <li><strong>Embedding-length routing.</strong> upsert/annQuery dispatch by the
 *       vector's length to the {@code embedding_384/768/1024} column of the unified
 *       {@code nexus.taxonomy_centroids} table (RDR-191 Phase 4, repoint-batch lane D5 —
 *       formerly three per-dim tables) — the vector is ground truth; taxonomy collection
 *       names are NOT four-segment conformant (RDR-075 uses
 *       {@code <content_type>__<owner>} two-segment names), so {@code dimForCollection}
 *       cannot be the router.
 *   <li><strong>Cosine similarity.</strong> annQuery returns
 *       {@code 1 - (embedding_<dim> <=> q)}.
 *   <li><strong>cross_collection filter.</strong> {@code WHERE collection = ?} (false) vs
 *       {@code WHERE collection <> ?} (true) — parity with assign_single's where-filter.
 *   <li><strong>Narrow-collection exact recall (RDR-156).</strong> A collection with N
 *       centroids returns exactly {@code min(N, nResults)} hits — never silently fewer
 *       (the {@code hnsw.iterative_scan='relaxed_order'} guard).
 *   <li><strong>Tenant RLS.</strong> every op takes a tenant; a foreign tenant sees/affects 0.
 *   <li><strong>Collection-keyed ops span all three embedding columns.</strong>
 *       count/getByCollection/delete/purge operate without a vector, so they scope by
 *       {@code embedding_<dim> IS NOT NULL} across all three dims of the ONE unified
 *       table (a deployment is single-dim per RDR-075/077; only one dim has rows).</li>
 * </ul>
 *
 * <p><b>RDR-225 (nexus-3wh8d.13).</b> {@code nexus.taxonomy_centroids} is LIST-partitioned by
 * {@code embedding_model}, then by tenant. A centroid is filed under its collection's registered
 * model, so every collection a test upserts into is registered first (under the model whose
 * dimension matches the vectors), and a vector whose length is not that model's dimension is
 * refused. A dimension change is a re-registration under another model.
 *
 * <p>Plain-LOGIN NOSUPERUSER NOBYPASSRLS service role (nexus-5j7pb class) so the RLS
 * assertions are non-vacuous. Hermetic Testcontainers pgvector, PER_CLASS lifecycle.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TaxonomyCentroidRepositoryTest {

    private static final String SVC_ROLE = "svc_centroids_test";
    private static final String SVC_PASS = "svc_centroids_test_pass";

    private static final String TENANT_A = "tenant-a";
    private static final String TENANT_B = "tenant-b";

    // Taxonomy collection names are deliberately NON-conformant (two-segment), proving
    // the repo routes by embedding length, not by parsing a model segment.
    private static final String COL_A = "knowledge__alpha";
    private static final String COL_B = "docs__beta";

    /** Seeded {@code nexus.embedding_models} rows by dimension (catalog-036-embedding-profile.xml). */
    private static final Map<Integer, String> MODEL_BY_DIM = Map.of(
        384, "minilm-l6-v2-384",
        768, "bge-base-en-v15-768",
        1024, "voyage-context-3");

    PostgreSQLContainer<?> pg;
    TenantScope tenantScope;
    HikariDataSource svcDs;
    TaxonomyCentroidRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();

        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            TaxonomyIdArbiterFixture.ensure(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }

        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        tenantScope = new TenantScope(svcDs);
        repo = new TaxonomyCentroidRepository(tenantScope);
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg    != null) pg.stop();
    }

    /** Unit vector ({@code x}, {@code y}, 0, ..., 0) — exact, assertable cosine distances. */
    private static float[] unit(int dim, float x, float y) {
        float[] v = new float[dim];
        v[0] = x;
        v[1] = y;
        return v;
    }

    /**
     * Register {@code collection} for {@code tenant} under the seeded model of dimension {@code dim}
     * (creating the tenant's partition leaves), as the production registration path would before a
     * centroid can be filed. Re-registering an existing collection under another dimension's model is
     * the RDR-225 form of a dimension transition; the process-wide registry cache is evicted, as the
     * production re-registration path does, so the next upsert reads the new row.
     */
    private void reg(String tenant, String collection, int dim) {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.insertCollection(
                DSL.using(su, SQLDialect.POSTGRES), tenant, collection, MODEL_BY_DIM.get(dim));
            CollectionRegistry.evict(tenant, collection);
        } catch (SQLException e) {
            throw new IllegalStateException("could not register " + collection, e);
        }
    }

    // ── upsert + count + RLS ────────────────────────────────────────────────────

    @Test
    void upsert_landsInModelPartitionByEmbeddingLength_andRlsScopes() throws Exception {
        // Unique collection: PER_CLASS shares the DB, so this name is owned by this test
        // (cross_collection scans pull every foreign collection — see the cross test).
        String col = "knowledge__landrls";
        reg(TENANT_A, col, 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord(col, 10L, unit(384, 1.0f, 0.0f), "alpha", 5),
            new CentroidRecord(col, 20L, unit(384, 0.6f, 0.8f), "beta",  3),
            new CentroidRecord(col, 30L, unit(384, 0.0f, 1.0f), "gamma", 7)));

        // 384-length vectors land ONLY in the embedding_384 column.
        assertThat(superuserCount(384, col)).as("all three at embedding_384").isEqualTo(3L);
        assertThat(superuserCount(768, col)).as("none at embedding_768").isEqualTo(0L);
        assertThat(superuserCount(1024, col)).as("none at embedding_1024").isEqualTo(0L);
        // RDR-225: every row carries the collection's registered model, which names its partition.
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(384)))
            .as("all three filed under the collection's model").isEqualTo(3L);
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(768)))
            .as("none under another model").isEqualTo(0L);

        assertThat(repo.count(TENANT_A, col)).as("tenant-A sees 3").isEqualTo(3);
        assertThat(repo.count(TENANT_B, col)).as("tenant-B sees 0 under RLS").isEqualTo(0);
    }

    @Test
    void upsert_768vector_landsInCentroids768Only() throws Exception {
        reg(TENANT_A, "knowledge__sevensix", 768);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__sevensix", 1L, unit(768, 1.0f, 0.0f), "x", 1)));
        assertThat(superuserCount(768, "knowledge__sevensix")).isEqualTo(1L);
        assertThat(superuserCount(384, "knowledge__sevensix")).isEqualTo(0L);
        assertThat(superuserCount(1024, "knowledge__sevensix")).isEqualTo(0L);
        assertThat(superuserModelCount("knowledge__sevensix", MODEL_BY_DIM.get(768)))
            .as("filed under the 768-dim model").isEqualTo(1L);
    }

    @Test
    void upsert_isUpsertNotInsert_updatesInPlace() {
        reg(TENANT_A, "knowledge__upd", 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__upd", 1L, unit(384, 1.0f, 0.0f), "old", 1)));
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__upd", 1L, unit(384, 0.0f, 1.0f), "new", 9)));

        assertThat(repo.count(TENANT_A, "knowledge__upd")).isEqualTo(1);
        List<CentroidRecord> rows = repo.getByCollection(TENANT_A, "knowledge__upd");
        assertThat(rows).singleElement().satisfies(r -> {
            assertThat(r.label()).isEqualTo("new");
            assertThat(r.docCount()).isEqualTo(9);
        });
    }

    @Test
    void upsert_dimTransition_replacesEmbedding() throws Exception {
        // nexus-2qryr, RDR-225: a dimension change is a re-embed under a new model, i.e. the
        // collection is re-registered. The documented contract is REPLACE: the row filed under the
        // old model is deleted and the new one inserted, never a stranded old-dim vector and never
        // a duplicate under two partitions.
        String col = "knowledge__dimflip";
        reg(TENANT_A, col, 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord(col, 1L, unit(384, 1.0f, 0.0f), "v1", 1)));
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(384))).isEqualTo(1L);

        reg(TENANT_A, col, 768);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord(col, 1L, unit(768, 0.0f, 1.0f), "v2", 2)));

        assertThat(repo.count(TENANT_A, col)).isEqualTo(1);
        assertThat(repo.getByCollection(TENANT_A, col)).singleElement().satisfies(r -> {
            assertThat(r.embedding()).hasSize(768);
            assertThat(r.label()).isEqualTo("v2");
            assertThat(r.docCount()).isEqualTo(2);
        });
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(384)))
            .as("old-model row deleted").isEqualTo(0L);
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(768)))
            .as("new-model row inserted").isEqualTo(1L);
        // The old-dim query space no longer sees it; the new one does.
        assertThat(repo.annQuery(TENANT_A, unit(384, 1.0f, 0.0f), col, false, 1)).isEmpty();
        assertThat(repo.annQuery(TENANT_A, unit(768, 0.0f, 1.0f), col, false, 1)).hasSize(1);
        // And on again: the transition is symmetric.
        reg(TENANT_A, col, 1024);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord(col, 1L, unit(1024, 1.0f, 0.0f), "v3", 3)));
        assertThat(repo.getByCollection(TENANT_A, col)).singleElement()
            .satisfies(r -> assertThat(r.embedding()).hasSize(1024));
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(768))).isEqualTo(0L);
        assertThat(superuserModelCount(col, MODEL_BY_DIM.get(1024))).isEqualTo(1L);
    }

    @Test
    void upsert_dimensionDisagreeingWithCollectionModel_failsLoudAndWritesNothing() throws Exception {
        String col = "knowledge__dimmismatch";
        reg(TENANT_A, col, 768);
        assertThatThrownBy(() -> repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord(col, 1L, unit(384, 1.0f, 0.0f), "x", 1))))
            .as("a 384-dim centroid in a collection registered under a 768-dim model")
            .isInstanceOf(IllegalArgumentException.class)
            .hasMessageContaining(MODEL_BY_DIM.get(768))
            .hasMessageContaining("384-dim");
        assertThat(repo.count(TENANT_A, col)).as("nothing written").isZero();
    }

    @Test
    void upsert_unregisteredCollection_isRefused() {
        assertThatThrownBy(() -> repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__neverregistered", 1L, unit(384, 1.0f, 0.0f), "x", 1))))
            .as("no catalog_collections row means no model to file the centroid under")
            .isInstanceOf(UnregisteredCollectionException.class);
        assertThat(repo.count(TENANT_A, "knowledge__neverregistered")).isZero();
    }

    @Test
    void upsert_collectionRegisteredForAnotherTenant_isRefused() {
        reg(TENANT_A, "knowledge__ownedbya", 384);
        assertThatThrownBy(() -> repo.upsertCentroids(TENANT_B, List.of(
            new CentroidRecord("knowledge__ownedbya", 1L, unit(384, 1.0f, 0.0f), "x", 1))))
            .isInstanceOf(UnregisteredCollectionException.class);
    }

    @Test
    void upsert_emptyIsNoOp_unknownDimFailsLoud() {
        repo.upsertCentroids(TENANT_A, List.of());  // no throw, no rows

        assertThatThrownBy(() -> repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__baddim", 1L, new float[512], "x", 1))))
            .as("a 512-dim centroid has no per-dim table — fail loud, never silent")
            .isInstanceOf(IllegalArgumentException.class);
    }

    // ── annQuery ────────────────────────────────────────────────────────────────

    @Test
    void annQuery_returnsNearestTopicWithCosineSimilarity() {
        reg(TENANT_A, "knowledge__ann", 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__ann", 100L, unit(384, 1.0f, 0.0f), "near", 1),
            new CentroidRecord("knowledge__ann", 200L, unit(384, 0.6f, 0.8f), "mid",  1),
            new CentroidRecord("knowledge__ann", 300L, unit(384, 0.0f, 1.0f), "far",  1)));

        List<AnnHit> hits = repo.annQuery(
            TENANT_A, unit(384, 1.0f, 0.0f), "knowledge__ann", false, 1);

        assertThat(hits).singleElement().satisfies(h -> {
            assertThat(h.topicId()).as("nearest centroid is topic 100").isEqualTo(100L);
            assertThat(h.similarity()).as("similarity = 1 - distance = 1.0").isCloseTo(1.0, within(1e-5));
        });
    }

    @Test
    void annQuery_narrowCollection_returnsExactlyN_noSilentUnderReturn() {
        // Proves the filtered-ANN plumbing: the SET LOCAL hnsw.iterative_scan='relaxed_order'
        // fires without error and a narrow filtered query returns its full set in distance
        // order. NOTE (Phase-1 review O1): at 3 centroids HNSW exhausts the table regardless
        // of iterative_scan, so this is a connectivity/ordering proof, NOT proof that
        // relaxed_order prevents production-scale silent under-return — that recall guarantee
        // is owned by the production-scale recall gate (RDR-156), not this fixture.
        reg(TENANT_A, "knowledge__narrow", 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__narrow", 1L, unit(384, 1.0f, 0.0f), "a", 1),
            new CentroidRecord("knowledge__narrow", 2L, unit(384, 0.6f, 0.8f), "b", 1),
            new CentroidRecord("knowledge__narrow", 3L, unit(384, 0.0f, 1.0f), "c", 1)));

        List<AnnHit> hits = repo.annQuery(
            TENANT_A, unit(384, 1.0f, 0.0f), "knowledge__narrow", false, 10);
        assertThat(hits).as("exact recall: all 3 narrow-collection centroids returned").hasSize(3);
        // Distance-ascending: 100% match first, orthogonal last.
        assertThat(hits.get(0).topicId()).isEqualTo(1L);
        assertThat(hits.get(0).similarity()).isCloseTo(1.0, within(1e-5));
        assertThat(hits.get(2).topicId()).isEqualTo(3L);
        assertThat(hits.get(2).similarity()).isCloseTo(0.0, within(1e-5));
    }

    @Test
    void annQuery_crossCollection_excludesSameCollection() {
        // Dedicated tenant: cross_collection returns EVERY foreign collection (oracle
        // `where collection != name`), so RLS-isolate from sibling tests' centroids.
        String tenant = "tenant-xcoll";
        reg(tenant, COL_A, 384);
        reg(tenant, COL_B, 384);
        repo.upsertCentroids(tenant, List.of(
            new CentroidRecord(COL_A, 11L, unit(384, 1.0f, 0.0f), "a-near", 1)));
        repo.upsertCentroids(tenant, List.of(
            new CentroidRecord(COL_B, 22L, unit(384, 1.0f, 0.0f), "b-near", 1)));

        // cross_collection=true on COL_A must skip COL_A's own centroids, return COL_B's.
        List<AnnHit> hits = repo.annQuery(
            tenant, unit(384, 1.0f, 0.0f), COL_A, true, 5);
        assertThat(hits).as("cross-collection excludes the source collection")
            .extracting(AnnHit::topicId).containsExactly(22L);
    }

    @Test
    void getForeignCentroids_returnsAllCollectionsExceptGiven() {
        // Dedicated tenant: foreign = every collection != the given one (oracle $ne).
        String tenant = "tenant-foreign";
        reg(tenant, "knowledge__fa", 384);
        reg(tenant, "docs__fb", 384);
        reg(tenant, "rdr__fc", 384);
        repo.upsertCentroids(tenant, List.of(
            new CentroidRecord("knowledge__fa", 1L, unit(384, 1.0f, 0.0f), "a", 1),
            new CentroidRecord("docs__fb",      2L, unit(384, 0.6f, 0.8f), "b", 1),
            new CentroidRecord("rdr__fc",        3L, unit(384, 0.0f, 1.0f), "c", 1)));

        List<CentroidRecord> foreign = repo.getForeignCentroids(tenant, "knowledge__fa");
        assertThat(foreign).as("excludes the given collection, returns the other two")
            .extracting(CentroidRecord::topicId).containsExactlyInAnyOrder(2L, 3L);
        // Each row carries its own collection so the caller can group/filter ($in client-side).
        assertThat(foreign).extracting(CentroidRecord::collection)
            .containsExactlyInAnyOrder("docs__fb", "rdr__fc");
        assertThat(foreign).allSatisfy(r -> assertThat(r.embedding().length).isEqualTo(384));
    }

    // ── dimensionProbe / getByCollection / delete / purge ───────────────────────

    @Test
    void dimensionProbe_returnsDimWithRows_minusOneWhenEmpty() {
        assertThat(repo.dimensionProbe(TENANT_B)).as("tenant-B has no centroids").isEqualTo(-1);

        reg(TENANT_A, "knowledge__probe", 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__probe", 1L, unit(384, 1.0f, 0.0f), "x", 1)));
        // tenant-A already has 384-dim centroids from other tests too; probe is 384.
        assertThat(repo.dimensionProbe(TENANT_A)).isEqualTo(384);
    }

    @Test
    void getByCollection_roundTripsEmbeddingExactly() {
        reg(TENANT_A, "knowledge__rt", 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__rt", 7L, unit(384, 0.6f, 0.8f), "rt", 4)));

        List<CentroidRecord> rows = repo.getByCollection(TENANT_A, "knowledge__rt");
        assertThat(rows).singleElement().satisfies(r -> {
            assertThat(r.topicId()).isEqualTo(7L);
            assertThat(r.label()).isEqualTo("rt");
            assertThat(r.docCount()).isEqualTo(4);
            assertThat(r.collection()).isEqualTo("knowledge__rt");
            assertThat(r.embedding().length).isEqualTo(384);
            assertThat(r.embedding()[0]).isCloseTo(0.6f, within(1e-5f));
            assertThat(r.embedding()[1]).isCloseTo(0.8f, within(1e-5f));
        });
    }

    @Test
    void deleteByIds_thenPurge() {
        reg(TENANT_A, "knowledge__del", 384);
        repo.upsertCentroids(TENANT_A, List.of(
            new CentroidRecord("knowledge__del", 1L, unit(384, 1.0f, 0.0f), "a", 1),
            new CentroidRecord("knowledge__del", 2L, unit(384, 0.6f, 0.8f), "b", 1),
            new CentroidRecord("knowledge__del", 3L, unit(384, 0.0f, 1.0f), "c", 1)));

        assertThat(repo.deleteByIds(TENANT_A, "knowledge__del", List.of(2L)))
            .as("one row deleted").isEqualTo(1);
        assertThat(repo.count(TENANT_A, "knowledge__del")).isEqualTo(2);
        assertThat(repo.getByCollection(TENANT_A, "knowledge__del"))
            .extracting(CentroidRecord::topicId).containsExactlyInAnyOrder(1L, 3L);

        assertThat(repo.purgeByCollection(TENANT_A, "knowledge__del"))
            .as("purge removes the remaining two").isEqualTo(2);
        assertThat(repo.count(TENANT_A, "knowledge__del")).isZero();
    }

    // ── Helpers ─────────────────────────────────────────────────────────────────

    /**
     * Superuser row count for one collection AT one dim (bypasses RLS).
     *
     * <p>RDR-191 Phase 4 (repoint-batch lane D5): {@code nexus.taxonomy_centroids_<dim>}
     * collapsed into the unified {@code nexus.taxonomy_centroids} table — dim is now an
     * {@code embedding_<dim> IS NOT NULL} predicate against that one table, not a
     * separate table name.
     */
    private long superuserCount(int dim, String collection) throws SQLException {
        try (Connection su = pg.createConnection("")) {
            var embeddingField = switch (dim) {
                case 384 -> TAXONOMY_CENTROIDS.EMBEDDING_384;
                case 768 -> TAXONOMY_CENTROIDS.EMBEDDING_768;
                case 1024 -> TAXONOMY_CENTROIDS.EMBEDDING_1024;
                default -> throw new IllegalArgumentException("unsupported dim: " + dim);
            };
            return DSL.using(su, SQLDialect.POSTGRES)
                .fetchCount(TAXONOMY_CENTROIDS,
                    TAXONOMY_CENTROIDS.COLLECTION.eq(collection).and(embeddingField.isNotNull()));
        }
    }

    /**
     * Superuser row count for one collection filed under one {@code embedding_model} (bypasses RLS):
     * the partition a centroid lives in is named by this column (RDR-225).
     */
    private long superuserModelCount(String collection, String model) throws SQLException {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES)
                .fetchCount(TAXONOMY_CENTROIDS,
                    TAXONOMY_CENTROIDS.COLLECTION.eq(collection)
                        .and(TAXONOMY_CENTROIDS.EMBEDDING_MODEL.eq(model)));
        }
    }
}
