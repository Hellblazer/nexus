// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.AutovacuumBlockers.Holder;
import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.SQLException;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Function;

/**
 * swap-autovacuum: when the holders of a lock an {@code on_complete} timed out behind are ordinary autovacuum workers alone, and in every other case,
 * which the failure handler then counts as before.
 */
class AutovacuumBlockersTest {

    private static final String LEAF = "chunks_bge_000";

    private static Holder autovacuum(int pid, String relation, String query, boolean aged) {
        return new Holder(pid, AutovacuumBlockers.BACKEND_TYPE, query, relation, aged);
    }

    private static Holder client(int pid, String relation) {
        return new Holder(pid, "client backend", "ALTER TABLE nexus.chunks ...", relation, false);
    }

    @Test
    void anAutovacuumWorkerAlone_isAutovacuumOnly_andNamesItsPidAndRelation() {
        var hold = AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(4242, LEAF, "autovacuum: VACUUM nexus." + LEAF, false)));

        assertThat(hold).isNotNull();
        assertThat(hold.pids()).isEqualTo("4242");
        assertThat(hold.relations()).isEqualTo(LEAF);
    }

    @Test
    void severalAutovacuumWorkersAndRelations_areListedByPid_withoutRepeats() {
        var hold = AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(77, LEAF, null, false),
            autovacuum(77, LEAF + "_pkey", null, false),
            autovacuum(12, "chunks_bge_001", null, false)));

        assertThat(hold).isNotNull();
        assertThat(hold.pids()).isEqualTo("12,77");
        assertThat(hold.relations()).contains(LEAF, LEAF + "_pkey", "chunks_bge_001");
    }

    @Test
    void anAutovacuumWorkerAndAnotherBackend_isCounted() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, false), client(2, LEAF)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(client(2, LEAF), autovacuum(1, LEAF, null, false)))).isNull();
    }

    @Test
    void anotherBackendAlone_isCounted() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(client(2, LEAF)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(new Holder(3, null, null, LEAF, false)))).as("no backend type seen").isNull();
    }

    @Test
    void aVacuumThatPreventsWraparound_isCounted_whetherItsQuerySaysSoOrTheCatalogDoes() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(1, LEAF, "autovacuum: VACUUM nexus." + LEAF + " (to prevent wraparound)", false))))
            .as("the query says so").isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, "<insufficient privilege>", true))))
            .as("the query is hidden from this role, the table's age is past autovacuum_freeze_max_age").isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, true)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(1, LEAF, null, false), autovacuum(2, "chunks_bge_001", "autovacuum: VACUUM x (to prevent wraparound)", false))))
            .as("one of two is a wraparound vacuum").isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(1, LEAF + "_pkey", null, false), autovacuum(1, LEAF, null, true))))
            .as("one aged row of a pid decides for the pid").isNull();
    }

    @Test
    void aHiddenQueryOfAYoungTable_isAnOrdinaryAutovacuum() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, "<insufficient privilege>", false)))).isNotNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, false)))).isNotNull();
    }

    @Test
    void noHolder_isCounted_theAutovacuumEndedBeforeTheRead() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of())).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(null)).isNull();
    }

    @Test
    void aHolderWithNoActivityRow_hasNoBackendType_andCounts() {
        // a prepared transaction has no pid, and a backend can take its lock after the activity snapshot: the LEFT JOIN keeps the row
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, false), new Holder(null, null, null, LEAF, false)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(new Holder(null, null, null, LEAF, false)))).isNull();
    }

    // -- which moves are read --

    private static DataMove move(String label) {
        return new DataMove(label, "stamp-template", "nexus", "chunks", 50, 0, 700, "select 1", "select 1", null, null, null, 0, null, null, 60_000);
    }

    private static DataMove moveOn(String label, String schema, String table) {
        return new DataMove(label, "stamp-template", schema, table, 50, 0, 700, "select 1", "select 1", null, null, null, 0, null, null, 60_000);
    }

    @Test
    void theChunkMovesAreLockTargets_andTheOthersAreNot() {
        assertThat(AutovacuumBlockers.lockTarget(move(LeafIndexPass.swapLabel("chunks")))).isTrue();
        assertThat(AutovacuumBlockers.lockTarget(move(Rdr229ChunksFk.ADOPT_LABEL))).isTrue();
        assertThat(AutovacuumBlockers.lockTarget(move(Rdr229ChunksFk.LEAF_LABEL_PREFIX + "chunks_bge_000"))).isTrue();
        assertThat(AutovacuumBlockers.lockTarget(move(NameKeyDropMove.LABEL))).as("the name-key drop: ACCESS EXCLUSIVE on the chunks tree").isTrue();
        assertThat(AutovacuumBlockers.lockTarget(move(P41DropMove.LABEL))).as("P4.1's drop: the same lock").isTrue();
        assertThat(AutovacuumBlockers.lockTarget(moveOn("rdr229-p41-idnn-topic_assignments", "nexus", "topic_assignments"))).isFalse();
        assertThat(AutovacuumBlockers.lockTarget(move(LeafIndexPass.swapLabel("topic_assignments")))).isFalse();
    }

    @Test
    void onlyTheDropMovesReadMoreThanTheChunkTree() {
        for (String label : List.of(LeafIndexPass.swapLabel("chunks"), Rdr229ChunksFk.ADOPT_LABEL, Rdr229ChunksFk.LEAF_LABEL_PREFIX + "chunks_bge_000")) {
            assertThat(AutovacuumBlockers.exclusiveRelations(move(label))).as("%s counts no reader and no other table", label).isEmpty();
        }
        assertThat(AutovacuumBlockers.exclusiveRelations(move(NameKeyDropMove.LABEL))).contains("catalog_collections", "topic_assignments");
        assertThat(AutovacuumBlockers.exclusiveRelations(move(P41DropMove.LABEL))).contains("catalog_document_chunks", "live_chunks")
            .doesNotContain("catalog_collections");
    }

    private static final DSLContext NO_SERVER = DSL.using(SQLDialect.POSTGRES);
    private static final Holder AUTOVACUUM = autovacuum(4242, LEAF, null, false);

    @Test
    void aMoveThatIsNotALockTarget_isNeverRead_whateverAutovacuumHolds() {
        var reads = new AtomicInteger();
        Function<DSLContext, List<Holder>> reader = c -> {
            reads.incrementAndGet();
            return List.of(AUTOVACUUM);
        };
        assertThat(AutovacuumBlockers.read(NO_SERVER, moveOn("rdr229-p41-idnn-topic_assignments", "nexus", "topic_assignments"), reader))
            .as("an autovacuum holds a chunks leaf, but this move did not wait on it").isNull();
        assertThat(reads).hasValue(0);
        assertThat(AutovacuumBlockers.read(NO_SERVER, move(LeafIndexPass.swapLabel("chunks")), reader)).isNotNull();
        assertThat(reads).hasValue(1);
    }

    @Test
    void aReadThatRaisesAnythingIsCounted_neverPropagated() {
        var move = move(LeafIndexPass.swapLabel("chunks"));
        assertThat(AutovacuumBlockers.read(NO_SERVER, move, c -> {
            throw new DataAccessException("canceling statement due to statement timeout", new SQLException("x", "57014"));
        })).as("the read's own bound").isNull();
        assertThat(AutovacuumBlockers.read(NO_SERVER, move, c -> {
            throw new IllegalStateException("a connection that closed");
        })).as("anything else").isNull();
    }

    // -- the finisher's gates --

    private static SQLException lockTimeout(String message) {
        return new SQLException(message, "55P03");
    }

    @Test
    void theFinisherReadsOnlyAfterALockTimeoutTheServerRaised() {
        var finisher = new VerifyingFinisher();
        var reads = new AtomicInteger();
        finisher.holdersReader = c -> {
            reads.incrementAndGet();
            return List.of(AUTOVACUUM);
        };
        var move = move(LeafIndexPass.swapLabel("chunks"));

        assertThat(finisher.autovacuumHolders(NO_SERVER, move, lockTimeout("canceling statement due to lock timeout"), System.nanoTime())).isNotNull();
        assertThat(reads).hasValue(1);

        assertThat(finisher.autovacuumHolders(NO_SERVER, move,
            lockTimeout("on_complete of m" + MoveRetryPolicy.MOVE_REFUSAL_MARKER + "a precondition the move's own text raised"), System.nanoTime())).as("the refusal marker").isNull();
        assertThat(finisher.autovacuumHolders(NO_SERVER, move, new SQLException("canceling statement due to statement timeout", "57014"), System.nanoTime()))
            .as("a statement timeout").isNull();
        assertThat(finisher.autovacuumHolders(NO_SERVER, move, new SQLException("deadlock detected", "40P01"), System.nanoTime())).isNull();
        assertThat(finisher.autovacuumHolders(NO_SERVER, move, null, System.nanoTime())).as("no SQL error").isNull();
        assertThat(finisher.autovacuumHolders(NO_SERVER, moveOn("some-other-move", "nexus", "topic_assignments"),
            lockTimeout("canceling statement due to lock timeout"), System.nanoTime())).as("a move that is not a lock target").isNull();
        assertThat(reads).as("none of the refused ones read").hasValue(1);
    }
}
