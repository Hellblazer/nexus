// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35, final-commit list b): {@code CatalogMoves.rekeyHighlights} names the highlight row's collection by id only.
 * It used to write the registry row's label beside the id (a GUARDED arm), which would write a column the step-4 changeset
 * {@code rdr229-p41-step4-document_highlights} drops. The W-B trigger {@code trg_document_highlights_name_from_id} filled the name from the id while the column
 * lived; the writer leaves it to the trigger and, after the drop, there is no column to write. The gate it enforces: no {@code .set(DOCUMENT_HIGHLIGHTS.COLLECTION, ...)}
 * in the method, and its allowlist line ({@code rename-name-write-allowlist.txt}) is gone with it.
 */
class CatalogMovesHighlightIdOnlyTest {

    private static final Path SOURCE = Path.of("src", "main", "java", "dev", "nexus", "service", "db", "CatalogMoves.java");
    private static final Path ALLOWLIST = Path.of("src", "test", "resources", "rename-name-write-allowlist.txt");

    @Test
    void rekeyHighlightsWritesNoNameColumn() throws Exception {
        String src = Files.readString(SOURCE);
        int from = src.indexOf("private void rekeyHighlights(");
        assertThat(from).as("non-vacuity: the method is found").isGreaterThan(0);
        int to = src.indexOf("// OWNER MOVE", from);
        assertThat(to).as("non-vacuity: its end is found").isGreaterThan(from);
        String body = src.substring(from, to);
        assertThat(body).as("non-vacuity: the method still writes the highlight row's id").contains("DOCUMENT_HIGHLIGHTS.COLLECTION_ID");
        assertThat(body).as("the highlight row's name column is not written (the trigger filled it; the step-4 changeset drops it)")
            .doesNotContainPattern("DOCUMENT_HIGHLIGHTS\\.COLLECTION\\b(?!_)");
    }

    @Test
    void noAllowlistLineExcusesAHighlightNameWriteInCatalogMoves() throws Exception {
        assertThat(Files.readAllLines(ALLOWLIST)).as("non-vacuity: the allowlist was read").hasSizeGreaterThan(5)
            .noneMatch(l -> l.startsWith("CatalogMoves.java") && l.contains("DOCUMENT_HIGHLIGHTS.COLLECTION"));
    }
}
