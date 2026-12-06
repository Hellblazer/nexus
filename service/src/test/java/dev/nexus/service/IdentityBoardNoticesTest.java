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
import java.util.List;
import java.util.Map;

import static dev.nexus.service.http.IdentityTestEnv.ev;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4): the identity paths that change a board entry post its notices. A rename or a
 * promote retitles the entry in {@code threads}: a delete of the old title and an upsert of the new one, both carrying
 * the entry's unchanged timestamp, signalled after the transaction commits. A purge and a tombstone delete the
 * entries, and post their delete notices after their audit insert, each signalling after its own commit. A retitle
 * that changed nothing (the title taken, no entry, the same title) posts nothing.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class IdentityBoardNoticesTest {

    static final Instant T0 = Instant.parse("2026-11-16T12:00:00Z");
    static final Map<String, Object> OPERATOR = Map.of("operator", true);

    IdentityTestEnv env;

    @BeforeAll
    void up() throws Exception {
        env = IdentityTestEnv.startWithNotices();
    }

    @AfterAll
    void down() throws Exception {
        env.close();
    }

    private static List<String> opsOf(List<String[]> ns, String title) {
        return ns.stream().filter(n -> title.equals(n[1])).map(n -> n[0]).toList();
    }

    @Test
    void aRenameRetitlesTheEntryAndPostsADeleteOfTheOldTitleAndAnUpsertOfTheNewOneWithTheEntrysTimestamp() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = env.createSeat(t, "marginalia");
        env.bind(t, id, "start", 0, ev("s1", 1, 10));
        env.putThreadsEntry(t, "marginalia", id);
        String stored = env.threadsTs(t, "marginalia");
        env.signals.clear();

        Resp r = env.post(t, "/rename", Map.of("old", "marginalia", "new", "margin"));

        assertThat(r.status()).isEqualTo(200);
        var n = env.notices(t, "threads");
        assertThat(n).hasSize(2);
        assertThat(opsOf(n, "marginalia")).containsExactly("delete");
        assertThat(opsOf(n, "margin")).containsExactly("upsert");
        assertThat(n).extracting(x -> x[2]).as("both carry the entry's unchanged timestamp").containsOnly(stored);
        assertThat(env.signals).as("signalled once, after the commit").containsExactly(t + "|notice/memory/threads");
    }

    @Test
    void aPromoteRetitlesTheEntryAndPostsBothNotices() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        Resp eph = env.post(t, "", Map.of("kind", "ephemeral", "created_by", "session", "bind", ev("e1", 4, 40)));
        String id = eph.str("id");
        env.putThreadsEntry(t, "scratch-" + id, id);
        env.signals.clear();

        Resp r = env.post(t, "/" + id + "/promote", Map.of("name", "promoted"));

        assertThat(r.status()).isEqualTo(200);
        var n = env.notices(t, "threads");
        assertThat(opsOf(n, "scratch-" + id)).containsExactly("delete");
        assertThat(opsOf(n, "promoted")).containsExactly("upsert");
        assertThat(env.signals).containsExactly(t + "|notice/memory/threads");
    }

    @Test
    void aPromoteWhoseTitleIsTakenPostsNothing() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        Resp eph = env.post(t, "", Map.of("kind", "ephemeral", "created_by", "session", "bind", ev("e2", 5, 50)));
        String id = eph.str("id");
        env.putThreadsEntry(t, "scratch-" + id, id);
        env.putThreadsEntry(t, "taken", null);
        env.signals.clear();

        Resp r = env.post(t, "/" + id + "/promote", Map.of("name", "taken"));

        assertThat(r.status()).isEqualTo(200);
        assertThat(r.str("board_retitle")).isEqualTo("title_taken");
        assertThat(env.notices(t, "threads")).isEmpty();
        assertThat(env.signals).isEmpty();
    }

    @Test
    void aRenameOfASeatWithNoBoardEntryPostsNothing() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = env.createSeat(t, "bare");
        env.bind(t, id, "start", 0, ev("s3", 3, 30));
        env.signals.clear();

        assertThat(env.post(t, "/rename", Map.of("old", "bare", "new", "barer")).status()).isEqualTo(200);

        assertThat(env.notices(t, "threads")).isEmpty();
        assertThat(env.signals).isEmpty();
    }

    @Test
    void aPurgeDeletesTheEntriesAndPostsTheirDeleteNoticesAfterTheAuditInsertAndSignalsOnce() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = env.createSeat(t, "finished");
        env.bind(t, id, "start", 0, ev("s1", 3, 30));
        env.bind(t, id, "end", 1, Map.of());
        env.putThreadsEntry(t, "entry of " + id, id);
        env.putThreadsEntry(t, "second entry of " + id, id);
        env.putThreadsEntry(t, "somebody else", null);
        String stored = env.threadsTs(t, "entry of " + id);
        env.signals.clear();

        Resp r = env.post(t, "/" + id + "/purge", OPERATOR);

        assertThat(r.status()).isEqualTo(200);
        assertThat(r.map("removed")).as("board_entries stays a count").containsEntry("board_entries", 2);
        var n = env.notices(t, "threads");
        assertThat(n).hasSize(2);
        assertThat(opsOf(n, "entry of " + id)).containsExactly("delete");
        assertThat(opsOf(n, "second entry of " + id)).containsExactly("delete");
        assertThat(n.stream().filter(x -> ("entry of " + id).equals(x[1])).map(x -> x[2])).containsExactly(stored);
        assertThat(opsOf(n, "somebody else")).isEmpty();
        assertThat(env.signals).containsExactly(t + "|notice/memory/threads");
        assertThat(env.audit(t, "identity_purge")).hasSize(1);
    }

    @Test
    void aPurgeStampsItsNoticesAfterItsAuditInsertAndItsEntryDeletes() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = env.createSeat(t, "ordered");
        env.bind(t, id, "start", 0, ev("s5", 7, 70));
        env.bind(t, id, "end", 1, Map.of());
        env.putThreadsEntry(t, "entry of " + id, id);
        NoticeStampOrderListener listener = new NoticeStampOrderListener();
        dev.nexus.service.db.ExecuteListenerSeam.set(() -> listener);
        try {
            env.repo.purge(t, id, "operator");   // on this thread, so the listener sees it
        } finally {
            dev.nexus.service.db.ExecuteListenerSeam.set(null);
        }

        assertThat(listener.sawBoth()).as(listener.statements().toString()).isTrue();
        assertThat(listener.memoryBeforeTuples()).as("the entry delete and the audit insert come before the first tuple statement: "
            + listener.statements()).isTrue();
        assertThat(listener.statements().stream().anyMatch(s -> s.contains("\"nexus\".\"gc_audit\""))).as("the audit insert was seen").isTrue();
        var n = env.notices(t, "threads");
        assertThat(n).hasSize(1);
        assertThat(java.time.OffsetDateTime.parse(n.get(0)[3])).as("stamped no earlier than the audit insert")
            .isAfterOrEqualTo(listener.lastMemoryEnd());
    }

    @Test
    void aPurgeOfAnIdentityWithNoEntriesPostsNothingAndSignalsNothing() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        String id = env.createSeat(t, "empty");
        env.bind(t, id, "start", 0, ev("s4", 6, 60));
        env.bind(t, id, "end", 1, Map.of());
        env.signals.clear();

        assertThat(env.post(t, "/" + id + "/purge", OPERATOR).status()).isEqualTo(200);

        assertThat(env.notices(t, "threads")).isEmpty();
        assertThat(env.signals).isEmpty();
    }

    @Test
    void aTombstoneDeletesTheEntryAndPostsItsDeleteNoticeAndSignalsAfterItsCommit() {
        String t = IdentityTestEnv.freshTenant();
        env.clock.set(T0);
        Resp eph = env.post(t, "", Map.of("kind", "ephemeral", "created_by", "session", "bind", ev("e9", 9, 90)));
        String id = eph.str("id");
        env.bind(t, id, "end", 1, Map.of());
        env.putThreadsEntry(t, "scratch-" + id, id);
        env.signals.clear();

        env.clock.set(T0.plus(Duration.ofDays(30)));
        assertThat(env.repo.runRetention(t)).containsEntry("tombstoned", 1);

        var n = env.notices(t, "threads");
        assertThat(opsOf(n, "scratch-" + id)).containsExactly("delete");
        assertThat(env.signals).containsExactly(t + "|notice/memory/threads");
        assertThat(env.audit(t, "identity_tombstone")).hasSize(1);
    }
}
