// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.AtomicWriteTestBase;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P3.1 stage 2b, chunks family (nexus-p2m1x.17): the two chunk UPDATE writers outside {@code PgVectorRepository}
 * that live in package {@code db}, {@link QuarantineOrigin#retagRowsOf} and {@link DepartedWriterSpans#clear}.
 *
 * <p>Each rewrites chunk rows without naming the collection. The retag also gains the id of the origin it names,
 * {@code origin_collection_id}, a metadata key beside {@code origin_collection} (the tag the engine's move writes), so a
 * reader can follow a rename by id.
 *
 * <p>RDR-229 P4.0 stage B: both writers are id-only. A chunk with no {@code collection_id} is no sibling of any origin and
 * no span holder (the state a P3.1 stamp had to repair cannot exist past gate 3, which refuses to latch on one), and a
 * quarantine row is its origin's by {@code origin_collection_id}: a row that carries only the label is skipped. The
 * fixtures here build the rows the real writers produce on a latched store (stamped id, tag with the origin's id) and
 * pin the skips beside them.
 */
class Rdr229P31ChunkSideWritersTest extends AtomicWriteTestBase {

    private static final String T = "p31-side-writers";
    private static final List<String> SPAN_KEYS = List.of("line_start", "line_end", "chunk_start_char", "chunk_end_char");

    private String col(String tag) {
        return "knowledge__p31s" + tag + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
    }

    private void register(String name, String state) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, T, name);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, state)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T).and(CATALOG_COLLECTIONS.NAME.eq(name))).execute();
        }
    }

    private Long registryId(String name) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(name))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        }
    }

    private record Row(Long collectionId, String metadata) {}

    private Row row(String collection, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var r = DSL.using(su, SQLDialect.POSTGRES).select(CHUNKS.COLLECTION_ID, CHUNKS.METADATA).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION.eq(collection))
                .and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(hex))).fetchOne();
            JSONB meta = r.value2();
            return new Row(r.value1(), meta == null ? null : meta.data());
        }
    }

    // ---- QuarantineOrigin.retagRowsOf --------------------------------------------------------------------------

    private void quarantineRow(String sibling, String hex, String text, Map<String, Object> meta) throws Exception {
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertChunks(DSL.using(su, SQLDialect.POSTGRES), T, sibling, List.of(hex),
                List.of(text), List.of(new float[384]), List.of(meta));
        }
    }

    @Test
    void theRetagTagsTheOriginByNameAndId_andKeepsTheRowsOwnId() throws Exception {
        String from = col("from");
        String to = col("to");
        String sibling = "quarantine-" + from;
        register(from, "live");
        register(to, "live");
        register(sibling, "quarantine");
        String hex = Chash.ofText("retag " + seq.get()).toHex();
        Map<String, Object> meta = new LinkedHashMap<>();
        meta.put("origin_collection", from);
        meta.put("origin_collection_id", registryId(from));
        meta.put("quarantined_at", "2026-01-02T00:00:00Z");
        quarantineRow(sibling, hex, "retag text", meta);
        Long ownId = row(sibling, hex).collectionId();
        assertThat(ownId).as("fixture: the row carries its collection's id, as a writer on a latched store leaves it").isEqualTo(registryId(sibling));

        int n = tenantScope.withTenant(T, ctx -> QuarantineOrigin.retagRowsOf(ctx, T, from, to, Gate3.never()));

        assertThat(n).as("one row retagged").isEqualTo(1);
        Row after = row(sibling, hex);
        assertThat(after.collectionId()).as("the retag rewrites the tag, never the row's own id").isEqualTo(ownId);
        assertThat(after.metadata()).contains("\"origin_collection\": \"" + to + "\"");
        assertThat(after.metadata()).as("origin_collection_id is the registry id of the new origin, a number")
            .contains("\"origin_collection_id\": " + registryId(to));
        assertThat(after.metadata()).as("the other keys the move wrote survive").contains("quarantined_at");
    }

    /**
     * From gate 3 a quarantine row is the origin's by the id its tag carries ({@code origin_collection_id}). A row tagged with the label alone is skipped
     * (it is no sibling of the label's current holder), and so is a chunk with no id of its own (no quarantine collection holds it); both stay as they are.
     * The rows that carry the origin's id are retagged whichever quarantine collection holds them, and keep their own ids.
     */
    @Test
    void theRetagTakesTheRowsTaggedWithTheOriginsId_andSkipsALabelOnlyTagAndAChunkWithNoId() throws Exception {
        String from = col("from");
        String to = col("to");
        String sibling = "quarantine-" + from;
        String second = col("second");           // a second quarantine collection holding another row of the origin
        String labelOnly = col("labelonly");     // a quarantine collection holding a row tagged with the label alone
        String noId = col("noid");               // a quarantine collection whose chunk has no collection_id
        register(from, "live");
        register(to, "live");
        register(sibling, "quarantine");
        register(second, "quarantine");
        register(labelOnly, "quarantine");
        register(noId, "quarantine");
        long fromId = registryId(from);
        String aHex = Chash.ofText("retag-a " + seq.get()).toHex();
        String bHex = Chash.ofText("retag-b " + seq.get()).toHex();
        String labelHex = Chash.ofText("retag-label " + seq.get()).toHex();
        String noIdHex = Chash.ofText("retag-noid " + seq.get()).toHex();
        quarantineRow(sibling, aHex, "a text", Map.<String, Object>of("origin_collection", from, "origin_collection_id", fromId));
        quarantineRow(second, bHex, "b text", Map.<String, Object>of("origin_collection", from, "origin_collection_id", fromId));
        quarantineRow(labelOnly, labelHex, "label text", Map.<String, Object>of("origin_collection", from));
        quarantineRow(noId, noIdHex, "noid text", Map.<String, Object>of("origin_collection", from, "origin_collection_id", fromId));
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            // a chunk with no id of its own: the state the P3.1 stamp repaired before gate 3, built with the changeset's own text as the upgrade has it
            PgContainerHelper.replayChangesetRollback(su, "db/changelog/vectors-068-collection-id-expand.xml", "vectors-068-3");
            DSL.using(su, SQLDialect.POSTGRES).update(CHUNKS).setNull(CHUNKS.COLLECTION_ID)
                .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION.eq(noId)).execute();
            PgContainerHelper.replayChangeset(su, "db/changelog/vectors-068-collection-id-expand.xml", "vectors-068-3");
        }
        Long aId = row(sibling, aHex).collectionId();
        Long bId = row(second, bHex).collectionId();
        assertThat(row(noId, noIdHex).collectionId()).as("fixture: this chunk has no id").isNull();

        int n = tenantScope.withTenant(T, ctx -> QuarantineOrigin.retagRowsOf(ctx, T, from, to, Gate3.never()));

        assertThat(n).as("the two rows tagged with the origin's id").isEqualTo(2);
        for (var hit : List.of(Map.entry(sibling, aHex), Map.entry(second, bHex))) {
            assertThat(row(hit.getKey(), hit.getValue()).metadata()).contains("\"origin_collection\": \"" + to + "\"")
                .contains("\"origin_collection_id\": " + registryId(to));
        }
        assertThat(row(sibling, aHex).collectionId()).as("the stored id is kept").isEqualTo(aId);
        assertThat(row(second, bHex).collectionId()).isEqualTo(bId);
        assertThat(row(labelOnly, labelHex).metadata()).as("a label-only tag is no sibling: left as it was")
            .contains("\"origin_collection\": \"" + from + "\"").doesNotContain("origin_collection_id");
        Row skipped = row(noId, noIdHex);
        assertThat(skipped.collectionId()).as("a chunk with no id is left alone, not stamped").isNull();
        assertThat(skipped.metadata()).contains("\"origin_collection\": \"" + from + "\"");
    }

    @Test
    void theRetagOfAnOriginWithNoRegistryRowStillTagsByName_andKeepsTheIdItCarried() throws Exception {
        String from = col("from");
        String to = col("unregistered");
        String sibling = "quarantine-" + from;
        register(from, "live");
        register(sibling, "quarantine");
        String hex = Chash.ofText("retag-unreg " + seq.get()).toHex();
        quarantineRow(sibling, hex, "retag text", Map.<String, Object>of("origin_collection", from, "origin_collection_id", registryId(from)));

        int n = tenantScope.withTenant(T, ctx -> QuarantineOrigin.retagRowsOf(ctx, T, from, to, Gate3.never()));

        assertThat(n).isEqualTo(1);
        Row after = row(sibling, hex);
        assertThat(after.metadata()).contains("\"origin_collection\": \"" + to + "\"")
            .as("a target with no registry row has no id to write: the tag keeps the id the row carried")
            .contains("\"origin_collection_id\": " + registryId(from));
        assertThat(after.collectionId()).isEqualTo(registryId(sibling));
    }

    // ---- DepartedWriterSpans.clear -----------------------------------------------------------------------------

    @Test
    void clearingASpanClearsTheHolderChunkByItsId_andASpanWithNoIdIsLeftAlone() throws Exception {
        String c = col("span");
        register(c, "live");
        String hex = Chash.ofText("span clear " + seq.get()).toHex();
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext d = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertChunks(d, T, c, List.of(hex), List.of("span text"), List.of(new float[384]),
                List.of(Map.of("line_start", 500, "line_end", 510, "chunk_start_char", 5000, "chunk_end_char", 5100)));
            PgContainerHelper.ownChunks(d, T, c, hex);   // a live holder with no span of its own
        }
        byte[] chash = HexFormat.of().parseHex(hex);
        var noId = List.of(new DepartedWriterSpans.Gone(c, chash, null, null, null, null));

        // from gate 3 a span with no collection_id is not resolved by its stored label: counted unresolved, left alone
        int skipped = tenantScope.withTenant(T, ctx -> DepartedWriterSpans.clear(ctx, T, noId, Gate3.never()));
        assertThat(skipped).isZero();
        for (String k : SPAN_KEYS) {
            assertThat(row(c, hex).metadata()).as("the span key %s stays", k).contains("\"" + k + "\"");
        }

        var gone = List.of(new DepartedWriterSpans.Gone(c, chash, null, null, null, null, registryId(c)));
        int cleared = tenantScope.withTenant(T, ctx -> DepartedWriterSpans.clear(ctx, T, gone, Gate3.never()));

        assertThat(cleared).as("fail-open: a refused UPDATE would read 0 here").isEqualTo(1);
        Row after = row(c, hex);
        for (String k : SPAN_KEYS) {
            assertThat(after.metadata()).as("the span key %s was cleared", k).doesNotContain("\"" + k + "\"");
        }
        assertThat(after.collectionId()).isEqualTo(registryId(c));
    }
}
