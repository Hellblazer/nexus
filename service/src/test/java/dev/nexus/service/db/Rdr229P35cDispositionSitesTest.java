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
        int checked = 0;
        for (String l : Files.readAllLines(RES.resolve("p35c-java-reader-census.tsv"))) {
            if (!l.startsWith("service/")) continue;
            String[] c = l.split("\t");
            String file = c[0].substring(c[0].lastIndexOf('/') + 1, c[0].length() - 5);
            if (!FILES.contains(file)) continue;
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
            checked++;
            if (!readsThroughTheGate(lines, Integer.parseInt(c[1]))) unswitched.add(site);
        }
        assertThat(retiredSeen).as("every retired site names an id-group census line of these files").isEqualTo(retiredSites);
        // 1 id-group census line at this tip reads through the gate; none is retired (it was 4 on 0dc6a1ea4e: 1 and 3 retired). It was 29 (11 and 18)
        // before the stage B merge regenerated the census: the reads of QuarantineOrigin, DepartedWriterSpans and the rest of these files that went id-only
        // no longer read a name column, so they are no census rows, and their dispositions were pruned (cabe392636). The census is the oracle, so the
        // count fell with the reads, not with the scan; the floor is the lines that are left, and a sweep that finds none still fails.
        // the retired sites: 29 (11 and 18) of the id-group lines at the base, 3 on 0dc6a1ea4e (DepartedWriterSpans' string aliases of its derived tables), none on the
        // stage B merge tree, where the A3b chunk branch renamed those aliases; the file keeps its mechanism and its header, and the equality above holds it to its rows
        // (ruling stageb-shrink-floors, Sam 2026-12-06)
        assertThat(checked).as("non-vacuity: the id groups were examined").isGreaterThanOrEqualTo(1);
        assertThat(unswitched).as("census lines of an id group that do not read through the gate").isEmpty();
    }
}
