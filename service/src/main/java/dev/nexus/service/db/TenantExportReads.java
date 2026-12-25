// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.TenantExport.Column;
import dev.nexus.service.db.TenantExport.ExportTable;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.postgresql.PGConnection;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.sql.DataSource;
import java.io.IOException;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_MODELS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_PROFILE;

/**
 * The reads of a tenant export session (RDR-248, bead nexus-csayy.2): the header and each page, every one
 * its own short {@code REPEATABLE READ READ ONLY} transaction whose FIRST statement is
 * {@code SET TRANSACTION SNAPSHOT '<id>'} (Postgres refuses it later, and refuses it under READ COMMITTED),
 * followed by the tenant stamp. The tenant is the session owner's and is an argument here, so no request
 * text reaches the stamp. The transaction is rolled back and its connection returned before the caller
 * sends a byte to the client, so a slow client holds no lock and no pool connection.
 *
 * <p>A table read here is the registry's ({@link TenantExport#exportable}): the table and column names in
 * the statement come from the registry and from the live catalog, never from a request, and the key bounds
 * are typed values rendered by jOOQ, never text spliced in. Columns are the table's non-generated ones in
 * attribute order, which is the order of every row of the page.
 */
public final class TenantExportReads {

    private static final Logger log = LoggerFactory.getLogger(TenantExportReads.class);

    /** What Postgres calls a snapshot id: hex words joined by dashes ({@code 00000003-0000001B-1}). */
    private static final Pattern SNAPSHOT_ID = Pattern.compile("[0-9A-Fa-f]+(?:-[0-9A-Fa-f]+)*");

    /** SQLSTATE of {@code SET TRANSACTION SNAPSHOT} naming a snapshot that no longer exists (UndefinedObject). */
    private static final String UNDEFINED_OBJECT = "42704";

    /** SQLSTATE of a lock wait that ran out of {@code lock_timeout}. */
    private static final String LOCK_NOT_AVAILABLE = "55P03";

    /** SQLSTATE of a statement cancelled by {@code statement_timeout} (the page's time budget). */
    private static final String QUERY_CANCELED = "57014";
    private static final String UNDEFINED_COLUMN = "42703";

    /** The snapshot is gone: the session's holding transaction ended (closed, expired or its connection died). */
    public static final class SnapshotGoneException extends RuntimeException {
        public SnapshotGoneException(String snapshotId) {
            super("snapshot " + snapshotId + " no longer exists");
        }

        private SnapshotGoneException(String message, Throwable cause) {
            super(message, cause);
        }

        /**
         * A column the session's snapshot lists was dropped after it opened (RDR-229 P4.1's drop move commits while a session is open): the
         * snapshot still shows the old shape, the statement is planned on the new one and fails 42703. The export cannot finish consistently;
         * the client opens a new session, which reads the new shape.
         */
        static SnapshotGoneException schemaChanged(Throwable cause) {
            return new SnapshotGoneException("the table's columns changed after this export session opened (a column was dropped); open a new session", cause);
        }
    }

    /**
     * A page cannot be read now; retryable. A read could not take a table lock inside its lock bound (the lock clears
     * when its holder ends), or an earlier page read of the same session is still alive after its wall
     * ({@code TenantExportSessions#withPage}, nexus-csayy.9).
     */
    public static final class PageBusyException extends RuntimeException {
        public PageBusyException(Throwable cause) {
            super("export read waited too long for a table lock", cause);
        }

        PageBusyException(String message) {
            super(message);
        }
    }

    /**
     * A read was cancelled at its time budget (SQLSTATE 57014 from the budget's {@code statement_timeout}, or the budget
     * spent before the next statement), or passed the page's wall ({@code TenantExportSessions#withPage}, nexus-csayy.9;
     * {@link #wallMs()} then says so). Not the same as {@link PageBusyException}: a lock wait clears when the other
     * transaction ends, and a statement that ran out of its budget is likely to run out again, so a client repeats it
     * a few times and then reports it, instead of waiting it out.
     */
    public static final class PageOverBudgetException extends RuntimeException {
        private final int wallMs;

