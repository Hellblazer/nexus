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
 * The callers of the engine's two conformant-name reads, {@code CollectionRegistration.modelOfConformantName} and
 * {@code CollectionRegistration.versionOfConformantName}, pinned (nexus-p2m1x.28, .37). The engine's collection-name
 * parse census ({@link CollectionParseGateTest}) counts string literals per file, not call sites, and both reads reuse
 * the one version regex, so they add no literal and that census cannot see them. RDR-229 P4.3 (nexus-p2m1x.37) kept
 * both as migration-source reads, each for a reason its pin below states. It lives in its own class because
 * {@code CollectionParseGateTest} is at the test file size cap.
 */
class NameModelReadCensusTest {

    private static final Pattern IMPORT_LINE = Pattern.compile("(?m)^\\s*import\\s[^;]*;");

    /**
     * Per-file declared count of calls to {@code CollectionRegistration.modelOfConformantName}, the engine's one
     * read of a model out of a collection name (nexus-p2m1x.28). A migration-source site, KEPT at RDR-229 P4.3
     * (nexus-p2m1x.37): when a re-embed job's source row is gone (a default cutover deletes it), only the source's
     * NAME survives in the job log, because {@code reembed_jobs} holds no source model, and
     * {@code TargetSelection.foreignOrigin} reads the model token from it to tell a sibling on another model from a
     * twin. Retiring it turns that case into "model unknown, refuse", which refuses a move that is accepted today
     * (a client-visible change), so it needs Sam's ruling or a new {@code reembed_jobs} column that cannot be
     * backfilled for existing jobs. It reuses the version regex, so the literal census in CollectionParseGateTest
     * does not count it; this pin does, in both directions.
     */
    private static final Map<String, Integer> NAME_MODEL_READ_CALLS = Map.of(
        "dev/nexus/service/reembed/TargetSelection.java", 1);

    /**
     * Per-file declared count of calls to {@code CollectionRegistration.versionOfConformantName}, the engine's one
     * read of a {@code vN} out of a collection name. Two migration-source callers, KEPT at RDR-229 P4.3
     * (nexus-p2m1x.37):
     * <ul>
     *   <li>{@code ReembedHandler.register} (two reads, the refusal of a target with no version and the upsert's
     *       {@code model_version}): {@code POST /v1/reembed/jobs} sends {@code target_collection} and no
     *       {@code model_version} (its body fields are the closed set {@code source_collection, target_collection,
     *       token_cap, keep_source, force_delete}; any other field is a 400), and every
     *       client since the verb shipped mints the target as {@code <type>__<owner>__<model>__v1}
     *       ({@code reembed_job.target_collection_name}), so the name is the only place the new row's version is
     *       sent. A D1 new row needs a version (Sam 2026-11-20); retiring the read needs a new request field and a
     *       client change, with the name read kept as the fallback for the clients already out;</li>
     *   <li>{@code CollectionRegistration.importModelVersion}: the ETL import of a row from an export that carries no
     *       {@code model_version} (another install or an older era), which has nothing else to read.</li>
     * </ul>
     */
    private static final Map<String, Integer> NAME_VERSION_READ_CALLS = Map.of(
        "dev/nexus/service/db/CollectionRegistration.java", 1,
        "dev/nexus/service/http/ReembedHandler.java", 2);

    /** Every use of the read's name: a qualified call, a bare call under a static import, a method reference. */
    private static final Pattern NAME_MODEL_READ = Pattern.compile("\\bmodelOfConformantName\\b");

    private static final Pattern NAME_VERSION_READ = Pattern.compile("\\bversionOfConformantName\\b");

    private static final Pattern DECLARED_AS_STRING_METHOD = Pattern.compile("String\\s+$");

    /**
     * Uses of {@code modelOfConformantName} outside comments, import lines and the declaration of the method itself
     * (the one preceded by its return type). A statically imported bare call and a method reference count, as a
     * qualified call does.
     */
    static int countNameModelReads(String rawSource) {
        return countReads(rawSource, NAME_MODEL_READ);
    }

    /** {@link #countNameModelReads} for {@code versionOfConformantName}. */
    static int countNameVersionReads(String rawSource) {
        return countReads(rawSource, NAME_VERSION_READ);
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

    /** The model-out-of-a-name read has exactly its declared callers (see {@link #NAME_MODEL_READ_CALLS}). */
    @Test
    void nameModelReads_areExactlyTheDeclaredMigrationSourceCallers() throws IOException {
        assertThat(NAME_MODEL_READ_CALLS).as("non-vacuity: a declared caller exists to find").isNotEmpty();
        assertThat(callersOf(NameModelReadCensusTest::countNameModelReads))
            .as("callers of modelOfConformantName: a new one is a new name-read site and needs a declared reason; "
                + "a removed one lowers this pin (nexus-p2m1x.28, kept at RDR-229 P4.3)")
            .isEqualTo(NAME_MODEL_READ_CALLS);
    }

    /** The version-out-of-a-name read has exactly its declared callers (see {@link #NAME_VERSION_READ_CALLS}). */
    @Test
    void nameVersionReads_areExactlyTheDeclaredMigrationSourceCallers() throws IOException {
        assertThat(NAME_VERSION_READ_CALLS).as("non-vacuity: a declared caller exists to find").isNotEmpty();
        assertThat(callersOf(NameModelReadCensusTest::countNameVersionReads))
            .as("callers of versionOfConformantName: a new one is a new name-read site and needs a declared reason; "
                + "a removed one lowers this pin (nexus-p2m1x.37, kept at RDR-229 P4.3)")
            .isEqualTo(NAME_VERSION_READ_CALLS);
    }

    @Test
    void nameVersionReadCount_seesQualifiedBareAndReferenceUses_butNotTheDeclarationCommentsOrImports() {
        String src = String.join("\n",
            "import static dev.nexus.service.db.CollectionRegistration.versionOfConformantName;",
            "// versionOfConformantName(commented)",
            "class A {",
            "    /** versionOfConformantName in javadoc */",
            "    public static String versionOfConformantName(String n) { return null; }",
            "    void q(String n) { CollectionRegistration.versionOfConformantName(n); }",
            "    void b(String n) { versionOfConformantName(n); }",
            "    void r() { java.util.function.Function<String, String> f = CollectionRegistration::versionOfConformantName; }",
            "    void m(String n) { modelOfConformantName(n); }",
            "}");
        assertThat(countNameVersionReads(src)).isEqualTo(3);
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
