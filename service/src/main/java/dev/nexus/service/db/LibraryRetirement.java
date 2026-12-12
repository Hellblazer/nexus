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
 * Every orphan must also be a changeset a break on record <em>dropped or edited</em> ({@link BaselineBreaks.Break#changesets}):
 * an orphan no break names means the tracking table is of a library the breaks do not know, most plausibly a newer one the
 * engine was rolled back from (its appended changesets look like orphans to an older tree). That is a {@link Refused}, so
 * the install is FAILED with nothing renamed, never a retirement of a library newer than the one the engine carries.
 *
 * <p><b>Not while a move is live.</b> The old install's run records are what an open move resumes from, and the move's
 * verification reads them; renaming them away would start the move over, and walking the new tree would fail the checksums
 * and block the very move that has to finish. So a live move defers the upgrade ({@link Kind#DEFERRED}): nothing is
 * renamed, the library is not walked, and the old install keeps serving (the worker CALLs the entry point that is
 * installed, {@code run_migration_chunks_committing}). The next boot after the move ends retires and installs. Live is read-only
 * ({@link Live}), and it is any of three things: a run that has neither completed, been cancelled nor been archived, unless
 * its move is superseded (a superseded move never resumes, so its run is dead; a run no move owns, and the run of a
 * <em>failed</em> move, still hold, because an operator re-arms a failed move by clearing {@code failed_at} and it then
 * resumes from that run; the status names a held run by its move's label, or by {@link #UNOWNED} when no move owns it, never by
 * its own label, which carries a tenant, and the engine log has the full labels); an open move (not completed, not failed, not superseded; paused still counts) with an unarchived
 * run under its label; or a backend named {@code nexus-data-move-*}.
 *
 * <p><b>What is and is not race-free.</b> The first look at the three arms is an ordinary read and can go stale at once, so
 * it only decides whether to try. The rename's own transaction then takes {@code ACCESS EXCLUSIVE} on
 * {@code dml_utils_data.migration_run} (a bounded wait: the installer's {@code lock_timeout}, 5 s; a timeout is a
 * {@link Kind#DEFERRED}, never a failure) and reads the three arms again, as the migrating login for
 * {@code nexus.data_moves} (a transaction-local role switch), before it renames anything. What that closes: a worker that
 * starts a run after the first look must insert or update a {@code migration_run} row and so waits behind the lock until
 * the rename commits or rolls back, and a worker that is running when the lock is granted holds a backend named
 * {@code nexus-data-move-*}, which the second look sees. Measured on this library (OldBaselineWorkerIntegrationTest): the
 * schema rename does <em>not</em> wait for a CALL that is already running (it takes no lock a running routine holds), so
 * the lock is what holds a starting worker, not the rename. What stays open: (1) a worker of another engine process that
 * does not name its backends {@code nexus-data-move-*} is invisible to the second look, and one that connects after the
 * commit and before this boot's walk finishes finds no {@code dml_utils} (the install is renamed away and not yet
 * rebuilt), so a rolling restart in which an older engine runs moves while a newer one boots is not covered, only the
 * single engine this process is; (2) {@code pg_stat_activity} shows another role's {@code application_name} only to a
 * role that may see it (the same login the worker uses can); (3) a registration committed after the second look opens a
 * move, not a run, so it holds nothing until a worker starts it, and a worker that starts it takes the lock above.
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

    /**
     * What one library's retirement pass decided. {@code detail} is the reason of a deferral, or what was retired;
     * {@code holds} names, for a deferral, the move labels that hold it (never a tenant: a per-tenant run is named by its
     * move), for the status.
     */
    record Result(Kind kind, String detail, List<String> holds) {
        Result(Kind kind, String detail) {
            this(kind, detail, List.of());
        }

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

    /** What a status says of an unfinished run that no move owns: a fixed phrase, never anything from the run's label. */
    static final String UNOWNED = DmlUtilsInstaller.UNOWNED_RUN;

    /** How many holders a status names; the rest are counted. */
    static final int HOLDERS_NAMED = 5;

    /**
     * What is live on the old install: the runs that have not finished (first {@value #HOLDERS_NAMED}) as the label of the move
     * that owns each, or {@link #UNOWNED}, never the run's own label (it ends in a tenant, and this reaches the unauthenticated
     * status); the open moves that hold a run (same); and the first move-worker backend; each empty or null when there is none.
     * {@code runLabels} are the unfinished runs' own labels, for the engine log only.
     */
    record Live(List<String> incompleteRuns, List<String> openMoves, String backend, List<String> runLabels) {
        Live(List<String> incompleteRuns, List<String> openMoves, String backend) {
            this(incompleteRuns, openMoves, backend, List.of());
        }

        static Live none() {
            return new Live(List.of(), List.of(), null);
        }

        /** Why the upgrade waits, naming the first arm that holds; empty when none does. */
        Optional<String> reason() {
            if (!incompleteRuns.isEmpty()) {
                return Optional.of("a run has not completed (" + String.join(", ", incompleteRuns.stream().map(DmlUtilsInstaller::holderName).toList())
                    + "; archive a run no move will resume: select dml_utils.archive_migration_run('<run label>'))");
            }
            if (!openMoves.isEmpty()) {
                return Optional.of("open move " + String.join(", ", openMoves) + " has an unarchived run");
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
     * @param breaks               the baseline breaks on record ({@link BaselineBreaks#bundled()} in production)
     * @param betweenCheckAndRename test seam: runs after the first look at what is live and before the rename's transaction
     * @param afterLock            test seam: runs inside the rename's transaction, after the run table is locked and before the second look
     * @throws Refused when a retired name is already taken
     */
    static Result retireIfBroken(Connection conn, DmlUtilsInstaller.Library library, List<BaselineBreaks.Break> breaks,
                                 Runnable betweenCheckAndRename, Runnable afterLock) throws SQLException, LiquibaseException {
        List<BaselineBreaks.Break> known = BaselineBreaks.forLibrary(breaks, library.name());
        if (known.isEmpty()) {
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
        BaselineBreaks.Break brk = known.getLast();
        Set<String> recorded = new HashSet<>();
        known.forEach(b -> recorded.addAll(b.changesets()));
        List<String> unknown = orphans.stream().filter(o -> !recorded.contains(o)).toList();
        if (!unknown.isEmpty()) {
            // a row the pinned tree lacks that no break dropped or edited: not an install of any baseline on record. The likely
            // one is a newer library the engine was rolled back from (its appended changesets look like orphans); retiring that
            // would put away an install newer than the one this engine walks. FAILED, nothing renamed.
            throw new Refused("cannot retire " + library.name() + ": its tracking table " + library.historyTable() + " holds "
                + unknown.size() + " changeset(s) that no recorded baseline break dropped or edited (first: " + unknown.getFirst()
                + "), so it looks like a newer or unknown install, not an old baseline; nothing was renamed. If this engine was "
                + "rolled back from a newer release, run the newer release; otherwise the install is of a library this "
                + "engine does not know and needs an operator");
        }
        log.info("event=data_move_library_old_baseline library={} old_pin={} changesets_not_in_the_pinned_tree={} first=\"{}\"",
            library.name(), brk.oldShort(), orphans.size(), orphans.getFirst());

        // the first look: ordinary reads, stale the moment they return; it only decides whether to try
        Live live;
        try {
            live = liveOnTheOldInstall(conn);
        } catch (DataAccessException e) {
            DmlUtilsInstaller.rollbackQuietly(conn);
            return unreadable(e);
        }
        Optional<String> holding = live.reason();
        if (holding.isPresent()) {
            return deferred(holding.get(), live);
        }
        betweenCheckAndRename.run();
        Result renamed = renameUnlessLive(conn, ctx, library, brk, afterLock);
        if (renamed.kind() == Kind.RETIRED) {
            log.info("event=data_move_library_retired library={} old_pin={} schemas={} tracking_table={}", library.name(),
                brk.oldShort(), library.schemas(), library.historyTable());
        }
        return renamed;
    }

    private static Result unreadable(DataAccessException e) {
        return new Result(Kind.DEFERRED, "the check for a live move could not read the registry or the run table: "
            + DmlUtilsInstaller.bounded(e.toString()));
    }

    private static Result deferred(String reason, Live live) {
        if (!live.runLabels().isEmpty()) {
            log.warn("event=data_move_library_upgrade_held_by_runs run_labels={}", live.runLabels());   // the log, not the status, names tenants
        }
        List<String> holds = new ArrayList<>(live.incompleteRuns());
        holds.addAll(live.openMoves());
        return new Result(Kind.DEFERRED, reason, holds.stream().distinct().limit(HOLDERS_NAMED).toList());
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
        List<String> runs = List.of();
        List<String> runLabels = List.of();
        List<String> moves = List.of();
        if (tableExists(ctx, "dml_utils_data", "migration_run")) {
            Condition unfinished = stamp("r", "archived_at").isNull().and(stamp("r", "completed_at").isNull())
                .and(stamp("r", "cancelled_at").isNull());
            boolean registry = tableExists(ctx, "nexus", "data_moves");
            if (registry) {
                // a superseded move never resumes, so its unfinished run is dead; a failed move's is not (it can be re-armed)
                unfinished = unfinished.and(DSL.notExists(DSL.selectOne().from(MOVES.as("m"))
                    .where(ownsRun("m", "r")).and(DSL.exists(DSL.selectOne().from(MOVES.as("s"))
                        .where(text("s", "supersedes").eq(text("m", "label")))))));
            }
            List<String> labels = ctx.select(text("r", "label")).from(RUN.as("r")).where(unfinished)
                .orderBy(text("r", "label")).limit(HOLDERS_NAMED).fetch(0, String.class);
            runLabels = labels;
            if (registry) {
                List<String> owners = ctx.select(text("m", "label")).from(MOVES.as("m")).fetch(0, String.class);
                runs = labels.stream().map(l -> ownerOf(l, owners)).distinct().toList();
                Condition hasRun = DSL.exists(DSL.selectOne().from(RUN.as("r")).where(stamp("r", "archived_at").isNull())
                    .and(ownsRun("m", "r")));
                Condition superseded = DSL.exists(DSL.selectOne().from(MOVES.as("s")).where(text("s", "supersedes").eq(text("m", "label"))));
                moves = ctx.select(text("m", "label")).from(MOVES.as("m")).where(stamp("m", "completed_at").isNull())
                    .and(stamp("m", "failed_at").isNull()).and(DSL.not(superseded)).and(hasRun)
                    .orderBy(text("m", "label")).limit(HOLDERS_NAMED).fetch(0, String.class);
            } else {
                runs = labels.isEmpty() ? List.of() : List.of(UNOWNED);   // no registry: no run has an owner to name
            }
        }
        var activity = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
        Field<String> appName = DSL.field(DSL.name("application_name"), String.class);
        String backend = ctx.select(appName).from(activity)
            .where(DSL.field(DSL.name("datname"), String.class).eq(DSL.function("current_database", SQLDataType.VARCHAR)))
            .and(DSL.condition(DSL.function("starts_with", SQLDataType.BOOLEAN, appName, DSL.val(BACKEND_PREFIX))))
            .and(DSL.field(DSL.name("pid"), Integer.class).ne(DSL.function("pg_backend_pid", SQLDataType.INTEGER)))
            .orderBy(DSL.field(DSL.name("pid"))).limit(1).fetchOne(0, String.class);
        return new Live(runs, moves, backend, runLabels);
    }

    /** Whether move {@code m} owns run {@code r}: the run is under the move's label, or under {@code label/<tenant>}. */
    private static Condition ownsRun(String move, String run) {
        return text(run, "label").eq(text(move, "label")).or(DSL.condition(DSL.function("starts_with",
            SQLDataType.BOOLEAN, text(run, "label"), DSL.concat(text(move, "label"), DSL.inline("/")))));
    }

    /** The label of the move that owns {@code run} (the longest that does), or {@link #UNOWNED} when none does: never a tenant. */
    static String ownerOf(String run, List<String> moveLabels) {
        return moveLabels.stream().filter(l -> run.equals(l) || run.startsWith(l + "/"))
            .max(java.util.Comparator.comparingInt(String::length)).orElse(UNOWNED);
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
     * The schemas and the two tracking tables get their retired names, in one transaction that first locks the run table
     * and looks at what is live again (see "What is and is not race-free" above). Every target is checked free first, the
     * schemas are renamed, then the history table and the lock table, last, so a lock held on one of them ends the whole in
     * a {@code lock_timeout} that rolls the schema renames back (a FAILED install, not a deferral: a held tracking table
     * is not a move). A tracking table's constraints and indexes are renamed with it: an index name is unique in its
     * schema, and the new walk creates a lock table whose primary key has the old one's name. A schema or table that is
     * not there is skipped.
     */
    private static Result renameUnlessLive(Connection conn, DSLContext ctx, DmlUtilsInstaller.Library library,
                                           BaselineBreaks.Break brk, Runnable afterLock) throws SQLException {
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
            if (tableExists(ctx, "dml_utils_data", "migration_run")) {
                try {
                    lockRunTable(ctx);
                } catch (DataAccessException e) {
                    if (isLockTimeout(e)) {
                        return new Result(Kind.DEFERRED, "the run table is locked by another session (lock_timeout "
                            + DmlUtilsInstaller.LIBRARY_LOCK_TIMEOUT + "): a move is running");
                    }
                    throw e;
                }
            }
            afterLock.run();
            Live live;
            try {
                live = liveInTransaction(ctx);
            } catch (DataAccessException e) {
                return unreadable(e);
            }
            if (live.reason().isPresent()) {
                return deferred(live.reason().get(), live);
            }
            for (String s : schemas) {
                ctx.alterSchema(DSL.name(s)).renameTo(DSL.name(retiredName(s, brk))).execute();
            }
            for (String t : tables) {
                renameTable(ctx, t, brk);
            }
            conn.commit();
            committed = true;
            return new Result(Kind.RETIRED, library.name() + " at " + brk.oldShort() + " retired: "
                + String.join(", ", library.schemas()) + " and " + library.historyTable()
                + " renamed with the suffix _retired_" + brk.oldShort());
        } finally {
            if (!committed) {
                DmlUtilsInstaller.rollbackQuietly(conn);   // before setAutoCommit: that call commits an open transaction
            }
            if (autoCommit) {
                conn.setAutoCommit(true);
            }
        }
    }

    /**
     * {@code ACCESS EXCLUSIVE} on the run table, held to the end of the transaction. jOOQ has no {@code LOCK TABLE}, and the
     * house rule is no raw SQL, so the lock is taken by the one typed statement that asks for it and changes nothing:
     * dropping, if it exists, a constraint that cannot (ALTER TABLE queues for the strongest lock before it looks).
     */
    private static void lockRunTable(DSLContext ctx) {
        ctx.alterTable(RUN).dropConstraintIfExists(DSL.constraint("azcro_retirement_lock_no_such_constraint")).execute();
    }

    private static boolean isLockTimeout(DataAccessException e) {
        for (Throwable t = e; t != null; t = t.getCause()) {
            if (t instanceof SQLException sql && "55P03".equals(sql.getSQLState())) {
                return true;
            }
        }
        return false;
    }

    /**
     * {@link #live} inside the rename's transaction, as the migrating login for the registry (a transaction-local role
     * switch: it ends with the transaction, and the owner's session role is as it was).
     */
    private static Live liveInTransaction(DSLContext ctx) {
        ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val("role"), DSL.val("none"), DSL.val(true))).fetchOne();
        Live live = live(ctx);
        ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val("role"), DSL.val(DmlUtilsInstaller.OWNER_ROLE),
            DSL.val(true))).fetchOne();
        return live;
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
