// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.0 stage B, chunk package (nexus-p2m1x.34): after P4.1 step 2 the chunk family has no name column, and after step 5
 * {@code catalog_collections.superseded_by} is gone, so a typed jOOQ reference to either fails to compile once the classes are regenerated.
 * The reads of the chunk package are id-only: no source line of these files names a drop-list column of a table they read, except the
 * lines {@link #WRITES} lists. Those are WRITE and UPSERT-SET sites, which P4.1 A3b retires (the W-B triggers fill the name while the column
 * exists), and the census of the P4.1 stage B inputs (T2 nexus/rdr229-p41-stageB-independent-census-2026-12-05-part1-java-sites) marks them so.
 *
 * <p>Non-vacuity: the scan counts the files it read and the lines it matched, and fails when it read none.
 */
class Rdr229P41ChunkReadsRetiredScanTest {

    private static final String ROOT = "src/main/java/dev/nexus/service/";

    /** The files of the chunk package: the census read rows of these are retired. */
    static final List<String> FILES = List.of(
        "vectors/PgVectorRepository.java", "vectors/ChunkKeySweep.java", "vectors/ReaperRepository.java",
        "vectors/ManifestLabelStage.java", "vectors/TaxonomyCentroidRepository.java",
        "db/ManifestReplace.java", "db/ManifestFill.java", "db/ManifestForeignCollectionReads.java",
        "db/ManifestChunkNames.java", "db/LegacyChunkSurvey.java", "db/ManifestFillableCount.java",
        "vectors/ChunkConstraintAdmin.java", "vectors/TopicRouteArm.java", "vectors/PciQueryRingReader.java",
        "vectors/RestoreOriginMarker.java", "vectors/ChunkOwnerLabel.java", "vectors/ChunkSensitivity.java",
        "db/DepartedWriterSpans.java");

    /** A typed name column of a drop-list table, a handle accessor of the dim tables, or a bare name-column field built by string. */
    private static final Pattern NAME_COLUMN = Pattern.compile(
        "\\b(?!COLLECTION_VECTOR_STATS\\b|GC_AUDIT\\b)\\w+\\.(COLLECTION|SOURCE_COLLECTION|PHYSICAL_COLLECTION|SUPERSEDED_BY)\\b"
            + "|\\b(ch|ct)\\.collection\\(\\)"
            + "|DSL\\.name\\((?:(?:[^()]|\\([^()]*\\))*,\\s*)?\"(collection|source_collection|physical_collection|superseded_by)\"\\)"
            + "|field\\(\"collection\"");

    /** WRITE and UPSERT-SET lines (file, trimmed line): P4.1 A3b's, not this package's. */
    static final Set<String> WRITES = Set.of(
        // A3b (nexus-p2m1x.35): the one name arbiter of the chunk upsert, built by name, reachable only before gate 3 latches
        "vectors/PgVectorRepository.java|private static final org.jooq.Field<String> CHUNK_NAME_KEY_COLUMN = DSL.field(DSL.name(\"collection\"), String.class);",
        "db/ManifestFill.java|.set(t.COLLECTION_ID, CatalogIdStamps.keep(t.COLLECTION_ID, t.TENANT_ID, t.COLLECTION, gate3))");

    @Test
    void theChunkPackageReadsNoDropListNameColumn() throws IOException {
        List<String> offenders = new ArrayList<>();
        int files = 0;
        int matched = 0;
        for (String f : FILES) {
            files++;
            for (String line : Files.readAllLines(Path.of(ROOT + f))) {
                String t = line.trim();
                if (t.startsWith("*") || t.startsWith("//") || t.startsWith("/*")) {
                    continue;
                }
                if (NAME_COLUMN.matcher(t).find()) {
                    matched++;
                    if (!WRITES.contains(f + "|" + t)) {
                        offenders.add(f + ": " + t);
                    }
                }
            }
        }
        assertThat(files).as("non-vacuity: the scan read the package's files").isEqualTo(FILES.size());
        assertThat(matched).as("non-vacuity: the allowed write lines are still there (a rewritten line must be re-listed)")
            .isGreaterThanOrEqualTo(WRITES.size());
        assertThat(offenders).as("a read of a drop-list name column (id-only reads, P4.1 step 2 and 5)").isEmpty();
    }

    @Test
    void theScanSeesAQualifiedNameBuild() {
        // a name built with a qualifier before the column (a schema and a table, or a table's own name) is a name read too
        assertThat(NAME_COLUMN.matcher("DSL.field(DSL.name(\"nexus\", \"taxonomy_centroids\", \"collection\"), String.class)").find()).isTrue();
        assertThat(NAME_COLUMN.matcher("DSL.field(DSL.name(t.getName(), \"collection\"), String.class)").find()).isTrue();
        assertThat(NAME_COLUMN.matcher("DSL.field(DSL.name(\"collection\"), String.class)").find()).isTrue();
        assertThat(NAME_COLUMN.matcher("DSL.field(DSL.name(\"collection_key\"), String.class)").find()).isFalse();
    }
}
