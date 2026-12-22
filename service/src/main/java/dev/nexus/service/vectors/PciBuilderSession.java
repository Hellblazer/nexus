// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.BackendReaper;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.HashSet;
import java.util.Locale;
import java.util.Objects;
import java.util.Properties;
import java.util.Set;

/**
 * RDR-227 Step 2 (nexus-43ulx.16): the DDL half's database session. It builds and drops the per-collection HNSW
 * indexes ({@link PciCatalog#indexName}) and owns nothing else: what to build or drop is the reconciler's call.
 *
 * <p><b>A pass.</b> {@link #open()} connects, takes the builder lock and returns a {@link Pass}; {@link Pass#close()}
 * releases both. The caller opens one per sweep and closes it at the end, so the connection never outlives a pass.
 * The connection is a fresh {@code DriverManager} connection with the engine's {@code NX_DB_ADMIN_*} values
 * ({@link dev.nexus.service.db.AdminConnection}), never one from the pool and never through a pooler:
 * {@code CREATE INDEX CONCURRENTLY} needs a real session and cannot run in a transaction block, so the connection is
 * in autocommit and jOOQ's transaction wrapper is not used.
 *
 * <p><b>Why DDL goes out as text.</b> {@code CREATE INDEX CONCURRENTLY IF NOT EXISTS} and
 * {@code DROP INDEX CONCURRENTLY IF EXISTS} have no typed jOOQ form and cannot run inside a function. The text is
 * rendered by PostgreSQL ({@code format()} with {@code %I} and {@code %L}, called through {@code DSL.function}), so
 * identifiers and the collection are quoted by the server and Java concatenates none of them. Each statement
 * kind then goes out through one {@code Statement.execute(sql)} call ({@link #runBuild}, {@link #runDrop}, and
 * {@code runComment} for RDR-230's {@code COMMENT ON INDEX}, {@code runReindex} and {@code runVacuum}), each registered in
 * {@code RawSqlGateTest.SANCTIONED_STATEMENTS}. Plain JDBC rather than jOOQ's {@code execute(String)}
 * because jOOQ parses a plain-SQL string for bind markers and braces, and a collection name may hold either.
 *
 * <p><b>Lock.</b> {@link #PCI_BUILDER_ADVISORY_LOCK_KEY} is a session advisory lock held for the whole pass, taken
 * with {@code pg_try_advisory_lock}: a second engine's pass finds it held, reports {@link BuilderState#STANDBY} and
 * does nothing. It sits outside the int4 range the repositories' {@code hashtext} transaction locks occupy, and is
 * not {@link SchemaMigrator#MIGRATION_ADVISORY_LOCK_KEY}.
 *
 * <p><b>Migration skip.</b> A migration walk and a concurrent build can deadlock on the same leaf, so the pass reads
 * {@code pg_locks} for the migration lock ({@link SchemaMigrator#migrationLockHolderPid}, the one copy of the
 * predicate) after it connects and again before every statement. If the migrator holds it the pass ends its DDL,
 * logs {@code event=pci_ddl_skipped reason=migration_in_progress} and closes. A migration that starts between the
 * check and the statement terminates the builder backend once it holds its lock ({@code SchemaMigrator.migrate},
 * nexus-43ulx.17): the next statement fails with {@code 57P01} or {@code 08xxx}, which ends the pass
 * ({@link DdlOutcome#FAILED}), so no later build in it starts. The shutdown hook does not end the backend
 * (nexus-f3yqd): a build in flight finishes in Postgres, and its session keeps the builder lock until it does.
 *
 * <p><b>State.</b> {@link BuilderState} is what the status object reports as {@code builder_state}.
 */
public final class PciBuilderSession {

    private static final Logger log = LoggerFactory.getLogger(PciBuilderSession.class);

    /**
     * Session advisory lock the builder holds for a pass: the bytes of {@code "pcibuild"} as a bigint. Above the int4
     * range, and not {@link SchemaMigrator#MIGRATION_ADVISORY_LOCK_KEY}.
     */
    public static final long PCI_BUILDER_ADVISORY_LOCK_KEY = 0x7063696275696c64L;

    /** The builder backend's {@code application_name} is this plus the engine's per-boot nonce. */
    public static final String APPLICATION_NAME_PREFIX = "nexus-pci-builder-";

    /**
     * The builder backend's {@code application_name} for this boot: {@link #APPLICATION_NAME_PREFIX} plus the nonce
     * from {@link BackendReaper#bootNonce}. The name tells an engine's builder backends apart from the pool's.
     */
    public static String builderApplicationName(String bootNonce) {
        return APPLICATION_NAME_PREFIX + bootNonce;
    }

    /**
     * The HNSW {@code m} of a build made before nexus-w47y6.1, and so what an anchor with no {@code build} field means (with
     * {@link #LEGACY_BUILD_EF_CONSTRUCTION}). The leaf's own index is still built at 16/64 (vectors-004, vectors-030); nothing compares the two.
     */
    public static final int LEGACY_BUILD_M = 16;

    /** The {@code ef_construction} of a build made before nexus-w47y6.1; see {@link #LEGACY_BUILD_M}. */
    public static final int LEGACY_BUILD_EF_CONSTRUCTION = 64;

    /**
     * The HNSW {@code m} a new build is made at (nexus-w47y6.1, RDR-270 step 4). On bench group g (21 collections, cold searches at up to 6
     * at once, a 5% bar on failed cold calls and 0.94 on recall for queries from outside the group) m/ef_construction 16/128 failed 4.1% and
     * recalled 0.908, 24/200 failed 4.6% and recalled 0.947, 32/200 failed 20.0% and recalled 0.988. The rule fixed beforehand took the higher
     * m that passed both, 24/200. Sam chose 16/200 instead on 2026-12-21 (T2 nexus/sam-rdr270-build-pair-16-200-2026-12-21): in the planner
     * measurement (T2 nexus/astra-pci-split-20261221 and nexus/astra-pci-reset-20261221, 1024 dimensions, ef 600) the planner used 16/200 in 3 of 3
     * cells and 24/200 in 3 of 6, skipping 24/200 at 30,000 rows of a 125,000 row leaf, which is normal routing, at 12,000 rows of a 20,000 row leaf
     * and at 12,000 rows of a 50,000 row leaf; with partitioning off no search path forces the index.
     * 16/200 is the leaf index's m with a higher ef_construction; it had no bad build in 48 replicates. 16/200 reads about 18% more blocks on a
     * cold first query than 16/128 (84,209 against 71,329 over 12 queries, T2 nexus/astra-pci-cold-20261221), and 16/200 was not in the bench group g
     * screening, so a fresh D4 run screens the build before partitioned search is turned on. Existing indexes are never rewritten to it; a new build
     * records it in its anchor's {@code build} field ({@link PciCatalog.Anchor#buildParams()}) so the anchor is truthful.
     */
    public static final int NEW_BUILD_M = 16;

    /** The {@code ef_construction} a new build is made at; see {@link #NEW_BUILD_M}. */
    public static final int NEW_BUILD_EF_CONSTRUCTION = 200;

    /**
     * {@code statement_timeout} of a {@code CREATE INDEX CONCURRENTLY}: long enough that a build of a very large
     * collection finishes (a build the timeout cancels is dropped and rebuilt from zero after the failure backoff,
     * which can loop forever), and finite because it is also the bound on how long an orphaned, stalled build holds
     * the builder lock and so keeps every later engine in {@link BuilderState#STANDBY} (nexus-f3yqd).
     */
    static final java.time.Duration BUILD_STATEMENT_TIMEOUT = java.time.Duration.ofHours(6);

    /** {@code statement_timeout} of the builder's other statements (drop, comment). */
    static final java.time.Duration OTHER_STATEMENT_TIMEOUT = java.time.Duration.ofMinutes(30);

    /** Above {@link #BUILD_STATEMENT_TIMEOUT}, so the server gives up on a build before the socket does. */
    static final int SOCKET_TIMEOUT_SECONDS = (int) BUILD_STATEMENT_TIMEOUT.toSeconds() + 5 * 60;

    /**
     * pgjdbc {@code loginTimeout}: the whole connect-and-authenticate handshake. {@code connectTimeout} bounds only
     * the TCP connect, so without this a server that accepts and then stalls would hold a pass for the socket timeout.
     */
    static final int LOGIN_TIMEOUT_SECONDS = 30;

    private static final String BUILD_LOCK_TIMEOUT = "0";

