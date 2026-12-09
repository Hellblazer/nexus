// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgCatalogProbes.FunctionDefinition;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.P41Step5Support.Overload;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionTupleIndexProbe;
import dev.nexus.service.db.LiveLabelIndexProbe;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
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
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Collectors;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): the registry changeset {@code rdr229-p41-step5-catalog_collections} of
 * {@code vectors-095-rdr229-p41-step5-registry.xml}, on a real boot.
 *
 * <p>Store R is the store the real path leaves ({@link P41Step5Support#bootRealPost2}: the real drop's {@code on_complete}, the POST2 shape, the drop move complete)
 * walked once by the real Liquibase tree, so step 4's eleven changesets and step 5's apply at that one boot (linda's Q2 ruling: step 5 is tested after the real drop
 * and step 4, with an empty recompile report). Store F is the fixture's POST5, and the registry shape is compared across the two: the fixture is what the writer tests of
 * the other phases stand on, so it must be the shape the changeset leaves.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step5ChangesetIntegrationTest {

    private static final String SCHEMA = "nexus";
    private static final String REGISTRY = "catalog_collections";
    private static final String PROBE = "nx_step5_probe";
    private static final String TENANT = "step5-tenant";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostgreSQLContainer<?> pgR;
    private PostgreSQLContainer<?> pgF;
    private Connection suR;
    private Connection suF;
    private DSLContext r;
    private DSLContext f;
    private Set<String> overloadsBefore;
    private Set<String> overloadsAfter;
    private Map<String, FunctionDefinition> functionsAfter;
    private PrimaryKey primaryKeyBefore;

    @BeforeAll
    void bootTheRealStoreWalkItAndShapeTheFixture() throws Exception {
        pgR = BootedSchema.startContainer();
        suR = pgR.createConnection("");
        P41Step5Support.bootRealPost2(suR);
        r = DSL.using(suR, SQLDialect.POSTGRES);
        overloadsBefore = overloads(r);
        primaryKeyBefore = primaryKey(r);
        P41Step5Support.migrate(suR);
        functionsAfter = PgCatalogProbes.functionDefinitionsIn(r, SCHEMA);
        overloadsAfter = overloads(r);

        pgF = BootedSchema.startContainer();
        suF = pgF.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(suF);
        P41RealDrop.apply(suF);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, suF);
        f = DSL.using(suF, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (suR != null) suR.close();
        if (suF != null) suF.close();
        if (pgR != null) pgR.stop();
        if (pgF != null) pgF.stop();
    }

    /** Every overload of schema nexus as {@code name(types)}, the parameter names removed. */
    private static Set<String> overloads(DSLContext ctx) {
        Set<String> out = new TreeSet<>();
        for (String key : PgCatalogProbes.functionDefinitionsIn(ctx, SCHEMA).keySet()) {
            int open = key.indexOf('(');
            out.add(key.substring(0, open) + "(" + P41Step5Support.typesOnly(key.substring(open + 1, key.lastIndexOf(')'))) + ")");
        }
        return out;
    }

    // -- the changeset applied ---------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void theChangesetIsRecordedAndTheRestartListNamesIt() {
        Field<String> id = DSL.field(DSL.name("id"), String.class);
        Field<String> exectype = DSL.field(DSL.name("exectype"), String.class);
        Field<String> file = DSL.field(DSL.name("filename"), String.class);
        var row = r.select(exectype, file).from(DSL.table(DSL.name("public", "databasechangelog"))).where(id.eq(P41Step5Support.STEP5_ID)).fetchOne();
        assertThat(row).as("step 5 is recorded in databasechangelog").isNotNull();
        assertThat(row.value1()).isIn("EXECUTED", "RERAN");
        assertThat(row.value2()).isEqualTo(P41Step5Support.STEP5_FILE);
        assertThat(P41RestartChangesets.fromResource()).as("the drop move's restart list asks for step 5 after it, as for step 4").contains(P41Step5Support.STEP5_ID);
    }

    @Test
    @Order(2)
    void theRegistryIsTheIdKeyedShape_theColumnAndItsCheckAreGone_theLabelAndTupleIndexesAreIdOnly() {
        assertThat(PgCatalogProbes.columnExists(r, SCHEMA, REGISTRY, "superseded_by")).as("superseded_by is dropped").isFalse();
        assertThat(PgCatalogProbes.columnExists(r, SCHEMA, REGISTRY, "superseded_by_id")).as("and its id twin stays").isTrue();
        assertThat(PgCatalogProbes.constraintExists(r, "catalog_collections_superseded_by_id_check")).as("the CHECK went with the column").isFalse();
        assertThat(PgCatalogProbes.constraintExists(r, "catalog_collections_tenant_name_model_uq")).as("the name-model UNIQUE is dropped").isFalse();
        Map<String, String> constraints = new TreeMap<>();
        PgCatalogProbes.constraintDefinitionsIn(r, List.of(SCHEMA)).stream().filter(c -> c.table().equals(REGISTRY))
            .forEach(c -> constraints.put(c.conname(), c.definition()));
        assertThat(constraints.get("catalog_collections_pk")).as("the primary key is the id key, under the same name").isEqualTo("PRIMARY KEY (tenant_id, collection_id)");

        String label = PgCatalogProbes.indexDef(r, SCHEMA, "idx_catalog_collections_live_label");
        assertThat(label).as("the live-label index is re-created under the same name").isNotNull().startsWith("CREATE UNIQUE").contains("INDEX idx_catalog_collections_live_label ON nexus.catalog_collections")
            .endsWith("USING btree (tenant_id, name) WHERE (superseded_by_id IS NULL)");
        String tuple = PgCatalogProbes.indexDef(r, SCHEMA, "catalog_collections_live_tuple_uq");
        assertThat(tuple).as("the live-tuple index is re-created under the same name").isNotNull().startsWith("CREATE UNIQUE").contains("INDEX catalog_collections_live_tuple_uq ON nexus.catalog_collections")
            .endsWith("(tenant_id, content_type, owner_id, embedding_model, model_version) WHERE ((superseded_by_id IS NULL) AND (lifecycle_state <> 'quarantine'::text))");
        assertThat(PgCatalogProbes.indexIsValid(r, "idx_catalog_collections_live_label")).isTrue();
        assertThat(PgCatalogProbes.indexIsValid(r, "catalog_collections_live_tuple_uq")).isTrue();
        assertThat(LiveLabelIndexProbe.INDEX).isEqualTo("idx_catalog_collections_live_label");
        assertThat(CollectionTupleIndexProbe.INDEX).isEqualTo("catalog_collections_live_tuple_uq");
        assertThat(PgCatalogProbes.indexExists(r, SCHEMA, "catalog_collections_pk")).as("the key's index is the new primary key's").isTrue();
        assertThat(PgCatalogProbes.indexDef(r, SCHEMA, "catalog_collections_pk")).endsWith("USING btree (tenant_id, collection_id)");
    }

    /** The registry's primary key as pg_constraint holds it: its name and its columns in key order (conkey resolved through pg_attribute). */
    record PrimaryKey(String name, List<String> columns) { }

    private static PrimaryKey primaryKey(DSLContext ctx) {
        Field<String> conname = DSL.field(DSL.name("con", "conname"), String.class);
        Field<Short[]> conkey = DSL.field(DSL.name("con", "conkey"), SQLDataType.SMALLINT.getArrayDataType());
        Field<Short> attnum = DSL.field(DSL.name("a", "attnum"), Short.class);
        Field<String> attname = DSL.field(DSL.name("a", "attname"), String.class);
        var rows = ctx.select(conname, conkey, attnum, attname)
            .from(DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("con"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("cl")).on(DSL.field(DSL.name("cl", "oid")).eq(DSL.field(DSL.name("con", "conrelid"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("cl", "relnamespace"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a")).on(DSL.field(DSL.name("a", "attrelid")).eq(DSL.field(DSL.name("con", "conrelid"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA))
            .and(DSL.field(DSL.name("cl", "relname"), String.class).eq(REGISTRY))
            .and(DSL.cast(DSL.field(DSL.name("con", "contype")), SQLDataType.VARCHAR).eq("p"))
            .and(attnum.gt((short) 0))
            .fetch();
        assertThat(rows).as("non-vacuity: the registry has a primary key to read").isNotEmpty();
        Map<Short, String> names = new TreeMap<>();
        rows.forEach(row -> names.put(row.get(attnum), row.get(attname)));
        List<String> columns = Arrays.stream(rows.get(0).get(conkey)).map(names::get).toList();
        return new PrimaryKey(rows.get(0).get(conname), columns);
    }

    /**
     * The key step 5 leaves, read from pg_constraint (contype 'p', conkey in key order): (tenant_id, collection_id), under the name it had, with the text column gone.
     * Before step 5 it is the name shape, so the assertion cannot pass on a store step 5 did not touch.
     */
    @Test
    @Order(4)
    void thePrimaryKeyIsExactlyTenantAndCollectionId_underItsOldName_andBeforeStep5ItWasTheNameShape() {
        assertThat(primaryKeyBefore).as("non-vacuity: before vectors-095 the key is the name shape")
            .isEqualTo(new PrimaryKey("catalog_collections_pk", List.of("tenant_id", "name")));
        PrimaryKey after = primaryKey(r);
        assertThat(after.name()).isEqualTo("catalog_collections_pk");
        assertThat(after.columns()).as("the key, in key order").containsExactly("tenant_id", "collection_id");
        assertThat(after).isNotEqualTo(primaryKeyBefore);
        assertThat(PgCatalogProbes.columnExists(r, SCHEMA, REGISTRY, "superseded_by")).as("superseded_by is absent").isFalse();
    }

    @Test
    @Order(3)
    void theRegistryShapeEqualsTheFixturesPost5() {
        assertThat(columns(r)).as("non-vacuity: columns read").hasSizeGreaterThan(10);
        assertThat(columns(r)).as("the fixture's POST5 registry columns equal the changeset's").isEqualTo(columns(f));
        assertThat(keys(r)).as("non-vacuity: indexes and constraints read").hasSizeGreaterThan(5);
        assertThat(keys(r)).as("the fixture's POST5 registry indexes and constraints equal the changeset's").isEqualTo(keys(f));
    }

    /**
     * The two unique indexes the name-lookup functions and the registry upserts lean on (live label, live tuple): {@code pg_get_indexdef} of each, read on the real walk's store after vectors-095, equals what the
     * fixture's own store holds after {@code Rdr229PostDropSchemaFixture.step5Registry} builds them. The fixture is what the other post-step-5 tests run on, so an index that differs here (a predicate, a column,
     * an operator class) would make those tests prove things about a shape the real walk does not leave.
     */
    @Test
    void theLiveLabelAndLiveTupleIndexDefinitionsEqualTheFixturesOwn() {
        for (String index : List.of("idx_catalog_collections_live_label", "catalog_collections_live_tuple_uq")) {
            String fromTheWalk = indexDefinition(r, index);
            String fromTheFixture = indexDefinition(f, index);
            assertThat(fromTheWalk).as("non-vacuity: %s exists after the real walk", index).isNotNull().contains("UNIQUE").contains("superseded_by_id IS NULL");
            assertThat(fromTheFixture).as("non-vacuity: %s exists on the fixture's store", index).isNotNull();
            assertThat(fromTheWalk).as("pg_get_indexdef of %s: the real walk equals the fixture's own", index).isEqualTo(fromTheFixture);
        }
    }

    private static String indexDefinition(DSLContext ctx, String indexName) {
        Field<String> relname = DSL.field(DSL.name("c", "relname"), String.class);
        Field<String> def = DSL.function("pg_get_indexdef", String.class, DSL.field(DSL.name("c", "oid")));
        return ctx.select(def)
            .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA)).and(relname.eq(indexName))
            .fetchOne(def);
    }

    private static Map<String, String> columns(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        for (var c : PgCatalogProbes.columnsIn(ctx, List.of(SCHEMA))) {
            if (c.table().equals(REGISTRY)) out.put(c.column(), c.dataType() + " nullable=" + c.isNullable());
        }
        return out;
    }

    private static Map<String, String> keys(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.indexesIn(ctx, List.of(SCHEMA)).stream().filter(i -> i.table().equals(REGISTRY)).forEach(i -> out.put("index " + i.indexname(), i.indexdef()));
        PgCatalogProbes.constraintDefinitionsIn(ctx, List.of(SCHEMA)).stream().filter(c -> c.table().equals(REGISTRY)).forEach(c -> out.put("constraint " + c.conname(), c.definition()));
        return out;
    }

    // -- the functions -----------------------------------------------------------------------------------------------

    @Test
    @Order(4)
    void theFortyFourOverloadsExistedBeforeAndAreGoneAfter_theByIdSevenArgumentOverloadsAndTheTwinsStay() {
        List<Overload> list = P41Step5Support.dropList();
        assertThat(list).hasSize(44);
        for (Overload o : list) {
            assertThat(overloadsBefore).as("non-vacuity: %s existed before step 5", o.identity()).contains(o.identity());
            assertThat(overloadsAfter).as("%s is dropped by step 5", o.identity()).doesNotContain(o.identity());
        }
        for (int dim : List.of(384, 768, 1024)) {
            String byId = "taxonomy_ann_query_" + dim + "(nexus.vector, text, boolean, integer, text, text, bigint)";
            assertThat(overloadsBefore).as("non-vacuity: the by-id overload existed").contains(byId);
            assertThat(overloadsAfter).as("D8: the by-id seven-argument overload of dimension %d survives step 5", dim).contains(byId);
        }
        Set<String> droppedNames = list.stream().map(Overload::name).collect(Collectors.toSet());
        long twins = overloadsAfter.stream().map(o -> o.substring(0, o.indexOf('(')))
            .filter(n -> n.endsWith("_by_id") && droppedNames.contains(n.substring(0, n.length() - "_by_id".length()))).count();
        assertThat(twins).as("the _by_id twins of the dropped functions survive (the id path every reader takes after gate 3)").isGreaterThanOrEqualTo(30);
        // the boot also ran step 4, which drops the <table>_name_from_id trigger functions of its eleven tables: nothing else left the schema but the 44
        Set<String> gone = new TreeSet<>(overloadsBefore);
        gone.removeAll(overloadsAfter);
        list.forEach(o -> gone.remove(o.identity()));
        assertThat(gone).as("beside the 44, only step 4's name_from_id trigger functions left").isNotEmpty().allMatch(o -> o.contains("_name_from_id()"));
        assertThat(overloadsAfter).as("and nothing was added").isSubsetOf(overloadsBefore);
    }

    @Test
    @Order(5)
    void noSqlLanguageFunctionOfTheStoreFailsToRecompileAfterStep4AndStep5() throws Exception {
        suR.setAutoCommit(true);
        PgContainerHelper.runSuperuserTestChangelog(suR, "db/changelog-test/db.changelog-test-step5-recompile-probe.xml",
            "databasechangelog_test_step5_recompile_probe", Map.of());
        Integer checked = r.select(DSL.function(DSL.name(PROBE, "recompile"), SQLDataType.INTEGER)).fetchOne(0, Integer.class);
        var rows = DSL.table(DSL.name(PROBE, "recompile_result"));
        Field<String> signature = DSL.field(DSL.name("signature"), String.class);
        Field<String> status = DSL.field(DSL.name("status"), String.class);
        Field<String> sqlstate = DSL.field(DSL.name("sqlstate"), String.class);
        Field<String> message = DSL.field(DSL.name("message"), String.class);
        List<String> failures = new ArrayList<>();
        for (var row : r.select(signature, status, sqlstate, message).from(rows).orderBy(signature).fetch()) {
            if ("fail".equals(row.value2())) failures.add(row.value1() + "  " + row.value3() + " " + row.value4());
        }
        System.out.println("REPORT rdr229-p41-step5 recompile probe: checked=" + checked + " failures=" + failures);
        assertThat(checked).as("non-vacuity: the probe re-created the LANGUAGE sql functions").isGreaterThan(50);
        assertThat(failures).as("the recompile report is empty after the real drop, step 4 and step 5").isEmpty();
    }

    // -- the registry accepts what step 5 is for ------------------------------------------------------------------------

    private long live(String name, String owner) {
        r.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
        return idOf(name, null);
    }

    /** The id of the row of the label: the live one, or (with {@code owner}) the one of that owner. */
    private long idOf(String name, String owner) {
        var q = r.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name));
        if (owner != null) {
            return q.and(CATALOG_COLLECTIONS.OWNER_ID.eq(owner)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        }
        return q.and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    @Test
    @Order(6)
    void aTombstoneAndANewLiveRowShareTenantLabelAndModel_aSecondLiveRowOfTheLabelAndADuplicateLiveTupleAreRefused() {
        long old = live("shared-label", "owner-old");
        long successor = live("shared-label-successor", "owner-successor");
        r.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(old)).execute();
        // D17: the tombstone no longer holds the label, so a new live row takes it, under the same model
        long fresh = live("shared-label", "owner-new");
        assertThat(fresh).isNotEqualTo(old);
        assertThat(r.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT), CATALOG_COLLECTIONS.NAME.eq("shared-label"))).as("two rows hold the label").isEqualTo(2);
        // the second live row of the label is refused by the id-only live-label index
        assertThatThrownBy(() -> live("shared-label", "owner-third")).isInstanceOf(DataAccessException.class).hasMessageContaining("idx_catalog_collections_live_label");
        // a second live collection of one tuple is refused by the id-only live-tuple index
        assertThatThrownBy(() -> live("another-label", "owner-new")).isInstanceOf(DataAccessException.class).hasMessageContaining("catalog_collections_live_tuple_uq");
    }

    // -- D8: the repository after the latch cannot reach the dropped text overload --------------------------------------------

    /**
     * D8 (linda, 2026-12-06): {@code TaxonomyCentroidRepository.java:270-290} calls the by-id overload when its {@code Gate3} holds and the six-argument text overload
     * otherwise. Step 5 drops the text overload, and the drop move requires the latch, so no install runs the text branch after it. Here, on the store step 5
     * left and as the service role: the latched repository answers (no hit, the table is empty) and an unlatched one fails 42883 on the text call, which is the proof
     * that the text overload is gone and that the latched branch never calls it.
     */
    @Test
    @Order(7)
    void afterTheLatchTheCentroidQueryTakesTheByIdOverload_andTheTextOverloadIsGone() throws Exception {
        String svcRole = "svc_step5_d8";
        suR.setAutoCommit(true);
        dev.nexus.service.PgContainerHelper.installTestObjectsAfterProductSchema(suR);
        dev.nexus.service.PgContainerHelper.bootstrapServiceRole(suR, svcRole, "svc_step5_d8_pass");
        dev.nexus.service.PgContainerHelper.ensureTenantPartitions(r, TENANT);
        String label = "knowledge__d8ann__bge-base-en-v15-768__v1";
        dev.nexus.service.PgContainerHelper.insertCollection(r, TENANT, label, MODEL);
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pgR.getJdbcUrl());
        cfg.setUsername(svcRole);
        cfg.setPassword("svc_step5_d8_pass");
        cfg.setMaximumPoolSize(2);
        try (var ds = new HikariDataSource(cfg)) {
            var scope = new TenantScope(ds);
            float[] query = new float[768];
            query[0] = 1f;
            assertThat(new TaxonomyCentroidRepository(scope, () -> true).annQuery(TENANT, query, label, false, 5))
                .as("latched: the by-id overload answers; the table holds no centroid").isEmpty();
            assertThatThrownBy(() -> new TaxonomyCentroidRepository(scope, () -> false).annQuery(TENANT, query, label, false, 5))
                .as("not latched: the text overload is gone, so the call fails; the drop move needs the latch, so this branch is not reachable after step 5")
                .isInstanceOf(DataAccessException.class).hasMessageContaining("taxonomy_ann_query_768");
        }
    }
}
