// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.MemoryImports;
import dev.nexus.service.db.MemoryRepository;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4, test 14): the writers of {@code nexus.memory} are a closed census, and a writer
 * added later is named here or this fails. The census is keyed by class and method, not by line. Three scans:
 * <ol>
 *   <li>the source scan finds every {@code update(MEMORY)}, {@code insertInto(MEMORY...)} and {@code deleteFrom(MEMORY)}
 *       in {@code service/src/main} and the class that owns each, and fails on a writer the census does not list and on a
 *       census entry the scan did not find (a scan that finds fewer writers than the census has is broken);</li>
 *   <li>a string-literal scan finds DML on {@code nexus.memory} written as text, and fails on any;</li>
 *   <li>a reflection scan names every public method of {@link MemoryRepository} and {@link MemoryImports} as a read or as
 *       a write of the census, so a new public write method is named.</li>
 * </ol>
 * Every writer is either one that posts its notice ({@code POSTS}: its body or its callers' hand the changed rows to
 * {@code MemoryNotices}) or one that posts none by design, with the reason. Each scan carries a non-vacuity floor.
 */
class MemoryWriterCensusTest {

    private enum Kind { POSTS, BY_DESIGN }

    /** {@code handsOver}: the method of the class that hands the changed rows to {@code MemoryNotices} (a POSTS writer's own, unless named). */
    private record Entry(Kind kind, String reason, String handsOver) {
    }

    private static Entry posts() {
        return new Entry(Kind.POSTS, "", null);
    }

    /** A writer whose notices are handed over by another method of its class: the writer only changes the row. */
    private static Entry postsVia(String method) {
        return new Entry(Kind.POSTS, "", method);
    }

    private static Entry none(String reason) {
        return new Entry(Kind.BY_DESIGN, reason, null);
    }

    /** The census, by {@code Class.method}. */
    private static final Map<String, Entry> CENSUS = new TreeMap<>(Map.ofEntries(
        Map.entry("MemoryRepository.delete", posts()),
        Map.entry("MemoryRepository.deleteById", posts()),
        Map.entry("MemoryRepository.expire", posts()),
        Map.entry("MemoryRepository.reap", none("removes rows a quarantine already hid; their delete notice went out then")),
        Map.entry("MemoryRepository.restore", posts()),
        Map.entry("MemoryRepository.insertSummary", none("the rollup mark: it changes nothing a reader acts on")),
        Map.entry("MemoryRepository.mergeMemories", posts()),
        Map.entry("MemoryRepository.replaceMemory", posts()),
        Map.entry("MemoryRepository.putOrMerge", posts()),
        Map.entry("MemoryRepository.trackAccess", none("access tracking on a read; a notice would loop the reader through its own reads")),
        Map.entry("MemoryRepository.batchTrackAccess", none("access tracking on a read; a notice would loop the reader through its own reads")),
        Map.entry("MemoryRepository.doUpsert", posts()),
        Map.entry("MemoryImports.importBatch", posts()),
        Map.entry("MemoryImports.doImport", posts()),
        Map.entry("IdentityBoard.setTitle", postsVia("postRetitle")),
        Map.entry("IdentityBoard.deleteEntries", posts()),
        Map.entry("IdentityFenceReads.stampMemory", none("the identity stamp: identity is not a field /get returns")),
        Map.entry("TenantImportLoad.run", none("the tenant import fills an empty tenant; a reader reconciles when it starts"))));

    /** Public methods of the two repositories that only read. Every other public method must be in the census. */
    private static final Set<String> READS = Set.of(
        "findByProject", "findByTitle", "findById", "resolveTitle", "search", "searchPage", "listEntries", "countEntries",
        "getProjectsWithPrefix", "searchGlob", "searchByTag", "getAll", "listQuarantined", "listSummaries", "flagStaleMemories");

    /** Public write methods and the census entries they run through. */
    private static final Map<String, List<String>> PUBLIC_WRITES = Map.of(
        "MemoryRepository.upsert", List.of("MemoryRepository.doUpsert"),
        "MemoryRepository.delete", List.of("MemoryRepository.delete"),
        "MemoryRepository.deleteById", List.of("MemoryRepository.deleteById"),
        "MemoryRepository.expire", List.of("MemoryRepository.expire"),
        "MemoryRepository.reap", List.of("MemoryRepository.reap"),
        "MemoryRepository.restore", List.of("MemoryRepository.restore"),
        "MemoryRepository.insertSummary", List.of("MemoryRepository.insertSummary"),
        "MemoryRepository.mergeMemories", List.of("MemoryRepository.mergeMemories"),
        "MemoryRepository.replaceMemory", List.of("MemoryRepository.replaceMemory"),
        "MemoryRepository.putOrMerge", List.of("MemoryRepository.putOrMerge"));

