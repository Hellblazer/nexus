// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionTupleIndexProbe;
import dev.nexus.service.db.LiveLabelIndexProbe;
import dev.nexus.service.db.MintedLabel;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): the registry's writers on the schema step 5 leaves (POST5: the key is {@code (tenant_id, collection_id)}, the text column
 * {@code superseded_by} and the name-model UNIQUE are gone, a tombstone and a live row may share tenant, label and model (D17)), over the service role.
 * <ul>
 *   <li>A minted label another row takes between the draw and the insert is a named {@code LabelLost} refusal: the loser meets the live-label index, not the old name
 *       key, and never a bare 23505 (the port of {@code CollectionMintGuardsTest}'s race to POST5).</li>
 *   <li>That refusal names the live holder of the label even when a tombstone holds the label too.</li>
 *   <li>A mint that finds its row sets the display name of that live row, not of a tombstone that shares its label.</li>
 *   <li>Concurrent mints of one tuple leave one row and no error.</li>
 *   <li>The upsert of a label that only a tombstone holds is a new row of the model asked for, with its dimension (S3).</li>
 *   <li>The two index probes find the id-only indexes under their names.</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5RegistryWritersIntegrationTest {

    private static final String TENANT = "step5-writers";
    private static final String MODEL = "bge-base-en-v15-768";
    private static final String OTHER_MODEL = "minilm-l6-v2-384";

    private PostDropWriterEnv env;
    private CatalogRepository repo;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.start();
        repo = new CatalogRepository(env.scope);
    }

    @AfterAll
    void stop() {
        if (env != null) env.close();
    }

    private static Map<String, Object> attrs(String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    private static long count(DSLContext ctx, String owner) {
        return ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.OWNER_ID.eq(owner)));
    }

    private long rows(String owner) {
        Long n = env.su(ctx -> count(ctx, owner));
        return n;
    }

    /** A tombstone as a superuser writes it at POST5: no text column, the successor's id alone. */
    private static void tombstone(DSLContext ctx, String name, String owner, String model, long successor, Long id) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        if (id != null) insert.set(CATALOG_COLLECTIONS.COLLECTION_ID, id);
        insert.execute();
    }

    private static void liveRow(DSLContext ctx, String name, String owner, String model, Long id) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live");
        if (id != null) insert.set(CATALOG_COLLECTIONS.COLLECTION_ID, id);
        insert.execute();
    }

    private long idOf(String name, String owner) {
        return env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).and(CATALOG_COLLECTIONS.OWNER_ID.eq(owner))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    // -- the drawn-label race ------------------------------------------------------------------------------------------

    /**
     * Runs a mint of {@code owner} that waits on an uncommitted row of the label it draws, written by {@code seed} in the blocker's transaction, then lets the blocker commit.
     * Returns what the mint threw (a refusal), or fails when it did not wait or did not throw.
     */
    private Throwable mintLosingTheDrawnLabel(String owner, java.util.function.BiConsumer<DSLContext, String> seed) throws Exception {
        long next = env.su(CollectionMintSupport::nextSequenceValue);
        String label = "c" + next;
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try (Connection blocker = env.superuserConnection()) {
            blocker.setAutoCommit(false);
            seed.accept(DSL.using(blocker, SQLDialect.POSTGRES), label);
            Future<?> mint = pool.submit(() -> repo.mintCollection(TENANT, attrs(owner), true));
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
            while (!env.su(CollectionMintSupport::someSessionWaitsOnALock)) {
                if (mint.isDone() || System.nanoTime() > deadline) {
                    blocker.rollback();
                    throw new AssertionError("the mint did not wait on the blocker's uncommitted label (done: " + mint.isDone() + ")");
                }
                Thread.sleep(25);
            }
            blocker.commit();
            try {
                mint.get(60, TimeUnit.SECONDS);
            } catch (ExecutionException e) {
                return e.getCause();
            }
            throw new AssertionError("the mint won a label another row held");
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    void aMintedLabelAnotherLiveRowTakesBetweenTheDrawAndTheInsertIsANamedConflict() throws Exception {
        Throwable thrown = mintLosingTheDrawnLabel("w-label-mint", (ctx, label) -> liveRow(ctx, label, "w-label-other", MODEL, -Long.parseLong(label.substring(1))));
        assertThat(thrown).as("a named refusal, not the index's own 23505 (42P10, 42703 would be the other ways to fail)")
            .isInstanceOf(MintedLabel.LabelsTakenException.class)
            .hasMessageContaining("w-label-mint").hasMessageContaining("w-label-other");
        assertThat(rows("w-label-mint")).as("the mint wrote nothing").isZero();
    }

    @Test
    void theRefusalNamesTheLiveHolderOfTheLabel_whenATombstoneHoldsTheLabelToo() throws Exception {
        Throwable thrown = mintLosingTheDrawnLabel("w-tomb-mint", (ctx, label) -> {
            // D17: the tombstone and the live row share tenant, label and model (the successor id is any id: nothing references it)
            tombstone(ctx, label, "w-tomb-old", MODEL, 1L, -Long.parseLong(label.substring(1)) - 1);   // an id no draw reaches: the sequence value stays the mint's
            liveRow(ctx, label, "w-tomb-live", MODEL, -Long.parseLong(label.substring(1)) - 2);
        });
        assertThat(thrown).as("the holder read finds the one live row, and does not fail on the two rows of the label")
            .isInstanceOf(MintedLabel.LabelsTakenException.class)
            .hasMessageContaining("w-tomb-live").hasMessageNotContaining("w-tomb-old");
    }

    @Test
    void aDrawnIdAnotherRowTakesBetweenTheDrawAndTheInsertIsANamedConflict_theKeyIsTheIdNow() throws Exception {
        // the registry's key is (tenant_id, collection_id) from step 5, still named catalog_collections_pk: a row of ANOTHER label that holds the drawn id
        // meets the key, not the live-label index, and the mint must name it (LabelLost) rather than leak the bare 23505
        Throwable thrown = mintLosingTheDrawnLabel("w-id-mint", (ctx, label) ->
            liveRow(ctx, "w-id-holder-" + label, "w-id-other", MODEL, Long.parseLong(label.substring(1))));
        assertThat(thrown).isInstanceOf(MintedLabel.LabelsTakenException.class);
        assertThat(rows("w-id-mint")).as("the mint wrote nothing").isZero();
    }

    // -- a concurrent mint of one tuple -----------------------------------------------------------------------------------

    @Test
    void concurrentMintsOfOneTupleLeaveOneRowAndNoError() throws Exception {
        int threads = 6;
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        CountDownLatch go = new CountDownLatch(1);
        try {
            List<Future<Map<String, Object>>> minted = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                minted.add(pool.submit(() -> {
                    go.await();
                    return repo.mintCollection(TENANT, attrs("w-concurrent"), true);
                }));
            }
            go.countDown();
            List<Object> ids = new ArrayList<>();
            for (var f : minted) ids.add(f.get(120, TimeUnit.SECONDS).get("collection_id"));
            assertThat(ids).as("every mint answers the one row").doesNotContainNull().containsOnly(ids.get(0));
            assertThat(rows("w-concurrent")).isEqualTo(1L);
        } finally {
            pool.shutdownNow();
        }
    }

    // -- a mint that finds its row ----------------------------------------------------------------------------------------

    @Test
    void aMintThatFindsItsRowSetsTheDisplayNameOfTheLiveRow_notOfATombstoneSharingItsLabel() {
        Map<String, Object> first = repo.mintCollection(TENANT, attrs("w-display"), false);
        String label = (String) first.get("name");
        long liveId = ((Number) first.get("collection_id")).longValue();
        env.su(ctx -> {
            tombstone(ctx, label, "w-display-old", MODEL, liveId, null);   // D17: shares tenant and label (and model) with the live row
            return null;
        });
        Map<String, Object> body = attrs("w-display");
        body.put("display_name", "Shown");
        Map<String, Object> found = repo.mintCollection(TENANT, body, false);
        assertThat(found.get("collection_id")).isEqualTo(first.get("collection_id"));
        assertThat(found.get("display_name")).isEqualTo("Shown");
        var names = env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.DISPLAY_NAME).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(label)).fetchMap(CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.DISPLAY_NAME));
        assertThat(names.get("w-display")).as("the live row").isEqualTo("Shown");
        assertThat(names.get("w-display-old")).as("the tombstone is left as it was").isEmpty();
    }

    // -- S3: a label only a tombstone holds ---------------------------------------------------------------------------------

    @Test
    void theUpsertOfALabelOnlyATombstoneHoldsIsANewRowOfTheModelAsked_withItsDimension() {
        String label = "knowledge__s3reuse__minilm-l6-v2-384__v1";
        long successor = env.su(ctx -> {
            liveRow(ctx, "s3-successor", "w-s3-successor", MODEL, null);
            return idOf("s3-successor", "w-s3-successor");
        });
        env.su(ctx -> {
            tombstone(ctx, label, "w-s3-old", OTHER_MODEL, successor, null);
            return null;
        });
        Map<String, Object> body = attrs("w-s3-new");
        body.put("name", label);
        repo.upsertCollection(TENANT, body, true);
        var live = env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.DIMENSION, CATALOG_COLLECTIONS.OWNER_ID)
            .from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(label))
            .and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()).fetch());
        assertThat(live).as("one new live row holds the label").hasSize(1);
        assertThat(live.get(0).value1()).as("of the model the request asked for, not the tombstone's").isEqualTo(MODEL);
        assertThat(live.get(0).value2()).as("with its dimension, never NULL (S3)").isEqualTo(768);
        assertThat(live.get(0).value3()).isEqualTo("w-s3-new");
    }

    // -- the probes -------------------------------------------------------------------------------------------------------

    @Test
    void theTwoIndexProbesFindTheIdOnlyIndexesUnderTheirNames() {
        assertThat(LiveLabelIndexProbe.INDEX).isEqualTo("idx_catalog_collections_live_label");
        assertThat(CollectionTupleIndexProbe.INDEX).isEqualTo("catalog_collections_live_tuple_uq");
        assertThat(LiveLabelIndexProbe.present(env.env.ds)).as("the live-label index, re-created id-only, reads present and valid").isTrue();
        assertThat(CollectionTupleIndexProbe.present(env.env.ds)).as("the live-tuple index, re-created id-only, reads present and valid").isTrue();
    }

    @Test
    void aSecondLiveRowOfALabelIsRefusedByTheIdOnlyLabelIndex() {
        env.su(ctx -> {
            liveRow(ctx, "w-dup-label", "w-dup-a", MODEL, null);
            return null;
        });
        assertThatThrownBy(() -> env.su(ctx -> {
            liveRow(ctx, "w-dup-label", "w-dup-b", MODEL, null);
            return null;
        })).hasMessageContaining(LiveLabelIndexProbe.INDEX);
    }
}
