// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229CompleteStamps;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;

import javax.sql.DataSource;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.Clock;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/**
 * RDR-229 P4.1 Phase 0 (nexus-p2m1x.35, P41-0): the schema of a stamped store after P4.1's drops, produced by direct DDL, so the engine's
 * boot (P4.0 stage B, nexus-p2m1x.34) can be exercised against it before the real drop artifacts exist.
 *
 * <p><b>Test-only, and temporary.</b> P4.1's real drops are the drop move's {@code on_complete} (Phase C, the chunk family), the eleven
 * CONTINUE changesets (Phase E) and the registry changeset (Phase F). When they land, the ITs that use this class switch to them, and a
 * shape-equality test (pg_attribute, pg_index, pg_constraint of a store walked the real way against a store this fixture shaped) keeps the
 * two honest; this class is then deleted. Until then it is the stand-in, and it is as faithful to design §6 steps 2 to 5 as the DDL
 * alone allows.
 *
 * <p><b>The two shapes.</b>
 * <ul>
 *   <li>{@link Shape#POST2}: after step 2. The four chunk-family tables ({@code chunks}, {@code catalog_document_chunks},
 *       {@code chunk_orphaned_at}, {@code topic_assignments}) lose their name column; the other eleven NAME_ID tables and the registry's
 *       {@code superseded_by} keep theirs.</li>
 *   <li>{@link Shape#POST5}: after steps 4 and 5. All 17 NAME_ID columns and {@code catalog_collections.superseded_by} are gone.</li>
 * </ul>
 * Both keep every id twin VALID (the id columns, the unique indexes {@link IdUniqueIndexPass} builds, the parent UNIQUEs of chunks and
 * centroids, the id CHECKs). The drop list is read from {@code db/rdr229/p31-checks.tsv} (the NAME_ID and SUPERSEDED rows), never typed
 * here, and {@link #dropList(List)} fails unless the tsv holds 17 NAME_ID columns on 15 tables and one SUPERSEDED row, the counts the
 * design states: a tsv row added or lost makes this class fail until someone says what the drop list is.
 *
 * <p><b>What it reproduces</b> (what the shape needs to be bootable): the registry name FKs are gone in both shapes (P3.7's state, which
 * P4.1's registration requires); in step 2, the two views {@code live_chunks} and {@code collection_vector_stats} are redefined without
 * the name arm, the chunk-family name FKs drop, {@code fk_catalog_chunks_chunk_id} takes the name {@code fk_catalog_chunks_chunk} and
 * becomes DEFERRABLE INITIALLY IMMEDIATE, the {@code *_name_from_chunk} triggers and their functions drop, the four columns drop with
 * RESTRICT, {@code chunk_orphaned_at} promotes its id twin to the primary key under the twin's own name, and
 * {@code catalog_document_chunks.collection_id} is NOT NULL; in step 4, each table's columns drop with RESTRICT, the tables whose name key
 * was a primary key take the id twin as the primary key under the twin's own name ({@code taxonomy_meta}, {@code canary_query_ring},
 * {@code chash_remap}), and {@code taxonomy_centroids} gets a plain primary key on its id key in place of the id UNIQUE; in step 5, the
 * registry's {@code superseded_by} drops, the live-label and live-tuple indexes are re-created over {@code superseded_by_id IS NULL}, the
 * name-model UNIQUE drops and the primary key moves to {@code (tenant_id, collection_id)}.
 *
 * <p><b>What it does not reproduce.</b> The bodies of the surviving plpgsql functions are NOT redefined (step 2 item 2 is Phase C's: 49
 * census rows and the vectors-085 bodies), so a function that names a dropped column fails with 42703 when it runs; a test that
 * exercises a name-arm SQL function against this fixture sees that, and it is the pg_proc body test's (step 7) to find, not this class's
 * to fix. Also absent: the W-B name-fill triggers (A3a), the {@code catalog_documents} id indexes and the id NOT NULL CHECKs (A1), the
 * promoted-key awareness of {@code partition_ensure_leaf} and the leaf pass (A2), and the {@code rdr229-p41-drop} and
 * {@code rdr229-name-key-drop} rows in {@code nexus.data_moves}. When A3a lands its triggers, {@code *_name_from_chunk} is joined by its
 * own function-name suffix in {@link #NAME_FILL_TRIGGER_FUNCTION}.
 *
 * <p><b>Use.</b> A stage B boot IT calls {@link #bootPreDropStore} on a superuser connection to a {@code BootedSchema.startContainer()}
 * database, then {@link #apply(Shape, Connection)} (or the {@code DataSource} form), then starts the engine against the database.
 * {@code apply} refuses with {@link IllegalStateException}, before any DDL, a store that is not stamped (an id CHECK not validated) or
 * whose id twins are not all VALID, so a fixture built on the wrong store cannot claim a shape it does not have. It is not atomic (the
 * statements the test tree may send through jOOQ commit one by one, the rest through test changelogs), so a failure part way leaves a
 * half-shaped store: discard it. It takes the locks DROP COLUMN takes and so wants a quiet store. Calling it again for the same shape
 * does nothing; calling it for {@code POST5} after {@code POST2} does steps 4 and 5.
 *
 * <p>No SQL text in Java (Sam's rule nexus-zrcj7, pinned by RawSqlGateTest and SqlStringLiteralGateTest): the statements with a typed jOOQ form
 * are typed, the catalog reads are typed over pg_catalog, and the ones with no typed form (the two views, ALTER CONSTRAINT, PRIMARY KEY
 * USING INDEX, DROP TRIGGER, DROP FUNCTION) live in test changelogs under {@code db/changelog-test/}, run through {@link PgContainerHelper#runSuperuserTestChangelog}.
 */
