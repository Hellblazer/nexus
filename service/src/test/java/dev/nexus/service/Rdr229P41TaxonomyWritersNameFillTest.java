// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.TaxonomyRepository;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.CentroidRecord;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35), the other half of {@link Rdr229P41TaxonomyWritersPostDropTest}: on the store BEFORE the drop, where the
 * name columns of {@code topics}, {@code topic_assignments}, {@code taxonomy_meta} and {@code taxonomy_centroids} still exist, the taxonomy
 * writers write the collection id only and the A3a W-B triggers (vectors-090) fill the name from it. Each case reads the stored row back and
 * asserts the id AND the name the trigger gave it, so a writer that stops naming the column cannot leave a row with a blank or another
 * collection's name. A conflict arm that moves a row to another collection's id (the winning projection, a merge, an import) ends with the
 * name of the collection it now points at: the trigger acts on an UPDATE that moved the id and left the name.
 *
 * <p>This class reads the dropped columns by design and goes with them (Phase H, when the generated classes lose them).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41TaxonomyWritersNameFillTest {

    private static final String TENANT = "a3b-taxonomy-fill";
    private static final String TS = "2026-01-01T00:00:00Z";

    private org.testcontainers.containers.PostgreSQLContainer<?> pg;
    private com.zaxxer.hikari.HikariDataSource ds;
    private TaxonomyRepository repo;
    private TaxonomyCentroidRepository centroids;
    private final AtomicInteger seq = new AtomicInteger();

    @BeforeAll
    void boot() throws Exception {
        // the store P4.1's drop starts from: stamped, with the id unique indexes the id arbiters name (a plain migrated store has none)
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        }
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        ds = new com.zaxxer.hikari.HikariDataSource(cfg);
        TenantScope scope = new TenantScope(ds);
        repo = new TaxonomyRepository(scope, () -> true);
        centroids = new TaxonomyCentroidRepository(scope, () -> true);
    }

    @AfterAll
    void stop() {
        if (ds != null) {
            ds.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    // ---- fixture -----------------------------------------------------------------------------------------------

    private <T> T su(Function<DSLContext, T> body) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return body.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String hex(String seed) {
        try {
            return HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256")
                .digest(seed.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** A registered collection holding the chunks {@code chunkSeeds} name. */
    private String collection(String tag, String... chunkSeeds) {
        String c = "knowledge__a3bfill" + tag + seq.incrementAndGet() + "__bge-base-en-v15-768__v1";
        su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, c);
            for (String seed : chunkSeeds) {
                PgContainerHelper.insertChunks(ctx, TENANT, c, List.of(hex(seed)), List.of("seed " + seed),
                    List.of(new float[768]), List.of(Map.of()));
            }
            return null;
        });
        return c;
    }

    private Long registryId(String name) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    /** The stored (id, name) pair of a topic. */
    private List<Object> topicPair(long id) {
        return su(ctx -> ctx.select(TOPICS.COLLECTION_ID, TOPICS.COLLECTION).from(TOPICS).where(TOPICS.ID.eq(id))
            .fetchOne(r -> List.<Object>of(r.value1(), r.value2())));
    }

    private List<Object> assignPair(String seed, long topicId) {
        return su(ctx -> ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(TENANT)).and(TOPIC_ASSIGNMENTS.DOC_ID.eq(HexFormat.of().parseHex(hex(seed))))
            .and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topicId)).fetchOne(r -> List.<Object>of(r.value1(), r.value2())));
    }

    private List<Object> metaPair(String collection) {
        return su(ctx -> ctx.select(TAXONOMY_META.COLLECTION_ID, TAXONOMY_META.COLLECTION).from(TAXONOMY_META)
            .where(TAXONOMY_META.TENANT_ID.eq(TENANT)).and(TAXONOMY_META.COLLECTION_ID.eq(registryId(collection)))
            .fetchOne(r -> List.<Object>of(r.value1(), r.value2())));
    }

    private List<Object> pairOf(String collection) {
        return List.of(registryId(collection), collection);
    }

    private long topic(String collection) {
        return repo.insertTopic(TENANT, "t" + seq.incrementAndGet(), null, collection, 0, null, null);
    }

    private static Map<String, Object> spec(String label, String... docs) {
        return Map.of("label", label, "terms", "a,b", "terms_json", "[\"a\"]", "created_at", TS,
            "doc_ids", java.util.Arrays.stream(docs).map(Rdr229P41TaxonomyWritersNameFillTest::hex).toList());
    }

    // ---- topics ------------------------------------------------------------------------------------------------

    @Test
    void topicWriters_leaveTheIdAndTheTriggersName() {
        String c = collection("tp", "tp-1", "tp-2");
        long a = topic(c);
        assertThat(topicPair(a)).as("insertTopic").isEqualTo(pairOf(c));

        repo.updateTopicLabel(TENANT, a, "relabelled-" + seq.incrementAndGet());
        repo.renameTopic(TENANT, a, "renamed-" + seq.incrementAndGet());
        repo.markTopicReviewed(TENANT, a, "accepted");
        assertThat(topicPair(a)).as("the updates keep the pair").isEqualTo(pairOf(c));

        String d = collection("pd", "pd-1");
        List<Long> found = repo.persistDiscoveredTopics(TENANT, d, List.of(spec("pd-a", "pd-1")));
        assertThat(topicPair(found.get(0))).as("persistDiscoveredTopics").isEqualTo(pairOf(d));
        assertThat(assignPair("pd-1", found.get(0))).isEqualTo(pairOf(d));

        String r = collection("pr", "pr-1", "pr-2");
        List<Long> rebuilt = repo.persistRebuildTopics(TENANT, r, List.of(spec("pr-a", "pr-1"), spec("pr-b")), Map.of(hex("pr-2"), 1));
        assertThat(rebuilt).allSatisfy(id -> assertThat(topicPair(id)).as("persistRebuildTopics").isEqualTo(pairOf(r)));
        assertThat(assignPair("pr-1", rebuilt.get(0))).as("a rebuilt assignment").isEqualTo(pairOf(r));
        assertThat(assignPair("pr-2", rebuilt.get(1))).as("the manual transfer").isEqualTo(pairOf(r));

        String s = collection("ps", "ps-1");
        long parent = topic(s);
        List<Long> kids = repo.persistSplit(TENANT, parent, s, List.of(spec("ps-a", "ps-1")));
        assertThat(topicPair(kids.get(0))).as("persistSplit").isEqualTo(pairOf(s));
        assertThat(assignPair("ps-1", kids.get(0))).isEqualTo(pairOf(s));
    }

    // ---- assignments -------------------------------------------------------------------------------------------

    @Test
    void assignmentWriters_endWithTheNameOfTheCollectionTheRowPointsAt() {
        String home = collection("ah", "as-1");
        String a = collection("pa", "pc-doc", "ma-1");
        String b = collection("pb", "pc-doc");
        long t = topic(home);

        repo.assignTopic(TENANT, hex("as-1"), t, "hdbscan", null, home, null);
        assertThat(assignPair("as-1", t)).as("a non-projection assignment").isEqualTo(pairOf(home));

        repo.assignTopic(TENANT, hex("pc-doc"), t, "projection", 0.2, a, null);
        assertThat(assignPair("pc-doc", t)).isEqualTo(pairOf(a));
        repo.assignTopic(TENANT, hex("pc-doc"), t, "projection", 0.9, b, null);
        assertThat(assignPair("pc-doc", t)).as("the winning projection moves the row to b: the name follows its id").isEqualTo(pairOf(b));
        repo.assignTopic(TENANT, hex("pc-doc"), t, "projection", 0.1, a, null);
        assertThat(assignPair("pc-doc", t)).as("a lower one loses").isEqualTo(pairOf(b));

        repo.assignMany(TENANT, List.of(Map.of("doc_id", hex("ma-1"), "topic_id", t, "assigned_by", "hdbscan", "source_collection", a)));
        assertThat(assignPair("ma-1", t)).as("assignMany").isEqualTo(pairOf(a));
    }

    @Test
    void mergeTopics_movedRowsTakeTheirSourceCollectionsName() {
        String c = collection("mg", "mg-1", "mg-2");
        String other = collection("mo", "mg-2");
        long source = topic(c);
        long target = topic(c);
        repo.assignTopic(TENANT, hex("mg-1"), source, "hdbscan", null, c, null);
        repo.assignTopic(TENANT, hex("mg-2"), source, "projection", 0.9, other, null);
        repo.assignTopic(TENANT, hex("mg-2"), target, "projection", 0.1, c, null);

        assertThat(repo.mergeTopics(TENANT, source, target)).contains(c);

        assertThat(assignPair("mg-1", target)).as("the moved row").isEqualTo(pairOf(c));
        assertThat(assignPair("mg-2", target)).as("the row both held: the higher similarity wins, name with its id").isEqualTo(pairOf(other));
    }

    // ---- taxonomy_meta -----------------------------------------------------------------------------------------

    @Test
    void metaWriters_leaveTheIdAndTheTriggersName() {
        String c = collection("dm");
        repo.recordDiscoverCount(TENANT, c, 5, TS);
        assertThat(metaPair(c)).isEqualTo(pairOf(c));
        repo.recordDiscoverCount(TENANT, c, 9, TS);
        assertThat(metaPair(c)).as("the conflict arm").isEqualTo(pairOf(c));

        String i = collection("im");
        repo.importTaxonomyMeta(TENANT, i, 4, TS);
        repo.importTaxonomyMeta(TENANT, i, 8, TS);
        assertThat(metaPair(i)).isEqualTo(pairOf(i));

        String b = collection("bm");
        repo.importBatch(TENANT, "meta", List.of(Map.of("collection", b, "last_discover_doc_count", 1, "last_discover_at", TS)));
        assertThat(metaPair(b)).isEqualTo(pairOf(b));
    }

    // ---- rename (the retired name path's body: id re-home) -----------------------------------------------------

    /**
     * The name body of the rename stays until the cat2 merge deletes it; it re-homes every row onto the target's id and the W-B trigger
     * names the rows after the target. On the POST5 shape the body is not reachable (its job-lock check reads reembed_jobs' dropped
     * name columns, a reembed-job writer's own A3b item), so the body is exercised here, while the columns exist.
     */
    @Test
    void renameCollection_rehomesEveryRowOntoTheTargetsIdAndTheTriggersNameThem() {
        String from = collection("rf", "rn-doc");
        String to = collection("rt", "rn-doc");
        long t = topic(from);
        repo.assignTopic(TENANT, hex("rn-doc"), t, "hdbscan", null, from, null);
        repo.recordDiscoverCount(TENANT, from, 3, TS);

        Map<String, Integer> counts = repo.renameCollection(TENANT, from, to);

        assertThat(counts).containsEntry("topics", 1).containsEntry("assignments", 1).containsEntry("meta", 1);
        assertThat(registryId(to)).isNotEqualTo(registryId(from));
        assertThat(topicPair(t)).isEqualTo(pairOf(to));
        assertThat(assignPair("rn-doc", t)).isEqualTo(pairOf(to));
        assertThat(metaPair(to)).isEqualTo(pairOf(to));
        Integer left = su(ctx -> ctx.fetchCount(TAXONOMY_META, TAXONOMY_META.TENANT_ID.eq(TENANT)
            .and(TAXONOMY_META.COLLECTION_ID.eq(registryId(from)))));
        assertThat(left).as("nothing is left under the old collection").isZero();
    }

    // ---- fidelity imports --------------------------------------------------------------------------------------

    @Test
    void importWriters_leaveTheIdAndTheTriggersName() {
        String c = collection("ti", "ia-1");
        String other = collection("tj", "ia-1");
        long id = 700_000L + seq.incrementAndGet();
        repo.importTopic(TENANT, id, "imp-" + id, null, c, null, 0, TS, "pending", null);
        repo.importTopic(TENANT, id, "imp-" + id, null, c, null, 0, TS, "accepted", null);
        assertThat(topicPair(id)).isEqualTo(pairOf(c));

        repo.importAssignment(TENANT, hex("ia-1"), id, "hdbscan", 0.3, TS, c);
        assertThat(assignPair("ia-1", id)).isEqualTo(pairOf(c));
        repo.importAssignment(TENANT, hex("ia-1"), id, "projection", 0.4, TS, other);
        assertThat(assignPair("ia-1", id)).as("the conflict arm re-points the row: the name follows").isEqualTo(pairOf(other));

        String a = collection("ba", "bi-1");
        long t1 = 710_000L + seq.incrementAndGet();
        repo.importBatch(TENANT, "topic", List.of(Map.of("id", t1, "label", "bt-" + t1, "collection", a, "created_at", TS, "review_status", "pending")));
        repo.importBatch(TENANT, "assignment", List.of(
            Map.of("doc_id", hex("bi-1"), "topic_id", t1, "assigned_by", "hdbscan", "source_collection", a)));
        assertThat(topicPair(t1)).isEqualTo(pairOf(a));
        assertThat(assignPair("bi-1", t1)).isEqualTo(pairOf(a));
    }

    // ---- taxonomy_centroids ------------------------------------------------------------------------------------

    @Test
    void upsertCentroids_leaveTheIdAndTheTriggersName() {
        String c = collection("ce");
        long t = topic(c);
        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(c, t, new float[768], "label-1", 1)));
        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(c, t, new float[768], "label-2", 2)));

        List<List<Object>> rows = su(ctx -> ctx.select(TAXONOMY_CENTROIDS.COLLECTION_ID, TAXONOMY_CENTROIDS.COLLECTION, TAXONOMY_CENTROIDS.LABEL)
            .from(TAXONOMY_CENTROIDS).where(TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT)).and(TAXONOMY_CENTROIDS.TOPIC_ID.eq(t))
            .fetch(r -> List.<Object>of(r.value1(), r.value2(), r.value3())));
        assertThat(rows).as("one row, the DO UPDATE arm applied, the name the trigger's").containsExactly(List.of(registryId(c), c, "label-2"));
    }
}
