package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;

import java.time.OffsetDateTime;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;

/**
 * The tuple writes that run INSIDE a caller's tenant-scoped transaction, moved out of {@link TupleRepository}
 * unchanged (RDR-264 Step 1) so that file, which sits at its size pin, has room for the writes added after it.
 * It owns no state of its own: every step it takes is one of the repository's own package-private pieces
 * ({@code prepareOut}, {@code writeReplace}, {@code insertClaimLog}), so the validation, the id and the claim log
 * are the ones {@code out} uses.
 */
final class TupleWritesWithin {

    private final TupleRepository repo;

    TupleWritesWithin(TupleRepository repo) {
        this.repo = repo;
    }

    /** What {@link #drainReplaceWithin} did. */
    enum DrainWrite {
        /** A task was written (created, or replaced a consumed or expired one). */
        WRITTEN,
        /** A live task already holds the id (available, claimed or dead): left as it is, nothing written. */
        ALREADY_QUEUED
    }

    /**
     * Bead nexus-hbnml: the engine-start drain of the retired {@code aspect_extraction_queue} table writes one
     * task per row with this, INSIDE the caller's tenant-scoped transaction ({@code ctx} is the one
     * {@link TenantScope#withTenant} handed out), so the task and the deletion of the table row commit together
     * or not at all. {@code out mode=replace} semantics on an {@code id_from=keys+nonce} template, with one
     * difference: a LIVE task already holding the id is left alone ({@link DrainWrite#ALREADY_QUEUED}). The table
     * row is older than any task a current client wrote for the same document, and a replace would overwrite
     * that body, spend its claim as dirty, or revive a dead task into available.
     *
     * <p>{@code dead} writes the task and then dead-letters it the way the template's own dead-letter path does
     * ({@code claim_state='dead'}, attempts at the template's {@code max_attempts}, no availability, one
     * {@code dead} claim-log row), so {@code nx aspects requeue-failed} finds and revives it.
     * {@code delaySecondsOrNull} is the task's {@code delay_s}. Validation (size, shape, delay) is
     * {@code out}'s and runs before any write; the exceptions it raises ({@link TooLargeException},
     * {@link SchemaViolationException}, {@link MaxLiveRowsExceededException}, {@link UnknownSubspaceException})
     * leave the transaction usable. Call {@link TupleRepository#signalAvailable} after the commit.
     */
    DrainWrite drainReplaceWithin(DSLContext ctx, String tenant, String subspace, Map<String, String> keys,
                                String body, String nonce, Long delaySecondsOrNull, boolean dead) {
        TupleRepository.PreparedOut prepared =
                repo.prepareOut(subspace, keys, null, body, null, nonce, false, delaySecondsOrNull);
        TupleRepository.requireReplaceable(prepared);
        byte[] id = TupleRepository.computeId(tenant, prepared.subspace(), prepared.template(),
                prepared.keys(), prepared.dims(), nonce, body);
        OffsetDateTime now = ctx.select(DSL.currentOffsetDateTime()).fetchOne(0, OffsetDateTime.class);
        boolean live = ctx.fetchExists(TUPLES,
                TUPLES.ID.eq(id).and(TUPLES.TENANT_ID.eq(tenant))
                        .and(TUPLES.CONSUMED_AT.isNull()).and(TUPLES.EXPIRES_AT.gt(now)));
        if (live) {
            return DrainWrite.ALREADY_QUEUED;
        }
        repo.writeReplace(ctx, tenant, prepared, body, id, null);
        if (dead) {
            Long cap = prepared.template().take().maxAttempts();
            int attempts = cap == null ? 0 : (int) Math.min(cap, Integer.MAX_VALUE);
            ctx.update(TUPLES)
                    .set(TUPLES.CLAIM_STATE, TupleRepository.CLAIM_STATE_DEAD)
                    .set(TUPLES.AVAILABLE_AT, (OffsetDateTime) null)
                    .set(TUPLES.ATTEMPTS, attempts)
                    .where(TUPLES.ID.eq(id).and(TUPLES.TENANT_ID.eq(tenant)))
                    .execute();
            repo.insertClaimLog(ctx, tenant, prepared.subspace(), prepared.template().name(), id, null, null,
                    TupleRepository.TRANSITION_DEAD, now);
        }
        return DrainWrite.WRITTEN;
    }
}
