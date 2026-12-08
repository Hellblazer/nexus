// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.Rdr229P41Step4ChangesetsIntegrationTest.Tbl;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35): while the full-walk IT's pg_proc and parity pins are in report mode, a store that applied step 4 still has
 * functions that read a dropped column ({@link Rdr229P41Step4FullWalkIntegrationTest#FUNCTION_ALLOWANCE}), so no engine tag may carry a step-4 changeset: each of the eleven
 * ids keeps its line in {@code scripts/release-holds.txt}. The hold-lift commit flips {@link Rdr229P41Step4FullWalkIntegrationTest#REPORT_MODE} to false in the same commit
 * that deletes the lines, and this test then asks for none.
 */
class Rdr229P41Step4ReleaseHoldGuardTest {

    private static final Path HOLDS = Path.of("..", "scripts", "release-holds.txt");

    static List<String> stepFourIds() {
        List<String> ids = new ArrayList<>();
        for (Tbl t : Rdr229P41Step4ChangesetsIntegrationTest.TABLES) ids.add(t.changeset());
        ids.add(Rdr229P41Step4ChangesetsIntegrationTest.QUEUE_CHANGESET);
        return ids;
    }

    static List<String> heldIds(List<String> lines) {
        List<String> held = new ArrayList<>();
        for (String line : lines) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("const:")) continue;
            held.add(line.split("\\s+")[0]);
        }
        return held;
    }

    @Test
    void whileTheReaderPinIsInReportModeEveryStep4ChangesetIsHeld() throws IOException {
        List<String> held = heldIds(Files.readAllLines(HOLDS));
        assertThat(held).as("non-vacuity: the holds file was read").isNotEmpty();
        assertThat(stepFourIds()).as("non-vacuity: the eleven step-4 ids").hasSize(11);
        if (Rdr229P41Step4FullWalkIntegrationTest.REPORT_MODE) {
            assertThat(held).as("step 4 leaves %d function names (the pin file) that read a dropped column (Rdr229P41Step4FullWalkIntegrationTest.FUNCTION_ALLOWANCE): no step-4 hold may go "
                + "until the readers are dropped or rewritten and REPORT_MODE is false", Rdr229P41Step4FullWalkIntegrationTest.FUNCTION_ALLOWANCE.size())
                .containsAll(stepFourIds());
        }
    }

    @Test
    void theGuardReadsTheHoldsTheWayTheCheckerDoes() {
        assertThat(heldIds(List.of("# comment", "", "const:a/B.java:PRESENT=true bead why", "rdr229-p41-step4-topics nexus-p2m1x.35 why", "vectors-093-1 bead why")))
            .containsExactly("rdr229-p41-step4-topics", "vectors-093-1");
        // step 5 (Phase F) drops the six overloads the pin named, and their rows left the file with them: the frozen step-5 list carries them
        assertThat(Rdr229P41Step4FullWalkIntegrationTest.FUNCTION_ALLOWANCE).as("step 5 dropped the six functions the pin named: no row is left in the pin file").isEmpty();
        assertThat(P41Step5Support.dropList().stream().filter(o -> o.source().equals("step4")).toList()).as("non-vacuity: the six are on the step-5 drop list").hasSize(6);
    }

    /** Step 5 is held with step 4: the same hold-lift commit flips REPORT_MODE and deletes the step-5 line. */
    @Test
    void whileTheReaderPinIsInReportModeTheStep5ChangesetIsHeldToo() throws IOException {
        List<String> held = heldIds(Files.readAllLines(HOLDS));
        assertThat(held).as("non-vacuity: the holds file was read").isNotEmpty();
        if (Rdr229P41Step4FullWalkIntegrationTest.REPORT_MODE) {
            assertThat(held).as("step 5 (vectors-095) is held with step 4 until the hold-lift commit").contains(P41Step5Support.STEP5_ID);
        }
    }
}
