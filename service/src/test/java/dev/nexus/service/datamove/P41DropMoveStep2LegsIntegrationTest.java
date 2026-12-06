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
 *       {@code catalog_reconcile_commit} write ids only, and the surviving W-B trigger of their table fills the name column.</li>
 *   <li>{@code catalog_documents_owner_to_collection}: a numeric tumbler on a code, docs or rdr collection derives the collection's owner.</li>
 *   <li>The step-5 guard: the functions whose body still names a column step 2 dropped are exactly the dispositions' name-kept and no-caller
 *       objects.</li>
 * </ul>
 *
 * <p>TODO (stage B, P4.0, nexus-p2m1x.34): the guard below says WHICH functions still name a dropped column, not that nothing calls them. What keeps
 * calls away from them until step 5 is the by-id routing of the engine's readers. Stage B's integration test proves that a byId route invokes none
 * of these functions; its class name is cited here before Phase C merges. Until then this guard is the half that can be proved from the schema.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveStep2LegsIntegrationTest {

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

    private static String resourceText(String name) throws IOException {
        try (InputStream in = P41DropMoveStep2LegsIntegrationTest.class.getClassLoader().getResourceAsStream(name)) {
            assertThat(in).as("resource " + name).isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }
}
