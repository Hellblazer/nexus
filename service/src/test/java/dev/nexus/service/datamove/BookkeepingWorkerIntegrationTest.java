// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.datamove.DataMoveTestFixtures.resource;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowableOfType;

import dev.nexus.service.PgContainerHelper;
import org.jooq.Configuration;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.conf.ParamType;
import org.jooq.conf.RenderQuotedNames;
import org.jooq.conf.Settings;
import org.jooq.impl.DSL;
import org.jooq.impl.DefaultConfiguration;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.testcontainers.containers.Container.ExecResult;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;

/**
 * nexus-qouqu.1.19: a bookkeeping write dml_utils makes through a pg_background worker cannot silently not happen.
 *
 * <p>The fault is the real one found on the published 1.0.4: {@code pg_background.so} is replaced on disk under a running
 * server, so a backend that already mapped the old image can still launch workers, but every new worker fails to load the
 * library and runs nothing. {@code pg_background_run} and {@code pg_background_outcome} report such a worker as completed
 * without error. The module is replaced here by rename with a file PostgreSQL refuses to load, and put back after each
 * test. {@link #theFault_aWorkerThatRanNothing_isReportedCompletedWithoutError} shows the fault is in force.
 *
 * <p>Such a worker reaches its launcher in one of two ways, by timing. Usually the launch succeeds and reading the result
 * raises 08006. A worker that has already stopped when the launch checks its start makes {@code pg_background_launch}
 * itself raise 53000 "could not start background process" (seen about one launch in thirty with the server short of CPU),
 * so every case accepts exactly those two.
 *
 * <p>The later cases cover what the same change does without that fault: a worker that exits FATAL keeps its SQLSTATE, and
 * a cancel of the calling session reaches the worker it is waiting for.
 */
class BookkeepingWorkerIntegrationTest extends DataMoveIntegrationBase {

    private static final String TEMPLATE_RESOURCE = "bookkeeping-template.sql";

    private final List<Connection> sessions = new ArrayList<>();
    private String module;
    private boolean broken;

