// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.jooq.nexus.tables.records.IdentityRecordsRecord;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicReference;

import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_BINDINGS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_MEMBERSHIPS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_WORK;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_RECORDS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_SESSIONS;
import static dev.nexus.service.jooq.t1.Tables.SCRATCH;

/**
 * Retention and the operator purge of identity state (RDR-253 "Retention", "Fencing").
 *
 * <p>Seats, their aliases and their identity records are permanent. An ephemeral or delegated identity is
 * tombstoned 30 days after it ended, or 30 days after the engine recorded its holder gone while it was lapsed
 * (an {@code unleased} ephemeral never lapses: its holder is recorded gone by a {@code gone} verdict, from the tenant
 * credential or from a session on the holder's host that found the process absent, Sam 2026-12-08, ask
 * unleased-dead-gone option 1). A leased ephemeral that lapsed with no verdict is tombstoned 30 days after its
 * {@code lapsed_at} (Sam 2026-12-24, nexus-fban1): a holder that slept longer finds no identity and binds a new one.
 * A delegated one has no registry file for a holder check to find, so for it 30 days lapsed is enough, verdict or
 * not. A released ephemeral ({@code unheld}: its holder let it go and no process took it up) is tombstoned 30 days
 * after the release (Sam 2026-12-25, nexus-fban1). The release time is the {@code at} of its {@code release} binding
 * row, the identity's newest, which the pruning below never deletes. Taking the identity up again makes it held, and
 * a later release starts the 30 days again. A tombstone deletes the identity row, which cascades to its binding and
 * session-index rows, deletes its board entry, its memberships, its work rows and its mailbox, and writes one
 * {@code gc_audit} row. The counter keeps the numbers: an id is never issued twice. Binding rows older than 180
 * days go, never an identity's newest, and session-index rows whose binding rows went go with them.
 * A pass takes each identity in its own transaction: one that fails is logged, counted as {@code failed} and
 * left for the next pass, and the rest of the pass runs; the scheduled sweep then leaves the tenant unstamped.
 * A pass has two steps over identities, the lapses and then the removals. {@link #MAX_FAILURES_IN_A_ROW} failures
 * in a row within a step, or one statement timeout, stop that step, so a stalled table costs one timeout a step and
 * not one for every row listed. The other step and the prunes still run, then the pass throws. The next pass starts
 * that step after the identity it stopped at, so identities that always fail cannot keep the others from being
 * reached. That position is held in memory, for each tenant; a restarted engine begins at the first id again.
 *
 * <p>The purge is the same deletion on request, for a seat as well, but a seat keeps its record, aliases and
 * binding rows (permanent history). It answers an identity that {@code ended} or is {@code lapsed} with its holder
 * recorded {@code gone}; it is refused for a {@code live} identity, an {@code unheld} one, and a lapsed one whose
 * holder has no recorded {@code gone}.
 *
 * <p>The audit sink is {@code nexus.gc_audit}, the engine's one audit table ({@code operation}
 * {@code identity_purge} or {@code identity_tombstone}); a log line alone is not an audit record. Identity
 * scratch (the T1 identity scope, {@code session_id = identity:<id>}) is in another schema under another tenant
 * setting, so it cannot go in the identity's own transaction: a purge removes it right after it commits, and
 * every retention pass removes the identity scope of identities whose record no longer exists
 * ({@link #pruneOrphanScratch}), which covers a tombstone and a crash between its commit and the removal. A crash
 * between a seat's purge and its removal is not covered, since the seat's record stays; the operator purges the
 * seat again. The scheduled idle sweep never touches the scope, so this is what ends it.
 */
final class IdentityRetention {

    private static final Logger log = LoggerFactory.getLogger(IdentityRetention.class);

    static final int TOMBSTONE_DAYS = 30;
    static final int BINDING_RETENTION_DAYS = 180;
    /** Identities tombstoned per pass and tenant; the next pass takes the rest. */
    static final int PASS_LIMIT = 200;

    /** Identities that fail one after another before the pass gives the tenant up. */
    static final int MAX_FAILURES_IN_A_ROW = 3;

