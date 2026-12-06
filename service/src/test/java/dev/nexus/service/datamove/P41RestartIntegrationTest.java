// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Set;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, Phase D; bob T15), the database half: {@link CompletionCheck#evaluate} reads the drop move's completion and which of the
 * listed P4.1 changesets {@code databasechangelog} does not record as applied (EXECUTED, RERAN, MARK_RAN: a FAILED or SKIPPED row is not applied). The entry
 * it feeds is {@link P41RestartEntryTest}. The restart itself is a Liquibase walk; the test writes the rows that walk writes.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41RestartIntegrationTest {

    private static final String A = "p41-restart-test-a";
    private static final String B = "p41-restart-test-b";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        BootedSchema.migrateAndBoot(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    private CompletionCheck.P41Restart read() {
        return CompletionCheck.evaluate(ctx, CompletionCheck.ReadSet.boot(), CompletionCheck.Gate3Source.NOT_INSTALLED, CompletionCheck.DIRECT, List.of(),
            CompletionCheck.LatchWriter.NONE, P35bChangesets.resource(), () -> Set.of(A, B)).rename().p41();
    }

    private void record(String id, String execType) {
        var log = DSL.table(DSL.name("public", "databasechangelog"));
        ctx.deleteFrom(log).where(DSL.field(DSL.name("id"), String.class).eq(id)).execute();
        ctx.insertInto(log, DSL.field(DSL.name("id"), String.class), DSL.field(DSL.name("author"), String.class), DSL.field(DSL.name("filename"), String.class),
                DSL.field(DSL.name("dateexecuted"), OffsetDateTime.class), DSL.field(DSL.name("orderexecuted"), Integer.class), DSL.field(DSL.name("exectype"), String.class))
            .values(id, "p41-restart-test", "p41-restart-test.xml", OffsetDateTime.now(), 1_000_000 + id.hashCode() % 1000, execType).execute();
    }

    @Test
    void theRestartIsPendingOnlyOnceTheDropMoveHasCompleted_andClearsWhenTheListedChangesetsApply() {
        assertThat(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(P41DropMove.LABEL))).as("non-vacuity: no drop move yet").isZero();
        var before = read();
        assertThat(before.listed()).isEqualTo(2);
        assertThat(before.dropMoveComplete()).isFalse();
        assertThat(before.missing()).as("both unrecorded").containsExactly(A, B);
        assertThat(before.pending()).as("the move has not completed: nothing waits for a restart yet").isFalse();

        // the drop move, registered and complete (the move's own on_complete is Phase C's: the row's text does not matter to this read)
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, P41DropMove.LABEL).set(DATA_MOVES.TEMPLATE, NameKeyDropMove.TEMPLATE)
            .set(DATA_MOVES.DRIVING_SCHEMA, NameKeyDropMove.DRIVING_SCHEMA).set(DATA_MOVES.DRIVING_TABLE, NameKeyDropMove.DRIVING_TABLE)
            .set(DATA_MOVES.CHUNK_SIZE, NameKeyDropMove.CHUNK_SIZE).set(DATA_MOVES.SLEEP_MS, NameKeyDropMove.SLEEP_MS)
            .set(DATA_MOVES.STATEMENT_TIMEOUT_MS, NameKeyDropMove.STATEMENT_TIMEOUT_MS).set(DATA_MOVES.VERIFICATION, NameKeyDropMove.VERIFICATION)
            .set(DATA_MOVES.ON_COMPLETE, "the on_complete text of this row is not read here").set(DATA_MOVES.CHANGESET_ID, P41DropMove.changesetId("9.9.9-restart-test"))
            .set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
        var pending = read();
        assertThat(pending.dropMoveComplete()).isTrue();
        assertThat(pending.pending()).as("complete, and two listed changesets unapplied: one restart").isTrue();
        assertThat(pending.missing()).containsExactly(A, B);

        record(A, "FAILED");
        assertThat(read().missing()).as("a FAILED row is not an applied changeset").containsExactly(A, B);
        record(A, "SKIPPED");
        assertThat(read().missing()).as("nor a SKIPPED one (a CONTINUE precondition that did not hold)").containsExactly(A, B);

        record(A, "EXECUTED");
        assertThat(read().missing()).containsExactly(B);
        record(B, "MARK_RAN");
        var after = read();
        assertThat(after.missing()).as("the restart applied them: nothing is pending").isEmpty();
        assertThat(after.pending()).isFalse();
        assertThat(after.listed()).as("the list is still the list").isEqualTo(2);
    }

    @Test
    void anEmptyList_isNeverPending() {
        var p41 = CompletionCheck.evaluate(ctx, CompletionCheck.ReadSet.boot(), CompletionCheck.Gate3Source.NOT_INSTALLED, CompletionCheck.DIRECT, List.of(),
            CompletionCheck.LatchWriter.NONE, P35bChangesets.resource(), Set::of).rename().p41();

        assertThat(p41.listed()).isZero();
        assertThat(p41.pending()).isFalse();
    }
}
