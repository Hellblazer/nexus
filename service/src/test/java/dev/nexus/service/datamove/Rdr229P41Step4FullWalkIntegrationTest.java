// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgCatalogProbes.ColumnRow;
import dev.nexus.service.PgCatalogProbes.FunctionDefinition;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.datamove.Rdr229P41Step4ChangesetsIntegrationTest.Tbl;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.db.TenantExportParityBridge;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35, final-commit list c and d): the whole of step 4 on a real boot, against the store the fixture and the changesets
 * each shape.
 *
 * <p>Store R is {@link Rdr229PostDropSchemaFixture}'s POST2 with the drop move planted complete, migrated by the real Liquibase ({@code SchemaMigrator}): the
 * eleven changesets apply at that one boot. Store F is the fixture's POST5, the shape the post-drop tests of the other phases stand on.
 * <ul>
 *   <li>c1: every id of {@code p41-restart-changesets.txt} is in {@code databasechangelog} as EXECUTED, RERAN or MARK_RAN, and the restart entry that asked for them
 *       before the boot has nothing left to ask for ({@code p41RestartNeeded()} false).</li>
 *   <li>c2: the indexes and constraints that went are exactly those whose definition names a dropped column, and those that came are exactly the promoted keys
 *       (a drop of a column takes every index and constraint on it silently, so what <i>else</i> went is the question).</li>
 *   <li>c3: no function body still names a dropped column of a step-4 table, but the ones the test lists with their reason (DROP COLUMN does not look into a body).</li>
 *   <li>d: the fixture's {@code step4ElevenTables} shape equals the changesets' on every column (type, nullability, default), index, constraint and trigger of the
 *       eleven tables.</li>
 *   <li>e: the registry parity checks of {@code TenantExportRegistryParityTest} that read triggers, keys and references find nothing wrong on the shaped store for
 *       these tables.</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step4FullWalkIntegrationTest {

    private static final String SCHEMA = "nexus";
    private static final String DROP = "rdr229-p41-drop";

    private record Held(String kind, String table, String name, String definition) {
        String key() {
            return kind + " " + table + "." + name;
        }
    }

    private PostgreSQLContainer<?> pgR;
    private PostgreSQLContainer<?> pgF;
    private Connection suR;
    private Connection suF;
    private DSLContext r;
    private DSLContext f;
    private List<Held> before;
    private List<Held> after;
    private Set<String> leavesAndTables;
    private Map<String, FunctionDefinition> functionsBefore;
    private CompletionCheck.Result askedBefore;

    @BeforeAll
    void bootAndWalkOneStoreAndShapeTheOther() throws Exception {
        pgR = BootedSchema.startContainer();
        suR = pgR.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(suR);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, suR);
        r = DSL.using(suR, SQLDialect.POSTGRES);
        plantTheCompletedDropMove();
        leavesAndTables = tablesAndLeaves(r);
        before = held(r);
        functionsBefore = PgCatalogProbes.functionDefinitionsIn(r, SCHEMA);
        askedBefore = evaluate(r);
        migrate();
        after = held(r);

        pgF = BootedSchema.startContainer();
        suF = pgF.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(suF);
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

    // -- c1 ------------------------------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void everyListedIdIsRecordedAsApplied_andTheRestartEntryAsksForNothingAfterTheBoot() {
        Set<String> listed = P41RestartChangesets.fromResource();
        assertThat(listed).as("non-vacuity: the restart list holds the eleven step-4 ids").hasSizeGreaterThanOrEqualTo(11);
        assertThat(askedBefore.p41RestartNeeded()).as("non-vacuity: before the boot the drop move is complete and the listed changesets are unrecorded: a restart is asked for").isTrue();
        Map<String, String> exectypes = new TreeMap<>();
        r.select(DSL.field(DSL.name("id"), String.class), DSL.field(DSL.name("exectype"), String.class)).from(DSL.table(DSL.name("public", "databasechangelog")))
            .fetch().forEach(row -> exectypes.put(row.value1(), row.value2()));
        for (String id : listed) {
            assertThat(exectypes).as("%s is in databasechangelog", id).containsKey(id);
            assertThat(exectypes.get(id)).as("%s is recorded as applied", id).isIn("EXECUTED", "RERAN", "MARK_RAN");
        }
        assertThat(evaluate(r).p41RestartNeeded()).as("every listed changeset applied at the one boot: no restart is asked for").isFalse();
    }

    // -- c2 ------------------------------------------------------------------------------------------------------------

    @Test
    @Order(2)
    void theIndexesAndConstraintsThatWentAreExactlyTheOnesThatNamedADroppedColumn_andTheOnesThatCameAreTheKeysPromoted() {
        Map<String, Held> was = byKey(before);
        Map<String, Held> is = byKey(after);
        assertThat(was).as("non-vacuity: the indexes and constraints of the eleven tables were read").hasSizeGreaterThan(30);
        Set<String> nameHolding = new TreeSet<>();
        for (Held h : before) {
            if (namesADroppedColumn(h)) nameHolding.add(h.key());
        }
        assertThat(nameHolding).as("non-vacuity: some indexes and constraints name a name column").hasSizeGreaterThan(10);
        // a key a hash partition keeps under the same name with another definition (its primary key, re-cloned from the parent's new one) went and came
        Set<String> went = new TreeSet<>(was.keySet());
        went.removeAll(is.keySet());
        Set<String> came = new TreeSet<>(is.keySet());
        came.removeAll(was.keySet());
        for (String key : was.keySet()) {
            if (is.containsKey(key) && !is.get(key).definition().equals(was.get(key).definition())) {
                went.add(key);
                came.add(key);
            }
        }

        // what went: every holder of a name, and the centroids' id UNIQUE and its partitions' clones (the primary key took their place), nothing else
        Set<String> expectedWent = new TreeSet<>(nameHolding);
        was.keySet().stream().filter(k -> CENTROIDS_ID_UNIQUE.matcher(k).matches()).forEach(expectedWent::add);
        assertThat(expectedWent).as("non-vacuity: the centroids' id UNIQUE and at least one partition clone are there to go")
            .anyMatch(k -> k.equals("constraint taxonomy_centroids.taxonomy_centroids_cid_uq")).anyMatch(k -> k.contains("_m") && k.endsWith("_cid_uq"));
        assertThat(went).as("what went: the indexes and constraints that held a name column, and the centroids' id UNIQUE").isEqualTo(expectedWent);

        // what came: the promoted primary keys (the constraint of each table whose name key was its primary key, over the replacement index already there), the
        // centroids' new primary key index, and its partitions' clones of it
        Set<String> expectedCame = new TreeSet<>();
        for (Tbl t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) {
            if (t.keyAfter() != null) expectedCame.add("constraint " + t.table() + "." + t.keyAfter().substring(0, t.keyAfter().indexOf(' ')));
        }
        expectedCame.add("index taxonomy_centroids.taxonomy_centroids_pk");
        is.keySet().stream().filter(k -> CENTROIDS_PARTITION_PKEY.matcher(k).matches()).forEach(expectedCame::add);
        assertThat(expectedCame).as("non-vacuity: a partition's primary key is among them").anyMatch(k -> k.contains("_m") && k.endsWith("_pkey"));
        assertThat(came).as("what came: the promoted primary keys").isEqualTo(expectedCame);

        // every other index and constraint of the eleven tables is unchanged
        for (String key : is.keySet()) {
            if (!came.contains(key)) {
                assertThat(is.get(key).definition()).as("%s survives unchanged", key).isEqualTo(was.get(key).definition());
            }
        }
    }

    private static final Pattern CENTROIDS_ID_UNIQUE = Pattern.compile("(?:constraint|index) taxonomy_centroids\\.taxonomy_centroids(?:_m[0-9a-f]{8})?_cid_uq");
    private static final Pattern CENTROIDS_PARTITION_PKEY = Pattern.compile("(?:constraint|index) taxonomy_centroids\\.taxonomy_centroids_m[0-9a-f]{8}_pkey");

    // -- c3 ------------------------------------------------------------------------------------------------------------

    /**
     * Functions that still contain a dropped column's name beside a step-4 table's, each with why that is not a read of the dropped column. DROP COLUMN does not look into
     * a body (late-bound): the P3.7 rename, the drop-move registration and Phase H's pg_proc test cover the readers; this is the walk's own scan, bare names included.
     */
    private static final Map<String, String> FUNCTION_ALLOWANCE = Map.of();

    @Test
    @Order(3)
    void noFunctionBodyNamesADroppedColumnOfAStep4TableUnlessItIsListedWithItsReason() {
        Map<String, FunctionDefinition> functions = PgCatalogProbes.functionDefinitionsIn(r, SCHEMA);
        assertThat(functions).as("non-vacuity: the functions of the schema were read").hasSizeGreaterThan(100);
        Set<String> dropped = new TreeSet<>();
        Set<String> tables = new TreeSet<>();
        for (Tbl t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) {
            tables.add(t.table());
            dropped.addAll(t.nameColumns());
        }
        assertThat(dropped).containsExactlyInAnyOrder("collection", "physical_collection", "source_collection", "target_collection");
        // a hand-made body that reads a dropped column of a step-4 table is found by the same scan (the scan can fail), a comment is not a read
        assertThat(readsOf("select collection from nexus.topics where id = 1", tables, dropped)).isNotEmpty();
        assertThat(readsOf("select t.source_collection from chash_remap t", tables, dropped)).isNotEmpty();
        assertThat(readsOf("execute format('select collection from nexus.topics')", tables, dropped)).as("a dynamic statement is a read").isNotEmpty();
        assertThat(readsOf("select collection_id from nexus.topics", tables, dropped)).isEmpty();
        assertThat(readsOf("select x from nexus.topics tp where tp.collection = 1", tables, dropped)).as("an alias of the table").isNotEmpty();
        assertThat(readsOf("select c.collection from nexus.chunks c, nexus.topics tp where tp.id = 1", tables, dropped)).as("another table's column, qualified").isEmpty();
        assertThat(readsOf("insert into nexus.topics (tenant_id, collection) values (1, 2)", tables, dropped)).as("an insert column list").isNotEmpty();
        assertThat(readsOf("-- the collection of the topics\nselect 1 /* collection topics */", tables, dropped)).as("comments are not reads").isEmpty();
        Map<String, List<String>> found = new TreeMap<>();
        functions.forEach((identity, def) -> {
            List<String> reads = readsOf(def.body(), tables, dropped);
            if (!reads.isEmpty()) found.put(identity, reads);
        });
        assertThat(found.keySet()).as("functions that name a dropped column beside a step-4 table's name, after the boot (each with where): only the listed ones\n%s", found)
            .isEqualTo(FUNCTION_ALLOWANCE.keySet());
        Map<String, List<String>> beforeFound = new TreeMap<>();
        functionsBefore.forEach((identity, def) -> {
            List<String> reads = readsOf(def.body(), tables, dropped);
            if (!reads.isEmpty()) beforeFound.put(identity, reads);
        });
        assertThat(beforeFound.keySet()).as("non-vacuity: before the boot the scan finds the W-B functions the changesets drop").hasSizeGreaterThanOrEqualTo(9);
    }

    // -- d -------------------------------------------------------------------------------------------------------------

    @Test
    @Order(4)
    void theFixturesStep4ShapeEqualsTheChangesetsOnEveryColumnIndexConstraintAndTrigger() {
        assertThat(columnShape(r)).as("non-vacuity: columns of the eleven tables read").hasSizeGreaterThan(50);
        assertThat(columnShape(f)).as("the fixture's columns (name, type, nullability) equal the changesets'").isEqualTo(columnShape(r));
        assertThat(byKey(held(f)).keySet()).as("the fixture's index and constraint names equal the changesets'").isEqualTo(byKey(after).keySet());
        Map<String, Held> fixture = byKey(held(f));
        Map<String, Held> real = byKey(after);
        for (String key : real.keySet()) {
            assertThat(fixture.get(key).definition()).as("%s: the definition", key).isEqualTo(real.get(key).definition());
        }
        assertThat(triggers(f)).as("the fixture's triggers on the eleven tables equal the changesets'").isEqualTo(triggers(r));
    }

    // -- e -------------------------------------------------------------------------------------------------------------

    @Test
    @Order(5)
    void theExportRegistryParityChecksAgreeOnTheShapedStoreExceptTheDeclaredNameColumnsAndForeignKeys() {
        assertThat(TenantExportParityBridge.liveTables(r)).as("non-vacuity: RLS tables read").isGreaterThan(40);
        Set<String> tables = new TreeSet<>();
        Rdr229P41Step4ChangesetsIntegrationTest.TABLES.forEach(t -> tables.add(t.table()));
        Map<String, List<String>> found = TenantExportParityBridge.mismatches(r, tables);
        assertThat(found.get("trigger")).as("the triggers: none declared, none live (the W-B trigger is dropped, the owner trigger's id form is the entry's)").isEmpty();
        assertThat(found.get("primaryKey")).as("the export keys: keyedFor reads the id where the name is gone").isEmpty();
        assertThat(found.get("reassignedId")).isEmpty();
        assertThat(found.get("softReference")).isEmpty();
        // What this step does NOT settle, pinned so the next phase sees it: five entries still DECLARE the name foreign key and seven the name columns
        // (fk("tenant_id,collection", "catalog_collections", "tenant_id,name"), the pk text and importComputed lists), which the restore reads to remap a collection by
        // name. They name columns this step drops; the entries change with the restore's own move to ids, not with the changesets (P4.1 phases G and H).
        assertThat(found.get("goneColumns")).as("entries that still name a dropped column").containsExactlyInAnyOrder("canary_query_ring.collection",
            "chash_remap.source_collection", "document_aspects.collection", "document_highlights.collection", "taxonomy_centroids.collection",
            "taxonomy_meta.collection", "topics.collection");
        assertThat(found.get("foreignKey")).as("entries that still declare the foreign key on the dropped name column")
            .extracting(line -> line.substring(0, line.indexOf(':'))).containsExactlyInAnyOrder("canary_query_ring", "document_aspects", "document_highlights",
                "taxonomy_meta", "topics");
        for (String line : found.get("foreignKey")) {
            String live = line.substring(line.indexOf("live "), line.indexOf(", entry "));
            String entry = line.substring(line.indexOf(", entry "));
            assertThat(live).as("the live side has only the id foreign key").doesNotContain("(tenant_id,name");
            assertThat(entry).as("the entry's extra is the name foreign key").contains("(tenant_id,name");
        }
    }

    // -- machinery -----------------------------------------------------------------------------------------------------

    private static final Set<String> NOT_AN_ALIAS = Set.of("set", "where", "on", "using", "values", "select", "join", "left", "right", "inner", "outer", "cross", "full",
        "for", "group", "order", "limit", "returning", "as", "from", "into", "and", "or", "when", "then", "else", "end", "loop", "do", "union", "except", "intersect",
        "natural", "lateral", "tablesample", "with", "is", "in", "not", "the");

    /**
     * Where a function body (comments removed, split into statements at {@code ;}) names a step-4 table as a whole word and, in the same statement, one of that
     * table's dropped columns as a whole word: bare, qualified by the table, or qualified by an alias the statement gives the table. Up to three snippets. A statement
     * that does not name the table cannot read its column, so a body that names the column of another table (a parameter, a literal key) is not a hit unless it also
     * names the table beside it; a bare name in a statement that names the table is a hit, since SQL resolves it to a column of a table in that statement.
     */
    static List<String> readsOf(String body, Set<String> tables, Set<String> dropped) {
        return readsOf(body, Rdr229P41Step4ChangesetsIntegrationTest.TABLES.stream().collect(java.util.stream.Collectors.toMap(Tbl::table, Tbl::nameColumns)), tables, dropped);
    }

    static List<String> readsOf(String body, Map<String, List<String>> columnsOf, Set<String> tables, Set<String> dropped) {
        String code = body.replaceAll("(?s)/\\*.*?\\*/", " ").replaceAll("--[^\\n]*", " ").toLowerCase(java.util.Locale.ROOT);
        List<String> out = new ArrayList<>();
        for (String statement : code.split(";")) {
            for (String table : tables) {
                if (!word(table).matcher(statement).find()) continue;
                Set<String> qualifiers = new TreeSet<>(Set.of(table));
                var alias = Pattern.compile("(?<![a-z0-9_])" + Pattern.quote(table) + "\\s+(?:as\\s+)?([a-z_][a-z0-9_]*)").matcher(statement);
                while (alias.find()) {
                    if (!NOT_AN_ALIAS.contains(alias.group(1))) qualifiers.add(alias.group(1));
                }
                for (String column : columnsOf.getOrDefault(table, List.of())) {
                    var m = word(column).matcher(statement);
                    while (m.find() && out.size() < 3) {
                        String before = statement.substring(0, m.start());
                        boolean qualified = before.endsWith(".");
                        String qualifier = "";
                        if (qualified) {
                            var q = Pattern.compile("([a-z_][a-z0-9_]*)\\.$").matcher(before);
                            qualifier = q.find() ? q.group(1) : "";
                        }
                        if (!qualified || qualifiers.contains(qualifier)) {
                            out.add(table + "." + column + ": " + statement.substring(Math.max(0, m.start() - 40), Math.min(statement.length(), m.end() + 40)).replaceAll("\\s+", " "));
                        }
                    }
                }
            }
        }
        return out;
    }

    private static Pattern word(String w) {
        return Pattern.compile("(?<![a-z0-9_])" + Pattern.quote(w) + "(?![a-z0-9_])");
    }

    private boolean namesADroppedColumn(Held h) {
        for (Tbl t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) {
            if (h.table().equals(t.table())) {
                return t.nameColumns().stream().anyMatch(c -> word(c).matcher(h.definition().toLowerCase(java.util.Locale.ROOT)).find());
            }
        }
        return false;
    }

    private Map<String, Held> byKey(List<Held> held) {
        Map<String, Held> out = new TreeMap<>();
        held.forEach(h -> out.put(h.key(), h));
        return out;
    }

    /** Every index and constraint of a step-4 table and of its partitions (named as the parent), with its rendered definition. */
    private List<Held> held(DSLContext ctx) {
        List<Held> out = new ArrayList<>();
        Map<String, String> parentOf = parentsOf(ctx);
        for (var i : PgCatalogProbes.indexesIn(ctx, List.of(SCHEMA))) {
            String table = parentOf.getOrDefault(i.table(), i.table());
            if (isStep4(table)) out.add(new Held("index", table, i.indexname(), i.indexdef()));
        }
        for (var c : PgCatalogProbes.constraintDefinitionsIn(ctx, List.of(SCHEMA))) {
            String table = parentOf.getOrDefault(c.table(), c.table());
            if (isStep4(table)) out.add(new Held("constraint", table, c.conname(), c.definition()));
        }
        return out;
    }

    private boolean isStep4(String table) {
        return Rdr229P41Step4ChangesetsIntegrationTest.TABLES.stream().anyMatch(t -> t.table().equals(table));
    }

    private Set<String> tablesAndLeaves(DSLContext ctx) {
        Set<String> out = new TreeSet<>(parentsOf(ctx).keySet());
        Rdr229P41Step4ChangesetsIntegrationTest.TABLES.forEach(t -> out.add(t.table()));
        return out;
    }

    /** Partition (or inheritance child) to its parent, for the parents that are step-4 tables. */
    private Map<String, String> parentsOf(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        var child = DSL.table(DSL.name("pg_catalog", "pg_class")).as("ch");
        var parent = DSL.table(DSL.name("pg_catalog", "pg_class")).as("pa");
        ctx.select(DSL.field(DSL.name("ch", "relname"), String.class), DSL.field(DSL.name("pa", "relname"), String.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_inherits")).as("i"))
            .join(child).on(DSL.field(DSL.name("ch", "oid")).eq(DSL.field(DSL.name("i", "inhrelid"))))
            .join(parent).on(DSL.field(DSL.name("pa", "oid")).eq(DSL.field(DSL.name("i", "inhparent"))))
            .fetch().forEach(row -> {
                if (isStep4(row.value2())) out.put(row.value1(), row.value2());
            });
        return out;
    }

    /** {@code table.column -> type, nullability} of the step-4 tables, in the column order of the table. */
    private Map<String, String> columnShape(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        for (ColumnRow c : PgCatalogProbes.columnsIn(ctx, List.of(SCHEMA))) {
            if (isStep4(c.table())) out.put(c.table() + "." + c.column(), c.dataType() + " nullable=" + c.isNullable());
        }
        return out;
    }

    private Map<String, String> triggers(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        Field<String> tgname = DSL.field(DSL.name("t", "tgname"), String.class);
        Field<String> relname = DSL.field(DSL.name("c", "relname"), String.class);
        Field<String> def = DSL.function("pg_get_triggerdef", String.class, DSL.field(DSL.name("t", "oid")));
        ctx.select(relname, tgname, def).from(DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("t"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tgrelid"))))
            .where(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
            .fetch().forEach(row -> {
                if (isStep4(row.get(relname))) out.put(row.get(relname) + "." + row.get(tgname), row.get(def));
            });
        return out;
    }

    private static CompletionCheck.Result evaluate(DSLContext ctx) {
        return CompletionCheck.evaluate(ctx, CompletionCheck.ReadSet.boot(), CompletionCheck.Gate3Source.NOT_INSTALLED, CompletionCheck.DIRECT, List.of(),
            CompletionCheck.LatchWriter.NONE, P35bChangesets.resource(), P41RestartChangesets.resource(), Instant.EPOCH);
    }

    private void plantTheCompletedDropMove() {
        r.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, DROP).set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + DROP + ":test")
            .set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
    }

    private void migrate() throws Exception {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(suR.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }
}
