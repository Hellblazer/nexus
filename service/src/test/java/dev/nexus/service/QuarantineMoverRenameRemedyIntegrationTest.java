// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.QuarantineOrigin;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_QUARANTINE_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-229 P4.G (nexus-p2m1x.39): the remedy the SQL movers' refusal names works. A live collection that bears the {@code quarantine-<origin>} name blocks the
 * move for that origin; {@code nx collection rename} is the non-destructive way to free the name, and after it the same move succeeds and mints the quarantine
 * sibling. The rename is the real one-row rename of {@link CatalogRepository} on a latched store, the move is the real SQL function, both on one database.
 *
 * <p>The question the test settles: a rename leaves no tombstone under the old label, and a label a collection was renamed away from is reserved (Java registration
 * only), so the move's own INSERT of the sibling must not meet either of them.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class QuarantineMoverRenameRemedyIntegrationTest {

    private static final String T = "qmrr";
    private static final String SVC_ROLE = "svc_qmrr";
    private static final String SVC_PASS = "svc_qmrr_pass";
    private static final String TS = "2026-12-18T00:00:00Z";
    private static final String BGE = "bge-base-en-v15-768";

    enum Move { GC_QUARANTINE_ORPHANS, GC_QUARANTINE_ORPHANS_BOUNDED, REAPER_QUARANTINE_CHUNKS }

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private HikariDataSource svcDs;
    private CatalogRepository repo;
    private final AtomicInteger seq = new AtomicInteger();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(c);
        }
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(c, SVC_ROLE, SVC_PASS);
        }
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        ctx.select(DSL.function("set_config", String.class, DSL.val("nexus.tenant"), DSL.val(T), DSL.val(false))).fetch();
        PgContainerHelper.ensureTenantPartitions(ctx, T);
        LatchedRename.latch(ctx, false);   // a rename runs only past the latch (the name path is retired); the chunk name keys stay, as in production until P4.1
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        repo = new CatalogRepository(new TenantScope(svcDs), () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stopAll() throws Exception {
        if (svcDs != null) svcDs.close();
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private long insertRow(String name, String owner) {
        ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, T).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "docs").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, BGE).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
            .execute();
        return idOf(name);
    }

    private long idOf(String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private byte[] chunk(String collection, long collectionId) {
        byte[] hash = Chash.ofText(collection + "/orphan").toBytes();
        chunk(collection, collectionId, hash, "orphan text");
        return hash;
    }

    private void chunk(String collection, long collectionId, byte[] hash, String text) {
        ctx.insertInto(CHUNKS)
            .set(CHUNKS.TENANT_ID, T).set(CHUNKS.COLLECTION, collection).set(CHUNKS.COLLECTION_ID, collectionId).set(CHUNKS.CHASH, hash)
            .set(CHUNKS.EMBEDDING_MODEL, BGE)
            .set(CHUNKS.CHUNK_TEXT, text).set(VectorSeeds.chunkEmbedding(768), VectorSeeds.vec(768, 0.1f))
            .set(CHUNKS.METADATA, JSONB.valueOf("{}"))
            .set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minusDays(90))
            .execute();
    }

    private boolean chunkIn(long collectionId, byte[] hash) {
        return ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(T).and(CHUNKS.COLLECTION_ID.eq(collectionId)).and(CHUNKS.CHASH.eq(hash)));
    }

    private void callMove(Move fn, String origin, String sibling) {
        switch (fn) {
            case GC_QUARANTINE_ORPHANS -> ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(768, T, origin, sibling, TS, 20)).fetch();
            case GC_QUARANTINE_ORPHANS_BOUNDED ->
                ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(768, T, origin, sibling, TS, 20, 100)).fetch();
            case REAPER_QUARANTINE_CHUNKS ->
                ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(T, origin, sibling, TS, 100, null, 1.0, 0, false)).fetch();
        }
    }

    @ParameterizedTest(name = "{0}: refused while a live collection bears the sibling's name, moves once that collection is renamed")
    @EnumSource(Move.class)
    void aMove_refusedByALiveSquatter_goesThroughOnceTheSquatterIsRenamed(Move fn) {
        String tag = "rn" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        long squatterId = insertRow(sibling, "qmrr-" + tag + "-sq");
        byte[] hash = chunk(origin, originId);

        assertThatThrownBy(() -> callMove(fn, origin, sibling))
            .as("%s refuses while the live row bears the sibling's name", fn)
            .satisfies(t -> assertThat(t instanceof DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining("nx collection delete")
            .hasMessageNotContaining("nx collection info");
        assertThat(chunkIn(originId, hash)).as("nothing moved by the refusal").isTrue();

        // the remedy the message names: free the name with the real rename (the squatter's own name, in its own tuple's shape)
        String freed = "docs__qmrr-" + tag + "-sq__" + BGE + "__v1";
        repo.renameCollection(T, sibling, freed);
        assertThat(idOf(freed)).as("the rename kept the row: same id under the new label").isEqualTo(squatterId);

        callMove(fn, origin, sibling);

        long siblingId = idOf(sibling);
        assertThat(siblingId).as("the move minted a new quarantine sibling under the freed name, not the renamed row").isNotEqualTo(squatterId);
        assertThat(ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(siblingId))
            .fetchOne(CATALOG_COLLECTIONS.LIFECYCLE_STATE)).isEqualTo("quarantine");
        assertThat(chunkIn(siblingId, hash)).as("the orphan is in the sibling").isTrue();
        assertThat(chunkIn(originId, hash)).as("and out of the origin").isFalse();
        assertThat(chunkIn(squatterId, hash)).as("the renamed collection took nothing").isFalse();
        var renamed = ctx.select(CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(squatterId)).fetchOne();
        assertThat(renamed.value1()).as("the renamed collection keeps its own tuple").isEqualTo("qmrr-" + tag + "-sq");
        assertThat(renamed.value2()).isEqualTo("live");
    }

    /**
     * nexus-p2m1x.39 round 3 (C2): the pre-drop movers' chunk upsert arbitrates on the chunk NAME key (tenant, collection, chash, model), and a one-row rename keeps a chunk's name
     * column at the old label. So a chunk-bearing squatter, once renamed, still has chunks whose name column reads {@code quarantine-<origin>}, the name the mover then writes the
     * orphan under. When the squatter's chunk and the origin orphan share a chash (the same text in two collections), the upsert's DO UPDATE would re-point the renamed
     * collection's chunk to the new sibling, and the origin copy would then be deleted. The invariant: the renamed collection keeps its chunk, byte for byte, and no
     * orphan is lost, on the production latch shape (the chunk name keys stay). Round 4 (D1, D4): the pre-drop movers REFUSE (22023, the held-name marker) before any chunk write, move
     * nothing and leave the sibling unregistered; the post-drop twin is Rdr229P41Step5NameLookupQuarantineIntegrationTest.
     */
    @ParameterizedTest(name = "{0}: a renamed chunk-bearing squatter keeps its chunk when the move runs")
    @EnumSource(Move.class)
    void aMove_afterTheRename_neverTakesTheRenamedSquatterChunk(Move fn) {
        String tag = "cs" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        long squatterId = insertRow(sibling, "qmrr-" + tag + "-sq");
        byte[] hash = Chash.ofText(tag + "/shared").toBytes();
        chunk(origin, originId, hash, "origin orphan text");
        chunk(sibling, squatterId, hash, "squatter own text");

        String freed = "docs__qmrr-" + tag + "-sq__" + BGE + "__v1";
        repo.renameCollection(T, sibling, freed);
        assertThat(idOf(freed)).isEqualTo(squatterId);
        assertThat(ctx.select(CHUNKS.COLLECTION).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION_ID.eq(squatterId)).and(CHUNKS.CHASH.eq(hash))
            .fetchOne(CHUNKS.COLLECTION)).as("the one-row rename keeps the chunk's name column at the old label").isEqualTo(sibling);

        assertThatThrownBy(() -> callMove(fn, origin, sibling))
            .as("%s: the pre-drop move refuses: the renamed collection's chunks still carry the sibling's name, and the upsert would re-point them", fn)
            .satisfies(t -> assertThat(t instanceof DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining(QuarantineOrigin.SIBLING_NAME_HELD_MARKER)
            .hasMessageContaining("RDR-229 P4.1 name-column drop").hasMessageContaining("nx collection delete")
            .hasMessageNotContaining("nx collection info").hasMessageNotContaining("canary query ring").hasMessageNotContaining("orphaned-at");

        assertThat(chunkIn(squatterId, hash)).as("%s: the renamed collection keeps its chunk", fn).isTrue();
        assertThat(ctx.select(CHUNKS.CHUNK_TEXT).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION_ID.eq(squatterId)).and(CHUNKS.CHASH.eq(hash))
            .fetchOne(CHUNKS.CHUNK_TEXT)).as("%s: and its own text, not the orphan's", fn).isEqualTo("squatter own text");
        assertThat(ctx.select(CHUNKS.COLLECTION).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION_ID.eq(squatterId)).and(CHUNKS.CHASH.eq(hash))
            .fetchOne(CHUNKS.COLLECTION)).as("%s: under the name it had", fn).isEqualTo(sibling);
        assertThat(chunkIn(originId, hash)).as("%s: a refusal moves nothing, the orphan stays in the origin", fn).isTrue();
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(T).and(CATALOG_COLLECTIONS.NAME.eq(sibling))))
            .as("%s: the refusal rolled back the sibling registration the call began with", fn).isZero();
    }

    /**
     * nexus-p2m1x.39 round 5 (T1), round 7 (R5): the remedy the pre-drop refusal names for a row that holds NO chunks is delete, and it works: the squatter's registry row goes with the verb, the same
     * move then registers a fresh quarantine sibling under the name and moves the orphan into it. The delete is the real {@link CatalogRepository#deleteCollectionById} on this class's gate-3-held
     * repository, with keepQuarantine false, which is the call CollectionDeleteRoute makes for a delete that names the row's id.
     */
    @ParameterizedTest(name = "{0}: refused by a chunkless live squatter, goes through once the squatter is deleted")
    @EnumSource(Move.class)
    void aMove_refusedByAChunklessSquatter_goesThroughOnceTheSquatterIsDeleted(Move fn) {
        String tag = "dl" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        long squatterId = insertRow(sibling, "qmrr-" + tag + "-sq");
        byte[] hash = chunk(origin, originId);
        long bystander = insertRow("docs__qmrr-" + tag + "-by__" + BGE + "__v1", "qmrr-" + tag + "-by");
        byte[] bystanderHash = chunk("docs__qmrr-" + tag + "-by__" + BGE + "__v1", bystander);

        assertThatThrownBy(() -> callMove(fn, origin, sibling))
            .satisfies(t -> assertThat(t instanceof DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining(QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER)
            .hasMessageNotContaining("nx collection info");
        assertThat(chunkIn(originId, hash)).as("nothing moved by the refusal").isTrue();

        repo.deleteCollectionById(T, sibling, squatterId, false);   // the remedy the message names, the real verb, the route's call
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(T).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(squatterId))))
            .as("the squatter's registry row is gone").isZero();

        callMove(fn, origin, sibling);

        long siblingId = idOf(sibling);
        assertThat(siblingId).as("the move registered a fresh sibling under the name").isNotEqualTo(squatterId);
        assertThat(ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(siblingId))
            .fetchOne(CATALOG_COLLECTIONS.LIFECYCLE_STATE)).isEqualTo("quarantine");
        assertThat(chunkIn(siblingId, hash)).as("the orphan is in the sibling").isTrue();
        assertThat(chunkIn(originId, hash)).as("and out of the origin").isFalse();
        assertThat(chunkIn(bystander, bystanderHash)).as("a collection that is none of these is untouched").isTrue();
    }

    /**
     * nexus-p2m1x.39 round 5 (T1), round 7 (R5): the remedy of the second pre-drop refusal is delete of the collection that holds the chunks. A chunk-bearing squatter renamed away keeps chunks whose name column
     * reads the sibling; the move refuses (held), the operator deletes the renamed collection by its new label, and the move then goes through. The delete is
     * {@link CatalogRepository#deleteCollectionById} on this class's gate-3-held repository, as the route calls it. It takes the renamed collection's rows and
     * nothing else: the bystander and the origin's own other chunk are intact.
     */
    @ParameterizedTest(name = "{0}: held by a renamed chunk-bearing squatter, goes through once the renamed collection is deleted")
    @EnumSource(Move.class)
    void aMove_heldByARenamedSquatter_goesThroughOnceTheRenamedCollectionIsDeleted(Move fn) {
        String tag = "hd" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        long squatterId = insertRow(sibling, "qmrr-" + tag + "-sq");
        byte[] shared = Chash.ofText(tag + "/shared").toBytes();
        chunk(origin, originId, shared, "origin orphan text");
        chunk(sibling, squatterId, shared, "squatter own text");
        String bystanderName = "docs__qmrr-" + tag + "-by__" + BGE + "__v1";
        long bystander = insertRow(bystanderName, "qmrr-" + tag + "-by");
        byte[] bystanderHash = chunk(bystanderName, bystander);

        String freed = "docs__qmrr-" + tag + "-sq__" + BGE + "__v1";
        repo.renameCollection(T, sibling, freed);

        assertThatThrownBy(() -> callMove(fn, origin, sibling))
            .satisfies(t -> assertThat(t instanceof DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining(QuarantineOrigin.SIBLING_NAME_HELD_MARKER)
            .as("the message names the holder by its live label, the argument of the delete that frees the name").hasMessageContaining("nx collection delete " + freed);
        assertThat(chunkIn(originId, shared)).as("nothing moved by the refusal").isTrue();

        repo.deleteCollectionById(T, freed, squatterId, false);   // the remedy the message names, the route's call
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(T).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(squatterId))))
            .as("the renamed collection's registry row is gone").isZero();
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T).and(CHUNKS.COLLECTION_ID.eq(squatterId)))).as("and its chunks").isZero();

        callMove(fn, origin, sibling);

        long siblingId = idOf(sibling);
        assertThat(siblingId).isNotEqualTo(squatterId);
        assertThat(chunkIn(siblingId, shared)).as("the orphan is in the fresh sibling").isTrue();
        assertThat(ctx.select(CHUNKS.CHUNK_TEXT).from(CHUNKS).where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION_ID.eq(siblingId)).and(CHUNKS.CHASH.eq(shared))
            .fetchOne(CHUNKS.CHUNK_TEXT)).as("with the origin's text").isEqualTo("origin orphan text");
        assertThat(chunkIn(originId, shared)).as("and out of the origin").isFalse();
        assertThat(chunkIn(bystander, bystanderHash)).as("the bystander is untouched").isTrue();
    }

    /**
     * nexus-p2m1x.39 round 5 (L2, coordinator decision): only a LIVE holder (a registry row with superseded_by_id IS NULL) holds the name, so the holder's name always resolves from its live row
     * and a retired tombstone holds nothing. A tombstone carries superseded_by_id (the successor's id; the CHECK catalog_collections_superseded_by_id_check makes {@code superseded_by = ''} exactly
     * {@code superseded_by_id IS NULL}, vectors-068-4), so it cannot pass the live-holder condition; a label delete would still reach it (CollectionDeletes.java:122) but the remedy never points at it. The
     * move goes through and the retired row's chunk is not the origin orphan's, so it is not re-pointed either.
     */
    @ParameterizedTest(name = "{0}: a chunk of a retired tombstone does not hold the sibling's name")
    @EnumSource(Move.class)
    void aMove_isNotHeldByARetiredTombstonesChunk(Move fn) {
        String tag = "rt" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        String retiredName = "docs__qmrr-" + tag + "-old__" + BGE + "__v1";
        long retiredId = insertRow(retiredName, "qmrr-" + tag + "-old");
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, origin).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, originId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(retiredId)).execute();
        byte[] hash = chunk(origin, originId);
        byte[] retiredHash = Chash.ofText(tag + "/retired").toBytes();
        chunk(sibling, retiredId, retiredHash, "left by a retired row");

        callMove(fn, origin, sibling);

        long siblingId = idOf(sibling);
        assertThat(chunkIn(siblingId, hash)).as("the orphan moved").isTrue();
        assertThat(chunkIn(retiredId, retiredHash)).as("the tombstone's chunk is untouched").isTrue();
    }

    /**
     * nexus-p2m1x.39 round 7 (R4): the shared-chash variant of the retired-tombstone case. A retired tombstone is not a live holder, so the move is not refused, and when the tombstone's chunk under the
     * sibling's name shares its chash and model with the origin's orphan, the pre-drop upsert (which arbitrates on the name key) re-points it to the new sibling and writes the ORIGIN's text over it. That is
     * the settled outcome: the same chash and model name the same content, and a retired collection is not read, so nothing a reader can see is lost. The test pins it: the move goes through, the one row
     * under the shared chash is in the fresh sibling with the origin's text, the origin copy is gone, and the tombstone no longer holds it.
     */
    @ParameterizedTest(name = "{0}: a retired tombstone's chunk that shares the orphan's chash is re-pointed to the new sibling")
    @EnumSource(Move.class)
    void aMove_repointsARetiredTombstonesChunkThatSharesTheOrphansChash(Move fn) {
        String tag = "rs" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        String retiredName = "docs__qmrr-" + tag + "-old__" + BGE + "__v1";
        long retiredId = insertRow(retiredName, "qmrr-" + tag + "-old");
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, origin).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, originId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(retiredId)).execute();
        byte[] shared = Chash.ofText(tag + "/shared").toBytes();
        chunk(origin, originId, shared, "origin orphan text");
        chunk(sibling, retiredId, shared, "left by a retired row");
        assertThat(chunkIn(retiredId, shared)).as("non-vacuity: the tombstone holds a chunk under the sibling's name and the shared chash").isTrue();

        callMove(fn, origin, sibling);   // not refused: a retired tombstone holds nothing

        long siblingId = idOf(sibling);
        assertThat(siblingId).as("the move registered a fresh sibling").isNotEqualTo(retiredId);
        assertThat(chunkIn(siblingId, shared)).as("the shared chash is in the fresh sibling").isTrue();
        assertThat(ctx.select(CHUNKS.CHUNK_TEXT).from(CHUNKS).where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.COLLECTION_ID.eq(siblingId)).and(CHUNKS.CHASH.eq(shared))
            .fetchOne(CHUNKS.CHUNK_TEXT)).as("with the origin's text: the upsert re-pointed the tombstone's row").isEqualTo("origin orphan text");
        assertThat(chunkIn(retiredId, shared)).as("the tombstone no longer holds it").isFalse();
        assertThat(chunkIn(originId, shared)).as("and the origin copy is gone").isFalse();
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T).and(CHUNKS.COLLECTION.eq(sibling)).and(CHUNKS.CHASH.eq(shared))))
            .as("one row under the shared chash in the sibling").isEqualTo(1);
    }

    /**
     * nexus-p2m1x.39 round 5: a DORMANT collection is real data and a live holder (lifecycle 'dormant', superseded_by_id NULL), so a renamed dormant collection whose chunk still carries the sibling's
     * name holds it: the move refuses and names the holder.
     */
    @ParameterizedTest(name = "{0}: a renamed dormant collection still holds the sibling's name")
    @EnumSource(Move.class)
    void aMove_isHeldByARenamedDormantCollection(Move fn) {
        String tag = "dm" + fn.ordinal() + "-" + seq.incrementAndGet();
        String origin = "docs__qmrr-" + tag + "__" + BGE + "__v1";
        String sibling = "quarantine-" + origin;
        long originId = insertRow(origin, "qmrr-" + tag);
        long squatterId = insertRow(sibling, "qmrr-" + tag + "-sq");
        byte[] hash = chunk(origin, originId);
        chunk(sibling, squatterId, Chash.ofText(tag + "/dormant").toBytes(), "dormant data");
        String freed = "docs__qmrr-" + tag + "-sq__" + BGE + "__v1";
        repo.renameCollection(T, sibling, freed);
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "dormant")
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(squatterId)).execute();

        assertThatThrownBy(() -> callMove(fn, origin, sibling))
            .satisfies(t -> assertThat(t instanceof DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining(QuarantineOrigin.SIBLING_NAME_HELD_MARKER)
            .hasMessageContaining("nx collection delete " + freed);
        assertThat(chunkIn(originId, hash)).as("nothing moved").isTrue();
    }
}
