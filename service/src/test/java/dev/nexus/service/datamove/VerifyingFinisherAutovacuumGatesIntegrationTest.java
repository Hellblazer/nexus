// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.vectors.PciBuilderSession;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

/**
 * swap-autovacuum, the finisher's two sides, on PostgreSQL with a reader of holders the test controls (the real read is
 * {@link Rdr229SwapMovesAutovacuumIntegrationTest}):
 * <ul>
 *   <li>both places that build a failure from a lock timeout call the read: the bounded {@code on_complete} of the chunks swap and the unbounded one of a
 *       per-leaf validation ({@code validateBeforeClaim}). Removing either call turns a test here red, because the failure then reaches the handler with no
 *       hold and the row carries no autovacuum mark;</li>
 *   <li>an attempt that follows an autovacuum-only failure ends no in-flight index build (halcyon, 2026-12-15), and since nexus-hnpy4 neither does an
 *       attempt that follows a real strike: the chunks swap is a move gate 2 stands on, so it waits for the build ({@link BuildWait}) and ends none.</li>
 * </ul>
 */
class VerifyingFinisherAutovacuumGatesIntegrationTest extends Rdr229SwapMovesFixtures {

    private static final AutovacuumBlockers.Holder AUTOVACUUM = new AutovacuumBlockers.Holder(4242, AutovacuumBlockers.BACKEND_TYPE, null, "chunks_bge_000", false);
    private static final String BUILDER = PciBuilderSession.APPLICATION_NAME_PREFIX + "av-gate";
    private static final Field<String> LAST = DSL.field(DSL.name("last_transient"), String.class);

    private Connection client;

    @AfterEach
    void release() throws Exception {
        if (client != null) {
            client.rollback();
            client.close();
            client = null;
        }
        releaseWhatTheTestParked();
    }

    private interface Body {
        void run() throws Exception;
    }