    /** PostgreSQL's {@code query_canceled}: what {@code statement_timeout} raises. */
    private static final String STATEMENT_TIMEOUT_STATE = "57014";

    /** Rows one prune statement deletes, and statements a pass may run for each of the two prunes. */
    static final int PRUNE_BATCH = 5000;
    static final int PRUNE_MAX_BATCHES = 20;

    private final TenantScope scope;
    private final Clock clock;
    private final int pruneBatch;
    private final int pruneMaxBatches;
    private final MemoryNotices notices;

    /** For each tenant, the identity a step last gave up on: the next pass lists the ids after it first. */
    private final Map<String, String> lapseResumeAfter = new ConcurrentHashMap<>();
    private final Map<String, String> removalResumeAfter = new ConcurrentHashMap<>();

    IdentityRetention(TenantScope scope, Clock clock, int pruneBatch, int pruneMaxBatches, MemoryNotices notices) {
        this.notices = notices;
        this.scope = scope;
        this.clock = clock;
        this.pruneBatch = pruneBatch;
        this.pruneMaxBatches = pruneMaxBatches;
    }

    /** What {@link #removeOwned} removed: the counts (they feed the audit row and the purge answer), and the board entries' delete notices to post. */
    private record Removed(Map<String, Object> counts, List<MemoryNotices.Change> notices) {
    }

