// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.PciBuilders;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.Table;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.function.Consumer;

/**
 * What follows the runs (RDR-246, The move worker step 3; nexus-f3yqd.2.14). With every tenant's run complete:
 *
 * <ol>
 *   <li>the move's row is read again, and a pause set meanwhile stops the finish here;</li>
 *   <li>the verification query runs once per listed tenant on a dedicated connection that carries that tenant's setting,
 *       then once table-wide on a separate connection after a check that it carries no {@code nexus.tenant}; each in a
 *       READ ONLY transaction (ACCESS SHARE only) under {@code verify_statement_timeout_ms}, a bound of its own that is
 *       longer than the completion's because this pass is also the warm-up (a plain scan of what the completion reads
 *       again), and every one is run so a failure names every tenant that still holds old-shape rows;</li>
 *   <li>if every run returned no rows, the row is read once more (a pause set now still stops it), and the completion
 *       transaction runs: the UPDATE that sets {@code completed_at}, then the verification again, warm now, table-wide and once per
 *       listed tenant, plus the tenants the catalogs name now (under {@code SET LOCAL nexus.tenant}; a verification that reads a row-security-scoped table is empty
 *       without a tenant, so the tenants' runs are the check; a verification that declares itself table-wide-only,
 *       {@link DataMove#tableWideOnly}, is run table-wide alone), all sharing {@code statement_timeout_ms}, then {@code on_complete} (if any). A write between the two transactions that leaves an
 *       old-shape row is caught by that second run, which rolls the transaction back, so neither {@code completed_at} nor
 *       {@code on_complete} takes effect without the other, or past a non-empty verification.</li>
 * </ol>
 *
 * <p>The UPDATE goes first inside that transaction and carries {@code paused_at IS NULL} and no row that supersedes the
 * move, so it takes the row's lock and rechecks both atomically with the commit; when it matches no row the transaction
 * ends having run nothing. Only after it matched, on a move over the chunk family ({@link ChunkFamily}), are the
 * per-collection index builders ended (best effort, {@link PciBuilders}), so a pause set after the last read ends no build.
 * The exception is a move that waits instead ({@link ChunkFamily#waitsForIndexBuilds}, the name-key drop): a build in flight defers
 * its completion, see {@link BuildWait}.
 * {@code on_complete} runs under {@code SET LOCAL lock_timeout} below the move's {@code statement_timeout_ms} on every
 * move, so a lock it cannot get fails fast with 55P03 and no reader queues behind it. A move that waits for builds, and a bounded chunk-family move with
 * an {@code on_complete}, gets a {@code lock_timeout} that is also below {@link #DEADLOCK_TIMEOUT_MS}, see {@link #lockTimeoutMs(DataMove)}.
 *
 * <p><b>A move with no statement bound</b> ({@link DataMove#unbounded}: a validation that blocks no writer, Sam 2026-11-23) does not run
 * {@code on_complete} in the transaction above. {@link #validateBeforeClaim} runs it first, in a transaction of its own under
 * {@code lock_timeout} 5 s and {@code statement_timeout} 0 (so no network timeout), holding no row of {@code nexus.data_moves} and no other
 * move's state; its backend pid and start go to the reporter (status), a stop cancels the statement ({@link #cancelInFlight}), and a boot ends
 * the backend if the engine died ({@link DataMoveOrphans}). Only then does the claim transaction run: the move's re-check (a registry read for a
 * leaf validation, which also reads its leaf key and refuses to complete unless it is validated; for the other moves the move's own verification,
 * a scan per tenant under the row lock) and the UPDATE of {@code completed_at}, with no {@code on_complete}. {@code on_complete} is idempotent for these moves (it validates what is not validated yet), so a
 * restart between the two finds nothing left to do and claims. A move whose {@code on_complete} puts itself back
 * ({@code completed_at} NULL again, the adoption move) ends as {@link MoveFinisher.Outcome#REOPENED}: no completed event, no listener, no retry reset.
 *
 * <p>A stop ({@link Context#stopped}) is read before the finish, between tenants, before the table-wide run and before the
 * completion transaction, and ends the finish as {@link Outcome#LEFT_OPEN}; a verification already in flight is not
 * cancelled, it is bounded by {@code verify_statement_timeout_ms}.
 *
 * <p>Nothing here decides blocked or failed: a failure goes back as a {@link FailureHandler.Failure} ({@link
 * FailureHandler.Stage#VERIFICATION}, {@link FailureHandler.Stage#VERIFICATION_REFUSED}, {@link
 * FailureHandler.Stage#VERIFICATION_NONEMPTY}, {@link FailureHandler.Stage#RECHECK}, {@link FailureHandler.Stage#ON_COMPLETE}) for the worker to hand to the {@link FailureHandler}.
 * A first pass that timed out or failed is a {@code VERIFICATION} failure (transient on 57014, the existing retry and backoff),
 * never a completion; the re-check in the completion transaction reports a row as the first pass does ({@code VERIFICATION_NONEMPTY},
 * naming each tenant) and any error or timeout as {@code RECHECK}, which is classified like {@code ON_COMPLETE}. A verification text the worker
 * refuses to run ({@link MoveSql#refusal}) is a {@code VERIFICATION_REFUSED} failure with {@code raised} null and the rule in
 * {@code detail}.
 */
final class VerifyingFinisher implements MoveFinisher {

    private static final Logger log = LoggerFactory.getLogger(VerifyingFinisher.class);

    /** A run reads at most this many old-shape rows before it reports "more than" (a count, not the table). */
    static final int COUNT_CAP = 10_000;

