// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

/**
 * nexus-zzbtl: which stamp and validation moves end the in-flight index builders. The four foreign-key-table moves validate a constraint of their own table
 * and conflict with no chunk leaf, so they end none (Sam 2026-11-23: do not end a build that is not in the way); {@code rdr229-stamp-chunks} validates on
 * {@code nexus.chunks}, which reaches every leaf, and keeps ending them. A re-run ({@code <label>-rerun-N}, from {@code nexus.rdr229_restamp}) is judged as its
 * base label is, by that exact suffix and nothing looser. No database.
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
    void theFourForeignKeyTableMoves_andTheirReruns_endNoBuilder() {
        NO_CONFLICT.forEach((label, table) -> {
            for (String l : new String[] {label, label + "-rerun-1", label + "-rerun-12"}) {
                DataMove m = move(l, table);
                assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family", l).isTrue();
                assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s ends no builder", l).isFalse();
                assertThat(ChunkFamily.validatesWithoutConflict(m)).as("%s validates without conflict", l).isTrue();
            }
        });
    }

    @Test
    void theChunksStamp_andItsReruns_keepEndingBuilders() {
        for (String l : new String[] {"rdr229-stamp-chunks", "rdr229-stamp-chunks-rerun-1", "rdr229-stamp-chunks-rerun-3"}) {
            DataMove m = move(l, "chunks");
            assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family", l).isTrue();
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s validates on nexus.chunks, which reaches the leaves", l).isTrue();
        }
    }

    /** The suffix is stripped as the exact {@code -rerun-<digits>} tail and nothing looser: a near miss is a move nobody decided on. */
    @Test
    void aLabelThatIsNotExactlyAnExemptLabelOrItsRerun_endsBuilders() {
        for (String l : new String[] {
            "rdr229-stamp-catalog_document_chunks-rerun-", "rdr229-stamp-catalog_document_chunks-rerun-x", "rdr229-stamp-catalog_document_chunks-rerun-1-2",
            "rdr229-stamp-catalog_document_chunks-again-1", "rdr229-stamp-catalog_document_chunks2", "rdr229-stamp-catalog_document_chunks-rerun-1x",
            "x-rdr229-stamp-catalog_document_chunks", "rdr229-stamp-catalog_document_chunks-rerun-1-rerun-1", "rdr229-stamp-"}) {
            DataMove m = move(l, "catalog_document_chunks");
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s is not named, so it ends builders", l).isTrue();
        }
    }

    @Test
    void theNamedLabels_areExactlyTheFour() {
        assertThat(ChunkFamily.FK_TABLE_NO_CONFLICT_LABELS).containsExactlyInAnyOrderElementsOf(NO_CONFLICT.keySet());
    }
}
