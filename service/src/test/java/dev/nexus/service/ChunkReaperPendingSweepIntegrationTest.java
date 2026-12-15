// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.ChunkReaper.CollectionResult;
import dev.nexus.service.ChunkReaper.RunResult;
import dev.nexus.service.ChunkReaper.Settings;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.LadderRepository;
import dev.nexus.service.db.PendingSweep;
import dev.nexus.service.db.Rdr192BackfillGate;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.ReaperRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_PENDING_SWEEP;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * Shakedown 880-c: a re-index whose post-commit sweep fails open leaves the chunks it dropped manifest-less, and they used to wait out the reaper's
 * 30 day grace. The re-index now records them in {@code nexus.chunk_pending_sweep} in its manifest transaction, a completed sweep deletes the record,
 * and the reaper's drain takes what is left without the grace. Real PostgreSQL, the real writer and the real reaper pass; nothing here moves a clock
 * except the two tests that name it.
 *
 * <p>Every test passes {@code null} as the grace ({@code run()}, the production rule), so a chunk is reaped here only if the drain made it so: the
 * control chunk of the first test is an orphan with no record, and it must still be there after the pass.
 */
class ChunkReaperPendingSweepIntegrationTest extends AtomicWriteTestBase {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-12-14T12:00:00Z"), ZoneOffset.UTC);

    private PgVectorRepository vectors;
    private ReaperRepository store;
    private LadderRepository ladder;
    private Rdr192BackfillGate gate;

    @BeforeAll
    void wire() {
        vectors = new PgVectorRepository(tenantScope, embedder, embedder);
        store = new ReaperRepository(tenantScope);
        ladder = new LadderRepository(tenantScope);
        gate = new Rdr192BackfillGate(ladder, ChunkReaper.emptyTenantProbe(store));
    }

    // ── fixtures ─────────────────────────────────────────────────────────────

    private String newTenant() {
        String t = "ps" + seq.incrementAndGet();
        ladder.record(t, Rdr192BackfillGate.RUNG_NAME, "7.99.0", "");
        return t;
    }

    private String col() {
        return "knowledge__ps" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
    }

    private ChunkReaper reaper(String tenant) {
        Settings s = new Settings(true, java.time.Duration.ofHours(1), ChunkReaper.MAX_BATCH_SIZE, 0.25, 100,
            java.time.Duration.ofMinutes(10), java.time.Duration.ofSeconds(60));
        return new ChunkReaper(store, vectors, repo, gate, () -> List.of(tenant), s, CLOCK);
    }

    private static String quarantineOf(String collection) {
        return "quarantine-" + collection;
    }

