// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;

/**
 * The registry reads of a collection delete (RDR-229 P3.5a row 14, nexus-p2m1x.23). {@code CatalogRepository#deleteCollectionTxn} stays the
 * delete; what it must read FOR KEY SHARE before it writes a child row lives here, so the delete grows by calls and not by logic.
 *
 * <p><b>The quarantine siblings.</b> The delete removes the origin's rows from its quarantine siblings ({@code QuarantineOrigin.deleteRowsOf}),
 * and unregisters a sibling it empties. Those are writes under collections whose registry rows the transaction never read: a verb that
 * holds a sibling's row {@code FOR UPDATE} (a restore, a rename) and a writer of the sibling that holds it {@code FOR KEY SHARE} could both
 * be mid-flight against rows the delete is about to remove. {@link #lockOriginAndSiblings} and {@link #lockInIdOrder} take the origin's row and every
 * sibling's row, the siblings {@code FOR UPDATE} (the origin {@code FOR UPDATE} on the by-id path, {@code FOR KEY SHARE} on the label path), in
 * {@code collection_id} order, before the first child-row statement of the delete. That is the order of a verb that locks a sibling and the origin in id
 * order, and the opposite of a mover and a rename's retag, which take the origin first and the sibling after: when the sibling's id is
 * BELOW the origin's, the delete holds the sibling and waits for the origin while the other holds the origin and waits for the sibling, a 40P01. That
 * window is not closed by lock order; each side retries its own transaction (the delete's {@code manifestWriteTxn}, the rename's, the movers' through
 * {@code GcCollectionReads.attemptRestore}). The reaper holds no registry row before it writes the sibling, so it cannot close the cycle: it waits behind the
 * delete for its lock bound and is counted as a {@code LOCK_TIMEOUT} skip.
 *
 * <p><b>The lock order of a delete by id</b> (B1 of the row 14 and row 16 merge). {@link #lockByIdFirst} takes, in this order: (1) the per-tenant
 * start guard, {@code pg_advisory_xact_lock_shared}, FIRST, before any registry row (a start holds it exclusive and then wants the origin's row
 * {@code FOR KEY SHARE}: a delete that held the row first and then waited for the guard would close a cycle with it, 40P01); (2) the origin's
 * row {@code FOR UPDATE} and its quarantine siblings' rows {@code FOR UPDATE} too (nexus-p2m1x.23 residual (b): two deletes whose origins share a
 * sibling queue on the sibling's row instead of both key-sharing it and meeting in its registry delete), in {@code collection_id} order (the order
 * among deletes; against a mover or a rename it is the window described above) and with no lock bound (linda:
 * the delete's lock is unbounded, a bound would be a new wire answer); (3) {@link CollectionRefusals#requireSourceById}, which only checks (404, 409
 * retired, 409 mismatch) and consumes the id the request named, a no-wait re-lock of the row (2) holds; (4) the {@code collection_busy} check.
 * On the by-id path (2) is ONE statement over the origin and the siblings, in id order. The label path key-shares its origin (one statement cannot
 * lock some rows {@code FOR UPDATE} and others {@code FOR KEY SHARE}), so it is up to three statements that keep the id order across both modes: the
 * siblings below the origin's id, the origin, the siblings above it. A delete by id never key-shares its origin and then upgrades it: two concurrent
 * deletes of one id would each hold a key share and wait on the other's upgrade (40P01). The siblings stay locked for the whole transaction, so a write
 * into a sibling (a mover, the reaper, a restore) waits for a delete of any origin that shares it. The collection's aspect task rows
 * are taken after all of it, by the purge's own {@code AspectTaskRefs.deleteNaming}: the registry row comes before the tuple rows, as in the
 * claim-fenced aspect write ({@code AspectRepository.upsertAspect}: registry key share, then the claim row), the one-row rename and the re-home,
 * so the delete cannot cycle with them. A delete by label keeps its place: the fence takes the origin and the siblings in the id order above
 * ({@link #lockForDelete}), after the purge's task-row delete (a pre-existing inversion against those verbs, absorbed by the deadlock retry).
 *
 * <p><b>The re-embed jobs.</b> A delete that arrives through the route ({@code refuseWhenBusy}) is refused with
 * {@link CatalogRepository.CollectionHeldByReembedJob} (the route answers 409 {@code collection_busy}) while a job in a lock state (planned,
 * running, paused, cutover or failed: every non-terminal state) holds the collection as its source or its target. The check runs under the
 * per-tenant start guard, taken SHARED first (a start takes it exclusive, a rename or re-home shared) and then under the origin's registry
 * row, read {@code FOR KEY SHARE}, so a job that starts while the delete runs either committed before the delete's read (the delete sees it
 * and refuses) or waits for the delete to commit and then finds the collection gone (a typed 422 from the start's own registry read); no
 * start can slip between the check and the row delete. The job's ends are matched by the locked row's id, with the label for an end that
 * stored no id ({@link ReembedJobHold#endIs}). The re-embed runner's own delete of its source at cutover is not routed here: it is the
 * job's step, not a request.
 */
