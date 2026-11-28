// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * {@code PgContainerHelper.runSqlText} runs any text it is given as one simple-query string, and it is package-private so
 * {@link SeedFile} can reach it. Its callers are therefore a census (nexus-clfse.2): exactly {@code replayPart}, which feeds it a
 * product changeset's text, and {@link SeedFile#load}, which feeds it the seed resource. A third caller in the package would be a
 * second place SQL text reaches the server unseen by the raw-SQL gates, so it fails here until it is named.
 */
class RunSqlTextCallersTest {

    private static final Path TEST_ROOT = Path.of("src", "test", "java");

    /** The call sites, as the stripped source line, per file name. Declarations, comments and javadoc are not call sites. */
    static Map<String, List<String>> callSites(Map<String, String> sources) {
        Map<String, List<String>> out = new TreeMap<>();
        sources.forEach((file, text) -> {
            for (String raw : text.split("\n")) {
                String line = raw.strip();
                if (line.startsWith("//") || line.startsWith("*") || line.startsWith("/*")) continue;
                if (!line.contains("runSqlText(")) continue;
                if (line.matches("(?:private |public |static )*List<String> runSqlText\\(.*")) continue;
                out.computeIfAbsent(file, k -> new ArrayList<>()).add(line);
            }
        });
        return out;
    }

    static final Map<String, List<String>> EXPECTED = Map.of(
        "PgContainerHelper.java", List.of("return runSqlText(conn, edit.apply(changesetText(changelog, changesetId, part)));"),
        "SeedFile.java", List.of("return PgContainerHelper.runSqlText(conn, text());"));

    private static Map<String, String> testTree() throws IOException {
        Map<String, String> out = new TreeMap<>();
        try (Stream<Path> files = Files.walk(TEST_ROOT)) {
            for (Path p : (Iterable<Path>) files.filter(f -> f.toString().endsWith(".java"))::iterator) {
                if (p.getFileName().toString().equals("RunSqlTextCallersTest.java")) continue;   // this census names the calls it looks for
                out.put(p.getFileName().toString(), Files.readString(p));
            }
        }
        return out;
    }

    @Test
    void runSqlTextIsCalledByReplayPartAndSeedFileLoadOnly() throws IOException {
        Map<String, String> tree = testTree();
        assertThat(tree.size()).as("the scan reached the test tree").isGreaterThan(500);
        assertThat(tree).containsKeys("PgContainerHelper.java", "SeedFile.java");
        assertThat(callSites(tree)).isEqualTo(EXPECTED);
    }

    @Test
    void aThirdCallerIsReported() {
        Map<String, String> planted = Map.of(
            "PgContainerHelper.java", "    static List<String> runSqlText(Connection c, String s) {\n        return runSqlText(conn, edit.apply(changesetText(changelog, changesetId, part)));\n",
            "Rogue.java", "    void x() { PgContainerHelper.runSqlText(conn, \"anything\"); }\n",
            "Quiet.java", "    // runSqlText(conn, text) is only named in a comment\n    * runSqlText(conn, text)\n");
        assertThat(callSites(planted)).containsOnlyKeys("PgContainerHelper.java", "Rogue.java");
        assertThat(callSites(planted).get("Rogue.java")).hasSize(1);
    }
}
