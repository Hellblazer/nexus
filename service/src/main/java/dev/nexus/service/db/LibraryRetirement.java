// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import liquibase.changelog.ChangeLogParameters;
import liquibase.changelog.ChangeSet;
import liquibase.changelog.DatabaseChangeLog;
import liquibase.database.Database;
import liquibase.database.DatabaseFactory;
import liquibase.exception.LiquibaseException;
import liquibase.parser.ChangeLogParserFactory;
import liquibase.resource.ClassLoaderResourceAccessor;
import liquibase.resource.ResourceAccessor;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/**
 * nexus-azcro (Sam's ask dmlu-v126-path, option 1, "retire by rename"): what {@link DmlUtilsInstaller} does about an install
 * of a vendored library at a baseline the pinned tree cannot walk forward from.
 *
 * <p>dml_utils v1.26.0 renumbers the changesets of the 9196f4b baseline an engine used to carry (004, 006, 007, 009, 011 and
 * 012 are gone from their ids, 008 and 010 keep theirs with new bytes), so an engine whose tracking table holds the old rows
 * fails Liquibase's checksum validation and every move is blocked. The fix is not to edit the tracking rows (the new bytes
 * are not the old ones, and a re-keyed row would claim an install the database does not hold) but to put the old install
 * aside and let the normal walk install the new library fresh: the library's schemas and its two tracking tables are
 * <em>renamed</em> to {@code <name>_retired_<old pin, 7 characters>}, in one transaction, as the role that owns them. No row is
 * deleted or rewritten, so no data moves at boot, and the retired schemas can be dropped later by the operator.
 *
 * <p><b>When.</b> A library is retired when {@code baseline-breaks.properties} records a break that ends at the library's
 * current pin ({@link BaselineBreaks}) <em>and</em> its tracking table holds a changeset the pinned tree does not carry under that
 * id, author and file (an "orphan": {@code 004-create-domains} of the old baseline is one). The break names the old pin and
 * so the suffix; the orphan is what says that this install is of it. A tracking table with no orphan is walked as ever.
 *
 * <p><b>Not while a move is live.</b> The old install's run records are what an open move resumes from, and the move's
 * verification reads them; renaming them away would start the move over, and walking the new tree would fail the checksums
 * and block the very move that has to finish. So a live move defers the upgrade ({@link Kind#DEFERRED}): nothing is
 * renamed, the library is not walked, and the old install keeps serving (the worker CALLs the entry point that is
 * installed, {@code run_migration_chunks_committing}). The next boot after the move ends retires and installs. Live is read-only
 * ({@link Live}): an active run that has neither completed nor been cancelled; or an open move (not completed, not failed,
 * not superseded; paused still counts) with an active run under its label; or a backend named {@code nexus-data-move-*}.
 *
 * <p><b>Roles.</b> The tracking tables and the run table belong to {@code dml_utils_owner}, which is also the only role that
 * may rename their schemas; {@code nexus.data_moves} is readable only by the migrating login. So the live check runs as the
 * login (a hop out of the role window and back) and the detection and the renames run as the owner.
 */
final class LibraryRetirement {

    private static final Logger log = LoggerFactory.getLogger(LibraryRetirement.class);

    private LibraryRetirement() { /* static */ }

    /** The application-name prefix of every backend the move worker opens ({@code DataMoveWorker}). */
    static final String BACKEND_PREFIX = "nexus-data-move-";

    enum Kind {
        /** The library has no known old baseline installed; walk it. */
        UNBROKEN,
        /** The old install was renamed aside; walk it, which installs the pinned library fresh. */
        RETIRED,
        /** A move is live; the old install stays and is not walked. */
        DEFERRED
    }

    /** What one library's retirement pass decided; {@code detail} is the reason of a deferral, or what was retired. */
    record Result(Kind kind, String detail) {
        static Result unbroken() {
            return new Result(Kind.UNBROKEN, null);
        }
    }

    /** The retirement could not be done; the install is {@code FAILED} with this text, and nothing was renamed. */
    static final class Refused extends RuntimeException {
        Refused(String message) {
            super(message);
        }

        @Override
        public String toString() {
            return getMessage();
        }
    }

    /**
     * What is live on the old install: the first run that has not finished, the first open move that holds a run, and the
     * first move-worker backend; each null when there is none.
     */
    record Live(String incompleteRun, String openMove, String backend) {
        static Live none() {
            return new Live(null, null, null);
        }

