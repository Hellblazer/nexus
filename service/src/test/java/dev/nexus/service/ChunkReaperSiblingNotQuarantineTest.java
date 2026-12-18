// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.ChunkReaper.CollectionResult;
import dev.nexus.service.ChunkReaper.Settings;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.LadderRepository;
import dev.nexus.service.db.Rdr192BackfillGate;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.ReaperRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.GC_AUDIT;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.G (nexus-p2m1x.39): the reaper's move refuses with SQLSTATE 22023 when a live collection bears the quarantine sibling's name
 * ({@code reaper_quarantine_chunks}). The pass treats it as a counted refusal of that one collection, like the 57014 arm: one WARN line with no stack trace,
 * one durable {@code reaper_refused} row that carries the remedy (audited once per state change), nothing moved, the pass neither failed nor errored. Before
 * this it fell to {@code reaper_collection_failed} with a stack trace every hourly pass, the tenant counted failed, and no audit row.
 */
class ChunkReaperSiblingNotQuarantineTest extends AtomicWriteTestBase {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-10-01T12:00:00Z"), ZoneOffset.UTC);
    private static final String REASON = "SIBLING_NOT_QUARANTINE";

    private PgVectorRepository vectors;
    private ReaperRepository store;
    private Rdr192BackfillGate gate;
    private LadderRepository ladder;

    @BeforeAll
    void wire() {
        vectors = new PgVectorRepository(tenantScope, embedder, embedder);
        store = new ReaperRepository(tenantScope);
        ladder = new LadderRepository(tenantScope);
        gate = new Rdr192BackfillGate(ladder, ChunkReaper.emptyTenantProbe(store));
    }

    private ChunkReaper reaper(String tenant) {
        return new ChunkReaper(store, vectors, repo, gate, () -> List.of(tenant), Settings.defaults(), CLOCK);
    }

    /** An origin holding one orphan, and a LIVE collection of another tuple bearing the origin's quarantine sibling name. */
    private record World(String tenant, String origin, String sibling, String hex, long originId, long squatterId) {}

