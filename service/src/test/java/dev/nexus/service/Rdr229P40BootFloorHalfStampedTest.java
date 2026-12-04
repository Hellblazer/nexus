// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34), the Test Plan scenario over the whole chain: the engine booted on a half-stamped store (the stamp move paused
 * part-way) serves migration-only. It refuses every collection-scoped route with a typed error that names the floor and what is missing, keeps serving the
 * routes that name no collection, and reports the stamp move in {@code boot_work}. When the stamp completes it asks for one restart (the
 * {@code rdr229-restart} entry). After that one restart gate 3, the name-key drop move and the floor follow in ONE process with no further restart, and
 * the engine then serves, by the id.
 *
 * <p>The harness is {@link Rdr229RenameEngine} with {@code bootFloor(true)}: the floor is bound as {@code Main} binds it, reading the completion check
 * through a reference that is set after the listener is up. Its one simulated clause is the harness's own (P3.4's PCI coverage, at its input).
 */
class Rdr229P40BootFloorHalfStampedTest {

    private static final String CHUNKS_STAMP = "rdr229-stamp-chunks";
    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL = DSL.field(DSL.name("label"), String.class);
    private static final Field<OffsetDateTime> COMPLETED_AT = DSL.field(DSL.name("completed_at"), OffsetDateTime.class);

    private static String coll(String owner, int version) {
        return "knowledge__" + owner + "__minilm-l6-v2-384__v" + version;
    }

    private static void setPaused(Rdr229RenameEngine engine, boolean paused) {
        int n = engine.su(ctx -> ctx.update(MOVES)
            .set(DSL.field(DSL.name("paused_at"), OffsetDateTime.class), paused ? OffsetDateTime.now() : null)
            .set(DSL.field(DSL.name("paused_by"), String.class), paused ? "p40-boot-floor-test" : null)
            .where(LABEL.eq(CHUNKS_STAMP)).execute());
        assertThat(n).as("non-vacuity: the chunks stamp move is registered").isEqualTo(1);
    }

    private static List<String> texts(JsonNode array) {
        List<String> out = new ArrayList<>();
        array.forEach(n -> out.add(n.asText()));
        return out;
    }

    private static boolean bootWorkHas(Rdr229RenameEngine engine, String id) throws Exception {
        for (JsonNode e : engine.status().path("boot_work")) {
            if (id.equals(e.path("id").asText())) {
                return true;
            }
        }
        return false;
    }

    /** A refusal of the floor: 503, {@code reason} {@code boot_floor}, {@code Retry-After}, and the conditions it names. */
    private static List<String> floorRefusal(HttpResponse<String> r) throws Exception {
        assertThat(r.statusCode()).as("a collection-scoped route behind the floor: " + r.body()).isEqualTo(503);
        assertThat(r.headers().firstValue("Retry-After")).isPresent();
        JsonNode body = Rdr229RenameEngine.MAPPER.readTree(r.body());
        assertThat(body.path("reason").asText()).isEqualTo("boot_floor");
        return texts(body.path("missing"));
    }

