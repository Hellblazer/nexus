// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

/**
 * nexus-zzbtl: which stamp and validation moves end the in-flight index builders. The four foreign-key-table moves validate a constraint of their own table
 * and conflict with no chunk leaf, so their first runs end none (Sam 2026-11-23: do not end a build that is not in the way); {@code rdr229-stamp-chunks}
 * validates on {@code nexus.chunks}, which reaches every leaf, and waits for a build in flight (nexus-hnpy4). A re-run ({@code <label>-rerun-N}, from {@code nexus.rdr229_restamp})
 * is NOT exempt: it registers after gate 2, when an {@code IdUniqueIndexPass} build can be running on that move's own table, and the validation's SHARE UPDATE
 * EXCLUSIVE conflicts with it (r1 critique S3), so a re-run ends builders like any other chunk-family move. No database.
 */
class ChunkFamilyEndsIndexBuildsTest {

    /** No {@code on_complete} text: a move is chunk-family here by its driving table alone, which is how each of these is. */
    private static DataMove move(String label, String table) {
        return new DataMove(label, "template", "nexus", table, 1000, 1000, 60_000, "verification",
            null, null, null, null, 0, null, null, DataMove.DEFAULT_VERIFY_STATEMENT_TIMEOUT_MS);
    }

    private static final java.util.Map<String, String> NO_CONFLICT = java.util.Map.of(
        "rdr229-stamp-catalog_document_chunks", "catalog_document_chunks",
        "rdr229-stamp-topic_assignments", "topic_assignments",
        "rdr229-stamp-chunk_orphaned_at", "chunk_orphaned_at",
        "rdr229-fkvalidate-topic_assignments", "topic_assignments");

    @Test
    void theFourForeignKeyTableMoves_endNoBuilder() {
        NO_CONFLICT.forEach((label, table) -> {
            DataMove m = move(label, table);
            assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family", label).isTrue();
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s ends no builder", label).isFalse();
            assertThat(ChunkFamily.validatesWithoutConflict(m)).as("%s validates without conflict", label).isTrue();
            // nexus-hnpy4: on the gate path, but it takes no lock a build holds, so it completes beside the build instead of waiting for it
            assertThat(ChunkFamily.waitsForBuilds(m)).as("%s does not wait for builds", label).isFalse();
        });
    }

    @Test
    void aRerunOfTheFour_endsBuildersAgain() {
        NO_CONFLICT.forEach((label, table) -> {
            for (String l : new String[] {label + "-rerun-1", label + "-rerun-12"}) {
                DataMove m = move(l, table);
                assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family", l).isTrue();
                assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s registers after gate 2 and ends builders", l).isTrue();
                assertThat(ChunkFamily.validatesWithoutConflict(m)).as("%s is not named", l).isFalse();
            }
        });
    }

    /**
     * nexus-hnpy4: the chunks stamp completes before gate 2, where a build in flight is a name build the reconciler would build again, so it waits for
     * the build and ends none; its re-runs register after gate 2 and keep ending builders.
     */
    @Test
    void theChunksStamp_waitsForBuilds_andItsReruns_keepEndingThem() {
        DataMove stamp = move("rdr229-stamp-chunks", "chunks");
        assertThat(ChunkFamily.touches(stamp)).as("non-vacuity: the stamp is chunk-family").isTrue();
        assertThat(ChunkFamily.waitsForNameBuilds(stamp)).as("gate 1 stands on it").isTrue();
        assertThat(ChunkFamily.endsIndexBuilds(stamp)).as("it ends no builder").isFalse();
        for (String l : new String[] {"rdr229-stamp-chunks-rerun-1", "rdr229-stamp-chunks-rerun-3"}) {
            DataMove m = move(l, "chunks");
            assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family", l).isTrue();
            assertThat(ChunkFamily.waitsForNameBuilds(m)).as("%s registers after gate 2", l).isFalse();
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s validates on nexus.chunks, which reaches the leaves", l).isTrue();
        }
    }

    /** nexus-hnpy4: every chunk-family move gate 2 stands on waits for builds; the labels come from the check's read sets and the adoption move. */
    @Test
    void theMovesGateTwoStandsOn_waitForBuilds_andEndNone() {
        java.util.Set<String> expected = new java.util.HashSet<>(CompletionCheck.ReadSet.boot().gate1Labels());
        expected.addAll(CompletionCheck.ReadSet.boot().gate2Labels());
        expected.add(dev.nexus.service.vectors.Rdr229ChunksFk.ADOPT_LABEL);
        assertThat(ChunkFamily.GATE_PATH_LABELS).containsExactlyInAnyOrderElementsOf(expected);
        for (String l : new String[] {"rdr229-swap-chunks", "rdr229-fkadopt-chunks", "rdr229-quarantine-origin-id"}) {
            assertThat(ChunkFamily.GATE_PATH_LABELS).as("non-vacuity: %s is on the gate path", l).contains(l);
            DataMove m = move(l, "chunks");
            assertThat(ChunkFamily.waitsForBuilds(m)).as("%s waits", l).isTrue();
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s ends none", l).isFalse();
        }
    }

    /** The exemption is by exact label: a near miss is a move nobody decided on. */
    @Test
    void aLabelThatIsNotExactlyOneOfTheFour_endsBuilders() {
        for (String l : new String[] {
            "rdr229-stamp-catalog_document_chunks-rerun-", "rdr229-stamp-catalog_document_chunks-again-1", "rdr229-stamp-catalog_document_chunks2",
            "x-rdr229-stamp-catalog_document_chunks", "rdr229-stamp-"}) {
            DataMove m = move(l, "catalog_document_chunks");
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s is not named, so it ends builders", l).isTrue();
        }
    }

    @Test
    void theNamedLabels_areExactlyTheFour() {
        assertThat(ChunkFamily.FK_TABLE_NO_CONFLICT_LABELS).containsExactlyInAnyOrderElementsOf(NO_CONFLICT.keySet());
    }
}
