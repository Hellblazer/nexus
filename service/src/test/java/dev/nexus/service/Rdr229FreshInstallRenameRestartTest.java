// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.datamove.RenameReadiness.Missing;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.util.Set;

/**
 * RDR-229 residual R9 (nexus-p2m1x.48) and P4.0 option C (nexus-p2m1x.34): what a fresh install does across its first boot, as the engine really
 * walks it (the harness runs the production id-unique-index pass as gate 3's extra; see {@link Rdr229RenameEngine}, which also states the one
 * simulated clause).
 *
 * <p><b>Complete-on-empty.</b> A fresh install's stamp-move tables are empty, so the walk registers every stamp move as complete ({@code vectors-087}:
 * the move's {@code on_complete} has no work on an empty table beyond validating its CHECKs, which the registering step does). The P3.5b changesets
 * ({@code vectors-078}, {@code vectors-084}) are CONTINUE-gated on those moves, and they come after the registering changeset in the same walk, so
 * they apply in boot 1. Before this change the first walk skipped them (the moves had not completed when it ran) and the second boot applied them,
 * so gate 3 could not latch in the first process and a rename ran the name path ({@code ids_stable} false) until a restart.
 *
 * <p><b>Boot 1 now.</b> Every P3.5b changeset is in {@code databasechangelog} when the walk returns, with no worker running; no
 * {@code rdr229-restart} {@code boot_work} entry is published; gate 3 latches in the same process once the id-unique-index pass has built its indexes,
 * the engine registers the name-key drop move and the worker completes it; and a rename is the one-row path (same collection id,
 * {@code ids_stable} true). The scope is the stamp moves only: the re-own move stays open in boot 1 and so does the tuple unique index that waits
 * for it; the worker completes the move and the next boot's walk builds the index. A store with rows keeps today's path ({@link Rdr229CompleteOnEmptyTest}, {@link Rdr229P35HalfStampedStoreTest}).
 */
class Rdr229FreshInstallRenameRestartTest {

    private static final String REOWN = "rdr229-reown-repo-stems-from-curator";
    private static final String TUPLE_INDEX = "catalog_collections_live_tuple_uq";

    private static String coll(String owner, int version) {
        return "knowledge__" + owner + "__minilm-l6-v2-384__v" + version;
    }

