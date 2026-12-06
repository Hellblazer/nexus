// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.RenameLatchLock;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P3.7 (nexus-p2m1x.27), the RDR's rename that is open when gate 3 moves in process (fix check 50164fafab10, A O-5), on a booted engine over
 * HTTP. P4.0 stage B (nexus-p2m1x.34) retired the name path, so the rename in flight is the one-row rename on a LATCHED store: the engine is brought to
 * the latch (gate 3 latched, the name-key drop move complete). A one-row rename is held at its source registry row by a session of the test, after it
 * has taken {@code RenameLatchLock} shared. The live gate 3 then dips (its PCI input closes, the completion check samples it) while the rename is
 * still in flight. The rename must finish on the one-row path (200, the id it had, {@code ids_stable} true): the latch row decides, the live signal
 * does not, and a dip in the middle of a rename does not send it anywhere else. The latch row is the same one before and after (it never unsets), and
 * the next rename runs the one-row path too.
 *
 * <p>No timing is assumed: the test goes on when {@code pg_locks} shows the rename holding the shared lock, and when the completion check's sample
 * shows the live gate 3 down. The rename's row-lock bound is raised to 60 s for the test ({@code CollectionOneRowRenameTestSupport}) so the hold cannot
 * turn into a 503 {@code rename_busy} on a slow box; each wait here has its own, shorter deadline.
 */
class Rdr229P37GateFlipDuringRenameTest {

    private static String coll(String owner, int version) {
        return "knowledge__" + owner + "__minilm-l6-v2-384__v" + version;
    }

    /** How many advisory locks on {@code RenameLatchLock}'s key are held ({@code granted}) or waited for in {@code mode}, read from {@code pg_locks}. */
    private static long advisoryOn(Rdr229RenameEngine engine, String mode, boolean granted) {
        return engine.su(ctx -> ctx.fetchCount(DSL.table(DSL.name("pg_catalog", "pg_locks")),
            DSL.field(DSL.name("locktype"), String.class).eq("advisory")
                .and(DSL.field(DSL.name("classid")).cast(SQLDataType.BIGINT).eq((long) RenameLatchLock.NAMESPACE))
                .and(DSL.field(DSL.name("objid")).cast(SQLDataType.BIGINT).eq((long) RenameLatchLock.GATE3_KEY))
                .and(DSL.field(DSL.name("mode"), String.class).eq(mode))
                .and(DSL.field(DSL.name("granted"), Boolean.class).eq(granted))));
    }

    private static long latchRows(Rdr229RenameEngine engine) {
        return engine.su(ctx -> ctx.fetchCount(DSL.table(DSL.name("nexus", "rdr229_gate_latch"))));
    }

    @Test
    void aOneRowRenameOpenWhenTheLiveGate3Dips_finishesOnTheOneRowPath_andTheLatchRowStays() throws Exception {
        try (var engine = new Rdr229RenameEngine();
             var bound = dev.nexus.service.db.CollectionOneRowRenameTestSupport.rowLockTimeoutMs("60000")) {
            Rdr229RenameRestartPrecondition.reach(engine).reached().require();   // latched, the drop move complete, readiness complete
            assertThat(engine.completion().gate3Latched()).as("non-vacuity: gate 3 is latched").isTrue();
            assertThat(latchRows(engine)).as("non-vacuity: the latch row is there").isEqualTo(1);
            assertThat(engine.completion().gate3()).as("non-vacuity: the live gate 3 holds before the dip").isTrue();
            String tenant = "p37-flip";
            String token = engine.newTenant(tenant);
            String old = coll("p37flip", 1);
            String next = coll("p37flip2", 1);
            engine.su(ctx -> {
                Rdr229RenameSeeds.full(ctx, tenant, old);
                Rdr229RenameSeeds.chunksAndRing(ctx, tenant, next);
                return null;
            });
            long idBefore = engine.su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, old));

            CompletableFuture<Rdr229RenameEngine.Renamed> rename;
            try (Connection holder = engine.pg.createConnection("")) {
                holder.setAutoCommit(false);
                DSL.using(holder, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(old)).forUpdate().fetch();
                try {
                    rename = CompletableFuture.supplyAsync(() -> {
                        try {
                            return engine.rename(token, old, coll("p37flip", 2));
                        } catch (Exception e) {
                            throw new IllegalStateException(e);
                        }
                    });
                    assertThat(Rdr229RenameEngine.await(Duration.ofSeconds(8), () -> advisoryOn(engine, "ShareLock", true) >= 1))
                        .as("the rename holds RenameLatchLock shared and waits at the held source row").isTrue();

                    engine.gate3(false);   // an id index goes INVALID: the live gate 3 dips while the rename is in flight
                    assertThat(Rdr229RenameEngine.await(Duration.ofSeconds(8), () -> !engine.completion().gate3()))
                        .as("the live gate 3 dipped [" + engine.completion().gate3Why() + "]").isTrue();
                    assertThat(engine.completion().gate3Latched()).as("while the latch holds").isTrue();
                    assertThat(latchRows(engine)).as("the latch row is still the one row").isEqualTo(1);
                    assertThat(rename.isDone()).as("the rename is still held at its source row").isFalse();
                } finally {
                    holder.rollback();
                }
            }

            var renamed = rename.get(30, TimeUnit.SECONDS);
            assertThat(renamed.status()).as("the rename that was open when the live gate 3 dipped finished on the one-row path: " + renamed).isEqualTo(200);
            assertThat(engine.body(renamed).path("ids_stable").asBoolean(false)).as("the id survived: stable").isTrue();
            assertThat(engine.<Long>su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, coll("p37flip", 2))))
                .as("the one-row path keeps the collection's id").isEqualTo(idBefore);
            assertThat(engine.<Long>su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, old)))
                .as("and leaves no tombstone under the old label").isNull();
            assertThat(latchRows(engine)).as("the latch row stays one row").isEqualTo(1);

            var again = engine.rename(token, next, coll("p37flip2", 2));
            assertThat(again.status()).as("the next rename, with the live gate 3 still down, is the one-row rename too: " + again).isEqualTo(200);
        }
    }
}
