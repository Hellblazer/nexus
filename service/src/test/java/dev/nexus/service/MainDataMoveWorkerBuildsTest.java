// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.DataMoveWorker;
import dev.nexus.service.datamove.NamePathRetired;
import dev.nexus.service.datamove.P41DropMove;
import dev.nexus.service.datamove.P41DropPass;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.BackendReaper;
import dev.nexus.service.db.DmlUtilsInstaller;
import java.sql.Connection;
import java.time.Duration;
import java.util.function.Supplier;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 3: critic S1, review S4): the worker half of the drop move's gate, booted the way the engine boots it. The
 * drop's {@code on_complete} refuses unless the worker that runs it declares {@code Builds(true, true)}, and the engine's worker gets its declaration through
 * {@code Main.startDataMoveWorker} into {@code DataMoveWorker.create} into {@code new VerifyingFinisher(builds)}. The other tests of the gate build their worker
 * by hand with the finisher they want, so a break anywhere on that path left them green: this one goes through the engine's own factory.
 *
 * <p>The row is registered with no pass on the stamped pre-drop store, and the started worker (its own thread, a fast schedule) is waited for. A declared build
 * completes it and drops the name column; the engine's own production overload, which reads {@link NamePathRetired#builds()}, does what that
 * declaration says (refuses while {@code PRESENT} is false, completes once it is true); a worker made without a declaration (the five-argument create)
 * never completes it.
 */
class MainDataMoveWorkerBuildsTest {

    private static final String VERSION = "9.9.9-main-worker-builds";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private AdminConnection admin;
    private DataMoveWorker worker;

    @BeforeEach
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        PgContainerHelper.setCompleteOnEmpty(su, true);   // the registry is empty: the move finishes on empty
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the store is pre-drop").isTrue();
        assertThat(P41DropMove.registerIfAbsent(ctx, VERSION)).as("the row is registered with no pass").isTrue();
    }

    @AfterEach
    void stop() throws Exception {
        if (worker != null) {
            worker.close();
        }
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    private Record row() {
        return ctx.select(DATA_MOVES.COMPLETED_AT, DATA_MOVES.FAILED_AT, DATA_MOVES.TRANSIENT_RETRIES, DATA_MOVES.LAST_TRANSIENT, DATA_MOVES.FAILURE)
            .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
    }

    private Record await(Supplier<Boolean> done, String what) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(90).toNanos();
        while (System.nanoTime() < deadline) {
            if (done.get()) {
                return row();
            }
            Thread.sleep(100);
        }
        throw new AssertionError("timed out waiting for " + what + "; row: " + row());
    }

    private DataMoveWorker.Settings fast() {
        return new DataMoveWorker.Settings(Duration.ofMillis(100), Duration.ofMillis(100), 0);
    }

    private String appName() {
        return BackendReaper.newApplicationName("main-worker-builds-test");
    }

    @Test
    void theEnginesWorkerCompletesTheDropRowWhenItsBuildsAreDeclared() throws Exception {
        worker = Main.startDataMoveWorker(admin, new DmlUtilsInstaller(true), appName(), true, fast(), new P41DropPass.Builds(true, true));
        assertThat(worker).as("the factory started a worker").isNotNull();

        Record r = await(() -> row().get(DATA_MOVES.COMPLETED_AT) != null, "the worker to complete the drop row");

        assertThat(r.get(DATA_MOVES.FAILED_AT)).as("never failed: %s", r.get(DATA_MOVES.FAILURE)).isNull();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("its real on_complete dropped the name column").isFalse();
    }

    @Test
    void theEnginesProductionOverloadDoesWhatNamePathRetiredBuildsSays() throws Exception {
        boolean declared = NamePathRetired.builds().namePathRetired() && NamePathRetired.builds().b3Present();
        worker = Main.startDataMoveWorker(admin, new DmlUtilsInstaller(true), appName(), true);
        assertThat(worker).isNotNull();

        Record r = await(() -> row().get(DATA_MOVES.COMPLETED_AT) != null || row().get(DATA_MOVES.TRANSIENT_RETRIES) != null && row().get(DATA_MOVES.TRANSIENT_RETRIES) >= 1,
            "the production worker's first attempt on the row");

        assertThat(r.get(DATA_MOVES.COMPLETED_AT) != null).as("completed exactly when the build declares both facts (declared=%s; row %s)", declared, r).isEqualTo(declared);
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).isEqualTo(!declared);
    }

    @Test
    void aWorkerMadeWithNoDeclarationNeverCompletesIt() throws Exception {
        worker = DataMoveWorker.create(admin, new DmlUtilsInstaller(true), fast(), appName(), true);
        worker.start();

        Record r = await(() -> row().get(DATA_MOVES.TRANSIENT_RETRIES) != null && row().get(DATA_MOVES.TRANSIENT_RETRIES) >= 1, "the first refusal");

        assertThat(r.get(DATA_MOVES.COMPLETED_AT)).isNull();
        assertThat(r.get(DATA_MOVES.LAST_TRANSIENT)).as("the row's own gate refused").contains("stage B");
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).isTrue();
    }
}
