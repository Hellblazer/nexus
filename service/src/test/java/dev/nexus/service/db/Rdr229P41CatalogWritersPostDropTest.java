// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.OffsetDateTime;
import java.util.List;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): {@link CatalogIdStamps#repairCascadedIdsFrom} on the store P4.1 leaves, where
 * {@code topic_assignments.source_collection} and {@code chunk_orphaned_at.collection} are gone. After a re-home the rows of the moved chunks
 * carry the target's id and nothing else is written.
 *
 * <p>The other converted catalog writers ({@code ManifestReplace.update}, {@code CatalogMoves.rekeyHighlights}) cannot run on this store yet:
 * their statements share a transaction with reads of the dropped columns and with {@code CatalogRepository}, which are other sessions'
 * (nexus-p2m1x.35 hand-back). The head-schema tests of the two (ManifestReplaceDiffTest, CollectionRenameIdTest) cover them until then.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41CatalogWritersPostDropTest {

    private static final String TENANT = "a3b-catalog";
    private static final OffsetDateTime NOW = OffsetDateTime.parse("2026-12-06T00:00:00Z");

    private PostDropWriterEnv world;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.start();
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    @Test
    void repairCascadedIdsFrom_movesTheAssignmentsOfAMovedChunkToTheTargetsId_andLeavesThoseOfAChunkLeftBehind() {
        long src = world.collection(TENANT, "knowledge__a3bcatsrc__bge-base-en-v15-768__v1");
        long tgt = world.collection(TENANT, "knowledge__a3bcattgt__bge-base-en-v15-768__v1");
        String moved = Chash.ofText("a3b-moved").toHex();
        String kept = Chash.ofText("a3b-kept").toHex();
        // fixture rows are written by id directly: the taxonomy writers belong to another session's A3b branch
        long topic = world.su(ctx -> ctx.insertInto(TOPICS, TOPICS.TENANT_ID, TOPICS.LABEL, TOPICS.DOC_COUNT, TOPICS.REVIEW_STATUS,
                TOPICS.COLLECTION_ID, TOPICS.CREATED_AT)
            .values(TENANT, "a3b-topic", 0, "pending", src, NOW).returningResult(TOPICS.ID).fetchOne().get(TOPICS.ID));
        // "moved" starts at the source; "kept" is at both (a collision the re-home left behind)
        world.chunk(TENANT, src, moved);
        world.chunk(TENANT, src, kept);
        world.chunk(TENANT, tgt, kept);
        String model = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(src)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL));
        for (String doc : List.of(moved, kept)) {
            world.su(ctx -> ctx.insertInto(TOPIC_ASSIGNMENTS, TOPIC_ASSIGNMENTS.TENANT_ID, TOPIC_ASSIGNMENTS.DOC_ID, TOPIC_ASSIGNMENTS.TOPIC_ID,
                    TOPIC_ASSIGNMENTS.ASSIGNED_BY, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, TOPIC_ASSIGNMENTS.ASSIGNED_AT,
                    TOPIC_ASSIGNMENTS.EMBEDDING_MODEL)
                .values(TENANT, Chash.fromHex(doc).toBytes(), topic, "hdbscan", src, NOW, model).execute());
        }
        // the re-home: the chunk of "moved" is re-filed under the target
        world.su(ctx -> ctx.update(CHUNKS).set(CHUNKS.COLLECTION_ID, tgt).where(CHUNKS.TENANT_ID.eq(TENANT))
            .and(CHUNKS.COLLECTION_ID.eq(src)).and(CHUNKS.CHASH.eq(Chash.fromHex(moved).toBytes())).execute());

        world.scope.withTenant(TENANT, ctx -> {
            CatalogIdStamps.repairCascadedIdsFrom(ctx, TENANT, src, tgt, "knowledge__a3bcattgt__bge-base-en-v15-768__v1");
            return null;
        });

        assertThat(sourceIdOf(moved, topic)).as("the moved chunk's assignment follows it to the target").isEqualTo(tgt);
        assertThat(sourceIdOf(kept, topic)).as("the chunk left behind keeps the source's id").isEqualTo(src);
    }

    private Long sourceIdOf(String chashHex, long topic) {
        return world.su(ctx -> ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(TENANT)).and(TOPIC_ASSIGNMENTS.DOC_ID.eq(Chash.fromHex(chashHex).toBytes()))
            .and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topic)).fetchOne(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID));
    }
}
