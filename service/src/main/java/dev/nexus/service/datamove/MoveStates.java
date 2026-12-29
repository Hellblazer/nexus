// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.log.SecretMask;

import java.time.Clock;
import java.time.Instant;
import java.util.Collection;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Collectors;

/**
 * The worker's in-memory view of its moves, fed on the admin connection and read by boot_work and the nx doctor line. One
 * entry per move label: an open move while it is open, and a failed move until a move supersedes it.
 */
public final class MoveStates implements MoveReporter {

    /** What the worker last did with a move. */
    public enum Kind { WORKING, BLOCKED, FAILED, PAUSED, RUNS_COMPLETE }

    /**
     * {@code reason} is set for {@link Kind#BLOCKED} and {@link Kind#FAILED} and null otherwise; {@code pausedBy} for
     * {@link Kind#PAUSED}. {@code since} is when the kind and reason were entered, and {@code updatedAt} the last time the
     * worker reported the move, which is what a retry waits from. {@code firstBlockedAt} is when the move was first
     * blocked in the run of blocked passes and retries it is in (a retry in flight is {@link Kind#WORKING}, so
     * {@code since} restarts with it); null until the move has been blocked, and cleared when it is paused, failed or its
     * runs complete. The last four describe the move's latest counted transient failure
     * ({@link FailureHandler.PageInfo}): {@code needsOperator} whether the move is in the needs-an-operator state it left
     * ({@link MoveRetryPolicy#needsOperator}, with the early rule latched), {@code step} the stage it failed in (null before this
     * process has seen one), {@code boundMs} the bound a timeout missed ({@link FailureHandler.PageInfo#NO_BOUND} for none) and
     * {@code terminatesIndexBuilds} whether that attempt ended the in-flight index builds. They are kept while the move is
     * retried ({@link Kind#WORKING}), replaced by the next failure, and cleared by a failed, paused or runs-complete report.
     */
    public record State(String label, Kind kind, String reason, String pausedBy, Instant since, Instant updatedAt,
                        Instant firstBlockedAt, boolean needsOperator, String step, int boundMs,
                        boolean terminatesIndexBuilds) { }

    /** A CALL in flight for a move: the run, the server backend that holds it, and when it began. */
    public record CallInFlight(String runLabel, int pid, Instant startedAt) { }

    private final Clock clock;
    private final Map<String, State> byLabel = new ConcurrentHashMap<>();
    private final Map<String, CallInFlight> calls = new ConcurrentHashMap<>();
    /** The moves whose needs-an-operator page this process has logged, so the worker's and the sampler's never double up. */
    private final java.util.Set<String> announced = ConcurrentHashMap.newKeySet();
    /**
     * The moves a chunk worker of an earlier CALL held past its bound (nexus-qouqu.1.18). Kept apart from {@link State}, which
     * says what failed passes mean: this is lifted by the move advancing again, not by a retry count.
     */
    private final Map<String, Overdue> overdueWorkers = new ConcurrentHashMap<>();

    /** The bound missed, the move's done chunks when first marked, and its overdue workers still alive and not being ended. */
    private record Overdue(int boundMs, long doneAtMark, Set<String> live) { }

    public MoveStates(Clock clock) {
        this.clock = Objects.requireNonNull(clock, "clock");
    }

    private void put(String label, Kind kind, String maskable, String pausedBy, FailureHandler.PageInfo page) {
        if (kind == Kind.FAILED || kind == Kind.PAUSED || kind == Kind.RUNS_COMPLETE) {
            overdueWorkers.remove(label);
        }
        String reason = SecretMask.mask(maskable);
        State old = byLabel.get(label);
        Instant now = clock.instant();
        // the time moves only when the kind or the reason does: a move that stays blocked keeps the time it first was
        Instant since = old != null && old.kind() == kind && Objects.equals(old.reason(), reason) ? old.since() : now;
        // blocked passes and the retries between them are one stretch: a retry that runs for hours is working, and the
        // move was still first blocked when it began
        Instant firstBlocked = switch (kind) {
            case BLOCKED -> old != null && old.firstBlockedAt() != null ? old.firstBlockedAt() : now;
            case WORKING -> old != null ? old.firstBlockedAt() : null;
            case FAILED, PAUSED, RUNS_COMPLETE -> null;
        };
        // the page: a blocked report brings its own (none: the move is not in the state this report knows of), a retry in
        // flight keeps the last, anything else clears it
        boolean needs = false;
        String step = null;
        int bound = FailureHandler.PageInfo.NO_BOUND;
        boolean builds = false;
        if (kind == Kind.BLOCKED && page != null) {
            needs = page.needsOperator();
            step = page.step();
            bound = page.boundMs();
            builds = page.terminatesIndexBuilds();
        } else if (kind == Kind.WORKING && old != null) {
            needs = old.needsOperator();
            step = old.step();
            bound = old.boundMs();
            builds = old.terminatesIndexBuilds();
        }
        byLabel.put(label, new State(label, kind, reason, pausedBy, since, now, firstBlocked, needs, step, bound, builds));
    }

    /**
     * A chunk worker of an earlier CALL of this move is past its bound.
     *
     * @param done the move's done chunks now
     * @return true when the move was not marked already, so the caller logs the page once
     */
    boolean workerOverdue(String label, String worker, int boundMs, long done) {
        boolean[] first = {false};
        overdueWorkers.compute(label, (k, o) -> {
            first[0] = o == null;
            Set<String> live = o == null ? new HashSet<>() : new HashSet<>(o.live());
            live.add(worker);
            return new Overdue(boundMs, o == null ? done : o.doneAtMark(), Set.copyOf(live));
        });
        return first[0];
    }

