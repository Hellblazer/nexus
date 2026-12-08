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
 * {@link NamePathRetired#PRESENT} and {@link NamePathRetired#B3_PRESENT} reach the pass and the worker as one {@link NamePathRetired#builds()} ({@code Main.startDataMoves}
 * reads it once and starts both from it; {@code MainDataMoveWorkerBuildsTest} flips that source and checks both act on it, by behaviour; this test does not read Main's text), and each constant is true only while the tests that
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
     * REPORT MODE (CLAUDE.md rule (h): it reads test source text, so it is an accounting check). Owner: linda (the RDR-229 P4.1 combine lane). The incident it
     * answers: critique [54381] in fix round 2, the worker wiring gap (the pass was handed its Builds and the worker was not, and a constant that says "stage B
     * is present" had proofs nothing checked could run); the behaviour itself is {@code MainDataMoveWorkerBuildsTest}'s. It prints what it finds and fails nothing;
     * only Sam can make it enforce. A proof class counts when it is in the tree, nothing in it turns it off or excludes it from the default run
     * ({@link #NEVER_RUNS}), and it holds at least one test and one assertion. The report is proven by {@link #theReportSeesWhatCannotRunOrProvesNothing}.
     */
    static List<String> whyItDoesNotCount(String src) {
        List<String> why = new java.util.ArrayList<>();
        for (String off : NEVER_RUNS) {
            if (src.contains(off)) why.add("contains " + off);
        }
        if (!java.util.regex.Pattern.compile("@(Test|ParameterizedTest)\\b").matcher(src).find()) why.add("holds no test");
        if (!java.util.regex.Pattern.compile("assertThat\\(|assertEquals\\(|assertTrue\\(|assertThrows\\(|assertThatThrownBy\\(").matcher(src).find()) why.add("asserts nothing");
        return why;
    }

    /** One line per proof class that is missing or does not count, for the constant. */
    static List<String> findings(String constant, List<String> classes, java.util.function.Function<String, String> sourceOf) {
        List<String> found = new java.util.ArrayList<>();
        for (String c : classes) {
            String src = sourceOf.apply(c);
            if (src == null) {
                found.add(constant + ": proof class " + c + " is not in the tree");
            } else {
                for (String why : whyItDoesNotCount(src)) found.add(constant + ": " + c + " " + why);
            }
        }
        return found;
    }

    private static String sourceOrNull(String className) {
        try {
            return source(className);
        } catch (IOException e) {
            throw new java.io.UncheckedIOException(e);
        }
    }

    private static void report(String constant, boolean on, List<String> classes) {
        List<String> found = on ? findings(constant, classes, NamePathRetiredWiringTest::sourceOrNull) : List.of();
        System.out.println("NamePathRetiredWiringTest (report mode): " + constant + "=" + on + " proof classes examined=" + (on ? classes.size() : 0)
            + " findings=" + found.size());
        found.forEach(f -> System.out.println("NamePathRetiredWiringTest finding: " + f));
    }

    @Test
    void theReportSeesWhatCannotRunOrProvesNothing() {
        String good = "class X { @Test void t() { assertThat(1).isEqualTo(1); } }";
        assertThat(whyItDoesNotCount(good)).as("non-vacuity: a class that runs and asserts counts").isEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", "@EnabledIfSystemProperty(named=\"x\", matches=\"y\") @Test"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", "@Tag(\"integration\") @Test"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("assertThat(1)", "assumeTrue(false); assertThat(1)"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", "@Disabled @Test"))).isNotEmpty();
        assertThat(whyItDoesNotCount(good.replace("@Test", ""))).as("no test").contains("holds no test");
        assertThat(whyItDoesNotCount(good.replace("assertThat(1).isEqualTo(1)", ""))).as("no assertion").contains("asserts nothing");
        assertThat(findings("C", List.of("Gone", "Fine", "Off"), c -> switch (c) {
            case "Fine" -> good;
            case "Off" -> good.replace("@Test", "@Disabled @Test");
            default -> null;
        })).containsExactly("C: proof class Gone is not in the tree", "C: Off contains @Disabled");
        assertThat(findings("C", List.of("Fine"), c -> good)).as("a counting class reports nothing").isEmpty();
    }

    @Test
    void theOneBuildsIsTheConstants() {
        assertThat(NamePathRetired.builds()).isEqualTo(new P41DropPass.Builds(NamePathRetired.PRESENT, NamePathRetired.B3_PRESENT));
        // and the worker's grant reads exactly those two facts: both true or no grant
        assertThat(P41DropBuilds.declared(NamePathRetired.builds())).isEqualTo(NamePathRetired.PRESENT && NamePathRetired.B3_PRESENT);
    }

    @Test
    void presentAndB3ReportTheirProofs() {
        report("NamePathRetired.PRESENT", NamePathRetired.PRESENT, PRESENT_PROOFS);
        report("NamePathRetired.B3_PRESENT", NamePathRetired.B3_PRESENT, B3_PROOFS);
        assertThat(NamePathRetired.present()).isEqualTo(NamePathRetired.PRESENT);
        assertThat(NamePathRetired.b3Present()).isEqualTo(NamePathRetired.B3_PRESENT);
    }
}
