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
 * RDR-229 P4.1 (nexus-p2m1x.35, review 7f85e7be7f S1): what the engine tells {@link P41DropPass} about itself must be true. The build constants
 * {@link NamePathRetired#PRESENT} and {@link NamePathRetired#B3_PRESENT} reach the pass and the worker as one {@link NamePathRetired#builds()} ({@code Main}
 * passes it to both: {@code MainDataMoveWorkerBuildsTest} proves the worker's half by behaviour), and each constant is true only while the tests that
 * prove it exist in the tree and can run:
 * <ul>
 *   <li>{@code PRESENT}: {@code Rdr229NamePathRetiredPinTest} (the pin on the census) and {@code Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest}
 *       (the post-step-2 routing run), plus the post-step-2 and post-step-5 boot ITs;</li>
 *   <li>{@code B3_PRESENT}: the four classes that prove the completion check and the floor requirements.</li>
 * </ul>
 */
class NamePathRetiredWiringTest {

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

    /** What keeps a test class from running (or from proving anything) in the union and in CI's default run; the pom's {@code test.excluded.groups} default is integration and measurement. */
    static final List<String> NEVER_RUNS = List.of("@Disabled", "@EnabledIf", "@DisabledIf", "@EnabledOn", "@DisabledOn", "@EnabledFor", "@DisabledFor",
        "assumeTrue(", "assumeFalse(", "Assumptions.", "@Tag(\"integration\")", "@Tag(\"measurement\")");

    /**
     * Owner: the RDR-229 P4.1 lane (nexus-p2m1x.35). The incident it answers: review 7f85e7be7f S1, a constant that said "stage B is present" with no test proving
     * it, and review 0d32958a77 S4, a proof class that this check passed while it could not run. It stays an enforcing check, not a report: it guards a build
     * constant the irreversible drop reads, and it only ever fails while that constant is true. A proof class counts when it is in the tree, nothing in it turns it
     * off or excludes it from the default run ({@link #NEVER_RUNS}), and it holds at least one test and one assertion.
     */
    /** Why {@code src} does not count as a proof: empty when it does. */
    static List<String> whyItDoesNotCount(String src) {
        List<String> why = new java.util.ArrayList<>();
        for (String off : NEVER_RUNS) {
            if (src.contains(off)) why.add("contains " + off);
        }
        if (!java.util.regex.Pattern.compile("@(Test|ParameterizedTest)\\b").matcher(src).find()) why.add("holds no test");
        if (!java.util.regex.Pattern.compile("assertThat\\(|assertEquals\\(|assertTrue\\(|assertThrows\\(|assertThatThrownBy\\(").matcher(src).find()) why.add("asserts nothing");
        return why;
    }

    private static void requireProofs(String constant, List<String> classes) throws IOException {
        for (String c : classes) {
            String src = source(c);
            assertThat(src).as(constant + " is true, so " + c + " must be in the tree").isNotNull();
            assertThat(whyItDoesNotCount(src)).as(c + " proves " + constant + " and must run and assert").isEmpty();
        }
    }

    @Test
    void theProofCheckRefusesWhatCannotRunOrProveNothing() {
        String good = "class X { @Test void t() { assertThat(1).isEqualTo(1); } }";
        assertThat(whyItDoesNotCount(good)).as("non-vacuity: a class that runs and asserts counts").isEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", "@EnabledIfSystemProperty(named=\"x\", matches=\"y\") @Test"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", "@Tag(\"integration\") @Test"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("assertThat(1)", "assumeTrue(false); assertThat(1)"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", "@Disabled @Test"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", ""))).as("no test").contains("holds no test");
        assertThat(whyItDoesNotCount(good.replace("assertThat(1).isEqualTo(1)", ""))).as("no assertion").contains("asserts nothing");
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
