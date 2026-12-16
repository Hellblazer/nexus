// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-270 (nexus-w47y6.14, critique significant 2): {@code NX_SEARCH_PARTITION} is {@code on} or {@code off}. A typo refuses to start, as
 * the sibling {@code NX_SEARCH_*} knobs do; before this a value such as {@code 0} or {@code false} left the kill switch silently on.
 * The refusal at boot and the boot line are {@code MainBootEnvValidationIntegrationTest}'s.
 */
class SearchPartitionSettingsTest {

    @Test
    void onAndOff_inAnyCase_withSpaceAround_parse() {
        for (String on : new String[] {"on", "ON", " On "}) {
            assertThat(SearchPartitionSettings.parseEnabled(on)).as(on).isTrue();
        }
        for (String off : new String[] {"off", "OFF", " Off "}) {
            assertThat(SearchPartitionSettings.parseEnabled(off)).as(off).isFalse();
        }
    }

    @Test
    void unsetAndBlank_areOn() {
        assertThat(SearchPartitionSettings.parseEnabled(null)).isTrue();
        assertThat(SearchPartitionSettings.parseEnabled("")).isTrue();
        assertThat(SearchPartitionSettings.parseEnabled("   ")).isTrue();
    }

    @Test
    void anyOtherValue_isRefused_namingTheVariableAndTheValue() {
        for (String bad : new String[] {"0", "false", "disabled", "of", "offf", "1", "true", "yes", "no"}) {
            assertThatThrownBy(() -> SearchPartitionSettings.parseEnabled(bad))
                .as(bad)
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("NX_SEARCH_PARTITION must be on or off")
                .hasMessageContaining(bad);
        }
    }
}
