// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, review 7f85e7be7f S1): what the engine tells {@link P41DropPass} about itself must be true. {@code Main} passes the build
 * constants {@link NamePathRetired#PRESENT} and {@link NamePathRetired#B3_PRESENT} and never a literal, and each constant is true only while the tests that
 * prove it exist in the tree and are not disabled:
 * <ul>
 *   <li>{@code PRESENT}: {@code Rdr229NamePathRetiredPinTest} (the pin on the census) and {@code Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest}
 *       (the post-step-2 routing run), plus the post-step-2 and post-step-5 boot ITs;</li>
 *   <li>{@code B3_PRESENT}: the four classes that prove the completion check and the floor requirements.</li>
 * </ul>
 */
class NamePathRetiredWiringTest {

    private static final Path MAIN = Path.of("src/main/java/dev/nexus/service/Main.java");
    private static final Path TESTS = Path.of("src/test/java");

    static final List<String> PRESENT_PROOFS = List.of("Rdr229NamePathRetiredPinTest", "Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest",
        "Rdr229P40StageBReadGateIntegrationTest", "CompletionCheckPostDropBootTest");
    static final List<String> B3_PROOFS = List.of("CompletionBootWorkLatchedGatesTest", "CompletionCheckPostDropBootTest", "BootFloorReadsLatchAndRecordsTest",
        "PciReconcilerPostDropBootTest");

    private static String source(String className) throws IOException {
        try (Stream<Path> files = Files.walk(TESTS)) {
            List<Path> found = files.filter(f -> f.getFileName().toString().equals(className + ".java")).toList();
            return found.isEmpty() ? null : Files.readString(found.get(0));
        }
    }

    private static void requireProofs(String constant, List<String> classes) throws IOException {
        for (String c : classes) {
            String src = source(c);
            assertThat(src).as(constant + " is true, so " + c + " must be in the tree").isNotNull();
            assertThat(src).as(c + " proves " + constant + " and must not be disabled").doesNotContain("@Disabled");
        }
    }

    @Test
    void mainPassesTheConstantsNeverALiteral() throws IOException {
        String main = Files.readString(MAIN);
        String call = "new dev.nexus.service.datamove.P41DropPass.Builds(";
        int at = main.indexOf(call);
        assertThat(at).as("Main builds the drop pass's Builds").isGreaterThanOrEqualTo(0);
        String args = main.substring(at, main.indexOf(");", at));
        assertThat(args).as("Main passes NamePathRetired.present() and b3Present(), not true or false")
            .contains("NamePathRetired.present()").contains("NamePathRetired.b3Present()")
            .doesNotContain("true").doesNotContain("false");
        assertThat(main.indexOf("P41DropPass.Builds(", at + call.length())).as("one Builds in Main").isEqualTo(-1);
    }

    @Test
    void presentIsTrueOnlyWhileItsProofsAreInTheTreeAndEnabled() throws IOException {
        if (NamePathRetired.PRESENT) {
            requireProofs("NamePathRetired.PRESENT", PRESENT_PROOFS);
        }
        assertThat(NamePathRetired.present()).isEqualTo(NamePathRetired.PRESENT);
    }

    @Test
    void b3IsTrueOnlyWhileItsProofsAreInTheTreeAndEnabled() throws IOException {
        if (NamePathRetired.B3_PRESENT) {
            requireProofs("NamePathRetired.B3_PRESENT", B3_PROOFS);
        }
        assertThat(NamePathRetired.b3Present()).isEqualTo(NamePathRetired.B3_PRESENT);
    }

    @Test
    void theProofsTheB3ConstantNamesAreOnTheTree() throws IOException {
        // non-vacuity: the lists above are read from the tree, so a renamed class fails here and not by passing on an absent name
        for (String c : B3_PROOFS) {
            assertThat(source(c)).as(c + " exists").isNotNull();
        }
    }
}
