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
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Function;
import java.util.function.UnaryOperator;

/**
 * nexus-6np86: the storage figures behind {@code GET /v1/admin/storage}, so disk headroom is readable from the engine
 * itself and not from a cloud dashboard. Four parts, each reported on its own so that the part a deployment cannot
 * give never costs the others:
 *
 * <ul>
 *   <li><b>databases</b>: {@code pg_database_size} of every database the engine's role may connect to (template
 *       databases and a database the role cannot connect to are left out: the size function refuses them);</li>
 *   <li><b>relations</b>: the {@value #RELATION_LIMIT} largest ordinary tables and materialized views of the product
 *       schemas {@code nexus} and {@code t1}, each with {@code pg_relation_size} (the heap's main fork),
 *       {@code pg_indexes_size} and {@code pg_total_relation_size} (heap, TOAST, free-space and visibility maps and
 *       indexes, so total is at least table plus index and the rest is TOAST and the maps). A partitioned table holds
 *       no storage; its partitions are the rows;</li>
 *   <li><b>wal</b>: the sum of {@code pg_ls_waldir()}. That function and {@code SHOW data_directory} need
 *       {@code pg_monitor}; {@code nexus_svc} holds it as a NOINHERIT member, so the read switches to it for its own
 *       transaction ({@code set_config('role', 'pg_monitor', true)}, the supported path of grants-004's decision of
 *       record) and the switch ends with the transaction, so it never reaches the pool. A role that is not a member
 *       reads WAL as unavailable, with the reason, never as an error;</li>
 *   <li><b>free space</b>: {@link java.nio.file.FileStore} of {@code SHOW data_directory}, exact, when that path is
 *       visible to the engine process (the engine on the database host: a local install, and the production host).
 *       When it is not, free space is unavailable with the reason. There is no estimate and no cloud API here (Sam's
 *       scope ruling): an unavailable figure is not a guess. {@code pg_wal} may be a symlink to another volume; the
 *       figure is the data directory's filesystem.</li>
 * </ul>
 *
 * <p>Relation sizes open each relation with an ACCESS SHARE lock, so a non-concurrent REINDEX (ACCESS EXCLUSIVE) makes
 * the read wait: the relations read runs under a short {@code lock_timeout} and a statement bound, and a wait that runs
 * out reports relations as unavailable, because disk is tightest exactly while an index rebuild holds its peak.
 */
public final class StorageReport {

    private static final Logger log = LoggerFactory.getLogger(StorageReport.class);

    /** How many relations the report lists. */
    public static final int RELATION_LIMIT = 20;
    /** The schemas whose relations are listed: the engine's own. */
    public static final List<String> SCHEMAS = List.of("nexus", "t1");
    /** The built-in role that grants {@code pg_ls_waldir()} and {@code data_directory}. */
    static final String MONITOR_ROLE = "pg_monitor";

    /** The statement bound of the relations read and of the privileged reads (milliseconds). */
    static final String STATEMENT_BOUND_MS = "15000";
    /** How long the relations read waits for a lock (milliseconds). */
    static final String LOCK_BOUND_MS = "2000";

    private static final String PERMISSION_DENIED = "42501";
    private static final String LOCK_NOT_AVAILABLE = "55P03";
    private static final String QUERY_CANCELED = "57014";

    /** A database and its size; {@code current} marks the one the engine is connected to. */
    public record Database(String name, long sizeBytes, boolean current) {}

    /** One relation's sizes in bytes: {@code tableBytes} the heap's main fork, {@code indexBytes} all its indexes, {@code totalBytes} everything. */
    public record Relation(String schema, String name, String kind, long tableBytes, long indexBytes, long totalBytes) {}

    /** The largest relations, or {@code available=false} with the reason the read could not be made. */
    public record Relations(boolean available, String reason, List<Relation> rows) {}

    /** The WAL directory: {@code bytes} and {@code segments} when available, else the reason. */
    public record Wal(boolean available, String reason, Long bytes, Integer segments) {}

    /** The data directory's filesystem, exact: {@code path}, {@code totalBytes}, {@code usableBytes} (to this process), {@code freeBytes}; else the reason. {@code path} is the data directory when known. */
    public record FreeSpace(boolean available, String reason, String path, Long totalBytes, Long usableBytes, Long freeBytes) {}

    /** The whole report. */
    public record Snapshot(List<Database> databases, Relations relations, Wal wal, FreeSpace freeSpace) {}

    private final TenantScope scope;
    private final UnaryOperator<String> dataDirectoryView;

    public StorageReport(TenantScope scope) {
        this(scope, UnaryOperator.identity());
    }

    /**
     * @param dataDirectoryView maps the path {@code SHOW data_directory} answers to the path this process reads: the
     *                          identity in production. A test seam, for a database whose data directory lives in a
     *                          container (the engine cannot see it) or a directory the test makes visible.
     */
    public StorageReport(TenantScope scope, UnaryOperator<String> dataDirectoryView) {
        this.scope = scope;
        this.dataDirectoryView = dataDirectoryView;
    }

    /**
     * Reads the four parts. The session is the caller's tenant only because every connection of the engine is scoped; no
     * tenant data is read. A database failure that carries no SQLSTATE (a pool that is exhausted) propagates, so the
     * route can answer it as retryable.
     */
    public Snapshot read(String tenant) {
        List<Database> databases = databases(tenant);
        Relations relations = relations(tenant);
        Wal wal = wal(tenant);
        FreeSpace freeSpace = freeSpace(tenant);
        return new Snapshot(databases, relations, wal, freeSpace);
    }

