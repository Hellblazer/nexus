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
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): who may reach the aspect, highlight and pipeline writers.
 *
 * <p>These writers name a collection by its id column alone and arbitrate an aspect upsert on the id key
 * ({@code idx_doc_aspects_id_source_path_uq}, built by the id unique index pass, which gate 3 requires). An engine that ran one before gate 3 would
 * meet 42P10 (no such arbiter index) and rows that carry names only. Only the boot floor guarantees the latch, because it refuses {@code /v1/aspects}
 * and {@code /v1/pipeline} until gate 3 holds. So the writers are reachable from the route layer alone: {@code AspectHandler} and
 * {@code PipelineHandler}, wired by {@code TenantDataRoutes} behind the floor, and constructed by {@code NexusService}. The aspect queue drain
 * ({@code AspectQueueDrain}) moves rows of the retired queue table into tuples and never calls them; nothing else on a schedule or boot path does.
 *
 * <p>Two scans over {@code src/main/java} with comments stripped: the class names (a file outside the set that names one of the three classes fails),
 * and the writer methods by call (the ten verbs, callable only from the handler and the repository itself). A third pins the floor: the two route
 * families are in {@code BootFloorFilter}'s refused prefixes, their contexts take the {@code authFilter} list, and that list holds the floor filter.
 * {@link #aReferenceFromAnOutsideFileIsFlagged} plants references and requires the scans to flag them.
 */
class AspectWritersReachabilityTest {

    private static final Path MAIN = Path.of("src", "main", "java");
    private static final String PKG = "dev/nexus/service/";

    private static final Set<String> CLASSES = Set.of("AspectRepository", "PipelineRepository", "AspectDocIdReplace");

    /** The files (relative to {@code dev/nexus/service/}) that may name one of {@link #CLASSES}, and why. */
    private static final Map<String, String> ALLOWED = Map.ofEntries(
        Map.entry("db/AspectRepository.java", "the class"),
        Map.entry("db/PipelineRepository.java", "the class"),
        Map.entry("db/AspectDocIdReplace.java", "the class"),
        Map.entry("NexusService.java", "constructs the repositories"),
        Map.entry("http/AspectHandler.java", "the /v1/aspects routes, behind the boot floor"),
        Map.entry("http/PipelineHandler.java", "the /v1/pipeline routes, behind the boot floor"),
        Map.entry("http/TenantDataRoutes.java", "wires the two handlers under authFilter"),
        // AspectDocIdReplace's pure statics, not writers of the store: a comparator and a staged-table dedupe (a tenant restore, behind /v1/tenant)
        Map.entry("db/TenantImportLoad.java", "AspectDocIdReplace.dedupeStaged: deletes from the STAGING table only"),
        Map.entry("db/CollectionRehomeScope.java", "AspectDocIdReplace.beats: a comparator"),
        Map.entry("db/CatalogRepository.java", "AspectDocIdReplace.beats: a comparator"));

    private static final Pattern NAMES = Pattern.compile("\\b(" + String.join("|", CLASSES) + ")\\b");

    /** The aspect and highlight verbs, and the pipeline repository's writers by their distinctive names. */
    private static final Pattern WRITER_CALL = Pattern.compile("\\.\\s*(upsertAspect|importAspect|importAspectsBatch|upsertHighlight|importHighlight"
        + "|importHighlightsBatch|setSalientSentences|setSalientSentencesByKey|renameAspectCollection|renameHighlightsCollection"
        + "|resolveRenameCollisions)\\s*\\(");

    private static final Set<String> CALLERS = Set.of("db/AspectRepository.java", "http/AspectHandler.java");

    static List<String> classViolations(Map<String, String> sourcesByPath) {
        List<String> out = new ArrayList<>();
        sourcesByPath.forEach((path, text) -> {
            var m = NAMES.matcher(text);
            if (!ALLOWED.containsKey(path) && m.find()) {
                out.add(path + " names " + m.group(1));
            }
        });
        return out;
    }

    static List<String> callViolations(Map<String, String> sourcesByPath) {
        List<String> out = new ArrayList<>();
        sourcesByPath.forEach((path, text) -> {
            var m = WRITER_CALL.matcher(text);
            if (!CALLERS.contains(path) && m.find()) {
                out.add(path + " calls " + m.group(1));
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
    void onlyTheRepositoriesAndTheirRoutesNameThem() throws IOException {
        Map<String, String> sources = mainSources();
        assertThat(sources.keySet()).as("the scan examined the whole main tree, and every allowlisted file exists").containsAll(ALLOWED.keySet());
        assertThat(sources.size()).as("files examined").isGreaterThan(200);
        assertThat(classViolations(sources)).as(
            "the aspect, highlight and pipeline writers assume gate 3 holds (the id arbiter index exists, every row carries its id), which only the "
            + "boot floor guarantees. A caller that can run before the floor lifts (the queue drain, a data move, an import or restore, a "
            + "command-line tool) would meet 42P10. Add a file to ALLOWED only if it runs behind the boot floor.").isEmpty();
    }

    @Test
    void onlyTheHandlerCallsTheWriterVerbs() throws IOException {
        Map<String, String> sources = mainSources();
        assertThat(sources.get("http/AspectHandler.java")).as("non-vacuity: the handler does call them").containsPattern(WRITER_CALL);
        assertThat(callViolations(sources)).as("a writer verb called from a file other than the handler and the repository").isEmpty();
    }

    @Test
    void theRouteFamiliesAreBehindTheBootFloor() throws IOException {
        Map<String, String> sources = mainSources();
        String filter = sources.get("http/BootFloorFilter.java");
        assertThat(filter).as("the floor refuses the aspect routes until gate 3 holds").contains("\"/v1/aspects\"").contains("\"/v1/pipeline\"");
        String routes = sources.get("http/TenantDataRoutes.java");
        assertThat(routes).contains("createContext(\"/v1/aspects\", new AspectHandler(aspectRepo)).getFilters().addAll(authFilter)")
            .contains("createContext(\"/v1/pipeline\", new PipelineHandler(pipelineRepo)).getFilters().addAll(authFilter)");
        assertThat(sources.get("NexusService.java")).as("authFilter carries the floor filter after authentication")
            .containsPattern("authFilter\\s*=\\s*List\\.of\\(new AuthFilter\\([^;]*new dev\\.nexus\\.service\\.http\\.BootFloorFilter\\(");
        assertThat(sources.get("db/AspectQueueDrain.java")).as("the drain moves queue rows into tuples and never calls the writers")
            .doesNotContain("AspectRepository").doesNotContainPattern(WRITER_CALL);
    }

    @Test
    void aReferenceFromAnOutsideFileIsFlagged() {
        var planted = Map.of("datamove/SomeMove.java", "class SomeMove { void f(AspectRepository r) { r.upsertAspect(null, null); } }",
            "db/Unrelated.java", "class Unrelated { }");
        assertThat(classViolations(planted)).containsExactly("datamove/SomeMove.java names AspectRepository");
        assertThat(callViolations(planted)).containsExactly("datamove/SomeMove.java calls upsertAspect");
        assertThat(classViolations(Map.of("http/AspectHandler.java", "class H { AspectRepository r; }"))).isEmpty();
        assertThat(callViolations(Map.of("http/AspectHandler.java", "class H { void f() { repo.upsertAspect(t, b); } }"))).isEmpty();
    }
}
