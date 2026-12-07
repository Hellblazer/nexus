// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.P41Step5Support;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Pattern;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P3.5b (nexus-p2m1x.24): the census of SQL readers of a collection name column
 * ({@code rdr229/p35b-reader-census.tsv}, generated from the changelog by {@code scripts/rdr229_p35b_reader_census.py}) must
 * name the same objects as the catalog of a fully migrated database. The script reads changelog text, so an object it cannot parse
 * (one built another way, one a later changeset replaced in a shape it misses) is absent from the file and would be left on the name
 * when P3.5b redefines the readers. This test asks the database which objects read a name column:
 * <ul>
 *   <li>views: {@code pg_depend} on a name column of a {@code nexus} relation, through the view's rewrite rule;</li>
 *   <li>functions: language sql or plpgsql, kind {@code f}, whose source (comments and string literals blanked) has a name column as a word;</li>
 *   <li>triggers: a column of {@code tgattr} that is a name column, or a name column in the WHEN clause;</li>
 *   <li>policies: a name column in the qualifier or the check.</li>
 * </ul>
 * The name columns are the {@code name_column} column of {@code db/rdr229/p31-checks.tsv}. Compared as sets of (kind, object), both ways,
 * the difference printed with the evidence line. A function that mentions a name column only in a write (an INSERT column list, a SET
 * target) is not in the census by design (writes are P3.1's); the query here does not tell reads from writes, so such an object would
 * show as live-only and is reported, not absorbed into the census.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P35bReaderCensusLiveCatalogTest {

    private static final String CHECKS_LIST = "db/rdr229/p31-checks.tsv";
    private static final String CENSUS = "rdr229/p35b-reader-census.tsv";

    /**
     * The census objects the catalog of this changelog-bodies store (after step 5's changesets) does not find, and only these: the census lists each reader's last definer in the changelog (the script excludes the files that redefine a reader
     * to read no name column: vectors-078's form A, and vectors-095's name-lookup rewrite), so an object a later redefinition or a drop has taken off the name columns is listed and not live. 28:
     * <ul>
     *   <li>seven that vectors-078 redefines (-1, -2, -4, -7, -13, -14, -15) to read the id: {@code catalog_collection_doc_owner}, {@code catalog_collections_owner_from_docs},
     *       {@code catalog_collection_tuple_duplicates_unscoped}, the trigger {@code catalog_documents_owner_to_collection} and the views {@code collection_doc_counts}, {@code collection_health_meta},
     *       {@code topics_with_counts};</li>
     *   <li>two views the drop shape no longer lets read a name column: {@code live_chunks}, {@code collection_vector_stats};</li>
     *   <li>seven name-from-id and name-from-chunk trigger functions, dropped with the columns they filled (step 4 and the drop move's shape);</li>
     *   <li>twelve that vectors-095's name-lookup changeset rewrites to the drop move's id-only bodies: {@code assign_from_chashes}, {@code cross_preview}, {@code taxonomy_coverage_counts} and
     *       {@code taxonomy_unassigned_chashes} of each dimension.</li>
     * </ul>
     */
    private static final Set<String> ABSENT_AFTER_STEP_5 = new java.util.TreeSet<>(java.util.stream.Stream.concat(
        Set.of(
            "function\tnexus.catalog_collection_doc_owner", "function\tnexus.catalog_collections_owner_from_docs",
            "function\tnexus.catalog_collection_tuple_duplicates_unscoped", "trigger\tnexus.catalog_documents.catalog_documents_owner_to_collection",
            "view\tnexus.collection_doc_counts", "view\tnexus.collection_health_meta", "view\tnexus.topics_with_counts",
            "view\tnexus.live_chunks", "view\tnexus.collection_vector_stats",
            "function\tnexus.catalog_document_chunks_name_from_chunk", "function\tnexus.catalog_document_chunks_name_from_id",
            "function\tnexus.chunk_orphaned_at_name_from_chunk", "function\tnexus.chunk_orphaned_at_name_from_id",
            "function\tnexus.chunks_name_from_id", "function\tnexus.topic_assignments_name_from_chunk",
            "function\tnexus.topic_assignments_name_from_id").stream(),
        java.util.stream.Stream.of("assign_from_chashes_", "cross_preview_", "taxonomy_coverage_counts_", "taxonomy_unassigned_chashes_")
            .flatMap(f -> java.util.stream.Stream.of("384", "768", "1024").map(d -> "function\tnexus." + f + d))).toList());

    private PostgreSQLContainer<?> pg;
    private boolean step5Applied;
    private final Map<String, String> live = new LinkedHashMap<>();
    private final TreeSet<String> census = new TreeSet<>();
    private List<String> nameColumns;

    @BeforeAll
    void readBothSides() throws Exception {
        nameColumns = nameColumnsOfTheChecksList();
        readCensus();
        // The store the census describes is a changelog-bodies store, not the one a real P4.1 step 5 leaves (a real drop's on_complete writes its own function bodies, which the changelog's differ from). The POST2 shape with the drop move and the name-key drop move complete, then the engine's next boot over the real changelog, which
        // applies step 4, step 5's name-lookup rewrite and step 5's registry changeset (the 44 name-path functions are dropped, the registry's name columns are gone). A fresh walk still holds the 44
        // functions, which the census (the post-step-5 last definers) rightly does not list. The drop move's own on_complete is not run, so the bodies are the changelog's: what the census reads, which is why it is pinned to this store and not to the real post-drop one.
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            P41Step5Support.bootPost2WithTheChangelogBodies(su);
            P41Step5Support.migrate(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            step5Applied = !PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by");
            liveViews(ctx);
            liveFunctions(ctx);
            liveTriggers(ctx);
            livePolicies(ctx);
        }
    }

    @AfterAll
    void stop() {
        if (pg != null) {
            pg.stop();
        }
    }

    @Test
    void theStoreExaminedIsTheOneStep5Leaves() {
        assertThat(step5Applied).as("non-vacuity: superseded_by is dropped from the registry, so step 5's registry changeset applied").isTrue();
        assertThat(live.keySet()).as("the 44 name-path functions step 5 drops read a name column and are not live")
            .doesNotContain("function\tnexus.plain_search_384", "function\tnexus.hybrid_search_384", "function\tnexus.chunk_live_owners");
    }

    @Test
    void theQueryExaminedTheCatalog_notAnEmptySet() {
        assertThat(nameColumns).as("the name columns of the checks list").containsExactlyInAnyOrder(
            "collection", "physical_collection", "source_collection", "superseded_by", "target_collection");
        assertThat(census).as("non-vacuity: the census file has rows").hasSizeGreaterThan(50);
        assertThat(live.keySet()).as("non-vacuity: the live query found function readers, and enough of them")
            .hasSizeGreaterThan(20).anyMatch(k -> k.startsWith("function\t"));
        assertThat(live.keySet()).as("the readers the step-5 store still has: the gc and reaper functions, the manifest and trash functions")
            .contains("function\tnexus.catalog_reconcile_commit", "function\tnexus.purge_trash", "function\tnexus.quarantine_restore_chunks",
                "function\tnexus.gc_expire_quarantine", "function\tnexus.document_restore", "function\tnexus.manifest_verify");
        assertThat(live.keySet()).as("after step 5 no view, trigger or policy reads a name column").noneMatch(k -> !k.startsWith("function\t"));
    }

    @Test
    void everyLiveReaderIsInTheCensus() {
        List<String> extra = new ArrayList<>();
        for (var e : live.entrySet()) {
            if (!census.contains(e.getKey())) {
                extra.add(e.getKey().replace('\t', ' ') + "   <- " + e.getValue());
            }
        }
        assertThat(extra).as("objects the catalog says read a name column that the census does not list (%d live, %d census)",
            live.size(), census.size()).isEmpty();
    }

    @Test
    void everyCensusObjectIsLive() {
        List<String> missing = new ArrayList<>();
        for (String key : census) {
            if (!live.containsKey(key)) {
                missing.add(key.replace('\t', ' '));
            }
        }
        assertThat((java.util.Set<String>) new java.util.TreeSet<>(missing.stream().map(k -> k.replace(' ', '\t')).toList()))
            .as("census objects the catalog query did not find (%d live, %d census): exactly the 28 a later redefinition or a drop took off the name columns", live.size(), census.size())
            .isEqualTo(ABSENT_AFTER_STEP_5);
        assertThat(ABSENT_AFTER_STEP_5).as("non-vacuity: 28 absent by design").hasSize(28);
    }

    // ---- the catalog side --------------------------------------------------------------------------------------------

    private static Table<?> cat(String name, String alias) {
        return DSL.table(DSL.name("pg_catalog", name)).as(alias);
    }

    private static Field<String> str(String table, String column) {
        return DSL.field(DSL.name(table, column), String.class);
    }

    private void liveViews(DSLContext ctx) {
        Field<String> view = str("v", "relname");
        Field<String> relkind = DSL.field(DSL.name("v", "relkind")).cast(SQLDataType.VARCHAR);
        Field<String> column = str("a", "attname");
        Field<String> table = str("t", "relname");
        var rows = ctx.selectDistinct(view, relkind, table, column)
            .from(cat("pg_depend", "d"))
            .join(cat("pg_class", "dc")).on(DSL.field(DSL.name("dc", "oid")).eq(DSL.field(DSL.name("d", "classid"))))
            .join(cat("pg_class", "dr")).on(DSL.field(DSL.name("dr", "oid")).eq(DSL.field(DSL.name("d", "refclassid"))))
            .join(cat("pg_rewrite", "r")).on(DSL.field(DSL.name("r", "oid")).eq(DSL.field(DSL.name("d", "objid"))))
            .join(cat("pg_class", "v")).on(DSL.field(DSL.name("v", "oid")).eq(DSL.field(DSL.name("r", "ev_class"))))
            .join(cat("pg_namespace", "vn")).on(DSL.field(DSL.name("vn", "oid")).eq(DSL.field(DSL.name("v", "relnamespace"))))
            .join(cat("pg_class", "t")).on(DSL.field(DSL.name("t", "oid")).eq(DSL.field(DSL.name("d", "refobjid"))))
            .join(cat("pg_namespace", "tn")).on(DSL.field(DSL.name("tn", "oid")).eq(DSL.field(DSL.name("t", "relnamespace"))))
            .join(cat("pg_attribute", "a")).on(DSL.field(DSL.name("a", "attrelid")).eq(DSL.field(DSL.name("t", "oid")))
                .and(DSL.field(DSL.name("a", "attnum")).eq(DSL.field(DSL.name("d", "refobjsubid")))))
            .where(str("dc", "relname").eq("pg_rewrite")).and(str("dr", "relname").eq("pg_class"))
            .and(str("vn", "nspname").eq("nexus")).and(str("tn", "nspname").eq("nexus"))
            .and(relkind.in("v", "m"))
            .and(DSL.field(DSL.name("v", "oid")).ne(DSL.field(DSL.name("t", "oid"))))
            .and(column.in(nameColumns))
            .orderBy(view, column)
            .fetch();
        for (var r : rows) {
            String kind = "m".equals(r.get(relkind)) ? "matview" : "view";
            live.putIfAbsent(kind + "\tnexus." + r.get(view), "depends on " + r.get(table) + "." + r.get(column));
        }
    }

    private void liveFunctions(DSLContext ctx) {
        Field<String> name = str("p", "proname");
        Field<String> src = str("p", "prosrc");
        var rows = ctx.select(name, src)
            .from(cat("pg_proc", "p"))
            .join(cat("pg_namespace", "n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
            .join(cat("pg_language", "l")).on(DSL.field(DSL.name("l", "oid")).eq(DSL.field(DSL.name("p", "prolang"))))
            .where(str("n", "nspname").eq("nexus"))
            .and(DSL.field(DSL.name("p", "prokind")).cast(SQLDataType.VARCHAR).eq("f"))
            .and(str("l", "lanname").in("sql", "plpgsql"))
            .orderBy(name)
            .fetch();
        for (var r : rows) {
            String original = r.get(src);
            String blanked = blank(original);
            String[] origLines = original.split("\n", -1);
            String[] blankLines = blanked.split("\n", -1);
            for (int i = 0; i < blankLines.length; i++) {
                for (String col : nameColumns) {
                    if (word(col).matcher(blankLines[i]).find()) {
                        live.putIfAbsent("function\tnexus." + r.get(name),
                            "prosrc line " + (i + 1) + " (" + col + "): " + origLines[i].strip());
                        break;
                    }
                }
                if (live.containsKey("function\tnexus." + r.get(name))) {
                    break;
                }
            }
        }
    }

    private void liveTriggers(DSLContext ctx) {
        // the (relation, attnum) of every name column, to read tgattr
        Map<String, String> nameAt = new LinkedHashMap<>();
        for (var r : ctx.select(str("c", "relname"), DSL.field(DSL.name("a", "attnum")).cast(SQLDataType.VARCHAR), str("a", "attname"))
                .from(cat("pg_attribute", "a"))
                .join(cat("pg_class", "c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("a", "attrelid"))))
                .join(cat("pg_namespace", "n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(str("n", "nspname").eq("nexus")).and(str("a", "attname").in(nameColumns))
                .fetch()) {
            nameAt.put(r.value1() + "#" + r.value2(), r.value3());
        }
        Field<String> tgname = str("t", "tgname");
        Field<String> relname = str("c", "relname");
        Field<String> tgattr = DSL.field(DSL.name("t", "tgattr")).cast(SQLDataType.VARCHAR);
        Field<String> def = DSL.function("pg_get_triggerdef", String.class, DSL.field(DSL.name("t", "oid")));
        var rows = ctx.select(tgname, relname, tgattr, def)
            .from(cat("pg_trigger", "t"))
            .join(cat("pg_class", "c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tgrelid"))))
            .join(cat("pg_namespace", "n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(str("n", "nspname").eq("nexus"))
            .and(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
            .and(DSL.field(DSL.name("t", "tgparentid")).cast(SQLDataType.BIGINT).eq(0L))
            .fetch();
        for (var r : rows) {
            String key = "trigger\tnexus." + r.get(relname) + "." + r.get(tgname);
            for (String attnum : r.get(tgattr).trim().split("\\s+")) {
                String col = nameAt.get(r.get(relname) + "#" + attnum);
                if (col != null) {
                    live.putIfAbsent(key, "tgattr includes " + col);
                }
            }
            String definition = r.get(def);
            int when = definition.indexOf(" WHEN (");
            if (when >= 0) {
                String clause = blank(definition.substring(when));
                for (String col : nameColumns) {
                    if (word(col).matcher(clause).find()) {
                        live.putIfAbsent(key, "WHEN clause names " + col);
                    }
                }
            }
        }
    }

    private void livePolicies(DSLContext ctx) {
        Field<String> policy = str("p", "policyname");
        Field<String> table = str("p", "tablename");
        Field<String> qual = str("p", "qual");
        Field<String> check = str("p", "with_check");
        var rows = ctx.select(policy, table, qual, check)
            .from(DSL.table(DSL.name("pg_catalog", "pg_policies")).as("p"))
            .where(str("p", "schemaname").eq("nexus"))
            .fetch();
        for (var r : rows) {
            for (String text : new String[] {r.get(qual), r.get(check)}) {
                if (text == null) {
                    continue;
                }
                for (String col : nameColumns) {
                    if (word(col).matcher(blank(text)).find()) {
                        live.putIfAbsent("policy\tnexus." + r.get(table) + "." + r.get(policy), "policy text names " + col);
                    }
                }
            }
        }
    }

    // ---- text helpers ------------------------------------------------------------------------------------------------

    private static Pattern word(String column) {
        return Pattern.compile("(?<![\\w$])" + Pattern.quote(column) + "(?![\\w$])");
    }

    /** Blanks {@code --} comments and single-quoted literals, keeping offsets and newlines (the census script's strip rule). */
    static String blank(String s) {
        StringBuilder out = new StringBuilder(s.length());
        int i = 0;
        int n = s.length();
        while (i < n) {
            if (s.startsWith("--", i)) {
                int j = s.indexOf('\n', i);
                j = j < 0 ? n : j;
                out.append(" ".repeat(j - i));
                i = j;
            } else if (s.charAt(i) == '\'') {
                int j = i + 1;
                while (j < n) {
                    if (s.charAt(j) == '\'' && j + 1 < n && s.charAt(j + 1) == '\'') {
                        j += 2;
                        continue;
                    }
                    if (s.charAt(j) == '\'') {
                        break;
                    }
                    j++;
                }
                out.append('\'');
                for (int k = i + 1; k < Math.min(j, n); k++) {
                    out.append(s.charAt(k) == '\n' ? '\n' : ' ');
                }
                out.append('\'');
                i = j + 1;
            } else {
                out.append(s.charAt(i));
                i++;
            }
        }
        return out.toString();
    }

    // ---- the file side -----------------------------------------------------------------------------------------------

    private static List<String> nameColumnsOfTheChecksList() throws IOException {
        TreeSet<String> out = new TreeSet<>();
        for (String line : resourceLines(CHECKS_LIST)) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) {
                continue;
            }
            String col = line.split("\t", -1)[1];
            if (!col.equals("-")) {
                out.add(col);
            }
        }
        return new ArrayList<>(out);
    }

    private void readCensus() throws IOException {
        for (String line : resourceLines(CENSUS)) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("kind\t")) {
                continue;
            }
            String[] f = line.split("\t", -1);
            census.add(f[0] + "\t" + f[1]);
        }
    }

    private static List<String> resourceLines(String path) throws IOException {
        try (InputStream in = Rdr229P35bReaderCensusLiveCatalogTest.class.getClassLoader().getResourceAsStream(path)) {
            assertThat(in).as("%s is on the classpath", path).isNotNull();
            BufferedReader reader = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
            List<String> lines = new ArrayList<>();
            for (String l = reader.readLine(); l != null; l = reader.readLine()) {
                lines.add(l);
            }
            return lines;
        }
    }
}