        public PageOverBudgetException(Throwable cause) {
            super("export read cancelled at its page time budget", cause);
            this.wallMs = 0;
        }

        PageOverBudgetException(String message) {
            super(message);
            this.wallMs = 0;
        }

        /** The page was cut by the session's wall deadline ({@code wallMs}), not cancelled at the database budget. */
        PageOverBudgetException(String message, int wallMs) {
            super(message);
            this.wallMs = wallMs;
        }

        /** The wall deadline that cut the page, milliseconds; 0 when the database budget cancelled it. */
        public int wallMs() {
            return wallMs;
        }
    }

    /**
     * Set by {@code TenantExportSessions#withPage} on the page's own reader thread: {@link #inSnapshot} runs it right after
     * its pool borrow returns, so the wall can tell a pool that could not answer from a read that ran long. Unset (null) for
     * a read outside a page, the header included.
     */
    static final ThreadLocal<Runnable> BORROW_RETURNED = new ThreadLocal<>();

    /** A table's name, class, key and the columns of its rows, as the header reports them. */
    public record TableHeader(String name, TenantExport.ExportClass exportClass, List<String> primaryKey,
                              List<Column> columns) {
    }

    /** The export header's data part: every exportable table and the embedding models the tenant uses. */
    public record Header(List<TableHeader> tables, List<Map<String, Object>> embeddingModels) {
    }

    /**
     * One page. {@code lastKey} is the cursor of the page's last row, null for an empty page; {@code done} is
     * true when this page ended the table; {@code tableRows} is set on a table's first page only.
     */
    public record Page(byte[] buffer, int length, int rows, String lastKey, boolean done, Long tableRows) {
        /** A copy of the page's bytes ({@code buffer[0, length)}); the route writes the buffer directly. */
        public byte[] body() {
            return java.util.Arrays.copyOf(buffer, length);
        }
    }

    private final DataSource dataSource;
    private final int lockTimeoutMs;
    private final int budgetMs;

    /** Test seam: runs inside the page's transaction after the row count and before the COPY's time bound is set; null in production. */
    java.util.function.Consumer<DSLContext> beforeCopyForTests;
    /** Test seam: wraps the page's COPY sink (a test's sink can fail where the real one cannot); null in production. */
    java.util.function.UnaryOperator<java.io.OutputStream> sinkWrapperForTests;

    /**
     * @param lockTimeoutMs the bound on a read's wait for any table lock
     * @param budgetMs      the bound on one read's database time, all its statements together
     */
    public TenantExportReads(DataSource dataSource, int lockTimeoutMs, int budgetMs) {
        this.dataSource = dataSource;
        this.lockTimeoutMs = lockTimeoutMs;
        this.budgetMs = budgetMs;
    }

    // ── the header ───────────────────────────────────────────────────────────────────────────────

    /** Columns and types of every exportable table, and the tenant's embedding models, in one snapshot. */
    public Header header(String snapshotId, String tenant) {
        return inSnapshot(snapshotId, tenant, txn -> {
            DSLContext ctx = txn.ctx;
            List<TableHeader> tables = new ArrayList<>();
            for (ExportTable t : TenantExport.TABLES) {
                if (!t.exported()) continue;
                List<Column> columns = liveColumns(ctx, t).stream().map(LiveColumn::column).toList();
                ExportTable keyed = TenantExport.keyedFor(t, columns.stream().map(Column::name).toList());
                tables.add(new TableHeader(t.name(), t.exportClass(),
                    keyed.primaryKey().stream().map(Column::name).toList(), columns));
            }
            var models = ctx.select(EMBEDDING_MODELS.fields())
                .from(EMBEDDING_MODELS)
                .where(EMBEDDING_MODELS.EMBEDDING_MODEL.in(
                    ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                        .union(ctx.select(EMBEDDING_PROFILE.EMBEDDING_MODEL).from(EMBEDDING_PROFILE))))
                .orderBy(EMBEDDING_MODELS.EMBEDDING_MODEL)
                .fetch();
            List<Map<String, Object>> rows = new ArrayList<>();
            for (Record r : models) {
                Map<String, Object> row = new LinkedHashMap<>();
                for (Field<?> f : r.fields()) {
                    row.put(f.getName(), r.get(f));
                }
                rows.add(row);
            }
            return new Header(List.copyOf(tables), List.copyOf(rows));
        });
    }