    /** The longest {@code lock_timeout} of {@code on_complete}, in milliseconds; a move with a shorter statement bound gets half of it. */
    static final int LOCK_TIMEOUT_CEILING_MS = 5_000;

    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));

    /** PostgreSQL's default {@code deadlock_timeout}, in milliseconds: the server setting the drop's lock wait must stay under. */
    static final int DEADLOCK_TIMEOUT_MS = 1_000;

    /**
     * The longest {@code lock_timeout} of a move that waits for index builds: under {@link #DEADLOCK_TIMEOUT_MS}. A lock wait that
     * outlasts {@code deadlock_timeout} starts the deadlock check, and when a {@code CREATE INDEX CONCURRENTLY} waits on the
     * drop's transaction while the drop waits on the build's table lock, the server may end the build as the victim. A wait that
     * times out first leaves the drop the one that gives up (55P03), and nothing a build has done is thrown away.
     */
    static final int WAITING_LOCK_TIMEOUT_CEILING_MS = 900;

    /**
     * The attempt that follows an autovacuum-only failure with no index build in flight ({@link #outwaitsAutovacuum}) waits past the server's
     * {@code deadlock_timeout} ({@link AutovacuumBlockers#pastDeadlockLockTimeoutMs}: the setting plus 150 ms), so PostgreSQL cancels the ordinary
     * autovacuum that holds the lock, which the engine's role may not signal itself (nexus-qouqu.1.30). The 700 ms bound of the chunks swap is below
     * {@code deadlock_timeout}, so it could never get past an autovacuum of a chunk leaf: it waited out the whole vacuum, 31.5 min of one leaf on the
     * Step 3h leg B fixture, with gate 2 shut all that time. The statement bound stays the move's own (the swap's 1400 ms, Sam's ask C ruling, T2
     * {@code nexus/sam-ruling-rdr229-ask-c-2026-11-20}, which assumes {@code deadlock_timeout} is 1 s): the wait must leave {@link #OUTWAIT_WORK_MS} of it for
     * the work after the lock, or the attempt keeps its own lock bound (a server whose {@code deadlock_timeout} is past about 1050 ms, for the swap).
     *
     * <p>The bound below {@code deadlock_timeout} protects a {@code CREATE INDEX CONCURRENTLY} from being the deadlock victim (M12), and the wait runs
     * only when the read before it found no build. A build that starts during the wait can still meet it: one on a leaf the completion has already
     * locked asks for its lock after the completion and queues behind it, with no cycle; one on a leaf the completion has not reached yet takes that
     * leaf first, the completion then waits on it, and when the build later waits for the completion's snapshot the two form a cycle, whose victim is
     * the wait whose deadlock check runs first. The window is the outwait itself (at most the setting plus 150 ms), and the reconciler starts no name
     * build while a gate-path completion waits ({@code PciReconciler.holdNameBuildsWhen}); a wraparound vacuum is not cancelled by PostgreSQL either,
     * so the wait times out and the failure counts as it always did.
     */
    static final int OUTWAIT_WORK_MS = AutovacuumBlockers.OUTWAIT_WORK_MS;

    /**
     * True when an attempt of {@code move} may wait past {@code deadlock_timeout} once no build is in flight: a bounded move whose {@code on_complete} locks
     * the chunk table, its leaves or the centroid tree ({@link AutovacuumBlockers#lockTarget}), whose last failure was an autovacuum-only one ({@link MoveRetryPolicy#lastWasAutovacuum}),
     * and that does not wait for builds (the two drop moves take ACCESS EXCLUSIVE, which stalls every reader for as long as it waits, and keep their bound).
     * The first attempt, and one after any other failure, keeps its bound.
     */
    static boolean outwaitsAutovacuum(DataMove move) {
        return !move.unbounded() && move.onComplete() != null && AutovacuumBlockers.lockTarget(move) && !ChunkFamily.waitsForIndexBuilds(move)
            && MoveRetryPolicy.lastWasAutovacuum(move);
    }

    /**
     * The lock wait of an outwaiting attempt ({@link #OUTWAIT_WORK_MS}): the server's {@code deadlock_timeout} plus the margin, or {@code -1} (keep the move's
     * own lock bound) when the setting cannot be read or the wait would leave less than {@link #OUTWAIT_WORK_MS} of the statement bound.
     */
    /**
     * The lock wait the failed {@code on_complete} statement had: the outwait when there was one, else the move's bound, and for the adoption its own
     * {@link dev.nexus.service.vectors.Rdr229ChunksFk#LOCK_WAIT_MS} when that is shorter (its text keeps a caller's wait only past deadlock_timeout).
     */
    static int waitedMs(DataMove move, int lockMs, int outwaitMs) {
        if (outwaitMs > 0) {
            return outwaitMs;
        }
        return isAdoption(move) ? Math.min(lockMs, dev.nexus.service.vectors.Rdr229ChunksFk.LOCK_WAIT_MS) : lockMs;
    }

    static int outwaitLockMs(DSLContext admin, DataMove move, int statementMs) {
        return AutovacuumBlockers.pastDeadlockLockTimeoutWithinMs(admin, statementMs, move.label());
    }

    /** The {@code lock_timeout} of {@code on_complete}: half the statement bound, at most 5 s, at least 1 ms. */
    static int lockTimeoutMs(int statementTimeoutMs) {
        return Math.max(1, Math.min(LOCK_TIMEOUT_CEILING_MS, statementTimeoutMs / 2));
    }

    /**
     * {@link #lockTimeoutMs(int)} for {@code move}, held under {@link #WAITING_LOCK_TIMEOUT_CEILING_MS} for a move that waits for builds and for every
     * bounded chunk-family move with an {@code on_complete} except the stamp and id-twin validation moves (nexus-p2m1x.35, M12): its DDL queues on the chunk
     * leaves like the drop's, so a wait past {@code deadlock_timeout} could make a {@code CREATE INDEX CONCURRENTLY} the deadlock victim. Not capped: a move
     * with no statement bound (Sam, T2 {@code nexus/sam-ruling-validate-bounds-lock-wait-only-2026-11-23}: 5 s, see {@link DataMove#UNBOUNDED_LOCK_TIMEOUT_MS}),
     * a stamp or validation move ({@link ChunkFamily#isStampOrValidation}: a re-run of one that completed before vectors-081 still carries its 60000 ms bound,
     * and its {@code VALIDATE} blocks no writer), and a chunk-family move with no {@code on_complete}, which runs no DDL.
     */
    static int lockTimeoutMs(DataMove move) {
        int ms = lockTimeoutMs(move.statementTimeoutMs());
        boolean held = ChunkFamily.waitsForIndexBuilds(move)
            || (ChunkFamily.touches(move) && !move.unbounded() && move.onComplete() != null && !ChunkFamily.isStampOrValidation(move));
        return held ? Math.min(ms, WAITING_LOCK_TIMEOUT_CEILING_MS) : ms;
    }

    /** Test seam: runs after the second read of the row and before the completion transaction, where a pause can slip in. */
    Runnable beforeCompletionHook;

    /** Test seam: runs with the verification connection after each reset, so a test can read what the session carries. */
    Consumer<CallConnection> afterResetHook;

    /** Test seam: runs with the completion transaction's context at the start of the re-check, before its first check of the session. */
    Consumer<DSLContext> recheckHook;

    /** Test seam: runs with the completion transaction's context at the end of the re-check, after it set the move's bounds again for {@code on_complete}. */
    Consumer<DSLContext> afterRecheckHook;

    /** The wait of a move that does not end index builds (the name-key drop); its clock and detector are test seams. */
    final BuildWait buildWait = new BuildWait();

    /**
     * What this engine's build carries (stage B, the B3 requirements): the drop move's {@code on_complete} runs only where both are true
     * ({@link P41DropBuilds}). The constructor with none declares neither, so the drop refuses: fail closed.
     */
    private final P41DropPass.Builds builds;

    VerifyingFinisher() {
        this(new P41DropPass.Builds(false, false));
    }

    VerifyingFinisher(P41DropPass.Builds builds) {
        this.builds = java.util.Objects.requireNonNull(builds, "builds");
    }

    @Override
    public Result finish(Context context) {
        Result result = finishOnce(context);
        if (!BuildWait.isDeferral(result)) {
            buildWait.clear(context.move().label());   // the unbroken run of deferrals ends here
        }
        return result;
    }

    /** A paused or forgotten move's run of deferrals ends: the worker skips {@link #finish} for it, so the start would outlive the pause. */
    @Override
    public void forget(String label) {
        buildWait.clear(label);
    }

    private Result finishOnce(Context context) {
        if (context.stopped().getAsBoolean()) {
            return Result.leftOpen();
        }
        DSLContext admin = context.admin();
        Optional<DataMove> current = DataMoveRegistry.reload(admin, context.move().label());
        if (current.isEmpty()) {
            return Result.gone();
        }
        DataMove move = current.get();
        if (move.paused()) {
            return Result.paused(move);
        }

        Optional<String> refused = MoveSql.refusal(move.verification());
        if (refused.isPresent()) {
            return Result.report(failure(admin, move, FailureHandler.Stage.VERIFICATION_REFUSED, null, null,
                "the verification of " + move.label() + " was not run: " + refused.get()));
        }
        Result verification = verify(context, move);
        if (verification != null) {
            return verification;
        }

        current = DataMoveRegistry.reload(admin, move.label());
        if (current.isEmpty()) {
            return Result.gone();
        }
        move = current.get();
        if (move.paused()) {
            return Result.paused(move);
        }
        Runnable hook = beforeCompletionHook;
        if (hook != null) {
            hook.run();
        }
        if (context.stopped().getAsBoolean()) {
            return Result.leftOpen();
        }
        return complete(admin, move, context);
    }

    // ── verification ───────────────────────────────────────────────────────────────────────────────────────

    /** @return null when every run returned no rows; otherwise the result that ends the finish */
    private Result verify(Context context, DataMove move) {
        Map<String, Long> found = new LinkedHashMap<>();
        for (int pass = 0; pass < 2; pass++) {
            boolean tenantPass = pass == 0;
            if (tenantPass && context.tenants().isEmpty()) {
                continue;
            }
            if (context.stopped().getAsBoolean()) {
                return Result.leftOpen();
            }
            CallConnection conn;
            try {
                conn = CallConnection.open(context.adminConnection(),
                    context.applicationName() + (tenantPass ? "-verify" : "-verify-all"));
            } catch (SQLException e) {
                // as for the CALL connection: the environment's, transient whatever the SQLSTATE
                return Result.report(failure(context.admin(), move, FailureHandler.Stage.CONNECTION, null, e,
                    "the verification connection could not be opened: sqlstate=" + e.getSQLState() + " "
                        + FailureHandler.oneLine(e.getMessage())));
            }
            try {
                Result ended = tenantPass ? verifyTenants(context, move, conn, found)
                    : verifyTableWide(context, move, conn, found);
                if (ended != null) {
                    return ended;
                }
            } finally {
                conn.close();
            }
        }
        if (found.isEmpty()) {
            return null;
        }
        StringBuilder detail = new StringBuilder("verification of ").append(move.label())
            .append(" found old-shape rows in ").append(move.drivingTableLabel()).append(": ");
        List<String> parts = new ArrayList<>();
        found.forEach((who, n) -> parts.add(who + "=" + (n > COUNT_CAP ? COUNT_CAP + "+" : n)));
        detail.append(String.join(", ", parts));
        MoveEvents.verificationFailed(move.label(), String.join(", ", parts));
        return Result.report(failure(context.admin(), move, FailureHandler.Stage.VERIFICATION_NONEMPTY, null, null,
            detail.toString()));
    }

    private Result verifyTenants(Context context, DataMove move, CallConnection conn, Map<String, Long> found) {
        for (String tenant : context.tenants()) {
            if (context.stopped().getAsBoolean()) {
                return Result.leftOpen();
            }
            try {
                conn.useTenant(tenant);
                long rows = readOnlyCount(conn, move, tenant);
                if (rows > 0) {
                    found.put("tenant " + tenant, rows);
                }
                conn.clearTenant();   // a connection that cannot be shown clean never runs another tenant's query
                Consumer<CallConnection> hook = afterResetHook;
                if (hook != null) {
                    hook.accept(conn);
                }
            } catch (SQLException | RuntimeException e) {
                return Result.report(failure(context.admin(), move, stageOf(e), tenant, sqlOf(e),
                    "the verification for tenant " + tenant + " could not run: " + describe(e)));
            }
        }
        return null;
    }

    private Result verifyTableWide(Context context, DataMove move, CallConnection conn, Map<String, Long> found) {
        try {
            String setting = conn.tenantSetting();
            if (setting != null && !setting.isEmpty()) {
                return Result.report(failure(context.admin(), move, FailureHandler.Stage.VERIFICATION, null, null,
                    "the table-wide verification connection carries nexus.tenant=" + setting
                        + ", so it would read one tenant's rows and report the table clean"));
            }
            long rows = readOnlyCount(conn, move, null);
            if (rows > 0) {
                found.put("table-wide", rows);
            }
            return null;
        } catch (SQLException | RuntimeException e) {
            return Result.report(failure(context.admin(), move, stageOf(e), null, sqlOf(e),
                "the table-wide verification could not run: " + describe(e)));
        }
    }

    /** The verification query in a READ ONLY transaction under {@code verify_statement_timeout_ms}; the transaction is always rolled back. */
    private static long readOnlyCount(CallConnection conn, DataMove move, String tenant) throws SQLException {
        Connection c = conn.connection();
        c.setAutoCommit(false);
        c.setReadOnly(true);
        try {
            PgSession.setLocal(conn.ctx(), "statement_timeout", Integer.toString(move.verifyStatementTimeoutMs()));
            return MoveSql.countRows(c, move.verification(), tenant, COUNT_CAP);
        } finally {
            try {
                c.rollback();
                c.setReadOnly(false);
                c.setAutoCommit(true);
                PgSession.restoreNetworkTimeout(c, 0);
            } catch (SQLException e) {
                conn.close();   // a connection that cannot leave the transaction is not used again
            }
        }
    }

    // ── completion ─────────────────────────────────────────────────────────────────────────────────────────

    private Result complete(DSLContext admin, DataMove move, Context context) {
        List<String> tenants = context.tenants();
        String onComplete = move.onComplete();
        if (move.unbounded() && onComplete != null) {
            // a validation with no statement bound runs in a transaction of its own BEFORE the claim (linda, 2026-11-23): the claim holds
            // the move's row lock and a snapshot, and must not hold them for as long as a VALIDATE can take. on_complete is idempotent
            // (it validates only what is not validated yet), so a restart after it and before the claim finds nothing left to do.
            Result failed = validateBeforeClaim(admin, move, context);
            if (failed != null) {
                return failed;
            }
        }
        // a move with no statement bound (a validation that blocks no writer) gets statement_timeout 0, so no network timeout either,
        // and the lock wait the ceiling gives any move
        int statementMs = move.unbounded() ? 0 : move.statementTimeoutMs();
        int lockMs = move.unbounded() ? DataMove.UNBOUNDED_LOCK_TIMEOUT_MS : lockTimeoutMs(move);
        boolean waits = onComplete != null && ChunkFamily.waitsForBuilds(move);
        // read before the transaction, as the drop's is: only with no build in flight may on_complete wait past deadlock_timeout. A move that
        // waits for builds reads them below and defers while one runs, so it reaches the outwait only with none in flight
        boolean pastDeadlock = false;
        if (outwaitsAutovacuum(move) && !waits) {
            PciBuilders.Building building = buildWait.read(admin);
            pastDeadlock = !building.isUnreadable() && building.count() == 0;
        }
        if (waits) {
            // before the transaction: a deferral then touches no row, and the drop never asks for the ACCESS EXCLUSIVE lock whose
            // queue would stall every reader of chunks for lock_timeout on each poll while a build runs for hours
            PciBuilders.Building builds = buildWait.read(admin);
            if (builds.isUnreadable()) {
                // not "a build is there": the drop ends nothing, so it needs no read to be safe, but it does not run blind either.
                // An ordinary counted transient (a detector that stays unreadable is an operator matter)
                return Result.report(failure(admin, move, FailureHandler.Stage.PREFLIGHT, null, null, BuildWait.unreadable(move.label())));
            }
            if (builds.count() > 0) {
                return buildWait.defer(move.label(), builds, BuildWait.Path.BEFORE_LOCKS);
            }
            pastDeadlock = outwaitsAutovacuum(move);
        }
        int outwaitMs = pastDeadlock ? outwaitLockMs(admin, move, statementMs) : -1;
        boolean completed;
        // set once terminateOrThrow has run in this transaction: a failure after it reports that the builds are already ended
        boolean[] buildsEnded = {false};
        // set immediately before the move's own on_complete text runs: a lock timeout raised earlier (the registry row, the re-check) waited on
        // something other than the chunk table's locks, and is not read for autovacuum
        boolean[] onCompleteStarted = {false};
        try {
            completed = admin.transactionResult(cfg -> {
                DSLContext tx = cfg.dsl();
                PgSession.setStatementAndLockBounds(tx, statementMs, lockMs);
                // the row's lock, and the pause and the supersede read under it, are this transaction's: a pause or a
                // superseding row committed after the last read matches no row here, and then nothing below runs
                var superseding = MOVES.as("s");
                int updated = tx.update(MOVES)
                    .set(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE),
                        DSL.currentOffsetDateTime())
                    .where(DSL.field(DSL.name("label"), String.class).eq(move.label()))
                    .and(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).isNull())
                    .and(DSL.field(DSL.name("failed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).isNull())
                    .and(DSL.field(DSL.name("paused_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).isNull())
                    .and(DSL.notExists(DSL.selectOne().from(superseding)
                        .where(DSL.field(DSL.name("s", "supersedes"), String.class).eq(move.label()))))
                    .execute();
                if (updated == 0) {
                    return false;
                }
                // the verification again, warm now, under the completion's own bound: a write since the first pass cannot slip
                // past, and a non-empty or failed re-check rolls this transaction back with the UPDATE above
                tx.connection(c -> recheck(tx, c, move, tenants));
                if (move.unbounded() && isLeafValidation(move)) {
                    // the claim of a leaf validation reads its leaf key: missing or NOT VALID is 55P03, the claim does not complete and the move
                    // validates again (the adoption's reconcile is the backstop, not the guarantee; linda, 2026-11-23)
                    tx.connection(c -> MoveSql.runOnComplete(c, dev.nexus.service.vectors.Rdr229ChunksFk.leafClaimCheck(move.label())));
                }
                if (waits) {
                    // nexus-hnpy4: a build may have begun since the read before this transaction (the re-check above can take seconds). Read
                    // again now, before on_complete asks for its locks, and defer if one runs: the rollback takes back the claim, and no lock
                    // is asked for, so the build is neither queued behind nor made the deadlock victim
                    PciBuilders.Building now = buildsInTransaction(tx);
                    if (now.count() > 0) {
                        throw new BuildSeen(now);
                    }
                }
                if (onComplete != null && !move.unbounded()) {
                    // per move kind: the chunks swap ends the builds on its first attempt and on a retry after a real strike, and on none after an autovacuum-only
                    // failure (the builds were ended before, and a builder that started since is a holder the next read sees). The adoption ends builders itself,
                    // and only when its own lock times out with every blocker a builder (Rdr229ChunksFk, AdoptionBuilders): with an autovacuum holder it ends
                    // none. A per-leaf validation ends none (this branch is bounded moves only)
                    if (ChunkFamily.endsIndexBuilds(move) && !isAdoption(move) && !MoveRetryPolicy.lastWasAutovacuum(move)) {
                        // only now: the move is known to complete, so no pause or supersede ends a build for nothing
                        // best effort: a savepoint keeps a refused signal from aborting the transaction
                        try {
                            tx.transaction(nested -> PciBuilders.terminateOrThrow(nested.dsl(),
                                "reason=data_move_on_complete move=" + move.label(), log));
                            buildsEnded[0] = true;
                        } catch (DataAccessException e) {
                            log.error("event=pci_builders_terminate_failed cause=\"{}\"", FailureHandler.oneLine(e.toString()));
                        }
                    }
                    P41DropBuilds.grant(tx, move, builds);
                    if (outwaitMs > 0) {
                        // the statement keeps its own bound; only the lock wait reaches past deadlock_timeout
                        PgSession.setStatementAndLockBounds(tx, statementMs, outwaitMs);
                        log.info("event=data_move_lock_wait_past_deadlock_timeout label=\"{}\" lock_timeout_ms={} statement_timeout_ms={} "
                            + "reason=last_failure_autovacuum_only builds_in_flight=0", MoveEvents.value(move.label()), outwaitMs, statementMs);
                    }
                    onCompleteStarted[0] = true;
                    tx.connection(c -> MoveSql.runOnComplete(c, onComplete));
                }
                return true;
            });
        } catch (BuildSeen e) {
            return buildWait.defer(move.label(), e.builds, BuildWait.Path.AFTER_RECHECK);
        } catch (RecheckFailed e) {
            return Result.report(failure(admin, move, e.stage, null, e.raised, e.detail));
        } catch (DataAccessException e) {
            long failedAt = System.nanoTime();
            SQLException raised = e.getCause(SQLException.class);
            PciBuilders.Building afterTimeout = null;
            if (waits && raised != null && LOCK_NOT_AVAILABLE.equals(raised.getSQLState())) {
                // the lock wait of on_complete timed out (55P03): a build that began after the first read holds the lock it queued
                // behind. Read afresh, outside the rolled-back transaction (inside it pg_stat_activity is one snapshot), and a build
                // there makes this a deferral, not a failure. No build there, or a read that failed, leaves it the counted failure it was:
                // a deferral is never counted, so a detector that stays unreadable would defer the move forever without reaching "needs an
                // operator"
                afterTimeout = buildWait.read(admin);
                if (afterTimeout.count() > 0) {
                    return buildWait.defer(move.label(), afterTimeout, BuildWait.Path.LOCK_WAIT);
                }
            }
            if (isAdoption(move) && raised != null && "55P03".equals(raised.getSQLState())
                    && raised.getMessage() != null && raised.getMessage().contains(dev.nexus.service.vectors.Rdr229ChunksFk.LOCK_FAILED_MARKER)) {
                // the adoption's lock on chunks timed out with no build in flight (a build there deferred above): end the builder sessions that
                // blocked it, and only if every blocker is one (a builder that holds a lock and builds nothing, whose work nothing throws away). The
                // failure stays the 55P03 it is, so the retry after the backoff takes the lock. A detector that could not be read cannot rule out
                // a build, so then no session is ended (nexus-hnpy4)
                if (afterTimeout != null && afterTimeout.isUnreadable()) {
                    log.warn("event=rdr229_adoption_builders_kept reason=build_detector_unreadable label=\"{}\" detail=\"no builder session is ended "
                        + "while a build cannot be ruled out; the 55P03 is counted and retried\"", MoveEvents.value(move.label()));
                } else {
                    AdoptionBuilders.endBlockingBuilders(admin);
                }
            }
            if (isAdoption(move) && raised != null && "57014".equals(raised.getSQLState())) {
                // the parent ADD outgrew its tight bound (about 2000 leaves): a transient like any 57014 from on_complete (the move stays open, writes
                // proceed after each timeout, and the retry count reaches "needs an operator"), with the reason that says what to do
                return Result.report(new FailureHandler.Failure(move, FailureHandler.Stage.ON_COMPLETE, null,
                    move.drivingSchema(), move.drivingTable(), null, 0, raised, adoptionTimeoutReason(admin, move), admin, buildsEnded[0]));
            }
            return Result.report(new FailureHandler.Failure(move, FailureHandler.Stage.ON_COMPLETE, null,
                move.drivingSchema(), move.drivingTable(), null, 0, raised,
                "on_complete of " + move.label() + " did not complete: "
                    + FailureHandler.oneLine(raised != null ? "sqlstate=" + raised.getSQLState() + " " + raised.getMessage()
                        : e.getMessage()), admin, buildsEnded[0], onCompleteStarted[0] ? autovacuumHolders(admin, move, raised, failedAt, waitedMs(move, lockMs, outwaitMs)) : null));
        }
        if (!completed) {
            Optional<DataMove> now = DataMoveRegistry.reload(admin, move.label());
            if (now.isEmpty()) {
                return Result.gone();
            }
            return now.get().paused() ? Result.paused(now.get()) : Result.leftOpen();
        }
        if (onComplete != null && reopenedBy(admin, move.label())) {
            // the on_complete put the move back (the adoption move does while a leaf is not validated yet): not a completion, so no
            // event, no listener and no retry reset
            return Result.reopened();
        }
        MoveEvents.completed(move.label(), onComplete != null);
        return Result.completed();
    }

    /** True when the move's own on_complete set {@code completed_at} back to NULL in the transaction that completed it. */
    private static boolean reopenedBy(DSLContext admin, String label) {
        return admin.fetchExists(MOVES, DSL.field(DSL.name("label"), String.class).eq(label),
            DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).isNull());
    }

    /** A completion in flight: its backend, whose identity (start and name) a cancel checks again, and the admin values to reach it with. */
    private record InFlight(dev.nexus.service.db.AdminConnection admin, int pid, java.time.OffsetDateTime backendStart, String applicationName) { }

    private volatile InFlight inFlight;

    /** Test seam: runs once the completion's backend is published and before the stop flag is read again, where a stop can slip in. */
    Runnable afterPublishHook;

    /** Test seam: runs after a validation has committed and before its claim, where an engine can die. */
    Runnable afterValidateHook;

    /**
     * Cancels the completion in flight with {@code pg_cancel_backend}, after checking in the same statement that the pid is still that backend
     * (same database, same role, same name and start). A cancel, not a terminate: it ends the running statement and leaves the session, so
     * between two statements it does nothing and cannot kill a session that has moved on to another move; the window is closed by reading the
     * stop flag again after publishing, not by a harder signal.
     */
    @Override
    public void cancelInFlight() {
        InFlight running = inFlight;
        if (running != null) {
            DataMoveOrphans.cancelBackend(running.admin(), running.pid(), running.applicationName(), running.backendStart());
        }
    }

    /**
     * A move with no statement bound runs its on_complete here, in a transaction of its own under lock_timeout only and statement_timeout
     * 0, before the claim. The backend's pid and start go to the reporter (status shows how long it has run), a stop cancels the statement,
     * and so does a pause or a supersede set while it runs ({@link CompletionWatch}). PCI builders are ended first for a move over the chunk
     * family, except a per-leaf validation (it only conflicts with a build on its own leaf, and the lock wait answers that with 55P03), and
     * only after the move has been read again for a pause.
     *
     * @return null on success, otherwise the result that ends the finish
     */
    private Result validateBeforeClaim(DSLContext admin, DataMove move, Context context) {
        boolean waits = ChunkFamily.waitsForBuilds(move);
        if (waits) {
            // the chunks stamp (nexus-hnpy4): a build in flight defers the validation, which then asks for no lock and ends nothing
            PciBuilders.Building builds = buildWait.read(admin);
            if (builds.isUnreadable()) {
                return Result.report(failure(admin, move, FailureHandler.Stage.PREFLIGHT, null, null, BuildWait.unreadable(move.label())));
            }
            if (builds.count() > 0) {
                return buildWait.defer(move.label(), builds, BuildWait.Path.BEFORE_LOCKS);
            }
        }
        if (ChunkFamily.endsIndexBuilds(move) && !isLeafValidation(move) && !MoveRetryPolicy.lastWasAutovacuum(move)) {
            Optional<DataMove> now = DataMoveRegistry.reload(admin, move.label());
            if (now.isEmpty()) {
                return Result.gone();
            }
            if (now.get().paused()) {
                return Result.paused(now.get());
            }
            try {
                admin.transaction(cfg -> PciBuilders.terminateOrThrow(cfg.dsl(), "reason=data_move_on_complete move=" + move.label(), log));
            } catch (DataAccessException e) {
                log.error("event=pci_builders_terminate_failed cause=\"{}\"", FailureHandler.oneLine(e.toString()));
            }
        }
        MoveReporter reporter = context.reporter();
        CompletionWatch[] watch = new CompletionWatch[1];
        boolean[] onCompleteStarted = {false};   // see the bounded path: only a lock timeout of the move's own on_complete text is read for autovacuum
        try {
            boolean[] stoppedBefore = new boolean[1];
            admin.transaction(cfg -> {
                DSLContext tx = cfg.dsl();
                PgSession.setStatementAndLockBounds(tx, 0, DataMove.UNBOUNDED_LOCK_TIMEOUT_MS);
                var start = tx.select(DSL.field(DSL.name("pid"), Integer.class), DSL.field(DSL.name("backend_start"), java.time.OffsetDateTime.class))
                    .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                    .where(DSL.field(DSL.name("pid"), Integer.class).eq(DSL.function("pg_backend_pid", SQLDataType.INTEGER))).fetchOne();
                Integer pid = start == null ? null : start.value1();
                log.info("event=data_move_completion label={} pid={}", move.label(), pid);
                if (reporter != null && pid != null) {
                    reporter.callStarted(move, COMPLETION_RUN, pid);
                }
                if (pid != null) {
                    InFlight flight = new InFlight(context.adminConnection(), pid, start.value2(), context.applicationName());
                    inFlight = flight;
                    watch[0] = CompletionWatch.start(flight.admin(), move.label(), pid, flight.applicationName(), flight.backendStart());
                }
                Runnable seam = afterPublishHook;
                if (seam != null) {
                    seam.run();
                }
                if (context.stopped().getAsBoolean()) {   // a stop that came before the backend was published reached nobody: do not start
                    stoppedBefore[0] = true;
                    return;
                }
                P41DropBuilds.grant(tx, move, builds);
                onCompleteStarted[0] = true;
                tx.connection(c -> MoveSql.runOnComplete(c, move.onComplete()));
            });
            if (stoppedBefore[0]) {
                return Result.leftOpen();
            }
        } catch (DataAccessException e) {
            SQLException raised = e.getCause(SQLException.class);
            boolean cancelled = raised != null && "57014".equals(raised.getSQLState());
            if (cancelled && context.stopped().getAsBoolean()) {
                return Result.leftOpen();   // the engine stopped it; the next boot validates again
            }
            if (cancelled && watch[0] != null && watch[0].fired()) {
                Optional<DataMove> now = DataMoveRegistry.reload(admin, move.label());
                return now.isPresent() && now.get().paused() ? Result.paused(now.get()) : now.isEmpty() ? Result.gone() : Result.leftOpen();
            }
            if (waits && raised != null && LOCK_NOT_AVAILABLE.equals(raised.getSQLState())) {
                // a build that began after the read holds a lock the validation queued behind: read afresh, and a build there defers
                PciBuilders.Building builds = buildWait.read(admin);
                if (builds.count() > 0) {
                    return buildWait.defer(move.label(), builds, BuildWait.Path.LOCK_WAIT);
                }
            }
            return Result.report(new FailureHandler.Failure(move, FailureHandler.Stage.ON_COMPLETE, null, move.drivingSchema(),
                move.drivingTable(), null, 0, raised,
                "on_complete of " + move.label() + " did not complete: "
                    + FailureHandler.oneLine(raised != null ? "sqlstate=" + raised.getSQLState() + " " + raised.getMessage()
                        : e.getMessage()), admin, false, onCompleteStarted[0] ? autovacuumHolders(admin, move, raised, System.nanoTime(), DataMove.UNBOUNDED_LOCK_TIMEOUT_MS) : null));
        } finally {
            if (watch[0] != null) {
                watch[0].close();
            }
            inFlight = null;
            if (reporter != null) {
                reporter.callEnded(move);
            }
        }
        Runnable crash = afterValidateHook;
        if (crash != null) {
            crash.run();
        }
        if (context.stopped().getAsBoolean()) {
            return Result.leftOpen();   // validated; the claim is the next pass's, and finds nothing left to validate
        }
        return null;
    }

    /** The run label the reporter shows for a completion statement. */
    static final String COMPLETION_RUN = "completion";

    /**
     * What an operator reads when the adoption's parent ADD times out under its bound: the bound and the leaf count it grew with (numbers only:
     * the status is unauthenticated), and the one thing to do about it. {@link MoveReasons#publicForm} keeps this text as it is.
     */
    static String adoptionTimeoutReason(DSLContext admin, DataMove move) {
        long leaves = chunkLeafCount(admin);
        return "adoption timed out at " + move.statementTimeoutMs() + " ms over " + leaves + " leaves of nexus.chunks; raise statement_timeout_ms on "
            + dev.nexus.service.vectors.Rdr229ChunksFk.ADOPT_LABEL + " for one attempt in a quiet window (it lengthens the write block on chunks and the registry by about "
            + "that much), then set it back";
    }

    /** The leaves of nexus.chunks (a partition with no partitions of its own, named for chunks), counted from the catalog. */
    static long chunkLeafCount(DSLContext ctx) {
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx.fetchCount(c.join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace")))),
            DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"),
            DSL.field(DSL.name("c", "relkind"), String.class).eq("r"),
            DSL.field(DSL.name("c", "relispartition"), Boolean.class).isTrue(),
            DSL.field(DSL.name("c", "relname"), String.class).like("chunks\\_%", '\\'));
    }

    private static boolean isAdoption(DataMove move) {
        return move.label().equals(dev.nexus.service.vectors.Rdr229ChunksFk.ADOPT_LABEL);
    }

    private static boolean isLeafValidation(DataMove move) {
        return move.label().startsWith(dev.nexus.service.vectors.Rdr229ChunksFk.LEAF_LABEL_PREFIX);
    }

    /** SQLSTATE 55P03, {@code lock_not_available}: the {@code lock_timeout} of {@code on_complete} ran out. */
    private static final String LOCK_NOT_AVAILABLE = "55P03";

    // The wait of a move that does not end index builds (the name-key drop) is BuildWait's. The race it closes without ending anything:
    // the read of the builds and on_complete are not one atomic step, so a build can begin between them. (1) It begins before
    // on_complete takes its first lock: the ALTER queues behind the build's lock on the leaf, lock_timeout (below deadlock_timeout,
    // lockTimeoutMs(DataMove)) fires (55P03), the transaction rolls back, and the read after that failure sees the build and reports
    // a deferral on BuildWait.Path.LOCK_WAIT. (2) It begins after on_complete holds its ACCESS EXCLUSIVE locks: a CREATE INDEX
    // CONCURRENTLY needs a lock on the leaf that conflicts, so it queues behind this transaction and runs after the commit. In
    // neither case does anything end a build: terminateOrThrow is never reached for this move (ChunkFamily.endsIndexBuilds).

    /** A re-check that ends the completion transaction: carries what {@link #failure} needs. */
    /**
     * The builds in flight as read inside the completion transaction {@code tx}: the activity view is cached per transaction, so its snapshot is
     * cleared first, and the read runs under a savepoint, so a failed read leaves the transaction usable. A read that fails, or a detector that
     * says unreadable, is not a build (as after a lock timeout): the completion goes on to its lock wait, whose 55P03 is read again.
     */
    private PciBuilders.Building buildsInTransaction(DSLContext tx) {
        try {
            return tx.transactionResult(nested -> {
                nested.dsl().select(DSL.function("pg_stat_clear_snapshot", Object.class)).fetch();
                PciBuilders.Building b = buildWait.read(nested.dsl());
                if (b.isUnreadable()) {
                    throw new BuildSeen(b);   // rolls the savepoint back: a detector that failed may have aborted it
                }
                return b;
            });
        } catch (BuildSeen e) {
            return e.builds;
        } catch (DataAccessException e) {
            log.warn("event=data_move_build_read_failed where=after_recheck cause=\"{}\"", FailureHandler.oneLine(e.toString()));
            return PciBuilders.Building.unreadable();
        }
    }

    /** Thrown out of the completion transaction when the read after the re-check found a build in flight (it rolls the claim back). */
    private static final class BuildSeen extends RuntimeException {
        private static final long serialVersionUID = 1L;

        final transient PciBuilders.Building builds;

        BuildSeen(PciBuilders.Building builds) {
            super(null, null, false, false);
            this.builds = builds;
        }
    }

    private static final class RecheckFailed extends RuntimeException {
        private static final long serialVersionUID = 1L;

        final transient FailureHandler.Stage stage;
        final transient SQLException raised;
        final String detail;

        RecheckFailed(FailureHandler.Stage stage, SQLException raised, String detail) {
            super(detail, raised);
            this.stage = stage;
            this.raised = raised;
            this.detail = detail;
        }
    }

    /**
     * The verification, inside the completion transaction after the UPDATE and before {@code on_complete}: once table-wide with no
     * {@code nexus.tenant}, then once per tenant, each under {@code SET LOCAL nexus.tenant} (the first pass runs the tenants and
     * then table-wide; the order here does not matter, every run is made). The per-tenant runs are not redundant: a verification that
     * reads a row-security-scoped table or helper sees nothing without a tenant, so the table-wide run is empty whatever the table
     * holds and the tenant's own run is the check. A verification that reads only the catalogs says so ({@link DataMove#tableWideOnly}):
     * every tenant's run returns nothing by construction, so the re-check is the table-wide run alone, with no re-read and no
     * per-tenant statement (the swaps' leaf-key verification is one). The whole re-check shares {@code statement_timeout_ms} of
     * DATABASE time ({@link RecheckBudget}): each run gets what is left of it, the catalog re-read of the tenant list is charged to it,
     * and the move's own statement and lock bounds are set again for {@code on_complete}, which gets a fresh
     * {@code statement_timeout_ms}, so the database spends at most twice that in the transaction, plus the UPDATE. The first pass has
     * warmed what the runs read, but only what the verification itself reads: the registrant writes the verification to read what
     * {@code on_complete} reads (the table, and the index or foreign-key side it will scan), or the first pass warms nothing for it.
     *
     * <p><b>What it covers, and what it does not.</b> It is a point-in-time check: it sees the rows committed when each run's
     * snapshot is taken, and a write committed after that can still land before {@code on_complete} runs (nothing in this transaction
     * stops a writer; only {@code on_complete}'s own locks do). What it closes is the window between the first pass and this
     * transaction, which can be hours. The tenant list is the first pass's, plus what the catalogs name now that it was not listed
     * with ({@link MoveTenants#reread}: a tenant with a {@code nexus.service_tokens} row since, and, on a table partitioned one
     * tenant per leaf, a tenant with a leaf since). The remaining limit: a tenant whose first rows appear in a table the probe listed,
     * after the probe, that has neither a token nor a leaf, is not run here; only a rescan of the table could find it.
     *
     * <p><b>Why one shared budget, not one bound per tenant.</b> The number of tenants is the user count, which the registry does not
     * bound. With a bound per tenant the database time in the transaction grows as tenants times {@code statement_timeout_ms}
     * (1.4 s for Phase 3: ten tenants could spend 14 s); with one shared budget it is at most the re-check's
     * {@code statement_timeout_ms} plus {@code on_complete}'s own. The price is that a move with many tenants whose warm runs add up
     * past the bound times out (57014, stage {@code RECHECK}, transient: the move retries with backoff and every retry repeats the
     * first pass, so an under-sized bound loops), so a registrant sets {@code statement_timeout_ms} for the sum of the tenants' warm
     * runs; {@code DataMoveSplitBoundsIntegrationTest} pins both sides (runs whose sum fits complete; runs each under the bound whose
     * sum is over it time out and complete nothing).
     *
     * <p><b>What the budget counts, and what is not bounded.</b> The time the database spends ({@link RecheckBudget}), not the round
     * trips to it: a wall clock over the re-check also charged {@code set_config}, {@code SET LOCAL statement_timeout} and the
     * count's own trips of every tenant, so the cost grew as RTT x (6 + 3 x tenants) and a database an RTT away, or a store with many
     * tenants, timed out with every statement fast ({@code VerifyingFinisherRecheckLatencyIntegrationTest}). The bounds are the ones
     * the rulings declare and they are unchanged: {@code statement_timeout} 1400 ms (never more than what is left of it) and
     * {@code lock_timeout} 700 ms. What no setting bounds is the WALL time this transaction holds the registry row (and its snapshot):
     * for a move that is not table-wide-only each tenant's run still adds about four round trips, so the hold grows with the tenant
     * count times the round trip, on loopback a few milliseconds a tenant. A table-wide-only move (the swaps, for a row registered from the engine that
     * added the marker on; an older row keeps its text and the per-tenant path) holds it for a constant number of round trips, whatever
     * the tenant count.
     *
     * <p><b>Errors.</b> The re-check runs under the transaction's {@code lock_timeout}, so a wait behind an ACCESS EXCLUSIVE holder
     * raises 55P03, and a deadlock or a serialization failure is possible: these are stage {@code RECHECK}, classified as
     * {@code on_complete}'s are (transient), never {@code VERIFICATION}, where they would be permanent. A row it finds is
     * {@code VERIFICATION_NONEMPTY}, permanent, as in the first pass. An exception that is not the database's (a defect of the
     * worker's own) is stage {@code PASS}, which the classifier treats as permanent with nothing raised: only the check that the
     * session carries no tenant is a {@code RECHECK} with nothing raised, and transient.
     *
     * <p>The session is shown to carry no tenant before the first run, and again after the last tenant's setting is cleared, so a
     * tenant that leaked in (or out) never reaches {@code on_complete}. Every failing run is reported, as the first pass reports.
     *
     * @throws RecheckFailed when the session carries a tenant, a row of the old shape remains, or a run fails or times out
     */
    private void recheck(DSLContext tx, Connection c, DataMove move, List<String> tenants) {
        try {
            Consumer<DSLContext> seam = recheckHook;
            if (seam != null) {
                seam.accept(tx);
            }
            long tripBegan = System.nanoTime();
            requireNoTenant(tx, move, "before the re-check");
            RecheckBudget budget = move.unbounded() ? RecheckBudget.unbounded() : RecheckBudget.of(move.statementTimeoutMs());
            budget.observeRoundTrip(System.nanoTime() - tripBegan);
            // a move over a table that is not tenant-scoped has no tenant list, and keeps none; so does a move whose verification
            // reads only the catalogs (DataMove#tableWideOnly): every tenant's run returns nothing by construction, so there is no
            // re-read and no per-tenant statement, and the re-check is the same few round trips whatever the tenant count
            clampToBudget(tx, budget);
            List<String> listed = List.of();
            if (!tenants.isEmpty() && !move.tableWideOnly()) {
                long readBegan = System.nanoTime();
                listed = MoveTenants.reread(tx, move.drivingSchema(), move.drivingTable(), tenants);
                budget.chargeCatalogRead(System.nanoTime() - readBegan, MoveTenants.REREAD_STATEMENTS);
            }
            Map<String, Long> found = new LinkedHashMap<>();
            runWithinBudget(tx, c, move, null, budget, found);
            for (String tenant : listed) {
                tripBegan = System.nanoTime();
                setTenant(tx, tenant);
                budget.observeRoundTrip(System.nanoTime() - tripBegan);
                runWithinBudget(tx, c, move, tenant, budget, found);
            }
            if (!listed.isEmpty()) {
                setTenant(tx, "");
            }
            requireNoTenant(tx, move, "after the re-check");
            if (move.unbounded()) {
                PgSession.setStatementAndLockBounds(tx, 0, DataMove.UNBOUNDED_LOCK_TIMEOUT_MS);
            } else {
                PgSession.setStatementAndLockBounds(tx, move.statementTimeoutMs(), lockTimeoutMs(move));
            }
            if (!found.isEmpty()) {
                List<String> parts = new ArrayList<>();
                found.forEach((who, n) -> parts.add(who + "=" + (n > COUNT_CAP ? COUNT_CAP + "+" : n)));
                String shown = String.join(", ", parts);
                MoveEvents.verificationFailed(move.label(), shown);
                throw new RecheckFailed(FailureHandler.Stage.VERIFICATION_NONEMPTY, null,
                    "verification of " + move.label() + " in the completion transaction found old-shape rows in "
                        + move.drivingTableLabel() + ": " + shown + " (written after the first pass)");
            }
            Consumer<DSLContext> after = afterRecheckHook;
            if (after != null) {
                after.accept(tx);
            }
        } catch (RecheckFailed e) {
            throw e;
        } catch (SQLException | RuntimeException e) {
            // an error from the database is the re-check's (RECHECK); anything else, an NPE or another bug of the worker's own, is
            // not the host's and no retry changes it: PASS, which the classifier treats as permanent when nothing was raised. Only
            // the tenant-leak guard (requireNoTenant, above) is a RECHECK with nothing raised, and transient.
            FailureHandler.Stage stage = e instanceof MoveSql.Refused ? FailureHandler.Stage.VERIFICATION_REFUSED
                : sqlOf(e) != null ? FailureHandler.Stage.RECHECK : FailureHandler.Stage.PASS;
            throw new RecheckFailed(stage, sqlOf(e),
                "the verification in the completion transaction of " + move.label() + " could not run: " + describe(e));
        }
    }

    /** The statement timeout for what follows, the budget that is left (at least 1 ms). */
    private static void clampToBudget(DSLContext tx, RecheckBudget budget) {
        PgSession.setLocal(tx, "statement_timeout", budget.statementTimeoutSetting());
    }

    /** One re-check run, under what is left of the budget; a tenant of {@code null} is the table-wide run. */
    private static void runWithinBudget(DSLContext tx, Connection c, DataMove move, String tenant, RecheckBudget budget,
                                        Map<String, Long> found) throws SQLException {
        if (budget.leftMs() <= 0) {
            throw new RecheckFailed(FailureHandler.Stage.RECHECK, new SQLException("statement_timeout_ms spent", "57014"),
                "the verification in the completion transaction of " + move.label() + " used all of statement_timeout_ms="
                    + move.statementTimeoutMs() + " before " + (tenant == null ? "the table-wide run" : "tenant " + tenant));
        }
        long tripBegan = System.nanoTime();
        clampToBudget(tx, budget);
        budget.observeRoundTrip(System.nanoTime() - tripBegan);
        long[] executeNanos = new long[1];
        long rows;
        try {
            rows = MoveSql.countRowsTimed(c, move.verification(), tenant, COUNT_CAP, executeNanos);
        } finally {
            budget.chargeRun(executeNanos[0]);
        }
        if (rows > 0) {
            found.put(tenant == null ? "table-wide" : "tenant " + tenant, rows);
        }
    }

    /** {@code SET LOCAL nexus.tenant} (as {@code set_config(..., true)}), so the setting ends with the transaction at the latest. */
    private static void setTenant(DSLContext tx, String tenant) {
        tx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val(TenantScope.DEFAULT_TENANT_GUC),
            DSL.val(tenant, SQLDataType.VARCHAR), DSL.inline(true))).fetchOne();
    }

    private static void requireNoTenant(DSLContext tx, DataMove move, String when) {
        String setting = tx.select(DSL.function("current_setting", SQLDataType.VARCHAR,
            DSL.val(TenantScope.DEFAULT_TENANT_GUC), DSL.inline(true))).fetchOne(0, String.class);
        if (setting != null && !setting.isEmpty()) {
            throw new RecheckFailed(FailureHandler.Stage.RECHECK, null,
                "the completion transaction of " + move.label() + " carries nexus.tenant=" + setting + " " + when
                    + ", so a run would read one tenant's rows and report the table clean, or on_complete would run as that tenant");
        }
    }

    // ── failures ───────────────────────────────────────────────────────────────────────────────────────────

    /** Test seam: the read of who holds the move's relations; null reads the server ({@link AutovacuumBlockers#read}). */
    java.util.function.Function<DSLContext, List<AutovacuumBlockers.Holder>> holdersReader;

    /**
     * After an {@code on_complete} that raised {@code raised}: for a lock timeout the server raised (55P03, not a refusal the move's own text raised) of a
     * move whose lock target is the chunk table or its leaves ({@link AutovacuumBlockers#lockTarget}), who held the lock, read on the pass's session
     * after the transaction rolled back and cancelling nothing ({@link AutovacuumBlockers}). Non-null only when every holder is an ordinary autovacuum
     * worker; any doubt (no holder, another holder, a wraparound vacuum, a failed read) is null, and the failure is counted as before. {@code failedAtNanos}
     * is {@link System#nanoTime()} when {@code raised} was caught.
     */
    AutovacuumBlockers.Hold autovacuumHolders(DSLContext admin, DataMove move, SQLException raised, long failedAtNanos) {
        return autovacuumHolders(admin, move, raised, failedAtNanos, lockTimeoutMs(move));
    }

    /** {@link #autovacuumHolders(DSLContext, DataMove, SQLException, long)} with the lock wait the statement actually had (nexus-hnpy4). */
    AutovacuumBlockers.Hold autovacuumHolders(DSLContext admin, DataMove move, SQLException raised, long failedAtNanos, int waitedMs) {
        if (raised == null || !LOCK_NOT_AVAILABLE.equals(raised.getSQLState())
                || (raised.getMessage() != null && raised.getMessage().contains(MoveRetryPolicy.MOVE_REFUSAL_MARKER))) {
            return null;
        }
        var reader = holdersReader;
        return reader == null ? AutovacuumBlockers.read(admin, move, failedAtNanos, waitedMs) : AutovacuumBlockers.read(admin, move, reader);
    }

    private static FailureHandler.Failure failure(DSLContext admin, DataMove move, FailureHandler.Stage stage,
                                                  String tenant, SQLException raised, String detail) {
        return new FailureHandler.Failure(move, stage, null, move.drivingSchema(), move.drivingTable(), tenant, 0, raised,
            detail, admin);
    }

    /** {@code VERIFICATION_REFUSED} for a text the worker will not run, {@code VERIFICATION} for anything that can pass. */
    private static FailureHandler.Stage stageOf(Exception e) {
        return e instanceof MoveSql.Refused ? FailureHandler.Stage.VERIFICATION_REFUSED : FailureHandler.Stage.VERIFICATION;
    }

    private static SQLException sqlOf(Exception e) {
        if (e instanceof SQLException se) {
            return se;
        }
        return e instanceof DataAccessException dae ? dae.getCause(SQLException.class) : null;
    }

    private static String describe(Exception e) {
        if (e instanceof MoveSql.Refused) {
            return FailureHandler.oneLine(e.getMessage());
        }
        SQLException sql = sqlOf(e);
        return FailureHandler.oneLine(sql != null ? "sqlstate=" + sql.getSQLState() + " " + sql.getMessage() : e.toString());
    }
}
