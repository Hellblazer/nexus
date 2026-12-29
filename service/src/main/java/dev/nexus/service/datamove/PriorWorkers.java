// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * nexus-qouqu.1.18: what the admission fence ({@link DataMoveRuns#drained}) waits for, and how long a chunk worker may make
 * it wait. A CALL's progress deadline ({@link RunProgressWatch}) cancels the CALL, but each pg_background chunk worker it
 * launched is a backend of its own: no cancel, abort or {@code pg_terminate_backend} of the CALL's pid reaches it, and
 * {@code statement_timeout}, {@code lock_timeout} and {@code pg_background.worker_timeout} are 0 in it, so it waits on
 * whatever holds its target for as long as that lasts while nothing else may start.
 *
 * <p>The launch handle lives in the coordinator's plpgsql variables, so the engine cannot read it. A chunk worker is found
 * by what it runs: its statement begins with the {@code process_migration_chunk} call on a run of a registered move. Ending
 * one mid-chunk is safe: the chunk's SQL, its boundary's claim and completion and the run's counters are one transaction, so
 * it rolls back whole and the next CALL runs the boundary again.
 */
final class PriorWorkers {

    private PriorWorkers() { /* static */ }

    /** How the statement of a chunk worker begins, as the coordinator formats it: the run id and a comma follow. */
    static final String CHUNK_CALL = "SELECT dml_utils_lib.process_migration_chunk(";

    /** How long a signalled worker is given to exit before it is reported as still alive. */
    private static final long EXIT_WAIT_MS = 5_000;

    private static final Table<?> ACTIVITY = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
    private static final Field<Integer> PID = DSL.field(DSL.name("pid"), Integer.class);
    private static final Field<String> BACKEND_TYPE = DSL.field(DSL.name("backend_type"), String.class);
    private static final Field<OffsetDateTime> BACKEND_START =
        DSL.field(DSL.name("backend_start"), SQLDataType.TIMESTAMPWITHTIMEZONE);

    /**
     * A backend the fence waits for. {@code age} is by the database's clock: a background worker's since it started, a
     * coordinator's since its statement did. {@code lockWait} is how long the lock wait it is in now has lasted, null when it
     * is not waiting, and {@code blockedBy} the pids holding it up. {@code moveLabel} is set for a chunk worker of that
     * registered move and null for anything else.
     */
    record Blocker(int pid, String type, OffsetDateTime backendStart, Duration age, Duration lockWait, List<Integer> blockedBy,
                   String moveLabel) {
        boolean background() {
            return "pg_background".equals(type);
        }
    }

    /** The backends {@link DataMoveRuns#drained} counts as busy, with their ages. */
    static List<Blocker> list(DSLContext admin, String callName) {
        var query = DSL.field(DSL.name("query"), String.class);
        var queryStart = DSL.field(DSL.name("query_start"), SQLDataType.TIMESTAMPWITHTIMEZONE);
        var now = DSL.function("clock_timestamp", SQLDataType.TIMESTAMPWITHTIMEZONE);
        // waitstart is that of the one wait in progress: it restarts with every new wait, so progress between two looks shows
        var waitStart = DSL.field(DSL.select(DSL.min(DSL.field(DSL.name("l", "waitstart"), SQLDataType.TIMESTAMPWITHTIMEZONE)))
            .from(DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l"))
            .where(DSL.field(DSL.name("l", "pid"), Integer.class).eq(DSL.field(DSL.name("pg_stat_activity", "pid"), Integer.class)))
            .and(DSL.not(DSL.field(DSL.name("l", "granted"), Boolean.class))));
        var blockedBy = DSL.function("pg_blocking_pids", Integer[].class, PID);
        var rows = admin.select(PID, BACKEND_TYPE, BACKEND_START, queryStart, query, now, waitStart, blockedBy).from(ACTIVITY)
            .where(DataMoveOrphans.ours()).and(DataMoveRuns.busy(callName)).orderBy(PID).fetch();
        Map<Integer, Long> runOfPid = new HashMap<>();
        for (var r : rows) {
            Long run = "pg_background".equals(r.value2()) ? runOf(r.value5()) : null;
            if (run != null) {
                runOfPid.put(r.value1(), run);
            }
        }
        Map<Long, String> moveOfRun = movesOfRuns(admin, runOfPid.values());
        return rows.map(r -> {
            boolean background = "pg_background".equals(r.value2());
            OffsetDateTime since = background || r.value4() == null ? r.value3() : r.value4();
            Long run = runOfPid.get(r.value1());
            Duration lockWait = r.value7() == null ? null : Duration.between(r.value7(), r.value6());
            return new Blocker(r.value1(), r.value2(), r.value3(), since == null ? Duration.ZERO : Duration.between(since, r.value6()),
                lockWait, r.value8() == null ? List.of() : List.of(r.value8()), run == null ? null : moveOfRun.get(run));
        });
    }

    /**
     * Terminates a chunk worker and waits for it to exit. The statement checks that the pid is still the backend it was, so a
     * recycled pid is never signalled.
     *
     * @return true when the worker is gone, false when it did not exit in time
     */
    static boolean end(DSLContext admin, Blocker worker) {
        var ended = admin.select(DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, PID, DSL.val(EXIT_WAIT_MS)))
            .from(ACTIVITY)
            .where(DataMoveOrphans.ours()).and(PID.eq(worker.pid())).and(BACKEND_START.eq(worker.backendStart()))
            .and(BACKEND_TYPE.eq("pg_background")).fetch();
        return ended.isEmpty() || Boolean.TRUE.equals(ended.get(0).value1());
    }

    /** The blockers as one log field: {@code pid=12 type=pg_background age_s=90, ...}; {@code -} for none. */
    static String describe(List<Blocker> blockers) {
        return blockers.isEmpty() ? "-" : blockers.stream()
            .map(b -> "pid=" + b.pid() + " type=" + (b.type() == null ? "-" : b.type()) + " age_s=" + b.age().toSeconds())
            .collect(Collectors.joining(", "));
    }

    /** The run id of a chunk worker's statement, or null when the statement is not a chunk's. */
    static Long runOf(String query) {
        if (query == null || !query.startsWith(CHUNK_CALL)) {
            return null;
        }
        int comma = query.indexOf(',', CHUNK_CALL.length());
        if (comma < 0) {
            return null;
        }
        try {
            return Long.valueOf(query.substring(CHUNK_CALL.length(), comma).strip());
        } catch (NumberFormatException e) {
            return null;
        }
    }

    /** Which registered move each of these runs belongs to; a run of no registered move is absent. */
    private static Map<Long, String> movesOfRuns(DSLContext admin, java.util.Collection<Long> runs) {
        if (runs.isEmpty()) {
            return Map.of();
        }
        var run = DSL.table(DSL.name("dml_utils_data", "migration_run")).as("r");
        var move = DSL.table(DSL.name("nexus", "data_moves")).as("m");
        var runId = DSL.field(DSL.name("r", "run_id"), Long.class);
        var runLabel = DSL.field(DSL.name("r", "label"), String.class);
        var moveLabel = DSL.field(DSL.name("m", "label"), String.class);
        return admin.select(runId, moveLabel).from(run)
            .join(move).on(runLabel.eq(moveLabel).or(DSL.condition(DSL.function("starts_with", SQLDataType.BOOLEAN,
                runLabel, DSL.concat(moveLabel, DSL.inline("/"))))))
            .where(runId.in(runs))
            .fetchMap(runId, moveLabel);
    }
}
