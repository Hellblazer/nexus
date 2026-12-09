// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import org.jooq.Condition;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.function.Predicate;

/**
 * RDR-229 P4.1 A4 item 2 (nexus-p2m1x.35): the live-label arbiter ({@link RegistryLive#liveArbiter}, used by {@code CollectionIdReads.liveLabelConflict}
 * and, with the quarantine term the tuple index carries, by the mint's {@code ON CONFLICT}) selects exactly the rows the unique index it infers constrains,
 * on both shapes of the store: before step 5 (catalog-053's index over {@code superseded_by = ''}, the column still there) and after it (the index over
 * {@code superseded_by_id IS NULL}). The index predicate is read from {@code pg_indexes}, never restated here, and evaluated over one row of each kind
 * (live, quarantine, and a tombstone of each); a predicate this test cannot evaluate fails it by name, so a changed index forces this test to learn it.
 *
 * <p>The ruling it pins: neither shape's live-label index excludes a quarantine row (a label is one live row's, quarantine or not), so the label arbiter has no
 * quarantine term; the tuple index does exclude it, and its arbiter carries the term ({@link CollectionMint#liveTupleArbiter}). On the pre-step-5 shape the
 * arbiter is {@code superseded_by = '' AND superseded_by_id IS NULL}: stricter than the index's text, equal to it on every row the registry CHECK
 * {@code catalog_collections_superseded_by_id_check} lets exist (which the four rows here are).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class RegistryLiveArbiterIndexTest {

    private static final String TENANT = "a4-arbiter";
    private static final String LABEL_INDEX = "idx_catalog_collections_live_label";
    private static final String TUPLE_INDEX = "catalog_collections_live_tuple_uq";

    private PostDropWriterEnv pre;
    private PostDropWriterEnv post5;

    @BeforeAll
    void boot() throws Exception {
        pre = PostDropWriterEnv.startPreDrop();
        post5 = PostDropWriterEnv.startBare();
    }

    @AfterAll
    void stop() {
        if (pre != null) pre.close();
        if (post5 != null) post5.close();
    }

    /** What the predicates read of a registry row. {@code supersededBy} is null where the column is gone. */
    private record Row(String kind, String supersededBy, Long supersededById, String state) { }

    private static boolean hasText(PostDropWriterEnv w) {
        return w.su(ctx -> ctx.fetchExists(ctx.selectOne().from(DSL.table(DSL.name("information_schema", "columns")))
            .where(DSL.field(DSL.name("table_schema"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("table_name"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("column_name"), String.class).eq("superseded_by"))));
    }

    /** One live row, one live quarantine row, and a tombstone of each, by id-era columns (and the text where the store still has it). */
    private int seq;

    private List<Row> seed(PostDropWriterEnv w, boolean text) {
        String n = String.valueOf(seq++);
        long successor = w.registry(TENANT, "knowledge__a4arb-succ" + n + "__minilm-l6-v2-384__v1", "arb-succ-owner" + n);
        long live = w.registry(TENANT, "knowledge__a4arb-live" + n + "__minilm-l6-v2-384__v1", "arb-live-owner" + n);
        long tomb = w.registry(TENANT, "knowledge__a4arb-tomb" + n + "__minilm-l6-v2-384__v1", "arb-tomb-owner" + n);
        long quar = quarantineRow(w, "quarantine-a4arb-q" + n, "arb-q-owner" + n);
        long quarTomb = quarantineRow(w, "quarantine-a4arb-qt" + n, "arb-qt-owner" + n);
        for (long t : new long[] {tomb, quarTomb}) {
            w.su(ctx -> {
                var u = ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
                if (text) {
                    u.set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "knowledge__a4arb-succ" + n + "__minilm-l6-v2-384__v1");
                }
                return u.where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(t)).execute();
            });
        }
        Map<Long, String> kinds = new LinkedHashMap<>();
        kinds.put(live, "live");
        kinds.put(quar, "quarantine-live");
        kinds.put(tomb, "tombstone");
        kinds.put(quarTomb, "quarantine-tombstone");
        List<Row> rows = new ArrayList<>();
        kinds.forEach((id, kind) -> w.su(ctx -> {
            var r = ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.LIFECYCLE_STATE)
                .from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne();
            String by = text ? ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY) : null;
            rows.add(new Row(kind, by, r.value1(), r.value2()));
            return null;
        }));
        return rows;
    }

    private long quarantineRow(PostDropWriterEnv w, String name, String owner) {
        return w.su(ctx -> ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "minilm-l6-v2-384").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "quarantine")
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId());
    }

    /** The WHERE of the index, as Postgres stores it. */
    private String predicateOf(PostDropWriterEnv w, String index) {
        String def = w.su(ctx -> ctx.select(DSL.field(DSL.name("indexdef"), String.class)).from(DSL.table(DSL.name("pg_indexes")))
            .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("indexname"), String.class).eq(index)).fetchOne(0, String.class));
        assertThat(def).as("non-vacuity: %s exists in this store", index).isNotNull().contains(" UNIQUE ").contains(" WHERE ");
        return def.substring(def.indexOf(" WHERE ") + " WHERE ".length());
    }

    /** The conjuncts of a predicate in one spelling: no quotes, qualifiers, parentheses or casts. */
    static List<String> atoms(String predicate) {
        String t = predicate.toLowerCase()
            .replaceAll("::(character varying|text|bigint|varchar)", "")
            .replace("\"", "").replace("(", " ").replace(")", " ")
            .replace("nexus.catalog_collections.", "").replace("catalog_collections.", "");
        List<String> atoms = new ArrayList<>();
        for (String a : t.split("\\s+and\\s+")) {
            atoms.add(a.trim().replaceAll("\\s+", " "));
        }
        return atoms;
    }

    private static Predicate<Row> evaluator(List<String> atoms) {
        return row -> atoms.stream().allMatch(a -> switch (a) {
            case "superseded_by = ''" -> row.supersededBy() != null && row.supersededBy().isEmpty();
            case "superseded_by_id is null" -> row.supersededById() == null;
            case "lifecycle_state <> 'quarantine'" -> !"quarantine".equals(row.state());
            default -> throw new AssertionError("this test cannot evaluate the predicate conjunct [" + a + "]: teach it, do not skip it");
        });
    }

    private String render(PostDropWriterEnv w, Condition c) {
        return w.scope.withTenant(TENANT, ctx -> ctx.render(c));
    }

    private static TreeSet<String> kindsOf(List<Row> rows, Predicate<Row> p) {
        TreeSet<String> kinds = new TreeSet<>();
        rows.stream().filter(p).forEach(r -> kinds.add(r.kind()));
        return kinds;
    }

    private void arbiterSelectsWhatTheIndexConstrains(PostDropWriterEnv w, boolean text, String index, Condition arbiter, String[] expectedKinds) {
        List<Row> rows = seed(w, text);
        List<String> indexAtoms = atoms(predicateOf(w, index));
        List<String> arbiterAtoms = atoms(render(w, arbiter));
        TreeSet<String> byIndex = kindsOf(rows, evaluator(indexAtoms));
        TreeSet<String> byArbiter = kindsOf(rows, evaluator(arbiterAtoms));
        assertThat(rows).as("non-vacuity: one row of each kind").hasSize(4);
        assertThat(byIndex).as("%s constrains (predicate %s)", index, indexAtoms).containsExactlyInAnyOrder(expectedKinds);
        assertThat(byArbiter).as("the arbiter %s selects the rows %s constrains", arbiterAtoms, index).isEqualTo(byIndex);
    }

    @Test
    void preStep5_theLabelArbiterSelectsTheRowsOfCatalog053sIndex() {
        assertThat(hasText(pre)).as("the shape under test: superseded_by is still there").isTrue();
        arbiterSelectsWhatTheIndexConstrains(pre, true, LABEL_INDEX, RegistryLive.liveArbiter(), new String[] {"live", "quarantine-live"});
    }

    @Test
    void preStep5_theTupleArbiterSelectsTheRowsOfTheTupleIndex() {
        arbiterSelectsWhatTheIndexConstrains(pre, true, TUPLE_INDEX, CollectionMint.liveTupleArbiter(), new String[] {"live"});
    }

    @Test
    void postStep5_theLabelArbiterSelectsTheRowsOfTheIdOnlyIndex() {
        assertThat(hasText(post5)).as("the shape under test: superseded_by is gone").isFalse();
        arbiterSelectsWhatTheIndexConstrains(post5, false, LABEL_INDEX, RegistryLive.liveArbiter(), new String[] {"live", "quarantine-live"});
    }

    @Test
    void postStep5_theTupleArbiterSelectsTheRowsOfTheTupleIndex() {
        arbiterSelectsWhatTheIndexConstrains(post5, false, TUPLE_INDEX, CollectionMint.liveTupleArbiter(), new String[] {"live"});
    }

    @Test
    void liveLabelConflict_isTheLabelArbiter_onBothShapes() {
        for (PostDropWriterEnv w : Arrays.asList(pre, post5)) {
            assertThat(render(w, CollectionIdReads.liveLabelConflict())).isEqualTo(render(w, RegistryLive.liveArbiter()));
        }
    }

    @Test
    void theAtomReaderSeesWhatPostgresPrints() {
        assertThat(atoms("((superseded_by_id IS NULL) AND ((lifecycle_state)::text <> 'quarantine'::text))"))
            .containsExactly("superseded_by_id is null", "lifecycle_state <> 'quarantine'");
        assertThat(atoms("(superseded_by = ''::text)")).containsExactly("superseded_by = ''");
    }
}
