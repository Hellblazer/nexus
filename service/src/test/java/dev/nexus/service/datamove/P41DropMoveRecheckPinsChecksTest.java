// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, critique S2): recheck (b) of the drop move's on_complete requires every validated CHECK the stamp left on the
 * four dropped chunk-family tables. The list in the SQL repeats two files, {@code p31-checks.tsv} (the NAME_ID and NOT_NULL rows of the four tables) and
 * {@code p41-idnn-checks.tsv} (every row of the four tables), so a CHECK added to either file and not to the recheck would let a drop run with its invariant
 * unproven, and one renamed in a file and not in the recheck would refuse every drop. This test reads the rows out of the SQL and the two files and holds
 * the sets equal, both ways. No database.
 */
class P41DropMoveRecheckPinsChecksTest {

    /** The tables whose name column the drop move's step 2 drops. */
    static final Set<String> DROPPED = Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");

    /** One pair of the recheck's VALUES list: ('table', 'constraint'); only the names that end as a stamp or id NOT NULL CHECK's do. */
    private static final Pattern PAIR = Pattern.compile("\\('(\\w+)',\\s*'(\\w+_(?:check|not_null))'\\)");

    @Test
    void theRecheckRequiresExactlyTheValidatedChecksOfTheTwoTsvsForTheFourDroppedTables() throws IOException {
        Set<String> tsv = new TreeSet<>();
        tsv.addAll(tsvChecks("db/rdr229/p31-checks.tsv", Set.of("NAME_ID", "NOT_NULL")));
        tsv.addAll(tsvChecks("db/rdr229/p41-idnn-checks.tsv", Set.of("NAME_ID", "NOT_NULL")));
        assertThat(tsv).as("non-vacuity: the files hold the four NAME_ID rows, chunks' NOT_NULL and the two vectors-088 NOT_NULL rows, plus topic_assignments'")
            .hasSize(8);
        Set<String> sql = new TreeSet<>();
        Matcher m = PAIR.matcher(recheckBlock(P41DropMove.onComplete()));
        while (m.find()) {
            sql.add(m.group(1) + "." + m.group(2));
        }
        assertThat(sql).as("the recheck's CHECK list == the tsv rows of the four dropped tables").containsExactlyElementsOf(tsv);
    }

    /** The recheck judges the CHECK validated, not merely present: a rewrite that dropped convalidated would let a NOT VALID one through. */
    @Test
    void theRecheckJudgesEachCheckValidated() throws IOException {
        String block = recheckBlock(P41DropMove.onComplete());
        int at = block.indexOf("AS k(tbl, name)\n     WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c\n                        WHERE c.conname = k.name AND c.contype = 'c' AND c.convalidated");
        assertThat(at).as("the CHECK list is judged contype = 'c' and convalidated").isPositive();
    }

    /** The tsv rows of the four dropped tables of these kinds, as table.constraint (a '-' constraint, a HISTORY row's, is no CHECK). */
    static Set<String> tsvChecks(String resource, Set<String> kinds) throws IOException {
        Set<String> out = new TreeSet<>();
        for (String line : lines(resource)) {
            if (line.startsWith("#") || line.isBlank() || line.startsWith("table\t")) {
                continue;
            }
            String[] f = line.split("\t", -1);
            if (f.length >= 5 && DROPPED.contains(f[0]) && kinds.contains(f[4]) && !f[3].equals("-")) {
                out.add(f[0] + "." + f[3]);
            }
        }
        return out;
    }

    private static String recheckBlock(String sql) {
        return sql.substring(sql.indexOf("$p41recheck$"), sql.lastIndexOf("$p41recheck$"));
    }

    private static java.util.List<String> lines(String resource) throws IOException {
        try (InputStream in = P41DropMove.class.getClassLoader().getResourceAsStream(resource)) {
            assertThat(in).as(resource).isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8).lines().toList();
        }
    }
}