        /** Why the upgrade waits, naming the first arm that holds; empty when none does. */
        Optional<String> reason() {
            if (incompleteRun != null) {
                return Optional.of("run " + incompleteRun + " has not completed");
            }
            if (openMove != null) {
                return Optional.of("open move " + openMove + " has an active run");
            }
            if (backend != null) {
                return Optional.of("a move-worker backend is connected (application_name " + backend + ")");
            }
            return Optional.empty();
        }
    }

    /** {@code <name>_retired_<the break's old pin, 7 characters>}. */
    static String retiredName(String name, BaselineBreaks.Break brk) {
        return name + "_retired_" + brk.oldShort();
    }

    /**
     * One library's pass, on the migration connection with the role window open (the session role is {@code dml_utils_owner}).
     * Reads and renames only; returns with the role window as it found it.
     *
     * @throws Refused when a retired name is already taken
     */
    static Result retireIfBroken(Connection conn, DmlUtilsInstaller.Library library) throws SQLException, LiquibaseException {
        List<BaselineBreaks.Break> breaks = BaselineBreaks.endingAt(BaselineBreaks.bundled(), library.name(),
            BaselineBreaks.pin(library.name()));
        if (breaks.isEmpty()) {
            return Result.unbroken();
        }
        DSLContext ctx = DSL.using(conn, org.jooq.SQLDialect.POSTGRES);
        if (!tableExists(ctx, DmlUtilsInstaller.LIBRARY_SCHEMA, library.historyTable())) {
            return Result.unbroken();
        }
        List<String> orphans = orphans(conn, ctx, library);
        DmlUtilsInstaller.commit(conn);
        if (orphans.isEmpty()) {
            return Result.unbroken();
        }
        BaselineBreaks.Break brk = breaks.getLast();
        log.info("event=data_move_library_old_baseline library={} old_pin={} changesets_not_in_the_pinned_tree={} first=\"{}\"",
            library.name(), brk.oldShort(), orphans.size(), orphans.getFirst());

        Live live;
        try {
            live = liveOnTheOldInstall(conn);
        } catch (DataAccessException e) {
            DmlUtilsInstaller.rollbackQuietly(conn);
            return new Result(Kind.DEFERRED, "the check for a live move could not read the registry or the run table: "
                + DmlUtilsInstaller.bounded(e.toString()));
        }
        Optional<String> holding = live.reason();
        if (holding.isPresent()) {
            return new Result(Kind.DEFERRED, holding.get());
        }
        rename(conn, ctx, library, brk);
        String detail = library.name() + " at " + brk.oldShort() + " retired: " + String.join(", ", library.schemas())
            + " and " + library.historyTable() + " renamed with the suffix _retired_" + brk.oldShort();
        log.info("event=data_move_library_retired library={} old_pin={} schemas={} tracking_table={}", library.name(),
            brk.oldShort(), library.schemas(), library.historyTable());
        return new Result(Kind.RETIRED, detail);
    }

    // ── detection ───────────────────────────────────────────────────────────────────────────────────────────

    private static String key(String id, String author, String filename) {
        return filename + "::" + id + "::" + author;
    }

    /** The tracking rows whose id, author and file the pinned tree does not carry, as {@code file::id::author}. */
    private static List<String> orphans(Connection conn, DSLContext ctx, DmlUtilsInstaller.Library library) throws LiquibaseException {
        Set<String> tree = changeSetsOfTree(conn, library);
        var table = DSL.table(DSL.name(DmlUtilsInstaller.LIBRARY_SCHEMA, library.historyTable()));
        List<String> out = new ArrayList<>();
        for (var row : ctx.select(DSL.field(DSL.name("id"), String.class), DSL.field(DSL.name("author"), String.class),
            DSL.field(DSL.name("filename"), String.class)).from(table).fetch()) {
            String k = key(row.value1(), row.value2(), row.value3());
            if (!tree.contains(k)) {
                out.add(k);
            }
        }
        return out;
    }

