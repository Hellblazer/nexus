// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.CollectionRouteFixture.Resp;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.CollectionRouteFixture.json;
import static dev.nexus.service.CollectionRouteFixture.label;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the race the one-row rename now has in place of the old seam gap. A supersede holds the source's registry row; a
 * rename by id of that source starts and waits on the row (the lock is the one the one-row rename takes first); the supersede commits; the rename then
 * reads the row by its id, finds it retired and answers 409 {@code collection_superseded}, with nothing registered under the new name.
 *
 * <p>No test seam: two connections. The holder is a plain connection that takes the row {@code FOR UPDATE} as the supersede verb does, and on commit has
 * done the verb's write (the label and the id of the successor); the rename is the real route. The order is fixed by the database, not by timing: the
 * holder commits only once {@code pg_stat_activity} shows a backend waiting on a lock that the holder's backend blocks ({@code pg_blocking_pids}), found
 * by a polling loop with a monotonic deadline and a short sleep between probes.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionRenameRaceTest {

    /** Under the rename's own bounded lock (10 s, then 503 rename_busy), so the holder always commits first. */
    private static final long BLOCKED_DEADLINE_NANOS = TimeUnit.SECONDS.toNanos(6);
    private static final long PROBE_SLEEP_MILLIS = 25;

    CollectionRouteFixture fx;
    int n;

    @BeforeAll
    void startAll() throws Exception {
        fx = new CollectionRouteFixture();
        fx.gate3.set(true);
        fx.renameWindow.set(dev.nexus.service.datamove.RenameReadiness.Missing.NONE);
        fx.asSuperuser(ctx -> {
            LatchedRename.latch(ctx, false);   // production shape: the chunk name keys stay until P4.1
            return null;
        });
    }

    @AfterAll
    void stopAll() {
        if (fx != null) fx.close();
    }

    @Test
    void aRenameByIdThatWaitsOnASupersedeAnswers409CollectionSuperseded_andNothingIsRegisteredUnderTheNewName() throws Exception {
        String a = label("race-a-" + (n++));
        String c = label("race-c-" + (n++));
        String target = label("race-target-" + (n++));
        fx.register(a, c);
        long x = fx.idOf(a);
        long y = fx.idOf(c);

        try (Connection holder = fx.pg.createConnection(""); Connection probe = fx.pg.createConnection("")) {
            holder.setAutoCommit(false);
            probe.setAutoCommit(true);
            DSLContext hctx = DSL.using(holder, SQLDialect.POSTGRES);
            int holderPid = hctx.select(DSL.function("pg_backend_pid", Integer.class)).fetchOne(0, Integer.class);
            // the supersede verb's own lock on its source: the row FOR UPDATE
            hctx.selectFrom(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(x))
                .forUpdate().fetch();

            CompletableFuture<Resp> rename = CompletableFuture.supplyAsync(() ->
                fx.post("/v1/catalog/collections/rename", "{\"collection_id\":" + x + ",\"new_name\":" + json(target) + "}"));

            assertThat(awaitBlockedBy(DSL.using(probe, SQLDialect.POSTGRES), holderPid))
                .as("the rename by id is waiting on the row the supersede holds").isTrue();
            assertThat(rename.isDone()).as("and has not answered").isFalse();

            // the supersede's write, then its commit: the rename's lock is granted to a row that is now retired
            hctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, c).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, y)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(x)).execute();
            holder.commit();

            Resp r = rename.get(30, TimeUnit.SECONDS);
            assertThat(r.status()).as(r.body()).isEqualTo(409);
            assertThat(r.reason()).isEqualTo("collection_superseded");
            assertThat(r.json().path("collection_id").asLong(-1)).isEqualTo(x);
            assertThat(r.json().path("superseded_by").asText()).as("it names the row's successor").isEqualTo(c);
        }

        assertThat(fx.exists(target)).as("nothing was registered under the new name").isFalse();
        assertThat(fx.idOf(a)).as("the retired row keeps its id and label").isEqualTo(x);
        assertThat(fx.supersededBy(a)).as("the tombstone is the supersede's").isEqualTo(c);
    }

    /**
     * True once a backend is waiting on a lock the backend {@code holderPid} blocks. Polls with a short sleep between probes until a monotonic
     * deadline; a probe that finds none sleeps before the next, so the loop never spins.
     */
    private static boolean awaitBlockedBy(DSLContext probe, int holderPid) throws InterruptedException {
        var activity = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
        Field<Integer> pid = DSL.field(DSL.name("pid"), Integer.class);
        Field<String> waitType = DSL.field(DSL.name("wait_event_type"), String.class);
        Field<Integer[]> blockers = DSL.function("pg_blocking_pids", Integer[].class, pid);
        long deadline = System.nanoTime() + BLOCKED_DEADLINE_NANOS;
        while (true) {
            boolean blocked = probe.fetchExists(probe.selectOne().from(activity)
                .where(waitType.eq("Lock")).and(DSL.val(holderPid).eq(DSL.any(blockers))));
            if (blocked) {
                return true;
            }
            if (System.nanoTime() - deadline >= 0) {
                return false;
            }
            Thread.sleep(PROBE_SLEEP_MILLIS);
        }
    }
}
