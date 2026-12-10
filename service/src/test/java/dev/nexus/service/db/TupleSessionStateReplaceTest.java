// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.NexusService;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.jooq.types.DayToSecond;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.io.TempDir;
import org.testcontainers.containers.PostgreSQLContainer;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.db.TupleRepository.OutOutcome.CREATED;
import static dev.nexus.service.db.TupleRepository.OutOutcome.REPLACED;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatExceptionOfType;

/**
 * Bead nexus-9hs8z.2 (RDR-265 Phase 1 Step 2): a replace of a live row on a template that declares
 * {@code replace_restarts_clock} sets {@code created_at} and {@code expires_at} to the replace's own
 * clock, from one instant. The shipped {@code session/state} template is the subject; the unflagged
 * control is {@code probe-noclock/<room>}, a keys+nonce template that must keep today's behaviour.
 * Real Postgres, no mock of the tuple store.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TupleSessionStateReplaceTest {

    private static final String SUBSPACE = "session/state";
    private static final String NONCE = "state";
    private static final String SVC_ROLE = "svc_tuple_session_state_test";
    private static final String SVC_PASS = "svc_tuple_session_state_test_pass";
    private static final long RETENTION_S = 172_800;

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    TupleRepository repo;

    @BeforeAll
    void startAll(@TempDir Path extraTemplateDir) throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(8);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);
        Files.writeString(extraTemplateDir.resolve("probe-noclock.yaml"), """
                name: probe-noclock/<room>
                keys:
                  - id
                id_from: keys+nonce
                take:
                  enabled: false
                retention_seconds: 3600
                """, StandardCharsets.UTF_8);
        repo = new TupleRepository(new TenantScope(svcDs),
                TemplateRegistry.loadAtBoot(extraTemplateDir.toString(), null,
                        NexusService.SWEEP_INTERVAL_HOURS * 3600L));
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) {
            svcDs.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    @AfterEach
    void clearHook() {
        repo.testOnlyAtParkLoopTop = null;
    }

    // ── fixtures ─────────────────────────────────────────────────────────────

    private static String freshTenant() {
        return "tuple-tenant-session-state-" + UUID.randomUUID().toString().substring(0, 8);
    }

    private static Map<String, String> session(String name) {
        return Map.of("session", name);
    }

    private static String body(String name, String state) {
        return "{\"session\":\"" + name + "\",\"state\":\"" + state + "\"}";
    }

    private TupleRepository.OutResult post(String tenant, String name, String state, Long ttlSecondsOrNull) {
        return repo.outReplace(tenant, SUBSPACE, session(name), Map.of(), body(name, state), NONCE,
                ttlSecondsOrNull, null, null);
    }

    private <T> T admin(java.util.function.Function<DSLContext, T> f) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return f.apply(DSL.using(su, SQLDialect.POSTGRES));
        }
    }

    private record Clock(OffsetDateTime createdAt, OffsetDateTime expiresAt) {
    }

    private Clock clock(String tenant, byte[] id) throws Exception {
        return admin(ctx -> {
            var r = ctx.selectFrom(TUPLES).where(TUPLES.TENANT_ID.eq(tenant).and(TUPLES.ID.eq(id))).fetchOne();
            assertThat(r).as("the row exists").isNotNull();
            return new Clock(r.getCreatedAt(), r.getExpiresAt());
        });
    }

    /** Moves the row's clock back by {@code by}, as time passing would. */
    private void ageBy(String tenant, byte[] id, Duration by) throws Exception {
        DayToSecond interval = DayToSecond.valueOf(by);
        int n = admin(ctx -> ctx.update(TUPLES)
                .set(TUPLES.CREATED_AT, TUPLES.CREATED_AT.minus(interval))
                .set(TUPLES.EXPIRES_AT, TUPLES.EXPIRES_AT.minus(interval))
                .where(TUPLES.TENANT_ID.eq(tenant).and(TUPLES.ID.eq(id)))
                .execute());
        assertThat(n).isEqualTo(1);
    }

    private int liveRows(String tenant) throws Exception {
        return admin(ctx -> ctx.selectCount().from(TUPLES)
                .where(TUPLES.TENANT_ID.eq(tenant).and(TUPLES.SUBSPACE.eq(SUBSPACE))).fetchOne(0, Integer.class));
    }

    private static long seconds(OffsetDateTime from, OffsetDateTime to) {
        return Duration.between(from, to).toSeconds();
    }

    // ── 1: one live row per session ─────────────────────────────────────────

    @Test
    void twoPostsForOneSession_leaveOneLiveRow() {
        String tenant = freshTenant();
        var first = post(tenant, "s1", "working", null);
        var second = post(tenant, "s1", "waiting", null);

        assertThat(first.outcome()).isEqualTo(CREATED);
        assertThat(second.outcome()).isEqualTo(REPLACED);
        assertThat(second.id()).isEqualTo(first.id());
        var rows = repo.rdp(tenant, SUBSPACE, null, 10, null);
        assertThat(rows).as("one live row for the session").hasSize(1);
        assertThat(rows.get(0).body()).as("the second post's body").contains("waiting");
    }

    // ── 2: a parked wait with a since cursor wakes on the replace ───────────

    @Test
    void parkedWaitWithSinceAtThePriorCursor_wakesAndReturnsTheReplacedRow() throws Exception {
        String tenant = freshTenant();
        var first = post(tenant, "s2", "working", null);
        var seen = repo.rdp(tenant, SUBSPACE, null, 10, null).get(0);
        var cursor = new TupleRepository.ReadCursor(seen.createdAt(), seen.id());

        CountDownLatch parked = new CountDownLatch(1);
        repo.testOnlyAtParkLoopTop = parked::countDown;
        CompletableFuture<List<TupleRepository.TupleRow>> waiter = CompletableFuture.supplyAsync(
                () -> repo.rd(tenant, SUBSPACE, null, 10, cursor, 20));
        assertThat(parked.await(10, TimeUnit.SECONDS)).as("the wait parked on an empty answer").isTrue();
        assertThat(waiter.isDone()).as("nothing is newer than the cursor yet").isFalse();

        post(tenant, "s2", "waiting", null);

        var woken = waiter.get(15, TimeUnit.SECONDS);
        assertThat(woken).as("the replaced row, new to the cursor").hasSize(1);
        assertThat(woken.get(0).id()).isEqualTo(first.id());
        assertThat(woken.get(0).body()).contains("waiting");
        assertThat(woken.get(0).createdAt()).isAfter(seen.createdAt());
    }

    // ── 3: retention restarts from the replace, from one instant ────────────

    @Test
    void liveReplace_restartsCreatedAtAndExpiresAt_fromOneInstant() throws Exception {
        String tenant = freshTenant();
        var first = post(tenant, "s3", "working", null);
        Clock original = clock(tenant, first.id());
        ageBy(tenant, first.id(), Duration.ofHours(40));
        Clock aged = clock(tenant, first.id());
        assertThat(aged.createdAt()).isBefore(original.createdAt());

        var second = post(tenant, "s3", "waiting", null);

        assertThat(second.outcome()).isEqualTo(REPLACED);
        Clock after = clock(tenant, first.id());
        assertThat(after.createdAt()).as("created_at moved forward past the aged value").isAfter(aged.createdAt());
        assertThat(after.createdAt()).as("and past the first post's own stamp").isAfter(original.createdAt());
        assertThat(Duration.between(after.createdAt(), after.expiresAt()))
                .as("expires_at is the row's own created_at plus the template's 48 hours, one instant")
                .isEqualTo(Duration.ofSeconds(RETENTION_S));
        assertThat(after.expiresAt()).as("a clock that restarted is past the aged expiry")
                .isAfter(aged.expiresAt().plusHours(40));
    }

    // ── 3b: the stamp is clock_timestamp(), not the transaction's start stamp ─

    /**
     * A second connection holds the row's lock, the replace starts and blocks on its row select, and the lock is
     * released 300 ms after the replace is seen waiting. The replace's transaction began before that wait, so a
     * stamp from {@code now()} (the transaction start) is earlier than the instant the wait was seen; a stamp from
     * {@code clock_timestamp()} is taken after the release, at least 250 ms later. The instant is read from the
     * database's own clock, so the JVM and the container cannot disagree about it.
     */
    @Test
    void liveReplace_stampsFromTheStatementClock_notTheTransactionStart() throws Exception {
        String tenant = freshTenant();
        var first = post(tenant, "s3b", "working", null);

        OffsetDateTime seenWaiting;
        CompletableFuture<TupleRepository.OutResult> replace;
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            int locked = DSL.using(holder, SQLDialect.POSTGRES).selectOne().from(TUPLES)
                    .where(TUPLES.TENANT_ID.eq(tenant).and(TUPLES.ID.eq(first.id())))
                    .forUpdate().fetch().size();
            assertThat(locked).as("the holder locked the row").isEqualTo(1);
            replace = CompletableFuture.supplyAsync(() -> post(tenant, "s3b", "waiting", null));
            seenWaiting = awaitBlockedOnTheRowLock();
            Thread.sleep(300);
            assertThat(replace.isDone()).as("the replace is still blocked behind the holder's lock").isFalse();
            holder.commit();
        }

        assertThat(replace.get(15, TimeUnit.SECONDS).outcome()).isEqualTo(REPLACED);
        Clock after = clock(tenant, first.id());
        assertThat(Duration.between(seenWaiting, after.createdAt()))
                .as("created_at was taken after the lock was released, not at the transaction's start")
                .isGreaterThanOrEqualTo(Duration.ofMillis(250));
        assertThat(Duration.between(after.createdAt(), after.expiresAt())).isEqualTo(Duration.ofSeconds(RETENTION_S));
    }

    /**
     * Polls pg_stat_activity until a backend waits on a lock, then returns the database clock at that moment. It
     * polls on its own autocommit connection: inside the holder's open transaction pg_stat_activity is a snapshot
     * taken at the first read, and the wait would never show.
     */
    private OffsetDateTime awaitBlockedOnTheRowLock() throws Exception {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(15);
        var activity = DSL.table(DSL.name("pg_catalog", "pg_stat_activity"));
        var waitType = DSL.field(DSL.name("wait_event_type"), String.class);
        var state = DSL.field(DSL.name("state"), String.class);
        var pid = DSL.field(DSL.name("pid"), Integer.class);
        var query = DSL.field(DSL.name("query"), String.class);
        var now = DSL.function("clock_timestamp", SQLDataType.TIMESTAMPWITHTIMEZONE);
        try (Connection poll = pg.createConnection("")) {
            DSLContext ctx = DSL.using(poll, SQLDialect.POSTGRES);
            while (System.nanoTime() < deadline) {
                OffsetDateTime at = ctx.select(now).from(activity)
                        .where(waitType.eq("Lock")).and(state.eq("active"))
                        .and(pid.ne(DSL.function("pg_backend_pid", Integer.class)))
                        .and(query.likeIgnoreCase("%for update%"))
                        .limit(1).fetchOne(now);
                if (at != null) {
                    return at;
                }
                Thread.sleep(20);
            }
        }
        throw new AssertionError("no backend was seen waiting on the row lock within 15 seconds");
    }

    // ── 4: the caller's ttl_seconds wins over the retention ─────────────────

    @Test
    void liveReplaceWithTtlSeconds_expiresAtIsCreatedAtPlusTheTtl() throws Exception {
        String tenant = freshTenant();
        var first = post(tenant, "s4", "working", null);
        ageBy(tenant, first.id(), Duration.ofHours(40));

        post(tenant, "s4", "clear", 600L);

        Clock after = clock(tenant, first.id());
        assertThat(seconds(after.createdAt(), after.expiresAt())).isEqualTo(600);
        assertThat(Duration.between(after.createdAt(), after.expiresAt())).isEqualTo(Duration.ofSeconds(600));
    }

    // ── 5: an unflagged keys+nonce template keeps its clock ─────────────────

    @Test
    void unflaggedTemplate_liveReplaceLeavesCreatedAtAndExpiresAtAlone() throws Exception {
        String tenant = freshTenant();
        String room = "probe-noclock/r-" + UUID.randomUUID().toString().substring(0, 8);
        Map<String, String> keys = Map.of("id", "k");
        var first = repo.outReplace(tenant, room, keys, Map.of(), "one", NONCE, null, null, null);
        ageBy(tenant, first.id(), Duration.ofMinutes(10));
        Clock aged = clock(tenant, first.id());

        var second = repo.outReplace(tenant, room, keys, Map.of(), "two", NONCE, null, null, null);

        assertThat(second.outcome()).isEqualTo(REPLACED);
        assertThat(clock(tenant, first.id())).as("an unflagged live replace leaves the clock alone").isEqualTo(aged);
        assertThat(repo.rdp(tenant, room, null, 10, null).get(0).body()).isEqualTo("two");
    }

    // ── 6: a plain out with a changed body under the same nonce is refused ──

    @Test
    void plainOutWithAChangedBody_underTheSameNonce_isRefused() {
        String tenant = freshTenant();
        repo.out(tenant, SUBSPACE, session("s6"), Map.of(), body("s6", "working"), NONCE, null, null, null);

        assertThatExceptionOfType(NonceReuseConflictException.class)
                .isThrownBy(() -> repo.out(tenant, SUBSPACE, session("s6"), Map.of(), body("s6", "waiting"),
                        NONCE, null, null, null))
                .satisfies(e -> assertThat(e.httpStatus()).isEqualTo(409));
        assertThat(repo.rdp(tenant, SUBSPACE, null, 10, null).get(0).body()).contains("working");
    }

    // ── 7: the 300-row cap is per tenant ────────────────────────────────────

    @Test
    void capOf300LiveRows_refusesThe301st_andIsPerTenant() throws Exception {
        String tenant = freshTenant();
        for (int i = 0; i < 300; i++) {
            post(tenant, "cap-" + i, "working", null);
        }

        assertThatExceptionOfType(MaxLiveRowsExceededException.class)
                .isThrownBy(() -> post(tenant, "cap-300", "working", null))
                .satisfies(e -> {
                    assertThat(e.code()).isEqualTo("MaxLiveRowsExceeded");
                    assertThat(e.httpStatus()).isEqualTo(429);
                    assertThat(e.maxLiveRows()).isEqualTo(300);
                });
        assertThat(liveRows(tenant)).as("the 300 before it were accepted, the 301st wrote nothing").isEqualTo(300);
        assertThat(post(tenant, "cap-0", "waiting", null).outcome())
                .as("a replace of a live row is not a new row, so it is not refused").isEqualTo(REPLACED);

        String other = freshTenant();
        assertThat(post(other, "cap-0", "working", null).outcome())
                .as("a second tenant posts while the first is full").isEqualTo(CREATED);
    }
}
