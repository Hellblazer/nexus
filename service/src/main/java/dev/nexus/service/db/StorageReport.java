// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.file.FileStore;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.AccessDeniedException;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Function;
import java.util.function.LongSupplier;

/**
 * nexus-6np86: the storage figures behind {@code GET /v1/admin/storage}, so disk headroom is readable from the engine
 * itself and not from a cloud dashboard. Four parts, each reported on its own so that the part a deployment cannot
 * give never costs the others:
 *
 * <ul>
 *   <li><b>databases</b>: {@code pg_database_size} of every database the engine's role may connect to (template
 *       databases and a database the role cannot connect to are left out: the size function refuses them). Read under
 *       the same bounds as the relations; a read that fails (a database dropped mid-read twice running, a lock or
 *       statement bound) is an empty list with a reason, never an error;</li>
 *   <li><b>relations</b>: the {@value #RELATION_LIMIT} largest ordinary tables and materialized views of the product
 *       schemas {@code nexus} and {@code t1}, each with {@code pg_relation_size} (the heap's main fork),
 *       {@code pg_indexes_size} and {@code pg_total_relation_size} (heap, TOAST, free-space and visibility maps and
 *       indexes, so total is at least table plus index and the rest is TOAST and the maps). A partitioned table holds
 *       no storage; its partitions are the rows. Every such relation is listed from the catalog (no lock), and the sizes
 *       are read {@value #BATCH_SIZE} relations to a transaction, so the locks one read holds at once stay bounded
 *       however many leaf partitions a large store has (one statement over all of them could exhaust the lock table).
 *       The catalog's page counts are not used to pre-select: {@code relpages} is 0 until a VACUUM or ANALYZE, so a
 *       freshly loaded table would be invisible to them. The whole read has a {@value #TOTAL_BOUND_MS} ms budget;
 *       past it the part is unavailable;</li>
 *   <li><b>wal</b>: the sum of {@code pg_ls_waldir()}. That function needs {@code pg_monitor}; {@code nexus_svc} holds
 *       it as a NOINHERIT member, so the read switches to it for its own transaction
 *       ({@code set_config('role', 'pg_monitor', true)}, the supported path of grants-004's decision of record) and the
 *       switch ends with the transaction, so it never reaches the pool. A role that is not a member reads WAL as
 *       unavailable, with the reason, never as an error; so does output that cannot be parsed;</li>
 *   <li><b>free space</b>: the {@link java.nio.file.FileStore} of the directory {@value LocalDiskPreflight#DATA_DIR_ENV}
 *       names, exact, by {@link LocalDiskPreflight}'s contract: the engine reads free space only from a data directory
 *       it is explicitly told about, because the database may be managed, remote, or in another container, and
 *       guessing locality from a path that happens to exist (what {@code SHOW data_directory} would give) is the
 *       alternative that contract rejected. Unset, or naming nothing the engine can see, is unavailable with the reason.
 *       When {@code <dir>/pg_wal} lives on another filesystem (a symlink to a WAL volume) that filesystem is reported
 *       too, as {@link FreeSpace#walVolume()}. There is no estimate and no cloud API here (Sam's scope ruling).</li>
 * </ul>
 *
 * <p>Relation sizes open each relation with an ACCESS SHARE lock, so a non-concurrent REINDEX (ACCESS EXCLUSIVE) makes
 * the read wait: the relations read runs under a short {@code lock_timeout} and a statement bound, and a wait that runs
 * out (55P03), a statement that runs long (57014) or a lock table that is full (53200) reports relations as
 * unavailable, because disk is tightest exactly while an index rebuild holds its peak.
 */
public final class StorageReport {

    private static final Logger log = LoggerFactory.getLogger(StorageReport.class);

    /** How many relations the report lists. */
    public static final int RELATION_LIMIT = 20;
    /** How many relations one sizing transaction opens: its locks (a relation, its indexes and its TOAST table each) are released at its commit. */
    public static final int BATCH_SIZE = 25;
    /**
     * The relations read's whole budget across its batches (milliseconds), catalog list included. A batch starts only
     * when its own {@link #STATEMENT_BOUND} still fits in what is left, so the relations part never runs past this.
     * The route's worst case is the databases read (two attempts, for the 3D000 race) at {@code 2 x STATEMENT_BOUND},
     * this budget, and the WAL read at one {@code STATEMENT_BOUND}: 6 + 9 + 3 = 18 s, under the client's 30 s read
     * timeout ({@code HttpTokenStore}), which loses the whole body (free space included) when it expires.
     */
    public static final long TOTAL_BOUND_MS = 9_000L;
    /** The schemas whose relations are listed: the engine's own. */
    public static final List<String> SCHEMAS = List.of("nexus", "t1");
    /** The built-in role that grants {@code pg_ls_waldir()} and {@code data_directory}. */
    static final String MONITOR_ROLE = "pg_monitor";

