// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.db.CollectionKey;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;

import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.util.concurrent.atomic.AtomicLong;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Routines.reaperOwnsQuarantinedRow;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_PENDING_SWEEP;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_EXPIRE_CLIENT_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_EXPIRE_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_QUARANTINE_CHUNKS;

/**
 * RDR-192 Step 9 (bead nexus-2x9xa): the database half of the periodic reaper ({@code dev.nexus.service.ChunkReaper}).
 *
 * <p>Deliberately thin. Reapability is decided inside {@code nexus.reaper_quarantine_chunks} (vectors-024) by
 * {@code nexus.chunk_is_reapable} and by nothing else, in the move statement's own WHERE; this class never reads a
 * chunk's age or compares anything itself, so there is no second definition for the predicate to drift from. The
 * three questions it does answer are which collections hold chunks (from {@code nexus.chunks}, so a collection with
 * chunks and no catalog row is seen and refused rather than never listed), what lifecycle state each registered
 * collection is in, and the dry-run and move calls.
 *
 * <p>RDR-229 P3.5c (nexus-p2m1x.25), item 6: from gate 3 ({@link Gate3#holds()}, read on every call) the chunk filters
 * select by {@code collection_id} and the collection names this class returns are the registry's current label of the
 * row's id, never the chunk row's own name column (a one-row rename leaves that stale). Before gate 3 every statement is the
 * name path as it was. The move and expiry functions take a name, and have no id twin: the caller's name is the registry label
 * ({@link #collectionsWithChunks}), which is the P3.5b "both" form's argument.
 */
public class ReaperRepository {   // not final: ChunkReaperIntegrationTest raises a statement timeout from a subclass

    /**
     * What one call to {@code reaper_quarantine_chunks} reports: {@code moved} chunks moved, the collection's whole
     * {@code reapable} count and {@code total} chunk count as that call saw them, {@code refused} when the fraction
     * floor stopped the move, and the {@code remaining} reapable count after it.
     */
    public record Pass(long moved, long reapable, long total, boolean refused, long remaining) {}

    /**
     * What one call to {@code reaper_expire_quarantine} reports: {@code expired} chunks deleted (counted from the
     * DELETE's own RETURNING) and {@code protectedCount} chunks past the cutoff a manifest row of the origin still
     * names (benign: re-referenced after the move, never deleted, nothing to act on). There is no floor and so no
     * refused count (Sam, 2026-10-01).
     */
    public record Expiry(long expired, long protectedCount) {}

    private static final Logger log = LoggerFactory.getLogger(ReaperRepository.class);

    /** The most NULL-id chunk rows one pass counts (a count of rows the pass skips, not a limit on what it reads). */
    private static final int NULL_ID_COUNT_CAP = 10_000;

    private static final AtomicLong NULL_ID_ROWS_SKIPPED = new AtomicLong();

    /**
     * Chunk rows with no collection id that a pass before gate 3 did not list (RDR-229 P4.0 stage B): a NULL id is no collection, so a collection
     * that holds only such rows is not visited, and its orphans wait for the stamp. Summed over passes, for a test and the log line.
     */
    public static long nullIdRowsSkipped() {
        return NULL_ID_ROWS_SKIPPED.get();
    }

    private final TenantScope tenantScope;
    private final Gate3 gate3;

    public ReaperRepository(TenantScope tenantScope) {
        this(tenantScope, Gate3.never());
    }

    public ReaperRepository(TenantScope tenantScope, Gate3 gate3) {
        this.tenantScope = tenantScope;
        this.gate3 = java.util.Objects.requireNonNull(gate3, "gate3");
    }

    /** Gate 3 read once for one statement, so its predicates and its select list agree; never held past the statement. */
    private Gate3 gateNow() {
        boolean holds = gate3.holds();
        return () -> holds;
    }

