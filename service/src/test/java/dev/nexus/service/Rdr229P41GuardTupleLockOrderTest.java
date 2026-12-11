// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_PROFILE;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionTupleIndexProbe;
import dev.nexus.service.db.ExpectedCollectionIds;
import dev.nexus.service.db.LabelHeldByRetiredContentException;
import org.jooq.DSLContext;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5 (nexus-p2m1x.35): the tuple advisory lock comes BEFORE {@code LabelReuseGuard}'s {@code FOR UPDATE} of the label's retired rows.
 * The lock order is advisory locks first, then registry rows ({@code WriteRegistryMemo#assertNoneHeld}); the guard's row read of a tombstone came first
 * and the tuple lock of {@code CollectionMint#refuseHeldTuple} (or of an import's {@code refuseLiveTupleConflicts}) after it, so a registration of a label
 * only an EMPTY tombstone holds failed with "lock order: the tuple lock ... is taken after this transaction read a registry row" whenever the census was
 * on (a JVM-wide switch another class turns on, so the failure showed on CI as an intermittent one).
 *
 * <p>The state is made deterministic here: the census is on, the live-tuple index is absent (the install before the re-own move completes, where the tuple
 * lock is taken), and a tombstone with no content holds the label. The refusal order is the other half: a label held by a retired row WITH content is
 * refused by name, before the tuple (another live collection holds it) and before the model (none is named).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41GuardTupleLockOrderTest {

    private static final String TENANT = "guard-lockorder";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostDropWriterEnv env;
    private CatalogRepository repo;
    private int seq;
    private long idBase = 760_000L;
    private boolean censusWas;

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

    /** The state of an install before the re-own move completes (no live-tuple index, so a registration takes the tuple lock), with the lock-order census on. */
    @BeforeEach
    void indexAbsentCensusOn() {
        env.su(ctx -> {
            CollectionMintSupport.dropIndex(ctx);
            return null;
        });
        censusWas = ExpectedCollectionIds.censusOn();
        ExpectedCollectionIds.setCensus(true);
    }

    @AfterEach
    void restoreCensus() {
        ExpectedCollectionIds.setCensus(censusWas);
    }

    // -- fixtures ---------------------------------------------------------------------------------------------------------

    private String label(String tag) {
        return "knowledge__" + tag + (seq++) + "__" + MODEL + "__v1";
    }

    private long nextId() {
        return idBase++;
    }

    private void row(DSLContext ctx, long id, String name, String owner, Long successor) {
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

    private void live(String label, String owner) {
        long id = nextId();
        env.su(ctx -> {
            row(ctx, id, label, owner, null);
            return null;
        });
    }

    /** A catalog document filed under the retired row: the content that keeps its label from being reused. */
    private void documentUnder(long retiredId) {
        env.su(ctx -> ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "1.1." + retiredId)
            .set(CATALOG_DOCUMENTS.TITLE, "held by " + retiredId).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, retiredId).execute());
    }

    private static Map<String, Object> named(String label, String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", label);
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    private static Map<String, Object> importRow(String label, String owner) {
        return importRow(label, owner, "");
    }

    private static Map<String, Object> importRow(String label, String owner, String supersededBy) {
        Map<String, Object> m = new HashMap<>(named(label, owner));
        m.put("superseded_by", supersededBy);
        return m;
    }

    private int liveRowsOfLabel(String label) {
        return env.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(label))
            .and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull())));
    }

    private int profilesOfKnowledge() {
        return env.su(ctx -> ctx.fetchCount(EMBEDDING_PROFILE, EMBEDDING_PROFILE.TENANT_ID.eq(TENANT).and(EMBEDDING_PROFILE.CONTENT_TYPE.eq("knowledge"))));
    }

    private int rowsOfLabel(String label) {
        return env.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(label))));
    }

    /** Non-vacuity: the three conditions under which the tuple lock follows the guard's row read. */
    private void assertTheStateThatMakesTheOrderMatter(String label) {
        assertThat(ExpectedCollectionIds.censusOn()).as("the lock-order census is on: a tuple lock after a registry read throws").isTrue();
        assertThat(CollectionTupleIndexProbe.present(env.env.ds)).as("the live-tuple index is absent, so the registration takes the tuple lock").isFalse();
        assertThat(rowsOfLabel(label)).as("a tombstone holds the label: the guard has a retired row to lock").isEqualTo(1);
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    // -- the upsert -------------------------------------------------------------------------------------------------------

    @Test
    void anUpsertOfALabelOnlyAnEmptyTombstoneHolds_registersItsLiveRow_underTheCensus() {
        String label = label("up-empty");
        retired(label, "up-empty-old");
        assertTheStateThatMakesTheOrderMatter(label);

        repo.upsertCollection(TENANT, named(label, "up-empty-new"), true);

        assertThat(liveRowsOfLabel(label)).as("the registration committed its live row").isEqualTo(1);
        assertThat(rowsOfLabel(label)).as("beside the tombstone, which is untouched").isEqualTo(2);
    }

    @Test
    void anUpsertOfALabelATombstoneWithContentHolds_isRefusedByName() {
        String label = label("up-content");
        documentUnder(retired(label, "up-content-old"));
        assertTheStateThatMakesTheOrderMatter(label);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "up-content-new"), true))
            .isInstanceOf(LabelHeldByRetiredContentException.class).hasMessageContaining(label);
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    /** ask p41-label-reuse-scope: refused before the new row's own checks. A live collection already holds the tuple the registration names; the label is refused first. */
    @Test
    void anUpsertOfALabelATombstoneWithContentHolds_isRefusedByNameBeforeTheLiveTupleItNamesIsChecked() {
        String label = label("up-tuple");
        documentUnder(retired(label, "up-tuple-old"));
        live(label("up-tuple-other"), "up-tuple-shared");
        assertTheStateThatMakesTheOrderMatter(label);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(label, "up-tuple-shared"), true))
            .as("a label refusal, not the 409 naming both collections of the tuple")
            .isInstanceOf(LabelHeldByRetiredContentException.class);
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    /** The same refusal order against the model rule: no model is named and no profile fills it in, which is its own 422 for a label nothing holds. */
    @Test
    void anUpsertOfALabelATombstoneWithContentHolds_isRefusedByNameBeforeItsMissingModelIsRefused() {
        String label = label("up-model");
        documentUnder(retired(label, "up-model-old"));
        Map<String, Object> noModel = named(label, "up-model-new");
        noModel.put("embedding_model", "");
        assertThat(profilesOfKnowledge())
            .as("non-vacuity: no embedding profile fills the model in, so the request is the model rule's refusal for a label nothing holds").isZero();
        assertTheStateThatMakesTheOrderMatter(label);

        assertThatThrownBy(() -> repo.upsertCollection(TENANT, noModel, true)).isInstanceOf(LabelHeldByRetiredContentException.class);
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    /**
     * A NUL in a tuple string cannot be bound (22021, a database error, not a 400). The early tuple lock must not bind it ahead of the guard, or a label held
     * by retired content would fail the call with that error instead of the label refusal. (A lone surrogate is another case: the driver encodes it as
     * {@code '?'}, so the bind succeeds and the early lock is taken; see the surrogate tests.)
     */
    @Test
    void anUpsertOfALabelATombstoneWithContentHolds_withANulInATupleString_isStillRefusedByName() {
        for (String field : List.of("owner_id", "content_type", "embedding_model", "model_version")) {
            String label = label("up-nul-" + field.charAt(0));
            documentUnder(retired(label, "up-nul-old"));
            Map<String, Object> bad = named(label, "up-nul-new");
            bad.put(field, "bad\u0000value");
            assertThatThrownBy(() -> repo.upsertCollection(TENANT, bad, true))
                .as("%s with a NUL: the label refusal comes first", field)
                .isInstanceOf(LabelHeldByRetiredContentException.class);
            assertThat(liveRowsOfLabel(label)).isZero();
        }
    }

    // -- the imports -------------------------------------------------------------------------------------------------------

    @Test
    void aBatchImportOfALiveRowOntoALabelOnlyAnEmptyTombstoneHolds_importsIt_underTheCensus() {
        String label = label("bi-empty");
        retired(label, "bi-empty-old");
        assertTheStateThatMakesTheOrderMatter(label);

        var report = repo.importCollectionsBatchReport(TENANT, List.of(importRow(label, "bi-empty-new")));

        assertThat(report.refused()).isEmpty();
        assertThat(report.imported()).isEqualTo(1);
        assertThat(liveRowsOfLabel(label)).isEqualTo(1);
    }

    @Test
    void aBatchImportOfALiveRowOntoALabelATombstoneWithContentHolds_isRefusedAsAReportRow_beforeTheLiveTupleItNamesIsChecked() {
        String label = label("bi-content");
        documentUnder(retired(label, "bi-content-old"));
        live(label("bi-content-other"), "bi-content-shared");
        assertTheStateThatMakesTheOrderMatter(label);

        var report = repo.importCollectionsBatchReport(TENANT, List.of(importRow(label, "bi-content-shared")));

        assertThat(report.refused()).singleElement().satisfies(r -> assertThat(r.rule()).isEqualTo(LabelHeldByRetiredContentException.REASON));
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    @Test
    void theSingleImportOfALiveRowOntoALabelOnlyAnEmptyTombstoneHolds_importsIt_underTheCensus() {
        String label = label("si-empty");
        retired(label, "si-empty-old");
        assertTheStateThatMakesTheOrderMatter(label);

        repo.importCollection(TENANT, importRow(label, "si-empty-new"));

        assertThat(liveRowsOfLabel(label)).isEqualTo(1);
    }

    @Test
    void theSingleImportOfALiveRowOntoALabelATombstoneWithContentHolds_isRefusedByName_beforeTheLiveTupleItNamesIsChecked() {
        String label = label("si-content");
        documentUnder(retired(label, "si-content-old"));
        live(label("si-content-other"), "si-content-shared");
        assertTheStateThatMakesTheOrderMatter(label);

        assertThatThrownBy(() -> repo.importCollection(TENANT, importRow(label, "si-content-shared")))
            .isInstanceOf(LabelHeldByRetiredContentException.class);
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    /** An import row with no model_version whose name carries none either: refused by the later tuple check, after the guard's refusal of its label. */
    private Map<String, Object> noVersionRow(String label, String owner) {
        Map<String, Object> m = importRow(label, owner);
        m.put("model_version", "");
        return m;
    }

    @Test
    void theSingleImportOfALabelATombstoneWithContentHolds_withNoModelVersion_isRefusedByName() {
        String label = "legacy-si-" + (seq++);
        documentUnder(retired(label, "si-nov-old"));
        assertTheStateThatMakesTheOrderMatter(label);

        assertThatThrownBy(() -> repo.importCollection(TENANT, noVersionRow(label, "si-nov-new"))).isInstanceOf(LabelHeldByRetiredContentException.class);
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    @Test
    void aBatchImportOfALabelATombstoneWithContentHolds_withNoModelVersion_isRefusedAsAReportRow() {
        String label = "legacy-bi-" + (seq++);
        documentUnder(retired(label, "bi-nov-old"));
        assertTheStateThatMakesTheOrderMatter(label);

        var report = repo.importCollectionsBatchReport(TENANT, List.of(noVersionRow(label, "bi-nov-new")));

        assertThat(report.refused()).singleElement().satisfies(r -> assertThat(r.rule()).isEqualTo(LabelHeldByRetiredContentException.REASON));
        assertThat(liveRowsOfLabel(label)).isZero();
    }

    @Test
    void theImportsOfALabelATombstoneWithContentHolds_withANulInAnOwner_areRefusedByName() {
        String single = label("si-nul");
        documentUnder(retired(single, "si-nul-old"));
        assertThatThrownBy(() -> repo.importCollection(TENANT, importRow(single, "bad\u0000owner"))).isInstanceOf(LabelHeldByRetiredContentException.class);
        assertThat(liveRowsOfLabel(single)).isZero();

        String batch = label("bi-nul");
        documentUnder(retired(batch, "bi-nul-old"));
        String other = label("bi-nul-ok");
        var report = repo.importCollectionsBatchReport(TENANT, List.of(importRow(batch, "bad\u0000owner"), importRow(other, "bi-nul-ok-owner")));
        assertThat(report.refused()).singleElement().satisfies(r -> assertThat(r.rule()).isEqualTo(LabelHeldByRetiredContentException.REASON));
        assertThat(liveRowsOfLabel(batch)).isZero();
        assertThat(liveRowsOfLabel(other)).as("the rest of the batch imports").isEqualTo(1);
    }

    /**
     * A batch whose candidates include a row over an empty tombstone, a tombstone row with its successor, a quarantine row and a row of a label held by
     * retired content: the early lock takes the live rows' tuples only, and the batch lands as it did before.
     */
    @Test
    void aBatchWithATombstoneAndAQuarantineRowAmongItsCandidates_importsTheRestUnderTheCensus() {
        String overEmpty = label("mr-a");
        retired(overEmpty, "mr-a-old");
        String tombstoned = label("mr-b");
        String successor = label("mr-c");
        String quarantine = "quarantine-" + label("mr-q");
        String held = label("mr-d");
        documentUnder(retired(held, "mr-d-old"));
        assertTheStateThatMakesTheOrderMatter(overEmpty);
        Map<String, Object> q = importRow(quarantine, "mr-q-owner");
        q.put("lifecycle_state", "quarantine");

        var report = repo.importCollectionsBatchReport(TENANT, List.of(importRow(overEmpty, "mr-a-new"), importRow(tombstoned, "mr-b-o", successor),
            importRow(successor, "mr-c-o", ""), q, importRow(held, "mr-d-new")));

        assertThat(report.refused()).singleElement().satisfies(r -> {
            assertThat(r.name()).isEqualTo(held);
            assertThat(r.rule()).isEqualTo(LabelHeldByRetiredContentException.REASON);
        });
        assertThat(liveRowsOfLabel(overEmpty)).isEqualTo(1);
        assertThat(rowsOfLabel(tombstoned)).as("the tombstone row").isEqualTo(1);
        assertThat(liveRowsOfLabel(successor)).isEqualTo(1);
        assertThat(rowsOfLabel(quarantine)).as("the quarantine row").isEqualTo(1);
        assertThat(liveRowsOfLabel(held)).isZero();
    }

    /** pgjdbc encodes a lone surrogate as '?': the bind does not fail, so the tuple lock still comes before the guard. The row registers with the stored '?'. */
    private static final String LONE_SURROGATE_OWNER = "sur\ud800owner";

    @Test
    void anUpsertOfALabelOnlyAnEmptyTombstoneHolds_withALoneSurrogateInATupleString_registersItsLiveRow_underTheCensus() {
        for (String field : List.of("owner_id", "model_version")) {
            String label = label("up-sur-" + field.charAt(0));
            retired(label, "up-sur-old");
            assertTheStateThatMakesTheOrderMatter(label);
            Map<String, Object> row = named(label, "up-sur-new");
            row.put(field, "sur\ud800" + field);

            repo.upsertCollection(TENANT, row, true);

            assertThat(liveRowsOfLabel(label)).as("%s with a lone surrogate: registered, no lock-order throw", field).isEqualTo(1);
        }
    }

    @Test
    void theSingleImportOfALabelOnlyAnEmptyTombstoneHolds_withALoneSurrogateInAnOwner_importsIt_underTheCensus() {
        String single = label("si-sur");
        retired(single, "si-sur-old");
        assertTheStateThatMakesTheOrderMatter(single);
        repo.importCollection(TENANT, importRow(single, LONE_SURROGATE_OWNER));
        assertThat(liveRowsOfLabel(single)).as("the single import registered it").isEqualTo(1);
    }

    @Test
    void aBatchImportOfALabelOnlyAnEmptyTombstoneHolds_withALoneSurrogateInAnOwner_importsIt_underTheCensus() {
        String batch = label("bi-sur");
        retired(batch, "bi-sur-old");
        assertTheStateThatMakesTheOrderMatter(batch);
        var report = repo.importCollectionsBatchReport(TENANT, List.of(importRow(batch, "sur\ud800batch")));   // its own tuple: the single import's live row holds LONE_SURROGATE_OWNER
        assertThat(report.refused()).isEmpty();
        assertThat(report.imported()).isEqualTo(1);
        assertThat(liveRowsOfLabel(batch)).as("the batch import registered it").isEqualTo(1);
    }

    @Test
    void theRegistrationsOfALabelATombstoneWithContentHolds_withALoneSurrogateInAnOwner_areRefusedByName() {
        String up = label("up-surc");
        documentUnder(retired(up, "up-surc-old"));
        assertThatThrownBy(() -> repo.upsertCollection(TENANT, named(up, LONE_SURROGATE_OWNER), true)).isInstanceOf(LabelHeldByRetiredContentException.class);
        String single = label("si-surc");
        documentUnder(retired(single, "si-surc-old"));
        assertThatThrownBy(() -> repo.importCollection(TENANT, importRow(single, LONE_SURROGATE_OWNER))).isInstanceOf(LabelHeldByRetiredContentException.class);
        String batch = label("bi-surc");
        documentUnder(retired(batch, "bi-surc-old"));
        var report = repo.importCollectionsBatchReport(TENANT, List.of(importRow(batch, LONE_SURROGATE_OWNER)));
        assertThat(report.refused()).singleElement().satisfies(r -> assertThat(r.rule()).isEqualTo(LabelHeldByRetiredContentException.REASON));
        assertThat(liveRowsOfLabel(up) + liveRowsOfLabel(single) + liveRowsOfLabel(batch)).isZero();
    }
}
