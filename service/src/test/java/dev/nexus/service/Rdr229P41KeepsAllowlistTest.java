// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.1 A4 (nexus-p2m1x.35): the named allowlist of P4.1 keeps ({@code rdr229/p41-keeps.tsv}; design draft [53192] section 6, "a tsv beside p31-checks.tsv: file,
 * symbol, reason, the step that ends it") and the scan that reads it. After step 5 {@code catalog_collections.superseded_by} is gone, so a statement that still names it
 * fails 42703; this reports a reference to it, in the main sources, whose enclosing member is not on the list. A listed row is a keep with a reason and an end step,
 * never a plain read: the kinds are fixed ({@link #KINDS}).
 *
 * <p>REPORT MODE (CLAUDE.md rule (h): it is an accounting check over source text). Owner: linda (the RDR-229 P4.1 combine lane). The incident it answers: references
 * to the registry's {@code superseded_by} text column surviving into step 5, the same class as the step-4 Java writer gap that {@code Rdr229P41Step4WritersTest} found.
 * It has no numeric value, so it has no alarm line. An unlisted reference prints a {@code ::warning::} line naming the member and the kind the row would need, and a
 * summary line carries the counts; neither fails the run. Only Sam can make it enforce. The one hard assertion is non-vacuity: the scan must read the main tree and
 * find at least one listed member, or it fails. The 15 tables' name columns are held by the chunk-package scan, the P3.5c census and the writer census, not here.
 *
 * <p>A listed row whose member no longer names the column is counted as stale (the row can go at P4.G). {@link #theReportNamesAReferenceOutsideTheList} plants one.
 */
class Rdr229P41KeepsAllowlistTest {

    private static final Path MAIN = Path.of("src", "main", "java", "dev", "nexus", "service");
    private static final Set<String> KINDS = Set.of("WRITER", "ARBITER", "GATED_READ", "STAGE_COLUMN", "MOVE_TEXT", "WIRE_KEY", "NAME_ONLY", "TEST_ONLY");

    /**
     * The registry's text column: the jOOQ field, any quoted {@code "superseded_by"} (a plain or qualified {@code DSL.name}, a constant, a probe's
     * literal), and a column qualified in SQL text ({@code t.superseded_by}).
     */
    private static final Pattern REFERENCE = Pattern.compile("\\.SUPERSEDED_BY\\b|\"superseded_by\"|\\b[a-z]\\w*\\.superseded_by\\b");
    /**
     * A wire-row key, a Map or JSON key and not a column: {@code row.get("superseded_by")}, {@code containsKey(...)}, {@code put("superseded_by", value)},
     * {@code getOrDefault("superseded_by", d)}. A jOOQ {@code record.get("superseded_by", String.class)} is not skipped: it reads the column by name.
     */
    private static final Pattern WIRE_KEY = Pattern.compile("\\b(?:get|containsKey)\\(\"superseded_by\"\\)|\\b(?:put|getOrDefault)\\(\"superseded_by\",");
    /** A member declaration of the top-level class (4 spaces of indent): its modifiers, type, then the name before "(" or "=". */
    private static final Pattern MEMBER = Pattern.compile(
        "^ {4}(?=[^\\s@}])(?:(?:public|private|protected|static|final|synchronized|abstract)\\s+)*[\\w<>\\[\\],.?]+(?:\\s[\\w<>\\[\\],.?]+)*?\\s(\\w+)\\s*(?:\\(|=)");

    /** {@code file|symbol} of every reference in {@code src}, comments skipped. */
    static Map<String, Integer> references(String file, String src) {
        List<String> lines = src.lines().toList();
        Map<String, Integer> found = new LinkedHashMap<>();
        for (int i = 0; i < lines.size(); i++) {
            String t = lines.get(i).strip();
            if (t.startsWith("*") || t.startsWith("//") || t.startsWith("/*") || !REFERENCE.matcher(lines.get(i)).find()
                || WIRE_KEY.matcher(lines.get(i)).find()) {
                continue;
            }
            String symbol = "?";
            for (int j = i; j >= 0; j--) {
                Matcher m = MEMBER.matcher(lines.get(j));
                if (m.find()) {
                    symbol = m.group(1);
                    break;
                }
            }
            found.merge(file + "|" + symbol, 1, Integer::sum);
        }
        return found;
    }

    private static Map<String, String[]> allowlist() throws IOException {
        try (InputStream in = Rdr229P41KeepsAllowlistTest.class.getClassLoader().getResourceAsStream("rdr229/p41-keeps.tsv")) {
            assertThat(in).as("test resource rdr229/p41-keeps.tsv").isNotNull();
            Map<String, String[]> rows = new LinkedHashMap<>();
            boolean header = true;
            for (String line : new String(in.readAllBytes(), StandardCharsets.UTF_8).lines().toList()) {
                if (line.isBlank() || line.startsWith("#")) {
                    continue;
                }
                if (header) {
                    header = false;   // file, symbol, kind, reason, ends
                    continue;
                }
                String[] c = line.split("\t", -1);
                assertThat(c).as("five columns: %s", line).hasSize(5);
                assertThat(rows.put(c[0] + "|" + c[1], c)).as("a row once: %s|%s", c[0], c[1]).isNull();
            }
            return rows;
        }
    }

    private static List<String> outsideTheList(Map<String, Integer> found, Map<String, String[]> list) {
        List<String> out = new ArrayList<>();
        found.forEach((k, n) -> {
            if (!list.containsKey(k)) {
                out.add(k + " (" + n + " reference" + (n == 1 ? "" : "s") + ")");
            }
        });
        return out;
    }

    /** The report lines for {@code found} against {@code list}: one ::warning:: per unlisted member. */
    static List<String> report(Map<String, Integer> found, Map<String, String[]> list) {
        List<String> lines = new ArrayList<>();
        for (String unlisted : outsideTheList(found, list)) {
            lines.add("::warning::p41-keeps: " + unlisted + " names catalog_collections.superseded_by outside the keeps list; add a row of kind "
                + new TreeSet<>(KINDS) + " with its reason and end step (gated on RegistryLive), or write it id-only");
        }
        return lines;
    }

    @Test
    void reportsReferencesToTheDroppedRegistryColumnOutsideTheKeepsList() throws IOException {
        Map<String, String[]> list = allowlist();
        Map<String, Integer> found = new LinkedHashMap<>();
        int files = 0;
        try (Stream<Path> walk = Files.walk(MAIN)) {
            for (Path p : walk.filter(f -> f.toString().endsWith(".java")).sorted().toList()) {
                String rel = MAIN.relativize(p).toString().replace('\\', '/');
                if (rel.startsWith("jooq/")) {
                    continue;   // generated
                }
                files++;
                references(rel, Files.readString(p)).forEach((k, n) -> found.merge(k, n, Integer::sum));
            }
        }
        List<String> malformed = new ArrayList<>();
        for (String[] row : list.values()) {
            if (!KINDS.contains(row[2]) || row[3].isBlank() || row[4].isBlank()) {
                malformed.add(row[0] + "|" + row[1]);
            }
        }
        TreeSet<String> stale = new TreeSet<>(list.keySet());
        stale.removeAll(found.keySet());
        List<String> warnings = report(found, list);
        warnings.forEach(System.err::println);
        System.err.println("p41-keeps: files=" + files + " members=" + found.size() + " listed=" + list.size() + " stale=" + stale.size()
            + " unlisted=" + warnings.size() + " malformed-rows=" + malformed.size() + " stale-rows=" + stale);

        // the one hard assertion: the scan looked at something
        assertThat(files).as("non-vacuity: the scan read the main tree").isGreaterThan(100);
        assertThat(found.keySet().stream().filter(list::containsKey).count()).as("non-vacuity: the scan found a listed member").isGreaterThan(0);
    }

    @Test
    void theReportNamesAReferenceOutsideTheList() throws IOException {
        String planted = """
            package dev.nexus.service.db;
            final class Planted {
                static Object reader(org.jooq.DSLContext ctx) {
                    return ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY).from(CATALOG_COLLECTIONS).fetch();
                }
                // CATALOG_COLLECTIONS.SUPERSEDED_BY in a comment is not a reference
            }
            """;
        Map<String, Integer> found = references("db/Planted.java", planted);
        assertThat(found).containsExactly(Map.entry("db/Planted.java|reader", 1));
        assertThat(report(found, allowlist())).singleElement().asString()
            .startsWith("::warning::p41-keeps: db/Planted.java|reader (1 reference)").contains("WRITER").contains("GATED_READ");
    }
}
