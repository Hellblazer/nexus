// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.jooq.nexus.Routines;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.1 step 5, Phase F fix round (nexus-p2m1x.35; bob's I1 and S2): each of the eight conjuncts of the {@code vectors-095} precondition holds the changeset back on its own.
 * <p>The store is the one the real path leaves, with step 4 applied (it applied at a first boot while a duplicate live tuple held step 5 back). Each test breaks exactly one conjunct,
 * boots again (a real Liquibase run, which retries the changeset and records nothing when its precondition fails) and asserts step 5 is still unrecorded and the registry unchanged, then
 * repairs the conjunct. The last test boots once more with every conjunct repaired: step 5 applies, which is the control for all the others (a store that held for any other reason
 * would not have applied). Deleting any one conjunct from the changeset's check turns its test red, because the boot then applies step 5 over the broken store.
 * <ol>
 *   <li>the registry's stamp move is complete; 2. the name-key drop move; 3. the P4.1 drop move;</li>
 *   <li>no foreign key references the registry's name column; 5. the registry's id CHECK is validated;</li>
 *   <li>all eleven step-4 ids are recorded; 7. none of the thirteen step-4 name columns is there;</li>
 *   <li>no duplicate live tuple.</li>
 * </ol>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step5PreconditionIntegrationTest {

    private static final String TENANT = "step5-precondition";
    private static final String STAMP = "rdr229-stamp-catalog_collections";
    private static final List<String[]> NAME_COLUMNS = List.of(
        new String[] {"taxonomy_centroids", "collection"}, new String[] {"document_aspects", "collection"}, new String[] {"topics", "collection"},
        new String[] {"taxonomy_meta", "collection"}, new String[] {"document_highlights", "collection"}, new String[] {"canary_query_ring", "collection"},
        new String[] {"aspect_extraction_queue", "collection"}, new String[] {"catalog_documents", "physical_collection"},
        new String[] {"chash_remap", "source_collection"}, new String[] {"chash_remap", "target_collection"}, new String[] {"pdf_pipeline", "collection"},
        new String[] {"reembed_jobs", "source_collection"}, new String[] {"reembed_jobs", "target_collection"});

    private static final Table<?> DATA_MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL = DSL.field(DSL.name("label"), String.class);
    private static final Field<OffsetDateTime> COMPLETED_AT = DSL.field(DSL.name("completed_at"), OffsetDateTime.class);
    private static final Table<?> CHANGELOG = DSL.table(DSL.name("public", "databasechangelog"));
    private static final Field<String> CHANGELOG_ID = DSL.field(DSL.name("id"), String.class);
    private static final Field<String> EXECTYPE = DSL.field(DSL.name("exectype"), String.class);

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        P41Step5Support.bootRealPost2(su);
        // a duplicate live tuple: the unique index that refuses one is dropped, so the duplicates conjunct is the only thing that can hold step 5 back at the first boot
        PgContainerHelper.dropIndex(su, "nexus", "catalog_collections_live_tuple_uq");
        row(1_300_001L, "pre-dup-a");
        row(1_300_002L, "pre-dup-b");
        P41Step5Support.migrate(su);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private void row(long id, String name) {
        ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "pre-dup-owner")   // one owner: the same live tuple
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "bge-base-en-v15-768").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
    }

    private boolean recorded() {
        return ctx.fetchExists(DSL.selectOne().from(CHANGELOG).where(CHANGELOG_ID.eq(P41Step5Support.STEP5_ID)));
    }

    /** Boots again with the store as the test left it, and asserts step 5 did not apply and the registry is as it was: the precondition held. */
    private void stillWaits(String why) throws Exception {
        P41Step5Support.migrate(su);
        assertThat(recorded()).as("step 5 stays unrecorded: %s", why).isFalse();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by")).as("superseded_by is still a column: %s", why).isTrue();
        assertThat(keyOf("catalog_collections_pk")).as("and the key is still the name key: %s", why).isEqualTo("PRIMARY KEY (tenant_id, name)");
    }

    private String keyOf(String conname) {
        return PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.table().equals("catalog_collections") && c.conname().equals(conname)).findFirst().orElseThrow().definition();
    }

    private OffsetDateTime completedAt(String label) {
        return ctx.select(COMPLETED_AT).from(DATA_MOVES).where(LABEL.eq(label)).fetchOne(COMPLETED_AT);
    }

    private void setCompletedAt(String label, OffsetDateTime at) {
        assertThat(ctx.update(DATA_MOVES).set(COMPLETED_AT, at).where(LABEL.eq(label)).execute()).as("the move %s is there to plant", label).isEqualTo(1);
    }

    @Test
    @Order(1)
    void aDuplicateLiveTuple_holdsStep5BackAtTheBoot_andLeavesTheRegistryAsItWas() throws Exception {
        assertThat(recorded()).as("step 5 is not recorded").isFalse();
        // Phase F: the name-lookup functions changeset is valid on the pre-step-5 shape too: it applied at this boot while step 5 waited, superseded_by is still a column, and its bodies run there
        assertThat(ctx.fetchExists(CHANGELOG, CHANGELOG_ID.eq(P41Step5Support.NAME_LOOKUP_ID))).as("the functions changeset is recorded though step 5 is not").isTrue();
        assertThat(Routines.catalogCollectionDocOwner(ctx.configuration(), TENANT, "pre-dup-a")).as("the rewritten function runs on the pre-step-5 shape (the label's one live row has no documents)").isNull();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by")).as("and superseded_by is still a column").isTrue();
        assertThat(keyOf("catalog_collections_pk")).as("and the key is still the name key").isEqualTo("PRIMARY KEY (tenant_id, name)");
        assertThat(PgCatalogProbes.indexExists(ctx, "nexus", "catalog_collections_live_tuple_uq")).as("the planted drop of the tuple index was not undone by a waiting step 5").isFalse();
        stillWaits("the duplicate live tuple");
        ctx.deleteFrom(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(1_300_002L)).execute();
    }

    @Test
    @Order(2)
    void eachOfTheThreeMovesIncomplete_holdsItBack() throws Exception {
        for (String label : List.of(STAMP, P41Step5Support.NAME_KEY_DROP, P41Step5Support.DROP)) {
            OffsetDateTime was = completedAt(label);
            assertThat(was).as("non-vacuity: %s is complete before the plant", label).isNotNull();
            setCompletedAt(label, null);
            stillWaits(label + " is not complete");
            setCompletedAt(label, was);
        }
    }

    @Test
    @Order(3)
    void aForeignKeyOnTheRegistrysName_holdsItBack() throws Exception {
        Table<?> t = DSL.table(DSL.name("nexus", "nx_step5_precondition_fk"));
        ctx.createTable(t).column(DSL.name("tenant_id"), SQLDataType.CLOB).column(DSL.name("name"), SQLDataType.CLOB)
            .constraint(DSL.foreignKey(DSL.name("tenant_id"), DSL.name("name")).references(DSL.name("nexus", "catalog_collections"), DSL.name("tenant_id"), DSL.name("name")))
            .execute();
        stillWaits("a foreign key references the registry's name column");
        ctx.dropTable(t).execute();
    }

    @Test
    @Order(4)
    void aNotValidIdCheck_holdsItBack() throws Exception {
        // jOOQ cannot add a CHECK NOT VALID; the catalog row is what the precondition reads (the step-4 tests plant it the same way)
        setCheckValidated(false);
        stillWaits("the registry's id CHECK is not validated");
        setCheckValidated(true);
    }

    private void setCheckValidated(boolean validated) {
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var nsp = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        int n = ctx.update(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .set(DSL.field(DSL.name("convalidated"), Boolean.class), validated)
            .where(DSL.field(DSL.name("conname"), String.class).eq("catalog_collections_superseded_by_id_check"))
            .and(DSL.field(DSL.name("conrelid")).eq(DSL.select(DSL.field(DSL.name("c", "oid"))).from(cls).join(nsp)
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus")).and(DSL.field(DSL.name("c", "relname"), String.class).eq("catalog_collections"))))
            .execute();
        assertThat(n).as("the id CHECK is there to plant").isEqualTo(1);
    }

    @Test
    @Order(5)
    void aStep4IdNotRecorded_holdsItBack() throws Exception {
        String id = "rdr229-p41-step4-topics";
        assertThat(ctx.update(CHANGELOG).set(EXECTYPE, "FAILED").where(CHANGELOG_ID.eq(id)).execute()).as("the step-4 id is there to plant").isEqualTo(1);
        stillWaits(id + " is not recorded as applied");
        ctx.update(CHANGELOG).set(EXECTYPE, "EXECUTED").where(CHANGELOG_ID.eq(id)).execute();
    }

    @Test
    @Order(6)
    void theNameLookupFunctionsChangesetNotRecorded_holdsItBack() throws Exception {
        // Phase F: step 5 lets a label be reused, so it must not open while a registry-by-label function still looks it up unqualified (vectors-095's functions changeset)
        String id = P41Step5Support.NAME_LOOKUP_ID;
        assertThat(ctx.update(CHANGELOG).set(EXECTYPE, "FAILED").where(CHANGELOG_ID.eq(id)).execute()).as("non-vacuity: the functions changeset is recorded at the first boot, so there is a row to plant").isEqualTo(1);
        stillWaits(id + " is not recorded as applied");
        ctx.update(CHANGELOG).set(EXECTYPE, "EXECUTED").where(CHANGELOG_ID.eq(id)).execute();
    }

    @Test
    @Order(7)
    void eachOfTheThirteenNameColumnsBack_holdsItBack() throws Exception {
        List<String> absentTables = new ArrayList<>();
        int planted = 0;
        for (String[] tc : NAME_COLUMNS) {
            Table<?> t = DSL.table(DSL.name("nexus", tc[0]));
            boolean tableThere = ctx.fetchExists(DSL.table(DSL.name("pg_catalog", "pg_tables")),
                DSL.field(DSL.name("schemaname"), String.class).eq("nexus").and(DSL.field(DSL.name("tablename"), String.class).eq(tc[0])));
            if (!tableThere) {
                absentTables.add(tc[0]);
                continue;
            }
            ctx.alterTable(t).addColumn(DSL.name(tc[1]), SQLDataType.CLOB).execute();
            stillWaits(tc[0] + "." + tc[1] + " is back");
            ctx.alterTable(t).dropColumn(DSL.name(tc[1])).execute();
            planted++;
        }
        assertThat(absentTables).as("the one table the chain has already retired has no column to plant (its tuple stays in the check for a store that still has it)")
            .containsExactly("aspect_extraction_queue");
        assertThat(planted).as("non-vacuity: every other tuple of the thirteen was planted").isEqualTo(NAME_COLUMNS.size() - absentTables.size()).isEqualTo(12);
    }

    @Test
    @Order(8)
    void withEveryConjunctRepaired_theNextBootAppliesStep5() throws Exception {
        P41Step5Support.migrate(su);
        assertThat(recorded()).as("the control: with every plant repaired the duplicate was the only thing that had held step 5 back, and nothing else did").isTrue();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by")).isFalse();
    }
}
