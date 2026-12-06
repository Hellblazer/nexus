// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): who may reach {@code TaxonomyIdKey} and the four taxonomy classes that use it.
 *
 * <p>{@code TaxonomyIdKey} names a collection by its id column alone and assumes gate 3 holds: every row carries its id, and a label that
 * resolves to no id selects nothing. Only the boot floor guarantees that, because the engine serves the collection routes past it. A caller
 * that can run before the floor lifts (a migration or data move, an import or restore, a command-line tool) would read as if the latch held
 * while rows still carry names only. So the reachable set is closed: the five classes themselves, the construction in {@code NexusService},
 * and the route layer ({@code TaxonomyHandler}, {@code TenantDataRoutes}, {@code TopicRouteArm}). A file outside it that names one of them
 * fails here; a legitimate new caller past the boot floor is added to {@link #ALLOWED} with the reason in its review.
 *
 * <p>Comments and javadoc do not count (a {@code {@link}} is not a call); the scan is {@code Rdr229P35cIdReadersPinTest}'s, over
 * {@code src/main/java} with comments stripped. {@link #aReferenceFromAnOutsideFileIsFlagged} plants a reference and requires the scan to flag
 * it, so a scan that cannot fail is caught.
 */
class TaxonomyIdKeyReachabilityTest {

    private static final Path MAIN = Path.of("src", "main", "java");
    private static final String PKG = "dev/nexus/service/";

    /** The classes whose reachability is closed. */
    private static final Set<String> CLASSES = Set.of("TaxonomyIdKey", "TaxonomyRepository", "TaxonomyAnalytics", "TaxonomyRegistryReads",
        "TaxonomyCentroidRepository");

    /** The only files (relative to {@code dev/nexus/service/}) whose code may name one of {@link #CLASSES}. */
    private static final Set<String> ALLOWED = Set.of(
        "db/TaxonomyIdKey.java", "db/TaxonomyRepository.java", "db/TaxonomyAnalytics.java", "db/TaxonomyRegistryReads.java",
        "vectors/TaxonomyCentroidRepository.java",
        "NexusService.java",             // constructs the repositories
        "http/TaxonomyHandler.java", "http/TenantDataRoutes.java", "vectors/TopicRouteArm.java");   // the routes, behind the boot floor

    private static final Pattern NAMES = Pattern.compile("\\b(" + String.join("|", CLASSES) + ")\\b");

    /** The files of {@code sourcesByPath} (path relative to {@code dev/nexus/service/}, comment-stripped text) outside {@link #ALLOWED} that name a class. */
    static List<String> violations(Map<String, String> sourcesByPath) {
        List<String> out = new ArrayList<>();
        sourcesByPath.forEach((path, text) -> {
            var m = NAMES.matcher(text);
            if (!ALLOWED.contains(path) && m.find()) {
                out.add(path + " names " + m.group(1));
            }
        });
        return out;
    }

    private static Map<String, String> mainSources() throws IOException {
        Map<String, String> out = new TreeMap<>();
        Path base = MAIN.resolve(PKG);
        try (Stream<Path> walk = Files.walk(base)) {
            for (Path p : walk.filter(f -> f.toString().endsWith(".java")).toList()) {
                out.put(base.relativize(p).toString().replace('\\', '/'), EgressGuardCensus.stripComments(Files.readString(p)));
            }
        }
        return out;
    }

    @Test
    void onlyTheTaxonomyClassesAndTheirRoutesNameThem() throws IOException {
        Map<String, String> sources = mainSources();
        assertThat(sources.keySet()).as("the scan examined the whole main tree, and every allowlisted file exists").containsAll(ALLOWED);
        assertThat(sources.size()).as("files examined").isGreaterThan(200);
        assertThat(violations(sources)).as(
            "TaxonomyIdKey and the readers that use it assume gate 3 holds (every row carries its id; a label that names no id selects "
            + "nothing), which only the boot floor guarantees. A caller that can run before the floor lifts (a data move, an import or "
            + "restore, a command-line tool) would read as if the latch held. Add a file to ALLOWED only if it runs behind the boot floor.")
            .isEmpty();
    }

    @Test
    void everyAllowlistedFileStillNamesOneOfThem() throws IOException {
        Map<String, String> sources = mainSources();
        for (String path : ALLOWED) {
            assertThat(NAMES.matcher(sources.get(path)).find()).as("%s is allowlisted but names none of the classes: drop it", path).isTrue();
        }
    }

    @Test
    void aReferenceFromAnOutsideFileIsFlagged() {
        var planted = Map.of("datamove/SomeMove.java", "class SomeMove { Object k = TaxonomyIdKey.eq(null, null, null); }",
            "db/Unrelated.java", "class Unrelated { }");
        assertThat(violations(planted)).containsExactly("datamove/SomeMove.java names TaxonomyIdKey");
        assertThat(violations(Map.of("http/TaxonomyHandler.java", "class TaxonomyHandler { TaxonomyRepository r; }"))).isEmpty();
    }
}