    /**
     * As {@link #workerOverdue}, for a worker that is about to be terminated: the mark is made, or kept, without it among the
     * live ones, in the one step, so no reader sees a worker that is being ended as still running.
     *
     * @return true when the move was not marked already
     */
    boolean workerEnding(String label, String worker, int boundMs, long done) {
        boolean[] first = {false};
        overdueWorkers.compute(label, (k, o) -> {
            first[0] = o == null;
            Set<String> live = o == null ? new HashSet<>() : new HashSet<>(o.live());
            live.remove(worker);
            return new Overdue(boundMs, o == null ? done : o.doneAtMark(), Set.copyOf(live));
        });
        return first[0];
    }

    /** The background workers alive now: any other overdue worker has gone. */
    void priorWorkersPresent(Set<String> alive) {
        overdueWorkers.replaceAll((k, o) -> alive.containsAll(o.live()) ? o
            : new Overdue(o.boundMs(), o.doneAtMark(), o.live().stream().filter(alive::contains).collect(Collectors.toUnmodifiableSet())));
    }

    /**
     * Lifts the mark of a move whose overdue workers have gone and which has completed a chunk since it was marked, or has
     * none left to complete.
     */
    void recovered(String label, long done, long total) {
        overdueWorkers.computeIfPresent(label, (k, o) ->
            o.live().isEmpty() && (done > o.doneAtMark() || total > 0 && done >= total) ? null : o);
    }

    boolean hasOverdueWorker(String label) {
        return overdueWorkers.containsKey(label);
    }

    /** The bound a marked move's worker missed, and whether an overdue worker of it is alive and not being ended. */
    record OverdueWorker(int boundMs, boolean alive) { }

    /** The move's mark, if it has one. */
    Optional<OverdueWorker> overdueWorker(String label) {
        return Optional.ofNullable(overdueWorkers.get(label)).map(o -> new OverdueWorker(o.boundMs(), !o.live().isEmpty()));
    }

    @Override
    public void working(DataMove move) {
        put(move.label(), Kind.WORKING, null, null, null);
    }

    @Override
    public void blocked(DataMove move, String reason) {
        put(move.label(), Kind.BLOCKED, Objects.requireNonNull(reason, "reason"), null, null);
    }

    /** A blocked report that also says what the failure means for the needs-an-operator state; null page: nothing. */
    public void blocked(DataMove move, String reason, FailureHandler.PageInfo page) {
        put(move.label(), Kind.BLOCKED, Objects.requireNonNull(reason, "reason"), null, page);
    }

    @Override
    public void failed(DataMove move, String reason) {
        put(move.label(), Kind.FAILED, Objects.requireNonNull(reason, "reason"), null, null);
    }

    @Override
    public void paused(DataMove move) {
        put(move.label(), Kind.PAUSED, null, move.pausedBy(), null);
    }

    @Override
    public void runsComplete(DataMove move) {
        put(move.label(), Kind.RUNS_COMPLETE, null, null, null);
    }

    @Override
    public void callStarted(DataMove move, String runLabel, int pid) {
        calls.put(move.label(), new CallInFlight(runLabel, pid, clock.instant()));
    }

    @Override
    public void callEnded(DataMove move) {
        calls.remove(move.label());
    }

    @Override
    public void forget(String label) {
        byLabel.remove(label);
        calls.remove(label);
        announced.remove(label);
        overdueWorkers.remove(label);
    }

    /**
     * Whether this call is the first to announce the move's needs-an-operator page in this process: true once per label until
     * {@link #retainAnnounced} or {@link #forget} drops it. The worker (on the failure that enters the state) and the status
     * sampler (a move already in it when this process started) both ask, so the page is logged once between them.
     */
    public boolean announce(String label) {
        return announced.add(label);
    }

    /** Forgets the announcement of every move not in {@code listed}: it left the state, and entering it again pages again. */
    public void retainAnnounced(java.util.Collection<String> listed) {
        announced.retainAll(listed);
    }

    /** The CALL now in flight for the move, if any. */
    public Optional<CallInFlight> call(String label) {
        return Optional.ofNullable(calls.get(label));
    }

    /** The state of one move, if the worker has seen it. */
    public Optional<State> state(String label) {
        return Optional.ofNullable(byLabel.get(label));
    }

    /** Every state, in no particular order. */
    public Collection<State> snapshot() {
        return List.copyOf(byLabel.values());
    }

    /**
     * Drops the state of every move that is not open, except a failed one, which stays until a move supersedes it
     * ({@code supersededLabels}).
     *
     * @return the labels whose state was dropped, so the worker can tell the finisher it no longer holds them
     */
    Set<String> retainOnly(Collection<String> openLabels, Collection<String> supersededLabels) {
        Set<String> dropped = new HashSet<>();
        byLabel.entrySet().removeIf(e -> {
            boolean drop = supersededLabels.contains(e.getKey())
                || e.getValue().kind() != Kind.FAILED && !openLabels.contains(e.getKey());
            if (drop) {
                dropped.add(e.getKey());
            }
            return drop;
        });
        calls.keySet().removeIf(label -> !byLabel.containsKey(label));
        overdueWorkers.keySet().retainAll(openLabels);
        return dropped;
    }
}
