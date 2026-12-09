// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.sql.Savepoint;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BiFunction;
import java.util.function.Supplier;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;

/**
 * RDR-264 Step 4: the engine's write notices for the T2 projects {@code threads} and {@code asks}. A write that changes
 * what a board reader sees posts one notice per changed title to {@code notice/memory/<project>}, from inside its own
 * transaction, as the last statements of that transaction, so a rolled-back write leaves no notice. The notice says which
 * title changed and how ({@code upsert}: re-read it; {@code delete}: it is gone from reads) and nothing else.
 *
 * <p>The caller passes the rows its own statements changed ({@link Change}, taken from their {@code RETURNING}) and the
 * transaction's {@link DSLContext}; {@link #post} writes the notices and answers the subspaces it wrote, and the caller
 * {@link #signal}s them once its transaction has committed.
 */
public final class MemoryNotices {

    private static final Logger log = LoggerFactory.getLogger(MemoryNotices.class);
    private static final ObjectMapper JSON = new ObjectMapper();
    /** {@code ts} as a notice shows it: ISO-8601 UTC with six fractional digits, the column's precision. */
    private static final DateTimeFormatter TS =
        DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'").withZone(ZoneOffset.UTC);
    /** The name of the notice template (the one {@code max_live_rows} count that skips its reconcile rows). */
    static final String NOTICE_TEMPLATE = "notice/memory/<project>";
    /** The projects a board reader watches. */
    private static final Set<String> PROJECTS = Set.of("threads", "asks");

    /** What a notice says about a title. */
    public enum Op {
        UPSERT("upsert"), DELETE("delete"), RECONCILE("reconcile");

        final String wire;

        Op(String wire) {
            this.wire = wire;
        }
    }

    /** One change a write made: {@code title} and {@code ts} are null for {@link Op#RECONCILE}. */
    public record Change(String project, String title, Op op, OffsetDateTime ts) {
    }

    /** A test seam, a no-op in production. */
    public interface Probe {
        /** Runs inside the savepoint, just before a notice insert; whatever it throws is handled as the insert's failure. */
        default void beforeInsert(DSLContext ctx, Change change) {
        }

        /** Runs after a subspace's first cap refusal, before its reconcile notice. */
        default void afterCapRefusal(String subspace) {
        }

        /** Runs when {@link #signal} wakes a subspace. */
        default void onSignal(String tenant, String subspace) {
        }
    }

    /** The longest a notice insert or a reconcile lock waits for a lock. */
    static final String LOCK_TIMEOUT = "2s";

    /** At most this many upsert and delete notices go to one subspace in one transaction. */
    public static final int WRITE_LIMIT = 500;

    private final Supplier<TupleRepository> tuples;
    private final Probe probe;

    /** {@code tuples} answers the tuple repository, or null when the engine runs with no tuple engine. */
    public MemoryNotices(Supplier<TupleRepository> tuples) {
        this(tuples, new Probe() { });
    }

    public MemoryNotices(Supplier<TupleRepository> tuples, Probe probe) {
        this.tuples = tuples;
        this.probe = probe;
    }

    /** No tuple engine: nothing is posted and nothing is signalled. */
    public static MemoryNotices none() {
        return new MemoryNotices(() -> null);
    }

    public static String subspaceOf(String project) {
        return "notice/memory/" + project;
    }

    /** True for a project a board reader watches. */
    public static boolean watches(String project) {
        return PROJECTS.contains(project);
    }

