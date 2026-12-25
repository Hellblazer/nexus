// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.http.IdentityTestEnv;
import dev.nexus.service.http.IdentityTestEnv.Resp;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.Duration;
import java.time.Instant;
import java.util.Map;

import static dev.nexus.service.http.IdentityTestEnv.ev;
import static dev.nexus.service.http.IdentityTestEnv.verdictOf;
import static dev.nexus.service.http.IdentityTestEnv.with;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_ALIASES;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_BINDINGS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_COUNTERS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_RECORDS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_WORK;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-253 Step 1 (nexus-hczdo.1.1): retention, on a clock the test sets. Ephemeral and delegated identities are
 * tombstoned 30 days after they end, or after 30 days lapsed (from the {@code gone} verdict when there is one);
 * seats are never tombstoned; a seat's binding rows go after 180 days but never its newest; the counter keeps its
 * numbers. The board entries and tuples are fixtures: no client writes the identity line until RDR-253 Step 5.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class IdentityRetentionTest {

    static final Instant T0 = Instant.parse("2026-11-16T12:00:00Z");

    IdentityTestEnv env;

    @BeforeAll
    void up() throws Exception {
        env = IdentityTestEnv.start();
    }

    @AfterAll
    void down() throws Exception {
        env.close();
    }

    private String ephemeral(String t, String sid, int pid, Map<String, Object> extra) {
        Resp r = env.post(t, "", Map.of("kind", "ephemeral", "created_by", "session",
            "bind", with(ev(sid, pid, 10_000L + pid), extra.isEmpty() ? new Object[0] : flatten(extra))));
        assertThat(r.status()).isEqualTo(200);
        return r.str("id");
    }

    private static Object[] flatten(Map<String, Object> m) {
        return m.entrySet().stream().flatMap(e -> java.util.stream.Stream.of(e.getKey(), e.getValue())).toArray();
    }

    private int count(String t, org.jooq.Table<?> table, org.jooq.Field<String> col) {
        return env.rows(t, table, col);
    }

    @Test
    void anEndedEphemeralIsTombstonedAtThirtyDaysWithEverythingItOwned() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = ephemeral(t, "e1", 1, Map.of());
        String keep = ephemeral(t, "e2", 2, Map.of());
        env.bind(t, id, "clear", 1, Map.of("session_id", "e1b"));
        env.bind(t, id, "end", 1, Map.of());
        env.putThreadsEntry(t, "scratch42 (" + id + ")", id);
        env.putThreadsEntry(t, "kept entry", keep);
        env.putThreadsEntry(t, "no identity", null);
        env.putTuple(t, "mailbox/" + id);
        env.putTuple(t, "mailbox/" + keep);
        for (String who : new String[] {id, keep}) {
            env.seedMembership(t, who, "crew", "leader"); // one of them has ended: the route would refuse it
            assertThat(env.post(t, "/" + who + "/work", Map.of("kind", "worktree", "ref", "/tmp/wt-" + who, "state", "running")).status()).isEqualTo(200);
        }

        env.clock.set(T0.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(200);

        env.clock.set(T0.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(404);
        assertThat(env.get(t, "/sessions/e1").status()).as("its session index rows").isEqualTo(404);
        assertThat(env.get(t, "/sessions/e1b").status()).isEqualTo(404);
        assertThat(env.threadsTitles(t)).containsExactly("kept entry", "no identity");
        assertThat(env.tupleCount(t, "mailbox/" + id)).as("mailbox").isZero();
        assertThat(env.tupleCount(t, "mailbox/" + keep)).as("mailbox of another identity").isEqualTo(1);
        assertThat(env.get(t, "/" + keep + "/work").list("work")).as("the other identity's work stays").hasSize(1);
        assertThat(env.rows(t, IDENTITY_WORK, IDENTITY_WORK.TENANT_ID)).as("the tombstone took its work").isEqualTo(1);
        assertThat(env.get(t, "/" + keep).status()).isEqualTo(200);
        assertThat(env.get(t, "/groups/crew").list("members")).extracting(m -> m.get("identity")).as("the tombstone took its memberships").containsExactly(keep);
        assertThat(count(t, IDENTITY_BINDINGS, IDENTITY_BINDINGS.TENANT_ID)).as("only the other identity's rows are left: its start and the lapse the pass applied").isEqualTo(2);
        var audit = env.audit(t, "identity_tombstone");
        assertThat(audit).hasSize(1);
        assertThat(audit.get(0).get(0)).isEqualTo("engine");
        assertThat(audit.get(0).get(1)).contains(id).contains("board_entries").contains("\"ended_at\":\"" + T0 + "\"")
            .as("only a released identity has a release time").contains("\"released_at\":null");
        // A second pass finds nothing more.
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(count(t, IDENTITY_COUNTERS, IDENTITY_COUNTERS.TENANT_ID)).as("the counter stays").isEqualTo(1);
    }

    @Test
    void anIdentityLapsedWithItsHolderGoneIsTombstonedThirtyDaysAfterTheGoneRow() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String gone = ephemeral(t, "g1", 3, Map.of());
        String unleased = ephemeral(t, "g3", 5, Map.of("lease", "unleased"));
        env.clock.set(T0.plusSeconds(1000));
        assertThat(env.post(t, "/" + gone + "/gone", Map.of("expected_generation", 1,
            "holder_gone", verdictOf(ev("g1", 3, 10_003L)))).status()).isEqualTo(200);
        assertThat(env.post(t, "/" + unleased + "/gone", Map.of("expected_generation", 1,
            "holder_gone", verdictOf(ev("g3", 5, 10_005L)))).status()).isEqualTo(200);

        env.clock.set(T0.plusSeconds(1000).plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(T0.plusSeconds(1000).plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 2);
        assertThat(env.get(t, "/" + gone).status()).isEqualTo(404);
        assertThat(env.get(t, "/" + unleased).status()).isEqualTo(404);
    }

    /** Sam, 2026-12-24 (nexus-fban1): no verdict is needed, the lapse starts the same 30-day window a gone row has. */
    @Test
    void aLeasedEphemeralLapsedWithNoGoneVerdictIsTombstonedThirtyDaysAfterItLapsed() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = ephemeral(t, "s1", 4, Map.of());
        env.putTuple(t, "mailbox/" + id);
        Instant lapsed = T0.plusSeconds(300);
        // Nothing reads it, so the pass applies the lapse itself, dated when it was due and not when it ran.
        env.clock.set(lapsed.plus(Duration.ofDays(29)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(env.get(t, "/" + id).str("state")).isEqualTo("lapsed");
        env.clock.set(lapsed.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(200);

        env.clock.set(lapsed.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(404);
        assertThat(env.get(t, "/sessions/s1").status()).as("its session index row").isEqualTo(404);
        assertThat(env.tupleCount(t, "mailbox/" + id)).as("mailbox").isZero();
        assertThat(env.audit(t, "identity_tombstone")).hasSize(1);
        assertThat(env.audit(t, "identity_tombstone").get(0).get(1)).as("the audit row says which rule: a lapse, no verdict")
            .contains("\"lapsed_at\":\"" + lapsed + "\"").contains("\"gone_at\":null").contains("\"released_at\":null");
        // A holder that wakes now finds no identity: its renewal and its start are refused, so it binds a new one.
        assertThat(env.post(t, "/" + id + "/renew", Map.of("generation", 1)).status()).isEqualTo(404);
        assertThat(env.post(t, "/" + id + "/bind", Map.of("event", "start", "expected_generation", 1,
            "evidence", ev("s1", 4, 10_004L))).status()).isEqualTo(404);
    }

    @Test
    void aGoneVerdictRecordedAfterTheLapseStartsTheThirtyDaysAtTheVerdict() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = ephemeral(t, "v1", 6, Map.of());
        Instant lapsed = T0.plusSeconds(300);
        Instant verdict = lapsed.plus(Duration.ofDays(20));
        env.clock.set(verdict);
        assertThat(env.post(t, "/" + id + "/gone", Map.of("expected_generation", 1,
            "holder_gone", verdictOf(ev("v1", 6, 10_006L)))).status()).isEqualTo(200);
        env.clock.set(lapsed.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).as("a gone row is timed from its verdict").containsEntry("tombstoned", 0);
        env.clock.set(verdict.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(verdict.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.audit(t, "identity_tombstone").get(0).get(1)).contains("\"gone_at\":\"" + verdict + "\"")
            .contains("\"lapsed_at\":\"" + lapsed + "\"");
    }

    /** The row is already past its 30 days, but no pass has run yet: the verdict still moves it to the gone rule. */
    @Test
    void aGoneVerdictRecordedAfterTheThirtyDaysButBeforeAPassStartsThemAgain() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = ephemeral(t, "l1", 11, Map.of());
        Instant verdict = T0.plusSeconds(300).plus(Duration.ofDays(31));
        env.clock.set(verdict);
        assertThat(env.post(t, "/" + id + "/gone", Map.of("expected_generation", 1,
            "holder_gone", verdictOf(ev("l1", 11, 10_011L)))).status()).isEqualTo(200);
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(verdict.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(verdict.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
    }

    private void release(String t, String id, String sid, int pid) {
        assertThat(env.bind(t, id, "release", 1, ev(sid, pid, 10_000L + pid)).status()).isEqualTo(200);
    }

    /** Sam, 2026-12-25 (nexus-fban1): a released ephemeral goes 30 days after its release, not after its creation. */
    @Test
    void aReleasedEphemeralIsTombstonedThirtyDaysAfterItsRelease() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = ephemeral(t, "n1", 10, Map.of());
        String desktop = ephemeral(t, "n2", 35, Map.of("lease", "unleased"));
        env.putTuple(t, "mailbox/" + id);
        Instant released = T0.plusSeconds(200);
        env.clock.set(released);
        release(t, id, "n1", 10);

        env.clock.set(released.plus(Duration.ofDays(29)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(released.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(env.get(t, "/" + id).str("state")).isEqualTo("unheld");
        Resp refused = env.post(t, "/" + id + "/purge", Map.of("operator", true));
        assertThat(refused.status()).as("purge still refuses it").isEqualTo(409);
        assertThat(refused.error()).isEqualTo("identity_unheld");

        env.clock.set(released.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(404);
        assertThat(env.get(t, "/sessions/n1").status()).as("its session index row").isEqualTo(404);
        assertThat(env.tupleCount(t, "mailbox/" + id)).as("mailbox").isZero();
        assertThat(env.audit(t, "identity_tombstone")).hasSize(1);
        assertThat(env.audit(t, "identity_tombstone").get(0).get(0)).isEqualTo("engine");
        assertThat(env.audit(t, "identity_tombstone").get(0).get(1)).contains(id).contains("\"state\":\"unheld\"")
            .contains("\"released_at\":\"" + released + "\"");

        // An unleased Claude Desktop ephemeral never lapses and is never released, so no rule reaches it.
        env.clock.set(T0.plus(Duration.ofDays(400)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(env.get(t, "/" + desktop).str("state")).isEqualTo("live");
    }

    @Test
    void aReleasedEphemeralTakenUpAgainForgetsTheEarlierRelease() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String again = ephemeral(t, "y1", 36, Map.of());
        String stays = ephemeral(t, "y2", 37, Map.of());
        release(t, again, "y1", 36);
        release(t, stays, "y2", 37);
        env.clock.set(T0.plus(Duration.ofDays(29)));
        assertThat(env.bind(t, again, "resume", 1, ev("y1b", 38, 10_038L)).status()).isEqualTo(200);
        assertThat(env.bind(t, stays, "resume", 1, with(ev("y2b", 39, 10_039L), "lease", "unleased")).status()).isEqualTo(200);
        env.clock.set(T0.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);

        Instant released = T0.plus(Duration.ofDays(39));
        env.clock.set(released);
        assertThat(env.bind(t, again, "release", 2, ev("y1b", 38, 10_038L)).status()).isEqualTo(200);
        env.clock.set(released.plus(Duration.ofDays(1)));
        assertThat(env.repo.runRetention(t)).as("the release of day 0 no longer counts").containsEntry("tombstoned", 0);
        env.clock.set(released.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(released.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.get(t, "/" + again).status()).isEqualTo(404);
        env.clock.set(T0.plus(Duration.ofDays(400)));
        assertThat(env.repo.runRetention(t)).as("taken up unleased, held for good").containsEntry("tombstoned", 0);
        assertThat(env.get(t, "/" + stays).str("state")).isEqualTo("live");
    }

    /** The record and its newest binding row must both say released: a row that only one of them calls so is kept. */
    @Test
    void anIdentityOnlyTheRecordOrOnlyTheLogCallsReleasedIsKept() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String held = ephemeral(t, "z1", 40, Map.of("lease", "unleased"));
        String unlogged = ephemeral(t, "z2", 41, Map.of("lease", "unleased"));
        release(t, held, "z1", 40);
        setState(t, held, "live");
        setState(t, unlogged, "unheld");
        env.clock.set(T0.plus(Duration.ofDays(400)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0).containsEntry("failed", 0);
        assertThat(storedState(t, held)).isEqualTo("live");
        assertThat(storedState(t, unlogged)).isEqualTo("unheld");
    }

    private void setState(String tenant, String id, String state) {
        env.scope.withTenant(tenant, ctx -> ctx.update(IDENTITY_RECORDS).set(IDENTITY_RECORDS.STATE, state)
            .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.eq(id)).execute());
    }

    @Test
    void aReleasedSeatIsNeverRemoved() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String seat = env.createSeat(t, "freedseat");
        assertThat(env.bind(t, seat, "start", 0, ev("m1", 42, 10_042L)).status()).isEqualTo(200);
        release(t, seat, "m1", 42);
        env.clock.set(T0.plus(Duration.ofDays(400)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0).containsEntry("failed", 0);
        assertThat(env.get(t, "/" + seat).str("state")).isEqualTo("unheld");
    }

    /**
     * The pass listed the identity as released; a transaction holding its row takes it up before the pass can lock it.
     * The second case releases it again in that same transaction, so the record still says unheld but its newest row is
     * one the listing's snapshot never saw.
     */
    @Test
    void anIdentityTakenUpWhileThePassWaitsForItsRowIsKept() throws Exception {
        for (boolean releasedAgain : new boolean[] {false, true}) {
            String t = IdentityTestEnv.freshTenant();
            env.clock.set(T0);
            String id = ephemeral(t, "p1", 43, Map.of());
            release(t, id, "p1", 43);
            Instant now = T0.plus(Duration.ofDays(31));
            env.clock.set(now);
            var taken = new java.util.concurrent.CountDownLatch(1);
            var commit = new java.util.concurrent.CountDownLatch(1);
            Thread taker = Thread.ofVirtual().start(() -> env.scope.withTenant(t, ctx -> {
                int seq = ctx.selectFrom(IDENTITY_RECORDS)
                    .where(IDENTITY_RECORDS.TENANT_ID.eq(t)).and(IDENTITY_RECORDS.ID.eq(id)).forUpdate()
                    .fetchSingle().getLastBindingSeq();
                appendRow(ctx, t, id, ++seq, "resume", now);
                if (releasedAgain) {
                    appendRow(ctx, t, id, ++seq, "release", now);
                }
                ctx.update(IDENTITY_RECORDS).set(IDENTITY_RECORDS.STATE, releasedAgain ? "unheld" : "live")
                    .set(IDENTITY_RECORDS.LAST_BINDING_SEQ, seq)
                    .where(IDENTITY_RECORDS.TENANT_ID.eq(t)).and(IDENTITY_RECORDS.ID.eq(id)).execute();
                taken.countDown();
                try {
                    commit.await();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
                return null;
            }));
            assertThat(taken.await(30, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            var pass = java.util.concurrent.CompletableFuture.supplyAsync(() -> env.repo.runRetention(t));
            try {
                // The table name only: the server cuts a long statement's text before its "for update".
                assertThat(PgActivityProbe.waitsOnALock(env.pg, "%identity_records%"))
                    .as("the pass is waiting for the row").isTrue();
            } finally {
                commit.countDown();
                taker.join();
            }
            assertThat(pass.get(30, java.util.concurrent.TimeUnit.SECONDS))
                .as("released again: %s", releasedAgain).containsEntry("tombstoned", 0).containsEntry("failed", 0);
            assertThat(storedState(t, id)).isEqualTo(releasedAgain ? "unheld" : "live");
        }
    }

    private static void appendRow(org.jooq.DSLContext ctx, String tenant, String id, int seq, String event, Instant at) {
        ctx.insertInto(IDENTITY_BINDINGS)
            .set(IDENTITY_BINDINGS.TENANT_ID, tenant).set(IDENTITY_BINDINGS.IDENTITY_ID, id)
            .set(IDENTITY_BINDINGS.SEQ, seq).set(IDENTITY_BINDINGS.EVENT, event)
            .set(IDENTITY_BINDINGS.GENERATION, 1)
            .set(IDENTITY_BINDINGS.AT, java.time.OffsetDateTime.ofInstant(at, java.time.ZoneOffset.UTC)).execute();
    }

    /** 200 is {@code IdentityRetention.PASS_LIMIT}: the released rows share the tombstone step's cap. */
    @Test
    void aPassRemovesAtMostTwoHundredReleasedEphemerals() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        for (int i = 0; i < 201; i++) {
            release(t, ephemeral(t, "cap" + i, 1000 + i, Map.of()), "cap" + i, 1000 + i);
        }
        env.clock.set(T0.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 200);
        assertThat(env.audit(t, "identity_tombstone")).hasSize(200);
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.audit(t, "identity_tombstone")).hasSize(201);
    }

    /**
     * A row that cannot be removed: an alias, which only a seat has, holds the record by a foreign key that does not
     * cascade. Three such rows here, never three in a row, so the pass skips each and goes on.
     */
    @Test
    void aRowThatCannotBeRemovedIsSkippedAndThePassGoesOn() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String bad1 = ephemeral(t, "f1", 12, Map.of());
        String bad2 = ephemeral(t, "f2", 13, Map.of());
        String good1 = ephemeral(t, "f3", 14, Map.of());
        String bad3 = ephemeral(t, "f4", 15, Map.of());
        String good2 = ephemeral(t, "f5", 16, Map.of());
        assertThat(java.util.List.of(bad1, bad2, good1, bad3, good2)).as("the pass takes them in this order").isSorted();
        for (String id : java.util.List.of(bad1, bad2, bad3)) {
            pin(t, id);
        }
        env.putTuple(t, "mailbox/" + bad1);
        env.clock.set(T0.plus(Duration.ofDays(200)));

        Map<String, Integer> pass = env.repo.runRetention(t);
        assertThat(pass).containsEntry("failed", 3).containsEntry("tombstoned", 2);
        assertThat(pass.get("bindings_pruned")).as("the prunes ran").isPositive();
        assertThat(env.get(t, "/" + good2).status()).isEqualTo(404);
        assertThat(env.get(t, "/" + bad1).status()).as("rolled back whole").isEqualTo(200);
        assertThat(env.tupleCount(t, "mailbox/" + bad1)).isEqualTo(1);
        assertThat(env.audit(t, "identity_tombstone")).hasSize(2);

        unpin(t);
        assertThat(env.repo.runRetention(t)).as("left for the next pass").containsEntry("failed", 0).containsEntry("tombstoned", 3);
    }

    @Test
    void threeRowsFailingInARowStopTheRemovalsAndTheNextPassStartsAfterThem() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        java.util.List<String> bad = java.util.List.of(ephemeral(t, "h1", 17, Map.of()), ephemeral(t, "h2", 18, Map.of()),
            ephemeral(t, "h3", 19, Map.of()));
        String good = ephemeral(t, "h4", 20, Map.of());
        assertThat(java.util.List.of(bad.get(0), bad.get(1), bad.get(2), good)).isSorted();
        bad.forEach(id -> pin(t, id));
        env.clock.set(T0.plus(Duration.ofDays(200)));

        assertThatThrownBy(() -> env.repo.runRetention(t)).hasStackTraceContaining("identity_aliases_identity_fk");
        assertThat(env.get(t, "/" + good).status()).as("the removals stopped before it").isEqualTo(200);
        assertThat(env.audit(t, "identity_tombstone")).isEmpty();

        // The three still fail: the next pass takes the one after them first, then gives up on them again.
        assertThatThrownBy(() -> env.repo.runRetention(t)).hasStackTraceContaining("identity_aliases_identity_fk");
        assertThat(env.get(t, "/" + good).status()).isEqualTo(404);
        assertThat(env.audit(t, "identity_tombstone")).hasSize(1);

        unpin(t);
        assertThat(env.repo.runRetention(t)).containsEntry("failed", 0).containsEntry("tombstoned", 3);
    }

    /** The tenant reset route's evictor: tenant X's next pass starts at the first id again; tenant Y's does not. */
    @Test
    void evictingATenantForgetsWhereItsRemovalsStoppedAndNoOneElses() {
        env.clock.set(T0);
        java.util.List<String> tenants = java.util.List.of(IdentityTestEnv.freshTenant(), IdentityTestEnv.freshTenant());
        java.util.List<String> goods = new java.util.ArrayList<>();
        for (String t : tenants) {
            java.util.List<String> bad = java.util.List.of(ephemeral(t, "x1", 31, Map.of()),
                ephemeral(t, "x2", 32, Map.of()), ephemeral(t, "x3", 33, Map.of()));
            goods.add(ephemeral(t, "x4", 34, Map.of()));
            bad.forEach(id -> pin(t, id));
        }
        env.clock.set(T0.plus(Duration.ofDays(200)));
        tenants.forEach(t -> assertThatThrownBy(() -> env.repo.runRetention(t)).hasStackTraceContaining("identity_aliases"));

        assertThat(env.repo.evictRetentionTenant(tenants.get(0))).isEqualTo(1);
        tenants.forEach(t -> assertThatThrownBy(() -> env.repo.runRetention(t)).hasStackTraceContaining("identity_aliases"));
        assertThat(env.get(tenants.get(0), "/" + goods.get(0)).status()).as("evicted: from the start").isEqualTo(200);
        assertThat(env.get(tenants.get(1), "/" + goods.get(1)).status()).as("kept: after the stop").isEqualTo(404);
    }

    /**
     * Another transaction holds the row lock of the first identity, so its statement runs into the statement timeout: in
     * the removal when its lapse is already written, in the lapse when it is not. Either stops that step at once, and the
     * next pass starts after that identity.
     */
    @Test
    void aStatementTimeoutStopsTheStepAtOnceAndTheNextPassStartsAfterThatIdentity() throws Exception {
        for (boolean lapsedBefore : new boolean[] {true, false}) {
            String t = IdentityTestEnv.freshTenant();
            env.clock.set(T0);
            String held = ephemeral(t, "k1", 21, Map.of());
            String good = ephemeral(t, "k2", 22, Map.of());
            assertThat(java.util.List.of(held, good)).isSorted();
            env.clock.set(T0.plus(Duration.ofDays(200)));
            if (lapsedBefore) {   // a read writes the lapse that is due
                assertThat(env.get(t, "/" + held).str("state")).isEqualTo("lapsed");
                assertThat(env.get(t, "/" + good).str("state")).isEqualTo("lapsed");
            }
            String before = storedState(t, good);
            try (var lock = holdRow(t, held)) {
                assertThatThrownBy(() -> env.repo.runRetention(t, Duration.ofMillis(500)))
                    .hasStackTraceContaining("statement timeout");
                assertThat(storedState(t, good)).as("not reached, lapsed before: %s", lapsedBefore).isEqualTo(before);

                assertThatThrownBy(() -> env.repo.runRetention(t, Duration.ofMillis(500)))
                    .hasStackTraceContaining("statement timeout");
                assertThat(storedState(t, good)).as("reached first, lapsed before: %s", lapsedBefore).isNull();
            }
            assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
            assertThat(storedState(t, held)).isNull();
        }
    }

    @Test
    void aLapseStepThatGivesUpStillLetsTheRemovalsRun() throws Exception {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String held = ephemeral(t, "q1", 23, Map.of());
        String due = ephemeral(t, "q2", 24, Map.of());
        env.clock.set(T0.plus(Duration.ofDays(200)));
        assertThat(env.get(t, "/" + due).str("state")).isEqualTo("lapsed");
        try (var lock = holdRow(t, held)) {
            assertThatThrownBy(() -> env.repo.runRetention(t, Duration.ofMillis(500)))
                .hasStackTraceContaining("statement timeout");
            assertThat(storedState(t, due)).isNull();
        }
    }

    /** A binding row already sits at the number the lapse would write, so the lapse fails on the log's primary key. */
    @Test
    void aRowWhoseLapseCannotBeWrittenIsSkippedAndThePassGoesOn() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String bad = ephemeral(t, "b1", 25, Map.of());
        String good = ephemeral(t, "b2", 26, Map.of());
        assertThat(java.util.List.of(bad, good)).isSorted();
        takeNextBindingNumber(t, bad);
        env.clock.set(T0.plus(Duration.ofDays(200)));

        assertThat(env.repo.runRetention(t)).containsEntry("failed", 1).containsEntry("tombstoned", 1);
        assertThat(storedState(t, good)).isNull();
        assertThat(storedState(t, bad)).as("rolled back whole").isEqualTo("live");
    }

    /** Two lapses that fail and then one removal that fails: three in a row only if the steps shared a count. */
    @Test
    void eachStepCountsItsOwnFailuresInARow() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String lapse1 = ephemeral(t, "c1", 27, Map.of());
        String lapse2 = ephemeral(t, "c2", 28, Map.of());
        String pinned = ephemeral(t, "c3", 29, Map.of());
        String good = ephemeral(t, "c4", 30, Map.of());
        assertThat(java.util.List.of(lapse1, lapse2, pinned, good)).isSorted();
        takeNextBindingNumber(t, lapse1);
        takeNextBindingNumber(t, lapse2);
        pin(t, pinned);
        env.clock.set(T0.plus(Duration.ofDays(200)));

        assertThat(env.repo.runRetention(t)).containsEntry("failed", 3).containsEntry("tombstoned", 1);
        assertThat(storedState(t, good)).isNull();
    }

    private void takeNextBindingNumber(String tenant, String id) {
        env.scope.withTenant(tenant, ctx -> {
            int last = ctx.select(IDENTITY_RECORDS.LAST_BINDING_SEQ).from(IDENTITY_RECORDS)
                .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.eq(id))
                .fetchSingle(IDENTITY_RECORDS.LAST_BINDING_SEQ);
            return ctx.insertInto(IDENTITY_BINDINGS)
                .set(IDENTITY_BINDINGS.TENANT_ID, tenant).set(IDENTITY_BINDINGS.IDENTITY_ID, id)
                .set(IDENTITY_BINDINGS.SEQ, last + 1).set(IDENTITY_BINDINGS.EVENT, "start")
                .set(IDENTITY_BINDINGS.GENERATION, 1)
                .set(IDENTITY_BINDINGS.AT, java.time.OffsetDateTime.ofInstant(T0, java.time.ZoneOffset.UTC)).execute();
        });
    }

    /** The record's state as stored (a read through the API would write a lapse that is due); null when removed. */
    private String storedState(String tenant, String id) {
        return env.scope.withTenant(tenant, ctx -> ctx.select(IDENTITY_RECORDS.STATE).from(IDENTITY_RECORDS)
            .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.eq(id))
            .fetchOne(IDENTITY_RECORDS.STATE));
    }

    private RowHeld holdRow(String tenant, String id) throws InterruptedException {
        var locked = new java.util.concurrent.CountDownLatch(1);
        var release = new java.util.concurrent.CountDownLatch(1);
        Thread holder = Thread.ofVirtual().start(() -> env.scope.withTenant(tenant, ctx -> {
            ctx.selectFrom(IDENTITY_RECORDS)
                .where(IDENTITY_RECORDS.TENANT_ID.eq(tenant)).and(IDENTITY_RECORDS.ID.eq(id)).forUpdate().fetch();
            locked.countDown();
            try {
                release.await();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            return null;
        }));
        assertThat(locked.await(30, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
        return new RowHeld(holder, release);
    }

    /** Another transaction holding one identity's row lock until closed. */
    private record RowHeld(Thread thread, java.util.concurrent.CountDownLatch release) implements AutoCloseable {
        @Override
        public void close() throws InterruptedException {
            release.countDown();
            thread.join();
        }
    }

    private void pin(String tenant, String id) {
        env.scope.withTenant(tenant, ctx -> ctx.insertInto(IDENTITY_ALIASES)
            .set(IDENTITY_ALIASES.TENANT_ID, tenant).set(IDENTITY_ALIASES.NAME, "pin-" + id)
            .set(IDENTITY_ALIASES.IDENTITY_ID, id).set(IDENTITY_ALIASES.STATE, "retired")
            .set(IDENTITY_ALIASES.SINCE, java.time.OffsetDateTime.ofInstant(T0, java.time.ZoneOffset.UTC)).execute());
    }

    private void unpin(String tenant) {
        env.scope.withTenant(tenant, ctx -> ctx.deleteFrom(IDENTITY_ALIASES)
            .where(IDENTITY_ALIASES.TENANT_ID.eq(tenant)).execute());
    }

    @Test
    void aRenewingEphemeralAndAnUnleasedOneThatNeverRenewsAreNeverTombstoned() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String unleased = ephemeral(t, "u1", 7, Map.of("lease", "unleased"));
        String running = ephemeral(t, "r1", 8, Map.of());
        for (int days = 25; days <= 400; days += 25) {
            // It lapses between these renewals and each one revives it, so no lapse is ever 30 days old.
            env.clock.set(T0.plus(Duration.ofDays(days)));
            assertThat(env.post(t, "/" + running + "/renew", Map.of("generation", 1)).status()).isEqualTo(200);
            assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        }
        assertThat(env.get(t, "/" + running).str("state")).isEqualTo("live");
        assertThat(env.get(t, "/" + unleased).str("state")).isEqualTo("live");
    }

    @Test
    void anEphemeralThatWakesAndRenewsStartsItsThirtyDaysAgain() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = ephemeral(t, "w1", 9, Map.of());
        Instant renewed = T0.plus(Duration.ofDays(29));
        env.clock.set(renewed);
        assertThat(env.post(t, "/" + id + "/renew", Map.of("generation", 1)).status()).isEqualTo(200);
        Instant lapsedAgain = renewed.plusSeconds(300);
        env.clock.set(lapsedAgain.plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        env.clock.set(lapsedAgain.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(404);
    }

    @Test
    void aDelegatedIdentityWhoseDispatcherDiedIsTombstonedThirtyDaysAfterItLapsed() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String parent = env.createSeat(t, "parent");
        Resp child = env.post(t, "/delegated", Map.of("parent", parent, "bind", ev("c1", 7, 70)));
        String id = child.str("id");
        // Nothing reads the dead child, so its lapse is applied by the retention pass itself, 300 seconds after T0.
        env.clock.set(T0.plusSeconds(300).plus(Duration.ofDays(30)).minusSeconds(1));
        assertThat(env.repo.runRetention(t)).as("lapsed 30 days minus a second ago").containsEntry("tombstoned", 0);
        env.clock.set(T0.plusSeconds(300).plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);
        assertThat(env.get(t, "/" + id).status()).isEqualTo(404);
        assertThat(env.get(t, "/" + parent).status()).as("the seat is permanent").isEqualTo(200);
    }

    @Test
    void aSeatIsNeverTombstonedAndKeepsItsLastBindingRowWhileOlderOnesGoAfter180Days() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = env.createSeat(t, "oldseat");
        String lone = env.createSeat(t, "loneseat");
        env.bind(t, lone, "start", 0, ev("lone-s", 9, 90));
        env.bind(t, id, "start", 0, ev("s1", 8, 80));
        env.clock.set(T0.plus(Duration.ofDays(1)));
        env.bind(t, id, "end", 1, Map.of());
        env.clock.set(T0.plus(Duration.ofDays(2)));
        env.bind(t, id, "start", 1, ev("s2", 10, 100));
        env.clock.set(T0.plus(Duration.ofDays(100)));
        env.bind(t, id, "clear", 2, Map.of("session_id", "s3"));
        // The seat lapsed on day 1 (nobody renewed), before it ended; the second process lapsed before the clear.
        assertThat(env.events(t, id)).containsExactly("start", "lapse", "end", "start", "lapse", "clear");

        env.clock.set(T0.plus(Duration.ofDays(179)));
        assertThat(env.repo.runRetention(t)).containsEntry("bindings_pruned", 0);
        env.clock.set(T0.plus(Duration.ofDays(183)));
        Map<String, Integer> pass = env.repo.runRetention(t);
        assertThat(pass).containsEntry("tombstoned", 0);
        assertThat(pass.get("bindings_pruned")).as("everything but the clear; lone's only row stays").isEqualTo(5);
        assertThat(env.events(t, id)).as("the newest row stays").containsExactly("clear");
        assertThat(env.events(t, lone)).as("never the last one").containsExactly("start");
        assertThat(env.get(t, "/sessions/s1").status()).isEqualTo(404);
        assertThat(env.get(t, "/sessions/s2").status()).isEqualTo(404);
        assertThat(env.get(t, "/sessions/s3").str("identity")).isEqualTo(id);
        assertThat(env.get(t, "/sessions/lone-s").status()).isEqualTo(200);
        // Years later the seat is still there, with its alias, its generation and its newest row.
        env.clock.set(T0.plus(Duration.ofDays(1500)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 0);
        assertThat(env.events(t, id)).isNotEmpty();
        assertThat(count(t, IDENTITY_ALIASES, IDENTITY_ALIASES.TENANT_ID)).isEqualTo(2);
        assertThat(count(t, IDENTITY_RECORDS, IDENTITY_RECORDS.TENANT_ID)).isEqualTo(2);
        assertThat(env.show(t, id)).containsEntry("generation", 2).containsEntry("name", "oldseat");
    }
}
