// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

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
 * source after the same normalisation as the script's ({@link #normalise}). Rows are paired with the source by ordinal, never by distance: the rows of one
 * file that share a text, their distinct committed lines taken in order, are paired in order with the lines of the fresh source that carry that text. A
 * group whose count of occurrences differs from its count of committed lines (a twin added, removed or edited), or whose rows carry more than one
 * (table, column, op) on more than one committed line (order cannot say which site is which), is unlocated, and an unlocated id-group
 * site fails here with the instruction to regenerate the census, instead of being judged on whatever now sits at its old line.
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

    /** The 1-based lines, in order, of the source whose text is {@code anchor}. */
    static List<Integer> occurrences(List<String> lines, String anchor) {
        List<Integer> out = new ArrayList<>();
        for (int i = 1; i <= lines.size(); i++) {
            if (normalise(lines.get(i - 1)).equals(anchor)) out.add(i);
        }
        return out;
    }

    private static boolean readsThroughTheGate(List<String> lines, int line) {
        for (int i = Math.max(1, line - 3); i <= Math.min(lines.size(), line + 3); i++) {
            String t = lines.get(i - 1);
            if (t.contains("gate3") || t.contains("byId") || t.contains("CollectionIdReads") || t.contains("Gate3")) return true;
        }
        return false;
    }

    /**
     * What one sweep of a census found: the rows of the named files it visited, the id-group sites that do not read through the gate (as
     * {@code file:line table column op}), the id-group sites it could not find in the source (as {@code file:anchor table column op}), and the retired sites
     * it saw against the ones listed.
     */
    record Sweep(int visited, List<String> unswitched, List<String> unlocated, Set<String> retiredSeen, Set<String> retiredSites) { }

    private static String key5(String[] c) {
        return String.join("\t", c[0], c[1], c[2], c[3], c[4]);
    }

    /**
     * The sweep over the census files in {@code res} (the census, its anchors, the dispositions, the id groups checked, the retired sites) and the sources
     * under {@code src}/db, for the rows whose file (without {@code .java}) is in {@code files}.
     */
    static Sweep sweep(Path res, Path src, Set<String> files) throws IOException {
        Set<String> named = new java.util.HashSet<>();
        for (String l : Files.readAllLines(res.resolve("p35c-id-groups-gate-checked.tsv"))) {
            if (l.startsWith("#") || l.startsWith("object\t") || l.isBlank()) continue;
            named.add(l);
        }
        Map<String, String[]> disposition = new HashMap<>();
        for (String l : Files.readAllLines(res.resolve("p35c-java-reader-dispositions.tsv"))) {
            if (l.startsWith("java\t")) {
                String[] p = (l + "\t\t\t\t\t").split("\t", -1);
                disposition.put(p[1] + "\t" + p[2], p);
            }
        }
        // file, source text of the site's line, table, name_column, op of each retired site (not its line, which moves); a row must have a reason
        Set<String> retiredSites = new java.util.HashSet<>();
        for (String l : Files.readAllLines(res.resolve("p40-stageB-gate-retired-sites.tsv"))) {
            if (l.startsWith("#") || l.startsWith("file\t") || l.isBlank()) continue;
            String[] r = l.split("\t", -1);
            assertThat(r).as("six columns: " + l).hasSize(6);
            assertThat(r[5].isBlank()).as("a retired site needs a reason: " + l).isFalse();
            assertThat(retiredSites.add(String.join(" ", r[0] + ":" + r[1], r[2], r[3], r[4]))).as("listed once: " + l).isTrue();
        }
        // the census rows' source text, by the census key (file, line, table, name_column, op), written with them by the same --write
        Map<String, String> anchors = new HashMap<>();
        for (String l : Files.readAllLines(res.resolve("p35c-java-reader-census-anchors.tsv"))) {
            if (!l.startsWith("service/")) continue;
            String[] a = l.split("\t", -1);
            assertThat(a).as("six columns: " + l).hasSize(6);
            anchors.put(key5(a), a[5]);
        }
        // the rows of the named files, and their distinct committed lines by (file, anchor): the group whose occurrences are paired with them in order
        List<String[]> rows = new ArrayList<>();
        Map<String, TreeSet<Integer>> committed = new HashMap<>();
        Map<String, Set<String>> keys = new HashMap<>();   // the distinct (table, column, op) of each group's rows
        for (String l : Files.readAllLines(res.resolve("p35c-java-reader-census.tsv"))) {
            if (!l.startsWith("service/")) continue;
            String[] c = l.split("\t");
            if (!files.contains(c[0].substring(c[0].lastIndexOf('/') + 1, c[0].length() - 5))) continue;
            String anchor = anchors.get(key5(c));
            assertThat(anchor).as("an anchor for the census row (regenerate with scripts/rdr229_p35c_java_reader_census.py . --write): " + l).isNotNull();
            rows.add(c);
            committed.computeIfAbsent(c[0] + "\t" + anchor, k -> new TreeSet<>()).add(Integer.parseInt(c[1]));
            keys.computeIfAbsent(c[0] + "\t" + anchor, k -> new java.util.HashSet<>()).add(c[2] + " " + c[3] + " " + c[4]);
        }
        Map<String, List<String>> sources = new HashMap<>();
        Map<String, Map<Integer, Integer>> paired = new HashMap<>();
        Set<String> retiredSeen = new java.util.HashSet<>();
        List<String> unswitched = new ArrayList<>();
        List<String> unlocated = new ArrayList<>();
        int visited = 0;
        for (String[] c : rows) {
            String file = c[0].substring(c[0].lastIndexOf('/') + 1, c[0].length() - 5);
            visited++;
            String[] d = disposition.get("db/" + file + ".java " + c[2] + " " + c[4] + "\t" + c[3]);
            assertThat(d).as("a disposition for " + String.join("\t", c)).isNotNull();
            if (!d[3].equals("id") || !named.contains("db/" + file + ".java " + c[2] + " " + c[4] + "\t" + c[3])) continue;
            List<String> lines = sources.computeIfAbsent(file, f -> {
                try {
                    return Files.readAllLines(src.resolve("db").resolve(f + ".java"));
                } catch (IOException e) {
                    throw new IllegalStateException(e);
                }
            });
            String anchor = anchors.get(key5(c));
            String group = c[0] + "\t" + anchor;
            Map<Integer, Integer> byCommitted = paired.computeIfAbsent(group, g -> {
                List<Integer> fresh = occurrences(lines, anchor);
                Map<Integer, Integer> out = new HashMap<>();
                if (fresh.size() != committed.get(g).size()) return out;   // a twin added, removed or edited: nothing in this group can be paired
                // Rows of different (table, column, op) that share a text and sit on more than one committed line cannot be told apart by order: a move
                // that reorders them would judge a row at another group's site and never judge its own. Such a group is unlocated and fails loud.
                if (committed.get(g).size() > 1 && keys.get(g).size() > 1) return out;
                int i = 0;
                for (int line : committed.get(g)) out.put(line, fresh.get(i++));
                return out;
            });
            Integer at = byCommitted.get(Integer.parseInt(c[1]));
            String site = file + ":" + anchor + " " + c[2] + " " + c[3] + " " + c[4];
            if (at == null) {
                unlocated.add(site);
                continue;
            }
            if (retiredSites.contains(site)) {
                retiredSeen.add(site);
                continue;
            }
            if (!readsThroughTheGate(lines, at)) unswitched.add(file + ":" + at + " " + c[2] + " " + c[3] + " " + c[4]);
        }
        return new Sweep(visited, unswitched, unlocated, retiredSeen, retiredSites);
    }

    @Test
    void everyCensusLineOfAnIdGroupWithNoReasonReadsThroughTheGate() throws IOException {
        Sweep sweep = sweep(RES, SRC, FILES);
        assertThat(sweep.retiredSeen()).as("every retired site names an id-group census line of these files").isEqualTo(sweep.retiredSites());
        // Non-vacuity of the whole sweep (review 0d32958a77 S1, critic S4): the census lines of these files, each asserted above to have a disposition. 75 measured at the
        // combined tree, 80 on the integrated Phase F tree (nexus-p2m1x.35, develop c5c7eeeede plus Phase F and the label reuse guard: floor 79, just under it), 71 on the Phase F tree after the shared-label writers read by id (nexus-p2m1x.35: CollectionTombstones' deleteRegistryRows, the sweep's UPDATEs and
        // retiredPredecessorsOf left the name-keyed census), the floor just under it (Sam's ruling stageb-shrink-floors, applied by the same rule); a changed path or prefix that skips every line fails here instead of passing over nothing.
        // This is the number of lines visited, not the id-group clause the ruling removed (no id-group line is left).
        assertThat(sweep.visited()).as("census lines of these files visited (each must have a disposition)").isGreaterThanOrEqualTo(79);
        // the retired sites: 29 (11 and 18) of the id-group lines at the base, 3 on 0dc6a1ea4e (DepartedWriterSpans' string aliases of its derived tables), none on the
        // stage B merge tree, where the A3b chunk branch renamed those aliases; the file keeps its mechanism and its header, and the equality above holds it to its rows
        // (ruling stageb-shrink-floors, Sam 2026-12-06)
        // The "id-group lines examined >= 1" clause is removed (Sam's ruling stageb-shrink-floors, option 1, T2 nexus/sam-ruling-stageb-shrink-floors-2026-12-06:
        // a required clause with no occurrence left goes). Before 1, measured 0, after: no clause. The one line it counted was TaxonomyRepository's
        // topic_assignments.source_collection count, which now reads through TaxonomyIdKey and is no census row. What the test still examines: a disposition for
        // each of the 75 census lines of these files (asserted in the loop above), the retired-site set equal to its rows, and no unswitched id-group line.
        // On today's tree 0 of the 80 visited rows reach the locating step: no id-group row is left (the sweep's loop skips every row whose group is not
        // named in p35c-id-groups-gate-checked.tsv and still disposed id), so the unlocated and unswitched assertions below pass over nothing here. The
        // locating, the retired-site match and the failures are driven by planted files in the tests that follow.
        assertThat(sweep.unlocated()).as("id-group census sites whose source text is no longer in the file, or whose twins' count changed (the census is stale:"
            + " regenerate it with scripts/rdr229_p35c_java_reader_census.py . --write and read the diff)").isEmpty();
        assertThat(sweep.unswitched()).as("census lines of an id group that do not read through the gate").isEmpty();
    }

    // ---- the sweep on planted files (nexus-zzbtl.2) ---------------------------------------------------------------------------------

    private static final String BARE = "        return ctx.select(CHUNKS.COLLECTION).from(CHUNKS).where(CHUNKS.COLLECTION.eq(name)).fetch();";
    private static final String GATED = "        return ctx.select(CHUNKS.COLLECTION).from(CHUNKS).where(gate3.byId(id)).fetch();";
    private static final String ROW = "service/src/main/java/dev/nexus/service/db/Planted.java";

    /** One planted census row: its committed line, its table, and its disposition. */
    record Planted(int line, String table, String disposition) { }

    /** A planted res and src tree: Planted.java with the given lines, the census rows given, all with the one anchor, id groups named for the id ones. */
    private static Sweep plantedSweep(Path dir, List<String> source, String anchor, List<Planted> planted, List<String> retired) throws IOException {
        Path res = Files.createDirectories(dir.resolve("res"));
        Path db = Files.createDirectories(dir.resolve("src").resolve("db"));
        Files.write(db.resolve("Planted.java"), source);
        List<String> census = new ArrayList<>(List.of("file\tline\ttable\tname_column\top\tvia\tnote"));
        List<String> anchors = new ArrayList<>(List.of("file\tline\ttable\tname_column\top\tanchor"));
        List<String> dispositions = new ArrayList<>(List.of("kind\tobject\tname_column\tdisposition\treason"));
        List<String> groups = new ArrayList<>(List.of("object\tname_column"));
        for (Planted r : planted) {
            census.add(ROW + "\t" + r.line() + "\t" + r.table() + "\tcollection\twhere\tjooq constant\t-");
            anchors.add(ROW + "\t" + r.line() + "\t" + r.table() + "\tcollection\twhere\t" + anchor);
            String disposition = "java\tdb/Planted.java " + r.table() + " where\tcollection\t" + r.disposition() + "\t";
            if (!dispositions.contains(disposition)) {
                dispositions.add(disposition);
                if (r.disposition().equals("id")) groups.add("db/Planted.java " + r.table() + " where\tcollection");
            }
        }
        Files.write(res.resolve("p35c-java-reader-census.tsv"), census);
        Files.write(res.resolve("p35c-java-reader-census-anchors.tsv"), anchors);
        Files.write(res.resolve("p35c-java-reader-dispositions.tsv"), dispositions);
        Files.write(res.resolve("p35c-id-groups-gate-checked.tsv"), groups);
        List<String> retiredFile = new ArrayList<>(List.of("file\tanchor\ttable\tname_column\top\treason"));
        retiredFile.addAll(retired);
        Files.write(res.resolve("p40-stageB-gate-retired-sites.tsv"), retiredFile);
        return sweep(res, dir.resolve("src"), Set.of("Planted"));
    }

    /** The same, with every row an id row of table chunks, at the given committed lines. */
    private static Sweep plantedSweep(Path dir, List<String> source, String anchor, int[] committedLines, List<String> retired) throws IOException {
        List<Planted> rows = new ArrayList<>();
        for (int line : committedLines) rows.add(new Planted(line, "chunks", "id"));
        return plantedSweep(dir, source, anchor, rows, retired);
    }

    private static List<String> padded(int blanks, String... body) {
        List<String> out = new ArrayList<>(java.util.Collections.nCopies(blanks, ""));
        out.addAll(List.of(body));
        return out;
    }

    @Test
    void aSiteIsFoundAgainByItsTextAfterItsLineMovesAndItsGateTokenIsRead(@TempDir Path dir) throws IOException {
        // the census says line 3; an edit above moved the site to line 9 and its gate token with it
        List<String> source = padded(5, "class A {", "    void m() {", "        // x", GATED, "    }");
        Sweep s = plantedSweep(dir, source, normalise(GATED), new int[] {3}, List.of());
        assertThat(s.visited()).isEqualTo(1);
        assertThat(s.unlocated()).isEmpty();
        assertThat(s.unswitched()).isEmpty();
    }

    @Test
    void aMovedSiteWithNoGateTokenIsNotPassedBecauseOfWhatNowSitsAtItsOldLine(@TempDir Path dir) throws IOException {
        // the old line 3 now sits beside a gated read of another statement; the unswitched site moved to line 11. Judged at its old line it would pass.
        List<String> source = padded(0, "class A {", "    void m() {", "        // x", GATED, "    }", "", "    void n() {", "        int x = 1;", "        int y = 2;",
            "        int z = 3;", BARE, "    }");
        Sweep s = plantedSweep(dir, source, normalise(BARE), new int[] {3}, List.of());
        assertThat(s.unlocated()).isEmpty();
        assertThat(s.unswitched()).containsExactly("Planted:11 chunks collection where");
    }

    @Test
    void twinsSpacedFarApartAreTakenInOrderEvenWhenTheShiftIsMoreThanHalfTheGap(@TempDir Path dir) throws IOException {
        // two identical statements committed at lines 10 and 33 (23 apart); an edit above moved them to 22 and 45 (12 down). The first has a gate token
        // beside it, the second has none. Nearest-line matching sends the committed 33 to line 22 (11 away, against 12 to line 45): the unswitched
        // site is blessed by its twin's gate token. Ordinal matching pairs 10 to 22 and 33 to 45 and names line 45.
        List<String> source = new ArrayList<>(java.util.Collections.nCopies(50, ""));
        source.set(20, "        // gate3.byId(id) is the gated twin");
        source.set(21, BARE);
        source.set(44, BARE);
        Sweep s = plantedSweep(dir, source, normalise(BARE), new int[] {10, 33}, List.of());
        assertThat(s.unlocated()).isEmpty();
        assertThat(s.unswitched()).containsExactly("Planted:45 chunks collection where");
    }

    @Test
    void anEditedSiteThatLeavesFewerOccurrencesThanRowsIsUnlocatedAndFailsLoud(@TempDir Path dir) throws IOException {
        // two rows (committed 10 and 33), one occurrence left: the group cannot be paired, so neither row is judged on a guess
        List<String> source = new ArrayList<>(java.util.Collections.nCopies(50, ""));
        source.set(21, BARE);
        source.set(44, "        return ctx.select(CHUNKS.COLLECTION).from(CHUNKS).where(CHUNKS.COLLECTION.eq(other)).fetch();");
        Sweep s = plantedSweep(dir, source, normalise(BARE), new int[] {10, 33}, List.of());
        assertThat(s.unlocated()).hasSize(2);
        assertThat(s.unswitched()).isEmpty();
        // and more occurrences than rows is the same: a twin added is not guessed away
        List<String> more = new ArrayList<>(java.util.Collections.nCopies(60, ""));
        more.set(21, BARE);
        more.set(44, BARE);
        more.set(55, BARE);
        Sweep t = plantedSweep(dir.resolve("more"), more, normalise(BARE), new int[] {10, 33}, List.of());
        assertThat(t.unlocated()).hasSize(2);
    }

    @Test
    void aRetiredSiteIsMatchedByItsTextAndSkippedNotJudged(@TempDir Path dir) throws IOException {
        List<String> source = padded(7, "class A {", BARE, "}");
        String retired = "Planted\t" + normalise(BARE) + "\tchunks\tcollection\twhere\tid-only whatever the gate";
        Sweep s = plantedSweep(dir, source, normalise(BARE), new int[] {2}, List.of(retired));
        assertThat(s.unlocated()).isEmpty();
        assertThat(s.unswitched()).isEmpty();
        assertThat(s.retiredSeen()).isEqualTo(s.retiredSites()).hasSize(1);
        // a retired row that matches no census site is seen as a difference, which the live assertion turns into a failure
        Sweep none = plantedSweep(dir.resolve("none"), source, normalise(BARE), new int[] {2},
            List.of("Planted\t" + normalise(GATED) + "\tchunks\tcollection\twhere\tstale row"));
        assertThat(none.retiredSeen()).isNotEqualTo(none.retiredSites());
        assertThat(none.unswitched()).containsExactly("Planted:9 chunks collection where");
    }

    @Test
    void sameTextRowsOfDifferentTablesOnDifferentLinesAreUnlocatedBecauseOrderCannotTellThemApart(@TempDir Path dir) throws IOException {
        // an id row of chunks at committed line 10 and a catalog_documents row (not id) at 33 carry the same text. A move swapped their order in the file
        // (the gated twin now sits second): paired by order, the chunks row would be judged at the other group's site. The group is unlocated instead.
        List<String> source = new ArrayList<>(java.util.Collections.nCopies(50, ""));
        source.set(21, BARE);
        source.set(43, "        // gate3.byId(id) is beside the second twin");
        source.set(44, BARE);
        Sweep s = plantedSweep(dir, source, normalise(BARE),
            List.of(new Planted(10, "chunks", "id"), new Planted(33, "catalog_documents", "both")), List.of());
        assertThat(s.unlocated()).containsExactly("Planted:" + normalise(BARE) + " chunks collection where");
        assertThat(s.unswitched()).isEmpty();
        // a retired row of the same group is not skipped on a guess either: it is unlocated, and the retired set is not seen
        Sweep r = plantedSweep(dir.resolve("retired"), source, normalise(BARE),
            List.of(new Planted(10, "chunks", "id"), new Planted(33, "catalog_documents", "both")),
            List.of("Planted\t" + normalise(BARE) + "\tchunks\tcollection\twhere\tid-only whatever the gate"));
        assertThat(r.unlocated()).hasSize(1);
        assertThat(r.retiredSeen()).isEmpty();
    }

    @Test
    void sameTextRowsOfDifferentTablesOnOneSharedLineStillPairAndAreJudged(@TempDir Path dir) throws IOException {
        // two rows on one committed line are one site: the count of committed lines is 1 and the one occurrence pairs with it, so no false red
        List<Planted> rows = List.of(new Planted(10, "chunks", "id"), new Planted(10, "catalog_documents", "both"));
        List<String> gated = padded(15, "class A {", "        // gate3.byId(id)", BARE, "}");
        Sweep s = plantedSweep(dir, gated, normalise(BARE), rows, List.of());
        assertThat(s.unlocated()).isEmpty();
        assertThat(s.unswitched()).isEmpty();
        List<String> bare = padded(15, "class A {", BARE, "}");
        Sweep t = plantedSweep(dir.resolve("bare"), bare, normalise(BARE), rows, List.of());
        assertThat(t.unlocated()).isEmpty();
        assertThat(t.unswitched()).containsExactly("Planted:17 chunks collection where");
    }

    @Test
    void theCensusAnchorsAreNormalisedAsTheScriptDoes() {
        assertThat(normalise("\t\t  foo(  a,\t b )  ;  ")).isEqualTo("foo( a, b ) ;");
    }
}