    /** The statement bound of every read here (milliseconds): a statement over it is "not now", never a long wait. */
    public static final long STATEMENT_BOUND = 3_000L;
    /** {@link #STATEMENT_BOUND} as the {@code statement_timeout} setting's value. */
    static final String STATEMENT_BOUND_MS = Long.toString(STATEMENT_BOUND);
    /** How long the relations read waits for a lock (milliseconds). */
    static final String LOCK_BOUND_MS = "2000";

    private static final String PERMISSION_DENIED = "42501";
    private static final String LOCK_NOT_AVAILABLE = "55P03";
    private static final String QUERY_CANCELED = "57014";
    private static final String OUT_OF_SHARED_MEMORY = "53200";
    private static final String UNDEFINED_DATABASE = "3D000";

    /** A database and its size; {@code current} marks the one the engine is connected to. */
    public record Database(String name, long sizeBytes, boolean current) {}

    /** One relation's sizes in bytes: {@code tableBytes} the heap's main fork, {@code indexBytes} all its indexes, {@code totalBytes} everything. */
    public record Relation(String schema, String name, String kind, long tableBytes, long indexBytes, long totalBytes) {}

    /** The largest relations, or {@code available=false} with the reason the read could not be made. */
    public record Relations(boolean available, String reason, List<Relation> rows) {}

    /** The WAL directory: {@code bytes} and {@code segments} when available, else the reason. */
    public record Wal(boolean available, String reason, Long bytes, Integer segments) {}

    /** One filesystem's exact figures in bytes. */
    public record Volume(String path, long totalBytes, long usableBytes, long freeBytes) {}

    /**
     * The data directory's filesystem, exact: {@code path}, {@code totalBytes}, {@code usableBytes} (to this process),
     * {@code freeBytes}; else the reason. {@code path} is the directory {@value LocalDiskPreflight#DATA_DIR_ENV} names,
     * when it is set. {@code walVolume} is the filesystem of {@code <path>/pg_wal} when that is a different one, else null.
     * {@code walVolumeReason} is non-null when {@code <path>/pg_wal} cannot be reported as a volume of its own because it is
     * absent, not a directory, not searchable by the engine's user (the cloud's private PGDATA) or its filesystem could not
     * be read: the data directory's own figures stand, and only the WAL volume is unavailable. Null with a null
     * {@code walVolume} means {@code pg_wal} is on the data directory's own filesystem.
     */
    public record FreeSpace(boolean available, String reason, String path, Long totalBytes, Long usableBytes, Long freeBytes,
                            Volume walVolume, String walVolumeReason) {}

    /** The whole report; {@code databasesReason} is non-null only when {@code databases} could not be read. */
    public record Snapshot(List<Database> databases, String databasesReason, Relations relations, Wal wal, FreeSpace freeSpace) {}

    /** A filesystem lookup that may fail with an I/O error: {@link Files#getFileStore} in production. */
    @FunctionalInterface
    interface StoreLookup {
        FileStore of(Path path) throws IOException;
    }

    private final TenantScope scope;
    private final Function<String, String> env;
    private final LongSupplier nanoClock;

    /** Production: the engine's own environment. */
    public StorageReport(TenantScope scope) {
        this(scope, System::getenv);
    }

    /**
     * @param env where {@value LocalDiskPreflight#DATA_DIR_ENV} is read from: {@code System::getenv} in production. A
     *            seam so a test points the report at a directory it owns, or leaves it unset, without touching the
     *            process environment.
     */
    public StorageReport(TenantScope scope, Function<String, String> env) {
        this(scope, env, System::nanoTime);
    }

    /** @param nanoClock the clock the relations read's {@value #TOTAL_BOUND_MS} ms budget is measured on: {@code System::nanoTime}; a test's fake moves it. */
    public StorageReport(TenantScope scope, Function<String, String> env, LongSupplier nanoClock) {
        this.scope = scope;
        this.env = env;
        this.nanoClock = nanoClock;
    }