    /**
     * The remedy's {@code ALTER INDEX ... SET (m, ef_construction)} takes an AccessExclusiveLock on the index (pgvector registers both
     * reloptions with that lock mode), which waits behind every running search and holds back every new one while it waits. Under
     * {@link #BUILD_LOCK_TIMEOUT} (no timeout) it would wait for the longest reader, so it has a short one of its own, and a timeout is
     * a {@link DdlOutcome#BUSY}, tried again later.
     */
    static final String ALTER_LOCK_TIMEOUT = "2s";

    /** {@code lock_not_available}, {@code deadlock_detected}, {@code serialization_failure}. */
    private static final java.util.Set<String> REBUILD_BUSY_STATES = java.util.Set.of("55P03", "40P01", "40001");
    private static final String DROP_LOCK_TIMEOUT = "5s";
    private static final String COMMENT_LOCK_TIMEOUT = "5s";
    private static final String VACUUM_LOCK_TIMEOUT = "5s";

    /** The pgvector operator class lives in schema {@code nexus} (search-path-001), and the builder has no search_path. */
    private static final String OPERATOR_CLASS = "nexus.vector_cosine_ops";

    private static final String BUILD_TEMPLATE =
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS %I ON %I.%I USING hnsw (%I " + OPERATOR_CLASS
            + ") WITH (m = " + NEW_BUILD_M + ", ef_construction = " + NEW_BUILD_EF_CONSTRUCTION
            + ") WHERE collection = %L";

    /**
     * RDR-229 P3.4: the same build on the id predicate. {@code %L} renders the id as a quoted literal, which PostgreSQL types to
     * the column's own type (bigint) and deparses as {@code (collection_id = '<id>'::bigint)} ({@link PciCatalog#parseCollectionId}).
     */
    private static final String BUILD_BY_ID_TEMPLATE =
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS %I ON %I.%I USING hnsw (%I " + OPERATOR_CLASS
            + ") WITH (m = " + NEW_BUILD_M + ", ef_construction = " + NEW_BUILD_EF_CONSTRUCTION
            + ") WHERE collection_id = %L";

    private static final String DROP_TEMPLATE = "DROP INDEX CONCURRENTLY IF EXISTS %I.%I";

    /** RDR-230: the index's anchor is its comment. {@code %L} quotes the JSON text on the server. */
    private static final String COMMENT_TEMPLATE = "COMMENT ON INDEX %I.%I IS %L";

    /** RDR-230: the old index serves until the swap, and the swap keeps its name. */
    private static final String REINDEX_TEMPLATE = "REINDEX INDEX CONCURRENTLY %I.%I";

    /**
     * nexus-enew7: the index's own HNSW options, which a {@code REINDEX} reads from the index it replaces. {@code %s} takes two
     * integers {@link PciCatalog.BuildParams} has already range-checked.
     */
    private static final String ALTER_BUILD_OPTIONS_TEMPLATE =
        "ALTER INDEX %I.%I SET (m = %s, ef_construction = %s)";

    /** RDR-230: reaps the leaf's dead tuples after a bulk delete; {@code ANALYZE} refreshes its statistics. */
    private static final String VACUUM_TEMPLATE = "VACUUM (ANALYZE) %I.%I";

    /** SQLSTATE: invalid_password. */
    private static final String INVALID_PASSWORD = "28P01";
    /** SQLSTATE: invalid_authorization_specification. */
    private static final String INVALID_AUTHORIZATION = "28000";
    /** SQLSTATE: insufficient_privilege. */
    private static final String INSUFFICIENT_PRIVILEGE = "42501";

    /** What the status object reports as {@code builder_state}. */
    public enum BuilderState {
        /** Holds the builder lock and has built (or can build) without a privilege or authentication error. */
        OK,
        /** The admin credentials were refused at connect; every pass logs it until it clears. */
        AUTH_FAILED,
        /** The connecting role cannot create an index on the leaf; logged once, nothing is built. */
        NO_PRIVILEGE,
        /** {@code NX_SEARCH_PCI=0}: no connection is opened. */
        OFF,
        /** A peer engine holds the builder lock. */
        STANDBY;

        /** The value in the status object. */
        public String wire() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    /** What one DDL request did. */
    public enum DdlOutcome {
        /** The statement ran (an index that already existed, or one already gone, counts). */
        DONE,
        /** The pass does not hold the builder role: off, auth failed or standby. Nothing was sent. */
        INACTIVE,
        /** The migrator holds its lock; the pass ended and nothing more will run in it. */
        SKIPPED_MIGRATION,
        /** The role may not do this; the pass ended and nothing more will run in it. */
        NO_PRIVILEGE,
        /** The request failed the name or shape check; nothing was sent. */
        REJECTED,
        /**
         * A leftover's drop was refused by the re-read just before the DROP: the index is valid now (a concurrent
         * build finished since the snapshot) or gone. Nothing was dropped; the next pass judges what is there.
         */
        STALE,
        /** The statement, or a check before it, failed; see the log. A failed build may leave an INVALID index. */
        FAILED,
        /**
         * The builder's backend was ended or the connection was lost ({@code 57P01}: a schema migration terminated
         * it; {@code 08xxx}: the network, or the engine's process going away). The pass is over. Unlike {@link #FAILED} this
         * says nothing about the statement: the same build may succeed on the next pass, so a caller that backs off
         * failing builds must not charge it.
         */
        CONNECTION_LOST,
        /**
         * The remedy's rebuild lost to a lock timeout, a deadlock or a serialization failure (nexus-enew7): the statement did not
         * run, and says nothing about the index. Only {@link Pass#rebuildAt} returns it.
         */
        BUSY
    }

    private final String url;
    private final String user;
    private final String password;
    private final String applicationName;
    private final PciSettings settings;
    /** nexus-f3yqd (E): the builder session's maintenance_work_mem in MB; empty keeps Postgres's own setting. */
    private final java.util.OptionalInt buildMemoryMb;
    /** {@code statement_timeout} of a build: {@link #BUILD_STATEMENT_TIMEOUT}, shorter only in a test. */
    private final java.time.Duration buildStatementTimeout;
    /** Set once a parallel build ran out of shared memory (see {@code Pass#build}): later builds run serially. */
    private volatile boolean serialBuilds;
    private volatile BuilderState state = BuilderState.OK;
    /** True once a pass has been opened: before that {@link #state} is the default, not a finding. */
    private volatile boolean decided;
    private volatile boolean noPrivilegeLogged;

    /**
     * @param url      the admin JDBC URL ({@code NX_DB_ADMIN_URL}, else the application's)
     * @param user     the admin user
     * @param password the admin password; never logged
     * @param bootNonce this boot's id, from {@link BackendReaper#bootNonce}; the builder mints none of its own
     * @param settings the {@code NX_SEARCH_PCI*} settings, resolved at boot
     */
    public PciBuilderSession(String url, String user, String password, String bootNonce, PciSettings settings) {
        this(url, user, password, bootNonce, settings, PciBuildMemory.hostRamBytes());
    }

    /** As above with the RAM of this machine injected (tests): the build's memory bound reads it. */
    PciBuilderSession(String url, String user, String password, String bootNonce, PciSettings settings,
                      java.util.function.LongSupplier totalRamBytes) {
        this(url, user, password, bootNonce, settings, totalRamBytes, BUILD_STATEMENT_TIMEOUT);
    }

    /** As above with the build's statement timeout injected (tests): a build past it is cancelled. */
    PciBuilderSession(String url, String user, String password, String bootNonce, PciSettings settings,
                      java.util.function.LongSupplier totalRamBytes, java.time.Duration buildStatementTimeout) {
        this.buildStatementTimeout = Objects.requireNonNull(buildStatementTimeout, "buildStatementTimeout");
        this.url = Objects.requireNonNull(url, "url");
        this.user = Objects.requireNonNull(user, "user");
        this.password = Objects.requireNonNull(password, "password");
        if (Objects.requireNonNull(bootNonce, "bootNonce").isBlank()) {
            throw new IllegalArgumentException("bootNonce must not be blank");
        }
        this.applicationName = builderApplicationName(bootNonce);
        this.settings = Objects.requireNonNull(settings, "settings");
        this.buildMemoryMb = PciBuildMemory.resolve(settings.buildMemMb(), PciBuildMemory.pgOnThisHost(url),
            Objects.requireNonNull(totalRamBytes, "totalRamBytes"));
        if (settings.enabled()) {
            log.info("event=pci_build_memory maintenance_work_mem_mb={} source={}",
                buildMemoryMb.isPresent() ? Integer.toString(buildMemoryMb.getAsInt()) : "postgres_default",
                settings.buildMemMb() != null ? "NX_SEARCH_PCI_BUILD_MEM_MB"
                    : buildMemoryMb.isPresent() ? "ram_fraction" : "postgres_setting_kept");
        }
    }

    /**
     * A failed dynamic shared memory resize ("could not resize shared memory segment ..."), SQLSTATE {@code disk_full}
     * (ENOSPC) or {@code out_of_memory}. The message must name the segment: a full lock table is also 53200 and says
     * "out of shared memory", and a serial build does not help it.
     */
    static boolean sharedMemoryShort(SQLException e) {
        String state = e.getSQLState();
        return ("53100".equals(state) || "53200".equals(state)) && e.getMessage() != null
            && e.getMessage().contains("shared memory segment");
    }

    /** The maintenance_work_mem, in MB, the builder session sets before each build; empty when it sets none. */
    java.util.OptionalInt buildMemoryMb() {
        return buildMemoryMb;
    }

    /** The state the most recent pass ended in; {@link BuilderState#OK} before the first. */
    public BuilderState state() {
        return state;
    }

    /** Whether a pass has been opened since this session was made, so {@link #state} reports what it found. */
    public boolean decided() {
        return decided;
    }

    /**
     * Start a pass. Returns a pass in {@link BuilderState#OFF}, {@link BuilderState#AUTH_FAILED} or
     * {@link BuilderState#STANDBY} that refuses all DDL, or an active one. The caller closes it.
     *
     * @throws IllegalStateException when the connection fails for a reason other than authentication
     *                               (the database is unreachable); the previous state is left in place
     */
    public Pass open() {
        if (!settings.enabled()) {
            state = BuilderState.OFF;
            decided = true;
            return Pass.inactive(this, BuilderState.OFF);
        }
        Connection conn;
        try {
            conn = connect();
        } catch (SQLException e) {
            String sqlState = e.getSQLState();
            if (INVALID_PASSWORD.equals(sqlState) || INVALID_AUTHORIZATION.equals(sqlState)) {
                state = BuilderState.AUTH_FAILED;
                decided = true;
                log.warn("event=pci_builder_auth_failed sqlstate={} user={} cause=\"{}\" hint=\"NX_DB_ADMIN_* are read "
                    + "once at boot; restart the engine after rotating the admin password\"", sqlState, user,
                    scrub(e.getMessage()));
                return Pass.inactive(this, BuilderState.AUTH_FAILED);
            }
            throw new IllegalStateException("pci builder could not connect: sqlstate=" + sqlState + " cause=\""
                + scrub(e.getMessage()) + "\"", e);
        }
        Pass pass = null;
        try {
            DSLContext ctx = DSL.using(conn, SQLDialect.POSTGRES);
            if (!Boolean.TRUE.equals(ctx.select(DSL.function("pg_try_advisory_lock", SQLDataType.BOOLEAN,
                    DSL.val(PCI_BUILDER_ADVISORY_LOCK_KEY))).fetchOne(0, Boolean.class))) {
                closeQuietly(conn);
                state = BuilderState.STANDBY;
                decided = true;
                log.debug("event=pci_builder_standby reason=peer_holds_lock key={}", PCI_BUILDER_ADVISORY_LOCK_KEY);
                return Pass.inactive(this, BuilderState.STANDBY);
            }
            if (state != BuilderState.NO_PRIVILEGE) {
                state = BuilderState.OK;
            }
            decided = true;
            pass = new Pass(this, conn, ctx);
            if (pass.migrationHolds()) {
                pass.endForMigration();
            }
            return pass;
        } catch (DataAccessException e) {
            if (pass != null) {
                pass.close();
            } else {
                closeQuietly(conn);
            }
            throw new IllegalStateException("pci builder could not start a pass: sqlstate=" + e.sqlState(), e);
        }
    }

    /**
     * What {@code pg_stat_progress_create_index} says about the builder's backend (nexus-f3yqd.3): the phase and the
     * block and tuple counts of the statement it is running. A count the phase does not use is 0.
     */
    public record BuildProgress(String phase, long blocksDone, long blocksTotal, long tuplesDone, long tuplesTotal) { }

    /** The probe's connection name: not the builder's, so the probe never matches its own query. */
    private static final String PROGRESS_SUFFIX = "/progress";

    /** Bounds on the probe's connection, so a stalled read cannot hold the sampler for the build's socket timeout. */
    private static final int PROGRESS_TIMEOUT_SECONDS = 10;

    /**
     * Read the progress of the build this session's backend is running, on a short connection of its own (the
     * builder's connection is busy in {@code CREATE INDEX CONCURRENTLY} and cannot be asked), as the same role, so
     * PostgreSQL shows it the backend's counts. Empty when the backend is running no index build (none started yet, or
     * it has ended). The connection is opened and closed here: nothing is held between calls.
     *
     * @throws SQLException when the connection or the read fails; the caller keeps its last value and tries again
     */
    public java.util.Optional<BuildProgress> sampleBuildProgress() throws SQLException {
        Properties props = connectionProperties();
        props.setProperty("ApplicationName", applicationName + PROGRESS_SUFFIX);
        props.setProperty("socketTimeout", Integer.toString(PROGRESS_TIMEOUT_SECONDS));
        props.setProperty("loginTimeout", Integer.toString(PROGRESS_TIMEOUT_SECONDS));
        Connection opened;
        try {
            opened = connect(props);
        } catch (SQLException e) {
            // The driver's message can echo the URL (and so a password parameter): scrub it as every other connect
            // path of this class does, because the sampler logs it.
            throw new SQLException("progress read failed: sqlstate=" + e.getSQLState() + " cause=\""
                + scrub(e.getMessage()) + "\"", e.getSQLState(), e);
        }
        try (Connection conn = opened) {
            var p = DSL.table(DSL.name("pg_catalog", "pg_stat_progress_create_index")).as("p");
            var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
            var row = DSL.using(conn, SQLDialect.POSTGRES)
                .select(DSL.field(DSL.name("p", "phase"), String.class),
                    DSL.field(DSL.name("p", "blocks_done"), Long.class),
                    DSL.field(DSL.name("p", "blocks_total"), Long.class),
                    DSL.field(DSL.name("p", "tuples_done"), Long.class),
                    DSL.field(DSL.name("p", "tuples_total"), Long.class))
                .from(p).join(a).on(DSL.field(DSL.name("a", "pid"), Integer.class)
                    .eq(DSL.field(DSL.name("p", "pid"), Integer.class)))
                .where(DSL.field(DSL.name("a", "application_name"), String.class).eq(applicationName))
                .limit(1)
                .fetchOne();
            if (row == null) {
                return java.util.Optional.empty();
            }
            return java.util.Optional.of(new BuildProgress(row.value1(), nz(row.value2()), nz(row.value3()),
                nz(row.value4()), nz(row.value5())));
        } catch (DataAccessException e) {
            throw new SQLException("progress read failed: sqlstate=" + e.sqlState() + " cause=\"" + scrub(e.getMessage())
                + "\"", e.sqlState(), e);
        }
    }

    private static long nz(Long v) {
        return v == null ? 0L : v;
    }

    private Connection connect() throws SQLException {
        return connect(connectionProperties());
    }

    /** The one place this class opens a connection (the egress census allows one site), with the caller's properties. */
    private Connection connect(Properties props) throws SQLException {
        Connection conn = DriverManager.getConnection(url, props);
        try {
            conn.setAutoCommit(true);
        } catch (SQLException | RuntimeException e) {
            closeQuietly(conn);
            throw e;
        }
        return conn;
    }

    /** The driver properties of the builder's connection: its role, name and every bound; for tests. */
    Properties connectionProperties() {
        Properties props = new Properties();
        props.setProperty("user", user);
        props.setProperty("password", password);
        props.setProperty("ApplicationName", applicationName);
        props.setProperty("connectTimeout", Integer.toString(BackendReaper.CONNECT_TIMEOUT_SECONDS));
        props.setProperty("loginTimeout", Integer.toString(LOGIN_TIMEOUT_SECONDS));
        props.setProperty("socketTimeout", Integer.toString(SOCKET_TIMEOUT_SECONDS));
        // A build holds this socket idle-looking for up to its statement timeout (hours): let the OS notice a peer that vanished.
        props.setProperty("tcpKeepAlive", "true");
        return props;
    }

    private static final java.util.regex.Pattern PASSWORD_PARAM =
        java.util.regex.Pattern.compile("(?i)(password|passwd|pwd)=[^&\\s;]*");

    /**
     * A driver message made safe to log: this session's password and any {@code password=} URL parameter are masked
     * (a driver can echo the URL, e.g. "No suitable driver found for ..."), and quotes and line breaks are flattened so
     * the value stays inside the log line's {@code cause="..."} field.
     */
    String scrub(String message) {
        if (message == null) {
            return "";
        }
        String out = message;
        if (!password.isEmpty()) {
            out = out.replace(password, "***");
        }
        out = PASSWORD_PARAM.matcher(out).replaceAll("$1=***");
        return out.replace('"', '\'').replaceAll("\\s*[\\r\\n]+\\s*", " ").strip();
    }

    private static void closeQuietly(Connection conn) {
        try {
            conn.close();
        } catch (SQLException | RuntimeException e) {
            log.debug("event=pci_builder_close_failed cause=\"{}\"", e.toString());
        }
    }

    /** One pass: a connection and the builder lock, or an inert stand-in that refuses DDL. */
    public static final class Pass implements AutoCloseable {
        private final PciBuilderSession owner;
        private final BuilderState state;
        private Connection conn;
        private DSLContext ctx;
        /** The outcome every DDL request returns once the pass is over, or {@code null} while it is live. */
        private DdlOutcome ended;
        private boolean skippedForMigration;
        /** The ids ({@code schema.name}) of the leaves of the pass's catalog snapshot, or null before {@link #useSnapshot}. */
        private volatile Set<String> leafIds;

        private Pass(PciBuilderSession owner, Connection conn, DSLContext ctx) {
            this.owner = owner;
            this.state = BuilderState.OK;
            this.conn = conn;
            this.ctx = ctx;
        }

        private static Pass inactive(PciBuilderSession owner, BuilderState state) {
            Pass p = new Pass(owner, null, null, state);
            p.ended = DdlOutcome.INACTIVE;
            return p;
        }

        private Pass(PciBuilderSession owner, Connection conn, DSLContext ctx, BuilderState state) {
            this.owner = owner;
            this.state = state;
            this.conn = conn;
            this.ctx = ctx;
        }

        /** The state this pass found or reached; a privilege failure moves it to {@link BuilderState#NO_PRIVILEGE}. */
        public BuilderState state() {
            return ended == DdlOutcome.NO_PRIVILEGE ? BuilderState.NO_PRIVILEGE : state;
        }

        /** True once the pass saw the migrator's lock and ended its DDL. */
        public boolean skippedForMigration() {
            return skippedForMigration;
        }

        /**
         * True while the pass can still send a statement: it holds the builder lock and has not ended for a
         * migration, a privilege error or a lost connection. A request on a pass that is not live returns its
         * ending outcome without sending anything, so a caller that counts outcomes must check this first.
         */
        public boolean live() {
            return ended == null;
        }

        /**
         * Check the migrator's lock now. When it is held the pass ends exactly as it does before a DDL statement
         * ({@code event=pci_ddl_skipped}) and this returns true. A failed read throws: unknown is not "free".
         */
        public boolean migrationInProgress() {
            if (ended != null) {
                return skippedForMigration;
            }
            if (migrationHolds()) {
                endForMigration();
                return true;
            }
            return false;
        }

        /**
         * Run {@code work} in ONE explicit transaction on this pass's admin connection, then commit. Autocommit is
         * off for the duration and back on afterwards, so the DDL that follows still runs outside any transaction
         * block. A failure rolls back and rethrows; if the connection is gone (terminated, or a network error)
         * the pass ends as a failed statement does.
         *
         * @throws IllegalStateException when the pass is not live
         */
        public <T> T transaction(java.util.function.Function<DSLContext, T> work) {
            if (ended != null) {
                throw new IllegalStateException("the builder pass is over: " + ended);
            }
            try {
                conn.setAutoCommit(false);
                try {
                    T result = work.apply(ctx);
                    conn.commit();
                    return result;
                } catch (RuntimeException e) {
                    try {
                        conn.rollback();
                    } catch (SQLException rollbackFailure) {
                        e.addSuppressed(rollbackFailure);
                    }
                    throw e;
                } finally {
                    try {
                        conn.setAutoCommit(true);
                    } finally {
                        // A transaction that bound a statement timeout also bound a short network timeout
                        // (PgSession#setLocal); the DDL after it needs this connection's own, longer one. If it
                        // cannot be put back the pass ends: a build under the short bound would be cut off by the
                        // client after about half a minute, and a CIC the client abandons keeps running server-side.
                        if (!PgSession.restoreNetworkTimeout(conn, SOCKET_TIMEOUT_SECONDS * 1000)) {
                            log.warn("event=pci_builder_pass_ended reason=network_timeout_not_restored");
                            end(DdlOutcome.CONNECTION_LOST);
                        }
                    }
                }
            } catch (SQLException e) {
                connectionLost(e.getSQLState());
                throw new DataAccessException("builder transaction failed: " + e.getMessage(), e);
            } catch (DataAccessException e) {
                connectionLost(e.sqlState());
                throw e;
            }
        }

        /** True for the SQLSTATEs of a connection that is gone: {@code 08xxx}, and {@code 57P01} (terminated). */
        static boolean isConnectionLoss(String sqlState) {
            return sqlState != null && (sqlState.startsWith("08") || "57P01".equals(sqlState));
        }

        /** Ends the pass when {@code sqlState} says the connection is gone; returns whether it did. */
        private boolean connectionLost(String sqlState) {
            if (isConnectionLoss(sqlState)) {
                end(DdlOutcome.CONNECTION_LOST);
                return true;
            }
            return false;
        }

        private void end(DdlOutcome outcome) {
            if (ended == null) {
                ended = outcome;
            }
            close();
        }

        /**
         * End the pass because a check the caller made on it failed with {@code cause}: the connection is gone (the
         * migrator or a peer ended the idle builder session between statements) or its state is unknown. Nothing
         * more is sent on it, and a request returns {@link DdlOutcome#CONNECTION_LOST}. Idempotent.
         */
        public void abandon(DataAccessException cause) {
            log.info("event=pci_builder_pass_ended reason=connection_lost sqlstate={}", cause.sqlState());
            end(DdlOutcome.CONNECTION_LOST);
        }

        /**
         * Build the index for {@code collection} on {@code leaf}, whose embedding column is {@code embedding_<dim>}.
         * The name is {@link PciCatalog#indexName} of the leaf's model and tenant and the collection.
         */
        public DdlOutcome build(PciCatalog.Leaf leaf, int dim, String collection) {
            Objects.requireNonNull(collection, "collection");
            return buildOne(leaf, dim, collection, null);
        }

        /**
         * RDR-229 P3.4: build the index on {@code WHERE collection_id = <collectionId>} for {@code leaf}, named
         * {@link PciCatalog#indexNameById}. The same one {@code CREATE INDEX CONCURRENTLY}, lock timeouts and failure paths as
         * {@link #build(PciCatalog.Leaf, int, String)}; the caller holds the gate-2 and null-id conditions (this class does not read them).
         */
        public DdlOutcome buildById(PciCatalog.Leaf leaf, int dim, long collectionId) {
            return buildOne(leaf, dim, null, collectionId);
        }

        private DdlOutcome buildOne(PciCatalog.Leaf leaf, int dim, String collection, Long collectionId) {
            if (ended != null) {
                return ended;
            }
            String name;
            String column;
            try {
                Objects.requireNonNull(leaf, "leaf");
                if (leaf.model() == null || leaf.tenant() == null || !DimTables.CHUNKS.containsKey(dim)) {
                    log.warn("event=pci_ddl_rejected op=build reason=leaf_or_dim leaf={} dim={}", leaf.name(), dim);
                    return DdlOutcome.REJECTED;
                }
                name = collectionId == null ? PciCatalog.indexName(leaf.model(), leaf.tenant(), collection)
                    : PciCatalog.indexNameById(leaf.model(), leaf.tenant(), collectionId);
                column = DimTables.embeddingColumn(dim);
            } catch (IllegalArgumentException e) {
                log.warn("event=pci_ddl_rejected op=build reason=name cause=\"{}\"", e.getMessage());
                return DdlOutcome.REJECTED;
            }
            if (!PciCatalog.isBuilderName(name)) {
                log.warn("event=pci_ddl_rejected op=build reason=name_shape name={}", name);
                return DdlOutcome.REJECTED;
            }
            // RDR-229 P4.1 A3b (nexus-p2m1x.35): the name-predicate build names the leaf's name column, which P4.1 step 2 drops. It keys on
            // whether the column EXISTS on the leaf, read from the catalog on this session just before the statement: absent, the build is
            // refused here and nothing is sent, instead of sent to fail with 42703 and be counted and backed off as a failed build.
            java.util.function.Supplier<DdlOutcome> nameColumnCheck = collectionId != null ? () -> null : () -> nameColumnAbsent(leaf);
            return run("build", BUILD_LOCK_TIMEOUT, owner.buildStatementTimeout, name, leaf, nameColumnCheck, () -> {
                String sql = collectionId == null
                    ? render(BUILD_TEMPLATE, name, leaf.schema(), leaf.name(), column, collection)
                    : render(BUILD_BY_ID_TEMPLATE, name, leaf.schema(), leaf.name(), column, Long.toString(collectionId));
                // nexus-f3yqd (E): CREATE INDEX CONCURRENTLY cannot run in a transaction block, so SET LOCAL has no
                // transaction to bind to; the setting is the session's, and this session is the builder's alone.
                owner.buildMemoryMb.ifPresent(mb -> setSession("maintenance_work_mem", mb + "MB"));
                if (owner.serialBuilds) {
                    setSession("max_parallel_maintenance_workers", "0");
                }
                try {
                    runBuild(sql);
                } catch (SQLException e) {
                    if (owner.buildMemoryMb.isEmpty() || owner.serialBuilds || !sharedMemoryShort(e)) {
                        throw e;
                    }
                    // A parallel HNSW build keeps its graph in ONE shared-memory area sized by maintenance_work_mem,
                    // which does not fit where /dev/shm is small (a container's default is 64 MB). The failed CREATE
                    // INDEX CONCURRENTLY left an INVALID index, which the retry's IF NOT EXISTS would no-op against, so
                    // it goes first; the build then runs serially, with its graph in private memory. Every later build
                    // of this engine starts serial: the shortage does not go away.
                    log.warn("event=pci_build_shared_memory_short index={} leaf={}.{} sqlstate={} "
                        + "detail=\"retrying the build serially; later builds start serial\"", name, leaf.schema(),
                        leaf.name(), e.getSQLState());
                    owner.serialBuilds = true;
                    setSession("max_parallel_maintenance_workers", "0");
                    runDrop(render(DROP_TEMPLATE, leaf.schema(), name));
                    runBuild(sql);
                }
            });
        }

        /**
         * Drop {@code index} from {@code leaf}. Only three kinds are touched: a parsed index with the builder's name
         * shape; an INVALID REINDEX CONCURRENTLY leftover ({@link PciCatalog.Index#leftover()}) whose name is a
         * builder name plus {@code _ccnew}/{@code _ccold} and a counter (nexus-rn1yd); and, from RDR-230, an INVALID
         * leftover of the leaf's own HNSW index ({@link PciCatalog.Index#leafLeftover()}) whose name is that index's
         * name, as {@code leaf} identifies it ({@link PciCatalog.Leaf#hnswIndexes()}), plus {@code _ccnew}/{@code
         * _ccold} and a counter ({@link PciCatalog#isLeafLeftoverName}). An operator's {@code pci_} index, a valid
         * {@code _ccnew} and the leaf's own index itself are {@link DdlOutcome#REJECTED}. The leaf leftover goes
         * through exactly this path, the same re-read and the same 5 s lock timeout (Open Question 3's condition).
         *
         * <p>A leftover is judged on a snapshot that may be a pass old, so its drop re-reads
         * {@code pg_index.indisvalid} for that name on this session immediately before the DROP. An index that is valid
         * now (an operator's {@code CREATE INDEX CONCURRENTLY} finished since the snapshot) or gone is
         * {@link DdlOutcome#STALE}: no DROP is sent. The read and the DROP are two statements, so the residual window is
         * the read-to-DROP round trip plus the DROP's own wait for the heap lock, up to the 5 s lock timeout: a build
         * still running holds that lock, and one that finishes inside the wait is dropped. A REINDEX that renames the
         * name away inside the wait makes the {@code IF EXISTS} DROP a no-op that still reports DONE.
         */
        public DdlOutcome drop(PciCatalog.Leaf leaf, PciCatalog.Index index) {
            if (ended != null) {
                return ended;
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            boolean ours = index.parsed() || index.idParsed() ? PciCatalog.isBuilderName(index.name())
                : index.leftover() ? !index.valid() && PciCatalog.isLeftoverName(index.name())
                : index.leafLeftover() && !index.valid() && isLeafLeftover(leaf, index);
            if (!ours) {
                log.warn("event=pci_ddl_rejected op=drop reason=not_builders_index name={} parsed={} leftover={} "
                    + "leaf_leftover={}", index.name(), index.parsed(), index.leftover(), index.leafLeftover());
                return DdlOutcome.REJECTED;
            }
            java.util.function.Supplier<DdlOutcome> recheck = index.leftover() || index.leafLeftover()
                ? () -> staleLeftover(leaf, index.name()) : () -> null;
            return run("drop", DROP_LOCK_TIMEOUT, OTHER_STATEMENT_TIMEOUT, index.name(), leaf, recheck, () -> {
                String sql = render(DROP_TEMPLATE, leaf.schema(), index.name());
                runDrop(sql);
            });
        }

        /**
         * Whether {@code index} is a leftover of one of {@code leaf}'s own HNSW indexes: the leaf is one the builder
         * resolved (model and tenant parsed), the index names the own index it was made from, that index is among
         * {@code leaf.hnswIndexes()}, and the index's name is that name plus the REINDEX CONCURRENTLY suffix. Anchored
         * to the leaf's own identified name, never to a generic pattern.
         */
        private static boolean isLeafLeftover(PciCatalog.Leaf leaf, PciCatalog.Index index) {
            if (leaf.model() == null || leaf.tenant() == null) {
                return false;
            }
            String base = index.leafLeftoverOf();
            return leaf.hnswIndexes().stream().anyMatch(own -> own.name().equals(base))
                && PciCatalog.isLeafLeftoverName(base, index.name());
        }

        /**
         * Write {@code anchor} as the comment of {@code index} on {@code leaf} (RDR-230 Technical Design 1). Only a
         * valid, parsed index with the builder's name for this leaf is touched: the name must be
         * {@link PciCatalog#indexName} of the leaf's model and tenant and the index's collection. Any other index, an
         * operator's {@code pci_} index included, is {@link DdlOutcome#REJECTED} and nothing is sent. The leaf's own
         * HNSW index has its own overload, {@link #comment(PciCatalog.Leaf, PciCatalog.LeafIndex, PciCatalog.Anchor)}.
         *
         * <p>The anchor is written with the index's relfilenode: this session reads it right before the COMMENT
         * (nexus-4lnn1.1.10), whatever {@code anchor} carried. 5 s lock timeout, as a drop. A comment takes a lock on
         * the index that a long-running statement on it would hold; one that expires leaves the old comment, and the
         * next pass writes it again (an index with no parseable anchor is adopted).
         */
        public DdlOutcome comment(PciCatalog.Leaf leaf, PciCatalog.Index index, PciCatalog.Anchor anchor) {
            return write(leaf, index, anchor).outcome();
        }

        /** As {@link #comment(PciCatalog.Leaf, PciCatalog.Index, PciCatalog.Anchor)}, answering with the anchor written. */
        public AnchorOutcome write(PciCatalog.Leaf leaf, PciCatalog.Index index, PciCatalog.Anchor anchor) {
            return write(leaf, index, anchor, null);
        }

        /**
         * As {@link #write(PciCatalog.Leaf, PciCatalog.Index, PciCatalog.Anchor)}; with {@code expectedRelfilenode} the
         * COMMENT is sent only if the index still has it on this session ({@link DdlOutcome#STALE} otherwise): a rebuild
         * that landed after the caller read the index must not be stamped over figures taken from the old build.
         */
        public AnchorOutcome write(PciCatalog.Leaf leaf, PciCatalog.Index index, PciCatalog.Anchor anchor,
                                   Long expectedRelfilenode) {
            if (ended != null) {
                return new AnchorOutcome(ended, null);
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            Objects.requireNonNull(anchor, "anchor");
            try {
                if (!ownsForComment(leaf, index)) {
                    log.warn("event=pci_ddl_rejected op=comment reason=not_builders_index name={} parsed={} valid={}",
                        index.name(), index.parsed(), index.valid());
                    return new AnchorOutcome(DdlOutcome.REJECTED, null);
                }
                anchor.checkWritable();
            } catch (IllegalStateException e) {
                log.warn("event=pci_ddl_rejected op=comment reason=anchor cause=\"{}\"", e.getMessage());
                return new AnchorOutcome(DdlOutcome.REJECTED, null);
            }
            return stampAndComment(leaf, index.name(), anchor, expectedRelfilenode);
        }

        /**
         * As {@link #comment(PciCatalog.Leaf, PciCatalog.Index, PciCatalog.Anchor)}, for one of the leaf's own HNSW
         * indexes (RDR-230, nexus-4lnn1.1.10). Only an index {@link #ownsForComment(PciCatalog.Leaf,
         * PciCatalog.LeafIndex)} accepts is touched; any other is {@link DdlOutcome#REJECTED} and nothing is sent.
         * Same statement, same 5 s lock timeout, same v2 stamp.
         */
        public DdlOutcome comment(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index, PciCatalog.Anchor anchor) {
            return write(leaf, index, anchor).outcome();
        }

        /** As {@link #comment(PciCatalog.Leaf, PciCatalog.LeafIndex, PciCatalog.Anchor)}, answering with the anchor written. */
        public AnchorOutcome write(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index, PciCatalog.Anchor anchor) {
            return write(leaf, index, anchor, null);
        }

        /** As above, with the expected relfilenode of {@link #write(PciCatalog.Leaf, PciCatalog.Index, PciCatalog.Anchor, Long)}. */
        public AnchorOutcome write(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index, PciCatalog.Anchor anchor,
                                   Long expectedRelfilenode) {
            if (ended != null) {
                return new AnchorOutcome(ended, null);
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            Objects.requireNonNull(anchor, "anchor");
            if (!ownsForComment(leaf, index)) {
                log.warn("event=pci_ddl_rejected op=comment reason=not_leafs_own_index name={} valid={}", index.name(),
                    index.valid());
                return new AnchorOutcome(DdlOutcome.REJECTED, null);
            }
            try {
                anchor.checkWritable();
            } catch (IllegalStateException e) {
                log.warn("event=pci_ddl_rejected op=comment reason=anchor cause=\"{}\"", e.getMessage());
                return new AnchorOutcome(DdlOutcome.REJECTED, null);
            }
            return stampAndComment(leaf, index.name(), anchor, expectedRelfilenode);
        }

        /**
         * The COMMENT, with the index's relfilenode read on this session right before it (the precheck, after the lock
         * and statement timeouts are set): the anchor records the storage it was written against. An index that is gone
         * is {@link DdlOutcome#STALE} and nothing is sent; so is one whose relfilenode is not {@code expected} (when given).
         */
        private AnchorOutcome stampAndComment(PciCatalog.Leaf leaf, String indexName, PciCatalog.Anchor anchor,
                                              Long expected) {
            PciCatalog.Anchor[] stamped = {anchor};
            DdlOutcome outcome = run("comment", COMMENT_LOCK_TIMEOUT, OTHER_STATEMENT_TIMEOUT, indexName, leaf, () -> {
                Long relfilenode = PciAnchorReads.relfilenode(ctx, leaf.schema(), indexName);
                if (relfilenode == null) {
                    log.info("event=pci_anchor_skipped reason=gone index={} leaf={}.{}", indexName, leaf.schema(),
                        leaf.name());
                    return DdlOutcome.STALE;
                }
                if (expected != null && !expected.equals(relfilenode)) {
                    log.info("event=pci_anchor_skipped reason=rebuilt_since_read index={} leaf={}.{} expected_relfilenode={} "
                        + "relfilenode={}", indexName, leaf.schema(), leaf.name(), expected, relfilenode);
                    return DdlOutcome.STALE;
                }
                stamped[0] = anchor.withRelfilenode(relfilenode);
                return null;
            }, () -> runComment(render(COMMENT_TEMPLATE, leaf.schema(), indexName, stamped[0].toJson())));
            return new AnchorOutcome(outcome, stamped[0]);
        }

        /** What {@link #anchorAfterLeafReindex} did: the comment's outcome and the anchor it tried to write. */
        public record AnchorOutcome(DdlOutcome outcome, PciCatalog.Anchor anchor) { }

        /**
         * Anchor a leaf's own HNSW index right after a REINDEX of it, the way a build anchors a {@code pci_} index
         * (RDR-230 Technical Design 1 and 3): the anchor is {@code {rows, bytes, built_at, origin:"built"}}, with
         * {@code bytes} read here, on this session, as {@code pg_relation_size} of the index by its name now (the
         * REINDEX swapped in a new index under the same name), and {@code rows} and {@code builtAt} given by the caller
         * ({@code builtAt} taken before the rows were read, as for a build; {@code rows} is the leaf's live row count
         * the size rule divides by). The write is {@link #comment(PciCatalog.Leaf, PciCatalog.LeafIndex,
         * PciCatalog.Anchor)}, so its guard and lock timeout apply. A failed or lost comment leaves the old comment,
         * and the next pass anchors the index again.
         *
         * @return {@link DdlOutcome#REJECTED} (anchor null) when the guard refuses the index, {@link DdlOutcome#STALE}
         *         (anchor null) when the index is gone, else the comment's outcome with the anchor it carried
         * @throws DataAccessException when the size read fails (a lock timeout on the index included)
         */
        public AnchorOutcome anchorAfterLeafReindex(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index, long rows,
                                                    java.time.Instant builtAt) {
            return anchorAfterLeafReindex(leaf, index, rows, builtAt, null);
        }

        /** As above; with {@code expectedRelfilenode} the write is vetoed if the index was rebuilt meanwhile (see {@code write}). */
        public AnchorOutcome anchorAfterLeafReindex(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index, long rows,
                                                    java.time.Instant builtAt, Long expectedRelfilenode) {
            if (ended != null) {
                return new AnchorOutcome(ended, null);
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            Objects.requireNonNull(builtAt, "builtAt");
            if (!ownsForComment(leaf, index)) {
                log.warn("event=pci_ddl_rejected op=comment reason=not_leafs_own_index name={} valid={}", index.name(),
                    index.valid());
                return new AnchorOutcome(DdlOutcome.REJECTED, null);
            }
            // The REINDEX before this left its own session settings (no lock timeout, hours of statement timeout): the
            // size read takes a lock on the index, so it is bounded as the COMMENT after it is. A timeout is thrown to
            // the caller, which owes the index its anchor.
            setSession("lock_timeout", COMMENT_LOCK_TIMEOUT);
            setSession("statement_timeout", OTHER_STATEMENT_TIMEOUT.toMillis() + "ms");
            Long bytes = ctx.select(DSL.function(DSL.name("pg_catalog", "pg_relation_size"), SQLDataType.BIGINT,
                    DSL.field(DSL.name("c", "oid"))))
                .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n"))
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(leaf.schema()))
                .and(DSL.field(DSL.name("c", "relname"), String.class).eq(index.name()))
                .fetchOne(0, Long.class);
            if (bytes == null) {
                log.info("event=pci_anchor_skipped reason=gone index={} leaf={}.{}", index.name(), leaf.schema(),
                    leaf.name());
                return new AnchorOutcome(DdlOutcome.STALE, null);
            }
            return write(leaf, index, new PciCatalog.Anchor(builtAt, rows, bytes, PciCatalog.ORIGIN_BUILT),
                expectedRelfilenode);
        }

        /**
         * The comment guard for the leaf's own HNSW index: {@code index} is a member of {@code leaf.hnswIndexes()}
         * (same name and same dimension; the size is not compared, it moves), it is valid, and the leaf is one the
         * builder resolved (model and tenant parsed). Nothing else: not an operator's unattached hnsw index, not an
         * index of another leaf, not an invalid one, not a name the read did not identify.
         */
        static boolean ownsForComment(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index) {
            return index.valid() && leaf.model() != null && leaf.tenant() != null
                && leaf.hnswIndexes().stream()
                    .anyMatch(own -> own.name().equals(index.name()) && own.dimension() == index.dimension());
        }

        static boolean ownsForComment(PciCatalog.Leaf leaf, PciCatalog.Index index) {
            if (!(index.parsed() || index.idParsed()) || !index.valid() || !PciCatalog.isBuilderName(index.name())
                || leaf.model() == null || leaf.tenant() == null) {
                return false;
            }
            try {
                // RDR-229 P3.4: an id index is the builder's when its name is the id hash of the id its predicate reads.
                return index.name().equals(index.idParsed()
                    ? PciCatalog.indexNameById(leaf.model(), leaf.tenant(), index.collectionId())
                    : PciCatalog.indexName(leaf.model(), leaf.tenant(), index.collection()));
            } catch (IllegalArgumentException e) {
                return false;
            }
        }

        /**
         * {@code REINDEX INDEX CONCURRENTLY} of {@code index} on {@code leaf} (RDR-230 Technical Design 4). The old
         * index serves until the swap and the swap keeps its name, so the router's set never loses the collection; while
         * it runs the read half counts the invalid {@code _ccnew} as a reindex leftover. Only an index
         * {@link #ownsForReindex} accepts is touched; any other is {@link DdlOutcome#REJECTED} and nothing is sent.
         *
         * <p>No {@code lock_timeout} (the statement waits for older transactions the way a build does) and the build's
         * statement timeout: a REINDEX the timeout cancels leaves an invalid copy, is retried from zero after its
         * backoff, and could loop for ever on an index too big for the bound. A failure is
         * {@code event=pci_ddl_failed op=reindex} and {@link DdlOutcome#FAILED}; a backend ended by a migration is
         * {@link DdlOutcome#CONNECTION_LOST}, which says nothing about the statement. Either leaves an invalid
         * {@code _ccnew}/{@code _ccold} that the leftover rule drops on a later pass.
         */
        public DdlOutcome reindex(PciCatalog.Leaf leaf, PciCatalog.Index index) {
            if (ended != null) {
                return ended;
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            if (!ownsForReindex(leaf, index)) {
                log.warn("event=pci_ddl_rejected op=reindex reason=not_builders_index name={} parsed={} valid={}",
                    index.name(), index.parsed(), index.valid());
                return DdlOutcome.REJECTED;
            }
            return run("reindex", BUILD_LOCK_TIMEOUT, owner.buildStatementTimeout, index.name(), leaf, () -> {
                String sql = render(REINDEX_TEMPLATE, leaf.schema(), index.name());
                runReindex(sql);
            });
        }

        /**
         * nexus-enew7, remedy A: rebuild {@code index} at {@code params}. {@code ALTER INDEX ... SET (m, ef_construction)}
         * changes the index's options, then {@code REINDEX INDEX CONCURRENTLY} builds the replacement from them (a REINDEX
         * takes the options of the index it replaces) and swaps it in under the same name, as {@link #reindex} does: the old
         * graph serves until the swap. Only an index {@link #ownsForReindex} accepts is touched. If the REINDEX fails after the
         * ALTER, the options stand with no {@code build} recorded in the anchor (the anchor does not read reloptions; only the
         * remedy's own successful rebuild records them), and the next REINDEX builds at them. {@link PciRedRemedy#decide} then
         * rebuilds at the target again.
         */
        public DdlOutcome rebuildAt(PciCatalog.Leaf leaf, PciCatalog.Index index, PciCatalog.BuildParams params) {
            if (ended != null) {
                return ended;
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            Objects.requireNonNull(params, "params");
            if (!ownsForReindex(leaf, index)) {
                log.warn("event=pci_ddl_rejected op=rebuild reason=not_builders_index name={} parsed={} valid={}",
                    index.name(), index.parsed(), index.valid());
                return DdlOutcome.REJECTED;
            }
            return run("rebuild", ALTER_LOCK_TIMEOUT, owner.buildStatementTimeout, index.name(), leaf, () -> {
                runReindex(render(ALTER_BUILD_OPTIONS_TEMPLATE, leaf.schema(), index.name(),
                    Integer.toString(params.m()), Integer.toString(params.efConstruction())));
                setSession("lock_timeout", BUILD_LOCK_TIMEOUT);   // the REINDEX waits as every build does
                runReindex(render(REINDEX_TEMPLATE, leaf.schema(), index.name()));
            });
        }

        /**
         * {@link #reindex(PciCatalog.Leaf, PciCatalog.Index)} for one of the leaf's own HNSW indexes (RDR-230,
         * nexus-4lnn1.1.10): the same statement, the same {@code run("reindex", ...)} path and timeouts, behind
         * {@link #ownsForReindex(PciCatalog.Leaf, PciCatalog.LeafIndex)}. Any other index is
         * {@link DdlOutcome#REJECTED} and nothing is sent. The swap keeps the name and the attachment to the parent's
         * index. The caller anchors the result with {@link #anchorAfterLeafReindex}.
         */
        public DdlOutcome reindex(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index) {
            if (ended != null) {
                return ended;
            }
            Objects.requireNonNull(leaf, "leaf");
            Objects.requireNonNull(index, "index");
            if (!ownsForReindex(leaf, index)) {
                log.warn("event=pci_ddl_rejected op=reindex reason=not_leafs_own_index name={} valid={}",
                    index.name(), index.valid());
                return DdlOutcome.REJECTED;
            }
            return run("reindex", BUILD_LOCK_TIMEOUT, owner.buildStatementTimeout, index.name(), leaf, () -> {
                String sql = render(REINDEX_TEMPLATE, leaf.schema(), index.name());
                runReindex(sql);
            });
        }

        /**
         * Tell the pass which leaves it may vacuum: those of the catalog snapshot the caller is working from.
         * {@link #vacuum} refuses every other relation, and every leaf until this is called.
         */
        public void useSnapshot(PciCatalog.Snapshot snapshot) {
            Objects.requireNonNull(snapshot, "snapshot");
            Set<String> ids = new HashSet<>();
            for (PciCatalog.Leaf leaf : snapshot.leaves()) {
                ids.add(leaf.schema() + "." + leaf.name());
            }
            leafIds = Set.copyOf(ids);
        }

        /**
         * {@code VACUUM (ANALYZE)} of {@code leaf}, which must be a leaf of the snapshot this pass was given
         * ({@link #useSnapshot}) and never another table (RDR-230, the widened admin statement set). It runs after a
         * bulk-delete REINDEX, to reap what the deletes left. It holds a {@code ShareUpdateExclusiveLock} on the leaf
         * for its run, so autovacuum skips the leaf meanwhile; 5 s lock timeout, and the other statements' 30 minute
         * statement timeout.
         */
        public DdlOutcome vacuum(PciCatalog.Leaf leaf) {
            if (ended != null) {
                return ended;
            }
            Objects.requireNonNull(leaf, "leaf");
            if (leafIds == null || !leafIds.contains(leaf.schema() + "." + leaf.name())) {
                log.warn("event=pci_ddl_rejected op=vacuum reason=not_a_leaf_of_the_snapshot leaf={}.{}", leaf.schema(),
                    leaf.name());
                return DdlOutcome.REJECTED;
            }
            return run("vacuum", VACUUM_LOCK_TIMEOUT, OTHER_STATEMENT_TIMEOUT, leaf.name(), leaf, () -> {
                String sql = render(VACUUM_TEMPLATE, leaf.schema(), leaf.name());
                runVacuum(sql);
            });
        }

        /**
         * The REINDEX name guard: a parsed, valid index with the builder's name for this leaf and collection, exactly
         * what {@link #comment} accepts. The leaf's own HNSW index has the overload below.
         */
        static boolean ownsForReindex(PciCatalog.Leaf leaf, PciCatalog.Index index) {
            return ownsForComment(leaf, index);
        }

        /** The REINDEX guard for the leaf's own HNSW index: what {@code ownsForComment(Leaf, LeafIndex)} accepts. */
        static boolean ownsForReindex(PciCatalog.Leaf leaf, PciCatalog.LeafIndex index) {
            return ownsForComment(leaf, index);
        }

        /** {@link DdlOutcome#REJECTED} when {@code leaf} has no {@code collection} column, else {@code null}: go on to the name-predicate build. */
        private DdlOutcome nameColumnAbsent(PciCatalog.Leaf leaf) {
            boolean present = ctx.fetchExists(ctx.selectOne()
                .from(DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("a", "attrelid"))))
                .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n"))
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(leaf.schema()))
                .and(DSL.field(DSL.name("c", "relname"), String.class).eq(leaf.name()))
                .and(DSL.field(DSL.name("a", "attname"), String.class).eq("collection"))
                .and(DSL.field(DSL.name("a", "attnum"), Integer.class).gt(0))
                .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
            if (present) {
                return null;
            }
            log.warn("event=pci_ddl_rejected op=build reason=no_name_column leaf={}.{} detail=\"the leaf has no collection column; "
                + "only the id-predicate index is built\"", leaf.schema(), leaf.name());
            return DdlOutcome.REJECTED;
        }

        /** {@link DdlOutcome#STALE} when the leftover is valid or gone now, else {@code null}: go on to the DROP. */
        private DdlOutcome staleLeftover(PciCatalog.Leaf leaf, String name) {
            Boolean valid = ctx.select(DSL.field(DSL.name("i", "indisvalid"), Boolean.class))
                .from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
                .on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
                .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n"))
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(leaf.schema()))
                .and(DSL.field(DSL.name("c", "relname"), String.class).eq(name))
                .fetchOne(0, Boolean.class);
            if (valid == null) {
                log.info("event=pci_drop_skipped_stale reason=gone index={} leaf={}.{}", name, leaf.schema(),
                    leaf.name());
                return DdlOutcome.STALE;
            }
            if (valid) {
                log.warn("event=pci_drop_skipped_stale reason=valid_now index={} leaf={}.{} "
                    + "detail=\"the leftover became valid since the snapshot; nothing dropped\"", name, leaf.schema(),
                    leaf.name());
                return DdlOutcome.STALE;
            }
            return null;
        }

        private interface Ddl {
            void execute() throws SQLException;
        }

        private DdlOutcome run(String op, String lockTimeout, java.time.Duration statementTimeout, String indexName,
                               PciCatalog.Leaf leaf, Ddl statement) {
            return run(op, lockTimeout, statementTimeout, indexName, leaf, () -> null, statement);
        }

        /** As above; {@code precheck} runs on this session just before the statement and returns non-null to veto it. */
        private DdlOutcome run(String op, String lockTimeout, java.time.Duration statementTimeout, String indexName,
                               PciCatalog.Leaf leaf, java.util.function.Supplier<DdlOutcome> precheck,
                               Ddl statement) {
            long startedNanos = System.nanoTime();
            try {
                if (migrationHolds()) {
                    endForMigration();
                    return ended;
                }
                setSession("lock_timeout", lockTimeout);
                setSession("statement_timeout", statementTimeout.toMillis() + "ms");
                DdlOutcome veto = precheck.get();
                if (veto != null) {
                    return veto;
                }
                statement.execute();
            } catch (SQLException e) {
                return failed(op, indexName, leaf, e.getSQLState(), e);
            } catch (DataAccessException e) {
                return failed(op, indexName, leaf, e.sqlState(), e);
            }
            owner.noPrivilegeLogged = false;
            if (owner.state == BuilderState.NO_PRIVILEGE) {
                owner.state = BuilderState.OK;
            }
            log.info("event=pci_ddl_done op={} index={} leaf={}.{} took_ms={}", op, indexName, leaf.schema(),
                leaf.name(), (System.nanoTime() - startedNanos) / 1_000_000);
            return DdlOutcome.DONE;
        }

        private DdlOutcome failed(String op, String indexName, PciCatalog.Leaf leaf, String sqlState, Exception e) {
            if (INSUFFICIENT_PRIVILEGE.equals(sqlState)) {
                owner.state = BuilderState.NO_PRIVILEGE;
                if (!owner.noPrivilegeLogged) {
                    owner.noPrivilegeLogged = true;
                    log.warn("event=pci_builder_no_privilege op={} index={} leaf={}.{} user={} "
                        + "hint=\"the admin role cannot create or drop indexes on the leaf; nothing is built\"",
                        op, indexName, leaf.schema(), leaf.name(), owner.user);
                }
                ended = DdlOutcome.NO_PRIVILEGE;
                return ended;
            }
            log.warn("event=pci_ddl_failed op={} index={} leaf={}.{} sqlstate={} cause=\"{}\"", op, indexName,
                leaf.schema(), leaf.name(), sqlState, e.getMessage());
            // If the connection is gone (network, or terminated by the migrator) nothing more can run,
            // and the statement is not at fault.
            if (connectionLost(sqlState)) {
                return DdlOutcome.CONNECTION_LOST;
            }
            return "rebuild".equals(op) && REBUILD_BUSY_STATES.contains(sqlState) ? DdlOutcome.BUSY : DdlOutcome.FAILED;
        }

        private boolean migrationHolds() {
            // A failed read throws: unknown is not "not held", so it is never permission to run DDL.
            return SchemaMigrator.migrationLockHolderPid(ctx) >= 0;
        }

        private void endForMigration() {
            skippedForMigration = true;
            ended = DdlOutcome.SKIPPED_MIGRATION;
            log.info("event=pci_ddl_skipped reason=migration_in_progress key={}",
                SchemaMigrator.MIGRATION_ADVISORY_LOCK_KEY);
            close();
        }

        private void setSession(String name, String value) {
            ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val(name), DSL.val(value),
                DSL.inline(false))).fetch();
        }

        /** The text of one statement, rendered by the server: {@code format(template, args...)}. */
        private String render(String template, String... args) {
            var params = new org.jooq.Field<?>[args.length + 1];
            params[0] = DSL.val(template);
            for (int i = 0; i < args.length; i++) {
                params[i + 1] = DSL.val(args[i]);
            }
            return ctx.select(DSL.function("format", SQLDataType.CLOB, params)).fetchOne(0, String.class);
        }

        // SANCTIONED RAW (RDR-227, nexus-43ulx.16): CREATE INDEX CONCURRENTLY has no typed jOOQ form and cannot run
        // in a function or a transaction block. The text is rendered by format() with %I/%L on the server (render).
        private void runBuild(String sql) throws SQLException {
            try (java.sql.Statement st = conn.createStatement()) {
                st.execute(sql);
            }
        }

        // SANCTIONED RAW (RDR-227, nexus-43ulx.16): DROP INDEX CONCURRENTLY has no typed jOOQ form and cannot run in
        // a function or a transaction block. The text is rendered by format() with %I on the server (render).
        private void runDrop(String sql) throws SQLException {
            try (java.sql.Statement st = conn.createStatement()) {
                st.execute(sql);
            }
        }

        // SANCTIONED RAW (RDR-230, nexus-4lnn1.1.1): COMMENT ON INDEX has no typed jOOQ form. The text is rendered by
        // format() with %I/%L on the server (render), and the pass has already checked the name (ownsForComment).
        private void runComment(String sql) throws SQLException {
            try (java.sql.Statement st = conn.createStatement()) {
                st.execute(sql);
            }
        }

        // SANCTIONED RAW (RDR-230, nexus-4lnn1.1.10): REINDEX INDEX CONCURRENTLY has no typed jOOQ form and cannot run in a
        // function or a transaction block. The text is rendered by format() with %I on the server (render), and the pass
        // has already checked the name (ownsForReindex).
        private void runReindex(String sql) throws SQLException {
            try (java.sql.Statement st = conn.createStatement()) {
                st.execute(sql);
            }
        }

        // SANCTIONED RAW (RDR-230, nexus-4lnn1.1.10): VACUUM (ANALYZE) has no typed jOOQ form and cannot run in a function
        // or a transaction block. The text is rendered by format() with %I on the server (render), and the pass has
        // already checked that the relation is a leaf of its snapshot (vacuum).
        private void runVacuum(String sql) throws SQLException {
            try (java.sql.Statement st = conn.createStatement()) {
                st.execute(sql);
            }
        }

        /** The connection's network timeout in milliseconds, for tests. */
        int networkTimeoutMs() throws SQLException {
            return conn.getNetworkTimeout();
        }

        /** The session's current value of {@code name}, for tests. */
        String currentSetting(String name) {
            return ctx.select(DSL.function("current_setting", SQLDataType.VARCHAR, DSL.val(name)))
                .fetchOne(0, String.class);
        }

        /** Release the builder lock and close the connection. Safe to call twice. */
        @Override
        public void close() {
            if (conn == null) {
                return;
            }
            Connection c = conn;
            DSLContext context = ctx;
            conn = null;
            ctx = null;
            if (ended == null) {
                ended = DdlOutcome.INACTIVE;
            }
            try {
                context.select(DSL.function("pg_advisory_unlock", SQLDataType.BOOLEAN,
                    DSL.val(PCI_BUILDER_ADVISORY_LOCK_KEY))).fetchOne();
            } catch (DataAccessException e) {
                // Closing the connection releases it anyway.
                log.debug("event=pci_builder_unlock_failed cause=\"{}\"", e.toString());
            }
            closeQuietly(c);
        }
    }
}