public final class Rdr229PostDropSchemaFixture {

    public enum Shape { POST2, POST5 }

    /** One column of the drop list: the name column, the id column that replaces it, and the table. */
    public record DropColumn(String table, String column, String idColumn) { }

    /** The design's counts (RDR-229:4186-4191, design draft section 1): 17 name columns (NAME_ID) on 15 tables, and the registry's superseded_by. */
    static final int NAME_ID_COLUMNS = 17;
    static final int NAME_ID_TABLES = 15;

    /** Step 2's tables (design section 6): the chunk family, whose name columns drop in the drop move's {@code on_complete}. */
    static final Set<String> CHUNK_FAMILY = Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");

    /**
     * A name-fill trigger's function, as a LIKE pattern: vectors-079's three end in {@code _name_from_chunk}. The W-B triggers (A3a) add their
     * function suffix here when they land.
     */
    static final String NAME_FILL_TRIGGER_FUNCTION = "%\\_name\\_from\\_chunk";

    private static final String SCHEMA = "nexus";
    private static final String REGISTRY = "catalog_collections";
    private static final Pattern IDENTIFIER = Pattern.compile("[a-z_][a-z0-9_]*");
    private static final String POST2_CHANGELOG = "db/changelog-test/db.changelog-test-rdr229-post2-chunk-family.xml";

    private Rdr229PostDropSchemaFixture() { /* static */ }

    // -- the drop list --------------------------------------------------------------------------------------------