    @Test
    void aHalfStampedStoreRefusesCollectionRoutesNamingTheFloor_asksForOneRestart_andTheFloorLiftsInTheRestartedProcess() throws Exception {
        try (var engine = new Rdr229RenameEngine().bootFloor(true).workerAtBoot(false)) {
            engine.boot();
            setPaused(engine, true);
            engine.startWorker();
            assertThat(Rdr229RenameEngine.await(Duration.ofMinutes(2), () -> engine.su(ctx -> ctx.fetchCount(MOVES, LABEL.like("rdr229-stamp-%").and(COMPLETED_AT.isNotNull()))) > 0))
                .as("the other stamp moves complete while the chunks stamp stays paused").isTrue();
            assertThat(engine.moveCompleted(CHUNKS_STAMP)).as("non-vacuity: the store is half stamped").isFalse();
            String tenant = "p40-half";
            String token = engine.newTenant(tenant);
            engine.su(ctx -> {
                Rdr229RenameSeeds.full(ctx, tenant, coll("p40half", 1));
                return null;
            });

            // 1. migration-only: the floor is named, the routes that name no collection serve, the stamp move is in boot_work
            assertThat(floorRefusal(engine.call("GET", "/v1/catalog/collections/list", token, null)))
                .as("gate 3 has not latched and the drop move is not registered").containsExactly("gate3_latch", "name_key_drop_move");
            assertThat(floorRefusal(engine.call("POST", "/v1/catalog/collections/rename", token,
                "{\"old_name\":\"" + coll("p40half", 1) + "\",\"new_name\":\"" + coll("p40half", 2) + "\"}")))
                .as("a write is refused too").contains("gate3_latch");
            assertThat(engine.call("GET", "/v1/_whoami", token, null).statusCode()).as("a route that names no collection serves").isEqualTo(200);
            JsonNode floor = engine.status().path("boot_floor");
            assertThat(floor.path("held").asBoolean(true)).as("/v1/status names the floor").isFalse();
            assertThat(texts(floor.path("missing"))).contains("gate3_latch");
            assertThat(Rdr229RenameEngine.await(Duration.ofSeconds(60), () -> {
                try {
                    return bootWorkHas(engine, "data-move:" + CHUNKS_STAMP);
                } catch (Exception e) {
                    return false;
                }
            })).as("the paused stamp move is in boot_work").isTrue();
            assertThat(engine.restartEntryPresent()).as("no restart is asked for while the stamp runs").isFalse();

            // 2. the stamp completes: the engine asks for the one restart, and still refuses
            setPaused(engine, false);
            assertThat(Rdr229RenameEngine.await(Duration.ofMinutes(3), () -> engine.completion().gate2()))
                .as("the stamp completes and gates 1 and 2 hold").isTrue();
            assertThat(Rdr229RenameEngine.await(Duration.ofSeconds(30), engine::restartEntryPresent))
                .as("every stamp move is complete and a P3.5b changeset waits: boot_work asks for one restart").isTrue();
            assertThat(bootWorkHas(engine, "rdr229-restart")).as("/v1/status carries it").isTrue();
            assertThat(floorRefusal(engine.call("GET", "/v1/catalog/collections/list", token, null))).as("still behind the floor in boot 1").contains("gate3_latch");
            assertThat(engine.boots()).isEqualTo(1);

            // 3. the restart: gate 3 latches in the new process; the drop move is the one thing the floor waits for
            engine.gate3(true).workerAtBoot(false);
            engine.restart();
            assertThat(Rdr229RenameEngine.await(Rdr229RenameRestartPrecondition.LATCH_WAIT, () -> engine.completion().gate3Latched() && engine.moveRows(Rdr229RenameEngine.DROP_LABEL) == 1))
                .as("boot 2: gate 3 latched and the name-key drop move registered [" + engine.completion().gate3Why() + "]").isTrue();
            assertThat(floorRefusal(engine.call("GET", "/v1/catalog/collections/list", token, null)))
                .as("the one thing left is the drop move, which waits for the worker").containsExactly("name_key_drop_move");
            assertThat(engine.restartEntryPresent()).as("the restart ran: the entry is gone").isFalse();

            // 4. the worker completes the drop move; the floor lifts in this process, with no further restart
            engine.startWorker();
            assertThat(Rdr229RenameEngine.await(Rdr229RenameRestartPrecondition.LATCH_WAIT, () -> engine.floorState().held()))
                .as("the floor lifted without a restart [" + engine.floorState() + "]").isTrue();
            assertThat(engine.boots()).as("one restart in all").isEqualTo(2);
            assertThat(engine.moveCompleted(Rdr229RenameEngine.DROP_LABEL)).isTrue();
            assertThat(engine.status().path("boot_floor").path("held").asBoolean(false)).isTrue();

            // 5. and the engine serves by the id
            assertThat(engine.call("GET", "/v1/catalog/collections/list", token, null).body()).contains(coll("p40half", 1));
            long id = engine.su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, coll("p40half", 1)));
            var one = engine.rename(token, coll("p40half", 1), coll("p40half", 2));
            assertThat(one.status()).as("the one-row rename: " + one).isEqualTo(200);
            assertThat(engine.body(one).path("ids_stable").asBoolean(false)).as("the id survived").isTrue();
            assertThat(engine.<Long>su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, coll("p40half", 2)))).isEqualTo(id);
        }
    }
}
