// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.AdminDdlSession;
import org.jooq.DSLContext;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Supplier;

/**
 * RDR-229 P3.1 (nexus-p2m1x.17): runs {@link CompletionCheck} after the schema walk, on its own admin session and its own
 * thread, keeps the latest {@link CompletionCheck.Result} for the engine's Java to read ({@link #latest}), and reports it in its
 * own {@code /v1/status} field, {@code rdr229_completion} ({@link CompletionStatusJson}), where {@code nx doctor} reads it
 * ({@code nexus/rdr229_completion_health.py}).
 *
 * <p><b>Not in {@code boot_work}</b> (fix round A, critique B1). {@code boot_work} is work in progress, and {@code nx upgrade}'s
 * bundle swap and the 3h boot-write harness count every entry in it that is not a parked data move as work. The three gates wait
 * by design (gate 3 cannot hold until P3.4 builds its id indexes), so an entry for them stays on every install, and on a bundle
 * that lacks pg_background it deferred the very swap that lets the stamp moves run. An older nx reads {@code boot_work} the same
 * way, so the state is never published there; nothing this class reports is work. (The moves themselves, which are work, are
 * {@code boot_work} entries of {@link MoveBootWork}.) One exception, RDR-229 P3.7: while every stamp move is complete and a P3.5b changeset has
 * not applied, the engine needs one restart, and the entry {@value #RESTART_ENTRY_ID} says so ({@code nx doctor}), until that restart applies them.
 * It is visible and safe to stop, but it is NOT work (linda 2026-11-22): both idle rules that count {@code boot_work} entries,
 * {@code nx upgrade}'s bundle-swap deferral ({@code engine_busy_reason}) and the boot-write harness ({@code boot_work_settled}), skip
 * it by id, because an upgrade is the restart that clears it.
 *
 * <p><b>It reads and reports; it writes nothing.</b> The session is opened {@code default_transaction_read_only = on}, so a
 * write would raise at the server, and the check itself holds no write. Sam's rule is no boot-time data migrations.
 *
 * <p>The state is re-read when the facts it reads can have changed, not on a short timer (RDR-229 item 6, "Readers during the
 * stamp"): when the move worker records a move's completion ({@link #onMoveCompleted}, called by
 * {@code DataMoveWorker}) and when a PCI reconciler pass ends ({@link #onReconcilerPassEnded}, called by {@code PciReconciler}),
 * so the engine's id readers, P3.3b's pass, P3.4's builds and the one-row rename see a gate hold with no restart. A
 * {@link #SAFETY_POLL} of 60 s reads again if no event came in that time, in case one was missed. A consumer that must read
 * at once calls {@link #refresh}. The rows that keep a CHECK NOT VALID are counted by a bounded scan, so that count is
 * cached for {@link #VIOLATOR_TTL} per table.
 *
 * <p>The field names no collection or tenant ({@code /v1/status} is unauthenticated); {@link #statusJson} renders it from the
 * last sample, in memory.
 */
