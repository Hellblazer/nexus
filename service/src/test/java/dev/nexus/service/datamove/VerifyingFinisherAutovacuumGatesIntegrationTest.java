// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.vectors.PciBuilderSession;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;

/**
 * swap-autovacuum, the finisher's two sides, on PostgreSQL with a reader of holders the test controls (the real read is
 * {@link Rdr229SwapMovesAutovacuumIntegrationTest}):
 * <ul>
 *   <li>both places that build a failure from a lock timeout call the read: the bounded {@code on_complete} of the chunks swap and the unbounded one of a
 *       per-leaf validation ({@code validateBeforeClaim}). Removing either call turns a test here red, because the failure then reaches the handler with no
 *       hold and the row carries no autovacuum mark;</li>
 *   <li>an attempt that follows an autovacuum-only failure ends no in-flight index build (halcyon, 2026-12-15), and an attempt that follows a real strike does.</li>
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
        try (InFlightIndexBuild build = InFlightIndexBuild.start(this, "avkeep", BUILDER, "av_keep_idx")) {
            assertThat(sessionsNamed(BUILDER)).as("non-vacuity: the build is running").isEqualTo(1);

            runSwaps(new VerifyingFinisher());

            assertThat(sessionsNamed(BUILDER)).as("the retry ended no build").isEqualTo(1);
            assertThat(completedAt(CHUNKS_SWAP)).as("the build still holds its leaf, so the swap has not completed").isNull();
            assertThat(lastTransient(CHUNKS_SWAP)).as("the builder is a holder that is not autovacuum: a real strike overwrote the mark")
                .doesNotContain(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
        }
        awaitNoSessions(BUILDER);
        assertThat(indexValid("av_keep_idx")).as("the build ran to its end").isTrue();
    }

    @Test
    void anAttemptAfterARealStrike_endsTheRunningBuild() throws Exception {
        seed("gate-end");
        registerSwaps();
        previousFailure(CHUNKS_SWAP, "sqlstate=55P03 lock timeout");
        var build = InFlightIndexBuild.start(this, "avend", BUILDER, "av_end_idx");
        try {
            assertThat(sessionsNamed(BUILDER)).as("non-vacuity: the build is running").isEqualTo(1);

            runSwaps(new VerifyingFinisher());

            awaitNoSessions(BUILDER);
        } finally {
            try {
                build.close();
            } catch (Exception expected) {
                // the build was ended, so its thread raised; that is the point of this test
            }
            PgContainerHelper.clearConcurrentIndexBuildLock(su);
        }
        assertThat(indexValid("av_end_idx")).as("the ended build left no valid index").isFalse();
    }
}
