// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;

import java.time.OffsetDateTime;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * RDR-229 P3.1 stage 2b (nexus-p2m1x.17), residual R7: the writers that retire a registry row, and the delete that
 * can leave one pointing at nothing. {@code superseded_by_id = collection_id} means "retired, successor gone"; only
 * two writers create it, the stamp move and {@link #deleteRegistryRows}.
 *
 * <p>Moved out of {@code CatalogRepository} (over its size cap) as the area this bead rewrites: the repository's
 * {@code supersedeCollection} is a delegate of {@link #supersede}.
 */
public final class CollectionTombstones {

    private CollectionTombstones() {}

    /**
     * The registry row lock bound, in milliseconds as the GUC text (linda's Q3): a verb that cannot lock its rows in this time answers
     * {@link RenameBusyException} (503 {@code rename_busy}) and changes nothing. A new {@code FOR KEY SHARE} locker joins a row while
     * a {@code FOR UPDATE} waits for the earlier holder (pinned by
     * {@code RetiringVerbsLiveAtCommitTest#aWriterArrivingWhileTheVerbIsQueuedBehindAHolderJoinsIt_andTheVerbWaitsForBoth}), so the
     * verb waits for every holder, the late ones included, and steady overlapping writers could keep the row from it. A single writer
     * held past the bound ends the wait the same way ({@code aVerbWhoseRowIsHeldPastItsBoundAnswersRenameBusy_andChangesNothing}).
     * Either way the bound turns the wait into an answer. A writer has no timeout on the registry row (only its route's statement bound, where
     * it has one); the gc routes' Java take of the sweep gate carries the function's own 2 s bound, and a write that follows a rename gives up
     * after a bounded number of follows ({@link RenameFollow}).
     */
    /** The production bound of {@link #lockRows}, as the GUC text (milliseconds). */
    public static final String ROW_LOCK_TIMEOUT_MS = "10000";

    private static volatile String rowLockTimeoutMs = ROW_LOCK_TIMEOUT_MS;

    /** Test hook: a shorter bound, so a starvation test answers in a second; pass {@code null} to restore the default. */
    public static void setRowLockTimeoutMsForTests(String ms) {
        rowLockTimeoutMs = ms == null ? ROW_LOCK_TIMEOUT_MS : ms;
    }

    /**
     * Step 3 of the canonical lock order ({@link RenameGuard#runRename}): the registry rows of {@code names} that exist,
     * {@code SELECT ... FOR UPDATE} in {@code collection_id} order, taken by a verb that retires or revives a row (the catalog rename
     * and the supersede; the delete is not one, linda's Q2) before any chunk, manifest or child-row work. The order itself, and why it
     * cannot close a cycle, is written once in {@code runRename}'s javadoc. The wait is bounded ({@link #rowLockTimeoutMs}, set local to
     * this statement and restored after it): on a timeout nothing has been written, the transaction rolls back, and
     * {@link RenameBusyException} says so. A wait over {@link RegistryLockWait#SLOW_MS} is logged with its time.
     */
    static void lockRows(DSLContext ctx, String tenant, String... names) {
        lockRowsWhere(ctx, tenant, CATALOG_COLLECTIONS.NAME.in(names), String.join(",", names));
    }

    /**
     * {@link #lockRows(DSLContext, String, String...)} with the row of {@code sourceId} in the set (RDR-229 P3.5a, row 16): a verb that
     * was asked about a collection by {@code collection_id} takes that row in the same ordered, bounded statement as the others, so the
     * lock order and the {@link RenameBusyException} bound are the label form's. The row of the id need not bear any of {@code names}
     * (it may have been freed and re-registered since the route boundary read it): the caller then reads it
     * ({@link CollectionRefusals#requireSourceById}, a plain second {@code FOR UPDATE} on a row it holds) and refuses.
     */
    static void lockRows(DSLContext ctx, String tenant, long sourceId, String... names) {
        lockRows(ctx, tenant, List.of(sourceId), names);
    }

    /**
     * {@link #lockRows(DSLContext, String, long, String...)} for several named ids: the rows of {@code ids} and of {@code names}, in
     * the one ordered statement. A supersede that names its successor by id takes the successor's row here, beside the source's, so the
     * successor is locked by the id the request named and never through whichever row holds its label now.
     */
    static void lockRows(DSLContext ctx, String tenant, List<Long> ids, String... names) {
        // the seam of a request's by-id read, just before the transaction's first one (a no-op in production): the verb's by-id read is
        // this statement and the requireSourceById after it
        ExpectedCollectionIds.beforeTransactionRead();
        lockRowsWhere(ctx, tenant, CATALOG_COLLECTIONS.COLLECTION_ID.in(ids).or(CATALOG_COLLECTIONS.NAME.in(names)),
            ids.stream().map(i -> "#" + i).collect(java.util.stream.Collectors.joining(","))
                + (names.length == 0 ? "" : "," + String.join(",", names)));
    }

    /**
     * {@link #lockRows} for the one-row rename (RDR-229 P3.7), which touches more than the rows of its two labels: the same statement, bound, log line and
     * {@link RenameBusyException} on a timeout, over the rows named {@code oldName} or {@code newName}, every tombstone whose {@code superseded_by} names either
     * label (the rename repoints them) and every row whose {@code superseded_by_id} is the id of a row named {@code newName} (repointed after that row's delete),
     * whatever id the tombstone carries: a self-pointing or unstamped one is updated too. All of them are taken in the one statement in {@code collection_id}
     * order, so none is locked later out of order (linda's census, items 3 and pass 2).
     *
     * <p>{@code sourceId}, when the request named the source by id, adds the row of that id to the same statement (an OR in the predicate, no second lock
     * statement), so the row the request meant is taken in {@code collection_id} order with the rest even when its label is no longer {@code oldName};
     * null for a request by label.
     */
    static void lockRowsOfOneRowRename(DSLContext ctx, String tenant, String oldName, String newName, Long sourceId) {
        var target = CATALOG_COLLECTIONS.as("target");
        var named = ctx.select(CATALOG_COLLECTIONS.as("named").COLLECTION_ID).from(CATALOG_COLLECTIONS.as("named"))
            .where(CATALOG_COLLECTIONS.as("named").TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.as("named").NAME.in(oldName, newName)));
        // the tombstones that name either label: by the text before the latch, by the id of the rows of those labels from it (P4.1 drops superseded_by, and
        // this runs only past the latch, so the database says which form it can run: RegistryLive)
        // the repoint UPDATEs below the lock (CollectionOneRowRename) select by the TEXT while the column is writable (RegistryLive.writeIdOnly false), so the
        // text arm stays in the lock set until the column is gone, whatever the read form: a tombstone naming the new label by text, under its own or a
        // foreign id, is locked here in id order and not at that UPDATE
        org.jooq.Condition rows = CATALOG_COLLECTIONS.NAME.in(oldName, newName)
            .or(RegistryLive.readIdOnly(ctx) ? CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.in(named) : DSL.falseCondition())
            .or(RegistryLive.writeIdOnly(ctx) ? DSL.falseCondition() : CATALOG_COLLECTIONS.SUPERSEDED_BY.in(oldName, newName))
            .or(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.in(ctx.select(target.COLLECTION_ID).from(target)
                .where(target.TENANT_ID.eq(tenant).and(target.NAME.eq(newName)))));
        if (sourceId != null) {
            rows = rows.or(CATALOG_COLLECTIONS.COLLECTION_ID.eq(sourceId));
        }
        lockRowsWhere(ctx, tenant, rows, (sourceId == null ? "" : "#" + sourceId + ",") + oldName + "," + newName);
    }

    private static void lockRowsWhere(DSLContext ctx, String tenant, org.jooq.Condition which, String described) {
        WriteRegistryMemo.exempt(ctx, "a verb that locks the registry rows FOR UPDATE");
        String previous = ctx.select(DSL.function("current_setting", String.class, DSL.val("lock_timeout"))).fetchOne(0, String.class);
        ctx.select(DSL.function("set_config", String.class, DSL.val("lock_timeout"), DSL.val(rowLockTimeoutMs), DSL.val(true))).fetch();
        long started = System.nanoTime();
        try {
            ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(which)
                .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID)
                .forUpdate().fetch();
        } catch (DataAccessException e) {
            if ("55P03".equals(e.sqlState())) {
                RegistryLockWait.logIfSlow("verb", tenant, described, (System.nanoTime() - started) / 1_000_000, "timed_out");
                throw new RenameBusyException(rowLockTimeoutMs + " ms");
            }
            throw e;
        }
        RegistryLockWait.logIfSlow("verb", tenant, described, (System.nanoTime() - started) / 1_000_000, "locked");
        ctx.select(DSL.function("set_config", String.class, DSL.val("lock_timeout"), DSL.val(previous), DSL.val(true))).fetch();
    }

    /**
     * Supersede {@code name} by {@code supersededBy}: the CAS UPDATE of {@code CatalogRepository.supersedeCollection}
     * with the successor's id set in the same statement.
     *
     * <p>The target must be registered, and the refusal is typed ({@link UnregisteredCollectionException}) rather
     * than the 23514 a NULL subselect would give, and not the "already superseded" that
     * {@code ReembedRunner} reads from a zero row count. The check reads the target in this transaction; the id the
     * statement writes is its own subselect, so name and id come from one registry row.
     *
     * @return the number of rows updated (0 means no {@code (tenant, name)} row, or a different target already set)
     */
    static int supersede(DSLContext ctx, String tenant, String name, String supersededBy, Field<OffsetDateTime> stampedAt,
                         Gate3 gate3) {
        return supersede(ctx, tenant, name, null, supersededBy, stampedAt, gate3);
    }

    /**
     * {@link #supersede(DSLContext, String, String, String, Field, Gate3)} for a request that named the source by {@code collection_id}
     * ({@code requestedSourceId}, null for a request by label): the source row of that id is locked in the same ordered statement as the
     * others and read by id, and a row that is gone, retired, or no longer bears {@code name} is refused
     * ({@link CollectionRefusals#requireSourceById}) before anything is written.
     */
    static int supersede(DSLContext ctx, String tenant, String name, Long requestedSourceId, String supersededBy,
                         Field<OffsetDateTime> stampedAt, Gate3 gate3) {
        return supersede(ctx, tenant, name, requestedSourceId, supersededBy, null, stampedAt, gate3);
    }

    /**
     * What {@link #supersede(DSLContext, String, String, Long, String, Long, Field, Gate3)} answers for a source named by id that was
     * already retired to the requested successor: nothing was written, so the caller answers today's {@code updated:1} and does none of
     * the work a real supersede follows with (the successor's owner re-derive).
     */
    static final int ALREADY_SUPERSEDED = -1;

    /**
     * {@link #supersede(DSLContext, String, String, Long, String, Field, Gate3)} for a request that also named the SUCCESSOR by
     * {@code collection_id} ({@code requestedSuccessorId}, null when it was named by label): the successor's row is locked in the same
     * ordered statement as the source's and read by that id, and an id that is gone (404 {@code unknown_collection_id}), retired (409
     * {@code collection_superseded}) or no longer bears {@code supersededBy} (409 {@code collection_id_mismatch}) is refused before
     * anything is written, so the tombstone points at the row of the id the request named and never at a later holder of its label.
     * A successor named by label is locked and read by that label, in this transaction.
     */
    static int supersede(DSLContext ctx, String tenant, String name, Long requestedSourceId, String supersededBy,
                         Long requestedSuccessorId, Field<OffsetDateTime> stampedAt, Gate3 gate3) {
        // The canonical lock order (RenameGuard#runRename), steps 1 and 3: this verb takes no sweep gate. The successor's row too, so a
        // delete of the successor between the target check and the UPDATE cannot leave the CHECK a successor that is gone (23514).
        RenameLatchLock.shared(ctx);
        if (requestedSourceId == null && requestedSuccessorId == null) {
            lockRows(ctx, tenant, name, supersededBy);
        } else {
            List<Long> ids = new java.util.ArrayList<>(2);
            if (requestedSourceId != null) ids.add(requestedSourceId);
            if (requestedSuccessorId != null) ids.add(requestedSuccessorId);
            // a successor named by id is locked by that id; the label's holder is not locked for it
            lockRows(ctx, tenant, ids, requestedSuccessorId != null ? new String[] {name} : new String[] {name, supersededBy});
        }
        if (requestedSourceId != null) {
            try {
                CollectionRefusals.requireSourceById(ctx, tenant, requestedSourceId, name);
            } catch (CollectionRetiredIdException retired) {
                // the idempotent retry, decided here under the row lock and by id (tamsin, row 16): a source already retired to the
                // very successor the request names changes nothing and answers today's 200; any other retired source stays the 409
                if (!alreadySupersededTo(ctx, tenant, requestedSourceId, name, supersededBy, requestedSuccessorId)) {
                    throw retired;
                }
                if (requestedSuccessorId != null) {
                    ExpectedCollectionIds.consumed(ctx, supersededBy);   // the successor's id counts as read: its row is locked above
                }
                return ALREADY_SUPERSEDED;
            }
        }
        Field<Long> successor;
        if (requestedSuccessorId != null) {
            CollectionRefusals.requireSourceById(ctx, tenant, requestedSuccessorId, supersededBy);
            successor = DSL.val(requestedSuccessorId);
        } else {
            CollectionIds.require(ctx, tenant, supersededBy);
            successor = CollectionIds.idOf(tenant, supersededBy);
        }
        return casSupersede(ctx, tenant, name, requestedSourceId, supersededBy, successor, stampedAt);
    }

    /**
     * Supersede {@code fromName} by {@code toName} with the successor's id given: {@code superseded_by = toName} and
     * {@code superseded_by_id = toId} in the one CAS statement of {@link #supersede(DSLContext, String, String, String, Field)},
     * the same load-bearing WHERE conjunct, and no registry lookup of the target.
     *
     * <p>For a rename, which draws the new row's id first, retires the source with it, and only then inserts the new row
     * (the source holds the live tuple the new row takes, and P3.1's CHECK ties {@code superseded_by_id} to
     * {@code superseded_by}, so the source cannot be retired by name alone). At the retire the successor has no registry
     * row for the other overload's subselect to read, and that overload refuses an unregistered target.
     *
     * <p><b>The caller vouches</b> that {@code toId} comes from the column's own sequence ({@code CollectionMint.drawId}) or is
     * the id of {@code toName}'s own row, and that the row {@code toName} with that id is inserted (or already exists) in
     * this transaction. Nothing here checks either, so a caller that cannot say so uses the other overload.
     *
     * @return the number of rows updated (0 means no {@code (tenant, fromName)} row, or a different target already set)
     */
    static int supersede(DSLContext ctx, String tenant, String fromName, String toName, long toId, Gate3 gate3) {
        return supersede(ctx, tenant, fromName, null, toName, toId, gate3);
    }

    /**
     * {@link #supersede(DSLContext, String, String, String, long, Gate3)} for a rename that named its source by {@code collection_id}
     * ({@code requestedSourceId}, null for a rename by label): the retire is scoped to that row. A label can carry two registry rows
     * (the {@code (tenant, name, embedding_model)} key allows it until P4.1), and a by-id verb that passed
     * {@link CollectionRefusals#requireSourceById} must not retire the other one.
     */
    static int supersede(DSLContext ctx, String tenant, String fromName, Long requestedSourceId, String toName, long toId, Gate3 gate3) {
        return casSupersede(ctx, tenant, fromName, requestedSourceId, toName, DSL.val(toId), DSL.currentOffsetDateTime());
    }

    /**
     * True when the retired row {@code sourceId}, locked by the caller and bearing {@code name}, is already superseded to the successor
     * the request names: by id ({@code requestedSuccessorId}) when it named one, else by the label {@code supersededBy}.
     */
    private static boolean alreadySupersededTo(DSLContext ctx, String tenant, long sourceId, String name, String supersededBy,
                                               Long requestedSuccessorId) {
        // the successor's current label is derived from superseded_by_id (CollectionIdReads#successor), so a retry by label compares the label
        // the id names now, never a stored text
        var r = ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
            .from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(sourceId))
            .fetchOne();
        if (r == null || !name.equals(r.get(CATALOG_COLLECTIONS.NAME))) {
            return false;
        }
        // RDR-229 P4.1 A5: the successor is an id on both sides. The label's text can name another row than the one the source was retired to (the
        // successor retired and a new holder of its label), and a current-label compare read that as the same successor
        Long wanted = requestedSuccessorId != null ? requestedSuccessorId
            : ctx.select(CollectionIds.idOf(tenant, supersededBy)).fetchOne(0, Long.class);
        return wanted != null && wanted.equals(r.get(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    private static int casSupersede(DSLContext ctx, String tenant, String name, Long sourceId, String supersededBy,
                                    Field<Long> successorId, Field<OffsetDateTime> stampedAt) {
        // RDR-229 P3.5c: the row is the caller's label (the registry name stays); "live" and "already this target" read the id. The name
        // arm of a write (the SET) is the dual write's, not a read (P4.0 stage B: the reads are id-only, so the gate is not consulted).
        Condition live = RegistryLive.ofRegistry();
        // "already this" by the successor's id, never by a label text that a later holder may bear
        Condition alreadyThis = CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(successorId);
        if (sourceId == null) {
            // RDR-229 P4.1 A5: a request by label means the label's live holder. A tombstone already at this target answers a retry only when no
            // live row holds the label; with one, matching both would update two rows and the row count would stop meaning one.
            // only the newest tombstone answers it, so the count stays one when several tombstones of the label are at the target
            var other = CATALOG_COLLECTIONS.as("holder");
            alreadyThis = alreadyThis.and(DSL.notExists(DSL.selectOne().from(other)
                .where(other.TENANT_ID.eq(tenant)).and(other.NAME.eq(name))
                .and(RegistryLive.of(other).or(other.COLLECTION_ID.gt(CATALOG_COLLECTIONS.COLLECTION_ID)))));
        }
        // RDR-229 P4.1 A3b: once the column is gone (RegistryLive.writeIdOnly) the retire writes the successor's id and no label text
        boolean idOnly = RegistryLive.writeIdOnly(ctx);
        WriteRegistryMemo.forget(ctx);   // P3.5a: the transaction retires the row itself
        var retire = ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successorId);
        if (!idOnly) {
            retire = retire.set(CATALOG_COLLECTIONS.SUPERSEDED_BY, supersededBy);
        }
        return retire
            // nexus-0svvu (a): stamp only on the transition OUT OF '' (a genuine first supersede); a row that
            // already carries THIS target keeps whatever instant it already has.
            .set(CATALOG_COLLECTIONS.SUPERSEDED_AT,
                DSL.when(live, stampedAt)
                   .otherwise(CATALOG_COLLECTIONS.SUPERSEDED_AT))
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                .and(CATALOG_COLLECTIONS.NAME.eq(name))
                // a request by id retires the row of that id and no other row that bears the label (row 16, code 5); a request by label
                // takes the label's live holder (and answers a retry only where no live row holds it and as the newest tombstone: alreadyThis above), as a tombstone may share the label from step 5
                .and(sourceId == null ? DSL.trueCondition() : CATALOG_COLLECTIONS.COLLECTION_ID.eq(sourceId))
                // nexus-cecqy / nexus-0svvu / nexus-2sovp: LOAD-BEARING, do not weaken or remove this conjunct.
                // It is the one source of the DIFFERENT-target refusal: the loser of a concurrent supersede to
                // another target matches zero rows, and renameCollectionTxn's emptiness/identity asymmetry
                // (nexus-2sovp) depends on this CAS staying exactly this strict.
                .and(live.or(alreadyThis)))
            .execute();
    }

    /**
     * A row {@code name} just inserted with {@code superseded_by} left empty becomes the tombstone of
     * {@code supersededBy}: the name, and the successor's registry id, or its own {@code collection_id} when the
     * successor has no row (a backup or an ETL import can name one that never existed, R7). Two statements (insert
     * live, then this) because the successor may be inserted in the same batch, after this row, and a statement
     * cannot see its own sibling rows.
     */
    static void stampTombstone(DSLContext ctx, String tenant, String name, String supersededBy) {
        if (supersededBy == null || supersededBy.isEmpty()) return;
        WriteRegistryMemo.forget(ctx);
        var s = CATALOG_COLLECTIONS.as("succ");
        Field<Long> successor = DSL.field(DSL.select(s.COLLECTION_ID).from(s)
            .where(s.TENANT_ID.eq(tenant)).and(s.NAME.eq(supersededBy))
            .orderBy(CollectionIdReads.liveFirst(s)).limit(1));
        var stamp = ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, DSL.coalesce(successor, CATALOG_COLLECTIONS.COLLECTION_ID));
        if (!RegistryIdOnly.now(ctx)) {   // RDR-229 P4.1 A3b: id-only once the registry is, with no label text to write
            stamp = stamp.set(CATALOG_COLLECTIONS.SUPERSEDED_BY, supersededBy);
        }
        stamp
            // the row just written (live); a tombstone that shares the label is not this one
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(name)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull())
            .execute();
    }

    /** How many calls of {@link #repointTombstonesNaming} returned at its id-only guard: a test seam, so a test can tell that a caller reached it (the guard issues no statement). */
    private static final java.util.concurrent.atomic.LongAdder ID_ONLY_NO_OPS = new java.util.concurrent.atomic.LongAdder();

    /** The count of {@link #repointTombstonesNaming} calls that found the registry id-only and wrote nothing. Test seam. */
    static long idOnlyNoOps() {
        return ID_ONLY_NO_OPS.sum();
    }

    /**
     * {@link #stampTombstone} for the row of {@code id} (RDR-229 P4.1 step 5, restore-ids, A5): once a label can be shared the row just written cannot be found by its name, so the
     * collection import stamps the tombstone by the id the INSERT returned. Id-only registry only. The successor is the live row of {@code supersededBy}, else its newest
     * tombstone other than this row, else this row's own id ("retired, no successor"); the import calls it again after the whole batch is in, so a successor that was
     * inserted later (a live row of a label whose tombstone went in first) is the one found.
     */
    static void stampTombstoneById(DSLContext ctx, String tenant, long id, String supersededBy) {
        if (supersededBy == null || supersededBy.isEmpty()) return;
        lockRows(ctx, tenant, List.of(id));   // the row's own FOR UPDATE first, in the ordered bounded statement every registry verb uses (the import holds it already from its INSERT)
        WriteRegistryMemo.forget(ctx);
        var s = CATALOG_COLLECTIONS.as("succ");
        Field<Long> successor = DSL.field(DSL.select(s.COLLECTION_ID).from(s)
            .where(s.TENANT_ID.eq(tenant)).and(s.NAME.eq(supersededBy)).and(s.COLLECTION_ID.ne(id))
            .orderBy(CollectionIdReads.liveFirst(s)).limit(1));
        ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, DSL.coalesce(successor, DSL.val(id)))
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))
            .execute();
    }

    /**
     * A registration of {@code names} in {@code tenant}: a tombstone whose {@code superseded_by} names one of them and whose id is NULL
     * (before the stamp, while the CHECK is NOT VALID) or dangling (its own id, "retired, no successor", included) takes that row's id. One whose id
     * still names a live collection already has a true successor; a label that passes to a new collection never steals the tombstones of the one
     * it left (linda 2026-11-23), so {@code invariantViolations} counts it. Stays name-keyed, not {@link #repointTombstones} (nexus-ba2xx, until
     * P4.1 drops {@code superseded_by}): the callers (CollectionRename:108, CollectionOneRowRename:177, CatalogRepository:10269, :14020, :14109)
     * can obtain the target id, but there is no one FROM id: NULL cannot be matched, a self id differs per tombstone, and a by-id call from it also
     * drags every tombstone that names that tombstone (pinned:
     * Rdr229P35cSharedLabelAndHistoryTest#aSelfPointingTombstoneIsRepointedByLabelAloneAndByIdWouldDragItsChainAlong).
     *
     * @return the number of tombstones re-pointed
     */
    static int repointTombstonesNaming(DSLContext ctx, String tenant, java.util.Collection<String> names) {
        if (names.isEmpty()) return 0;
        // once P4.1 has dropped superseded_by a tombstone names its successor by id alone and carries no label text to repoint
        if (RegistryLive.writeIdOnly(ctx)) {
            ID_ONLY_NO_OPS.increment();
            return 0;
        }
        WriteRegistryMemo.forget(ctx);
        var s = CATALOG_COLLECTIONS.as("reg");
        Field<Long> registered = DSL.field(DSL.select(s.COLLECTION_ID).from(s)
            .where(s.TENANT_ID.eq(CATALOG_COLLECTIONS.TENANT_ID)).and(s.NAME.eq(CATALOG_COLLECTIONS.SUPERSEDED_BY))
            .orderBy(CollectionIdReads.liveFirst(s)).limit(1));  // live first, else the newest tombstone
        var held = CATALOG_COLLECTIONS.as("heldsucc");
        return ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, registered)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY.in(names))
            .and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isDistinctFrom(registered))
            .and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull().or(DSL.notExists(DSL.selectOne().from(held)
                .where(held.TENANT_ID.eq(tenant)).and(held.COLLECTION_ID.eq(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID))
                .and(RegistryLive.of(held)))))
            .execute();
    }

    /**
     * Re-points every tombstone of {@code tenant} that names {@code fromId} onto {@code toId}: {@code superseded_by_id} becomes
     * {@code toId} and {@code superseded_by} the registry's label of {@code toId}, in one statement that touches no other column or
     * row. No production caller; kept for P4.1 to decide (the registration callers have no one FROM id, see {@link #repointTombstonesNaming}). The column has no foreign
     * key, only the CHECK {@code (superseded_by = '') = (superseded_by_id IS NULL)}, which the statement keeps true, so the registry
     * row of {@code fromId} can be deleted before or after the call in one transaction.
     *
     * @return the number of tombstones re-pointed
     */
    static int repointTombstones(DSLContext ctx, String tenant, long fromId, long toId) {
        // the successor's row first, FOR KEY SHARE (the writer's registry check: a retired or unknown target is refused), so the label
        // written is the row's current one and the row cannot be retired under the statement
        String label = CollectionRegistry.requireIdForWrite(ctx, tenant, toId).label();
        WriteRegistryMemo.forget(ctx);   // the statement below writes registry rows
        // the tombstones' rows FOR UPDATE, in collection_id order (a retiring verb's order, CollectionTombstones.lockRows), before the update
        // (folio review F4: the update used to take them in whatever order it met them)
        ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(fromId))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).forUpdate().fetch();
        var repoint = ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, toId);
        if (!RegistryIdOnly.now(ctx)) {   // RDR-229 P4.1 A3b: id-only once the registry is, with no label text to write
            repoint = repoint.set(CATALOG_COLLECTIONS.SUPERSEDED_BY, label);
        }
        return repoint
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(fromId))
            .execute();
    }

    /**
     * The parity check of the superseded_by invariant, for one tenant: the number of {@code catalog_collections} rows
     * that break it. The invariant: a live row has no {@code superseded_by_id}; a tombstone's {@code superseded_by_id}
     * is the id of the row its {@code superseded_by} names whenever such a row exists in the tenant, and its own
     * {@code collection_id} (retired, no successor) only when none does. Run in the tenant's scope. Tests use it (no main code
     * calls it); zero is the answer a stamped tenant gives.
     */
    public static int invariantViolations(DSLContext ctx, String tenant) {
        var s = CATALOG_COLLECTIONS.as("inv");
        Field<Long> successor = DSL.field(DSL.select(s.COLLECTION_ID).from(s)
            .where(s.TENANT_ID.eq(CATALOG_COLLECTIONS.TENANT_ID)).and(s.NAME.eq(CATALOG_COLLECTIONS.SUPERSEDED_BY))
            .orderBy(CollectionIdReads.liveFirst(s)).limit(1));
        return ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(
            CATALOG_COLLECTIONS.SUPERSEDED_BY.eq("").and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull())
            .or(CATALOG_COLLECTIONS.SUPERSEDED_BY.ne("").and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isDistinctFrom(
                DSL.coalesce(successor, CATALOG_COLLECTIONS.COLLECTION_ID))))));
    }

    /**
     * Delete registry rows, the successor-delete repair first, in the caller's transaction. Every surviving row that
     * names one of {@code names} as its successor, by id (post-stamp) or by name (pre-stamp), becomes "retired, no
     * successor": its {@code superseded_by_id} is its own {@code collection_id}. A row left naming a deleted id would
     * read as live once the name column is gone, and any foreign key on {@code superseded_by_id} (ON DELETE NO
     * ACTION, never SET NULL) would refuse the delete.
     *
     * <p>The rows of {@code names} are deleted in one statement, so a chain of tombstones that all go (A names B names
     * C) needs no leaf-first order. A tombstone that holds nothing is the caller's to list in {@code names}
     * (nexus-s80u9); one that holds content stays and is repaired here.
     *
     * <p>A name is resolved to the one row it names (the live row, else the newest tombstone) and the delete and the repair are keyed by
     * that row's {@code collection_id} ({@link #deleteRegistryRowsByIds}): from P4.1 step 5 a label can name a tombstone and a live row, and a
     * delete by the label would take both. A verb that passed {@link CollectionRefusals#requireSourceById} must use
     * {@link #deleteRegistryRowById} instead of this.
     *
     * @return the number of registry rows deleted
     */
    static int deleteRegistryRows(DSLContext ctx, String tenant, List<String> names, Gate3 gate3) {
        if (names.isEmpty()) return 0;
        // One row per label: the live one, else the newest tombstone (CatalogIdOnly.idIn). From P4.1 step 5 a label can name a tombstone and a
        // live row together, and a delete by name alone would take both (nexus-p2m1x.35, bob's C1); before it a label is one row and this is the same set.
        var c = CATALOG_COLLECTIONS.as("dl");
        List<Long> ids = ctx.select(c.COLLECTION_ID).from(c).where(c.TENANT_ID.eq(tenant))
            .and(CatalogIdOnly.idIn(tenant, c.COLLECTION_ID, names)).fetch(c.COLLECTION_ID);
        return deleteRegistryRowsByIds(ctx, tenant, ids, gate3);
    }

    /**
     * {@link #deleteRegistryRows} for rows named by their {@code collection_id}: exactly those rows go and no row that shares a label with
     * one of them. A survivor that names a deleted row becomes "retired, no successor"; before gate 3 latches, and while the
     * {@code superseded_by} column exists, one that names it by the text alone is repaired too.
     *
     * @return the number of registry rows deleted
     */
    static int deleteRegistryRowsByIds(DSLContext ctx, String tenant, List<Long> ids, Gate3 gate3) {
        if (ids.isEmpty()) return 0;
        WriteRegistryMemo.forget(ctx);
        Condition byId = CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.in(ids);
        Condition repaired = byId;
        if (preStampByName(ctx, gate3)) {
            var d = CATALOG_COLLECTIONS.as("gone");
            repaired = CATALOG_COLLECTIONS.SUPERSEDED_BY.in(
                DSL.select(d.NAME).from(d).where(d.TENANT_ID.eq(tenant)).and(d.COLLECTION_ID.in(ids))).or(byId);
        }
        ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.COLLECTION_ID)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.notIn(ids))
            .and(repaired)
            .execute();
        return ctx.deleteFrom(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.in(ids))
            .execute();
    }

    /**
     * {@link #deleteRegistryRows} for one row named by id (RDR-229 P3.5a, delete by {@code collection_id}): the row with
     * {@code id} goes and no other row that happens to share its label, then the retired predecessors in {@code predecessors}
     * (empty tombstones of it, listed by id) go through {@link #deleteRegistryRowsByIds} first. A survivor that names the deleted
     * row, by its id or by its label, becomes "retired, no successor", as there.
     *
     * @return the number of registry rows deleted for {@code id}: 0 or 1, the predecessors not counted
     */
    static int deleteRegistryRowById(DSLContext ctx, String tenant, String name, long id, List<Long> predecessors, Gate3 gate3) {
        WriteRegistryMemo.forget(ctx);
        deleteRegistryRowsByIds(ctx, tenant, predecessors, gate3);
        ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.COLLECTION_ID)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.ne(id))
            // from gate 3 a survivor names the deleted row by its id alone: a label can name two registry rows (linda 2026-11-23)
            .and(preStampByName(ctx, gate3) ? CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(id).or(CATALOG_COLLECTIONS.SUPERSEDED_BY.eq(name))
                : CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(id))
            .execute();
        return ctx.deleteFrom(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))
            .execute();
    }

    /**
     * Whether the successor-delete repair also finds a pre-stamp tombstone by its {@code superseded_by} text (P4.0 stage B, nexus-p2m1x.34): only
     * before gate 3 latches, where labels are exact and a tombstone may still lack its id, and only while the column exists. From the latch the
     * repair is by id alone (a label can name two rows); once P4.1 drops the column there is no text to read.
     */
    private static boolean preStampByName(DSLContext ctx, Gate3 gate3) {
        return !gate3.holds() && !RegistryLive.writeIdOnly(ctx);
    }
}