final class CollectionDeleteFence {

    /** Passes of read-lock-reread: a sibling that appears while the delete waits for a lock is locked on the next pass. */
    private static final int PASSES = 3;

    private CollectionDeleteFence() {}

    /**
     * The delete by label's call: after the tuple locks and before its first child-row statement. A delete by id is not locked here: its
     * rows, its guard and its checks were taken first, by {@link #lockByIdFirst}, before the scope was resolved.
     *
     * @param scope           the delete's resolved scope; {@code onlyId} the id the route named, or null
     * @param refuseWhenBusy  true for a delete that came in through the route: refused while a re-embed job holds the collection
     * @throws CatalogRepository.CollectionHeldByReembedJob naming the job
     */
    static void lockForDelete(DSLContext ctx, String tenant, String name, CollectionPurgeScope scope, boolean keepQuarantine, Long onlyId,
                              boolean refuseWhenBusy, Gate3 gate3) {
        if (scope.matchesNothing() || onlyId != null) {
            return;
        }
        if (refuseWhenBusy) {
            takeGuardShared(ctx, tenant);
        }
        Long originId = scope.scopedById() ? scope.id() : null;
        List<CollectionRow> locked;
        if (!keepQuarantine && !QuarantineOrigin.isQuarantine(ctx, tenant, name)) {
            locked = lockOriginAndSiblings(ctx, tenant, name, originId, gate3);
        } else if (refuseWhenBusy) {
            locked = RegistryRowLocks.keyShareIfPresent(ctx, tenant, originId == null ? List.of() : List.of(originId),
                originId == null ? List.of(name) : List.of());
        } else {
            return;
        }
        if (refuseWhenBusy) {
            refuseWhileAJobHolds(ctx, tenant, name, originId, locked);
        }
    }

    /**
     * The delete by id, first: steps (1) to (4) of the lock order in the class comment. Returns the origin's row, locked {@code FOR UPDATE}
     * and checked, for the delete to scope its purge by.
     *
     * @param originId       the id the route named
     * @param name           the label the route boundary resolved {@code originId} to, which the live row must still bear
     * @param refuseWhenBusy true for a delete that came in through the route (always true by id today)
     * @throws UnknownCollectionIdException   no row of {@code originId} (404)
     * @throws CollectionRetiredIdException   the row is retired (409)
     * @throws CollectionIdMismatchException  the row bears another label than {@code name} (409)
     * @throws CatalogRepository.CollectionHeldByReembedJob naming the job
     */
    static CollectionRow lockByIdFirst(DSLContext ctx, String tenant, String name, long originId, boolean keepQuarantine,
                                       boolean refuseWhenBusy, Gate3 gate3) {
        return lockByIdFirst(ctx, tenant, name, originId, keepQuarantine, refuseWhenBusy, gate3, false);
    }

    /** {@link #lockByIdFirst} for the re-embed runner's delete of its own source ({@code allowRetired}): the superseded source row is taken, not refused. */
    static CollectionRow lockByIdFirst(DSLContext ctx, String tenant, String name, long originId, boolean keepQuarantine,
                                       boolean refuseWhenBusy, Gate3 gate3, boolean allowRetired) {
        if (refuseWhenBusy) {
            takeGuardShared(ctx, tenant);   // (1)
        }
        // the seam of a request's by-id read, just before the transaction's first one (a no-op in production), as CollectionTombstones.lockRows has it
        ExpectedCollectionIds.beforeTransactionRead();
        lockInIdOrder(ctx, tenant, name, originId, !keepQuarantine && !QuarantineOrigin.isQuarantine(ctx, tenant, name), gate3);   // (2)
        CollectionRow row = CollectionRefusals.requireSourceById(ctx, tenant, originId, name, allowRetired);   // (3): the row is held, so this waits for nothing
        if (refuseWhenBusy) {
            refuseWhileAJobHolds(ctx, tenant, name, originId, List.of(row));   // (4)
        }
        return row;
    }

