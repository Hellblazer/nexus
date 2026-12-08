// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B merge (nexus-p2m1x.34): there is one definition of "this registry row is live", {@link RegistryLive}. Whether {@code
 * superseded_by_id IS NULL} alone says so depends on the database (the latch row and a VALID registry CHECK, or the column gone); before that a tombstone
 * whose id the stamp has not reached (superseded_by set, superseded_by_id NULL) reads live by the id. A hand-written {@code SUPERSEDED_BY_ID.isNull()},
 * {@code SUPERSEDED_BY.eq("")} (also {@code .eq(DSL.inline(""))}) or {@code coalesce(.. SUPERSEDED_BY ..).eq("")} anywhere else is a second definition,
 * and each one decides for itself.
 *
 * <p>The scan reads every engine source file outside {@code RegistryLive} (comments removed) and counts the three shapes per file. A file that is not on
 * {@link #ALLOWED}, or whose count differs from its entry, fails: the allowlist is closed, each entry says why the site is not a liveness predicate
 * (a value, a writer, an ON CONFLICT arbiter that must equal an index predicate) and who owns it. A site that is a liveness read goes through
 * {@code RegistryLive.of} instead.
 */
class RegistryLiveSingleDefinitionScanTest {

    private static final Path MAIN = Path.of("src/main/java");
    private static final String OWN = "dev/nexus/service/db/RegistryLive.java";

    private static final List<Pattern> SHAPES = List.of(
        Pattern.compile("SUPERSEDED_BY_ID\\s*\\.\\s*isNull\\s*\\(\\s*\\)"),
        Pattern.compile("SUPERSEDED_BY\\s*\\.\\s*eq\\s*\\(\\s*(?:(?:DSL\\s*\\.\\s*)?inline\\s*\\(\\s*)?\"\""),
        Pattern.compile("coalesce\\s*\\([^;]*?SUPERSEDED_BY\\b[^;]*?\\)\\s*\\.\\s*(?:eq|ne)\\s*\\(\\s*\"\""));

    private static final Pattern COMMENTS = Pattern.compile("//[^\\n]*|/\\*.*?\\*/", Pattern.DOTALL);

    /** A closed allowlist: file (under src/main/java) to the number of shapes it may hold, and why none of them is a liveness read. */
    private record Allowed(int count, String why) { }

    private static final Map<String, Allowed> ALLOWED = new TreeMap<>(Map.ofEntries(
        Map.entry("dev/nexus/service/db/CollectionIdReads.java", new Allowed(1,
            "successor(Gate3): a CASE that picks the stored text or the derived label, rendered only on a database that is not id-only (1 isNull); "
                + "the ON CONFLICT arbiters are RegistryLive.liveArbiter")),
        Map.entry("dev/nexus/service/db/CatalogIdOnly.java", new Allowed(1,
            "successor(): the id-only CASE for a derived label, rendered only when RegistryLive says id-only")),
        Map.entry("dev/nexus/service/db/RegistryRowRead.java", new Allowed(1,
            "the id-only arm of the registry row's derived superseded_by text, selected only when RegistryLive says id-only")),
        Map.entry("dev/nexus/service/db/CatalogIdStamps.java", new Allowed(1,
            "the stamp writer's value expression for superseded_by_id (a SET value, not a predicate); P4.1 A3b (marlowe) retires it with the column")),
        Map.entry("dev/nexus/service/db/CollectionOneRowRename.java", new Allowed(1,
            "the tombstone label repoint, a writer guarded by RegistryLive.writeIdOnly; P4.1 A3b (marlowe)")),
        Map.entry("dev/nexus/service/db/CollectionTombstones.java", new Allowed(3,
            "writers and the parity diagnostic: stampTombstone's row-just-written guard, repointTombstonesNaming's not-yet-stamped arm (both read the text"
                + " column they write) and invariantViolations, the two-column parity check no main code calls; P4.1 A3b (marlowe)")),
        Map.entry("dev/nexus/service/db/RestoreIdFill.java", new Allowed(2,
            "a restore onto a target whose shape it probes itself (registryHasSupersededBy): the ordering of successor candidates while ids are being filled, "
                + "and registryLive's column-gone arm; the text arm is CollectionIds.live"))));

    @Test
    void noSourceOutsideRegistryLiveDecidesLivenessByItself() throws IOException {
        Map<String, Integer> found = shapesPerFile();

        List<String> bad = new ArrayList<>();
        for (var e : found.entrySet()) {
            Allowed allowed = ALLOWED.get(e.getKey());
            if (allowed == null) {
                bad.add(e.getKey() + " holds " + e.getValue() + " hand-written live shape(s); use RegistryLive.of(c), or add a reasoned entry");
            } else if (allowed.count() != e.getValue()) {
                bad.add(e.getKey() + " holds " + e.getValue() + " shape(s); its allowlist entry says " + allowed.count() + " (" + allowed.why() + ")");
            }
        }
        for (String file : ALLOWED.keySet()) {
            if (!found.containsKey(file)) {
                bad.add(file + " is on the allowlist but holds no such shape: remove the entry");
            }
        }
        assertThat(bad).as("one definition of live: RegistryLive").isEmpty();
        // non-vacuity: the scan read the engine's sources and met the sites the allowlist names
        assertThat(found.keySet()).as("the scan met the allowlisted files").containsAll(ALLOWED.keySet());
    }

    @Test
    void theScanFlagsEachHandWrittenShapeAndIgnoresCommentsAndTheDefinition() {
        // planted references: each shape alone is found, the comment form and the strings that merely resemble one are not
        assertThat(count("c.SUPERSEDED_BY_ID.isNull()")).isEqualTo(1);
        assertThat(count("c.SUPERSEDED_BY.eq(\"\")")).isEqualTo(1);
        assertThat(count("c.SUPERSEDED_BY.eq(DSL.inline(\"\"))")).isEqualTo(1);
        assertThat(count("DSL.coalesce(CATALOG_COLLECTIONS.SUPERSEDED_BY, \"\").eq(\"\")")).isEqualTo(1);
        assertThat(count("c.SUPERSEDED_BY .eq( DSL.inline( \"\" ) )")).as("whitespace does not hide one").isEqualTo(1);
        assertThat(count("// c.SUPERSEDED_BY_ID.isNull()\n/* c.SUPERSEDED_BY.eq(\"\") */")).as("comments are not code").isZero();
        assertThat(count("c.SUPERSEDED_BY.eq(name)")).isZero();
        assertThat(count("c.SUPERSEDED_BY_ID.eq(id)")).isZero();
        assertThat(count("RegistryLive.of(c)")).isZero();
        // the definition itself is out of the scan; nothing else is
        assertThat(OWN).isEqualTo("dev/nexus/service/db/RegistryLive.java");
        assertThat(MAIN.resolve(OWN)).as("the definition's path is current").exists();
    }

    /**
     * RDR-229 P4.0 (linda's ruling, corrected): {@link RegistryLive#readIdOnly} (a latch row and a VALID CHECK, or the column gone) says reads may go by the id
     * alone; {@link RegistryLive#writeIdOnly} (the column gone, nothing else) says writers may stop writing the name. A writer on the read signal would
     * leave a new tombstone with its name set and its id NULL, or stop maintaining a name the readers read. Each signal's call sites are a closed list: a
     * writer on the first list, or a reader on the second, is the defect.
     */
    private static final Map<String, String> READERS = new TreeMap<>(Map.of(
        "dev/nexus/service/vectors/PciGate3Coverage.java", "the coverage check's own registry form",
        "dev/nexus/service/vectors/PciIdBuilds.java", "the build's registry form",
        "dev/nexus/service/db/CollectionIdReads.java", "the successor CASE picks the id-only expression the readers use",
        "dev/nexus/service/db/RegistryRowRead.java", "the registry row's derived text",
        "dev/nexus/service/db/CollectionSuccessor.java", "the successor walk drops its superseded_by select when the database is id-only",
        "dev/nexus/service/db/CollectionTombstones.java", "lockRowsOfOneRowRename: the id arm of which rows a rename locks, a read",
        "dev/nexus/service/datamove/CompletionCheck.java", "the completion check's census decides through the rule, a read"));

    private static final Map<String, String> WRITERS = new TreeMap<>(Map.of(
        "dev/nexus/service/db/CollectionOneRowRename.java", "the tombstone label repoint: nothing to write once the column is gone",
        "dev/nexus/service/db/CollectionTombstones.java", "repointTombstonesNaming, preStampByName, stampTombstone and the retire's SET: the name column's maintenance; lockRowsOfOneRowRename's text arm, a writer-aligned lock set (it covers the rows the repoint UPDATEs select by text while the column is writable)",
        "dev/nexus/service/db/CollectionMint.java", "the mint writes superseded_by beside the id until the column is gone",
        "dev/nexus/service/db/CatalogRepository.java", "upsertCollection's INSERT and revive SET, and the keepSupersededId stamps",
        "dev/nexus/service/db/RegistryIdOnly.java", "the writers' name for the decision: one delegating line"));

    @Test
    void theReadSignalAndTheWriteSignalEachHaveTheirOwnClosedListOfCallers() throws IOException {
        Pattern read = Pattern.compile("RegistryLive\\s*\\.\\s*readIdOnly\\s*\\(");
        Pattern write = Pattern.compile("RegistryLive\\s*\\.\\s*writeIdOnly\\s*\\(|RegistryIdOnly\\s*(?:\\.\\s*now\\s*\\(|::\\s*now)");
        assertThat(count(read, "RegistryLive.readIdOnly(ctx)")).as("planted read").isEqualTo(1);
        assertThat(count(write, "// RegistryLive.writeIdOnly(ctx)")).as("a comment is not a call").isZero();

        Map<String, Integer> readers = new TreeMap<>();
        Map<String, Integer> writers = new TreeMap<>();
        try (Stream<Path> walk = Files.walk(MAIN)) {
            for (Path p : (Iterable<Path>) walk.filter(f -> f.toString().endsWith(".java")).sorted()::iterator) {
                String rel = MAIN.relativize(p).toString();
                if (rel.equals(OWN)) {
                    continue;
                }
                String source = Files.readString(p);
                int r = count(read, source);
                int w = count(write, source);
                if (r > 0) {
                    readers.put(rel, r);
                }
                if (w > 0) {
                    writers.put(rel, w);
                }
            }
        }
        assertThat(readers.keySet()).as("the read signal's callers").containsExactlyInAnyOrderElementsOf(READERS.keySet());
        assertThat(writers.keySet()).as("the write signal's callers").containsExactlyInAnyOrderElementsOf(WRITERS.keySet());
    }

    private static int count(Pattern shape, String source) {
        Matcher m = shape.matcher(COMMENTS.matcher(source).replaceAll(""));
        int n = 0;
        while (m.find()) {
            n++;
        }
        return n;
    }

    private static int count(String source) {
        String code = COMMENTS.matcher(source).replaceAll("");
        int n = 0;
        for (Pattern shape : SHAPES) {
            Matcher m = shape.matcher(code);
            while (m.find()) {
                n++;
            }
        }
        return n;
    }

    private static Map<String, Integer> shapesPerFile() throws IOException {
        assertThat(MAIN).as("the scan runs from the service module directory").exists();
        Map<String, Integer> out = new LinkedHashMap<>();
        int files = 0;
        try (Stream<Path> walk = Files.walk(MAIN)) {
            for (Path p : (Iterable<Path>) walk.filter(f -> f.toString().endsWith(".java")).sorted()::iterator) {
                String rel = MAIN.relativize(p).toString();
                files++;
                if (rel.equals(OWN)) {
                    continue;
                }
                int n = count(Files.readString(p));
                if (n > 0) {
                    out.put(rel, n);
                }
            }
        }
        assertThat(files).as("non-vacuity: the scan read the engine's sources").isGreaterThan(300);
        return out;
    }
}
