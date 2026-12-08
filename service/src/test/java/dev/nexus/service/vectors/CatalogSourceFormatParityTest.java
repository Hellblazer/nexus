// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

import static dev.nexus.service.jooq.nexus.Routines.catalogSourceFormat;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-6pfgb.62: the derived {@code source_format} rule has ONE SQL definition, {@code
 * nexus.catalog_source_format(content_type, file_path)} (vectors-043), and the Java copy the label stage keeps
 * ({@link ManifestLabelStage#derivedFormat}) must agree with it on every input.
 *
 * <p>Three things are pinned:
 * <ul>
 *   <li>PARITY. The same (content_type, file_path) rows go through the Java rule and through the function, and each
 *       gives the answer the shared table (catalog-source-format-cases.json) states. The rows are the edge cases the
 *       gate named (a {@code .md} file under catalog type {@code code}, an upper-case {@code .PDF}, a directory dot, no
 *       extension, an unknown type) and the ones around them (a dotfile, a double extension, a trailing dot or slash,
 *       NULL arguments, a type in the wrong case). The matrix must reach every answer the rule has, so a matrix that
 *       drifted into one branch cannot pass quietly.</li>
 *   <li>CATALOG PROPERTIES. LANGUAGE sql, IMMUTABLE, PARALLEL SAFE, SECURITY INVOKER, no SET clause, scalar,
 *       executable by the service role: what lets the planner inline it and a GENERATED column (nexus-6pfgb.23)
 *       call it.</li>
 *   <li>NO SECOND COPY. The three {@code manifest_search_<dim>} bodies call the function in code (comments removed)
 *       and no longer hold the inline CASE.</li>
 * </ul>
 * Everything database-side is typed jOOQ or a catalog read, so this class adds nothing to the raw-SQL ratchet.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CatalogSourceFormatParityTest {

    private static final String SVC_ROLE = "svc_src_format";
    private static final String SVC_PASS = "svc_src_format_pass";

    /** One row of the matrix; {@code null} stands for SQL NULL on the SQL side and a null reference in Java. */
    record In(String contentType, String filePath) {
        @Override
        public String toString() {
            return "(" + contentType + ", " + filePath + ")";
        }
    }

    /** One row of the shared table: the inputs and the answer the rule must give (null: none). */
    record Case(In in, String answer) {}

    /**
     * The rows and their answers, the table the client's tests/test_6pfgb8_23_indexed_meta.py reads too
     * (nexus-2jomg.7). The answers are written out in the file from the rule, never computed by the code under
     * test, so the Java rule, the SQL function and the Python copy are each held to the same answer row by row.
     * A row's optional {@code why} is documentation; this reader ignores it.
     */
    private static final String MATRIX_RESOURCE = "/catalog-source-format-cases.json";

    private static final List<Case> MATRIX = readMatrix();

    private static List<Case> readMatrix() {
        try (InputStream raw = CatalogSourceFormatParityTest.class.getResourceAsStream(MATRIX_RESOURCE)) {
            if (raw == null) {
                throw new IllegalStateException("resource " + MATRIX_RESOURCE + " is missing");
            }
            List<Case> rows = new ArrayList<>();
            for (JsonNode c : new ObjectMapper().readTree(raw).get("cases")) {
                rows.add(fromRow(c));
            }
            return List.copyOf(rows);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** One row of the file. An absent key throws, as the Python reader's KeyError does; {@code why} is not read. */
    static Case fromRow(JsonNode row) {
        return new Case(new In(text(row, "content_type"), text(row, "file_path")), text(row, "answer"));
    }

    /** A present JSON null is null; an absent key throws. */
    private static String text(JsonNode row, String field) {
        JsonNode v = row.get(field);
        if (v == null) {
            throw new IllegalStateException("row " + row + " has no \"" + field + "\" key");
        }
        return v.isNull() ? null : v.asText();
    }

    PostgreSQLContainer<?> pg;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
    }

    @AfterAll
    void stop() {
        if (pg != null) pg.stop();
    }

    private String sql(DSLContext ctx, In in) {
        return ctx.select(catalogSourceFormat(
                DSL.val(in.contentType(), SQLDataType.VARCHAR), DSL.val(in.filePath(), SQLDataType.VARCHAR)))
            .fetchOne(0, String.class);
    }

    @Test
    void javaAndSqlAgreeOnEveryRowOfTheMatrix_andTheMatrixReachesEveryAnswer() throws Exception {
        assertThat(MATRIX.size()).as("rows read from %s (the matrix had 41)", MATRIX_RESOURCE)
            .isGreaterThanOrEqualTo(41);
        List<String> disagreements = new ArrayList<>();
        Set<String> answers = new LinkedHashSet<>();
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            for (Case row : MATRIX) {
                In in = row.in();
                String java = ManifestLabelStage.derivedFormat(in.contentType(), in.filePath());
                String db = sql(ctx, in);
                answers.add(String.valueOf(row.answer()));
                if (!String.valueOf(row.answer()).equals(String.valueOf(java))
                    || !String.valueOf(row.answer()).equals(String.valueOf(db))) {
                    disagreements.add(in + ": expected=" + row.answer() + " java=" + java + " sql=" + db);
                }
            }
        }
        assertThat(disagreements)
            .as("rows where the Java rule or nexus.catalog_source_format differ from the table's answer")
            .isEmpty();
        // Non-vacuity: the matrix exercises each branch of the rule, so an agreement is not an agreement on 'null'.
        assertThat(answers).as("answers the matrix reached").containsExactlyInAnyOrder(
            "pdf", "markdown", "code", "prose", "null");
    }

    @Test
    void aRowReadsItsThreeKeys_aPresentNullIsNull_andAnAbsentKeyFailsLoud() throws Exception {
        var mapper = new ObjectMapper();
        Case row = fromRow(mapper.readTree(
            "{\"content_type\": null, \"file_path\": \"a.md\", \"answer\": \"markdown\", \"why\": \"x\"}"));
        assertThat(row.in()).isEqualTo(new In(null, "a.md"));
        assertThat(row.answer()).isEqualTo("markdown");
        assertThat(fromRow(mapper.readTree("{\"content_type\": \"\", \"file_path\": \"\", \"answer\": null}"))
            .answer()).as("a present JSON null is a null answer").isNull();
        for (String missing : List.of("content_type", "file_path", "answer")) {
            var node = (com.fasterxml.jackson.databind.node.ObjectNode) mapper.readTree(
                "{\"content_type\": \"code\", \"file_path\": \"x\", \"answer\": \"code\"}");
            node.remove(missing);
            assertThatThrownBy(() -> fromRow(node)).as("a row without %s", missing)
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("\"" + missing + "\"");
        }
    }

    @Test
    void theNamedEdgeCases_haveTheirExpectedAnswerOnTheSqlSide() throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            assertThat(sql(ctx, new In("code", "notes/readme.md"))).as(".md under catalog type code").isEqualTo("markdown");
            assertThat(sql(ctx, new In("code", "src/scan.PDF"))).as("upper-case .PDF").isEqualTo("pdf");
            assertThat(sql(ctx, new In("", "dir.pdf/file"))).as("a directory dot").isNull();
            assertThat(sql(ctx, new In("code", "Makefile"))).as("no extension, catalog type code").isEqualTo("code");
            assertThat(sql(ctx, new In("knowledge", ""))).as("an unknown type").isNull();
            assertThat(sql(ctx, new In(null, null))).as("NULL arguments").isNull();
        }
    }

    @Test
    void functionIsSqlImmutableParallelSafeSecurityInvokerAndExecutableByTheServiceRole() throws Exception {
        var proc = DSL.table(DSL.name("pg_catalog", "pg_proc"));
        var lang = DSL.table(DSL.name("pg_catalog", "pg_language"));
        var nsp = DSL.table(DSL.name("pg_catalog", "pg_namespace"));
        try (Connection su = pg.createConnection("")) {
            var rec = DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.field(DSL.name("l", "lanname"), String.class),
                        DSL.field(DSL.name("p", "provolatile"), String.class),
                        DSL.field(DSL.name("p", "prosecdef"), Boolean.class),
                        DSL.cast(DSL.field(DSL.name("p", "proconfig")), SQLDataType.VARCHAR),
                        DSL.field(DSL.name("p", "proretset"), Boolean.class),
                        DSL.field(DSL.name("p", "proparallel"), String.class),
                        DSL.function("has_function_privilege", Boolean.class, DSL.inline(SVC_ROLE),
                            DSL.field(DSL.name("p", "oid"), Object.class), DSL.inline("EXECUTE")))
                .from(proc.as("p"))
                .join(lang.as("l")).on(DSL.field(DSL.name("l", "oid")).eq(DSL.field(DSL.name("p", "prolang"))))
                .join(nsp.as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus")
                    .and(DSL.field(DSL.name("p", "proname"), String.class).eq("catalog_source_format")))
                .fetch();
            assertThat(rec).as("exactly one function of that name (no overload to inline the wrong one)").hasSize(1);
            var r = rec.get(0);
            assertThat(r.value1()).as("LANGUAGE sql, the only language the planner inlines").isEqualTo("sql");
            assertThat(r.value2()).as("IMMUTABLE, what a GENERATED column needs").isEqualTo("i");
            assertThat(r.value3()).as("SECURITY INVOKER: a SECURITY DEFINER function is never inlined").isFalse();
            assertThat(r.value4()).as("no SET clause: a function with proconfig is never inlined").isNull();
            assertThat(r.value5()).as("scalar, not set-returning").isFalse();
            assertThat(r.value6()).as("PARALLEL SAFE").isEqualTo("s");
            assertThat(r.value7()).as("nexus_svc can execute it").isTrue();
        }
    }

    private static final Pattern SQL_LINE_COMMENT = Pattern.compile("--[^\n]*");

    @Test
    void theThreeManifestSearchBodiesCallTheFunction_andHoldNoSecondCopyOfTheRule() throws Exception {
        var src = DSL.field(DSL.name("p", "prosrc"), String.class);
        try (Connection su = pg.createConnection("")) {
            for (String proname : List.of("manifest_search_384", "manifest_search_768", "manifest_search_1024")) {
                List<String> bodies = DSL.using(su, SQLDialect.POSTGRES).select(src)
                    .from(DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p"))
                    .where(DSL.field(DSL.name("p", "proname"), String.class).eq(proname))
                    .fetch(src);
                assertThat(bodies).as("non-vacuity: exactly one %s", proname).hasSize(1);
                String body = SQL_LINE_COMMENT.matcher(bodies.get(0)).replaceAll("");
                assertThat(body).as(proname).contains("nexus.catalog_source_format(d.content_type, d.file_path)");
                assertThat(body).as(proname + " must not open-code the extension rule")
                    .doesNotContain("substring(d.file_path").doesNotContain("'markdown'");
            }
        }
    }
}
