// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.Set;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34): the boot readiness read ({@link BootReadiness#readAtBoot}) against a real PostgreSQL walked by the product changelog, so
 * every P3.5b changeset is in {@code databasechangelog} as a real install has it. The same answers the completion check's first sample would read, from
 * the two small reads alone: the name-key drop move's {@code completed_at} and the changesets (ids this database records as applied stand in for the P3.5b list). Drop move complete and those applied: NONE. Drop move open
 * or absent: {@code name_key_drop_move}. A table that cannot be read, or a lock that holds it past the bound, or no latch: UNKNOWN, never NONE, never an
 * exception, never a second attempt.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class BootReadinessIntegrationTest {

    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Gate3Latch LATCHED = Gate3Latch.of(true, false);

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private AdminConnection admin;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        admin = new AdminConnection(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword());
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void emptyRegistry() {
        ctx.deleteFrom(MOVES).execute();
    }

    private static Field<String> text(String name) {
        return DSL.field(DSL.name(name), String.class);
    }

    /**
     * The P3.5b list the engine carries names changesets a walk leaves for the restart to apply, so a freshly walked database answers P35B_RESTART for it; a
     * restarted one has them applied. These read the same table the same way over ids this database does record as applied.
     */
    private Set<String> applied() {
        var id = text("id");
        var log = DSL.table(DSL.name("public", "databasechangelog"));
        Set<String> ids = new java.util.TreeSet<>(ctx.select(id).from(log).where(text("exectype").eq("EXECUTED")).limit(3).fetch(id));
        assertThat(ids).as("non-vacuity: the walk recorded changesets as applied").hasSize(3);
        return ids;
    }

    private BootReadiness read(Gate3Latch latch) {
        return BootReadiness.readAtBoot(admin, latch, this::applied, Set::of);
    }

    private void registerDropMove(boolean completed) {
        ctx.insertInto(MOVES)
            .set(text("label"), NameKeyDropMove.LABEL).set(text("template"), "t")
            .set(text("driving_schema"), "nexus").set(text("driving_table"), "catalog_collections")
            .set(DSL.field(DSL.name("chunk_size"), Integer.class), 100)
            .set(DSL.field(DSL.name("sleep_ms"), Integer.class), 0)
            .set(DSL.field(DSL.name("statement_timeout_ms"), Integer.class), 60_000)
            .set(text("verification"), "v").set(text("changeset_id"), "test")
            .execute();
        if (completed) {
            ctx.update(MOVES).set(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE), OffsetDateTime.now())
                .where(text("label").eq(NameKeyDropMove.LABEL)).execute();
        }
    }

    @Test
    void theDropMoveCompleteAndEveryP35bChangesetApplied_readsNone_onALatchedInstall() {
        registerDropMove(true);

        var read = read(LATCHED);

        assertThat(read.missing()).isEqualTo(RenameReadiness.Missing.NONE);
        assertThat(read.ready()).isTrue();
    }

    @Test
    void theDropMoveOpenOrAbsent_readsNameKeyDropMove_notNone() {
        registerDropMove(false);
        assertThat(read(LATCHED).missing()).as("open").isEqualTo(RenameReadiness.Missing.NAME_KEY_DROP_MOVE);

        ctx.deleteFrom(MOVES).execute();
        assertThat(read(LATCHED).missing()).as("no row at all").isEqualTo(RenameReadiness.Missing.NAME_KEY_DROP_MOVE);
    }

    /** The readiness of the sample's own code path: a changeset the list names and databasechangelog does not record is P35B_RESTART, not NONE. */
    @Test
    void aListedChangesetThatHasNotApplied_readsP35bRestart() {
        registerDropMove(true);

        var missing = CompletionCheck.readReadiness(ctx, () -> Set.of("not-an-applied-changeset"), Set::of, true);

        assertThat(missing).isEqualTo(RenameReadiness.Missing.P35B_RESTART);
    }

    @Test
    void withoutTheLatchTheReadIsSkipped_evenWhereTheDatabaseWouldAnswerNone() {
        registerDropMove(true);

        assertThat(read(Gate3Latch.of(false, false))).as("not latched: nothing to seed").isSameAs(BootReadiness.UNKNOWN);
        assertThat(read(LATCHED).ready()).as("non-vacuity: the same database, latched, reads ready").isTrue();
    }

    @Test
    void aTableThatCannotBeRead_isUnknown_neverNone_neverAnException() {
        registerDropMove(true);
        ctx.alterTable(MOVES).renameTo(DSL.name("data_moves_away")).execute();
        try {
            assertThat(read(LATCHED)).isSameAs(BootReadiness.UNKNOWN);
        } finally {
            ctx.alterTable(DSL.table(DSL.name("nexus", "data_moves_away"))).renameTo(DSL.name("data_moves")).execute();
        }
        assertThat(read(LATCHED).ready()).as("non-vacuity: restored, it reads again").isTrue();
    }

    @Test
    void aServerThatCannotBeReached_isUnknown_withoutAnException() {
        var unreachable = new AdminConnection("jdbc:postgresql://127.0.0.1:1/none", "u", "p");

        assertThat(BootReadiness.readAtBoot(unreachable, LATCHED, Set::of, Set::of)).isSameAs(BootReadiness.UNKNOWN);
    }

    /** A lock that holds the table (a migration, a VACUUM FULL) costs the boot at most the statement bound, once, and answers unknown. */
    @Test
    @Timeout(60)
    void aHeldLockEndsTheOneAttemptAtTheBound_andAnswersUnknown() throws Exception {
        registerDropMove(true);
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            try {
                DSL.using(holder, SQLDialect.POSTGRES).alterTable(MOVES).add(DSL.field(DSL.name("probe_col"), SQLDataType.INTEGER)).execute();   // ACCESS EXCLUSIVE until the rollback
                long started = System.nanoTime();

                var read = read(LATCHED);

                Duration took = Duration.ofNanos(System.nanoTime() - started);

                assertThat(read).isSameAs(BootReadiness.UNKNOWN);
                assertThat(took).as("the lock really blocked the read until the 2 s bound ended it").isGreaterThan(Duration.ofMillis(1500));
                assertThat(took).as("ended at the 2 s bound, not at the 10 s socket bound (without lock_timeout and statement_timeout it would wait for that) and not after a retry")
                    .isLessThan(Duration.ofSeconds(8));
            } finally {
                holder.rollback();
            }
        }
        assertThat(read(LATCHED).ready()).as("released, it reads again").isTrue();
    }

    /** The boot read must not write (it adds no WAL and takes no lock a migration holds): the session is read-only at the server and bounded. */
    @Test
    void theBootReadSessionIsReadOnlyAndBounded_aWriteOnItIsRefused() {
        registerDropMove(false);
        try (var s = BootReadiness.openSession(admin)) {
            org.assertj.core.api.Assertions.assertThatThrownBy(() -> s.ctx().update(MOVES)
                    .set(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE), OffsetDateTime.now()).execute())
                .as("a write on the boot read's session").hasMessageContaining("read-only");
            assertThat(s.ctx().select(DSL.function("current_setting", String.class, DSL.val("lock_timeout"))).fetchOne(0, String.class)).isEqualTo("2s");
            assertThat(s.ctx().select(DSL.function("current_setting", String.class, DSL.val("statement_timeout"))).fetchOne(0, String.class)).isEqualTo("2s");
        }
        assertThat(ctx.fetchCount(MOVES, DSL.field(DSL.name("completed_at")).isNotNull())).as("and nothing was written").isZero();
    }

    /** readAtBoot reads on the session openSession builds (read-only, bounded): one opened per latched read, none when it is skipped. */
    @Test
    void theProductionReadOpensItsSessionThroughOpenSession() {
        registerDropMove(true);
        var opened = new java.util.ArrayList<String>();
        BootReadiness.openedForTests = s -> opened.add(s.ctx().select(DSL.function("current_setting", String.class, DSL.val("default_transaction_read_only")))
            .fetchOne(0, String.class));
        try {
            assertThat(read(LATCHED).ready()).as("non-vacuity: the read answered").isTrue();
            assertThat(opened).as("exactly one session, and it was read-only when handed over").containsExactly("on");
            read(Gate3Latch.of(false, false));
            assertThat(opened).as("an unlatched install opens none").hasSize(1);
        } finally {
            BootReadiness.openedForTests = null;
        }
    }

    /**
     * The boot read and the first sample are one rule on one database: readReadiness answers what evaluate(...).readinessMissing answers, in every state a
     * fixture can reach (drop move absent, open, complete; changesets applied, not applied; the id readers present or not).
     */
    @Test
    void theBootReadAgreesWithTheCompletionChecksReadiness_onTheSameDatabase() {
        var seen = new java.util.TreeSet<RenameReadiness.Missing>();
        for (boolean dropMove : new boolean[] {false, true}) {
            ctx.deleteFrom(MOVES).execute();
            if (dropMove) {
                registerDropMove(true);
            }
            for (var list : java.util.List.<java.util.function.Supplier<Set<String>>>of(this::applied, () -> Set.of("not-an-applied-changeset"), Set::of)) {
                for (boolean readers : new boolean[] {true, false}) {
                    var fromSample = CompletionCheck.evaluate(ctx, new CompletionCheck.ReadSet(java.util.List.of(), java.util.List.of()),
                        CompletionCheck.Gate3Source.NOT_INSTALLED, CompletionCheck.DIRECT, java.util.List.of(), CompletionCheck.LatchWriter.NONE, list, Set::of)
                        .readinessMissing(readers);
                    var fromBootRead = CompletionCheck.readReadiness(ctx, list, Set::of, readers);
                    assertThat(fromBootRead).as("dropMove=%s readers=%s", dropMove, readers).isEqualTo(fromSample);
                    seen.add(fromBootRead);
                }
            }
        }
        assertThat(seen).as("non-vacuity: the states reached cover every answer but unreadable and the empty list")
            .contains(RenameReadiness.Missing.NONE, RenameReadiness.Missing.NAME_KEY_DROP_MOVE, RenameReadiness.Missing.P35B_RESTART,
                RenameReadiness.Missing.P35B_LIST_MISSING, RenameReadiness.Missing.P35C_READERS_ABSENT);
    }
}
