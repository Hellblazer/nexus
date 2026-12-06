// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.TaxonomyRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.CentroidRecord;
import org.jooq.DSLContext;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the taxonomy writers of {@link TaxonomyRepository} and {@link TaxonomyCentroidRepository} on the store
 * P4.1 leaves, where the collection-name columns of {@code topics}, {@code topic_assignments}, {@code taxonomy_meta} and
 * {@code taxonomy_centroids} are gone. Each writer, latched, writes by the collection id alone; a statement that still named a name column fails
 * here with 42703. The rows are read back by id, typed, over a superuser connection.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41TaxonomyWritersPostDropTest {

    private static final String TENANT = "a3b-taxonomy";
    private static final String TS = "2026-01-01T00:00:00Z";

    private PostDropWriterEnv world;
    private TaxonomyRepository repo;
    private TaxonomyCentroidRepository centroids;
    private final AtomicInteger seq = new AtomicInteger();

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.start();
        repo = new TaxonomyRepository(world.scope, () -> true);
        centroids = new TaxonomyCentroidRepository(world.scope, () -> true);
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    // ---- fixture -----------------------------------------------------------------------------------------------

    private static String hex(String seed) {
        try {
            return HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256")
                .digest(seed.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static byte[] bytes(String seed) {
        return HexFormat.of().parseHex(hex(seed));
    }

    /** A registered collection holding the chunks {@code chunkSeeds} name. */
    private String collection(String tag, String... chunkSeeds) {
        String c = "knowledge__a3btax" + tag + seq.incrementAndGet() + "__bge-base-en-v15-768__v1";
        long id = world.collection(TENANT, c);
        for (String seed : chunkSeeds) {
            world.chunk(TENANT, id, hex(seed));
        }
        return c;
    }

    private Long registryId(String name) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private Long topicCid(long id) {
        return world.su(ctx -> ctx.select(TOPICS.COLLECTION_ID).from(TOPICS).where(TOPICS.ID.eq(id)).fetchOne(TOPICS.COLLECTION_ID));
    }

    private Long assignCid(String seed, long topicId) {
        return world.su(ctx -> ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(TENANT)).and(TOPIC_ASSIGNMENTS.DOC_ID.eq(bytes(seed)))
            .and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topicId)).fetchOne(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID));
    }

    private Integer metaCount(String collection) {
        return world.su(ctx -> ctx.select(TAXONOMY_META.LAST_DISCOVER_DOC_COUNT).from(TAXONOMY_META)
            .where(TAXONOMY_META.TENANT_ID.eq(TENANT)).and(TAXONOMY_META.COLLECTION_ID.eq(registryId(collection)))
            .fetchOne(TAXONOMY_META.LAST_DISCOVER_DOC_COUNT));
    }

    private String centroidLabel(String collection, long topicId) {
        return world.su(ctx -> ctx.select(TAXONOMY_CENTROIDS.LABEL).from(TAXONOMY_CENTROIDS)
            .where(TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT)).and(TAXONOMY_CENTROIDS.COLLECTION_ID.eq(registryId(collection)))
            .and(TAXONOMY_CENTROIDS.TOPIC_ID.eq(topicId)).fetchOne(TAXONOMY_CENTROIDS.LABEL));
    }

    private long topic(String collection) {
        return repo.insertTopic(TENANT, "t" + seq.incrementAndGet(), null, collection, 0, null, null);
    }

    private static Map<String, Object> spec(String label, String... docs) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("label", label);
        m.put("terms", "a,b");
        m.put("terms_json", "[\"a\"]");
        m.put("created_at", TS);
        m.put("doc_ids", java.util.Arrays.stream(docs).map(Rdr229P41TaxonomyWritersPostDropTest::hex).toList());
        return m;
    }

    // ---- topics ------------------------------------------------------------------------------------------------

    @Test
    void insertTopic_writesByTheCollectionId() {
        String c = collection("it");
        long a = topic(c);
        assertThat(topicCid(a)).isEqualTo(registryId(c));
    }

    @Test
    void theLabelAndReviewUpdates_writeByTheCollectionId() {
        String c = collection("up");
        long a = topic(c);
        long b = topic(c);
        long d = topic(c);

        repo.updateTopicLabel(TENANT, a, "relabelled-" + seq.incrementAndGet());
        repo.renameTopic(TENANT, b, "renamed-" + seq.incrementAndGet());
        repo.markTopicReviewed(TENANT, d, "accepted");

        assertThat(List.of(topicCid(a), topicCid(b), topicCid(d))).containsOnly(registryId(c));
        assertThat(world.<String>su(ctx -> ctx.select(TOPICS.REVIEW_STATUS).from(TOPICS).where(TOPICS.ID.eq(d)).fetchOne(TOPICS.REVIEW_STATUS)))
            .isEqualTo("accepted");
    }

    // ---- assignments -------------------------------------------------------------------------------------------

    @Test
    void assignTopic_projectionAndTheOthers_writeTheSourceCollectionsId() {
        String home = collection("ah", "as-1");
        String src = collection("as", "as-2");
        long t = topic(home);

        assertThat(repo.assignTopic(TENANT, hex("as-1"), t, "hdbscan", null, home, null)).isTrue();
        assertThat(repo.assignTopic(TENANT, hex("as-2"), t, "projection", 0.5, src, null)).isTrue();

        assertThat(assignCid("as-1", t)).isEqualTo(registryId(home));
        assertThat(assignCid("as-2", t)).isEqualTo(registryId(src));
    }

    @Test
    void theProjectionConflictArmFollowsTheWinningSourceCollection() {
        String a = collection("pa", "pc-doc");
        String b = collection("pb", "pc-doc");
        long t = topic(a);
        repo.assignTopic(TENANT, hex("pc-doc"), t, "projection", 0.2, a, null);
        assertThat(assignCid("pc-doc", t)).isEqualTo(registryId(a));

        repo.assignTopic(TENANT, hex("pc-doc"), t, "projection", 0.9, b, null);
        assertThat(assignCid("pc-doc", t)).as("a higher similarity from another source wins the row").isEqualTo(registryId(b));

        repo.assignTopic(TENANT, hex("pc-doc"), t, "projection", 0.1, a, null);
        assertThat(assignCid("pc-doc", t)).as("a lower one loses").isEqualTo(registryId(b));
    }

    @Test
    void assignMany_writesEachRowsSourceId() {
        String a = collection("ma", "am-1");
        String b = collection("mb", "am-2");
        long t = topic(a);
        List<Map<String, Object>> rows = List.of(
            Map.of("doc_id", hex("am-1"), "topic_id", t, "assigned_by", "hdbscan", "source_collection", a),
            Map.of("doc_id", hex("am-2"), "topic_id", t, "assigned_by", "hdbscan", "source_collection", b));

        assertThat(repo.assignMany(TENANT, rows)).isEqualTo(2);

        assertThat(assignCid("am-1", t)).isEqualTo(registryId(a));
        assertThat(assignCid("am-2", t)).isEqualTo(registryId(b));
    }

    @Test
    void mergeTopics_movesTheAssignmentsKeepingTheirSourceIds() {
        String c = collection("mg", "mg-1", "mg-2");
        long source = topic(c);
        long target = topic(c);
        repo.assignTopic(TENANT, hex("mg-1"), source, "hdbscan", null, c, null);
        repo.assignTopic(TENANT, hex("mg-2"), source, "hdbscan", null, c, null);
        repo.assignTopic(TENANT, hex("mg-2"), target, "hdbscan", null, c, null);

        assertThat(repo.mergeTopics(TENANT, source, target)).contains(c);

        assertThat(assignCid("mg-1", target)).as("the moved row").isEqualTo(registryId(c));
        assertThat(assignCid("mg-2", target)).as("the row both topics held").isEqualTo(registryId(c));
        assertThat(assignCid("mg-1", source)).as("the source topic holds nothing").isNull();
    }

    // ---- taxonomy_meta -----------------------------------------------------------------------------------------

    @Test
    void recordDiscoverCount_writesInsertAndConflictArmsByTheId() {
        String c = collection("dm");
        repo.recordDiscoverCount(TENANT, c, 5, TS);
        assertThat(metaCount(c)).isEqualTo(5);
        repo.recordDiscoverCount(TENANT, c, 9, TS);
        assertThat(metaCount(c)).isEqualTo(9);
    }

    // ---- persist paths -----------------------------------------------------------------------------------------

    @Test
    void persistDiscoveredTopics_writesTopicsAndAssignmentsByTheId() {
        String c = collection("pd", "pd-1", "pd-2");

        List<Long> ids = repo.persistDiscoveredTopics(TENANT, c, List.of(spec("pd-a", "pd-1"), spec("pd-b", "pd-2")));

        assertThat(ids).hasSize(2);
        assertThat(topicCid(ids.get(0))).isEqualTo(registryId(c));
        assertThat(topicCid(ids.get(1))).isEqualTo(registryId(c));
        assertThat(assignCid("pd-1", ids.get(0))).isEqualTo(registryId(c));
        assertThat(assignCid("pd-2", ids.get(1))).isEqualTo(registryId(c));
    }

    @Test
    void persistRebuildTopics_writesTopicsAssignmentsAndTheManualTransfersByTheId() {
        String c = collection("pr", "pr-1", "pr-2");
        List<Long> ids = repo.persistDiscoveredTopics(TENANT, c, List.of(spec("pr-old", "pr-1")));

        List<Long> rebuilt = repo.persistRebuildTopics(TENANT, c, List.of(spec("pr-a", "pr-1"), spec("pr-b")), Map.of(hex("pr-2"), 1));

        assertThat(rebuilt).hasSize(2).doesNotContainAnyElementsOf(ids);
        assertThat(topicCid(rebuilt.get(0))).isEqualTo(registryId(c));
        assertThat(topicCid(rebuilt.get(1))).isEqualTo(registryId(c));
        assertThat(assignCid("pr-1", rebuilt.get(0))).isEqualTo(registryId(c));
        assertThat(assignCid("pr-2", rebuilt.get(1))).as("the manual transfer").isEqualTo(registryId(c));
    }

    @Test
    void persistSplit_writesTheChildrenAndTheirAssignmentsByTheId() {
        String c = collection("ps", "ps-1", "ps-2");
        long parent = topic(c);

        List<Long> kids = repo.persistSplit(TENANT, parent, c, List.of(spec("ps-a", "ps-1"), spec("ps-b", "ps-2")));

        assertThat(kids).hasSize(2);
        assertThat(topicCid(kids.get(0))).isEqualTo(registryId(c));
        assertThat(topicCid(kids.get(1))).isEqualTo(registryId(c));
        assertThat(assignCid("ps-1", kids.get(0))).isEqualTo(registryId(c));
        assertThat(assignCid("ps-2", kids.get(1))).isEqualTo(registryId(c));
    }

    // ---- fidelity imports --------------------------------------------------------------------------------------

    @Test
    void importTopic_importAssignment_andImportMeta_writeInsertAndConflictArmsByTheId() {
        String c = collection("ti", "ia-1");
        String other = collection("tj", "ia-1");
        long id = 700_000L + seq.incrementAndGet();
        repo.importTopic(TENANT, id, "imp-" + id, null, c, null, 0, TS, "pending", null);
        assertThat(topicCid(id)).isEqualTo(registryId(c));
        repo.importTopic(TENANT, id, "imp-" + id, null, c, null, 0, TS, "accepted", null);
        assertThat(world.<String>su(ctx -> ctx.select(TOPICS.REVIEW_STATUS).from(TOPICS).where(TOPICS.ID.eq(id)).fetchOne(TOPICS.REVIEW_STATUS)))
            .as("the conflict arm").isEqualTo("accepted");
        assertThat(topicCid(id)).isEqualTo(registryId(c));

        repo.importAssignment(TENANT, hex("ia-1"), id, "hdbscan", 0.3, TS, c);
        assertThat(assignCid("ia-1", id)).isEqualTo(registryId(c));
        repo.importAssignment(TENANT, hex("ia-1"), id, "projection", 0.4, TS, other);
        assertThat(assignCid("ia-1", id)).as("the conflict arm re-points the row at the incoming source").isEqualTo(registryId(other));

        repo.importTaxonomyMeta(TENANT, c, 4, TS);
        assertThat(metaCount(c)).isEqualTo(4);
        repo.importTaxonomyMeta(TENANT, c, 8, TS);
        assertThat(metaCount(c)).isEqualTo(8);
    }

    @Test
    void theBatchImports_writeEveryRowByItsCollectionId() {
        String a = collection("ba", "bi-1");
        String b = collection("bb", "bi-2");
        long t1 = 710_000L + seq.incrementAndGet();
        long t2 = 710_000L + seq.incrementAndGet();

        repo.importBatch(TENANT, "topic", List.of(
            Map.of("id", t1, "label", "bt-" + t1, "collection", a, "created_at", TS, "review_status", "pending"),
            Map.of("id", t2, "label", "bt-" + t2, "collection", b, "created_at", TS, "review_status", "pending")));
        assertThat(topicCid(t1)).isEqualTo(registryId(a));
        assertThat(topicCid(t2)).isEqualTo(registryId(b));

        repo.importBatch(TENANT, "assignment", List.of(
            Map.of("doc_id", hex("bi-1"), "topic_id", t1, "assigned_by", "hdbscan", "source_collection", a),
            Map.of("doc_id", hex("bi-2"), "topic_id", t2, "assigned_by", "hdbscan", "source_collection", b)));
        assertThat(assignCid("bi-1", t1)).isEqualTo(registryId(a));
        assertThat(assignCid("bi-2", t2)).isEqualTo(registryId(b));

        repo.importBatch(TENANT, "meta", List.of(
            Map.of("collection", a, "last_discover_doc_count", 1, "last_discover_at", TS),
            Map.of("collection", b, "last_discover_doc_count", 2, "last_discover_at", TS)));
        assertThat(metaCount(a)).isEqualTo(1);
        assertThat(metaCount(b)).isEqualTo(2);
    }

    // ---- taxonomy_centroids ------------------------------------------------------------------------------------

    @Test
    void upsertCentroids_writesInsertAndConflictArmsByTheId() {
        String c = collection("ce");
        long t = topic(c);

        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(c, t, new float[768], "label-1", 1)));
        assertThat(centroidLabel(c, t)).isEqualTo("label-1");

        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(c, t, new float[768], "label-2", 2)));
        assertThat(centroidLabel(c, t)).as("the DO UPDATE arm").isEqualTo("label-2");
    }

    /**
     * The centroid write path through {@code DimTables.CENTROIDS} on POST5 (linda 2026-12-06): the table accessor still carries a
     * {@code collection} field looked up by name, which is null once the jOOQ classes are regenerated without the column, so a write arm that
     * rendered it would fail. The topic is seeded by id alone (this test is about the centroid statements, not {@code insertTopic}); each
     * write arm runs and the rows are read back by id: insert, the DO UPDATE arm, a delete by topic ids, a purge of the collection. A
     * statement that named the dropped column fails here with 42703.
     */
    @Test
    void theCentroidWriteArms_renderNoCollectionColumn() {
        String c = collection("cw");
        long id = registryId(c);
        long t1 = seedTopicById(id);
        long t2 = seedTopicById(id);

        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(c, t1, new float[768], "w-1", 1), new CentroidRecord(c, t2, new float[768], "w-2", 2)));
        assertThat(centroidRows(id)).containsExactlyInAnyOrder("w-1", "w-2");

        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(c, t1, new float[768], "w-1b", 3)));
        assertThat(centroidRows(id)).as("the DO UPDATE arm, one row per topic").containsExactlyInAnyOrder("w-1b", "w-2");

        assertThat(centroids.deleteByIds(TENANT, c, List.of(t1))).isEqualTo(1);
        assertThat(centroidRows(id)).containsExactly("w-2");

        assertThat(centroids.purgeByCollection(TENANT, c)).isEqualTo(1);
        assertThat(centroidRows(id)).isEmpty();
    }

    private long seedTopicById(long collectionId) {
        return world.su(ctx -> ctx.insertInto(TOPICS)
            .set(TOPICS.TENANT_ID, TENANT)
            .set(TOPICS.LABEL, "seed" + seq.incrementAndGet())
            .set(TOPICS.DOC_COUNT, 0)
            .set(TOPICS.REVIEW_STATUS, "pending")
            .set(TOPICS.CREATED_AT, java.time.OffsetDateTime.parse("2026-01-01T00:00:00Z"))
            .set(TOPICS.COLLECTION_ID, collectionId)
            .returningResult(TOPICS.ID).fetchOne().get(TOPICS.ID));
    }

    private List<String> centroidRows(long collectionId) {
        return world.su(ctx -> ctx.select(TAXONOMY_CENTROIDS.LABEL).from(TAXONOMY_CENTROIDS)
            .where(TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT)).and(TAXONOMY_CENTROIDS.COLLECTION_ID.eq(collectionId))
            .fetch(TAXONOMY_CENTROIDS.LABEL));
    }
}
