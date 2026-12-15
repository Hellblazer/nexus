// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.P41DropPass.Cause;
import dev.nexus.service.datamove.P41DropPass.Outcome;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.P41DropGuard;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.Clock;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), Phase B step 1: {@link P41DropPass} registers the irreversible drop move ({@link P41DropMove#LABEL}) only when every
 * condition of the plan holds, says which one does not when it refuses, and registers exactly one row once all hold. Design of record: T2
 * {@code nexus/rdr229-p41-plan-2026-12-05}, "Phase B: step 1, P41DropPass + arming", and every amendment under "## Amendments" that names Phase B;
 * Sam's ruling 2026-12-05 (arming option 2, T2 {@code nexus/sam-ruling-rdr229-p40-p43-p41-asks-2026-12-05}).
 *
 * <p><b>Written red.</b> It stands on the skeleton {@link P41DropPass}, which never registers and reports no refusal, so every test here fails until the
 * real pass exists: the planted-failure tests on the missing {@link Cause}, the all-clear tests on the missing row.
 *
 * <p><b>The store.</b> P4.1's real starting state, built once: {@link Rdr229PostDropSchemaFixture#bootPreDropStore} (the real walk, the second boot's
 * form A changesets, every stamp move complete, the id unique indexes built), then gate 3 latched through the engine's own
 * {@link CompletionCheck#insertLatch} and {@code rdr229-name-key-drop} registered and completed by the production worker. Each test works on its own {@code CREATE DATABASE ...
 * TEMPLATE} copy, so a plant (a dropped index, a deleted row, a dropped trigger) needs no repair and no test sees another's.
 *
 * <p><b>Each refusal is one planted failure on a store that is otherwise the all-clear store</b>; the test asserts the outcome is
 * {@link Outcome#REFUSED}, that the refusals include the cause <i>with its culprit named in the detail</i> (the changeset id, the index, the constraint,
 * the table, the move), and that no row was registered. The all-clear test is the control: it registers exactly one row on the unplanted store, so a
 * refusal cannot be a store that was never healthy. Where a plant can be undone with a typed statement the test undoes it and expects the same pass to
 * register, so the plant alone is what held it back.
 *
 * <p><b>What this tree carries.</b> A1 is in it: {@code NonUniqueTwinCensus} and the id twins in {@link IdUniqueIndexPass#SPECS}
 * ({@code idx_ta_tenant_by_source_id}, the three {@code catalog_documents} twins, {@code idx_catalog_chunks_collection_id}), which the pass has built before this store is
 * used. {@code NamePathRetired.PRESENT} (stage B,
 * nexus-p2m1x.34) is not in this tree: {@link P41DropPass.Builds} carries it as a boolean the production wiring fills from the constant.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropPassIntegrationTest {

    private static final String VERSION = "9.9.9-p41-pass-test";
    private static final String CONTROL_DB = "p41_pass_ctl";
    private static final Table<?> LATCH = DSL.table(DSL.name("nexus", "rdr229_gate_latch"));
    private static final Table<?> DCL = DSL.table(DSL.name("public", "databasechangelog"));
    private static final Table<?> ARMS = DSL.table(DSL.name("nexus", MoveArming.TABLE));
    private static final Field<String> GATE = DSL.field(DSL.name("gate"), String.class);
    private static final Field<String> DCL_ID = DSL.field(DSL.name("id"), String.class);
    private static final String REEMBED_MOVE = "rdr229-reembed-source-model";
    private static final String TA_TWIN = "idx_ta_tenant_by_source_id";

    private PostgreSQLContainer<?> pg;
    private String baseDb;
    private int copies;
    private final List<Store> open = new ArrayList<>();

    // ── the stores ───────────────────────────────────────────────────────────────────────────────────────

    /** One test's own copy of the all-clear store: a superuser connection (plants), the typed context over it, and the admin connection the pass uses. */
    private final class Store implements AutoCloseable {
        final String db;
        final Connection su;
        final DSLContext ctx;
        final AdminConnection admin;

        Store(String db) throws Exception {
            this.db = db;
            this.su = DriverManager.getConnection(urlFor(db), pg.getUsername(), pg.getPassword());
            this.su.setAutoCommit(true);
            this.ctx = DSL.using(su, SQLDialect.POSTGRES);
            this.admin = new AdminConnection(urlFor(db), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        }

        P41DropPass pass() {
            return pass(true, true, false);
        }

        P41DropPass pass(boolean namePathRetired, boolean b3Present, boolean armRequired) {
            return new P41DropPass(admin, VERSION, new P41DropPass.Builds(namePathRetired, b3Present), armRequired);
        }

        P41DropPass passWithEnv(java.util.function.Function<String, String> env) {
            return new P41DropPass(admin, VERSION, new P41DropPass.Builds(true, true), env);
        }

        int rows() {
            return ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(P41DropMove.LABEL));
        }

        @Override
        public void close() throws Exception {
            su.close();
            try (Connection ctl = DriverManager.getConnection(urlFor(CONTROL_DB), pg.getUsername(), pg.getPassword())) {
                PgContainerHelper.dropDatabaseIfExists(ctl, db);
            }
        }
    }

    private String urlFor(String db) {
        return "jdbc:postgresql://" + pg.getHost() + ":" + pg.getMappedPort(PostgreSQLContainer.POSTGRESQL_PORT) + "/" + db;
    }

    private Store fresh() throws Exception {
        String db = "p41_pass_t" + (++copies);
        try (Connection ctl = DriverManager.getConnection(urlFor(CONTROL_DB), pg.getUsername(), pg.getPassword())) {
            PgContainerHelper.cloneDatabase(ctl, baseDb, db);
        }
        Store s = new Store(db);
        open.add(s);
        return s;
    }

    @AfterEach
    void dropCopies() throws Exception {
        for (Store s : open) {
            s.close();
        }
        open.clear();
    }

    @BeforeAll
    void buildTheAllClearStore() throws Exception {
        pg = BootedSchema.startContainer();
        baseDb = pg.getDatabaseName();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, VERSION, false);
            var admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
            assertThat(NameKeyDropMove.registerIfAbsent(latchedSnapshot(), ctx, VERSION)).as("the name-key drop move is registered").isTrue();
            // the test containers start with the complete-on-empty step OFF (PgContainerRecipe.baseCommand), and the name-key drop move's driving table is empty
            // here, so without it the walk never completes the move; a fresh install has it on
            PgContainerHelper.setCompleteOnEmpty(su, true);
            completeNameKeyDrop(ctx, admin);
            PgContainerHelper.setCompleteOnEmpty(su, false);
            assertThat(PgCatalogProbes.indexIsValid(ctx, TA_TWIN)).as("non-vacuity: the pass built the A1 twin").isTrue();
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.createDatabase(su, CONTROL_DB);
        }
    }

    @AfterAll
    void stop() {
        if (pg != null) {
            pg.stop();
        }
    }

    private static CompletionCheck.Result latchedSnapshot() {
        return new CompletionCheck.Result(true, true, true, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, true, false, false, CompletionCheck.RenameState.NOT_READ);
    }

    /** The production worker (the one {@code BootedSchema} drives) completes the registered name-key drop move: its on_complete drops the name keys. */
    private static void completeNameKeyDrop(DSLContext ctx, AdminConnection admin) throws Exception {
        completeMove(ctx, admin, NameKeyDropMove.LABEL);
    }

    private static void completeMove(DSLContext ctx, AdminConnection admin, String label) throws Exception {
        Clock clock = Clock.systemUTC();
        var installer = new DmlUtilsInstaller(true);
        try (var worker = new DataMoveWorker(admin, installer, new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
            "p41-pass-test", clock, new MoveStates(clock), new DataMoveFailureHandler(admin, "p41-pass-test", clock),
            new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {   // the worker of an engine that carries stage B and the B3 requirements
            long deadline = System.nanoTime() + Duration.ofMinutes(2).toNanos();
            while (ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(label), DATA_MOVES.COMPLETED_AT.isNotNull()) == 0) {
                worker.runCycle();
                if (System.nanoTime() > deadline) {
                    throw new AssertionError(label + " did not complete in two minutes");
                }
                Thread.sleep(50);
            }
        }
    }

    // ── helpers shared by the tests ──────────────────────────────────────────────────────────────────────

    /**
     * One tick that must refuse: the outcome is {@code REFUSED}, the refusals include {@code cause} with {@code culprit} in the detail (the operator
     * reads what to fix), and nothing is registered.
     */
    private void assertRefused(Store s, P41DropPass pass, Cause cause, String culprit) {
        assertThat(pass.runOnce()).as("a tick over a store with one planted failure (%s) refuses", cause).isEqualTo(Outcome.REFUSED);
        assertThat(pass.lastRefusals()).as("the refusals name %s and what is at fault", cause)
            .anySatisfy(r -> {
                assertThat(r.cause()).isEqualTo(cause);
                assertThat(r.detail()).as("the detail names the culprit").contains(culprit);
            });
        assertThat(s.rows()).as("nothing is registered while %s", cause).isZero();
    }

    private void assertRegisteredOnce(Store s, P41DropPass pass) {
        assertThat(pass.runOnce()).as("refusals: %s", pass.lastRefusals()).isEqualTo(Outcome.REGISTERED);
        assertThat(pass.lastRefusals()).isEmpty();
        assertThat(s.rows()).isEqualTo(1);
    }

    /** The first id of the P3.5b changeset list, the one the plant removes from {@code databasechangelog}. */
    private static String aP35bChangeset() {
        return P35bChangesets.fromResource().stream().sorted().findFirst().orElseThrow();
    }

    /**
     * The end of the path on a fresh install (RDR-229 P4.1, linda 2026-12-06): the registered move on an empty store with no worker libraries finishes
     * on empty through the production worker and finisher, and Phase C's own {@code on_complete} drops the name columns.
     */
    @Test
    void theRegisteredMove_onAnEmptyStoreWithNoWorkerLibraries_finishesOnEmpty_andTheNameColumnsAreGone() throws Exception {
        Store s = fresh();
        assertRegisteredOnce(s, s.pass());
        assertThat(dev.nexus.service.PgCatalogProbes.columnExists(s.ctx, "nexus", "chunks", "collection")).as("non-vacuity: the name column is there").isTrue();
        assertThat(s.ctx.fetchCount(DSL.table(DSL.name("nexus", "catalog_collections")))).as("non-vacuity: the registry is empty, a fresh install").isZero();
        PgContainerHelper.setCompleteOnEmpty(s.su, true);

        completeMove(s.ctx, s.admin, P41DropMove.LABEL);

        assertThat(s.ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(P41DropMove.LABEL), DATA_MOVES.COMPLETED_AT.isNotNull())).as("completed_at is set").isEqualTo(1);
        assertThat(dev.nexus.service.PgCatalogProbes.columnExists(s.ctx, "nexus", "chunks", "collection")).as("chunks.collection is gone").isFalse();
        assertThat(dev.nexus.service.PgCatalogProbes.columnExists(s.ctx, "nexus", "topic_assignments", "source_collection")).as("topic_assignments.source_collection is gone").isFalse();
    }

    // ── the control: all clear ───────────────────────────────────────────────────────────────────────────

    @Test
    void theAllClearStoreHoldsEveryPredicateThePassReads() throws Exception {
        Store s = fresh();
        List<String> failing = new ArrayList<>();
        if (s.ctx.fetchCount(LATCH, GATE.eq(CompletionCheck.GATE3)) == 0) {
            failing.add("gate 3 latch row");
        }
        if (s.ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(NameKeyDropMove.LABEL), DATA_MOVES.COMPLETED_AT.isNotNull()) == 0) {
            failing.add(NameKeyDropMove.LABEL + " completed");
        }
        if (s.ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(REEMBED_MOVE), DATA_MOVES.COMPLETED_AT.isNotNull()) == 0) {
            failing.add(REEMBED_MOVE + " completed");
        }
        var recorded = s.ctx.select(DCL_ID).from(DCL).where(DCL_ID.in(P35bChangesets.fromResource())).fetchSet(DCL_ID);
        if (!recorded.containsAll(P35bChangesets.fromResource())) {
            failing.add("P3.5b changesets recorded");
        }
        if (s.ctx.fetchCount(DCL, DCL_ID.eq(MoveArming.CHANGESET_ID)) == 0) {
            failing.add("arming changeset " + MoveArming.CHANGESET_ID + " recorded");
        }
        if (!IdUniqueIndexPass.allValid(s.ctx)) {
            failing.add("IdUniqueIndexPass.allValid");
        }
        if (!IdKeyIndexCensus.unsupported(s.ctx).isEmpty()) {
            failing.add("IdKeyIndexCensus.unsupported " + IdKeyIndexCensus.unsupported(s.ctx));
        }
        var twins = NonUniqueTwinCensus.unsupported(s.ctx, NonUniqueTwinCensus.P41_FULL);
        if (!twins.isEmpty()) {
            failing.add("NonUniqueTwinCensus.unsupported(P41_FULL) " + twins + "");
        }
        assertThat(failing).as("the predicates the pass reads, on the store every refusal test starts from").isEmpty();
    }

    @Test
    void allClear_registersExactlyOneRow_withTheMovesShape_andOnlyOnce() throws Exception {
        Store s = fresh();
        assertThat(NonUniqueTwinCensus.nameHolding(s.ctx, NonUniqueTwinCensus.P41_FULL))
            .as("non-vacuity: the census looks at name-holding indexes, so an empty answer is not read as a pass").isNotEmpty().contains("idx_ta_tenant_by_source");
        assertThat(s.rows()).as("nothing registered before the tick").isZero();
        P41DropPass pass = s.pass();

        assertRegisteredOnce(s, pass);

        var row = s.ctx.selectFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
        assertThat(row.getChangesetId()).isEqualTo("engine:rdr229-p41-drop:" + VERSION);
        assertThat(row.getDrivingSchema()).isEqualTo("nexus");
        assertThat(row.getDrivingTable()).as("the registry is the driving table, as the name-key drop move's is").isEqualTo("catalog_collections");
        assertThat(row.getChunkSize()).isEqualTo(10_000);
        assertThat(row.getSleepMs()).isEqualTo(8_000);
        assertThat(row.getStatementTimeoutMs()).as("the move's statement bound (plan, step 1 shape; lock_timeout 700 is half of it)").isEqualTo(1_400);
        assertThat(row.getOnComplete()).as("the Phase C on_complete resource is stored in the row").isNotBlank();
        assertThat(row.getCompletedAt()).as("registered open: the worker completes it").isNull();

        assertThat(pass.runOnce()).as("the same pass has seen the row").isEqualTo(Outcome.FINISHED);
        assertThat(s.pass().runOnce()).as("a second pass object (the next boot, a peer engine) adds nothing").isEqualTo(Outcome.PRESENT);
        assertThat(s.pass().runOnce()).isEqualTo(Outcome.PRESENT);
        assertThat(s.rows()).as("once only (ON CONFLICT (label) DO NOTHING)").isEqualTo(1);
    }

    /**
     * Plan Phase B accept line B2, asserted rather than assumed: the transaction that registers the drop move (the pass's one admin transaction, in which
     * {@link P41DropGuard#lockRegistration} is taken, the conditions are read and {@link P41DropMove#registerIfAbsent} inserts) runs at READ COMMITTED.
     * The conditions are read after the registration lock; under REPEATABLE READ or SERIALIZABLE the snapshot is fixed by the transaction's first statement,
     * before a down-step's lock wait ends, so a down-step that commits during the wait would be read as if it had not. The pass sets no level of its own, so
     * the level is the connection's: the driver's default or the role's and database's {@code default_transaction_isolation}.
     *
     * <p>The level is read from inside the registering transaction: the test adds a column to {@code data_moves}, on its own database copy, whose DEFAULT is
     * {@code current_setting('transaction_isolation')}. The registering INSERT does not name the column, so the default is evaluated in the INSERT's own
     * transaction and committed with the row. Nothing in the pass changes for the observation. The control: the drop move's row carries a non-empty value
     * there, so the default ran.
     */
    @Test
    void theRegisteringTransactionRunsAtReadCommitted() throws Exception {
        Store s = fresh();
        Field<String> seen = DSL.field(DSL.name("p41_isolation_seen"), SQLDataType.VARCHAR.nullable(true).defaultValue(
            DSL.function("current_setting", SQLDataType.VARCHAR, DSL.inline("transaction_isolation"))));
        s.ctx.alterTable(DSL.table(DSL.name("nexus", "data_moves"))).addColumn(seen).execute();

        assertRegisteredOnce(s, s.pass());

        String level = s.ctx.select(DSL.field(DSL.name("p41_isolation_seen"), String.class)).from(DATA_MOVES)
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(0, String.class);
        assertThat(level).as("non-vacuity: the default ran in the registering INSERT and recorded a level").isNotNull().isNotEmpty();
        assertThat(level).as("the isolation level the registering transaction ran at").isEqualTo("read committed");
    }

    /**
     * Arming requires the gate in the row's text (review 0d32958a77 M5): {@code registerIfAbsent} is ON CONFLICT DO NOTHING, so a row registered by a
     * build whose {@code on_complete} lacked item 0 keeps that text, and its worker runs it. A pass that finds such a row, not complete, refuses and logs;
     * it does not call the row armed. A row whose text carries the gate is found as before.
     */
    @Test
    void anExistingOpenRowWhoseTextLacksTheBuildsGate_isRefusedAndNeverCalledPresent() throws Exception {
        Store s = fresh();
        assertRegisteredOnce(s, s.pass());
        String gated = s.ctx.select(DATA_MOVES.ON_COMPLETE).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(DATA_MOVES.ON_COMPLETE);
        assertThat(gated).as("non-vacuity: the registered text reads the setting").contains(P41DropBuilds.SETTING);
        s.ctx.update(DATA_MOVES).set(DATA_MOVES.ON_COMPLETE, gated.replace(P41DropBuilds.SETTING, "nexus.some_other_setting"))
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();

        P41DropPass pass = s.pass();
        assertThat(pass.runOnce()).as("an open row with no gate in its text").isEqualTo(Outcome.REFUSED);
        assertThat(pass.lastRefusals()).extracting(P41DropPass.Refusal::cause).containsExactly(Cause.ROW_TEXT_LACKS_BUILDS_GATE);
        assertThat(pass.runOnce()).as("and it stays refused: the pass is not finished").isEqualTo(Outcome.REFUSED);

        // a comment that names the setting is not the gate: the exact item 0 block must be in the text (review 54471 (b))
        String block = P41DropBuilds.gateBlock(gated);
        assertThat(block).as("non-vacuity: the registered text carries the item 0 block").isNotNull().contains("$p41builds$").isNotEqualTo(gated);
        s.ctx.update(DATA_MOVES).set(DATA_MOVES.ON_COMPLETE, gated.replace(block, "/* the item 0 gate reads " + P41DropBuilds.SETTING + " here */"))
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        P41DropPass commentOnly = s.pass();
        assertThat(commentOnly.runOnce()).as("a text that only mentions the setting in a comment").isEqualTo(Outcome.REFUSED);
        assertThat(commentOnly.lastRefusals()).extracting(P41DropPass.Refusal::cause).containsExactly(Cause.ROW_TEXT_LACKS_BUILDS_GATE);

        s.ctx.update(DATA_MOVES).set(DATA_MOVES.ON_COMPLETE, gated).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        assertThat(s.pass().runOnce()).as("with the gate in the text it is the row it always was").isEqualTo(Outcome.PRESENT);

        s.ctx.update(DATA_MOVES).set(DATA_MOVES.ON_COMPLETE, "select 1").set(DATA_MOVES.COMPLETED_AT, java.time.OffsetDateTime.now())
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        assertThat(s.pass().runOnce()).as("a complete row has nothing left to gate").isEqualTo(Outcome.PRESENT);
    }

    /**
     * The refusal is for a row a worker can still run (review 54471 M8). A failed row is never retried and a superseded row is not in the worker's open set, so the
     * replacement the runbook names clears the refusal; a paused row is only held, so it stays refused.
     */
    @Test
    void aRowWhoseTextLacksTheGate_isRefusedWhilePausedAndNotOnceFailedOrSuperseded() throws Exception {
        Store s = fresh();
        assertRegisteredOnce(s, s.pass());
        String gated = s.ctx.select(DATA_MOVES.ON_COMPLETE).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(DATA_MOVES.ON_COMPLETE);
        s.ctx.update(DATA_MOVES).set(DATA_MOVES.ON_COMPLETE, gated.replace(P41DropBuilds.SETTING, "nexus.some_other_setting"))
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        assertThat(s.pass().runOnce()).as("non-vacuity: open, it is refused").isEqualTo(Outcome.REFUSED);

        s.ctx.update(DATA_MOVES).set(DATA_MOVES.PAUSED_AT, java.time.OffsetDateTime.now()).set(DATA_MOVES.PAUSED_BY, "test")
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        assertThat(s.pass().runOnce()).as("paused is a hold, not an undo: a resume would run the text").isEqualTo(Outcome.REFUSED);
        s.ctx.update(DATA_MOVES).setNull(DATA_MOVES.PAUSED_AT).setNull(DATA_MOVES.PAUSED_BY).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();

        var replacement = s.ctx.fetchOne(DATA_MOVES, DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).copy();
        replacement.setLabel(P41DropMove.LABEL + "-2");
        replacement.setSupersedes(P41DropMove.LABEL);
        replacement.setOnComplete(gated);
        s.ctx.executeInsert(replacement);
        P41DropPass superseded = s.pass();
        assertThat(superseded.runOnce()).as("a row a replacement supersedes is not in the worker's open set").isEqualTo(Outcome.PRESENT);
        assertThat(superseded.lastRefusals()).isEmpty();
        s.ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL + "-2")).execute();
        assertThat(s.pass().runOnce()).as("non-vacuity: without the replacement it is refused again").isEqualTo(Outcome.REFUSED);

        s.ctx.update(DATA_MOVES).set(DATA_MOVES.FAILED_AT, java.time.OffsetDateTime.now()).set(DATA_MOVES.FAILURE, "test")
            .where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        assertThat(s.pass().runOnce()).as("a failed row is never retried").isEqualTo(Outcome.PRESENT);
    }

    @Test
    void theLabelIsTheOneEveryRollbackGuardRefusesOn() {
        assertThat(P41DropMove.LABEL).as("Phase B accept line: the guards in vectors-068, the down-step and the re-add match this label exactly")
            .isEqualTo(P41DropGuard.LABEL);
    }

    // ── gate 3, the name-key drop move, P3.5b ────────────────────────────────────────────────────────────

    @Test
    void gate3NotLatched_refuses_andRegistersOnceItLatches() throws Exception {
        Store s = fresh();
        s.ctx.deleteFrom(LATCH).where(GATE.eq(CompletionCheck.GATE3)).execute();
        P41DropPass pass = s.pass();

        assertRefused(s, pass, Cause.GATE3_NOT_LATCHED, CompletionCheck.GATE3);

        CompletionCheck.insertLatch(s.ctx, CompletionCheck.GATE3, VERSION, false);
        assertRegisteredOnce(s, pass);
    }

    @Test
    void theNameKeyDropMoveNotComplete_refuses_namingTheMove_andRegistersOnceItCompletes() throws Exception {
        Store s = fresh();
        s.ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(NameKeyDropMove.LABEL)).execute();
        P41DropPass pass = s.pass();

        assertRefused(s, pass, Cause.NAME_KEY_DROP_INCOMPLETE, NameKeyDropMove.LABEL);

        s.ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).where(DATA_MOVES.LABEL.eq(NameKeyDropMove.LABEL)).execute();
        assertRegisteredOnce(s, pass);
    }

    @Test
    void aP35bChangesetNotRecorded_refuses_namingTheChangeset() throws Exception {
        Store s = fresh();
        String missing = aP35bChangeset();
        assertThat(P35bChangesets.fromResource()).as("non-vacuity: the resource lists changesets").isNotEmpty();
        assertThat(s.ctx.fetchCount(DCL, DCL_ID.eq(missing))).as("non-vacuity: the store recorded it before the plant").isPositive();
        s.ctx.deleteFrom(DCL).where(DCL_ID.eq(missing)).execute();

        assertRefused(s, s.pass(), Cause.P35B_CHANGESET_UNRECORDED, missing);
    }

    // ── the two build constants ──────────────────────────────────────────────────────────────────────────

    @Test
    void aBuildWithoutStageB_namePathRetiredFalse_refuses_andRegistersWithIt() throws Exception {
        Store s = fresh();

        assertRefused(s, s.pass(false, true, false), Cause.NAME_PATH_NOT_RETIRED, "NamePathRetired");

        assertRegisteredOnce(s, s.pass(true, true, false));
    }

    @Test
    void aBuildWithoutTheB3Requirements_refuses_andRegistersWithThem() throws Exception {
        Store s = fresh();

        assertRefused(s, s.pass(true, false, false), Cause.B3_CONSTANT_ABSENT, "B3");

        assertRegisteredOnce(s, s.pass(true, true, false));
    }

    // ── the arming ───────────────────────────────────────────────────────────────────────────────────────

    @Test
    void theArmingChangesetNotRecorded_refuses_evenWithTheSettingOff() throws Exception {
        Store s = fresh();
        assertThat(s.ctx.fetchCount(DCL, DCL_ID.eq(MoveArming.CHANGESET_ID))).as("non-vacuity: the store recorded the arming changeset").isPositive();
        s.ctx.deleteFrom(DCL).where(DCL_ID.eq(MoveArming.CHANGESET_ID)).execute();

        assertRefused(s, s.pass(true, true, false), Cause.ARMING_CHANGESET_UNRECORDED, MoveArming.CHANGESET_ID);
    }

    @Test
    void theSettingOnAndNoArmRow_refuses_andTheSettingOffDoesNotNeedOne() throws Exception {
        Store s = fresh();
        assertThat(s.ctx.fetchCount(ARMS)).as("non-vacuity: no arm row on the store").isZero();

        assertRefused(s, s.pass(true, true, true), Cause.ARM_ROW_ABSENT, P41DropMove.LABEL);

        assertRegisteredOnce(s, s.pass(true, true, false));   // "automatic elsewhere": the same store, the setting off, registers
    }

    @Test
    void theSettingOnAndAnArmRowForAnotherMove_stillRefuses() throws Exception {
        Store s = fresh();
        arm(s, "some-other-irreversible-move");

        assertRefused(s, s.pass(true, true, true), Cause.ARM_ROW_ABSENT, P41DropMove.LABEL);
    }

    @Test
    void theSettingOnAndTheArmRowPresent_registers() throws Exception {
        Store s = fresh();
        arm(s, P41DropMove.LABEL);

        assertRegisteredOnce(s, s.pass(true, true, true));
    }

    private static void arm(Store s, String label) {
        s.ctx.insertInto(ARMS)
            .set(DSL.field(DSL.name("move_label"), String.class), label)
            .set(DSL.field(DSL.name("armed_by"), String.class), "p41-pass-test")
            .set(DSL.field(DSL.name("restore_point"), String.class), "pgbackrest-test-restore-point")
            .execute();
    }

    // ── the id indexes ───────────────────────────────────────────────────────────────────────────────────

    @Test
    void anIdUniqueIndexMissing_refuses_namingTheIndex() throws Exception {
        Store s = fresh();
        assertThat(IdUniqueIndexPass.allValid(s.ctx)).as("non-vacuity: valid before the plant").isTrue();
        PgContainerHelper.dropIndex(s.su, "nexus", "idx_pdf_pipeline_id_uq");
        assertThat(IdUniqueIndexPass.allValid(s.ctx)).as("non-vacuity: the plant is what allValid reads").isFalse();

        assertRefused(s, s.pass(), Cause.ID_UNIQUE_INDEX_NOT_VALID, "idx_pdf_pipeline_id_uq");
    }

    @Test
    void anIdKeyNoIndexSupports_refuses_namingTheKey() throws Exception {
        Store s = fresh();
        // the planted key of Rdr229IdKeyIndexCensusIntegrationTest: a foreign key on (tenant_id, collection_id) to the registry whose only index is on tenant_id
        var plant = DSL.table(DSL.name("nexus", "p41_pass_key_plant"));
        var tenant = DSL.field(DSL.name("tenant_id"), String.class);
        var id = DSL.field(DSL.name("collection_id"), Long.class);
        s.ctx.createTable(plant).column(tenant, org.jooq.impl.SQLDataType.CLOB.nullable(false)).column(id)
            .constraint(DSL.constraint("p41_pass_key_plant_collection_id_fk").foreignKey(tenant, id)
                .references(DSL.table(DSL.name("nexus", "catalog_collections")), tenant, id)).execute();
        s.ctx.createIndex(DSL.name("p41_pass_key_plant_tenant")).on(plant, tenant).execute();
        assertThat(IdKeyIndexCensus.unsupported(s.ctx)).extracting(IdKeyIndexCensus.Key::constraint)
            .as("non-vacuity: the census reads the plant as unsupported").contains("p41_pass_key_plant_collection_id_fk");

        assertRefused(s, s.pass(), Cause.ID_KEY_INDEX_UNSUPPORTED, "p41_pass_key_plant_collection_id_fk");
    }

    @Test
    void aNameIndexWithNoIdTwin_refuses_namingTheIndex_overTheWholeDropList() throws Exception {
        Store s = fresh();
        // a plain index that names topics.collection in its key and has no id counterpart: a table of step 4, so the FULL list is what finds it
        s.ctx.createIndex(DSL.name("p41_pass_name_plant")).on(DSL.table(DSL.name("nexus", "topics")), DSL.field(DSL.name("tenant_id")),
            DSL.field(DSL.name("collection")), DSL.field(DSL.name("label"))).execute();
        assertThat(NonUniqueTwinCensus.nameHolding(s.ctx, NonUniqueTwinCensus.P41_FULL))
            .as("non-vacuity: the census looks at the plant, so its answer is not an empty list read as a pass").contains("p41_pass_name_plant");
        assertThat(NonUniqueTwinCensus.unsupported(s.ctx, NonUniqueTwinCensus.P41_FULL)).extracting(NonUniqueTwinCensus.Finding::index)
            .contains("p41_pass_name_plant");

        assertRefused(s, s.pass(), Cause.NON_UNIQUE_TWIN_MISSING, "p41_pass_name_plant");
    }

    @Test
    void theTopicAssignmentsSourceTwinAbsent_refuses_namingTheIndex() throws Exception {
        Store s = fresh();
        assertThat(indexValid(s.ctx, TA_TWIN)).as("non-vacuity: present and VALID before the plant").isTrue();
        PgContainerHelper.dropIndex(s.su, "nexus", TA_TWIN);

        assertRefused(s, s.pass(), Cause.TOPIC_ASSIGNMENTS_SOURCE_TWIN_NOT_VALID, TA_TWIN);
    }

    @Test
    void theTopicAssignmentsSourceTwinNotValid_refuses_namingTheIndex() throws Exception {
        Store s = fresh();
        // what a failed CREATE INDEX CONCURRENTLY leaves: the index is there and indisvalid is false
        var pgIndex = DSL.table(DSL.name("pg_catalog", "pg_index"));
        var indexOid = DSL.select(DSL.field(DSL.name("c", "oid"))).from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(TA_TWIN)).and(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"));
        s.ctx.update(pgIndex).set(DSL.field(DSL.name("indisvalid"), Boolean.class), false).where(DSL.field(DSL.name("indexrelid")).eq(indexOid)).execute();
        assertThat(indexValid(s.ctx, TA_TWIN)).as("non-vacuity: the plant made it INVALID").isFalse();

        assertRefused(s, s.pass(), Cause.TOPIC_ASSIGNMENTS_SOURCE_TWIN_NOT_VALID, TA_TWIN);
    }

    @Test
    void aNamePredicatePciIndexWithNoIdTwin_refuses_namingTheIndex() throws Exception {
        Store s = fresh();
        // DROP COLUMN takes an index whose predicate names the column, silently: that collection's search would lose its ANN index. The name of
        // a builder's index (pci_ and 24 hex digits) and the predicate PciCatalog reads
        String pci = "pci_000000000000000000000001";
        s.ctx.createIndex(DSL.name(pci)).on(DSL.table(DSL.name("nexus", "chunks")), DSL.field(DSL.name("tenant_id")))
            .where(DSL.field(DSL.name("collection"), String.class).eq("p41-probe")).execute();

        assertRefused(s, s.pass(), Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN, pci);
    }

    // ── the CHECKs ───────────────────────────────────────────────────────────────────────────────────────

    @Test
    void aP31CheckNotValidated_refuses_namingTheConstraint() throws Exception {
        Store s = fresh();
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "topics_collection_id_check")).as("non-vacuity: validated before the plant").isTrue();
        // topics_collection_id_check put back NOT VALID, as the down-step's re-add leaves it (the fixture's own planted failure)
        PgContainerHelper.runSuperuserTestChangelog(s.su, "db/changelog-test/db.changelog-test-rdr229-unvalidate-check.xml",
            "databasechangelog_test_rdr229_unvalidate", Map.of());
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "topics_collection_id_check")).isFalse();

        assertRefused(s, s.pass(), Cause.P31_CHECK_NOT_VALIDATED, "topics_collection_id_check");
    }

    @Test
    void theRegistryCheckNotValidated_refuses_namingIt() throws Exception {
        Store s = fresh();
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "catalog_collections_superseded_by_id_check")).as("non-vacuity").isTrue();
        PgContainerHelper.runSuperuserTestChangelog(s.su, "db/changelog-test/db.changelog-test-p41-unvalidate-registry-check.xml",
            "databasechangelog_test_p41_unvalidate_registry", Map.of());
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "catalog_collections_superseded_by_id_check")).isFalse();

        assertRefused(s, s.pass(), Cause.P31_CHECK_NOT_VALIDATED, "catalog_collections_superseded_by_id_check");
    }

    @Test
    void chunksCollectionIdNotNullNotValidated_refuses_theQ1KeyGuard() throws Exception {
        Store s = fresh();
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "chunks_collection_id_not_null")).as("non-vacuity").isTrue();
        PgContainerHelper.runSuperuserTestChangelog(s.su, "db/changelog-test/db.changelog-test-p41-unvalidate-chunks-key-check.xml",
            "databasechangelog_test_p41_unvalidate_chunks", Map.of());
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "chunks_collection_id_not_null")).isFalse();

        assertRefused(s, s.pass(), Cause.P31_CHECK_NOT_VALIDATED, "chunks_collection_id_not_null");
    }

    @Test
    void aDownSteppedStoreThatWasNeverReAdded_refuses_everyIdnnCheckAbsent() throws Exception {
        Store s = fresh();
        assertThat(IdNotNullSignal.RESOURCE).isEqualTo("db/rdr229/p41-idnn-checks.tsv");
        // eleven CHECKs, ten on a store that has no queue table (the retired aspect queue is absent on most installs): none may be NOT VALID, and the ones there are many
        long present = idnnConstraints().stream().filter(c -> PgCatalogProbes.constraintValidated(s.ctx, c) != null).count();
        for (String c : idnnConstraints()) {
            assertThat(PgCatalogProbes.constraintValidated(s.ctx, c)).as("non-vacuity: %s is validated (or absent with its table) before the plant", c)
                .isNotEqualTo(Boolean.FALSE);
        }
        assertThat(present).as("non-vacuity: the store carries the vectors-088 CHECKs").isGreaterThanOrEqualTo(10);
        // the operator down-step drops every id CHECK (p31 list and p41-idnn list): the store is back to the pre-P3.1 shape
        PgContainerHelper.runSuperuserTestChangelog(s.su, "db/changelog-test/db.changelog-test-p31-downstep.xml",
            "databasechangelog_test_p31_downstep", Map.of());
        for (String c : idnnConstraints()) {
            assertThat(PgCatalogProbes.constraintValidated(s.ctx, c)).as("non-vacuity: %s is gone after the down-step", c).isNull();
        }

        P41DropPass pass = s.pass();
        assertThat(pass.runOnce()).isEqualTo(Outcome.REFUSED);
        assertThat(pass.lastRefusals()).filteredOn(r -> r.cause() == Cause.IDNN_CHECK_ABSENT_OR_NOT_VALID).extracting(P41DropPass.Refusal::detail)
            .as("each absent vectors-088 CHECK is named").anySatisfy(d -> assertThat(d).contains("topics_collection_id_not_null"))
            .anySatisfy(d -> assertThat(d).contains("chunk_orphaned_at_collection_id_not_null"));
        assertThat(s.rows()).isZero();
    }

    @Test
    void anIdnnCheckReAddedNotValid_refuses_thoughItIsThere() throws Exception {
        Store s = fresh();
        PgContainerHelper.runSuperuserTestChangelog(s.su, "db/changelog-test/db.changelog-test-p31-downstep.xml",
            "databasechangelog_test_p31_downstep", Map.of());
        PgContainerHelper.runSuperuserTestChangelog(s.su, "db/changelog-test/db.changelog-test-p31-readd.xml",
            "databasechangelog_test_p31_readd", Map.of());
        assertThat(PgCatalogProbes.constraintValidated(s.ctx, "topics_collection_id_not_null"))
            .as("non-vacuity: the re-add put it back, NOT VALID").isFalse();

        assertRefused(s, s.pass(), Cause.IDNN_CHECK_ABSENT_OR_NOT_VALID, "topics_collection_id_not_null");
    }

    /** Whether {@code nexus.<index>} exists and is VALID, read from the catalog. */
    private static boolean indexValid(DSLContext ctx, String index) {
        return ctx.select(DSL.field(DSL.name("i", "indisvalid"), Boolean.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(index)).and(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .fetchOptional(0, Boolean.class).orElse(false);
    }

    private static List<String> idnnConstraints() throws java.io.IOException {
        try (var in = P41DropPassIntegrationTest.class.getClassLoader().getResourceAsStream(IdNotNullSignal.RESOURCE)) {
            List<String> out = new ArrayList<>();
            for (String line : new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).split("\n")) {
                if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) {
                    continue;
                }
                out.add(line.split("\t")[3]);
            }
            assertThat(out).as("non-vacuity: the list names the eleven CHECKs").hasSize(11);
            return out;
        }
    }

    // ── the W-B triggers ─────────────────────────────────────────────────────────────────────────────────

    @Test
    void aWbTriggerMissing_refuses_namingTheTrigger() throws Exception {
        Store s = fresh();
        PgContainerHelper.dropTrigger(s.su, DSL.table(DSL.name("nexus", "topics")), "trg_topics_name_from_id");

        assertRefused(s, s.pass(), Cause.W_B_TRIGGER_MISSING, "trg_topics_name_from_id");
    }

    // ── P4.3's re-embed move ─────────────────────────────────────────────────────────────────────────────

    @Test
    void theReembedMoveNotComplete_withAnUnstampedJobRow_refuses_namingTheMove_andRegistersOnceItCompletes() throws Exception {
        Store s = fresh();
        s.ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(REEMBED_MOVE)).execute();
        // a reembed_jobs row the move has not stamped: both collections registered, the ids set (the idnn CHECKs forbid a row without them),
        // source_embedding_model still NULL, which is what the move fills
        String tenant = "p41-pass-tenant";
        String source = StampMoveSeeds.collection(tenant, 1);
        String target = StampMoveSeeds.collection(tenant, 2);   // two conformant names of different subjects: the registry's live tuple is unique
        PgContainerHelper.insertCollection(s.ctx, tenant, source, StampMoveSeeds.BGE);
        PgContainerHelper.insertCollection(s.ctx, tenant, target, StampMoveSeeds.BGE);
        s.ctx.insertInto(DSL.table(DSL.name("nexus", "reembed_jobs")))
            .set(DSL.field(DSL.name("tenant_id"), String.class), tenant)
            .set(DSL.field(DSL.name("job_id"), UUID.class), UUID.randomUUID())
            .set(DSL.field(DSL.name("source_collection"), String.class), source)
            .set(DSL.field(DSL.name("target_collection"), String.class), target)
            .set(DSL.field(DSL.name("source_collection_id"), Long.class), CollectionIds.require(s.ctx, tenant, source))
            .set(DSL.field(DSL.name("target_collection_id"), Long.class), CollectionIds.require(s.ctx, tenant, target))
            .set(DSL.field(DSL.name("state"), String.class), "planned")
            .set(DSL.field(DSL.name("started_at"), OffsetDateTime.class), OffsetDateTime.now())
            .set(DSL.field(DSL.name("updated_at"), OffsetDateTime.class), OffsetDateTime.now())
            .execute();
        assertThat(s.ctx.fetchCount(DSL.table(DSL.name("nexus", "reembed_jobs")),
            DSL.field(DSL.name("source_embedding_model")).isNull())).as("non-vacuity: an unstamped job row exists").isEqualTo(1);
        P41DropPass pass = s.pass();

        assertRefused(s, pass, Cause.REEMBED_MOVE_INCOMPLETE, REEMBED_MOVE);

        s.ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).where(DATA_MOVES.LABEL.eq(REEMBED_MOVE)).execute();
        assertRegisteredOnce(s, pass);
    }

    // ── the registration lock ────────────────────────────────────────────────────────────────────────────

    /**
     * Phase B accept line of {@link P41DropGuard}: the registration takes the lock the rollback guards take first. A holder of it (a down-step in
     * flight) keeps the row out: the tick registers nothing while the lock is held, and registers once it is released.
     */
    @Test
    void aRollbackGuardHoldingTheRegistrationLock_keepsTheRowOut_untilItLetsGo() throws Exception {
        Store s = fresh();
        P41DropPass pass = s.pass();
        var executor = Executors.newSingleThreadExecutor();
        try (Connection holder = DriverManager.getConnection(urlFor(s.db), pg.getUsername(), pg.getPassword())) {
            holder.setAutoCommit(false);
            P41DropGuard.lockRegistration(DSL.using(holder, SQLDialect.POSTGRES));

            CompletableFuture<Outcome> tick = CompletableFuture.supplyAsync(pass::runOnce, executor);
            Outcome during;
            try {
                during = tick.get(60, TimeUnit.SECONDS);
            } catch (TimeoutException e) {
                throw new AssertionError("the tick is still waiting on the registration lock a minute on: the pass has no lock bound", e);
            } catch (ExecutionException e) {
                throw new AssertionError("the tick threw instead of answering", e);
            }
            assertThat(during).as("the tick did not register while the lock was held").isNotEqualTo(Outcome.REGISTERED);
            assertThat(s.rows()).isZero();

            holder.rollback();
        } finally {
            executor.shutdownNow();
        }
        assertRegisteredOnce(s, pass);
    }

    // ── the pci_ positive case, the arming setting, the log ──────────────────────────────────────────────

    private static boolean namesCause(P41DropPass pass, Cause cause) {
        return pass.lastRefusals().stream().anyMatch(r -> r.cause() == cause);
    }

    @Test
    void aNamePredicatePciIndexWithAnIdTwinOnTheSameRelation_isNotRefused_andATwinOfAnotherCollectionDoesNotCount() throws Exception {
        Store s = fresh();
        String tenant = "p41-pass-pci";
        String probe = StampMoveSeeds.collection(tenant, 1);
        String other = StampMoveSeeds.collection(tenant, 2);   // two conformant names of different subjects: the registry's live tuple is unique
        PgContainerHelper.insertCollection(s.ctx, tenant, probe, StampMoveSeeds.BGE);
        PgContainerHelper.insertCollection(s.ctx, tenant, other, StampMoveSeeds.BGE);
        long probeId = CollectionIds.require(s.ctx, tenant, probe);
        long otherId = CollectionIds.require(s.ctx, tenant, other);
        Table<?> chunks = DSL.table(DSL.name("nexus", "chunks"));
        String nameIndex = "pci_000000000000000000000001";
        String twin = "pci_000000000000000000000002";
        s.ctx.createIndex(DSL.name(nameIndex)).on(chunks, DSL.field(DSL.name("tenant_id"))).where(DSL.field(DSL.name("collection"), String.class).eq(probe)).execute();
        s.ctx.createIndex(DSL.name(twin)).on(chunks, DSL.field(DSL.name("tenant_id"))).where(DSL.field(DSL.name("collection_id"), Long.class).eq(otherId)).execute();
        P41DropPass pass = s.pass();

        assertRefused(s, pass, Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN, nameIndex);   // control: a twin of ANOTHER collection is not this collection's twin

        PgContainerHelper.dropIndex(s.su, "nexus", twin);
        s.ctx.createIndex(DSL.name(twin)).on(chunks, DSL.field(DSL.name("tenant_id"))).where(DSL.field(DSL.name("collection_id"), Long.class).eq(probeId)).execute();
        assertThat(indexValid(s.ctx, twin)).as("non-vacuity: the id twin of the collection is VALID").isTrue();

        pass.runOnce();
        assertThat(namesCause(pass, Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN)).as("the name index has its id twin: it does not hold the registration back (%s)", pass.lastRefusals()).isFalse();
    }

    @Test
    void anInvalidArmSettingRefuses_namingTheSetting_andAnUnsetOrValidOneDoesNot() throws Exception {
        Store s = fresh();

        P41DropPass bad = s.passWithEnv(name -> MoveArming.ENV.equals(name) ? "maybe" : null);
        assertThat(bad.runOnce()).isEqualTo(Outcome.REFUSED);
        assertThat(bad.lastRefusals()).anySatisfy(r -> {
            assertThat(r.cause()).isEqualTo(Cause.ARM_SETTING_INVALID);
            assertThat(r.detail()).contains(MoveArming.ENV).contains("maybe");
        });
        assertThat(s.rows()).as("a typo in the setting must not read as automatic").isZero();

        P41DropPass on = s.passWithEnv(name -> MoveArming.ENV.equals(name) ? "on" : null);
        on.runOnce();
        assertThat(on.lastRefusals()).as("on, and no arm row").anySatisfy(r -> {
            assertThat(r.cause()).isEqualTo(Cause.ARM_ROW_ABSENT);
            assertThat(r.detail()).contains(P41DropMove.LABEL);
        });
        assertThat(s.rows()).as("on with no arm row registers nothing").isZero();

        // last: with every other condition clear, an unset setting is off, so it registers the row and raises no arming refusal
        P41DropPass unset = s.passWithEnv(name -> null);
        unset.runOnce();
        assertThat(unset.lastRefusals()).as("unset is off: no arming refusal").noneMatch(r -> r.cause() == Cause.ARM_SETTING_INVALID || r.cause() == Cause.ARM_ROW_ABSENT);
    }

    @Test
    void aRefusalIsLoggedOncePerBoot_notOncePerTick() throws Exception {
        Store s = fresh();
        s.ctx.deleteFrom(LATCH).where(GATE.eq(CompletionCheck.GATE3)).execute();
        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(P41DropPass.class);
        var appender = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        appender.start();
        logger.addAppender(appender);
        try {
            P41DropPass pass = s.pass();
            for (int i = 0; i < 3; i++) {
                assertThat(pass.runOnce()).isEqualTo(Outcome.REFUSED);
            }
            assertThat(appender.list.stream().filter(e -> e.getFormattedMessage().contains("cause=" + Cause.GATE3_NOT_LATCHED)).count())
                .as("three ticks, one line for the cause").isEqualTo(1);
            assertThat(appender.list).as("non-vacuity: the refusals were logged at all").anyMatch(e -> e.getFormattedMessage().contains("p41_drop_refused"));
            s.pass().runOnce();
            assertThat(appender.list.stream().filter(e -> e.getFormattedMessage().contains("cause=" + Cause.GATE3_NOT_LATCHED)).count())
                .as("a new boot (a new pass) says it again").isEqualTo(2);
        } finally {
            logger.detachAppender(appender);
        }
    }
}
