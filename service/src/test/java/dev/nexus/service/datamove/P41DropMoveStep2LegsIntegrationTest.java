// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CANARY_QUERY_RING;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_OWNERS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_RECONCILE_ROWS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_RECONCILE_RUNS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.VectorSeeds;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.jooq.nexus.Routines;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 Phase C round 3 (nexus-p2m1x.35, P41-C): the legs of the drop move's REAL {@code on_complete} that need the store it leaves,
 * one store for the class ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}, then {@link MoveSql#runOnComplete} of {@link P41DropMove#onComplete}
 * in one transaction). The refusals and the run itself are {@link P41DropMoveIntegrationTest}'s.
 *
 * <ul>
 *   <li>The W-B triggers (vectors-090): the four chunk-family tables' triggers and functions are gone, the other eleven stay until step 4. The
 *       fifteen are read from the vectors-090 changeset, not listed here.</li>
 *   <li>The step-4 writers that never ran on the real move before the W-B triggers existed: {@code canary_query_ring_upsert} and
 *       {@code catalog_reconcile_commit} key their rows by id (their bodies name no column the move dropped), and the row's name column holds the
 *       registry's label. The tests assert the row's id and label; which of the function or the surviving W-B trigger wrote the name is not asserted.</li>
 *   <li>{@code catalog_documents_owner_to_collection}: a numeric tumbler on a code, docs or rdr collection derives the collection's owner.</li>
 *   <li>The step-5 guard: the signatures whose body names a dropped column through an alias-qualified reference are the signatures of the
 *       dispositions' name-kept and no-caller names. It holds only until step 5, which drops those 41; the complete body check is Phase H's.</li>
 *   <li>{@code rdr229_restamp}, called on each of the four chunk-family tables after the drop, and on chunks with its id NOT NULL CHECK planted NOT
 *       VALID (the name column the function would probe is gone: the answer is a refusal in words that names the CHECK, not 42703).</li>
 * </ul>
 *
 * <p>The guard says WHICH functions still name a dropped column, not that nothing calls them. What keeps calls away from them until step 5 is the
 * by-id routing of the engine's readers, which stage B (P4.0, nexus-p2m1x.34) proves in
 * {@code dev.nexus.service.Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest}: it reads the same 41 rows of
 * {@code rdr229/p35b-reader-dispositions.tsv}, counts their calls with {@code track_functions=all}, and runs a second pass with the 41 renamed away
 * to catch SQL bodies inlined into a caller. This guard is the half that can be proved from the schema; that test is the other half.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveStep2LegsIntegrationTest {

    private static final String CHUNKS_IDNN_PLANT = "db/changelog-test/db.changelog-test-rdr229-p41-readd-chunks-idnn-not-valid.xml";
    private static final String CHUNKS_IDNN_BOOKKEEPING = "databasechangelog_test_p41_chunks_idnn";
    private static final String M768 = "bge-base-en-v15-768";
    private static final String W_B_CHANGELOG = "db/changelog/vectors-090-rdr229-p41-name-from-id-triggers.xml";
    private static final String TA_SOURCE_INDEX = "idx_ta_tenant_by_source";
    private static final String TA_SOURCE_TWIN = "idx_ta_tenant_by_source_id";
    private static final String DISPOSITIONS = "rdr229/p35b-reader-dispositions.tsv";
    private static final Pattern W_B_TRIGGER = Pattern.compile(
        "\\bTRIGGER (trg_\\w+)\\s+BEFORE INSERT OR UPDATE ON nexus\\.(\\w+)\\s+FOR EACH ROW\\s+EXECUTE FUNCTION nexus\\.(\\w+)\\(\\)");

    /** One W-B trigger as vectors-090 declares it. */
    private record WB(String trigger, String table, String function) { }

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private List<WB> wb;
    private Set<String> presentBefore = new TreeSet<>();
    private boolean taSourceIndexBefore;

    @BeforeAll
    void bootAndDrop() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        wb = wbTriggers();
        for (WB w : wb) {
            if (triggerExists(w) && PgCatalogProbes.routineExists(ctx, "nexus", w.function())) {
                presentBefore.add(w.trigger());
            }
        }
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("premise: the store is pre-drop").isTrue();
        taSourceIndexBefore = PgCatalogProbes.indexExists(ctx, "nexus", TA_SOURCE_INDEX);
        su.setAutoCommit(false);
        try {
            MoveSql.runOnComplete(su, P41DropMove.onComplete());
            su.commit();
        } catch (Exception e) {
            su.rollback();
            throw e;
        } finally {
            su.setAutoCommit(true);
        }
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the real on_complete ran").isFalse();
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    // ── the W-B triggers ──────────────────────────────────────────────────────────────────────────────────────

    @Test
    void theChunkFamilysWBTriggersAndFunctionsAreGone_theOtherElevenStay() {
        List<String> family = new ArrayList<>(List.of("chunks"));
        family.addAll(ChunkFamily.FOREIGN_KEY_TABLES);
        assertThat(wb).as("non-vacuity: vectors-090 declares fifteen W-B triggers").hasSize(15);
        assertThat(family).as("non-vacuity: step 2 drops the name column of four tables").hasSize(4);
        int gone = 0;
        int stayed = 0;
        for (WB w : wb) {
            boolean existedBefore = presentBefore.contains(w.trigger());
            if (family.contains(w.table())) {
                assertThat(existedBefore).as("non-vacuity: %s was installed before the drop", w.trigger()).isTrue();
                assertThat(triggerExists(w)).as("%s is dropped with its table's name column", w.trigger()).isFalse();
                assertThat(PgCatalogProbes.routineExists(ctx, "nexus", w.function())).as("%s is dropped", w.function()).isFalse();
                gone++;
            } else if (existedBefore) {
                assertThat(triggerExists(w)).as("%s stays until step 4 drops %s.collection", w.trigger(), w.table()).isTrue();
                assertThat(PgCatalogProbes.routineExists(ctx, "nexus", w.function())).as("%s stays", w.function()).isTrue();
                stayed++;
            } else {
                // the one guarded trigger: aspect_extraction_queue exists only on a store whose queue held rows (aspects-005 retired it)
                assertThat(PgCatalogProbes.tableExists(ctx, "nexus", w.table())).as("%s was never installed because %s is absent", w.trigger(), w.table())
                    .isFalse();
                assertThat(triggerExists(w)).isFalse();
            }
        }
        assertThat(gone).as("the four chunk-family triggers were dropped").isEqualTo(4);
        assertThat(stayed).as("the other tables' triggers present on this store (ten of the eleven; the retired queue's is absent)").isEqualTo(10);
    }

    private static List<WB> wbTriggers() throws IOException {
        String xml = resourceText(W_B_CHANGELOG);
        List<WB> out = new ArrayList<>();
        Matcher m = W_B_TRIGGER.matcher(xml);
        while (m.find()) {
            out.add(new WB(m.group(1), m.group(2), m.group(3)));
        }
        return out;
    }

    private boolean triggerExists(WB w) {
        var triggers = DSL.table(DSL.name("information_schema", "triggers"));
        return ctx.fetchExists(DSL.selectOne().from(triggers)
            .where(DSL.field(DSL.name("trigger_schema"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("event_object_table"), String.class).eq(w.table()))
            .and(DSL.field(DSL.name("trigger_name"), String.class).eq(w.trigger())));
    }

    /**
     * The move does not require the id twin of {@code idx_ta_tenant_by_source} (tenant_id, assigned_by, source_collection), a non-unique index over a
     * name column: its recheck (a) is the id-key census and (c) is the pci_ predicate rule, and this index is neither. DROP COLUMN takes the index with
     * the column. The twin {@code idx_ta_tenant_by_source_id} is A1/A2's (plan amendment of 2026-12-05); it is built nowhere at this base, and when it is
     * built it must be VALID after the drop, which this test reads either way.
     */
    @Test
    void theTopicAssignmentsSourceIndexGoesWithItsColumnAndTheMoveNeedsNoTwin() {
        assertThat(taSourceIndexBefore).as("non-vacuity: the name index was there before the drop").isTrue();
        assertThat(PgCatalogProbes.indexExists(ctx, "nexus", TA_SOURCE_INDEX)).as("DROP COLUMN took it").isFalse();
        if (PgCatalogProbes.indexExists(ctx, "nexus", TA_SOURCE_TWIN)) {
            assertThat(PgCatalogProbes.indexIsValid(ctx, TA_SOURCE_TWIN)).as("a built twin survives the drop valid").isTrue();
        }
    }

    // ── the step-4 writers on the real move ───────────────────────────────────────────────────────────────────

    @Test
    void canaryQueryRingUpsertOnTheRealMoveKeysTheRowByIdAndTheSurvivingTriggerHoldsTheRegistrysLabel() throws Exception {
        String tenant = "p41-ring";
        String name = "docs__p41-ring__" + M768 + "__v1";
        PgContainerHelper.insertCollection(ctx, tenant, name);
        long cid = CollectionIds.require(ctx, tenant, name);
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "canary_query_ring", "collection")).as("non-vacuity: the name column is still there").isTrue();
        byte[] digest = MessageDigest.getInstance("SHA-256").digest("p41-ring".getBytes(StandardCharsets.UTF_8));
        String vector = VectorSeeds.vec(768, 0.1f).toString();
        PgContainerHelper.setTenant(su, "nexus.tenant", tenant, false);
        try {
            int written = Routines.canaryQueryRingUpsert(ctx.configuration(), tenant, new String[] {name}, new String[] {M768},
                new String[] {vector}, new byte[][] {digest});
            assertThat(written).as("the entry was written").isEqualTo(1);
            var row = ctx.select(CANARY_QUERY_RING.COLLECTION_ID, CANARY_QUERY_RING.COLLECTION).from(CANARY_QUERY_RING)
                .where(CANARY_QUERY_RING.TENANT_ID.eq(tenant)).and(CANARY_QUERY_RING.VECTOR_DIGEST.eq(digest)).fetchOne();
            assertThat(row).as("the ring row exists").isNotNull();
            assertThat(row.value1()).as("keyed by the registry id").isEqualTo(cid);
            assertThat(row.value2()).as("the name column holds the registry's label, set by trg_canary_query_ring_name_from_id").isEqualTo(name);
            assertThat(Routines.canaryQueryRingUpsert(ctx.configuration(), tenant, new String[] {name}, new String[] {M768}, new String[] {vector},
                new byte[][] {digest})).as("the same digest refreshes the row by id").isEqualTo(1);
            assertThat(ctx.fetchCount(CANARY_QUERY_RING, CANARY_QUERY_RING.TENANT_ID.eq(tenant))).as("still one row").isEqualTo(1);
        } finally {
            PgContainerHelper.setTenant(su, "nexus.tenant", null, false);
        }
    }

    @Test
    void catalogReconcileCommitOnTheRealMoveInsertsAndMovesDocumentsByIdAndTheSurvivingTriggerHoldsTheRegistrysLabel() throws Exception {
        String tenant = "p41-rc";
        String owner = "1.7";
        String run = "run-p41-1";
        String a = "code__p41-rca__" + M768 + "__v1";
        String b = "code__p41-rcb__" + M768 + "__v1";
        PgContainerHelper.insertCollection(ctx, tenant, a);
        PgContainerHelper.insertCollection(ctx, tenant, b);
        long aid = CollectionIds.require(ctx, tenant, a);
        long bid = CollectionIds.require(ctx, tenant, b);
        ctx.insertInto(CATALOG_OWNERS).set(CATALOG_OWNERS.TENANT_ID, tenant).set(CATALOG_OWNERS.TUMBLER_PREFIX, owner)
            .set(CATALOG_OWNERS.NAME, "own-1.7").set(CATALOG_OWNERS.OWNER_TYPE, "repo").set(CATALOG_OWNERS.REPO_ROOT, "/r")
            .set(CATALOG_OWNERS.NEXT_SEQ, 10L).execute();
        doc(tenant, "1.7.1", "a.py", a);   // the walk moves it to b
        doc(tenant, "1.7.3", "kept.py", a);   // unchanged
        ctx.insertInto(CATALOG_RECONCILE_RUNS).set(CATALOG_RECONCILE_RUNS.TENANT_ID, tenant).set(CATALOG_RECONCILE_RUNS.RUN_ID, run)
            .set(CATALOG_RECONCILE_RUNS.OWNER_TUMBLER, owner).set(CATALOG_RECONCILE_RUNS.WALK, "complete")
            .set(CATALOG_RECONCILE_RUNS.EXPECTED_ROWS, 3).execute();
        staged(tenant, run, 1, "a.py", b, "H1");
        staged(tenant, run, 2, "kept.py", a, "H0");
        staged(tenant, run, 3, "n.py", a, "H0");
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_documents", "physical_collection")).as("non-vacuity: the name column is still there").isTrue();
        PgContainerHelper.setTenant(su, "nexus.tenant", tenant, false);
        try {
            Routines.catalogReconcileCommit(ctx.configuration(), owner, run);
        } finally {
            PgContainerHelper.setTenant(su, "nexus.tenant", null, false);
        }
        assertThat(docCollection(tenant, "1.7.1")).as("the update moved the document to b: id from the writer, name from the trigger")
            .containsExactly(bid, b);
        assertThat(docCollection(tenant, "1.7.3")).as("an unchanged document keeps its id and name").containsExactly(aid, a);
        var created = ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)).and(CATALOG_DOCUMENTS.FILE_PATH.eq("n.py")).fetch();
        assertThat(created).as("the insert created the row").hasSize(1);
        assertThat(created.get(0).value1()).as("the insert carries the id").isEqualTo(aid);
        assertThat(created.get(0).value2()).as("and the name the W-B trigger took from the registry").isEqualTo(a);
    }

    private void doc(String tenant, String tumbler, String filePath, String collection) {
        ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, tenant).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, filePath).set(CATALOG_DOCUMENTS.CONTENT_TYPE, "code").set(CATALOG_DOCUMENTS.FILE_PATH, filePath)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, collection)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CollectionIds.require(ctx, tenant, collection))
            .set(CATALOG_DOCUMENTS.HEAD_HASH, "H0").set(CATALOG_DOCUMENTS.SOURCE_URI, "file:///r/" + filePath)
            .set(CATALOG_DOCUMENTS.METADATA, JSONB.valueOf("{}")).execute();
    }

    private void staged(String tenant, String run, int seq, String path, String physical, String head) {
        ctx.insertInto(CATALOG_RECONCILE_ROWS).set(CATALOG_RECONCILE_ROWS.TENANT_ID, tenant).set(CATALOG_RECONCILE_ROWS.RUN_ID, run)
            .set(CATALOG_RECONCILE_ROWS.SEQ, seq).set(CATALOG_RECONCILE_ROWS.KIND, "present").set(CATALOG_RECONCILE_ROWS.FILE_PATH, path)
            .set(CATALOG_RECONCILE_ROWS.CONTENT_TYPE, "code").set(CATALOG_RECONCILE_ROWS.TITLE, path)
            .set(CATALOG_RECONCILE_ROWS.PHYSICAL_COLLECTION, physical).set(CATALOG_RECONCILE_ROWS.HEAD_HASH, head).execute();
    }

    private List<Object> docCollection(String tenant, String tumbler) {
        var r = ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne();
        assertThat(r).as("document %s exists", tumbler).isNotNull();
        return List.of(r.value1(), r.value2());
    }

    // ── catalog_documents_owner_to_collection ─────────────────────────────────────────────────────────────────

    /**
     * Every other test's tumbler (trg.1, defer.1, pt.1) fails the trigger's {@code '^[0-9]+\.[0-9]+\.[0-9]+'} guard, so the body returns at once and
     * the owner it derives was never asserted. Here a numeric tumbler lands on a slug-owned collection of each content type the trigger serves and
     * the collection's owner becomes the tumbler's first two segments; a knowledge collection (not in the trigger's list) and a non-numeric tumbler
     * are the controls.
     */
    @Test
    void aNumericTumblerOnACodeDocsOrRdrCollectionDerivesTheOwnerAfterTheDrop() {
        String tenant = "p41-own";
        int n = 40;
        for (String type : List.of("code", "docs", "rdr")) {
            n++;
            String name = type + "__p41-own" + n + "__" + M768 + "__v1";
            PgContainerHelper.insertCollection(ctx, tenant, name);
            ctx.insertInto(CATALOG_OWNERS).set(CATALOG_OWNERS.TENANT_ID, tenant).set(CATALOG_OWNERS.TUMBLER_PREFIX, "1." + n)
                .set(CATALOG_OWNERS.NAME, "repo-" + n).set(CATALOG_OWNERS.OWNER_TYPE, "repo").set(CATALOG_OWNERS.REPO_ROOT, "").set(CATALOG_OWNERS.NEXT_SEQ, 0L)
                .execute();
            assertThat(ownerOf(tenant, name)).as("non-vacuity: %s starts with its slug owner", name).isEqualTo("p41-own" + n);
            ownerDoc(tenant, "1." + n + ".1", name);
            assertThat(ownerOf(tenant, name)).as("%s: the owner is derived from the document's tumbler", name).isEqualTo("1-" + n);
        }
        String knowledge = "knowledge__p41-own-k__" + M768 + "__v1";
        PgContainerHelper.insertCollection(ctx, tenant, knowledge);
        String before = ownerOf(tenant, knowledge);
        ownerDoc(tenant, "1.60.1", knowledge);
        assertThat(ownerOf(tenant, knowledge)).as("a knowledge collection is outside the trigger's content types").isEqualTo(before);
        String plain = "docs__p41-own-p__" + M768 + "__v1";
        PgContainerHelper.insertCollection(ctx, tenant, plain);
        String plainBefore = ownerOf(tenant, plain);
        ownerDoc(tenant, "trg.1", plain);
        assertThat(ownerOf(tenant, plain)).as("a tumbler that is not numeric changes nothing").isEqualTo(plainBefore);
    }

    private void ownerDoc(String tenant, String tumbler, String collection) {
        ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, tenant).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, "Doc " + tumbler).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, collection)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CollectionIds.require(ctx, tenant, collection)).execute();
    }

    private String ownerOf(String tenant, String name) {
        return ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.OWNER_ID);
    }

    // ── the step-5 guard ──────────────────────────────────────────────────────────────────────────────────────

    /**
     * From step 2 until step 5 the dispositions' name-kept and no-caller functions keep bodies that read a name column step 2 dropped
     * ({@code chunks.collection} and its three siblings): {@code DROP COLUMN RESTRICT} cannot see a function body. Calling one fails with 42703. This
     * test compares two sets of function SIGNATURES (the {@code regprocedure} identity, so an overload of {@code plain_search_384} is its own member and
     * cannot hide behind its sibling): the signatures of every live overload of a name the dispositions file lists as name-kept or no-caller (41
     * names: 38 name-kept and the three {@code hybrid_search_<dim>}, which have no caller), and the signatures whose body names a dropped column
     * through an ALIAS-QUALIFIED reference ({@code <alias>.collection}, {@code <alias>.source_collection}, the alias bound by the body's own FROM or
     * JOIN on a chunk-family table). A survivor that still names one, a listed overload that no longer does, and a listed name with a missing
     * overload each fail here.
     *
     * <p><b>What this does not see</b>, and is not meant to: a bare column ({@code SELECT collection FROM nexus.chunks}), {@code NEW.}/{@code OLD.},
     * USING and comma-join aliases, quoted identifiers, a schema-qualified {@code nexus.chunks.collection}, dynamic SQL. {@link
     * #theScanSeesAliasQualifiedReferencesOnly} plants a bare one and shows it passes unseen. The complete body check is Phase H's pg_proc test (plan
     * T2 nexus/rdr229-p41-plan-2026-12-05, Phase H and its amendment of 2026-12-05); this guard is the part that can be proved from the schema now.
     *
     * <p><b>It holds only before step 5.</b> Step 5 drops these 41 functions, so after it the second set is empty and the first is empty too (the
     * overloads are gone): when the K4 fixture switches to the real step-4/5 changesets this test is replaced by Phase H's check, and its going red
     * then is not a regression of this move.
     *
     * <p>{@code rdr229_restamp} is not in the set: its body lists the column names only as quoted data in a VALUES list and as a dynamic identifier
     * ({@code t.%2$I}) behind a guard that needs a NOT VALID CHECK of the table. {@link #rdr229RestampOnTheFourChunkFamilyTablesFindsNothingToFinish}
     * calls it on each of the four tables instead of reading its body.
     */
    @Test
    void theFunctionsNamingADroppedColumnThroughAnAlias_areTheDispositionsNameKeptAndNoCallerSignatures_beforeStep5() throws Exception {
        Set<String> names = new TreeSet<>();
        for (String line : resourceText(DISPOSITIONS).lines().filter(l -> !l.isBlank() && !l.startsWith("#")).toList()) {
            String[] f = line.split("\t", -1);
            if (f[0].equals("function") && (f[3].equals("name-kept") || f[3].equals("no-caller"))) {
                names.add(f[1].trim().replaceFirst("^nexus\\.", ""));
            }
        }
        assertThat(names).as("non-vacuity: 38 name-kept functions and the three hybrid_search no-caller ones").hasSize(41)
            .contains("hybrid_search_384", "hybrid_search_768", "hybrid_search_1024");

        var definitions = PgCatalogProbes.functionDefinitionsIn(ctx, "nexus");
        Set<String> expected = new TreeSet<>();
        for (String identity : definitions.keySet()) {
            if (names.contains(identity.substring(0, identity.indexOf('(')))) {
                expected.add(identity);
            }
        }
        TreeMap<String, Set<String>> naming = new TreeMap<>();
        int examined = 0;
        for (var d : definitions.values()) {
            var parsed = P41DropMoveDefinitionTest.parse(d.definition() + ";");
            if (parsed.isEmpty()) {
                continue;
            }
            examined++;
            Set<String> hits = aliasQualifiedReferences(parsed);
            if (!hits.isEmpty()) {
                naming.put(d.identity(), hits);
            }
        }
        assertThat(examined).as("non-vacuity: the live nexus functions were parsed").isGreaterThan(200);
        assertThat(expected.size()).as("non-vacuity: every listed name has at least one live signature").isGreaterThanOrEqualTo(names.size());
        assertThat(naming.keySet()).as("signatures whose body names a dropped column through an alias, with the references: %s", naming)
            .isEqualTo(expected);
    }

    /** The {@code <alias>.collection} and {@code <alias>.source_collection} references of {@code parsed} where the alias binds a chunk-family table. */
    static Set<String> aliasQualifiedReferences(List<P41DropMoveDefinitionTest.Stmt> parsed) {
        Set<String> hits = new TreeSet<>();
        for (var stmt : parsed) {
            Set<String> aliases = P41DropMoveDefinitionTest.chunkFamilyAliases(stmt.bodyWords());
            for (String w : stmt.bodyWords()) {
                String bare = w.toLowerCase(Locale.ROOT);
                int dot = bare.lastIndexOf('.');
                if (dot > 0 && aliases.contains(bare.substring(0, dot)) && (bare.endsWith(".collection") || bare.endsWith(".source_collection"))) {
                    hits.add(w);
                }
            }
        }
        return hits;
    }

    /**
     * The scan's reach, pinned from a planted file ({@code rdr229/p41-guard-planted-bodies.sql}): an alias-qualified reference is seen; a bare column
     * of the same table is NOT (a documented limit, see the guard's javadoc: Phase H's pg_proc test closes it).
     */
    @Test
    void theScanSeesAliasQualifiedReferencesOnly() throws Exception {
        var planted = P41DropMoveDefinitionTest.parse(resourceText("rdr229/p41-guard-planted-bodies.sql"));
        var byName = new TreeMap<String, Set<String>>();
        for (var stmt : planted) {
            byName.put(stmt.object(), aliasQualifiedReferences(List.of(stmt)));
        }
        assertThat(byName.keySet()).as("non-vacuity: the planted file defines both bodies").containsExactly("planted_bare", "planted_qualified");
        assertThat(byName.get("planted_qualified")).as("an alias-qualified reference is seen").containsExactly("c.collection");
        assertThat(byName.get("planted_bare")).as("a bare column of a chunk-family table is not seen: the documented limit").isEmpty();
    }

    // ── rdr229_restamp ────────────────────────────────────────────────────────────────────────────────────────

    /**
     * {@code rdr229_restamp} lists the four dropped columns as data and reads one dynamically ({@code t.%2$I}) once it finds a NOT VALID listed CHECK of
     * its table, so reading its body proves nothing. Called on each of the four tables after the real drop it answers at the third guard (the stamp
     * move of the table is registered and complete, so the first two guards pass), saying no CHECK of the table is NOT VALID, and raises nothing.
     * The check that each guard was passed is the text: each guard has its own.
     */
    @Test
    void rdr229RestampOnTheFourChunkFamilyTablesFindsNothingToFinish() {
        List<String> family = new ArrayList<>(List.of("chunks"));
        family.addAll(ChunkFamily.FOREIGN_KEY_TABLES);
        assertThat(family).as("non-vacuity: four tables").hasSize(4);
        for (String table : family) {
            String answer = ctx.select(DSL.function(DSL.name("nexus", "rdr229_restamp"), org.jooq.impl.SQLDataType.VARCHAR, DSL.val(table)))
                .fetchOne(0, String.class);
            assertThat(answer).as("rdr229_restamp('%s') after the drop", table)
                .startsWith("not registered: no CHECK of " + table + " is NOT VALID").endsWith("so there is nothing to finish");
        }
    }

    /**
     * A NOT VALID listed CHECK of a table whose name column the drop took away. {@code chunks_collection_id_not_null} is a listed CHECK of chunks
     * (kind NOT_NULL), so once it is NOT VALID the function gets past its third guard, and its probe loop then reaches the NAME_ID row of chunks,
     * which probes {@code t.collection}: a column the real drop removed. Before vectors-092-1 that raised 42703 ("column t.collection does not
     * exist"); now the loop skips a row whose name column is absent from the live table and the function refuses in words: the table lost a name
     * column, so there is nothing to stamp by name, and the CHECK that is still NOT VALID (named) needs VALIDATE CONSTRAINT, because its id column
     * survives. Nothing is registered. The CHECK is validated again afterwards, in a finally that adds its own failure to the test's as a
     * suppressed exception, so the rest of the class sees the store the drop left and a failed restore never hides the failure of the test.
     * (The function is vectors-092-1; it was vectors-091-1 until the rebase onto develop's reembed changeset.)
     */
    @Test
    void rdr229RestampOnChunksWithItsIdNotNullCheckNotValidAfterTheDropRefusesAndNamesTheCheckToValidate() throws Exception {
        String check = "chunks_collection_id_not_null";
        Table<?> chunks = DSL.table(DSL.name("nexus", "chunks"));
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("premise: chunks lost its name column").isFalse();
        assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("non-vacuity: the CHECK is validated before the plant").isTrue();
        int movesBefore = ctx.fetchCount(DSL.table(DSL.name("nexus", "data_moves")));
        Throwable failure = null;
        try {
            ctx.alterTable(chunks).dropConstraint(DSL.name(check)).execute();
            PgContainerHelper.runSuperuserTestChangelog(su, CHUNKS_IDNN_PLANT, CHUNKS_IDNN_BOOKKEEPING, Map.of());
            assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("non-vacuity: the planted CHECK is NOT VALID").isFalse();
            String answer = ctx.select(DSL.function(DSL.name("nexus", "rdr229_restamp"), org.jooq.impl.SQLDataType.VARCHAR, DSL.val("chunks")))
                .fetchOne(0, String.class);
            assertThat(answer).as("rdr229_restamp('chunks') with a NOT VALID CHECK and no name column")
                .startsWith("not registered: chunks has lost a name column").contains(check).contains("VALIDATE CONSTRAINT");
            assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "data_moves")))).as("nothing was registered").isEqualTo(movesBefore);
        } catch (Throwable x) {
            failure = x;
        } finally {
            try {
                if (!PgCatalogProbes.constraintExists(ctx, check)) {
                    PgContainerHelper.runSuperuserTestChangelog(su, CHUNKS_IDNN_PLANT, CHUNKS_IDNN_BOOKKEEPING, Map.of());
                }
                PgContainerHelper.validateConstraintStandalone(su, chunks, check);
                assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("the CHECK is back, validated, as the drop left it").isTrue();
            } catch (Throwable restore) {
                if (failure == null) {
                    failure = restore;
                } else {
                    failure.addSuppressed(restore);
                }
            }
        }
        if (failure != null) {
            throw failure instanceof AssertionError ae ? ae : new AssertionError(failure);
        }
    }

    private static String resourceText(String name) throws IOException {
        try (InputStream in = P41DropMoveStep2LegsIntegrationTest.class.getClassLoader().getResourceAsStream(name)) {
            assertThat(in).as("resource " + name).isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }
}
