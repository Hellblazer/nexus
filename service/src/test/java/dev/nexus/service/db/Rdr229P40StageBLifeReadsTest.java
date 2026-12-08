// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;

/**
 * RDR-229 P4.0 stage B, package "life" (nexus-p2m1x.34): the registry-and-catalog reads this package owns name no column P4.1 drops. Run on the schemas
 * {@link Rdr229PostDropSchemaFixture} shapes, where a read that still names a dropped column fails 42703:
 * <ul>
 *   <li>POST5: {@code catalog_collections.superseded_by} and the 17 name columns are gone, and the registry key is {@code (tenant_id, collection_id)}, so a
 *       tombstone and a live row can SHARE a label. The reads must answer by id: the live row for the label, the tombstone's successor from
 *       {@code superseded_by_id}, a tombstone with no successor as {@code retired_no_successor}.</li>
 *   <li>POST2: the chunk-family name columns are gone, the registry's {@code superseded_by} stays until step 5, so the registry reads still answer by id.</li>
 * </ul>
 * The fixture leaves stale plpgsql bodies, so this class only reads; the registry rows are written by typed jOOQ that names no dropped column on POST5.
 */
class Rdr229P40StageBLifeReadsTest {

    private static final String T = "t-life";
    private static final long LIVE_SHARED = 101, TOMB_SHARED = 102, LIVE_OTHER = 103, TOMB_SOLO = 104;

    private static PostgreSQLContainer<?> pg5;
    private static Connection su5;
    private static PostgreSQLContainer<?> pg2;
    private static Connection su2;

