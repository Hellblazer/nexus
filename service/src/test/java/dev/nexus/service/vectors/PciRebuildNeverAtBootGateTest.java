// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.19), Sam's rule of 2026-11-10 (no boot-time data migration) applied to the index rebuild job: it starts only when an
 * operator POSTs, never at boot and never on a schedule. {@code Main} binds the job so the route can reach it, and the reconciler's pass
 * takes a requested job up, so without this the rule would be prose. In {@code src/main}, the only code that may call {@code request} on a
 * {@link PciRebuildJob} is {@code PciRebuildHandler}, from the POST; {@code Main} only binds it.
 *
 * <p><b>Limits.</b> The scan is by text, as {@code ChashValidateNeverAtBootGateTest}'s is: it does not follow a job passed as a method
 * argument or reached through a call chain. The files that may name the job are few and listed, so a change that adds a user of it lands
 * on this list in review. It reports what it examined, and fails if it examined none.
 */
class PciRebuildNeverAtBootGateTest {

    private static final Path MAIN = Path.of("src", "main", "java");
    private static final String HANDLER = "PciRebuildHandler.java";

    /** Files that may name the job, each with why; only {@link #HANDLER} may call its {@code request}. */
    private static final java.util.Map<String, String> MAY_MENTION = java.util.Map.of(
        "PciRebuildJob.java", "the class itself",
        HANDLER, "the route: its POST is the one caller of request",
        "PciReindexPhase.java", "owns the job and carries a requested one out in the pass; it never requests one",
        "PciReconciler.java", "hands the phase's job to Main; never requests",
        "NexusService.java", "holds the job Main binds and hands it to the handler; never requests",
        "Main.java", "binds the job once at boot and sets its expiry (binding runs nothing)");

    private static final Pattern REQUEST_CALL = Pattern.compile("(?is)(rebuildJob\\w*\\s*(\\(\\s*\\))?|[jJ]ob\\w*\\s*(\\(\\s*\\))?)\\s*\\.\\s*request\\s*\\(");

    @Test
    void onlyTheRoutesPostRequestsTheRebuildJob() throws IOException {
        List<String> examined = new ArrayList<>();
        List<String> problems = new ArrayList<>();
        try (Stream<Path> files = Files.walk(MAIN)) {
            for (Path f : (Iterable<Path>) files.filter(p -> p.toString().endsWith(".java"))::iterator) {
                String name = f.getFileName().toString();
                String text = Files.readString(f);
                examined.add(name);
                if (!text.contains("PciRebuildJob") && !text.contains("rebuildJob")) {
                    continue;
                }
                if (!MAY_MENTION.containsKey(name)) {
                    problems.add(name + " names the rebuild job but is not on the list of files that may");
                    continue;
                }
                if (!name.equals(HANDLER) && !name.equals("PciRebuildJob.java") && REQUEST_CALL.matcher(code(text)).find()) {
                    problems.add(name + " calls request on the rebuild job: only the route's POST may");
                }
            }
        }
        assertThat(examined).as("non-vacuity: the scan read the main sources").hasSizeGreaterThan(200);
        assertThat(code(Files.readString(MAIN.resolve("dev/nexus/service/http").resolve(HANDLER)))).as("the one caller exists").contains(".request(");
        assertThat(problems).isEmpty();
    }

    /** A fresh job is not requested and a pass finds nothing to take: what a just-started engine holds. */
    @Test
    void aFreshJob_isNotRequested_andNothingIsTaken() {
        var job = new PciRebuildJob();
        assertThat(job.status()).as("no report: nothing was ever requested").isNull();
        assertThat(job.take()).isFalse();
    }

    /** The source of {@code text} with line and block comments removed, so a comment that names a call is not a call. */
    private static String code(String text) {
        return text.replaceAll("(?s)/\\*.*?\\*/", "").replaceAll("(?m)//.*$", "");
    }
}
