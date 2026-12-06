// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35; Sam 2026-12-05, ask rdr229-p41-arming, option 2): the arming setting. Off by default (off means the drop registers by
 * itself), on when the deploy says so, and a value that is neither is refused, because off is the dangerous direction: a typo must not read as "automatic".
 */
class MoveArmingTest {

    private static boolean required(String value) {
        Map<String, String> env = new HashMap<>();
        if (value != null) {
            env.put(MoveArming.ENV, value);
        }
        return MoveArming.armRequired(env::get);
    }

    @Test
    void unsetOrBlank_isOff() {
        assertThat(required(null)).isFalse();
        assertThat(required("")).isFalse();
        assertThat(required("   ")).isFalse();
    }

    @Test
    void theOnValues_requireAnArmRow_inAnyCase() {
        for (String on : new String[] {"1", "true", "TRUE", "On", " yes "}) {
            assertThat(required(on)).as("'%s'", on).isTrue();
        }
    }

    @Test
    void theOffValues_doNot() {
        for (String off : new String[] {"0", "false", "FALSE", "Off", " no "}) {
            assertThat(required(off)).as("'%s'", off).isFalse();
        }
    }

    @Test
    void anythingElse_isRefused_namingTheSetting_soATypoDoesNotReadAsAutomatic() {
        for (String bad : new String[] {"tru", "enabled", "2", "yes please", "of"}) {
            assertThatThrownBy(() -> required(bad)).as("'%s'", bad).isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining(MoveArming.ENV).hasMessageContaining(bad);
        }
    }

    @Test
    void theNameIsGeneric_itNamesNoFeatureAndNoProduct() {
        assertThat(MoveArming.ENV).doesNotContainIgnoringCase("rdr").doesNotContainIgnoringCase("p41").doesNotContainIgnoringCase("nexus");
        assertThat(MoveArming.CHANGESET_ID).as("the held changeset's id, which scripts/release-holds.txt names").isEqualTo("vectors-093-1");
    }
}
