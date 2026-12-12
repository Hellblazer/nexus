// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.DmlUtilsOldBaseline;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.util.List;

/**
 * nexus-azcro: the move worker on a REAL install of the dml_utils baseline the engine carried before v1.26.0 (9196f4b),
 * which part 1 of this change only stub-tested. The install is held by a stand-in live run, so the boot defers the upgrade
 * ({@code State.DEFERRED}) and the old library keeps serving: the worker's CALL goes through
 * {@code run_migration_chunks_committing}, the preflight does not block, and the move's rows move once. When the stand-in
 * run is done the next boot retires the old install and installs v1.26.0, and what that does to a label registered again
 * (vectors-064's "a later registration of the same label would find the run complete, run nothing") is shown here, with
 * the fixture's template, which is not idempotent on purpose.
 */
class OldBaselineWorkerIntegrationTest extends DataMoveIntegrationBase {

    private static final String HOLD = "azcro-hold";
    private static final String RETIRED = DmlUtilsOldBaseline.RETIRED_SUFFIX;

    /** The libraries replaced by the 9196f4b install, held by a run no move owns; the boot that follows defers. */
    private DmlUtilsInstaller oldBaselineHeldByALiveRun() throws Exception {
        DmlUtilsTestFixtures.uninstallDmlUtils(su);
        PgContainerHelper.createDataMoveExtensions(su);
        DmlUtilsTestFixtures.bootstrapDmlUtils(su);
        DmlUtilsOldBaseline.install(pg.getJdbcUrl(), ADMIN, ADMIN_PASSWORD);
        DmlUtilsOldBaseline.insertRun(ctx(), HOLD, false, false);
        DmlUtilsInstaller installer = installed();
        assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(DmlUtilsInstaller.State.DEFERRED);
        return installer;
    }

    private List<String> columnsOf(String schema, String table) {
        var columns = table("information_schema", "columns");
        return ctx().select(DSL.field(DSL.name("column_name"), String.class)).from(columns)
            .where(DSL.field(DSL.name("table_schema"), String.class).eq(schema))
            .and(DSL.field(DSL.name("table_name"), String.class).eq(table)).fetch(0, String.class);
    }

    /** One pass of a worker over the registry, and the worker gone: its sessions are backends the next boot would see. */
    private int cycle(DmlUtilsInstaller installer) {
        try (DataMoveWorker worker = worker(installer, null)) {
            return worker.runCycle();
        }
    }

    private void finishMove(String label) {
        ctx().update(table("nexus", "data_moves")).set(COMPLETED_AT, OffsetDateTime.now()).where(LABEL.eq(label)).execute();
    }

    /** Registered again as a rollback of the registering changeset and its re-run would: the old row gone, a new one in. */
    private void registerAgain(String label, String table) {
        ctx().deleteFrom(table("nexus", "data_moves")).where(LABEL.eq(label)).execute();
        register(label, table, 500, 0);
    }

    @Test
    void theWorkerCallsTheCommittingProcedureOfARealOldInstall_andTheMoveRunsToItsEnd() throws Exception {
        DmlUtilsInstaller installer = oldBaselineHeldByALiveRun();
        assertThat(EntryPoint.installed(ctx(), "dml_utils")).contains(EntryPoint.RUN_MIGRATION_CHUNKS_COMMITTING);
        assertThat(columnsOf("dml_utils_data", "migration_run")).as("non-vacuity: the old run table is what is installed")
            .isNotEmpty().doesNotContain("max_retries");

        register("azcro-w", "plain_rows", 500, 0);
        assertThat(cycle(installer)).as("the pass ran the move, not blocked it").isEqualTo(1);

        var end = progress("azcro-w");
        assertThat(end.total()).isPositive();
        assertThat(end.done()).isEqualTo(end.total());
        assertEveryRowMovedOnce("plain_rows", 100_000);
        assertThat(activeRuns("azcro-w")).containsExactly("azcro-w");
    }

    /**
     * The retirement hides the old run records from the new library: a label registered again after it finds no run and
     * moves every row again; before it, the old library finds the completed run and moves nothing. Harmless where the
     * move's template writes only rows still pending (every template a changeset registers does, by its own comment);
     * with this fixture's template, which adds one to every row, it shows.
     */
    @Test
    void aLabelRegisteredAgain_isSkippedByTheOldLibrary_andRunsAgainOnceTheRetirementHidesItsRun() throws Exception {
        DmlUtilsInstaller held = oldBaselineHeldByALiveRun();
        register("azcro-w", "plain_rows", 500, 0);
        assertThat(cycle(held)).isEqualTo(1);
        assertEveryRowMovedOnce("plain_rows", 100_000);

        registerAgain("azcro-w", "plain_rows");
        assertThat(cycle(held)).isEqualTo(1);
        assertEveryRowMovedOnce("plain_rows", 100_000);   // the old library found the run complete and ran nothing

        assertThat(installed().status().reason()).as("the stand-in run is not done").contains(HOLD);
        DmlUtilsOldBaseline.completeRun(ctx(), HOLD);
        assertThat(installed().status().reason()).as("the stand-in run is done; the open move still holds a run")
            .contains("azcro-w").contains("open move");
        finishMove("azcro-w");
        DmlUtilsInstaller after = installed();
        assertThat(after.status()).isEqualTo(new DmlUtilsInstaller.Status(DmlUtilsInstaller.State.APPLIED, null, ADMIN));

        assertThat(ctx().fetchCount(table("dml_utils_data" + RETIRED, "migration_run"))).as("both runs are kept, in the retired schema")
            .isEqualTo(2);
        assertThat(ctx().fetchCount(table("dml_utils_data", "migration_run"))).as("the new library has no run").isZero();
        assertThat(progress("azcro-w")).isEqualTo(new DataMoveRuns.Progress(0, 0));
        assertThat(EntryPoint.installed(ctx(), "dml_utils")).contains(EntryPoint.RUN_MIGRATION_CHUNKS);

        registerAgain("azcro-w", "plain_rows");
        assertThat(cycle(after)).isEqualTo(1);
        assertThat(countWhere("plain_rows", N.eq(2))).as("every row moved a second time").isEqualTo(100_000);
        var end = progress("azcro-w");
        assertThat(end.total()).isPositive();
        assertThat(end.done()).isEqualTo(end.total());
    }
}
