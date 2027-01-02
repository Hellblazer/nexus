// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.AdminDdlSession;
import dev.nexus.service.db.BackendReaper;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.log.SecretMask;
import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import org.jooq.DSLContext;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.SQLException;
import java.time.Clock;
import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.function.Function;

/**
 * nexus-f3yqd.2.13 (RDR-246 Step 4, The move worker steps 1 and 2): the engine thread that works the open moves of
 * {@code nexus.data_moves}, oldest {@code registered_at} first, one move at a time.
 *
 * <p>Each pass over a move: grants and checks ({@link MovePreflight}), then, for each tenant on a dedicated autocommit
 * connection ({@link CallConnection}), a session-level {@code SET nexus.tenant}, a CALL of dml_utils'
 * entry point ({@link EntryPoint}: {@code run_migration_chunks}, or the committing procedure of an older library;
 * threads 1, the move's chunk size and {@code sleep_ms}) and a {@code RESET}. A
 * table with a tenant column and row-level security on has a run per tenant ({@code dml_utils_owner}'s boundary scan is
 * bound by the policy even where the admin session, the table's owner, is not). A table with no tenant column or with row
 * security off has one run, labelled by the move: a tenant setting would change nothing, and a run per tenant would
 * process every row once per tenant. A
 * driving table list-partitioned by model and then by tenant ({@code nexus.chunks}) is never run partition-wise: it is run
 * once per leaf that holds the tenant's rows, with the leaf as a plain driving table and the run named
 * {@code <label>/<tenant>/<leaf>} ({@link LeafCatalog}); no tenant's session ever names another tenant's leaf. A run left
 * incomplete (an engine stop, a lost connection) resumes at the next pass: the same label is CALLed again and dml_utils
 * continues at the first unprocessed chunk.
 *
 * <p>The move's row is read again at the start of its turn and before each CALL, so a pause, a superseding row, a failure
 * or a completion set meanwhile takes effect there; a CALL already in flight runs to its end.
 *
 * <p>Every way a pass can stop goes through {@link FailureHandler} and what follows the runs through {@link MoveFinisher};
 * those are the failure-class and verification beads' to extend. A move that cannot proceed is reported {@code blocked:}
 * with the reason and the worker goes on to the next open move, coming back after {@link Settings#blockedRetry()}.
 *
 * <p><b>Never takes the engine down.</b> {@link #start} runs a daemon thread whose loop catches everything but a
 * {@link VirtualMachineError}, and a surprise in one move's pass is that move's failure and leaves the others to run.
 * {@code Main} starts the worker inside its own guard. The registry is read on the admin connection only:
 * {@code nexus_svc} holds no grant on {@code nexus.data_moves}, and nothing here borrows a serving connection.
 *
 * <p><b>One worker per database.</b> {@code EngineSingletonLock} keeps a second engine out, so when this worker starts, a
 * backend named {@code nexus-data-move-<other nonce>} is an orphan of a hard-killed engine (a coordinator mid-CALL does
 * not notice its client died) and is ended.
 */
