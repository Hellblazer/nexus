// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * RDR-229 P4.1 step 0, A3a (nexus-p2m1x.35): what the W-B trigger {@code trg_chunks_name_from_id} costs a bulk chunk upsert, locally. A hand-run
 * measurement (the "measurement" group, excluded from every default run): {@code mvn test -Dtest.excluded.groups= -Dgroups=measurement
 * -Dnexus.test.fork.timeout=0 -Dtest=Rdr229P41NameFromIdTriggerMeasurementTest}. The same statements run with the trigger disabled and enabled, in
 * alternating rounds, on a fresh insert and on the ON CONFLICT DO UPDATE arm (the engine's upsert shape). The control asserts the toggle works (an
 * id-only insert is refused with the trigger off). The numbers print as one {@code W-B measurement} line per round; the cloud figure waits for the
 * fork rehearsal (Phase R of the P4.1 plan), a pgBackRest fork of production.
 */
@Tag("measurement")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41NameFromIdTriggerMeasurementTest {

    static final String TENANT = "p41wbm";
    static final String MODEL = "minilm-l6-v2-384";
    static final String NAME = "docs__p41wbm__minilm-l6-v2-384__v1";
    static final int ROWS = 25000;
    static final int ROUNDS = 3;

    @Test
    void bulkChunkUpsertWithAndWithoutTheTrigger() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.start();
        try (Connection s = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(s);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, NAME, MODEL);
            Long id = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(NAME)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);

            PgContainerHelper.disableTrigger(su, "chunks", "trg_chunks_name_from_id");
            assertThatThrownBy(() -> ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, hash(-1, 0)).set(CHUNKS.EMBEDDING_MODEL, MODEL)
                .set(CHUNKS.EMBEDDING_384, vec()).set(CHUNKS.CHUNK_TEXT, "t").set(CHUNKS.COLLECTION_ID, id).execute())
                .as("control: with the trigger off an id-only insert has no name and is refused, so the toggle reaches the leaves").isNotNull();
            PgContainerHelper.enableTrigger(su, "chunks", "trg_chunks_name_from_id");

            List<Double> offInsert = new ArrayList<>();
            List<Double> onInsert = new ArrayList<>();
            List<Double> offUpsert = new ArrayList<>();
            List<Double> onUpsert = new ArrayList<>();
            List<Double> idOnlyInsert = new ArrayList<>();
            for (int round = 0; round < ROUNDS; round++) {
                boolean[] order = round % 2 == 0 ? new boolean[] {false, true} : new boolean[] {true, false};
                for (boolean on : order) {
                    if (on) PgContainerHelper.enableTrigger(su, "chunks", "trg_chunks_name_from_id");
                    else PgContainerHelper.disableTrigger(su, "chunks", "trg_chunks_name_from_id");
                    int salt = round * 2 + (on ? 1 : 0);
                    double ins = time(() -> upsert(ctx, id, salt, true));
                    double ups = time(() -> upsert(ctx, id, salt, false));
                    (on ? onInsert : offInsert).add(ins * 1000.0 / ROWS);
                    (on ? onUpsert : offUpsert).add(ups * 1000.0 / ROWS);
                    System.out.printf("W-B measurement round=%d trigger=%s insert_us_per_row=%.1f upsert_us_per_row=%.1f%n",
                        round, on ? "on" : "off", ins * 1000.0 / ROWS, ups * 1000.0 / ROWS);
                }
            }
            PgContainerHelper.enableTrigger(su, "chunks", "trg_chunks_name_from_id");
            for (int round = 0; round < ROUNDS; round++) {
                int salt = 100 + round;
                idOnlyInsert.add(time(() -> idOnly(ctx, id, salt)) * 1000.0 / ROWS);
            }
            System.out.printf("W-B measurement rows=%d rounds=%d median_us_per_row: insert off=%.1f on=%.1f | upsert off=%.1f on=%.1f | id-only insert on=%.1f%n",
                ROWS, ROUNDS, median(offInsert), median(onInsert), median(offUpsert), median(onUpsert), median(idOnlyInsert));
            assertThat(median(onInsert)).as("a measurement, not a gate: the trigger's per-row cost is read from the line above").isPositive();
        } finally {
            pg.stop();
        }
    }

    /** One server-side INSERT ... SELECT of ROWS rows (generate_series), as an upsert: the trigger's cost without the client's per-row round trips. */
    private static void upsert(DSLContext c, Long id, int salt, boolean fresh) {
        var g = DSL.field(DSL.name("g"), Integer.class);
        var series = DSL.generateSeries(salt * ROWS, salt * ROWS + ROWS - 1).as("s", "g");
        var chash = DSL.function("decode", byte[].class,
            DSL.function("lpad", String.class, DSL.function("to_hex", String.class, g), DSL.inline(64), DSL.inline("0")), DSL.inline("hex"));
        c.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.COLLECTION_ID, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT,
                CHUNKS.EMBEDDING_384)
            .select(DSL.select(DSL.inline(TENANT), DSL.inline(NAME), DSL.inline(id), chash, DSL.inline(MODEL), DSL.inline(fresh ? "t" : "u"),
                DSL.val(vec())).from(series))
            .onConflict(CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL).doUpdate()
            .set(CHUNKS.CHUNK_TEXT, DSL.excluded(CHUNKS.CHUNK_TEXT)).execute();
    }

    /** The same rows written id-only: the name is left out and the trigger supplies it. */
    private static void idOnly(DSLContext c, Long id, int salt) {
        var g = DSL.field(DSL.name("g"), Integer.class);
        var series = DSL.generateSeries(salt * ROWS, salt * ROWS + ROWS - 1).as("s", "g");
        var chash = DSL.function("decode", byte[].class,
            DSL.function("lpad", String.class, DSL.function("to_hex", String.class, g), DSL.inline(64), DSL.inline("0")), DSL.inline("hex"));
        c.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION_ID, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_384)
            .select(DSL.select(DSL.inline(TENANT), DSL.inline(id), chash, DSL.inline(MODEL), DSL.inline("t"), DSL.val(vec())).from(series)).execute();
    }

    private static double time(Runnable r) {
        long t0 = System.nanoTime();
        r.run();
        return (System.nanoTime() - t0) / 1e6;
    }

    private static double median(List<Double> v) {
        var s = new ArrayList<>(v);
        Collections.sort(s);
        return s.get(s.size() / 2);
    }

    private static byte[] hash(int salt, int i) {
        byte[] b = new byte[32];
        b[0] = (byte) salt;
        b[1] = (byte) (salt >> 8);
        b[2] = (byte) i;
        b[3] = (byte) (i >> 8);
        b[4] = (byte) (i >> 16);
        return b;
    }

    private static Vector vec() {
        float[] v = new float[384];
        v[0] = 1f;
        return Vector.of(v);
    }
}
