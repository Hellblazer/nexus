// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.SharedLabelTestBase;
import dev.nexus.service.datamove.Gate3;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35), the sites that read chunk rows beside the registry, on a store where a tombstone and a live row share a label
 * ({@link SharedLabelTestBase}):
 *
 * <ul>
 *   <li>{@code QuarantineOrigin.retagRowsOf}: the tag it writes names the origin's NEW label by the id of that label's live holder;</li>
 *   <li>{@code DepartedWriterSpans.clearDisplaced}: a chunk that moved from a tombstone to the live holder of the same label is displaced,
 *       because the pair is (collection_id, chash), never (label, chash).</li>
 * </ul>
 */
class A5SharedLabelChunkSitesTest extends SharedLabelTestBase {

    private static final Gate3 LATCHED = () -> true;
    private static final Map<String, Object> SPAN =
        Map.of("line_start", 5, "line_end", 9, "chunk_start_char", 50, "chunk_end_char", 90);

    @BeforeAll
    void theManifestKeyGoes() throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            PgContainerHelper.dropCatalogChunksFk(c);
        }
    }

    private long idOf(String name) throws Exception {
        return su(d -> d.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    // ---- QuarantineOrigin.retagRowsOf ---------------------------------------------------------------------------------------------------

    @Test
    void aRetagToALabelThatATombstoneAlsoBearsTagsTheLiveHoldersId() throws Exception {
        String from = "docs__a5rt" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + from;
        registerCollection(from);
        registerCollection(sibling);
        long originId = idOf(from);
        String hex = Chash.ofText("a5 retag " + from).toHex();
        su(d -> {
            PgContainerHelper.insertChunks(d, TENANT, sibling, List.of(hex), List.of("a5 retag"), List.of(new float[384]),
                List.of(Map.<String, Object>of("origin_collection", from, QuarantineOrigin.ORIGIN_ID_KEY, originId)));
            return null;
        });
        // the rename registered `to` as the live holder; an older tombstone bears the same label
        Shared to = sharedLabel("a5rt-to", "a5rt-owner-t", "a5rt-owner-l");

        int n = tenantScope.withTenant(TENANT, ctx -> QuarantineOrigin.retagRowsOf(ctx, TENANT, from, to.label(), Gate3.never()));

        assertThat(n).as("the one quarantine row is retagged").isEqualTo(1);
        var tag = su(d -> d.select(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection"),
                DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, QuarantineOrigin.ORIGIN_ID_KEY))
            .from(CHUNKS).where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(hex))).fetchOne());
        assertThat(tag.value1()).isEqualTo(to.label());
        assertThat(tag.value2()).as("the origin id is the live holder's, not the tombstone's").isEqualTo(String.valueOf(to.liveId()));
    }

    // ---- DepartedWriterSpans.clearDisplaced ---------------------------------------------------------------------------------------------

    @Test
    void aChunkThatMovedFromATombstoneToTheLiveHolderOfTheSameLabelIsDisplaced() throws Exception {
        String label = "code__a5dw" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
        registerCollection(label);
        long tomb = idOf(label);
        String h = Chash.ofText("a5 displaced " + seq.incrementAndGet()).toHex();
        String doc = "a5-dw-doc-" + seq.incrementAndGet();
        su(d -> {
            PgContainerHelper.insertChunks(d, TENANT, label, List.of(h), List.of("a5 displaced"), List.of(unit()), List.of(SPAN));
            PgContainerHelper.ownChunks(d, TENANT, label, h);   // E: a holder of the chunk with no span
            return null;
        });
        retire(tomb);
        long live = registerLive(label, "a5dw-owner-l", "code", MODEL);
        su(d -> {
            PgContainerHelper.insertCatalogDocument(d, TENANT, doc);
            // the document's manifest after its upsert: position 1 now names the live holder of the label
            d.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 1).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 1)
                .set(CATALOG_DOCUMENT_CHUNKS.CHASH, HexFormat.of().parseHex(h))
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, label).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, live)
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, MODEL).execute();
            return null;
        });
        // before the upsert the document held the same chunk at position 1 under the TOMBSTONE of the label
        var was = new DepartedWriterSpans.Gone(label, HexFormat.of().parseHex(h), 5, 9, 50, 90, tomb);

        int cleared = tenantScope.withTenant(TENANT,
            ctx -> DepartedWriterSpans.clearDisplaced(ctx, TENANT, doc, label, Map.of(1, was), Map.of(1, h), LATCHED));

        assertThat(cleared).as("the tombstone's copy of the chunk is no longer held by the document: its span is cleared").isEqualTo(1);
    }

    private static float[] unit() {
        float[] v = new float[384];
        v[0] = 1f;
        return v;
    }
}
