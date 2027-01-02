// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, M12): the completion lock wait of every move a shipped changelog registers, and of a re-run of one, is what it was before the
 * cap on bounded chunk-family moves ({@link VerifyingFinisher#lockTimeoutMs(DataMove)}). The full changelog is applied, every {@code nexus.data_moves} row is
 * read, and one re-run row is made by {@code nexus.rdr229_restamp} from a COMPLETED base move at statement bound 60000: a base row that completed before
 * vectors-081 keeps that bound, and the re-run copies it, so it is a bounded chunk-family move with an {@code on_complete} that the cap must leave alone.
 * The moves the engine registers at run time (the swap and adopt rows, the leaf validations, the two drops) are not rows of a migrated store and are not read here.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ChunkFamilyLockWaitRegistryIntegrationTest {

    private static final String BASE = "rdr229-stamp-catalog_document_chunks";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    /** The wait before the cap: half the bound, at most 5 s, held to 900 ms only for a move that waits for builds. */
    private static int before(DataMove m) {
        int ms = VerifyingFinisher.lockTimeoutMs(m.statementTimeoutMs());
        return ChunkFamily.waitsForIndexBuilds(m) ? Math.min(ms, VerifyingFinisher.WAITING_LOCK_TIMEOUT_CEILING_MS) : ms;
    }

    @Test
    void noRegisteredMove_andNoReRunOfACompletedOneAtBound60000_changesItsLockWaitUnderTheCap() {
        ctx.update(DSL.table(DSL.name("nexus", "data_moves"))).set(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE), DSL.currentOffsetDateTime())
            .set(DSL.field(DSL.name("statement_timeout_ms"), Integer.class), 60_000).where(DSL.field(DSL.name("label"), String.class).eq(BASE)).execute();
        P31CheckReplay.lift(ctx, P31CheckReplay.MANIFEST);
        P31CheckReplay.restore(ctx, P31CheckReplay.MANIFEST);   // the CHECKs back, NOT VALID: the re-run registers only while one is
        String answer = ctx.select(DSL.function(DSL.name("nexus", "rdr229_restamp"), SQLDataType.VARCHAR, DSL.val("catalog_document_chunks"))).fetchOne(0, String.class);
        assertThat(answer).as("non-vacuity: the re-run was registered").isEqualTo("registered: " + BASE + "-rerun-1");

        var moves = DSL.table(DSL.name("nexus", "data_moves"));
        var label = DSL.field(DSL.name("label"), String.class);
        var rows = ctx.select(label, DSL.field(DSL.name("template"), String.class), DSL.field(DSL.name("driving_schema"), String.class),
                DSL.field(DSL.name("driving_table"), String.class), DSL.field(DSL.name("chunk_size"), Integer.class), DSL.field(DSL.name("sleep_ms"), Integer.class),
                DSL.field(DSL.name("statement_timeout_ms"), Integer.class), DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class))
            .from(moves).orderBy(label).fetch();
        List<String> changed = new ArrayList<>();
        List<String> gatePath = new ArrayList<>();
        int examined = 0;
        boolean rerun = false;
        int boundedChunkFamilyWithOnComplete = 0;
        for (var r : rows) {
            DataMove m = new DataMove(r.get(DSL.field(DSL.name("label"), String.class)), r.get(DSL.field(DSL.name("template"), String.class)), r.get(DSL.field(DSL.name("driving_schema"), String.class)), r.get(DSL.field(DSL.name("driving_table"), String.class)),
                r.get(DSL.field(DSL.name("chunk_size"), Integer.class)), r.get(DSL.field(DSL.name("sleep_ms"), Integer.class)), r.get(DSL.field(DSL.name("statement_timeout_ms"), Integer.class)), r.get(DSL.field(DSL.name("verification"), String.class)),
                r.get(DSL.field(DSL.name("on_complete"), String.class)), null, null, null, 0, null, null, DataMove.DEFAULT_VERIFY_STATEMENT_TIMEOUT_MS);
            examined++;
            if (m.label().equals(BASE + "-rerun-1")) {
                rerun = true;
                assertThat(m.statementTimeoutMs()).as("the re-run copied the bound").isEqualTo(60_000);
                assertThat(ChunkFamily.touches(m)).isTrue();
                assertThat(m.onComplete()).isNotNull();
            }
            if (ChunkFamily.touches(m) && !m.unbounded() && m.onComplete() != null) {
                boundedChunkFamilyWithOnComplete++;
            }
            int now = VerifyingFinisher.lockTimeoutMs(m);
            if (ChunkFamily.waitsForNameBuilds(m) && !m.unbounded() && m.onComplete() != null) {
                // nexus-hnpy4: a bounded move gate 2 stands on waits for builds, so its wait is held under deadlock_timeout as the drops' is
                assertThat(now).as("%s is held under the waiting ceiling", m.label()).isEqualTo(Math.min(before(m), VerifyingFinisher.WAITING_LOCK_TIMEOUT_CEILING_MS));
                gatePath.add(m.label());
            } else if (now != before(m)) {
                changed.add(m.label() + " " + before(m) + " -> " + now);
            }
        }
        assertThat(rerun).as("non-vacuity: the re-run row was read").isTrue();
        assertThat(examined).as("non-vacuity: the registry rows examined").isGreaterThan(30);
        assertThat(boundedChunkFamilyWithOnComplete).as("non-vacuity: the cap's own population is in the registry (the re-run, at least)").isGreaterThanOrEqualTo(1);
        assertThat(changed).as("no other row of the registry, and no re-run, changes its lock wait").isEmpty();
        assertThat(gatePath).as("non-vacuity: the gate-path rows were read").isNotEmpty();
    }
}
