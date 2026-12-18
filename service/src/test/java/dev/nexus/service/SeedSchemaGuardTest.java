// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-clfse.2 step 3: the schema guard for {@code seed/nexus_seed.sql}.
 *
 * <p>The seed file is the one place a fixture's INSERTs live, so it must keep supplying what the head schema demands. This test
 * derives the demand from the MIGRATED schema of a test container ({@code pg_attribute}, {@code pg_attrdef}, {@code pg_constraint}),
 * never from a hand list, and reads the file's own INSERT column lists:
 * <ul>
 *   <li>every column that is {@code NOT NULL} with no default (and is neither identity nor generated) of a table the file inserts
 *       into is in that INSERT's column list;</li>
 *   <li>every column named by a {@code CHECK (col IS NOT NULL)} is in it too (vectors-068 puts {@code collection_id} there on
 *       {@code nexus.chunks} and {@code nexus.taxonomy_centroids} as a CHECK, not as NOT NULL);</li>
 *   <li>every name/id pair guarded by {@code CHECK ((NULLIF(name, '') IS NULL) = (id IS NULL))} (vectors-068, NOT VALID but enforced on
 *       every new row) has both columns in the list whenever either is: a name without its id is refused with 23514;</li>
 *   <li>every column the file names exists, so a rename fails here with the table and column named;</li>
 *   <li>the header's pin ({@code Follows the schema through changeset X}) is the last changeset before the grants blocks of the master
 *       changelog, so a changeset added after the one the file was last checked against turns this test red until someone reads it
 *       against the file and moves the pin.</li>
 * </ul>
 *
 * <p>Not vacuous: the guard counts the tables, columns and pairs it examined and the test asserts each count is above a floor; the
 * guard is also run on mutated copies of the file (a dropped id column, a dropped NOT NULL column, an unreadable INSERT, a stale pin)
 * and must name each.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class SeedSchemaGuardTest {

    private static final Pattern INSERT_ANY = Pattern.compile("(?i)\\bINSERT\\s+INTO\\b");
    private static final Pattern INSERT = Pattern.compile("(?is)\\bINSERT\\s+INTO\\s+nexus\\.(\\w+)\\s*\\(([^)]*)\\)");
    /** {@code CHECK (((NULLIF((name)::text, ''::text) IS NULL) = (id IS NULL)))}, as pg_get_constraintdef prints it (whitespace-tolerant). */
    private static final Pattern NAME_ID = Pattern.compile(
        "NULLIF\\(\\(?(\\w+)\\)?(?:::\\w+)?,\\s*''(?:::\\w+)?\\)\\s+IS\\s+NULL\\)\\s*=\\s*\\(\\(?(\\w+)\\)?\\s+IS\\s+NULL\\)");
    private static final Pattern ID_NOT_NULL = Pattern.compile("^CHECK\\s*\\(+\\(?(\\w+)\\)?\\s+IS\\s+NOT\\s+NULL\\)+(?:\\s+NOT\\s+VALID)?$");
    private static final Pattern PIN = Pattern.compile("Follows the schema through changeset ((?:[a-z]+(?:-[a-z]+)*-[0-9]+-[0-9]+)|(?:rdr229-p41-step[45]-[a-z0-9_]+)|(?:rdr229-p4g-[a-z0-9-]+))");

    private static final Table<?> PG_ATTRIBUTE = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
    private static final Table<?> PG_ATTRDEF = DSL.table(DSL.name("pg_catalog", "pg_attrdef")).as("d");
    private static final Table<?> PG_CLASS = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
    private static final Table<?> PG_NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
    private static final Table<?> PG_CONSTRAINT = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("k");

    /** What the migrated schema demands of one table. */
    record TableFacts(Set<String> columns, Set<String> notNullNoDefault, Set<String> checkNotNull, Map<String, String> nameToId) {}

    /** What one pass of the guard looked at, so a pass over nothing is visible. */
    record Examined(int insertStatements, int tables, int suppliedColumns, int requiredColumns, int pairs) {}

    PostgreSQLContainer<?> pg;
    Connection su;
    DSLContext ctx;
    Map<String, TableFacts> facts;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(c);
        }
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        facts = new LinkedHashMap<>();
        for (String table : tablesInsertedBy(SeedFile.text())) {
            facts.put(table, factsOf(ctx, table));
        }
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    // ---- reading the schema -----------------------------------------------------------------------------------------

    private static Field<String> col(String alias, String name) {
        return DSL.field(DSL.name(alias, name), String.class);
    }

    private static Field<Boolean> flag(String alias, String name) {
        return DSL.field(DSL.name(alias, name), SQLDataType.BOOLEAN);
    }

    private static Field<Object> raw(String alias, String name) {
        return DSL.field(DSL.name(alias, name));
    }

    static TableFacts factsOf(DSLContext ctx, String table) {
        var rel = DSL.and(col("n", "nspname").eq("nexus"), col("c", "relname").eq(table));
        Set<String> all = new TreeSet<>();
        Set<String> notNull = new TreeSet<>();
        for (Record r : ctx.select(col("a", "attname"), flag("a", "attnotnull"),
                    DSL.field(DSL.exists(DSL.selectOne().from(PG_ATTRDEF)
                        .where(raw("d", "adrelid").eq(raw("a", "attrelid")), raw("d", "adnum").eq(raw("a", "attnum"))))))
                .from(PG_ATTRIBUTE).join(PG_CLASS).on(raw("c", "oid").eq(raw("a", "attrelid")))
                .join(PG_NAMESPACE).on(raw("n", "oid").eq(raw("c", "relnamespace")))
                .where(rel, DSL.field(DSL.name("a", "attnum"), Integer.class).gt(0),
                    flag("a", "attisdropped").isFalse(),
                    DSL.field(DSL.name("a", "attidentity")).cast(String.class).eq(""),
                    DSL.field(DSL.name("a", "attgenerated")).cast(String.class).eq(""))
                .fetch()) {
            String name = r.get(0, String.class);
            all.add(name);
            if (Boolean.TRUE.equals(r.get(1, Boolean.class)) && !Boolean.TRUE.equals(r.get(2, Boolean.class))) {
                notNull.add(name);
            }
        }
        // identity and generated columns are not the file's to supply, but the file may not name one either way; keep them in `all`
        // through a second read so a rename is caught for every column.
        for (String name : ctx.select(col("a", "attname")).from(PG_ATTRIBUTE).join(PG_CLASS).on(raw("c", "oid").eq(raw("a", "attrelid")))
                .join(PG_NAMESPACE).on(raw("n", "oid").eq(raw("c", "relnamespace")))
                .where(rel, DSL.field(DSL.name("a", "attnum"), Integer.class).gt(0),
                    flag("a", "attisdropped").isFalse())
                .fetch(col("a", "attname"))) {
            all.add(name);
        }
        Set<String> checkNotNull = new TreeSet<>();
        Map<String, String> nameToId = new LinkedHashMap<>();
        for (Record r : ctx.select(col("k", "conname"), DSL.function("pg_get_constraintdef", String.class, raw("k", "oid")))
                .from(PG_CONSTRAINT).join(PG_CLASS).on(raw("c", "oid").eq(raw("k", "conrelid")))
                .join(PG_NAMESPACE).on(raw("n", "oid").eq(raw("c", "relnamespace")))
                .where(rel, DSL.field(DSL.name("k", "contype")).cast(String.class).eq("c"))
                .fetch()) {
            String def = r.get(1, String.class);
            Matcher pair = NAME_ID.matcher(def);
            Matcher nn = ID_NOT_NULL.matcher(def);
            if (pair.find()) {
                nameToId.put(pair.group(1), pair.group(2));
            } else if (nn.matches()) {
                checkNotNull.add(nn.group(1));
            }
        }
        return new TableFacts(all, notNull, checkNotNull, nameToId);
    }

    // ---- reading the file -------------------------------------------------------------------------------------------

    private static String withoutLineComments(String sql) {
        return sql.replaceAll("(?m)^\\s*--.*$", "");
    }

    /** The tables the file inserts into, in file order. */
    static Set<String> tablesInsertedBy(String sql) {
        Set<String> tables = new LinkedHashSet<>();
        Matcher m = INSERT.matcher(withoutLineComments(sql));
        while (m.find()) tables.add(m.group(1));
        return tables;
    }

    /** The guard: every way {@code sql} fails to supply what {@code facts} demands; {@code examined} counts what it read. */
    static List<String> violations(String sql, Map<String, TableFacts> facts, int[] examined) {
        List<String> out = new ArrayList<>();
        String text = withoutLineComments(sql);
        int anyInserts = 0;
        for (Matcher m = INSERT_ANY.matcher(text); m.find(); ) anyInserts++;
        Map<String, List<Set<String>>> inserts = new LinkedHashMap<>();
        for (Matcher m = INSERT.matcher(text); m.find(); ) {
            Set<String> cols = new LinkedHashSet<>();
            for (String c : m.group(2).split(",")) cols.add(c.strip());
            inserts.computeIfAbsent(m.group(1), k -> new ArrayList<>()).add(cols);
        }
        int readable = inserts.values().stream().mapToInt(List::size).sum();
        if (readable != anyInserts) {
            out.add("the file has " + anyInserts + " insert statements, the guard read " + readable
                + " (an insert whose target is not written nexus.<table> followed by a column list is not examined)");
        }
        int supplied = 0, required = 0, pairs = 0;
        for (var e : inserts.entrySet()) {
            String table = e.getKey();
            TableFacts f = facts.get(table);
            if (f == null) {
                out.add("no schema facts for seeded table nexus." + table);
                continue;
            }
            for (Set<String> cols : e.getValue()) {
                supplied += cols.size();
                for (String c : cols) {
                    if (!f.columns().contains(c)) out.add("nexus." + table + ": the file inserts column " + c + ", which the schema does not have");
                }
                Set<String> need = new TreeSet<>(f.notNullNoDefault());
                need.addAll(f.checkNotNull());
                required += need.size();
                for (String c : need) {
                    if (!cols.contains(c)) out.add("nexus." + table + ": column " + c + " is required (NOT NULL without a default, or CHECK (" + c
                        + " IS NOT NULL)) and the INSERT does not supply it");
                }
                for (var p : f.nameToId().entrySet()) {
                    pairs++;
                    String name = p.getKey(), id = p.getValue();
                    if ((cols.contains(name) || cols.contains(id)) && !(cols.contains(name) && cols.contains(id))) {
                        out.add("nexus." + table + ": name/id pair (" + name + ", " + id + ") is half supplied: "
                            + (cols.contains(name) ? name + " without " + id : id + " without " + name) + " (23514 on the head schema)");
                    }
                }
            }
        }
        examined[0] = readable;
        examined[1] = inserts.size();
        examined[2] = supplied;
        examined[3] = required;
        examined[4] = pairs;
        return out;
    }

    private List<String> violationsOf(String sql) {
        return violations(sql, facts, new int[5]);
    }

    // ---- the guard on the real file ----------------------------------------------------------------------------------

    @Test
    void theFileSuppliesEveryColumnTheHeadSchemaDemands() throws Exception {
        int[] n = new int[5];
        List<String> v = violations(SeedFile.text(), facts, n);
        Examined examined = new Examined(n[0], n[1], n[2], n[3], n[4]);
        // The count line is the evidence that the guard read the file and the schema, not an empty set of either.
        System.out.println("seed schema guard: examined " + examined);
        assertThat(v).as("what the file does not supply").isEmpty();
        // Floors, not exact counts: a later changeset may add a required column or a pair. They stop a guard that examined nothing.
        assertThat(examined.insertStatements()).as("INSERT statements read").isGreaterThanOrEqualTo(7);
        assertThat(examined.tables()).as("tables seeded").isGreaterThanOrEqualTo(7);
        assertThat(examined.requiredColumns()).as("required columns checked").isGreaterThanOrEqualTo(20);
        assertThat(examined.pairs()).as("name/id pairs checked").isGreaterThanOrEqualTo(6);
        for (String table : tablesInsertedBy(SeedFile.text())) {
            assertThat(facts.get(table).columns()).as("columns of nexus." + table + " read from the migrated schema").isNotEmpty();
            assertThat(facts.get(table).notNullNoDefault()).as("NOT NULL columns of nexus." + table).isNotEmpty();
        }
    }

    @Test
    void theSchemaDemandIsDerivedNotListed() {
        // The facts the guard checks against are the migrated schema's: pin a few that no hand list would carry by accident.
        assertThat(facts.get("chunks").checkNotNull()).as("chunks.collection_id is CHECK NOT NULL since vectors-068").contains("collection_id");
        assertThat(facts.get("chunks").nameToId()).as("chunks name/id pair").containsEntry("collection", "collection_id");
        assertThat(facts.get("catalog_documents").nameToId()).containsEntry("physical_collection", "physical_collection_id");
        assertThat(facts.get("catalog_document_chunks").nameToId()).containsEntry("collection", "collection_id");
        assertThat(facts.get("catalog_collections").notNullNoDefault()).contains("tenant_id", "name", "lifecycle_state");
    }

    // ---- the guard names what is missing -----------------------------------------------------------------------------

    @Test
    void aDroppedIdColumnIsNamed() throws Exception {
        String sql = SeedFile.text().replace("(tenant_id, doc_id, position, chash, chunk_index, collection, embedding_model, collection_id)",
            "(tenant_id, doc_id, position, chash, chunk_index, collection, embedding_model)");
        assertThat(sql).isNotEqualTo(SeedFile.text());
        assertThat(violationsOf(sql)).anyMatch(s -> s.contains("catalog_document_chunks") && s.contains("collection_id"));
    }

    @Test
    void aDroppedNotNullColumnIsNamed() throws Exception {
        String sql = SeedFile.text().replace(
            "(tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)",
            "(tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension)");
        assertThat(sql).isNotEqualTo(SeedFile.text());
        assertThat(violationsOf(sql)).anyMatch(s -> s.contains("catalog_collections") && s.contains("lifecycle_state"));
    }

    @Test
    void aColumnTheSchemaDoesNotHaveIsNamed() throws Exception {
        String sql = SeedFile.text().replace("(tenant_id, label, collection, created_at, collection_id)",
            "(tenant_id, label, collection, created_on, collection_id)");
        assertThat(sql).isNotEqualTo(SeedFile.text());
        assertThat(violationsOf(sql)).anyMatch(s -> s.contains("topics") && s.contains("created_on"));
    }

    @Test
    void anInsertTheGuardCannotReadIsNamed() throws Exception {
        String unreadable = String.join(" ", "INSERT", "INTO", "nexus.topics", "SELECT", "*", "FROM", "nexus.topics");
        String sql = SeedFile.text() + "\n" + unreadable + ";\n";
        assertThat(violationsOf(sql)).anyMatch(s -> s.contains("insert statements"));
    }

    // ---- the pin -----------------------------------------------------------------------------------------------------

    /** The id of the last changeset of the last include before the first grants include of the master changelog. */
    static String lastSchemaChangeset() throws Exception {
        Path dir = Path.of("src/main/resources/db/changelog");
        String master = Files.readString(dir.resolve("db.changelog-master.xml"));
        master = master.replaceAll("(?s)<!--.*?-->", "");
        Matcher inc = Pattern.compile("<include\\s+file=\"db/changelog/([^\"]+)\"").matcher(master);
        String last = null;
        while (inc.find()) {
            if (inc.group(1).startsWith("grants-")) break;
            last = inc.group(1);
        }
        assertThat(last).as("an include before the grants blocks").isNotNull();
        String body = Files.readString(dir.resolve(last)).replaceAll("(?s)<!--.*?-->", "");
        String id = null;
        for (Matcher cs = Pattern.compile("<changeSet\\s+id=\"([^\"]+)\"").matcher(body); cs.find(); ) id = cs.group(1);
        assertThat(id).as("a changeset in " + last).isNotNull();
        return id;
    }

    @Test
    void theHeaderPinIsTheLastSchemaChangeset() throws Exception {
        Matcher m = PIN.matcher(SeedFile.text());
        assertThat(m.find()).as("the header names a changeset it follows the schema through").isTrue();
        assertThat(m.group(1))
            .as("a changeset was added after the one nexus_seed.sql was last checked against: read it against the file (does it touch a table "
                + "or function the file uses?), change the file if it does, and move the pin in the header")
            .isEqualTo(lastSchemaChangeset());
    }
}
