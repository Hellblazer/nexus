// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.Rdr229P40bRoutes.NotRead;
import dev.nexus.service.Rdr229P40bRoutes.Prefix;
import dev.nexus.service.Rdr229P40bRoutes.Read;
import dev.nexus.service.Rdr229P40bRoutes.Router;
import dev.nexus.service.Rdr229P40bRoutes.Table;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Pattern;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the enumeration half of the merge gate (Sam, T2 {@code nexus/sam-ruling-rdr229-p40b-merge-gate-2026-12-05}):
 * the read routes the boot IT {@code Rdr229P40StageBReadGateIntegrationTest} calls are the engine's read routes, read from its route registration
 * ({@link Rdr229P40bRoutes#router}: every {@code createContext} and the {@code case} and {@code op.equals} routes of its handler), not from memory.
 *
 * <p>Against that universe, {@code rdr229/p40b-routes.tsv} is a partition: every dispatched path is a READ row (the IT calls it), a NOT_READ row
 * (a write, an admin job, a probe, a route that cannot be driven here, each with its category and reason) or under a NOT_READ_PREFIX family; no path is
 * two of them; every row names a dispatched path (or, for a READ row below a case label, a path literal a handler source holds); and a route a developer
 * adds fails here until someone says whether it reads. The T2-store families the prefix rows exclude are checked, not trusted: their handler and
 * repository sources name no table of the drop list.
 *
 * <p>Non-vacuity: the counts the scan found are floored and printed, so a scan that read nothing is a failure, not a pass.
 */
class Rdr229P40StageBReadRouteEnumerationTest {

    private static final Set<String> CATEGORIES = Set.of("write", "admin", "gap", "t2-store", "auth", "probe", "direct");

    /** The tables of the drop list (RDR-229 P4.1: the 15 tables whose name columns drop, and the registry), as the jOOQ constants name them. */
    private static final Pattern DROP_LIST_TABLE = Pattern.compile("\\b(CHUNKS|TAXONOMY_CENTROIDS|CATALOG_DOCUMENT_CHUNKS|CHUNK_ORPHANED_AT|DOCUMENT_ASPECTS"
        + "|TOPICS|TAXONOMY_META|DOCUMENT_HIGHLIGHTS|CANARY_QUERY_RING|ASPECT_EXTRACTION_QUEUE|PDF_PIPELINE|TOPIC_ASSIGNMENTS|CATALOG_DOCUMENTS"
        + "|CHASH_REMAP|REEMBED_JOBS|CATALOG_COLLECTIONS)\\b|\"(?:nexus\\.)?(?:chunks|taxonomy_centroids|catalog_document_chunks|chunk_orphaned_at|document_aspects"
        + "|topics|taxonomy_meta|document_highlights|canary_query_ring|aspect_extraction_queue|pdf_pipeline|topic_assignments|catalog_documents"
        + "|chash_remap|reembed_jobs|catalog_collections)\"");

    /** Handler and repository sources of the T2-store families the prefix rows exclude, under the engine package. */
    private static final Map<String, List<String>> T2_FAMILY_SOURCES = Map.of(
        "/v1/memory", List.of("http/MemoryHandler.java", "db/MemoryRepository.java", "db/MemoryImports.java"),
        "/v1/plans", List.of("http/PlanHandler.java", "db/PlanRepository.java"),
        "/v1/t1", List.of("http/ScratchHandler.java", "db/ScratchRepository.java"),
        "/v1/tuples", List.of("http/TupleHandler.java"),
        "/v1/identity", List.of("http/IdentityHandler.java", "db/IdentityRepository.java"),
        "/v1/group", List.of("http/GroupHandler.java"));

    private static boolean covered(String path, Set<String> read, Set<String> notRead, List<Prefix> prefixes) {
        return read.contains(path) || notRead.contains(path) || underPrefix(path, prefixes);
    }

    private static boolean underPrefix(String path, List<Prefix> prefixes) {
        return prefixes.stream().anyMatch(p -> path.equals(p.prefix()) || path.startsWith(p.prefix() + "/"));
    }

    @Test
    void everyDispatchedRouteIsAReadRowANotReadRowOrUnderAFamily_andEveryRowNamesARoute() throws IOException {
        Router router = Rdr229P40bRoutes.router();
        Table table = Rdr229P40bRoutes.table();
        Set<String> dispatched = router.paths();
        Set<String> read = new TreeSet<>();
        table.reads().forEach(r -> read.add(r.path()));
        Set<String> notRead = new TreeSet<>();
        table.notReads().forEach(n -> notRead.add(n.path()));

        System.err.printf("p40b_route_census contexts=%d factory_contexts=%d case_routes=%d dispatched_paths=%d read_rows=%d (paths %d) not_read_rows=%d prefix_rows=%d%n",
            router.contexts(), router.factoryContexts(), router.caseRoutes(), dispatched.size(), table.reads().size(), read.size(),
            table.notReads().size(), table.prefixes().size());
        assertThat(router.contexts()).as("non-vacuity: createContext calls the scan read").isGreaterThanOrEqualTo(25);
        assertThat(router.caseRoutes()).as("non-vacuity: case and op.equals routes the scan read").isGreaterThanOrEqualTo(300);
        assertThat(dispatched).as("non-vacuity: dispatched paths").hasSizeGreaterThanOrEqualTo(330);
        assertThat(read).as("non-vacuity: read paths of the table").hasSizeGreaterThanOrEqualTo(150);

        List<String> uncovered = new ArrayList<>();
        for (String path : dispatched) {
            if (!covered(path, read, notRead, table.prefixes())) {
                uncovered.add(path);
            }
        }
        assertThat(uncovered).as("dispatched routes that are in no row of " + Rdr229P40bRoutes.TABLE
            + ": add each as a READ row (and a request) or a NOT_READ row with its reason").isEmpty();

        List<String> twice = new ArrayList<>();
        for (String path : read) {
            if (notRead.contains(path) || underPrefix(path, table.prefixes())) {
                twice.add(path);
            }
        }
        assertThat(twice).as("paths that are both a READ row and a NOT_READ row or family").isEmpty();

        // a NOT_READ row and a prefix row each name something the router dispatches
        List<String> unknownNotRead = new ArrayList<>(notRead);
        unknownNotRead.removeAll(dispatched);
        assertThat(unknownNotRead).as("NOT_READ rows the router does not dispatch (a route removed or renamed)").isEmpty();
        for (Prefix p : table.prefixes()) {
            assertThat(dispatched.stream().anyMatch(d -> d.equals(p.prefix()) || d.startsWith(p.prefix() + "/")))
                .as("NOT_READ_PREFIX %s matches a dispatched route", p.prefix()).isTrue();
        }

        // a READ row is a dispatched path, or a path a handler dispatches below its case labels (a path variable, an inner switch):
        // then the path literal after the context prefix is in a handler source
        Map<String, String> sources = Rdr229P40bRoutes.mainSources();
        List<String> extra = new ArrayList<>();
        List<String> missing = new ArrayList<>();
        for (String path : read) {
            if (dispatched.contains(path)) {
                continue;
            }
            extra.add(path);
            String[] segments = path.split("/");   // "", "v1", family, ...
            String suffix = "/" + String.join("/", java.util.Arrays.copyOfRange(segments, 3, segments.length));
            boolean literal = sources.values().stream().anyMatch(src -> src.contains("\"" + suffix + "\""));
            if (!literal) {
                missing.add(path);
            }
        }
        System.err.println("p40b_route_census read rows below a case label (not dispatched by the scan): " + extra);
        assertThat(missing).as("READ rows no handler source dispatches").isEmpty();

        for (NotRead n : table.notReads()) {
            assertThat(CATEGORIES).as("%s: category", n.path()).contains(n.category());
            assertThat(n.reason()).as("%s: a reason", n.path()).isNotBlank();
        }
        for (Prefix p : table.prefixes()) {
            assertThat(CATEGORIES).as("%s: category", p.prefix()).contains(p.category());
            assertThat(p.reason()).as("%s: a reason", p.prefix()).isNotBlank();
        }
    }

    @Test
    void theT2StoreFamiliesTheTableExcludesNameNoTableOfTheDropList() throws IOException {
        Table table = Rdr229P40bRoutes.table();
        Map<String, String> sources = Rdr229P40bRoutes.mainSources();
        int examined = 0;
        List<String> hits = new ArrayList<>();
        for (Prefix p : table.prefixes()) {
            if (!p.category().equals("t2-store")) {
                continue;
            }
            List<String> files = T2_FAMILY_SOURCES.get(p.prefix());
            assertThat(files).as("the table excludes %s as a t2-store family: name its sources here so the claim is checked", p.prefix()).isNotNull();
            for (String f : files) {
                String src = sources.get(f);
                assertThat(src).as("source %s of the %s family", f, p.prefix()).isNotNull();
                examined++;
                var m = DROP_LIST_TABLE.matcher(src);
                while (m.find()) {
                    hits.add(f + ": " + m.group());
                }
            }
        }
        System.err.println("p40b_route_census t2-store sources examined=" + examined + " drop-list references=" + hits.size());
        assertThat(examined).as("non-vacuity: sources examined").isGreaterThanOrEqualTo(8);
        assertThat(hits).as("a family the table excludes as reading no table of the drop list references one").isEmpty();
    }

    @Test
    void theTableHoldsEveryReadRowOnceAndTheFlowRowsAreKnown() {
        Table table = Rdr229P40bRoutes.table();
        List<String> keys = new ArrayList<>();
        for (Read r : table.reads()) {
            assertThat(r.method()).as("%s method", r.label()).isIn("GET", "POST", "FLOW");
            assertThat(r.expect()).as("%s expect", r.label()).isBetween(200, 599);
            keys.add(r.method() + " " + r.path() + " " + r.request());
        }
        assertThat(keys).as("a READ row twice").doesNotHaveDuplicates();
        assertThat(table.reads().stream().filter(r -> r.method().equals("FLOW")).map(Read::path).toList())
            .as("the multi-step reads the IT drives by name").containsExactly("/v1/tenant/export");
    }
}