    /**
     * Every collection this tenant holds at least one chunk in, quarantine siblings included (the caller skips
     * them by name). Bounded by {@code statementTimeout}: the enumeration runs before any collection is chosen, so
     * an unbounded scan here would stall the whole pass, and the single scheduler thread behind it.
     */
    public List<String> collectionsWithChunks(String tenant, Duration statementTimeout) {
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, (int) statementTimeout.toMillis(), 2_000);
            // Every distinct collection_id the tenant's chunks hold, each under the registry row's current name (by id, no live
            // filter: an id to its label). A NULL id is no collection, and an id no registry row holds (dangling) has no label to
            // list: the chunk row's own name column that used to name it is P4.1 step 2's to drop. One registry probe per id
            // (a join over the distinct ids), not per chunk row, under this statement bound. Two ids that share a label list it once.
            List<String> labels = CollectionKey.distinctLabels(ctx, tenant, CHUNKS, CHUNKS.TENANT_ID.eq(tenant), CHUNKS.COLLECTION_ID).stream()
                .distinct().toList();
            // Before gate 3 a chunk row can still lack its id (the stamp is not done), and the pass above does not list it. Counted, so the
            // skip is visible: the reaper is delete-only, so listing fewer collections reaps less and never more, and the rows are listed once
            // the stamp gives them an id.
            if (!gateNow().holds()) {
                int unlisted = ctx.fetchCount(DSL.selectOne().from(CHUNKS)
                    .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION_ID.isNull()).limit(NULL_ID_COUNT_CAP));
                if (unlisted > 0) {
                    NULL_ID_ROWS_SKIPPED.addAndGet(unlisted);
                    log.info("event=reaper_null_id_rows_skipped tenant={} rows={} capped={}", tenant, unlisted, unlisted >= NULL_ID_COUNT_CAP);
                }
            }
            return labels;
        });
    }

    /**
     * True when the tenant holds no chunk row in any collection, quarantine siblings included (nexus-wbfpw.73;
     * {@code Rdr192BackfillGate}). Read under the tenant's own RLS context, bounded by {@code statementTimeout}.
     * Throws on a database failure, never answers true for "could not read".
     *
     * <p>One read is enough, and the catalog's manifest is deliberately not consulted. Every manifest row references
     * its chunk through {@code fk_catalog_chunks_chunk} (catalog-029, validated), so a manifest row cannot outlive
     * the chunk it names: a tenant with no chunk has no manifest row either, and a second existence read could
     * never answer differently. It was written once and no test could reach it, because the same FK refuses the
     * seed. The client rung's own empty-listing branch also cross-checks the catalog, but that guards a listing
     * that failed silently; this read is the table itself and fails loudly.
     */
    public boolean holdsNothing(String tenant, Duration statementTimeout) {
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, (int) statementTimeout.toMillis(), 2_000);
            return !ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(tenant));
        });
    }

    /**
     * {@code name -> lifecycle_state} for every registered collection of the tenant. A name that is absent is not
     * registered; a registered collection with no state maps to the empty string, which is not {@code live}.
     */
    public Map<String, String> lifecycleStates(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            Map<String, String> out = new LinkedHashMap<>();
            // RDR-229 P4.1 A5: one state per label, the live holder's (else the newest tombstone's): a retired row keeps its lifecycle_state, and
            // a tombstone can share the label once step 5 swaps the key, so a put of every row would keep whichever came last
            var order = new java.util.ArrayList<org.jooq.OrderField<?>>();
            order.add(CATALOG_COLLECTIONS.NAME.asc());
            order.addAll(dev.nexus.service.db.CollectionRegistry.labelResolutionOrder());
            ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.LIFECYCLE_STATE)
               .distinctOn(CATALOG_COLLECTIONS.NAME)
               .from(CATALOG_COLLECTIONS)
               .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
               .orderBy(order)
               .forEach(r -> out.put(r.value1(), r.value2() == null ? "" : r.value2()));
            return out;
        });
    }

    /**
     * A chunk named by its chash, with what an operator recognises it by: {@code textPrefix} (the first 80 characters of
     * its text, always present for a stored chunk) and, where a manifest row names an owner, that document's catalog
     * {@code title} and file path ({@code sourcePath}). Either of the last two may be null.
     */
    public record ChunkLabel(String chash, String title, String sourcePath, String textPrefix) {}

    /**
     * The label of each chunk of {@code collection} named by {@code chashHex}: {@code left(chunk_text, 80)} and the
     * title and file path of the document its MANIFEST names as owner (RDR-236 Phase 3, {@link ChunkOwnerLabel}),
     * never the chunk row's own {@code title} or {@code source_path}, which are last-writer-wins on a shared chunk and
     * are swept in Phase 4. Display only: a refusal's audit row names a handful of what it refused to move, so an
     * operator can tell a stale index from a mass orphaning without a database shell. A chash that is no longer
     * stored is simply absent.
     */
    public List<ChunkLabel> describe(String tenant, String collection, List<String> chashHex) {
        if (chashHex.isEmpty()) return List.of();
        List<byte[]> keys = chashHex.stream().map(h -> dev.nexus.service.db.Chash.fromHex(h).toBytes()).toList();
        Gate3 g = gateNow();   // one reading for the whole statement: the owner ranking and the filter agree
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CHUNKS.CHASH, ChunkOwnerLabel.title(), ChunkOwnerLabel.filePath(), ChunkOwnerLabel.textPrefix())
               .from(CHUNKS)
               .leftJoin(ChunkOwnerLabel.ownerLateral(g)).on(DSL.trueCondition())
               .where(CHUNKS.TENANT_ID.eq(tenant)
                   .and(IdOnly.collectionIs(tenant, CHUNKS.COLLECTION_ID, collection))
                   .and(CHUNKS.CHASH.in(keys)))
               .orderBy(CHUNKS.CHASH)
               .fetch(r -> new ChunkLabel(HexFormat.of().formatHex(r.value1()),
                   ChunkOwnerLabel.blankToNull(r.value2()), ChunkOwnerLabel.blankToNull(r.value3()),
                   ChunkOwnerLabel.blankToNull(r.value4()))));
    }

    /**
     * Counts only: how many of the collection's chunks are reapable under {@code grace} (null: the predicate's own
     * 30 days). Takes no gate and moves nothing.
     */
    public Pass probe(String tenant, String collection, Duration grace, int statementTimeoutMs) {
        return call(tenant, collection, "", "", 1, grace, 0.0, 0, true, statementTimeoutMs, 2_000);
    }

    /**
     * Moves at most {@code rowLimit} reapable chunks of {@code collection} into {@code quarantineCollection}, unless
     * they are more than {@code floorFraction} of a collection of at least {@code floorMinChunks} chunks, in which
     * case nothing moves and {@link Pass#refused()} is true. Throws on a database error; a sweep gate that could not
     * be taken in {@code lockTimeoutMs}'s neighbourhood surfaces as SQLSTATE 55P03.
     */
    public Pass move(String tenant, String collection, String quarantineCollection, String quarantinedAt,
                     int rowLimit, Duration grace, double floorFraction, int floorMinChunks,
                     int statementTimeoutMs, int lockTimeoutMs) {
        return call(tenant, collection, quarantineCollection, quarantinedAt, rowLimit, grace, floorFraction,
                    floorMinChunks, false, statementTimeoutMs, lockTimeoutMs);
    }

    /** Keys per aging UPDATE: well under the driver's 32767 parameter limit. */
    private static final int AGE_BATCH = 1000;

    /** What {@link #drainPendingSweep} did: pending rows deleted as moot, and chunks whose clocks it aged. */
    public record PendingDrain(int cleared, int aged) {}

    /**
     * Shakedown 880-c: the reaper's drain of {@code nexus.chunk_pending_sweep} (vectors-097) for one collection, run before the pass's dry run.
     * A pending row is a chunk a re-index dropped from a manifest whose post-commit sweep did not complete. The reaper takes such a chunk without
     * the 30 day grace, by the one path it has: this method makes the chunk read as ownerless since the epoch ({@code chunks.last_written_at} and its
     * {@code chunk_orphaned_at} record, the two clocks {@code nexus.chunk_is_reapable} takes the later of), and the pass's dry run, floor, census and
     * move then judge it like any aged orphan, quarantine it and audit it. The move re-checks the predicate in its own DELETE under the exclusive
     * sweep gate, so a client write or a manifest row that lands after this method wins as it does against any chunk.
     *
     * <p>A row is moot, and deleted, when its chunk is gone, when a manifest row of the collection names it (any owner state: another document took it, or
     * the document got it back), when the chunk was written after the row was recorded, or when it lost an owner again after it. The chunk then keeps
     * the ordinary 30 day rule. Only a chunk with none of those is aged, so a re-referenced chunk is never touched. A collection with no pending row
     * costs one existence probe.
     *
     * <p>No fraction floor or census is skipped: aging a chunk moves nothing, and the pass that follows applies both.
     */
    public PendingDrain drainPendingSweep(String tenant, String collection, int statementTimeoutMs, int lockTimeoutMs) {
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            Condition mine = CHUNK_PENDING_SWEEP.TENANT_ID.eq(tenant)
                .and(IdOnly.collectionIs(tenant, CHUNK_PENDING_SWEEP.COLLECTION_ID, collection));
            if (!ctx.fetchExists(CHUNK_PENDING_SWEEP, mine)) return new PendingDrain(0, 0);
            // The registry read of a write (RDR-229 P3.5a): the collection's row FOR KEY SHARE before the clock writes below, so a rename or
            // retire waits for the drain. A label's retired row is returned, never refused.
            dev.nexus.service.db.CollectionRegistry.requireForWrite(ctx, tenant, collection);
            int cleared = deleteMootPendingSweep(ctx, mine);
            // The chunks to age, selected in chash order (the reaper's own victim order) and updated in batches of that order. Postgres does not
            // promise the UPDATE's lock order within a batch; a deadlock aborts the drain, which fails open to the 30 day rule.
            Condition inCollection = CHUNKS.TENANT_ID.eq(tenant).and(IdOnly.collectionIs(tenant, CHUNKS.COLLECTION_ID, collection));
            List<byte[]> aged = ctx.selectDistinct(CHUNKS.CHASH).from(CHUNKS).join(CHUNK_PENDING_SWEEP)
                .on(CHUNKS.TENANT_ID.eq(CHUNK_PENDING_SWEEP.TENANT_ID))
                .and(CHUNKS.COLLECTION_ID.eq(CHUNK_PENDING_SWEEP.COLLECTION_ID))
                .and(CHUNKS.CHASH.eq(CHUNK_PENDING_SWEEP.CHASH))
                .where(mine)
                .and(CHUNKS.LAST_WRITTEN_AT.gt(dev.nexus.service.db.PendingSweep.AGED))
                .and(CHUNKS.LAST_WRITTEN_AT.le(CHUNK_PENDING_SWEEP.RECORDED_AT))
                .and(DSL.notExists(manifestRowOf(CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH)))
                .and(DSL.notExists(orphanedAfter()))
                .orderBy(CHUNKS.CHASH)
                .fetch(CHUNKS.CHASH);
            int agedCount = 0;
            for (int from = 0; from < aged.size(); from += AGE_BATCH) {
                List<byte[]> batch = aged.subList(from, Math.min(aged.size(), from + AGE_BATCH));
                // The UPDATE repeats the select's guards against the row it locks, so a manifest row, a rewrite or a new orphaning that
                // committed between the select and this statement leaves the chunk's clock alone.
                agedCount += ctx.update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, dev.nexus.service.db.PendingSweep.AGED)
                    .where(inCollection).and(CHUNKS.CHASH.in(batch))
                    .and(DSL.exists(DSL.selectOne().from(CHUNK_PENDING_SWEEP)
                        .where(mine)
                        .and(CHUNK_PENDING_SWEEP.CHASH.eq(CHUNKS.CHASH))
                        .and(CHUNKS.LAST_WRITTEN_AT.le(CHUNK_PENDING_SWEEP.RECORDED_AT))
                        .and(DSL.notExists(manifestRowOf(CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH)))
                        .and(DSL.notExists(orphanedAfter()))))
                    .execute();
                // The orphaning record is the other clock of the predicate (GREATEST of the two). A chunk with no record has nothing to age.
                // Only the chunks the statement above aged are touched.
                ctx.update(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.ORPHANED_AT, dev.nexus.service.db.PendingSweep.AGED)
                    .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(tenant))
                    .and(IdOnly.collectionIs(tenant, CHUNK_ORPHANED_AT.COLLECTION_ID, collection))
                    .and(CHUNK_ORPHANED_AT.CHASH.in(batch))
                    .and(CHUNK_ORPHANED_AT.ORPHANED_AT.gt(dev.nexus.service.db.PendingSweep.AGED))
                    .and(DSL.exists(DSL.selectOne().from(CHUNKS)
                        .where(inCollection)
                        .and(CHUNKS.CHASH.eq(CHUNK_ORPHANED_AT.CHASH))
                        .and(CHUNKS.LAST_WRITTEN_AT.eq(dev.nexus.service.db.PendingSweep.AGED))))
                    .execute();
            }
            return new PendingDrain(cleared, agedCount);
        });
    }

    /** {@link #drainPendingSweep}, failing open: a failure is logged and the pass goes on with the ordinary 30 day rule, never a refusal. */
    public PendingDrain drainPendingSweepFailOpen(String tenant, String collection, int statementTimeoutMs, int lockTimeoutMs) {
        try {
            PendingDrain d = drainPendingSweep(tenant, collection, statementTimeoutMs, lockTimeoutMs);
            if (d.cleared() > 0 || d.aged() > 0) {
                log.info("event=reaper_pending_sweep_drain tenant={} collection={} cleared={} aged={}", tenant, collection, d.cleared(), d.aged());
            }
            return d;
        } catch (RuntimeException e) {
            log.warn("event=reaper_pending_sweep_drain_failed tenant={} collection={} error={}", tenant, collection, e.toString());
            return new PendingDrain(0, 0);
        }
    }

    /** {@link #clearMootPendingSweep}, failing open. */
    public void clearMootPendingSweepFailOpen(String tenant, String collection, int statementTimeoutMs, int lockTimeoutMs) {
        try {
            clearMootPendingSweep(tenant, collection, statementTimeoutMs, lockTimeoutMs);
        } catch (RuntimeException e) {
            log.warn("event=reaper_pending_sweep_settle_failed tenant={} collection={} error={}", tenant, collection, e.toString());
        }
    }

    /**
     * The pending rows of {@code collection} that are moot now (see {@link #drainPendingSweep}): called after the pass's move, so the rows of the chunks it
     * took (their chunk is gone) leave with them in the same pass.
     */
    public int clearMootPendingSweep(String tenant, String collection, int statementTimeoutMs, int lockTimeoutMs) {
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            return deleteMootPendingSweep(ctx, CHUNK_PENDING_SWEEP.TENANT_ID.eq(tenant)
                .and(IdOnly.collectionIs(tenant, CHUNK_PENDING_SWEEP.COLLECTION_ID, collection)));
        });
    }

    private static int deleteMootPendingSweep(org.jooq.DSLContext ctx, Condition mine) {
        var chunk = CHUNKS.as("pc");
        Condition chunkOfRow = chunk.TENANT_ID.eq(CHUNK_PENDING_SWEEP.TENANT_ID)
            .and(chunk.COLLECTION_ID.eq(CHUNK_PENDING_SWEEP.COLLECTION_ID))
            .and(chunk.CHASH.eq(CHUNK_PENDING_SWEEP.CHASH));
        return ctx.deleteFrom(CHUNK_PENDING_SWEEP)
            .where(mine)
            .and(DSL.notExists(DSL.selectOne().from(chunk).where(chunkOfRow))
                .or(DSL.exists(DSL.selectOne().from(chunk).where(chunkOfRow).and(chunk.LAST_WRITTEN_AT.gt(CHUNK_PENDING_SWEEP.RECORDED_AT))))
                .or(DSL.exists(manifestRowOf(CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH)))
                .or(DSL.exists(orphanedAfter())))
            .execute();
    }

    /** A manifest row (any owner state) of the key. */
    private static org.jooq.Select<?> manifestRowOf(Field<String> tenant, Field<Long> collectionId, Field<byte[]> chash) {
        return DSL.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant))
            .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(collectionId))
            .and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(chash));
    }

    /** An orphaning record of the pending row's key stamped after the row was recorded: the chunk got an owner and lost it again since. */
    private static org.jooq.Select<?> orphanedAfter() {
        return DSL.selectOne().from(CHUNK_ORPHANED_AT)
            .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(CHUNK_PENDING_SWEEP.TENANT_ID))
            .and(CHUNK_ORPHANED_AT.COLLECTION_ID.eq(CHUNK_PENDING_SWEEP.COLLECTION_ID))
            .and(CHUNK_ORPHANED_AT.CHASH.eq(CHUNK_PENDING_SWEEP.CHASH))
            .and(CHUNK_ORPHANED_AT.ORPHANED_AT.gt(CHUNK_PENDING_SWEEP.RECORDED_AT));
    }

    /**
     * The origins of the chunks the reaper itself moved into {@code quarantineCollection}: the distinct
     * {@code origin_collection} tags of its engine-owned rows ({@code nexus.reaper_owns_quarantined_row}, the one
     * predicate the expiry functions call too). The expiry reads the origin from the chunk, never by parsing the
     * sibling's name, so a sibling whose name is not {@code quarantine-<origin>} (the Python client builds it from the origin's catalog
     * row, which agrees with the name only for a conformant one) is still expired against the right manifest.
     */
    public List<String> taggedOrigins(String tenant, String quarantineCollection, int statementTimeoutMs) {
        Field<String> origin = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection");
        // The ownership test is the database's one definition (vectors-024-2), never the three keys written here.
        Condition engineOwned = DSL.condition(reaperOwnsQuarantinedRow(CHUNKS.METADATA));
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, 2_000);
            // No ORDER BY: SELECT DISTINCT cannot order by an expression it rebinds. Sorted below instead.
            return ctx.selectDistinct(origin).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant)
                    .and(IdOnly.collectionIs(tenant, CHUNKS.COLLECTION_ID,
                        quarantineCollection))
                    .and(engineOwned).and(origin.isNotNull()))
                .fetch(origin).stream().sorted().toList();
        });
    }

    /**
     * The engine's expiry, for the chunks the reaper itself moved and no others: deletes at most {@code rowLimit}
     * tagged chunks of {@code quarantineCollection} (origin {@code originCollection}) stamped at or before
     * {@code cutoff} ({@code YYYY-MM-DDTHH:MM:SSZ}), never one a manifest row of the origin names. There is no
     * fraction floor. Quarantine a client filled carries no tag and is not touched. Throws on a database error; a
     * lock wait that times out surfaces as SQLSTATE 55P03 and a statement that hits its bound as 57014.
     */
    public Expiry expire(String tenant, String quarantineCollection, String originCollection, String cutoff,
                         int rowLimit, int statementTimeoutMs, int lockTimeoutMs) {
        var rec = tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            holdTheRows(ctx, tenant, quarantineCollection, originCollection);
            return ctx.selectFrom(REAPER_EXPIRE_QUARANTINE.call(
                    tenant, quarantineCollection, originCollection, cutoff, rowLimit))
               .fetchOne();
        });
        return new Expiry(rec.get(REAPER_EXPIRE_QUARANTINE.EXPIRED), rec.get(REAPER_EXPIRE_QUARANTINE.PROTECTED_COUNT));
    }

    /**
     * The origins of the chunks a CLIENT moved into {@code quarantineCollection} (nexus-wbfpw.75): the distinct
     * {@code origin_collection} tags of its rows that the reaper does not own
     * ({@code nexus.reaper_owns_quarantined_row} is not true, the complement of {@link #taggedOrigins}), limited to
     * the scope {@code nexus.reaper_expire_client_quarantine} itself enforces, all of it registry rows and never a
     * parse of a name: the quarantine collection is registered with catalog {@code content_type}
     * {@code contentType} and lifecycle state {@code quarantine}, and the origin is registered with that content
     * type and lifecycle state {@code live} (restore, {@code vectors-025}, requires a live origin too), except that a
     * marker row (its {@code origin_collection_id} the JSON null, RDR-229 P3.7) lists its tag whether or not the label is
     * registered. A row with no origin tag names no origin and is not listed: the engine never derives an origin from the sibling's name.
     */
    public List<String> clientMovedOrigins(String tenant, String quarantineCollection, String contentType,
                                           int statementTimeoutMs) {
        Field<String> origin = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection");
        // The function is total (true or false, never NULL: vectors-024-2), so NOT agrees with IS NOT TRUE.
        Condition clientMoved = DSL.not(DSL.condition(reaperOwnsQuarantinedRow(CHUNKS.METADATA)));
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, 2_000);
            // The quarantine collection's own registry row: by the chunk's id (the rows are already selected by that id). The origin
            // is a label the chunk's metadata tag carries, so it resolves against the registry's name.
            Condition quarantineRow = CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(CHUNKS.COLLECTION_ID))
                .and(CATALOG_COLLECTIONS.CONTENT_TYPE.eq(contentType))
                .and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq("quarantine"));
            return ctx.selectDistinct(origin).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant)
                    .and(IdOnly.collectionIs(tenant, CHUNKS.COLLECTION_ID, quarantineCollection))
                    .and(clientMoved).and(origin.isNotNull())
                    .and(DSL.exists(DSL.selectOne().from(CATALOG_COLLECTIONS).where(quarantineRow)))
                    // a live registered origin; or, RDR-229 P3.7 (linda 2026-11-23), a marker row (origin_collection_id the JSON null: the origin had
                    // no registry row when it was quarantined), registered or not: the function expires those past retention by tag and the null id
                    .and(DSL.exists(DSL.selectOne().from(CATALOG_COLLECTIONS)
                        .where(CATALOG_COLLECTIONS.TENANT_ID.eq(CHUNKS.TENANT_ID)
                            // RDR-229 P4.1 A5: the row the label resolves to (the live holder, else the newest tombstone: a collection superseded and
                            // not registered again still lists its quarantined rows, as before step 5), not any row of the label: a retired row keeps
                            // lifecycle_state 'live' and can share the label with a holder that is not
                            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(dev.nexus.service.db.CollectionIds.idOf(CHUNKS.TENANT_ID, origin)))
                            .and(CATALOG_COLLECTIONS.CONTENT_TYPE.eq(contentType))
                            .and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq("live"))))
                        .or(RestoreOriginMarker.isNullMarker())))
                .fetch(origin).stream().sorted().toList();
        });
    }

    /**
     * The engine's expiry of what a client moved ({@code nexus.reaper_expire_client_quarantine}, vectors-028): at
     * most {@code rowLimit} rows of {@code quarantineCollection} that the reaper does not own, tagged for
     * {@code originCollection}, stamped at or before {@code cutoff}, never one a manifest row of the origin names.
     * The function itself refuses to touch anything but a registered quarantine knowledge collection and a registered
     * live knowledge origin, and refuses a cutoff that is not {@code yyyy-MM-ddTHH:mm:ssZ}. No fraction floor. One {@code reaper_expire_client_quarantine} audit row per call
     * that deletes. Throws on a database error; a lock wait that times out surfaces as SQLSTATE 55P03 and a
     * statement that hits its bound as 57014.
     */
    public Expiry expireClientMoved(String tenant, String quarantineCollection, String originCollection,
                                    String cutoff, int rowLimit, int statementTimeoutMs, int lockTimeoutMs) {
        var rec = tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            holdTheRows(ctx, tenant, quarantineCollection, originCollection);
            return ctx.selectFrom(REAPER_EXPIRE_CLIENT_QUARANTINE.call(
                    tenant, quarantineCollection, originCollection, cutoff, rowLimit))
               .fetchOne();
        });
        return new Expiry(rec.get(REAPER_EXPIRE_CLIENT_QUARANTINE.EXPIRED),
                          rec.get(REAPER_EXPIRE_CLIENT_QUARANTINE.PROTECTED_COUNT));
    }

    /**
     * RDR-229 P4.1 A5, D2: the sweep gate of the two labels (shared, in label order, before any registry row), then every registry row of each label
     * {@code FOR KEY SHARE} in {@code collection_id} order, retired ones too, in this transaction. The expiry's SQL function resolves the two labels
     * itself, with no lock; a rename or a retire of either row that is mid-flight finishes first, and the row the function reads is the one held. A label
     * has one row before step 5 (the registry key), so before it this holds the same single row the function reads.
     */
    private static void holdTheRows(org.jooq.DSLContext ctx, String tenant, String quarantineCollection, String originCollection) {
        for (String label : java.util.stream.Stream.of(quarantineCollection, originCollection).sorted().distinct().toList()) {
            dev.nexus.service.db.CatalogRepository.acquireSweepGateShared(ctx, tenant, label);
        }
        holdTheRegistryRows(ctx, tenant, List.of(quarantineCollection, originCollection));
    }

    /**
     * {@code FOR KEY SHARE} on every registry row of {@code labels}, retired ones too, in two statements. A locking statement under READ COMMITTED that had to wait
     * for a row resumes with the snapshot it started with: a live row a registration committed while it waited (the registration holds the tombstone of the label
     * {@code FOR UPDATE} first, then commits the new live row) is not among the rows it locks. The second statement's snapshot post-dates that wait, so it holds
     * that row too, and the function that resolves the label live-first reads a row this transaction holds. A third registration landing between the two
     * statements is not held; it would have to win the tombstone's row lock again, which a reaper holding it does not allow.
     */
    private static void holdTheRegistryRows(org.jooq.DSLContext ctx, String tenant, List<String> labels) {
        dev.nexus.service.db.CollectionRegistry.lockForCleanup(ctx, tenant, List.of(), labels);
        dev.nexus.service.db.CollectionRegistry.lockForCleanup(ctx, tenant, List.of(), labels);
    }

    /**
     * RDR-229 P4.1, nexus-p2m1x.35: the move's holds, in the order of the gc routes ({@code GcCollectionReads}): the sweep gate of the origin EXCLUSIVE first
     * (the gate the function takes itself, re-entrant here; never shared first, which two reapers upgrading would deadlock on, 40P01), then every registry row of
     * the origin's and the quarantine sibling's label {@code FOR KEY SHARE} in {@code collection_id} order, retired ones too. The function resolves the origin id
     * before its own gate take and re-reads both labels at the chunk copy, the origin tag, the sibling's attributes and the audit row; holding the gate and the
     * rows first means a one-row rename of the origin (which takes the gate shared and the row {@code FOR UPDATE}) has finished or waits, so the label names one
     * row from the function's first read to its last write. A sibling that is not registered yet has no row to hold (the function registers it). The gate's wait
     * runs out as 55P03 with the sweep gate marker ({@code gate_busy}); a row lock that does not come within {@code lockTimeoutMs} is a 55P03 without it
     * ({@code lock_timeout}). Both are skips in {@code ChunkReaper}.
     */
    private static void holdForTheMove(org.jooq.DSLContext ctx, String tenant, String collection, String quarantineCollection,
                                       int statementTimeoutMs, int lockTimeoutMs) {
        dev.nexus.service.db.CatalogRepository.acquireSweepGateExclusiveHeldByGc(ctx, tenant, collection);   // sets its own 2 s lock bound
        PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);                       // the caller's bounds again, for the rows
        holdTheRegistryRows(ctx, tenant, List.of(collection, quarantineCollection));
    }

    private Pass call(String tenant, String collection, String quarantineCollection, String quarantinedAt,
                      int rowLimit, Duration grace, double floorFraction, int floorMinChunks, boolean dryRun,
                      int statementTimeoutMs, int lockTimeoutMs) {
        org.jooq.types.YearToSecond interval = grace == null ? null : new org.jooq.types.YearToSecond(
            new org.jooq.types.YearToMonth(0, 0), org.jooq.types.DayToSecond.valueOf(grace));
        var rec = tenantScope.withTenant(tenant, ctx -> {
            // The statement bound is its OWN statement before the call: the function body's own set_config of
            // statement_timeout cannot bound the statement already running it.
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            if (!dryRun) {
                holdForTheMove(ctx, tenant, collection, quarantineCollection, statementTimeoutMs, lockTimeoutMs);
            }
            return ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(
                    tenant, collection, quarantineCollection, quarantinedAt, rowLimit, interval,
                    floorFraction, floorMinChunks, dryRun))
               .fetchOne();
        });
        return new Pass(rec.get(REAPER_QUARANTINE_CHUNKS.MOVED), rec.get(REAPER_QUARANTINE_CHUNKS.REAPABLE_COUNT),
                        rec.get(REAPER_QUARANTINE_CHUNKS.TOTAL_COUNT), rec.get(REAPER_QUARANTINE_CHUNKS.REFUSED),
                        rec.get(REAPER_QUARANTINE_CHUNKS.REMAINING));
    }
}