public final class DataMoveWorker implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(DataMoveWorker.class);

    /** The bounds the registry's CHECK puts on {@code sleep_ms}; {@code NX_DATA_MOVE_SLEEP_MS} is clamped to them. */
    public static final int MIN_SLEEP_MS = 0;
    public static final int MAX_SLEEP_MS = 60_000;

    /** The engine setting that overrides every move's {@code sleep_ms} for this environment. */
    public static final String SLEEP_ENV = "NX_DATA_MOVE_SLEEP_MS";

    /**
     * The engine setting for how many dml_utils workers (pg_background chunk workers) run a move's chunks at once. Read only
     * by a local engine ({@link #LOCAL_ENV} is {@code 1}); a managed engine ignores it and runs one worker, as it always has.
     */
    public static final String THREADS_ENV = "NX_DATA_MOVE_THREADS";

    /** The variable the local supervisor sets on the engine it spawns ({@code NexusService.ENGINE_LOCAL_ENV}); a managed engine never has it. */
    public static final String LOCAL_ENV = "NX_ENGINE_LOCAL";

    /** The worker counts {@link #THREADS_ENV} may name; a value outside is clamped, one that is not a number is ignored. */
    public static final int MIN_THREADS = 1;
    public static final int MAX_THREADS = 4;

    /** Every backend this worker opens is named with this prefix, then the engine's boot nonce. */
    static final String APPLICATION_NAME_PREFIX = "nexus-data-move-";

    /**
     * @param pollInterval how long the worker idles between passes over the open moves
     * @param blockedRetry the least a blocked move waits before its next pass; the row's backoff ({@link MoveRetryPolicy}) is
     *                     applied as well, and is longer from the first retry
     * @param sleepOverrideMs {@code NX_DATA_MOVE_SLEEP_MS} clamped to the registry's bounds, or null when unset
     * @param threadsOverride {@code NX_DATA_MOVE_THREADS} clamped to {@value #MIN_THREADS} through {@value #MAX_THREADS}, read on a
     *                        local engine only; null on a managed engine, which runs one worker per CALL and leaves a run's
     *                        stored worker count alone
     */
    public record Settings(Duration pollInterval, Duration blockedRetry, Integer sleepOverrideMs, Integer threadsOverride) {

        public Settings {
            Objects.requireNonNull(pollInterval, "pollInterval");
            Objects.requireNonNull(blockedRetry, "blockedRetry");
            if (sleepOverrideMs != null) {
                sleepOverrideMs = clampSleep(sleepOverrideMs);
            }
        }

        /** A worker with no thread override: one worker per CALL. */
        public Settings(Duration pollInterval, Duration blockedRetry, Integer sleepOverrideMs) {
            this(pollInterval, blockedRetry, sleepOverrideMs, null);
        }

        public static Settings of(Integer sleepOverrideMs) {
            return new Settings(Duration.ofSeconds(10), Duration.ofSeconds(30), sleepOverrideMs, null);
        }

        /** The settings an engine boots with: the overrides from {@link #SLEEP_ENV} and {@link #THREADS_ENV}, clamped; a value that is not a number is ignored. */
        public static Settings fromEnv(Function<String, String> env) {
            return new Settings(Duration.ofSeconds(10), Duration.ofSeconds(30), sleepFromEnv(env), threadsFromEnv(env));
        }

        /**
         * The worker count a local engine runs a move's chunks on: {@link #THREADS_ENV} clamped to {@value #MIN_THREADS} through
         * {@value #MAX_THREADS}, and {@value #MIN_THREADS} for a value that is absent, blank or not a whole number (each logged as
         * {@code event=data_move_threads}). Null on an engine that is not local ({@link #LOCAL_ENV} is not {@code 1}), whatever the
         * variable says: a managed engine runs one worker and leaves a run's stored count alone, as before.
         */
        static Integer threadsFromEnv(Function<String, String> env) {
            String local = env.apply(LOCAL_ENV);
            String raw = env.apply(THREADS_ENV);
            if (local == null || !local.strip().equals("1")) {
                if (raw != null && !raw.isBlank()) {
                    log.info("event=data_move_threads_ignored value=\"{}\" reason=\"not a local engine\"", raw);
                }
                return null;
            }
            if (raw == null || raw.isBlank()) {
                log.info("event=data_move_threads applied={} reason=\"{} is not set\"", MIN_THREADS, THREADS_ENV);
                return MIN_THREADS;
            }
            try {
                long parsed = Long.parseLong(raw.strip());
                int clamped = (int) Math.max(MIN_THREADS, Math.min(MAX_THREADS, parsed));
                if (clamped != parsed) {
                    log.warn("event=data_move_threads_clamped requested={} applied={}", parsed, clamped);
                } else {
                    log.info("event=data_move_threads applied={}", clamped);
                }
                return clamped;
            } catch (NumberFormatException e) {
                log.warn("event=data_move_threads_ignored value=\"{}\" reason=\"not an integer\" applied={}", raw, MIN_THREADS);
                return MIN_THREADS;
            }
        }

        private static Integer sleepFromEnv(Function<String, String> env) {
            String raw = env.apply(SLEEP_ENV);
            if (raw == null || raw.isBlank()) {
                return null;
            }
            try {
                long parsed = Long.parseLong(raw.strip());
                int clamped = clampSleep(parsed);
                if (clamped != parsed) {
                    log.warn("event=data_move_sleep_override_clamped requested={} applied={}", parsed, clamped);
                }
                return clamped;
            } catch (NumberFormatException e) {
                log.warn("event=data_move_sleep_override_ignored value=\"{}\" reason=\"not an integer\"", raw);
                return null;
            }
        }

        static int clampSleep(long ms) {
            return (int) Math.max(MIN_SLEEP_MS, Math.min(MAX_SLEEP_MS, ms));
        }
    }

    /**
     * The worker count for one CALL: the setting, held to the {@code max_worker_processes} slots free now less one (a chunk worker
     * is a background worker, and so is a parallel index build's; the coordinator needs a slot of its own to record a failure or
     * mark a run cancelled while every chunk worker is in flight), and never below 1 (the preflight has already refused a pass
     * with no free slot).
     */
    static int effectiveThreads(int configured, int freeSlots) {
        return Math.max(1, Math.min(configured, freeSlots - 1));
    }

    /**
     * What {@code pg_background_launch} says when the postmaster had no slot to give (pg_background.c v2.0.5, an extension with
     * no translations). A worker that got a slot and exited before publishing its pid raises the same SQLSTATE, 53000, with
     * "could not start background process" (nexus-qouqu.1.18): the message is what tells them apart.
     */
    static final String NO_FREE_SLOT_MESSAGE = "could not register background process";

    /** Whether a failure is a launch that obtained no background worker slot. */
    static boolean noFreeSlot(SQLException raised) {
        return raised instanceof org.postgresql.util.PSQLException pg && "53000".equals(pg.getSQLState())
            && pg.getServerErrorMessage() != null && NO_FREE_SLOT_MESSAGE.equals(pg.getServerErrorMessage().getMessage());
    }

    /**
     * Whether a CALL's failure is a full pool of background worker slots that cost nothing: a launch found no slot
     * ({@link #noFreeSlot}), no chunk worker recorded an error of its own, and more chunks were done when it ended than when it began.
     * Such a pass moved the run forward; counting it a retry would double the backoff (30, 60, 120, 240 s) for a move that is
     * making headway. Nothing else is this: a worker that exited at its start (53000 as well), a full disk (53100), an out of
     * memory (53200) and too many connections (53300) take the ordinary failure path and count.
     *
     * <p>{@code nx upgrade} stops waiting for a progress signature that stands still for 150 s. A busy pass changes it: the done
     * count rises, and the move's state goes from blocked to working and back. The public text stays the same.
     */
    static boolean slotsBusyWithProgress(SQLException raised, boolean workerErrorsRecorded, long doneBefore, long doneAfter) {
        return noFreeSlot(raised) && !workerErrorsRecorded && doneAfter > doneBefore;
    }

    /**
     * The reason of a busy pass. It carries {@link MoveReasons}' phrase for a wait on a background worker slot, so the public form
     * (what the status and the client read) is that phrase and nothing else; the chunk counts stay in the engine's own text.
     */
    static String slotsBusyText(String runLabel, long done, long total) {
        return "waiting for a background worker slot: " + done + " of " + total + " chunks of run " + runLabel + " done; retrying";
    }

    /**
     * The moves a local engine may run on more than one dml_utils worker. dml_utils hands each chunk to its own worker, in its
     * own transaction, so with {@code i_threads} above 1 chunks overlap in time: a move is safe only when a chunk's result does not
     * depend on rows another chunk writes. Each move here was read for that, in its registered template:
     * <ul>
     * <li>the {@code rdr229-stamp-*} moves (changeset vectors-070, one per table, and the {@code -rerun-N} copies
     *     {@code nexus.rdr229_restamp} registers with the same template): {@code UPDATE <table> SET <id> = COALESCE(t.<id>, (SELECT
     *     cc.collection_id FROM nexus.catalog_collections cc WHERE ...)) WHERE <id> IS NULL AND ... AND <chunking_clause>}. A chunk
     *     reads the row it writes and other rows' {@code collection_id} in {@code nexus.catalog_collections} (the one over
     *     {@code catalog_collections} itself writes {@code superseded_by_id} from them), and nothing updates a {@code collection_id}
     *     once the row is inserted, so no chunk reads what another chunk writes;</li>
     * <li>{@code rdr229-quarantine-origin-id} (vectors-082): the same shape over {@code nexus.chunks}, writing that row's
     *     {@code collection_id} and {@code metadata} from {@code nexus.catalog_collections} only.</li>
     * </ul>
     * Not here: {@code rdr229-reown-repo-stems-from-curator}, whose header documents that a chunk reads what an earlier chunk
     * wrote, and every move not read. Any other move runs one worker, and a run's stored worker count is left alone.
     *
     * <p>One copy is out as well: a {@code -rerun-N} of {@code rdr229-stamp-catalog_documents} writes
     * {@code physical_collection_id}, and from vectors-078-4 the trigger {@code catalog_documents_owner_to_collection} fires on
     * that update and updates {@code nexus.catalog_collections} rows that other chunks' rows share ({@link #SINGLE_WORKER_RERUNS}).
     */
    static final Set<String> THREADED_MOVES = Set.of(
        "rdr229-stamp-catalog_collections", "rdr229-stamp-catalog_documents", "rdr229-stamp-chash_remap",
        "rdr229-stamp-pdf_pipeline", "rdr229-stamp-reembed_jobs", "rdr229-stamp-canary_query_ring",
        "rdr229-stamp-document_aspects", "rdr229-stamp-document_highlights", "rdr229-stamp-taxonomy_meta",
        "rdr229-stamp-topics", "rdr229-stamp-chunk_orphaned_at", "rdr229-stamp-taxonomy_centroids",
        "rdr229-stamp-catalog_document_chunks", "rdr229-stamp-topic_assignments", "rdr229-stamp-aspect_extraction_queue",
        "rdr229-stamp-chunks", "rdr229-quarantine-origin-id");

    private static final String RERUN = "-rerun-";

    /** The listed moves whose {@code -rerun-N} copies run one worker (see {@link #THREADED_MOVES}). */
    static final Set<String> SINGLE_WORKER_RERUNS = Set.of("rdr229-stamp-catalog_documents");

    /** Whether {@code label} is a move on {@link #THREADED_MOVES}, or a {@code -rerun-N} copy of one not on {@link #SINGLE_WORKER_RERUNS}. */
    static boolean threadSafeMove(String label) {
        if (label == null) {
            return false;
        }
        if (THREADED_MOVES.contains(label)) {
            return true;
        }
        int at = label.lastIndexOf(RERUN);
        if (at <= 0 || !THREADED_MOVES.contains(label.substring(0, at)) || SINGLE_WORKER_RERUNS.contains(label.substring(0, at))) {
            return false;
        }
        String n = label.substring(at + RERUN.length());
        return !n.isEmpty() && n.chars().allMatch(c -> c >= '0' && c <= '9');
    }

    private final AdminConnection admin;
    private final DmlUtilsInstaller installer;
    private final Settings settings;
    private final String applicationName;
    private final Clock clock;
    private final MoveStates states;
    private final FailureHandler failures;
    private final MoveFinisher finisher;
    /** Whether this engine holds the one-engine-per-database lock; orphans are ended only when it does. */
    private final boolean singletonLockHeld;
    private volatile boolean stopped;
    /** Test seam: runs between opening the call connection and publishing it, where a stop can slip through. */
    Runnable afterConnectionOpenedHook;
    /** Test seam: runs before a move's admin session is opened; it may throw what the open throws (a {@code Refused}). */
    Runnable beforeSessionOpenHook;
    /** Test seam: runs after a CALL has returned and the call connection is clean, before the run's row is read again. */
    Runnable afterCallHook;
    /** Bound a stall, not the duration of a whole migration. A test shortens this interval. */
    Duration progressLimit = Duration.ofMinutes(5);
    java.util.function.Consumer<CallConnection> stallCancel = CallConnection::cancel;
    /**
     * How long a background worker may go on after no CALL supervises it ({@link PriorWorkerSweep}, nexus-qouqu.1.18),
     * counted from when this process first sees it so: right after the CALL failed, or at the first pass after a restart.
     * Past it the move that owns a chunk worker needs an operator, and the worker is ended only once one lock wait of its
     * own has lasted {@link #priorWorkerLockWait}.
     * Twice the progress limit. A test shortens it.
     */
    Duration priorWorkerBound = Duration.ofMinutes(10);
    /** How old one lock wait of a chunk worker past its bound must be, by the database's clock, before the worker is ended. */
    Duration priorWorkerLockWait = Duration.ofSeconds(60);
    /** Test seam: runs after the CALL's worker count is settled and just before the CALL; slots taken here are gone when it launches. */
    Runnable beforeCallHook;
    /** Test seam: which moves may run on more than one worker; production reads {@link #threadSafeMove}. */
    volatile java.util.function.Predicate<String> threadedMoves = DataMoveWorker::threadSafeMove;

    /** The reads and writes a CALL starts with to settle its run's worker count and throttle; a test replaces them to make one fail. */
    interface RunTuning {
        int freeSlots(DSLContext ctx);

        void setThreads(DSLContext ctx, String runLabel, int threads);

        void setSleepMs(DSLContext ctx, String runLabel, int sleepMs);
    }

    static final RunTuning DEFAULT_TUNING = new RunTuning() {
        @Override
        public int freeSlots(DSLContext ctx) {
            return MovePreflight.freeWorkerSlots(ctx);
        }

        @Override
        public void setThreads(DSLContext ctx, String runLabel, int threads) {
            DataMoveRuns.setThreads(ctx, runLabel, threads);
        }

        @Override
        public void setSleepMs(DSLContext ctx, String runLabel, int sleepMs) {
            DataMoveRuns.setSleepMs(ctx, runLabel, sleepMs);
        }
    };

    volatile RunTuning tuning = DEFAULT_TUNING;
    /**
     * Runs when a move is recorded complete ({@code completed_at}), on the worker's thread: the completion check re-reads then
     * (RDR-229 P3.1, {@link CompletionBootWork#onMoveCompleted}). It must not block; a throw is logged and goes no further.
     */
    private volatile Runnable onMoveCompleted = () -> { };
    private volatile Thread loop;
    private volatile CallConnection callConnection;
    /** The one admin session the registry is read on, kept between cycles; guarded by {@code registryLock}. */
    private AdminDdlSession registrySession;
    private final Object registryLock = new Object();
    /** The last registry read failure that was logged, so one that repeats every cycle is logged once. */
    private String lastRegistryError;
    // Each repair has its own transaction. A locked swap must never stall the rest of the open list.
    private final Set<String> pendingSwapRepairs = new HashSet<>(List.of("chunks", "taxonomy_centroids"));
    /** nexus-hnpy4: the lock-wait text of a pending swap or adoption row an earlier release registered is replaced once ({@link LockWaitTextUpgrade}). */
    private boolean pendingLockWaitUpgrade = true;
    /** nexus-qouqu.1.18: the background workers no CALL supervises; touched on the worker thread only. */
    final PriorWorkerSweep priorWorkers;
    /** Set once the skipped orphan reaping has been logged. */
    private boolean orphansSkipLogged;

    DataMoveWorker(AdminConnection admin, DmlUtilsInstaller installer, Settings settings, String applicationName,
                   Clock clock, MoveStates states, FailureHandler failures, MoveFinisher finisher,
                   boolean singletonLockHeld) {
        this.singletonLockHeld = singletonLockHeld;
        this.admin = Objects.requireNonNull(admin, "admin");
        this.installer = Objects.requireNonNull(installer, "installer");
        this.settings = Objects.requireNonNull(settings, "settings");
        this.applicationName = Objects.requireNonNull(applicationName, "applicationName");
        this.clock = Objects.requireNonNull(clock, "clock");
        this.states = Objects.requireNonNull(states, "states");
        this.failures = Objects.requireNonNull(failures, "failures");
        this.finisher = Objects.requireNonNull(finisher, "finisher");
        this.priorWorkers = new PriorWorkerSweep(clock, states, applicationName + "-call");
    }

    /**
     * The worker an engine boots with: system clock, the in-memory {@link MoveStates} the doctor line reads, and the
     * pass-and-stop failure handling the failure-class bead replaces, and the verifying finisher.
     *
     * @param engineApplicationName the engine pool's per-boot application name ({@code BackendReaper.newApplicationName});
     *                              its nonce names this worker's connections
     * @param singletonLockHeld     whether the engine holds {@code EngineSingletonLock} (it does not when the operator opted
     *                              out or a pooler is configured); without it a backend of another nonce may be a LIVE
     *                              engine's, so none is ended
     */
    public static DataMoveWorker create(AdminConnection admin, DmlUtilsInstaller installer, Settings settings,
                                        String engineApplicationName, boolean singletonLockHeld) {
        return create(admin, installer, settings, engineApplicationName, singletonLockHeld, new P41DropPass.Builds(false, false));
    }

    /**
     * As above, declaring what this engine's build carries ({@link P41DropPass.Builds}: the same two constants the registration pass reads). The RDR-229
     * P4.1 drop move runs only on a worker whose build declares both ({@link P41DropBuilds}); the five-argument form declares neither, so it never runs it.
     */
    public static DataMoveWorker create(AdminConnection admin, DmlUtilsInstaller installer, Settings settings,
                                        String engineApplicationName, boolean singletonLockHeld, P41DropPass.Builds builds) {
        String nonce = BackendReaper.bootNonce(engineApplicationName);
        String name = APPLICATION_NAME_PREFIX + nonce;
        SecretMask.add(admin.password());   // the credential this worker connects with stays out of what it reports (Main has added it)
        return new DataMoveWorker(admin, installer, settings, name, Clock.systemUTC(),
            new MoveStates(Clock.systemUTC()), new DataMoveFailureHandler(admin, name, Clock.systemUTC()),
            new VerifyingFinisher(builds), singletonLockHeld);
    }

    /** Sets what runs when a move is recorded complete; see the field. A null clears it. */
    public void onMoveCompleted(Runnable listener) {
        this.onMoveCompleted = listener == null ? () -> { } : listener;
    }

    /**
     * True while a move gate 2 stands on ({@link ChunkFamily#waitsForNameBuilds}) has recently deferred its completion for a build in flight
     * (nexus-hnpy4). The PCI reconciler starts no new name build while it is ({@code PciReconciler.holdNameBuildsWhen}), so the move completes once the
     * build it waits for ends, not after the whole serial pass.
     */
    public boolean completionWaitingOnBuilds() {
        return finisher instanceof VerifyingFinisher v && v.buildWait.deferredRecently(ChunkFamily::waitsForNameBuildsLabel);
    }

    /** The worker's in-memory view of its moves. */
    public MoveStates states() {
        return states;
    }

    /** The name of this worker's connections: the prefix a sibling that reads for it ({@link MoveBootWork}) names its own with. */
    public String applicationName() {
        return applicationName;
    }

    /** Starts the worker thread. A second call does nothing. */
    public synchronized void start() {
        if (loop != null || stopped) {
            return;
        }
        Thread t = new Thread(this::run, "data-move-worker");
        t.setDaemon(true);
        loop = t;
        t.start();
        log.info("event=data_move_worker_started");
    }

    /**
     * Stops the worker: no further pass starts and no CALL starts after the flag is set, and a CALL in flight is cancelled at
     * the server (the run resumes at the next boot, from the first unprocessed chunk). The cancel is bounded by 2 s
     * ({@code cancelSignalTimeout}); the thread ends once the CALL has raised.
     */
    public void stop() {
        stopped = true;
        Thread t = loop;
        if (t != null) {
            t.interrupt();
        }
        CallConnection c = callConnection;
        if (c != null) {
            c.cancel();
        }
        finisher.cancelInFlight();   // a completion statement (a validation with no statement bound) ends too; the next boot redoes it
    }

    /** Waits for the worker thread to end after {@link #stop}; true when it has (or was never started). */
    public boolean awaitStopped(Duration timeout) throws InterruptedException {
        Thread t = loop;
        if (t == null) {
            return true;
        }
        t.join(timeout.toMillis());
        return !t.isAlive();
    }

    @Override
    public void close() {
        stop();
        closeConnection();
        closeRegistry();
    }

    private void run() {
        try {
            try {
                terminateOrphans();
            } catch (RuntimeException e) {
                log.warn("event=data_move_orphans_not_ended cause=\"{}\"", FailureHandler.oneLine(e.toString()));
            }
            while (!stopped) {
                try {
                    runCycle();
                } catch (VirtualMachineError e) {
                    throw e;
                } catch (Throwable t) {
                    log.error("event=data_move_cycle_failed cause=\"{}\"", FailureHandler.oneLine(t.toString()), t);
                }
                try {
                    Thread.sleep(idleMillis());
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        } finally {
            closeConnection();
            closeRegistry();
            log.info("event=data_move_worker_stopped");
        }
    }

    /** While the boot floor is closed the worker looks for work this often, whatever {@link Settings#pollInterval()} says (RDR-229 P4.0). */
    static final long HURRY_POLL_MS = 1_000;

    private volatile java.util.function.BooleanSupplier hurry = () -> false;

    /**
     * Idles at most {@value #HURRY_POLL_MS} ms between passes while {@code hurry} is true. {@code Main} passes "the boot floor is closed": a fresh
     * install's chain to the floor is a series of moves each registered by a pass and finished by this worker, so a 10 s idle between passes is paid
     * at every link (measured 103 s end to end on production schedules). A pass over the open moves is one registry read; a blocked or backed-off move
     * keeps its own retry delay ({@link Settings#blockedRetry()}, {@link MoveRetryPolicy}), so this does not retry a failing move faster.
     */
    public void hurryWhile(java.util.function.BooleanSupplier hurry) {
        this.hurry = Objects.requireNonNull(hurry);
    }

    private long idleMillis() {
        long idle = settings.pollInterval().toMillis();
        try {
            return hurry.getAsBoolean() ? Math.min(idle, HURRY_POLL_MS) : idle;
        } catch (RuntimeException e) {
            return idle;
        }
    }

    /**
     * Ends every backend a data-move worker of another boot left: its application name begins with
     * {@value #APPLICATION_NAME_PREFIX} and does not begin with this worker's own. Safe because the engine singleton lock
     * allows one engine per database, so such a backend belongs to an engine that is gone; a coordinator mid-CALL does not
     * notice that its client died, and would run beside the CALL the next boot starts for the same label.
     *
     * @return how many backends were signalled
     */
    int terminateOrphans() {
        if (!singletonLockHeld) {
            if (!orphansSkipLogged) {
                orphansSkipLogged = true;
                log.warn("event=data_move_orphans_skipped reason=\"the engine holds no singleton lock, so a backend of "
                    + "another boot may be a live engine's\"");
            }
            return 0;
        }
        try (AdminDdlSession session = openSession("nexus", "data_moves")) {
            var pid = DSL.field(DSL.name("pid"), Integer.class);
            var name = DSL.field(DSL.name("application_name"), String.class);
            var rows = session.ctx().select(pid, name,
                    DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, pid))
                .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                .where(DSL.condition(DSL.function("starts_with", SQLDataType.BOOLEAN, name,
                    DSL.val(APPLICATION_NAME_PREFIX))))
                .and(DataMoveOrphans.ours())
                .and(DSL.not(DSL.condition(DSL.function("starts_with", SQLDataType.BOOLEAN, name,
                    DSL.val(applicationName)))))
                .and(pid.ne(DSL.function("pg_backend_pid", SQLDataType.INTEGER)))
                .fetch();
            for (var r : rows) {
                log.warn("event=data_move_orphan_ended pid={} application_name=\"{}\"", r.value1(), r.value2());
            }
            return rows.size();
        }
    }

    /**
     * One pass over the open moves, in order. A paused move is reported and skipped; a blocked move waits out its retry; a
     * move whose runs are all complete, or that failed, is left alone. Package-visible for tests, which drive passes
     * themselves.
     *
     * @return how many moves were worked
     */
    int runCycle() {
        List<DataMove> open;
        List<String> superseded;
        try {
            for (var it = pendingSwapRepairs.iterator(); it.hasNext();) {
                String table = it.next();
                try {
                    SwapVerificationUpgrade.run(registry().ctx(), table);
                    it.remove();
                } catch (RuntimeException e) {
                    closeRegistry();
                    log.warn("event=data_move_swap_repair_deferred table={} cause={}", table, FailureHandler.oneLine(e.toString()));
                }
            }
            if (pendingLockWaitUpgrade) {
                try {
                    LockWaitTextUpgrade.run(registry().ctx());
                    pendingLockWaitUpgrade = false;
                } catch (RuntimeException e) {
                    closeRegistry();
                    log.warn("event=data_move_lock_wait_text_upgrade_deferred cause={}", FailureHandler.oneLine(e.toString()));
                }
            }
            open = onRegistry(DataMoveRegistry::openMoves);
            superseded = onRegistry(DataMoveRegistry::supersededLabels);
        } catch (RuntimeException e) {
            String cause = FailureHandler.oneLine(e.toString());
            if (!cause.equals(lastRegistryError)) {
                log.warn("event=data_move_registry_unreadable cause=\"{}\"", cause);
                lastRegistryError = cause;
            }
            return 0;
        }
        lastRegistryError = null;
        Set<String> labels = new HashSet<>();
        for (DataMove move : open) {
            labels.add(move.label());
        }
        // a move that left the open list outside finish() (superseded, or no longer open): what the finisher keeps per move goes
        for (String gone : states.retainOnly(labels, superseded)) {
            finisher.forget(gone);
        }
        failures.retainOnly(labels);
        libraryBlocked.retainAll(labels);   // superseded or no longer open: its wait on the libraries is not the floor's
        sweepPriorWorkers(open);
        int worked = 0;
        for (DataMove move : open) {
            if (stopped) {
                break;
            }
            if (move.paused()) {
                pausedMove(move);
                continue;
            }
            if (pendingSwapRepairs.stream().anyMatch(table -> LeafIndexPass.swapLabel(table).equals(move.label()))) {
                continue;   // do not run an unrepaired verification
            }
            if (!due(move)) {
                continue;
            }
            workMove(move);
            worked++;
        }
        return worked;
    }

    /** Reads the registry on the kept session; a session that has gone bad is replaced once before the read is given up. */
    private <T> T onRegistry(Function<DSLContext, T> read) {
        RuntimeException first = null;
        for (int attempt = 0; attempt < 2; attempt++) {
            try {
                return read.apply(registry().ctx());
            } catch (RuntimeException e) {
                if (first == null) {
                    first = e;
                }
                closeRegistry();
            }
        }
        throw first;
    }

    private AdminDdlSession registry() {
        synchronized (registryLock) {
            if (registrySession == null) {
                registrySession = openSession("nexus", "data_moves");
            }
            return registrySession;
        }
    }

    private void closeRegistry() {
        AdminDdlSession s;
        synchronized (registryLock) {
            s = registrySession;
            registrySession = null;
        }
        if (s != null) {
            s.close();
        }
    }

    private boolean due(DataMove move) {
        Optional<MoveStates.State> state = states.state(move.label());
        if (state.isEmpty()) {
            return backedOff(move);   // after a restart the row's own stamp is all there is
        }
        return switch (state.get().kind()) {
            case RUNS_COMPLETE, FAILED -> false;
            case BLOCKED -> backedOff(move) && !clock.instant().isBefore(state.get().updatedAt().plus(settings.blockedRetry()));
            case WORKING, PAUSED -> backedOff(move);
        };
    }

    /** The row's backoff (nexus-f3yqd.2.15) has passed; a move with no retry on its row has none to wait out. */
    private boolean backedOff(DataMove move) {
        return MoveRetryPolicy.due(move, clock.instant());
    }

    private void workMove(DataMove listed) {
        DataMove move = listed;
        String schema = listed.drivingSchema();
        String table = listed.drivingTable();
        AdminDdlSession opened;
        try {
            Runnable before = beforeSessionOpenHook;
            if (before != null) {
                before.run();
            }
            opened = openSession(schema, table);
        } catch (RuntimeException e) {
            // a session that cannot be opened is the connection's fault, never the move's: transient, and the moves behind this
            // one still run. (A Refused has dropped the driver's SQLException, so the pass-level catch below could not place it.)
            fail(move, null, FailureHandler.Stage.CONNECTION, null, schema, table, null, 0,
                DataMoveFailureClassifier.sqlExceptionOf(e),
                "the admin connection could not be opened: " + FailureHandler.oneLine(e.getMessage()));
            return;
        }
        AdminDdlSession session = opened;
        try {
            DSLContext ctx = session.ctx();
            // the row as it is now: another move may have run for hours since the list was read
            Optional<DataMove> current = DataMoveRegistry.reload(ctx, listed.label());
            if (current.isEmpty()) {
                forgetMove(listed.label());
                return;
            }
            move = current.get();
            if (move.paused()) {
                pausedMove(move);
                return;
            }
            boolean alreadyWorking = states.state(move.label()).filter(s -> s.kind() == MoveStates.Kind.WORKING).isPresent();
            if (!alreadyWorking) {
                MoveEvents.started(move.label());   // a pass that begins on a move that was not working: one transition
            }
            states.working(move);   // a retry that runs for hours is working; the state keeps the time it was first blocked
            if (!installer.status().applied()) {
                // RDR-229 P4.0 (nexus-p2m1x.34): no worker libraries. A move on the allow-list over an empty table has no run to make, so it
                // finishes without them. One over a table that is not empty cannot, and the floor names the cause (libraryCause): the probe read a row,
                // or, where row security narrowed the read (one role), the table's heap has blocks (StorageProof). Any other outcome (not on the list,
                // the switch off, a probe error, a missing table or one the proof cannot read) names nothing.
                switch (finishedOnEmpty(move, session)) {
                    case FINISHED -> {
                        libraryBlocked.remove(move.label());
                        return;
                    }
                    case SAW_ROWS -> libraryBlocked.add(move.label());
                    case NOT_ELIGIBLE -> libraryBlocked.remove(move.label());
                }
            } else {
                libraryBlocked.remove(move.label());
            }
            Optional<MovePreflight.Miss> blocked = MovePreflight.check(session, move, installer);
            if (blocked.isPresent()) {
                fail(move, ctx, FailureHandler.Stage.PREFLIGHT, null, schema, table, null, 0, blocked.get().raised(),
                    blocked.get().reason());
                return;
            }
            passOver(move, session);
        } catch (RuntimeException e) {
            // one move's surprise is that move's failure; the moves behind it still run (no admin context: the session's state is
            // unknown after a surprise, so the handler writes on a short connection of its own)
            fail(move, null, FailureHandler.Stage.PASS, null, schema, table, null, 0,
                DataMoveFailureClassifier.sqlExceptionOf(e),
                "the pass could not run: " + FailureHandler.oneLine(e.getMessage() == null ? e.toString() : e.getMessage()));
        } finally {
            closeQuietly(session);   // a close that fails after the pass reported is not a second failure of the pass
        }
    }

    /** What {@link #finishedOnEmpty} found: the move was finished here; the probe saw rows in the table; or the move is not eligible and nothing was seen. */
    private enum EmptyFinish { FINISHED, SAW_ROWS, NOT_ELIGIBLE }

    private static String currentSetting(DSLContext ctx, String name) {
        return ctx.select(DSL.function("current_setting", SQLDataType.VARCHAR, DSL.val(name))).fetchOne(0, String.class);
    }

    private void restoreSetting(AdminDdlSession session, String name, String prior) {
        if (prior == null) {
            return;
        }
        try {
            session.setSession(name, prior);
        } catch (DataAccessException e) {
            log.debug("event=data_move_empty_probe_setting_not_restored setting={} cause=\"{}\"", name, FailureHandler.oneLine(e.toString()));
        }
    }

    private static final String EMPTY_PROBE_LOCK_TIMEOUT = "5s";
    private static final String EMPTY_PROBE_STATEMENT_TIMEOUT = "60s";

    /**
     * RDR-229 P4.0 (nexus-p2m1x.34, Sam 2026-12-05, ask {@code rdr229-p40-noworker}): with no worker libraries, finishes a move on
     * {@link #EMPTY_STORE_FINISHABLE} whose driving table is EMPTY, through the verifying finisher and no run (a run over no row makes no chunk).
     * The same switch and the same read guard as the walk's complete-on-empty step ({@code vectors-087}): {@code nexus.complete_move_on_empty}
     * off leaves every move to the libraries, and {@code nexus.data_move_reads_every_row} says whether this session's emptiness read sees every
     * tenant's rows (row-level security can narrow it, and a narrowed read of a full table says empty); where it is narrowed the emptiness is proved from
     * the table's storage instead ({@link StorageProof}, the one-role posture). The move's own verification and
     * {@code on_complete} run as they do after a run, so a swap's DDL and the drop move's key drops are the reviewed finisher's, never text this
     * method runs.
     *
     * @return FINISHED when the move was finished here (completed, or left to its own retry by the finisher); SAW_ROWS when the probe read the table
     *         whole and found a row, or, where the read is narrowed, the table's heap has blocks ({@link StorageProof}), which may be space an
     *         earlier delete left: the move needs the libraries;
     *         NOT_ELIGIBLE for everything else (the pass goes on to the preflight, which blocks
     *         the move with the library install's reason)
     */
    private EmptyFinish finishedOnEmpty(DataMove move, AdminDdlSession session) {
        if (!finishableOnEmpty(move.label())) {
            return EmptyFinish.NOT_ELIGIBLE;
        }
        DSLContext ctx = session.ctx();
        String priorLock = null;
        String priorStatement = null;
        try {
            // the probe reads a table the engine does not own the lock on: a lock another session holds (a swap, a DDL) must cost one cycle, never
            // the worker, so the session is bounded before the first read, as the walk's step is (lock_timeout 5 s, statement_timeout 60 s)
            priorLock = currentSetting(ctx, "lock_timeout");
            priorStatement = currentSetting(ctx, "statement_timeout");
            session.setSession("lock_timeout", EMPTY_PROBE_LOCK_TIMEOUT);
            session.setSession("statement_timeout", EMPTY_PROBE_STATEMENT_TIMEOUT);
            Boolean enabled = ctx.select(DSL.function(DSL.name("nexus", "data_move_complete_on_empty_enabled"), SQLDataType.BOOLEAN,
                    DSL.function("current_setting", SQLDataType.VARCHAR, DSL.val("nexus.complete_move_on_empty"), DSL.inline(true))))
                .fetchOne(0, Boolean.class);
            if (!Boolean.TRUE.equals(enabled) || !MovePreflight.tableExists(ctx, move)) {
                return EmptyFinish.NOT_ELIGIBLE;
            }
            var rel = DSL.function("to_regclass", SQLDataType.OTHER,
                DSL.val(DSL.name(move.drivingSchema(), move.drivingTable()).toString()));
            Boolean sees = ctx.select(DSL.function(DSL.name("nexus", "data_move_reads_every_row"), SQLDataType.BOOLEAN, rel))
                .fetchOne(0, Boolean.class);
            if (Boolean.TRUE.equals(sees)) {
                if (ctx.fetchExists(DSL.table(DSL.name(move.drivingSchema(), move.drivingTable())))) {
                    return EmptyFinish.SAW_ROWS;
                }
            } else {
                // a narrowed read (row security, the one-role posture) proves neither rows nor emptiness; the storage does: a heap with no block holds
                // no tuple, and a heap with blocks says the table may hold rows (RDR-229 P4.0, ask rdr229-p40-one-role)
                switch (StorageProof.of(ctx, move.drivingSchema(), move.drivingTable())) {
                    case HAS_PAGES -> {
                        return EmptyFinish.SAW_ROWS;
                    }
                    case UNKNOWN -> {
                        return EmptyFinish.NOT_ELIGIBLE;
                    }
                    case EMPTY -> { /* finished below */ }
                }
            }
        } catch (DataAccessException e) {
            log.debug("event=data_move_empty_check_failed label={} cause=\"{}\"", move.label(), FailureHandler.oneLine(e.toString()));
            return EmptyFinish.NOT_ELIGIBLE;   // the preflight reports the library install's reason; an unreadable emptiness is never "empty" and never "rows"
        } finally {
            // the finisher and the preflight set their own bounds; the probe's must not outlast it (a validation move runs with no statement bound)
            restoreSetting(session, "lock_timeout", priorLock);
            restoreSetting(session, "statement_timeout", priorStatement);
        }
        log.info("event=data_move_finish_on_empty label={} table={}.{}", move.label(), move.drivingSchema(), move.drivingTable());
        finish(move, List.of(), ctx);
        return EmptyFinish.FINISHED;
    }

    /**
     * The moves the worker may finish over an empty table with no worker libraries (RDR-229 P4.0, nexus-p2m1x.34): the closed set gate 3 waits on
     * ({@link CompletionCheck.ReadSet#boot()}: the registry stamp moves, the FK-twin validations, the two swaps, the child validations and the
     * quarantine-origin backfill), the name-key drop move, the P4.1 drop move (nexus-p2m1x.35; its {@code on_complete} refuses with 55P03 until its prerequisites hold,
     * and the failure handler retries that with backoff and leaves the move open), and the chunks foreign-key adoption move ({@link Rdr229ChunksFk#ADOPT_LABEL}), which the
     * chunks swap waits on. Any other move stays at the preflight. The leaf validation moves of that adoption are named by prefix
     * ({@link #EMPTY_STORE_FINISHABLE_PREFIXES}), because their labels carry a leaf table the pass names at run time.
     */
    static final Set<String> EMPTY_STORE_FINISHABLE = emptyStoreFinishable();

    /** The one label prefix of the list: a leaf validation move of the chunks foreign key ({@link Rdr229ChunksFk#LEAF_LABEL_PREFIX}). */
    static final List<String> EMPTY_STORE_FINISHABLE_PREFIXES = List.of(Rdr229ChunksFk.LEAF_LABEL_PREFIX);

    private static Set<String> emptyStoreFinishable() {
        var labels = new HashSet<String>();
        labels.addAll(CompletionCheck.ReadSet.boot().gate1Labels());
        labels.addAll(CompletionCheck.ReadSet.boot().gate2Labels());
        labels.add(NameKeyDropMove.LABEL);
        labels.add(P41DropMove.LABEL);
        labels.add(Rdr229ChunksFk.ADOPT_LABEL);
        return Set.copyOf(labels);
    }

    /** Whether {@code label} is on the list ({@link #EMPTY_STORE_FINISHABLE}, or a label with one of its prefixes). */
    static boolean finishableOnEmpty(String label) {
        return EMPTY_STORE_FINISHABLE.contains(label) || EMPTY_STORE_FINISHABLE_PREFIXES.stream().anyMatch(label::startsWith);
    }

    /**
     * Labels of {@link #EMPTY_STORE_FINISHABLE} moves whose last pass found no worker libraries and a driving table that is not empty (the probe read a
     * row, or, where row security narrowed the read, its heap has blocks): they wait for the libraries. A label leaves when its move is finished, paused, failed, superseded or no longer open, or when a later
     * pass finds it not so blocked.
     */
    private final Set<String> libraryBlocked = java.util.concurrent.ConcurrentHashMap.newKeySet();
    /** The worker count the last pass applied to each run (by run label): a reduction is warned about when this changes. */
    final java.util.Map<String, Integer> lastApplied = new java.util.concurrent.ConcurrentHashMap<>();   // package-private: a test reads what forgetMove prunes

    /** The floor's name for a missing worker library ({@link BootFloor#PG_BACKGROUND}, or {@link BootFloor#DATA_MOVE_LIBRARIES}). */
    static String causeOf(String installReason) {
        return "pg_background is not installed".equals(installReason) ? BootFloor.PG_BACKGROUND : BootFloor.DATA_MOVE_LIBRARIES;
    }

    /**
     * Why moves are waiting on the worker libraries, for the boot floor (RDR-229 P4.0): present only while an allow-listed move over a table that is
     * not empty is blocked by the library install, the evidence being a row the probe read or, where row security narrowed the read, blocks in the
     * table's heap. Empty on a fresh install, whose moves finish without the libraries, and whenever the probe did not run or could not tell (the switch
     * off, an error, a missing table), so the floor never names a cause it did not observe. A store emptied by deletes has blocks until a vacuum
     * returns them, and holds the floor until then.
     */
    public Optional<String> libraryCause() {
        if (libraryBlocked.isEmpty()) {
            return Optional.empty();
        }
        return installer.status().blockedReason().map(DataMoveWorker::causeOf);
    }

    private void closeQuietly(AdminDdlSession session) {
        try {
            session.close();
        } catch (RuntimeException e) {
            log.debug("event=data_move_session_close_failed cause=\"{}\"", FailureHandler.oneLine(e.toString()));
        }
    }

    /**
     * Hands one failure to the handler and applies what it decides.
     *
     * @return false, always: the pass ends
     */
    private boolean fail(DataMove move, DSLContext ctx, FailureHandler.Stage stage, String runLabel, String schema,
                         String table, String tenant, long errorMark, SQLException raised, String detail) {
        return report(new FailureHandler.Failure(move, stage, runLabel, schema, table, tenant, errorMark, raised,
            detail, ctx));
    }

    /** The move is no longer open: what the states and the failure handler keep for it goes. */
    private void forgetMove(String label) {
        libraryBlocked.remove(label);
        lastApplied.keySet().removeIf(run -> run.equals(label) || run.startsWith(label + "/"));
        states.forget(label);
        failures.forget(label);
        finisher.forget(label);
    }

    /**
     * The move is paused: its state says so, the finisher's per-move memory (a wait's start) does not outlive the pause, and the failure handler's
     * autovacuum chain ends, as at a deferral: nothing is recorded while it is paused.
     */
    private void pausedMove(DataMove move) {
        libraryBlocked.remove(move.label());
        states.paused(move);
        finisher.forget(move.label());
        failures.deferred(move.label());
    }

    /** {@link #fail} for a failure that is already built (the finisher's). */
    private boolean report(FailureHandler.Failure reported) {
        FailureHandler.Failure failure = reported.masked();   // no credential reaches the handler, a log line or a registry column
        DataMove move = failure.move();
        FailureHandler.Stage stage = failure.stage();
        String detail = failure.detail();
        FailureHandler.Disposition d;
        try {
            d = failures.onFailure(failure);
        } catch (RuntimeException e) {
            // Disposition masks its reason, and oneLine masks the exception text before it cuts it
            d = FailureHandler.Disposition.blocked(detail + " (the failure handler failed: "
                + FailureHandler.oneLine(e.toString()) + ")");
        }
        // a failure of any kind ends a run of deferrals that began in an earlier pass: a wait that follows it reports its own age
        finisher.forget(move.label());
        String sqlstate = d.sqlstate() != null ? d.sqlstate() : failure.raised() == null ? null : failure.raised().getSQLState();
        if (d.kind() == FailureHandler.Kind.FAILED) {
            MoveEvents.failed(move.label(), stage.name(), failure.tenant(), sqlstate, d.reason());
            libraryBlocked.remove(move.label());
            states.failed(move, d.reason());
        } else {
            // a handler that counted no retry leaves the row's count as it was
            int retries = d.retries() >= 0 ? d.retries() : move.transientRetries();
            MoveEvents.blocked(move.label(), stage.name(), failure.tenant(), retries, sqlstate, d.reason());
            // a blocked disposition that counted nothing and carries no page (the handler threw, or could not record the retry count, or the row
            // was no longer open) changes nothing about the needs-an-operator state, so it clears no page a counted failure latched: the rule a deferral follows
            var page = d.page() == null && d.retries() < 0 ? keptPage(move) : d.page();
            states.blocked(move, d.reason(), page);
            if (page != null && page.entered() && states.announce(move.label())) {
                MoveEvents.needsOperator(move.label(), page.step(), sqlstate, page.boundMs(), retries,
                    page.terminatesIndexBuilds(), MoveRetryPolicy.pageReason(retries, page.terminatesIndexBuilds(), page.cause()));
            }
        }
        return false;
    }

    /** Step 2: the runs, then what follows them. */
    private void passOver(DataMove move, AdminDdlSession session) {
        DSLContext ctx = session.ctx();
        String schema = move.drivingSchema();
        String table = move.drivingTable();
        boolean tenantScoped;
        boolean leafMode = false;
        List<String> tenants = List.of();
        try {
            // a tenant setting changes what a run reads wherever row-level security is on, even for an owner it does not bind:
            // dml_utils_owner's boundary scan is bound by it. Where it is off, one run reads every row, and a run per tenant
            // would read them all N times
            tenantScoped = MoveTenants.hasTenantColumn(ctx, schema, table) && MovePreflight.rowSecurity(ctx, move).enabled();
            if (tenantScoped) {
                leafMode = LeafCatalog.hasTenantLeaves(ctx, schema, table);
                if (leafMode) {
                    // A retired leaf can still have an active worker. Archival cancels its run.
                    if (!drained(move, ctx, move.label())) {
                        return;
                    }
                    archiveVanished(ctx, move);
                    tenants = MoveTenants.byLeafBounds(ctx, LeafCatalog.tenantLeaves(ctx, schema, table, null).stream()
                        .map(LeafCatalog.TenantLeaf::tenant).toList());
                } else {
                    tenants = MoveTenants.byProbe(session, schema, table);
                }
            }
        } catch (DataAccessException e) {
            fail(move, ctx, FailureHandler.Stage.PROBE, null, schema, table, null, 0,
                DataMoveFailureClassifier.sqlExceptionOf(e),
                "the tenants could not be listed: sqlstate=" + e.sqlState() + " " + FailureHandler.oneLine(e.getMessage()));
            return;
        }
        if (!tenantScoped) {
            if (runOne(move, ctx, move.label(), schema, table, null)) {
                finish(move, tenants, ctx);
            }
            return;
        }
        for (String tenant : tenants) {
            if (stopped) {
                return;
            }
            if (leafMode) {
                // read once per tenant, at the start of that tenant's runs: from the catalog, the way drop_tenant_partitions does
                for (LeafCatalog.TenantLeaf tl : LeafCatalog.tenantLeaves(ctx, schema, table, tenant)) {
                    if (stopped || !runOne(move, ctx, leafRunLabel(move, tenant, tl.leaf()), tl.leaf().schema(),
                            tl.leaf().name(), tenant)) {
                        return;
                    }
                }
            } else if (!runOne(move, ctx, move.label() + "/" + tenant, schema, table, tenant)) {
                return;
            }
        }
        finish(move, tenants, ctx);
    }

    private void finish(DataMove move, List<String> tenants, DSLContext ctx) {
        if (stopped) {   // the runs are complete and the next boot finds them so: nothing starts after a stop
            return;
        }
        // Empty moves and disappearing leaves can reach the finisher without any runOne check.
        if (!drained(move, ctx, move.label())) {
            return;
        }
        MoveFinisher.Result result = finisher.finish(new MoveFinisher.Context(move, tenants, ctx, admin, applicationName,
            () -> stopped, states));
        switch (result.outcome()) {
            case COMPLETED -> {
                forgetMove(move.label());
                notifyCompleted(move);
            }
            case FAILED -> {
                MoveEvents.failed(move.label(), "FINISH", null, null, result.reason());
                states.failed(move, result.reason());
            }
            case BLOCKED -> {
                if (BuildWait.isDeferral(result)) {   // a deferral logs its own one line (BuildWait.defer)
                    failures.deferred(move.label());
                } else {
                    MoveEvents.blocked(move.label(), "FINISH", null, move.transientRetries(), null, result.reason());
                }
                states.blocked(move, result.reason(), keptPage(move));
            }
            case LEFT_OPEN -> states.runsComplete(move);
            case REPORT -> report(result.failure());
            case PAUSED -> pausedMove(result.move());
            case GONE -> forgetMove(move.label());
            // on_complete re-opened the move (completed_at back to NULL): no completion event, no listener, no retry reset; the next pass takes it
            case REOPENED -> forgetMove(move.label());
        }
        if (result.outcome() == MoveFinisher.Outcome.COMPLETED || result.outcome() == MoveFinisher.Outcome.LEFT_OPEN) {
            clearRetries(move, ctx);   // a clean pass resets the count; no failure reached the handler to do it
        }
    }

    /**
     * The page the move already carries, for a finish that blocks it without a failure (a deferral behind an index build, or any
     * other not-now): no failure was counted, so nothing about the move's needs-an-operator state changed, and
     * {@link MoveStates} clears the page of a blocked report that brings none. The move's count is unchanged and its early latch
     * is still held, so the state, {@code /v1/status} and {@code nx doctor} keep it; {@code entered} is false, so nothing is
     * announced again. Null when the move holds no page.
     */
    private FailureHandler.PageInfo keptPage(DataMove move) {
        return states.state(move.label()).filter(MoveStates.State::needsOperator)
            .map(s -> new FailureHandler.PageInfo(true, false, s.step(), s.boundMs(), s.terminatesIndexBuilds())).orElse(null);
    }

    private void notifyCompleted(DataMove move) {
        try {
            onMoveCompleted.run();
        } catch (RuntimeException e) {   // a listener is the engine's, never the worker's failure
            log.warn("event=data_move_completed_listener_failed label={} cause=\"{}\"", move.label(),
                FailureHandler.oneLine(e.toString()));
        }
    }

    private void clearRetries(DataMove move, DSLContext ctx) {
        if (move.transientRetries() == 0) {
            return;
        }
        try {
            MoveFailureRecords.clearTransient(ctx, move.label());
        } catch (RuntimeException e) {
            log.warn("event=data_move_retries_not_cleared label={} cause=\"{}\"", move.label(),
                FailureHandler.oneLine(e.toString()));
        }
    }

    /** {@code <label>/<tenant>/<leaf>}; the leaf is {@code schema.name} only when it is outside the driving table's schema. */
    private static String leafRunLabel(DataMove move, String tenant, LeafCatalog.Leaf leaf) {
        String leafName = leaf.schema().equals(move.drivingSchema()) ? leaf.name() : leaf.schema() + "." + leaf.name();
        return move.label() + "/" + tenant + "/" + leafName;
    }

    /**
     * A leaf dropped mid-move (a tenant removal): its active run would stay in the progress sum with a total that never
     * completes. Archive the active run of every leaf the catalog no longer has, so it leaves the sum and does not fail
     * the move. The comparison is by whole run name, so no tenant or leaf name is parsed out of a label.
     */
    private void archiveVanished(DSLContext ctx, DataMove move) {
        Set<String> existing = new HashSet<>();
        for (LeafCatalog.TenantLeaf tl : LeafCatalog.tenantLeaves(ctx, move.drivingSchema(), move.drivingTable(), null)) {
            existing.add(leafRunLabel(move, tl.tenant(), tl.leaf()));
        }
        String prefix = move.label() + "/";
        for (String run : DataMoveRuns.activeRunLabels(ctx, move.label())) {
            if (run.startsWith(prefix) && !existing.contains(run)) {
                DataMoveRuns.archive(ctx, run);
                log.info("event=data_move_run_archived label={} run={} reason=\"leaf no longer exists\"", move.label(), run);
            }
        }
    }

    /**
     * One run: the move's row read again, held error mark, session tenant, CALL, RESET, then the active row read again.
     * Skips a run dml_utils already completed.
     *
     * @return true when the run is complete and the pass goes on; false when the pass ends (the state is set)
     */
    private boolean runOne(DataMove listed, DSLContext ctx, String runLabel, String drivingSchema, String drivingTable,
                           String tenant) {
        if (!drained(listed, ctx, runLabel)) {
            return false;
        }
        DataMoveRuns.ActiveRun existing = DataMoveRuns.activeRun(ctx, runLabel);
        if (existing != null && existing.completedAt() != null) {
            return verifiedRun(listed, ctx, existing, runLabel, drivingSchema, drivingTable, tenant);
        }
        // a pause, a superseding row, a failure or a completion set since the pass began: no further CALL starts
        Optional<DataMove> current = DataMoveRegistry.reload(ctx, listed.label());
        if (current.isEmpty()) {
            forgetMove(listed.label());
            return false;
        }
        DataMove move = current.get();
        if (move.paused()) {
            pausedMove(move);
            return false;
        }
        if (existing != null && existing.cancelledAt() != null) {
            return fail(move, ctx, FailureHandler.Stage.CANCELLED, runLabel, drivingSchema, drivingTable, tenant, 0, null,
                "run " + runLabel + " cancelled at " + existing.cancelledAt());
        }
        int sleepMs = settings.sleepOverrideMs() != null ? settings.sleepOverrideMs() : move.sleepMs();
        if (existing != null && existing.sleepMs() != sleepMs) {
            try {
                tuning.setSleepMs(ctx, runLabel, sleepMs);
            } catch (DataAccessException e) {   // a tuning write is not the move's failure: the run goes on with the throttle it stored
                log.warn("event=data_move_sleep_failed label={} run={} stored={} cause=\"{}\"", move.label(), runLabel,
                    existing.sleepMs(), FailureHandler.oneLine(e.toString()));
            }
        }
        int threads = threadsFor(ctx, move, runLabel, existing, sleepMs);
        long errorMark = DataMoveRuns.errorMark(ctx, runLabel);

        CallConnection conn;
        try {
            conn = connection();
        } catch (SQLException e) {
            if (stopped) {
                return stoppedPass(move, "the worker is stopped");
            }
            return fail(move, ctx, FailureHandler.Stage.CONNECTION, runLabel, drivingSchema, drivingTable, tenant,
                errorMark, e, "the call connection could not be opened: sqlstate=" + e.getSQLState() + " "
                    + FailureHandler.oneLine(e.getMessage()));
        }
        if (stopped) {   // immediately before the CALL: none starts after a stop
            conn.cancel();
            return stoppedPass(move, "the worker is stopped");
        }
        boolean returnedPaused;
        try {
            if (tenant != null) {
                conn.useTenant(tenant);
            }
            log.info("event=data_move_call label={} run={} pid={} threads={}", move.label(), runLabel, conn.backendPid(), threads);
            states.callStarted(move, runLabel, conn.backendPid());
            Runnable beforeCall = beforeCallHook;
            if (beforeCall != null) {
                beforeCall.run();
            }
            try (var watch = new RunProgressWatch(admin, conn, runLabel, existing, progressLimit.plusMillis(sleepMs), stallCancel)) {
                returnedPaused = conn.call(move.template(), drivingSchema, drivingTable, runLabel, move.chunkSize(), sleepMs, threads);
            }
        } catch (SQLException e) {
            if (stopped) {   // stop() cancelled the CALL at the server (57014): the engine's stop, not a failure to count
                return stoppedPass(move, "run " + runLabel + " was cancelled by the worker's stop");
            }
            notePriorWorkers(ctx);
            String busy = slotsBusyReason(ctx, runLabel, existing, errorMark, e);
            if (busy != null) {
                log.info("event=data_move_slots_busy label={} run={} sqlstate={} reason=\"{}\"", move.label(), runLabel,
                    e.getSQLState(), busy);
                finisher.forget(move.label());   // as a failure does: a run of deferrals that began in an earlier pass ends here
                states.blocked(move, busy, keptPage(move));
                return false;
            }
            return fail(move, ctx, FailureHandler.Stage.CALL, runLabel, drivingSchema, drivingTable, tenant, errorMark, e,
                "run " + runLabel + " raised sqlstate=" + e.getSQLState() + ": " + FailureHandler.oneLine(e.getMessage()));
        } finally {
            states.callEnded(move);
            endSession(conn);
        }
        Runnable afterCall = afterCallHook;
        if (afterCall != null) {
            afterCall.run();
        }
        if (!drained(move, ctx, runLabel)) {
            return false;
        }
        DataMoveRuns.ActiveRun after = DataMoveRuns.activeRun(ctx, runLabel);
        if (after != null && after.cancelledAt() != null) {
            return fail(move, ctx, FailureHandler.Stage.CANCELLED, runLabel, drivingSchema, drivingTable, tenant, errorMark,
                null, "run " + runLabel + " cancelled at " + after.cancelledAt());
        }
        // A recovery CALL must finish the same run, even when the last chunk committed late.
        // A deliberate pause is a resumable return, not evidence of a broken finalization.
        if (after == null || (existing != null && existing.runId() != after.runId())) {
            return fail(move, ctx, FailureHandler.Stage.PASS, runLabel, drivingSchema, drivingTable, tenant,
                errorMark, null, "run " + runLabel + " missing or replaced after CALL; investigate before resuming");
        }
        if (after.completedAt() == null) {
            if (existing != null && !returnedPaused) {
                return fail(move, ctx, FailureHandler.Stage.PASS, runLabel, drivingSchema, drivingTable, tenant,
                    errorMark, null, "recovery CALL for " + runLabel + " returned without completing; investigate before resuming");
            }
            return fail(move, ctx, FailureHandler.Stage.INCOMPLETE, runLabel, drivingSchema, drivingTable, tenant,
                errorMark, null, "run " + runLabel + " returned without completing");
        }
        if (!verifiedRun(move, ctx, after, runLabel, drivingSchema, drivingTable, tenant)) {
            return false;
        }
        MoveEvents.runComplete(move.label(), runLabel, tenant);
        return true;
    }

    private boolean drained(DataMove move, DSLContext ctx, String label) {
        if (DataMoveRuns.drained(ctx, applicationName + "-call")) {
            priorWorkers.drained();
            return true;
        }
        MoveEvents.waitingForPriorWorkers(move.label(), label,
            PriorWorkers.describe(PriorWorkers.list(ctx, applicationName + "-call")));
        states.blocked(move, "waiting for prior workers before advancing " + label, keptPage(move));
        return false;
    }

    /**
     * {@link PriorWorkerSweep#sweep}, between CALLs. Without the singleton lock another live engine may own the workers, so
     * none is looked at, as {@link #terminateOrphans} ends none. Every pass runs it, whatever the moves' own backoffs, and
     * with no move open.
     */
    private void sweepPriorWorkers(List<DataMove> open) {
        if (!singletonLockHeld || stopped) {
            return;
        }
        try {
            priorWorkers.sweep(registry().ctx(), open, priorWorkerBound, priorWorkerLockWait);
        } catch (DataAccessException e) {   // the fence still holds the moves; the next pass tries again
            closeRegistry();
            log.warn("event=data_move_prior_workers_unread cause=\"{}\"", FailureHandler.oneLine(e.toString()));
        }
    }

    /** A CALL has failed, so what it launched is unsupervised from now: {@link PriorWorkerSweep} counts from here. */
    private void notePriorWorkers(DSLContext ctx) {
        if (!singletonLockHeld) {
            return;
        }
        try {
            priorWorkers.observe(ctx);
        } catch (DataAccessException e) {   // the next pass sees them, a few seconds later
            log.warn("event=data_move_prior_workers_unread cause=\"{}\"", FailureHandler.oneLine(e.toString()));
        }
    }

    private boolean verifiedRun(DataMove move, DSLContext ctx, DataMoveRuns.ActiveRun run, String label,
                                String schema, String table, String tenant) {
        boolean legacy = installer.status().state() == DmlUtilsInstaller.State.DEFERRED
            && EntryPoint.installed(ctx, "dml_utils").orElseThrow() == EntryPoint.RUN_MIGRATION_CHUNKS_COMMITTING;
        if (DataMoveRuns.reconciled(ctx, run.runId(), legacy)) {
            return true;
        }
        return fail(move, ctx, FailureHandler.Stage.PASS, label, schema, table, tenant, 0, null,
            "completed run " + label + " does not match its committed chunk and affected-row totals");
    }

    /**
     * How many dml_utils workers this CALL runs the run's chunks on. A managed engine has no override ({@link Settings#threadsOverride}
     * is null): one worker, and a run's stored count is left alone; so is a move that is not on {@link #THREADED_MOVES}. A local
     * engine runs the setting for a vetted move, held to the background-worker slots free now ({@link #effectiveThreads}), or one
     * worker when the run pauses between chunks ({@code sleepMs} above 0); a run created earlier, or resumed after a stop, keeps
     * the count it stored (dml_utils ignores the CALL's), so the stored count is brought to the one this CALL names first. A read
     * or write that fails leaves the stored count in force.
     */
    private int threadsFor(DSLContext ctx, DataMove move, String runLabel, DataMoveRuns.ActiveRun existing, int sleepMs) {
        Integer configured = settings.threadsOverride();
        if (configured == null || !threadedMoves.test(move.label())) {
            return 1;   // a managed engine, or a move not on THREADED_MOVES: one worker, and the run's stored count is left alone
        }
        // a run that pauses between chunks is throttled on purpose; a second worker would only move the pause
        int wanted = sleepMs > 0 ? 1 : configured;
        try {
            int free = tuning.freeSlots(ctx);
            int threads = effectiveThreads(wanted, free);
            Integer previous = lastApplied.put(runLabel, threads);
            if (threads != wanted) {
                // a host that stays short of slots is told once; the same count on the next pass is debug
                boolean changed = previous == null || previous != threads;
                String line = "event=data_move_threads_reduced label={} run={} configured={} free_slots={} applied={}";
                if (changed) {
                    log.warn(line, move.label(), runLabel, wanted, free, threads);
                } else {
                    log.debug(line, move.label(), runLabel, wanted, free, threads);
                }
            }
            if (existing != null && existing.threads() != threads) {
                tuning.setThreads(ctx, runLabel, threads);
            }
            return threads;
        } catch (DataAccessException e) {
            // tuning is not the move's failure: the run goes on with the count it stored (one worker for a run not yet created)
            int stored = existing == null ? 1 : existing.threads();
            log.warn("event=data_move_threads_failed label={} run={} stored={} cause=\"{}\"", move.label(), runLabel, stored,
                FailureHandler.oneLine(e.toString()));
            return stored;
        }
    }

    /**
     * A CALL a launch of which found no free background worker slot ({@link #noFreeSlot}) after more chunks were done than when it began, with no worker
     * error recorded for it ({@link #slotsBusyWithProgress}): the pass ends blocked for {@link Settings#blockedRetry()} and no
     * failure reaches the handler, so no retry is counted and the row's backoff does not grow. The reason is the public phrase for
     * a wait on a slot ({@link #slotsBusyText}); the client sees that phrase only, and its stall clock moves because the done count
     * rises and the move's state toggles, not because the text changes.
     *
     * @return the state's reason, or null when the failure is an ordinary one
     */
    private String slotsBusyReason(DSLContext ctx, String runLabel, DataMoveRuns.ActiveRun before, long errorMark, SQLException e) {
        if (!noFreeSlot(e)) {
            return null;
        }
        try {
            DataMoveRuns.ActiveRun after = DataMoveRuns.activeRun(ctx, runLabel);
            boolean recorded = !DataMoveRuns.errorsAbove(ctx, runLabel, errorMark).isEmpty();
            long doneBefore = before == null ? 0 : before.done();
            if (after == null || !slotsBusyWithProgress(e, recorded, doneBefore, after.done())) {
                return null;
            }
            return slotsBusyText(runLabel, after.done(), after.total());
        } catch (DataAccessException read) {
            return null;   // the run could not be read: the failure is reported as it would have been
        }
    }

    /**
     * The worker was stopped: the pass ends and the move is reported with the reason, but no failure reaches the handler, so
     * the stop counts no retry and sets no backoff for the next boot.
     *
     * @return false, always: the pass ends
     */
    private boolean stoppedPass(DataMove move, String reason) {
        log.info("event=data_move_pass_stopped label={} reason=\"{}\"", move.label(), reason);
        states.blocked(move, reason, keptPage(move));   // a stop is not an operator's reset: a latched page stays
        return false;
    }

    /** {@code RESET nexus.tenant}; a connection that cannot be shown clean is closed and never reused. */
    private void endSession(CallConnection conn) {
        try {
            conn.clearTenant();
        } catch (RuntimeException e) {
            log.warn("event=data_move_call_connection_discarded cause=\"{}\"", FailureHandler.oneLine(e.toString()));
            closeConnection();
        }
    }

    private CallConnection connection() throws SQLException {
        CallConnection c = callConnection;
        if (c != null && c.usable()) {
            return c;
        }
        closeConnection();
        if (stopped) {
            throw new SQLException("the worker is stopped", "57014");
        }
        c = CallConnection.open(admin, applicationName + "-call");
        Runnable hook = afterConnectionOpenedHook;
        if (hook != null) {
            hook.run();
        }
        callConnection = c;
        // a stop() between the check above and the line above saw no connection to cancel: look again now it is published
        if (stopped) {
            c.cancel();
            closeConnection();
            throw new SQLException("the worker is stopped", "57014");
        }
        return c;
    }

    private void closeConnection() {
        CallConnection c = callConnection;
        callConnection = null;
        if (c != null) {
            c.close();
        }
    }

    private AdminDdlSession openSession(String schema, String table) {
        return AdminDdlSession.open(admin,
            new AdminDdlSession.Settings(applicationName, 0L, "data move", schema, table, "none"), false);
    }
}
