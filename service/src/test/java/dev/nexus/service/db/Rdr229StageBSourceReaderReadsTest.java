// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.List;
import java.util.Map;
import java.util.UUID;

import static dev.nexus.service.db.StageBSeeds.A;
import static dev.nexus.service.db.StageBSeeds.B;
import static dev.nexus.service.db.StageBSeeds.C;
import static dev.nexus.service.db.StageBSeeds.TENANT;
import static dev.nexus.service.db.StageBSeeds.c;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): what a re-embed job reads from its source ({@link ReembedSourceReader}) on the schema after
 * P4.1 step 5. The reads span the manifest, the documents' home, aspects, highlights, topics, assignments and chunks, so each of those
 * tables' name column is gone here; every predicate is the collection's id, whatever gate 3 says.
 *
 * <p>{@code planCounts} and {@code deleteCounts} ask {@code QuarantineOrigin} for the source's quarantine rows, which reads the registry's
 * {@code superseded_by}, and that is another package's to retire: they are tested on the schema after step 2, where it is still there
 * ({@link Rdr229StageBSourceReaderPost2Test}).
 *
 * <p>The rows (see {@link StageBSeeds#documents}): A holds chunks c1, c2, c3 and the documents {@code own-sbs-alpha} (live, manifest
 * c1, c2), {@code d-nm} (live, no manifest), {@code d-else} (live, manifest names B only) and {@code d-tomb} (deleted, manifest c3);
 * B holds c1 and c4.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229StageBSourceReaderReadsTest {

    private static final List<Gate3> GATES = List.of(Gate3.never(), () -> true);

    private PostDropStore store;

    @BeforeAll
    void reachPost5() throws Exception {
        store = PostDropStore.reach(Shape.POST5, StageBSeeds::documents);
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    private List<ReembedSourceReader> readers() {
        return GATES.stream().map(g -> new ReembedSourceReader(store.scope(), g)).toList();
    }

    @Test
    void candidatesAreTheLiveDocumentsWhoseManifestNamesTheSourceOrThatAreHomedThereWithNone() {
        for (var r : readers()) {
            assertThat(r.candidates(TENANT, A, "", 10)).extracting(ReembedSourceReader.Candidate::docId, ReembedSourceReader.Candidate::manifestRows)
                .containsExactly(org.assertj.core.groups.Tuple.tuple("d-nm", 0), org.assertj.core.groups.Tuple.tuple("own-" + A, 2));
            assertThat(r.candidates(TENANT, A, "d-nm", 10)).extracting(ReembedSourceReader.Candidate::docId).containsExactly("own-" + A);
            assertThat(r.candidates(TENANT, B, "", 10)).extracting(ReembedSourceReader.Candidate::docId).containsExactly("d-else", "own-" + B);
            assertThat(r.anyCandidate(TENANT, A)).isTrue();
            assertThat(r.anyCandidate(TENANT, C)).isFalse();
            assertThat(r.anyUntriedCandidate(TENANT, A, UUID.randomUUID())).isTrue();
        }
    }

    @Test
    void tombstonedDocumentsAreTheSoftDeletedOnesNamingOrHomedAtTheSource() {
        for (var r : readers()) {
            assertThat(r.tombstonedDocuments(TENANT, A)).isEqualTo(1);
            assertThat(r.tombstonedDocuments(TENANT, B)).isZero();
        }
    }

    @Test
    void residueIsTheAspectAndHighlightRowsOfTheSource() {
        for (var r : readers()) {
            var residue = r.residue(TENANT, A);
            assertThat(residue.aspects()).isEqualTo(2);
            assertThat(residue.highlights()).isEqualTo(2);
            assertThat(residue.aspectTasks()).isZero();
            assertThat(r.residue(TENANT, B).satelliteRows()).isZero();
        }
    }

    @Test
    void parityCountsTheManifestRowsAndTheLiveDocumentsThatStillNameTheSource() {
        for (var r : readers()) {
            var parity = r.parity(TENANT, A, B, UUID.randomUUID(), 0);
            assertThat(parity.manifestRowsNamingSource()).isEqualTo(3);
            assertThat(parity.liveHomedAtSource()).isEqualTo(3);
            assertThat(parity.movedRecorded()).isZero();
            assertThat(parity.movedAgreeing()).isZero();
            assertThat(parity.manifestDocIds()).isEqualTo("d-tomb, own-" + A);
            assertThat(parity.homedDocIds()).isEqualTo("d-else, d-nm, own-" + A);
            assertThat(parity.holds()).as("the source still has manifest rows and documents").isFalse();
        }
    }

    @Test
    void chunksOfTheSourceAreReadByTheLabelsIdAndAnAbsentChashIsLeftOut() {
        for (var r : readers()) {
            List<Map<String, Object>> chunks = r.chunks(TENANT, A, List.of(c(1).toHex(), c(4).toHex(), c(99).toHex()));
            assertThat(chunks).hasSize(1);
            assertThat(chunks.get(0)).containsEntry("chash", c(1).toHex()).containsEntry("text", "text");
            assertThat(r.chunks(TENANT, B, List.of(c(4).toHex()))).hasSize(1);
        }
    }
}
