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
}
