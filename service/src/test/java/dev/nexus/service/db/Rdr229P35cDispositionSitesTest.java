// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * RDR-229 P3.5c (nexus-p2m1x.25): a disposition row covers every census line of its (file, table, op) group, so one switched site
 * could bless an unswitched one beside it (review of d036a60d49, F2: a by-title select left on the name column under a
 * {@code catalog_documents select} row). Here every census line of this group's files whose group is named in
 * {@code p35c-id-groups-gate-checked.tsv} (the id groups that were disposed with no reason; the set is named, so a reason added to a row does not
 * drop it from the check) and is still disposed {@code id} must read through the gate: its source line, or one within three lines of it, names {@code gate3}, {@code byId},
 * {@code CollectionIdReads} or {@code Gate3}. A group that is not wholly switched is {@code both} with a reason that says why.
 */
class Rdr229P35cDispositionSitesTest {

    // P4.0 stage B (nexus-p2m1x.34) made some reads of QuarantineOrigin and DepartedWriterSpans id-only whatever the gate, so their census lines name
    // no gate token; each such line is listed, with its reason, in p40-stageB-gate-retired-sites.tsv (linda's ruling 4, 2026-12-06: no file leaves this set)
    private static final Set<String> FILES = Set.of("CatalogRepository", "CollectionTombstones", "CollectionMint", "QuarantineOrigin",
        "DepartedWriterSpans", "ManifestReplace");
    private static final Path RES = Path.of("src", "test", "resources", "rdr229");
    private static final Path SRC = Path.of("src", "main", "java", "dev", "nexus", "service");

    private static boolean readsThroughTheGate(List<String> lines, int line) {
        for (int i = Math.max(1, line - 3); i <= Math.min(lines.size(), line + 3); i++) {
            String t = lines.get(i - 1);
            if (t.contains("gate3") || t.contains("byId") || t.contains("CollectionIdReads") || t.contains("Gate3")) return true;
        }
        return false;
    }

    @Test
    void everyCensusLineOfAnIdGroupWithNoReasonReadsThroughTheGate() throws IOException {
        Set<String> named = new java.util.HashSet<>();
        for (String l : Files.readAllLines(RES.resolve("p35c-id-groups-gate-checked.tsv"))) {
            if (l.startsWith("#") || l.startsWith("object\t") || l.isBlank()) continue;
            named.add(l);
        }
        Map<String, String[]> disposition = new HashMap<>();
        for (String l : Files.readAllLines(RES.resolve("p35c-java-reader-dispositions.tsv"))) {
            if (l.startsWith("java\t")) {
                String[] p = (l + "\t\t\t\t\t").split("\t", -1);
                disposition.put(p[1] + "\t" + p[2], p);
            }
        }
        // file, census line, table, name_column, op of each retired site; a row must have a reason
        Set<String> retiredSites = new java.util.HashSet<>();
        for (String l : Files.readAllLines(RES.resolve("p40-stageB-gate-retired-sites.tsv"))) {
            if (l.startsWith("#") || l.startsWith("file\t") || l.isBlank()) continue;
            String[] r = l.split("\t", -1);
            assertThat(r).as("six columns: " + l).hasSize(6);
            assertThat(r[5].isBlank()).as("a retired site needs a reason: " + l).isFalse();
            assertThat(retiredSites.add(String.join(" ", r[0] + ":" + r[1], r[2], r[3], r[4]))).as("listed once: " + l).isTrue();
        }
        Set<String> retiredSeen = new java.util.HashSet<>();
        Map<String, List<String>> sources = new HashMap<>();
        List<String> unswitched = new ArrayList<>();
        int visited = 0;
        for (String l : Files.readAllLines(RES.resolve("p35c-java-reader-census.tsv"))) {
            if (!l.startsWith("service/")) continue;
            String[] c = l.split("\t");
            String file = c[0].substring(c[0].lastIndexOf('/') + 1, c[0].length() - 5);
            if (!FILES.contains(file)) continue;
            visited++;
            String[] d = disposition.get("db/" + file + ".java " + c[2] + " " + c[4] + "\t" + c[3]);
            assertThat(d).as("a disposition for " + l).isNotNull();
            if (!d[3].equals("id") || !named.contains("db/" + file + ".java " + c[2] + " " + c[4] + "\t" + c[3])) continue;
            List<String> lines = sources.computeIfAbsent(file, f -> {
                try {
                    return Files.readAllLines(SRC.resolve("db").resolve(f + ".java"));
                } catch (IOException e) {
                    throw new IllegalStateException(e);
                }
            });
            String site = file + ":" + c[1] + " " + c[2] + " " + c[3] + " " + c[4];
            if (retiredSites.contains(site)) {
                retiredSeen.add(site);
                continue;
            }
            if (!readsThroughTheGate(lines, Integer.parseInt(c[1]))) unswitched.add(site);
        }
        assertThat(retiredSeen).as("every retired site names an id-group census line of these files").isEqualTo(retiredSites);
        // Non-vacuity of the whole sweep (review 0d32958a77 S1, critic S4): the census lines of these files, each asserted above to have a disposition. 75 measured at the
        // combined tree, 80 on the integrated Phase F tree (nexus-p2m1x.35, develop c5c7eeeede plus Phase F and the label reuse guard: floor 79, just under it), 71 on the Phase F tree after the shared-label writers read by id (nexus-p2m1x.35: CollectionTombstones' deleteRegistryRows, the sweep's UPDATEs and
        // retiredPredecessorsOf left the name-keyed census), the floor just under it (Sam's ruling stageb-shrink-floors, applied by the same rule); a changed path or prefix that skips every line fails here instead of passing over nothing.
        // This is the number of lines visited, not the id-group clause the ruling removed (no id-group line is left).
        assertThat(visited).as("census lines of these files visited (each must have a disposition)").isGreaterThanOrEqualTo(79);
        // the retired sites: 29 (11 and 18) of the id-group lines at the base, 3 on 0dc6a1ea4e (DepartedWriterSpans' string aliases of its derived tables), none on the
        // stage B merge tree, where the A3b chunk branch renamed those aliases; the file keeps its mechanism and its header, and the equality above holds it to its rows
        // (ruling stageb-shrink-floors, Sam 2026-12-06)
        // The "id-group lines examined >= 1" clause is removed (Sam's ruling stageb-shrink-floors, option 1, T2 nexus/sam-ruling-stageb-shrink-floors-2026-12-06:
        // a required clause with no occurrence left goes). Before 1, measured 0, after: no clause. The one line it counted was TaxonomyRepository's
        // topic_assignments.source_collection count, which now reads through TaxonomyIdKey and is no census row. What the test still examines: a disposition for
        // each of the 75 census lines of these files (asserted in the loop above), the retired-site set equal to its rows, and no unswitched id-group line.
        assertThat(unswitched).as("census lines of an id group that do not read through the gate").isEmpty();
    }
}
