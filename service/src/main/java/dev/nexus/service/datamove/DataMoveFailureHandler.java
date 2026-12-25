// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.AdminDdlSession;
import org.jooq.DSLContext;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Objects;
import java.util.OptionalInt;
import java.util.function.Function;

/**
 * nexus-f3yqd.2.15 (RDR-246, The move worker, the failure classes): the {@link FailureHandler} an engine boots with. It reads
 * the run's recorded chunk errors where the stage calls for it, classifies the failure ({@link DataMoveFailureClassifier}),
 * and writes the registry before it answers: a permanent failure sets {@code failed_at} and {@code failure} (the move is
 * never retried, by this process or a later boot); a transient one adds a retry to {@code transient_retries} and stamps
 * {@code last_transient_at} and {@code last_transient}, and the worker waits out {@link MoveRetryPolicy#backoff} from that
 * row before the next pass.
 *
 * <p>When the registry cannot be written (the admin connection is gone) the answer is {@code blocked:} with that said, never
 * {@code failed:}: a failure not recorded in the row would be retried by the next boot, so it is not reported as final.
 */
public final class DataMoveFailureHandler implements FailureHandler {

    private static final Logger log = LoggerFactory.getLogger(DataMoveFailureHandler.class);

    /** How long a raised 42501, 42883 or class 08 error waits for dml_utils' asynchronous recorder before it is read again. */
    static final Duration RECORDER_WAIT = Duration.ofMillis(750);

    private final AdminConnection admin;
    private final String applicationName;
    private final Clock clock;
    private final Duration recorderWait;
    /** Per move, the run of {@code on_complete} bounds and its latch, as this process has seen them (the row keeps no stage). */
    private final MoveRetryPolicy.OnCompleteRuns runs = new MoveRetryPolicy.OnCompleteRuns();

    public DataMoveFailureHandler(AdminConnection admin, String applicationName, Clock clock) {
        this(admin, applicationName, clock, RECORDER_WAIT);
    }

    DataMoveFailureHandler(AdminConnection admin, String applicationName, Clock clock, Duration recorderWait) {
        this.admin = Objects.requireNonNull(admin, "admin");
        this.applicationName = Objects.requireNonNull(applicationName, "applicationName");
        this.clock = Objects.requireNonNull(clock, "clock");
        this.recorderWait = Objects.requireNonNull(recorderWait, "recorderWait");
    }

    @Override
    public Disposition onFailure(Failure unmasked) {
        Failure failure = unmasked.masked();
        DataMoveFailureClassifier.Verdict verdict;
        try {
            verdict = classify(failure);
        } catch (RuntimeException e) {
            // the recorded errors could not be read (a lost connection, say): not the move's fault, so retry
            verdict = DataMoveFailureClassifier.Verdict.transientFailure(failure.detail()
                + " (the run's recorded errors could not be read: " + FailureHandler.oneLine(e.toString()) + ")");
        }
        Instant now = clock.instant();
        try {
            return verdict.permanent() ? permanent(failure, verdict, now) : transientFailure(failure, verdict, now);
        } catch (RuntimeException e) {
            log.warn("event=data_move_failure_unrecorded label=\"{}\" cause=\"{}\"",
                MoveEvents.value(failure.move().label()), MoveEvents.value(FailureHandler.oneLine(e.toString())));
            return Disposition.blocked(verdict.reason() + " (" + (verdict.permanent() ? "failed_at" : "the retry count")
                + " could not be recorded: " + FailureHandler.oneLine(e.toString()) + ")", verdict.sqlstate(),
                Disposition.NOT_COUNTED);
        }
    }

    private DataMoveFailureClassifier.Verdict classify(Failure f) {
        List<DataMoveRuns.RunError> recorded = List.of();
        boolean readable = f.stage() == Stage.CALL || f.stage() == Stage.INCOMPLETE;
        if (readable && f.admin() != null && f.runLabel() != null) {
            recorded = DataMoveRuns.errorsAbove(f.admin(), f.runLabel(), f.errorMark());
            if (recorded.isEmpty() && DataMoveFailureClassifier.needsRecorderRecheck(f.stage(), f.raised())) {
                pause();
                recorded = DataMoveRuns.errorsAbove(f.admin(), f.runLabel(), f.errorMark());
            }
        }
        return DataMoveFailureClassifier.classify(f.move().label(), f.stage(), f.raised(), recorded, f.detail());
    }