    /** What an identity owns, removed inside the caller's transaction; returns the counts removed and the board delete notices. */
    private static Removed removeOwned(DSLContext ctx, String tenant, String id, boolean deleteRecord) {
        Map<String, Object> removed = new LinkedHashMap<>();
        List<MemoryNotices.Change> entries = IdentityBoard.deleteEntries(ctx, tenant, id);
        removed.put("board_entries", entries.size());
        removed.putAll(IdentityBoard.deleteMailbox(ctx, tenant, id));
        removed.put("work", ctx.deleteFrom(IDENTITY_WORK).where(IDENTITY_WORK.TENANT_ID.eq(tenant))
            .and(IDENTITY_WORK.IDENTITY_ID.eq(id)).execute());
        removed.put("member", ctx.deleteFrom(IDENTITY_MEMBERSHIPS).where(IDENTITY_MEMBERSHIPS.TENANT_ID.eq(tenant))
            .and(IDENTITY_MEMBERSHIPS.IDENTITY_ID.eq(id)).execute());
        if (deleteRecord) {
            int sessions = ctx.fetchCount(IDENTITY_SESSIONS,
                IDENTITY_SESSIONS.TENANT_ID.eq(tenant).and(IDENTITY_SESSIONS.IDENTITY_ID.eq(id)));
            int bindings = ctx.fetchCount(IDENTITY_BINDINGS,
                IDENTITY_BINDINGS.TENANT_ID.eq(tenant).and(IDENTITY_BINDINGS.IDENTITY_ID.eq(id)));
            ctx.deleteFrom(IDENTITY_RECORDS)
                .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.eq(id)).execute();
            removed.put("sessions", sessions);
            removed.put("bindings", bindings);
            removed.put("identity_record", 1);
        }
        return new Removed(removed, entries);
    }

    /**
     * When an {@code unheld} identity was released: the time of its newest binding row. Null in any other state. Read
     * before {@link #removeOwned}, which takes the binding rows with the record.
     */
    private static OffsetDateTime releasedAt(DSLContext ctx, String tenant, IdentityRecordsRecord rec) {
        return !"unheld".equals(rec.getState()) ? null : ctx.select(IDENTITY_BINDINGS.AT).from(IDENTITY_BINDINGS)
            .where(IDENTITY_BINDINGS.TENANT_ID.eq(tenant)).and(IDENTITY_BINDINGS.IDENTITY_ID.eq(rec.getId()))
            .and(IDENTITY_BINDINGS.SEQ.eq(rec.getLastBindingSeq())).fetchOne(IDENTITY_BINDINGS.AT);
    }

    private static void audit(DSLContext ctx, String tenant, String operation, String actor, IdentityRecordsRecord rec,
                              OffsetDateTime releasedAt, Map<String, Object> removed) {
        Map<String, Object> details = new LinkedHashMap<>();
        details.put("identity", rec.getId());
        details.put("kind", rec.getKind());
        details.put("state", rec.getState());
        // The times the rules read (eligible): ended_at for an ended identity; for a lapsed one gone_at, or lapsed_at when
        // there is no verdict or the identity is delegated; released_at for a released one.
        details.put("ended_at", IdentityRows.str(rec.getEndedAt()));
        details.put("lapsed_at", IdentityRows.str(rec.getLapsedAt()));
        details.put("gone_at", IdentityRows.str(rec.getGoneAt()));
        details.put("released_at", IdentityRows.str(releasedAt));
        details.put("removed", removed);
        CatalogRepository.insertGcAuditRow(ctx, tenant, operation, "", actor, false, List.of(), details);
    }

    /**
     * The operator purge. {@code actor} names the caller for the audit row. Throws 409 {@code identity_live} for a
     * live identity and {@code holder_not_gone} for a lapsed one with no recorded verdict.
     */
    Map<String, Object> purge(String tenant, String id, String actor) {
        AtomicReference<Set<String>> wake = new AtomicReference<>(Set.of());
        Map<String, Object> result = scope.withTenant(tenant, ctx -> {
            IdentityRecordsRecord rec = IdentityRows.lock(ctx, tenant, id);
            OffsetDateTime now = OffsetDateTime.now(clock);
            IdentityRows.lapseIfDue(ctx, rec, now);
            if ("live".equals(rec.getState())) {
                throw new IdentityException(409, "identity_live", id + " is live: its holder is still renewing",
                    Map.of("state", "live", "generation", rec.getGeneration()));
            }
            if ("unheld".equals(rec.getState())) {
                throw new IdentityException(409, "identity_unheld",
                    id + " is unheld: it was never bound or was released, and purge removes the state of an identity that ended"
                    + " or lapsed with its holder gone. Retention removes a released ephemeral identity " + TOMBSTONE_DAYS
                    + " days after its release, and never a seat",
                    Map.of("state", "unheld", "generation", rec.getGeneration()));
            }
            if ("lapsed".equals(rec.getState()) && rec.getGoneAt() == null) {
                throw new IdentityException(409, "holder_not_gone",
                    id + " is lapsed and no client has recorded its holder gone",
                    Map.of("state", "lapsed", "generation", rec.getGeneration()));
            }
            boolean tombstone = !"seat".equals(rec.getKind());
            Removed owned = removeOwned(ctx, tenant, id, tombstone);
            Map<String, Object> removed = owned.counts();
            audit(ctx, tenant, "identity_purge", actor, rec, null, removed);   // never unheld: refused above
            wake.set(notices.post(ctx, tenant, owned.notices()));   // RDR-264: the transaction's last statements, after the audit row
            log.info("event=identity_purged tenant={} id={} kind={} actor={} removed={}", tenant, id, rec.getKind(),
                actor, removed);
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("identity", id);
            out.put("kind", rec.getKind());
            out.put("tombstoned", tombstone);
            out.put("removed", removed);
            return out;
        });
        notices.signal(tenant, wake.get());
        // After the commit: the identity scope of the purged identity (a seat's record stays, its state does not).
        int scratch = scope.withTenant(tenant, TenantScope.T1_TENANT_GUC, ctx ->
            ctx.deleteFrom(SCRATCH).where(SCRATCH.SESSION_ID.eq("identity:" + id)).execute());
        @SuppressWarnings("unchecked")
        Map<String, Object> removedCounts = (Map<String, Object>) result.get("removed");
        removedCounts.put("scratch", scratch);
        return result;
    }

    /**
     * One retention pass over one tenant. Returns {@code tombstoned}, {@code failed} (identities whose lapse or removal
     * threw, left for a later pass), {@code bindings_pruned}, {@code sessions_pruned}. When a step gave up
     * ({@link RowFailures}), throws what its last identity threw, after the prunes.
     */
    Map<String, Integer> run(String tenant, java.time.Duration statementTimeout) {
        OffsetDateTime now = OffsetDateTime.now(clock);
        OffsetDateTime cutoff = now.minusDays(TOMBSTONE_DAYS);
        RowFailures lapses = new RowFailures(tenant, "lapse", lapseResumeAfter);
        int lapsed = applyDueLapses(tenant, now, statementTimeout, lapses);
        RowFailures removals = new RowFailures(tenant, "tombstone", removalResumeAfter);
        int tombstoned = removeDue(tenant, cutoff, statementTimeout, removals);
        int failed = lapses.total + removals.total;
        for (RowFailures step : List.of(lapses, removals)) {
            if (step.gaveUp != null) {
                log.warn("event=identity_retention_gave_up tenant={} step={} cause={} lapsed={} tombstoned={} failed={}",
                    tenant, step.step, step.cause, lapsed, tombstoned, failed);
            }
        }
        int[] pruned = {pruneBindings(tenant, now.minusDays(BINDING_RETENTION_DAYS), statementTimeout),
            pruneSessions(tenant, statementTimeout)};
        pruneOrphanScratch(tenant, statementTimeout);
        if (tombstoned > 0 || failed > 0 || pruned[0] > 0 || pruned[1] > 0) {
            log.info("event=identity_retention tenant={} tombstoned={} failed={} bindings_pruned={} sessions_pruned={}",
                tenant, tombstoned, failed, pruned[0], pruned[1]);
        }
        if (lapses.gaveUp != null) {
            throw lapses.gaveUp;
        }
        if (removals.gaveUp != null) {
            throw removals.gaveUp;
        }
        Map<String, Integer> out = new LinkedHashMap<>();
        out.put("tombstoned", tombstoned);
        out.put("failed", failed);
        out.put("bindings_pruned", pruned[0]);
        out.put("sessions_pruned", pruned[1]);
        return out;
    }

    /** Removes the identities due for a tombstone, each in its own transaction; returns how many went. */
    private int removeDue(String tenant, OffsetDateTime cutoff, java.time.Duration statementTimeout, RowFailures failures) {
        List<String> due = scope.withTenant(tenant, ctx -> {
            SweepBounds.applyStatementTimeout(ctx, statementTimeout);
            return ctx.select(IDENTITY_RECORDS.ID).from(IDENTITY_RECORDS)
                .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(eligible(cutoff))
                .orderBy(failures.afterTheLastGiveUp(), IDENTITY_RECORDS.ID).limit(PASS_LIMIT).fetch(IDENTITY_RECORDS.ID);
        });
        int tombstoned = 0;
        AtomicReference<Set<String>> wake = new AtomicReference<>(Set.of());
        for (String id : due) {
            try {
                tombstoned += scope.withTenant(tenant, ctx -> {
                    SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                    // Re-read under the lock: a renewal or a rebind since the listing keeps the identity. A released one is
                    // also kept when it was taken up and released again while this waited for the row: the binding row the
                    // new last_binding_seq names is not in this statement's snapshot.
                    IdentityRecordsRecord rec = ctx.selectFrom(IDENTITY_RECORDS)
                        .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.eq(id))
                        .and(eligible(cutoff)).forUpdate().fetchOne();
                    if (rec == null) {
                        return 0;
                    }
                    OffsetDateTime releasedAt = releasedAt(ctx, tenant, rec);
                    Removed owned = removeOwned(ctx, tenant, id, true);
                    audit(ctx, tenant, "identity_tombstone", "engine", rec, releasedAt, owned.counts());
                    wake.set(notices.post(ctx, tenant, owned.notices()));   // RDR-264: after the audit row
                    return 1;
                });
                notices.signal(tenant, wake.getAndSet(Set.of()));
                failures.succeeded();
            } catch (RuntimeException e) {
                wake.set(Set.of());   // rolled back: nothing to wake anyone for
                if (failures.failed(id, e)) {
                    break;
                }
            }
        }
        return tombstoned;
    }

    /** Forgets where {@code tenant}'s steps had got to (the tenant reset route); returns how many positions it held. */
    int evictTenant(String tenant) {
        return (lapseResumeAfter.remove(tenant) != null ? 1 : 0) + (removalResumeAfter.remove(tenant) != null ? 1 : 0);
    }

    /** The identities of one step of one pass that threw, and when that stops the step. */
    private static final class RowFailures {
        private final String tenant;
        private final String step;
        private final Map<String, String> resumeAfter;
        private int total;
        private int inARow;
        private String cause;
        private RuntimeException gaveUp;

        private RowFailures(String tenant, String step, Map<String, String> resumeAfter) {
            this.tenant = tenant;
            this.step = step;
            this.resumeAfter = resumeAfter;
        }

        /** Sorts the ids after the one this step last gave up on ahead of the rest; all of them when there is none. */
        private org.jooq.Field<Integer> afterTheLastGiveUp() {
            return DSL.when(IDENTITY_RECORDS.ID.gt(resumeAfter.getOrDefault(tenant, "")), 0).otherwise(1);
        }

        private void succeeded() {
            inARow = 0;
        }

        /** Counts and logs one. True when it stops the step: a statement timeout, or the last of too many in a row. */
        private boolean failed(String id, RuntimeException e) {
            total++;
            inARow++;
            log.warn("event=identity_retention_row_failed tenant={} id={} step={}", tenant, id, step, e);
            boolean timedOut = STATEMENT_TIMEOUT_STATE.equals(sqlState(e));
            if (!timedOut && inARow < MAX_FAILURES_IN_A_ROW) {
                return false;
            }
            cause = timedOut ? "statement_timeout" : "failures_in_a_row";
            gaveUp = e;
            resumeAfter.put(tenant, id);
            return true;
        }
    }

    private static String sqlState(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof java.sql.SQLException se && se.getSQLState() != null) {
                return se.getSQLState();
            }
        }
        return null;
    }

    /** Identity scopes read per statement; a pass pages through every scope, a page at a time. */
    static final int SCRATCH_SCOPE_LIMIT = 1000;

    /**
     * Removes the T1 identity scope ({@code session_id = identity:<id>}) of every identity whose record no longer
     * exists: a tombstone's scratch, or what a crash left between a tombstone's commit and its removal. A purged
     * seat keeps its record, so its scope is not an orphan to this sweep: a crash between the purge's commit and
     * the removal leaves it until the operator purges the seat again (the purge is repeatable, and removes the
     * scope each time). The scope is in {@code t1.scratch} under the {@code nexus.t1_tenant} setting and the
     * identity rows are under {@code nexus.tenant}, so each read and the delete are their own transaction. The
     * scopes are read in {@code session_id} order, {@link #SCRATCH_SCOPE_LIMIT} to a statement, from after the
     * last one read, so an orphan past the first page is reached in the same pass.
     */
    private int pruneOrphanScratch(String tenant, java.time.Duration statementTimeout) {
        int total = 0;
        String after = "";
        while (true) {
            String cursor = after;
            List<String> scopes = scope.withTenant(tenant, TenantScope.T1_TENANT_GUC, ctx -> {
                SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                return ctx.selectDistinct(SCRATCH.SESSION_ID).from(SCRATCH).where(SCRATCH.SESSION_ID.like("identity:%"))
                    .and(SCRATCH.SESSION_ID.gt(cursor)).orderBy(SCRATCH.SESSION_ID).limit(SCRATCH_SCOPE_LIMIT)
                    .fetch(SCRATCH.SESSION_ID);
            });
            if (scopes.isEmpty()) {
                return total;
            }
            after = scopes.get(scopes.size() - 1);
            List<String> ids = scopes.stream().map(s -> s.substring("identity:".length())).toList();
            java.util.Set<String> alive = scope.withTenant(tenant, ctx -> {
                SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                return new java.util.HashSet<>(ctx.select(IDENTITY_RECORDS.ID).from(IDENTITY_RECORDS)
                    .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.in(ids))
                    .fetch(IDENTITY_RECORDS.ID));
            });
            List<String> orphans = scopes.stream().filter(s -> !alive.contains(s.substring("identity:".length()))).toList();
            if (!orphans.isEmpty()) {
                int deleted = scope.withTenant(tenant, TenantScope.T1_TENANT_GUC, ctx -> {
                    SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                    return ctx.deleteFrom(SCRATCH).where(SCRATCH.SESSION_ID.in(orphans)).execute();
                });
                log.info("event=identity_scratch_pruned tenant={} scopes={} rows={}", tenant, orphans.size(), deleted);
                total += deleted;
            }
            if (scopes.size() < SCRATCH_SCOPE_LIMIT) {
                return total;
            }
        }
    }

    /**
     * Deletes binding rows older than the cutoff, never an identity's newest, {@code pruneBatch} rows a statement in
     * their own transaction, at most {@code pruneMaxBatches} statements a pass, so a large backlog progresses over
     * passes and no single statement outruns the sweep's statement timeout. Returns the rows deleted.
     */
    private int pruneBindings(String tenant, OffsetDateTime cutoff, java.time.Duration statementTimeout) {
        int total = 0;
        for (int batch = 0; batch < pruneMaxBatches; batch++) {
            int n = scope.withTenant(tenant, ctx -> {
                SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                var b = IDENTITY_BINDINGS.as("b");
                var newest = IDENTITY_BINDINGS.as("newest");
                var victims = ctx.select(b.TENANT_ID, b.IDENTITY_ID, b.SEQ).from(b)
                    .where(b.TENANT_ID.eq(tenant)).and(b.AT.lt(cutoff))
                    .and(b.SEQ.lt(DSL.field(DSL.select(DSL.max(newest.SEQ)).from(newest)
                        .where(newest.TENANT_ID.eq(b.TENANT_ID)).and(newest.IDENTITY_ID.eq(b.IDENTITY_ID)))))
                    .orderBy(b.AT, b.IDENTITY_ID, b.SEQ).limit(pruneBatch);
                return ctx.deleteFrom(IDENTITY_BINDINGS)
                    .where(DSL.row(IDENTITY_BINDINGS.TENANT_ID, IDENTITY_BINDINGS.IDENTITY_ID, IDENTITY_BINDINGS.SEQ).in(victims))
                    .execute();
            });
            total += n;
            if (n < pruneBatch) {
                break;
            }
        }
        return total;
    }

    /** Deletes session-index rows that no binding row of their identity names any more, batched like the bindings. */
    private int pruneSessions(String tenant, java.time.Duration statementTimeout) {
        int total = 0;
        for (int batch = 0; batch < pruneMaxBatches; batch++) {
            int n = scope.withTenant(tenant, ctx -> {
                SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                var s = IDENTITY_SESSIONS.as("s");
                var victims = ctx.select(s.TENANT_ID, s.SESSION_ID).from(s).where(s.TENANT_ID.eq(tenant))
                    .andNotExists(DSL.selectOne().from(IDENTITY_BINDINGS)
                        .where(IDENTITY_BINDINGS.TENANT_ID.eq(s.TENANT_ID))
                        .and(IDENTITY_BINDINGS.IDENTITY_ID.eq(s.IDENTITY_ID))
                        .and(IDENTITY_BINDINGS.SESSION_ID.eq(s.SESSION_ID)))
                    .orderBy(s.AT, s.SESSION_ID).limit(pruneBatch);
                return ctx.deleteFrom(IDENTITY_SESSIONS)
                    .where(DSL.row(IDENTITY_SESSIONS.TENANT_ID, IDENTITY_SESSIONS.SESSION_ID).in(victims)).execute();
            });
            total += n;
            if (n < pruneBatch) {
                break;
            }
        }
        return total;
    }

    /**
     * Lapse is written lazily, when the engine reads a binding, so an identity that died and was never read has no
     * {@code lapsed} state for the 30-day rule to see. A delegated identity whose dispatcher died, or an ephemeral on a
     * host nothing lists, is exactly that, so the pass applies the lapses that are due on non-seat identities first.
     * Returns how many it wrote.
     */
    private int applyDueLapses(String tenant, OffsetDateTime now, java.time.Duration statementTimeout,
                                RowFailures failures) {
        List<String> ids = scope.withTenant(tenant, ctx -> {
            SweepBounds.applyStatementTimeout(ctx, statementTimeout);
            return ctx.select(IDENTITY_RECORDS.ID).from(IDENTITY_RECORDS)
                .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.KIND.ne("seat"))
                .and(IDENTITY_RECORDS.STATE.eq("live")).and(IDENTITY_RECORDS.LEASE.eq(IdentityEvidence.LEASED))
                .and(IDENTITY_RECORDS.LAST_RENEWAL.lt(now.minusSeconds(IdentityRows.LAPSE_SECONDS)))
                .orderBy(failures.afterTheLastGiveUp(), IDENTITY_RECORDS.ID).limit(PASS_LIMIT).fetch(IDENTITY_RECORDS.ID);
        });
        int lapsed = 0;
        for (String id : ids) {
            try {
                lapsed += scope.withTenant(tenant, ctx -> {
                    SweepBounds.applyStatementTimeout(ctx, statementTimeout);
                    IdentityRecordsRecord rec = IdentityRows.lockIfPresent(ctx, tenant, id);
                    // null: purged since the listing
                    return rec != null && IdentityRows.lapseIfDue(ctx, rec, now) ? 1 : 0;
                });
                failures.succeeded();
            } catch (RuntimeException e) {
                if (failures.failed(id, e)) {
                    break;
                }
            }
        }
        return lapsed;
    }

    /**
     * Ephemeral or delegated, and, 30 days ago or more: ended; or lapsed and recorded gone; or lapsed, for a delegated
     * identity or one with no {@code gone} verdict at all; or released ({@link #releasedBy}). A verdict recorded after
     * the lapse restarts an ephemeral's window at the verdict, whether it came inside the 30 days or after them but
     * before a pass removed the row. Only a {@code leased} binding lapses without a verdict
     * ({@link IdentityRows#lapseIfDue}), so a live holder is never eligible, and an unleased one only after it ended,
     * was recorded gone or was released.
     */
    private static org.jooq.Condition eligible(OffsetDateTime cutoff) {
        return IDENTITY_RECORDS.KIND.ne("seat").and(
            IDENTITY_RECORDS.STATE.eq("ended").and(IDENTITY_RECORDS.ENDED_AT.le(cutoff))
                .or(IDENTITY_RECORDS.STATE.eq("lapsed").and(
                    IDENTITY_RECORDS.GONE_AT.le(cutoff)
                        .or(IDENTITY_RECORDS.LAPSED_AT.le(cutoff)
                            .and(IDENTITY_RECORDS.KIND.eq("delegated").or(IDENTITY_RECORDS.GONE_AT.isNull())))))
                .or(releasedBy(cutoff)));
    }

    /**
     * An ephemeral nobody holds whose newest binding row is a {@code release} no later than {@code cutoff}. Both the
     * record and the row must say so: a held record is never matched, whatever its rows say.
     */
    private static org.jooq.Condition releasedBy(OffsetDateTime cutoff) {
        return IDENTITY_RECORDS.KIND.eq("ephemeral").and(IDENTITY_RECORDS.STATE.eq("unheld"))
            .and(DSL.exists(DSL.selectOne().from(IDENTITY_BINDINGS)
                .where(IDENTITY_BINDINGS.TENANT_ID.eq(IDENTITY_RECORDS.TENANT_ID))
                .and(IDENTITY_BINDINGS.IDENTITY_ID.eq(IDENTITY_RECORDS.ID))
                .and(IDENTITY_BINDINGS.SEQ.eq(IDENTITY_RECORDS.LAST_BINDING_SEQ))
                .and(IDENTITY_BINDINGS.EVENT.eq("release"))
                .and(IDENTITY_BINDINGS.AT.le(cutoff))));
    }
}