    private World world() throws Exception {
        int n = seq.incrementAndGet();
        String tenant = "rpsq" + n;
        ladder.record(tenant, Rdr192BackfillGate.RUNG_NAME, "7.99.0", "");
        String origin = "knowledge__rpsq" + n + "__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        String hex = Chash.ofText(origin + "/orphan").toHex();
        long[] ids = new long[2];
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, origin);
            PgContainerHelper.insertChunks(ctx, tenant, origin, List.of(hex), List.of("orphan text"),
                List.of(new float[384]), List.of(Map.<String, Object>of()));
            ids[0] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(origin))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            String model = ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(ids[0]))
                .fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL);
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, tenant).set(CATALOG_COLLECTIONS.NAME, sibling)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "rpsq-squatter-" + n)
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
            ids[1] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(sibling))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        }
        return new World(tenant, origin, sibling, hex, ids[0], ids[1]);
    }

    private boolean held(String tenant, long collectionId, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchExists(CHUNKS,
                CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION_ID.eq(collectionId)).and(CHUNKS.CHASH.eq(Chash.fromHex(hex).toBytes())));
        }
    }

    private List<String> refusalDetails(String tenant) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).selectFrom(GC_AUDIT)
                .where(GC_AUDIT.TENANT_ID.eq(tenant).and(GC_AUDIT.OPERATION.eq(ChunkReaper.AUDIT_REFUSED))).orderBy(GC_AUDIT.ID)
                .fetch(r -> r.getDetails() == null ? "" : r.getDetails().data());
        }
    }

    private record Logged(String level, String message, boolean hasThrowable) {}

    private List<Logged> captureLogs(org.junit.jupiter.api.function.Executable body) throws Throwable {
        var root = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        var logs = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        logs.start();
        root.addAppender(logs);
        try {
            body.execute();
            return logs.list.stream().map(e -> new Logged(e.getLevel().toString(), e.getFormattedMessage(), e.getThrowableProxy() != null)).toList();
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    @Test
    void aLiveRowBearingTheSiblingsName_isACountedRefusalOfThatCollection_notAFailedPass() throws Throwable {
        World w = world();
        ChunkReaper r = reaper(w.tenant());

        CollectionResult[] cr = new CollectionResult[1];
        List<Logged> logs = captureLogs(() -> cr[0] = r.runOnce(Duration.ZERO).tenant(w.tenant()).collection(w.origin()));

        assertThat(String.valueOf(cr[0].refusal())).as("a refusal, named").isEqualTo(REASON);
        assertThat(cr[0].error()).as("not a failed collection").isNull();
        assertThat(cr[0].moved()).isZero();
        assertThat(r.refusedTotal()).as("counted as a refusal").isEqualTo(1);
        assertThat(held(w.tenant(), w.originId(), w.hex())).as("nothing moved").isTrue();
        assertThat(held(w.tenant(), w.squatterId(), w.hex())).as("the live row took nothing").isFalse();

        assertThat(logs).as("no failed-collection line, no stack trace")
            .noneMatch(l -> l.message().contains("event=reaper_collection_failed"));
        assertThat(logs).filteredOn(l -> l.message().contains("event=reaper_collection_refused")).singleElement().satisfies(l -> {
            assertThat(l.level()).isEqualTo("WARN");
            assertThat(l.hasThrowable()).as("a refusal line carries no stack trace").isFalse();
            assertThat(l.message()).contains("reason=" + REASON).contains("nx collection rename");
        });
    }

    @Test
    void theRefusalIsAuditedOncePerStateWithTheRemedy() throws Throwable {
        World w = world();
        ChunkReaper r = reaper(w.tenant());

        r.runOnce(Duration.ZERO);
        r.runOnce(Duration.ZERO);
        reaper(w.tenant()).runOnce(Duration.ZERO);   // a fresh reaper (a restart) reads the state from gc_audit, not memory

        assertThat(refusalDetails(w.tenant())).as("one row, not one an hour").singleElement().satisfies(d -> {
            assertThat(d.replace(" ", "")).contains("\"reason\":\"" + REASON + "\"");   // the JSONB column prints a space after the colon
            assertThat(d).contains(w.origin()).contains(w.sibling());
            assertThat(d).as("the remedy is in the durable row, for a cloud operator with no engine log")
                .contains("nx collection rename").contains("nx collection delete").contains("reports the collection not found").contains("holds no chunks")
                .contains("RDR-229 P4.1 name-column drop").doesNotContain("nx collection info");   // this store is pre-drop: the pre-drop remedy (W3), which names no check a chunkless row cannot pass (R2)
        });
    }

    /**
     * Round 4 (D3): the pre-drop move's second refusal, chunks of another collection that still carry the sibling's name (a one-row rename keeps a chunk's name column), is the same counted
     * refusal of that collection, audited once with ITS remedy (no rename before the drop move), not a failed pass.
     */
    @Test
    void aRenamedSquattersChunks_areTheSameCountedRefusal_withTheHeldRemedy() throws Throwable {
        int n = seq.incrementAndGet();
        String tenant = "rpsqh" + n;
        ladder.record(tenant, Rdr192BackfillGate.RUNG_NAME, "7.99.0", "");
        String origin = "knowledge__rpsqh" + n + "__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        String renamed = "knowledge__rpsqh-sq" + n + "__minilm-l6-v2-384__v1";
        String hex = Chash.ofText(origin + "/orphan").toHex();
        String squatterHex = Chash.ofText(origin + "/squatter").toHex();
        long[] ids = new long[2];
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            // the chunk name keys' foreign keys onto the registry are gone on a latched install (the one-row rename needs them gone); the keys themselves stay
            RegistryRenameSupport.dropForeignKeysOntoTheRegistry(ctx);
            for (var key : CHUNKS.getKeys()) {
                if (!key.getFields().contains(CHUNKS.COLLECTION)) continue;
                for (var fk : key.getReferences()) ctx.alterTable(fk.getTable()).dropConstraintIfExists(fk.getName()).execute();
            }
            PgContainerHelper.insertCollection(ctx, tenant, origin);
            PgContainerHelper.insertCollection(ctx, tenant, renamed);
            PgContainerHelper.insertChunks(ctx, tenant, origin, List.of(hex), List.of("orphan text"), List.of(new float[384]), List.of(Map.<String, Object>of()));
            PgContainerHelper.insertChunks(ctx, tenant, renamed, List.of(squatterHex), List.of("squatter text"), List.of(new float[384]), List.of(Map.<String, Object>of()));
            ids[0] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(origin)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            ids[1] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(renamed)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            ctx.update(CHUNKS).set(CHUNKS.COLLECTION, sibling).where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION_ID.eq(ids[1]))).execute();
            // the pass walks every collection: the renamed one's chunk must not itself be reapable, or the pass moves it out under its own label first and the held name is gone
            ctx.update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, java.time.OffsetDateTime.now().plusDays(30)).where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION_ID.eq(ids[1]))).execute();
        }
        ChunkReaper r = reaper(tenant);

        CollectionResult[] cr = new CollectionResult[1];
        List<Logged> logs = captureLogs(() -> cr[0] = r.runOnce(Duration.ZERO).tenant(tenant).collection(origin));

        assertThat(String.valueOf(cr[0].refusal())).as("the same refusal class: %s", cr[0]).isEqualTo(REASON);
        assertThat(cr[0].error()).as("not a failed collection").isNull();
        assertThat(held(tenant, ids[0], hex)).as("nothing moved").isTrue();
        assertThat(held(tenant, ids[1], squatterHex)).as("the renamed collection keeps its chunk").isTrue();
        assertThat(logs).noneMatch(l -> l.message().contains("event=reaper_collection_failed"));
        assertThat(refusalDetails(tenant)).singleElement().satisfies(d -> {
            assertThat(d).contains(origin).contains(sibling);
            assertThat(d).as("the held remedy, in the durable row").contains("P4.1 name-column drop").contains("nx collection delete").doesNotContain("--force-prefix-change");
        });
    }
}