    @BeforeEach
    void fixtures() throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-datamove-bookkeeping.xml",
            "databasechangelog_test_datamove_bookkeeping", Map.of());
        module = exec("sh", "-c", "ls /usr/lib/postgresql/*/lib/pg_background.so").strip();
    }

    @AfterEach
    void restore() throws Exception {
        repairModule();
        for (Connection c : sessions) {
            c.close();
        }
        sessions.clear();
    }

    // ── the fault ───────────────────────────────────────────────────────────────────────────────────────────

    @Test
    void theFault_aWorkerThatRanNothing_isReportedCompletedWithoutError() throws Exception {
        var old = oldImageSession();
        String write = ctx().insertInto(table("dm_test", "bk_probe"), DSL.field(DSL.name("n"), Integer.class)).values(1)
            .getSQL(ParamType.INLINED);
        breakModule();

        var outcome = new String[1];
        var thrown = catchThrowableOfType(org.jooq.exception.DataAccessException.class, () -> outcome[0] = String.valueOf(
            old.select(DSL.function(DSL.name("public", "pg_background_run"), SQLDataType.OTHER, DSL.val(write)))
                .fetchOne().value1()));

        if (thrown == null) {
            String[] fields = outcome[0].substring(1).split(",", -1);
            assertThat(fields[4]).as("completed, of %s", outcome[0]).isEqualTo("t");
            assertThat(fields[5]).as("has_error, of %s", outcome[0]).isEqualTo("f");
        } else {
            assertLaunchRefused(thrown.getCause(SQLException.class));
        }
        assertThat(ctx().fetchCount(table("dm_test", "bk_probe"))).as("the statement did not run").isZero();
    }

    // ── finalize_calculated_run ─────────────────────────────────────────────────────────────────────────────

    @Test
    void finalizing_whenTheWorkerNeverRuns_raises() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-final", "bk_parted", true, 0);
        calculateEveryLeaf(old, run);
        breakModule();

        var raised = sqlError(() -> call(old, "finalize_calculated_run", DSL.val(run)));

        assertWorkerNeverRan(raised, "lost connection to worker process");
        assertThat(raised.getMessage()).contains("finalizing run " + run + " failed");
        assertThat(boundariesCalculatedAt(run)).isNull();
    }

    @Test
    void partitionWise_withAHealthyModule_calculatesFinalizesAndCompletes() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-parted-ok", "bk_parted", true, 0);

        runChunks(old, "bk-parted-ok", "bk_parted");

        assertThat(boundariesCalculatedAt(run)).isNotNull();
        assertThat(runCompletedAt(run)).isNotNull();
        assertThat(ctx().fetchCount(table("dm_test", "bk_parted"), N.eq(1))).isEqualTo(100);
    }

    // ── record_migration_worker_failure ─────────────────────────────────────────────────────────────────────

    @Test
    void recordingAChunkFailure_whenTheWorkerNeverRuns_isLoud() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-rec", "bk_rows", false, 0);
        breakModule();

        call(old, "record_migration_worker_failure", DSL.val(run), DSL.val(0L), DSL.val("22012"), DSL.val("boom"));

        assertThat(serverLog()).contains("recording the failure of run " + run + " boundary 0 failed");
        assertThat(recordedErrors(run)).isZero();
    }

    @Test
    void recordingAChunkFailure_withAHealthyModule_writesTheRow() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-rec-ok", "bk_rows", false, 0);

        call(old, "record_migration_worker_failure", DSL.val(run), DSL.val(0L), DSL.val("22012"),
            DSL.val("boom with a '$x$' quote"));

        assertThat(recordedErrors(run)).isEqualTo(1);
    }

    // ── calculate_next_leaf_in_worker ───────────────────────────────────────────────────────────────────────

    @Test
    void recordingALeafFailure_whenTheRecordingWorkerNeverRuns_isLoud_andTheLeafErrorStillSurfaces() throws Exception {
        var old = oldImageSession();
        setting(old, "lock_timeout", "5s");
        long run = createRun(old, "bk-leaf", "bk_parted", true, 0);
        // the leaf worker claims the run row first: holding it keeps the worker until its lock_timeout (55P03)
        var holder = lockRun(run);

        var calculation = async(() -> call(old, "calculate_next_leaf_in_worker", DSL.val(run)));
        awaitBlockedWorker(calculation);
        breakModule();
        var raised = sqlError(() -> join(calculation));
        holder.configuration().connectionProvider().acquire().rollback();

        assertThat(raised.getSQLState()).as("the leaf's own error, not the recording's").isEqualTo("55P03");
        assertThat(serverLog()).containsPattern("could not record the failure of leaf [^\n]* of run " + run);
        assertThat(ctx().fetchCount(table("dml_utils_data", "migration_run_leaf"),
            DSL.field(DSL.name("state"), String.class).eq("failed"))).isZero();
    }

    // ── prepare_partition_wise_execution ────────────────────────────────────────────────────────────────────

    @Test
    void markingACancelledRunDuringCalculation_whenTheWorkerNeverRuns_raises() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-prep", "bk_parted", true, 0);
        cancelDuringCalculation(old, run);
        breakModule();

        var raised = sqlError(() -> call(old, "prepare_partition_wise_execution", DSL.val(run), DSL.val("bk-prep")));

        assertWorkerNeverRan(raised, "lost connection to worker process");
        assertThat(raised.getMessage()).contains("could not mark the boundaries of cancelled run " + run);
        assertThat(boundariesNotMarked(run)).isPositive();
    }

    @Test
    void markingACancelledRunDuringCalculation_withAHealthyModule_marksThem() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-prep-ok", "bk_parted", true, 0);
        cancelDuringCalculation(old, run);

        call(old, "prepare_partition_wise_execution", DSL.val(run), DSL.val("bk-prep-ok"));

        assertThat(boundariesNotMarked(run)).isZero();
    }

    // ── coordinate_migration_chunks: the cancellation mark ──────────────────────────────────────────────────

    @Test
    void markingACancelledRun_whenTheWorkerNeverRuns_failsTheCall() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-cancel", "bk_rows", false, 0);
        var holder = lockRows("bk_rows");

        var call = async(() -> runChunks(old, "bk-cancel", "bk_rows"));
        awaitBlockedWorker(call);
        breakModule();
        cancelRun("bk-cancel");
        var raised = sqlError(() -> join(call));
        holder.configuration().connectionProvider().acquire().rollback();

        assertWorkerNeverRan(raised, "lost connection to worker process");
        assertThat(raised.getMessage()).contains("could not mark the boundaries of cancelled run " + run);
        assertThat(boundariesNotMarked(run)).as("the claimed boundary was left for the coordinator").isPositive();
    }

    @Test
    void markingACancelledRun_withAHealthyModule_marksEveryBoundaryAndReturns() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-cancel-ok", "bk_rows", false, 0);
        var holder = lockRows("bk_rows");

        var call = async(() -> runChunks(old, "bk-cancel-ok", "bk_rows"));
        awaitBlockedWorker(call);
        cancelRun("bk-cancel-ok");
        join(call);
        holder.configuration().connectionProvider().acquire().rollback();

        assertThat(boundariesNotMarked(run)).isZero();
    }

    // ── coordinate_migration_chunks: a chunk worker that ran nothing ────────────────────────────────────────

    @ParameterizedTest
    @ValueSource(ints = {0, 2})
    void aChunkWorkerThatNeverRuns_failsTheCallWithATransientError(int maxRetries) throws Exception {
        var old = oldImageSession();
        String label = "bk-chunk-" + maxRetries;
        long run = createRun(old, label, "bk_rows", false, maxRetries);
        // bounds a coordinator that keeps relaunching the worker that ran nothing
        setting(old, "statement_timeout", "30s");
        breakModule();
        int loadsBefore = failedLoads();

        var raised = sqlError(() -> runChunks(old, label, "bk_rows"));

        assertWorkerNeverRan(raised, "ended without completing it");
        int loads = failedLoads() - loadsBefore;
        if ("08006".equals(raised.getSQLState())) {
            assertThat(loads).as("one worker per attempt of the retry budget").isEqualTo(maxRetries + 1);
            assertThat(MoveReasons.publicForm(callReason(label, raised)))
                .isEqualTo("a background worker ended without doing its work (see the server log)");
        } else {
            assertThat(loads).as("a refused launch ends the CALL, within the retry budget").isBetween(1, maxRetries + 1);
        }
        assertThat(recordedErrors(run)).as("nothing recorded: a recorded 08006 would be a permanent failure").isZero();
        assertThat(runCompletedAt(run)).isNull();
        assertThat(boundariesNotMarked(run)).isPositive();
        assertThat(DataMoveFailureClassifier.classify(FailureHandler.Stage.CALL, raised, List.of(), "x").permanent())
            .as("the engine retries it").isFalse();
    }

    // ── after the repair ────────────────────────────────────────────────────────────────────────────────────

    @Test
    void afterTheModuleIsRepaired_theSameRunMovesEveryRowExactlyOnce() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-repair", "bk_rows", false, 0, 10);   // ten chunks of ten rows
        var holder = session(false);
        holder.selectFrom(table("dm_test", "bk_rows")).where(ID.eq(55L)).forUpdate().fetch();   // the sixth chunk

        var call = async(() -> runChunks(old, "bk-repair", "bk_rows", 10));
        awaitBlockedWorker(call);
        breakModule();
        holder.configuration().connectionProvider().acquire().rollback();
        var raised = sqlError(() -> join(call));

        assertWorkerNeverRan(raised, "ended without completing it");
        assertThat(ctx().fetchCount(table("dm_test", "bk_rows"), N.eq(1))).as("the chunks before the fault").isEqualTo(60);
        assertThat(recordedErrors(run)).isZero();

        repairModule();
        runChunks(old, "bk-repair", "bk_rows", 10);

        assertThat(runCompletedAt(run)).isNotNull();
        assertThat(ctx().fetchCount(table("dm_test", "bk_rows"), N.eq(1))).as("each row moved once").isEqualTo(100);
    }

    // ── a worker that exited FATAL ──────────────────────────────────────────────────────────────────────────

    @Test
    void aChunkWorkerThatExitsFatal_failsTheCallWithItsOwnSqlstate() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-fatal", "bk_rows", false, 2);
        setting(old, "transaction_timeout", "3s");   // the worker inherits it and waits on the lock past it
        setting(old, "statement_timeout", "60s");
        var holder = lockRows("bk_rows");

        var raised = sqlError(() -> runChunks(old, "bk-fatal", "bk_rows"));
        holder.configuration().connectionProvider().acquire().rollback();

        assertThat(raised.getSQLState()).as(raised.getMessage()).isEqualTo("25P04");
        assertThat(raised.getMessage()).contains("chunk 0 for run " + run + " failed");
        assertThat(recordedErrors(run)).as("a real chunk error is recorded").isEqualTo(1);
    }

    // ── a cancel of the calling session ─────────────────────────────────────────────────────────────────────

    @Test
    void cancellingTheCall_stopsItsChunkWorker() throws Exception {
        var old = oldImageSession();
        createRun(old, "bk-abort", "bk_rows", false, 0);
        var holder = lockRows("bk_rows");
        int caller = backendPid(old);

        var call = async(() -> runChunks(old, "bk-abort", "bk_rows"));
        awaitBlockedWorker(call);
        cancelBackend(caller);
        var raised = sqlError(() -> join(call));

        assertThat(raised.getSQLState()).isEqualTo("57014");
        awaitNoWorkers();   // while the lock is still held, so the worker cannot have finished on its own
        holder.configuration().connectionProvider().acquire().rollback();
    }

    @Test
    void cancellingFinalize_stopsItsWorker() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-abort-final", "bk_parted", true, 0);
        calculateEveryLeaf(old, run);
        var holder = lockRun(run);
        int caller = backendPid(old);

        var call = async(() -> call(old, "finalize_calculated_run", DSL.val(run)));
        awaitBlockedWorker(call);
        cancelBackend(caller);
        var raised = sqlError(() -> join(call));

        assertThat(raised.getSQLState()).isEqualTo("57014");
        awaitNoWorkers();
        holder.configuration().connectionProvider().acquire().rollback();
    }

    @Test
    void cancellingThePreparePhaseMark_stopsItsWorker() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-abort-prep", "bk_parted", true, 0);
        cancelDuringCalculation(old, run);
        var holder = lockBoundaries(run);
        int caller = backendPid(old);

        var call = async(() -> call(old, "prepare_partition_wise_execution", DSL.val(run), DSL.val("bk-abort-prep")));
        awaitBlockedWorker(call);
        cancelBackend(caller);
        var raised = sqlError(() -> join(call));

        assertThat(raised.getSQLState()).isEqualTo("57014");
        awaitNoWorkers();
        holder.configuration().connectionProvider().acquire().rollback();
    }

    @Test
    void cancellingTheErrorRecord_isReportedAndNotRaised() throws Exception {
        var old = oldImageSession();
        long run = createRun(old, "bk-abort-rec", "bk_rows", false, 0);
        var holder = lockBoundaries(run);   // the record's foreign key waits for its boundary row
        int caller = backendPid(old);

        var call = async(() -> call(old, "record_migration_worker_failure", DSL.val(run), DSL.val(0L), DSL.val("22012"),
            DSL.val("boom")));
        awaitBlockedWorker(call);
        cancelBackend(caller);
        join(call);   // returns: the caller goes on to raise the chunk's own error

        assertThat(serverLog()).contains("recording the failure of run " + run + " boundary 0 failed");
        holder.configuration().connectionProvider().acquire().rollback();
    }

    // ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────

    private String exec(String... command) throws Exception {
        ExecResult r = pg.execInContainer(command);
        assertThat(r.getExitCode()).as(String.join(" ", command) + "\n" + r.getStdout() + r.getStderr()).isZero();
        return r.getStdout();
    }

    private void breakModule() throws Exception {
        exec("sh", "-c", "cp -p " + module + " " + module + ".reviewed && echo 'not a module' > " + module
            + ".new && chmod 755 " + module + ".new && mv " + module + ".new " + module);
        broken = true;
    }

    private void repairModule() throws Exception {
        if (broken) {
            exec("mv", module + ".reviewed", module);
            broken = false;
        }
    }

    /** A session on the migration role whose backend has pg_background mapped before the fault. */
    private DSLContext oldImageSession() throws SQLException {
        var ctx = DSL.using(connect(true), SQLDialect.POSTGRES);
        String nothing = ctx.select(DSL.inline(1)).getSQL(ParamType.INLINED);
        ctx.select(DSL.function(DSL.name("public", "pg_background_run"), SQLDataType.OTHER, DSL.val(nothing))).fetch();
        return ctx;
    }

    /** A superuser session; {@code autoCommit} false for one that holds locks. */
    private DSLContext session(boolean autoCommit) throws SQLException {
        var c = pg.createConnection("");
        c.setAutoCommit(autoCommit);
        sessions.add(c);
        return DSL.using(c, SQLDialect.POSTGRES);
    }

    private Connection connect(boolean autoCommit) throws SQLException {
        var props = new Properties();
        props.setProperty("user", ADMIN);
        props.setProperty("password", ADMIN_PASSWORD);
        props.setProperty("escapeSyntaxCallMode", "callIfNoReturn");
        props.setProperty("stringtype", "unspecified");
        var c = DriverManager.getConnection(pg.getJdbcUrl(), props);
        c.setAutoCommit(autoCommit);
        sessions.add(c);
        return c;
    }

    private long createRun(DSLContext ctx, String label, String tableName, boolean partitionWise, int maxRetries) {
        return createRun(ctx, label, tableName, partitionWise, maxRetries, 1000);
    }

    private long createRun(DSLContext ctx, String label, String tableName, boolean partitionWise, int maxRetries,
                           int chunkSize) {
        return ctx.select(DSL.function(DSL.name("dml_utils_lib", "create_migration_run"), SQLDataType.BIGINT,
            DSL.val("dm_test"), DSL.val(tableName), DSL.val(label), DSL.val(resource(TEMPLATE_RESOURCE)),
            DSL.val(chunkSize), DSL.val(1), DSL.val("primary_key"), DSL.val("t"), DSL.val(0),
            DSL.val(null, SQLDataType.VARCHAR), DSL.val(partitionWise), DSL.val(maxRetries), DSL.val(10)))
            .fetchOne().value1();
    }

    private static Object call(DSLContext ctx, String routine, Field<?>... args) {
        return ctx.select(DSL.function(DSL.name("dml_utils_lib", routine), SQLDataType.OTHER, args)).fetch();
    }

    /** {@code CALL dml_utils.run_migration_chunks}, as the engine does it; a resumed run keeps its stored settings. */
    private static Object runChunks(DSLContext ctx, String label, String tableName) {
        return runChunks(ctx, label, tableName, 1000);
    }

    private static Object runChunks(DSLContext ctx, String label, String tableName, int chunkSize) {
        Configuration call = new DefaultConfiguration().set(ctx.configuration().connectionProvider())
            .set(SQLDialect.DEFAULT).set(new Settings().withRenderQuotedNames(RenderQuotedNames.NEVER));
        new CommittingProcedure(EntryPoint.RUN_MIGRATION_CHUNKS, resource(TEMPLATE_RESOURCE), "dm_test", tableName, label,
            chunkSize, 0, 1).execute(call);
        return null;
    }

    private void calculateEveryLeaf(DSLContext ctx, long run) {
        for (int i = 0; i < 2; i++) {
            call(ctx, "calculate_next_leaf_in_worker", DSL.val(run));
        }
        assertThat(boundariesCalculatedAt(run)).as("calculated, not yet finalized").isNull();
    }

    /** One leaf calculated, then the run cancelled by a canceller that did not see that leaf's boundaries. */
    private void cancelDuringCalculation(DSLContext ctx, long run) {
        call(ctx, "calculate_next_leaf_in_worker", DSL.val(run));
        ctx().update(table("dml_utils_data", "migration_run"))
            .set(DSL.field(DSL.name("cancelled_at"), SQLDataType.TIMESTAMPWITHTIMEZONE), DSL.currentOffsetDateTime())
            .where(RUN_ID.eq(run)).execute();
        assertThat(boundariesNotMarked(run)).isPositive();
    }

    private void cancelRun(String label) {
        ctx().select(DSL.function(DSL.name("dml_utils", "cancel_migration_run"), SQLDataType.BIGINT, DSL.val(label)))
            .fetch();
    }

    private DSLContext lockRows(String tableName) throws SQLException {
        var holder = session(false);
        holder.selectFrom(table("dm_test", tableName)).forUpdate().fetch();
        return holder;
    }

    private static final Field<Long> RUN_ID = DSL.field(DSL.name("run_id"), Long.class);
    private static final Field<Long> ID = DSL.field(DSL.name("id"), Long.class);

    private DSLContext lockBoundaries(long run) throws SQLException {
        var holder = session(false);
        holder.selectFrom(table("dml_utils_data", "migration_boundary")).where(RUN_ID.eq(run)).forUpdate().fetch();
        return holder;
    }

    private DSLContext lockRun(long run) throws SQLException {
        var holder = session(false);
        holder.select(RUN_ID).from(table("dml_utils_data", "migration_run")).where(RUN_ID.eq(run)).forUpdate().fetch();
        return holder;
    }

    private static void setting(DSLContext ctx, String name, String value) {
        ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val(name), DSL.val(value), DSL.val(false))).fetch();
    }

    private static int backendPid(DSLContext ctx) {
        return ctx.select(DSL.function("pg_backend_pid", SQLDataType.INTEGER)).fetchOne().value1();
    }

    private void cancelBackend(int pid) {
        ctx().select(DSL.function("pg_cancel_backend", SQLDataType.BOOLEAN, DSL.val(pid))).fetch();
    }

    private void awaitNoWorkers() throws InterruptedException {
        await("no pg_background worker left running", () -> ctx().fetchCount(table("pg_catalog", "pg_stat_activity"),
            DSL.field(DSL.name("backend_type"), String.class).eq("pg_background")) == 0);
    }

    /** The reason the engine records for a CALL that raised ({@code DataMoveWorker}). */
    private static String callReason(String label, SQLException raised) {
        return "run " + label + " raised sqlstate=" + raised.getSQLState() + ": " + FailureHandler.oneLine(raised.getMessage());
    }

    /** The two ways a worker that could not load reaches its launcher: see the class comment. */
    private static void assertWorkerNeverRan(SQLException raised, String noResult) {
        if ("53000".equals(raised.getSQLState())) {
            assertLaunchRefused(raised);
        } else {
            assertThat(raised.getSQLState()).as(raised.getMessage()).isEqualTo("08006");
            assertThat(raised.getMessage()).contains(noResult);
        }
    }

    private static void assertLaunchRefused(SQLException raised) {
        assertThat(raised.getSQLState()).as(raised.getMessage()).isEqualTo("53000");
        assertThat(raised.getMessage()).contains("could not start background process");
    }

    private Object runColumn(long run, String column) {
        return ctx().select(DSL.field(DSL.name(column))).from(table("dml_utils_data", "migration_run"))
            .where(RUN_ID.eq(run)).fetchOne().value1();
    }

    private Object boundariesCalculatedAt(long run) {
        return runColumn(run, "boundaries_calculated_at");
    }

    private Object runCompletedAt(long run) {
        return runColumn(run, "completed_at");
    }

    private int boundariesNotMarked(long run) {
        return ctx().fetchCount(table("dml_utils_data", "migration_boundary"), RUN_ID.eq(run)
            .and(DSL.field(DSL.name("cancelled_at")).isNull()).and(COMPLETED_AT.isNull()));
    }

    private int recordedErrors(long run) {
        return ctx().fetchCount(table("dml_utils_data", "migration_error"), RUN_ID.eq(run));
    }

    private String serverLog() {
        return PgContainerHelper.serverLog(pg);
    }

    /** How often the server has logged a worker's failure to load the library. */
    private int failedLoads() {
        return serverLog().split("could not load library", -1).length - 1;
    }

    /** The pg_background workers waiting on a lock: the ones a holder keeps mid-statement. */
    private int blockedWorkers() {
        return ctx().fetchCount(table("pg_catalog", "pg_stat_activity"),
            DSL.field(DSL.name("backend_type"), String.class).eq("pg_background")
                .and(DSL.field(DSL.name("wait_event_type"), String.class).eq("Lock")));
    }

    /** Waits for one blocked worker; a statement that ended first surfaces its own error. */
    private void awaitBlockedWorker(CompletableFuture<?> statement) throws InterruptedException {
        await("a worker blocked on the lock", () -> {
            if (statement.isDone()) {
                join(statement);
            }
            return blockedWorkers() == 1;
        });
    }

    private static void await(String what, BooleanSupplier condition) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (!condition.getAsBoolean() && System.nanoTime() < deadline) {
            Thread.sleep(50);
        }
        assertThat(condition.getAsBoolean()).as(what).isTrue();
    }

    /** The result of {@code future}, or the statement's own exception. */
    private static <T> T join(CompletableFuture<T> future) {
        try {
            return future.get(90, TimeUnit.SECONDS);
        } catch (ExecutionException e) {
            for (Throwable t = e.getCause(); t != null; t = t.getCause()) {
                if (t instanceof org.jooq.exception.DataAccessException dae) {
                    throw dae;
                }
            }
            throw new AssertionError(e);
        } catch (Exception e) {
            throw new AssertionError(e);
        }
    }

    private static SQLException sqlError(Runnable statement) {
        var thrown = catchThrowableOfType(org.jooq.exception.DataAccessException.class, statement::run);
        assertThat(thrown).as("the statement raised").isNotNull();
        var sql = thrown.getCause(SQLException.class);
        assertThat((Object) sql).isNotNull();
        return sql;
    }
}