    // ── a page ───────────────────────────────────────────────────────────────────────────────────

    /**
     * The page of {@code table} after the key {@code after} (null for the first page): up to {@code maxRows}
     * rows in primary-key order, cut at {@code targetBytes}. The first page also counts the table's rows in
     * the snapshot.
     */
    public Page page(String snapshotId, String tenant, ExportTable table, List<Object> after, int targetBytes,
                     int maxRows) {
        return pageKeyed(snapshotId, tenant, table, keyed -> after, targetBytes, maxRows);
    }

    /**
     * As {@link #page(String, String, ExportTable, List, int, int)} with the cursor still as text: it is decoded against the key the
     * table has in this snapshot ({@link TenantExport#keyedFor}), because the chunk family's key is by name before the P4.1 drop
     * and by collection id after it. A malformed cursor is a {@link TenantExportKeys.MalformedKeyException}.
     */
    public Page pageAfterText(String snapshotId, String tenant, ExportTable table, String afterText, int targetBytes, int maxRows) {
        return pageKeyed(snapshotId, tenant, table, keyed -> afterText == null ? null
            : TenantExportKeys.binds(keyed.primaryKey(), TenantExportKeys.decode(afterText, keyed.primaryKey())), targetBytes, maxRows);
    }

    private Page pageKeyed(String snapshotId, String tenant, ExportTable declared,
                      java.util.function.Function<ExportTable, List<Object>> afterFor, int targetBytes, int maxRows) {
        List<String> snapshotColumns = new ArrayList<>();   // the table's columns as the session's snapshot has them, once this read has read them
        try {
            return pageIn(snapshotId, tenant, declared, afterFor, targetBytes, maxRows, snapshotColumns);
        } catch (RuntimeException e) {
            // 42703 undefined_column is a closed session ONLY when the table's shape really changed under it (RDR-229 P4.1's drop move commits
            // while a session is open); any other 42703 is a bug in a statement and stays what it was, a 500
            if (!(e instanceof SnapshotGoneException) && hasSqlState(e, UNDEFINED_COLUMN) && columnsLostSinceTheSnapshot(declared, snapshotColumns)) {
                throw SnapshotGoneException.schemaChanged(e);
            }
            throw e;
        }
    }

    private static boolean hasSqlState(Throwable e, String state) {
        for (Throwable c = e; c != null; c = c.getCause()) {
            if (c instanceof SQLException s && state.equals(s.getSQLState())) return true;
        }
        return false;
    }

    /**
     * Whether the table's live columns, read now on a fresh connection (outside every snapshot: a transaction that imported the session's
     * snapshot sees the old catalog), lack one the snapshot's read had. An empty {@code snapshotColumns} (the read never got that far) or a failed
     * catalog read is no evidence of a change.
     */
    private boolean columnsLostSinceTheSnapshot(ExportTable table, List<String> snapshotColumns) {
        if (snapshotColumns.isEmpty()) return false;
        try (Connection fresh = dataSource.getConnection()) {
            List<String> now = liveColumns(DSL.using(fresh, SQLDialect.POSTGRES), table).stream().map(c -> c.column().name()).toList();
            return !now.containsAll(snapshotColumns);
        } catch (SQLException | org.jooq.exception.DataAccessException e) {
            return false;
        }
    }