    private void pause() {
        try {
            Thread.sleep(recorderWait.toMillis());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private Disposition permanent(Failure f, DataMoveFailureClassifier.Verdict verdict, Instant now) {
        String reason = verdict.reason();
        boolean marked = withAdmin(f, ctx -> MoveFailureRecords.markFailed(ctx, f.move().label(), now, reason));
        if (!marked) {
            // the row is no longer open (completed, failed or superseded meanwhile): report it as the worker saw it
            log.info("event=data_move_failure_not_recorded label=\"{}\" reason=\"the move is no longer open\"",
                MoveEvents.value(f.move().label()));
        }
        return Disposition.failed(reason, verdict.sqlstate());
    }

    private Disposition transientFailure(Failure f, DataMoveFailureClassifier.Verdict verdict, Instant now) {
        String reason = verdict.reason();
        // an on_complete lock timeout whose only holders were ordinary autovacuum workers is not a strike (swap-autovacuum): the row's count still
        // goes up (the 20 rule and the ceiling read it), the run of bounds is left as it was, the retry comes MoveRetryPolicy.AUTOVACUUM_RETRY
        // later (the row's last_transient carries the mark the backoff and the next attempt read), and MoveRetryPolicy.AUTOVACUUM_CEILING bounds it
        var autovacuum = f.autovacuum() != null && f.stage() == Stage.ON_COMPLETE && "55P03".equals(verdict.sqlstate())
            ? f.autovacuum() : null;
        DataMove prior = f.move();
        String recorded = MoveRetryPolicy.recordedText(reason, prior, autovacuum != null);
        OptionalInt retries = withAdmin(f, ctx -> MoveFailureRecords.recordTransient(ctx, f.move().label(), now, recorded));
        if (retries.isEmpty()) {
            return Disposition.blocked(reason, verdict.sqlstate(), Disposition.NOT_COUNTED);
        }
        int count = retries.getAsInt();
        var run = runs.record(f.move().label(), count, MoveRetryPolicy.isOnCompleteBound(f.stage(), verdict.sqlstate()),
            DataMoveFailureClassifier.operatorObject(f.move().label(), f.stage(), verdict.sqlstate()), autovacuum != null, now);
        if (autovacuum != null) {
            MoveEvents.blockedByAutovacuum(f.move().label(), MoveRetryPolicy.step(f.stage()), autovacuum.pids(), autovacuum.relations());
        }
        // the 20 rule counts the failures that were not autovacuum-only (MoveRetryPolicy.strikes): the row's count includes the others, which the
        // ceiling bounds instead
        int strikesNow = Math.max(0, count - MoveRetryPolicy.avTotal(prior) - (autovacuum != null ? 1 : 0));
        boolean needs = MoveRetryPolicy.needsOperator(strikesNow, run.latched());
        // exactly one failure enters the state (the count is bumped by one UPDATE and the run by one thread per move); the
        // worker logs the page on it, through the announce set it shares with the status sampler
        boolean entered = MoveRetryPolicy.entersNeedsOperator(MoveRetryPolicy.strikes(prior), run.latchedBefore(), strikesNow, run.latched());
        // ended by the finisher, at the point it does (terminateOrThrow), not guessed from the stage or the run
        var page = new PageInfo(needs, entered, MoveRetryPolicy.step(f.stage()),
            MoveRetryPolicy.boundMs(f.stage(), f.move(), verdict.sqlstate(), reason), f.indexBuildsEnded(),
            run.ceiling() ? MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM : null);
        return Disposition.blocked(MoveRetryPolicy.blockedReason(count, needs, page.terminatesIndexBuilds(), now,
            reason, autovacuum, run.ceilingLatched()), verdict.sqlstate(), count, page);
    }

    @Override
    public void forget(String label) {
        runs.forget(label);
    }

    @Override
    public void deferred(String label) {
        runs.endAutovacuumChain(label);
    }

    @Override
    public void retainOnly(java.util.Collection<String> openLabels) {
        runs.retainOnly(openLabels);
    }

    /** Runs {@code write} on the pass's admin connection, or on a short one of its own when the pass has none. */
    private <T> T withAdmin(Failure f, Function<DSLContext, T> write) {
        if (f.admin() != null) {
            return write.apply(f.admin());
        }
        try (AdminDdlSession session = AdminDdlSession.open(admin,
                new AdminDdlSession.Settings(applicationName, 0L, "data move failure", f.drivingSchema(), f.drivingTable(),
                    "none"), false)) {
            return write.apply(session.ctx());
        }
    }
}
