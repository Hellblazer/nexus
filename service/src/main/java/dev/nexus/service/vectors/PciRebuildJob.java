// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * RDR-270 (nexus-w47y6.19), the operator's job that rebuilds every per-collection index the partitioned search's build gate
 * ({@link PciBuildGate}) leaves out, at m 16 and ef_construction 200 ({@link PciRedRemedy#NEW_BUILD}). Sam's ruling of 2026-12-22 (T2
 * {@code nexus/sam-rdr270-old-indexes-2026-12-22}): run only when the operator starts it, never at boot (the 2026-11-10 rule against
 * boot-time data migrations), and visible and resumable.
 *
 * <p><b>Who runs it.</b> The job is a request held here and carried out by the reconciler's pass ({@link PciReindexPhase#runRebuildJob}), on
 * the engine that holds the builder lock, because that pass owns the one admin connection that may run {@code ALTER INDEX} and
 * {@code REINDEX}. {@link #request} only records it; a request to an engine that does not hold the lock stays {@code requested}, which the
 * status shows with the engine's builder state.
 *
 * <p><b>Resumable.</b> What is left to do is read from the anchors at the start of each run, never kept here: an index that passes the gate is
 * skipped, so a second request after a finished or an interrupted run, a restart included, rebuilds only what still fails. A run that the pass
 * cuts short (the engine stops, the lock is lost) goes back to {@code requested} and the next pass takes it up again; a failed index is
 * reported and left for the next request. One job at a time; it lives in memory, like the engine's other jobs, and a restart forgets its report
 * but not its work.
 *
 * <p><b>Visible.</b> {@link #status} is the whole report: the state, the counts, the index being rebuilt, and one entry per index with its
 * outcome (the same facts are logged as {@code event=pci_rebuild_*}). It names indexes, which embed a tenant hash, so the route that serves it is
 * the operator's.
 */
public final class PciRebuildJob {

    /** The job's state. */
    public enum State {
        /** Recorded; the next pass of the engine that holds the builder lock takes it up. */
        REQUESTED,
        /** A pass is running it now. */
        RUNNING,
        /** Every index it found has an outcome. Some may have failed: a new request retries them. */
        DONE,
        /** The operator stopped it. */
        STOPPED,
        /** The run itself failed (not an index): {@code error} says how. A new request starts again. */
        FAILED;

        public String wire() {
            return name().toLowerCase(java.util.Locale.ROOT);
        }
    }

    /** One index's outcome. {@code from} is the build the anchor recorded ({@code 32/200}, {@code unrecorded}); {@code outcome} is {@code rebuilt} (or {@code rebuilt_anchor_owed}: the new anchor is written by the next pass), {@code would_rebuild}, {@code failed:<ddl outcome>} or {@code skipped:<why>}. */
    public record Entry(String index, String leaf, String collection, String from, String outcome, long ms) {
        Map<String, Object> wire() {
            var m = new LinkedHashMap<String, Object>();
            m.put("index", index);
            m.put("leaf", leaf);
            m.put("collection", collection);
            m.put("from", from);
            m.put("outcome", outcome);
            m.put("ms", ms);
            return m;
        }
    }

    /** The most entries a report keeps; the counts stay exact past it. */
    static final int MAX_ENTRIES = 2000;

    /** What a start answers: the job, and whether this call created it. */
    public record Started(String jobId, boolean created) { }

    /** A request for the other mode while one is open. */
    public static final class Conflict extends RuntimeException {
        private final String jobId;

        Conflict(String jobId, boolean dryRun) {
            super("a " + (dryRun ? "dry-run" : "rebuild") + " job is open (" + jobId + "); wait for it or stop it");
            this.jobId = jobId;
        }

        public String jobId() {
            return jobId;
        }
    }

    private final Clock clock;
    private String id;
    private boolean dryRun;
    private State state;
    private Instant requestedAt;
    private Instant startedAt;
    private Instant finishedAt;
    private boolean stopRequested;
    private int found;
    private int rebuilt;
    private int failed;
    private int skipped;
    private int listed;
    private int leavesSkipped;
    private String error;
    private int runs;
    private String current;
    private final List<Entry> entries = new ArrayList<>();

    public PciRebuildJob() {
        this(Clock.systemUTC());
    }

    PciRebuildJob(Clock clock) {
        this.clock = clock;
    }

    /**
     * Record a request. While one is {@code requested} or {@code running}, the same mode is handed that job and the other mode is a
     * {@link Conflict}; otherwise a new job replaces the last report.
     */
    public synchronized Started request(boolean dryRun) {
        if (state == State.REQUESTED || state == State.RUNNING) {
            if (this.dryRun != dryRun) {
                throw new Conflict(id, this.dryRun);
            }
            return new Started(id, false);
        }
        id = UUID.randomUUID().toString();
        this.dryRun = dryRun;
        state = State.REQUESTED;
        requestedAt = clock.instant();
        startedAt = null;
        finishedAt = null;
        stopRequested = false;
        found = rebuilt = failed = skipped = listed = leavesSkipped = runs = 0;
        error = null;
        current = null;
        entries.clear();
        return new Started(id, true);
    }

    /**
     * Stop the job: a {@code requested} one at once, a {@code running} one after the index it is rebuilding (a REINDEX is not interrupted).
     *
     * @return whether there was a job to stop
     */
    public synchronized boolean stop() {
        if (state == State.REQUESTED) {
            state = State.STOPPED;
            finishedAt = clock.instant();
            return true;
        }
        if (state == State.RUNNING) {
            stopRequested = true;
            return true;
        }
        return false;
    }

    // -- the pass's side ---------------------------------------------------------------------------------------------

    /** The pass takes a {@code requested} job up: true when it is now {@code running} and is the pass's to run. */
    synchronized boolean take() {
        if (state != State.REQUESTED) {
            return false;
        }
        state = State.RUNNING;
        runs++;
        if (startedAt == null) {
            startedAt = clock.instant();
        }
        return true;
    }

    synchronized boolean dryRun() {
        return dryRun;
    }

    synchronized boolean stopRequested() {
        return stopRequested;
    }

    /** This run found {@code n} indexes that fail the gate (the first run's figure stays: the later ones are what is left). */
    synchronized void found(int n, int leavesSkipped) {
        if (runs == 1) {
            found = n;
        }
        this.leavesSkipped = leavesSkipped;
    }

    synchronized void running(String index) {
        current = index;
    }

    synchronized void record(Entry e) {
        current = null;
        if (e.outcome().startsWith("rebuilt")) {
            rebuilt++;
        } else if (e.outcome().equals("would_rebuild")) {
            listed++;
        } else if (e.outcome().startsWith("failed")) {
            failed++;
        } else if (e.outcome().startsWith("skipped")) {
            skipped++;
        }
        if (entries.size() < MAX_ENTRIES) {
            entries.add(e);
        }
    }

    /** The run itself failed; the job ends {@code failed} and says how. */
    synchronized void fail(String error) {
        current = null;
        this.error = error;
        state = State.FAILED;
        finishedAt = clock.instant();
    }

    /** The run is over: {@code complete} when it reached the end of its list (or was stopped); false hands the job to the next pass. */
    synchronized void end(boolean complete) {
        current = null;
        if (!complete) {
            state = State.REQUESTED;   // cut short by the pass: the next pass reads what is left from the anchors
            return;
        }
        state = stopRequested ? State.STOPPED : State.DONE;
        finishedAt = clock.instant();
    }

    // -- the report --------------------------------------------------------------------------------------------------

    /** The report of the latest job, or null when none was ever requested. */
    public synchronized Map<String, Object> status() {
        if (id == null) {
            return null;
        }
        var m = new LinkedHashMap<String, Object>();
        m.put("job_id", id);
        m.put("state", state.wire());
        m.put("dry_run", dryRun);
        m.put("target", Map.of("m", PciRedRemedy.NEW_BUILD.m(), "ef_construction", PciRedRemedy.NEW_BUILD.efConstruction()));
        m.put("requested_at", String.valueOf(requestedAt));
        m.put("started_at", startedAt == null ? null : startedAt.toString());
        m.put("finished_at", finishedAt == null ? null : finishedAt.toString());
        m.put("found", found);
        m.put("rebuilt", rebuilt);
        m.put("failed", failed);
        m.put("skipped", skipped);
        m.put("would_rebuild", listed);
        m.put("remaining", Math.max(0, found - rebuilt - failed - skipped - listed));
        m.put("leaves_skipped", leavesSkipped);
        m.put("stopping", stopRequested && state == State.RUNNING);
        m.put("current", current);
        m.put("error", error);
        m.put("entries", entries.stream().map(Entry::wire).toList());
        return m;
    }

    /** The state, for a test. */
    synchronized State state() {
        return state;
    }
}
