// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.jooq.Configuration;
import org.jooq.DSLContext;
import org.jooq.ExecuteContext;
import org.jooq.Field;
import org.jooq.Record3;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.DefaultDataType;
import org.jooq.impl.DefaultExecuteListener;
import org.jooq.impl.DefaultExecuteListenerProvider;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.SQLWarning;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.0 option C (nexus-p2m1x.34): complete-on-empty data moves, at the function the walk calls
 * ({@code nexus.data_move_complete_on_empty(label)}, {@code vectors-087}). The fresh-install chain is {@link Rdr229FreshInstallRenameRestartTest};
 * this class holds what that one cannot show:
 *
 * <ul>
 *   <li><b>A store with rows keeps today's path.</b> A move registers complete only when every table it drives is empty; one over a table with a
 *       row stays open for the worker, its CHECK not validated.</li>
 *   <li><b>Caveat 1 (a move whose {@code on_complete} has work).</b> The step skips the worker's verification and runs the move's
 *       {@code on_complete} itself, so it accepts only a move whose {@code on_complete} is empty or validates CHECKs and nothing else; any other
 *       move is refused and stays open.</li>
 *   <li><b>Caveat 2 (row-level security).</b> The emptiness read has to see every tenant's rows. On a full store a role that RLS narrows reads
 *       zero rows and would claim "empty"; the step refuses unless the session sees every row, and the migrating role does (its owner-read
 *       policies), so the read is the migrating role's and the test fails if it ran as a NOBYPASSRLS role.</li>
 *   <li><b>Order.</b> The registering changeset sits after the stamp moves and their policies and before every P3.5b changeset in the master
 *       changelog, which is what lets one walk satisfy the CONTINUE gates.</li>
 * </ul>
 *
 * The test containers start with the step OFF ({@code nexus.complete_move_on_empty=off}, {@code PgContainerRecipe.baseCommand}), so the walk leaves
 * every stamp move open; each test switches the setting on for its own session and calls the function by hand, on a store it has filled.
 */
class Rdr229CompleteOnEmptyTest {

    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL = DSL.field(DSL.name("label"), String.class);
    private static final DefaultDataType<Object> REGCLASS = new DefaultDataType<>(SQLDialect.POSTGRES, Object.class, "regclass");

    private static String coll(String owner, int version) {
        return "knowledge__" + owner + "__minilm-l6-v2-384__v" + version;
    }

    private static Connection asMigrator(Rdr229RenameEngine engine) throws SQLException {
        Connection c = DriverManager.getConnection(engine.pg.getJdbcUrl(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        c.setAutoCommit(true);
        return c;
    }

    private static DSLContext ctx(Connection c) {
        return DSL.using(c, SQLDialect.POSTGRES);
    }

    private static void setting(DSLContext ctx, String value) {
        ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.inline("nexus.complete_move_on_empty"), DSL.inline(value), DSL.inline(false))).fetch();
    }

    private static void switchOn(DSLContext ctx) {
        setting(ctx, "on");
    }

    private static boolean call(DSLContext ctx, String label) {
        return Boolean.TRUE.equals(ctx.select(DSL.function(DSL.name("nexus", "data_move_complete_on_empty"), SQLDataType.BOOLEAN, DSL.val(label)))
            .fetchOne(0, Boolean.class));
    }

    private static boolean readsEveryRow(DSLContext ctx, String schema, String table) {
        return Boolean.TRUE.equals(ctx.select(DSL.function(DSL.name("nexus", "data_move_reads_every_row"), SQLDataType.BOOLEAN,
            DSL.val(schema + "." + table).cast(REGCLASS))).fetchOne(0, Boolean.class));
    }

    private static boolean completed(Rdr229RenameEngine engine, String label) {
        return engine.moveCompleted(label);
    }