    private Page pageIn(String snapshotId, String tenant, ExportTable declared,
                      java.util.function.Function<ExportTable, List<Object>> afterFor, int targetBytes, int maxRows,
                      List<String> snapshotColumns) {
        return inSnapshot(snapshotId, tenant, txn -> {
            DSLContext ctx = txn.ctx;
            List<LiveColumn> columns = liveColumns(ctx, declared);
            columns.forEach(c -> snapshotColumns.add(c.column().name()));
            ExportTable table = TenantExport.keyedFor(declared, columns.stream().map(c -> c.column().name()).toList());
            List<Object> after = afterFor.apply(table);
            pinOrderedScan(ctx, table);
            Long tableRows = null;
            if (after == null) {
                rebound(txn);
                tableRows = ctx.select(DSL.count()).from(sourceOf(table)).where(scope(columns, tenant))
                    .fetchOne(0, Long.class);
            }
            var select = pageSelect(ctx, table, columns, tenant, after, maxRows);
            if (beforeCopyForTests != null) beforeCopyForTests.accept(ctx);
            rebound(txn);
            String copy = copyStatement(ctx, select);
            BinaryCopyPage sink = new BinaryCopyPage(targetBytes, maxRows);
            java.io.OutputStream target = sinkWrapperForTests == null ? sink : sinkWrapperForTests.apply(sink);
            boolean finished = false;
            try {
                copyOut(txn.conn, copy, target);
                finished = true;
            } catch (BinaryCopyPage.PageFull cut) {
                // the byte target: the page ends at its last whole row, and the rest of the COPY is left unread on
                // a connection release() aborts (copyOut's javadoc says why it is never cancelled and drained)
                finished = true;
                txn.discard = true;
            } catch (IOException | SQLException e) {
                RuntimeException limited = timeLimited(e);
                throw limited != null ? limited : new IllegalStateException(
                    "export page copy failed for " + table.name(), e);
            } finally {
                // any other way out (a failed copy, a sink that threw, a cancelled statement) leaves the connection
                // in a protocol state nobody checked: not reusable
                if (!finished) txn.discard = true;
            }
            int[] keyIndexes = table.primaryKey().stream()
                .mapToInt(k -> indexOf(columns, k.name(), table)).toArray();
            BinaryCopyPage.Result result = sink.finish(keyIndexes);
            String lastKey = null;
            if (result.rows() > 0) {
                List<String> parts = new ArrayList<>();
                for (int i = 0; i < keyIndexes.length; i++) {
                    parts.add(TenantExportKeys.render(table.primaryKey().get(i), result.lastKeyFields().get(i)));
                }
                lastKey = TenantExportKeys.encode(parts);
            }
            return new Page(result.buffer(), result.length(), result.rows(), lastKey, result.exhausted(), tableRows);
        });
    }

    /**
     * Keeps the page's ordered read an ordered index scan, for a table whose primary key LEADS with {@code tenant_id}.
     * On analyzed tables the planner costs the keyset's row-value comparison at about one row, and for one row a sort over
     * the leaves' scans is the cheapest plan: Limit -> Sort -> Append -> Index Scan, which reads every remaining row of
     * the tenant before the first goes out, so a page cost time in proportion to the tenant's size, not the page's (gate
     * N1 scale run, nexus-csayy.4: a mid-table page of 100,000 rows, 918 ms with the sort and 233 ms as Merge Append).
     * With the sort off the planner takes the per-leaf index scans under Merge Append, which emit in key order and stop at
     * the LIMIT or when the COPY is cut at the byte target. Such a scan reads only the tenant's rows, so no sort can
     * beat it.
     *
     * <p>A table keyed by {@code id} alone ({@code memory}, {@code plans}, ...) is left to the planner: its key order
     * scan filters on the tenant and reads the whole table's rows between two of the tenant's, so for a small tenant in a
     * large table the planner's other plan (the tenant's index, then a sort of that tenant's few rows) can be far cheaper,
     * and the pin would remove it.
     *
     * <p>{@code enable_sort = off} only adds a cost penalty to sort paths; it forbids nothing, so a table with no index in
     * key order would still sort. It is set transaction-locally ({@code set_config(.., true)}, legal in this read-only
     * transaction as {@code statement_timeout} already is) and the transaction is rolled back before the connection
     * returns to the pool, so nothing leaks to another borrower. Package-private so the plan test pins nothing of its own.
     */
    static void pinOrderedScan(DSLContext ctx, ExportTable table) {
        if (!table.primaryKey().isEmpty() && "tenant_id".equals(table.primaryKey().get(0).name())) {
            PgSession.setLocal(ctx, "enable_sort", "off");
        }
    }

