// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.Map;
import org.junit.jupiter.api.Test;

/** RDR-229 P4.1 A8: the re-embed "superseded by its job's target" test survives the wire's no-successor marker. */
class SupersededByTargetTest {

    private static final Map<String, Object> LIVE = Map.of("name", "t", "superseded_by", "");

    @Test
    void aRowNamingTheTargetIsSupersededByIt() {
        assertThat(SupersededByTarget.is(Map.of("superseded_by", "t"), "t", l -> LIVE)).isTrue();
    }

    @Test
    void aRowNamingAnotherLabelIsNot() {
        assertThat(SupersededByTarget.is(Map.of("superseded_by", "other"), "t", l -> LIVE)).isFalse();
        assertThat(SupersededByTarget.is(Map.of("superseded_by", ""), "t", l -> null)).isFalse();
        assertThat(SupersededByTarget.is(null, "t", l -> LIVE)).isFalse();
    }

    @Test
    void theMarkerReadsAsSupersededByATargetThatIsGoneOrRetired() {
        Map<String, Object> marked = Map.of("superseded_by", CollectionIdReads.NO_SUCCESSOR_LABEL);
        assertThat(SupersededByTarget.is(marked, "t", l -> null)).as("the target was deleted: the old text was its label").isTrue();
        assertThat(SupersededByTarget.is(marked, "t", l -> Map.of("superseded_by", "later"))).as("the target is retired itself").isTrue();
        assertThat(SupersededByTarget.is(marked, "t", l -> LIVE)).as("a live target is not the dead successor").isFalse();
    }

    // ---- I3 (A8 fix round): a label retaken live after label reuse is another collection, not the job's target ----

    private static Map<String, Object> liveRow(long id) {
        return Map.of("name", "t", "superseded_by", "", "collection_id", id);
    }

    @Test
    void aTargetLabelRetakenLiveByAnotherCollectionIsNotTheJobsTarget() {
        Map<String, Object> marked = Map.of("superseded_by", CollectionIdReads.NO_SUCCESSOR_LABEL);
        assertThat(SupersededByTarget.is(marked, "t", 5L, l -> liveRow(11L)))
            .as("the job recorded target id 5; the label now names 11: the job's target is gone, so the source is still superseded by it").isTrue();
        assertThat(SupersededByTarget.is(marked, "t", 5L, l -> liveRow(5L))).as("the same collection, live: not a dead successor").isFalse();
        assertThat(SupersededByTarget.is(marked, "t", 5L, l -> null)).isTrue();
        assertThat(SupersededByTarget.is(marked, "t", null, l -> liveRow(11L)))
            .as("a job that recorded no target id keeps the label rule (ledger L6)").isFalse();
    }

    @Test
    void theJobsTargetRowIsNullWhenTheLabelNamesAnotherCollection() {
        assertThat(SupersededByTarget.jobsTargetRow(liveRow(11L), 5L)).isNull();
        assertThat(SupersededByTarget.jobsTargetRow(liveRow(5L), 5L)).isNotNull();
        assertThat(SupersededByTarget.jobsTargetRow(liveRow(11L), null)).as("no id recorded: the label's row").isNotNull();
        assertThat(SupersededByTarget.jobsTargetRow(null, 5L)).isNull();
    }
}
