// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import static dev.nexus.service.db.StageBSeeds.A;
import static dev.nexus.service.db.StageBSeeds.C;
import static dev.nexus.service.db.StageBSeeds.TENANT;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): {@link ReembedSourceReader#planCounts} and {@link ReembedSourceReader#deleteCounts} on the schema after
 * P4.1 step 2, where the chunk family's name columns are gone and the other eleven tables' (the documents' {@code physical_collection}, the
 * topics' and aspects' {@code collection}) are still there. They count through {@code QuarantineOrigin}, which reads the registry's
 * {@code superseded_by} (another package's to retire), so the registry keeps it here; every column of the reader's own that the shape drops is
 * read by id. {@link Rdr229StageBSourceReaderReadsTest} holds the rest of the reader on the schema after step 5.
 *
 * <p>The reader runs with gate 3 latched: {@code QuarantineOrigin}'s count by name (gate 3 not held) reads {@code chunks.collection}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229StageBSourceReaderPost2Test {

    private PostDropStore store;

    @BeforeAll
    void reachPost2() throws Exception {
        store = PostDropStore.reach(Shape.POST2, StageBSeeds::documents);
    }

    @AfterAll
    void close() {
        if (store != null) {
        store.close();
        }
    }

    private ReembedSourceReader reader() {
        return new ReembedSourceReader(store.scope(), () -> true);
    }

    @Test
    void planCountsCoverTheDocumentsTheChunksAndWhatTheDeleteWouldTake() {
        var r = reader();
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

    @Test
    void deleteCountsAreWhatTheSourcesDeleteTakesBesidesItsOwnDocumentsAndChunks() {
        var r = reader();
        var counts = r.deleteCounts(TENANT, A);
        assertThat(counts.quarantineRows()).isZero();
        assertThat(counts.foreignTopicAssignments()).isEqualTo(1);
        assertThat(counts.topicLinks()).isZero();
        assertThat(counts.unmatchedSatelliteRows()).isEqualTo(2);
    }
}
