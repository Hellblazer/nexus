// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.P41DropGuard;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Objects;
import java.util.Properties;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), Phase B step 1: the engine pass, after the engine serves, that registers the irreversible drop move
 * ({@link P41DropMove#LABEL}) once every condition of the plan holds, and says which one does not when it refuses. It follows
 * {@link NameKeyDropPass}: the admin connection, one registering INSERT ({@link P41DropMove#registerIfAbsent}, {@code ON CONFLICT (label) DO NOTHING}),
 * the schema-migration lock yielded to, the same bounds, the same outcomes.
 *
 * <p><b>The conditions</b> ({@link P41DropConditions}, one {@link Cause} each) are read on the admin connection in the transaction that registers, after
 * {@link P41DropGuard#lockRegistration}: the rollback guards (the operator down-step and re-add, the vectors-068 rollbacks) take the same lock first and
 * look for the row, so a guard that saw no row cannot commit its DROP CONSTRAINTs after this registration, and the pass cannot read its conditions under
 * a down-step that has not committed. The lock wait is bounded ({@link #LOCK_TIMEOUT_MS}); a guard holding it ends the tick as {@link Outcome#FAILED} and
 * the next tick tries again. Every failing condition is a {@link Refusal} in {@link #lastRefusals()} (all of them are evaluated; the first one found does
 * not end the list), naming its cause and the thing at fault, and is logged once per boot (cause and detail), so an operator reads what to fix without a
 * line per tick.
 *
 * <p><b>The two build facts</b> ({@link Builds}) are constants compiled into the engine, read through the constructor: {@code NamePathRetired.PRESENT}
 * (P4.0 stage B) and the B3 requirements. <b>The arming setting</b> ({@link MoveArming}) is validated when the pass is built: a value that is neither on
 * nor off makes every tick refuse with {@link Cause#ARM_SETTING_INVALID}, because off is the dangerous direction and a typo must not read as "automatic".
 *
 * <p><b>Once the row exists</b>, however it got there, the pass is {@link Outcome#FINISHED} and later ticks open no connection (until the engine restarts).
 * A row already there is found before any condition is read: the conditions are about registering, and after the move completes several of them
 * (the name columns, their CHECKs and indexes) no longer hold by design.
 */
public final class P41DropPass implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(P41DropPass.class);

    /** The backend's {@code application_name}. */
    public static final String APPLICATION_NAME = "nexus-rdr229-p41-drop-pass";
    static final Duration PERIOD = Duration.ofSeconds(10);
    /** A tick that refused reads about forty catalog queries; the next one is this far off. */
    static final Duration REFUSED_POLL = Duration.ofMinutes(1);
    static final int STATEMENT_TIMEOUT_MS = 10_000;
    static final int LOCK_TIMEOUT_MS = 5_000;
    static final String SOCKET_TIMEOUT_SECONDS = "60";

    /** What one tick did. */
    public enum Outcome {
        /** Reserved for a pass that has nothing to read yet. */
        WAITING,
        /** A schema migration holds its lock, or the lock could not be read: nothing was registered. */
        MIGRATING,
        /** A condition fails ({@link #lastRefusals()} says which): nothing was registered. */
        REFUSED,
        /** This tick inserted the row. */
        REGISTERED,
        /** The row was already there (an earlier boot, a peer engine). */
        PRESENT,
        /** An earlier tick of this pass saw the row: nothing was done and no connection opened. */
        FINISHED,
        /** The database could not be reached, the registration lock was held past its bound, or a read failed: the next tick tries again. */
        FAILED
    }

    /** Why a tick registered nothing: one value per condition of the plan (design section 6 step 1 and the amendments that name Phase B). */
    public enum Cause {
        /** {@code nexus.rdr229_gate_latch} has no gate 3 row. */
        GATE3_NOT_LATCHED,
        /** {@code rdr229-name-key-drop} has no row, or none with {@code completed_at}. */
        NAME_KEY_DROP_INCOMPLETE,
        /** A changeset of {@code p35b-continue-changesets.txt} is not in {@code databasechangelog}; the detail names it. */
        P35B_CHANGESET_UNRECORDED,
        /** The engine does not carry P4.0 stage B ({@code NamePathRetired.PRESENT} is false). */
        NAME_PATH_NOT_RETIRED,
        /** The engine lacks the .34 B3 requirements (the completion check and the floor read column-aware): the build constant is absent. */
        B3_CONSTANT_ABSENT,
        /** The arming changeset is not in {@code databasechangelog}. */
        ARMING_CHANGESET_UNRECORDED,
        /** {@code NX_IRREVERSIBLE_MOVE_ARM_REQUIRED} is neither on nor off; the detail carries the message. */
        ARM_SETTING_INVALID,
        /** The deploy setting requires an arm row and {@code nexus.irreversible_move_arms} has none for the move. */
        ARM_ROW_ABSENT,
        /** {@code IdUniqueIndexPass.allValid} is false; the detail names the spec. */
        ID_UNIQUE_INDEX_NOT_VALID,
        /** {@code IdKeyIndexCensus.unsupported} is not empty; the detail names the key. */
        ID_KEY_INDEX_UNSUPPORTED,
        /** {@code NonUniqueTwinCensus.unsupported(P41_FULL)} is not empty; the detail names the index. */
        NON_UNIQUE_TWIN_MISSING,
        /** {@code idx_ta_tenant_by_source_id} is absent or not VALID. */
        TOPIC_ASSIGNMENTS_SOURCE_TWIN_NOT_VALID,
        /** A {@code pci_} index whose predicate names the collection by name has no VALID id-predicate index of the same collection. */
        PCI_NAME_INDEX_WITHOUT_ID_TWIN,
        /** The registry CHECK, or a P3.1 id CHECK of {@code p31-checks.tsv}, is not validated. */
        P31_CHECK_NOT_VALIDATED,
        /** A vectors-088 id CHECK of {@code p41-idnn-checks.tsv} is absent or NOT VALID. */
        IDNN_CHECK_ABSENT_OR_NOT_VALID,
        /** A W-B name-from-id trigger of one of the 15 tables is missing. */
        W_B_TRIGGER_MISSING,
        /** {@code rdr229-reembed-source-model} is not complete (it reads the columns step 4 drops). */
        REEMBED_MOVE_INCOMPLETE,
        /** The drop move's row exists, is not complete, and its {@code on_complete} does not carry the item 0 gate block ({@value P41DropBuilds#SETTING}): a row an older build registered, gated by nothing. Only for a row a worker can still run: a failed row, or one a later row supersedes, is not reported. */
        ROW_TEXT_LACKS_BUILDS_GATE
    }

    /** One failing condition: its cause, and the changeset, index, constraint, trigger, table or move that is at fault. */
    public record Refusal(Cause cause, String detail) { }

    /**
     * The two facts about the running build that are constants of the engine: {@code NamePathRetired.PRESENT} (P4.0 stage B, nexus-p2m1x.34) and the
     * .34 B3 requirements. Production passes the constants; a test passes false to plant their absence.
     */
    public record Builds(boolean namePathRetired, boolean b3Present) { }

    private final AdminConnection admin;
    private final String engineVersion;
    private final Builds builds;
    private final boolean armRequired;
    private final String armSettingError;   // null: the setting reads
    private final int lockTimeoutMs;
    private final Object passLock = new Object();
    private boolean finished;   // guarded by passLock
    private volatile List<Refusal> lastRefusals = List.of();
    private final Set<String> logged = new HashSet<>();   // guarded by passLock
    private ScheduledExecutorService scheduler;   // guarded by this

    /**
     * @param builds the build constants
     * @param armRequired the deploy setting ({@link MoveArming#armRequired()}): when true the pass also requires an arm row for {@link P41DropMove#LABEL}
     */
    public P41DropPass(AdminConnection admin, String engineVersion, Builds builds, boolean armRequired) {
        this(admin, engineVersion, builds, armRequired, null, LOCK_TIMEOUT_MS);
    }

    /**
     * As above, with the setting read from {@code env} now: a value that is neither on nor off is not thrown but kept, and every tick refuses with
     * {@link Cause#ARM_SETTING_INVALID} (the engine keeps serving; the drop is held until an operator fixes the deploy value). Production passes
     * {@code System::getenv}.
     */
    public P41DropPass(AdminConnection admin, String engineVersion, Builds builds, Function<String, String> env) {
        this(admin, engineVersion, builds, armRequiredOrFalse(env), armSettingError(env), LOCK_TIMEOUT_MS);
    }

    private P41DropPass(AdminConnection admin, String engineVersion, Builds builds, boolean armRequired, String armSettingError, int lockTimeoutMs) {
        this.admin = Objects.requireNonNull(admin, "admin");
        this.builds = Objects.requireNonNull(builds, "builds");
        P41DropMove.changesetId(engineVersion);   // refused now, not at the first tick
        this.engineVersion = engineVersion;
        this.armRequired = armRequired;
        this.armSettingError = armSettingError;
        this.lockTimeoutMs = lockTimeoutMs;
    }

    private static boolean armRequiredOrFalse(Function<String, String> env) {
        try {
            return MoveArming.armRequired(env);
        } catch (IllegalArgumentException e) {
            return false;
        }
    }

    private static String armSettingError(Function<String, String> env) {
        try {
            MoveArming.armRequired(env);
            return null;
        } catch (IllegalArgumentException e) {
            return e.getMessage();
        }
    }

    /**
     * The production pass, started: the build constants {@code namePathRetired} and {@code b3Present} (the caller reads them from the engine's
     * constants), the arming setting from the process environment. Never throws; null when it could not start.
     */
    public static P41DropPass startForEngine(AdminConnection admin, String engineVersion, Builds builds) {
        try {
            var pass = new P41DropPass(admin, engineVersion == null || engineVersion.isBlank() ? "dev" : engineVersion, builds, System::getenv);
            pass.start();
            return pass;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.error("event=p41_drop_pass_not_started cause=\"{}\"", e.toString(), e);
            return null;
        }
    }

    /** The build declaration this pass was given (what it reads as the engine's build). */
    public Builds builds() {
        return builds;
    }

    /** Starts the production schedule: the first tick at once, then {@link #PERIOD} after a tick that did not refuse and {@link #REFUSED_POLL} after one that did. Never throws into the executor. */
    public synchronized void start() {
        if (scheduler != null) {
            return;
        }
        scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "p41-drop-pass");
            t.setDaemon(true);
            return t;
        });
        scheduler.schedule(this::pacedTick, 0, TimeUnit.MILLISECONDS);
    }

    private void pacedTick() {
        Duration next = PERIOD;
        try {
            Outcome outcome = runOnce();
            if (outcome == Outcome.REFUSED) {
                next = REFUSED_POLL;
            } else if (outcome == Outcome.FINISHED) {
                return;   // the row exists: nothing more to do until the engine restarts
            }
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.warn("event=p41_drop_pass_failed cause=\"{}\"", e.toString());
        }
        synchronized (this) {
            if (scheduler != null) {
                try {
                    scheduler.schedule(this::pacedTick, next.toMillis(), TimeUnit.MILLISECONDS);
                } catch (java.util.concurrent.RejectedExecutionException closed) {
                    // close() shut the scheduler down between the check and the call
                }
            }
        }
    }

    @Override
    public synchronized void close() {
        if (scheduler != null) {
            scheduler.shutdownNow();
            scheduler = null;
        }
    }

    /** One tick, now. */
    public Outcome runOnce() {
        synchronized (passLock) {
            if (finished) {
                return Outcome.FINISHED;
            }
            Properties props = new Properties();
            props.setProperty("user", admin.user());
            props.setProperty("password", admin.password());
            props.setProperty("ApplicationName", APPLICATION_NAME);
            props.setProperty("connectTimeout", "10");
            props.setProperty("loginTimeout", "30");
            props.setProperty("socketTimeout", SOCKET_TIMEOUT_SECONDS);
            props.setProperty("tcpKeepAlive", "true");
            try (Connection conn = DriverManager.getConnection(admin.url(), props)) {
                conn.setAutoCommit(false);   // one transaction: the bounds are transaction-local, the registration lock is a transaction lock, and a close before the commit rolls back
                DSLContext ctx = DSL.using(conn, SQLDialect.POSTGRES);
                PgSession.setStatementAndLockBounds(ctx, STATEMENT_TIMEOUT_MS, lockTimeoutMs);
                boolean migrating;
                try {
                    migrating = SchemaMigrator.migrationLockHolderPid(ctx) >= 0;
                } catch (DataAccessException e) {
                    log.warn("event=p41_drop_pass_skipped reason=migration_lock_unread cause=\"{}\"", e.toString());
                    return Outcome.MIGRATING;
                }
                if (migrating) {
                    log.info("event=p41_drop_pass_skipped reason=migration_in_progress key={}", SchemaMigrator.MIGRATION_ADVISORY_LOCK_KEY);
                    return Outcome.MIGRATING;
                }
                int rowState = P41DropConditions.moveState(ctx, P41DropMove.LABEL);
                if (rowState == 1 && aWorkerWillRunTheRow(ctx) && !rowTextCarriesTheBuildsGate(ctx)) {
                    // registerIfAbsent is ON CONFLICT DO NOTHING: a row a build without the gate registered keeps its text for ever, and its worker runs that
                    // text. The pass does not call that row armed; it says so, every boot, until an operator supersedes it (runbook, "a row registered before the gate").
                    List<Refusal> refusals = List.of(new Refusal(Cause.ROW_TEXT_LACKS_BUILDS_GATE, P41DropMove.LABEL
                        + " exists and is not complete, and its on_complete does not carry the item 0 gate block (" + P41DropBuilds.SETTING + "): no worker's build is checked before it runs"));
                    lastRefusals = refusals;
                    logRefusals(refusals);
                    conn.rollback();
                    return Outcome.REFUSED;
                }
                if (rowState != 0) {
                    finished = true;   // the row exists, by an earlier boot or a peer engine
                    lastRefusals = List.of();
                    return Outcome.PRESENT;
                }
                P41DropGuard.lockRegistration(ctx);   // before the conditions: a down-step that has not committed is waited for, and one that has is read
                List<Refusal> refusals = P41DropConditions.evaluate(ctx, builds, armRequired, armSettingError);
                lastRefusals = refusals;
                if (!refusals.isEmpty()) {
                    logRefusals(refusals);
                    conn.rollback();
                    return Outcome.REFUSED;
                }
                boolean inserted = P41DropMove.registerIfAbsent(ctx, engineVersion);
                conn.commit();
                finished = true;
                if (inserted) {
                    log.info("event=p41_drop_registered label={} engine_version={}", P41DropMove.LABEL, engineVersion);
                }
                return inserted ? Outcome.REGISTERED : Outcome.PRESENT;
            } catch (SQLException | DataAccessException e) {
                log.warn("event=p41_drop_pass_failed cause=\"{}\"", e.toString());
                return Outcome.FAILED;
            }
        }
    }

    /**
     * Whether a worker can still run the drop row's text: the row is not complete, not failed and no other row's {@code supersedes} names it (the worker's own
     * open set, {@code DataMoveRegistry}). A paused row counts: a pause is a hold and {@code paused_at = NULL} resumes it. A failed or superseded row is never
     * retried, so its text is not a risk and replacing the row is how an operator clears the refusal (runbook).
     */
    private static boolean aWorkerWillRunTheRow(DSLContext ctx) {
        var m = dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
        var r = ctx.select(m.FAILED_AT).from(m).where(m.LABEL.eq(P41DropMove.LABEL)).fetchOne();
        if (r == null || r.value1() != null) {
            return false;
        }
        return !ctx.fetchExists(m, m.SUPERSEDES.eq(P41DropMove.LABEL));
    }

    /** Whether the stored {@code on_complete} of the drop move's row carries the item 0 gate block of {@code p41-drop-on-complete.sql} exactly (a comment that names the setting does not count; the text is what every worker runs). */
    private static boolean rowTextCarriesTheBuildsGate(DSLContext ctx) {
        String text = ctx.select(dev.nexus.service.jooq.nexus.Tables.DATA_MOVES.ON_COMPLETE).from(dev.nexus.service.jooq.nexus.Tables.DATA_MOVES)
            .where(dev.nexus.service.jooq.nexus.Tables.DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(dev.nexus.service.jooq.nexus.Tables.DATA_MOVES.ON_COMPLETE);
        String gate = P41DropBuilds.gateBlock(P41DropMove.onComplete());
        return text != null && gate != null && text.contains(gate);
    }

    /** One WARN per cause and detail per boot; the later ticks that find the same thing log nothing. */
    private void logRefusals(List<Refusal> refusals) {
        for (Refusal r : refusals) {
            if (logged.add(r.cause() + "|" + r.detail())) {
                log.warn("event=p41_drop_refused cause={} detail=\"{}\"", r.cause(), r.detail().replace('"', '\''));
            }
        }
    }

    /** The conditions that failed on the last tick, in {@link Cause} order; empty after a tick that registered or found the row. */
    public List<Refusal> lastRefusals() {
        return lastRefusals;
    }
}