    /** The drop list of {@code p31-checks.tsv}: its NAME_ID rows and its SUPERSEDED row, in file order. */
    public static List<DropColumn> dropList() {
        try {
            return dropList(Rdr229CompleteStamps.checkRows());
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /**
     * The drop list of these tsv rows (table, name column, id column, constraint, kind).
     *
     * @throws IllegalStateException unless there are exactly {@value #NAME_ID_COLUMNS} NAME_ID rows on {@value #NAME_ID_TABLES} tables, the
     *                               four chunk-family tables among them, and one SUPERSEDED row, on the registry
     */
    public static List<DropColumn> dropList(List<String[]> rows) {
        List<DropColumn> nameId = new ArrayList<>();
        List<DropColumn> superseded = new ArrayList<>();
        for (String[] r : rows) {
            if (r[4].equals("NAME_ID")) {
                nameId.add(new DropColumn(identifier(r[0]), identifier(r[1]), identifier(r[2])));
            } else if (r[4].equals("SUPERSEDED")) {
                superseded.add(new DropColumn(identifier(r[0]), identifier(r[1]), identifier(r[2])));
            }
        }
        Set<String> tables = nameId.stream().map(DropColumn::table).collect(Collectors.toCollection(LinkedHashSet::new));
        if (nameId.size() != NAME_ID_COLUMNS) {
            throw new IllegalStateException("p31-checks.tsv has " + nameId.size() + " NAME_ID rows; the design's drop list is "
                + NAME_ID_COLUMNS + " name columns on " + NAME_ID_TABLES + " tables. Decide what the drop list is before changing this fixture.");
        }
        if (tables.size() != NAME_ID_TABLES) {
            throw new IllegalStateException("p31-checks.tsv's " + NAME_ID_COLUMNS + " NAME_ID rows are on " + tables.size() + " tables; the design says "
                + NAME_ID_TABLES + ". Decide what the drop list is before changing this fixture.");
        }
        if (!tables.containsAll(CHUNK_FAMILY)) {
            throw new IllegalStateException("the chunk-family tables " + CHUNK_FAMILY + " are not all NAME_ID tables of the tsv: " + tables);
        }
        if (superseded.size() != 1 || !superseded.get(0).table().equals(REGISTRY) || !superseded.get(0).column().equals("superseded_by")) {
            throw new IllegalStateException("p31-checks.tsv must have exactly one SUPERSEDED row, " + REGISTRY + ".superseded_by; found " + superseded);
        }
        List<DropColumn> out = new ArrayList<>(nameId);
        out.add(superseded.get(0));
        return List.copyOf(out);
    }

    // -- the pre-drop store ---------------------------------------------------------------------------------------

    /**
     * Brings the database {@code su} (a superuser connection to a {@link BootedSchema#startContainer} container, nothing migrated yet) to
     * what P4.1's drop starts from: the booted schema (the walk, the stamp, id-twin and swap moves complete, the id CHECKs validated), the
     * second boot's form A changesets, and the id unique indexes ({@link IdUniqueIndexPass}) built, so every id twin is VALID. Leaves
     * {@code su} open, in autocommit.
     */
    public static void bootPreDropStore(Connection su) {
        try {
            BootedSchema.migrateAndBoot(su);
            String url = su.getMetaData().getURL();
            var cfg = new HikariConfig();
            cfg.setJdbcUrl(url);
            cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
            cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
            cfg.setMaximumPoolSize(1);
            try (var admin = new HikariDataSource(cfg)) {
                SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));   // boot 2: every stamp is complete, so the form A changesets apply
            }
            var admin = new AdminConnection(url, DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
            new IdUniqueIndexPass(admin, new BootWorkRegistry(Clock.systemUTC()), () -> true).runOnce();
            su.setAutoCommit(true);
            requireStamped(DSL.using(su, SQLDialect.POSTGRES));
        } catch (Exception e) {
            throw new IllegalStateException("the pre-drop store could not be built: " + e.getMessage(), e);
        }
    }

    // -- apply ------------------------------------------------------------------------------------------------------

    public static void apply(Shape shape, DataSource ds) {
        try (Connection conn = ds.getConnection()) {
            apply(shape, conn);
        } catch (SQLException e) {
            throw new IllegalStateException("could not apply " + shape + ": " + e.getMessage(), e);
        }
    }

    /**
     * Shapes the store behind {@code conn} (a superuser, or the owner of the nexus tables) into {@code shape}. Leaves the connection in autocommit.
     *
     * @throws IllegalStateException when the store is not stamped or an id twin is not VALID (nothing is changed), or a statement fails (the store
     *                               is then half-shaped); a DROP COLUMN that finds a dependent this class does not know is the second
     */
    public static void apply(Shape shape, Connection conn) {
        List<DropColumn> list = dropList();
        try {
            conn.setAutoCommit(true);
            DSLContext ctx = DSL.using(conn, SQLDialect.POSTGRES);
            requireStamped(ctx);
            Shaper s = new Shaper(conn, ctx, list);
            s.dropNameForeignKeys();
            s.step2ChunkFamily();
            if (shape == Shape.POST5) {
                s.step4ElevenTables();
                s.step5Registry();
            }
        } catch (IllegalStateException e) {
            throw e;
        } catch (Exception e) {
            throw new IllegalStateException("applying " + shape + " failed: " + e.getMessage(), e);
        }
    }

    /** The store is what P4.1 starts from: every id CHECK of the tsv that is on its table is validated, and every id twin is VALID. */
    private static void requireStamped(DSLContext ctx) {
        List<String[]> rows;
        try {
            rows = Rdr229CompleteStamps.checkRows();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        for (String[] r : rows) {
            if (r[3].equals("-") || !PgCatalogProbes.tableExists(ctx, SCHEMA, r[0])) {
                continue;
            }
            if (Boolean.FALSE.equals(PgCatalogProbes.constraintValidated(ctx, r[3]))) {
                throw new IllegalStateException("the store is not stamped: " + r[3] + " on " + r[0] + " is NOT VALID");
            }
        }
        for (IdUniqueIndexPass.Spec spec : IdUniqueIndexPass.SPECS) {
            if (!IdUniqueIndexPass.valid(ctx, spec)) {
                throw new IllegalStateException("an id twin is not VALID: " + spec.index() + " on " + spec.table()
                    + " is missing, invalid or defined otherwise than P3.4's");
            }
        }
        if (!IdUniqueIndexPass.allValid(ctx)) {
            throw new IllegalStateException("IdUniqueIndexPass.allValid is false: a waited-for changeset is unrecorded");
        }
    }

    /** One application of the DDL, over one connection and one drop list. */
    private static final class Shaper {
        private static final Table<?> PG_CONSTRAINT = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("k");
        private static final Table<?> PG_CLASS_OF_CONSTRAINT = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        private static final Table<?> PG_NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        private static final Table<?> PG_TRIGGER = DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("t");
        private static final Table<?> PG_PROC = DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p");
        private static final Field<String> CON_NAME = DSL.field(DSL.name("k", "conname"), String.class);
        private static final Field<String> CON_TYPE = DSL.field(DSL.name("k", "contype"), String.class);
        private static final Field<Long> CON_PARENT = DSL.field(DSL.name("k", "conparentid"), Long.class);
        private static final Field<Short[]> CON_KEY = DSL.field(DSL.name("k", "conkey"), Short[].class);
        private static final Field<Short[]> CON_FKEY = DSL.field(DSL.name("k", "confkey"), Short[].class);
        private static final Field<String> CON_REL_NAME = DSL.field(DSL.name("c", "relname"), String.class);
        private static final Field<String> NSP = DSL.field(DSL.name("n", "nspname"), String.class);

        private final Connection conn;
        private final DSLContext ctx;
        private final List<DropColumn> list;
        /** table to its name columns (superseded_by included), as the tsv lists them. */
        private final Map<String, List<String>> columnsOf = new LinkedHashMap<>();

        Shaper(Connection conn, DSLContext ctx, List<DropColumn> list) {
            this.conn = conn;
            this.ctx = ctx;
            this.list = list;
            for (DropColumn c : list) {
                columnsOf.computeIfAbsent(c.table(), t -> new ArrayList<>()).add(c.column());
            }
        }

        private static Table<?> table(String name) {
            return DSL.table(DSL.name(SCHEMA, name));
        }

        /** True when (table, column) is a pair of the drop list, over these two fields of a catalog query. */
        private Condition isDropListPair(Field<String> relname, Field<String> attname) {
            Condition any = DSL.falseCondition();
            for (DropColumn c : list) {
                any = any.or(relname.eq(c.table()).and(attname.eq(c.column())));
            }
            return any;
        }

        /**
         * P3.7's state, both shapes: every top-level foreign key with a drop-list column on either side goes (the registry name FKs and the
         * chunk-family name FKs; a partition's copy goes with its parent). Idempotent: a second pass finds none.
         */
        void dropNameForeignKeys() {
            var a1 = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a1");
            var a2 = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a2");
            var rf = DSL.table(DSL.name("pg_catalog", "pg_class")).as("rf");
            Field<String> att1 = DSL.field(DSL.name("a1", "attname"), String.class);
            Field<String> att2 = DSL.field(DSL.name("a2", "attname"), String.class);
            Field<String> refRel = DSL.field(DSL.name("rf", "relname"), String.class);
            Condition childSide = DSL.exists(DSL.selectOne().from(a1)
                .where(DSL.field(DSL.name("a1", "attrelid")).eq(DSL.field(DSL.name("k", "conrelid"))))
                .and(DSL.field(DSL.name("a1", "attnum"), Short.class).eq(DSL.any(CON_KEY)))
                .and(isDropListPair(CON_REL_NAME, att1)));
            Condition parentSide = DSL.exists(DSL.selectOne().from(a2).join(rf).on(DSL.field(DSL.name("rf", "oid")).eq(DSL.field(DSL.name("a2", "attrelid"))))
                .where(DSL.field(DSL.name("a2", "attrelid")).eq(DSL.field(DSL.name("k", "confrelid"))))
                .and(DSL.field(DSL.name("a2", "attnum"), Short.class).eq(DSL.any(CON_FKEY)))
                .and(isDropListPair(refRel, att2)));
            var fks = ctx.select(CON_REL_NAME, CON_NAME)
                .from(PG_CONSTRAINT)
                .join(PG_CLASS_OF_CONSTRAINT).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("k", "conrelid"))))
                .join(PG_NAMESPACE).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("k", "connamespace"))))
                .where(NSP.eq(SCHEMA)).and(CON_TYPE.eq("f")).and(CON_PARENT.eq(0L)).and(childSide.or(parentSide))
                .orderBy(CON_REL_NAME, CON_NAME)
                .fetch();
            for (var fk : fks) {
                ctx.alterTable(table(fk.get(CON_REL_NAME))).dropConstraint(DSL.name(fk.get(CON_NAME))).execute();
            }
        }

        /** Design section 6 step 2: items 3 to 9, in an order that lets every DROP be RESTRICT. */
        void step2ChunkFamily() throws Exception {
            boolean anyLeft = false;
            for (String t : CHUNK_FAMILY) {
                for (String c : columnsOf.get(t)) {
                    anyLeft |= PgCatalogProbes.columnExists(ctx, SCHEMA, t, c);
                }
            }
            if (!anyLeft) {
                return;
            }
            // item 5 (the name FKs went in dropNameForeignKeys): the id key takes the name key's name
            if (PgCatalogProbes.constraintExists(ctx, "fk_catalog_chunks_chunk_id") && !PgCatalogProbes.constraintExists(ctx, "fk_catalog_chunks_chunk")) {
                ctx.alterTable(table("catalog_document_chunks")).renameConstraint(DSL.name("fk_catalog_chunks_chunk_id"))
                    .to(DSL.name("fk_catalog_chunks_chunk")).execute();
            }
            // item 3 and the IMMEDIATE half of item 5: no typed form (a test changelog)
            PgContainerHelper.runSuperuserTestChangelog(conn, POST2_CHANGELOG, "databasechangelog_test_rdr229_post2", Map.of());

            // item 6: the name-fill triggers, then their functions (left behind they would name dropped columns)
            Set<String> functions = new LinkedHashSet<>();
            Field<String> proname = DSL.field(DSL.name("p", "proname"), String.class);
            Field<String> tgname = DSL.field(DSL.name("t", "tgname"), String.class);
            var triggers = ctx.select(CON_REL_NAME, tgname, proname).from(PG_TRIGGER)
                .join(PG_CLASS_OF_CONSTRAINT).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tgrelid"))))
                .join(PG_NAMESPACE).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .join(PG_PROC).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("t", "tgfoid"))))
                .where(NSP.eq(SCHEMA)).and(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
                .and(proname.like(NAME_FILL_TRIGGER_FUNCTION, '\\'))
                .orderBy(CON_REL_NAME, tgname)
                .fetch();
            for (var t : triggers) {
                PgContainerHelper.dropTrigger(conn, table(t.get(CON_REL_NAME)), t.get(tgname));
                functions.add(t.get(proname));
            }
            for (String f : functions) {
                PgContainerHelper.dropFunction(conn, SCHEMA, f);
            }

            // the keys that were the name key: remembered before the column takes them
            Set<String> hadNamePrimaryKey = tablesWhoseNameKeyIsThePrimaryKey(CHUNK_FAMILY);

            // item 7
            for (String table : CHUNK_FAMILY) {
                dropColumns(table);
            }

            // items 8 and 9: chunks has no primary key (Q1: its id UNIQUE is the row key); chunk_orphaned_at's twin becomes its key
            for (String table : hadNamePrimaryKey) {
                promoteTwin(table);
            }
            ctx.alterTable(table("catalog_document_chunks")).alterColumn(DSL.name("collection_id")).setNotNull().execute();
        }

        /** Design section 6 step 4: the eleven tables, one CONTINUE changeset each in the design; here one pass. */
        void step4ElevenTables() throws Exception {
            List<String> eleven = columnsOf.keySet().stream().filter(t -> !CHUNK_FAMILY.contains(t) && !t.equals(REGISTRY)).toList();
            Set<String> hadNamePrimaryKey = tablesWhoseNameKeyIsThePrimaryKey(new LinkedHashSet<>(eleven));
            for (String table : eleven) {
                dropColumns(table);
            }
            for (String table : hadNamePrimaryKey) {
                if (table.equals("taxonomy_centroids")) {
                    if (PgCatalogProbes.constraintCountByType(ctx, SCHEMA, table, "p") == 0) {
                        // plain ADD PRIMARY KEY (1,339 rows on the one install; Q1); the id UNIQUE goes in the same list
                        ctx.alterTable(table(table)).dropConstraint(DSL.name("taxonomy_centroids_cid_uq")).execute();
                        ctx.alterTable(table(table)).add(DSL.constraint(DSL.name("taxonomy_centroids_pk"))
                            .primaryKey(DSL.name("tenant_id"), DSL.name("collection_id"), DSL.name("topic_id"), DSL.name("embedding_model"))).execute();
                    }
                } else {
                    promoteTwin(table);
                }
            }
        }

        /** Design section 6 step 5. The 38 name-kept functions and the hybrid_search/taxonomy_ann_query overloads (step 5 item 6) are not dropped here. */
        void step5Registry() {
            if (!PgCatalogProbes.columnExists(ctx, SCHEMA, REGISTRY, "superseded_by")) {
                return;
            }
            Table<?> registry = table(REGISTRY);
            // the live-label and live-tuple indexes name superseded_by in their predicates, so DROP COLUMN takes them (the design drops them
            // first, explicitly); the CHECK catalog_collections_superseded_by_id_check goes the same way
            dropColumns(REGISTRY);
            Field<Object> supersededById = DSL.field(DSL.name("superseded_by_id"));
            ctx.createUniqueIndex(DSL.name("idx_catalog_collections_live_label")).on(registry, DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("name")))
                .where(supersededById.isNull()).execute();
            ctx.createUniqueIndex(DSL.name("catalog_collections_live_tuple_uq")).on(registry, DSL.field(DSL.name("tenant_id")),
                    DSL.field(DSL.name("content_type")), DSL.field(DSL.name("owner_id")), DSL.field(DSL.name("embedding_model")),
                    DSL.field(DSL.name("model_version")))
                .where(supersededById.isNull().and(DSL.field(DSL.name("lifecycle_state"), String.class).ne("quarantine"))).execute();
            ctx.alterTable(registry).dropConstraint(DSL.name("catalog_collections_tenant_name_model_uq")).execute();
            ctx.alterTable(registry).dropConstraint(DSL.name("catalog_collections_pk")).execute();
            ctx.alterTable(registry).add(DSL.constraint(DSL.name("catalog_collections_pk")).primaryKey(DSL.name("tenant_id"), DSL.name("collection_id"))).execute();
        }

        /** DROP COLUMN RESTRICT, each name column of the table that is still there. */
        private void dropColumns(String table) {
            if (!PgCatalogProbes.tableExists(ctx, SCHEMA, table)) {
                return;   // aspect_extraction_queue: absent on most installs
            }
            for (String column : columnsOf.getOrDefault(table, List.of())) {
                if (PgCatalogProbes.columnExists(ctx, SCHEMA, table, column)) {
                    ctx.alterTable(table(table)).dropColumn(DSL.field(DSL.name(column))).restrict().execute();
                }
            }
        }

        /** The tables of {@code among} whose primary key contains one of their drop-list columns, before the column drops. */
        private Set<String> tablesWhoseNameKeyIsThePrimaryKey(Set<String> among) {
            Field<String> att = DSL.field(DSL.name("a", "attname"), String.class);
            var attribute = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
            var rows = ctx.selectDistinct(CON_REL_NAME).from(PG_CONSTRAINT)
                .join(PG_CLASS_OF_CONSTRAINT).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("k", "conrelid"))))
                .join(PG_NAMESPACE).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .join(attribute).on(DSL.field(DSL.name("a", "attrelid")).eq(DSL.field(DSL.name("k", "conrelid"))))
                    .and(DSL.field(DSL.name("a", "attnum"), Short.class).eq(DSL.any(CON_KEY)))
                .where(NSP.eq(SCHEMA)).and(CON_TYPE.eq("p")).and(isDropListPair(CON_REL_NAME, att))
                .orderBy(CON_REL_NAME)
                .fetch(CON_REL_NAME);
            Set<String> out = new LinkedHashSet<>();
            for (String r : rows) {
                if (among.contains(r)) {
                    out.add(r);
                }
            }
            return out;
        }

        /** {@code PRIMARY KEY USING INDEX} on the table's id twin of {@link ArbiterTwins}, the constraint under the index's own name. */
        private void promoteTwin(String table) throws Exception {
            if (PgCatalogProbes.constraintCountByType(ctx, SCHEMA, table, "p") > 0) {
                return;
            }
            String twin = ArbiterTwins.ALL.stream().filter(a -> a.table().equals(table)).findFirst().map(ArbiterTwins::twinIndex).orElse(null);
            if (twin == null) {
                return;   // chunks: no primary key (Q1); taxonomy_centroids is step 4's own case
            }
            PgContainerHelper.addPrimaryKeyUsingIndex(conn, table(table), twin);
        }
    }

    private static String identifier(String s) {
        if (!IDENTIFIER.matcher(s).matches()) {
            throw new IllegalStateException("'" + s + "' is not a plain lower-case identifier");
        }
        return s;
    }
}
