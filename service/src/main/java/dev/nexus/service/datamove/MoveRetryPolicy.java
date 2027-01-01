// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import java.time.Duration;
import java.time.Instant;
import java.util.Collection;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * nexus-f3yqd.2.15 (RDR-246, Retries, pause and cancelled runs): the cadence of a blocked move. Computed from the registry
 * row ({@code transient_retries}, {@code last_transient_at}), so no timer state is kept and a restart changes nothing.
 * The worker never stops retrying; past {@link #NEEDS_OPERATOR_AT} consecutive transients the text says so, the engine logs
 * {@code event=data_move_needs_operator} once, on the failure that enters the state ({@link #entersNeedsOperator}), and
 * {@code /v1/status} lists the move for as long as {@link #needsOperator(int, boolean)} holds. The state is entered at
 * {@link #NEEDS_OPERATOR_AT} consecutive transients, or at {@link #NEEDS_OPERATOR_AT_ON_COMPLETE} consecutive lock or statement
 * timeouts at {@code on_complete}; the second is latched ({@link OnCompleteRuns}) until the move completes or is forgotten, or
 * the row's count breaks continuity. A move also needs an operator while a chunk worker of one of its earlier CALLs is past
 * its bound ({@link PriorWorkerSweep}, nexus-qouqu.1.18), which {@link MoveStates} holds, not the row.
 */
final class MoveRetryPolicy {

    private MoveRetryPolicy() { /* static */ }

    static final Duration FIRST = Duration.ofSeconds(30);
    static final Duration CAP = Duration.ofMinutes(15);
    /** The exponent stops growing here: 30 s * 2^5 is already past the cap. */
    private static final int MAX_DOUBLINGS = 5;
    /** From this many consecutive transients {@code blocked:} adds "needs an operator". */
    static final int NEEDS_OPERATOR_AT = 20;
    /**
     * From this many consecutive {@code on_complete} transients with 55P03 or 57014 the move needs an operator at once
     * (linda, tamsin's analysis): each such retry re-runs the full-heap warm-up and, for a move over the chunk family, ends every
     * in-flight index build ({@code PciBuilders.terminateOrThrow}: PCI, leaf, id-unique), so waiting for
     * {@link #NEEDS_OPERATOR_AT} would keep killing builds for hours.
     */
    static final int NEEDS_OPERATOR_AT_ON_COMPLETE = 3;
    /**
     * How long on_complete may keep timing out behind autovacuum alone, from the first such attempt in an unbroken chain, before the move
     * needs an operator with the reason {@link #BLOCKED_BY_AUTOVACUUM}. <b>The ceiling, its length and the reason are the engine author's
     * choice, not part of Sam's ruling</b> (2026-12-14, item 2, option 2: an autovacuum-only {@code on_complete} 55P03 does not count toward the three
     * strikes); <b>30 minutes is a judgement, not a measurement.</b> the HNSW vacuums measured on file took 367.6 s, 145.0 s (on a PITR fork, with
     * autovacuum's throttle) and 61.4 s (RDR-230), and no measurement approaches 30 minutes, but a vacuum longer than the ceiling is not ruled out;
     * the page then says what the move waits for ("blocked by autovacuum") and the move keeps retrying, and
     * an operator decides. The failures in the chain are not counted toward {@link #NEEDS_OPERATOR_AT_ON_COMPLETE}, and the row's count of them does not
     * page the move either ({@link #pagedByCount}). The chain, and so the clock, is held in memory: an engine restart starts the 30 minutes again.
     *
     * <p><b>What the retries cost.</b> The retry is {@link #AUTOVACUUM_RETRY} apart, so up to about 30 attempts in the ceiling. With no index build in flight
     * the retry waits past {@code deadlock_timeout} and PostgreSQL cancels an ordinary autovacuum for it ({@link VerifyingFinisher#outwaitsAutovacuum},
     * nexus-qouqu.1.30), so the chain usually ends at the second attempt; the ceiling is for a wraparound vacuum and for retries that keep meeting a build. An attempt that
     * follows an autovacuum-only failure does not end the in-flight index builds ({@link #lastWasAutovacuum}; {@link VerifyingFinisher}); the
     * first attempt, one that follows a real strike and one that follows a failure whose holders included a builder do, as before. If a builder
     * starts during the gap, the retry meets 55P03, the read sees the builder among the holders, the failure counts as a strike, and the next
     * retry ends builds as it always did.
     */
    static final Duration AUTOVACUUM_CEILING = Duration.ofMinutes(30);
    /**
     * The retry cadence after an autovacuum-only failure, in place of the ladder ({@link #backoff}): the public text of the move changes with every
     * retry, and the 8.8.0 client ({@code upgrade_data_move_wait.py}) stops an {@code nx upgrade} whose text stood still for 150 s. A fixed 60 s keeps
     * the retry count moving inside that window, and the move completes at most this long after the autovacuum ends. A real strike keeps the ladder.
     */
    static final Duration AUTOVACUUM_RETRY = Duration.ofSeconds(60);
    /** The reason an on_complete that only autovacuum blocked gives, and the reason class of the page when {@link #AUTOVACUUM_CEILING} passes. */
    static final String BLOCKED_BY_AUTOVACUUM = "blocked_by_autovacuum";
    /** What the failure handler appends to {@code last_transient} for an autovacuum-only failure, so the next attempt and the next backoff read it from the row. */
    static final String AUTOVACUUM_MARK = "; " + BLOCKED_BY_AUTOVACUUM;
    /**
     * What the failure handler appends to {@code last_transient} after every failure of a count that has had an autovacuum-only one in it: how many of the
     * row's {@code transient_retries} are autovacuum-only. The row's count is the retry count the public text shows (it must move every minute), so it
     * includes them; the ladder and the 20 rule read {@link #strikes} instead, the count without them.
     */
    static final String AV_TOTAL_PREFIX = "; av_total=";
    private static final java.util.regex.Pattern AV_TOTAL = java.util.regex.Pattern.compile("; av_total=([0-9]{1,9})\\z");

    /** How many of the row's retries were autovacuum-only: read from the row, zero for a cleared count. */
    static int avTotal(DataMove move) {
        if (move.transientRetries() <= 0 || move.lastTransient() == null) {
            return 0;
        }
        var m = AV_TOTAL.matcher(move.lastTransient());   // anchored at the end: the suffix the handler appended, never text inside the reason
        return m.find() ? Integer.parseInt(m.group(1)) : 0;
    }

    /** The row's retries that were not autovacuum-only: what the ladder and the 20 rule count. */
    static int strikes(DataMove move) {
        return Math.max(0, move.transientRetries() - avTotal(move));
    }

    /**
     * The text the handler records in {@code last_transient} for a failure that follows {@code prior}: {@code reason}, the {@link #AUTOVACUUM_MARK} when it
     * is autovacuum-only, and the running {@link #AV_TOTAL_PREFIX} while there is one. A real failure keeps the total and drops the mark.
     */
    static String recordedText(String reason, DataMove prior, boolean autovacuumOnly) {
        int total = avTotal(prior) + (autovacuumOnly ? 1 : 0);
        // a reason that carries the marker words (server text can) must not read as the handler's own suffix
        String plain = reason.replace(AV_TOTAL_PREFIX, ";av_total=").replace(AUTOVACUUM_MARK, ";blocked_by_autovacuum");
        return plain + (autovacuumOnly ? AUTOVACUUM_MARK : "") + (total > 0 ? AV_TOTAL_PREFIX + total : "");
    }

    /** Whether the move's last transient failure was an autovacuum-only one: read from the row, so a restart changes nothing. */
    static boolean lastWasAutovacuum(DataMove move) {
        if (move.transientRetries() <= 0 || move.lastTransient() == null) {
            return false;
        }
        // the mark is the suffix, just before the running total when there is one: the text is {@code reason [mark] [total]}
        String text = move.lastTransient();
        var total = AV_TOTAL.matcher(text);
        String head = total.find() ? text.substring(0, total.start()) : text;
        return head.endsWith(AUTOVACUUM_MARK);
    }

    /**
     * {@link #backoff(int)} for a move: {@link #AUTOVACUUM_RETRY} after an autovacuum-only failure, the ladder otherwise, keyed on the move's
     * {@link #strikes}: the first real failure after a long autovacuum chain waits the first rung, not the top of the ladder.
     */
    static Duration backoff(DataMove move) {
        return lastWasAutovacuum(move) ? AUTOVACUUM_RETRY : backoff(strikes(move));
    }

    /** {@link #due(Instant, int, Instant)} for a move. */
    static boolean due(DataMove move, Instant now) {
        Instant last = move.lastTransientAt() == null ? null : move.lastTransientAt().toInstant();
        return last == null || !now.isBefore(last.plus(backoff(move)));
    }

    /** The words a reason carries, before "needs an operator", when each retry ends in-flight index builds. */
    static final String INDEX_BUILDS_NOTE = "each retry ends in-flight index builds (PCI, leaf, id-unique)";

    /** min(30 s * 2^(min(N, 6) - 1), 15 min); zero for a move with no retries. */
    static Duration backoff(int retries) {
        if (retries <= 0) {
            return Duration.ZERO;
        }
        Duration wait = FIRST.multipliedBy(1L << Math.min(retries - 1, MAX_DOUBLINGS));
        return wait.compareTo(CAP) > 0 ? CAP : wait;
    }

    /** Whether a move whose last transient failure was at {@code last}, the {@code retries}th, may be worked at {@code now}. */
    static boolean due(Instant last, int retries, Instant now) {
        return last == null || !now.isBefore(last.plus(backoff(retries)));
    }

    /** {@link #blockedReason(int, boolean, boolean, Instant, String)} for a failure outside the early rule. */
    static String blockedReason(int retries, Instant last, String error) {
        return blockedReason(retries, false, false, last, error);
    }

    /**
     * What {@code blocked:} shows: the count, the time of the latest transient error and the error, then, for a move in the
     * needs-an-operator state ({@link #needsOperator}), {@link #INDEX_BUILDS_NOTE} when {@code indexBuilds} and "needs an
     * operator" last.
     */
    static String blockedReason(int retries, boolean latched, boolean indexBuilds, Instant last, String error) {
        return blockedReason(retries, latched, indexBuilds, last, error, null);
    }

    /** As above; {@code autovacuum} (null: not blocked by autovacuum) adds {@code blocked_by_autovacuum pids= relations=} after the error. */
    static String blockedReason(int retries, boolean latched, boolean indexBuilds, Instant last, String error,
                                AutovacuumBlockers.Hold autovacuum) {
        // for an autovacuum-only failure the caller passes the whole verdict as latched: the row's count includes them and does not page it
        return blockedReason(retries, autovacuum != null ? latched : needsOperator(retries, latched), indexBuilds, last, error, autovacuum, false);
    }

    /**
     * The full form: {@code needs} is the caller's verdict on the needs-an-operator state (the handler counts strikes, not the row's retries);
     * {@code ceiling} (with an autovacuum hold) says the state was latched by {@link #AUTOVACUUM_CEILING}, and adds {@code autovacuum_ceiling=<minutes>m}.
     */
    static String blockedReason(int retries, boolean needs, boolean indexBuilds, Instant last, String error,
                                AutovacuumBlockers.Hold autovacuum, boolean ceiling) {
        String base = "retry " + retries + ", last " + last + ": " + error;
        if (autovacuum != null) {
            base += "; " + BLOCKED_BY_AUTOVACUUM + " pids=" + autovacuum.pids() + " relations=" + autovacuum.relations();
            if (ceiling) {
                base += "; autovacuum_ceiling=" + AUTOVACUUM_CEILING.toMinutes() + "m";
            }
        }
        if (needs && indexBuilds) {
            base += "; " + INDEX_BUILDS_NOTE;
        }
        return needs ? base + "; needs an operator" : base;
    }

    /** The reason the page's log event gives: what each retry costs when it ends index builds, else the count. */
    static String pageReason(int retries, boolean indexBuilds) {
        return pageReason(retries, indexBuilds, null);
    }

    /** As above; {@code cause} {@link #BLOCKED_BY_AUTOVACUUM} says the page is the autovacuum ceiling's. */
    static String pageReason(int retries, boolean indexBuilds, String cause) {
        if (BLOCKED_BY_AUTOVACUUM.equals(cause)) {
            return BLOCKED_BY_AUTOVACUUM + ": on_complete has timed out behind autovacuum alone for " + AUTOVACUUM_CEILING.toMinutes()
                + " minutes and keeps retrying";
        }
        return indexBuilds ? INDEX_BUILDS_NOTE
            : "the move has failed transiently " + retries + " times in a row and keeps retrying";
    }

    /**
     * Whether a failure is the kind whose every retry costs index builds when the move is over the chunk family: it arose at
     * {@code on_complete} and is a lock timeout (55P03) or a statement timeout (57014).
     */
    static boolean isOnCompleteBound(FailureHandler.Stage stage, String sqlstate) {
        return stage == FailureHandler.Stage.ON_COMPLETE && isTimeout(sqlstate);
    }

    /** A lock timeout (55P03) or a statement timeout (57014): the only SQLSTATEs that mean a bound was missed. */
    static boolean isTimeout(String sqlstate) {
        return "55P03".equals(sqlstate) || "57014".equals(sqlstate);
    }

    /**
     * THE rule, in one place: a move needs an operator from {@link #NEEDS_OPERATOR_AT} consecutive transients of any kind, or
     * once {@link OnCompleteRuns} has latched {@link #NEEDS_OPERATOR_AT_ON_COMPLETE} consecutive {@link #isOnCompleteBound}
     * ones. {@code retries} is the row's {@code transient_retries}. The log event, {@link #blockedReason}, the registry-row read
     * ({@link #needsOperator(DataMove)}) and so {@code /v1/status} and {@code nx doctor} all go through it.
     */
    static boolean needsOperator(int retries, boolean latched) {
        return retries >= NEEDS_OPERATOR_AT || latched;
    }

    /**
     * Whether the row's count alone puts the move in the needs-an-operator state: {@link #NEEDS_OPERATOR_AT} transients that were not autovacuum-only
     * ({@link #strikes}). Every autovacuum-only retry adds one to the row's count (the retry text reads it), so at the 60 s cadence the row's count passes 20
     * after 20 minutes, inside the {@link #AUTOVACUUM_CEILING} that is the rule for them; the 20 rule leaves them out, and so does the ladder.
     */
    static boolean pagedByCount(DataMove move) {
        return strikes(move) >= NEEDS_OPERATOR_AT;
    }

    /** Whether a failure making the counts {@code retries} and {@code latched} enters the state: held after it, not before. */
    static boolean entersNeedsOperator(int retriesBefore, boolean latchedBefore, int retries, boolean latched) {
        return needsOperator(retries, latched) && !needsOperator(retriesBefore, latchedBefore);
    }

    /**
     * The early rule's run, per move, as this process has seen it. The registry row keeps one count of consecutive transients
     * and not the stage or SQLSTATE of each, so the run is held here. A failure is CHAINED to the last one this object saw when
     * the row's count went up by exactly one; anything else (a reset of the count, a gap, a restart) starts afresh.
     * A chained {@link #isOnCompleteBound} failure extends the run and any other chained failure zeroes it; once the run reaches
     * {@link #NEEDS_OPERATOR_AT_ON_COMPLETE} the move is LATCHED, and stays so, whatever else fails, until continuity breaks
     * or the entry is dropped ({@link #forget}, {@link #retainOnly}) when the move completes or leaves the open set. So one
     * other transient after the page does not clear it, and three more timeouts do not page again. Held per label in memory
     * only: a restart starts the run again (the 20 rule is read from the row and does not). The same holds for the clock of
     * {@link #AUTOVACUUM_CEILING}.
     */
    static final class OnCompleteRuns {
        private record Run(int retries, int count, boolean latched, Instant autovacuumSince, boolean ceilingLatched) { }

        /**
         * What one failure did: whether the move was latched before it, whether it is after, and the run's length now.
         * {@code ceiling} is true on the failure that latched it because {@link #AUTOVACUUM_CEILING} passed.
         */
        record Step(boolean latchedBefore, boolean latched, int run, boolean ceiling, boolean ceilingLatched) {
            Step(boolean latchedBefore, boolean latched, int run, boolean ceiling) {
                this(latchedBefore, latched, run, ceiling, ceiling);
            }

            Step(boolean latchedBefore, boolean latched, int run) {
                this(latchedBefore, latched, run, false, false);
            }
        }

        private final Map<String, Run> byLabel = new ConcurrentHashMap<>();

        /** Records the transient that made the row's count {@code retries}; {@code bound} is whether it is a bound failure. */
        Step record(String label, int retries, boolean bound, boolean immediate) {
            return record(label, retries, bound, immediate, false, Instant.EPOCH);
        }

        /**
         * As above for a failure that may be autovacuum's alone ({@code autovacuum}, see {@link AutovacuumBlockers}, {@code now} the
         * handler's injected clock). Such a failure counts nothing: it neither extends the run of bounds nor zeroes it (two real strikes
         * then autovacuum still stand at two), and it keeps the latch as it was. The first of an unbroken chain of them starts the ceiling's
         * clock; once {@link #AUTOVACUUM_CEILING} has passed since it, the move latches (same state as three bounds) and {@link Step#ceiling}
         * says why. Any other chained failure ends the chain, and so does a deferral or a pause ({@link #endAutovacuumChain}), so a later
         * autovacuum starts the clock afresh.
         *
         * <p>The chain is held here in memory only, like the run: a restart of the engine starts the clock again, so a move that has
         * waited behind autovacuum for 29 minutes when the engine restarts gets another 30.
         */
        Step record(String label, int retries, boolean bound, boolean immediate, boolean autovacuum, Instant now) {
            Step[] out = new Step[1];
            byLabel.compute(label, (k, prior) -> {
                boolean chained = prior != null && prior.retries() == retries - 1;
                boolean before = chained && prior.latched();
                if (autovacuum) {
                    int run = chained ? prior.count() : 0;
                    Instant since = chained && prior.autovacuumSince() != null ? prior.autovacuumSince() : now;
                    boolean ceiling = !before && !now.isBefore(since.plus(AUTOVACUUM_CEILING));
                    boolean latched = before || ceiling;
                    boolean ceilingLatched = ceiling || (before && prior.ceilingLatched());
                    out[0] = new Step(before, latched, run, ceiling, ceilingLatched);
                    return new Run(retries, run, latched, since, ceilingLatched);
                }
                int run = immediate ? NEEDS_OPERATOR_AT_ON_COMPLETE : bound ? (chained ? prior.count() : 0) + 1 : 0;
                boolean latched = before || run >= NEEDS_OPERATOR_AT_ON_COMPLETE;
                out[0] = new Step(before, latched, run);
                return new Run(retries, run, latched, null, false);
            });
            return out[0];
        }

        Step record(String label, int retries, boolean bound) {
            return record(label, retries, bound, false);
        }

        /**
         * A not-now with nothing counted (a deferral behind an index build, a pause): the time it lasts is no evidence that autovacuum blocked the move,
         * so the ceiling's chain ends. The run of bounds and the latch are as they were.
         */
        void endAutovacuumChain(String label) {
            byLabel.computeIfPresent(label, (k, run) -> new Run(run.retries(), run.count(), run.latched(), null, run.ceilingLatched()));
        }

        /** The move completed or is gone: nothing more is kept for it. */
        void forget(String label) {
            byLabel.remove(label);
        }

        /** Drops every entry whose move is not in {@code openLabels}. */
        void retainOnly(Collection<String> openLabels) {
            byLabel.keySet().retainAll(openLabels);
        }
    }

    /**
     * Whether an open move's ROW is in the needs-an-operator state by the 20-retries rule: the count has reached
     * {@link #NEEDS_OPERATOR_AT} and the move is not paused (a paused move is one an operator already holds). Read from the
     * row, so a restart changes nothing. The latched early rule is not in the row, so {@link MoveBootWork} reads it from
     * {@link MoveStates.State#needsOperator()} as well; this is the persisted half.
     */
    static boolean needsOperator(DataMove move) {
        return !move.paused() && pagedByCount(move) && move.lastTransientAt() != null;
    }

    /** The step a failure arose in, as the event and the doctor name it: the stage in lower case ({@code on_complete}). */
    static String step(FailureHandler.Stage stage) {
        return stage.name().toLowerCase(Locale.ROOT);
    }

    /**
     * The bound in milliseconds that the failing step missed, or {@link FailureHandler.PageInfo#NO_BOUND}: only a lock timeout
     * (55P03) or a statement timeout (57014) missed one. For {@code on_complete} and its re-check it is the completion's
     * {@code statement_timeout_ms} (the lock timeout, half of it, for 55P03); for the first verification pass,
     * {@code verify_statement_timeout_ms}.
     */
    /** What every refusal a move's text raises for a precondition reads: {@code rdr229 p41 drop refused: ...}. The server's lock timeout never contains it. */
    static final String MOVE_REFUSAL_MARKER = " refused: ";

    static int boundMs(FailureHandler.Stage stage, DataMove move, String sqlstate) {
        return boundMs(stage, move, sqlstate, null);
    }

    /**
     * As above, given the error's text ({@code detail}, null when not known). A 55P03 that the move's own text raised ({@link #MOVE_REFUSAL_MARKER}: its gate, its
     * recheck, a precondition that does not hold yet) waited on no lock and missed no bound, and a page that named 700 ms for it would send an operator to raise a
     * bound that is not the problem. The server's own lock timeout, and any text this does not recognise, still names the bound.
     */
    static int boundMs(FailureHandler.Stage stage, DataMove move, String sqlstate, String detail) {
        if (!isTimeout(sqlstate)) {
            return FailureHandler.PageInfo.NO_BOUND;
        }
        if ("55P03".equals(sqlstate) && detail != null && detail.contains(MOVE_REFUSAL_MARKER)) {
            return FailureHandler.PageInfo.NO_BOUND;
        }
        return switch (stage) {
            case ON_COMPLETE, RECHECK -> "55P03".equals(sqlstate)
                ? VerifyingFinisher.lockTimeoutMs(move) : move.statementTimeoutMs();
            case VERIFICATION -> "57014".equals(sqlstate) ? move.verifyStatementTimeoutMs() : FailureHandler.PageInfo.NO_BOUND;
            default -> FailureHandler.PageInfo.NO_BOUND;
        };
    }
}