    private static Table<?> sourceOf(ExportTable table) {
        return DSL.table(DSL.name(table.schema(), table.table()));
    }

    /**
     * RLS already restricts every row to the stamped tenant; saying it in the statement as well lets the planner
     * prune a partitioned table to the tenant's leaf when it plans, not only when it runs.
     */
    private static Condition scope(List<LiveColumn> columns, String tenant) {
        if (columns.stream().anyMatch(c -> "tenant_id".equals(c.column().name()))) {
            return DSL.field(DSL.name("tenant_id"), String.class).eq(text(tenant));
        }
        return DSL.trueCondition();
    }

    /**
     * The page's query: the table's non-generated columns, the tenant's rows, strictly after {@code after} (null
     * for a first page) by one row-value comparison over the whole primary key, in primary-key order, at most
     * {@code maxRows}. Package-private so the plan test explains exactly this statement.
     */
    static org.jooq.Select<?> pageSelect(DSLContext ctx, ExportTable table, List<LiveColumn> columns, String tenant,
                                         List<Object> after, int maxRows) {
        List<Field<?>> keyFields = new ArrayList<>();
        for (Column k : table.primaryKey()) {
            keyFields.add(DSL.field(DSL.name(k.name()), TenantExportKeys.dataType(k.type())));
        }
        Condition condition = scope(columns, tenant);
        if (after != null) {
            condition = condition.and(keyAfter(keyFields, after));
        }
        return ctx.select(columns.stream().map(c -> DSL.field(DSL.name(c.column().name()))).toList())
            .from(sourceOf(table))
            .where(condition)
            .orderBy(keyFields)
            .limit(maxRows);
    }

