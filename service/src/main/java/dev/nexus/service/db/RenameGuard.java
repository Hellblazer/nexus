// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.RenameReadiness;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.Map;
import java.util.Objects;
import java.util.function.Function;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * The one entry point of every collection rename, RDR-229 P3.5a (bead nexus-p2m1x.23; linda's rulings 3, D2 and R-A): the object
 * {@code CatalogRepository.renameCollection} and the rename of each per-store repository (chash, taxonomy, telemetry, aspects,
 * highlights) take by constructor, and the only way any of them reaches the rename it runs. RDR-229 P4.0 stage B (nexus-p2m1x.34, linda's
 * ruling) retired the name path: a rename is the one-row rename or it is refused, and the refusal before the latch is
 * {@link RenameReadiness.Missing#GATE3_LATCH}. In production the unlatched store never reaches a rename (the boot floor answers every collection
 * route 503 until gate 3 latches), so the refusal is the typed backstop for a route the floor does not cover.
 *
 * <p>Readiness is a dependency of this decision with a contract: {@link RenameReadiness#missing()} is total, cheap and fail-closed. It
 * never throws, and any read failure or timeout answers a value other than {@code NONE} that names the missing condition, so the
 * guard never reads a failure as "complete". That behaviour is P3.7's to supply; until then the stub answers the drop move is missing.
 * The drop move is gated on the latched gate 3, so readiness {@code NONE} implies the latch row exists: "no row with readiness
 * complete" is a real inconsistency (a partial restore), never a timing window.
 *
 * <p>{@link #runRename} opens the rename's transaction (the caller's tenant stamp), and as the first statements of it takes
 * {@link RenameLatchLock} shared, asserts the transaction runs at READ COMMITTED, and reads the gate 3 latch row. The row alone
 * decides, and the one-row body runs in that same transaction:
 * <ul>
 * <li>no row and readiness not complete (before the latch): {@link RenameRefusedException} with {@code missing} {@code gate3_latch}; there is
 *     no name path (it gave the collection a new id and wrote the name columns P4.1 drops);</li>
 * <li>no row and readiness complete: an inconsistency (the move is done on an install with no latch, as after a partial restore):
 *     {@link RenameRefusedException} with {@code missing} {@code latch_row_missing}, logged at ERROR;</li>
 * <li>the row and {@link RenameReadiness} complete: the one-row regime ({@code oneRowBody});</li>
 * <li>the row and readiness not complete: {@link RenameRefusedException}, 409 {@code rename_refused} naming the missing condition.</li>
 * </ul>
 * The latch write takes the same lock exclusive ({@code CompletionCheck#insertLatch}), so a rename either committed before the row was
 * written or reads it. There is no check outside the transaction: a decision made before the lock can be stale by the time the rename
 * commits (ruling D2), so none exists. {@link #open()} refuses every rename ({@code gate3_latch}) with no lock and no read: what a repository
 * built without a guard gets, so a rename needs a guard over a real latch row.
 *
 * <p><b>The canonical lock order</b> (linda, "live at commit"), for every verb that retires or revives a registry row and every writer
 * that files rows under one; this is the one statement of it. In one sentence, for verbs and writers both: advisory locks first (the
 * sweep gates, the tuple locks, the taxonomy collection lock keyed by the collection id), then the registry row ({@code FOR UPDATE}
 * for a verb, {@code FOR KEY SHARE} for a writer), then the child rows; "registry first" means before any ROW lock.
 * <ol>
 * <li>{@link RenameLatchLock}, shared: verbs only (a writer never takes it);</li>
 * <li>the sweep gate(s), shared, one per label the acquirer covers, in sorted order;</li>
 * <li>the collection tuple lock(s) ({@code CollectionTupleLock}, taken only while the live-tuple unique index is absent), in their
 *     existing order, and the taxonomy collection lock ({@code TaxonomyCollectionLock}, advisory, keyed by the collection id);</li>
 * <li>the registry rows, in {@code collection_id} order: {@code FOR UPDATE} for a verb ({@code CollectionTombstones#lockRows}, called
 *     in {@code CollectionRename#retireAndRegister} right after the tuple locks and before the first row write),
 *     {@code FOR KEY SHARE} for a writer: the registry check every write transaction runs, before any child-row lock, takes it
 *     ({@link CollectionRegistry#requireForWrite}: one read of the collection's row per transaction, memoised on the transaction's
 *     configuration, by id when the request named an id and by label otherwise), and the foreign key takes it again on the first
 *     child insert. A history write (a log or failure row) is exempt: it stamps the id without a lock
 *     ({@link CollectionIds#stampHistory});</li>
 * <li>only then the chunk, manifest and child-row work (catalog documents, tuple rows, chunk rows).</li>
 * </ol>
 * The writers that take advisory locks follow it: a manifest or chunk writer takes its sweep gate shared (and the index-run lock) and
 * then its key share; a registration or mint takes the tuple lock and then writes the registry row (the catalog-051 triggers take the
 * same tuple lock); none takes a tuple lock and then a gate, and none takes a row lock before its key share.
 *
 * <p>One advisory lock sits after the registry row, on purpose (nexus-8ps97): {@code AspectDocIdReplace#lockDocument}, a transaction-scoped
 * lock keyed by (tenant, collection id, document) that the live aspect upsert takes once it holds its key share and the catalog row, so two
 * writers of one document queue instead of racing to the unique index. Nothing that retires a registry row takes it, and its holders wait
 * for nothing but each other, so it adds no edge to the order above; the aspect upsert's {@code DeadlockRetry} still covers the
 * registry-row cycles documented on {@code AspectRepository#upsertAspect}.
 * {@code FOR UPDATE} conflicts with {@code FOR KEY SHARE}, so a verb waits for the writers in flight on its rows and its re-home
 * includes their rows, and a writer that arrives after it waits, then reads the retired row (409 {@code collection_superseded}) instead of
 * filing rows into it: the bar is "live at commit" for EVERY writer, each of which takes the registry key share first, in its own
 * transaction, before any child write. The verb's wait is bounded ({@link RenameBusyException}, 503 {@code rename_busy}); a writer's is
 * not, and a wait over a second is logged either way ({@link RegistryLockWait}). Both sides take the gate before the row, so a sweep queued for the exclusive gate waits on both shared holders and
 * neither waits on it once it holds its gate: no cycle. The supersede takes no sweep gate, so it takes steps 1 and 3 only.
 *
 * <p>The latch row decides, except that no row with the readiness complete is {@code latch_row_missing}. The in-process gate 3 signal
 * is not read here, but the readiness this guard reads is tied to it: {@code CompletionBootWork} sets the signal before it publishes the
 * sample the readiness is read from, and a sample that read the latch row answers NONE only while the signal is set (a lost latch row
 * answers NONE with the signal unset and is refused {@code latch_row_missing} above, before any body), so a rename that takes the one-row path always sees
 * the signal set, and the one-row body's helpers (which follow the service's {@code Gate3}) take the same id forms the readers take.
 * The readiness and the helpers read the one signal of the engine that runs the rename, and each engine's own sample sets its own signal before it
 * publishes, so this holds with more than one engine on a database: it does not rely on there being only one.
 *
 * <p>One public constructor, {@code (readiness, oneRowRename)}: P3.7 supplies its catalog rename ({@link OneRowRename}) where
 * {@code NexusService} builds the guard.
 */
public final class RenameGuard {

    private static final Logger log = LoggerFactory.getLogger(RenameGuard.class);

    private static final RenameGuard OPEN = new RenameGuard(() -> RenameReadiness.Missing.GATE3_LATCH, OneRowRename.failClosed(), false);

    private final RenameReadiness readiness;
    private final OneRowRename oneRowRename;
    /** False for {@link #open()}: it always refuses, so it opens no transaction, takes no lock and reads no latch row. */
    private final boolean enforcing;

    public RenameGuard(RenameReadiness readiness, OneRowRename oneRowRename) {
        this(readiness, oneRowRename, true);
    }

    private RenameGuard(RenameReadiness readiness, OneRowRename oneRowRename, boolean enforcing) {
        this.readiness = Objects.requireNonNull(readiness, "readiness");
        this.oneRowRename = Objects.requireNonNull(oneRowRename, "oneRowRename");
        this.enforcing = enforcing;
    }

    /** A guard that refuses every rename with {@code gate3_latch}: it has no latch row to read and no one-row regime. */
    public static RenameGuard open() {
        return OPEN;
    }

    /**
     * Runs a rename. {@code transaction} opens the transaction and runs the work it is given in it, with the tenant stamped (for
     * example {@code work -> tenantScope.withTenant(tenant, work)}, or a retrying wrapper around that); each call of it is one
     * attempt, and the decision is made afresh in each.
     *
     * @throws RenameRefusedException when there is no latch row and the readiness is not complete ({@code gate3_latch}), when there is no row
     *                                and it is complete ({@code latch_row_missing}), or when the row exists and the one-row rename cannot
     *                                run yet
     * @throws IllegalStateException  when {@code transaction} does not run the work in one transaction (the rename lock is not held
     *                                after taking it), or the transaction is not READ COMMITTED (the read of the row would be stale)
     */
    public <T> T runRename(Function<Function<DSLContext, T>, T> transaction, Function<DSLContext, T> oneRowBody) {
        Objects.requireNonNull(transaction, "transaction");
        Objects.requireNonNull(oneRowBody, "oneRowBody: every rename must say what it does in the one-row regime, even if only to refuse");
        if (!enforcing) {
            throw new RenameRefusedException(RenameReadiness.Missing.GATE3_LATCH);
        }
        return transaction.apply(ctx -> {
            RenameLatchLock.shared(ctx);
            requireInTransaction(ctx);
            requireReadCommitted(ctx);
            boolean latched = CompletionCheck.readLatch(ctx, CompletionCheck.GATE3).isPresent();
            requireOneRow(latched, readiness);
            return oneRowBody.apply(ctx);
        });
    }

    /** {@link #runRename(Function, Function)} in a plain tenant transaction of {@code scope}. */
    public <T> T runRename(TenantScope scope, String tenant, Function<DSLContext, T> oneRowBody) {
        return runRename(work -> scope.withTenant(tenant, work), oneRowBody);
    }

    /**
     * {@link #runRename(TenantScope, String, Function)} for a per-store repository that still carries the name body it ran before the
     * name path was retired. {@code nameBody} is never run (it is checked for null and dropped); the repository's owner deletes the body and
     * moves to the three-argument form.
     *
     * @deprecated the name path is retired (RDR-229 P4.0 stage B): use {@link #runRename(TenantScope, String, Function)}
     */
    @Deprecated
    public <T> T runRename(TenantScope scope, String tenant, Function<DSLContext, T> nameBody, Function<DSLContext, T> oneRowBody) {
        Objects.requireNonNull(nameBody, "nameBody");
        return runRename(scope, tenant, oneRowBody);
    }

    /**
     * The decision, from the latch row and the readiness alone: returns when the one-row rename may run.
     *
     * @throws RenameRefusedException when the row exists and readiness is not complete, when there is no row and the readiness is not complete
     *                                ({@code gate3_latch}), or when there is no row and it is complete ({@code latch_row_missing})
     */
    static void requireOneRow(boolean latchRow, RenameReadiness readiness) {
        RenameReadiness.Missing missing = readiness.missing();
        if (!latchRow) {
            if (missing == RenameReadiness.Missing.NONE) {
                log.error("event=rename_refused_latch_row_missing the rename readiness says the name-key drop move is complete but this "
                    + "install has no gate 3 latch row; this is an inconsistency (as after a partial restore); the rename is refused");
                throw new RenameRefusedException(RenameReadiness.Missing.LATCH_ROW_MISSING);
            }
            throw new RenameRefusedException(RenameReadiness.Missing.GATE3_LATCH);
        }
        if (missing != RenameReadiness.Missing.NONE) {
            throw new RenameRefusedException(missing);
        }
    }

    /**
     * Fails closed unless this backend holds the rename lock now: the lock is transaction-scoped, so a caller whose {@code transaction}
     * argument ran the work on an autocommit connection would have released it at the end of the statement above, and the decision
     * would no longer be atomic with the write.
     */
    private static void requireInTransaction(DSLContext ctx) {
        int held = ctx.fetchCount(DSL.table(DSL.name("pg_catalog", "pg_locks")), DSL.field(DSL.name("locktype"), String.class).eq("advisory")
            .and(DSL.field(DSL.name("granted"), Boolean.class).isTrue())
            .and(DSL.field(DSL.name("pid"), Integer.class).eq(DSL.function("pg_backend_pid", Integer.class)))
            .and(DSL.field(DSL.name("classid")).cast(org.jooq.impl.SQLDataType.BIGINT).eq((long) RenameLatchLock.NAMESPACE))
            .and(DSL.field(DSL.name("objid")).cast(org.jooq.impl.SQLDataType.BIGINT).eq((long) RenameLatchLock.GATE3_KEY)));
        if (held == 0) {
            throw new IllegalStateException("a collection rename must run inside one transaction: the rename lock is not held after taking it");
        }
    }

    /** Fails closed: under REPEATABLE READ the snapshot is taken before the lock wait, so the read of the row could predate the latch write. */
    private static void requireReadCommitted(DSLContext ctx) {
        String level = ctx.select(DSL.function("current_setting", String.class, DSL.val("transaction_isolation"))).fetchOne(0, String.class);
        if (!"read committed".equals(level)) {
            throw new IllegalStateException("a collection rename needs a READ COMMITTED transaction to read the gate 3 latch row after "
                + "the rename lock; this one is '" + level + "'");
        }
    }

    /** The catalog's one-row body: P3.7's {@link OneRowRename} runs, and its whole outcome is kept for the caller. */
    Map<String, Integer> oneRow(DSLContext ctx, String tenant, String oldLabel, String newLabel, OneRowRename.Request request,
                                RenameOutcome[] outcomeOut) {
        outcomeOut[0] = oneRowRename.rename(ctx, tenant, oldLabel, newLabel, request);
        return outcomeOut[0].counts();
    }

    /**
     * After a one-row catalog rename's transaction (it returned, or its COMMIT reached the client as an exception: PostgreSQL may have applied it, the
     * client saw an error): both labels leave the registry cache. The old label's row is renamed and the new one's attributes may have changed, so a
     * stale entry would let a later write pass the registration check and strand rows. Nothing is refilled: a miss reads the registry on the next use.
     * The caller runs this in a {@code finally} (row 15 addendum), so a thrown commit evicts too; evicting is always safe.
     */
    void evictOneRowLabels(String tenant, String oldLabel, String newLabel) {
        CollectionRegistry.evict(tenant, oldLabel);
        CollectionRegistry.evict(tenant, newLabel);
    }

    /**
     * The premise of a per-store no-op (linda's Q-A ruling): the registry rename has moved the label, so the NEW label is a live
     * registry row (not superseded) and the OLD one is not. Read in the rename's own transaction, under the shared rename lock.
     *
     * @throws RenameNotInRegistryException when it is not so
     */
    static void requireRegistryRenamed(DSLContext ctx, String tenant, String oldLabel, String newLabel) {
        // "live" is CollectionRegistry.notSuperseded(), the one definition the label resolvers share
        var live = ctx.select(CATALOG_COLLECTIONS.NAME)
            .from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.NAME.in(oldLabel, newLabel))
            .and(CollectionRegistry.notSuperseded())
            .fetch(CATALOG_COLLECTIONS.NAME);
        if (!live.contains(newLabel) || live.contains(oldLabel)) {
            throw new RenameNotInRegistryException();
        }
    }
}
