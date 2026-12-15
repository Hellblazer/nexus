// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_1024;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_384;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_768;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_BY_COLLECTION_1024;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_BY_COLLECTION_1024_BY_ID;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_BY_COLLECTION_384;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_BY_COLLECTION_384_BY_ID;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_BY_COLLECTION_768;
import static dev.nexus.service.jooq.nexus.Tables.TEXT_GATE_PROBE_BY_COLLECTION_768_BY_ID;
import static org.assertj.core.api.Assertions.assertThat;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Savepoint;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.function.Supplier;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, P41-R): <b>report mode.</b> On a store where the REAL drop has run, every SQL function the schema still carries is
 * checked against the columns the drop removed, in two arms, and each function that fails is listed with the reason it is allowed to.
 *
 * <p><b>Rule (h) record (RDR-258, AGENTS.md "A review gate has a stated end"):</b>
 * <ul>
 *   <li>Owner: tamsin (the P4.1 recompile bead, nexus-p2m1x.35). The owner of the allowance after the drop is armed is whoever cuts step 5.</li>
 *   <li>Incident: pyrrho's recompile finding of 2026-12-06 (T2 nexus/rdr229-p41-postdrop-sql-recompile-pyrrho-2026-12-06 and the plpgsql
 *       classification, nexus/rdr229-p41-postdrop-plpgsql-classification-pyrrho-2026-12-06): on the store the real drop leaves, 35 LANGUAGE sql
 *       functions fail 42703 when re-created ({@code c.collection} of nexus.chunks, {@code m.collection} of nexus.catalog_document_chunks), and
 *       three plpgsql ones (text_gate_probe_by_collection_N) fail at run time; nothing in the build saw either until a hand probe did.</li>
 *   <li>Numeric value and alarm line: the count of failing functions. <b>Alarm line 41</b> (the size of the first measurement: 35 SQL + 3 + 3
 *       plpgsql); the test fails only ABOVE it, and on non-vacuity. Measured now: 41. A failing function with no allowance row, or whose
 *       disposition is not {@code name-kept} / {@code no-caller}, is printed ({@code P41-RECOMPILE-REPORT unallowanced=...}), never failed, until the
 *       gate is armed. Only Sam moves the line.</li>
 *   <li>Enforcing: at the P4.1 arming / hold-lift commit this test asserts 0 unallowanced and 0 undispositioned rows, and the alarm line drops to
 *       the allowance's size; step 5's DROP FUNCTION RESTRICT then empties the allowance.</li>
 * </ul>
 * Report mode is the cost of a finding, never of a pass: the test fails above the alarm line and if an arm examined nothing (non-vacuity). A stale
 * source citation or an allowance row that no longer fails is printed, not failed.
 *
 * <p><b>The two arms.</b>
 * <ol>
 *   <li><b>Recompiled</b>: {@code db.changelog-test-sql-recompile-probe.xml} re-creates every LANGUAGE sql function of every non-system schema
 *       from its own {@code pg_get_functiondef} with {@code check_function_bodies = on}, one savepoint each, rolled back, and records SQLSTATE
 *       and message. SQL-language bodies are name-resolved at CREATE; a plpgsql body is not.</li>
 *   <li><b>Executed</b>: the plpgsql functions the recompile cannot see. The list is a hand classification (pyrrho, T2 ...-plpgsql-classification):
 *       {@code text_gate_probe_by_collection_N} runs a dynamic EXECUTE over {@code nexus.chunks c.collection}. Each is called, in a savepoint that is
 *       rolled back, under each of the three {@code nexus.lexical_trgm} modes (the function has one EXECUTE per mode), with arguments that reach
 *       the EXECUTE. {@code text_gate_probe_N} (the non-by-collection one) is called the same way: it is name-kept too and not in the
 *       classification as failing, so a failure there is a finding. The {@code _by_id} twins are the positive control: they must run.</li>
 * </ol>
 *
 * <p><b>The allowance</b> ({@code rdr229/p41-recompile-allowance.tsv}): one row per failing function signature: its reason (the family's
 * {@code name-kept: unreachable after gate 3; dropped by step 5's DROP FUNCTION RESTRICT} with what makes the name branch unreachable) and the
 * file:line of the Java branch that decides it, with a needle the cited line must contain. Every failing function must also be {@code name-kept}
 * or {@code no-caller} in {@code rdr229/p35b-reader-dispositions.tsv}.
 *
 * <p><b>Phase H additions</b> (nexus-p2m1x.35, critic S3). On both stores every function whose body calls an allowanced function is itself an allowance row (the arms above see a
 * function that fails, never one that only calls it), and this part fails rather than reports. Store B is asserted to be after step 4 and the name-lookup functions changeset
 * and BEFORE step 5's registry changeset: that changeset also needs {@code rdr229-name-key-drop}, which store B never completes, so it skips and the 44 name-path functions are still there.
 * The body check after step 5 is {@code Rdr229P41PgProcBodyCheckIntegrationTest}'s.
 */
class P41PostDropRecompileReportIntegrationTest {

    /** Rule (h) alarm line: failing functions the report may show (the first measurement, 35 SQL + 3 + 3 plpgsql). Only Sam moves it. */
    private static final int ALARM_LINE = 41;
    private static final String PROBE = "nx_recompile_probe";
    private static final String ALLOWANCE = "rdr229/p41-recompile-allowance.tsv";
    private static final String DISPOSITIONS = "rdr229/p35b-reader-dispositions.tsv";
    private static final Path MAIN_JAVA = Path.of("src/main/java");
    /** The allowance cites a path under here ({@code vectors/SearchFunctions.java}). */
    private static final Path SERVICE_ROOT = MAIN_JAVA.resolve("dev/nexus/service");
    private static final String TRGM = "nexus.lexical_trgm";
    private static final List<String> TRGM_MODES = List.of("off", "substring", "on");
    private static final List<Integer> DIMS = List.of(384, 768, 1024);

    /** One failure: the arm that saw it, the function, and what the server said. */
    record Failure(String arm, String function, String sqlState, String message) { }

    /** One allowance row. */
    record Allowed(String arm, String function, String caller, String needle, String reason) { }

    @Test
    void everyFailureTheRecompileAndTheListedProbesSeeIsAllowedAndNamesTheBranchThatNeverRunsIt() throws Exception {
        Map<String, Allowed> allowance = loadAllowance();
        Set<String> allowedNames = new LinkedHashSet<>();
        allowance.values().forEach(a -> allowedNames.add(a.function().substring(a.function().indexOf('.') + 1, a.function().indexOf('('))));
        // store A: the real drop's on_complete on the stamped pre-drop store, as ImportTestEnv.startPostDrop builds it, before step 4's changesets
        Result afterDrop;
        Callers callersA;
        PostgreSQLContainer<?> pgA = BootedSchema.startContainer();
        try (Connection su = pgA.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            P41RealDrop.apply(su);
            afterDrop = measure(su);
            callersA = callersOfAllowanced(su, allowedNames);
        } finally {
            pgA.stop();
        }
        // store B: the drop move completed through the production worker, then the engine's next boot (the real changelog walk), so the bodies step 4 rewrites are the ones
        // checked. Step 5 is NOT whole here: the name-key drop move is never completed on this store, so the registry changeset (vectors-095-...-registry, which needs both
        // moves) skips, and what the boot adds after step 4 is the name-lookup functions changeset (it needs the drop move only). assertStep5HasNotApplied says so.
        Result afterStep4;
        Callers callersB;
        PostgreSQLContainer<?> pgB = BootedSchema.startContainer();
        try (Connection su = pgB.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            PgContainerHelper.setCompleteOnEmpty(su, true);
            completeTheDrop(su);
            migrateRealTree(su);
            assertStep4Applied(su);
            assertStep5HasNotApplied(su);
            afterStep4 = measure(su);
            callersB = callersOfAllowanced(su, allowedNames);
        } finally {
            pgB.stop();
        }
        // a function is a failure once, whichever store showed it first; the report says which showed it
        Map<String, Failure> merged = new LinkedHashMap<>();
        Map<String, String> seenIn = new LinkedHashMap<>();
        for (var s : List.of(Map.entry("A", afterDrop), Map.entry("B", afterStep4))) {
            for (Failure f : s.getValue().failures()) {
                String key = f.arm() + "\t" + f.function();
                merged.putIfAbsent(key, f);
                seenIn.merge(key, s.getKey(), (x, y) -> x + y);
            }
        }
        Result r = new Result(afterDrop.checked() + afterStep4.checked(), afterDrop.recompileFailures() + afterStep4.recompileFailures(),
            afterDrop.skippedAtomic() + afterStep4.skippedAtomic(), afterDrop.executedFunctions(), afterDrop.executedCalls() + afterStep4.executedCalls(),
            afterDrop.executedFailures() + afterStep4.executedFailures(), afterDrop.controlCalls() + afterStep4.controlCalls(),
            afterDrop.controlOk() + afterStep4.controlOk(), List.copyOf(merged.values()));

        Map<String, String> dispositions = loadDispositions();

        List<String> unallowanced = new ArrayList<>();
        List<String> undispositioned = new ArrayList<>();
        Set<String> used = new LinkedHashSet<>();
        int allowanced = 0;
        for (Failure f : r.failures()) {
            String key = f.arm() + "\t" + f.function();
            Allowed a = allowance.get(key);
            String name = f.function().substring(f.function().indexOf('.') + 1, f.function().indexOf('('));
            String disposition = dispositions.get(name);
            boolean dispositioned = "name-kept".equals(disposition) || "no-caller".equals(disposition);
            if (a == null) {
                unallowanced.add(key + "  " + f.sqlState() + " " + f.message());
            } else if (!dispositioned) {
                undispositioned.add(key + " (disposition " + disposition + ")");
                unallowanced.add(key + "  allowance row exists but " + DISPOSITIONS + " calls it " + disposition + ", not name-kept or no-caller");
            } else {
                allowanced++;
                used.add(key);
            }
        }
        List<String> unused = new ArrayList<>();
        allowance.keySet().stream().filter(k -> !used.contains(k) && r.failures().stream().noneMatch(f -> (f.arm() + "\t" + f.function()).equals(k)))
            .forEach(unused::add);
        List<String> stale = new ArrayList<>();
        allowance.values().forEach(a -> {
            String problem = citationProblem(a);
            if (problem != null) {
                stale.add(a.arm() + " " + a.function() + " -> " + a.caller() + ": " + problem);
            }
        });

        System.err.printf("P41-RECOMPILE-REPORT owner=tamsin incident=pyrrho-recompile-2026-12-06 alarm_line=%d allowance_ceiling=41%n", ALARM_LINE);
        for (var st : List.of(Map.entry("A:after-drop", afterDrop), Map.entry("B:after-step-4", afterStep4))) {
            Result x = st.getValue();
            System.err.printf("P41-RECOMPILE-REPORT store=%s recompiled: checked=%d failed=%d skipped_atomic=%d%n", st.getKey(), x.checked(), x.recompileFailures(), x.skippedAtomic());
            System.err.printf("P41-RECOMPILE-REPORT store=%s executed: functions=%d calls=%d failed_calls=%d control_calls=%d control_ok=%d%n",
                st.getKey(), x.executedFunctions(), x.executedCalls(), x.executedFailures(), x.controlCalls(), x.controlOk());
        }
        System.err.printf("P41-RECOMPILE-REPORT failures=%d allowanced=%d unallowanced=%d unused_allowance=%d undispositioned=%d stale_citations=%d%n",
            r.failures().size(), allowanced, unallowanced.size(), unused.size(), undispositioned.size(), stale.size());
        r.failures().forEach(f -> System.err.println("P41-RECOMPILE-FAILURE " + f.arm() + " " + f.function() + "  " + f.sqlState() + " " + f.message()));
        for (var st : List.of(Map.entry("A:after-drop", callersA), Map.entry("B:after-step-4", callersB))) {
            System.err.printf("P41-RECOMPILE-REPORT store=%s callers of allowanced functions: bodies_examined=%d callers=%d outside_the_allowance=%d%n",
                st.getKey(), st.getValue().examined(), st.getValue().callers(), st.getValue().outside().size());
            st.getValue().outside().forEach(o -> System.err.println("P41-RECOMPILE-CALLER-OUTSIDE store=" + st.getKey() + " " + o));
        }
        merged.forEach((k, f) -> System.err.println("P41-RECOMPILE-SEEN-IN stores=" + seenIn.get(k) + " " + k.replace('\t', ' ').replaceAll("\\(.*", "")));
        unused.forEach(u -> System.err.println("P41-RECOMPILE-UNUSED-ALLOWANCE " + u));
        stale.forEach(s -> System.err.println("P41-RECOMPILE-CITATION " + s));
        undispositioned.forEach(u -> System.err.println("P41-RECOMPILE-UNDISPOSITIONED " + u));

        assertThat(afterDrop.checked()).as("non-vacuity: the recompile arm re-created more than 100 LANGUAGE sql functions in store A").isGreaterThan(100);
        assertThat(afterStep4.checked()).as("non-vacuity: the recompile arm re-created more than 100 LANGUAGE sql functions in store B").isGreaterThan(100);
        assertThat(r.executedCalls()).as("non-vacuity: the run-time arm called its functions under every trigram mode").isEqualTo(r.executedFunctions() * TRGM_MODES.size() * 2);
        assertThat(r.controlOk()).as("the _by_id twins ran under every mode: the run-time arm's arguments reach the EXECUTE").isEqualTo(r.controlCalls());
        assertThat(r.controlCalls()).as("non-vacuity: the control ran").isPositive();
        // non-vacuity of the detection itself (review round 1): a drop that removed nothing, or a probe that reports nothing, would pass the ceiling below
        // with zero failures; the real drop breaks name-kept functions in both arms, so each arm must report at least one
        assertThat(r.failures()).as("non-vacuity: the recompile arm detected a function the real drop breaks").anyMatch(f -> f.arm().equals("recompiled"));
        assertThat(r.failures()).as("non-vacuity: the run-time arm detected a function the real drop breaks").anyMatch(f -> f.arm().equals("executed"));
        // the callers (Phase H, S3): a function that calls an allowanced function is itself an allowance row, on both stores. A caller outside the allowance would be a
        // reader of a function that fails that nothing here lists, so this fails (it is not report mode).
        for (var st : List.of(Map.entry("A", callersA), Map.entry("B", callersB))) {
            assertThat(st.getValue().examined()).as("non-vacuity: store %s caller scan read more than 100 bodies", st.getKey()).isGreaterThan(100);
            assertThat(st.getValue().callers()).as("non-vacuity: store %s has functions that call an allowanced function", st.getKey()).isPositive();
            assertThat(st.getValue().outside()).as("store %s: callers of an allowanced function that are not themselves allowance rows", st.getKey()).isEmpty();
        }
        // rule (h) report mode: unallowanced / undispositioned rows are printed above, not failed; the alarm line is the count of failing functions
        assertThat(r.failures().size()).as("failing functions above the alarm line of " + ALARM_LINE + " (RDR-258 rule (h); only Sam moves it)").isLessThanOrEqualTo(ALARM_LINE);
    }


    // -- the stores ---------------------------------------------------------------------------------------------------------------------

    /** The drop move registered and completed through the production worker, stage B declared (P41RestartLiquibaseIntegrationTest's way). */
    private static void completeTheDrop(Connection su) throws Exception {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        assertThat(P41DropMove.registerIfAbsent(ctx, "9.9.9-recompile-report")).isTrue();
        try (var worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
                "p41-recompile-report", clock, new MoveStates(clock), new DataMoveFailureHandler(admin, "p41-recompile-report", clock),
                new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {
            worker.runCycle();
        }
        assertThat(ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(0, OffsetDateTime.class))
            .as("the drop move completed").isNotNull();
    }

    /**
     * Non-vacuity of store B: step 4 ran. Every id of {@code p41-restart-changesets.txt} (the eleven) is in databasechangelog as applied, and, read from
     * information_schema, every name column of the ten tables the step rewrites ({@link Rdr229P41Step4ChangesetsIntegrationTest#TABLES}) is gone. The eleventh table,
     * {@code aspect_extraction_queue}, is absent on this store, so its changeset is recorded MARK_RAN and there is no column to read.
     */
    private static void assertStep4Applied(Connection su) {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        // the restart list also names step 5's ids; only the eleven step-4 ones are asserted here
        Set<String> listed = new java.util.TreeSet<>(P41RestartChangesets.fromResource());
        listed.removeIf(id -> !id.startsWith("rdr229-p41-step4-"));
        assertThat(listed).as("non-vacuity: the restart list holds the eleven step-4 ids").hasSize(11);
        Map<String, String> exectypes = new TreeMap<>();
        ctx.select(DSL.field(DSL.name("id"), String.class), DSL.field(DSL.name("exectype"), String.class)).from(DSL.table(DSL.name("public", "databasechangelog")))
            .fetch().forEach(row -> exectypes.put(row.value1(), row.value2()));
        for (String id : listed) {
            assertThat(exectypes).as("store B: %s is in databasechangelog (step 4 ran)", id).containsKey(id);
            assertThat(exectypes.get(id)).as("store B: %s is recorded as applied", id).isIn("EXECUTED", "RERAN", "MARK_RAN");
        }
        var columns = DSL.table(DSL.name("information_schema", "columns"));
        int checkedColumns = 0;
        List<String> still = new ArrayList<>();
        for (var t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) {
            assertThat(ctx.fetchCount(columns, DSL.field(DSL.name("table_schema"), String.class).eq("nexus").and(DSL.field(DSL.name("table_name"), String.class).eq(t.table()))))
                .as("store B: table nexus.%s exists (so its columns are read, not absent by accident)", t.table()).isPositive();
            for (String col : t.nameColumns()) {
                checkedColumns++;
                if (ctx.fetchCount(columns, DSL.field(DSL.name("table_schema"), String.class).eq("nexus").and(DSL.field(DSL.name("table_name"), String.class).eq(t.table()))
                    .and(DSL.field(DSL.name("column_name"), String.class).eq(col))) > 0) {
                    still.add(t.table() + "." + col);
                }
            }
        }
        assertThat(checkedColumns).as("non-vacuity: name columns were read").isEqualTo(12);
        assertThat(still).as("store B: every step-4 name column is gone from information_schema.columns").isEmpty();
    }

    /** What the caller scan of one store found: bodies read, functions that call an allowanced one, and those callers that are not allowance rows. */
    record Callers(int examined, int callers, List<String> outside) { }

    /**
     * Every function of schema nexus whose body calls an allowanced function ({@link Rdr229BodyScan}'s function-call arm, word-bounded, so a {@code _by_id} twin is not a call) must
     * itself be an allowance row: the recompile and the run-time probe see a function that FAILS, never one that only calls a function that fails.
     */
    private static Callers callersOfAllowanced(Connection su, Set<String> allowedNames) {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        var dropped = new Rdr229BodyScan.Dropped(Map.of(), Rdr229BodyScan.Dropped.anyArity(allowedNames), Map.of());
        int examined = 0;
        int callers = 0;
        List<String> outside = new ArrayList<>();
        for (var e : PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").entrySet()) {
            String language = e.getValue().language();
            if (!(language.equals("sql") || language.equals("plpgsql"))) {
                assertThat(language).as("%s: the languages skipped are the C and internal ones, whose prosrc is a symbol", e.getKey()).isIn("c", "internal");
                continue;
            }
            examined++;
            String name = e.getKey().substring(0, e.getKey().indexOf('('));
            List<String> calls = Rdr229BodyScan.STANDARD.scan(e.getValue().body(), dropped, Rdr229BodyScan.Fn.UNATTACHED).hits().stream()
                .map(h -> h.what().substring("call:".length())).filter(c -> !c.equals(name)).distinct().toList();
            if (!calls.isEmpty()) {
                callers++;
                if (!allowedNames.contains(name)) {
                    outside.add(e.getKey() + " calls " + calls);
                }
            }
        }
        return new Callers(examined, callers, outside);
    }

    /**
     * Store B's step-5 state, measured and asserted (the scope of Phase H inferred it, this reads it): the name-lookup functions changeset applied (it needs only the drop move) and the
     * registry changeset did not (it also needs {@code rdr229-name-key-drop}, which this store never completes, so it skips and records nothing). So the registry still has
     * {@code superseded_by} and the 44 name-path functions still exist: this store is after step 4 and the name-lookup rewrite, before step 5 proper.
     */
    private static void assertStep5HasNotApplied(Connection su) {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        var id = DSL.field(DSL.name("id"), String.class);
        var exectype = DSL.field(DSL.name("exectype"), String.class);
        var changelog = DSL.table(DSL.name("public", "databasechangelog"));
        assertThat(ctx.select(exectype).from(changelog).where(id.eq(P41Step5Support.NAME_LOOKUP_ID)).fetch(exectype))
            .as("store B: the name-lookup functions changeset applied (it needs the drop move only)").isNotEmpty().allMatch(t -> t.equals("EXECUTED") || t.equals("RERAN"));
        assertThat(ctx.select(exectype).from(changelog).where(id.eq(P41Step5Support.STEP5_ID)).fetch(exectype))
            .as("store B: the registry changeset of step 5 is not recorded (a CONTINUE skip records nothing)").isEmpty();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by")).as("store B: the registry still has superseded_by").isTrue();
        assertThat(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(P41Step5Support.NAME_KEY_DROP).and(DATA_MOVES.COMPLETED_AT.isNotNull())))
            .as("store B: the name-key drop move never completed, which is why the registry changeset skipped").isZero();
        Set<String> present = new java.util.TreeSet<>();
        PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").keySet().forEach(k -> present.add(k.substring(0, k.indexOf('('))));
        Set<String> missing = new java.util.TreeSet<>();
        P41Step5Support.dropList().forEach(o -> {
            if (!present.contains(o.name())) missing.add(o.name());
        });
        assertThat(missing).as("store B: the 44 name-path functions step 5 drops are all still there").isEmpty();
    }

    /** The engine's next boot over the real changelog: step 4's eleven changesets and the name-lookup functions changeset apply; the registry changeset of step 5 needs the name-key drop move too and skips on a store that did not complete it. */
    private static void migrateRealTree(Connection su) throws SQLException {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(su.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }

    // -- the measure --------------------------------------------------------------------------------------------------------------------

    record Result(int checked, int recompileFailures, int skippedAtomic, int executedFunctions, int executedCalls, int executedFailures,
                  int controlCalls, int controlOk, List<Failure> failures) { }

    /** The recompile arm alone: how many LANGUAGE sql functions were re-created from their own definition, how many were skipped as atomic, and which the server refused. */
    record Recompile(int checked, int skippedAtomic, List<Failure> failures) { }

    /** The recompile arm on {@code su}, whichever store it is: the probe lives in the changelog (it has no SQL text in Java), runs as the superuser and changes nothing. */
    static Recompile recompile(Connection su) throws Exception {
        su.setAutoCommit(true);
        PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-sql-recompile-probe.xml",
            "databasechangelog_test_sql_recompile_probe", Map.of());   // the changelog names PROBE's schema itself: no parameter, so RawSqlGateTest has nothing to validate
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        Integer checked = ctx.select(DSL.function(DSL.name(PROBE, "recompile"), SQLDataType.INTEGER)).fetchOne(0, Integer.class);
        Table<?> rows = DSL.table(DSL.name(PROBE, "recompile_result"));
        Field<String> schema = DSL.field(DSL.name("schema_name"), String.class);
        Field<String> signature = DSL.field(DSL.name("signature"), String.class);
        Field<String> status = DSL.field(DSL.name("status"), String.class);
        Field<String> sqlstate = DSL.field(DSL.name("sqlstate"), String.class);
        Field<String> message = DSL.field(DSL.name("message"), String.class);
        List<Failure> failures = new ArrayList<>();
        int skipped = 0;
        for (var row : ctx.select(schema, signature, status, sqlstate, message).from(rows).orderBy(schema, signature).fetch()) {
            if ("skipped-atomic".equals(row.value3())) {
                skipped++;
            } else if ("fail".equals(row.value3())) {
                failures.add(new Failure("recompiled", row.value1() + "." + row.value2(), row.value4(), row.value5()));
            }
        }
        return new Recompile(checked == null ? 0 : checked, skipped, failures);
    }

    private static Result measure(Connection su) throws Exception {
        // arm 1: recompiled
        Recompile recompiled = recompile(su);
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        Integer checked = recompiled.checked();
        List<Failure> failures = new ArrayList<>(recompiled.failures());
        int skipped = recompiled.skippedAtomic();
        int recompileFailures = failures.size();

        // arm 2: executed, in a transaction that is rolled back, one savepoint a call
        int calls = 0;
        int executedFailures = 0;
        int controlCalls = 0;
        int controlOk = 0;
        Map<String, Failure> executed = new TreeMap<>();
        Set<String> functions = new LinkedHashSet<>();
        su.setAutoCommit(false);
        try {
            for (int dim : DIMS) {
                for (String mode : TRGM_MODES) {
                    for (var probe : List.of(
                        Map.entry("text_gate_probe_by_collection_" + dim, (Supplier<Table<?>>) () -> byCollection(dim)),
                        Map.entry("text_gate_probe_" + dim, (Supplier<Table<?>>) () -> plain(dim)))) {
                        String fn = "nexus." + probe.getKey() + "(p_text text, p_collections text[], p_where jsonb, p_where_path text, p_cap integer, p_embedding_model text, p_tenant text)";
                        functions.add(probe.getKey());
                        calls++;
                        Failure f = callInSavepoint(su, ctx, mode, probe.getValue().get(), "executed", fn);
                        if (f != null) {
                            executedFailures++;
                            executed.putIfAbsent(fn, f);
                        }
                    }
                    controlCalls++;
                    if (callInSavepoint(su, ctx, mode, byId(dim), "control", "nexus.text_gate_probe_by_collection_" + dim + "_by_id") == null) {
                        controlOk++;
                    }
                }
            }
        } finally {
            su.rollback();
            su.setAutoCommit(true);
        }
        failures.addAll(executed.values());
        return new Result(checked == null ? 0 : checked, recompileFailures, skipped, functions.size(), calls, executedFailures, controlCalls, controlOk, failures);
    }

    private static Table<?> byCollection(int dim) {
        return switch (dim) {
            case 384 -> TEXT_GATE_PROBE_BY_COLLECTION_384.call("probe", new String[] {"c"}, null, null, 10, "m", "t");
            case 768 -> TEXT_GATE_PROBE_BY_COLLECTION_768.call("probe", new String[] {"c"}, null, null, 10, "m", "t");
            default -> TEXT_GATE_PROBE_BY_COLLECTION_1024.call("probe", new String[] {"c"}, null, null, 10, "m", "t");
        };
    }

    private static Table<?> plain(int dim) {
        return switch (dim) {
            case 384 -> TEXT_GATE_PROBE_384.call("probe", new String[] {"c"}, null, null, 10, "m", "t");
            case 768 -> TEXT_GATE_PROBE_768.call("probe", new String[] {"c"}, null, null, 10, "m", "t");
            default -> TEXT_GATE_PROBE_1024.call("probe", new String[] {"c"}, null, null, 10, "m", "t");
        };
    }

    private static Table<?> byId(int dim) {
        return switch (dim) {
            case 384 -> TEXT_GATE_PROBE_BY_COLLECTION_384_BY_ID.call("probe", new Long[] {1L}, null, null, 10, "m", "t");
            case 768 -> TEXT_GATE_PROBE_BY_COLLECTION_768_BY_ID.call("probe", new Long[] {1L}, null, null, 10, "m", "t");
            default -> TEXT_GATE_PROBE_BY_COLLECTION_1024_BY_ID.call("probe", new Long[] {1L}, null, null, 10, "m", "t");
        };
    }

    /** Runs {@code fn} under {@code mode} inside a savepoint it rolls back; null when it ran, else what the server said. */
    private static Failure callInSavepoint(Connection su, DSLContext ctx, String mode, Table<?> fn, String arm, String name) throws SQLException {
        Savepoint sp = su.setSavepoint();
        try {
            ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val(TRGM), DSL.val(mode), DSL.inline(true))).fetch();
            ctx.selectFrom(fn).fetch();
            return null;
        } catch (DataAccessException e) {
            return new Failure(arm, name, e.sqlState(), "(trgm=" + mode + ") " + firstLine(e.getCause() == null ? e.getMessage() : e.getCause().getMessage()));
        } finally {
            su.rollback(sp);
        }
    }

    private static String firstLine(String s) {
        return s == null ? "" : s.lines().findFirst().orElse("");
    }

    // -- the allowance and the dispositions ----------------------------------------------------------------------------------------------

    private static Map<String, Allowed> loadAllowance() throws IOException {
        Map<String, Allowed> out = new LinkedHashMap<>();
        for (String line : resource(ALLOWANCE).split("\n")) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("arm\t")) {
                continue;
            }
            String[] f = line.split("\t", -1);
            assertThat(f).as("an allowance row has arm, function, caller, needle, reason: " + line).hasSize(5);
            assertThat(out.put(f[0] + "\t" + f[1], new Allowed(f[0], f[1], f[2], f[3], f[4]))).as("duplicate allowance row " + f[1]).isNull();
        }
        return out;
    }

    /** Function name (no schema) to disposition, for the functions of the dispositions file. */
    private static Map<String, String> loadDispositions() throws IOException {
        Map<String, String> out = new TreeMap<>();
        for (String line : resource(DISPOSITIONS).split("\n")) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("kind\t")) {
                continue;
            }
            String[] f = line.split("\t", -1);
            if (f[0].equals("function")) {
                out.merge(f[1].substring(f[1].indexOf('.') + 1), f[3], (a, b) -> a.equals(b) ? a : a + "+" + b);
            }
        }
        return out;
    }

    private static String resource(String name) throws IOException {
        try (InputStream in = P41PostDropRecompileReportIntegrationTest.class.getClassLoader().getResourceAsStream(name)) {
            assertThat(in).as(name + " is on the test classpath").isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    /**
     * Null when no main source names the function in code (its jOOQ constant, whole word, comments blanked) or in a string literal (its snake_case name); else
     * where one does. A {@code _BY_ID} twin does not match: the word boundary stops at the underscore.
     */
    private static String referencedInMain(String function) {
        var constant = java.util.regex.Pattern.compile("\\b" + function.toUpperCase(java.util.Locale.ROOT) + "\\b");
        var literal = java.util.regex.Pattern.compile("\"[^\"\\n]*\\b" + function + "\\b[^\"\\n]*\"");
        try (var walk = Files.walk(MAIN_JAVA)) {
            for (Path p : walk.filter(x -> x.toString().endsWith(".java")).sorted().toList()) {
                String text = Files.readString(p);
                var m = constant.matcher(Gate3NeverConstructorsNotBuiltByMainTest.blank(text));
                var l = literal.matcher(text);
                if (m.find() || l.find()) {
                    return "the allowance says no Java caller, but " + p + " names " + function;
                }
            }
            return null;
        } catch (IOException e) {
            return "cannot scan " + MAIN_JAVA + ": " + e;
        }
    }

    /** Null when the cited line of the cited main-source file holds the needle; else why not. Report only: a line that moved is a finding, not a failure. */
    private static String citationProblem(Allowed a) {
        if (a.caller().equals("none")) {
            return referencedInMain(a.function().substring(a.function().indexOf('.') + 1, a.function().indexOf('(')));
        }
        int colon = a.caller().lastIndexOf(':');
        if (colon < 0) {
            return "no file:line";
        }
        Path file = SERVICE_ROOT.resolve(a.caller().substring(0, colon));
        try {
            List<String> lines = Files.readAllLines(file);
            int n = Integer.parseInt(a.caller().substring(colon + 1));
            if (n < 1 || n > lines.size()) {
                return "line " + n + " is past the end of " + file;
            }
            return lines.get(n - 1).contains(a.needle()) ? null : "line " + n + " no longer holds \"" + a.needle() + "\"";
        } catch (IOException | NumberFormatException e) {
            return "cannot read " + file + ": " + e;
        }
    }
}