    private static final Pattern WRITER = Pattern.compile("(?:\\.update\\(MEMORY\\)|\\.insertInto\\(MEMORY\\b|\\.deleteFrom\\(MEMORY\\))");
    /** A method declared directly in the class: four spaces of indent, not a statement of a method body. */
    private static final Pattern METHOD = Pattern.compile(
        "^ {4}(?! )(?:(?:public|private|protected|static|final|synchronized)\\s+)*(?!return\\b|new\\b|throw\\b|if\\b|for\\b|while\\b|else\\b|try\\b)"
            + "[\\w<>\\[\\],.? ]+?\\s+(\\w+)\\s*\\(", Pattern.MULTILINE);
    /** A string literal on one line that holds DML on nexus.memory. */
    private static final Pattern DML_LITERAL = Pattern.compile(
        "\"(?:[^\"\\\\\n]|\\\\.)*\\b(?:"
            + "insert\\s+into\\s+(?:nexus\\.)?\\\\?\"?memory\\\\?\"?\\s*(?:\\(|values|select|default)"
            + "|update\\s+(?:nexus\\.)?\\\\?\"?memory\\\\?\"?\\s+set\\b"
            + "|delete\\s+from\\s+(?:nexus\\.)?\\\\?\"?memory\\\\?\"?\\s+where\\b"
            + ")(?:[^\"\\\\\n]|\\\\.)*\"",
        Pattern.CASE_INSENSITIVE);
    private static final Pattern COMMENTS = Pattern.compile("/\\*.*?\\*/|//[^\n]*", Pattern.DOTALL);

    private static List<Path> sources() throws IOException {
        try (Stream<Path> files = Files.walk(Path.of("src", "main", "java"))) {
            return files.filter(f -> f.toString().endsWith(".java")).sorted().toList();
        }
    }

    private static String cls(Path f) {
        String n = f.getFileName().toString();
        return n.substring(0, n.length() - ".java".length());
    }

    /** The method each writer statement sits in: the last method declaration above it. */
    private static Set<String> writersIn(Path f, String src) {
        Set<String> out = new TreeSet<>();
        Matcher w = WRITER.matcher(src);
        while (w.find()) {
            Matcher m = METHOD.matcher(src.substring(0, w.start()));
            String method = null;
            while (m.find()) {
                method = m.group(1);
            }
            out.add(cls(f) + "." + method);
        }
        return out;
    }

    @Test
    void everyWriterOfTheMemoryTableIsInTheCensusAndEveryCensusWriterIsFound() throws IOException {
        Set<String> found = new TreeSet<>();
        int files = 0;
        for (Path f : sources()) {
            String src = Files.readString(f);
            files++;
            found.addAll(writersIn(f, src));
        }
        // TenantImportLoad is a generic INSERT ... SELECT per registry table, with memory among them: it names no MEMORY, so it is added by name.
        assertThat(Files.readString(Path.of("src", "main", "java", "dev", "nexus", "service", "db", "TenantImportLoad.java")))
            .as("the tenant import load still exists, and is the census's one generic writer").contains("class TenantImportLoad");
        found.add("TenantImportLoad.run");

        assertThat(files).as("non-vacuity: the scan walked the engine sources").isGreaterThan(300);
        assertThat(found).as("non-vacuity: the scan found at least the census's typed writers").hasSizeGreaterThanOrEqualTo(15);
        Set<String> unclassified = new TreeSet<>(found);
        unclassified.removeAll(CENSUS.keySet());
        assertThat(unclassified).as("a writer of nexus.memory the census does not list").isEmpty();
        Set<String> missing = new TreeSet<>(CENSUS.keySet());
        missing.removeAll(found);
        assertThat(missing).as("a census writer the scan did not find: the scan or the census is stale").isEmpty();
    }

    /** What a method that hands rows to the poster contains: the shared collector, a change, or the post call. */
    private static final Pattern HANDS_OVER = Pattern.compile("\\bnoted\\(|\\bchanges\\.add\\(|\\bnotices\\.post\\(|new MemoryNotices\\.Change\\(");