    @Test
    void aFreshInstall_appliesEveryP35bChangesetInBoot1_latchesGate3WithoutARestart_andRenamesOneRow() throws Exception {
        try (var engine = new Rdr229RenameEngine().completeOnEmpty(true).workerAtBoot(false)) {
            engine.boot();
            Set<String> ids = Rdr229RenameEngine.p35bIds();
            assertThat(ids).as("non-vacuity: the P3.5b changeset list is not empty").isNotEmpty();

            // the single walk: read straight after boot(), so nothing but the walk can have applied them
            assertThat(engine.appliedChangesets()).as("boot 1: databasechangelog holds every P3.5b CONTINUE changeset as soon as the walk returns")
                .containsAll(ids);
            assertThat(engine.appliedChangesets()).as("and the vectors-084 changesets gate 3 waits for")
                .contains("vectors-084-1", "vectors-084-2", "vectors-084-3");

            // the scope is the stamp moves: the re-own move is not one, so the walk leaves it open (no worker has run yet, so this is the walk's doing)
            // and collections-001-2 waits for it, so the tuple unique index is not built in boot 1
            assertThat(engine.<Boolean>su(ctx -> ctx.fetchExists(DSL.table(DSL.name("nexus", "data_moves")),
                DSL.field(DSL.name("label"), String.class).eq(REOWN).and(DSL.field(DSL.name("completed_at")).isNull()))))
                .as("boot 1: the re-own move is registered and still open (not a stamp move)").isTrue();
            assertThat(engine.<Boolean>su(ctx -> PgCatalogProbes.indexExists(ctx, "nexus", TUPLE_INDEX)))
                .as("boot 1: the tuple unique index is not built: the re-own move is outside the complete-on-empty scope").isFalse();
            engine.startWorker();

            // no restart is asked for, now or later
            assertThat(engine.restartEntryPresent()).as("boot 1: boot_work does not ask for a restart").isFalse();

            // gate 3 latches in this process, the drop move registers once and completes, nothing is missing
            assertThat(Rdr229RenameEngine.await(Rdr229RenameRestartPrecondition.LATCH_WAIT,
                () -> engine.completion().gate3Latched() && engine.readiness().filter(Missing.NONE::equals).isPresent()))
                .as("boot 1: gate 3 latched, the drop move done, nothing missing; readiness " + engine.readiness().map(Object::toString)
                    .orElse("unreadable") + " [" + engine.completion().gate3Why() + "]").isTrue();
            assertThat(engine.boots()).as("no restart happened").isEqualTo(1);
            assertThat(engine.restartEntryPresent()).as("boot 1, after the latch: still no restart entry").isFalse();
            assertThat(engine.moveRows(Rdr229RenameEngine.DROP_LABEL)).as("boot 1: the drop move was registered exactly once").isEqualTo(1);
            JsonNode status = engine.statusCompletion();
            assertThat(status.path("rename_missing").asText("absent")).as("boot 1: nothing is missing: " + status).isEqualTo("none");

            // a rename in boot 1 is the one-row path
            String tenant = "r9-fresh";
            String token = engine.newTenant(tenant);
            String first = coll("r9a", 1);
            engine.su(ctx -> {
                Rdr229RenameSeeds.chunksAndRing(ctx, tenant, first);
                return null;
            });
            long id = engine.su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, first));
            var one = engine.rename(token, first, coll("r9a", 2));
            assertThat(one.status()).as("boot 1: the rename succeeds: " + one).isEqualTo(200);
            assertThat(engine.body(one).path("ids_stable").asBoolean(false)).as("boot 1: the id survived").isTrue();
            assertThat(engine.<Long>su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, coll("r9a", 2))))
                .as("boot 1: the same id under the new label (one-row rename)").isEqualTo(id);

            // the worker completes the re-own move, and the next boot's walk builds the index that waited for it
            assertThat(Rdr229RenameEngine.await(Rdr229RenameRestartPrecondition.LATCH_WAIT, () -> engine.<Boolean>su(ctx -> ctx.fetchExists(
                DSL.table(DSL.name("nexus", "data_moves")),
                DSL.field(DSL.name("label"), String.class).eq(REOWN).and(DSL.field(DSL.name("completed_at")).isNotNull())))))
                .as("the worker completes the re-own move").isTrue();
            assertThat(engine.<Boolean>su(ctx -> PgCatalogProbes.indexExists(ctx, "nexus", TUPLE_INDEX)))
                .as("still absent before the restart: only a walk builds it").isFalse();
            engine.workerAtBoot(true).restart();
            assertThat(engine.<Boolean>su(ctx -> PgCatalogProbes.indexExists(ctx, "nexus", TUPLE_INDEX)))
                .as("after the restart: the tuple unique index is present (boot 2 builds it)").isTrue();
        }
    }

    /**
     * The floor lifts promptly (RDR-229 P4.0, Sam 2026-12-04: "the floor lifts in boot 1"): on a fresh install, with the complete-on-empty step at
     * its production setting, the engine running its worker and its chain passes on the schedules {@code Main} gives them, the boot floor is held
     * within {@link #FLOOR_BOUND} of the walk's end, in the same process, with the drop move completed and no restart, and a collection route is served.
     * Measured with the bound's slack in the failure text; before the chain passes were paced it took 103 s on these schedules.
     */
    @Test
    void aFreshInstall_liftsTheBootFloorPromptly_onProductionSchedules_andServesACollectionRouteInTheSameProcess() throws Exception {
        try (var engine = new Rdr229RenameEngine().completeOnEmpty(true).bootFloor(true).productionSchedules(true)) {
            engine.boot();
            long t0 = System.nanoTime();
            assertThat(engine.status().path("boot_floor").path("held").asBoolean(true))
                .as("non-vacuity: the floor is closed when the walk returns (the engine is not born open)").isFalse();
            boolean held = Rdr229RenameEngine.await(FLOOR_BOUND, () -> engine.floorState().held());
            long ms = (System.nanoTime() - t0) / 1_000_000;
            System.out.println("FLOOR_TIMING fresh install, production schedules: floor held after " + ms + " ms (bound " + FLOOR_BOUND.toMillis() + " ms)");
            assertThat(held).as("the floor lifts within %s of ready on a fresh install; still %s after %d ms", FLOOR_BOUND, engine.floorState(), ms).isTrue();
            assertThat(engine.status().path("boot_floor").path("held").asBoolean(false)).as("GET /v1/status says held").isTrue();
            assertThat(engine.boots()).as("in the first process").isEqualTo(1);
            assertThat(engine.restartEntryPresent()).as("with no restart asked for").isFalse();
            assertThat(engine.moveRows(Rdr229RenameEngine.DROP_LABEL)).as("the drop move was registered once").isEqualTo(1);
            assertThat(engine.moveCompleted(Rdr229RenameEngine.DROP_LABEL)).as("and completed").isTrue();
            String token = engine.newTenant("p40-floor");
            assertThat(engine.call("GET", "/v1/catalog/collections/list", token, null).statusCode())
                .as("a collection-scoped route is served, not refused 503 boot_floor").isEqualTo(200);
        }
    }

    private static final java.time.Duration FLOOR_BOUND = java.time.Duration.ofSeconds(15);

    /**
     * The registration is the walk's, not the worker's: with no worker started, every stamp move already has {@code completed_at} when
     * {@code boot()} returns, and the P3.5b changesets are applied.
     */
    @Test
    void aFreshInstall_registersEveryStampMoveCompleteInTheWalk_beforeAnyWorkerRuns() throws Exception {
        try (var engine = new Rdr229RenameEngine().completeOnEmpty(true).workerAtBoot(false)) {
            engine.boot();
            var stamps = engine.su(ctx -> ctx.select(DSL.field(DSL.name("label"), String.class),
                    DSL.field(DSL.name("completed_at"), java.time.OffsetDateTime.class))
                .from(DSL.table(DSL.name("nexus", "data_moves")))
                .where(DSL.field(DSL.name("label"), String.class).like("rdr229-stamp-%")).fetch());
            assertThat(stamps.size()).as("non-vacuity: the walk registered the stamp moves (14 tables, 15 with the retired queue)")
                .isGreaterThanOrEqualTo(14);
            assertThat(stamps.stream().filter(r -> r.value2() == null).map(r -> r.value1()).toList())
                .as("no worker has run: every stamp move was completed by the walk").isEmpty();
            assertThat(engine.appliedChangesets()).as("and the walk applied P3.5b's changesets after them")
                .containsAll(Rdr229RenameEngine.p35bIds());
            assertThat(engine.restartEntryPresent()).isFalse();
        }
    }

    /**
     * The tripwire: the resource P3.5b's code writes exists and names at least one changeset. An empty list leaves the rename refused for ever
     * ({@code p35b_list_missing}, {@link Rdr229P37P35bListTest}).
     */
    @Test
    void theP35bChangesetListIsShippedAndNamesAtLeastOneChangeset() {
        assertThat(dev.nexus.service.datamove.P35bChangesets.resourceAbsent())
            .as("db/rdr229/p35b-continue-changesets.txt is on the classpath (P3.5b's code writes it)").isFalse();
        assertThat(dev.nexus.service.datamove.P35bChangesets.fromResource())
            .as("and it lists at least one P3.5b changeset id: an empty list leaves the rename refused for ever").isNotEmpty();
    }
}
