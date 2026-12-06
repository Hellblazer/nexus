// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.datamove.RenameReadiness.Missing;
import dev.nexus.service.db.RenameRefusedException;
import org.assertj.core.api.ThrowableAssert.ThrowingCallable;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): a per-store rename verb ({@code renameAspectCollection}, {@code renameHighlightsCollection},
 * {@code TaxonomyRepository#renameCollection}, {@code TelemetryRepository#renameCollection}) on a repository built without a latched rename
 * guard is refused with {@code gate3_latch}: the name path is retired, so there is no rewrite to run. A test whose subject was that rewrite asserts
 * the refusal with this, and then that the rows it seeded are where they were.
 */
public final class Gate3LatchRefusal {

    private Gate3LatchRefusal() {
    }

    /** Runs {@code rename}; fails unless it ends in a {@link RenameRefusedException} naming {@link Missing#GATE3_LATCH} (the refusal may sit in a cause chain). */
    public static void assertRefused(ThrowingCallable rename) {
        Throwable thrown = catchThrowable(rename);
        assertThat(thrown).as("the rename is refused before gate 3 has latched").isNotNull();
        RenameRefusedException refusal = null;
        for (Throwable c = thrown; c != null && refusal == null; c = c.getCause()) {
            if (c instanceof RenameRefusedException r) {
                refusal = r;
            }
        }
        assertThat(refusal).as("the refusal is the typed RenameRefusedException, got %s", thrown).isNotNull();
        assertThat(refusal.missing()).as("the missing condition is the latch").isEqualTo(Missing.GATE3_LATCH);
        assertThat(refusal.wireValue()).isEqualTo("gate3_latch");
    }
}
