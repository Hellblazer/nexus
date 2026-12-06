// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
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
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BiFunction;
import java.util.function.Supplier;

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

    /** The key of the advisory lock that serialises the reconcile notice of one subspace ({@link BoardTopicLock}'s two-key form). */
    public static String reconcileLockKey(String subspace) {
        return subspace + "/reconcile";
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
        Savepoint sp = ctx.connectionResult(c -> c.setSavepoint());
        Change current = null;
        try {
            for (Change c : changes) {
                if (!watches(c.project())) {
                    continue;
                }
                current = c;
                insert(ctx, within, tenant, c, false);
                posted.add(subspaceOf(c.project()));
            }
            ctx.connection(c -> c.releaseSavepoint(sp));
            return posted;
        } catch (TupleException | DataAccessException e) {
            ctx.connection(c -> c.rollback(sp));
            logFailed(tenant, current, e);
            return Set.of();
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

    private static void logFailed(String tenant, Change c, RuntimeException e) {
        String reason = (e.getClass().getSimpleName() + ": " + e.getMessage()).replace('\n', ' ').replace('\r', ' ');
        log.warn("event=memory_notice_failed tenant={} project={} op={} reason={}", tenant,
            c == null ? null : c.project(), c == null ? null : c.op().wire, reason);
    }
}
