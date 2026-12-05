// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * The callers of {@code CollectionRegistration.modelOfConformantName}, pinned at ZERO (nexus-p2m1x.28, RDR-229 P4.3 nexus-p2m1x.37). The
 * method read the model token out of a re-embed job's source name, for a source row a default cutover had deleted. Sam ruled on 2026-12-05
 * (ask {@code rdr229-p43-engine-reads}, choice 2) that the read be retired properly: {@code reembed_jobs.source_embedding_model} records the
 * model when the job starts, a data move backfills older rows, and {@code TargetSelection.foreignOrigin} reads the column. The method is deleted,
 * so a new caller cannot compile; this class keeps the pin so a reintroduction under the same name (or a statically imported copy) is a finding,
 * not a quiet return. The engine's collection-name parse census ({@link CollectionParseGateTest}) counts string literals per file, not call sites,
 * so it could not see such a read. This class lives apart from it because {@code CollectionParseGateTest} is at the test file size cap.
 */
class NameModelReadCensusTest {

    private static final Pattern IMPORT_LINE = Pattern.compile("(?m)^\\s*import\\s[^;]*;");

    /** Per-file declared count of uses of {@code modelOfConformantName}: none, the read is retired (RDR-229 P4.3). */
    private static final Map<String, Integer> NAME_MODEL_READ_CALLS = Map.of();

    /** Every use of the read's name: a qualified call, a bare call under a static import, a method reference. */
    private static final Pattern NAME_MODEL_READ = Pattern.compile("\\bmodelOfConformantName\\b");

    private static final Pattern DECLARED_AS_STRING_METHOD = Pattern.compile("String\\s+$");

    /**
     * Uses of {@code modelOfConformantName} outside comments, import lines and the declaration of the method itself
     * (the one preceded by its return type). A statically imported bare call and a method reference count, as a
     * qualified call does.
     */
    static int countNameModelReads(String rawSource) {
        return countReads(rawSource, NAME_MODEL_READ);
    }

    private static int countReads(String rawSource, Pattern read) {
        String blanked = IMPORT_LINE.matcher(CollectionParseGateTest.blankComments(rawSource)).replaceAll(m -> " ".repeat(m.group().length()));
        Matcher m = read.matcher(blanked);
        int n = 0;
        while (m.find()) {
            if (!DECLARED_AS_STRING_METHOD.matcher(blanked.substring(Math.max(0, m.start() - 12), m.start())).find()) {
                n++;
            }
        }
        return n;
    }

    private static Map<String, Integer> callersOf(java.util.function.ToIntFunction<String> counter) throws IOException {
        Path root = Path.of("src", "main", "java");
        Map<String, Integer> actual = new TreeMap<>();
        try (Stream<Path> files = Files.walk(root)) {
            List<Path> javaFiles = files.filter(p -> p.toString().endsWith(".java")).toList();
            assertThat(javaFiles.size()).as("non-vacuity: the walk saw the tree").isGreaterThan(0);
            for (Path p : javaFiles) {
                int n = counter.applyAsInt(Files.readString(p));
                if (n > 0) actual.put(root.relativize(p).toString().replace(java.io.File.separatorChar, '/'), n);
            }
        }
        return actual;
    }

    /** Nothing in the engine reads a model out of a collection name (see {@link #NAME_MODEL_READ_CALLS}). */
    @Test
    void nameModelReads_areRetired_noCallerRemains() throws IOException {
        assertThat(callersOf(NameModelReadCensusTest::countNameModelReads))
            .as("callers of modelOfConformantName: the read was retired at RDR-229 P4.3 (a job row records its source's model); "
                + "a new one is a new name-read site, and the column is the source of that model")
            .isEqualTo(NAME_MODEL_READ_CALLS);
    }

    @Test
    void nameModelReadCount_seesQualifiedBareAndReferenceUses_butNotTheDeclarationCommentsOrImports() {
        String src = String.join("\n",
            "import static dev.nexus.service.db.CollectionRegistration.modelOfConformantName;",
            "// modelOfConformantName(commented)",
            "class A {",
            "    /** modelOfConformantName in javadoc */",
            "    public static String modelOfConformantName(String n) { return null; }",
            "    void q(String n) { CollectionRegistration.modelOfConformantName(n); }",
            "    void b(String n) { modelOfConformantName(n); }",
            "    void r() { java.util.function.Function<String, String> f = CollectionRegistration::modelOfConformantName; }",
            "}");
        assertThat(countNameModelReads(src)).isEqualTo(3);
    }
}