    /** The text of every method named {@code name} in {@code src} (an overload each), from its declaration to its closing brace. */
    private static List<String> methodBodies(String src, String name) {
        List<String> out = new ArrayList<>();
        Matcher m = METHOD.matcher(src);
        while (m.find()) {
            if (!m.group(1).equals(name)) {
                continue;
            }
            int open = src.indexOf('{', m.end());
            int semi = src.indexOf(';', m.end());
            if (open < 0 || (semi >= 0 && semi < open)) {
                continue;   // a declaration with no body
            }
            int depth = 0;
            int i = open;
            for (; i < src.length(); i++) {
                char c = src.charAt(i);
                if (c == '{') {
                    depth++;
                } else if (c == '}' && --depth == 0) {
                    break;
                }
            }
            out.add(src.substring(m.start(), i + 1));
        }
        return out;
    }

    @Test
    void everyWriterThatPostsHandsItsChangedRowsToMemoryNotices() throws IOException {
        int checked = 0;
        for (var e : CENSUS.entrySet()) {
            if (e.getValue().kind() != Kind.POSTS) {
                continue;
            }
            String cls = e.getKey().substring(0, e.getKey().indexOf('.'));
            String method = e.getValue().handsOver() != null ? e.getValue().handsOver() : e.getKey().substring(cls.length() + 1);
            Path f;
            try (Stream<Path> files = Files.walk(Path.of("src", "main", "java"))) {
                f = files.filter(p -> p.getFileName().toString().equals(cls + ".java")).findFirst().orElseThrow();
            }
            String src = COMMENTS.matcher(Files.readString(f)).replaceAll(" ");
            List<String> bodies = methodBodies(src, method);
            assertThat(bodies).as(e.getKey() + ": the method that hands its rows over, " + cls + "." + method + ", was found").isNotEmpty();
            assertThat(bodies).as(e.getKey() + ": " + cls + "." + method + " hands its changed rows to MemoryNotices (noted(, changes.add( or notices.post()")
                .anyMatch(b -> HANDS_OVER.matcher(b).find());
            checked++;
        }
        assertThat(checked).as("non-vacuity: the posting writers examined").isGreaterThanOrEqualTo(9);
    }

    @Test
    void noMainSourceWritesDmlOnTheMemoryTableAsText() throws IOException {
        List<String> hits = new ArrayList<>();
        int literals = 0;
        for (Path f : sources()) {
            String src = COMMENTS.matcher(Files.readString(f)).replaceAll(" ");
            literals += (int) src.chars().filter(c -> c == '"').count() / 2;
            Matcher m = DML_LITERAL.matcher(src);
            while (m.find()) {
                hits.add(f + ": " + m.group().replace('\n', ' '));
            }
        }
        assertThat(literals).as("non-vacuity: the scan read string literals").isGreaterThan(10_000);
        assertThat(hits).as("DML on nexus.memory written as a string literal: a writer outside the typed census").isEmpty();
    }

    @Test
    void everyPublicMethodOfTheMemoryRepositoriesIsARead_OrAWriteTheCensusNames() {
        Set<String> unnamed = new TreeSet<>();
        int examined = 0;
        for (Class<?> c : List.of(MemoryRepository.class, MemoryImports.class)) {
            for (Method m : c.getDeclaredMethods()) {
                if (!Modifier.isPublic(m.getModifiers()) || m.isSynthetic()) {
                    continue;
                }
                examined++;
                String key = c.getSimpleName() + "." + m.getName();
                boolean read = READS.contains(m.getName());
                boolean write = PUBLIC_WRITES.containsKey(key) || CENSUS.containsKey(key)
                    || key.equals("MemoryImports.importRow") || key.equals("MemoryImports.importBatch");
                if (!read && !write) {
                    unnamed.add(key);
                }
            }
        }
        assertThat(examined).as("non-vacuity: public methods examined").isGreaterThanOrEqualTo(25);
        assertThat(unnamed).as("a public method that is neither a read nor a census write: name it").isEmpty();
        for (var e : PUBLIC_WRITES.entrySet()) {
            assertThat(CENSUS.keySet()).as(e.getKey() + " runs through a census writer").containsAll(e.getValue());
        }
        assertThat(Arrays.stream(MemoryImports.class.getDeclaredMethods()).filter(m -> Modifier.isPublic(m.getModifiers()))
            .map(Method::getName).collect(Collectors.toSet())).contains("importRow", "importBatch");
    }

    @Test
    void memoryImportsIsInTheStageBRouteEnumerationSources() throws IOException {
        String stageB = Files.readString(Path.of("src", "test", "java", "dev", "nexus", "service",
            "Rdr229P40StageBReadRouteEnumerationTest.java"));

        assertThat(stageB).as("T2_FAMILY_SOURCES names the import writes' new home").contains("db/MemoryImports.java");
    }
}
