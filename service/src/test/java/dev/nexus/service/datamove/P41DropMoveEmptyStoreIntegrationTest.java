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
 * <p>The row carries a stand-in {@code on_complete} ({@code on-complete-p41-empty-store.sql}): it raises {@code 55P03} (lock_not_available, the
 * SQLSTATE Phase C's own {@code on_complete} raises for a CHECK not yet validated or an id twin not yet built) until a table the test makes exists, then
 * creates a marker table. So the subject is the worker's and the failure handler's treatment of such a move, not Phase C's DDL: that a {@code 55P03}
 * from {@code on_complete} is a transient failure, leaves the move open with a retry counted and no failure written, and a later tick completes it.
 */
class P41DropMoveEmptyStoreIntegrationTest extends DataMoveIntegrationBase {

    private static final String READY = "p41_empty_store_ready";
    private static final String DONE = "p41_empty_store_done";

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
        worker = worker(installer, null, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofSeconds(3)),
            new VerifyingFinisher(), true, clock);
    }

    private void registerTheP41Move() {
        ctx().insertInto(table("nexus", "data_moves"),
                DSL.field(DSL.name("label"), String.class), DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), SQLDataType.INTEGER), DSL.field(DSL.name("sleep_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("statement_timeout_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(P41DropMove.LABEL, NameKeyDropMove.TEMPLATE, NameKeyDropMove.DRIVING_SCHEMA, NameKeyDropMove.DRIVING_TABLE, 10_000, 8_000, 1_400,
                NameKeyDropMove.VERIFICATION, DataMoveTestFixtures.resource("on-complete-p41-empty-store.sql"), P41DropMove.changesetId("9.9.9-p41-empty"))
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
}
