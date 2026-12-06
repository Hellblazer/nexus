// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), linda 2026-12-06: the drop move labelled {@link P41DropMove#LABEL} on an EMPTY store with no worker libraries
 * ({@link DataMoveWorker#EMPTY_STORE_FINISHABLE}), through the REAL {@link VerifyingFinisher} and the production failure handler. A fresh install
 * has an empty registry, so the move has no run to make and finishes on empty, as the name-key drop does ({@code Rdr229NoWorkerFloorTest}).
 *
 * <p><b>Why the stand-ins stay</b> (fix round 2, confirm 54310 S4). The subject here is a store with NO worker libraries. The real {@code on_complete} cannot complete
 * on such a store: what it requires (the stamp moves complete, the id twins built, the id CHECKs validated) is produced by the worker libraries this store lacks, so the
 * real text ends at its recheck, 55P03, whatever the tick ({@link #theRealOnCompleteOnAStoreWithNoLibraries_waitsWith55P03_neverFails} runs it and asserts exactly
 * that). The classes of failure the stand-ins below stand for are exercised against the real text where the real text can produce them:
 * 55P03 in {@code P41DropMoveRecheckThroughWorkerIntegrationTest}, 2BP01 in {@code P41DropMoveOperatorObjectThroughWorkerIntegrationTest}. A P0001 post-condition
 * defect is the one the real text cannot be made to raise without breaking the schema it checks, so {@link #aPostConditionDefect_P0001_failsTheMovePermanently}'s stand-in is
 * the only way to hold the classifier's treatment of it.
 *
 * <p>The row carries a stand-in {@code on_complete} ({@code on-complete-p41-empty-store.sql}): it raises {@code 55P03} (lock_not_available, the
 * SQLSTATE Phase C's own {@code on_complete} raises for a CHECK not yet validated or an id twin not yet built) until a table the test makes exists, then
 * creates a marker table. So the subject is the worker's and the failure handler's treatment of such a move, not Phase C's DDL: that a {@code 55P03}
 * from {@code on_complete} is a transient failure, leaves the move open with a retry counted and no failure written, and a later tick completes it.
 */
class P41DropMoveEmptyStoreIntegrationTest extends DataMoveIntegrationBase {

    private static final String READY = "p41_empty_store_ready";
    private static final String DONE = "p41_empty_store_done";
    private static final String TARGET = "p41_restrict_target";
    private static final String DEPENDENT_VIEW = "p41_restrict_view";

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private DataMoveWorker worker;

    @BeforeEach
    void noLibraries() throws Exception {
        DataMoveTestFixtures.dropLibraryRoles(su);
        var installer = installed();
        assertThat(installer.status().state()).as("non-vacuity: no worker libraries").isEqualTo(DmlUtilsInstaller.State.SKIPPED);
        PgContainerHelper.setCompleteOnEmpty(su, true);
        ctx().dropTableIfExists(table("nexus", READY)).execute();
        ctx().dropTableIfExists(table("nexus", DONE)).execute();
        ctx().dropViewIfExists(DSL.name("nexus", DEPENDENT_VIEW)).execute();
        ctx().dropTableIfExists(table("nexus", TARGET)).execute();
        worker = worker(installer, null, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofSeconds(3)),
            new VerifyingFinisher(), true, clock);
    }

    private void registerTheP41Move() {
        registerTheP41Move("on-complete-p41-empty-store.sql");
    }

    private void registerTheP41Move(String onCompleteResource) {
        ctx().insertInto(table("nexus", "data_moves"),
                DSL.field(DSL.name("label"), String.class), DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), SQLDataType.INTEGER), DSL.field(DSL.name("sleep_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("statement_timeout_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(P41DropMove.LABEL, NameKeyDropMove.TEMPLATE, NameKeyDropMove.DRIVING_SCHEMA, NameKeyDropMove.DRIVING_TABLE, 10_000, 8_000, 1_400,
                NameKeyDropMove.VERIFICATION, DataMoveTestFixtures.resource(onCompleteResource), P41DropMove.changesetId("9.9.9-p41-empty"))
            .execute();
        assertThat(ctx().fetchCount(table(NameKeyDropMove.DRIVING_SCHEMA, NameKeyDropMove.DRIVING_TABLE)))
            .as("non-vacuity: the registry the move is driven by is empty, as on a fresh install").isZero();
    }

    private void makeThePrerequisite() {
        ctx().createTable(DSL.name("nexus", READY)).column(DSL.name("id"), SQLDataType.INTEGER).execute();
    }

    private boolean markerExists() {
        return dev.nexus.service.PgCatalogProbes.tableExists(ctx(), "nexus", DONE);
    }

    private org.jooq.Record row() {
        return ctx().select(DSL.field(DSL.name("failed_at"), OffsetDateTime.class), DSL.field(DSL.name("failure"), String.class),
                DSL.field(DSL.name("transient_retries"), Integer.class), DSL.field(DSL.name("completed_at"), OffsetDateTime.class),
                DSL.field(DSL.name("last_transient"), String.class))
            .from(table("nexus", "data_moves")).where(LABEL.eq(P41DropMove.LABEL)).fetchOne();
    }

    @Test
    void aFreshEmptyInstallWithNoWorkerLibraries_finishesTheDropMoveOnEmpty() {
        makeThePrerequisite();
        registerTheP41Move();
        assertThat(markerExists()).as("non-vacuity: the on_complete has not run").isFalse();

        assertThat(worker.runCycle()).isEqualTo(1);

        assertThat(completedAt(P41DropMove.LABEL)).as("completed_at is set, with no worker library").isNotNull();
        assertThat(markerExists()).as("the on_complete ran").isTrue();
        assertThat(worker.libraryCause()).as("a move that finished waits on nothing").isEmpty();
    }

    @Test
    void aPrerequisiteNotYetBuilt_is55P03_whichIsTransient_theMoveStaysOpen_andALaterTickCompletesIt() {
        registerTheP41Move();

        assertThat(worker.runCycle()).isEqualTo(1);

        var first = row();
        assertThat(first.get(0)).as("not failed: 55P03 from on_complete is retryable, never final").isNull();
        assertThat(first.get(1)).as("no failure text").isNull();
        assertThat(first.get(2, Integer.class)).as("one transient retry counted").isEqualTo(1);
        assertThat(first.get(3)).as("the move is still open").isNull();
        assertThat(first.get(4, String.class)).as("the transient is the on_complete's own refusal, not a preflight block").containsAnyOf("55P03", "prerequisite is not built yet");
        assertThat(markerExists()).as("the on_complete rolled back whole").isFalse();
        assertThat(worker.states().state(P41DropMove.LABEL).orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);

        makeThePrerequisite();
        clock.advance(Duration.ofMinutes(5));   // past the 30 s backoff after one retry

        assertThat(worker.runCycle()).isEqualTo(1);

        assertThat(completedAt(P41DropMove.LABEL)).as("the later tick completed it").isNotNull();
        assertThat(markerExists()).isTrue();
        assertThat(row().get(2, Integer.class)).as("a clean pass resets the count").isZero();
    }

    /**
     * The real move on this store: the registry is empty (the move finishes on empty) and there are no libraries, so the stamp moves never ran and the real recheck
     * refuses. That refusal is 55P03: transient, counted, never written as a failure, and the table the drop would have changed is untouched.
     */
    @Test
    void theRealOnCompleteOnAStoreWithNoLibraries_waitsWith55P03_neverFails() throws Exception {
        assertThat(P41DropMove.registerIfAbsent(ctx(), "9.9.9-p41-empty-real")).as("the real move is registered").isTrue();
        var stageB = worker(installed(), null, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofSeconds(3)),
            new VerifyingFinisher(new P41DropPass.Builds(true, true)), true, clock);

        assertThat(stageB.runCycle()).isEqualTo(1);

        var first = row();
        assertThat(first.get(0)).as("not failed (failure: %s)", first.get(1)).isNull();
        assertThat(first.get(2, Integer.class)).as("a transient retry is counted").isEqualTo(1);
        assertThat(first.get(3)).as("the move is open").isNull();
        assertThat(first.get(4, String.class)).as("the refusal is the recheck's, not item 0's (this worker declared both builds, so item 0 passed)")
            .contains("55P03").contains("rdr229 p41 drop refused")
            .doesNotContain("stage B").doesNotContain(P41DropBuilds.SETTING)
            .containsPattern("refused: id (key|index)\\(s\\)");   // the recheck's wording (the stored message is cut short)
        assertThat(dev.nexus.service.PgCatalogProbes.columnExists(ctx(), "nexus", "chunks", "collection")).as("nothing was dropped").isTrue();
    }

    /** The target is the admin role's own table, as the product's are: the on_complete runs as that role and DROP COLUMN needs the owner. */
    private void makeTheRestrictTarget() throws Exception {
        try (var c = adminPool.getConnection()) {
            DSL.using(c, org.jooq.SQLDialect.POSTGRES).createTable(DSL.name("nexus", TARGET)).column(DSL.name("collection"), SQLDataType.VARCHAR).execute();
        }
    }

    private boolean targetHasTheColumn() {
        return dev.nexus.service.PgCatalogProbes.columnExists(ctx(), "nexus", TARGET, "collection");
    }

    /**
     * Phase C's DROP COLUMN ... RESTRICT meets an operator's object that names the column (2BP01): the stand-in drops a column of a table of its own
     * with RESTRICT and a view over that column is the object in the way. The move is flagged needs-an-operator on the FIRST occurrence (an operator's
     * view does not go away by waiting, and a retry costs no index build), is never failed, and once the view is dropped the next tick completes it.
     */
    @Test
    void anOperatorsViewNamingTheDroppedColumn_is2BP01_flagsTheMoveAtOnce_neverFailsIt_andCompletesOnceTheViewIsGone() throws Exception {
        makeThePrerequisite();
        makeTheRestrictTarget();
        ctx().createView(DSL.name("nexus", DEPENDENT_VIEW)).as(DSL.select(DSL.field(DSL.name("collection"))).from(table("nexus", TARGET))).execute();
        registerTheP41Move("on-complete-p41-restrict.sql");

        assertThat(worker.runCycle()).isEqualTo(1);

        var first = row();
        assertThat(first.get(0)).as("not failed: an object an operator can remove is not a defect; failure: %s", first.get(1)).isNull();
        assertThat(first.get(1)).as("no failure text").isNull();
        assertThat(first.get(2, Integer.class)).as("a retry is counted").isEqualTo(1);
        assertThat(first.get(3)).as("the move is open").isNull();
        assertThat(targetHasTheColumn()).as("non-vacuity: the DROP COLUMN was refused whole, the column is there").isTrue();
        var state = worker.states().state(P41DropMove.LABEL).orElseThrow();
        assertThat(state.kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        assertThat(state.needsOperator()).as("flagged on the first occurrence, not after three").isTrue();
        assertThat(state.reason()).contains("needs an operator");

        ctx().dropView(DSL.name("nexus", DEPENDENT_VIEW)).execute();
        clock.advance(Duration.ofMinutes(5));   // past the backoff after one retry

        assertThat(worker.runCycle()).isEqualTo(1);

        assertThat(completedAt(P41DropMove.LABEL)).as("the next tick completes it, with no manual reset").isNotNull();
        assertThat(targetHasTheColumn()).as("the column is dropped").isFalse();
        assertThat(row().get(0)).as("never failed").isNull();
        assertThat(worker.states().state(P41DropMove.LABEL)).as("no longer reported").isEmpty();
    }

    /** A P0001 from a post-condition is a defect in the drop: it stays a permanent failure, with failed_at set and no retry. */
    @Test
    void aPostConditionDefect_P0001_failsTheMovePermanently() {
        makeThePrerequisite();
        registerTheP41Move("on-complete-p41-defect.sql");

        assertThat(worker.runCycle()).isEqualTo(1);

        var failed = row();
        assertThat(failed.get(0)).as("failed_at is set").isNotNull();
        assertThat(failed.get(1, String.class)).contains("P0001").contains("post-condition defect");
        assertThat(failed.get(2, Integer.class)).as("no retry counted").isZero();
        assertThat(failed.get(3)).as("not completed").isNull();
        assertThat(worker.states().state(P41DropMove.LABEL).orElseThrow().kind()).isEqualTo(MoveStates.Kind.FAILED);
    }
}
