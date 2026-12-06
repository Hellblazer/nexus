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

    /** The text of the call that starts with {@code opening} in {@code main}: from it to its balanced closing parenthesis. */
    private static String callText(String main, String opening) {
        int at = main.indexOf(opening);
        assertThat(at).as("Main contains " + opening).isGreaterThanOrEqualTo(0);
        int open = main.indexOf('(', at + opening.length() - 1);
        int depth = 0;
        for (int i = open; i < main.length(); i++) {
            char c = main.charAt(i);
            if (c == '(') depth++;
            else if (c == ')' && --depth == 0) return main.substring(at, i + 1);
        }
        throw new AssertionError("unbalanced call at " + opening);
    }

    @Test
    void mainPassesTheOneBuildsToThePassAndToTheWorkerNeverALiteral() throws IOException {
        String main = Files.readString(MAIN);
        assertThat(main).as("Main builds no Builds of its own: the one source is NamePathRetired.builds()")
            .doesNotContain("Builds(").doesNotContain("P41DropPass.Builds");
        String pass = callText(main, "P41DropPass.startForEngine(");
        String worker = callText(main, "DataMoveWorker.create(");
        assertThat(pass).as("the drop pass gets the build's declaration").contains("NamePathRetired.builds()");
        assertThat(worker).as("the worker gets the SAME declaration, through the six-argument create").contains("NamePathRetired.builds()")
            .doesNotContain("true").doesNotContain("false");
        assertThat(main.split("NamePathRetired\\.builds\\(\\)", -1).length - 1).as("exactly the pass and the worker read it").isEqualTo(2);
    }

    @Test
    void theOneBuildsIsTheConstants() {
        assertThat(NamePathRetired.builds()).isEqualTo(new P41DropPass.Builds(NamePathRetired.PRESENT, NamePathRetired.B3_PRESENT));
        // and the worker's grant reads exactly those two facts: both true or no grant
        assertThat(P41DropBuilds.declared(NamePathRetired.builds())).isEqualTo(NamePathRetired.PRESENT && NamePathRetired.B3_PRESENT);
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
