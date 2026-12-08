// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34), fix round r1: what the worker does with no worker libraries. A move on the closed allow-list
 * ({@link DataMoveWorker#EMPTY_STORE_FINISHABLE}) over an empty table is finished through the finisher with no run, when the switch is on and
 * the emptiness read sees every row; every other case stays blocked at the preflight, and the cause the boot floor names
 * ({@link DataMoveWorker#libraryCause}) is present only when an allow-listed move was blocked over rows the probe saw.
 *
 * <p>The finisher here records the labels it is handed and leaves the move open: whether a move was FINISHED is what the worker did, and the
 * finish's own work is the reviewed finisher's ({@code Rdr229NoWorkerFloorTest} walks it end to end).
 */
class DataMoveWorkerNoLibrariesIntegrationTest extends DataMoveIntegrationBase {

    /** An allow-listed label: the registry's own stamp move. */
    private static final String LISTED = StampLabels.all().get(0);

    private final List<String> finished = new CopyOnWriteArrayList<>();
    private DataMoveWorker worker;
    private DmlUtilsInstaller noLibs;

    @BeforeEach
    void noLibraries() throws Exception {
        DataMoveTestFixtures.dropLibraryRoles(su);
        var installer = installed();
        noLibs = installer;
        assertThat(installer.status().state()).as("non-vacuity: no worker libraries").isEqualTo(DmlUtilsInstaller.State.SKIPPED);
        PgContainerHelper.setCompleteOnEmpty(su, true);
        finished.clear();
        MoveFinisher recording = context -> {
            finished.add(context.move().label());
            return MoveFinisher.Result.leftOpen();
        };
        worker = worker(installer, null, FailureHandler.BLOCK_ALWAYS, recording);
    }

    private void emptyTable(String table) {
        ctx().deleteFrom(table("dm_test", table)).execute();
        assertThat(ctx().fetchCount(table("dm_test", table))).as("non-vacuity: %s is empty", table).isZero();
    }

    /** What the admin role's emptiness read is worth on {@code dm_test.<table>}: the worker's own guard, asked on a session of the same role. */
    private boolean adminReadsEveryRow(String table) throws Exception {
        try (var c = adminPool.getConnection()) {
            return Boolean.TRUE.equals(org.jooq.impl.DSL.using(c, org.jooq.SQLDialect.POSTGRES)
                .select(org.jooq.impl.DSL.function(org.jooq.impl.DSL.name("nexus", "data_move_reads_every_row"), org.jooq.impl.SQLDataType.BOOLEAN,
                    org.jooq.impl.DSL.function("to_regclass", org.jooq.impl.SQLDataType.OTHER, org.jooq.impl.DSL.val("dm_test." + table))))
                .fetchOne(0, Boolean.class));
        }
    }

    private void blockedAndNotFinished(String label) {
        assertThat(worker.runCycle()).isEqualTo(1);
        assertThat(finished).as("the move was not finished").isEmpty();
        assertThat(worker.states().state(label).orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);
    }

    // ---- the allow-list -------------------------------------------------------------------------------------------

    @Test
    void theAllowList_isTheMovesGate3WaitsOnAndTheTwoDropMoves_andNothingElse() {
        Set<String> expected = new HashSet<>(StampLabels.all());
        expected.addAll(FkTwins.labels());
        expected.add(LeafIndexPass.swapLabel("chunks"));
        expected.add(LeafIndexPass.swapLabel("taxonomy_centroids"));
        Rdr229SwapMove.CHILD_TABLES.forEach(t -> expected.add(Rdr229SwapMove.validationLabel(t)));
        expected.add(QuarantineOriginBackfill.LABEL);
        expected.add(NameKeyDropMove.LABEL);
        expected.add(P41DropMove.LABEL);
        expected.add(Rdr229ChunksFk.ADOPT_LABEL);
        assertThat(DataMoveWorker.EMPTY_STORE_FINISHABLE).containsExactlyInAnyOrderElementsOf(expected);
        assertThat(DataMoveWorker.EMPTY_STORE_FINISHABLE).as("literal pins, so a rename of a constant cannot move the list unseen")
            .contains("rdr229-name-key-drop", "rdr229-p41-drop", "rdr229-quarantine-origin-id", "rdr229-swap-chunks", "rdr229-swap-taxonomy_centroids")
            .allMatch(l -> l.startsWith("rdr229-"));
        List<String> membersOutsideTheRead = new ArrayList<>(DataMoveWorker.EMPTY_STORE_FINISHABLE);
        membersOutsideTheRead.removeAll(CompletionCheck.ReadSet.boot().gate1Labels());
        membersOutsideTheRead.removeAll(CompletionCheck.ReadSet.boot().gate2Labels());
        assertThat(membersOutsideTheRead).as("beyond gate 3's read set, only the two drop moves and the chunks key adoption the swap waits on")
            .containsExactlyInAnyOrder(NameKeyDropMove.LABEL, P41DropMove.LABEL, Rdr229ChunksFk.ADOPT_LABEL);
        assertThat(DataMoveWorker.EMPTY_STORE_FINISHABLE_PREFIXES).as("the one prefix: a chunks leaf's key validation")
            .containsExactly("rdr229-fkvalidate-chunks-leaf-");
        assertThat(DataMoveWorker.finishableOnEmpty("rdr229-fkvalidate-chunks-leaf-chunks_m1_t_x")).isTrue();
        assertThat(DataMoveWorker.finishableOnEmpty("rdr229-fkvalidate-taxonomy-leaf-x")).isFalse();
        assertThat(DataMoveWorker.finishableOnEmpty("rdr229-reown-repo-stems-from-curator")).isFalse();
    }

    // ---- what is finished -----------------------------------------------------------------------------------------

    @Test
    void anAllowListedMoveOverAnEmptyTable_isFinishedWithNoLibraries_andNamesNoCause() {
        emptyTable("tenant_plain");
        register(LISTED, "tenant_plain", 50, 0);
        assertThat(worker.runCycle()).isEqualTo(1);
        assertThat(finished).containsExactly(LISTED);
        assertThat(worker.libraryCause()).as("a move that finished waits on nothing").isEmpty();
    }

    @Test
    void aMoveOffTheAllowList_overAnEmptyTable_staysBlocked_andNamesNoCause() {
        emptyTable("tenant_plain");
        register("some-other-move", "tenant_plain", 50, 0);
        blockedAndNotFinished("some-other-move");
        assertThat(worker.libraryCause()).as("not a move the floor waits on").isEmpty();
    }

    // ---- what names the cause -------------------------------------------------------------------------------------

    @Test
    void anAllowListedMoveOverRowsTheProbeSaw_staysBlocked_andNamesTheCauseTheInstallGives() {
        register(LISTED, "four_key_plain", 50, 0);
        blockedAndNotFinished(LISTED);
        String reason = noLibs.status().reason();
        assertThat(worker.libraryCause()).contains(DataMoveWorker.causeOf(reason)).contains(BootFloor.DATA_MOVE_LIBRARIES);
    }

    @Test
    void withTheSwitchOff_anEmptyAndAPopulatedTable_stayBlocked_andNameNoCause() throws Exception {
        PgContainerHelper.setCompleteOnEmpty(su, false);
        emptyTable("tenant_plain");
        register(LISTED, "tenant_plain", 50, 0);
        blockedAndNotFinished(LISTED);
        assertThat(worker.libraryCause()).as("the switch is off: the probe did not run, so no rows were seen").isEmpty();
        PgContainerHelper.setCompleteOnEmpty(su, true);
    }

    @Test
    void aReadRowSecurityNarrows_andTheStorageHoldsPages_staysBlocked_andNamesTheCause() throws Exception {
        assertThat(adminReadsEveryRow("forced_noread")).as("non-vacuity: the read guard is false, so the storage proof is what answers").isFalse();
        register(LISTED, "forced_noread", 50, 0);
        assertThat(ctx().fetchCount(table("dm_test", "forced_noread"))).as("non-vacuity: the table has rows").isPositive();
        blockedAndNotFinished(LISTED);
        assertThat(worker.libraryCause()).as("the read saw nothing, the heap has blocks: the move needs the libraries")
            .contains(DataMoveWorker.causeOf(noLibs.status().reason()));
    }

    @Test
    void aReadRowSecurityNarrows_andTheStorageIsEmpty_isFinished() throws Exception {
        ctx().truncate(table("dm_test", "forced_noread")).execute();
        assertThat(adminReadsEveryRow("forced_noread")).as("non-vacuity: the read guard is false, so the storage proof is what answers").isFalse();
        register(LISTED, "forced_noread", 50, 0);
        assertThat(worker.runCycle()).isEqualTo(1);
        assertThat(finished).as("the storage proof stands in for the narrowed read").containsExactly(LISTED);
        assertThat(worker.libraryCause()).isEmpty();
    }

    @Test
    void aMoveOffTheAllowList_overANarrowedEmptyTable_isNotFinished_andNamesNothing() throws Exception {
        ctx().truncate(table("dm_test", "forced_noread")).execute();
        assertThat(adminReadsEveryRow("forced_noread")).as("non-vacuity: the read is narrowed").isFalse();
        register("some-other-move", "forced_noread", 50, 0);
        blockedAndNotFinished("some-other-move");
        assertThat(worker.libraryCause()).isEmpty();
    }

    /**
     * A probe that errors is neither rows nor empty: another session holds ACCESS EXCLUSIVE on the driving table past the session's lock_timeout, so the
     * emptiness read raises. The move is not finished and no cause is named.
     */
    @Test
    void aProbeThatErrors_onALockHeldPastLockTimeout_finishesNothing_andNamesNoCause() throws Exception {
        PgContainerHelper.installTestObjects(su);   // nexus_test.lock_table, the typed route to a LOCK statement
        register(LISTED, "four_key_plain", 50, 0);
        try (var holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            PgContainerHelper.lockTable(holder, table("dm_test", "four_key_plain"), PgContainerHelper.LockMode.ACCESS_EXCLUSIVE);
            worker.runCycle();
            holder.rollback();
        }
        assertThat(finished).as("the probe errored: nothing was finished").isEmpty();
        assertThat(worker.libraryCause()).as("and nothing was seen: no cause").isEmpty();
    }

    @Test
    void aMoveWhoseDrivingTableIsMissing_staysBlocked_andNamesNoCause() {
        DataMoveTestFixtures.registerOn(ctx(), LISTED, "dm_test", "no_such_table", 50, 0, null, "stamp-template.sql");
        blockedAndNotFinished(LISTED);
        assertThat(worker.libraryCause()).isEmpty();
    }

    // ---- the label leaves when its move does ----------------------------------------------------------------------

    @Test
    void theCauseGoesWhenTheMoveIsPaused() {
        register(LISTED, "four_key_plain", 50, 0);
        blockedAndNotFinished(LISTED);
        assertThat(worker.libraryCause()).as("non-vacuity: named while blocked").isPresent();
        DataMoveTestFixtures.pause(ctx(), LISTED, true);
        worker.runCycle();
        assertThat(worker.libraryCause()).as("a paused move is waiting on an operator, not on the libraries").isEmpty();
    }

    @Test
    void theCauseGoesWhenTheMoveIsNoLongerOpen() {
        register(LISTED, "four_key_plain", 50, 0);
        blockedAndNotFinished(LISTED);
        assertThat(worker.libraryCause()).as("non-vacuity: named while blocked").isPresent();
        ctx().deleteFrom(table("nexus", "data_moves")).where(LABEL.eq(LISTED)).execute();
        worker.runCycle();
        assertThat(worker.libraryCause()).isEmpty();
    }

    // ---- the mapping ----------------------------------------------------------------------------------------------

    @Test
    void causeOf_namesPgBackgroundOnlyForTheExactReason() {
        assertThat(DataMoveWorker.causeOf("pg_background is not installed")).isEqualTo(BootFloor.PG_BACKGROUND);
        assertThat(DataMoveWorker.causeOf("no separate admin role (NX_DB_ADMIN_* unset): the engine's one role holds no x grant"))
            .isEqualTo(BootFloor.DATA_MOVE_LIBRARIES);
        assertThat(DataMoveWorker.causeOf("library role dml_utils_owner is missing")).isEqualTo(BootFloor.DATA_MOVE_LIBRARIES);
        assertThat(DataMoveWorker.causeOf("a library changelog failed: lock timeout")).isEqualTo(BootFloor.DATA_MOVE_LIBRARIES);
    }
}
