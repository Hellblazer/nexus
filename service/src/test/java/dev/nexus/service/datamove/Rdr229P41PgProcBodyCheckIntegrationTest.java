// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.PgCatalogProbes.FunctionDefinition;
import dev.nexus.service.Rdr229CompleteStamps;
import dev.nexus.service.datamove.Rdr229BodyScan.Dropped;
import dev.nexus.service.datamove.Rdr229BodyScan.Fn;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.DropColumn;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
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

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1, Phase H (nexus-p2m1x.35): the {@code pg_proc} body check that FAILS, on the store the real path leaves after step 5. The RDR's test paragraph (P4.1, "Test, run after
 * P4.1's last changeset") and Sam's ruling of 2026-12-10 (the failing check is Phase H's; {@code Rdr229P41Step4FullWalkIntegrationTest} keeps its report mode): this is not report mode.
 *
 * <p>The store is {@link P41Step5Support#bootRealPost2} followed by {@link P41Step5Support#migrate}: the stamped pre-drop store, the drop move's real {@code on_complete}, the POST2
 * shape, both moves planted complete, then the real Liquibase tree, which applies step 4's eleven changesets and step 5's two. (Not {@code SharedLabelTestBase.dropTheNameKeys}: that
 * drops the two name keys on the head schema and runs no drop move, so the columns and the old bodies stay.)
 *
 * <p>What it reads: {@code prosrc} of every function in schema {@code nexus} ({@link PgCatalogProbes#functionDefinitionsIn}), with each function's triggers from
 * {@code pg_trigger}. What fails it, with {@link Rdr229BodyScan} doing the reading:
 * <ul>
 *   <li>a body that references a column of {@link Rdr229PostDropSchemaFixture#dropList()} (table and column; {@code superseded_by} counted because the registry column is absent
 *       on this store), the four history name columns left out by name;</li>
 *   <li>a body that calls a function P4.1 drops: the 44 of {@code p41-step5-drop-list.tsv}, the 7 of {@code p41-drop-on-complete.sql} and the 11 {@code _name_from_id} of vectors-094;</li>
 *   <li>a scan that examined nothing, or fewer than the floors below (and the control: the same scan finds readers and callers on the store before the drop); a function of the
 *       dispositions file outside its {@code name-kept} and {@code no-caller} rows that the scan did not examine. The seven functions step 2 drops are asserted absent instead: no body is
 *       left to read. The RDR's test paragraph says every dispositioned function is examined; that sentence is not edited here, and the change to "examined or asserted absent" for
 *       those seven is being taken to Sam;</li>
 *   <li>a LANGUAGE sql function the server refuses to re-create from its own definition ({@code check_function_bodies = on}, the recompile probe of
 *       {@code P41PostDropRecompileReportIntegrationTest}): the text scan is heuristic, the server's name resolution is not.</li>
 * </ul>
 * The floors are fails, not report lines. Owner: tamsin (nexus-p2m1x.35). The incidents they answer: the nexus-moht0 vacuous-gate doctrine (a sweep that found nothing to check is a
 * failure, not a pass) and the pyrrho recompile incident of 2026-12-06 (a body reading a dropped column went unseen until it ran). Each floor is just under what chas measured on
 * 2026-12-13, so the alarm line is the floor itself; lowering one is Sam's call (RDR-258 rule (h)).
 *
 * <p>What the text scan does not see (the planted pairs of {@link Rdr229BodyScanTest} show what it does): {@code SELECT *} carried through a CTE or a derived table and then read as
 * {@code x.collection}; an {@code ON CONFLICT ON CONSTRAINT} (it names a constraint, not a column); a column read through a string key ({@code to_jsonb(NEW)->>'collection'},
 * {@code hstore}); a statement split at a {@code ;} inside a dynamic text; one record variable name reused for two tables; a literal built in pieces. The recompile probe covers the SQL
 * functions the server re-creates; a plpgsql body that reads a dropped column through one of these shapes is caught only when it runs. A composite-typed variable ({@code r nexus.topics;})
 * and a capitalised quoted alias ({@code "Tp".collection}) are read.
 *
 * <p>A hit is a real finding: it names the function, the line of its body and the statement. It is not dispositioned away here; a code fix comes first.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41PgProcBodyCheckIntegrationTest {

    private static final String SCHEMA = "nexus";
    private static final String DROP_ON_COMPLETE = "/db/rdr229/p41-drop-on-complete.sql";
    private static final String STEP4_CHANGELOG = "/db/changelog/vectors-094-rdr229-p41-step4-continue.xml";
    private static final Pattern DROP_FUNCTION = Pattern.compile("DROP\\s+FUNCTION\\s+(?:IF\\s+EXISTS\\s+)?nexus\\.([a-z0-9_]+)\\s*\\(", Pattern.CASE_INSENSITIVE);

    /** The floor of functions the scan must read (LANGUAGE sql and plpgsql): chas 2026-12-13 measured 128 of the 273 functions in the schema (the rest are extension C functions); a drop of the floor is a finding, not a number to move. */
    private static final int EXAMINED_FLOOR = 120;
    /** The floor of dropped overloads the left-over check must find on the store before the drop (measured 61 of the 62). */
    private static final int LEFT_OVER_CONTROL_FLOOR = 55;
    /** The floor of LANGUAGE sql functions the recompile probe must re-create after step 5 (measured 76; see the class javadoc for owner and incident). */
    private static final int RECOMPILED_FLOOR = 70;
    /** The floor of readers the same scan must find on the store before the drop (measured 102 of 189 functions, 30 of them callers of a dropped function). */
    private static final int CONTROL_READERS_FLOOR = 90;
    /** The floor of statements the scan must read in all (measured 2099 since the scope cut at LOOP, THEN and ELSE; 1647 before). */
    private static final int STATEMENTS_FLOOR = 2000;

    /** What one scan of a set of functions found. */
    private record Scanned(Map<String, Rdr229BodyScan.Result> byFunction, Set<String> examinedNames, int examined, int statements) {
        List<String> hitsOf(boolean calls) {
            List<String> out = new ArrayList<>();
            byFunction.forEach((identity, r) -> r.hits().forEach(h -> {
                if (h.what().startsWith("call:") == calls) out.add(identity + " line " + h.line() + ": " + h.what() + " in " + h.snippet());
            }));
            return out;
        }
    }

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private Map<String, FunctionDefinition> functions;
    private Map<String, Fn> triggers;
    private Dropped dropped;
    private List<DropColumn> dropList;
    private Scanned scanned;
    private List<P41Step5Support.Overload> droppedOverloads;
    private Set<String> droppedFunctionNames;
    private Set<String> step2Dropped;

    @BeforeAll
    void bootTheStoreAfterStep5AndScan() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        P41Step5Support.bootRealPost2(su);
        P41Step5Support.migrate(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        dropList = Rdr229PostDropSchemaFixture.dropList();
        functions = PgCatalogProbes.functionDefinitionsIn(ctx, SCHEMA);
        triggers = triggersOf(ctx);
        step2Dropped = dropsOf(DROP_ON_COMPLETE);
        droppedOverloads = droppedOverloads();
        droppedFunctionNames = new TreeSet<>();
        droppedOverloads.forEach(o -> droppedFunctionNames.add(o.name()));
        dropped = droppedOf(ctx, dropList, callsOf(droppedOverloads, functions));
        scanned = scanAll(functions, triggers, dropped);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    // -- the store ----------------------------------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void theStoreIsTheOneStep5Leaves_everyDropListColumnIsGoneAndTheTwoStep5ChangesetsAreRecorded() {
        List<String> still = new ArrayList<>();
        for (DropColumn c : dropList) {
            if (PgCatalogProbes.columnExists(ctx, SCHEMA, c.table(), c.column())) {
                still.add(c.table() + "." + c.column());
            }
        }
        assertThat(still).as("non-vacuity: this is the store after step 5, so no drop-list column is still there (the scan below would miss the ones that are)").isEmpty();
        assertThat(dropList).as("the design's drop list: 17 name columns and the registry's superseded_by").hasSize(18);
        int counted = dropped.columns().values().stream().mapToInt(Set::size).sum();
        assertThat(counted).as("every column of the drop list is counted: the registry's superseded_by too, because it is absent").isEqualTo(dropList.size());
        assertThat(dropped.columns().get("catalog_collections")).as("superseded_by is on the list once the registry changeset has run").contains("superseded_by");
        var id = DSL.field(DSL.name("id"), String.class);
        var exectype = DSL.field(DSL.name("exectype"), String.class);
        for (String changeset : List.of(P41Step5Support.STEP5_ID, P41Step5Support.NAME_LOOKUP_ID)) {
            var row = ctx.select(exectype).from(DSL.table(DSL.name("public", "databasechangelog"))).where(id.eq(changeset)).fetchOne();
            assertThat(row).as("%s is recorded in databasechangelog", changeset).isNotNull();
            assertThat(row.get(exectype)).as("%s applied", changeset).isIn("EXECUTED", "RERAN");
        }
    }

    @Test
    @Order(2)
    void theHistoryNameColumnsAreExcludedByNameAndAreNotOnTheDropList() throws IOException {
        Set<String> history = new TreeSet<>();
        for (String[] row : Rdr229CompleteStamps.checkRows()) {
            if (row[4].equals("HISTORY")) history.add(row[0] + "." + row[1]);
        }
        assertThat(history).as("the four history rows of p31-checks.tsv are the four the scan excludes by name").isEqualTo(new TreeSet<>(Rdr229BodyScan.HISTORY_COLUMNS));
        Set<String> listed = new TreeSet<>();
        dropList.forEach(c -> listed.add(c.table() + "." + c.column()));
        assertThat(listed).as("no history column is on the drop list").doesNotContainAnyElementsOf(history);
        assertThat(dropped.columns()).as("the scan does not list a history table").doesNotContainKeys("gc_audit", "relevance_log", "search_telemetry", "hook_failures");
    }

    // -- the check ----------------------------------------------------------------------------------------------------------------

    @Test
    @Order(3)
    void noFunctionBodyReferencesAColumnOfTheDropList() {
        assertThat(scanned.hitsOf(false)).as("a function whose body still names a dropped column (function, line, statement). A real hit is fixed in the function, not dispositioned here").isEmpty();
    }

    @Test
    @Order(4)
    void noFunctionBodyCallsAFunctionP41Drops_andNoneOfTheDroppedOverloadsIsLeftInTheSchema() {
        assertThat(scanned.hitsOf(true)).as("a function whose body still calls a dropped function (function, line, statement)").isEmpty();
        List<String> left = leftOver(droppedOverloads, functions);
        assertThat(left).as("a dropped overload still exists, so a body that calls it would not fail").isEmpty();
    }

    @Test
    @Order(5)
    void theThreeSourcesOfDroppedFunctionsAreWhatTheyAreCountedToBe_andTheNamesWithASurvivingOverloadAreTheThreeOfD8() throws IOException {
        Set<String> step5 = new TreeSet<>();
        P41Step5Support.dropList().forEach(o -> step5.add(o.name()));
        Set<String> step4 = dropsOf(STEP4_CHANGELOG);
        assertThat(P41Step5Support.dropList()).as("p41-step5-drop-list.tsv: 44 overloads").hasSize(44);
        assertThat(step2Dropped).as("p41-drop-on-complete.sql drops the three *_name_from_chunk and the four chunk-family *_name_from_id").hasSize(7);
        assertThat(step4).as("vectors-094 drops the eleven <table>_name_from_id").hasSize(11)
            .containsExactlyInAnyOrderElementsOf(Rdr229PostDropSchemaFixture.elevenNameFromIdFunctions());
        assertThat(droppedOverloads).as("44 + 7 + 11 overloads").hasSize(62);
        Set<String> all = new TreeSet<>(step5);
        all.addAll(step2Dropped);
        all.addAll(step4);
        assertThat(droppedFunctionNames).as("the names the call arm looks for are the union of the three").isEqualTo(all);
        // a name with a surviving overload is looked for by argument count, since a call of the survivor is not a call of the dropped one: the D8 case (linda 2026-12-06), the three
        // taxonomy_ann_query_<dim> TEXT overloads (six arguments) beside the by-id overloads of vectors-084 (seven)
        Set<String> ambiguous = new TreeSet<>();
        dropped.functions().forEach((name, arities) -> {
            if (!arities.isEmpty()) ambiguous.add(name);
        });
        assertThat(ambiguous).as("the names that still have an overload in the schema").containsExactlyInAnyOrder("taxonomy_ann_query_384", "taxonomy_ann_query_768", "taxonomy_ann_query_1024");
        ambiguous.forEach(n -> assertThat(dropped.functions().get(n)).as("%s: the dropped overload takes six arguments", n).containsExactly(6));
    }

    // -- what it examined -----------------------------------------------------------------------------------------------------------

    @Test
    @Order(6)
    void theScanExaminedAFloorOfFunctionsAndStatements() {
        System.err.printf("P41-PGPROC after step 5: functions_in_schema=%d examined=%d statements=%d dropped_names=%d column_pairs=%d%n",
            functions.size(), scanned.examined(), scanned.statements(), droppedFunctionNames.size(), dropped.columns().values().stream().mapToInt(Set::size).sum());
        assertThat(scanned.examined()).as("non-vacuity: functions read, LANGUAGE sql and plpgsql (zero is a failure)").isPositive();
        assertThat(scanned.examined()).as("the floor of examined functions").isGreaterThanOrEqualTo(EXAMINED_FLOOR);
        assertThat(scanned.statements()).as("the floor of statements the scan read").isGreaterThanOrEqualTo(STATEMENTS_FLOOR);
        long empty = scanned.byFunction().values().stream().filter(r -> r.statements() == 0).count();
        assertThat(empty).as("a function body that yielded no statement at all was not read").isZero();
    }

    @Test
    @Order(60)
    void theLanguagesTheScanSkipsAreTheCOnesAndTheTriggersResolvedToTheFunctionsOfTheSchema() {
        Set<String> skipped = new TreeSet<>();
        functions.values().forEach(f -> {
            if (!(f.language().equals("sql") || f.language().equals("plpgsql"))) skipped.add(f.language());
        });
        assertThat(skipped).as("a function of any other language than sql and plpgsql is not source: only C symbols and internal functions are skipped").isSubsetOf("c", "internal");
        assertThat(triggers).as("non-vacuity: the trigger map has entries").isNotEmpty();
        assertThat(functions.keySet()).as("every trigger function resolved to a function the scan reads (a key that matched none would leave NEW and OLD unattributed)").containsAll(triggers.keySet());
        assertThat(triggers.values().stream().filter(f -> !f.transitionAliases().isEmpty()).count())
            .as("at least one trigger function binds a transition table, so the transition arm has something to read on the real store").isPositive();
    }

    @Test
    @Order(7)
    void everyDispositionedFunctionOutsideNameKeptAndNoCallerWasExamined_andTheSevenStep2DroppedAreAbsent() throws IOException {
        Set<String> outside = new TreeSet<>();
        for (String line : P41Step5Support.lines(P41Step5Support.DISPOSITIONS)) {
            String[] f = line.split("\t", -1);
            if (f[0].equals("function") && !f[3].equals("name-kept") && !f[3].equals("no-caller")) outside.add(f[1].substring(f[1].indexOf('.') + 1));
        }
        assertThat(outside).as("the dispositions file has 57 functions outside its name-kept and no-caller rows").hasSize(57);
        Set<String> gone = new TreeSet<>(outside);
        gone.retainAll(step2Dropped);
        assertThat(gone).as("seven of them are the functions step 2 drops: the three *_name_from_chunk and the four chunk-family *_name_from_id").hasSize(7);
        Set<String> survivors = new TreeSet<>(outside);
        survivors.removeAll(step2Dropped);
        assertThat(survivors).as("the survivors: 57 less the 7").hasSize(50);
        Set<String> present = new TreeSet<>();
        functions.keySet().forEach(identity -> present.add(identity.substring(0, identity.indexOf('('))));
        assertThat(present).as("the seven are absent from the schema").doesNotContainAnyElementsOf(gone);
        Set<String> notExamined = new TreeSet<>(survivors);
        notExamined.removeAll(scanned.examinedNames());
        assertThat(notExamined).as("a survivor the scan did not examine (absent, or neither LANGUAGE sql nor plpgsql)").isEmpty();
    }

    // -- the check can fail ---------------------------------------------------------------------------------------------------------

    @Test
    @Order(8)
    void theSameScanFindsAPlantedReaderATriggerFunctionAndACallerOfADroppedFunction_andNotTheirCleanTwins() {
        String callee = dropped.functions().entrySet().stream().filter(e -> e.getValue().isEmpty()).map(Map.Entry::getKey).sorted().findFirst().orElseThrow();
        Map<String, FunctionDefinition> planted = new TreeMap<>(functions);
        Map<String, Fn> plantedTriggers = new TreeMap<>(triggers);
        planted.put("zz_reader()", plantedFunction("zz_reader()", "plpgsql", "begin return (select t.collection from nexus.topics t limit 1); end"));
        planted.put("zz_reader_twin()", plantedFunction("zz_reader_twin()", "plpgsql", "begin return (select t.collection_id::text from nexus.topics t limit 1); end"));
        planted.put("zz_trigger()", plantedFunction("zz_trigger()", "plpgsql", "begin new.collection := 'x'; return new; end"));
        plantedTriggers.put("zz_trigger()", Fn.firedOn("topics"));
        planted.put("zz_trigger_twin()", plantedFunction("zz_trigger_twin()", "plpgsql", "begin new.collection := 'x'; return new; end"));
        plantedTriggers.put("zz_trigger_twin()", Fn.firedOn("gc_audit"));
        planted.put("zz_caller()", plantedFunction("zz_caller()", "plpgsql", "begin perform nexus." + callee + "(1); end"));
        planted.put("zz_caller_twin()", plantedFunction("zz_caller_twin()", "plpgsql", "begin perform nexus." + callee + "_by_id(1); end"));
        Scanned s = scanAll(planted, plantedTriggers, dropped);
        List<String> columnHits = s.hitsOf(false).stream().filter(h -> h.startsWith("zz_")).toList();
        assertThat(columnHits).as("the planted reader and the planted trigger function are found, their twins are not")
            .hasSize(2).anyMatch(h -> h.startsWith("zz_reader() line 1")).anyMatch(h -> h.startsWith("zz_trigger() line 1"));
        assertThat(s.hitsOf(true).stream().filter(h -> h.startsWith("zz_")).toList()).as("the planted caller is found, its _by_id twin is not")
            .hasSize(1).allMatch(h -> h.startsWith("zz_caller() line 1"));
        assertThat(s.examined()).as("the planted functions are examined too").isEqualTo(scanned.examined() + 6);
    }

    /**
     * The control on a real store: the same scan, with the post-step-5 list, over the store BEFORE the drop (the stamped pre-drop store, no drop move yet), where the name columns are
     * still read. A scan that finds nothing on the store after step 5 would pass the same on a scan that reads nothing; this is the store it has to find readers in.
     */
    @Test
    @Order(9)
    void theSameScanFindsTheReadersAndTheCallersOnTheStoreBeforeTheDrop() throws Exception {
        PostgreSQLContainer<?> before = BootedSchema.startContainer();
        try (Connection su2 = before.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su2);
            DSLContext c = DSL.using(su2, SQLDialect.POSTGRES);
            Scanned s = scanAll(PgCatalogProbes.functionDefinitionsIn(c, SCHEMA), triggersOf(c), dropped);
            long readers = s.byFunction().values().stream().filter(r -> r.hits().stream().anyMatch(h -> !h.what().startsWith("call:"))).count();
            long callers = s.byFunction().values().stream().filter(r -> r.hits().stream().anyMatch(h -> h.what().startsWith("call:"))).count();
            System.err.printf("P41-PGPROC-CONTROL before the drop: functions=%d statements=%d readers_of_a_dropped_column=%d callers_of_a_dropped_function=%d%n",
                s.examined(), s.statements(), readers, callers);
            assertThat(s.examined()).as("the pre-drop store has at least the functions the post-step-5 store has").isGreaterThanOrEqualTo(EXAMINED_FLOOR);
            assertThat(readers).as("functions the scan finds reading a name column before the drop").isGreaterThanOrEqualTo(CONTROL_READERS_FLOOR);
            assertThat(callers).as("functions the scan finds calling a function P4.1 drops, before the drop").isPositive();
            List<String> left = leftOver(droppedOverloads, PgCatalogProbes.functionDefinitionsIn(c, SCHEMA));
            System.err.printf("P41-PGPROC-CONTROL before the drop: dropped overloads still in the schema=%d of %d%n", left.size(), droppedOverloads.size());
            assertThat(left).as("positive control of the left-over check: before the drop the schema has the overloads P4.1 drops, so the comparison of names and argument types can match")
                .hasSizeGreaterThanOrEqualTo(LEFT_OVER_CONTROL_FLOOR);
        } finally {
            before.stop();
        }
    }

    /**
     * The server's own reading of the SQL functions, on this store: each LANGUAGE sql function is re-created from its own definition with {@code check_function_bodies = on}, which
     * resolves every name in it. The text scan is a heuristic; this is not, and a SQL body that still read a dropped column would fail here (42703). The plpgsql functions are not
     * covered by it (the server checks only their syntax); see the class javadoc.
     */
    @Test
    @Order(10)
    void theServerRecompilesEverySqlFunctionOfTheStoreAfterStep5() throws Exception {
        su.setAutoCommit(true);
        P41PostDropRecompileReportIntegrationTest.Recompile r = P41PostDropRecompileReportIntegrationTest.recompile(su);
        System.err.printf("P41-PGPROC recompile after step 5: checked=%d skipped_atomic=%d failures=%d%n", r.checked(), r.skippedAtomic(), r.failures().size());
        assertThat(r.failures()).as("a LANGUAGE sql function the server refuses to re-create after step 5 (function, SQLSTATE, message)")
            .extracting(f -> f.function() + "  " + f.sqlState() + " " + f.message()).isEmpty();
        assertThat(r.checked()).as("non-vacuity: SQL functions re-created").isGreaterThanOrEqualTo(RECOMPILED_FLOOR);
    }

    /**
     * The positive control of the recompile test above, last because it leaves a function behind: a LANGUAGE sql function that reads a dropped column
     * ({@code db.changelog-test-sql-planted-reader.xml}) must be recorded as a failure (42703) by the same probe, so its fail branch is seen to fire on this store.
     */
    @Test
    @Order(11)
    void aPlantedSqlFunctionReadingADroppedColumnIsAFailureOfTheRecompileProbe() throws Exception {
        su.setAutoCommit(true);
        PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-sql-planted-reader.xml", "databasechangelog_test_sql_planted_reader", Map.of());
        P41PostDropRecompileReportIntegrationTest.Recompile r = P41PostDropRecompileReportIntegrationTest.recompile(su);
        assertThat(r.failures()).as("the probe records the planted reader, and only it").hasSize(1)
            .allSatisfy(f -> {
                assertThat(f.function()).isEqualTo("nexus.zz_planted_sql_reader()");
                assertThat(f.sqlState()).as("42703: column does not exist").isEqualTo("42703");
            });
    }

    private static FunctionDefinition plantedFunction(String identity, String language, String body) {
        return new FunctionDefinition(identity, "", "void", body, "", "v", language, false, null, "nexus", null);
    }

    // -- the machinery --------------------------------------------------------------------------------------------------------------

    /** Scans every function: its body with the triggers that fire it. Only LANGUAGE sql and plpgsql bodies are source; the others (a C function's {@code prosrc} is a symbol) are not read. */
    private static Scanned scanAll(Map<String, FunctionDefinition> functions, Map<String, Fn> triggers, Dropped dropped) {
        Map<String, Rdr229BodyScan.Result> out = new TreeMap<>();
        Set<String> names = new TreeSet<>();
        int examined = 0;
        int statements = 0;
        for (var e : functions.entrySet()) {
            FunctionDefinition f = e.getValue();
            if (!(f.language().equals("sql") || f.language().equals("plpgsql"))) continue;
            var result = Rdr229BodyScan.STANDARD.scan(f.body(), dropped, triggers.getOrDefault(e.getKey(), Fn.UNATTACHED));
            out.put(e.getKey(), result);
            names.add(e.getKey().substring(0, e.getKey().indexOf('(')));
            examined++;
            statements += result.statements();
        }
        return new Scanned(out, names, examined, statements);
    }

    /**
     * The dropped list of this store: the drop list's columns that the store no longer has, the history columns left out by name, the functions that go, and for each column name
     * the tables (and views) of schema nexus that still carry a column of that name.
     */
    private static Dropped droppedOf(DSLContext ctx, List<DropColumn> list, Map<String, Set<Integer>> functions) {
        List<String[]> rows = new ArrayList<>();
        list.forEach(c -> rows.add(new String[] {c.table(), c.column()}));
        Map<String, Set<String>> columns = Rdr229BodyScan.STANDARD.droppedColumns(rows,
            (table, column) -> !PgCatalogProbes.columnExists(ctx, SCHEMA, table, column));
        Set<String> names = new TreeSet<>();
        columns.values().forEach(names::addAll);
        Map<String, Set<String>> holders = new TreeMap<>();
        for (var c : PgCatalogProbes.columnsIn(ctx, List.of(SCHEMA))) {
            if (names.contains(c.column())) holders.computeIfAbsent(c.column(), k -> new TreeSet<>()).add(c.table());
        }
        return new Dropped(columns, functions, holders);
    }

    /** Every overload P4.1 drops, as the name and the identity argument types: the step-5 list, the drop move's on_complete and vectors-094's (the last two take no arguments). */
    private List<P41Step5Support.Overload> droppedOverloads() throws IOException {
        List<P41Step5Support.Overload> out = new ArrayList<>(P41Step5Support.dropList());
        step2Dropped.forEach(n -> out.add(new P41Step5Support.Overload(n, "", "on_complete")));
        dropsOf(STEP4_CHANGELOG).forEach(n -> out.add(new P41Step5Support.Overload(n, "", "step4")));
        return out;
    }

    /** The dropped overloads (name and identity argument types) that the schema still has. */
    private static List<String> leftOver(List<P41Step5Support.Overload> overloads, Map<String, FunctionDefinition> functions) {
        Map<String, Set<String>> presentTypes = typesByName(functions);
        List<String> left = new ArrayList<>();
        for (P41Step5Support.Overload o : overloads) {
            if (presentTypes.getOrDefault(o.name(), Set.of()).contains(o.types())) left.add(o.identity());
        }
        return left;
    }

    /** The identity argument types of each function name in the schema ({@code name(p_a text, p_b integer)} is {@code text, integer}). */
    private static Map<String, Set<String>> typesByName(Map<String, FunctionDefinition> functions) {
        Map<String, Set<String>> out = new TreeMap<>();
        functions.keySet().forEach(identity -> {
            int open = identity.indexOf('(');
            out.computeIfAbsent(identity.substring(0, open), k -> new TreeSet<>()).add(P41Step5Support.typesOnly(identity.substring(open + 1, identity.length() - 1)));
        });
        return out;
    }

    /**
     * What the call arm looks for: each dropped name with no overload left in the schema is looked for whatever its argument count (empty set); a name with an overload left is looked
     * for by the argument counts of its dropped overloads, since a call of the survivor is not a call of the dropped one.
     */
    private static Map<String, Set<Integer>> callsOf(List<P41Step5Support.Overload> overloads, Map<String, FunctionDefinition> functions) {
        Map<String, Set<String>> present = typesByName(functions);
        Map<String, Set<Integer>> out = new TreeMap<>();
        for (P41Step5Support.Overload o : overloads) {
            Set<Integer> arities = out.computeIfAbsent(o.name(), k -> new TreeSet<>());
            if (present.containsKey(o.name())) arities.add(Rdr229BodyScan.argumentCount(o.types() + ")", 0));
        }
        return out;
    }

    /** The function names a resource's {@code DROP FUNCTION nexus.name(} statements name (comments are not removed: the resources keep their DROP lines out of comments). */
    private static Set<String> dropsOf(String resource) throws IOException {
        try (InputStream in = Rdr229P41PgProcBodyCheckIntegrationTest.class.getResourceAsStream(resource)) {
            assertThat(in).as(resource + " is on the test classpath").isNotNull();
            String text = new String(in.readAllBytes(), StandardCharsets.UTF_8);
            Set<String> out = new TreeSet<>();
            Matcher m = DROP_FUNCTION.matcher(text);
            while (m.find()) out.add(m.group(1));
            return out;
        }
    }

    /**
     * The triggers of schema nexus by the identity of the function they fire ({@code name(identity arguments)}, the key of {@link PgCatalogProbes#functionDefinitionsIn}): the tables
     * (a trigger cloned onto a partition is the parent's trigger, so only {@code tgparentid = 0}) and the transition table aliases ({@code tgnewtable}, {@code tgoldtable}).
     */
    private static Map<String, Fn> triggersOf(DSLContext ctx) {
        Field<String> proname = DSL.field(DSL.name("p", "proname"), String.class);
        Field<String> identityArgs = DSL.function("pg_get_function_identity_arguments", String.class, DSL.field(DSL.name("p", "oid")));
        Field<String> relname = DSL.field(DSL.name("c", "relname"), String.class);
        Field<String> newTable = DSL.field(DSL.name("t", "tgnewtable")).cast(SQLDataType.VARCHAR);
        Field<String> oldTable = DSL.field(DSL.name("t", "tgoldtable")).cast(SQLDataType.VARCHAR);
        Field<Long> parent = DSL.field(DSL.name("t", "tgparentid")).cast(SQLDataType.BIGINT);
        Map<String, Set<String>> tables = new TreeMap<>();
        Map<String, Map<String, String>> aliases = new TreeMap<>();
        ctx.select(proname, identityArgs, relname, newTable, oldTable)
            .from(DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("t"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p")).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("t", "tgfoid"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tgrelid"))))
            .where(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
            .and(DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA))
            .and(parent.eq(0L))
            .fetch().forEach(row -> {
                String identity = row.get(proname) + "(" + row.get(identityArgs) + ")";
                tables.computeIfAbsent(identity, k -> new TreeSet<>()).add(row.get(relname));
                for (String alias : new String[] {row.get(newTable), row.get(oldTable)}) {
                    if (alias != null) aliases.computeIfAbsent(identity, k -> new TreeMap<>()).put(alias, row.get(relname));
                }
            });
        Map<String, Fn> out = new TreeMap<>();
        tables.forEach((identity, ts) -> out.put(identity, new Fn(ts, aliases.getOrDefault(identity, Map.of()))));
        return out;
    }
}