    /**
     * Posts a notice for each change to {@code threads} or {@code asks}, inside the caller's transaction {@code ctx}, and
     * returns the subspaces it wrote (empty when it wrote none). The notices go in under one savepoint, in the order
     * given, each stamped {@code clock_timestamp()} at its own insert.
     *
     * <p>A write posts at most {@link #WRITE_LIMIT} upsert and delete notices to one subspace. At the 501st the write stops
     * posting to that subspace, logs {@code event=memory_notice_cap reason=write_limit} once, and posts one {@code
     * reconcile} notice for the project in their place: the bound that keeps one write's notices, and the time they take
     * before the commit, small.
     *
     * <p>A subspace at its {@code max_live_rows} refuses a notice with {@link MaxLiveRowsExceededException}: that is not a
     * failure. The write stops posting to that subspace in this transaction, logs {@code event=memory_notice_cap
     * reason=cap} once, and posts one {@code reconcile} notice for the project in its place ({@link #reconcile}).
     *
     * <p>The whole call runs under {@code lock_timeout = 2s}: each notice insert and each reconcile lock waits at most that
     * long, and the caller's own setting is put back when the call returns. A caller whose {@code lock_timeout} is below 2 s
     * (0, which is no limit, included) runs the call at 2 s, and its own value is restored after.
     *
     * <p>This method catches exactly two things: a {@link TupleException} (the declared tuple refusals) and a database
     * error ({@link DataAccessException}), raised by a notice insert or by the {@link Probe}. Either one rolls back to
     * the savepoint (the notices of this call go with it), logs {@code event=memory_notice_failed}, and returns, so the
     * caller's write commits without its notice and is never refused for it. Anything else, a programming error such as
     * a {@link NullPointerException}, propagates and rolls the caller's write back.
     */
    public Set<String> post(DSLContext ctx, String tenant, List<Change> changes) {
        TupleRepository repo = tuples.get();
        if (repo == null || changes.stream().noneMatch(c -> watches(c.project()))) {
            return Set.of();
        }
        TupleWritesWithin within = new TupleWritesWithin(repo);
        Set<String> posted = new LinkedHashSet<>();
        Set<String> stopped = new LinkedHashSet<>();   // the projects whose subspace refused a notice: no more are posted to it
        Map<String, Integer> counts = new java.util.HashMap<>();   // upsert and delete notices posted to each project's subspace
        String prior = ctx.select(DSL.function("current_setting", String.class, DSL.val("lock_timeout"))).fetchOne(0, String.class);
        Savepoint sp = ctx.connectionResult(c -> c.setSavepoint());
        Change current = null;
        try {
            // The notice inserts wait on locks the write does not hold (a tuple_tenants refresh, a contended index page): a
            // write that has already done its work waits at most LOCK_TIMEOUT for each. An expiry is a failure of the notice
            // (the DataAccessException below), never of the write. The setting also bounds the reconcile locks after the loop,
            // and an expiry rolls it back with the savepoint.
            PgSession.setLocal(ctx, "lock_timeout", LOCK_TIMEOUT);
            for (Change c : changes) {
                if (!watches(c.project()) || stopped.contains(c.project())) {
                    continue;
                }
                if (counts.getOrDefault(c.project(), 0) >= WRITE_LIMIT) {
                    stopped.add(c.project());   // the 501st: one reconcile notice stands for the rest
                    logCap(tenant, c.project(), "write_limit");
                    continue;
                }
                current = c;
                try {
                    insert(ctx, within, tenant, c, false);
                    posted.add(subspaceOf(c.project()));
                    counts.merge(c.project(), 1, Integer::sum);
                } catch (MaxLiveRowsExceededException e) {
                    // Raised before the insert, so nothing is half written and the savepoint holds the notices so far.
                    stopped.add(c.project());
                    logCap(tenant, c.project(), "cap");
                    probe.afterCapRefusal(subspaceOf(c.project()));
                }
            }
            ctx.connection(c -> c.releaseSavepoint(sp));
        } catch (TupleException | DataAccessException e) {
            ctx.connection(c -> c.rollback(sp));
            logFailed(tenant, current, e);
            return Set.of();
        }
        for (String project : new TreeSet<>(stopped)) {   // sorted, so two writers that stop at once take the reconcile locks in one order
            if (reconcile(ctx, within, tenant, project)) {
                posted.add(subspaceOf(project));
            }
        }
        PgSession.setLocal(ctx, "lock_timeout", prior);   // SET LOCAL outlives a RELEASE SAVEPOINT: put the caller's setting back
        return posted;
    }

    /** The key of the advisory lock that serialises the reconcile notice of one subspace ({@link BoardTopicLock}'s two-key form). */
    public static String reconcileLockKey(String subspace) {
        return subspace + "/reconcile";
    }

    /** The {@code op} dimension of a notice is {@code reconcile}. */
    static Condition isReconcile() {
        return DSL.jsonbGetAttributeAsText(TUPLES.DIMS, "op").eq("reconcile");
    }

    /**
     * The live-row count of {@code max_live_rows} skips the reconcile rows, in the notice template only (no other template
     * has an {@code op} dimension), so the cap bounds the upsert and delete notices and a live reconcile row adds one.
     */
    static Condition countsTowardCap(String template) {
        return NOTICE_TEMPLATE.equals(template)
            ? DSL.coalesce(DSL.jsonbGetAttributeAsText(TUPLES.DIMS, "op"), "").ne("reconcile") : DSL.noCondition();
    }

