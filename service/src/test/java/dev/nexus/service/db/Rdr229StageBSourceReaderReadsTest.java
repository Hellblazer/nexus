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

    /**
     * The two counts that ask {@code QuarantineOrigin} for the source's quarantine rows run with gate 3 latched: QuarantineOrigin's name arm
     * (gate 3 not held) is another package's to retire, and reads {@code chunks.collection}.
     */
    private ReembedSourceReader latched() {
        return new ReembedSourceReader(store.scope(), () -> true);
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
    void planCountsCoverTheDocumentsTheChunksAndWhatTheDeleteWouldTake() {
        for (var r : List.of(latched())) {
            var plan = r.planCounts(TENANT, A);
            assertThat(plan.documents()).isEqualTo(2);
            assertThat(plan.tombstonedDocuments()).isEqualTo(1);
            assertThat(plan.chunks()).as("c1 and c2, owned by the live document").isEqualTo(2);
            assertThat(plan.ownerlessChunks()).as("c3 is named by the deleted document only").isEqualTo(1);
            assertThat(plan.tokenEstimate()).isEqualTo(2);
            assertThat(plan.quarantineRows()).isZero();
            assertThat(plan.foreignTopicAssignments()).as("B's chunk assigned to A's topic").isEqualTo(1);
            assertThat(plan.topicLinks()).isZero();
            assertThat(plan.unmatchedSatelliteRows()).as("the deleted document's aspect and highlight").isEqualTo(2);
            assertThat(plan.liveHomedElsewhere()).as("d-else is homed at A and named in B only").isEqualTo(1);

            var none = r.planCounts(TENANT, C);
            assertThat(none.documents()).isZero();
            assertThat(none.chunks()).isZero();
            assertThat(none.foreignTopicAssignments()).isZero();
        }
    }

    @Test
    void deleteCountsAreWhatTheSourcesDeleteTakesBesidesItsOwnDocumentsAndChunks() {
        for (var r : List.of(latched())) {
            var counts = r.deleteCounts(TENANT, A);
            assertThat(counts.quarantineRows()).isZero();
            assertThat(counts.foreignTopicAssignments()).isEqualTo(1);
            assertThat(counts.topicLinks()).isZero();
            assertThat(counts.unmatchedSatelliteRows()).isEqualTo(2);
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
