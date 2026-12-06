// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import dev.nexus.service.datamove.Gate3;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): {@link ManifestReplace#replace} from gate 3 on the store P4.1 leaves, where {@code catalog_document_chunks.collection} and
 * {@code chunks.collection} are gone: the stored rows are read with the registry's current label of their id, the chunk rows of the deleted and rewritten
 * ones are locked by id, and no chunk name is looked up. The registry's own reads still select {@code superseded_by} (another branch's), so the store carries
 * the read-only stand-in column ({@link PostDropWriterEnv#startWithRegistryText}). What it does not reach: a replace that INSERTS a new position
 * ({@code CatalogRepository.insertManifestChunkRows} is another session's); the head-schema ManifestReplaceDiffTest covers the whole diff.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41ManifestReplacePostDropTest {

    private static final String TENANT = "a3b-replace";
    private static final Gate3 LATCHED = () -> true;

    private PostDropWriterEnv world;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        RegistryIdOnly.forgetForTests();
        world = PostDropWriterEnv.startWithRegistryText();
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private record Doc(String tumbler, String label, long collectionId, String[] chashes) { }

    /** A document of a fresh collection holding {@code n} manifest rows over {@code n} chunks. */
    private Doc manifested(int n) {
        String label = "knowledge__a3brp" + (seq++) + "__bge-base-en-v15-768__v1";
        long cid = world.collection(TENANT, label);
        String doc = "a3b-rp-" + (seq++);
        world.document(TENANT, doc);
        String[] chashes = new String[n];
        for (int i = 0; i < n; i++) {
            chashes[i] = Chash.ofText(doc + "-" + i).toHex();
            world.chunk(TENANT, cid, chashes[i]);
            String model = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(cid)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL));
            final int position = i;
            final String chash = chashes[i];
            world.su(ctx -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, position).set(CATALOG_DOCUMENT_CHUNKS.CHASH, Chash.fromHex(chash).toBytes())
                .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, position).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, cid)
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model).execute());
        }
        return new Doc(doc, label, cid, chashes);
    }

    private List<Integer> positions(String doc) {
        return world.su(ctx -> ctx.select(CATALOG_DOCUMENT_CHUNKS.POSITION).from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc))
            .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION).fetch(CATALOG_DOCUMENT_CHUNKS.POSITION));
    }

    private Integer chunkIndexAt(String doc, int position) {
        return world.su(ctx -> ctx.select(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX).from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc))
            .and(CATALOG_DOCUMENT_CHUNKS.POSITION.eq(position)).fetchOne(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX));
    }

    @Test
    void anEmptyReplace_deletesTheStoredRows_andNamesThemByTheRegistrysLabelOfTheirId() {
        Doc d = manifested(2);

        var before = world.scope.withTenant(TENANT, ctx -> ManifestReplace.replace(ctx, TENANT, d.tumbler(), d.label(), List.of(), LATCHED));

        assertThat(before).as("the rows the document held").hasSize(2);
        assertThat(before).allSatisfy(g -> {
            assertThat(g.collection()).as("shown under the registry's label of the row's id").isEqualTo(d.label());
            assertThat(g.collectionId()).isEqualTo(d.collectionId());
        });
        assertThat(positions(d.tumbler())).as("every stored row is gone").isEmpty();
    }

    @Test
    void aReplaceThatChangesOneRowAndDropsAnother_rewritesTheOneAndDeletesTheOther() {
        Doc d = manifested(3);
        List<Map<String, Object>> rows = List.of(
            Map.of("position", 0, "chash", d.chashes()[0], "chunk_index", 0),
            Map.of("position", 1, "chash", d.chashes()[1], "chunk_index", 7));

        var before = world.scope.withTenant(TENANT, ctx -> ManifestReplace.replace(ctx, TENANT, d.tumbler(), d.label(), rows, LATCHED));

        assertThat(before).as("the diff applied, and the three rows it read are returned").hasSize(3);
        assertThat(positions(d.tumbler())).as("position 2 is deleted").containsExactly(0, 1);
        assertThat(chunkIndexAt(d.tumbler(), 1)).as("position 1 is rewritten").isEqualTo(7);
        assertThat(chunkIndexAt(d.tumbler(), 0)).as("position 0 is as it was").isEqualTo(0);
    }
}
