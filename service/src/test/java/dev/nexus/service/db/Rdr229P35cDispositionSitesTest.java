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
 *
 * <p>The committed census line is a hint, never the site (nexus-zzbtl.2): an edit above a site moves it, and the census {@code --check} reports that as
 * stale and passes. The site is found again by its source text, kept beside the census in {@code p35c-java-reader-census-anchors.tsv} and compared in the
 * source after the same normalisation as the script's ({@link #normalise}); of the lines that carry the text, the one nearest the hint is the site. A site
 * whose text has gone fails here, with the instruction to regenerate the census, instead of being judged on whatever now sits at its old line.
 */
class Rdr229P35cDispositionSitesTest {

    // P4.0 stage B (nexus-p2m1x.34) made some reads of QuarantineOrigin and DepartedWriterSpans id-only whatever the gate, so their census lines name
    // no gate token; each such line is listed, with its reason, in p40-stageB-gate-retired-sites.tsv (linda's ruling 4, 2026-12-06: no file leaves this set)
    private static final Set<String> FILES = Set.of("CatalogRepository", "CollectionTombstones", "CollectionMint", "QuarantineOrigin",
        "DepartedWriterSpans", "ManifestReplace");
    private static final Path RES = Path.of("src", "test", "resources", "rdr229");
    private static final Path SRC = Path.of("src", "main", "java", "dev", "nexus", "service");

    /** A source line as the census script's anchor column holds it: stripped, each run of whitespace one space. */
    static String normalise(String line) {
        return line.replaceAll("\\s+", " ").strip();
    }

    /**
     * The 1-based line of the site whose source text is {@code anchor}: of the lines that carry it, the one nearest {@code hint} (the committed census
     * line, stale after an edit above the site); -1 when no line carries it.
     */
    static int locate(List<String> lines, int hint, String anchor) {
        int best = -1;
        for (int i = 1; i <= lines.size(); i++) {
            if (normalise(lines.get(i - 1)).equals(anchor) && (best < 0 || Math.abs(i - hint) < Math.abs(best - hint))) best = i;
        }
        return best;
    }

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
        // file, source text of the site's line, table, name_column, op of each retired site (not its line, which moves); a row must have a reason
        Set<String> retiredSites = new java.util.HashSet<>();
        for (String l : Files.readAllLines(RES.resolve("p40-stageB-gate-retired-sites.tsv"))) {
            if (l.startsWith("#") || l.startsWith("file\t") || l.isBlank()) continue;
            String[] r = l.split("\t", -1);
            assertThat(r).as("six columns: " + l).hasSize(6);
            assertThat(r[5].isBlank()).as("a retired site needs a reason: " + l).isFalse();
            assertThat(retiredSites.add(String.join(" ", r[0] + ":" + r[1], r[2], r[3], r[4]))).as("listed once: " + l).isTrue();
        }
        // the census rows' source text, by the census key (file, line, table, name_column, op), written with them by the same --write
        Map<String, String> anchors = new HashMap<>();
        for (String l : Files.readAllLines(RES.resolve("p35c-java-reader-census-anchors.tsv"))) {
            if (!l.startsWith("service/")) continue;
            String[] a = l.split("\t", -1);
            assertThat(a).as("six columns: " + l).hasSize(6);
            anchors.put(String.join("\t", a[0], a[1], a[2], a[3], a[4]), a[5]);
        }
        Set<String> retiredSeen = new java.util.HashSet<>();
        Map<String, List<String>> sources = new HashMap<>();
        List<String> unswitched = new ArrayList<>();
        List<String> unlocated = new ArrayList<>();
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
            String anchor = anchors.get(String.join("\t", c[0], c[1], c[2], c[3], c[4]));
            assertThat(anchor).as("an anchor for the census row (regenerate with scripts/rdr229_p35c_java_reader_census.py . --write): " + l).isNotNull();
            int at = locate(lines, Integer.parseInt(c[1]), anchor);
            String site = file + ":" + anchor + " " + c[2] + " " + c[3] + " " + c[4];
            if (at < 0) {
                unlocated.add(site);
                continue;
            }
            if (retiredSites.contains(site)) {
                retiredSeen.add(site);
                continue;
            }
            if (!readsThroughTheGate(lines, at)) unswitched.add(file + ":" + at + " " + c[2] + " " + c[3] + " " + c[4]);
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
        assertThat(unlocated).as("id-group census sites whose source text is no longer in the file (the census is stale: regenerate it with"
            + " scripts/rdr229_p35c_java_reader_census.py . --write and read the diff)").isEmpty();
        assertThat(unswitched).as("census lines of an id group that do not read through the gate").isEmpty();
    }

    private static final String GATED = "        return ctx.select(CHUNKS.COLLECTION).from(CHUNKS).where(gate3.byId(id)).fetch();";
    private static final String BARE = "        return ctx.select(CHUNKS.COLLECTION).from(CHUNKS).where(CHUNKS.COLLECTION.eq(name)).fetch();";

    private static List<String> padded(int blanks, String... body) {
        List<String> out = new ArrayList<>(java.util.Collections.nCopies(blanks, ""));
        out.addAll(List.of(body));
        return out;
    }

    @Test
    void aSiteIsFoundAgainByItsTextAfterItsLineMovesAndItsGateTokenIsRead() {
        // the census says line 3; an edit above moved the site to line 8 and its gate token with it
        List<String> source = padded(5, "class A {", "    void m() {", "        // x", GATED, "    }");
        String anchor = normalise(GATED);
        int at = locate(source, 3, anchor);
        assertThat(at).isEqualTo(5 + 4);
        assertThat(readsThroughTheGate(source, at)).isTrue();
    }

    @Test
    void aMovedSiteWithNoGateTokenIsNotPassedBecauseOfWhatNowSitsAtItsOldLine() {
        // the old line 3 now sits beside a gated read of another statement; the unswitched site moved to line 12. Judged at its old line it would pass.
        List<String> source = padded(0, "class A {", "    void m() {", "        // x", GATED, "    }", "", "    void n() {", "        int x = 1;", "        int y = 2;",
            "        int z = 3;", BARE, "    }");
        int at = locate(source, 3, normalise(BARE));
        assertThat(at).isEqualTo(11);
        assertThat(readsThroughTheGate(source, 3)).as("the old line is beside a gate token").isTrue();
        assertThat(readsThroughTheGate(source, at)).as("the site itself is not").isFalse();
    }

    @Test
    void aSiteWhoseTextIsGoneIsNotFoundAndTheNearestOfTwinsIsChosen() {
        assertThat(locate(padded(0, "class A {", GATED), 2, normalise(BARE))).isEqualTo(-1);
        List<String> twins = padded(0, BARE, "", "", "", "", BARE, "", "", "", "", BARE);
        assertThat(locate(twins, 7, normalise(BARE))).isEqualTo(6);
        assertThat(locate(twins, 10, normalise(BARE))).isEqualTo(11);
    }

    @Test
    void theCensusAnchorsAreNormalisedAsTheScriptDoes() {
        assertThat(normalise("\t\t  foo(  a,\t b )  ;  ")).isEqualTo("foo( a, b ) ;");
    }
}