    /** Every changeset of the library's pinned tree, parsed as Liquibase would walk it, as {@code file::id::author}. */
    private static Set<String> changeSetsOfTree(Connection conn, DmlUtilsInstaller.Library library) throws LiquibaseException {
        Database database = DatabaseFactory.getInstance()
            .findCorrectDatabaseImplementation(new DmlUtilsInstaller.LibraryJdbcConnection(conn));
        ResourceAccessor resources = new ClassLoaderResourceAccessor();
        DatabaseChangeLog changeLog = ChangeLogParserFactory.getInstance().getParser(library.master(), resources)
            .parse(library.master(), new ChangeLogParameters(database), resources);
        Set<String> out = new HashSet<>();
        for (ChangeSet cs : changeLog.getChangeSets()) {
            out.add(key(cs.getId(), cs.getAuthor(), cs.getFilePath()));
        }
        return out;
    }

    // ── live ────────────────────────────────────────────────────────────────────────────────────────────────

    private static final Table<?> RUN = DSL.table(DSL.name("dml_utils_data", "migration_run"));
    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));

    private static Field<String> text(String alias, String column) {
        return DSL.field(DSL.name(alias, column), String.class);
    }

    private static Field<OffsetDateTime> stamp(String alias, String column) {
        return DSL.field(DSL.name(alias, column), SQLDataType.TIMESTAMPWITHTIMEZONE);
    }

    /**
     * {@link #live} as the migrating login, which alone reads {@code nexus.data_moves} (and reads the run table through
     * {@code dml_utils_caller}); the session is out of the owner's window for the reads and back in it after.
     */
    private static Live liveOnTheOldInstall(Connection conn) throws SQLException {
        DmlUtilsInstaller.setRole(conn, "none");
        try {
            Live live = live(DSL.using(conn, org.jooq.SQLDialect.POSTGRES));
            DmlUtilsInstaller.commit(conn);
            return live;
        } finally {
            DmlUtilsInstaller.rollbackQuietly(conn);
            DmlUtilsInstaller.setRole(conn, DmlUtilsInstaller.OWNER_ROLE);
        }
    }

    /** The three arms, read-only. A table that is not there (no registry yet, no run table) has nothing live in it. */
    static Live live(DSLContext ctx) {
        String run = null;
        String move = null;
        if (tableExists(ctx, "dml_utils_data", "migration_run")) {
            run = ctx.select(text("r", "label")).from(RUN.as("r")).where(stamp("r", "archived_at").isNull())
                .and(stamp("r", "completed_at").isNull()).and(stamp("r", "cancelled_at").isNull())
                .orderBy(text("r", "label")).limit(1).fetchOne(0, String.class);
            if (tableExists(ctx, "nexus", "data_moves")) {
                Condition hasRun = DSL.exists(DSL.selectOne().from(RUN.as("r")).where(stamp("r", "archived_at").isNull())
                    .and(text("r", "label").eq(text("m", "label")).or(DSL.condition(DSL.function("starts_with",
                        SQLDataType.BOOLEAN, text("r", "label"), DSL.concat(text("m", "label"), DSL.inline("/")))))));
                Condition superseded = DSL.exists(DSL.selectOne().from(MOVES.as("s")).where(text("s", "supersedes").eq(text("m", "label"))));
                move = ctx.select(text("m", "label")).from(MOVES.as("m")).where(stamp("m", "completed_at").isNull())
                    .and(stamp("m", "failed_at").isNull()).and(DSL.not(superseded)).and(hasRun)
                    .orderBy(text("m", "label")).limit(1).fetchOne(0, String.class);
            }
        }
        var activity = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
        Field<String> appName = DSL.field(DSL.name("application_name"), String.class);
        String backend = ctx.select(appName).from(activity)
            .where(DSL.field(DSL.name("datname"), String.class).eq(DSL.function("current_database", SQLDataType.VARCHAR)))
            .and(DSL.condition(DSL.function("starts_with", SQLDataType.BOOLEAN, appName, DSL.val(BACKEND_PREFIX))))
            .and(DSL.field(DSL.name("pid"), Integer.class).ne(DSL.function("pg_backend_pid", SQLDataType.INTEGER)))
            .orderBy(DSL.field(DSL.name("pid"))).limit(1).fetchOne(0, String.class);
        return new Live(run, move, backend);
    }

    // ── the rename ──────────────────────────────────────────────────────────────────────────────────────────

    private static boolean tableExists(DSLContext ctx, String schema, String name) {
        return ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_tables")))
            .where(DSL.field(DSL.name("schemaname"), String.class).eq(schema))
            .and(DSL.field(DSL.name("tablename"), String.class).eq(name)));
    }

    private static boolean schemaExists(DSLContext ctx, String schema) {
        return ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_namespace")))
            .where(DSL.field(DSL.name("nspname"), String.class).eq(schema)));
    }

    /**
     * The schemas and the two tracking tables get their retired names, in one transaction: every target is checked free
     * first, the schemas are renamed, then the history table and the lock table, last, so a lock held on one of them ends
     * the whole in a {@code lock_timeout} that rolls the schema renames back. A tracking table's constraints and indexes
     * are renamed with it: an index name is unique in its schema, and the new walk creates a lock table whose primary key
     * has the old one's name. A schema or table that is not there is skipped.
     */
    private static void rename(Connection conn, DSLContext ctx, DmlUtilsInstaller.Library library, BaselineBreaks.Break brk)
        throws SQLException {
        List<String> schemas = library.schemas().stream().filter(s -> schemaExists(ctx, s)).toList();
        List<String> tables = List.of(library.historyTable(), library.lockTable()).stream()
            .filter(t -> tableExists(ctx, DmlUtilsInstaller.LIBRARY_SCHEMA, t)).toList();
        List<String> taken = new ArrayList<>();
        for (String s : schemas) {
            if (schemaExists(ctx, retiredName(s, brk))) {
                taken.add("schema " + retiredName(s, brk));
            }
        }
        for (String t : tables) {
            if (tableExists(ctx, DmlUtilsInstaller.LIBRARY_SCHEMA, retiredName(t, brk))) {
                taken.add("table " + DmlUtilsInstaller.LIBRARY_SCHEMA + "." + retiredName(t, brk));
            }
        }
        if (!taken.isEmpty()) {
            throw new Refused("cannot retire " + library.name() + " at " + brk.oldShort() + ": " + String.join(", ", taken)
                + (taken.size() == 1 ? " exists" : " exist") + " (a retirement of this baseline ran before); drop or rename "
                + (taken.size() == 1 ? "it" : "them") + " and restart the engine");
        }
        boolean autoCommit = conn.getAutoCommit();
        boolean committed = false;
        try {
            if (autoCommit) {
                conn.setAutoCommit(false);
            }
            for (String s : schemas) {
                ctx.alterSchema(DSL.name(s)).renameTo(DSL.name(retiredName(s, brk))).execute();
            }
            for (String t : tables) {
                renameTable(ctx, t, brk);
            }
            conn.commit();
            committed = true;
        } finally {
            if (!committed) {
                DmlUtilsInstaller.rollbackQuietly(conn);   // before setAutoCommit: that call commits an open transaction
            }
            if (autoCommit) {
                conn.setAutoCommit(true);
            }
        }
    }

    private static void renameTable(DSLContext ctx, String table, BaselineBreaks.Break brk) {
        String schema = DmlUtilsInstaller.LIBRARY_SCHEMA;
        String target = retiredName(table, brk);
        ctx.alterTable(DSL.name(schema, table)).renameTo(DSL.name(target)).execute();
        var c = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("c");
        var t = DSL.table(DSL.name("pg_catalog", "pg_class")).as("t");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        List<String> constraints = ctx.select(text("c", "conname")).from(c).join(t)
            .on(DSL.field(DSL.name("t", "oid")).eq(DSL.field(DSL.name("c", "conrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("t", "relnamespace"))))
            .where(text("n", "nspname").eq(schema)).and(text("t", "relname").eq(target)).fetch(0, String.class);
        for (String constraint : constraints) {
            ctx.alterTable(DSL.name(schema, target)).renameConstraint(DSL.name(constraint))
                .to(DSL.name(constraint + "_retired_" + brk.oldShort())).execute();   // the backing index follows
        }
        var i = DSL.table(DSL.name("pg_catalog", "pg_index")).as("i");
        var ic = DSL.table(DSL.name("pg_catalog", "pg_class")).as("ic");
        List<String> indexes = ctx.select(text("ic", "relname")).from(i).join(t)
            .on(DSL.field(DSL.name("t", "oid")).eq(DSL.field(DSL.name("i", "indrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("t", "relnamespace"))))
            .join(ic).on(DSL.field(DSL.name("ic", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
            .where(text("n", "nspname").eq(schema)).and(text("t", "relname").eq(target))
            .fetch(0, String.class);
        for (String index : indexes) {
            if (!index.endsWith("_retired_" + brk.oldShort())) {
                ctx.alterIndex(DSL.name(schema, index)).renameTo(DSL.name(index + "_retired_" + brk.oldShort())).execute();
            }
        }
    }
}