    // ── databases ────────────────────────────────────────────────────────────

    private List<Database> databases(String tenant) {
        return scope.withTenant(tenant, ctx -> {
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

    private Relations relations(String tenant) {
        try {
            return scope.withTenant(tenant,
                g -> g.set("statement_timeout", STATEMENT_BOUND_MS).set("lock_timeout", LOCK_BOUND_MS),
                ctx -> {
                    Field<Object> oid = DSL.field(DSL.name("c", "oid"));
                    Field<String> schema = DSL.field(DSL.name("ns", "nspname"), SQLDataType.VARCHAR);
                    Field<String> name = DSL.field(DSL.name("c", "relname"), SQLDataType.VARCHAR);
                    Field<String> kind = DSL.field(DSL.name("c", "relkind")).cast(SQLDataType.VARCHAR);
                    Field<Long> heap = DSL.function(DSL.name("pg_catalog", "pg_relation_size"), SQLDataType.BIGINT, oid);
                    Field<Long> indexes = DSL.function(DSL.name("pg_catalog", "pg_indexes_size"), SQLDataType.BIGINT, oid);
                    Field<Long> total = DSL.function(DSL.name("pg_catalog", "pg_total_relation_size"), SQLDataType.BIGINT, oid);
                    var rows = new ArrayList<Relation>();
                    for (var r : ctx.select(schema, name, kind, heap, indexes, total)
                            .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("ns"))
                            .on(DSL.field(DSL.name("ns", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                            .where(schema.in(SCHEMAS))
                            .and(kind.in("r", "m"))
                            .orderBy(total.desc(), name)
                            .limit(RELATION_LIMIT)
                            .fetch()) {
                        if (r.value6() == null) {
                            continue;   // the relation went away between the catalog read and the size
                        }
                        rows.add(new Relation(r.value1(), r.value2(), r.value3(),
                            nz(r.value4()), nz(r.value5()), r.value6()));
                    }
                    return new Relations(true, null, List.copyOf(rows));
                });
        } catch (DataAccessException e) {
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
            throw e;
        }
    }

    // ── wal ──────────────────────────────────────────────────────────────────

    private Wal wal(String tenant) {
        try {
            long[] total = asMonitor(tenant, ctx -> {
                // pg_ls_waldir() is a set-returning function over (name, size, modification). jOOQ has no typed table form
                // for a built-in function, so each row is read as its record text, "(name,size,\"modification\")": the
                // name is hex and the size a digit string, so the first two commas delimit them.
                Field<String> row = DSL.function(DSL.name("pg_catalog", "pg_ls_waldir"), Object.class)
                    .cast(SQLDataType.VARCHAR);
                long bytes = 0;
                long segments = 0;
                for (var r : ctx.select(row).fetch()) {
                    bytes += walSize(r.value1());
                    segments++;
                }
                return new long[] {bytes, segments};
            });
            return new Wal(true, null, total[0], (int) total[1]);
        } catch (DataAccessException e) {
            return new Wal(false, unavailableReason(e, "WAL size (pg_ls_waldir)"), null, null);
        }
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
        return Long.parseLong(parts[1].trim());
    }

    // ── free space ───────────────────────────────────────────────────────────

    private FreeSpace freeSpace(String tenant) {
        String dataDirectory;
        try {
            dataDirectory = asMonitor(tenant, ctx ->
                ctx.fetchValue(DSL.function(DSL.name("pg_catalog", "current_setting"), String.class, DSL.val("data_directory"))));
        } catch (DataAccessException e) {
            return new FreeSpace(false, unavailableReason(e, "the data directory path (SHOW data_directory)"), null, null, null, null);
        }
        return freeSpaceOf(dataDirectory, dataDirectoryView);
    }

    /**
     * The filesystem figures of {@code dataDirectory} as this process sees them, or the reason it cannot. Exact: the
     * numbers are the {@link java.nio.file.FileStore}'s own. A path that does not exist here is the engine not being on
     * the database host (or in another mount namespace); a path that exists but is another host's is not detectable
     * from here, and the figures would then be that filesystem's.
     */
    static FreeSpace freeSpaceOf(String dataDirectory, UnaryOperator<String> view) {
        if (dataDirectory == null || dataDirectory.isBlank()) {
            return new FreeSpace(false, "the database reports no data directory", null, null, null, null);
        }
        Path path = Path.of(view.apply(dataDirectory));
        try {
            if (!Files.exists(path)) {
                return new FreeSpace(false, "the data directory " + dataDirectory + " is not visible to the engine process"
                    + " (the engine is not on the database host, or runs in another mount namespace)",
                    dataDirectory, null, null, null);
            }
            var store = Files.getFileStore(path);
            return new FreeSpace(true, null, dataDirectory, store.getTotalSpace(), store.getUsableSpace(),
                store.getUnallocatedSpace());
        } catch (IOException | SecurityException e) {
            return new FreeSpace(false, "the filesystem of " + dataDirectory + " could not be read: " + e.getClass().getSimpleName(),
                dataDirectory, null, null, null);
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