    @BeforeAll
    static void boot() throws Exception {
        pg5 = BootedSchema.startContainer();
        su5 = pg5.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su5);
        DSLContext c5 = DSL.using(su5, SQLDialect.POSTGRES);
        // the live rows and the documents are seeded BEFORE the shape: the fixture leaves the stale body of catalog_documents' owner trigger (Phase C's),
        // which fails a document insert on POST5. The tombstones, which share a label with a live row, can only exist after step 5 (the key moves to the id).
        row(c5, LIVE_SHARED, "shared", "owner-a", null, false);
        row(c5, LIVE_OTHER, "other", "owner-c", null, false);
        doc(c5, "1.1.1", "chroma://seg-a/x", LIVE_SHARED, "shared");
        doc(c5, "1.1.2", "chroma://seg-b/y", LIVE_OTHER, "other");
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su5);
        row(c5, TOMB_SHARED, "shared", "owner-b", LIVE_OTHER, false);
        row(c5, TOMB_SOLO, "solo", "owner-d", TOMB_SOLO, false);
        CompletionCheck.insertLatch(c5, CompletionCheck.GATE3, "test", false);

        pg2 = BootedSchema.startContainer();
        su2 = pg2.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su2);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su2);
    }

    @AfterAll
    static void stop() throws Exception {
        if (su5 != null) su5.close();
        if (su2 != null) su2.close();
        if (pg5 != null) pg5.stop();
        if (pg2 != null) pg2.stop();
    }

    private static DSLContext post5() {
        return DSL.using(su5, SQLDialect.POSTGRES);
    }

    /**
     * Rows: 101 live "shared", 102 a tombstone ALSO labelled "shared" whose successor is 103, 103 live "other", 104 a tombstone "solo" with no
     * successor (it names itself). The live-tuple index forbids two live rows on one tuple, so each live row has its own owner.
     */
    private static void row(DSLContext ctx, long id, String name, String owner, Long successor, boolean withText) {
        var step = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, T).set(CATALOG_COLLECTIONS.NAME, name).set(CATALOG_COLLECTIONS.COLLECTION_ID, id)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "code").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "voyage-code-3").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.DISPLAY_NAME, name).set(CATALOG_COLLECTIONS.DIMENSION, 1024)
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
            .set(CATALOG_COLLECTIONS.CREATED_AT, OffsetDateTime.now(ZoneOffset.UTC))
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        if (successor != null) {
            step.set(CATALOG_COLLECTIONS.SUPERSEDED_AT, OffsetDateTime.now(ZoneOffset.UTC));
        }
        if (withText) {
            step.set(DSL.field(DSL.name("superseded_by"), String.class), successor == null ? "" : "x");
        }
        step.execute();
    }

    private static void doc(DSLContext ctx, String tumbler, String uri, long collectionId, String label) {
        ctx.insertInto(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.TENANT_ID, T).set(CATALOG_DOCUMENTS.TUMBLER, tumbler).set(CATALOG_DOCUMENTS.TITLE, tumbler)
            .set(CATALOG_DOCUMENTS.SOURCE_URI, uri).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, label)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, collectionId).execute();
    }

    /**
     * The delete's re-embed guard reads a job's two ends by the ids they store and shows them by the registry's current label: on POST5 the job table
     * has no label column, so a read of one fails 42703 (nexus-p2m1x.34; the guard had named REEMBED_JOBS.SOURCE_COLLECTION and TARGET_COLLECTION).
     */
    @Test
    void post5_aRunningReembedJobHoldsItsEndsByIdAndTheDeleteGuardRefusesAndNamesThem() {
        var job = java.util.UUID.nameUUIDFromBytes("life-job".getBytes());
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        post5().insertInto(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS)
            .set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.TENANT_ID, T).set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.JOB_ID, job)
            .set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.STATE, "running")
            .set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.STARTED_AT, now).set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.UPDATED_AT, now)
            .set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.SOURCE_COLLECTION_ID, LIVE_SHARED)
            .set(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.TARGET_COLLECTION_ID, LIVE_OTHER).execute();
        try {
            assertThatThrownBy(() -> post5().transaction(cfg ->
                CollectionDeleteFence.lockByIdFirst(DSL.using(cfg), T, "other", LIVE_OTHER, false, true, () -> true)))
                .as("the target end, held by id").isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class)
                .hasMessageContaining("from shared to other");
        } finally {
            post5().deleteFrom(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS)
                .where(dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS.JOB_ID.eq(job)).execute();
        }
    }

    private static void job(DSLContext ctx, java.util.UUID id, java.util.function.Consumer<org.jooq.InsertSetMoreStep<?>> ends) {
        var r = dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        var step = ctx.insertInto(r).set(r.TENANT_ID, T).set(r.JOB_ID, id).set(r.STATE, "running").set(r.STARTED_AT, now).set(r.UPDATED_AT, now);
        ends.accept(step);
        step.execute();
    }

    /** A delete of a label no registry row bears has no id to match a job by; the label arm runs while the job table has the label columns (the job's ids name rows that are gone). */
    @Test
    void post2_aJobThatStoredTheLabelAsAnEndHoldsALabelWithNoRegistryRow() {
        var ctx = DSL.using(su2, SQLDialect.POSTGRES);
        var id = java.util.UUID.nameUUIDFromBytes("life-label-job".getBytes());
        var r = dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
        // the CHECK ties a stored label to a stored id, so the ids are there; they name registry rows that are gone (a deleted collection keeps no row)
        job(ctx, id, step -> step.set(r.SOURCE_COLLECTION, "ghost-label").set(r.SOURCE_COLLECTION_ID, 880001L)
            .set(r.TARGET_COLLECTION, "other-end").set(r.TARGET_COLLECTION_ID, 880002L));
        try {
            assertThatThrownBy(() -> CollectionDeleteFence.refuseWhileAJobHolds(ctx, T, "ghost-label", null, List.of()))
                .isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class).hasMessageContaining("from ghost-label to other-end");
            CollectionDeleteFence.refuseWhileAJobHolds(ctx, T, "another-label", null, List.of());   // no job names it: no refusal
        } finally {
            ctx.deleteFrom(r).where(r.JOB_ID.eq(id)).execute();
        }
    }

    /** POST5: the job table has no label columns. No unstamped job: nothing can match, and the delete passes COUNTED, never silently. */
    @Test
    void post5_aLabelWithNoRegistryRowPassesTheGuardCountedWhenNoJobCouldMatch() {
        long before = CollectionDeleteFence.unmatchableLabelGuards();
        CollectionDeleteFence.refuseWhileAJobHolds(post5(), T, "ghost-label", null, List.of());
        assertThat(CollectionDeleteFence.unmatchableLabelGuards()).as("the skip is counted").isEqualTo(before + 1);
    }

    /** POST5: a job in a lock state with an end that stored no id could be the one, so the delete is refused on it. */
    @Test
    void post5_aLabelWithNoRegistryRowIsRefusedWhileAJobHasAnEndWithNoId() {
        var ctx = post5();
        var id = java.util.UUID.nameUUIDFromBytes("life-unstamped-job".getBytes());
        var r = dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
        job(ctx, id, step -> step.set(r.SOURCE_COLLECTION_ID, LIVE_SHARED));   // the target end has no id
        try {
            long before = CollectionDeleteFence.unmatchableLabelGuards();
            assertThatThrownBy(() -> CollectionDeleteFence.refuseWhileAJobHolds(ctx, T, "ghost-label", null, List.of()))
                .isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class).hasMessageContaining("stored no collection id");
            assertThat(CollectionDeleteFence.unmatchableLabelGuards()).as("a refusal is not a skip").isEqualTo(before);
        } finally {
            ctx.deleteFrom(r).where(r.JOB_ID.eq(id)).execute();
        }
    }

    // ── POST5 ────────────────────────────────────────────────────────────────────────────────────────────────────

    @Test
    void post5_aLabelSharedByATombstoneAndALiveRowResolvesToTheLiveRow() {
        CollectionRow row = new CollectionRegistry().resolveLabel(post5(), T, "shared");
        assertThat(row.collectionId()).as("the live row, not the tombstone that shares the label").isEqualTo(LIVE_SHARED);
        assertThat(row.isSuperseded()).isFalse();
        assertThat(row.supersededBy()).isEmpty();
    }

    @Test
    void post5_aTombstoneNamesItsSuccessorByIdAndOneWithNoSuccessorSaysSo() {
        var registry = new CollectionRegistry();
        CollectionRow solo = registry.resolveLabel(post5(), T, "solo");
        assertThat(solo.collectionId()).isEqualTo(TOMB_SOLO);
        assertThat(solo.isSuperseded()).as("a tombstone is superseded whether or not it has a successor").isTrue();
        assertThat(solo.supersededBy()).isEqualTo(CollectionIdReads.NO_SUCCESSOR_LABEL);

        // the by-id read of the shared-label tombstone: its successor is the row labelled "other"
        CollectionRow tomb = registry.readLabels(post5(), T, List.of("shared")).get("shared");
        assertThat(tomb.collectionId()).as("readLabels answers the live row of a shared label").isEqualTo(LIVE_SHARED);
        var successor = post5().select(CollectionIdReads.successor(() -> true)).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(TOMB_SHARED)).fetchOne(0, String.class);
        assertThat(successor).isEqualTo("other");
    }

    @Test
    void post5_readSharedForWriteAndRequireIdForWriteAnswerTheLiveRows() {
        var rows = CollectionRegistry.readSharedForWrite(post5(), T, List.of("shared", "other"));
        // a shared label names two rows (the live one and its tombstone): the read holds every row of the label, the live ones among them
        assertThat(rows).extracting(CollectionRow::collectionId).contains(LIVE_SHARED, LIVE_OTHER);
        assertThat(post5().transactionResult(cfg -> CollectionRegistry.requireIdForWrite(DSL.using(cfg), T, LIVE_SHARED)).label()).isEqualTo("shared");
    }

    @Test
    void post5_labelReservedProbesNoDroppedColumnAndReservesNothing() {
        DSLContext ctx = post5();
        assertThat(CompletionCheck.readLatch(ctx, CompletionCheck.GATE3)).as("non-vacuity: the latch row is there, so the probe runs").isPresent();
        assertThat(LabelReserved.probes()).as("non-vacuity: the policy still lists probes").isNotEmpty();
        assertThat(LabelReserved.presentProbes(ctx)).as("every name column is dropped on POST5, so there is no stale name to reserve a label").isEmpty();
        assertThat(LabelReserved.isReserved(ctx, T, "shared", null)).isFalse();
        assertThat(LabelReserved.isReserved(ctx, T, "other", LIVE_SHARED)).isFalse();
    }

    @Test
    void post5_theLiveSelectorsIgnoreATombstoneThatSharesTheLabel() {
        DSLContext ctx = post5();
        assertThat(QuarantineOrigin.isLiveRegistered(ctx, T, "shared")).isTrue();
        assertThat(QuarantineOrigin.isLiveRegistered(ctx, T, "solo")).as("a tombstone is not live").isFalse();
        assertThat(CollectionPurgeScope.resolve(ctx, true, T, "shared", null).id()).as("a delete of a shared label scopes to the live row").isEqualTo(LIVE_SHARED);
        assertThat(CollectionPurgeScope.resolve(ctx, true, T, "solo", null).id()).as("no live row: the newest tombstone").isEqualTo(TOMB_SOLO);
        assertThat(CollectionRehomeScope.resolve(ctx, T, "shared", "other").targetId()).isEqualTo(LIVE_OTHER);
    }

    @Test
    void post5_aLabelResolvesToAnIdWithNoSupersededByColumnAnywhere_theLiveRowOverATombstoneThatSharesIt() {
        DSLContext ctx = post5();
        assertThat(ctx.select(CollectionIds.idOf(DSL.val(T), DSL.val("shared"))).fetchOne(0, Long.class))
            .as("idOf: the live row first, whatever the tombstone's id").isEqualTo(LIVE_SHARED);
        assertThat(ctx.select(CollectionIds.idOf(DSL.val(T), DSL.val("solo"))).fetchOne(0, Long.class))
            .as("idOf: no live row, the newest tombstone").isEqualTo(TOMB_SOLO);
        assertThat(ctx.select(CollectionIds.idOf(DSL.val(T), DSL.val("nope"))).fetchOne(0, Long.class)).as("an unregistered label").isNull();
        Long stamped = ctx.transactionResult(cfg -> CollectionIds.stampHistory(DSL.using(cfg), T, "shared"));
        assertThat(stamped).as("stampHistory").isEqualTo(LIVE_SHARED);
        Long required = ctx.transactionResult(cfg -> CollectionIds.require(DSL.using(cfg), T, "shared"));
        assertThat(required).as("require").isEqualTo(LIVE_SHARED);
        assertThat(CollectionRegistry.labelResolutionOrder()).isNotEmpty();
        assertThat(ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq("shared"))
            .orderBy(CollectionRegistry.labelResolutionOrder()).limit(1).fetchOne(0, Long.class)).isEqualTo(LIVE_SHARED);
        assertThat(ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq("shared"))
            .orderBy(dev.nexus.service.vectors.CollectionSelector.liveFirst(), CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1)
            .fetchOne(0, Long.class)).as("CollectionSelector.liveFirst: the vector engine's label order").isEqualTo(LIVE_SHARED);
        // the quarantine reads resolve the origin's label by the same idOf
        assertThat(QuarantineOrigin.countRowsOf(ctx, T, "shared")).isZero();
        assertThat(QuarantineOrigin.holdsRowsOf(ctx, T, "shared", Gate3.never())).isFalse();
        List<CollectionRow> locked = ctx.transactionResult(cfg -> CollectionDeleteFence.lockOriginAndSiblings(DSL.using(cfg), T, "shared", null, Gate3.never()));
        assertThat(locked)
            .extracting(CollectionRow::collectionId).as("the live row of the shared label is the origin that is locked").contains(LIVE_SHARED);
    }

    @Test
    void post5_collectionSelectorOf_resolvesALabelThroughNoSupersededByColumn_theLiveRowOverATombstoneThatSharesIt() {
        DSLContext ctx = post5();
        var sel = dev.nexus.service.vectors.CollectionSelector.of(() -> true, ctx, T, java.util.List.of("shared", "solo", "nope"));
        assertThat(sel.idOf("shared")).as("of(...): the live row of a label a tombstone shares").isEqualTo(LIVE_SHARED);
        assertThat(sel.idOf("solo")).as("of(...): no live row, the newest tombstone").isEqualTo(TOMB_SOLO);
        assertThat(sel.idOf("nope")).as("of(...): an unregistered label resolves to nothing").isNull();
        assertThat(sel.ids()).containsExactly(LIVE_SHARED, TOMB_SOLO);
        assertThat(dev.nexus.service.vectors.CollectionSelector.of(() -> true, ctx, T, "shared").idOf("shared"))
            .as("of(...) for one label").isEqualTo(LIVE_SHARED);
    }

    @Test
    void post5_theUriSegmentCensusGroupsByTheRegistrysLabelOfTheRowsId() {
        var rows = UriSegmentCensusReads.listQuery(post5(), T, 100).fetch();
        assertThat(rows).as("one group per document: the label comes from the registry row of the document's id").hasSize(2);
        assertThat(rows.map(r -> r.get(3, String.class))).containsExactlyInAnyOrder("shared", "other");
        assertThat(rows.map(r -> r.get(2, String.class))).containsExactlyInAnyOrder("seg-a", "seg-b");
    }

    // ── POST2 ────────────────────────────────────────────────────────────────────────────────────────────────────

    @Test
    void post2_theRegistryReadsAnswerByIdWhileSupersededByStaysAndTheLabelReservedProbeSkipsTheDroppedColumns() {
        DSLContext ctx = DSL.using(su2, SQLDialect.POSTGRES);
        seedPost2(ctx);
        var registry = new CollectionRegistry();
        CollectionRow gone = registry.resolveLabel(ctx, T, "gone");
        assertThat(gone.isSuperseded()).isTrue();
        assertThat(gone.supersededBy()).as("derived from superseded_by_id, not the text column").isEqualTo("kept");
        assertThat(registry.resolveLabel(ctx, T, "kept").isSuperseded()).isFalse();
        assertThat(QuarantineOrigin.isLiveRegistered(ctx, T, "kept")).isTrue();
        assertThat(QuarantineOrigin.isLiveRegistered(ctx, T, "gone")).isFalse();

        CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test", false);
        var present = LabelReserved.presentProbes(ctx).stream().map(LabelReserved.Probe::table).toList();
        assertThat(present).as("the chunk family's name columns are dropped on POST2: their probes are skipped; the other tables' stay")
            .doesNotContain("chunks", "chunk_orphaned_at").contains("document_aspects", "taxonomy_meta");
        assertThat(LabelReserved.isReserved(ctx, T, "kept", null))
            .as("the probe runs (it reads the latch row just written) over the tables that still have a name column, and finds no stale name").isFalse();
    }

    private static void seedPost2(DSLContext ctx) {
        // 201 "kept" is live; 202 "gone" is its tombstone. On POST2 the registry key is still (tenant_id, name): the labels differ.
        row(ctx, 201, "kept", "owner-e", null, true);
        var step = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, T).set(CATALOG_COLLECTIONS.NAME, "gone").set(CATALOG_COLLECTIONS.COLLECTION_ID, 202L)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "code").set(CATALOG_COLLECTIONS.OWNER_ID, "owner-f")
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "voyage-code-3").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.DISPLAY_NAME, "gone").set(CATALOG_COLLECTIONS.DIMENSION, 1024)
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
            .set(CATALOG_COLLECTIONS.CREATED_AT, OffsetDateTime.now(ZoneOffset.UTC))
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, 201L).set(CATALOG_COLLECTIONS.SUPERSEDED_AT, OffsetDateTime.now(ZoneOffset.UTC))
            .set(DSL.field(DSL.name("superseded_by"), String.class), "kept");
        step.execute();
    }
}
