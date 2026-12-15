// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.catchThrowable;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.jooq.binding.Vector;
import dev.nexus.service.db.LabelHeldByRetiredContentException;
import dev.nexus.service.db.TupleRepository;
import dev.nexus.service.reembed.TargetSelection;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5, ask {@code p41-label-reuse-scope} (Sam ruled option 3, T2 {@code nexus/sam-ruling-p41-label-reuse-scope-2026-12-06}; nexus-p2m1x.35): on the schema step 5 leaves a tombstone and a live row may
 * share a label, and twelve client sites send a retired row's label back (A8). So a label held by a RETIRED row that still has content (a chunk, a catalog document
 * or a topic under its id) is not given to a live row; a retired holder that has been emptied releases it.
 * <ul>
 *   <li>(a) a mint: the draw skips every label a row holds, so a committed retired holder is never drawn onto; the guard covers the window after the draw. The window is
 *       reached here by a trigger that makes the retired row appear while the mint's INSERT runs.</li>
 *   <li>(b) the upsert of a label only a tombstone holds, with every kind of content, with two retired holders of one label, and with a live row present.</li>
 *   <li>(c) a rename onto the label, through the repository's real rename path: refused by {@code CollectionRenameChecks} (the shared target checks and the delete's
 *       belt) and already so before the guard, so these tests pin it.</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5LabelReuseGuardIntegrationTest {

    private static final String TENANT = "step5-reuse";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostDropWriterEnv env;
    private CatalogRepository repo;
    private int seq;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(env.scope, () -> true, LatchedRename.guard());
        env.su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            return null;
        });
    }

    @AfterAll
    void stop() {
        if (env != null) env.close();
    }

    // -- fixtures ---------------------------------------------------------------------------------------------------------

    private String label(String tag) {
        return "knowledge__" + tag + (seq++) + "__" + MODEL + "__v1";
    }

    private static long idBase = 740_000L;

    private static synchronized long nextId() {
        return idBase++;
    }

    private static void row(DSLContext ctx, long id, String name, String owner, Long successor) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live");
        if (successor != null) insert.set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        insert.execute();
    }

    /** A retired row of {@code label}: no successor, so it names itself. Returns its id. */
    private long retired(String label, String owner) {
        long id = nextId();
        env.su(ctx -> {
            row(ctx, id, label, owner, id);
            return null;
        });
        return id;
    }

    private long live(String label, String owner) {
        long id = nextId();
        env.su(ctx -> {
            row(ctx, id, label, owner, null);
            return null;
        });
        return id;
    }

    private enum Content { CHUNK, MANIFEST, DOCUMENT, TOPIC }

    private void content(long id, Content kind) {
        switch (kind) {
            case CHUNK -> env.chunk(TENANT, id, String.format("%064x", id));
            case MANIFEST -> {
                // A manifest row under the retired id and nothing else. Its foreign key (fk_catalog_chunks_chunk) means a committed manifest row always has a chunk
                // beside it, so this state is built with the foreign key's triggers off (session_replication_role = replica, superuser): it pins that the guard
                // counts the manifest rows themselves, not only the chunks they imply.
                String doc = "1.2." + id;
                env.document(TENANT, doc);
                env.su(ctx -> {
                    ctx.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
                    try {
                        ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                            .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0)
                            .set(CATALOG_DOCUMENT_CHUNKS.CHASH, Chash.fromHex(String.format("%064x", id)).toBytes())
                            .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, id).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, MODEL).execute();
                    } finally {
                        ctx.set(DSL.name("session_replication_role"), DSL.inline("origin")).execute();
                    }
                    return null;
                });
            }
            case DOCUMENT -> env.su(ctx -> ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "1.1." + id)
                .set(CATALOG_DOCUMENTS.TITLE, "held by " + id).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, id).execute());
            case TOPIC -> env.su(ctx -> ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, TENANT).set(TOPICS.LABEL, "topic of " + id)
                .set(TOPICS.COLLECTION_ID, id).set(TOPICS.CREATED_AT, OffsetDateTime.now()).execute());
        }
    }

    private int contentRows(long id) {
        return env.su(ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(id)))
            + ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID.eq(id)))
            + ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(id)))
            + ctx.fetchCount(TOPICS, TOPICS.TENANT_ID.eq(TENANT).and(TOPICS.COLLECTION_ID.eq(id))));
    }

    private int rowsOfLabel(String label) {
        return env.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(label))));
    }

    private int liveRowsOfLabel(String label) {
        return env.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(label))
            .and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull())));
    }

    private Long liveIdOf(String label) {
        return env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(label)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull())
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private Long successorOf(long id) {
        return env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    private static Map<String, Object> attrs(String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    private static Map<String, Object> named(String label, String owner) {
        Map<String, Object> m = new HashMap<>(attrs(owner));
        m.put("name", label);
        return m;
    }

    // -- (a) a mint ---------------------------------------------------------------------------------------------------------

    /**
     * Makes a retired row of {@code label} appear while a mint's INSERT of the live row of that label runs: an AFTER INSERT trigger, owned by the superuser,
     * writes the tombstone (and, when asked, a catalog document under it) in the mint's own transaction. This is the window between the mint's draw and its end,
     * which a committed row cannot reach (the draw skips every label a row holds).
     */
    private void plantRetiredHolderOnInsertOf(String label, long retiredId, boolean withContent) {
        plantRetiredHolderOnInsertOf(label, retiredId, withContent, false);
    }

    /** As above; {@code ownerFromNew} gives the retired row the minted row's own owner, so the two share every attribute. */
    private void plantRetiredHolderOnInsertOf(String label, long retiredId, boolean withContent, boolean ownerFromNew) {
        try (Connection su = env.superuserConnection()) {
            PgContainerHelper.installRetiredHolderShadow(su, label, retiredId, withContent, ownerFromNew);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private void unplant() {
        try (Connection su = env.superuserConnection()) {
            PgContainerHelper.removeRetiredHolderShadow(su);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    @Test
    void aMint_whoseDrawnLabelAnotherRetiredRowWithContentComesToBear_isRefusedByName_andWritesNothing() {
        long next = env.su(CollectionMintSupport::nextSequenceValue);
        String label = "c" + next;
        long retiredId = -next - 3;
        plantRetiredHolderOnInsertOf(label, retiredId, true);
        try {
            assertThatThrownBy(() -> repo.mintCollection(TENANT, attrs("a1-mint"), true))
                .isInstanceOf(LabelHeldByRetiredContentException.class)
                .hasMessageContaining(label)
                .satisfies(e -> {
                    var refused = (LabelHeldByRetiredContentException) e;
                    assertThat(refused.label()).isEqualTo(label);
                    assertThat(refused.retiredCollectionIds()).containsExactly(retiredId);
                    assertThat(refused.contentTable()).isEqualTo("catalog_documents");
                });
        } finally {
            unplant();
        }
        assertThat(rowsOfLabel(label)).as("the mint's transaction rolled back: neither the live row nor the retired one the trigger wrote").isZero();
        assertThat(contentRows(retiredId)).isZero();
    }

    @Test
    void aMint_whoseDrawnLabelAnotherRetiredRowWithNoContentComesToBear_succeeds() {
        long next = env.su(CollectionMintSupport::nextSequenceValue);
        String label = "c" + next;
        long retiredId = -next - 3;
        plantRetiredHolderOnInsertOf(label, retiredId, false);
        Map<String, Object> minted;
        try {
            minted = repo.mintCollection(TENANT, attrs("a2-mint"), true);
        } finally {
            unplant();
        }
        assertThat(minted.get("name")).isEqualTo(label);
        assertThat(rowsOfLabel(label)).as("the emptied retired row and the new live row").isEqualTo(2);
        assertThat(liveRowsOfLabel(label)).isEqualTo(1);
    }

    @Test
    void aMint_neverDrawsALabelACommittedRetiredRowWithContentBears_itSkipsToTheNextId() {
        long next = env.su(CollectionMintSupport::nextSequenceValue);
        String taken = "c" + next;
        long retiredId = retired(taken, "a3-old");
        content(retiredId, Content.CHUNK);
        Map<String, Object> minted = repo.mintCollection(TENANT, attrs("a3-mint"), true);
        assertThat(minted.get("name")).as("the label a retired row bears is skipped, whatever it holds").isNotEqualTo(taken).isEqualTo("c" + (next + 1));
        assertThat(rowsOfLabel(taken)).as("the retired row alone holds it").isEqualTo(1);
        assertThat(contentRows(retiredId)).isEqualTo(1);
    }

    // -- (b) the upsert of a label only a tombstone holds ---------------------------------------------------------------------

    private void upsertOfALabelARetiredRowWithContentBears_isRefused(Content kind, String tag) {
        String label = label(tag);
        long retiredId = retired(label, tag + "-old");
        content(retiredId, kind);
        int rowsBefore = rowsOfLabel(label);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, tag + "-new"), true))
            .isInstanceOf(LabelHeldByRetiredContentException.class)
            .hasMessageContaining(label)
            .satisfies(e -> {
                var refused = (LabelHeldByRetiredContentException) e;
                assertThat(refused.retiredCollectionIds()).containsExactly(retiredId);
                assertThat(refused.contentTable()).isEqualTo(switch (kind) {
                    case CHUNK -> "chunks";
                    case MANIFEST -> "catalog_document_chunks";
                    case DOCUMENT -> "catalog_documents";
                    case TOPIC -> "topics";
                });
            });

        assertThat(rowsOfLabel(label)).as("no row was written").isEqualTo(rowsBefore);
        assertThat(liveRowsOfLabel(label)).as("the label still resolves to no live row").isZero();
        assertThat(contentRows(retiredId)).as("the retired holder's content is untouched").isEqualTo(1);
    }

    @Test
    void anUpsertOfALabelARetiredRowWithChunksBears_isRefusedByName() {
        upsertOfALabelARetiredRowWithContentBears_isRefused(Content.CHUNK, "b1");
    }

    @Test
    void anUpsertOfALabelARetiredRowWhoseOnlyContentIsManifestRowsBears_isRefusedByName() {
        upsertOfALabelARetiredRowWithContentBears_isRefused(Content.MANIFEST, "b7");
    }

    @Test
    void anUpsertOfALabelARetiredRowWithDocumentsBears_isRefusedByName() {
        upsertOfALabelARetiredRowWithContentBears_isRefused(Content.DOCUMENT, "b2");
    }

    @Test
    void anUpsertOfALabelARetiredRowWithTopicsBears_isRefusedByName() {
        upsertOfALabelARetiredRowWithContentBears_isRefused(Content.TOPIC, "b3");
    }

    /**
     * The reaper's expiry (and move) holds every registry row of its labels FOR KEY SHARE for the length of the call ({@code ReaperRepository#holdTheRows},
     * {@code #holdForTheMove}), tombstones included, and the SQL function then resolves the label live-first. A first live registration of a label only a tombstone
     * holds cannot slip between the hold and the function's read: its guard takes the retired rows FOR UPDATE ({@code LabelReuseGuard.heldBy}) before its
     * transaction can commit, and that waits for the hold. A hand session stands in for the reaper's hold on the tombstone's row.
     */
    @Test
    void aRegistrationOfATombstoneOnlyLabelCannotCommitWhileAReaperHoldsTheTombstonesRow() throws Exception {
        String label = label("b4h");
        long retiredId = retired(label, "b4h-old");
        var pool = java.util.concurrent.Executors.newSingleThreadExecutor();
        try (Connection hold = env.superuserConnection()) {
            hold.setAutoCommit(false);
            DSL.using(hold, org.jooq.SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(retiredId)).forKeyShare().fetch();
            var registration = pool.submit(() -> repo.upsertCollection(TENANT, named(label, "b4h-new"), true));
            boolean waited = false;
            for (int i = 0; i < 150 && !waited && !registration.isDone(); i++) {
                try (Connection probe = env.superuserConnection()) {
                    waited = DSL.using(probe, org.jooq.SQLDialect.POSTGRES).fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                        .where(DSL.field(DSL.name("wait_event_type"), String.class).eq("Lock"))
                        .and(DSL.field(DSL.name("state"), String.class).eq("active"))
                        .and(DSL.field(DSL.name("query"), String.class).likeIgnoreCase("%catalog_collections%")));   // the tail (FOR UPDATE) is past pg_stat_activity's 1024-byte query text
                }
                if (!waited) Thread.sleep(100);
            }
            String activity;
            try (Connection probe = env.superuserConnection()) {
                var f = DSL.field(DSL.name("state"), String.class);
                activity = DSL.using(probe, org.jooq.SQLDialect.POSTGRES)
                    .select(DSL.field(DSL.name("wait_event_type"), String.class), DSL.field(DSL.name("wait_event"), String.class), f,
                        DSL.field(DSL.name("query"), String.class))
                    .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity"))).where(f.ne("idle")).fetch().formatCSV();
            }
            String why = registration.isDone() ? "the registration finished without waiting: " + java.util.concurrent.CompletableFuture.supplyAsync(() -> {
                try { registration.get(); return "ok"; } catch (Exception e) { return String.valueOf(e); }
            }).get() : "it did not finish; activity: " + activity;
            assertThat(waited).as("the registration's guard waits on the tombstone's row, FOR UPDATE against the reaper's FOR KEY SHARE (%s)", why).isTrue();
            assertThat(registration.isDone()).as("and has not committed").isFalse();
            assertThat(liveRowsOfLabel(label)).as("no live row of the label is visible while the hold stands").isZero();
            hold.rollback();
            registration.get(60, java.util.concurrent.TimeUnit.SECONDS);
        } finally {
            pool.shutdownNow();
        }
        assertThat(liveRowsOfLabel(label)).as("the hold ended, the emptied tombstone released the label").isEqualTo(1);
    }

    /**
     * The plan's residual "nx-note:// source_uri across a label reuse" (design [53192], row 'others'; nexus-p2m1x.35). A note's identity is {@code nx-note://<label>/<title>}
     * and the label is how a reader reaches its collection, so a live row that took over a retired holder's label would make that note's URI name the new collection.
     * {@code LabelReuseGuard.heldBy} refuses the registration while the retired holder still has a catalog document under its id, and a note is one. The note is
     * registered and deleted through the repository's own paths ({@code registerDocument}, {@code deleteDocument}, {@code purgeTrash}); the holder is retired by hand.
     * Once the note is purged the label is free, and the same note registered again is a new document under the new holder.
     *
     * <p>{@code document_aspects} and {@code document_highlights} carry {@code nx-note://} URIs too, but are outside {@code LabelReuseGuard.CONTENT} by Sam's
     * ruling (T2 54797), so this test does not cover them.
     */
    @Test
    void aNoteWhoseNxNoteUriNamesALabelARetiredRowHolds_isNotHandedToANewHolderOfTheLabel_theRegistrationIsRefusedWhileTheNoteStands() {
        String label = label("b8");
        long retiredId = live(label, "b8-old");
        String uri = "nx-note://" + label + "/a note that outlives the label's first holder";
        Map<String, Object> note = Map.of("title", "a note", "content_type", "knowledge", "source_uri", uri, "physical_collection", label);
        String first = repo.registerDocument(TENANT, "1.8801", note);
        assertThat(documentCollectionId(first)).as("non-vacuity: the note was registered under the holder, by the real path").isEqualTo(retiredId);
        env.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, retiredId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(retiredId)).execute());
        assertThat(successorOf(retiredId)).as("non-vacuity: the holder is retired").isEqualTo(retiredId);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "b8-new"), true))
            .isInstanceOf(LabelHeldByRetiredContentException.class)
            .hasMessageContaining(label)
            .satisfies(e -> {
                var refused = (LabelHeldByRetiredContentException) e;
                assertThat(refused.retiredCollectionIds()).containsExactly(retiredId);
                assertThat(refused.contentTable()).as("the note is the content that holds the label").isEqualTo("catalog_documents");
            });
        assertThat(liveRowsOfLabel(label)).as("the note's URI resolves to no live collection").isZero();

        // the holder is emptied by the repository's own delete and trash purge, the label is registered again, and the same note goes in under the new holder
        assertThat(repo.deleteDocument(TENANT, first)).isEqualTo(1);
        assertThat(repo.purgeTrash(TENANT, 0).get("documents_purged")).as("the trash purge removed the note").isEqualTo(1L);
        assertThat(documentsUnder(retiredId)).as("no catalog document names the retired id").isZero();
        repo.upsertCollection(TENANT, named(label, "b8-new"), true);
        Long newId = liveIdOf(label);
        assertThat(newId).as("the label went to a new live row").isNotNull().isNotEqualTo(retiredId);

        String second = repo.registerDocument(TENANT, "1.8801", note);
        assertThat(second).as("the same note is a new document, not the old one").isNotEqualTo(first);
        assertThat(documentCollectionId(second)).as("under the new holder").isEqualTo(newId);
        assertThat(documentsUnder(retiredId)).as("and no catalog document names the retired id").isZero();
    }

    private Long documentCollectionId(String tumbler) {
        return env.su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID));
    }

    private int documentsUnder(long collectionId) {
        return env.su(ctx -> ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID.eq(collectionId))));
    }

    @Test
    void anUpsertOfALabelARetiredRowEmptiedBears_isANewLiveRow_andTheTombstoneIsUntouched() {
        String label = label("b4");
        long retiredId = retired(label, "b4-old");

        repo.upsertCollection(TENANT, named(label, "b4-new"), true);

        assertThat(rowsOfLabel(label)).as("the tombstone and the new live row").isEqualTo(2);
        assertThat(liveRowsOfLabel(label)).isEqualTo(1);
        assertThat(successorOf(retiredId)).as("the tombstone is as it was").isEqualTo(retiredId);
    }

    @Test
    void anUpsertOfALabelTwoRetiredRowsBear_isRefusedWhenTheOlderHoldsContentAndTheNewestIsEmpty() {
        String label = label("b5");
        long older = retired(label, "b5-old-1");
        long newest = retired(label, "b5-old-2");
        content(older, Content.CHUNK);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "b5-new"), true))
            .isInstanceOf(LabelHeldByRetiredContentException.class)
            .satisfies(e -> assertThat(((LabelHeldByRetiredContentException) e).retiredCollectionIds()).containsExactly(older, newest));
        assertThat(liveRowsOfLabel(label)).isZero();
        assertThat(contentRows(older)).isEqualTo(1);
    }

    @Test
    void anUpsertOfALabelALiveRowBears_reRegistersIt_whateverATombstoneOfTheLabelHolds() {
        String label = label("b6");
        long retiredId = retired(label, "b6-old");
        content(retiredId, Content.CHUNK);
        long liveId = live(label, "b6-live");

        repo.upsertCollection(TENANT, named(label, "b6-live"), true);

        assertThat(liveRowsOfLabel(label)).as("the live row stays the one live holder").isEqualTo(1);
        assertThat(liveIdOf(label)).isEqualTo(liveId);
        assertThat(contentRows(retiredId)).isEqualTo(1);
    }

    // -- (c) a rename onto the label ------------------------------------------------------------------------------------------

    @Test
    void aRenameOntoALabelARetiredRowWithContentBears_isRefused_andChangesNothing() {
        String target = label("c1-target");
        String source = label("c1-source");
        long retiredId = retired(target, "c1-old");
        content(retiredId, Content.CHUNK);
        long sourceId = live(source, "c1-src");

        assertThatThrownBy(() -> repo.renameCollection(TENANT, source, target))
            .isInstanceOf(CatalogRepository.CollectionMergeRefused.class).hasMessageContaining(target).hasMessageContaining("retired");

        assertThat(rowsOfLabel(target)).as("the retired holder alone").isEqualTo(1);
        assertThat(rowsOfLabel(source)).as("the source keeps its label").isEqualTo(1);
        assertThat(liveRowsOfLabel(target)).isZero();
        assertThat(contentRows(retiredId)).isEqualTo(1);
        assertThat(sourceId).isPositive();
    }

    @Test
    void aRenameOntoALabelARetiredRowEmptiedBears_succeeds() {
        String target = label("c2-target");
        String source = label("c2-source");
        retired(target, "c2-old");
        long sourceId = live(source, "c2-src");

        repo.renameCollection(TENANT, source, target);

        assertThat(liveIdOf(target)).as("the renamed collection now holds the label").isEqualTo(sourceId);
        assertThat(rowsOfLabel(source)).isZero();
    }

    @Test
    void aRenameOntoALabelTwoRetiredRowsBear_isRefusedWhenTheOlderHoldsContentAndTheNewestIsEmpty() {
        String target = label("c3-target");
        String source = label("c3-source");
        long older = retired(target, "c3-old-1");
        retired(target, "c3-old-2");
        content(older, Content.DOCUMENT);
        live(source, "c3-src");

        assertThatThrownBy(() -> repo.renameCollection(TENANT, source, target))
            .isInstanceOf(CatalogRepository.CollectionMergeRefused.class);

        assertThat(rowsOfLabel(target)).as("both retired rows are still there").isEqualTo(2);
        assertThat(rowsOfLabel(source)).isEqualTo(1);
        assertThat(contentRows(older)).isEqualTo(1);
    }

    // -- (d) a collection import (restore-ids) ------------------------------------------------------------------------------------

    private static Map<String, Object> importRow(String label, String owner, String supersededBy) {
        Map<String, Object> m = named(label, owner);
        m.put("superseded_by", supersededBy);
        return m;
    }

    /**
     * The shared-label round trip of restore-ids: a file that carries a tombstone and a live row of one label is a consistent snapshot of the source, and imports
     * whole. The guard judges only retired rows already in the TARGET store; a re-sent file is skipped by state, so content that has since landed under the imported
     * tombstone does not make the file's live row a refusal.
     */
    @Test
    void aFileWithATombstoneAndALiveRowOfOneLabelStillImports_andIsSkippedWhenSentAgainOverContent() {
        String x = label("d1-x");
        String y = label("d1-y");
        var first = repo.importCollectionsBatchReport(TENANT, java.util.List.of(importRow(x, "d1-o", y), importRow(x, "d1-o", ""), importRow(y, "d1-p", "")));
        assertThat(first.refused()).as("nothing is refused").isEmpty();
        assertThat(rowsOfLabel(x)).as("a tombstone and a live row of the label").isEqualTo(2);
        assertThat(liveRowsOfLabel(x)).isEqualTo(1);

        long tombstoneId = env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.NAME.eq(x)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull()).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        content(tombstoneId, Content.CHUNK);

        var again = repo.importCollectionsBatchReport(TENANT, java.util.List.of(importRow(x, "d1-o", y), importRow(x, "d1-o", "")));
        assertThat(again.refused()).as("both states exist already: skipped, not refused").isEmpty();
        assertThat(rowsOfLabel(x)).isEqualTo(2);
        assertThat(contentRows(tombstoneId)).isEqualTo(1);
    }

    /** A target-resident retired holder with content refuses the LIVE row of its label, by name and state, and the rest of the batch imports. */
    @Test
    void aBatchImportOfALiveRowOntoALabelATargetResidentRetiredRowWithContentBears_isRefusedAsAReportRow() {
        String x = label("d2-x");
        String z = label("d2-z");
        long retiredId = retired(x, "d2-old");
        content(retiredId, Content.CHUNK);

        var result = repo.importCollectionsBatchReport(TENANT, java.util.List.of(importRow(x, "d2-o", ""), importRow(z, "d2-p", "")));

        assertThat(result.refused()).singleElement().satisfies(r -> {
            assertThat(r.name()).isEqualTo(x);
            assertThat(r.rule()).isEqualTo(LabelHeldByRetiredContentException.REASON);
            assertThat(r.reason()).contains(x);
        });
        assertThat(result.imported()).as("the other row of the batch imports").isEqualTo(1);
        assertThat(liveRowsOfLabel(x)).as("no live holder of the retired label").isZero();
        assertThat(rowsOfLabel(z)).isEqualTo(1);
        assertThat(contentRows(retiredId)).isEqualTo(1);
    }

    @Test
    void theSingleImportOfALiveRowOntoALabelATargetResidentRetiredRowWithContentBears_isRefusedByName() {
        String x = label("d3-x");
        long retiredId = retired(x, "d3-old");
        content(retiredId, Content.MANIFEST);

        assertThatThrownBy(() -> repo.importCollection(TENANT, importRow(x, "d3-o", "")))
            .isInstanceOf(LabelHeldByRetiredContentException.class).hasMessageContaining(x);

        assertThat(liveRowsOfLabel(x)).isZero();
        assertThat(rowsOfLabel(x)).isEqualTo(1);
    }

    /**
     * A tombstone sent for a label a retired row with content already bears is SKIPPED (its (label, state) is held), so it never reaches the guard and the retired
     * row stays as it was; the guard therefore has no tombstone case to judge. An emptied retired holder releases the label to a live import.
     */
    @Test
    void aTombstoneSentForALabelARetiredRowWithContentBears_isSkippedNotRefused_andAnEmptiedHolderReleasesTheLabel() {
        String x = label("d4-x");
        String y = label("d4-y");
        long retiredId = retired(x, "d4-old");
        content(retiredId, Content.TOPIC);
        live(y, "d4-y");

        var tombstone = repo.importCollectionsBatchReport(TENANT, java.util.List.of(importRow(x, "d4-t", y)));
        assertThat(tombstone.refused()).as("skipped by state, not refused").isEmpty();
        assertThat(rowsOfLabel(x)).as("the retired holder alone").isEqualTo(1);
        assertThat(contentRows(retiredId)).isEqualTo(1);

        String emptied = label("d4-emptied");
        retired(emptied, "d4-e");
        repo.importCollection(TENANT, importRow(emptied, "d4-o", ""));
        assertThat(liveRowsOfLabel(emptied)).as("an emptied retired holder releases the label").isEqualTo(1);
    }

    // -- (e) the upsert, checked after its INSERT; a tombstone registration is exempt -----------------------------------------------

    /**
     * Retires the live row {@code liveId} of the label and puts a catalog document under it, in the transaction of an INSERT of a new live row of that label
     * (a BEFORE INSERT trigger owned by the superuser): the window between an upsert's read of the registry, which found the live row, and its INSERT.
     */
    private void plantRetireWithContentBeforeInsertOf(String label, long liveId) {
        plantRetireBeforeInsertOf(label, liveId, true);
    }

    private void plantRetireBeforeInsertOf(String label, long liveId, boolean withDocument) {
        try (Connection su = env.superuserConnection()) {
            PgContainerHelper.installRetireBeforeInsert(su, label, liveId, withDocument);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private void unplantRetire() {
        try (Connection su = env.superuserConnection()) {
            PgContainerHelper.removeRetireBeforeInsert(su);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    @Test
    void anUpsertWhoseLiveHolderIsRetiredWithContentBetweenItsReadAndItsInsert_isRefused_andWritesNothing() {
        String label = label("e1");
        long liveId = live(label, "e1-live");
        plantRetireWithContentBeforeInsertOf(label, liveId);
        try {
            assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "e1-new"), true))
                .isInstanceOf(LabelHeldByRetiredContentException.class)
                .hasMessageContaining(label)
                .satisfies(e -> assertThat(((LabelHeldByRetiredContentException) e).retiredCollectionIds()).containsExactly(liveId));
        } finally {
            unplantRetire();
        }
        assertThat(rowsOfLabel(label)).as("the transaction rolled back: the row the upsert read is still the one row").isEqualTo(1);
        assertThat(liveRowsOfLabel(label)).as("and it is still live").isEqualTo(1);
        assertThat(contentRows(liveId)).as("the document the trigger wrote went with it").isZero();
    }

    // -- (f1) the row-derived sibling arm survives the registering row ----------------------------------------------------------

    /**
     * A quarantine collection NOT named {@code quarantine-<label>}, with the attributes of a registration of {@code owner} (its owner, the model and version, and the
     * {@code quarantine-} content type), holding one untagged chunk: it is the retired row's only by the row-derived sibling arm of {@link QuarantineOrigin}, which a
     * live row of the same attributes suppresses. The row the registering INSERT just wrote is exactly such a row.
     */
    private long untaggedSiblingByAttributes(String owner) {
        long q = nextId();
        env.su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, q).set(CATALOG_COLLECTIONS.NAME, "quarantine-sibling-" + q)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "quarantine-knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "quarantine").execute();
            ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, Chash.fromHex(String.format("%064x", q)).toBytes())
                .set(CHUNKS.EMBEDDING_MODEL, MODEL).set(CHUNKS.COLLECTION_ID, q).set(CHUNKS.CHUNK_TEXT, "sibling " + q)
                .set(CHUNKS.METADATA, JSONB.jsonb("{}")).set(CHUNKS.EMBEDDING_768, Vector.of(new float[768])).execute();
            return null;
        });
        return q;
    }

    @Test
    void aMintWhoseRetiredHolderOnlyHasUntaggedRowsInARowDerivedQuarantineSibling_isRefused_thoughTheMintedRowSharesTheirAttributes() {
        long next = env.su(CollectionMintSupport::nextSequenceValue);
        String label = "c" + next;
        long retiredId = -next - 3;
        Map<String, Object> request = attrs("f1-mint");
        untaggedSiblingByAttributes("f1-mint");
        plantRetiredHolderOnInsertOf(label, retiredId, false, true);
        try {
            assertThatThrownBy(() -> repo.mintCollection(TENANT, request, true))
                .isInstanceOf(LabelHeldByRetiredContentException.class)
                .satisfies(e -> {
                    var refused = (LabelHeldByRetiredContentException) e;
                    assertThat(refused.retiredCollectionIds()).containsExactly(retiredId);
                    assertThat(refused.contentTable()).isEqualTo("quarantine");
                });
        } finally {
            unplant();
        }
        assertThat(rowsOfLabel(label)).as("the mint's transaction rolled back").isZero();
    }

    @Test
    void anUpsertWhoseLiveHolderIsRetiredBetweenItsReadAndItsInsert_isRefusedForUntaggedRowsInARowDerivedQuarantineSibling() {
        String label = label("f1");
        long liveId = live(label, "f1-up");
        untaggedSiblingByAttributes("f1-up");
        plantRetireBeforeInsertOf(label, liveId, false);
        try {
            assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "f1-up"), true))
                .isInstanceOf(LabelHeldByRetiredContentException.class)
                .satisfies(e -> {
                    var refused = (LabelHeldByRetiredContentException) e;
                    assertThat(refused.retiredCollectionIds()).containsExactly(liveId);
                    assertThat(refused.contentTable()).isEqualTo("quarantine");
                });
        } finally {
            unplantRetire();
        }
        assertThat(rowsOfLabel(label)).as("rolled back: the row the upsert read is still the one row").isEqualTo(1);
        assertThat(liveRowsOfLabel(label)).isEqualTo(1);
    }

    private static Map<String, Object> tombstoneRequest(String label, String owner, String successor) {
        Map<String, Object> m = named(label, owner);
        m.put("superseded_by", successor);
        return m;
    }

    /** An upsert that registers a TOMBSTONE (an ETL or migration registration naming a successor) makes no live row, so the guard does not judge it. */
    @Test
    void anUpsertThatRegistersATombstoneOntoALabelARetiredRowWithContentBears_isNotRefused() {
        String x = label("e2-x");
        String y = label("e2-y");
        long retiredId = retired(x, "e2-old");
        content(retiredId, Content.CHUNK);
        live(y, "e2-y");

        repo.upsertCollection(TENANT, tombstoneRequest(x, "e2-new", y));

        assertThat(liveRowsOfLabel(x)).as("the label is still held by no live row").isZero();
        assertThat(rowsOfLabel(x)).as("the new tombstone beside the old one").isEqualTo(2);
        assertThat(contentRows(retiredId)).as("the old tombstone's content is untouched").isEqualTo(1);
    }

    /**
     * {@code chunks} is one partitioned table (a partition per embedding model); the guard reads the parent, so a chunk in ANY model's partition counts. The retired row
     * here is a 384-wide one, in the partition the other tests' 768-wide rows are not in.
     */
    @Test
    void anUpsertOntoALabelARetiredRowWithOnlyAChunkInAnotherModelsPartitionBears_isRefused() {
        String mini = "minilm-l6-v2-384";
        String label = "knowledge__j1" + (seq++) + "__" + mini + "__v1";
        long id = nextId();
        env.su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, label)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "j1-old")
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, mini).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id).execute();
            ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, Chash.fromHex(String.format("%064x", id)).toBytes())
                .set(CHUNKS.EMBEDDING_MODEL, mini).set(CHUNKS.COLLECTION_ID, id).set(CHUNKS.CHUNK_TEXT, "seed 384")
                .set(CHUNKS.EMBEDDING_384, Vector.of(new float[384])).execute();
            return null;
        });
        Map<String, Object> request = named(label, "j1-new");
        request.put("embedding_model", mini);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, request, true))
            .isInstanceOf(LabelHeldByRetiredContentException.class)
            .satisfies(e -> assertThat(((LabelHeldByRetiredContentException) e).contentTable()).isEqualTo("chunks"));
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    // -- (g) a queued aspect task naming the label is content (linda, via marlowe) -----------------------------------------------

    private TupleRepository tuples() {
        return new TupleRepository(env.scope, TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L));
    }

    private void queueTaskNaming(String label, String doc) {
        tuples().out(TENANT, "aspects", Map.of("queue", "aspects"), Map.of(),
            "{\"collection\":\"" + label + "\",\"source_path\":\"p/" + doc + ".md\",\"doc_id\":\"" + doc + "\",\"content_hash\":\"h-" + doc + "\"}", doc, null);
    }

    private void drainTasks() {
        env.su(ctx -> ctx.deleteFrom(org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("nexus", "tuples")))
            .where(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("tenant_id")).eq(TENANT))
            .and(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("subspace")).eq("aspects")).execute());
    }

    @Test
    void anUpsertOntoALabelAnEmptiedRetiredRowBears_isRefusedWhileAnAspectTaskNamesTheLabel_andSucceedsOnceItIsDrained() {
        String label = label("g1");
        long retiredId = retired(label, "g1-old");
        queueTaskNaming(label, "g1.1");
        try {
            assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "g1-new"), true))
                .isInstanceOf(LabelHeldByRetiredContentException.class)
                .satisfies(e -> {
                    var refused = (LabelHeldByRetiredContentException) e;
                    assertThat(refused.retiredCollectionIds()).containsExactly(retiredId);
                    assertThat(refused.contentTable()).isEqualTo("aspect_tasks");
                });
            assertThat(liveRowsOfLabel(label)).isZero();
        } finally {
            drainTasks();
        }
        repo.upsertCollection(TENANT, named(label, "g1-new"), true);
        assertThat(liveRowsOfLabel(label)).as("the task is gone: the label is reusable").isEqualTo(1);
    }

    @Test
    void aMint_whoseDrawnLabelAnEmptiedRetiredRowComesToBear_isRefusedWhileAnAspectTaskNamesTheLabel() {
        long next = env.su(CollectionMintSupport::nextSequenceValue);
        String label = "c" + next;
        long retiredId = -next - 3;
        plantRetiredHolderOnInsertOf(label, retiredId, false);
        queueTaskNaming(label, "g2.1");
        try {
            assertThatThrownBy(() -> repo.mintCollection(TENANT, attrs("g2-mint"), true))
                .isInstanceOf(LabelHeldByRetiredContentException.class)
                .satisfies(e -> assertThat(((LabelHeldByRetiredContentException) e).contentTable()).isEqualTo("aspect_tasks"));
        } finally {
            unplant();
            drainTasks();
        }
        assertThat(rowsOfLabel(label)).as("the mint rolled back").isZero();
    }

    // -- (g2) quarantined rows of the retired holder are content (linda's A5 review) ------------------------------------------------

    /** A quarantine collection {@code quarantine-<label>} (the reaper's sibling of the origin) holding one chunk with {@code metadata}; returns the collection's id. */
    private long quarantineChunk(String label, String metadataJson) {
        long q = nextId();
        env.su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, q).set(CATALOG_COLLECTIONS.NAME, "quarantine-" + label)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "quarantine-knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "quarantine-owner-" + q)
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "quarantine").execute();
            ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, Chash.fromHex(String.format("%064x", q)).toBytes())
                .set(CHUNKS.EMBEDDING_MODEL, MODEL).set(CHUNKS.COLLECTION_ID, q).set(CHUNKS.CHUNK_TEXT, "quarantined " + q)
                .set(CHUNKS.METADATA, JSONB.jsonb(metadataJson)).set(CHUNKS.EMBEDDING_768, Vector.of(new float[768])).execute();
            return null;
        });
        return q;
    }

    private void emptyQuarantine(long q) {
        env.su(ctx -> ctx.deleteFrom(CHUNKS).where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(q)).execute());
    }

    private void upsertRefusedForQuarantine(String label, long retiredId) {
        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "g3-new"), true))
            .isInstanceOf(LabelHeldByRetiredContentException.class)
            .satisfies(e -> {
                var refused = (LabelHeldByRetiredContentException) e;
                assertThat(refused.retiredCollectionIds()).containsExactly(retiredId);
                assertThat(refused.contentTable()).isEqualTo("quarantine");
            });
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    @Test
    void anUpsertOntoALabelWhoseOnlyContentIsQuarantinedRowsTaggedWithTheRetiredId_isRefused_andSucceedsOnceTheQuarantineIsEmptied() {
        String label = label("g3");
        long retiredId = retired(label, "g3-old");
        long q = quarantineChunk(label, "{\"origin_collection\":\"" + label + "\",\"origin_collection_id\":\"" + retiredId + "\"}");
        assertThat(contentRows(retiredId)).as("seed: the retired row holds nothing else").isZero();

        upsertRefusedForQuarantine(label, retiredId);

        emptyQuarantine(q);
        repo.upsertCollection(TENANT, named(label, "g3-new"), true);
        assertThat(liveRowsOfLabel(label)).as("the quarantine is empty: the label is reusable").isEqualTo(1);
    }

    @Test
    void anUpsertOntoALabelWhoseOnlyContentIsUntaggedRowsInItsQuarantineSibling_isRefused_andSucceedsOnceTheyAreGone() {
        String label = label("g4");
        long retiredId = retired(label, "g4-old");
        long q = quarantineChunk(label, "{}");

        upsertRefusedForQuarantine(label, retiredId);

        emptyQuarantine(q);
        repo.upsertCollection(TENANT, named(label, "g4-new"), true);
        assertThat(liveRowsOfLabel(label)).isEqualTo(1);
    }

    @Test
    void quarantinedRowsTaggedWithAnotherOriginsId_areNotTheRetiredHoldersContent() {
        String label = label("g5");
        retired(label, "g5-old");
        quarantineChunk(label, "{\"origin_collection\":\"" + label + "\",\"origin_collection_id\":\"999999991\"}");

        repo.upsertCollection(TENANT, named(label, "g5-new"), true);

        assertThat(liveRowsOfLabel(label)).as("a row tagged for another origin is that origin's, never this holder's").isEqualTo(1);
    }

    // -- (h) another tenant's retired row is not this tenant's holder ------------------------------------------------------------

    @Test
    void anotherTenantsRetiredRowWithContentUnderTheSameIdAndLabel_doesNotRefuseThisTenantsReuse() {
        String other = "step5-reuse-other";
        env.su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, other);
            return null;
        });
        String label = label("h1");
        long id = retired(label, "h1-old");   // this tenant's retired row, empty
        env.su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, other).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, label)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "h1-other")
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id).execute();
            return null;
        });
        env.chunk(other, id, String.format("%064x", id));
        int otherChunks = env.su(ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(other).and(CHUNKS.COLLECTION_ID.eq(id))));
        assertThat(otherChunks).as("seed: the other tenant's row holds content").isEqualTo(1);

        repo.upsertCollection(TENANT, named(label, "h1-new"), true);

        assertThat(liveRowsOfLabel(label)).as("this tenant's reuse is not refused by another tenant's content").isEqualTo(1);
    }

    // -- (i) the re-embed revive after step 5 ------------------------------------------------------------------------------------

    /**
     * ReembedHandler starts a re-embed whose target is a retired row naming the job's source (A to B, then B back to A) with the one call
     * {@code catalog.upsertCollection(tenant, {name, content_type, owner_id})}. After step 5 that call cannot clear a supersession: it registers a new live
     * row of the label, so the guard decides it. The route answers a refusal through HttpUtil.sendTypedDbError, a 409 {@code label_held_by_retired_content}.
     */
    /** The request ReembedHandler sends for a revive: the real builder, over the retired row as the registry reads it. */
    private Map<String, Object> reviveRequest(String name, String owner) {
        return TargetSelection.reviveRequest(repo.getCollection(TENANT, name), "knowledge", owner);
    }

    @Test
    void theReembedReviveOfASourceRetiredByAKeptSourceJob_isRefusedByTheGuard() {
        String a = label("i1-a");
        String b = label("i1-b");
        long aId = retired(a, "i1-a");   // A to B finished with --keep-source: A is retired and still holds its chunks
        content(aId, Content.CHUNK);
        long bId = live(b, "i1-b");
        env.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, bId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(aId)).execute());

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, reviveRequest(a, "i1-a")))
            .isInstanceOf(LabelHeldByRetiredContentException.class).hasMessageContaining(a);
        assertThat(liveRowsOfLabel(a)).as("A is still retired").isZero();
        assertThat(contentRows(aId)).isEqualTo(1);
    }

    /**
     * The revive of a source A retired by A to B and emptied (no keep_source). After step 5 the upsert of a label only a tombstone holds registers a NEW live row,
     * which needs the model and version: the request carries the retired row's own, so the revive succeeds. The tombstone still names B (it is not the row cleared).
     */
    @Test
    void theReembedReviveOfAnEmptiedSource_registersANewLiveRowOfTheRecordedModel() {
        String a = label("i2-a");
        String b = label("i2-b");
        long aId = retired(a, "i2-a");   // A to B finished and emptied A
        long bId = live(b, "i2-b");
        env.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, bId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(aId)).execute());

        repo.upsertCollection(TENANT, reviveRequest(a, "i2-a"));

        assertThat(liveRowsOfLabel(a)).as("A is live again").isEqualTo(1);
        assertThat(repo.getCollection(TENANT, a)).containsEntry("embedding_model", MODEL).containsEntry("model_version", "v1");
        assertThat(successorOf(aId)).as("the emptied tombstone still names B").isEqualTo(bId);
    }
}
