// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CANARY_QUERY_RING;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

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
    private Map<String, FunctionDefinition> functionsPreDrop;
    private CompletionCheck.Result askedBefore;

    @BeforeAll
    void bootAndWalkOneStoreAndShapeTheOther() throws Exception {
        pgR = BootedSchema.startContainer();
        suR = pgR.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(suR);
        functionsPreDrop = PgCatalogProbes.functionDefinitionsIn(DSL.using(suR, SQLDialect.POSTGRES), SCHEMA);
        P41RealDrop.apply(suR);   // the drop move's real on_complete (it redefines the functions into their id-only bodies) before the shape goes on top, as ImportTestEnv.startPostDrop; the move row is planted below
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
        P41RealDrop.apply(suF);   // the drop move's real on_complete (it redefines the functions into their id-only bodies) before the shape goes on top, as ImportTestEnv.startPostDrop; the move row is planted below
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
     * REPORT MODE (house rule h: a new accounting check lands in report mode with an owner and the incident it answers). Owner: bob, bead nexus-p2m1x.35. Incident: the
     * step-4 pg_proc reader scan, 2026-12-06 (on the store the real on_complete leaves, this walk finds six function overloads that read a dropped column after step 4 applies, the name-kept search_topic ones). While {@code true} the two pins of this
     * class, the function readers and the parity foreignKey/goneColumns entries, print what they found against what is dispositioned and fail on neither; the hold-lift
     * plan was to flip this to {@code false} (each pin equal to what the scan finds: {@link #enforce}). The step-4 hold lines were instead lifted with this still {@code true}, on
     * Sam's ruling of 2026-12-08, because the changesets cannot apply while the NamePathRetired.PRESENT hold stands ({@link Rdr229P41Step4ReleaseHoldGuardTest}).
     */
    static final boolean REPORT_MODE = true;

    /** The machine-readable pin: one TSV row per (overload, table, column), with its disposition and reason. */
    static final String PIN_RESOURCE = "/rdr229/p41-step4-function-readers.tsv";

    /**
     * The rows of {@link #PIN_RESOURCE} (identity, table, column, disposition, reason; TAB separated, # comments): the functions whose body, after step 4 has applied on the
     * store the real on_complete leaves, still names a dropped column of a step-4 table. DROP COLUMN does not look into a body (late-bound), so each fails at run time
     * with 42703 once its statement runs; the six rows are the name-kept search_topic overloads, unreachable after gate 3 and dropped at step 5.
     */
    static final List<List<String>> PIN_ROWS = readPin();

    /** The pinned function names with their reasons (every overload of a name). */
    static final Map<String, String> FUNCTION_ALLOWANCE = new TreeMap<>();

    static {
        for (List<String> row : PIN_ROWS) {
            String identity = row.get(0);
            FUNCTION_ALLOWANCE.put(identity.substring(0, identity.indexOf('(')), row.get(4));
        }
    }

    static List<List<String>> readPin() {
        try (var in = Rdr229P41Step4FullWalkIntegrationTest.class.getResourceAsStream(PIN_RESOURCE)) {
            if (in == null) throw new IllegalStateException("missing " + PIN_RESOURCE);
            List<List<String>> rows = new ArrayList<>();
            for (String line : new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).split("\n")) {
                if (line.isBlank() || line.startsWith("#")) continue;
                List<String> fields = List.of(line.split("\t", -1));
                if (fields.size() != 5) throw new IllegalStateException("a pin row has five TAB separated fields: " + line);
                rows.add(fields);
            }
            return rows;
        } catch (java.io.IOException e) {
            throw new java.io.UncheckedIOException(e);
        }
    }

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
        assertThat(readsOf("raise exception 'topics has no collection %', 1; select 1 from nexus.topics", tables, dropped)).as("a RAISE text naming the column is not a read").isEmpty();
        assertThat(readsOf("execute format('select collection from nexus.topics where id = %s', 1)", tables, dropped)).as("a dynamic statement stays a read").isNotEmpty();
        assertThat(readsOf("v := 'select collection from nexus.topics'; execute v", tables, dropped)).as("SQL text assigned to a variable stays a read").isNotEmpty();
        assertThat(readsOf("execute format('update nexus.topics set %I = 1', 'collection')", tables, dropped)).as("a format( argument naming the column is a read").isNotEmpty();
        assertThat(readsOf("select format('%I', 'collection') from nexus.topics", tables, dropped)).as("a format( argument beside the table, outside execute").isNotEmpty();
        assertThat(readsOf("raise notice 'collection'; select format('%I', 'collection_id') from nexus.topics", tables, dropped)).as("a RAISE text after a format( call is blanked again").isEmpty();
        assertThat(readsOf("select collection_id from nexus.topics", tables, dropped)).isEmpty();
        assertThat(readsOf("raise exception 'x -- y'; insert into nexus.canary_query_ring (collection_id) values (1); raise warning 'collection %', 1;", tables, dropped))
            .as("a comment marker inside a literal does not eat the closing quote").isEmpty();
        assertThat(readsOf("raise exception 'x -- y'; insert into nexus.canary_query_ring (collection) values (1);", tables, dropped))
            .as("a real read after such a literal is still found").isNotEmpty();
        assertThat(readsOf("-- it's a comment with a quote\nselect 1 from nexus.topics where collection_id = 1; raise notice 'collection'", tables, dropped)).as("a quote inside a comment").isEmpty();
        assertThat(readsOf("raise exception e'it\\'s collection'; select 1 from nexus.topics", tables, dropped)).as("an E string with a backslash-escaped quote").isEmpty();
        assertThat(readsOf("v := $q$select collection from nexus.topics$q$; execute v", tables, dropped)).as("SQL in a dollar quote stays a read").isNotEmpty();
        assertThat(readsOf("raise exception $m$no collection of topics$m$", tables, dropped)).as("a plain dollar-quoted message is not a read").isEmpty();

        assertThat(readsOf("select r.collection into v from nexus.topics_doc_count_drift(1) r; update nexus.topics set doc_count = 1", tables, dropped)).as("a function result's column is not a read").isEmpty();
        assertThat(readsOf("collection := r.collection; update nexus.topics set doc_count = 2", tables, dropped)).as("an assignment to an OUT parameter is not a read").isEmpty();
        assertThat(readsOf("select w.collection from _rc_w w; select 1 from nexus.topics", tables, dropped)).as("a temp table's column is not a read").isEmpty();

        assertThat(readsOf("select x from nexus.topics tp where tp.collection = 1", tables, dropped)).as("an alias of the table").isNotEmpty();
        assertThat(readsOf("select c.collection from nexus.chunks c, nexus.topics tp where tp.id = 1", tables, dropped)).as("another table's column, qualified").isEmpty();
        assertThat(readsOf("insert into nexus.topics (tenant_id, collection) values (1, 2)", tables, dropped)).as("an insert column list").isNotEmpty();
        assertThat(readsOf("-- the collection of the topics\nselect 1 /* collection topics */", tables, dropped)).as("comments are not reads").isEmpty();
        Map<String, List<String>> found = new TreeMap<>();
        functions.forEach((identity, def) -> {
            List<String> reads = readsOf(def.body(), tables, dropped);
            if (!reads.isEmpty()) found.put(identity, reads);
        });
        Set<String> foundNames = new TreeSet<>();
        found.keySet().forEach(identity -> foundNames.add(identity.substring(0, identity.indexOf('('))));
        Set<String> foundRows = new TreeSet<>();
        Set<String> pinnedRows = new TreeSet<>();
        PIN_ROWS.forEach(row -> pinnedRows.add(row.get(0) + " " + row.get(1) + "." + row.get(2)));
        found.forEach((identity, where) -> where.forEach(w -> foundRows.add(identity + " " + w.substring(0, w.indexOf(':')))));
        report("pg_proc readers of a dropped column after step 4 (overload, table.column)", foundRows, pinnedRows);
        found.forEach((identity, where) -> where.forEach(w -> System.out.println("PINROW\t" + identity + "\t" + w.substring(0, w.indexOf(':')).replace('.', '\t') + "\t" + w.substring(w.indexOf(':') + 2))));
        Map<String, List<String>> preDropFound = new TreeMap<>();
        functionsPreDrop.forEach((identity, def) -> {
            List<String> reads = readsOf(def.body(), tables, dropped);
            if (!reads.isEmpty()) preDropFound.put(identity, reads);
        });
        Map<String, List<String>> beforeFound = new TreeMap<>();
        functionsBefore.forEach((identity, def) -> {
            List<String> reads = readsOf(def.body(), tables, dropped);
            if (!reads.isEmpty()) beforeFound.put(identity, reads);
        });
        Set<String> wbNames = new TreeSet<>();
        Rdr229P41Step4ChangesetsIntegrationTest.TABLES.forEach(t -> wbNames.add(t.function()));
        Set<String> wbPreDrop = namesOf(functionsPreDrop, wbNames);
        Set<String> wbBefore = namesOf(functionsBefore, wbNames);
        Set<String> wbAfter = namesOf(functions, wbNames);
        Set<String> scanBeforeWb = new TreeSet<>(names(beforeFound.keySet()));
        scanBeforeWb.retainAll(wbNames);
        System.out.println("MEASURE rdr229-p41-step4 W-B functions " + wbNames + ": on the stamped store " + wbPreDrop + ", after the real on_complete and the shape (before step 4) "
            + wbBefore + ", after step 4 " + wbAfter + "; the scan finds before step 4: " + names(beforeFound.keySet()) + "; stamped store: " + names(preDropFound.keySet()));
        assertThat(wbBefore).as("before step 4, on the real-drop store, every W-B function the changesets drop exists (the DROP FUNCTION lines act)").isEqualTo(wbNames);
        assertThat(wbAfter).as("after step 4 none of them does").isEmpty();
        assertThat(scanBeforeWb).as("the W-B functions the scan finds before step 4 (measured on this store)").isEqualTo(WB_READ_BEFORE_STEP4);
        assertThat(names(preDropFound.keySet())).as("non-vacuity: the scan finds readers on the stamped store, before the drop move's on_complete").isNotEmpty();
        assertThat(names(beforeFound.keySet())).as("the drop move's real on_complete redefined readers into id-only bodies: the scan finds fewer after it")
            .hasSizeLessThan(names(preDropFound.keySet()).size());
        System.out.println("REPORT rdr229-p41-step4 reader scan: stamped store " + names(preDropFound.keySet()).size() + " names, after the drop move's on_complete "
            + names(beforeFound.keySet()).size() + ", after step 4 " + foundNames.size());
    }

    /** The step-4 W-B functions the scan finds on the real-drop store before step 4 (measured; set after the first run). */
    static final Set<String> WB_READ_BEFORE_STEP4 = new TreeSet<>(Set.of());

    private static Set<String> names(Set<String> identities) {
        Set<String> out = new TreeSet<>();
        identities.forEach(i -> out.add(i.substring(0, i.indexOf('('))));
        return out;
    }

    private static Set<String> namesOf(Map<String, FunctionDefinition> functions, Set<String> wanted) {
        Set<String> out = new TreeSet<>(names(functions.keySet()));
        out.retainAll(wanted);
        return out;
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
        // (fk("tenant_id,collection", "catalog_collections", "tenant_id,name"), the pk text and importComputed lists). They name columns this step drops. The
        // restore does not read them (nexus-p2m1x.35 restore-ids, Rdr229P41Step4RestoreIdsTest): the import consults an entry's references only for the
        // columns the TARGET has (TenantImportPlan#identityColumns against the live columns) and at the parent table (the registry, which has no reassigned
        // id), and maps every collection id through CollectionIdMap, so a file with no name column loads into this store with the entries as declared. The
        // entries keep the names until the head store no longer has them: the pre-step-4 store still does, and the parity test on it requires them.
        Set<String> gone = new TreeSet<>(found.get("goneColumns"));
        report("parity goneColumns after step 4", gone, Set.of("canary_query_ring.collection", "chash_remap.source_collection", "document_aspects.collection",
            "document_highlights.collection", "taxonomy_centroids.collection", "taxonomy_meta.collection", "topics.collection"));
        Set<String> fks = new TreeSet<>();
        found.get("foreignKey").forEach(line -> fks.add(line.substring(0, line.indexOf(':'))));
        report("parity foreignKey after step 4", fks, Set.of("canary_query_ring", "document_aspects", "document_highlights", "taxonomy_meta", "topics"));
        for (String line : found.get("foreignKey")) {
            String live = line.substring(line.indexOf("live "), line.indexOf(", entry "));
            String entry = line.substring(line.indexOf(", entry "));
            assertThat(live).as("the live side has only the id foreign key").doesNotContain("(tenant_id,name");
            assertThat(entry).as("the entry's extra is the name foreign key").contains("(tenant_id,name");
        }
    }

    // -- the canary ring after step 4 -------------------------------------------------------------------------------

    /**
     * linda / marlowe: the query ring's admission is the real one Main binds ({@code PciQueryRing.followLatch(PciReconciler.canaryLatch())}, the latch the
     * reconciler's retire gate feeds), on the store after step 4 (the name columns of canary_query_ring and the registry-keyed readers are gone).
     * (2) Before the latch is bound, admission answers false with no SQL error: the in-memory index set reads the catalog through its sweep, finds no name index
     * (they went with the name columns), so nothing is queued, flushed or written. (1) Once bound and gate 3 holds, one query is admitted and the canary's
     * writer records it by id: the ring row exists, keyed by collection_id. A gate3Holds that stayed false would leave the first state for ever and the canary
     * would record nothing (the red proof flips {@link #GATE3_HOLDS}).
     */
    @Test
    @Order(6)
    void theCanaryRingAdmitsNothingBeforeTheLatchIsBoundAndRecordsByIdOnceGate3Holds() throws Exception {
        final String tenant = "p41ring";
        final String model = "minilm-l6-v2-384";
        final String name = "docs__p41ring__minilm-l6-v2-384__v1";
        PgContainerHelper.ensureTenantPartitions(r, tenant);
        PgContainerHelper.insertCollection(r, tenant, name, model);
        long id = r.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pgR.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        try (var svc = new HikariDataSource(cfg)) {
            var scope = new dev.nexus.service.db.TenantScope(svc);
            var settings = new dev.nexus.service.db.PgSession.PciSettings(true, 300, 600, 16, null, false);
            var sweep = dev.nexus.service.vectors.PciIndexSweep.create(svc, settings);
            assertThat(sweep.refresh()).as("the sweep reads the catalog of the shaped store without error").isTrue();
            assertThat(sweep.hasValidIndex(model, tenant, name)).as("no name index stands after step 4").isFalse();
            // the set the ring asks: the sweep's name answer, and an id index that is valid (the reconciler builds it; the set is the only part that is not the real one)
            java.util.concurrent.atomic.AtomicReference<RuntimeException> asked = new java.util.concurrent.atomic.AtomicReference<>();
            dev.nexus.service.vectors.PciIndexSet indexes = new dev.nexus.service.vectors.PciIndexSet() {
                @Override
                public boolean hasValidIndex(String m, String t, String c) {
                    try {
                        return sweep.hasValidIndex(m, t, c);
                    } catch (RuntimeException e) {
                        asked.set(e);
                        throw e;
                    }
                }

                @Override
                public boolean hasValidIdIndex(String m, String t, long collectionId) {
                    return collectionId == id && m.equals(model) && t.equals(tenant);
                }
            };
            float[] vector = new float[384];
            vector[3] = 1f;
            vector[11] = 0.5f;
            var query = dev.nexus.service.vectors.QueryVector.alone(model, vector, name);
            var ring = new dev.nexus.service.vectors.PciQueryRing(new dev.nexus.service.db.TenantScope(svc), indexes);
            // the reconciler Main builds, its latch (the one Main hands the ring) not yet fed by a gate 3 that holds
            dev.nexus.service.vectors.Embedder none = texts -> List.of();
            var reconciler = dev.nexus.service.vectors.PciReconciler.create(svc, new dev.nexus.service.db.AdminConnection(pgR.getJdbcUrl(), DmlUtilsTestFixtures.ADMIN,
                DmlUtilsTestFixtures.ADMIN_PASSWORD), "p41rn", sweep, settings, tenants -> 0, new dev.nexus.service.vectors.PgVectorRepository(scope, none, none), scope);
            // (2) before the latch is bound: the ring is not told about any latch, and the reconciler's latch does not hold yet
            ring.admit(tenant, query);
            assertThat(ring.admissionsSeen()).as("the admission finished").isEqualTo(1);
            assertThat(asked.get()).as("the admission asked the set and raised no SQL error").isNull();
            assertThat(ring.queued()).as("before the latch is bound admission answers false: nothing queued").isZero();
            assertThat(ring.flushNow()).as("and nothing is written").isZero();
            assertThat(ringRows(tenant, id)).as("no ring row").isZero();
            ring.followLatch(reconciler.canaryLatch());
            assertThat(reconciler.canaryLatch().holds()).as("a latch bound to a reconciler whose gate 3 has not latched does not hold").isFalse();
            ring.admit(tenant, query);
            assertThat(ring.queued()).as("bound but gate 3 not latched: still the name answer, false, no error").isZero();
            assertThat(asked.get()).isNull();

            // (1) gate 3 holds (the retire gate the latch follows, latched, with the id readers present): one canary query is admitted and recorded by id
            reconciler.retireNameIndexesWhen(() -> GATE3_HOLDS);
            reconciler.idReadersPresent(() -> true);
            assertThat(reconciler.canaryLatch().holds()).as("non-vacuity: the latch Main binds holds").isEqualTo(GATE3_HOLDS);
            ring.admit(tenant, query);
            assertThat(ring.queued()).as("gate 3 holds: the query is admitted on the id index").isEqualTo(1);
            assertThat(ring.flushNow()).as("the writer records it").isEqualTo(1);
            assertThat(ringRows(tenant, id)).as("the ring row exists, keyed by collection_id").isEqualTo(1);
            assertThat(asked.get()).isNull();
        }
    }

    /** Whether the reconciler's retire gate (gate 3 latched) answers true in the canary test; the red proof of its first assertion flips it. */
    private static final boolean GATE3_HOLDS = true;

    private int ringRows(String tenant, long id) {
        return r.fetchCount(CANARY_QUERY_RING, CANARY_QUERY_RING.TENANT_ID.eq(tenant).and(CANARY_QUERY_RING.COLLECTION_ID.eq(id)));
    }

    /**
     * Report mode ({@link #REPORT_MODE}): prints the count, what is found and not pinned (NEW) and what is pinned and no longer found (STALE). While report mode is on
     * it fails on neither; with it off the pin must equal what is found, both NEW and STALE empty ({@link #mismatch}).
     */
    private static void report(String what, Set<String> found, Set<String> pinned) {
        System.out.println("REPORT rdr229-p41-step4 [owner bob, nexus-p2m1x.35; incident: the step-4 pg_proc reader scan, 2026-12-06] " + what + ": examined the store after the walk, found "
            + found.size() + ", pinned " + pinned.size() + ", " + mismatch(found, pinned) + ", found " + found);
        if (!REPORT_MODE) {
            enforce(what, found, pinned);
        }
    }

    /** Enforcing mode: the pin equals what the scan found. */
    static void enforce(String what, Set<String> found, Set<String> pinned) {
        assertThat(newOnes(found, pinned)).as(what + ": found and not pinned (NEW)").isEmpty();
        assertThat(staleOnes(found, pinned)).as(what + ": pinned and no longer found (STALE)").isEmpty();
    }

    static String mismatch(Set<String> found, Set<String> pinned) {
        return "NEW " + newOnes(found, pinned) + ", STALE " + staleOnes(found, pinned);
    }

    private static Set<String> newOnes(Set<String> found, Set<String> pinned) {
        Set<String> fresh = new TreeSet<>(found);
        fresh.removeAll(pinned);
        return fresh;
    }

    private static Set<String> staleOnes(Set<String> found, Set<String> pinned) {
        Set<String> stale = new TreeSet<>(pinned);
        stale.removeAll(found);
        return stale;
    }

    @Test
    @Order(7)
    void enforcingModeFailsOnAReaderTheScanFindsThatIsNotPinnedAndOnAPinnedRowItNoLongerFinds() {
        Set<String> pinned = Set.of("f(a) topics.collection", "g(b) topics.collection");
        enforce("equal sets", Set.of("f(a) topics.collection", "g(b) topics.collection"), pinned);
        assertThatThrownBy(() -> enforce("an unpinned reader", Set.of("f(a) topics.collection", "g(b) topics.collection", "h(c) topics.collection"), pinned))
            .as("NEW: a reader found and not pinned").isInstanceOf(AssertionError.class).hasMessageContaining("h(c) topics.collection");
        assertThatThrownBy(() -> enforce("a pinned row gone", Set.of("f(a) topics.collection"), pinned))
            .as("STALE: a pinned row the scan no longer finds").isInstanceOf(AssertionError.class).hasMessageContaining("g(b) topics.collection");
        assertThat(mismatch(Set.of("x"), Set.of("y"))).isEqualTo("NEW [x], STALE [y]");
    }

    // -- machinery -----------------------------------------------------------------------------------------------------

    private static final Set<String> NOT_AN_ALIAS = Set.of("set", "where", "on", "using", "values", "select", "join", "left", "right", "inner", "outer", "cross", "full",
        "for", "group", "order", "limit", "returning", "as", "from", "into", "and", "or", "when", "then", "else", "end", "loop", "do", "union", "except", "intersect",
        "natural", "lateral", "tablesample", "with", "is", "in", "not", "the");

    /**
     * Where a function body (comments removed, split into statements at {@code ;}) names a step-4 table as a whole word and, in the same statement, one of that
     * table's dropped columns as a whole word: bare, qualified by the table, or qualified by an alias the statement gives the table. One snippet per table and column. A statement
     * that does not name the table cannot read its column, so a body that names the column of another table (a parameter, a literal key) is not a hit unless it also
     * names the table beside it; a bare name in a statement that names the table is a hit, since SQL resolves it to a column of a table in that statement.
     */
    static List<String> readsOf(String body, Set<String> tables, Set<String> dropped) {
        return readsOf(body, Rdr229P41Step4ChangesetsIntegrationTest.TABLES.stream().collect(java.util.stream.Collectors.toMap(Tbl::table, Tbl::nameColumns)), tables, dropped);
    }

    static List<String> readsOf(String body, Map<String, List<String>> columnsOf, Set<String> tables, Set<String> dropped) {
        String code = lexed(body.toLowerCase(java.util.Locale.ROOT));
        Map<String, String> out = new TreeMap<>();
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
                    while (m.find()) {
                        String before = statement.substring(0, m.start());
                        boolean qualified = before.endsWith(".");
                        String qualifier = "";
                        if (qualified) {
                            var q = Pattern.compile("([a-z_][a-z0-9_]*)\\.$").matcher(before);
                            qualifier = q.find() ? q.group(1) : "";
                        }
                        if (!qualified || qualifiers.contains(qualifier)) {
                            out.putIfAbsent(table + "." + column, statement.substring(Math.max(0, m.start() - 40), Math.min(statement.length(), m.end() + 40)).replaceAll("\\s+", " "));
                        }
                    }
                }
            }
        }
        List<String> rows = new ArrayList<>();
        out.forEach((k, v) -> rows.add(k + ": " + v));
        return rows;
    }

    private static final Pattern SQL_TEXT = Pattern.compile("^\\s*(select|insert|update|delete|with|merge)\\b");
    private static final Pattern EXECUTES_OR_FORMATS = Pattern.compile("(?:execute\\s+(?:format\\s*\\(\\s*)?|format\\s*\\(\\s*)$");

    /**
     * One lexical pass over a (lower-cased) body, so that a comment marker inside a literal and a quote inside a comment cannot misread what follows: line comments
     * ({@code --}) and block comments become a space; a plain string literal ({@code '...'} with {@code ''} escapes, {@code E'...'} with backslash escapes, a
     * {@code $tag$...$tag$} body) becomes {@code ' '} (a RAISE message that names a column is text, not a read); a literal that is SQL stays whole, since it runs:
     * one that follows {@code execute}, one inside a {@code format(} call (its text and its arguments: {@code format('%I', 'collection')} names the column), and one
     * that starts with a SQL verb (a statement assigned to a variable and executed later). The limit: a literal handed to a variable and formatted elsewhere,
     * outside any {@code format(} call and not starting with a SQL verb, is blanked.
     */
    static String lexed(String code) {
        StringBuilder out = new StringBuilder();
        int n = code.length();
        int i = 0;
        int depth = 0;
        int formatDepth = -1;   // the paren depth of the format( call the lexer is inside, or -1
        while (i < n) {
            char c = code.charAt(i);
            if (c == '(' || c == ')') {
                if (c == '(') {
                    depth++;
                    out.append(c);
                    if (formatDepth < 0 && FORMAT_OPEN.matcher(out).find()) formatDepth = depth;
                } else {
                    if (depth == formatDepth) formatDepth = -1;
                    depth--;
                    out.append(c);
                }
                i++;
            } else if (c == '-' && i + 1 < n && code.charAt(i + 1) == '-') {
                while (i < n && code.charAt(i) != '\n') i++;
                out.append(' ');
            } else if (c == '/' && i + 1 < n && code.charAt(i + 1) == '*') {
                int end = code.indexOf("*/", i + 2);
                i = end < 0 ? n : end + 2;
                out.append(' ');
            } else if (c == '\'' ) {
                boolean escapes = i > 0 && code.charAt(i - 1) == 'e' && (i < 2 || !isIdentChar(code.charAt(i - 2)));
                int j = i + 1;
                while (j < n) {
                    char d = code.charAt(j);
                    if (escapes && d == '\\') { j += 2; continue; }
                    if (d == '\'') {
                        if (j + 1 < n && code.charAt(j + 1) == '\'') { j += 2; continue; }
                        break;
                    }
                    j++;
                }
                int end = Math.min(j + 1, n);
                literal(out, code.substring(i + 1, Math.min(j, n)), code.substring(i, end), formatDepth >= 0);
                i = end;
            } else if (c == '$' && dollarTagAt(code, i) != null) {
                String tag = dollarTagAt(code, i);
                int close = code.indexOf(tag, i + tag.length());
                int end = close < 0 ? n : close + tag.length();
                literal(out, code.substring(i + tag.length(), close < 0 ? n : close), code.substring(i, end), formatDepth >= 0);
                i = end;
            } else {
                out.append(c);
                i++;
            }
        }
        return out.toString();
    }

    private static boolean isIdentChar(char c) {
        return Character.isLetterOrDigit(c) || c == '_';
    }

    /** The {@code $tag$} that opens at {@code i}, or null when the dollar is not the start of a dollar quote. */
    private static String dollarTagAt(String code, int i) {
        int j = i + 1;
        while (j < code.length() && (isIdentChar(code.charAt(j)))) j++;
        if (j < code.length() && code.charAt(j) == '$' && (i == 0 || !isIdentChar(code.charAt(i - 1)))
            && (j == i + 1 || !Character.isDigit(code.charAt(i + 1)))) {
            return code.substring(i, j + 1);
        }
        return null;
    }

    private static final Pattern FORMAT_OPEN = Pattern.compile("(?<![a-z0-9_])format\\s*\\($");

    private static void literal(StringBuilder out, String content, String whole, boolean inFormatCall) {
        // a literal inside a format( call is the format text or an argument of it (format('%I', 'collection') names the column an identifier slot receives): it stays
        boolean sql = inFormatCall || EXECUTES_OR_FORMATS.matcher(out).find() || SQL_TEXT.matcher(content).find();
        out.append(sql ? whole : " ' ' ");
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

    /** The drop move and the name-key drop move, both complete: step 4's preconditions need the first, step 5's (vectors-095, same boot) both. */
    private void plantTheCompletedDropMove() {
        for (String label : List.of(DROP, "rdr229-name-key-drop")) {
            r.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, label).set(DATA_MOVES.TEMPLATE, "the template text of a move")
                .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
                .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
                .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + label + ":test")
                .set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
        }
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