    /**
     * Reads the four parts. The session is the caller's tenant only because every connection of the engine is scoped; no
     * tenant data is read. A database failure that carries no SQLSTATE (a pool that is exhausted) propagates, so the
     * route can answer it as retryable.
     */
    public Snapshot read(String tenant) {
        String[] databasesReason = new String[1];
        List<Database> databases = databases(tenant, databasesReason);
        Relations relations = relations(tenant);
        Wal wal = wal(tenant);
        FreeSpace freeSpace = freeSpaceOf(env.apply(LocalDiskPreflight.DATA_DIR_ENV), Files::getFileStore);
        return new Snapshot(databases, databasesReason[0], relations, wal, freeSpace);
    }

    // ── databases ────────────────────────────────────────────────────────────

    /** Reads the database sizes; {@code reasonOut[0]} is set, and the list is empty, when the read could not be made. */
    private List<Database> databases(String tenant, String[] reasonOut) {
        DataAccessException last = null;
        // A database dropped between the catalog scan and its size read makes pg_database_size fail (3D000): the next
        // statement no longer lists it, so one retry settles that race. Each attempt is under the statement bound.
        for (int attempt = 0; attempt < 2; attempt++) {
            try {
                return readDatabases(tenant);
            } catch (DataAccessException e) {
                if (!UNDEFINED_DATABASE.equals(sqlState(e))) {
                    reasonOut[0] = databasesUnreadable(e);
                    return List.of();
                }
                last = e;
            }
        }
        reasonOut[0] = databasesUnreadable(last);
        return List.of();
    }

    /** Why the database sizes are unavailable, from the SQLSTATE; an error with no SQLSTATE propagates. */
    static String databasesUnreadable(DataAccessException e) {
        String state = sqlState(e);
        if (state == null) {
            throw e;
        }
        log.warn("event=admin_storage_databases_unread sqlstate={}", state);
        return switch (state) {
            case LOCK_NOT_AVAILABLE -> "a lock outlasted the " + LOCK_BOUND_MS + " ms bound, so database sizes could not be read now";
            case QUERY_CANCELED -> "the database size read outlasted its " + STATEMENT_BOUND_MS + " ms bound";
            case UNDEFINED_DATABASE -> "a database was dropped while its size was read, twice running";
            default -> "database sizes could not be read (SQLSTATE " + state + "); see the engine log";
        };
    }

    private List<Database> readDatabases(String tenant) {
        return scope.withTenant(tenant,
            g -> g.set("statement_timeout", STATEMENT_BOUND_MS).set("lock_timeout", LOCK_BOUND_MS),
            ctx -> {
                String current = ctx.fetchValue(DSL.function(DSL.name("pg_catalog", "current_database"), String.class));
                Field<Object> oid = DSL.field(DSL.name("d", "oid"));
                Field<String> name = DSL.field(DSL.name("d", "datname"), SQLDataType.VARCHAR);
                Field<Long> size = DSL.function(DSL.name("pg_catalog", "pg_database_size"), SQLDataType.BIGINT, oid);
                Field<Boolean> mayConnect = DSL.function(DSL.name("pg_catalog", "has_database_privilege"),
                    SQLDataType.BOOLEAN, oid, DSL.inline("CONNECT"));
                var out = new ArrayList<Database>();
                for (var row : ctx.select(name, size)
                        .from(DSL.table(DSL.name("pg_catalog", "pg_database")).as("d"))
                        .where(DSL.field(DSL.name("d", "datallowconn"), SQLDataType.BOOLEAN).isTrue())
                        .and(DSL.field(DSL.name("d", "datistemplate"), SQLDataType.BOOLEAN).isFalse())
                        .and(DSL.condition(mayConnect))
                        .orderBy(size.desc(), name)
                        .fetch()) {
                    out.add(new Database(row.value1(), row.value2() == null ? 0L : row.value2(), row.value1().equals(current)));
                }
                return List.copyOf(out);
            });
    }

    // ── relations ────────────────────────────────────────────────────────────

    /** A relation the catalog lists, before its size is read. */
    private record Listed(long oid, String schema, String name, String kind) {}