    /** One chunk with no manifest row, written through substrate SQL. */
    private String orphan(String tenant, String collection, String seed) throws Exception {
        String hex = Chash.ofText(collection + "/" + seed).toHex();
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, collection);
            PgContainerHelper.insertChunks(ctx, tenant, collection, List.of(hex), List.of(seed + " text"),
                List.of(new float[384]), List.of(Map.of()));
        }
        return hex;
    }

    private void registerNote(String tenant, String docId, String collection) {
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), tenant, collection);
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
        Map<String, Object> d = new LinkedHashMap<>();
        d.put("tumbler", docId);
        d.put("title", "pending-sweep-" + docId);
        d.put("content_type", "knowledge");
        d.put("corpus", "knowledge");
        d.put("physical_collection", collection);
        d.put("chunk_count", 0);
        repo.upsertDocument(tenant, d);
    }

    private Map<String, Object> manifestDoc(String docId, String... hexes) {
        List<Map<String, Object>> rows = new ArrayList<>();
        for (int i = 0; i < hexes.length; i++) rows.add(Map.of("position", i, "chash", hexes[i], "chunk_index", i));
        return Map.of("doc_id", docId, "rows", rows);
    }

    /** A re-manifest with the sweep on while a peer holds the sweep gate SHARED: the sweep's exclusive acquire times out and the writer fails open. */
    private Map<String, Object> reManifestWithTheSweepBlocked(String tenant, String collection, String docId, String... hexes)
            throws Exception {
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            DSL.using(holder, SQLDialect.POSTGRES).select(DSL.function("pg_advisory_xact_lock_shared",
                SQLDataType.OTHER, DSL.function("hashtext", SQLDataType.INTEGER,
                    DSL.val("sweepgate:" + tenant + "/" + collection)))).execute();
            Map<String, Object> result = repo.writeManifestMany(tenant, List.of(manifestDoc(docId, hexes)), collection, null, true);
            holder.rollback();
            return result;
        }
    }

    private boolean inCollection(String tenant, String collection, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchExists(DSL.selectOne().from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection))
                       .and(CHUNKS.CHASH.eq(Chash.fromHex(hex).toBytes()))));
        }
    }

    private Set<String> pending(String tenant) throws Exception {
        try (Connection su = pg.createConnection("")) {
            Set<String> out = new TreeSet<>();
            DSL.using(su, SQLDialect.POSTGRES).select(CHUNK_PENDING_SWEEP.CHASH).from(CHUNK_PENDING_SWEEP)
                .where(CHUNK_PENDING_SWEEP.TENANT_ID.eq(tenant)).fetch(CHUNK_PENDING_SWEEP.CHASH)
                .forEach(b -> out.add(HexFormat.of().formatHex(b)));
            return out;
        }
    }

    /** Sets the chunk's last_written_at, in a statement of its own (so a {@code current_timestamp} here is later than any earlier transaction). */
    private void setLastWritten(String tenant, String collection, String hex, org.jooq.Field<java.time.OffsetDateTime> value) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, value)
                .where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection))
                       .and(CHUNKS.CHASH.eq(Chash.fromHex(hex).toBytes()))).execute();
        }
    }

    private java.time.OffsetDateTime lastWritten(String tenant, String collection, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CHUNKS.LAST_WRITTEN_AT).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection))
                       .and(CHUNKS.CHASH.eq(Chash.fromHex(hex).toBytes()))).fetchOne(CHUNKS.LAST_WRITTEN_AT);
        }
    }

    // ── the drain ────────────────────────────────────────────────────────────

    @Test
    void aFailedSweepRecordsTheDroppedChunk_theReaperTakesItWithoutTheGrace_andTheRecordGoes() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.note." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String newHex = orphan(t, c, "new");
        String control = orphan(t, c, "control");   // an orphan the re-index never touched: no record, so only the grace could take it
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);

        Map<String, Object> result = reManifestWithTheSweepBlocked(t, c, doc, newHex);

        assertThat(result.get("sweep_skipped")).as("the sweep failed on the gate and the writer failed open").isEqualTo(1);
        assertThat(inCollection(t, c, oldHex)).as("the dropped chunk is still there").isTrue();
        assertThat(pending(t)).as("and the manifest transaction recorded it").containsExactly(oldHex);

        RunResult run = reaper(t).run();

        CollectionResult cr = run.tenant(t).collection(c);
        assertThat(cr.moved()).as("one chunk moved: the recorded one, 30 days early").isEqualTo(1);
        assertThat(inCollection(t, c, oldHex)).isFalse();
        assertThat(inCollection(t, quarantineOf(c), oldHex)).as("it sits in quarantine, reversibly").isTrue();
        assertThat(inCollection(t, c, newHex)).as("the current chunk is untouched").isTrue();
        assertThat(inCollection(t, c, control)).as("an unrecorded orphan still waits out the 30 days").isTrue();
        assertThat(pending(t)).as("the record left with the chunk").isEmpty();
    }

    @Test
    void aRecordedChunkAManifestRowNamesAgainIsNeverReaped_andItsRecordIsDeleted() throws Exception {
        String t = newTenant();
        String c = col();
        String docA = "ps.a." + seq.incrementAndGet();
        String docB = "ps.b." + seq.incrementAndGet();
        String x = orphan(t, c, "shared");
        String y = orphan(t, c, "replacement");
        registerNote(t, docA, c);
        registerNote(t, docB, c);
        repo.writeManifestMany(t, List.of(manifestDoc(docA, x)), c);
        reManifestWithTheSweepBlocked(t, c, docA, y);
        assertThat(pending(t)).as("non-vacuity: x was recorded when A dropped it").containsExactly(x);

        repo.writeManifestMany(t, List.of(manifestDoc(docB, x)), c);   // another document takes x after the record was written

        RunResult run = reaper(t).run();

        assertThat(run.tenant(t).collection(c).moved()).isZero();
        assertThat(inCollection(t, c, x)).as("B owns it").isTrue();
        assertThat(inCollection(t, quarantineOf(c), x)).isFalse();
        assertThat(pending(t)).as("the moot record is deleted").isEmpty();
        assertThat(lastWritten(t, c, x)).as("the drain never aged a chunk a manifest row names (the predicate alone would also have spared it)")
            .isAfter(PendingSweep.AGED.plusYears(1));
    }

    @Test
    void aRecordedChunkWrittenAfterTheRecordKeepsTheOrdinaryRule_andItsRecordIsDeleted() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.note." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String newHex = orphan(t, c, "new");
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);
        reManifestWithTheSweepBlocked(t, c, doc, newHex);
        assertThat(pending(t)).containsExactly(oldHex);
        setLastWritten(t, c, oldHex, DSL.currentOffsetDateTime());   // a client write refreshed the chunk after the record

        RunResult run = reaper(t).run();

        assertThat(run.tenant(t).collection(c).moved()).isZero();
        assertThat(inCollection(t, c, oldHex)).as("a fresh write restarts the 30 days").isTrue();
        assertThat(pending(t)).isEmpty();
    }

    // ── what a completed sweep leaves ────────────────────────────────────────

    @Test
    void aSweepThatCompletesLeavesNoRecord() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.note." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String newHex = orphan(t, c, "new");
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);

        Map<String, Object> result = repo.writeManifestMany(t, List.of(manifestDoc(doc, newHex)), c, null, true);

        assertThat(result.get("swept")).as("the sweep took the dropped chunk").isEqualTo(1);
        assertThat(inCollection(t, c, oldHex)).isFalse();
        assertThat(pending(t)).as("and its record went with it, in the sweep's transaction").isEmpty();
    }

    // ── a failed read of the previous manifest ───────────────────────────────

    @Test
    void whenThePreviousManifestCouldNotBeRead_theKeysTheTransactionDroppedAreRecordedFromTheOrphanClock() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.note." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String newHex = orphan(t, c, "new");
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);
        // the orphaning triggers skip a chunk written within the hour, so the old chunk is made two hours old
        setLastWritten(t, c, oldHex, DSL.val(java.time.OffsetDateTime.now(ZoneOffset.UTC).minusHours(2)));
        Map<String, Object> result;
        try {
            repo.setBeforeReadHookForTests((docId, ctx) -> {
                if (docId.equals(doc)) ctx.select(DSL.val(1).div(DSL.val(0))).fetch();
            });
            result = repo.writeManifestMany(t, List.of(manifestDoc(doc, newHex)), c, null, true);
        } finally {
            repo.setBeforeReadHookForTests(null);
        }
        @SuppressWarnings("unchecked")
        var detail = (List<Map<String, Object>>) result.get("sweep_detail");
        assertThat(detail).singleElement().satisfies(d -> assertThat(d.get("reason")).isEqualTo("before_read_failed"));
        assertThat(pending(t)).as("the dropped key is recorded though the read of the old manifest failed").containsExactly(oldHex);

        RunResult run = reaper(t).run();

        assertThat(run.tenant(t).collection(c).moved()).isEqualTo(1);
        assertThat(inCollection(t, quarantineOf(c), oldHex)).isTrue();
        assertThat(inCollection(t, c, newHex)).as("the new manifest's chunk is not recorded and not touched").isTrue();
        assertThat(pending(t)).isEmpty();
    }

    // ── the append of a multi-batch re-index ─────────────────────────────────

    @Test
    void aMultiBatchReIndexWhoseFinalSweepFails_isRecordedByTheAppend_andTheReaperTakesItWithoutTheGrace() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.multi." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String new0 = orphan(t, c, "new0");
        String new1 = orphan(t, c, "new1");
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);
        // batch 1, sweep off: the manifest becomes {new0}; old is dropped and reported, and nothing is recorded yet
        repo.writeManifestMany(t, List.of(manifestDoc(doc, new0)), c, null, false);
        assertThat(pending(t)).as("a write with the sweep off records nothing").isEmpty();

        // the final append carries the dropped list as sweep_chashes while a peer blocks the sweep's exclusive gate
        CatalogRepository.AppendOutcome outcome;
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            DSL.using(holder, SQLDialect.POSTGRES).select(DSL.function("pg_advisory_xact_lock_shared",
                SQLDataType.OTHER, DSL.function("hashtext", SQLDataType.INTEGER,
                    DSL.val("sweepgate:" + t + "/" + c)))).execute();
            outcome = repo.appendManifestChunks(t, doc, c,
                List.of(Map.of("position", 1, "chash", new1, "chunk_index", 1)), null, null, List.of(oldHex));
            holder.rollback();
        }

        assertThat(outcome.sweep()).as("the sweep failed open").containsEntry("errored", true);
        assertThat(inCollection(t, c, oldHex)).isTrue();
        assertThat(pending(t)).as("the final append recorded what the sweep was to take").containsExactly(oldHex);

        RunResult run = reaper(t).run();

        assertThat(run.tenant(t).collection(c).moved()).isEqualTo(1);
        assertThat(inCollection(t, quarantineOf(c), oldHex)).isTrue();
        assertThat(inCollection(t, c, new0)).isTrue();
        assertThat(inCollection(t, c, new1)).isTrue();
        assertThat(pending(t)).isEmpty();
    }

    // ── a record dies with its collection ────────────────────────────────────

    @Test
    void deletingTheCollectionDeletesItsRecords() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.note." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String newHex = orphan(t, c, "new");
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);
        reManifestWithTheSweepBlocked(t, c, doc, newHex);
        assertThat(pending(t)).as("non-vacuity").containsExactly(oldHex);

        repo.deleteCollection(t, c);

        assertThat(pending(t)).isEmpty();
    }

    /**
     * The drain reads the registry row FOR KEY SHARE before it ages a clock. A delete or retire holds that row FOR UPDATE first, so a drain that
     * meets one fails open at its lock bound: no throw, nothing aged, the record kept for the next pass. Once the holder is gone the same drain
     * ages the chunk (the lock was what stopped it), and a whole reaper pass over a deleted collection completes.
     */
    @Test
    void aDrainThatMeetsADeleteOrRetireHoldingTheRegistryRowFailsOpen_andThePassCompletes() throws Exception {
        String t = newTenant();
        String c = col();
        String doc = "ps.note." + seq.incrementAndGet();
        String oldHex = orphan(t, c, "old");
        String newHex = orphan(t, c, "new");
        registerNote(t, doc, c);
        repo.writeManifestMany(t, List.of(manifestDoc(doc, oldHex)), c);
        reManifestWithTheSweepBlocked(t, c, doc, newHex);
        assertThat(pending(t)).as("non-vacuity").containsExactly(oldHex);
        java.time.OffsetDateTime before = lastWritten(t, c, oldHex);

        ReaperRepository.PendingDrain blocked;
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            int locked = DSL.using(holder, SQLDialect.POSTGRES).selectOne().from(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
                .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.TENANT_ID.eq(t))
                .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME.eq(c))
                .forUpdate().fetch().size();
            assertThat(locked).as("the registry row is held, as a delete or retire holds it").isEqualTo(1);
            blocked = store.drainPendingSweepFailOpen(t, c, 10_000, 300);
            holder.rollback();
        }

        assertThat(blocked).as("the drain failed open at its lock bound").isEqualTo(new ReaperRepository.PendingDrain(0, 0));
        assertThat(lastWritten(t, c, oldHex)).as("and aged nothing").isEqualTo(before);
        assertThat(pending(t)).as("the record waits for the next pass").containsExactly(oldHex);

        assertThat(store.drainPendingSweepFailOpen(t, c, 10_000, 300).aged()).as("with the holder gone the same drain ages it").isEqualTo(1);

        repo.deleteCollection(t, c);
        RunResult run = reaper(t).run();
        assertThat(run).as("a pass over the deleted collection completes").isNotNull();
        assertThat(pending(t)).isEmpty();
    }

    // ── tenant isolation ─────────────────────────────────────────────────────

    @Test
    void aTenantSeesAndWritesOnlyItsOwnRecords() throws Exception {
        String t1 = newTenant();
        String t2 = newTenant();
        String c1 = col();
        String c2 = col();
        String d1 = "ps.t1." + seq.incrementAndGet();
        String d2 = "ps.t2." + seq.incrementAndGet();
        String old1 = orphan(t1, c1, "old1");
        String new1 = orphan(t1, c1, "new1");
        String old2 = orphan(t2, c2, "old2");
        String new2 = orphan(t2, c2, "new2");
        registerNote(t1, d1, c1);
        registerNote(t2, d2, c2);
        repo.writeManifestMany(t1, List.of(manifestDoc(d1, old1)), c1);
        repo.writeManifestMany(t2, List.of(manifestDoc(d2, old2)), c2);
        reManifestWithTheSweepBlocked(t1, c1, d1, new1);
        reManifestWithTheSweepBlocked(t2, c2, d2, new2);

        List<String> seenAsT2 = tenantScope.withTenant(t2, ctx -> ctx.select(CHUNK_PENDING_SWEEP.TENANT_ID).from(CHUNK_PENDING_SWEEP)
            .fetch(CHUNK_PENDING_SWEEP.TENANT_ID));

        assertThat(seenAsT2).as("tenant t2's scope reads t2's record and none of t1's").containsExactly(t2);
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> tenantScope.withTenant(t2, ctx ->
            ctx.insertInto(CHUNK_PENDING_SWEEP, CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH)
                .values(t1, 1L, new byte[32]).execute()))
            .as("a write for another tenant is refused by the row policy")
            .hasMessageContaining("row-level security");
    }
}
