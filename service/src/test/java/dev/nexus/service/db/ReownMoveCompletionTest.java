// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Clock;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.concurrent.atomic.AtomicReference;

/**
 * 8.7.1: the source of {@code GET /v1/status}'s {@code reown_move_completed_at}. The re-own move ({@code rdr229-reown-repo-stems-from-curator}) is a
 * row of {@code nexus.data_moves}, which only the admin connection reads; the supplier answers its {@code completed_at} as an ISO-8601 UTC instant,
 * or null while the move is open, failed, absent or the read could not run, and a caller reads null as "cannot tell".
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ReownMoveCompletionTest {

    private static final String LABEL = "rdr229-reown-repo-stems-from-curator";

    private PostgreSQLContainer<?> pg;
    private AdminConnection admin;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        admin = new AdminConnection(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword());
    }

    @AfterAll
    void stop() {
        // the container is the shared cluster of PgContainerHelper: not stopped here
    }

    private void setMove(OffsetDateTime completedAt, boolean failed) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            ctx.insertInto(DATA_MOVES)
                .set(DATA_MOVES.LABEL, LABEL).set(DATA_MOVES.TEMPLATE, "the template text of a move")
                .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "catalog_collections")
                .set(DATA_MOVES.CHUNK_SIZE, 100).set(DATA_MOVES.SLEEP_MS, 0).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 60000)
                .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "test-fixture")
                .onConflict(DATA_MOVES.LABEL).doNothing().execute();
            ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, failed ? null : completedAt)
                .set(DATA_MOVES.FAILED_AT, failed ? OffsetDateTime.now() : null)
                .set(DATA_MOVES.FAILURE, failed ? "boom" : null)
                .where(DATA_MOVES.LABEL.eq(LABEL)).execute();
        }
    }

    private void deleteMove() throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(LABEL)).execute();
        }
    }

    @Test
    void aCompletedMoveAnswersItsCompletionAsAnIsoInstantInUtc() throws Exception {
        setMove(OffsetDateTime.of(2026, 12, 8, 2, 0, 5, 0, ZoneOffset.ofHours(-8)), false);
        assertThat(ReownMoveCompletion.completedAt(admin)).isEqualTo("2026-12-08T10:00:05Z");
    }

    @Test
    void anOpenFailedOrAbsentMoveAnswersNull() throws Exception {
        setMove(null, false);
        assertThat(ReownMoveCompletion.completedAt(admin)).as("open").isNull();
        setMove(null, true);
        assertThat(ReownMoveCompletion.completedAt(admin)).as("failed").isNull();
        deleteMove();
        assertThat(ReownMoveCompletion.completedAt(admin)).as("no row").isNull();
    }

    @Test
    void aReadThatCouldNotRunAnswersNullAndDoesNotThrow() {
        var unreachable = new AdminConnection("jdbc:postgresql://127.0.0.1:1/none?connectTimeout=2", "nobody", "nothing");
        assertThat(ReownMoveCompletion.completedAt(unreachable)).isNull();
    }

    /** The route is polled: one admin read per {@link ReownMoveCompletion#TTL_MILLIS}, whatever the answer. */
    @Test
    void theSupplierReadsOncePerTtl() throws Exception {
        var now = new AtomicReference<>(Instant.parse("2026-12-08T12:00:00Z"));
        Clock clock = new Clock() {
            @Override public java.time.ZoneId getZone() { return ZoneOffset.UTC; }
            @Override public Clock withZone(java.time.ZoneId zone) { return this; }
            @Override public Instant instant() { return now.get(); }
        };
        setMove(OffsetDateTime.parse("2026-12-08T10:00:00Z"), false);
        var supplier = ReownMoveCompletion.statusSupplier(admin, clock);
        assertThat(supplier.get()).isEqualTo("2026-12-08T10:00:00Z");

        setMove(OffsetDateTime.parse("2026-12-08T11:00:00Z"), false);
        now.set(now.get().plusMillis(ReownMoveCompletion.TTL_MILLIS - 1));
        assertThat(supplier.get()).as("inside the TTL: the kept answer").isEqualTo("2026-12-08T10:00:00Z");
        now.set(now.get().plusMillis(2));
        assertThat(supplier.get()).as("past the TTL: read again").isEqualTo("2026-12-08T11:00:00Z");

        var unreachable = ReownMoveCompletion.statusSupplier(
            new AdminConnection("jdbc:postgresql://127.0.0.1:1/none?connectTimeout=2", "nobody", "nothing"), clock);
        assertThat(unreachable.get()).isNull();
    }
}
