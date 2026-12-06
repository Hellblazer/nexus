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
 * fails 42703; this fails on a reference to it, in the main sources, whose enclosing member is not on the list. A listed row is a keep with a reason and an end step,
 * never a plain read: the kinds are fixed ({@link #KINDS}). Owner: linda (the RDR-229 P4.1 combine lane). The incident it answers: the design's stage B pin, which
 * named such an allowlist and had none to read. The 15 tables' name columns are held by the chunk-package scan, the P3.5c census and the writer census, not here.
 *
 * <p>Non-vacuity: the scan counts the files it read and the references it matched and fails when it read none. A listed row whose member no longer names the column is
 * printed (the row can go at P4.G) and does not fail the run. {@link #theScanSeesAReferenceOutsideTheList} plants one.
 */
class Rdr229P41KeepsAllowlistTest {

    private static final Path MAIN = Path.of("src", "main", "java", "dev", "nexus", "service");
    private static final Set<String> KINDS = Set.of("WRITER", "ARBITER", "GATED_READ", "STAGE_COLUMN", "TEST_ONLY");

    /** The registry's text column, as a jOOQ field or a name. */
    private static final Pattern REFERENCE = Pattern.compile("\\.SUPERSEDED_BY\\b|DSL\\.name\\(\"superseded_by\"\\)");
    /** A member declaration of the top-level class (4 spaces of indent): its modifiers, type, then the name before "(" or "=". */
    private static final Pattern MEMBER = Pattern.compile(
        "^ {4}(?=[^\\s@}])(?:(?:public|private|protected|static|final|synchronized|abstract)\\s+)*[\\w<>\\[\\],.?]+(?:\\s[\\w<>\\[\\],.?]+)*?\\s(\\w+)\\s*(?:\\(|=)");

    /** {@code file|symbol} of every reference in {@code src}, comments skipped. */
    static Map<String, Integer> references(String file, String src) {
        List<String> lines = src.lines().toList();
        Map<String, Integer> found = new LinkedHashMap<>();
        for (int i = 0; i < lines.size(); i++) {
            String t = lines.get(i).strip();
            if (t.startsWith("*") || t.startsWith("//") || t.startsWith("/*") || !REFERENCE.matcher(lines.get(i)).find()) {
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

    @Test
    void everyReferenceToTheDroppedRegistryColumnIsAKeepWithAReasonAndAnEnd() throws IOException {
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
        System.err.println("KEEPS-ALLOWLIST files=" + files + " members-with-a-reference=" + found.size() + " listed=" + list.size());
        assertThat(files).as("non-vacuity: the scan read the main tree").isGreaterThan(100);
        assertThat(found).as("non-vacuity: the scan matched references").hasSizeGreaterThan(10);

        assertThat(outsideTheList(found, list)).as("a member of the main sources names catalog_collections.superseded_by outside the P4.1 keeps list "
            + "(gate it on RegistryLive and add a row with its reason, or write it id-only)").isEmpty();
        for (String[] row : list.values()) {
            assertThat(KINDS).as("kind of %s|%s", row[0], row[1]).contains(row[2]);
            assertThat(row[3]).as("reason of %s|%s", row[0], row[1]).isNotBlank();
            assertThat(row[4]).as("the step that ends %s|%s", row[0], row[1]).isNotBlank();
        }
        TreeSet<String> stale = new TreeSet<>(list.keySet());
        stale.removeAll(found.keySet());
        System.err.println("KEEPS-ALLOWLIST stale rows (removable): " + stale);
    }

    @Test
    void theScanSeesAReferenceOutsideTheList() throws IOException {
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
        assertThat(outsideTheList(found, allowlist())).containsExactly("db/Planted.java|reader (1 reference)");
    }
}
