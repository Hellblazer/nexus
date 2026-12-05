// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.time.Duration;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34; Sam 2026-12-05, ask {@code rdr229-p40-noworker}, option 1): the boot floor with no data-move worker libraries
 * (no pg_background: a bundle older than 0.1.190, the Python substrates). The floor lifts only after gate 3 latches and the
 * name-key drop move completes, and every move on the way needs the worker; so on an EMPTY store each move whose driving table is empty completes
 * without the worker (the way vectors-087 completes the stamp moves), and on a store WITH rows the floor holds and the 503 names the cause,
 * {@code pg_background}.
 */
class Rdr229NoWorkerFloorTest {

    private static final Duration FLOOR_BOUND = Duration.ofSeconds(30);

    /** An empty store with no worker libraries lifts the floor in boot 1, on production schedules, and serves a collection route. */
    @Test
    void aFreshInstallWithNoWorkerLibraries_liftsTheFloorInBoot1_andServesACollectionRoute() throws Exception {
        try (var engine = Rdr229RenameEngine.withoutLibraries().completeOnEmpty(true).bootFloor(true).productionSchedules(true)) {
            engine.boot();
            assertThat(engine.status().path("boot_floor").path("held").asBoolean(true))
                .as("non-vacuity: the floor is closed when the walk returns").isFalse();
            boolean held = Rdr229RenameEngine.await(FLOOR_BOUND, () -> engine.floorState().held());
            assertThat(held).as("the floor lifts within %s with no worker libraries; still %s", FLOOR_BOUND, engine.floorState()).isTrue();
            assertThat(engine.boots()).as("in the first process").isEqualTo(1);
            assertThat(engine.restartEntryPresent()).as("with no restart asked for").isFalse();
            assertThat(engine.moveRows(Rdr229RenameEngine.DROP_LABEL)).as("the drop move was registered once").isEqualTo(1);
            assertThat(engine.moveCompleted(Rdr229RenameEngine.DROP_LABEL)).as("and completed, with no worker library").isTrue();
            String token = engine.newTenant("p40-noworker");
            assertThat(engine.call("GET", "/v1/catalog/collections/list", token, null).statusCode())
                .as("a collection-scoped route is served, not refused 503 boot_floor").isEqualTo(200);
        }
    }

    /** A store with rows and no worker libraries holds the floor, and the 503 and /v1/status name pg_background. */
    @Test
    void aStoreWithRowsAndNoWorkerLibraries_holdsTheFloor_andNamesPgBackground() throws Exception {
        try (var engine = Rdr229RenameEngine.withoutLibraries().completeOnEmpty(true).workerAtBoot(false).bootFloor(true)
                .productionSchedules(true)) {
            engine.boot();
            String tenant = "p40-rows";
            String token = engine.newTenant(tenant);
            String collection = "knowledge__p40rows__minilm-l6-v2-384__v1";
            engine.su(ctx -> {
                Rdr229RenameSeeds.chunksAndRing(ctx, tenant, collection);
                return null;
            });
            engine.startWorker();

            boolean named = Rdr229RenameEngine.await(Duration.ofSeconds(30),
                () -> engine.floorState().missing().contains("pg_background"));
            assertThat(named).as("the floor names the cause once the worker has met a move it cannot run; floor %s", engine.floorState()).isTrue();
            assertThat(engine.floorState().held()).as("the floor holds: the store has rows").isFalse();
            JsonNode floor = engine.status().path("boot_floor");
            assertThat(floor.path("held").asBoolean(true)).isFalse();
            assertThat(floor.path("missing").toString()).as("/v1/status names it").contains("pg_background");
            var refused = engine.call("GET", "/v1/catalog/collections/list", token, null);
            assertThat(refused.statusCode()).as("a collection route is refused").isEqualTo(503);
            assertThat(refused.body()).contains("boot_floor").contains("pg_background");
            Thread.sleep(3_000);
            assertThat(engine.floorState().held()).as("and it stays closed: nothing completes a populated store's moves without the worker").isFalse();
        }
    }

    /**
     * The BYO posture, one role (RDR-246: the migrating role IS nexus_svc), on a fresh install with the walk's step on. Measured 2026-12-05: the
     * floor does NOT lift. With no owner-read policy the migrating role reads no row of the FORCE row-secured registry and chunks tables
     * ({@code nexus.data_move_reads_every_row} is false for both), so the worker's empty-store finish refuses and the floor holds on gate 3 and
     * the name-key drop move, naming {@code data_move_libraries}. This pins that outcome so no document claims otherwise; whether the posture
     * should lift is Sam's call (his ruling said "every posture").
     */
    @Test
    void aFreshOneRoleInstallWithNoWorkerLibraries_holdsTheFloor_andNamesTheLibraries() throws Exception {
        try (var engine = Rdr229RenameEngine.oneRoleWithoutLibraries().completeOnEmpty(true).bootFloor(true).productionSchedules(true)) {
            engine.boot();
            try (java.sql.Connection c = java.sql.DriverManager.getConnection(engine.pg.getJdbcUrl(), PgContainerHelper.SVC_USERNAME, PgContainerHelper.SVC_PASSWORD);
                 var st = c.createStatement();
                 var rs = st.executeQuery("SELECT nexus.data_move_reads_every_row(to_regclass('nexus.catalog_collections'))")) {
                rs.next();
                assertThat(rs.getBoolean(1)).as("the migrating role cannot read every registry row: no owner-read policy in the one-role posture").isFalse();
            }
            assertThat(Rdr229RenameEngine.await(Duration.ofSeconds(40), () -> engine.floorState().missing().contains("data_move_libraries")))
                .as("the floor names the libraries; floor %s", engine.floorState()).isTrue();
            assertThat(engine.floorState().held()).as("the floor is not lifted (held means satisfied)").isFalse();
        }
    }
}