    /**
     * One {@code reconcile} notice for the project, in its own savepoint: it takes {@code pg_advisory_xact_lock} on (tenant,
     * subspace, reconcile), deletes the live reconcile row, and inserts the new one, exempt from the cap, with a new nonce,
     * all under the {@code lock_timeout = 2s} that {@link #post} set for the whole call (post puts the caller's setting
     * back once the last reconcile is done). Two writers at the cap at once serialise on the lock, so at most one
     * reconcile row is live. A failure (the lock wait included) rolls back to the savepoint and is logged as {@code memory_notice_failed}; the
     * write is not refused. Answers whether the notice went in.
     */
    private boolean reconcile(DSLContext ctx, TupleWritesWithin within, String tenant, String project) {
        String subspace = subspaceOf(project);
        Change c = new Change(project, null, Op.RECONCILE, null);
        Savepoint sp = ctx.connectionResult(x -> x.setSavepoint());
        try {
            BoardTopicLock.lock(ctx, tenant, reconcileLockKey(subspace));   // under the 2 s bound post() set, through the insert below
            ctx.deleteFrom(TUPLES).where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq(subspace)).and(isReconcile()).execute();
            insert(ctx, within, tenant, c, true);
            ctx.connection(x -> x.releaseSavepoint(sp));
            return true;
        } catch (TupleException | DataAccessException e) {
            ctx.connection(x -> x.rollback(sp));
            logFailed(tenant, c, e);
            return false;
        }
    }

    /**
     * Runs {@code write} in one tenant-scoped transaction, hands it the list its statements fill with the rows they
     * changed, posts the notices of that list as the transaction's last statements, and, once the transaction has
     * committed, wakes the readers. The one place a memory write that owns its transaction posts and signals.
     */
    public <T> T inTransaction(TenantScope scope, String tenant,
                               BiFunction<DSLContext, List<Change>, T> write) {
        AtomicReference<Set<String>> wake = new AtomicReference<>(Set.of());
        T result = scope.withTenant(tenant, ctx -> {
            List<Change> changes = new ArrayList<>();
            T out = write.apply(ctx, changes);
            wake.set(post(ctx, tenant, changes));
            return out;
        });
        signal(tenant, wake.get());
        return result;
    }

    /** Wakes the readers parked on each subspace; call it after the transaction that posted them has committed. */
    public void signal(String tenant, Set<String> subspaces) {
        TupleRepository repo = tuples.get();
        if (repo == null) {
            return;
        }
        for (String subspace : subspaces) {
            repo.signalAvailable(tenant, subspace);
            probe.onSignal(tenant, subspace);
        }
    }

    private void insert(DSLContext ctx, TupleWritesWithin within, String tenant, Change c, boolean capExempt) {
        probe.beforeInsert(ctx, c);
        Field<OffsetDateTime> now = DSL.function("clock_timestamp", OffsetDateTime.class);
        within.outWithin(ctx, tenant, subspaceOf(c.project()), Map.of("project", c.project()),
            Map.of("op", c.op().wire), body(c), UUID.randomUUID().toString(), now, capExempt);
    }

    /** The notice body; a title too long for the body limit is replaced by {@code null} and {@code title_omitted}. */
    static String body(Change c) {
        String full = json(c, false);
        if (full.getBytes(StandardCharsets.UTF_8).length <= TupleLimits.MAX_BODY_BYTES) {
            return full;
        }
        return json(c, true);
    }

    private static String json(Change c, boolean omitTitle) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("project", c.project());
        body.put("title", omitTitle ? null : c.title());
        body.put("op", c.op().wire);
        body.put("ts", c.ts() == null ? null : TS.format(c.ts()));
        if (omitTitle) {
            body.put("title_omitted", true);
        }
        try {
            return JSON.writeValueAsString(body);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }

    private static void logCap(String tenant, String project, String reason) {
        log.warn("event=memory_notice_cap tenant={} project={} subspace={} reason={}", tenant, project, subspaceOf(project), reason);
    }

    private static void logFailed(String tenant, Change c, RuntimeException e) {
        String reason = (e.getClass().getSimpleName() + ": " + e.getMessage()).replace('\n', ' ').replace('\r', ' ');
        log.warn("event=memory_notice_failed tenant={} project={} op={} reason={}", tenant,
            c == null ? null : c.project(), c == null ? null : c.op().wire, reason);
    }
}