    /** The messages of the engine's {@code event=data_move_} lines that {@code body} logged, in order. */
    private static List<String> events(Body body) throws Exception {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.run();
            return new ArrayList<>(logs.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=data_move_")).toList());
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    private String lastTransient(String label) {
        return ctx().select(LAST).from(table("nexus", "data_moves")).where(LABEL.eq(label)).fetchOne(LAST);
    }

    private VerifyingFinisher readingAutovacuum() {
        var finisher = new VerifyingFinisher();
        finisher.holdersReader = c -> List.of(AUTOVACUUM);
        return finisher;
    }

    // ── the two call sites ───────────────────────────────────────────────────────────────────────────────────

    @Test
    void theBoundedOnCompleteOfTheSwap_readsTheHoldersOfItsLockTimeout() throws Exception {
        seed("gate-swap");
        registerSwaps();
        client = pg.createConnection("");
        client.setAutoCommit(false);
        lock(client, chunkLeaves().get(0), PgContainerHelper.LockMode.SHARE_UPDATE_EXCLUSIVE);

        runSwaps(readingAutovacuum());

        assertThat(lastTransient(CHUNKS_SWAP)).as("the failure carried the hold: the row says autovacuum").contains(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
    }

    @Test
    void theUnboundedOnCompleteOfALeafValidation_readsTheHoldersOfItsLockTimeout() throws Exception {
        seed("gate-leaf");
        registerSwaps();
        runSwaps(new VerifyingFinisher());
        String leaf = chunkLeaves().get(0);
        String label = Rdr229ChunksFk.LEAF_LABEL_PREFIX + leaf;
        pause("rdr229-%");
        resume(label);
        var w = productionWorker(readingAutovacuum());   // before the lock: building one re-runs the migration, whose ALTERs would wait on it
        client = pg.createConnection("");
        client.setAutoCommit(false);
        lock(client, leaf, PgContainerHelper.LockMode.SHARE_UPDATE_EXCLUSIVE);

        w.runCycle();

        assertThat(DataMoveRegistry.reload(ctx(), label).orElseThrow().unbounded()).as("non-vacuity: this is the move with no statement bound").isTrue();
        assertThat(lastTransient(label)).as("the validation's 5 s lock wait timed out and the failure carried the hold").contains(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
    }

    @Test
    void aLockTimeoutOfTheRegistryRow_isNotReadForAutovacuum_whateverHoldsALeaf() throws Exception {
        seed("gate-registry");
        registerSwaps();
        client = pg.createConnection("");
        client.setAutoCommit(false);
        // an open transaction that updated the move's registry row: the completion's own UPDATE of that row waits on it, and times out before on_complete runs
        DSL.using(client, org.jooq.SQLDialect.POSTGRES).update(table("nexus", "data_moves")).set(DSL.field(DSL.name("sleep_ms"), Integer.class),
            DSL.field(DSL.name("sleep_ms"), Integer.class)).where(LABEL.eq(CHUNKS_SWAP)).execute();
        var reads = new java.util.concurrent.atomic.AtomicInteger();
        var finisher = new VerifyingFinisher();
        finisher.holdersReader = c -> {
            reads.incrementAndGet();
            return List.of(AUTOVACUUM);   // an autovacuum holds a leaf, as far as the reader says
        };

        List<String> events = events(() -> runSwaps(finisher));

        assertThat(events).as("the registry row's lock timeout really happened: a counted failure with sqlstate 55P03 reached the handler")
            .anyMatch(e -> e.contains("event=data_move_blocked ") && e.contains("label=\"" + CHUNKS_SWAP + "\"") && e.contains("sqlstate=55P03"));
        assertThat(events).as("and no autovacuum event for it").noneMatch(e -> e.contains("data_move_blocked_by_autovacuum"));
        assertThat(reads).as("the read ran only for a timeout of the move's own on_complete: this one is not").hasValue(0);
        // the open transaction holds the row, so the failure's own record waits on it too and may not be written: the read count is the assertion
        assertThat(String.valueOf(lastTransient(CHUNKS_SWAP))).as("never marked as autovacuum's").doesNotContain(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
    }

    @Test
    void theProbeRunsInATransactionOfItsOwn_readOnly_underItsOwnBounds() {
        var seen = AutovacuumBlockers.inProbe(ctx(), tx -> List.of(
            tx.select(DSL.function("current_setting", String.class, DSL.val("transaction_read_only"))).fetchOne(0, String.class),
            tx.select(DSL.function("current_setting", String.class, DSL.val("statement_timeout"))).fetchOne(0, String.class),
            tx.select(DSL.function("current_setting", String.class, DSL.val("lock_timeout"))).fetchOne(0, String.class)));

        // PostgreSQL prints a whole number of seconds as "3s"
        assertThat(seen).containsExactly("on", AutovacuumBlockers.READ_STATEMENT_TIMEOUT_MS / 1000 + "s", AutovacuumBlockers.READ_LOCK_TIMEOUT_MS / 1000 + "s");
        assertThat(ctx().select(DSL.function("current_setting", String.class, DSL.val("transaction_read_only"))).fetchOne(0, String.class))
            .as("and the setting ended with the probe's transaction").isEqualTo("off");
    }

    @Test
    void aTimeoutWithNoHolderRead_isRecordedAsAnOrdinaryTransient() throws Exception {
        seed("gate-none");
        registerSwaps();
        client = pg.createConnection("");
        client.setAutoCommit(false);
        lock(client, chunkLeaves().get(0), PgContainerHelper.LockMode.SHARE_UPDATE_EXCLUSIVE);
        var finisher = new VerifyingFinisher();
        finisher.holdersReader = c -> List.of();   // nobody found

        runSwaps(finisher);

        assertThat(lastTransient(CHUNKS_SWAP)).isNotNull().doesNotContain(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
    }

    // ── an attempt after an autovacuum-only failure ends no build ────────────────────────────────────────────

    /** The row as a failed attempt two hours ago left it: {@code text} is what the handler recorded. */
    private void previousFailure(String label, String text) {
        assertThat(MoveFailureRecords.recordTransient(ctx(), label, Instant.now().minus(Duration.ofHours(2)), text)).isPresent();
        ctx().update(table("nexus", "data_moves")).set(DSL.field(DSL.name("last_transient_at"), OffsetDateTime.class), OffsetDateTime.now(ZoneOffset.UTC).minusHours(2))
            .where(LABEL.eq(label)).execute();
    }

    private boolean indexValid(String index) {
        var i = DSL.table(DSL.name("pg_catalog", "pg_index")).as("i");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        Field<Boolean> valid = DSL.field(DSL.name("i", "indisvalid"), Boolean.class);
        return Boolean.TRUE.equals(ctx().select(valid).from(i).join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(index)).fetchOne(valid));
    }

    @Test
    void anAttemptAfterAnAutovacuumOnlyFailure_leavesARunningBuildAlone_andTheBuildEndsValid() throws Exception {
        seed("gate-keep");
        registerSwaps();
        previousFailure(CHUNKS_SWAP, "sqlstate=55P03 lock timeout" + MoveRetryPolicy.AUTOVACUUM_MARK);
        tenantsUsed.add("avkeep");   // the build mints this tenant's leaf; removeScenario drops it
        try (InFlightIndexBuild build = InFlightIndexBuild.start(this, "avkeep", BUILDER, "av_keep_idx")) {
            assertThat(sessionsNamed(BUILDER)).as("non-vacuity: the build is running").isEqualTo(1);

            runSwaps(new VerifyingFinisher());

            assertThat(sessionsNamed(BUILDER)).as("the retry ended no build").isEqualTo(1);
            assertThat(completedAt(CHUNKS_SWAP)).as("the build still holds its leaf, so the swap has not completed").isNull();
            // nexus-hnpy4: the swap saw the build before it asked for its locks and deferred; a deferral records no failure, so the earlier mark stays
            assertThat(lastTransient(CHUNKS_SWAP)).as("a deferral, not a strike: the row keeps the earlier record")
                .contains(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
        }
        awaitNoSessions(BUILDER);
        assertThat(indexValid("av_keep_idx")).as("the build ran to its end").isTrue();
    }

    /**
     * nexus-hnpy4: before, the attempt after a real strike ended the build (the swap ended builds on every attempt but one after an autovacuum-only
     * failure), and the reconciler built that collection's name index again with gate 2 still shut. The swap now waits for the build and ends none.
     */
    @Test
    void anAttemptAfterARealStrike_waitsForTheRunningBuild_andTheBuildEndsValid() throws Exception {
        seed("gate-end");
        registerSwaps();
        previousFailure(CHUNKS_SWAP, "sqlstate=55P03 lock timeout");
        tenantsUsed.add("avend");   // the build mints this tenant's leaf; removeScenario drops it
        try (InFlightIndexBuild build = InFlightIndexBuild.start(this, "avend", BUILDER, "av_end_idx")) {
            assertThat(sessionsNamed(BUILDER)).as("non-vacuity: the build is running").isEqualTo(1);

            runSwaps(new VerifyingFinisher());

            assertThat(sessionsNamed(BUILDER)).as("the attempt after a real strike ended no build").isEqualTo(1);
            assertThat(completedAt(CHUNKS_SWAP)).as("it waits for the build, so the swap has not completed").isNull();
            assertThat(lastTransient(CHUNKS_SWAP)).as("a deferral, not a strike: the row keeps the earlier record").isEqualTo("sqlstate=55P03 lock timeout");
        }
        awaitNoSessions(BUILDER);
        assertThat(indexValid("av_end_idx")).as("the build ran to its end").isTrue();
    }
}
