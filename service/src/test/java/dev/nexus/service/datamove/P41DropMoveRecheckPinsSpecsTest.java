// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): recheck (b) of the drop move's on_complete lists the five id indexes {@link IdUniqueIndexPass} builds
 * after boot (the twins of the name indexes that go with their columns), and judges each as {@link IdUniqueIndexPass#valid} judges its spec: the table,
 * the key columns in order, uniqueness, the predicate. The SQL repeats those values, so a spec that changes (a column, a predicate, a table) and a
 * recheck that does not would refuse every drop (or, worse, let a different index through under the old name). This test reads the rows out of
 * {@code p41-drop-on-complete.sql} and each spec out of {@link IdUniqueIndexPass#SPECS}, and holds them equal. No database.
 */
class P41DropMoveRecheckPinsSpecsTest {

    /** The five, by name: the id indexes that stand in for a name index the drop removes. */
    static final List<String> PINNED = List.of("idx_ta_tenant_by_source_id", "idx_catalog_documents_collection_id_live",
        "idx_catalog_documents_collection_id_sensitive_live", "idx_catalog_documents_collection_id", "idx_catalog_chunks_collection_id");

    /** One row of the recheck's VALUES list: table, index, ARRAY of key columns, uniqueness, predicate (NULL, or a quoted literal). */
    private static final Pattern ROW = Pattern.compile(
        "\\('(\\w+)',\\s*'(\\w+)',\\s*ARRAY\\[([^\\]]*)\\],\\s*(true|false),\\s*(NULL(?:::[\\w.]+)?|'(?:[^']|'')*')\\)");

    record Row(String table, String index, List<String> columns, boolean unique, String predicate) { }

    @Test
    void theRecheckNamesTheFiveIndexesAndEachMatchesItsSpec() throws IOException {
        List<Row> rows = rows(sql());
        assertThat(rows).as("non-vacuity: the five rows were read out of the recheck").hasSize(5);
        assertThat(rows.stream().map(Row::index)).as("the recheck names exactly the five").containsExactlyInAnyOrderElementsOf(PINNED);
        for (Row row : rows) {
            List<IdUniqueIndexPass.Spec> specs = IdUniqueIndexPass.SPECS.stream().filter(s -> s.index().equals(row.index())).toList();
            assertThat(specs).as("the pass has exactly one spec named %s", row.index()).hasSize(1);
            IdUniqueIndexPass.Spec spec = specs.get(0);
            assertThat(row.table()).as("%s: table", row.index()).isEqualTo(spec.table());
            assertThat(String.join(", ", row.columns())).as("%s: key columns, in order", row.index()).isEqualTo(spec.columns());
            assertThat(row.unique()).as("%s: uniqueness", row.index()).isEqualTo(spec.unique());
            // IdUniqueIndexPass.valid compares pg_get_expr's text, which parenthesizes the predicate
            assertThat(row.predicate()).as("%s: predicate as pg_get_expr deparses it", row.index())
                .isEqualTo(spec.predicate() == null ? null : "(" + spec.predicate() + ")");
            assertThat(spec.optional()).as("%s: a spec whose table may be absent is not one the recheck can require", row.index()).isFalse();
        }
    }

    /** The recheck judges validity, readiness and uniqueness itself: a rewrite that dropped one would let a half-built index through. */
    @Test
    void theRecheckJudgesEachIndexValidReadyAndByItsRowsUniqueness() throws IOException {
        String sql = sql();
        String block = sql.substring(sql.indexOf("$p41recheck$"), sql.lastIndexOf("$p41recheck$"));   // the opening tag to the closing one
        int from = block.indexOf("AS s(tbl, idx, cols, uq, pred)");
        assertThat(from).as("non-vacuity: the rows' alias is in the recheck").isPositive();
        String judged = block.substring(from);
        assertThat(judged).contains("i.indisunique = s.uq").contains("i.indisvalid").contains("i.indisready")
            .contains("i.indnkeyatts = pg_catalog.cardinality(s.cols)").contains("IS NOT DISTINCT FROM s.pred");
    }

    static List<Row> rows(String sql) {
        List<Row> out = new ArrayList<>();
        Matcher m = ROW.matcher(sql);
        while (m.find()) {
            List<String> columns = new ArrayList<>();
            for (String c : m.group(3).split(",")) {
                columns.add(c.trim().replaceAll("^'|'$", ""));
            }
            String p = m.group(5);
            out.add(new Row(m.group(1), m.group(2), columns, Boolean.parseBoolean(m.group(4)),
                p.startsWith("NULL") ? null : p.substring(1, p.length() - 1).replace("''", "'")));
        }
        return out;
    }

    private static String sql() throws IOException {
        try (InputStream in = P41DropMove.class.getResourceAsStream(P41DropMove.ON_COMPLETE_RESOURCE)) {
            assertThat(in).as("the on_complete resource").isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }
}
