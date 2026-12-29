// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * nexus-qouqu.1.18: the move worker's watch over background workers no CALL supervises, between CALLs and on its thread only.
 * A worker's time runs from when this process first sees it so: right after its CALL failed, or at the first pass after an
 * engine restart. Past the bound, a chunk worker of an open, unpaused move marks that move as needing an operator, and a chunk
 * worker of a registered move, open or not, is terminated once a single lock wait of its own has lasted the minimum. A wait met
 * in passing is part of working, and a working chunk is never ended. Any other background worker is logged and left.
 */
final class PriorWorkerSweep {

    /** The step of a needs-an-operator entry for a chunk worker past its bound that is still alive. */
    static final String STEP = "prior_worker";
    /** The step once that worker is gone and the move has not committed a chunk since. */
    static final String STEP_GONE = "prior_worker_gone";

    private static final String ENDING = "a chunk worker of an earlier CALL outlived its bound while waiting on a lock and is "
        + "being ended (event=data_move_prior_worker_terminated names what held it); the move stays listed until it commits "
        + "another chunk";
    private static final String WORKING = "a chunk worker of an earlier CALL is still working past its bound; it is ended only "
        + "once one lock wait has lasted %d s, so if it makes no progress find what it waits for with pg_blocking_pids on its "
        + "pid (event=data_move_prior_worker_found)";

    private final Clock clock;
    private final MoveStates states;
    private final String callName;
    private final Map<Worker, Seen> seen = new HashMap<>();

    /** A backend, not just a pid: a pid is recycled, a pid with its start time is not. */
    private record Worker(int pid, OffsetDateTime backendStart) { }

    private static final class Seen {
        private final Instant since;
        private boolean overdueLogged;

        private Seen(Instant since) {
            this.since = since;
        }
    }

    /** Test seam: runs after the move is marked and just before its worker is ended. */
    Runnable beforeEndHook;

    PriorWorkerSweep(Clock clock, MoveStates states, String callName) {
        this.clock = Objects.requireNonNull(clock, "clock");
        this.states = Objects.requireNonNull(states, "states");
        this.callName = Objects.requireNonNull(callName, "callName");
    }

    /**
     * Starts the clock of every background worker not seen before, and drops those that have gone.
     *
     * @return the background workers alive now
     */
    List<PriorWorkers.Blocker> observe(DSLContext ctx) {
        var alive = PriorWorkers.list(ctx, callName).stream().filter(PriorWorkers.Blocker::background).toList();
        Set<Worker> present = new HashSet<>();
        Instant now = clock.instant();
        for (var b : alive) {
            var key = new Worker(b.pid(), b.backendStart());
            present.add(key);
            if (seen.putIfAbsent(key, new Seen(now)) == null && b.moveLabel() != null) {
                MoveEvents.priorWorkerFound(b.moveLabel(), b.pid(), b.lockWait() != null);
            }
        }
        seen.keySet().retainAll(present);
        states.priorWorkersPresent(present.stream().map(PriorWorkerSweep::id).collect(java.util.stream.Collectors.toSet()));
        return alive;
    }

    /**
     * One look, before a pass: pages and ends what is past {@code bound}, and lifts the page of a move that is advancing again.
     * It runs with no move open too: a worker of the last move to fail or be superseded has nothing else to end it.
     */
    void sweep(DSLContext ctx, List<DataMove> open, Duration bound, Duration minLockWait) {
        int boundMs = Math.toIntExact(bound.toMillis());
        for (var b : observe(ctx)) {
            var key = new Worker(b.pid(), b.backendStart());
            Seen s = seen.get(key);
            Duration unsupervised = Duration.between(s.since, clock.instant());
            if (unsupervised.compareTo(bound) < 0) {
                continue;
            }
            if (b.moveLabel() == null) {   // not a chunk of a registered move: nothing says whose it is
                if (!s.overdueLogged && !open.isEmpty()) {   // with no move open it holds nothing up
                    s.overdueLogged = true;
                    MoveEvents.priorWorkerOverdue(b.pid(), unsupervised.toSeconds(), boundMs, b.lockWait() != null);
                }
                continue;
            }
            var move = open.stream().filter(m -> m.label().equals(b.moveLabel())).findFirst();
            boolean paused = move.map(DataMove::paused).orElse(false);
            boolean stuck = b.lockWait() != null && b.lockWait().compareTo(minLockWait) >= 0;
            boolean paged = move.isPresent() && !paused;
            if (paged) {
                page(ctx, move.get(), id(key), boundMs, stuck, minLockWait);
            }
            if (stuck) {
                if (beforeEndHook != null) {
                    beforeEndHook.run();
                }
                boolean exited = PriorWorkers.end(ctx, b);
                MoveEvents.priorWorkerTerminated(b.moveLabel(), b.pid(), unsupervised.toSeconds(), boundMs,
                    b.lockWait().toSeconds(), b.blockedBy(), paused, exited);
                if (!exited && paged) {   // still running after all: the next look tries again
                    states.workerOverdue(b.moveLabel(), id(key), boundMs, DataMoveRuns.progress(ctx, b.moveLabel()).done());
                }
                if (exited) {
                    seen.remove(key);
                    states.priorWorkersPresent(seen.keySet().stream().map(PriorWorkerSweep::id)
                        .collect(java.util.stream.Collectors.toSet()));
                }
            }
        }
        for (DataMove m : open) {
            if (states.hasOverdueWorker(m.label())) {
                var progress = DataMoveRuns.progress(ctx, m.label());
                states.recovered(m.label(), progress.done(), progress.total());
            }
        }
    }

    /** The fence found no worker at all: whatever was overdue has gone. */
    void drained() {
        seen.clear();
        states.priorWorkersPresent(Set.of());
    }

    /** Marks the move, as ending its worker when {@code ending}, and logs the page when the mark is new. */
    private void page(DSLContext ctx, DataMove move, String worker, int boundMs, boolean ending, Duration minLockWait) {
        long done = DataMoveRuns.progress(ctx, move.label()).done();
        boolean first = ending ? states.workerEnding(move.label(), worker, boundMs, done)
            : states.workerOverdue(move.label(), worker, boundMs, done);
        if (first) {
            MoveEvents.needsOperator(move.label(), STEP, null, boundMs, move.transientRetries(), false,
                ending ? ENDING : String.format(Locale.ROOT, WORKING, minLockWait.toSeconds()));
        }
    }

    private static String id(Worker w) {
        return w.pid() + "@" + w.backendStart();
    }
}