public final class CompletionBootWork implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(CompletionBootWork.class);

    /** The slow poll that backs the two events: a read this long after the last one, whatever caused it. */
    public static final Duration SAFETY_POLL = Duration.ofSeconds(60);
    /** How often the schedule asks whether the safety poll is due; the read itself is at most once per {@link #SAFETY_POLL}. */
    private static final Duration TICK = Duration.ofSeconds(1);
    /** Once gate 3 has latched, how often the coverage read is repeated (it keeps {@code id_index_invalid} current within this period). */
    public static final Duration LATCHED_COVERAGE_PERIOD = Duration.ofMinutes(10);
    /** How long after the latch write gave up (a rename held the rename lock past its bound) the retry read is scheduled. */
    public static final Duration LATCH_RETRY = Duration.ofSeconds(1);
    /** How long a table's violating-row count is kept: the scan is bounded, not free. */
    public static final Duration VIOLATOR_TTL = Duration.ofMinutes(10);

    /** Where one evaluation comes from. {@link #abort} ends a read in flight; {@link #close} releases the session. */
    interface Reader extends AutoCloseable {
        CompletionCheck.Result read();

        void abort();

        @Override
        void close();
    }

    /** The {@code boot_work} id of the restart that applies P3.5b's changesets (RDR-229 P3.7). */
    public static final String RESTART_ENTRY_ID = "rdr229-restart";

    private final BootWorkRegistry registry;
    private final Reader reader;
    private volatile Duration latchRetry = LATCH_RETRY;
    private final Object sampleLock = new Object();
    private final Clock clock;
    /** Where an event's read runs; null before {@link #start}, when the event only marks that a read is owed. */
    private volatile Executor eventExecutor;
    private final AtomicBoolean readOwed = new AtomicBoolean();
    private volatile Instant lastSampleAt;
    private volatile Duration safetyPoll = SAFETY_POLL;
    private volatile CompletionCheck.Result latest;
    /** Where the floor reads why the data-move worker cannot run a move over a table with rows ({@code DataMoveWorker#libraryCause}); none by default. */
    private volatile Supplier<Optional<String>> workerCause = Optional::empty;

    private volatile boolean gate3Latched;
    private volatile boolean gate3LatchPciOff;
    /** True once any sample, or the boot read that seeded it ({@link #seedFromBootRead}), read the readiness as NONE: its facts are monotone, so a later unreadable sample keeps answering NONE. */
    private volatile boolean readyOnce;
    /**
     * Whether this engine's readers select by id: {@code IdReaders.present()} (P3.5c flips it). The one-row rename waits for it
     * ({@link RenameReadiness.Missing#P35C_READERS_ABSENT}). Production reads exactly this and nothing else: the only way to change it is
     * {@link #idReadersPresent(java.util.function.BooleanSupplier)}, which is package-private and called only from test support in this package
     * (a Main wiring test pins that no other caller exists).
     */
    private volatile java.util.function.BooleanSupplier idReadersPresent = dev.nexus.service.vectors.IdReaders::present;
    private volatile boolean closed;
    private String lastError;
    private ScheduledExecutorService scheduler;

    /**
     * No constructor reads the database for the latch: the caller hands in the latch state it read ({@link Gate3Latch#readAtBoot}, which {@code Main}
     * calls before the listener binds, or {@link Gate3Latch#of} in a test), so building a reporter never blocks and never defaults to "not latched"
     * on its own. {@link #gate3Latched} and {@link #gate3LatchedPciOff} answer from it at once, before any sample.
     *
     * @param gate3 P3.4's id-index coverage ({@link CompletionCheck.Gate3Source#NOT_INSTALLED} when none)
     * @param gate3Extras the further conditions gate 3 needs ({@link CompletionCheck#evaluate(DSLContext, CompletionCheck.ReadSet, CompletionCheck.Gate3Source, CompletionCheck.ViolatorCounter, java.util.List)})
     * @param latchWriter the seam the latch row write goes through ({@link CompletionCheck.Gate3LatchWriter})
     */
    public CompletionBootWork(BootWorkRegistry registry, AdminConnection admin, CompletionCheck.ReadSet readSet,
                              CompletionCheck.Gate3Source gate3, java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras,
                              CompletionCheck.Gate3LatchWriter latchWriter, Gate3Latch bootLatch) {
        this(registry, admin, readSet, gate3, gate3Extras, latchWriter, bootLatch, LATCHED_COVERAGE_PERIOD);
    }

    /** As above with the period at which, once gate 3 has latched, the coverage read is repeated (a test passes {@link Duration#ZERO}: read every sample). */
    public CompletionBootWork(BootWorkRegistry registry, AdminConnection admin, CompletionCheck.ReadSet readSet,
                              CompletionCheck.Gate3Source gate3, java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras,
                              CompletionCheck.Gate3LatchWriter latchWriter, Gate3Latch bootLatch, Duration latchedCoveragePeriod) {
        this(registry, admin, readSet, gate3, gate3Extras, latchWriter, bootLatch, latchedCoveragePeriod, P35bChangesets.resource());
    }

    /**
     * As above, with the P3.5b changeset ids the one-row rename waits for supplied by {@code p35b} ({@link P35bChangesets#resource()} in
     * production; a test passes its own list). An empty set is refused: a rename waits.
     */
    public CompletionBootWork(BootWorkRegistry registry, AdminConnection admin, CompletionCheck.ReadSet readSet,
                              CompletionCheck.Gate3Source gate3, java.util.function.Supplier<java.util.Set<String>> p35b) {
        this(registry, admin, readSet, gate3, java.util.List.of(), CompletionCheck.Gate3LatchWriter.IMMEDIATE, Gate3Latch.readAtBoot(admin),
            LATCHED_COVERAGE_PERIOD, p35b);
    }

    /** The fullest constructor: every seam, the P3.5b list included. */
    public CompletionBootWork(BootWorkRegistry registry, AdminConnection admin, CompletionCheck.ReadSet readSet,
                              CompletionCheck.Gate3Source gate3, java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras,
                              CompletionCheck.Gate3LatchWriter latchWriter, Gate3Latch bootLatch, Duration latchedCoveragePeriod,
                              java.util.function.Supplier<java.util.Set<String>> p35b) {
        this(registry, new DbReader(admin, readSet, gate3, gate3Extras, latchWriter, Clock.systemUTC(),
            Objects.requireNonNull(bootLatch, "bootLatch").latched(), Objects.requireNonNull(latchedCoveragePeriod, "latchedCoveragePeriod"), p35b));
        this.gate3Latched = bootLatch.latched();
        this.gate3LatchPciOff = bootLatch.pciOff();
        ((DbReader) reader).onLatchDeferred = this::scheduleRetry;
    }

    /**
     * The reporter a running engine starts: the boot read set ({@link CompletionCheck.ReadSet#boot()}). {@code Main} builds it only through here, so
     * a test of this factory (and of {@code Main}'s one call to it) pins what boot reads. It reads nothing from the database itself.
     *
     * @param bootLatch the latch {@code Main} read before the listener bound ({@link Gate3Latch#readAtBoot})
     */
    public static CompletionBootWork atBoot(BootWorkRegistry registry, AdminConnection admin, CompletionCheck.Gate3Source gate3,
                                            java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras,
                                            CompletionCheck.Gate3LatchWriter latchWriter, Gate3Latch bootLatch) {
        return atBoot(registry, admin, gate3, gate3Extras, latchWriter, bootLatch, BootReadiness.UNKNOWN);
    }

    /**
     * As above, with the readiness {@code Main} read before the listener bound ({@link BootReadiness#readAtBoot}): on a latched install whose boot read
     * says nothing is awaited, the readiness is NONE from the first request and the floor does not wait for the first sample ({@link #seedFromBootRead}).
     */
    public static CompletionBootWork atBoot(BootWorkRegistry registry, AdminConnection admin, CompletionCheck.Gate3Source gate3,
                                            java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras,
                                            CompletionCheck.Gate3LatchWriter latchWriter, Gate3Latch bootLatch, BootReadiness bootReadiness) {
        var work = new CompletionBootWork(registry, admin, CompletionCheck.ReadSet.boot(), gate3, gate3Extras, latchWriter, bootLatch);
        work.seedFromBootRead(bootLatch, bootReadiness);
        return work;
    }

    /**
     * RDR-229 P4.0 (nexus-p2m1x.34): seeds {@link #readyOnce} from the boot read, which is what a first sample's {@code NONE} would have set: only when
     * gate 3 has latched, the boot read says nothing is awaited and the id readers are present. Anything else seeds nothing, and the floor waits for the
     * first sample as before. The facts behind NONE are monotone, so a later sample that reads something missing is believed, as after any NONE sample.
     */
    void seedFromBootRead(Gate3Latch bootLatch, BootReadiness bootReadiness) {
        if (bootLatch.latched() && bootReadiness.ready() && idReadersPresent.getAsBoolean()) {
            readyOnce = true;
            floorLiftedLogged.set(true);   // announced where clients can pass: BootFloor.BeforeCheck#announce, right after the listener starts
        }
    }

    /** {@link #atBoot} with no gate 3 source (it cannot hold), no further conditions and the immediate latch writer: what a test of the boot wiring needs. */
    public static CompletionBootWork atBoot(BootWorkRegistry registry, AdminConnection admin, Gate3Latch bootLatch) {
        return atBoot(registry, admin, CompletionCheck.Gate3Source.NOT_INSTALLED, java.util.List.of(),
            CompletionCheck.Gate3LatchWriter.IMMEDIATE, bootLatch);
    }

    /** The read set a database-backed reporter reads, or null for a test's injected reader. */
    CompletionCheck.ReadSet readSet() {
        return reader instanceof DbReader d ? d.readSet : null;
    }

    CompletionBootWork(BootWorkRegistry registry, Reader reader) {
        this(registry, reader, Clock.systemUTC(), null);
    }

    /** As {@link #CompletionBootWork(BootWorkRegistry, Reader, Clock, Executor)} on an install whose latch {@code bootLatch} says was read at boot: a test of the boot seed. */
    CompletionBootWork(BootWorkRegistry registry, Reader reader, Clock clock, Executor eventExecutor, Gate3Latch bootLatch) {
        this(registry, reader, clock, eventExecutor);
        this.gate3Latched = bootLatch.latched();
        this.gate3LatchPciOff = bootLatch.pciOff();
    }

    /** As above with the clock the safety poll reads and the executor an event's read runs on injected (tests: a fixed clock, a direct executor). */
    CompletionBootWork(BootWorkRegistry registry, Reader reader, Clock clock, Executor eventExecutor) {
        this.registry = Objects.requireNonNull(registry, "registry");
        this.reader = Objects.requireNonNull(reader, "reader");
        this.clock = Objects.requireNonNull(clock, "clock");
        this.eventExecutor = eventExecutor;
        registry.rdr229Completion(this::statusJson);
    }

    /**
     * The {@code rdr229_completion} field of {@code /v1/status} as a JSON object, rendered from the last sample (memory only, no
     * query), or null before the first read: a client reads an absent field as "not known yet".
     */
    public String statusJson() {
        CompletionCheck.Result r = latest;
        if (r == null) {
            return null;
        }
        // rename_missing reports what a rename waits for NOW: the readiness the rename path itself reads, with its monotone NONE (after a sample read the
        // readiness as NONE, an unreadable sample reports none, not refused). Before the latch the rename is the name path and nothing is awaited.
        RenameReadiness.Missing renameMissing = r.gate3Latched() ? readinessOf(r) : RenameReadiness.Missing.NONE;
        return CompletionStatusJson.render(r, renameMissing);
    }

    /**
     * Whether gate 3 has latched on this install ({@code nexus.rdr229_gate_latch} holds its row). Known from construction: the reporter reads the
     * row synchronously ({@link Gate3Latch}), so this is right before any sample and after a restart, and never "false until the first read".
     * Sticky: once the row was seen, this stays true for the life of this reporter, whatever a later read says (a read that fails, or a row deleted
     * under a running engine). A new reporter reads the database afresh, so a restore that lost the row reads not latched. The name-index retirement
     * and the engine's id readers go by this value, never by the live gate 3, which an INVALID id index can turn false.
     */
    public boolean gate3Latched() {
        return gate3Latched;
    }

    /** Whether the latch row says gate 3 latched while per-collection indexing was off: with PCI on the engine then builds the id indexes first. Sticky like {@link #gate3Latched}. */
    public boolean gate3LatchedPciOff() {
        return gate3LatchPciOff;
    }

    /** The result of the last sample, or null before the first one. */
    public CompletionCheck.Result latest() {
        return latest;
    }

    /**
     * Gate 1 holds now, or gate 3 has latched (RDR-229 P4.0 stage B, design section 6 B3 requirement 4). The latch is sticky and written only once gate 3
     * held, which implies gates 1 and 2 did, so a pass whose work the gates wait on (the leaf index pass, the id unique-index pass, the reconciler's id
     * builds) is never held back by a live gate that has fallen since: after P4.1's drops a gate can read false for a reason that is not the pass's to wait on.
     * Before the latch this is the live gate, as the passes always read it.
     */
    public boolean gate1HoldsOrLatched() {
        var r = latest;
        return gate3Latched() || r != null && r.gate1();
    }

    /** As {@link #gate1HoldsOrLatched} for gate 2. */
    public boolean gate2HoldsOrLatched() {
        var r = latest;
        return gate3Latched() || r != null && r.gate2();
    }

    /**
     * What a rename from gate 3 still waits for, read per call ({@link RenameReadiness}), from the latest sample:
     * {@link CompletionCheck.Result#readinessMissing(boolean)}, which does not depend on the latch (NONE implies the latch row exists, since the
     * drop move is registered only once it is latched). Total, cheap and fail closed (linda 2026-11-23): it answers from the last sample (no read
     * of its own) and never throws. Monotone (linda's Q3 ruling on folio's r3 critique): BEFORE the first sample or boot read that read NONE, no sample, an
     * unreadable sample or a read error is {@code readiness_unreadable}, never NONE; AFTER it, an unreadable sample or a read error keeps NONE,
     * because the facts behind NONE are monotone (a drop move that completed stays complete, a changeset that applied stays applied), while a
     * sample that reads something missing is believed. Either way {@link dev.nexus.service.db.RenameGuard#runRename} reads the latch row in the
     * rename's own transaction and refuses {@code latch_row_missing} on every rename without it; before the latch the rename is the name path and
     * this answer is not read.
     */
    public RenameReadiness renameReadiness() {
        return this::readinessOrUnreadable;
    }

    /**
     * RDR-229 P4.0 stage A (nexus-p2m1x.34): where the boot floor stands, from the latest sample (no read of its own, never throws). The floor holds
     * when gate 3 has latched ({@link #gate3Latched()}, sticky) and the rename readiness is {@link RenameReadiness.Missing#NONE} (the name-key drop
     * move has {@code completed_at}, every P3.5b changeset has applied, the id readers are present), the one answer a one-row rename waits for.
     * Before the first sample, or a boot read that found nothing awaited on a latched install ({@link #seedFromBootRead}), the readiness is unreadable, so the floor is closed. Monotone, as the readiness is: once it held, an unreadable
     * sample does not close it. It follows {@link #onMoveCompleted} and {@link #onReconcilerPassEnded}, which re-read, so it lifts in the running
     * process.
     */
    public BootFloor.State bootFloor() {
        java.util.List<String> missing = new java.util.ArrayList<>(2);
        if (!gate3Latched()) {
            missing.add(BootFloor.GATE3_LATCH);
        }
        RenameReadiness.Missing m = readinessOrUnreadable();
        if (m != RenameReadiness.Missing.NONE) {
            missing.add(dev.nexus.service.db.RenameRefusedException.wireValue(m));
        }
        if (!missing.isEmpty()) {
            // a closed floor with a move that waits for the worker libraries names that cause too: no wait lifts it (RDR-229 P4.0, nexus-p2m1x.34)
            try {
                workerCause.get().ifPresent(missing::add);
            } catch (RuntimeException e) {
                log.debug("event=boot_floor_worker_cause_unread cause=\"{}\"", e.toString());
            }
        }
        return missing.isEmpty() ? BootFloor.State.HELD : BootFloor.State.refused(missing);
    }

    /** Sets where the floor reads the worker's cause ({@link #workerCause}). */
    public void workerCause(Supplier<Optional<String>> cause) {
        this.workerCause = Objects.requireNonNull(cause, "cause");
    }

    private RenameReadiness.Missing readinessOrUnreadable() {
        return readinessOf(latest());
    }

    /** The readiness over {@code r} (null: no sample), monotone and fail closed as {@link #renameReadiness()} says; never throws. */
    private RenameReadiness.Missing readinessOf(CompletionCheck.Result r) {
        RenameReadiness.Missing m = readinessSampled(r);
        if (m == RenameReadiness.Missing.NONE && r != null && r.gate3Latched() && !gate3Latched) {
            // The one-row body's helpers follow the service's Gate3 signal (the flag), and the readers take the id forms only once it holds: a rename must
            // not take the one-row path before it does. Only a sample that read the latch row and a flag not yet set wait here (publish sets the flag
            // before the sample, so this is a belt); every other case keeps its own reason, so a lost latch row still reaches RenameGuard's
            // latch_row_missing refusal (tamsin's review r5). The wire enum has no value for it, so the rename waits as for an unreadable readiness.
            if (signalWaitLogged.compareAndSet(false, true)) {
                log.warn("event=rename_waits_gate3_signal detail=\"the readiness reads none but the service's gate 3 signal is not set; a rename waits for it\"");
            }
            return RenameReadiness.Missing.READINESS_UNREADABLE;
        }
        return m;
    }

    private final AtomicBoolean signalWaitLogged = new AtomicBoolean();

    private final AtomicBoolean floorLiftedLogged = new AtomicBoolean();

    private final AtomicBoolean firstSampleLogged = new AtomicBoolean();

    /** Once per process, the first time the floor holds: how long after the JVM started, and what lifted it ({@code boot_read} or {@code sample}). Never throws. */
    private void logFloorLifted(String source) {
        if (floorLiftedLogged.compareAndSet(false, true)) {
            log.info("event=boot_floor_lifted elapsed_since_start_ms={} source={}",
                Math.max(0L, Duration.between(CompletionCheck.ENGINE_START, clock.instant()).toMillis()), source);
        }
    }

    /**
     * The first sample's read time, once per process and for the first attempt only, whatever it answered ({@code outcome=ok} or {@code unreadable}): a first
     * read that ran for most of a minute and then threw is the case worth attributing. A later attempt is not logged.
     */
    private void logFirstSample(String outcome, long readStartedNanos) {
        if (firstSampleLogged.compareAndSet(false, true)) {
            log.info("event=rdr229_completion_first_sample outcome={} elapsed_ms={} elapsed_since_start_ms={}", outcome,
                (System.nanoTime() - readStartedNanos) / 1_000_000L, Math.max(0L, Duration.between(CompletionCheck.ENGINE_START, clock.instant()).toMillis()));
        }
    }

    /** Test seam: while set, publish leaves the service's gate 3 signal as it is, so a test can stand in the window the belt closes. */
    private volatile boolean signalHeldForTests;

    void holdGate3SignalForTests(boolean held) {
        this.signalHeldForTests = held;
    }

    private RenameReadiness.Missing readinessSampled(CompletionCheck.Result r) {
        try {
            RenameReadiness.Missing m = r == null ? RenameReadiness.Missing.READINESS_UNREADABLE
                : r.readinessMissing(idReadersPresent.getAsBoolean());
            // The facts behind NONE are monotone (a drop move that completed stays complete, a changeset that applied stays applied), so a
            // sample that timed out after a NONE does not take it back: the last NONE stands until a read says otherwise.
            return m == RenameReadiness.Missing.READINESS_UNREADABLE && readyOnce ? RenameReadiness.Missing.NONE : m;
        } catch (RuntimeException e) {
            return readyOnce ? RenameReadiness.Missing.NONE : RenameReadiness.Missing.READINESS_UNREADABLE;
        }
    }

    /** The context of the session the reader keeps between samples; null with none open or with a reader that keeps none. For a test. */
    DSLContext keptSessionCtxForTests() {
        return reader instanceof DbReader d ? d.keptSessionCtx() : null;
    }

    /** Reads now, outside the schedule, for a consumer that must not wait for the next sample. */
    public CompletionCheck.Result refresh() {
        publish();
        return latest;
    }

    /**
     * The worker finished a move ({@code completed_at} is recorded): read again, off the worker's thread. A burst of events is
     * one read. Never throws and never blocks the caller.
     */
    public void onMoveCompleted() {
        requestRead();
    }

    /** A PCI reconciler pass ended: read again, as {@link #onMoveCompleted}. */
    public void onReconcilerPassEnded() {
        requestRead();
    }

    /**
     * The id-unique-index pass built or dropped an index (gate 3 requires them): read again, as {@link #onMoveCompleted}, so the latch is written and
     * the boot floor re-evaluated at once and not at the next 60 s poll (RDR-229 P4.0).
     */
    public void onIdIndexPassBuilt() {
        requestRead();
    }

    private void requestRead() {
        readOwed.set(true);
        Executor e = eventExecutor;
        if (e == null || closed) {
            return;   // before start: the first sample reads everything
        }
        try {
            e.execute(this::readIfOwed);
        } catch (RuntimeException rejected) {
            // the schedule was shut down by close(): nothing to read for
        }
    }

    private void readIfOwed() {
        if (!readOwed.getAndSet(false)) {
            return;   // an earlier event's read already covered this one
        }
        sampleSafely();
    }

    /** Reads when {@link #SAFETY_POLL} has passed since the last sample (an event's or the poll's own). Public to the schedule and the tests. */
    void pollIfDue() {
        Instant last = lastSampleAt;
        if (last == null || !clock.instant().isBefore(last.plus(safetyPoll))) {
            sampleSafely();
        }
    }

    private void sampleSafely() {
        try {
            publish();
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable t) {   // a surprise costs one sample, never the thread
            log.warn("event=rdr229_completion_failed cause=\"{}\"", FailureHandler.oneLine(t.toString()));
        }
    }

    /** Samples once now, then on the two events, with a read every {@link #SAFETY_POLL} behind them, on a daemon thread. A second call does nothing. */
    public synchronized void start() {
        start(SAFETY_POLL);
    }

    synchronized void start(Duration safetyPoll) {
        if (scheduler != null) {
            return;
        }
        this.safetyPoll = safetyPoll;
        scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "rdr229-completion-check");
            t.setDaemon(true);
            return t;
        });
        if (eventExecutor == null) {
            eventExecutor = scheduler;   // events read on the schedule's own thread, so reads never overlap
        }
        long tickMs = Math.min(TICK.toMillis(), safetyPoll.toMillis());
        scheduler.execute(this::sampleSafely);
        scheduler.scheduleWithFixedDelay(this::pollIfDueSafely, tickMs, tickMs, TimeUnit.MILLISECONDS);
    }

    private void pollIfDueSafely() {
        try {
            pollIfDue();
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable t) {
            log.warn("event=rdr229_completion_failed cause=\"{}\"", FailureHandler.oneLine(t.toString()));
        }
    }

    @Override
    public void close() {
        ScheduledExecutorService s;
        synchronized (this) {
            s = scheduler;
            scheduler = null;
        }
        if (s != null) {
            s.shutdownNow();
        }
        closed = true;
        registry.rdr229Completion(null);
        registry.finish(RESTART_ENTRY_ID);
        try {
            reader.abort();
        } finally {
            reader.close();
        }
    }

    /** Test seam, package-private and never called by production code: replaces the id-readers signal (a test of the one-row regime injects {@code () -> true}). */
    void idReadersPresent(java.util.function.BooleanSupplier present) {
        this.idReadersPresent = Objects.requireNonNull(present, "present");
    }

    /** Test seam: how long after a deferred latch the retry is scheduled. */
    void latchRetry(Duration retry) {
        this.latchRetry = Objects.requireNonNull(retry, "retry");
    }

    /**
     * The after-commit hint: a latch write that gave up on the rename lock asks for another read after {@link #LATCH_RETRY}, on the schedule's
     * thread, rather than at the safety poll (nothing before {@link #start}: the first sample reads everything).
     */
    private void scheduleRetry() {
        readOwed.set(true);
        ScheduledExecutorService sch = scheduler;
        if (sch == null || closed) {
            return;
        }
        try {
            sch.schedule(this::requestRead, latchRetry.toMillis(), TimeUnit.MILLISECONDS);
        } catch (RuntimeException rejected) {
            // the schedule was shut down by close(): nothing to read for
        }
    }

    /**
     * One sample: evaluates the check and keeps the result for {@link #statusJson}.
     *
     * @return how many things the field lists as waiting (the summary while a gate waits, plus a row per missing CHECK and per
     *         table whose CHECK is NOT VALID), or -1 when the check could not be read (the field stays as it was)
     */
    int publish() {
        synchronized (sampleLock) {
            if (closed) {
                return -1;
            }
            lastSampleAt = clock.instant();
            CompletionCheck.Result result;
            long readStarted = System.nanoTime();
            try {
                result = reader.read();
                lastError = null;
            } catch (RuntimeException e) {
                logFirstSample("unreadable", readStarted);
                String cause = FailureHandler.oneLine(e.toString());
                if (!cause.equals(lastError)) {
                    log.warn("event=rdr229_completion_unreadable cause=\"{}\"", cause);
                    lastError = cause;
                }
                return -1;
            }
            // The service's Gate3 signal (the flag below, which Main's Gate3 reads) is set BEFORE the sample is published and before readyOnce: volatile
            // writes are seen in program order, so a rename that reads the readiness as NONE from this sample also sees the flag, and its one-row body's
            // helpers take the id forms the readers take (RenameGuard's one-row decision and every helper read the same signal). readinessOf adds the belt.
            if (result.gate3Latched() && !signalHeldForTests) {
                gate3Latched = true;
                gate3LatchPciOff = gate3LatchPciOff || result.gate3LatchPciOff();
            }
            latest = result;
            if (result.readinessMissing(idReadersPresent.getAsBoolean()) == RenameReadiness.Missing.NONE) {
                readyOnce = true;   // see the readiness: NONE is monotone
            }
            logFirstSample("ok", readStarted);
            if (!floorLiftedLogged.get() && gate3Latched() && readinessOrUnreadable() == RenameReadiness.Missing.NONE) {   // the floor's own two conditions, without its worker-cause read
                logFloorLifted("sample");
            }
            publishRestartEntry(result);
            long holding = (result.gate1() ? 1 : 0) + (result.gate2() ? 1 : 0) + (result.gate3() ? 1 : 0);
            return (holding < 3 ? 1 : 0) + (int) result.checks().stream().filter(c -> !c.present()).count()
                + byTable(result.violators()).size();
        }
    }

    /**
     * RDR-229 P3.7: while every stamp move is complete and a P3.5b changeset has not applied, the engine needs one restart, and says so in
     * {@code boot_work}, where {@code nx doctor} reads it; it leaves the list when the changesets have applied (the restart ran). Not the
     * three gates, which are not work ({@link CompletionBootWork}): a restart is the one step an operator takes, and it is what the entry names.
     */
    private void publishRestartEntry(CompletionCheck.Result result) {
        String what = null;
        String why = "nothing is lost: the restart is the step that applies them";
        if (result.restartNeeded()) {
            what = "restart the engine once: it applies the P3.5b changesets that a collection rename waits for ("
                + result.rename().missing().size() + " of " + result.rename().listed() + " not applied yet)";
        } else if (result.p41RestartNeeded()) {
            what = p41RestartText(result.rename().p41());
            why = "nothing is lost: the drop of the collection-name columns has completed, and the restart is the step that applies the rest of P4.1";
        }
        if (what != null) {
            if (registry.snapshot().stream().anyMatch(e -> RESTART_ENTRY_ID.equals(e.id()))) {
                registry.update(RESTART_ENTRY_ID, what, null, null, null);   // keeps startedAt: a sample is not a new run
            } else {
                registry.register(RESTART_ENTRY_ID, what, null, null, null, true, why);
            }
        } else {
            registry.finish(RESTART_ENTRY_ID);
        }
    }

    /** How many pending ids the entry names before it says "and N more": the text rides {@code /v1/status}, so it stays short. */
    static final int P41_NAMED = 8;

    /** RDR-229 P4.1 (Phase D): the entry that asks for the one restart after the drop move, naming the changesets that wait for it. */
    static String p41RestartText(CompletionCheck.P41Restart p41) {
        java.util.List<String> missing = p41.missing();
        String named = String.join(", ", missing.subList(0, Math.min(P41_NAMED, missing.size())));
        return "restart the engine once: it applies the P4.1 changesets that wait for the drop move (" + missing.size() + " of " + p41.listed()
            + " not applied yet: " + named + (missing.size() > P41_NAMED ? " and " + (missing.size() - P41_NAMED) + " more" : "") + ")";
    }

    /** One table whose stamp is done and whose CHECK(s) are still NOT VALID: every such constraint of it, with the summed counts. */
    record TableWait(String table, java.util.List<String> constraints, long orphans, long unstamped, boolean counted) { }

    /**
     * One row per table: a table with two name columns (chash_remap, reembed_jobs) has a CHECK per column, and the operator sees one
     * VALIDATE waiting that names every one of them, with the sum.
     */
    static java.util.List<TableWait> byTable(java.util.List<CompletionCheck.Violators> all) {
        Map<String, TableWait> merged = new LinkedHashMap<>();
        for (CompletionCheck.Violators v : all) {
            merged.merge(v.table(), new TableWait(v.table(), java.util.List.of(v.constraint()), v.orphans(), v.unstamped(), v.counted()),
                (a, b) -> {
                    var constraints = new java.util.ArrayList<>(a.constraints());
                    constraints.addAll(b.constraints());
                    return new TableWait(a.table(), java.util.List.copyOf(constraints), a.orphans() + b.orphans(),
                        a.unstamped() + b.unstamped(), a.counted() && b.counted());
                });
        }
        return java.util.List.copyOf(merged.values());
    }

    static String summary(CompletionCheck.Result r) {
        long total = r.labels().size();
        long unsatisfied = total - r.labelsSatisfied();
        String g1 = r.gate1() ? "holds"
            : "waits (" + unsatisfied + " of " + total + " stamp moves incomplete"
                + (r.supersededByCheckPresent() ? "" : "; the superseded_by CHECK is missing") + ")";
        String g2 = r.gate2() ? "holds" : (r.gate1() ? "waits (a swap or validation move is incomplete)" : "waits on gate 1");
        String g3 = r.gate3() ? (r.gate3PciNotApplicable() ? "holds (per-collection indexing is off: no id index is required)" : "holds")
            : "waits: " + r.gate3Why();
        return "gate 1 " + g1 + "; gate 2 " + g2 + "; gate 3 " + g3 + (r.gate3Latched() ? "; gate 3 latched" : "")
            + (r.idIndexInvalid() ? "; an id-predicate index is INVALID" : "");
    }

    static String missing(CompletionCheck.CheckState c, CompletionCheck.Result r) {
        if (CompletionCheck.SUPERSEDED_BY_CHECK.equals(c.constraint())) {
            // no count: the text goes out on the unauthenticated /v1/status (the caller's own count is on the counts route)
            return "waits: " + c.constraint() + " is not on " + c.table() + " yet; registry rows with a blank model_version and no "
                + "superseded_by_id hold its changeset back "
                + "(D2's repair move or the superseded_by stamp clears them, then the next boot adds it); the switch is refused until then";
        }
        return "missing: " + c.constraint() + " is not on " + c.table() + "; the switch is refused until it is restored "
            + "(its changeset text is in vectors-068-collection-id-expand.xml)";
    }

    /**
     * The operator text of a table whose stamp move is done and whose CHECK stays NOT VALID. It carries no count and no name: it goes out
     * on the unauthenticated {@code /v1/status}, so a number of orphan or unstamped rows (which describes tenants) is not in it; a caller
     * reads its own counts from {@code GET /v1/catalog/rdr229_completion_counts} ({@link CompletionTenantCounts}) and says which of the
     * two shapes applies. The move does not run again on its own (it is complete), so registering the missing collection does not
     * stamp the rows: the step is {@code nexus.rdr229_restamp} (vectors-071), which registers the table's stamp move once more,
     * guarded to run only when the table's stamp move is complete, a CHECK of the table is NOT VALID and no orphan row remains. The
     * new move stamps the rows and validates the CHECK(s). An orphan row (name set, id NULL, no registry row) is write-frozen: the
     * CHECK refuses any UPDATE of it, whatever the update sets, until its collection is registered or the row is deleted.
     */
    static String validateWaits(TableWait w) {
        return "waits: " + String.join(", ", w.constraints()) + " on " + w.table() + " is NOT VALID while rows remain that it refuses: "
            + "orphan rows (a collection name no registry row of their tenant carries) and rows the stamp has not given an id yet. "
            + "An orphan row is write-frozen: any UPDATE of it fails with SQLSTATE 23514 until its collection is registered or the row is deleted. "
            + "To finish: register each missing collection or delete the orphan rows, if there are any, then run  SELECT nexus.rdr229_restamp('"
            + w.table() + "');  as the migrating role. It re-registers this table's stamp move once no orphan remains; the move stamps "
            + "the rows and validates the CHECK. With no orphan row, that restamp step alone finishes it.";
    }

    /** The reader of a running engine: its own read-only admin session, kept between samples and replaced after a failure. */
    private static final class DbReader implements Reader {
        private final AdminConnection admin;
        private final CompletionCheck.ReadSet readSet;
        private final CompletionCheck.Gate3Source gate3;
        private final java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras;
        private final CompletionCheck.Gate3LatchWriter latchWriter;
        private final CompletionCheck.ViolatorCounter counter;
        private final java.util.function.Supplier<java.util.Set<String>> p35b;
        /** Asked when the latch write gave up (the rename lock was held past its bound); set by the owner after construction. */
        volatile Runnable onLatchDeferred = () -> { };
        private final Clock clock;
        private volatile AdminDdlSession session;
        /** Once the latch is seen, the coverage read (a catalog walk and registry reads over every leaf) is repeated only this often. */
        private volatile boolean latchedSeen;
        /** When the latch write first failed in the current run of failures; null when the last write succeeded or none has failed. */
        private volatile java.time.Instant latchWriteFailingSince;
        private final Duration latchedCoveragePeriod;
        private volatile java.time.Instant coverageAt;
        private volatile java.util.Optional<CompletionCheck.IdIndexCoverage> coverage;

        DbReader(AdminConnection admin, CompletionCheck.ReadSet readSet, CompletionCheck.Gate3Source gate3,
                 java.util.List<java.util.function.Predicate<DSLContext>> gate3Extras, CompletionCheck.Gate3LatchWriter latchWriter,
                 Clock clock, boolean latchedAtBoot, Duration latchedCoveragePeriod,
                 java.util.function.Supplier<java.util.Set<String>> p35b) {
            this.p35b = Objects.requireNonNull(p35b, "p35b");
            this.admin = Objects.requireNonNull(admin, "admin");
            this.readSet = Objects.requireNonNull(readSet, "readSet");
            this.clock = Objects.requireNonNull(clock, "clock");
            this.latchedSeen = latchedAtBoot;
            this.latchedCoveragePeriod = latchedCoveragePeriod;
            CompletionCheck.Gate3Source source = Objects.requireNonNull(gate3, "gate3");
            this.gate3 = ctx -> throttled(source, ctx);
            this.gate3Extras = java.util.List.copyOf(gate3Extras);
            this.latchWriter = Objects.requireNonNull(latchWriter, "latchWriter");
            this.counter = new CachedCounter(CompletionCheck.DIRECT, clock, VIOLATOR_TTL);
        }

        /** The kept session's context, or null when none is open (a test reads what a sample left on the session). */
        DSLContext keptSessionCtx() {
            AdminDdlSession s = session;
            return s == null ? null : s.ctx();
        }

        @Override
        public CompletionCheck.Result read() {
            try {
                AdminDdlSession s = session;
                if (s == null || s.isCancelled()) {
                    s = AdminDdlSession.open(admin, new AdminDdlSession.Settings("nexus-rdr229-completion", 0L,
                        "rdr229 completion check", "nexus", "data_moves", "none"), false);
                    // The check reads and reports. Held at the server: a write on this session raises 25006.
                    s.setSession("default_transaction_read_only", "on");
                    session = s;
                }
                CompletionCheck.Result result = CompletionCheck.evaluate(s.ctx(), readSet, gate3, counter, gate3Extras, this::writeLatch, p35b);
                latchedSeen = latchedSeen || result.gate3Latched();
                return result;
            } catch (RuntimeException e) {
                close();   // a failed session is replaced on the next sample
                throw e;
            }
        }

        /**
         * Once gate 3 has latched the latched value is all the readers go by, but {@code id_index_invalid} still comes from the coverage read: so it
         * is repeated at most every {@link #LATCHED_COVERAGE_PERIOD}, and an earlier answer (never an unknown one) is reused between. Before the
         * latch every sample reads.
         */
        private java.util.Optional<CompletionCheck.IdIndexCoverage> throttled(CompletionCheck.Gate3Source source, DSLContext ctx) {
            var kept = coverage;
            var at = coverageAt;
            if (latchedSeen && kept != null && kept.isPresent() && at != null
                && Duration.between(at, clock.instant()).compareTo(latchedCoveragePeriod) < 0) {
                return kept;
            }
            var read = source.read(ctx);
            if (read.isPresent()) {
                coverage = read;
                coverageAt = clock.instant();
            }
            return read;
        }

        /**
         * The latch write, on a session of its own: the check's session is read only at the server. One short session when gate 3 first holds
         * ({@code INSERT ... ON CONFLICT DO NOTHING}); a failure is the check's to log, and the next read tries again.
         */
        private void writeLatch(DSLContext readCtx, String gate, boolean pciOff) {
            try {
                latchWriter.latch(() -> {
                    String version = dev.nexus.service.http.VersionHandler.resolveReleaseVersion();
                    try (AdminDdlSession w = AdminDdlSession.open(admin, new AdminDdlSession.Settings("nexus-rdr229-gate-latch", 0L,
                            "rdr229 gate latch", "nexus", "rdr229_gate_latch", "none"), false)) {
                        CompletionCheck.insertLatch(w.ctx(), gate, version == null ? "dev" : version, pciOff);
                    }
                });
                latchWriteFailingSince = null;
            } catch (RuntimeException e) {
                // The write waits for renames in flight and gives up at its lock bound; the next pass tries again. A failure that keeps
                // coming means a rename (or a stuck writer) outlasts every attempt: say for how long.
                var since = latchWriteFailingSince;
                if (since == null) {
                    latchWriteFailingSince = clock.instant();
                } else {
                    log.warn("event=rdr229_gate3_latch_write_keeps_failing elapsed_since_first_failure_s={} cause=\"{}\"",
                        Duration.between(since, clock.instant()).toSeconds(), e.toString());
                }
                onLatchDeferred.run();
                throw e;
            }
        }

        @Override
        public void abort() {
            AdminDdlSession s = session;
            if (s != null) {
                s.cancel();
            }
        }

        @Override
        public void close() {
            AdminDdlSession s = session;
            session = null;
            if (s != null) {
                s.close();
            }
        }
    }

    /** A violating-row counter that keeps each table's answer for {@code ttl}; a count that failed is not kept. */
    static final class CachedCounter implements CompletionCheck.ViolatorCounter {
        private final CompletionCheck.ViolatorCounter delegate;
        private final Clock clock;
        private final Duration ttl;
        private final Map<String, Kept> kept = new HashMap<>();

        private record Kept(CompletionCheck.Violators value, Instant at) { }

        CachedCounter(CompletionCheck.ViolatorCounter delegate, Clock clock, Duration ttl) {
            this.delegate = delegate;
            this.clock = clock;
            this.ttl = ttl;
        }

        @Override
        public synchronized CompletionCheck.Violators count(DSLContext ctx, P31Checks.Row row) {
            Kept k = kept.get(row.constraint());
            Instant now = clock.instant();
            if (k != null && Duration.between(k.at(), now).compareTo(ttl) < 0) {
                return k.value();
            }
            CompletionCheck.Violators fresh = delegate.count(ctx, row);
            if (fresh.counted()) {
                kept.put(row.constraint(), new Kept(fresh, now));
            } else {
                kept.remove(row.constraint());
            }
            return fresh;
        }
    }
}