    private Relations relations(String tenant) {
        long deadline = nanoClock.getAsLong() + TOTAL_BOUND_MS * 1_000_000L;
        try {
            // Step 1, catalog only (no relation lock): every ordinary table and materialized view of the product schemas.
            List<Listed> listed = scope.withTenant(tenant,
                g -> g.set("statement_timeout", STATEMENT_BOUND_MS).set("lock_timeout", LOCK_BOUND_MS),
                ctx -> {
                    Field<String> schemaName = DSL.field(DSL.name("ns", "nspname"), SQLDataType.VARCHAR);
                    Field<String> relKind = DSL.field(DSL.name("c", "relkind")).cast(SQLDataType.VARCHAR);
                    Field<Long> oid = DSL.field(DSL.name("c", "oid")).cast(SQLDataType.BIGINT);
                    Field<String> name = DSL.field(DSL.name("c", "relname"), SQLDataType.VARCHAR);
                    var out = new ArrayList<Listed>();
                    for (var r : ctx.select(oid, schemaName, name, relKind)
                            .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("ns"))
                            .on(DSL.field(DSL.name("ns", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                            .where(schemaName.in(SCHEMAS))
                            .and(relKind.in("r", "m"))
                            .fetch()) {
                        out.add(new Listed(r.value1(), r.value2(), r.value3(), r.value4()));
                    }
                    return out;
                });

            // Step 2: the exact sizes, a batch to a transaction. A batch starts only if its own statement bound still fits
            // in the budget, so the part ends within the budget; a read that cannot finish in time is "not now", never
            // a partial list.
            var rows = new ArrayList<Relation>();
            for (int from = 0; from < listed.size(); from += BATCH_SIZE) {
                if (nanoClock.getAsLong() + STATEMENT_BOUND * 1_000_000L > deadline) {
                    log.warn("event=admin_storage_relations_unread reason=budget bound_ms={} sized={} of={}",
                        TOTAL_BOUND_MS, from, listed.size());
                    return new Relations(false, "sizing " + listed.size() + " relations outlasted the " + TOTAL_BOUND_MS
                        + " ms budget (" + from + " done), so relation sizes could not be read now", List.of());
                }
                rows.addAll(sizeBatch(tenant, listed.subList(from, Math.min(listed.size(), from + BATCH_SIZE))));
            }
            rows.sort(Comparator.comparingLong(Relation::totalBytes).reversed().thenComparing(Relation::name));
            return new Relations(true, null, List.copyOf(rows.subList(0, Math.min(RELATION_LIMIT, rows.size()))));
        } catch (DataAccessException e) {
            return unreadableRelations(e);
        }
    }

    /** The sizes of one batch, in one transaction under the lock and statement bounds. */
    private List<Relation> sizeBatch(String tenant, List<Listed> batch) {
        Map<Long, Listed> byOid = new HashMap<>();
        for (Listed l : batch) {
            byOid.put(l.oid(), l);
        }
        return scope.withTenant(tenant,
            g -> g.set("statement_timeout", STATEMENT_BOUND_MS).set("lock_timeout", LOCK_BOUND_MS),
            ctx -> {
                Field<Object> rawOid = DSL.field(DSL.name("c", "oid"));
                Field<Long> oid = rawOid.cast(SQLDataType.BIGINT);
                Field<Long> heap = DSL.function(DSL.name("pg_catalog", "pg_relation_size"), SQLDataType.BIGINT, rawOid);
                Field<Long> indexes = DSL.function(DSL.name("pg_catalog", "pg_indexes_size"), SQLDataType.BIGINT, rawOid);
                Field<Long> total = DSL.function(DSL.name("pg_catalog", "pg_total_relation_size"), SQLDataType.BIGINT, rawOid);
                var rows = new ArrayList<Relation>();
                for (var r : ctx.select(oid, heap, indexes, total)
                        .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                        .where(oid.in(byOid.keySet()))
                        .fetch()) {
                    if (r.value4() == null) {
                        continue;   // the relation went away between the catalog read and the size
                    }
                    Listed l = byOid.get(r.value1());
                    rows.add(new Relation(l.schema(), l.name(), l.kind(), nz(r.value2()), nz(r.value3()), r.value4()));
                }
                return rows;
            });
    }

    /** The relations part for a read that failed with a SQLSTATE that means "not now"; any other failure propagates. */
    static Relations unreadableRelations(DataAccessException e) {
        String state = sqlState(e);
        if (LOCK_NOT_AVAILABLE.equals(state)) {
            log.warn("event=admin_storage_relations_unread reason=lock_wait bound_ms={}", LOCK_BOUND_MS);
            return new Relations(false, "a lock held on a relation (a REINDEX or DDL) outlasted the "
                + LOCK_BOUND_MS + " ms bound, so relation sizes could not be read now", List.of());
        }
        if (QUERY_CANCELED.equals(state)) {
            log.warn("event=admin_storage_relations_unread reason=statement_timeout bound_ms={}", STATEMENT_BOUND_MS);
            return new Relations(false, "the relation size read outlasted its " + STATEMENT_BOUND_MS + " ms bound", List.of());
        }
        if (OUT_OF_SHARED_MEMORY.equals(state)) {
            log.warn("event=admin_storage_relations_unread reason=lock_table_full");
            return new Relations(false, "the database's lock table is full (out of shared memory, SQLSTATE 53200), "
                + "so relation sizes could not be read now; raise max_locks_per_transaction", List.of());
        }
        throw e;
    }

    // ── wal ──────────────────────────────────────────────────────────────────

    private Wal wal(String tenant) {
        List<String> records;
        try {
            records = asMonitor(tenant, ctx -> {
                // pg_ls_waldir() is a set-returning function over (name, size, modification). jOOQ has no typed table form
                // for a built-in function, so each row is read as its record text, "(name,size,\"modification\")"; the
                // text is parsed after the transaction, so a row that does not parse is a part that is unavailable, not
                // an error that escapes the read.
                Field<String> row = DSL.function(DSL.name("pg_catalog", "pg_ls_waldir"), Object.class)
                    .cast(SQLDataType.VARCHAR);
                var out = new ArrayList<String>();
                for (var r : ctx.select(row).fetch()) {
                    out.add(r.value1());
                }
                return out;
            });
        } catch (DataAccessException e) {
            return new Wal(false, unavailableReason(e, "WAL size (pg_ls_waldir)"), null, null);
        }
        return walOf(records);
    }

    /** The WAL directory's size from the {@code pg_ls_waldir()} record texts; a row that does not parse is unavailable, with the reason. */
    static Wal walOf(List<String> records) {
        long bytes = 0;
        try {
            for (String record : records) {
                bytes += walSize(record);
            }
        } catch (IllegalStateException e) {
            log.warn("event=admin_storage_wal_unparsed error={}", e.getMessage());
            return new Wal(false, "the WAL size could not be read: " + e.getMessage(), null, null);
        }
        return new Wal(true, null, bytes, records.size());
    }

    /** The size field of one {@code pg_ls_waldir()} record's text; package-visible for the unit test. */
    static long walSize(String record) {
        if (record == null || !record.startsWith("(") || !record.endsWith(")")) {
            throw new IllegalStateException("pg_ls_waldir() row is not a record: " + record);
        }
        String[] parts = record.substring(1, record.length() - 1).split(",", 3);
        if (parts.length < 3) {
            throw new IllegalStateException("pg_ls_waldir() row has fewer than three fields: " + record);
        }
        try {
            return Long.parseLong(parts[1].trim());
        } catch (NumberFormatException e) {
            throw new IllegalStateException("pg_ls_waldir() row has a size that is not a number: " + record, e);
        }
    }

    // ── free space ───────────────────────────────────────────────────────────

    /**
     * The filesystem figures of the directory {@code dataDir} (the value of {@value LocalDiskPreflight#DATA_DIR_ENV}) names,
     * or the reason it cannot. Exact: the numbers are the {@link java.nio.file.FileStore}'s own, resolved by
     * {@link LocalDiskPreflight#resolveDataDir}, the contract the disk preflight reads the same variable by. When
     * {@code <dir>/pg_wal} is a directory on another filesystem, that filesystem is the {@code walVolume}.
     */
    static FreeSpace freeSpaceOf(String dataDir, StoreLookup stores) {
        LocalDiskPreflight.DataDir dir = LocalDiskPreflight.resolveDataDir(dataDir);
        String env = LocalDiskPreflight.DATA_DIR_ENV;
        if (!dir.resolved()) {
            return switch (dir.problem()) {
                case UNSET -> new FreeSpace(false, env + " is unset: the engine is not told where Postgres's data directory "
                    + "is, so it does not read the disk (a managed or remote database, or an engine in a container). To read "
                    + "free space, set " + env + " to the data directory's path as the engine sees it; an engine in a container "
                    + "also needs that directory bind-mounted, read-only is enough",
                    null, null, null, null, null, null);
                case NOT_A_DIRECTORY -> new FreeSpace(false, env + " names " + dir.detail() + ", which the engine process "
                    + "cannot see as a directory (an engine in a container needs the data directory bind-mounted, "
                    + "read-only is enough)", dir.detail(), null, null, null, null, null);
                case UNREADABLE -> new FreeSpace(false, "the filesystem of " + dir.path() + " (" + env + ") could not be read: "
                    + dir.detail(), dir.path().toString(), null, null, null, null, null);
            };
        }
        String path = dir.path().toString();
        try {
            FileStore store = dir.store();
            long total = store.getTotalSpace();
            long usable = store.getUsableSpace();
            long free = store.getUnallocatedSpace();
            // The WAL volume is read on its own: a failure here is that part unavailable, never the data directory's figure.
            Volume wal = null;
            String walReason = null;
            Path walDir = dir.path().resolve("pg_wal");
            try {
                // readAttributes, not isDirectory: isDirectory answers false for "absent", "not a directory" and "cannot
                // look inside the data directory" alike. The cloud is the last case (PGDATA is 0700, owned by postgres, the
                // engine runs as another uid), and it must say so instead of dropping the WAL volume without a word.
                String why = null;
                try {
                    if (!Files.readAttributes(walDir, BasicFileAttributes.class).isDirectory()) {
                        why = walDir + " is not a directory";
                    }
                } catch (NoSuchFileException e) {
                    why = walDir + " does not exist";
                } catch (AccessDeniedException e) {
                    why = walDir + " cannot be searched: permission denied (the engine process may not look inside pg_wal or a "
                        + "directory on the way to it, as when the data directory is private to the postgres user)";
                }
                if (why != null) {
                    walReason = why;
                } else {
                    FileStore walStore = stores.of(walDir);
                    if (!walStore.equals(store)) {
                        wal = new Volume(walDir.toString(), walStore.getTotalSpace(), walStore.getUsableSpace(),
                            walStore.getUnallocatedSpace());
                    }
                }
            } catch (IOException | SecurityException e) {
                log.info("event=admin_storage_wal_volume_unread path={} error={}", walDir, e.getClass().getSimpleName());
                wal = null;
                walReason = "the filesystem of " + walDir + " could not be read: " + e.getClass().getSimpleName();
            }
            return new FreeSpace(true, null, path, total, usable, free, wal, walReason);
        } catch (IOException | SecurityException e) {
            return new FreeSpace(false, "the filesystem of " + path + " (" + env + ") could not be read: "
                + e.getClass().getSimpleName(), path, null, null, null, null, null);
        }
    }

    // ── the pg_monitor switch ────────────────────────────────────────────────

    /**
     * Runs {@code work} in a transaction that holds {@link #MONITOR_ROLE}: {@code set_config('role', ..., true)} is
     * {@code SET LOCAL ROLE}, so the role ends with the transaction (commit or rollback) and cannot reach the next
     * borrower of the pooled connection. Refused (42501) for a role that is not a member of {@code pg_monitor}.
     */
    private <T> T asMonitor(String tenant, Function<DSLContext, T> work) {
        return scope.withTenant(tenant, g -> g.set("statement_timeout", STATEMENT_BOUND_MS), ctx -> {
            ctx.select(DSL.function("set_config", SQLDataType.VARCHAR,
                DSL.val("role"), DSL.val(MONITOR_ROLE), DSL.inline(true))).fetch();
            return work.apply(ctx);
        });
    }

    /** Why a privileged read is unavailable, from its SQLSTATE; an error with no SQLSTATE is not a reason, so it propagates. */
    private static String unavailableReason(DataAccessException e, String what) {
        String state = sqlState(e);
        if (state == null) {
            throw e;
        }
        if (PERMISSION_DENIED.equals(state)) {
            log.info("event=admin_storage_privilege_missing what={} sqlstate={}", what, state);
            return what + " needs the pg_monitor role, and the engine's database role cannot take it: GRANT pg_monitor TO "
                + "the engine's role (https://github.com/Hellblazer/nexus/blob/main/docs/configuration.md, grants-004)";
        }
        log.warn("event=admin_storage_unread what={} sqlstate={} error={}", what, state, e.getMessage());
        return what + " could not be read (SQLSTATE " + state + "); see the engine log";
    }

    private static String sqlState(Throwable e) {
        int depth = 0;
        for (Throwable c = e; c != null && depth < 32; c = c.getCause(), depth++) {
            if (c instanceof SQLException sql && sql.getSQLState() != null) {
                return sql.getSQLState();
            }
        }
        return null;
    }

    private static long nz(Long value) {
        return value == null ? 0L : value;
    }
}
