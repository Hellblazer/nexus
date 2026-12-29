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
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * nexus-qouqu.1.18: the move worker's watch over background workers no CALL supervises, between CALLs and on its thread only.
 * A worker's time runs from when this process first sees it so: right after its CALL failed, or at the first pass after an
 * engine restart. Past the bound, a chunk worker of an open, unpaused move marks that move as needing an operator, and a chunk
 * worker of a registered move that is waiting on a lock is terminated. One that is not waiting on a lock is working, and is
 * never ended. Any other background worker is logged and left.
 */
final class PriorWorkerSweep {

    /** The step of a needs-an-operator entry that stands for an overdue chunk worker, not for a failed pass. */
    static final String STEP = "prior_worker";

    private final Clock clock;
    private final MoveStates states;
    private final String callName;
    private final Map<Worker, Seen> seen = new HashMap<>();

    /** A backend, not just a pid: a pid is recycled, a pid with its start time is not. */
    private record Worker(int pid, OffsetDateTime backendStart) { }

    private static final class Seen {
        private final Instant since;
        private boolean lockWaiting;
        private boolean overdueLogged;

        private Seen(Instant since, boolean lockWaiting) {
            this.since = since;
            this.lockWaiting = lockWaiting;
        }
    }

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
            if (seen.putIfAbsent(key, new Seen(now, b.lockWaiting())) == null) {
                MoveEvents.priorWorkerFound(b.moveLabel(), b.pid(), b.lockWaiting());
            }
        }
        seen.keySet().retainAll(present);
        states.priorWorkersPresent(present.stream().map(PriorWorkerSweep::id).collect(java.util.stream.Collectors.toSet()));
        return alive;
    }

    /** One look, before a pass: pages and ends what is past {@code bound}, and lifts the page of a move that is advancing again. */
    void sweep(DSLContext ctx, List<DataMove> open, Duration bound) {
        int boundMs = Math.toIntExact(bound.toMillis());
        for (var b : observe(ctx)) {
            var key = new Worker(b.pid(), b.backendStart());
            Seen s = seen.get(key);
            boolean waitedBefore = s.lockWaiting;
            s.lockWaiting = b.lockWaiting();
            Duration unsupervised = Duration.between(s.since, clock.instant());
            if (unsupervised.compareTo(bound) < 0) {
                continue;
            }
            if (b.moveLabel() == null) {   // not a chunk of a registered move: nothing says whose it is
                if (!s.overdueLogged) {
                    s.overdueLogged = true;
                    MoveEvents.priorWorkerOverdue(b.pid(), unsupervised.toSeconds(), boundMs, b.lockWaiting());
                }
                continue;
            }
            var move = open.stream().filter(m -> m.label().equals(b.moveLabel())).findFirst();
            boolean paused = move.map(DataMove::paused).orElse(false);
            if (move.isPresent() && !paused) {
                page(ctx, move.get(), id(key), boundMs);
            }
            // two looks in a row on a lock: a chunk that waits a moment on its way is not ended for where one look found it
            if (b.lockWaiting() && waitedBefore) {
                boolean exited = PriorWorkers.end(ctx, b);
                MoveEvents.priorWorkerTerminated(b.moveLabel(), b.pid(), unsupervised.toSeconds(), boundMs, paused, exited);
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

    private void page(DSLContext ctx, DataMove move, String worker, int boundMs) {
        if (states.workerOverdue(move.label(), worker, boundMs, DataMoveRuns.progress(ctx, move.label()).done())) {
            MoveEvents.needsOperator(move.label(), STEP, null, boundMs, move.transientRetries(), false,
                "a chunk worker of an earlier CALL outlived its bound; it is ended only if it is waiting on a lock, so find what "
                    + "it waits for with pg_blocking_pids on its pid (event=data_move_prior_worker_found)");
        }
    }

    private static String id(Worker w) {
        return w.pid() + "@" + w.backendStart();
    }
}
