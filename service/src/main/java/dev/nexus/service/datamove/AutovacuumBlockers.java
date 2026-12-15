// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * Who held the lock an {@code on_complete} that timed out (55P03) was waiting for, read after the failure and cancelling nothing
 * (swap-autovacuum, Sam's ruling 2026-12-14). An autovacuum of a {@code nexus.chunks} leaf holds SHARE UPDATE EXCLUSIVE for as long as the
 * leaf takes, and the completion's 700 ms lock bound is below {@code deadlock_timeout} (1 s), so PostgreSQL never cancels the autovacuum
 * for it: each attempt times out behind it, and three such attempts used to send the move to needs-an-operator for nothing an operator
 * can fix. This reads the holders; {@link DataMoveFailureHandler} does not count a failure whose every holder is an ordinary autovacuum
 * ({@link #autovacuumOnly}), subject to a ceiling ({@link MoveRetryPolicy#AUTOVACUUM_CEILING}).
 *
 * <p>The read is the adoption's ({@link AdoptionBuilders}): the granted locks on {@code nexus.chunks} and its leaves in a mode that conflicts
 * with a write ({@code ROW EXCLUSIVE} and up, which includes the {@code SHARE UPDATE EXCLUSIVE} autovacuum holds), by a backend other than this
 * session, in this database. Nothing is cancelled: a non-superuser may not signal an autovacuum worker on PostgreSQL 17, and a
 * {@code deadlock_timeout} wait is out of bounds for the completion (M12, {@link VerifyingFinisher#WAITING_LOCK_TIMEOUT_CEILING_MS}).
 *
 * <p><b>Wraparound.</b> A vacuum that prevents transaction-id wraparound is not a thing to wait out, so it counts. The worker's query text
 * says so ({@code to prevent wraparound}), but a role that is not a member of {@code pg_read_all_stats} sees {@code <insufficient privilege>}
 * for another role's query, and an autovacuum worker is not the engine's role. So the read also asks the catalog: a table whose
 * {@code age(relfrozenxid)} or {@code mxid_age(relminmxid)} is at or past the server's {@code autovacuum_freeze_max_age} or
 * {@code autovacuum_multixact_freeze_max_age} is vacuumed for wraparound whatever the text shows. Either signal makes the holder a
 * wraparound vacuum.
 *
 * <p>Every doubt counts the failure as before: no holder (the autovacuum ended before the read), a holder that is not an autovacuum worker, a
 * wraparound vacuum, a read that failed ({@link #read} logs it).
 */
final class AutovacuumBlockers {

    private static final Logger log = LoggerFactory.getLogger(AutovacuumBlockers.class);

    /** {@code pg_stat_activity.backend_type} of an autovacuum worker. */
    static final String BACKEND_TYPE = "autovacuum worker";
    /** The words PostgreSQL puts in an autovacuum worker's query when the vacuum prevents wraparound. */
    static final String WRAPAROUND_MARK = "to prevent wraparound";

    private static final List<String> CONFLICTING = List.of("RowExclusiveLock", "ShareUpdateExclusiveLock", "ShareLock",
        "ShareRowExclusiveLock", "ExclusiveLock", "AccessExclusiveLock");

    private AutovacuumBlockers() { /* static */ }

    /** A lock a backend holds on the chunk table or a leaf: {@code agedForWraparound} is the catalog's answer, see the class note. */
    record Holder(int pid, String backendType, String query, String relation, boolean agedForWraparound) { }

    /** The autovacuum workers that held it: their pids and the relations they held, comma-joined (ascending pid, in the order read). */
    record Hold(String pids, String relations) { }

    /**
     * {@code holders} as a {@link Hold} when there is at least one, every backend among them is an autovacuum worker and none is a wraparound
     * vacuum; null otherwise.
     */
    static Hold autovacuumOnly(List<Holder> holders) {
        if (holders == null || holders.isEmpty()) {
            return null;
        }
        Map<Integer, Set<String>> relationsOf = new LinkedHashMap<>();
        for (Holder h : holders) {   // one row of a pid that is not plain (a wraparound vacuum, another backend) decides for all of them
            if (!BACKEND_TYPE.equals(h.backendType()) || wraparound(h)) {
                return null;
            }
            relationsOf.computeIfAbsent(h.pid(), k -> new LinkedHashSet<>()).add(h.relation());
        }
        List<Integer> pids = new ArrayList<>(relationsOf.keySet());
        pids.sort(Integer::compare);
        Set<String> relations = new LinkedHashSet<>();
        relationsOf.values().forEach(relations::addAll);
        return new Hold(pids.stream().map(String::valueOf).collect(Collectors.joining(",")), String.join(",", relations));
    }

    private static boolean wraparound(Holder h) {
        return h.agedForWraparound() || (h.query() != null && h.query().contains(WRAPAROUND_MARK));
    }

    /**
     * Reads who holds a conflicting lock on {@code nexus.chunks} or a leaf now, on the pass's admin session, and returns the
     * {@link #autovacuumOnly} verdict; null when the failure is to be counted. A read that raised is logged and counts.
     */
    static Hold read(DSLContext admin) {
        try {
            return autovacuumOnly(holders(admin));
        } catch (DataAccessException e) {
            log.warn("event=data_move_autovacuum_read_failed cause=\"{}\" (the failure is counted)", FailureHandler.oneLine(e.toString()));
            return null;
        }
    }

    private static List<Holder> holders(DSLContext admin) {
        var l = DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
        Field<Integer> pid = DSL.field(DSL.name("l", "pid"), Integer.class);
        Field<String> backendType = DSL.field(DSL.name("a", "backend_type"), String.class);
        Field<String> query = DSL.field(DSL.name("a", "query"), String.class);
        Field<String> relname = DSL.field(DSL.name("c", "relname"), String.class);
        Field<String> relkind = DSL.field(DSL.name("c", "relkind"), String.class);
        Field<Object> relfrozenxid = DSL.field(DSL.name("c", "relfrozenxid"));
        Field<Object> relminmxid = DSL.field(DSL.name("c", "relminmxid"));
        Field<Integer> freezeMax = DSL.function("current_setting", String.class, DSL.inline("autovacuum_freeze_max_age"))
            .cast(SQLDataType.INTEGER);
        Field<Integer> multixactMax = DSL.function("current_setting", String.class, DSL.inline("autovacuum_multixact_freeze_max_age"))
            .cast(SQLDataType.INTEGER);
        // age() of a relation that carries no xid (an index, a partitioned table) is the maximum integer, so only a heap, a materialized view or a toast table is asked
        Field<Boolean> aged = DSL.field(relkind.in("r", "m", "t").and(
            DSL.function("age", Integer.class, relfrozenxid).ge(freezeMax)
                .or(DSL.function("mxid_age", Integer.class, relminmxid).ge(multixactMax)))).as("aged");
        var thisDatabase = DSL.field(DSL.name("l", "database")).eq(DSL.field(DSL.select(DSL.field(DSL.name("d", "oid")))
            .from(DSL.table(DSL.name("pg_catalog", "pg_database")).as("d"))
            .where(DSL.field(DSL.name("d", "datname"), String.class).eq(DSL.function("current_database", SQLDataType.VARCHAR)))));
        admin.select(DSL.function("pg_stat_clear_snapshot", Object.class)).fetch();   // the activity view is cached per transaction
        return admin.select(pid, backendType, query, relname, aged)
            .from(l)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("l", "relation"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .join(a).on(DSL.field(DSL.name("a", "pid")).eq(DSL.field(DSL.name("l", "pid"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(thisDatabase)
            .and(relname.eq("chunks").or(relname.like("chunks\\_%", '\\')))
            .and(DSL.field(DSL.name("l", "granted"), Boolean.class).isTrue())
            .and(DSL.field(DSL.name("l", "mode"), String.class).in(CONFLICTING))
            .and(pid.ne(DSL.function("pg_backend_pid", SQLDataType.INTEGER)))
            .orderBy(pid, relname)
            .fetch(r -> new Holder(r.value1(), r.value2(), r.value3(), r.value4(), Boolean.TRUE.equals(r.value5())));
    }
}