    private static boolean hasRows(Rdr229RenameEngine engine, String schema, String table) {
        return engine.su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name(schema, table)))));
    }

    private static boolean checkValidated(Rdr229RenameEngine engine, String conname) {
        return Boolean.TRUE.equals(engine.su(ctx -> ctx.select(DSL.field(DSL.name("convalidated"), Boolean.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .where(DSL.field(DSL.name("conname"), String.class).eq(conname)).limit(1).fetchOne(0, Boolean.class)));
    }

    /** An engine walked with the step off, with a tenant that holds a collection with chunks and a ring row; the stamp moves are all open. */
    private static String fullStore(Rdr229RenameEngine engine, String tenant) throws Exception {
        engine.boot();
        String name = coll("coe" + tenant, 1);
        engine.newTenant(tenant);
        engine.su(ctx -> {
            Rdr229RenameSeeds.chunksAndRing(ctx, tenant, name);
            return null;
        });
        return name;
    }

    @Test
    void aStoreWithRows_completesOnlyTheMovesOverEmptyTables_andLeavesTheRestOpenForTheWorker() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            fullStore(engine, "coe-rows");
            var stamps = engine.su(ctx -> ctx.select(DSL.field(DSL.name("label"), String.class), DSL.field(DSL.name("driving_schema"), String.class),
                    DSL.field(DSL.name("driving_table"), String.class))
                .from(DSL.table(DSL.name("nexus", "data_moves")))
                .where(DSL.field(DSL.name("label"), String.class).like("rdr229-stamp-%")).orderBy(DSL.field(DSL.name("label"))).fetch());
            assertThat(stamps.size()).as("non-vacuity: the walk registered the stamp moves").isGreaterThanOrEqualTo(14);
            assertThat(stamps.stream().filter(r -> completed(engine, r.value1())).toList()).as("the step is off for the walk: every stamp move is open").isEmpty();

            List<String> withRows = new ArrayList<>();
            List<String> empty = new ArrayList<>();
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                switchOn(ctx);
                for (Record3<String, String, String> r : stamps) {
                    boolean rows = hasRows(engine, r.value2(), r.value3());
                    boolean done = call(ctx, r.value1());
                    assertThat(done).as(r.value1() + " over " + r.value3() + (rows ? " (has rows)" : " (empty)") + ": complete-on-empty iff empty")
                        .isEqualTo(!rows);
                    (rows ? withRows : empty).add(r.value1());
                }
            }
            assertThat(withRows).as("non-vacuity: the store has rows in the registry, chunks and the ring, whose moves stay open")
                .contains("rdr229-stamp-chunks", "rdr229-stamp-catalog_collections", "rdr229-stamp-canary_query_ring");
            assertThat(empty).as("non-vacuity: the other tables are empty and their moves completed").hasSizeGreaterThanOrEqualTo(8);
            for (String label : withRows) {
                assertThat(completed(engine, label)).as(label + " stays open: the worker stamps its rows").isFalse();
            }
            for (String label : empty) {
                assertThat(completed(engine, label)).as(label + " completed on its empty table").isTrue();
            }
            assertThat(checkValidated(engine, "chunks_collection_id_check")).as("a table with rows keeps its CHECK NOT VALID until its move runs").isFalse();
            assertThat(checkValidated(engine, "topics_collection_id_check")).as("an empty table's CHECK was validated by the step (its on_complete's work)").isTrue();
        }
    }

    @Test
    void theStepIsOffWhenTheSettingSaysOff() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                setting(ctx, "off");
                assertThat(call(ctx, "rdr229-stamp-topics")).as("off: nothing completes, even over an empty table").isFalse();
            }
            assertThat(completed(engine, "rdr229-stamp-topics")).isFalse();
        }
    }

    // ---- caveat 1 ---------------------------------------------------------------------------------------------------------------

    private static void registerMove(Rdr229RenameEngine engine, String label, String table, String onComplete) {
        engine.su(ctx -> ctx.insertInto(MOVES, LABEL, DSL.field(DSL.name("template"), String.class), DSL.field(DSL.name("driving_schema"), String.class),
                DSL.field(DSL.name("driving_table"), String.class), DSL.field(DSL.name("chunk_size"), Integer.class),
                DSL.field(DSL.name("sleep_ms"), Integer.class), DSL.field(DSL.name("statement_timeout_ms"), Integer.class),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(label, "UPDATE <driving_table> SET collection_id = collection_id WHERE <chunking_clause>", "nexus", table, 1000, 0, 60000,
                "SELECT 1 FROM nexus.topics t WHERE false AND (t.tenant_id = $1 OR $1 IS NULL)", onComplete, "coe-test").execute());
    }

    @Test
    void aMoveWhoseOnCompleteHasWork_isRefusedAndStaysOpen_evenOverAnEmptyTable() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            assertThat(hasRows(engine, "nexus", "topics")).as("non-vacuity: the table the moves drive is empty").isFalse();
            // an on_complete the allow-list accepts, with whitespace the text may carry
            String accepted = "DO $v$ BEGIN\n  IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.topics'::pg_catalog.regclass\n"
                + "AND conname = 'topics_collection_id_check') THEN ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END IF; END $v$";
            registerMove(engine, "coe-validate-only-spread", "topics", accepted);
            Map<String, String> refused = new TreeMap<>();
            refused.put("coe-ddl", "CREATE TABLE nexus.coe_marker_ddl (x int)");
            refused.put("coe-drop", "ALTER TABLE nexus.topics DROP COLUMN IF EXISTS coe_no_such_column");
            refused.put("coe-dml", "DELETE FROM nexus.data_moves WHERE label = 'coe-no-such-label'");
            refused.put("coe-mixed", "DO $v$ BEGIN ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; "
                + "CREATE TABLE nexus.coe_marker_mixed (x int); END $v$");
            refused.put("coe-validate-then-drop", "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; "
                + "DROP TABLE IF EXISTS nexus.coe_marker_drop");
            // the reviewer's five proven bypasses of a verb deny-list (review r1), and the shapes an allow-list must also refuse
            refused.put("coe-select-fn", "SELECT pg_sleep(0)");
            refused.put("coe-validate-then-select-fn", "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check;SELECT pg_terminate_backend(0)");
            refused.put("coe-estring-desync", "DO $v$ BEGIN IF EXISTS (SELECT 1 WHERE E'\\'' IS NOT NULL) THEN NULL; END IF; "
                + "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; SELECT pg_sleep(0); SELECT ''''; END $v$");
            refused.put("coe-comment-desync", "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check -- '\n; SELECT pg_sleep(0); SELECT '");
            refused.put("coe-validate-then-disable-trigger", "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check, DISABLE TRIGGER ALL");
            refused.put("coe-framed-disable-trigger", "DO $v$ BEGIN IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.topics'::pg_catalog.regclass "
                + "AND conname = 'topics_collection_id_check') THEN ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check, DISABLE TRIGGER ALL; END IF; END $v$");
            refused.put("coe-block-comment", "DO $v$ BEGIN /* x */ ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END $v$");
            refused.put("coe-u-ampersand-string", "DO $v$ BEGIN IF EXISTS (SELECT 1 WHERE U&'a' = 'a') THEN "
                + "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END IF; END $v$");
            refused.put("coe-validate-other-table", "DO $v$ BEGIN IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.chunks'::pg_catalog.regclass "
                + "AND conname = 'chunks_collection_id_check') THEN ALTER TABLE nexus.chunks VALIDATE CONSTRAINT chunks_collection_id_check; END IF; END $v$");
            refused.put("coe-guard-calls-a-function", "DO $v$ BEGIN IF EXISTS (SELECT pg_sleep(0)) THEN "
                + "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END IF; END $v$");
            refused.put("coe-orphan-guard-calls-a-function", "DO $v$ BEGIN IF NOT EXISTS (SELECT 1 FROM nexus.topics t WHERE (NULLIF(t.collection, '') IS NOT NULL "
                + "AND pg_sleep(0) IS NULL)) THEN ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END IF; END $v$");
            refused.put("coe-no-end-if", "DO $v$ BEGIN IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.topics'::pg_catalog.regclass "
                + "AND conname = 'topics_collection_id_check') THEN ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END $v$");
            refused.forEach((label, work) -> registerMove(engine, label, "topics", work));
            registerMove(engine, "coe-none", "topics", null);
            registerMove(engine, "coe-validate-only", "topics",
                "DO $v$ BEGIN IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.topics'::pg_catalog.regclass "
                    + "AND conname = 'topics_collection_id_check') THEN ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_check; END IF; END $v$");

            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                switchOn(ctx);
                refused.forEach((label, work) -> {
                    assertThat(call(ctx, label)).as(label + ": the registering step does not carry this work, so it refuses: " + work).isFalse();
                    assertThat(completed(engine, label)).as(label + " stays open and takes the worker's path").isFalse();
                });
                assertThat(call(ctx, "coe-none")).as("no on_complete, no work: completes on an empty table").isTrue();
                assertThat(call(ctx, "coe-validate-only")).as("an on_complete that only validates CHECKs is work the step carries").isTrue();
                assertThat(call(ctx, "coe-validate-only-spread")).as("whitespace is normalised before the shape is matched").isTrue();
            }
            int completedCoe = engine.<Integer>su(ctx -> ctx.fetchCount(MOVES, LABEL.like("coe-%").and(DSL.field(DSL.name("completed_at")).isNotNull())));
            assertThat(completedCoe).as("only the three accepted moves completed: every refusal above stayed open").isEqualTo(3);
            assertThat(completed(engine, "coe-none")).isTrue();
            assertThat(completed(engine, "coe-validate-only")).isTrue();
            for (String marker : List.of("coe_marker_ddl", "coe_marker_mixed", "coe_marker_drop")) {
                boolean exists = engine.su(ctx -> ctx.select(DSL.function("to_regclass", Object.class, DSL.val("nexus." + marker)))
                    .fetchOne(0)) != null;
                assertThat(exists).as("a refused move's work did not run: " + marker).isFalse();
            }
        }
    }

    // ---- caveat 2 ---------------------------------------------------------------------------------------------------------------

    @Test
    void theEmptinessReadSeesEveryTenant_asTheMigratingRole_andARoleThatRlsNarrowsDoesNotClaimEmpty() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            fullStore(engine, "coe-rls-a");
            engine.newTenant("coe-rls-b");
            engine.su(ctx -> {
                Rdr229RenameSeeds.chunksAndRing(ctx, "coe-rls-b", coll("coerlsb", 1));
                return null;
            });
            assertThat(hasRows(engine, "nexus", "chunks")).as("non-vacuity: a full store: two tenants hold chunks").isTrue();
            // a login role that RLS narrows (no BYPASSRLS, no owner-read policy), with the privileges the step needs and nothing that exempts it
            try (Connection su = engine.pg.createConnection("")) {
                PgContainerHelper.createLoginRole(su, "coe_narrowed", "coe_narrowed_pw", false);
            }
            try (Connection su = engine.pg.createConnection("")) {
                PgContainerHelper.grantSchemaUsage(su, "nexus", "coe_narrowed");
            }
            engine.su(ctx -> {
                ctx.grant(DSL.privilege("SELECT")).on(DSL.table(DSL.name("nexus", "chunks"))).to(DSL.role("coe_narrowed")).execute();
                ctx.grant(DSL.privilege("SELECT"), DSL.privilege("UPDATE")).on(MOVES).to(DSL.role("coe_narrowed")).execute();
                return null;
            });

            // the hazard, shown: the narrowed role counts no rows of a table that has them, so a bare count would call it empty
            try (Connection c = DriverManager.getConnection(engine.pg.getJdbcUrl(), "coe_narrowed", "coe_narrowed_pw")) {
                c.setAutoCommit(true);
                DSLContext ctx = ctx(c);
                assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "chunks"))))
                    .as("the narrowed role's own count of chunks, which RLS empties").isZero();
                switchOn(ctx);
                assertThat(readsEveryRow(ctx, "nexus", "chunks")).as("the step knows this role does not read every row").isFalse();
                assertThat(call(ctx, "rdr229-stamp-chunks")).as("so it does not complete the chunks move on the strength of a count of zero").isFalse();
            }
            assertThat(completed(engine, "rdr229-stamp-chunks")).as("the chunks stamp stays open").isFalse();

            // the migrating role reads every tenant's rows (owner-read policy), sees them, and refuses on them
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                switchOn(ctx);
                assertThat(readsEveryRow(ctx, "nexus", "chunks")).as("the migrating role reads every row of chunks").isTrue();
                assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "chunks")))).as("and counts both tenants' chunks").isEqualTo(4);
                assertThat(call(ctx, "rdr229-stamp-chunks")).as("rows exist, so the move stays open").isFalse();
                assertThat(readsEveryRow(ctx, "nexus", "topics")).as("and an empty table it reads whole: completing it is safe").isTrue();
                assertThat(call(ctx, "rdr229-stamp-topics")).isTrue();
            }
        }
    }

    // ---- the allow-list classifier, over the shipped moves --------------------------------------------------------------------------

    private static List<String> validates(DSLContext ctx, String onComplete, String schema, String table) {
        String[] names = ctx.select(DSL.function(DSL.name("nexus", "data_move_on_complete_validates"), SQLDataType.VARCHAR.array(),
            DSL.val(onComplete, SQLDataType.VARCHAR), DSL.val(schema), DSL.val(table))).fetchOne(0, String[].class);
        return names == null ? null : List.of(names);
    }

    @Test
    void everyShippedStampMovesOnComplete_isAccepted_andNamesItsOwnConstraints_andAnyEditOfItIsRefused() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            var moves = engine.su(ctx -> ctx.select(LABEL, DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                    DSL.field(DSL.name("on_complete"), String.class)).from(MOVES).where(LABEL.like("rdr229-stamp-%")).orderBy(LABEL).fetch());
            assertThat(moves.size()).as("non-vacuity: the shipped stamp moves (vectors-070; the aspect queue's is retired)").isGreaterThanOrEqualTo(15);
            int mutations = 0;
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                for (var m : moves) {
                    String label = m.value1();
                    String oc = m.value4();
                    List<String> names = validates(ctx, oc, m.value2(), m.value3());
                    assertThat(names).as(label + ": the allow-list is the shape of this move's own on_complete, so it accepts it").isNotNull().isNotEmpty();
                    assertThat(names).as(label + ": every name is a CHECK of its own table").allMatch(n -> n.startsWith(m.value3() + "_"));
                    // the shape is closed: one edit of the real text and it is refused
                    List<String> edits = List.of(
                        oc.replace("END $v$", "PERFORM pg_sleep(0); END $v$"),
                        oc.replace("VALIDATE CONSTRAINT ", "DISABLE TRIGGER ALL, VALIDATE CONSTRAINT "),
                        oc + " -- x",
                        oc.replace("DO $v$ BEGIN ", "DO $v$ BEGIN /* x */ "),
                        oc.replaceFirst("ALTER TABLE nexus\\.[a-z_]+ VALIDATE", "ALTER TABLE nexus.some_other_table VALIDATE"),
                        oc.replace("DO $v$", "DO $w$").replace("END $v$", "END $w$"),
                        oc.replace("; END IF;", "; DROP TABLE nexus.x; END IF;"));
                    for (String edit : edits) {
                        assertThat(edit).as(label + ": the edit changes the text").isNotEqualTo(oc);
                        assertThat(validates(ctx, edit, m.value2(), m.value3())).as(label + " edited: " + edit).isNull();
                        mutations++;
                    }
                    assertThat(validates(ctx, oc, m.value2(), "not_" + m.value3())).as(label + ": a VALIDATE of another table than the one the move drives").isNull();
                }
                assertThat(validates(ctx, null, "nexus", "topics")).as("no on_complete: no work").isEmpty();
                assertThat(validates(ctx, "  \n ", "nexus", "topics")).as("a blank on_complete: no work").isEmpty();
                var chunks = moves.stream().filter(m -> m.value1().equals("rdr229-stamp-chunks")).findFirst().orElseThrow();
                assertThat(validates(ctx, chunks.value4(), "nexus", "chunks")).containsExactlyInAnyOrder("chunks_collection_id_check", "chunks_collection_id_not_null");
            }
            assertThat(mutations).as("non-vacuity: the edits ran for every move").isEqualTo(moves.size() * 7);
        }
    }

    // ---- the setting decision ------------------------------------------------------------------------------------------------------

    @Test
    void theSettingDecision_isOnForNoSettingEmptyAndOn_andOffOnlyForOffInAnyCaseWithSpaces() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            Map<String, Boolean> cases = new java.util.LinkedHashMap<>();
            cases.put(null, true);
            cases.put("", true);
            cases.put("on", true);
            cases.put("ON", true);
            cases.put("anything-else", true);
            cases.put(" OFF ", false);
            cases.put("off", false);
            cases.put("Off", false);
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                cases.forEach((setting, enabled) -> assertThat(Boolean.TRUE.equals(ctx.select(DSL.function(DSL.name("nexus", "data_move_complete_on_empty_enabled"),
                        SQLDataType.BOOLEAN, DSL.val(setting, SQLDataType.VARCHAR))).fetchOne(0, Boolean.class)))
                    .as("setting " + (setting == null ? "NULL (absent: the production default)" : "'" + setting + "'")).isEqualTo(enabled));
            }
        }
    }

    // ---- notices -------------------------------------------------------------------------------------------------------------------

    /** Calls the step for {@code label} on {@code ctx}'s connection and returns what the server said: its result and the NOTICE texts. */
    private static Map.Entry<Boolean, List<String>> callWithNotices(DSLContext ctx, String label) {
        List<String> notices = new ArrayList<>();
        var listener = new DefaultExecuteListener() {
            @Override
            public void executeEnd(ExecuteContext e) {
                try {
                    for (SQLWarning w = e.statement().getWarnings(); w != null; w = w.getNextWarning()) {
                        notices.add(w.getMessage());
                    }
                } catch (SQLException x) {
                    throw new IllegalStateException(x);
                }
            }
        };
        Configuration conf = ctx.configuration().derive(new DefaultExecuteListenerProvider(listener));
        boolean result = Boolean.TRUE.equals(DSL.using(conf).select(DSL.function(DSL.name("nexus", "data_move_complete_on_empty"), SQLDataType.BOOLEAN, DSL.val(label)))
            .fetchOne(0, Boolean.class));
        return Map.entry(result, notices);
    }

    @Test
    void eachCompletionAndEachRefusal_raisesANoticeNamingTheMoveAndTheReason() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            fullStore(engine, "coe-notice");
            registerMove(engine, "coe-notice-work", "topics", "DROP TABLE nexus.coe_no_such");
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                setting(ctx, "off");
                var off = callWithNotices(ctx, "rdr229-stamp-topics");
                assertThat(off.getKey()).isFalse();
                assertThat(off.getValue()).as("the step is off").anySatisfy(n -> assertThat(n).contains("rdr229-stamp-topics").contains("switched off"));
                switchOn(ctx);
                var rows = callWithNotices(ctx, "rdr229-stamp-chunks");
                assertThat(rows.getKey()).isFalse();
                assertThat(rows.getValue()).as("a table with rows").anySatisfy(n -> assertThat(n).contains("rdr229-stamp-chunks").contains("holds rows"));
                var work = callWithNotices(ctx, "coe-notice-work");
                assertThat(work.getKey()).isFalse();
                assertThat(work.getValue()).as("an on_complete the allow-list does not match")
                    .anySatisfy(n -> assertThat(n).contains("coe-notice-work").contains("on_complete"));
                var missing = callWithNotices(ctx, "coe-no-such-move");
                assertThat(missing.getKey()).isFalse();
                assertThat(missing.getValue()).as("no such open move").anySatisfy(n -> assertThat(n).contains("coe-no-such-move").contains("not an open move"));
                var done = callWithNotices(ctx, "rdr229-stamp-topics");
                assertThat(done.getKey()).isTrue();
                assertThat(done.getValue()).as("a completion").anySatisfy(n -> assertThat(n).contains("rdr229-stamp-topics").contains("completed"));
                var again = callWithNotices(ctx, "rdr229-stamp-topics");
                assertThat(again.getKey()).as("a second call finds it complete").isFalse();
                assertThat(again.getValue()).anySatisfy(n -> assertThat(n).contains("not an open move"));
            }
        }
    }

    // ---- fail safe -----------------------------------------------------------------------------------------------------------------

    @Test
    void anErrorInTheStep_returnsFalseAndLeavesTheMoveOpen_whenTheMigratorDoesNotOwnTheTable() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            try (Connection su = engine.pg.createConnection("")) {
                PgContainerHelper.createLoginRole(su, "coe_nonowner", "coe_nonowner_pw", false);
                PgContainerHelper.grantSchemaUsage(su, "nexus", "coe_nonowner");
            }
            engine.su(ctx -> {
                ctx.createTable(DSL.name("nexus", "coe_plain")).column("id", SQLDataType.INTEGER)
                    .constraint(DSL.constraint("coe_plain_check").check(DSL.field(DSL.name("id"), SQLDataType.INTEGER).ge(0))).execute();
                ctx.grant(DSL.privilege("SELECT")).on(DSL.table(DSL.name("nexus", "coe_plain"))).to(DSL.role("coe_nonowner")).execute();
                ctx.grant(DSL.privilege("SELECT"), DSL.privilege("UPDATE")).on(MOVES).to(DSL.role("coe_nonowner")).execute();
                return null;
            });
            registerMove(engine, "coe-nonowner", "coe_plain",
                "DO $v$ BEGIN IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.coe_plain'::pg_catalog.regclass "
                    + "AND conname = 'coe_plain_check') THEN ALTER TABLE nexus.coe_plain VALIDATE CONSTRAINT coe_plain_check; END IF; END $v$");
            try (Connection c = DriverManager.getConnection(engine.pg.getJdbcUrl(), "coe_nonowner", "coe_nonowner_pw")) {
                c.setAutoCommit(false);
                DSLContext ctx = ctx(c);
                switchOn(ctx);
                assertThat(readsEveryRow(ctx, "nexus", "coe_plain")).as("non-vacuity: the table has no row security, so the guard passes and the step goes on").isTrue();
                var r = callWithNotices(ctx, "coe-nonowner");
                assertThat(r.getKey()).as("the VALIDATE needs the table's owner: the step returns false, it does not raise").isFalse();
                assertThat(r.getValue()).as("and says why").anySatisfy(n -> assertThat(n).contains("coe-nonowner").contains("42501"));
                assertThat(ctx.fetchValue(DSL.val(1))).as("the walk's transaction is still usable").isEqualTo(1);
                c.commit();
            }
            assertThat(completed(engine, "coe-nonowner")).as("the move stays open for the worker").isFalse();
        }
    }

    @Test
    void aLockWait_isBoundedFromTheFirstStatement_andTheSessionsOwnLockTimeoutIsRestored() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            Table<?> topics = DSL.table(DSL.name("nexus", "topics"));
            try (Connection holder = engine.pg.createConnection(""); Connection c = asMigrator(engine)) {
                holder.setAutoCommit(false);
                // ACCESS EXCLUSIVE on the driving table, held by another transaction: even the emptiness probe has to wait for it
                ctx(holder).alterTable(topics).addColumn(DSL.name("coe_lock_probe"), SQLDataType.INTEGER).execute();
                DSLContext ctx = ctx(c);
                switchOn(ctx);
                ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.inline("lock_timeout"), DSL.inline("37s"), DSL.inline(false))).fetch();
                long t0 = System.nanoTime();
                var r = callWithNotices(ctx, "rdr229-stamp-topics");
                long seconds = (System.nanoTime() - t0) / 1_000_000_000L;
                holder.rollback();
                assertThat(r.getKey()).as("the lock wait ends and the move is left open").isFalse();
                assertThat(seconds).as("after the step's own 5 s bound, not the session's 37 s and not for ever").isBetween(3L, 30L);
                assertThat(r.getValue()).anySatisfy(n -> assertThat(n).contains("rdr229-stamp-topics"));
                assertThat(ctx.select(DSL.function("current_setting", SQLDataType.VARCHAR, DSL.inline("lock_timeout"))).fetchOne(0, String.class))
                    .as("the session's lock_timeout is what it was before the call").isEqualTo("37s");
            }
            assertThat(completed(engine, "rdr229-stamp-topics")).isFalse();
            // and once the lock is gone the same call completes it
            try (Connection c = asMigrator(engine)) {
                DSLContext ctx = ctx(c);
                switchOn(ctx);
                assertThat(call(ctx, "rdr229-stamp-topics")).isTrue();
            }
        }
    }

    // ---- the CHECK still guards the table after a move completed on empty -------------------------------------------------------------

    @Test
    void aNameOnlyInsertIntoATableWhoseMoveCompletedOnEmpty_raisesCheckViolation() throws Exception {
        try (var engine = new Rdr229RenameEngine().completeOnEmpty(true).workerAtBoot(false)) {
            engine.boot();
            assertThat(engine.moveCompleted("rdr229-stamp-canary_query_ring")).as("non-vacuity: the walk completed the ring's move on its empty table").isTrue();
            assertThat(checkValidated(engine, "canary_query_ring_collection_id_check")).isTrue();
            String tenant = "coe-nameonly";
            String name = coll("coenameonly", 1);
            engine.newTenant(tenant);
            engine.su(ctx -> {
                PgContainerHelper.insertCollection(ctx, tenant, name);
                return null;
            });
            assertThatThrownBy(() -> engine.su(ctx -> {
                Rdr229RenameSeeds.ringNameOnly(ctx, tenant, name);
                return null;
            })).as("a writer that stamps only the name is refused: the move's completion on an empty table did not drop the CHECK")
                .hasRootCauseInstanceOf(org.postgresql.util.PSQLException.class)
                .satisfies(e -> assertThat(((org.postgresql.util.PSQLException) rootCause(e)).getSQLState()).isEqualTo("23514"));
            engine.su(ctx -> {
                Rdr229RenameSeeds.ring(ctx, tenant, name);
                return null;
            });
            assertThat(hasRows(engine, "nexus", "canary_query_ring")).as("control: the id-stamped write is accepted").isTrue();
        }
    }

    private static Throwable rootCause(Throwable t) {
        while (t.getCause() != null) {
            t = t.getCause();
        }
        return t;
    }

    // ---- order ------------------------------------------------------------------------------------------------------------------

    private static String resource(String path) throws IOException {
        try (InputStream in = Rdr229CompleteOnEmptyTest.class.getClassLoader().getResourceAsStream(path)) {
            assertThat(in).as(path + " is on the classpath").isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    @Test
    void theRegisteringChangesetsComeAfterTheStampMovesAndBeforeEveryP35bChangeset() throws Exception {
        String master = resource("db/changelog/db.changelog-master.xml");
        List<String> includes = new ArrayList<>();
        Matcher m = Pattern.compile("<include file=\"db/changelog/([^\"]+)\"").matcher(master);
        while (m.find()) {
            includes.add(m.group(1));
        }
        int stamps = includes.indexOf("vectors-070-collection-id-stamp-moves.xml");
        int restamp = includes.indexOf("vectors-071-collection-id-restamp.xml");
        int step = includes.indexOf("vectors-087-rdr229-complete-on-empty.xml");
        int readers = includes.indexOf("vectors-078-rdr229-p35b-readers-continue.xml");
        int annById = includes.indexOf("vectors-084-rdr229-ann-query-by-id.xml");
        assertThat(List.of(stamps, restamp, step, readers, annById)).as("non-vacuity: all five includes are in the master changelog").doesNotContain(-1);
        assertThat(step).as("after the stamp moves and their owner-read policies (one file) and the restamp function").isGreaterThan(Math.max(stamps, restamp));
        assertThat(step).as("before vectors-078, whose CONTINUE gates read the moves' completed_at").isLessThan(readers);
        assertThat(step).as("and before vectors-084's").isLessThan(annById);

        // within the file: the function is created before the changeset that calls it
        String file = resource("db/changelog/vectors-087-rdr229-complete-on-empty.xml");
        int create = file.indexOf("CREATE OR REPLACE FUNCTION nexus.data_move_complete_on_empty");
        int call = file.indexOf("SELECT nexus.data_move_complete_on_empty(");
        assertThat(create).as("the function is defined in the file").isNotNegative();
        assertThat(call).as("and called in it, after its definition").isGreaterThan(create);
    }
}