    /** The per-tenant re-embed start guard, shared: a start takes it exclusive, a rename or a re-home shared. Taken before any registry row. */
    private static void takeGuardShared(DSLContext ctx, String tenant) {
        // advisory locks come before registry rows (the lock order of WriteRegistryMemo): the guard first, shared, as a rename takes it
        WriteRegistryMemo.assertNoneHeld(ctx, "the re-embed start guard");
        ctx.select(DSL.function("pg_advisory_xact_lock_shared", Object.class,
                DSL.function("hashtext", Integer.class, DSL.val(CatalogRepository.reembedGuardKey(tenant)))))
            .fetch();
    }

    /** The job in a lock state that holds the origin as its source or target, else nothing: the delete refuses on it. */
    static void refuseWhileAJobHolds(DSLContext ctx, String tenant, String name, Long originId, List<CollectionRow> locked) {
        Condition holds = DSL.falseCondition();
        boolean haveRow = false;
        for (CollectionRow row : locked) {
            if (originId != null ? row.collectionId() == originId : row.label().equals(name)) {
                haveRow = true;
                // a job holds the collection by the id its end stores (P4.0 stage B: the label columns of a job are not read; P4.1 drops them)
                holds = holds
                    .or(REEMBED_JOBS.SOURCE_COLLECTION_ID.eq(row.collectionId()))
                    .or(REEMBED_JOBS.TARGET_COLLECTION_ID.eq(row.collectionId()));
            }
        }
        if (!haveRow) {
            refuseByLabelOrCount(ctx, tenant, name);   // no registry row to take an id from: a job can name it only by a label it stored
            return;
        }
        var held = ctx.select(REEMBED_JOBS.JOB_ID, REEMBED_JOBS.STATE,
                CollectionIdReads.labelOf(REEMBED_JOBS.TENANT_ID, REEMBED_JOBS.SOURCE_COLLECTION_ID),
                CollectionIdReads.labelOf(REEMBED_JOBS.TENANT_ID, REEMBED_JOBS.TARGET_COLLECTION_ID))
            .from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(tenant))
            .and(REEMBED_JOBS.STATE.in(ReembedJobRepository.LOCK_STATES))
            .and(holds)
            .orderBy(REEMBED_JOBS.STARTED_AT, REEMBED_JOBS.JOB_ID)
            .limit(1)
            .fetchOne();
        if (held != null) {
            throw new CatalogRepository.CollectionHeldByReembedJob("cannot delete " + name + ": re-embed job " + held.value1() + " ("
                + held.value2() + ") is moving documents from " + held.value3() + " to " + held.value4()
                + ". Abort or finish the job first.", held.value1());
        }
    }

    /** Deletes the guard could not match by a label or an id: counted, never silent (see {@link #refuseByLabelOrCount}). */
    private static final java.util.concurrent.atomic.AtomicLong UNMATCHABLE = new java.util.concurrent.atomic.AtomicLong();

    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(CollectionDeleteFence.class);

    /** How many deletes of a label with no registry row went through with no way to match a job against them (P4.1 dropped the job's label columns). */
    static long unmatchableLabelGuards() {
        return UNMATCHABLE.get();
    }

    private static final org.jooq.Field<String> JOB_SOURCE_LABEL = DSL.field(DSL.name("reembed_jobs", "source_collection"), String.class);
    private static final org.jooq.Field<String> JOB_TARGET_LABEL = DSL.field(DSL.name("reembed_jobs", "target_collection"), String.class);

    /**
     * A delete of a label that has no registry row: no id to match a job's ends by. While the job table still has its label columns (P4.1 step 5
     * drops them) a job that stored the label as an end holds it, as it always did, and the delete is refused. Once they are gone the label arm is not
     * rendered (it would fail 42703): a job in a lock state with an end that stored no id could be the one, so the delete is refused on it; with none,
     * no job can name a label that no row bears, and the skip is counted ({@link #unmatchableLabelGuards}) and logged, never silent.
     * The label columns are named untyped, so nothing here refers to a column the drop removes.
     */
    private static void refuseByLabelOrCount(DSLContext ctx, String tenant, String name) {
        boolean labelColumns = dev.nexus.service.datamove.CompletionCheck.columnExists(ctx, "reembed_jobs", "source_collection")
            && dev.nexus.service.datamove.CompletionCheck.columnExists(ctx, "reembed_jobs", "target_collection");
        var base = ctx.select(REEMBED_JOBS.JOB_ID, REEMBED_JOBS.STATE).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(tenant)).and(REEMBED_JOBS.STATE.in(ReembedJobRepository.LOCK_STATES));
        if (labelColumns) {
            var held = ctx.select(REEMBED_JOBS.JOB_ID, REEMBED_JOBS.STATE, JOB_SOURCE_LABEL, JOB_TARGET_LABEL).from(REEMBED_JOBS)
                .where(REEMBED_JOBS.TENANT_ID.eq(tenant)).and(REEMBED_JOBS.STATE.in(ReembedJobRepository.LOCK_STATES))
                .and(JOB_SOURCE_LABEL.eq(name).or(JOB_TARGET_LABEL.eq(name)))
                .orderBy(REEMBED_JOBS.STARTED_AT, REEMBED_JOBS.JOB_ID).limit(1).fetchOne();
            if (held != null) {
                throw new CatalogRepository.CollectionHeldByReembedJob("cannot delete " + name + ": re-embed job " + held.value1() + " ("
                    + held.value2() + ") is moving documents from " + held.value3() + " to " + held.value4()
                    + ". Abort or finish the job first.", held.value1());
            }
            return;
        }
        var unstamped = base.and(REEMBED_JOBS.SOURCE_COLLECTION_ID.isNull().or(REEMBED_JOBS.TARGET_COLLECTION_ID.isNull()))
            .orderBy(REEMBED_JOBS.STARTED_AT, REEMBED_JOBS.JOB_ID).limit(1).fetchOne();
        if (unstamped != null) {
            throw new CatalogRepository.CollectionHeldByReembedJob("cannot delete " + name + ": re-embed job " + unstamped.value1() + " ("
                + unstamped.value2() + ") has an end that stored no collection id, so it cannot be told apart from this label. "
                + "Abort or finish the job first.", unstamped.value1());
        }
        long n = UNMATCHABLE.incrementAndGet();
        log.warn("event=reembed_delete_guard_unmatchable tenant={} collection={} count={} reason=\"no registry row for the label and the job table has no label column\"",
            tenant, name, n);
    }

    /**
     * The origin's row and the rows of the quarantine collections that hold rows of it, all {@code FOR UPDATE} in one statement, in
     * {@code collection_id} order across both modes: the siblings whose id is below the origin's, the origin, the siblings above it. The
     * siblings are found by name and locked by the id they bear now (so a sibling a verb renames while the delete waits is still the row
     * locked); the set is read again after the origin is locked, always, and a sibling that is new is locked on the next pass, up to
     * {@link #PASSES} (a sibling that keeps appearing past that is left to the delete's own row delete, which waits on it as before). A sibling
     * found on a later pass is locked after the origin, out of id order, so it can cycle with a verb that holds it and wants the origin: a 40P01
     * the deadlock retry absorbs. No lock bound is set.
     */
    private static void lockInIdOrder(DSLContext ctx, String tenant, String origin, long originId, boolean withSiblings, Gate3 gate3) {
        Set<Long> handled = new HashSet<>();
        handled.add(originId);
        boolean first = true;
        for (int pass = 0; pass < PASSES; pass++) {
            List<Long> todo = new ArrayList<>();
            List<String> names = withSiblings ? QuarantineOrigin.siblingsHolding(ctx, tenant, origin, gate3) : List.of();
            if (!names.isEmpty()) {
                for (Long id : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                        .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.in(names))
                        .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch(CATALOG_COLLECTIONS.COLLECTION_ID)) {
                    if (handled.add(id)) todo.add(id);
                }
            }
            if (!first && todo.isEmpty()) {
                return;
            }
            if (first) {
                // nexus-p2m1x.23 residual (b): the origin and every sibling it will remove rows from are taken FOR UPDATE in ONE statement, in
                // collection_id order, so two deletes whose origins share a sibling serialise on the sibling's row (below both origins' ids or
                // above) holding nothing the other wants; both key-sharing it met again in the sibling's registry delete (40P01, absorbed by
                // the retry, now not reached). An origin with no row locks nothing (there is no row to take); requireSourceById answers 404 after it.
                List<Long> all = new ArrayList<>(todo);
                all.add(originId);
                RegistryRowLocks.forUpdateIfPresent(ctx, tenant, all);
            } else {
                RegistryRowLocks.forUpdateIfPresent(ctx, tenant, todo);
            }
            first = false;
            // the set is read once more after the origin is locked, whatever the first read found: a sibling that appeared while the delete waited
            // for the origin's row is locked by the next pass. That one is taken after the origin's FOR UPDATE and so out of id order (below the
            // origin's id too): a verb holding it FOR UPDATE and wanting the origin would cycle with the delete, a 40P01 the deadlock retry absorbs
        }
    }

    /**
     * Locks, in id order, the registry row of the collection being deleted ({@code FOR KEY SHARE}) and the rows of the quarantine collections
     * that hold rows of it ({@code FOR UPDATE}, nexus-p2m1x.23 residual (b)) (the siblings {@code deleteRowsOf} will reach). The siblings are found by name and locked by the id they bear
     * now, so a sibling that a verb renames while the delete waits is still the row locked; the sibling set is read again after the lock
     * and any that is new is locked on the next pass, up to {@link #PASSES} (a sibling that keeps appearing past that is left to the
     * delete's own row delete, which waits on it as before).
     *
     * @param originId the id of the row the delete was scoped to, or {@code null} for a delete by label (the origin's rows by that label are locked)
     * @return the rows locked (the origin's, and the siblings')
     */
    static List<CollectionRow> lockOriginAndSiblings(DSLContext ctx, String tenant, String origin, Long originId, Gate3 gate3) {
        Set<String> handled = new HashSet<>();
        List<CollectionRow> locked = new ArrayList<>();
        boolean first = true;
        for (int pass = 0; pass < PASSES; pass++) {
            List<String> siblings = QuarantineOrigin.siblingsHolding(ctx, tenant, origin, gate3);
            List<String> todo = new ArrayList<>();
            for (String sibling : siblings) {
                if (!handled.contains(sibling)) todo.add(sibling);
            }
            if (!first && todo.isEmpty()) {
                return locked;
            }
            List<Long> ids = new ArrayList<>(todo.isEmpty() ? List.of() : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.in(todo))
                .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch(CATALOG_COLLECTIONS.COLLECTION_ID));
            if (first) {
                // the origin's position in the id order: the id the scope named, else the live row the label names now (an unlocked read; the row
                // is then locked by label below, so a label that moved while this ran is still the row held)
                Long position = originId != null ? originId : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(origin))
                    .and(RegistryLive.ofRegistry())
                    .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
                // nexus-p2m1x.23 residual (b): a sibling is taken FOR UPDATE, the origin FOR KEY SHARE, in collection_id order across both modes (the
                // delete by id's order, lockInIdOrder): the siblings below the origin's id, the origin, the siblings above it
                locked.addAll(RegistryRowLocks.forUpdateIfPresent(ctx, tenant, ids.stream().filter(id -> position != null && id < position).toList()));
                locked.addAll(RegistryRowLocks.keyShareIfPresent(ctx, tenant, originId == null ? List.of() : List.of(originId),
                    originId == null ? List.of(origin) : List.of()));
                locked.addAll(RegistryRowLocks.forUpdateIfPresent(ctx, tenant, ids.stream().filter(id -> position == null || id > position).toList()));
            } else {
                locked.addAll(RegistryRowLocks.forUpdateIfPresent(ctx, tenant, ids));
            }
            handled.addAll(todo);
            first = false;
            // read once more after the first lock, whatever the first read found (as lockInIdOrder): a late sibling is locked by the next pass
        }
        return locked;
    }
}
