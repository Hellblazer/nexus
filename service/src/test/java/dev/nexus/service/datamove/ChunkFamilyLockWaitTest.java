// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, bead comment M12): the {@code lock_timeout} of {@code on_complete} stays under PostgreSQL's 1 s {@code deadlock_timeout}
 * for every bounded chunk-family move that has an {@code on_complete}, not only the moves that wait for index builds, except the stamp and id-twin validation
 * moves (re-runs included). Unbounded moves keep their 5 s wait (Sam, T2 {@code nexus/sam-ruling-validate-bounds-lock-wait-only-2026-11-23}), and a move with no
 * {@code on_complete} runs no DDL. No database: the value is what the finisher sets ({@link VerifyingFinisher#lockTimeoutMs(DataMove)}); the registry as a whole is
 * {@link ChunkFamilyLockWaitRegistryIntegrationTest}.
 */
class ChunkFamilyLockWaitTest {

    private static final String CHUNK_DDL = "ALTER TABLE nexus.topic_assignments VALIDATE CONSTRAINT topic_assignments_chunk_fk";
    private static final String OTHER_DDL = "ALTER TABLE nexus.topics VALIDATE CONSTRAINT topics_collection_id_fk";

    private static DataMove move(String label, String table, int statementMs, String onComplete) {
        return new DataMove(label, "select 1", "nexus", table, 1000, 1000, statementMs, "select 1 where false", onComplete, null, null, null, 0, null, null,
            DataMove.DEFAULT_VERIFY_STATEMENT_TIMEOUT_MS);
    }

    @Test
    void aBoundedChunkFamilyMoveWithAnOnComplete_atStatement4000_runsWith900_notWithHalfTheBound() {
        DataMove m = move("some-sql-only-chunk-move", "topic_assignments", 4_000, CHUNK_DDL);
        assertThat(ChunkFamily.touches(m)).as("non-vacuity: chunk-family").isTrue();
        assertThat(ChunkFamily.waitsForIndexBuilds(m)).as("non-vacuity: not a move that waits for builds").isFalse();
        assertThat(m.unbounded()).isFalse();
        assertThat(VerifyingFinisher.lockTimeoutMs(m.statementTimeoutMs())).as("non-vacuity: half the bound is past deadlock_timeout").isEqualTo(2_000);
        assertThat(VerifyingFinisher.lockTimeoutMs(m)).isEqualTo(VerifyingFinisher.WAITING_LOCK_TIMEOUT_CEILING_MS).isEqualTo(900)
            .isLessThan(VerifyingFinisher.DEADLOCK_TIMEOUT_MS);
        assertThat(VerifyingFinisher.lockTimeoutMs(move("some-sql-only-chunk-move", "topic_assignments", 60_000, CHUNK_DDL))).as("a wider bound too").isEqualTo(900);
    }

    @Test
    void aBoundedChunkFamilyMoveWhoseHalfBoundIsAlreadyUnder900_keepsIt() {
        assertThat(VerifyingFinisher.lockTimeoutMs(move("m", "topic_assignments", 1_400, CHUNK_DDL))).isEqualTo(700);
        assertThat(VerifyingFinisher.lockTimeoutMs(move("m", "topic_assignments", 1, CHUNK_DDL))).isEqualTo(1);
    }

    @Test
    void anUnboundedChunkFamilyMove_keepsItsFiveSecondWait() {
        DataMove m = move("rdr229-p41-idnn-like", "topic_assignments", DataMove.NO_STATEMENT_BOUND_MS, CHUNK_DDL);
        assertThat(ChunkFamily.touches(m)).as("non-vacuity: chunk-family").isTrue();
        assertThat(m.unbounded()).as("non-vacuity: unbounded").isTrue();
        assertThat(VerifyingFinisher.lockTimeoutMs(m)).isEqualTo(DataMove.UNBOUNDED_LOCK_TIMEOUT_MS).isEqualTo(5_000);
    }

    @Test
    void aBoundedMoveOutsideTheChunkFamily_keepsTheHalfBoundCappedAtFiveSeconds() {
        DataMove four = move("some-other-move", "topics", 4_000, OTHER_DDL);
        assertThat(ChunkFamily.touches(four)).as("non-vacuity: not chunk-family").isFalse();
        assertThat(VerifyingFinisher.lockTimeoutMs(four)).isEqualTo(2_000);
        assertThat(VerifyingFinisher.lockTimeoutMs(move("some-other-move", "topics", 60_000, OTHER_DDL))).isEqualTo(5_000);
        assertThat(VerifyingFinisher.lockTimeoutMs(move("some-other-move", "topics", 1_400, OTHER_DDL))).isEqualTo(700);
    }

    @Test
    void aStampOrValidationMove_aRerunIncluded_keepsItsWait_whateverItsBoundAndTable() {
        for (String label : new String[] {"rdr229-stamp-catalog_document_chunks", "rdr229-stamp-catalog_document_chunks-rerun-1", "rdr229-stamp-topic_assignments-rerun-2",
            "rdr229-fkvalidate-topic_assignments", "rdr229-fkvalidate-topic_assignments-rerun-1"}) {
            DataMove m = move(label, "topic_assignments", 60_000, CHUNK_DDL);
            assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family", label).isTrue();
            assertThat(m.unbounded()).isFalse();
            assertThat(VerifyingFinisher.lockTimeoutMs(m)).as(label).isEqualTo(5_000);
        }
        assertThat(VerifyingFinisher.lockTimeoutMs(move("rdr229-stamp-topic_assignments-rerun-1", "topic_assignments", 4_000, CHUNK_DDL))).as("half the bound, as before").isEqualTo(2_000);
        assertThat(VerifyingFinisher.lockTimeoutMs(move("rdr229-p41-something", "topic_assignments", 60_000, CHUNK_DDL))).as("another label: capped").isEqualTo(900);
    }

    @Test
    void aBoundedChunkFamilyMoveWithNoOnComplete_theShapeOfRdr229QuarantineOriginId_keepsFiveSeconds() {
        DataMove m = move("rdr229-quarantine-origin-id", "chunks", 60_000, null);
        assertThat(ChunkFamily.touches(m)).as("non-vacuity: chunk-family by its driving table").isTrue();
        assertThat(m.unbounded()).isFalse();
        assertThat(VerifyingFinisher.lockTimeoutMs(m)).as("no on_complete: no DDL, no deadlock with a build, so no cap").isEqualTo(5_000);
    }
}
