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
 * <p>Two scans over {@code src/main/java} with comments stripped: the class names (a file outside the set that names one of the three classes fails;
 * the three files allow-listed for {@code AspectDocIdReplace}'s pure statics may name it only as {@code AspectDocIdReplace.beats} or
 * {@code AspectDocIdReplace.dedupeStaged}, so the allowance is per member), and the writer methods by call: the {@link #ASPECT_VERBS aspect, highlight and
 * promotion verbs} (17), callable only from {@code AspectHandler} and {@code AspectRepository}, and the {@link #PIPELINE_VERBS pipeline writers} (11),
 * callable only from {@code PipelineHandler} and {@code PipelineRepository} ({@code PipelineRepository.create} is too common a name to scan; the class scan
 * covers it). A third pins the floor: the two route families are in {@code BootFloorFilter}'s refused prefixes, their contexts take the {@code authFilter}
 * list, and that list holds the floor filter. {@link #aReferenceFromAnOutsideFileIsFlagged} and the tests after it plant references and require the scans
 * to flag them; {@link #everyScannedVerbIsDeclaredByItsRepository} requires every verb to be a real method.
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
        // AspectDocIdReplace's pure statics, not writers of the store: a comparator and a staged-table dedupe (a tenant restore, behind /v1/tenant);
        // these three may name only PURE_STATICS of it (classViolations)
        Map.entry("db/TenantImportLoad.java", "AspectDocIdReplace.dedupeStaged: deletes from the STAGING table only"),
        Map.entry("db/CollectionRehomeScope.java", "AspectDocIdReplace.beats: a comparator"),
        Map.entry("db/CatalogRepository.java", "AspectDocIdReplace.beats: a comparator"));

    /** The members of {@code AspectDocIdReplace} that {@link #PURE_STATIC_USERS} may reference, and nothing else of the three classes. */
    private static final Set<String> PURE_STATICS = Set.of("beats", "dedupeStaged");

    /** The allow-listed files whose allowance is the {@link #PURE_STATICS} alone, not the class. */
    private static final Set<String> PURE_STATIC_USERS = Set.of("db/TenantImportLoad.java", "db/CollectionRehomeScope.java", "db/CatalogRepository.java");

    private static final Pattern NAMES = Pattern.compile("\\b(" + String.join("|", CLASSES) + ")\\b");
    private static final Pattern PURE_STATIC_USE = Pattern.compile("\\s*\\.\\s*(" + String.join("|", PURE_STATICS) + ")\\b");
    private static final Pattern MEMBER = Pattern.compile("\\s*\\.\\s*(\\w+)");

    /** The aspect, highlight and promotion verbs of {@code AspectRepository}, and the writing statics of {@code AspectDocIdReplace} it calls. */
    private static final List<String> ASPECT_VERBS = List.of("upsertAspect", "importAspect", "importAspectsBatch", "deleteAspect", "upsertHighlight",
        "importHighlight", "importHighlightsBatch", "deleteHighlight", "setSalientSentences", "setSalientSentencesByKey", "renameAspectCollection",
        "renameHighlightsCollection", "recordPromotion", "importPromotionRow", "importPromotionBatch", "resolveRenameCollisions", "dropSiblings");

    /** The writers of {@code PipelineRepository} by their distinctive names ({@code create} is left to the class scan). */
    private static final List<String> PIPELINE_VERBS = List.of("updateProgress", "storeExtractionMeta", "markCompleted", "markFailed", "writePages",
        "writeChunks", "markUploaded", "resetUploaded", "clearOrphanWal", "deletePipeline", "deleteForCollection");

    private static final Pattern ASPECT_CALL = Pattern.compile("\\.\\s*(" + String.join("|", ASPECT_VERBS) + ")\\s*\\(");

    /** {@code MoveFailureRecords.markFailed} (the data move's failure record) shares a name with the pipeline writer and is another class's static. */
    private static final Pattern PIPELINE_CALL = Pattern.compile("(?<!MoveFailureRecords)\\.\\s*(" + String.join("|", PIPELINE_VERBS) + ")\\s*\\(");

    private static final Set<String> ASPECT_CALLERS = Set.of("db/AspectRepository.java", "http/AspectHandler.java");
    private static final Set<String> PIPELINE_CALLERS = Set.of("db/PipelineRepository.java", "http/PipelineHandler.java");

    static List<String> classViolations(Map<String, String> sourcesByPath) {
        List<String> out = new ArrayList<>();
        sourcesByPath.forEach((path, text) -> {
            var m = NAMES.matcher(text);
            if (!ALLOWED.containsKey(path)) {
                if (m.find()) out.add(path + " names " + m.group(1));
            } else if (PURE_STATIC_USERS.contains(path)) {
                while (m.find()) {
                    String name = m.group(1);
                    if (name.equals("AspectDocIdReplace") && !isImport(text, m.start()) && PURE_STATIC_USE.matcher(text).region(m.end(), text.length()).lookingAt()) {
                        continue;
                    }
                    var member = MEMBER.matcher(text).region(m.end(), text.length());
                    out.add(path + " names " + name + (!isImport(text, m.start()) && member.lookingAt() ? "." + member.group(1) : ""));
                }
            }
        });
        return out;
    }

    /** Whether the name at {@code at} is on an {@code import} line (a static import hides the member from the call site). */
    private static boolean isImport(String text, int at) {
        int lineStart = text.lastIndexOf('\n', at - 1) + 1;
        return text.substring(lineStart, at).stripLeading().startsWith("import ");
    }

    static List<String> callViolations(Map<String, String> sourcesByPath) {
        List<String> out = new ArrayList<>();
        sourcesByPath.forEach((path, text) -> {
            var a = ASPECT_CALL.matcher(text);
            if (!ASPECT_CALLERS.contains(path) && a.find()) {
                out.add(path + " calls " + a.group(1));
            }
            var p = PIPELINE_CALL.matcher(text);
            if (!PIPELINE_CALLERS.contains(path) && p.find()) {
                out.add(path + " calls " + p.group(1));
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
        assertThat(sources.get("http/AspectHandler.java")).as("non-vacuity: the aspect handler does call its verbs").containsPattern(ASPECT_CALL);
        assertThat(sources.get("http/PipelineHandler.java")).as("non-vacuity: the pipeline handler does call its verbs").containsPattern(PIPELINE_CALL);
        assertThat(callViolations(sources)).as("a writer verb called from a file other than its handler and its repository").isEmpty();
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
            .doesNotContain("AspectRepository").doesNotContainPattern(ASPECT_CALL);
    }

    /** Non-vacuity of the verb lists: each verb is declared (public or static) by the repository it is scanned for, and every handler call is one of them. */
    @Test
    void everyScannedVerbIsDeclaredByItsRepository() throws IOException {
        Map<String, String> sources = mainSources();
        assertThat(ASPECT_VERBS).as("the class doc counts them").hasSize(17);
        assertThat(PIPELINE_VERBS).as("the class doc counts them").hasSize(11);
        for (String verb : ASPECT_VERBS) {
            assertThat(declares(sources.get("db/AspectRepository.java"), verb) || declares(sources.get("db/AspectDocIdReplace.java"), verb))
                .as(verb + " is declared by AspectRepository or AspectDocIdReplace").isTrue();
        }
        for (String verb : PIPELINE_VERBS) {
            assertThat(declares(sources.get("db/PipelineRepository.java"), verb)).as(verb + " is declared by PipelineRepository").isTrue();
        }
    }

    private static boolean declares(String text, String verb) {
        return Pattern.compile("\\b(public|static)\\b[^;=(){}]*\\b" + verb + "\\s*\\(").matcher(text).find();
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

    /**
     * The three files allow-listed for AspectDocIdReplace's pure statics may name that class only as {@code AspectDocIdReplace.beats} or
     * {@code AspectDocIdReplace.dedupeStaged}; any other member of it, a bare mention, or either repository is flagged, so the allowance is per
     * member and not per file.
     */
    @Test
    void anAllowListedFileMayReferenceOnlyThePureStatics() {
        assertThat(classViolations(Map.of(
            "db/CatalogRepository.java", "class C { boolean f() { return AspectDocIdReplace.beats(a, b); } }",
            "db/CollectionRehomeScope.java", "class R { boolean f() { return AspectDocIdReplace . beats(a, b); } }",
            "db/TenantImportLoad.java", "class T { void f() { n = AspectDocIdReplace.dedupeStaged(ctx, t, true); } }")))
            .as("the two pure statics are the allowance").isEmpty();
        assertThat(classViolations(Map.of("db/CatalogRepository.java", "class C { void f() { AspectDocIdReplace.dropSiblings(ctx, t, c, i, d, p); } }")))
            .containsExactly("db/CatalogRepository.java names AspectDocIdReplace.dropSiblings");
        assertThat(classViolations(Map.of("db/TenantImportLoad.java", "class T { void f() { AspectDocIdReplace.reconcileImport(ctx, t, m, r); } }")))
            .containsExactly("db/TenantImportLoad.java names AspectDocIdReplace.reconcileImport");
        assertThat(classViolations(Map.of("db/CollectionRehomeScope.java", "class R { AspectRepository repo; }")))
            .containsExactly("db/CollectionRehomeScope.java names AspectRepository");
        assertThat(classViolations(Map.of("db/CatalogRepository.java", "import static x.AspectDocIdReplace.beats; class C { }")))
            .as("a static import hides the member from the call site").hasSize(1);
        assertThat(classViolations(Map.of("db/CatalogRepository.java",
            "class C { void f() { AspectDocIdReplace.beats(a, b); AspectDocIdReplace.dropSiblings(ctx, t, c, i, d, p); } }")))
            .as("an allowed use beside a forbidden one in the same file").containsExactly("db/CatalogRepository.java names AspectDocIdReplace.dropSiblings");
    }

    /**
     * The scan names the aspect-side verbs the first version left out (the deletes, the promotion writers, the doc-id statics) and the pipeline
     * repository's writers; each family is callable from its own handler and repository only.
     */
    @Test
    void everyWriterVerbIsScannedAndEachFamilyHasItsOwnCallers() {
        List<String> aspectVerbs = List.of("deleteAspect", "deleteHighlight", "recordPromotion", "importPromotionRow", "importPromotionBatch", "dropSiblings");
        List<String> pipelineVerbs = List.of("updateProgress", "storeExtractionMeta", "markCompleted", "markFailed", "writePages", "writeChunks",
            "markUploaded", "resetUploaded", "clearOrphanWal", "deletePipeline", "deleteForCollection");
        for (String verb : aspectVerbs) {
            var planted = Map.of("datamove/SomeMove.java", "class SomeMove { void f(Object r) { r." + verb + "(null); } }");
            assertThat(callViolations(planted)).as(verb).containsExactly("datamove/SomeMove.java calls " + verb);
            assertThat(callViolations(Map.of("http/AspectHandler.java", "class H { void f() { repo." + verb + "(t); } }"))).as(verb + " from its handler").isEmpty();
            assertThat(callViolations(Map.of("http/PipelineHandler.java", "class H { void f() { repo." + verb + "(t); } }")))
                .as(verb + " from the other family's handler").containsExactly("http/PipelineHandler.java calls " + verb);
        }
        for (String verb : pipelineVerbs) {
            var planted = Map.of("datamove/SomeMove.java", "class SomeMove { void f(Object r) { r." + verb + "(null); } }");
            assertThat(callViolations(planted)).as(verb).containsExactly("datamove/SomeMove.java calls " + verb);
            assertThat(callViolations(Map.of("http/PipelineHandler.java", "class H { void f() { repo." + verb + "(t); } }"))).as(verb + " from its handler").isEmpty();
            assertThat(callViolations(Map.of("http/AspectHandler.java", "class H { void f() { repo." + verb + "(t); } }")))
                .as(verb + " from the other family's handler").containsExactly("http/AspectHandler.java calls " + verb);
        }
        assertThat(callViolations(Map.of("datamove/DataMoveFailureHandler.java", "class D { boolean f() { return MoveFailureRecords.markFailed(ctx, l, n, r); } }")))
            .as("a same-named static of another class is not the pipeline writer").isEmpty();
    }
}
