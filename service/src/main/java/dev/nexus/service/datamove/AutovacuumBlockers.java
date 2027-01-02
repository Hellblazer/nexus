// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.PgSession;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.jooq.types.DayToSecond;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * Who held the lock an {@code on_complete} that timed out (55P03) was waiting for, read after the failure and cancelling nothing
 * (swap-autovacuum, bead nexus-swap-autovacuum; Sam's ruling 2026-12-14, item 2, option 2: an {@code on_complete} 55P03 caused only by autovacuum does
 * not count toward the three strikes). An autovacuum of a {@code nexus.chunks} leaf holds SHARE UPDATE EXCLUSIVE for as long as the leaf takes, and
 * the completion's 700 ms lock bound is below {@code deadlock_timeout} (1 s), so PostgreSQL never cancels the autovacuum for it: each attempt times
 * out behind it, and three such attempts used to send the move to needs-an-operator for nothing an operator can fix. This reads the holders;
 * {@link DataMoveFailureHandler} does not count a failure whose every holder is an ordinary autovacuum worker ({@link #autovacuumOnly}), keeps a
 * fixed {@link MoveRetryPolicy#AUTOVACUUM_RETRY} cadence for it, and holds it to a ceiling ({@link MoveRetryPolicy#AUTOVACUUM_CEILING}).
 *
 * <p><b>Which moves.</b> Only a move whose {@code on_complete} locks the chunk table or its leaves ({@link #lockTarget}: the chunks swap, the
 * adoption move, the per-leaf validation moves, the name-key drop and P4.1's drop, named one by one), and the centroid swap, whose read covers the
 * centroid tree instead. For the swap, the adoption and the validations
 * the read covers {@code nexus.chunks} and its leaves ({@code chunks_%}) and no other relation, so a move that waits on another table (a validation of
 * {@code topic_assignments}, say) or on a row of {@code nexus.data_moves} never takes this path, whatever autovacuum is doing to a leaf at the time.
 * For the moves it does take, a failure that waited on a registry-row lock while a leaf was being autovacuumed is read as autovacuum's; that
 * misreading is bounded by the ceiling. The two drop moves take ACCESS EXCLUSIVE, on the chunk tree and on other relations: the read covers those too,
 * a list per move ({@link #exclusiveRelations}), so an autovacuum of one of them is no strike and another holder there is one.
 *
 * <p><b>The read</b> is the adoption's ({@link AdoptionBuilders}): the granted locks on those relations in a mode that conflicts with a write ({@code
 * ROW EXCLUSIVE} and up, which includes the {@code SHARE UPDATE EXCLUSIVE} autovacuum holds), by a backend other than this session, in this database.
 * For a drop move the reader modes too ({@code ACCESS SHARE}, {@code ROW SHARE}), which block ACCESS EXCLUSIVE. Every holder other than an
 * autovacuum worker, reader or writer alike, counts only if its transaction was older than the completion's lock bound when the failure was raised: the
 * lock the move timed out on was held for the whole of that wait, and a search or a write that began during the wait queued behind the move and was
 * granted when the move gave up, so it blocked nothing (for the drops since nexus-e2mid; for every move since nexus-hnpy4, where the critique found
 * a writer queued behind the swap turning an autovacuum-only failure into a strike). The age is measured back from the failure, so it is the start of the attempt's LAST wait: an
 * attempt takes its locks one after another, and a transaction that began during an earlier wait of the same attempt is counted although it may have
 * blocked nothing either. That errs to counting the failure. A SHARE UPDATE EXCLUSIVE holder is not filtered by age: a manual {@code VACUUM} and the
 * {@code CONCURRENTLY} commands hold that lock at session level, across their own transactions, so a young transaction says nothing about how long it
 * has been held. A transaction whose start this role may not see counts. It runs in a transaction of its own, read only, under a statement bound of
 * {@value #READ_STATEMENT_TIMEOUT_MS} ms and a lock bound of {@value #READ_LOCK_TIMEOUT_MS} ms, and a holder with no activity row (a prepared
 * transaction has no pid) is kept and counts. The read is made after the failed transaction rolled back, so it can miss a holder that left before it
 * (the failure then counts, as a no-holder one does, unless an autovacuum worker is there too) and can see an autovacuum that started after the
 * failure and took the leaf from another cause; the ceiling bounds both. This read cancels nothing: a non-superuser may not signal an autovacuum worker
 * on PostgreSQL 17. The attempt after an autovacuum-only failure waits past {@code deadlock_timeout} when no build is in flight
 * ({@link VerifyingFinisher#outwaitsAutovacuum}, nexus-qouqu.1.30), and PostgreSQL itself then cancels an ordinary autovacuum that blocks it; with a
 * build in flight it keeps the bound below {@code deadlock_timeout} (M12, {@link VerifyingFinisher#WAITING_LOCK_TIMEOUT_CEILING_MS}).
 *
 * <p><b>Wraparound.</b> A vacuum that prevents transaction-id wraparound is not a thing to wait out, so it counts. The worker's query text says so
 * ({@code to prevent wraparound}), but a role that is not a member of {@code pg_read_all_stats} sees {@code <insufficient privilege>} for another
 * role's query, and an autovacuum worker is not the engine's role. So the read also asks the catalog: a table whose {@code age(relfrozenxid)} or
 * {@code mxid_age(relminmxid)} is at or past the SERVER's {@code autovacuum_freeze_max_age} or {@code autovacuum_multixact_freeze_max_age} is vacuumed for
 * wraparound whatever the text shows. A per-table reloption of those names, and the age of the table's toast relation, can differ from that and are
 * not read: such a vacuum is read as ordinary, and the ceiling bounds it. Either signal makes the holder a wraparound vacuum.
 *
 * <p>Every doubt about what the read returns counts the failure as before: no holder (the autovacuum ended before the read), a holder that is not an
 * autovacuum worker or has no backend type, a wraparound vacuum, a move that is not a {@link #lockTarget}, a read that failed or raised anything
 * ({@link #read} logs it). The read returns the locks named above and no others: a drop move's client younger than the lock bound is not among them,
 * unless it holds SHARE UPDATE EXCLUSIVE.
 */
public final class AutovacuumBlockers {

    private static final Logger log = LoggerFactory.getLogger(AutovacuumBlockers.class);

    /** {@code pg_stat_activity.backend_type} of an autovacuum worker. */
    static final String BACKEND_TYPE = "autovacuum worker";
    /** The words PostgreSQL puts in an autovacuum worker's query when the vacuum prevents wraparound. */
    static final String WRAPAROUND_MARK = "to prevent wraparound";

    /** The mode a manual VACUUM and the CONCURRENTLY commands hold at session level: never filtered by age. */
    private static final String SHARE_UPDATE_EXCLUSIVE = "ShareUpdateExclusiveLock";
    private static final List<String> CONFLICTING = List.of("RowExclusiveLock", SHARE_UPDATE_EXCLUSIVE, "ShareLock",
        "ShareRowExclusiveLock", "ExclusiveLock", "AccessExclusiveLock");
    /** The modes that block ACCESS EXCLUSIVE and no write: read for the drop moves alone. */
    private static final List<String> READERS = List.of("AccessShareLock", "RowShareLock");

    /** What P4.1's drop locks ACCESS EXCLUSIVE beside the chunk tree: the three child tables it alters and the two views it replaces. */
    private static final List<String> P41_RELATIONS = List.of("catalog_document_chunks", "chunk_orphaned_at", "topic_assignments",
        "live_chunks", "collection_vector_stats");

    /** The read's own bounds: it holds nothing the completion needs, so it is cut short rather than waited for. */
    static final int READ_STATEMENT_TIMEOUT_MS = 3_000;
    static final int READ_LOCK_TIMEOUT_MS = 1_000;

    /**
     * How far past the server's {@code deadlock_timeout} the lock wait of a statement that follows an autovacuum-only lock timeout reaches: PostgreSQL
     * cancels an ordinary autovacuum for a waiter once the waiter has waited {@code deadlock_timeout}, and the margin covers the cancel reaching the
     * worker and the lock being granted (about 30 ms on the Step 3h leg B fixture: the swap's whole completion took 1.03 s).
     */
    public static final int PAST_DEADLOCK_MARGIN_MS = 150;

    /** What an outwaiting statement keeps of its bound for its work once the lock is granted (the swap's took about 30 ms on the leg B fixture). */
    public static final int OUTWAIT_WORK_MS = 200;

    /**
     * {@link #pastDeadlockLockTimeoutMs}, or {@code -1} when that wait plus {@link #OUTWAIT_WORK_MS} does not fit {@code boundMs}: the move's statement
     * bound, or for the leaf-index route the 1400 ms writers may queue behind it (Sam, T2 {@code nexus/sam-ruling-rdr229-ask-c-2026-11-20}). Logged.
     */
    public static int pastDeadlockLockTimeoutWithinMs(DSLContext ctx, int boundMs, String what) {
        int ms = pastDeadlockLockTimeoutMs(ctx);
        if (ms < 0 || ms + OUTWAIT_WORK_MS > boundMs) {
            log.warn("event=data_move_outwait_not_within_bound label=\"{}\" lock_timeout_ms={} statement_timeout_ms={} detail=\"the attempt keeps its own lock "
                + "bound: a wait past deadlock_timeout does not fit the bound\"", MoveEvents.value(what), ms, boundMs);
            return -1;
        }
        return ms;
    }

    /**
     * The lock bound of a statement that follows an autovacuum-only lock timeout with no index build in flight: the server's {@code deadlock_timeout},
     * read on {@code ctx}, plus {@link #PAST_DEADLOCK_MARGIN_MS}, so PostgreSQL cancels the ordinary autovacuum that holds the lock. Used by
     * {@link VerifyingFinisher} and by {@link dev.nexus.service.vectors.LeafIndexPass}'s route (nexus-hnpy4). {@code -1} when the setting cannot be
     * read (logged): the caller then keeps its own bound.
     */
    public static int pastDeadlockLockTimeoutMs(DSLContext ctx) {
        try {
            // pg_settings gives deadlock_timeout in its base unit, milliseconds ("unit" = 'ms'), as an integer text
            var setting = DSL.field(DSL.name("setting"), String.class);
            var unit = DSL.field(DSL.name("unit"), String.class);
            var row = ctx.select(setting, unit).from(DSL.table(DSL.name("pg_catalog", "pg_settings")))
                .where(DSL.field(DSL.name("name"), String.class).eq("deadlock_timeout")).fetchOne();
            if (row == null || !"ms".equals(row.value2())) {
                log.warn("event=deadlock_timeout_read_failed cause=\"unit {}\"", row == null ? "absent" : row.value2());
                return -1;
            }
            int ms = Integer.parseInt(row.value1().trim());
            return ms <= 0 ? -1 : ms + PAST_DEADLOCK_MARGIN_MS;
        } catch (RuntimeException e) {
            log.warn("event=deadlock_timeout_read_failed cause=\"{}\"", MoveEvents.value(FailureHandler.oneLine(e.toString())));
            return -1;
        }
    }

    private AutovacuumBlockers() { /* static */ }

    private static final String CHUNKS = "chunks";
    private static final String CENTROIDS = "taxonomy_centroids";
    private static final String CENTROIDS_SWAP = dev.nexus.service.vectors.LeafIndexPass.swapLabel(CENTROIDS);

    /** The partitioned table whose parent and leaves the read covers for {@code move}: the centroid tree for the centroid swap, the chunk tree otherwise. */
    static String lockTree(DataMove move) {
        return CENTROIDS_SWAP.equals(move.label()) ? CENTROIDS : CHUNKS;
    }

    /**
     * The {@link #autovacuumOnly} verdict for {@code nexus.chunks} and its leaves, read now on {@code admin} (a session with no transaction open): true when
     * every backend other than this one that holds a write-conflicting lock there is an ordinary autovacuum worker, and there is at least one. The read of
     * {@link #read} for a move that takes no ACCESS EXCLUSIVE elsewhere, for a caller that is not a data move: the per-leaf unique-index pass's route, whose
     * leaf constraint waits on the leaf's autovacuum under a bound below {@code deadlock_timeout} (nexus-hnpy4). {@code waited}: how long before now the
     * failed statement began its lock wait (its bound plus the time since the failure); a writer younger than that queued behind it and is not counted.
     * False when the read raises anything (logged).
     */
    public static boolean chunkTreeHeldByAutovacuumOnly(DSLContext admin, Duration waited) {
        try {
            Hold hold = autovacuumOnly(inProbe(admin, tx -> query(tx, CHUNKS, List.of(), waited)));
            if (hold != null) {
                log.info("event=chunk_tree_held_by_autovacuum pids=\"{}\" relations=\"{}\"", hold.pids(), hold.relations());
            }
            return hold != null;
        } catch (RuntimeException e) {
            log.warn("event=chunk_tree_autovacuum_read_failed cause=\"{}\"", MoveEvents.value(FailureHandler.oneLine(e.toString())));
            return false;
        }
    }

    /**
     * Whether {@code move}'s {@code on_complete} locks the chunk table or its leaves, so that a holder of a lock there can be the cause of its lock
     * timeout. Named by label, one by one, as {@link ChunkFamily#waitsForIndexBuilds} is: the chunks swap (SHARE ROW EXCLUSIVE on {@code nexus.chunks}
     * and its leaves, through the child keys it adds), the adoption move (the same lock on chunks) and a per-leaf validation move (SHARE UPDATE
     * EXCLUSIVE on its leaf), and the name-key drop ({@link NameKeyDropMove}) and P4.1's drop ({@link P41DropMove}), each ACCESS EXCLUSIVE on
     * {@code nexus.chunks} and its leaves (nexus-e2mid). The centroid swap (SHARE ROW EXCLUSIVE on {@code nexus.taxonomy_centroids} and its leaves,
     * through the id key it adds) is one since nexus-hnpy4: gate 2 stands on it as on the chunks swap, and its read covers the centroid tree
     * ({@link #lockTree}). So is every chunk-family move gate 2 stands on ({@link ChunkFamily#waitsForNameBuilds}, nexus-hnpy4): its lock wait is
     * capped under {@code deadlock_timeout}, so without the read and the outwait an autovacuum of a leaf would time it out until the vacuum ended.
     * A move registered later is not one until a decision says so.
     */
    static boolean lockTarget(DataMove move) {
        String label = move.label();
        return label.equals(dev.nexus.service.vectors.LeafIndexPass.swapLabel("chunks"))
            || label.equals(CENTROIDS_SWAP)
            || label.equals(dev.nexus.service.vectors.Rdr229ChunksFk.ADOPT_LABEL)
            || label.startsWith(dev.nexus.service.vectors.Rdr229ChunksFk.LEAF_LABEL_PREFIX)
            || label.equals(NameKeyDropMove.LABEL)
            || label.equals(P41DropMove.LABEL)
            || ChunkFamily.waitsForNameBuilds(move);   // nexus-hnpy4: the gate-path moves, capped under deadlock_timeout, outwait an autovacuum too
    }

    /**
     * The {@code nexus} relations, beside {@code chunks} and its leaves, on which {@code move}'s {@code on_complete} takes ACCESS EXCLUSIVE: the two
     * drop moves'. Empty for every other move, and a non-empty list is what makes the read count readers and filter clients by age. The name-key
     * drop's are the tables whose keys it drops and the table those keys reference.
     */
    static List<String> exclusiveRelations(DataMove move) {
        if (move.label().equals(NameKeyDropMove.LABEL)) {
            return Stream.concat(Stream.concat(NameKeyDropMove.NAME_KEYS.stream(), Stream.of(NameKeyDropMove.QUEUE_KEY))
                .map(NameKeyDropMove.NameKey::table), Stream.of(NameKeyDropMove.DRIVING_TABLE))
                .filter(table -> !table.equals("chunks")).distinct().toList();
        }
        return move.label().equals(P41DropMove.LABEL) ? P41_RELATIONS : List.of();
    }

    /** A lock a backend holds on a relation the read covers: {@code agedForWraparound} is the catalog's answer, see the class note. */
    record Holder(Integer pid, String backendType, String query, String relation, boolean agedForWraparound) { }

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
     * Reads who holds a conflicting lock on {@code move}'s relations now, on the pass's admin session, and returns the {@link #autovacuumOnly}
     * verdict; null when the failure is to be counted: {@code move} is not a {@link #lockTarget}, or the read raised anything (logged, and counted).
     * {@code failedAtNanos} is {@link System#nanoTime()} when the failure was raised: a client's age is taken as of then.
     */
    static Hold read(DSLContext admin, DataMove move, long failedAtNanos) {
        return read(admin, move, failedAtNanos, VerifyingFinisher.lockTimeoutMs(move));
    }

    /**
     * {@link #read(DSLContext, DataMove, long)} with the lock wait the failed statement actually had ({@code waitedMs}): an outwait past
     * {@code deadlock_timeout}, the adoption's own 200 ms, an unbounded validation's 5 s (nexus-hnpy4). A holder counts only if its transaction
     * began before that wait did, so a bound longer than the real wait would drop a holder that blocked it.
     */
    static Hold read(DSLContext admin, DataMove move, long failedAtNanos, int waitedMs) {
        return read(admin, move, ctx -> holders(ctx, move, failedAtNanos, waitedMs));
    }

    /** {@link #read(DSLContext, DataMove, long)} with the holders' read given, so a test can make it return or raise what it chooses. */
    static Hold read(DSLContext admin, DataMove move, Function<DSLContext, List<Holder>> reader) {
        if (!lockTarget(move)) {
            return null;
        }
        try {
            return autovacuumOnly(reader.apply(admin));
        } catch (RuntimeException e) {   // a DataAccessException, a timeout of the read's own bounds, anything: the failure counts and is still recorded
            log.warn("event=data_move_autovacuum_read_failed label=\"{}\" cause=\"{}\" (the failure is counted)", MoveEvents.value(move.label()),
                MoveEvents.value(FailureHandler.oneLine(e.toString())));
            return null;
        }
    }

    private static List<Holder> holders(DSLContext admin, DataMove move, long failedAtNanos, int waitedMs) {
        List<String> exclusive = exclusiveRelations(move);
        Duration bound = Duration.ofMillis(Math.max(1, waitedMs));
        return inProbe(admin, tx -> query(tx, lockTree(move), exclusive, bound.plusNanos(System.nanoTime() - failedAtNanos)));
    }

    /** {@code body} in the probe's transaction: its own, read only, under {@link #READ_STATEMENT_TIMEOUT_MS} and {@link #READ_LOCK_TIMEOUT_MS}. */
    static <T> T inProbe(DSLContext admin, Function<DSLContext, T> body) {
        return admin.transactionResult(cfg -> {
            DSLContext tx = cfg.dsl();
            tx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val("transaction_read_only"), DSL.val("on"), DSL.inline(true))).fetch();
            PgSession.setStatementAndLockBounds(tx, READ_STATEMENT_TIMEOUT_MS, READ_LOCK_TIMEOUT_MS);
            return body.apply(tx);
        });
    }

    /** {@code clientAge}: how long before now a holder's transaction must have begun to count (an autovacuum worker and a SHARE UPDATE EXCLUSIVE holder always count). */
    private static List<Holder> query(DSLContext admin, String tree, List<String> exclusive, Duration clientAge) {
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
        Condition relations = relname.eq(tree).or(relname.like(tree + "\\_%", '\\'));
        Field<String> mode = DSL.field(DSL.name("l", "mode"), String.class);
        Field<OffsetDateTime> began = DSL.field(DSL.name("a", "xact_start"), SQLDataType.TIMESTAMPWITHTIMEZONE);
        Field<OffsetDateTime> cutoff = DSL.function("clock_timestamp", SQLDataType.TIMESTAMPWITHTIMEZONE)
            .minus(DSL.val(DayToSecond.valueOf(clientAge)));
        Condition older = began.isNull().or(began.lt(cutoff));
        // a writer whose transaction began during the wait queued behind the waiting lock and was granted when it gave up: it blocked nothing, and the
        // read, made after the rollback, would otherwise see it and count the failure (nexus-hnpy4 critique). So every holder but an autovacuum worker
        // and a SHARE UPDATE EXCLUSIVE holder (session-level, see the class note) counts only when older than the wait
        Condition modes = mode.in(CONFLICTING).and(older.or(mode.eq(SHARE_UPDATE_EXCLUSIVE)).or(backendType.eq(BACKEND_TYPE)));
        if (!exclusive.isEmpty()) {
            relations = relations.or(relname.in(exclusive));
            modes = modes.or(mode.in(READERS).and(older));
        }
        admin.select(DSL.function("pg_stat_clear_snapshot", Object.class)).fetch();   // the activity view is cached per transaction
        return admin.select(pid, backendType, query, relname, aged)
            .from(l)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("l", "relation"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .leftJoin(a).on(DSL.field(DSL.name("a", "pid")).eq(DSL.field(DSL.name("l", "pid"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(thisDatabase)
            .and(relations)
            .and(DSL.field(DSL.name("l", "granted"), Boolean.class).isTrue())
            .and(modes)
            .and(pid.isDistinctFrom(DSL.function("pg_backend_pid", SQLDataType.INTEGER)))   // a prepared transaction has no pid: kept
            .orderBy(pid, relname)
            .fetch(r -> new Holder(r.value1(), r.value2(), r.value3(), r.value4(), Boolean.TRUE.equals(r.value5())));
    }
}
