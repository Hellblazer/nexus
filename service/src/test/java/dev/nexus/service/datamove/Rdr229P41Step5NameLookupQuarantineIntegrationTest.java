// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_FLOORED;
import static dev.nexus.service.jooq.nexus.Tables.GC_RESTORE_REREFERENCED_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.QUARANTINE_RESTORE_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_QUARANTINE_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.jooq.nexus.Routines;
import org.jooq.Record;
import org.jooq.Result;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; bob's review, 2026-12-06): the quarantine, reaper and GC SQL functions that look the registry up by LABEL, called for real on the store the real path
 * leaves (step 5 applied), where a tombstone and a live row share tenant, label and model. Each must act on the LIVE row of the label.
 *
 * <p>The label's tombstone T is inserted before its live row L, so a plain {@code SELECT INTO} with no live predicate takes T: the origin reads as empty, the call answers "nothing to do" or
 * "missing". The SIBLING (quarantine) label is shared the same way in the tests that name it (TQ, then QL): the restores read the sibling's chunks by its id.
 *
 * <p>One lookup has no observable difference: the cross-dimension collision guard of the three moves reads the sibling's id, and a collision needs two chunks of one chash under one model with
 * different vector widths, which the model partition's width CHECK refuses. Those sibling lookups are rewritten with the rest; their tests here are controls (green before and after).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5NameLookupQuarantineIntegrationTest {

    private static final String TENANT = "s5nl-qn";
    private static final String TS = "2026-12-06T00:00:00Z";
    private static final int DIM = 768;

    private Step5NameLookupEnv env;
    private String model;
    private int worlds;

    @BeforeAll
    void start() throws Exception {
        env = Step5NameLookupEnv.start();
        env.partitions(TENANT);
        env.tenant(TENANT);
        model = env.model(DIM);
        // the restores name a chunk by a manifest row of the origin while the chunk is in the quarantine sibling (the shape the GC leaves it in)
        env.ctx.alterTable(CATALOG_DOCUMENT_CHUNKS).dropConstraintIfExists(org.jooq.impl.DSL.name("fk_catalog_chunks_chunk")).execute();
    }

    @AfterAll
    void stop() throws Exception {
        if (env != null) env.close();
    }

    /** One world: the label {@link #label} shared by a tombstone T (naming S) and a live row L; a sibling label {@link #sibling} shared by a tombstone TQ and a live quarantine row QL when asked. */
    private final class World {
        final int n = ++worlds;
        final String label = "qn-lab-" + n;
        final String sibling = "quarantine-qn-lab-" + n;
        final long s = 9_500_000L + n * 100L + 1;
        final long t = s + 1;
        final long l = s + 2;
        final long tq = s + 3;
        final long ql = s + 4;
        final String ownerOfLive = "o-live-" + n;

        /** The origin label shared. */
        World sharedOrigin() {
            env.row(TENANT, s, "qn-succ-" + n, model, "o-succ-" + n, null);
            env.row(TENANT, t, label, model, "o-old-" + n, s);
            env.row(TENANT, l, label, model, ownerOfLive, null);
            return this;
        }

        /** The origin label held by one live row only. */
        World uniqueOrigin() {
            env.row(TENANT, l, label, model, ownerOfLive, null);
            env.row(TENANT, s, "qn-succ-" + n, model, "o-succ-" + n, null);
            return this;
        }

        /** The origin label held by a tombstone only (its successor holds another label), the sibling a live quarantine row: the shape the restores must refuse. */
        World retiredOnlyOrigin() {
            env.row(TENANT, s, "qn-succ-" + n, model, "o-succ-" + n, null);
            env.row(TENANT, t, label, model, "o-old-" + n, s);
            env.row(TENANT, ql, sibling, model, "o-q-" + n, null, "quarantine");
            return this;
        }

        /** The sibling label shared by a tombstone and the live quarantine row. */
        World sharedSibling() {
            env.row(TENANT, tq, sibling, model, "o-oldq-" + n, s, "quarantine");
            env.row(TENANT, ql, sibling, model, ownerOfLive, null, "quarantine");
            return this;
        }

        byte[] orphan(String tag) {
            byte[] c = Step5NameLookupEnv.chash(tag + "-" + n);
            env.chunk(TENANT, l, model, DIM, c, 0.1f, 90, "{}");
            return c;
        }

        /** A chunk held by the quarantine row {@code at}, as a move leaves it. */
        byte[] quarantined(String tag, long at) {
            byte[] c = Step5NameLookupEnv.chash(tag + "-" + n);
            env.chunk(TENANT, at, model, DIM, c, 0.1f, 1, "{\"origin_collection\": \"" + label + "\", \"quarantined_at\": \"" + TS + "\"}");
            return c;
        }

        /** The origin's live document names {@code chash} (the restores restore what the origin's manifest names). */
        void manifestOf(byte[] chash) {
            String doc = "1.1." + (s + 50);
            env.document(TENANT, doc, l);
            env.manifest(TENANT, doc, l, model, chash);
        }
    }

    // -- the moves: origin shared ---------------------------------------------------------------------------------------

    @Test
    void gcQuarantineOrphans_movesTheLiveOriginsOrphanAndMintsTheSiblingFromTheLiveRow() {
        World w = new World().sharedOrigin();
        byte[] c = w.orphan("gc");
        Result<? extends Record> r = env.ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(DIM, TENANT, w.label, w.sibling, TS, 20)).fetch();
        assertThat(r.get(0).get("moved", Long.class)).as("the orphan of the live row moved; reading the tombstone found none").isEqualTo(1L);
        assertSiblingHoldsItWithTheLiveRowsTuple(w, c);
    }

    @Test
    void gcQuarantineOrphansBounded_movesTheLiveOriginsOrphanAndMintsTheSiblingFromTheLiveRow() {
        World w = new World().sharedOrigin();
        byte[] c = w.orphan("gcb");
        Result<? extends Record> r = env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(DIM, TENANT, w.label, w.sibling, TS, 20, 100)).fetch();
        assertThat(r.get(0).get("moved", Long.class)).isEqualTo(1L);
        assertSiblingHoldsItWithTheLiveRowsTuple(w, c);
    }

    @Test
    void gcQuarantineOrphansFloored_movesTheLiveOriginsOrphanAndCountsItsChunks() {
        World w = new World().sharedOrigin();
        byte[] c = w.orphan("gcf");
        Result<? extends Record> r = env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_FLOORED.call(DIM, TENANT, w.label, w.sibling, TS, 20, 100, 1.0, 0, false, null)).fetch();
        assertThat(r.get(0).get("moved", Long.class)).isEqualTo(1L);
        assertThat(r.get(0).get("total_count", Long.class)).as("the floor counted the live row's chunk").isEqualTo(1L);
        assertThat(r.get(0).get("refused", Boolean.class)).isFalse();
        assertSiblingHoldsItWithTheLiveRowsTuple(w, c);
    }

    @Test
    void reaperQuarantineChunks_dryRunCountsTheLiveOriginsChunks_andARealPassMovesIt() {
        World w = new World().sharedOrigin();
        byte[] c = w.orphan("rq");
        Result<? extends Record> dry = env.ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(TENANT, w.label, w.sibling, TS, 100, null, 1.0, 0, true)).fetch();
        assertThat(dry.get(0).get("total_count", Long.class)).as("the live row's chunk, not the tombstone's none").isEqualTo(1L);
        assertThat(dry.get(0).get("reapable_count", Long.class)).isEqualTo(1L);
        Result<? extends Record> real = env.ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(TENANT, w.label, w.sibling, TS, 100, null, 1.0, 0, false)).fetch();
        assertThat(real.get(0).get("moved", Long.class)).isEqualTo(1L);
        assertSiblingHoldsItWithTheLiveRowsTuple(w, c);
    }

    private void assertSiblingHoldsItWithTheLiveRowsTuple(World w, byte[] chash) {
        Long sib = env.liveId(TENANT, w.sibling);
        assertThat(sib).as("the sibling was registered").isNotNull();
        assertThat(env.ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(sib)).fetchOne(CATALOG_COLLECTIONS.OWNER_ID))
            .as("the sibling took the live row's tuple, not the tombstone's").isEqualTo(w.ownerOfLive);
        assertThat(env.holds(TENANT, sib, chash)).as("the chunk is in the sibling").isTrue();
        assertThat(env.holds(TENANT, w.l, chash)).as("and left the live row").isFalse();
    }

    // -- the floored move's expiry stamp: sibling shared ------------------------------------------------------------------

    @Test
    void gcQuarantineOrphansFloored_stampsTheExpiryOnTheLiveSiblingsChunks() {
        World w = new World().uniqueOrigin().sharedSibling();
        byte[] c = w.orphan("gcf-exp");
        Result<? extends Record> r = env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_FLOORED.call(DIM, TENANT, w.label, w.sibling, TS, 20, 100, 1.0, 0, false, "2027-01-01T00:00:00Z")).fetch();
        assertThat(r.get(0).get("moved", Long.class)).isEqualTo(1L);
        assertThat(env.holds(TENANT, w.ql, c)).as("the chunk is in the live sibling").isTrue();
        assertThat(env.ctx.select(CHUNKS.METADATA).from(CHUNKS).where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(w.ql)).and(CHUNKS.CHASH.eq(c))
            .fetchOne(CHUNKS.METADATA).data()).as("the expiry was stamped on the live sibling's chunk (the tombstone's id matched none)").contains("quarantine_expires_at");
    }

    // -- the moves: sibling shared, no observable difference (controls) ---------------------------------------------------

    @Test
    void theThreeMoves_controlOnASharedSibling_moveIntoTheLiveSibling() {
        World w = new World().uniqueOrigin().sharedSibling();
        byte[] a = w.orphan("ctl-a");
        env.ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(DIM, TENANT, w.label, w.sibling, TS, 20)).fetch();
        assertThat(env.holds(TENANT, w.ql, a)).as("gc_quarantine_orphans moved into the live sibling").isTrue();
        byte[] b = w.orphan("ctl-b");
        env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(DIM, TENANT, w.label, w.sibling, TS, 20, 100)).fetch();
        assertThat(env.holds(TENANT, w.ql, b)).as("gc_quarantine_orphans_bounded moved into the live sibling").isTrue();
        byte[] c = w.orphan("ctl-c");
        env.ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(TENANT, w.label, w.sibling, TS, 100, null, 1.0, 0, false)).fetch();
        assertThat(env.holds(TENANT, w.ql, c)).as("reaper_quarantine_chunks moved into the live sibling").isTrue();
    }

    // -- nexus-p2m1x.39 (RDR-229 P4.G): the post-drop bodies refuse a row that is not a quarantine collection ------------------------------------------------

    /**
     * The post-drop bodies are the ones the real boot leaves (the drop move's on_complete, then the name-lookup changeset, then vectors-099's post-drop changeset), ids only. A LIVE row of another
     * tuple bears the sibling's name; the origin is live and holds an orphan. Each mover refuses by name (22023) with the remedy and moves nothing, and the row keeps its own tuple.
     */
    @org.junit.jupiter.params.ParameterizedTest(name = "{0}: a live row bears the sibling's name, refused, nothing moved")
    @org.junit.jupiter.params.provider.ValueSource(strings = {"gc_quarantine_orphans", "gc_quarantine_orphans_bounded", "reaper_quarantine_chunks"})
    void aMove_refusesALiveRowBearingTheSiblingsName_andMovesNothing(String fn) {
        World w = new World().uniqueOrigin();
        env.row(TENANT, w.ql, w.sibling, model, "o-squat-" + w.n, null, "live");
        byte[] c = w.orphan("p4g-" + fn);

        org.assertj.core.api.ThrowableAssert.ThrowingCallable call = switch (fn) {
            case "gc_quarantine_orphans" -> () -> env.ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(DIM, TENANT, w.label, w.sibling, TS, 20)).fetch();
            case "gc_quarantine_orphans_bounded" -> () -> env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(DIM, TENANT, w.label, w.sibling, TS, 20, 100)).fetch();
            default -> () -> env.ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(TENANT, w.label, w.sibling, TS, 100, null, 1.0, 0, false)).fetch();
        };
        org.assertj.core.api.Assertions.assertThatThrownBy(call)
            .as("%s refuses by name", fn)
            .satisfies(t -> assertThat(t instanceof org.jooq.exception.DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining("is not a quarantine collection").hasMessageContaining(w.sibling)
            .hasMessageContaining("nx collection rename").hasMessageContaining("nx collection delete")
            .hasMessageContaining("reports the collection not found").hasMessageContaining("holds no chunks").hasMessageContaining("removes no vectors")
            .hasMessageNotContaining("loses nothing").hasMessageNotContaining("name-column drop")   // post-drop: a rename frees the name, no era words
            .hasMessageNotContaining("nx collection info").hasMessageNotContaining("has no documents");   // nx collection info cannot see a chunkless row (round 7, R2)

        assertThat(env.holds(TENANT, w.l, c)).as("nothing moved: the orphan is still in the origin").isTrue();
        assertThat(env.holds(TENANT, w.ql, c)).as("the live row took nothing").isFalse();
        assertThat(env.ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(w.ql)).fetchOne(CATALOG_COLLECTIONS.OWNER_ID))
            .as("and keeps its own tuple, not the origin's").isEqualTo("o-squat-" + w.n);
    }

    /**
     * nexus-p2m1x.39 round 4 (D5; linda): the post-drop twin of QuarantineMoverRenameRemedyIntegrationTest's chunk-bearing squatter case. On the store the drop move has left, a chunk has no
     * name column, so the rename remedy frees the name for good: the renamed collection's chunks carry its own id and the chunk key is (tenant, collection id, chash, model). The scenario
     * that loses a chunk before the drop move (a renamed squatter whose chunk shares a chash with the origin orphan) must lose nothing here: the move refuses while the squatter bears the
     * name, the rename frees it (the one-row rename is a registry label change, its chunks keep their id), and the move then mints a fresh sibling and moves the orphan into it, leaving the
     * renamed collection's chunk, its text and its embedding exactly as they were.
     */
    @org.junit.jupiter.params.ParameterizedTest(name = "{0}: a renamed chunk-bearing squatter keeps its chunk, the orphan moves to the fresh sibling")
    @org.junit.jupiter.params.provider.ValueSource(strings = {"gc_quarantine_orphans", "gc_quarantine_orphans_bounded", "reaper_quarantine_chunks"})
    void aMove_afterTheRename_neverTakesTheRenamedSquattersChunk_postDrop(String fn) {
        World w = new World().uniqueOrigin();
        long squatter = w.ql;
        env.row(TENANT, squatter, w.sibling, model, "o-squat-" + w.n, null, "live");
        byte[] shared = Step5NameLookupEnv.chash("p4g-ren-" + fn + "-" + w.n);
        chunkWithText(w.l, shared, "origin orphan text", 0.1f, 90);
        chunkWithText(squatter, shared, "squatter own text", 0.7f, 90);
        String squatterEmbedding = embeddingOf(squatter, shared);
        assertThat(squatterEmbedding).as("non-vacuity: the squatter's embedding is read").isNotNull();

        org.assertj.core.api.ThrowableAssert.ThrowingCallable call = () -> move(fn, w);
        org.assertj.core.api.Assertions.assertThatThrownBy(call).as("%s refuses while the squatter bears the name", fn)
            .satisfies(t -> assertThat(t instanceof org.jooq.exception.DataAccessException e ? e.sqlState() : null).isEqualTo("22023"));
        assertThat(env.holds(TENANT, w.l, shared)).as("the refusal moved nothing").isTrue();

        // the remedy: free the name. Post-drop the one-row rename changes the registry label and nothing else of the collection.
        String freed = "docs__qn-sq-" + w.n + "__" + model + "__v1";
        env.ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, freed)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(squatter)).execute();

        move(fn, w);

        Long sibling = env.liveId(TENANT, w.sibling);
        assertThat(sibling).as("the move minted a sibling under the freed name").isNotNull().isNotEqualTo(squatter);
        assertThat(env.holds(TENANT, squatter, shared)).as("%s: the renamed collection keeps its chunk", fn).isTrue();
        assertThat(textOf(squatter, shared)).as("%s: with its own text", fn).isEqualTo("squatter own text");
        assertThat(embeddingOf(squatter, shared)).as("%s: and its own embedding", fn).isEqualTo(squatterEmbedding);
        assertThat(env.holds(TENANT, sibling, shared)).as("%s: the orphan is in the fresh sibling", fn).isTrue();
        assertThat(textOf(sibling, shared)).isEqualTo("origin orphan text");
        assertThat(env.holds(TENANT, w.l, shared)).as("%s: and out of the origin", fn).isFalse();
    }

    private void move(String fn, World w) {
        switch (fn) {
            case "gc_quarantine_orphans" -> env.ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(DIM, TENANT, w.label, w.sibling, TS, 20)).fetch();
            case "gc_quarantine_orphans_bounded" -> env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(DIM, TENANT, w.label, w.sibling, TS, 20, 100)).fetch();
            default -> env.ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(TENANT, w.label, w.sibling, TS, 100, null, 1.0, 0, false)).fetch();
        }
    }

    private void chunkWithText(long collectionId, byte[] chash, String text, float fill, int ageDays) {
        env.ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, chash).set(CHUNKS.EMBEDDING_MODEL, model)
            .set(CHUNKS.COLLECTION_ID, collectionId).set(CHUNKS.CHUNK_TEXT, text)
            .set(dev.nexus.service.VectorSeeds.chunkEmbedding(DIM), dev.nexus.service.VectorSeeds.vec(DIM, fill))
            .set(CHUNKS.METADATA, org.jooq.JSONB.valueOf("{}"))
            .set(CHUNKS.LAST_WRITTEN_AT, java.time.OffsetDateTime.now().minusDays(ageDays)).execute();
    }

    private String textOf(long collectionId, byte[] chash) {
        return env.ctx.select(CHUNKS.CHUNK_TEXT).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(collectionId)).and(CHUNKS.CHASH.eq(chash)).fetchOne(CHUNKS.CHUNK_TEXT);
    }

    private String embeddingOf(long collectionId, byte[] chash) {
        var asText = CHUNKS.EMBEDDING_768.cast(org.jooq.impl.SQLDataType.CLOB);
        return env.ctx.select(asText).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(collectionId)).and(CHUNKS.CHASH.eq(chash)).fetchOne(asText);
    }

    // -- the restores ------------------------------------------------------------------------------------------------------

    @Test
    void gcRestoreRereferenced_originShared_restoresIntoTheLiveRow() {
        World w = new World().sharedOrigin();
        w.sharedSibling();
        byte[] c = w.quarantined("rr-o", w.ql);
        w.manifestOf(c);
        Long restored = Routines.gcRestoreRereferenced(env.ctx.configuration(), DIM, TENANT, w.sibling, w.label);
        assertThat(restored).as("the origin's manifest is the live row's; reading the tombstone found nothing to restore").isEqualTo(1L);
        assertThat(env.holds(TENANT, w.l, c)).as("restored into the live row").isTrue();
        assertThat(env.holds(TENANT, w.ql, c)).as("and out of the sibling").isFalse();
    }

    @Test
    void gcRestoreRereferenced_siblingShared_readsTheLiveSiblingsChunks() {
        World w = new World().uniqueOrigin().sharedSibling();
        byte[] c = w.quarantined("rr-s", w.ql);
        w.manifestOf(c);
        Long restored = Routines.gcRestoreRereferenced(env.ctx.configuration(), DIM, TENANT, w.sibling, w.label);
        assertThat(restored).as("the sibling's chunks are the live quarantine row's; the tombstone's id held none").isEqualTo(1L);
        assertThat(env.holds(TENANT, w.l, c)).isTrue();
    }

    @Test
    void gcRestoreRereferencedBounded_originAndSiblingShared_restoresIntoTheLiveRow() {
        World w = new World().sharedOrigin().sharedSibling();
        byte[] c = w.quarantined("rrb", w.ql);
        w.manifestOf(c);
        Result<? extends Record> r = env.ctx.selectFrom(GC_RESTORE_REREFERENCED_BOUNDED.call(DIM, TENANT, w.sibling, w.label, 100)).fetch();
        assertThat(r.get(0).get("restored", Long.class)).isEqualTo(1L);
        assertThat(env.holds(TENANT, w.l, c)).isTrue();
        assertThat(env.holds(TENANT, w.ql, c)).isFalse();
    }

    @Test
    void quarantineRestoreChunks_originShared_aChunkTheLiveRowHolds_isPresent_andStaysQuarantined() {
        World w = new World().sharedOrigin().sharedSibling();
        byte[] c = Step5NameLookupEnv.chash("qr-present-" + w.n);
        env.chunk(TENANT, w.l, model, DIM, c, 0.1f, 90, "{}");
        env.chunk(TENANT, w.ql, model, DIM, c, 0.1f, 1, "{\"origin_collection\": \"" + w.label + "\"}");
        Result<? extends Record> dry = env.ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(TENANT, w.label, w.sibling, new String[] {Step5NameLookupEnv.hex(c)}, "test", null, true, true)).fetch();
        assertThat(dry.get(0).get("r_outcome", String.class)).as("the live row has it").isEqualTo("present");
        Result<? extends Record> real = env.ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(TENANT, w.label, w.sibling, new String[] {Step5NameLookupEnv.hex(c)}, "test", null, false, true)).fetch();
        assertThat(real.get(0).get("r_outcome", String.class)).isEqualTo("present");
        assertThat(env.holds(TENANT, w.ql, c)).as("the quarantined copy is kept: the origin already has the chunk").isTrue();
    }

    @Test
    void quarantineRestoreChunks_siblingShared_aChunkOnlyTheLiveSiblingHolds_wouldBeRestored() {
        World w = new World().uniqueOrigin().sharedSibling();
        byte[] c = w.quarantined("qr-sib", w.ql);
        Result<? extends Record> dry = env.ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(TENANT, w.label, w.sibling, new String[] {Step5NameLookupEnv.hex(c)}, "test", null, true, true)).fetch();
        assertThat(dry.get(0).get("r_outcome", String.class)).as("the live quarantine row holds it; the tombstone's id held none").isEqualTo("would_restore");
        Result<? extends Record> real = env.ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(TENANT, w.label, w.sibling, new String[] {Step5NameLookupEnv.hex(c)}, "test", null, false, true)).fetch();
        assertThat(real.get(0).get("r_outcome", String.class)).isEqualTo("restored");
        assertThat(env.holds(TENANT, w.l, c)).isTrue();
        assertThat(env.holds(TENANT, w.ql, c)).isFalse();
    }

    // -- a retired origin is refused inside the function (bob's second review, 2026-12-06: the Java caller's pre-resolve is not the only guard) ----------------------

    @org.junit.jupiter.params.ParameterizedTest(name = "{0}: an origin label only a tombstone holds is refused, not minted live beside it")
    @org.junit.jupiter.params.provider.ValueSource(strings = {"gc_restore_rereferenced", "gc_restore_rereferenced_bounded"})
    void aRestore_whereOnlyARetiredRowHoldsTheOriginLabel_mintsNoLiveRow_andMovesNothing(String fn) {
        World w = new World().retiredOnlyOrigin();
        byte[] c = w.quarantined("rr-ret-" + fn, w.ql);
        String doc = "1.1." + (w.s + 60);
        env.document(TENANT, doc, w.t);
        env.manifest(TENANT, doc, w.t, model, c);
        assertThat(env.ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(w.label))))
            .as("non-vacuity: one row bears the label, the tombstone").isEqualTo(1);

        org.assertj.core.api.ThrowableAssert.ThrowingCallable call = fn.equals("gc_restore_rereferenced")
            ? () -> Routines.gcRestoreRereferenced(env.ctx.configuration(), DIM, TENANT, w.sibling, w.label)
            : () -> env.ctx.selectFrom(GC_RESTORE_REREFERENCED_BOUNDED.call(DIM, TENANT, w.sibling, w.label, 100)).fetch();
        org.assertj.core.api.Assertions.assertThatThrownBy(call)
            .as("%s refuses a retired origin by name", fn)
            .hasMessageContaining("is retired").hasMessageContaining(w.label);

        assertThat(env.ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(w.label))))
            .as("no live row was minted beside the tombstone").isEqualTo(1);
        assertThat(env.holds(TENANT, w.ql, c)).as("the chunk stays quarantined").isTrue();
    }

    /** quarantine_restore_chunks checks its origin by the row it resolved (live first), and that row must be live: a label only a retired row bears is not a registered live collection. */
    @Test
    void quarantineRestoreChunks_whereOnlyARetiredRowHoldsTheOriginLabel_isRefused_andMovesNothing() {
        World w = new World().retiredOnlyOrigin();
        byte[] c = w.quarantined("qr-ret", w.ql);
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> env.ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(TENANT, w.label, w.sibling, new String[] {Step5NameLookupEnv.hex(c)}, "test", null, false, true)).fetch())
            .as("the tombstone's lifecycle is 'live' but it is retired: not a registered live collection")
            .hasMessageContaining("is not a registered live collection").hasMessageContaining(w.label);
        assertThat(env.holds(TENANT, w.ql, c)).as("the chunk stays quarantined").isTrue();
        assertThat(env.ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(w.label))))
            .as("no row was minted").isEqualTo(1);
    }
}
