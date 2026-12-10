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
 * RDR-229 P4.1 Phase 0 (nexus-p2m1x.35, P41-0): the schema of a stamped, latched store after P4.1's drops, produced by direct DDL, so the
 * engine's boot (P4.0 stage B, nexus-p2m1x.34) can be exercised against it before the real drop artifacts exist.
 *
 * <p><b>Test-only, and temporary.</b> P4.1's real drops are the drop move's {@code on_complete} (Phase C, the chunk family), the eleven
 * CONTINUE changesets (Phase E) and the registry changeset (Phase F). When they land, the ITs that use this class switch to them, and a
 * shape-equality test (pg_attribute, pg_index, pg_constraint of a store walked the real way against a store this fixture shaped) keeps the
 * two honest; this class is then deleted. Until then it is the stand-in, and it is as faithful to design section 6 steps 2 to 5 as the DDL
 * alone allows.
 *
 * <p><b>The two shapes.</b>
 * <ul>
 *   <li>{@link Shape#POST2}: after step 2. The four chunk-family tables ({@code chunks}, {@code catalog_document_chunks},
 *       {@code chunk_orphaned_at}, {@code topic_assignments}) lose their name column; the other eleven NAME_ID tables and the registry's
 *       {@code superseded_by} keep theirs.</li>
 *   <li>{@link Shape#POST4}: after steps 2 and 4, step 5 pending: the registry still has {@code superseded_by} and its name primary key (RDR-229 P4.1 restore-ids).</li>
 *   <li>{@link Shape#POST5}: after steps 4 and 5. All 17 NAME_ID columns and {@code catalog_collections.superseded_by} are gone.</li>
 * </ul>
 * Both keep every id twin VALID (the id columns, the unique indexes {@link IdUniqueIndexPass} builds, the parent UNIQUEs of chunks and
 * centroids, the id CHECKs). The drop list is read from {@code db/rdr229/p31-checks.tsv} (the NAME_ID and SUPERSEDED rows), never typed
 * here, and {@link #dropList(List)} fails unless the tsv holds 17 NAME_ID columns on 15 tables and one SUPERSEDED row, the counts the
 * design states: a tsv row added or lost makes this class fail until someone says what the drop list is.
 *
 * <p><b>What it reproduces</b> (what the shape needs to be bootable): the registry name FKs are gone in both shapes (P3.7's state, which
 * P4.1's registration requires); in step 2, the two views {@code live_chunks} and {@code collection_vector_stats} are redefined without
 * the name arm and WITH {@code security_invoker = true} (the standing rule, RDR-154; a plain CREATE OR REPLACE would reset it), the
 * chunk-family name FKs drop, {@code fk_catalog_chunks_chunk_id} takes the name {@code fk_catalog_chunks_chunk} and becomes DEFERRABLE
 * INITIALLY IMMEDIATE, the chunk family's name-fill triggers and their functions drop ({@link #NAME_FILL_FUNCTION_PATTERNS}; only those four
 * tables': the eleven others' W-B triggers survive step 2, as in the real one), the four columns drop with
 * RESTRICT, {@code chunk_orphaned_at} promotes its id twin to the primary key under the twin's own name, and
 * {@code catalog_document_chunks.collection_id} is NOT NULL; in step 4, the eleven tables' name-fill triggers, which POST2 still carries (the W-B hook; a restore into POST2 fires them), drop, each table's
 * columns drop with RESTRICT, the tables whose name key was a primary key take the id twin as the primary key under the twin's own name
 * ({@code taxonomy_meta}, {@code canary_query_ring}, {@code chash_remap}), and {@code taxonomy_centroids} gets a plain primary key on its id
 * key in place of the id UNIQUE; in step 5, the registry's {@code superseded_by} drops, the live-label and live-tuple indexes are
 * re-created over {@code superseded_by_id IS NULL}, the name-model UNIQUE drops and the primary key moves to
 * {@code (tenant_id, collection_id)}. After the DDL, {@code apply} reads the catalog and fails unless every drop-list column of the shape is
 * absent (only {@code aspect_extraction_queue} may be absent as a table).
 *
 * <p><b>What it does NOT reproduce, and what a test on it cannot exercise.</b> The bodies of the surviving plpgsql functions are NOT
 * redefined (step 2 item 2 is Phase C's: 49 census rows and the vectors-085 bodies). {@link #staleBodies} is the executable inventory of the
 * functions whose source still names a dropped column of the applied shape (a candidate list: a word match on the body, comments and RAISE
 * statements removed, not proof that the statement fails). The consequence, until Phase C: <b>write routes and the manifest statement
 * triggers ({@code clear_orphaned_on_manifest_insert}, {@code stamp_chunks_on_manifest_delete}, {@code stamp_chunks_on_manifest_update} on
 * {@code catalog_document_chunks}, which plan their body even for a zero-row statement) fail with 42703 on EVERY manifest insert, update and
 * delete of this fixture, and the vectors-085 gc and reaper bodies fail when they reach a row</b>; on an empty store a sweep never reaches
 * its body, so a green sweep there proves nothing. A stage B IT on this fixture is limited to read routes and read workers; the SQL half
 * (write routes, gc, reaper) is a Phase C IT. Also absent: the 38 name-kept functions and the {@code hybrid_search} and
 * {@code taxonomy_ann_query} text overloads (step 5 item 6; a caller of them is green here and 42883 on a real post-drop store), the {@code catalog_documents}
 * id indexes and the id NOT NULL CHECKs (A1; NULL ids are accepted here), the promoted-key awareness of {@code partition_ensure_leaf} and
 * the leaf pass (A2: the post5 centroid primary key is a constraint the pre-A2 leaf code does not read, so a post5 leg that creates a tenant
 * leaf or runs the leaf pass runs pre-A2 behaviour), the {@code rdr229-p41-drop} data move row, and a partial step-4 state (one CONTINUE
 * changeset skipped). It is not step 2 under a running engine: the real {@code on_complete} runs inside the engine's transaction, this runs
 * with the engine stopped.
 *
 * <p><b>Use</b> (this order; the starting state is P4.1's real one, gate 3 latched and the name-key drop move complete):
 * <ol>
 *   <li>Reach the starting state with the real engine, never by writing the rows: {@code dev.nexus.service.Rdr229LatchedStore.reach()}
 *       boots the harness engine, restarts it (the second walk applies the P3.5b changesets), and waits for the latch row
 *       ({@code nexus.rdr229_gate_latch}) and the completed {@code rdr229-name-key-drop} move. Seed rows now, through it, if the IT needs data.</li>
 *   <li>Stop the engine ({@code Rdr229LatchedStore#stopEngine}): the DDL takes locks DROP COLUMN takes and wants a quiet store.</li>
 *   <li>{@code Rdr229PostDropSchemaFixture.apply(Shape, DataSource | Connection)}. It refuses, before any DDL, a store that is not latched
 *       (no gate 3 latch row, or no completed name-key drop move), not stamped (an id CHECK absent where its name column is, or not validated,
 *       or an id twin not VALID), already past the shape (POST2 on a POST5 store), or holding a PCI index whose predicate names a column the
 *       shape drops (DROP COLUMN would take it silently). {@link #applyShapeOnly} is the explicit opt-out of the latch check, for a DDL test
 *       of the shape that has no engine ({@link #bootPreDropStore} builds such a store); an IT whose subject is the engine's boot must not
 *       use it.</li>
 *   <li>Restart the engine ({@code Rdr229LatchedStore#restartEngine}), wait for the completion check's result ({@code awaitCompletion}) and
 *       for the boot floor to HOLD ({@code awaitBootFloorHeld}), and assert on those. Never on a 2xx of {@code /v1/status}: it answers 200
 *       when the completion check cannot read the schema (a 42703 leaves its result null and the floor closed), and a boot IT that asserts
 *       only "no 42703" passes on a 503.</li>
 * </ol>
 * {@code apply} is not atomic (the statements the test tree may send through jOOQ commit one by one, the rest through test changelogs), so a
 * failure part way leaves a half-shaped store: discard it. Calling it again for the same shape does nothing; calling it for {@code POST5}
 * after {@code POST2} does steps 4 and 5; calling it for {@code POST2} on a POST5 store throws.
 *
 * <p>No SQL text in Java (Sam's rule nexus-zrcj7, pinned by RawSqlGateTest and SqlStringLiteralGateTest): the statements with a typed jOOQ form
 * are typed, the catalog reads are typed over pg_catalog, and the ones with no typed form (the two views, ALTER CONSTRAINT, PRIMARY KEY
 * USING INDEX, DROP TRIGGER, DROP FUNCTION) live in test changelogs under {@code db/changelog-test/}, run through
 * {@link PgContainerHelper#runSuperuserTestChangelog}.
 */
public final class Rdr229PostDropSchemaFixture {

    public enum Shape { POST2, POST4, POST5 }

    /** One column of the drop list: the name column, the id column that replaces it, and the table. */
    public record DropColumn(String table, String column, String idColumn) { }

    /** The design's counts (RDR-229:4186-4191, design draft section 1): 17 name columns (NAME_ID) on 15 tables, and the registry's superseded_by. */
    static final int NAME_ID_COLUMNS = 17;
    static final int NAME_ID_TABLES = 15;

    /** Step 2's tables (design section 6): the chunk family, whose name columns drop in the drop move's {@code on_complete}. */
    static final Set<String> CHUNK_FAMILY = Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");

    /**
     * The name-fill trigger functions, as LIKE patterns over {@code pg_proc.proname}: a trigger whose function matches is dropped, then the
     * function, in step 2 (the chunk family's) and again in step 4 (the other tables'). vectors-079's three end in {@code _name_from_chunk};
     * the W-B name-from-id triggers (nexus-p2m1x.35 A3a, vectors-090, fifteen tables) end in {@code _name_from_id}. A trigger of either kind
     * fires on a restore's INSERT and names the column it fills, so left in place on a shaped store it fails with 42703. {@link #staleBodies}
     * finds any name-fill function a later changeset adds and this list misses, because such a function names the column it fills.
     */
    static final List<String> NAME_FILL_FUNCTION_PATTERNS = List.of("%\\_name\\_from\\_chunk", "%\\_name\\_from\\_id");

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

    /** {@link #apply(Shape, Connection)} over a connection of {@code ds}. */
    public static void apply(Shape shape, DataSource ds) {
        try (Connection conn = ds.getConnection()) {
            apply(shape, conn);
        } catch (SQLException e) {
            throw new IllegalStateException("could not apply " + shape + ": " + e.getMessage(), e);
        }
    }

    /**
     * Shapes the store behind {@code conn} (a superuser, or the owner of the nexus tables) into {@code shape}. Leaves the connection in autocommit.
     * The store must be at P4.1's starting state: latched and stamped (see the class doc's Use).
     *
     * @throws IllegalStateException when the store is not latched, not stamped, an id twin is not VALID, the store is already past {@code shape},
     *                               or a PCI index would be dropped silently (nothing is changed); when a statement fails (the store is then
     *                               half-shaped, discard it); when a column of the shape is still there afterwards
     */
    public static void apply(Shape shape, Connection conn) {
        apply(shape, conn, true);
    }

    /**
     * {@link #apply(Shape, Connection)} without the latch check: the opt-out for a test of the shape's DDL that has no engine. It still
     * refuses an unstamped store. An IT whose subject is the engine's boot must use {@link #apply(Shape, Connection)}: a store that never
     * latched is a state P4.1 never starts from.
     */
    public static void applyShapeOnly(Shape shape, Connection conn) {
        apply(shape, conn, false);
    }

    private static void apply(Shape shape, Connection conn, boolean requireLatch) {
        List<DropColumn> list = dropList();
        try {
            conn.setAutoCommit(true);
            DSLContext ctx = DSL.using(conn, SQLDialect.POSTGRES);
            requireStamped(ctx);
            if (requireLatch) {
                requireLatched(ctx);
            }
            requireNotPast(ctx, shape, list);
            requireNoNamePredicateIndexes(ctx, shape, list);
            Shaper s = new Shaper(conn, ctx, list);
            s.dropNameForeignKeys();
            s.step2ChunkFamily();
            if (shape != Shape.POST2) {
                s.step4ElevenTables();
            }
            if (shape == Shape.POST5) {
                s.step5Registry();
            }
            requireShape(ctx, shape, list);
        } catch (IllegalStateException e) {
            throw e;
        } catch (Exception e) {
            throw new IllegalStateException("applying " + shape + " failed: " + e.getMessage(), e);
        }
    }

    /** The drop-list columns {@code shape} drops: what a store of that shape lacks. */
    public static List<DropColumn> droppedBy(Shape shape) {
        return droppedBy(shape, dropList());
    }

    /** The columns {@code shape} drops, as {@code table.column}. */
    private static List<DropColumn> droppedBy(Shape shape, List<DropColumn> list) {
        return list.stream().filter(c -> shape == Shape.POST5 || (shape == Shape.POST4 && !c.table().equals(REGISTRY)) || CHUNK_FAMILY.contains(c.table())).toList();
    }

    /**
     * The store is what P4.1 starts from: every id CHECK of the tsv is present and validated wherever its name column is (a CHECK goes with its
     * name column, so an absent CHECK on a column that is still there is a store that was never stamped), and every id twin is VALID.
     */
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
            boolean checkExpected = r[4].equals("NOT_NULL") || PgCatalogProbes.columnExists(ctx, SCHEMA, r[0], r[1]);
            Boolean validated = PgCatalogProbes.constraintValidated(ctx, r[3]);
            if (Boolean.FALSE.equals(validated)) {
                throw new IllegalStateException("the store is not stamped: " + r[3] + " on " + r[0] + " is NOT VALID");
            }
            if (validated == null && checkExpected) {
                throw new IllegalStateException("the store is not stamped: " + r[3] + " is absent from " + r[0] + ", which still has "
                    + (r[4].equals("NOT_NULL") ? "its id column" : "the name column " + r[1]));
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

    /**
     * P4.1 starts from a store whose gate 3 has latched ({@code nexus.rdr229_gate_latch} holds the gate3 row) and whose name-key drop move
     * ({@code rdr229-name-key-drop}) has completed. Both are read, never written: a fixture that wrote the row would claim a state the engine
     * never reached, and the boot floor reads exactly these two facts.
     */
    static void requireLatched(DSLContext ctx) {
        Table<?> latch = DSL.table(DSL.name(SCHEMA, "rdr229_gate_latch"));
        Table<?> moves = DSL.table(DSL.name(SCHEMA, "data_moves"));
        if (!PgCatalogProbes.tableExists(ctx, SCHEMA, "rdr229_gate_latch")
            || !ctx.fetchExists(latch, DSL.field(DSL.name("gate"), String.class).eq(CompletionCheck.GATE3))) {
            throw new IllegalStateException("the store is not latched: nexus.rdr229_gate_latch has no " + CompletionCheck.GATE3
                + " row. P4.1 starts from a latched store; drive the engine to the latch (Rdr229LatchedStore.reach), do not write the row.");
        }
        if (!ctx.fetchExists(moves, DSL.field(DSL.name("label"), String.class).eq(NameKeyDropMove.LABEL),
            DSL.field(DSL.name("completed_at"), java.time.OffsetDateTime.class).isNotNull())) {
            throw new IllegalStateException("the store's " + NameKeyDropMove.LABEL + " move is not complete (no nexus.data_moves row of that label"
                + " with completed_at): P4.1 registers its drop only after the name keys are gone.");
        }
    }

    /** POST2 is refused on a store that is already past it: a drop-list column of a table outside the chunk family is already gone. */
    private static void requireNotPast(DSLContext ctx, Shape shape, List<DropColumn> list) {
        if (shape != Shape.POST2) {
            return;
        }
        for (DropColumn c : list) {
            if (!CHUNK_FAMILY.contains(c.table()) && PgCatalogProbes.tableExists(ctx, SCHEMA, c.table())
                && !PgCatalogProbes.columnExists(ctx, SCHEMA, c.table(), c.column())) {
                throw new IllegalStateException("the store is already past POST2: " + c.table() + "." + c.column()
                    + " is gone. A shape cannot be put back.");
            }
        }
    }

    /**
     * DROP COLUMN silently drops an index whose predicate or key names the column, and a per-collection PCI index ({@code pci_*}) is built over a
     * name predicate. The fixture does not know what the real drop does about them, so it refuses a store that has one, before any DDL. (None
     * exists on a store the harness engine reaches the latch with: it runs no PCI reconciler.)
     */
    private static void requireNoNamePredicateIndexes(DSLContext ctx, Shape shape, List<DropColumn> list) {
        for (var index : PgCatalogProbes.indexesIn(ctx, List.of(SCHEMA))) {
            if (!index.indexname().startsWith("pci_")) {
                continue;
            }
            for (DropColumn c : droppedBy(shape, list)) {
                if (wordPattern(c.column()).matcher(index.indexdef()).find()) {
                    throw new IllegalStateException("the PCI index " + index.indexname() + " names " + c.column()
                        + ", which " + shape + " drops: DROP COLUMN would take it silently. Decide what P4.1 does with it first.");
                }
            }
        }
    }

    /** After the DDL: every drop-list column of the shape is absent (a table that is absent altogether is {@code aspect_extraction_queue}'s case only). */
    private static void requireShape(DSLContext ctx, Shape shape, List<DropColumn> list) {
        for (DropColumn c : droppedBy(shape, list)) {
            if (!PgCatalogProbes.tableExists(ctx, SCHEMA, c.table())) {
                if (!c.table().equals("aspect_extraction_queue")) {
                    throw new IllegalStateException(shape + " left no table " + c.table() + ": only aspect_extraction_queue may be absent");
                }
                continue;
            }
            if (PgCatalogProbes.columnExists(ctx, SCHEMA, c.table(), c.column())) {
                throw new IllegalStateException(shape + " left " + c.table() + "." + c.column() + " in place");
            }
        }
    }

    // -- the stale-body inventory ---------------------------------------------------------------------------------------

    /** A function of schema nexus whose source still names a column the applied shape dropped. */
    public record StaleBody(String function, List<String> columns) { }

    private static final Pattern LINE_COMMENT = Pattern.compile("--[^\\n]*");
    private static final Pattern BLOCK_COMMENT = Pattern.compile("/\\*.*?\\*/", Pattern.DOTALL);
    private static final Pattern RAISE_STATEMENT = Pattern.compile("\\braise\\b[^;]*;", Pattern.CASE_INSENSITIVE);

    private static Pattern wordPattern(String name) {
        return Pattern.compile("(?<![A-Za-z0-9_$])" + Pattern.quote(name) + "(?![A-Za-z0-9_$])");
    }

    /**
     * The plpgsql and sql functions of schema nexus whose source names a drop-list column that is absent from the store now (so the answer is
     * for the shape applied, whichever it is): the bodies P4.1's steps 2 and 5 must redefine or drop, which this fixture does not (class doc).
     * Comments and RAISE statements are removed first and the match is word-bounded ({@code collection} does not match {@code p_collection}).
     * A CANDIDATE list: a name that also exists on a table the shape keeps (POST2 keeps eleven tables' {@code collection}), or as a result
     * column or a JSON key, is listed too. Sorted by function identity.
     */
    public static List<StaleBody> staleBodies(DSLContext ctx) {
        Map<String, Pattern> gone = new LinkedHashMap<>();
        for (DropColumn c : dropList()) {
            if (PgCatalogProbes.tableExists(ctx, SCHEMA, c.table()) && !PgCatalogProbes.columnExists(ctx, SCHEMA, c.table(), c.column())) {
                gone.computeIfAbsent(c.column(), Rdr229PostDropSchemaFixture::wordPattern);
            }
        }
        List<StaleBody> out = new ArrayList<>();
        PgCatalogProbes.functionDefinitionsIn(ctx, SCHEMA).forEach((identity, f) -> {
            if (!(f.language().equals("plpgsql") || f.language().equals("sql"))) {
                return;
            }
            String body = RAISE_STATEMENT.matcher(BLOCK_COMMENT.matcher(LINE_COMMENT.matcher(f.body()).replaceAll("")).replaceAll("")).replaceAll("");
            List<String> hits = new ArrayList<>();
            gone.forEach((column, p) -> {
                if (p.matcher(body).find()) {
                    hits.add(column);
                }
            });
            if (!hits.isEmpty()) {
                out.add(new StaleBody(identity, List.copyOf(hits)));
            }
        });
        return List.copyOf(out);
    }

    /** Step 4's tables: the NAME_ID tables of the drop list outside the chunk family, in drop-list order (the registry is step 5's). */
    public static List<String> elevenTables() {
        return elevenTables(dropList());
    }

    static List<String> elevenTables(List<DropColumn> list) {
        return list.stream().map(DropColumn::table).filter(t -> !CHUNK_FAMILY.contains(t) && !t.equals(REGISTRY)).distinct().toList();
    }

    /** The W-B name-from-id function of each of the eleven tables ({@code <table>_name_from_id}); the ones POST2 keeps and step 4 drops. */
    public static List<String> elevenNameFromIdFunctions() {
        return elevenTables().stream().map(t -> t + "_name_from_id").toList();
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
            dropNameFillTriggers(CHUNK_FAMILY);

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

        /**
         * Every name-fill trigger of schema nexus (function name matching {@link #NAME_FILL_FUNCTION_PATTERNS}) on one of {@code tables},
         * then its function. Idempotent. Step 2 passes the chunk family (a real step 2 drops those four tables' W-B triggers and leaves the
         * other eleven's, which step 4 drops with their columns); step 4 passes the eleven.
         */
        void dropNameFillTriggers(Set<String> tables) throws Exception {
            Set<String> functions = new LinkedHashSet<>();
            Field<String> proname = DSL.field(DSL.name("p", "proname"), String.class);
            Field<String> tgname = DSL.field(DSL.name("t", "tgname"), String.class);
            Condition named = DSL.falseCondition();
            for (String pattern : NAME_FILL_FUNCTION_PATTERNS) {
                named = named.or(proname.like(pattern, '\\'));
            }
            var triggers = ctx.select(CON_REL_NAME, tgname, proname).from(PG_TRIGGER)
                .join(PG_CLASS_OF_CONSTRAINT).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tgrelid"))))
                .join(PG_NAMESPACE).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .join(PG_PROC).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("t", "tgfoid"))))
                .where(NSP.eq(SCHEMA)).and(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
                // a trigger on a partitioned table is cloned onto each partition (tgparentid names the parent's); dropping the parent's drops the clones
                .and(DSL.field(DSL.name("t", "tgparentid"), Long.class).eq(0L))
                .and(named)
                .and(CON_REL_NAME.in(tables))
                .orderBy(CON_REL_NAME, tgname)
                .fetch();
            for (var t : triggers) {
                PgContainerHelper.dropTrigger(conn, table(t.get(CON_REL_NAME)), t.get(tgname));
                functions.add(t.get(proname));
            }
            for (String f : functions) {
                PgContainerHelper.dropFunction(conn, SCHEMA, f);
            }
        }

        /** Design section 6 step 4: the eleven tables, one CONTINUE changeset each in the design; here one pass. */
        void step4ElevenTables() throws Exception {
            List<String> eleven = elevenTables(list);
            Set<String> hadNamePrimaryKey = tablesWhoseNameKeyIsThePrimaryKey(new LinkedHashSet<>(eleven));
            dropNameFillTriggers(new LinkedHashSet<>(eleven));   // a name-fill trigger on one of the eleven would 42703 every insert once its column is gone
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