    /**
     * A text value as an expression that renders the same under every {@code standard_conforming_strings}: its UTF-8
     * bytes as hex, decoded by the server. A COPY takes no bind parameters, so a key reaches the statement as
     * inlined text, and a quoted literal means one thing with the setting on (a backslash is a backslash) and
     * another with it off (a backslash escapes): hex digits mean the same in both, so no key text can end the
     * expression, whatever the setting is.
     */
    static Field<String> text(String value) {
        String hex = java.util.HexFormat.of().formatHex(value.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        // convert_from's encoding argument is a name, which carries the C collation, and a comparison would then
        // sort by it instead of by the column's: the explicit collation puts the value back on the database default,
        // the column's (a key compared under another collation than its index's is a wrong page, not an error)
        return DSL.function("convert_from", SQLDataType.VARCHAR,
            DSL.function("decode", SQLDataType.BLOB, DSL.val(hex), DSL.inline("hex")), DSL.inline("UTF8"))
            .collate("default");
    }

    /** The key is greater than {@code after}: one row-value comparison over the whole primary key (gate N1). */
    private static Condition keyAfter(List<Field<?>> keyFields, List<Object> after) {
        return rowGreater(keyFields, after);
    }

    @SuppressWarnings({"unchecked", "rawtypes"})
    private static Condition rowGreater(List<Field<?>> keyFields, List<Object> after) {
        Field[] fields = keyFields.toArray(new Field[0]);
        Field[] values = new Field[fields.length];
        for (int i = 0; i < fields.length; i++) {
            values[i] = after.get(i) instanceof String text ? text(text) : DSL.val(after.get(i), fields[i].getDataType());
        }
        return DSL.row(fields).gt(DSL.row(values));
    }

    /**
     * SANCTIONED RAW (nexus-csayy.2): {@code COPY (query) TO STDOUT (FORMAT binary)} has no jOOQ form. The
     * query inside is a typed jOOQ select rendered with its key bounds inlined (a COPY takes no bind
     * parameters); only the fixed COPY wrapper is text.
     */
    private static String copyStatement(DSLContext ctx, org.jooq.Select<?> query) {
        return "COPY (" + ctx.renderInlined(query) + ") TO STDOUT (FORMAT binary)";
    }

    /**
     * Streams the COPY into {@code sink}; whatever the sink throws ({@link BinaryCopyPage.PageFull} at the byte target)
     * leaves the copy active and unread, and the caller discards the connection, which {@link #release} aborts.
     *
     * <p>Not {@code CopyManager.copyOut(sql, OutputStream)} (nexus-csayy.9): on a sink's IOException that one sends a
     * cancel request on a new connection to the server (up to the driver's {@code cancelSignalTimeout}, 10 s, to connect
     * and 10 s more to read), and the rows the server goes on sending until the cancel lands stay in the stream. Closing
     * the connection then made Hikari's proxy roll it back, and the rollback skips every leftover CopyData message, while
     * {@code evictConnection} closed the same physical connection on Hikari's own close thread. Over TLS a socket closed
     * by another thread reads as end of stream, {@code SSLSocket}'s {@code skip} returns 0, and PgJDBC 42.7.4's
     * {@code PGStream.skip} loops on {@code s += 0} for ever: the page thread spun at full CPU holding the session's
     * page gate (cloud, 2026-11-14; reproduced locally with a TLS server on both the native image and the JVM, with a
     * thread dump of the spin). Plain TCP throws "Socket closed" there instead, which is why loopback runs never saw it.
     */
    private static void copyOut(Connection conn, String copy, java.io.OutputStream sink) throws IOException, SQLException {
        org.postgresql.copy.CopyOut cp = conn.unwrap(PGConnection.class).getCopyAPI().copyOut(copy);
        byte[] buf;
        while ((buf = cp.readFromCopy()) != null) {
            sink.write(buf);
        }
    }

    /**
     * What a failed statement means to the caller: {@link PageBusyException} for a lock wait that ran out of its bound,
     * {@link PageOverBudgetException} for a statement cancelled at the time budget, null for any other failure.
     */
    private static RuntimeException timeLimited(Throwable e) {
        for (Throwable c = e; c != null; c = c.getCause()) {
            if (c instanceof SQLException s) {
                if (QUERY_CANCELED.equals(s.getSQLState())) return new PageOverBudgetException(e);
                if (LOCK_NOT_AVAILABLE.equals(s.getSQLState())) return new PageBusyException(e);
            }
        }
        return null;
    }

    /**
     * Restarts the statement bound at what is left of the read's budget, so the statements of one read share one
     * budget instead of each having its own. Spent: the read is refused as over budget, before it starts another statement.
     */
    private static void rebound(Txn txn) {
        long left = (txn.deadlineNanos - System.nanoTime()) / 1_000_000L;
        if (left < 1) {
            throw new PageOverBudgetException("the export read used its whole time budget before its next statement");
        }
        PgSession.setLocal(txn.ctx, "statement_timeout", Long.toString(left));
    }

    private static int indexOf(List<LiveColumn> columns, String name, ExportTable table) {
        for (int i = 0; i < columns.size(); i++) {
            if (columns.get(i).column().name().equals(name)) return i;
        }
        throw new IllegalStateException(table.name() + " primary-key column " + name + " is not an exported column");
    }

    // ── the live catalog ─────────────────────────────────────────────────────────────────────────

    record LiveColumn(Column column) {
    }

    private static <T> Field<T> f(String alias, String column, Class<T> type) {
        return DSL.field(DSL.name(alias, column), type);
    }

    /** The table's non-generated columns, in attribute order, with their {@code format_type} text. */
    static List<LiveColumn> liveColumns(DSLContext ctx, ExportTable table) {
        Field<String> name = f("a", "attname", String.class);
        Field<String> type = DSL.function("format_type", String.class,
            f("a", "atttypid", Long.class), f("a", "atttypmod", Integer.class));
        Field<String> generated = f("a", "attgenerated", String.class);
        var rows = ctx.select(name, type, generated)
            .from(DSL.table(DSL.name("pg_attribute")).as("a"))
            .join(DSL.table(DSL.name("pg_class")).as("c"))
            .on(f("a", "attrelid", Long.class).eq(f("c", "oid", Long.class)))
            .join(DSL.table(DSL.name("pg_namespace")).as("n"))
            .on(f("c", "relnamespace", Long.class).eq(f("n", "oid", Long.class)))
            .where(f("n", "nspname", String.class).eq(table.schema()))
            .and(f("c", "relname", String.class).eq(table.table()))
            .and(f("a", "attnum", Short.class).gt((short) 0))
            .and(f("a", "attisdropped", Boolean.class).isFalse())
            .orderBy(f("a", "attnum", Short.class))
            .fetch();
        List<LiveColumn> columns = new ArrayList<>();
        for (Record r : rows) {
            String gen = r.get(generated);
            if (gen != null && !gen.isEmpty() && gen.charAt(0) != 0) continue;   // a generated column is recomputed
            columns.add(new LiveColumn(new Column(r.get(name), r.get(type))));
        }
        if (columns.isEmpty()) {
            throw new IllegalStateException("the registry names " + table.name() + " but the database has no such table");
        }
        return columns;
    }

    // ── the snapshot-importing transaction ───────────────────────────────────────────────────────

    /** One snapshot-importing transaction as the read sees it; {@code discard} marks the connection unfit for reuse. */
    private static final class Txn {
        private final Connection conn;
        private final DSLContext ctx;
        private final long deadlineNanos;
        private boolean discard;

        private Txn(Connection conn, DSLContext ctx, long deadlineNanos) {
            this.conn = conn;
            this.ctx = ctx;
            this.deadlineNanos = deadlineNanos;
        }
    }

    private <T> T inSnapshot(String snapshotId, String tenant, java.util.function.Function<Txn, T> work) {
        if (snapshotId == null || !SNAPSHOT_ID.matcher(snapshotId).matches()) {
            throw new IllegalArgumentException("not a snapshot id: " + snapshotId);
        }
        if (tenant == null || tenant.isBlank()) {
            throw new IllegalArgumentException("tenant must not be null or blank");
        }
        Connection conn = null;
        Txn txn = null;
        try {
            var borrowed = LostConnectionRetry.borrow(dataSource, TenantScope.DEFAULT_POOL_SIZE, "export_read",
                c -> {
                    Runnable returned = BORROW_RETURNED.get();
                    if (returned != null) returned.run();
                    c.setAutoCommit(false);
                    c.setTransactionIsolation(Connection.TRANSACTION_REPEATABLE_READ);
                    c.setReadOnly(true);
                    importSnapshot(c, snapshotId);
                    DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
                    PgSession.GucBatch stamp = PgSession.gucBatch(ctx).stamp(TenantScope.DEFAULT_TENANT_GUC, tenant);
                    PgSession.setLockTimeout(stamp, lockTimeoutMs);
                    stamp.set("statement_timeout", Integer.toString(budgetMs));   // the read's time budget; a page's rebound() spends what is left of it, a header statement gets it whole
                    long deadline = System.nanoTime() + budgetMs * 1_000_000L;
                    stamp.apply(c);
                    return new Txn(c, ctx, deadline);
                },
                c -> release(c, Thread.currentThread().isInterrupted()));
            conn = borrowed.connection();
            txn = borrowed.value();
            return work.apply(txn);
        } catch (org.jooq.exception.DataAccessException e) {
            // a statement inside the read (jOOQ wraps the driver's exception): a lock wait that ran out, or a statement
            // cancelled at the time budget
            RuntimeException limited = timeLimited(e);
            if (limited != null) throw limited;
            throw e;
        } catch (SQLException e) {
            RuntimeException limited = timeLimited(e);
            throw limited != null ? limited : new IllegalStateException("export read failed", e);
        } finally {
            // an interrupted reader (the wall's) may have its socket closed under it mid-statement: its stream is in a state
            // nobody checked, whatever the sticky interrupt flag does to the pool's own close
            release(conn, (txn != null && txn.discard) || Thread.currentThread().isInterrupted());
        }
    }

    /**
     * SANCTIONED RAW (nexus-csayy.2): {@code SET TRANSACTION SNAPSHOT} has no jOOQ form and no function form.
     * The id is Postgres's own text, checked against {@link #SNAPSHOT_ID} before it reaches the statement.
     */
    private static void importSnapshot(Connection conn, String snapshotId) throws SQLException {
        try (Statement st = conn.createStatement()) {
            st.execute("SET TRANSACTION SNAPSHOT '" + snapshotId + "'");
        } catch (SQLException e) {
            if (UNDEFINED_OBJECT.equals(e.getSQLState())) {
                throw new SnapshotGoneException(snapshotId);
            }
            throw e;
        }
    }

    /**
     * Ends the read's transaction and returns its connection. A discarded connection (a cut or failed copy: its stream
     * may hold unread rows, or a reply nobody waited for) is ABORTED first: its socket is closed on this thread and
     * nothing reads from it again, so the server's backend ends when its next write fails, the proxy's rollback fails at
     * once on the closed connection, and Hikari's own close of it finds nothing left to do (see
     * {@link #copyOut} for the spin that a rollback on such a stream ran into).
     */
    private void release(Connection conn, boolean discard) {
        if (conn == null) return;
        if (discard) {
            boolean aborted = false;
            boolean alreadyClosed = false;
            try {
                alreadyClosed = conn.isClosed();
            } catch (SQLException | RuntimeException e) {
                log.debug("event=export_read_isclosed_failed error={}", e.toString());
            }
            if (alreadyClosed) {
                // an interrupt closed its socket, or an earlier abort did: nothing left to abort
                log.debug("event=export_read_abort_skipped reason=already_closed");
            } else {
                try {
                    // the driver's network-level abort: no Terminate, no read. Not Connection.abort(Executor): PgJDBC 42.7.4
                    // guards it with SQLPermission.checkGuard, which throws on JDK 24 and later ("checking permissions is
                    // not supported"), so on this engine's JDK it never closes anything
                    conn.unwrap(org.postgresql.core.BaseConnection.class).getQueryExecutor().abort();
                    aborted = true;
                } catch (SQLException | RuntimeException e) {
                    log.warn("event=export_read_abort_failed error={}", e.toString());
                }
            }
            if (dataSource instanceof com.zaxxer.hikari.HikariDataSource pool) {
                pool.evictConnection(conn);   // never handed out again; the pool closes the physical connection itself
            }
            if (aborted || alreadyClosed) {
                try {
                    conn.close();
                } catch (SQLException | RuntimeException e) {
                    log.debug("event=export_read_close_after_discard error={}", e.getMessage());
                }
            }
            // else the abort failed: NOT conn.close(). The proxy's close rolls the connection back, which reads the stream
            // (it skips leftover CopyData), and on a socket another thread is closing that read is the TLS skip spin of
            // nexus-csayy.9. The eviction above already took the connection out of the pool's accounting.
            return;
        }
        if (!LostConnectionRetry.isClosed(conn)) {   // a connection the pool evicted has nothing left to undo
            try {
                conn.rollback();
            } catch (SQLException e) {
                log.warn("event=export_read_rollback_failed error={}", e.getMessage());
            }
            try {
                conn.setReadOnly(false);
                conn.setAutoCommit(true);
            } catch (SQLException e) {
                log.warn("event=export_read_restore_failed error={}", e.getMessage());
            }
        }
        try {
            conn.close();
        } catch (SQLException e) {
            log.warn("event=export_read_close_failed error={}", e.getMessage());
        }
    }
}
