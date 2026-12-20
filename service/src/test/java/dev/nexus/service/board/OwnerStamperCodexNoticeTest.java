// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-o5x5r against a real database: a claimed Codex push makes a live ephemeral thread the owner, the engine tells
 * it with one mailbox message, a failed send costs no owner row and starts no fail-safe, and the notice goes to no
 * one else.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class OwnerStamperCodexNoticeTest {

    private static final String BASE = StamperEnv.BASE;

    StamperEnv se;

    @BeforeAll
    void up() throws Exception {
        se = new StamperEnv();
    }

    @AfterAll
    void down() throws Exception {
        se.close();
    }

    /** The tenant, the leader, a member, and a Codex thread (a live ephemeral) that claimed the push of X. */
    private String[] claimedPush() {
        String t = se.tenant();
        String lead = se.env.seat(t, "lead");
        String member = se.env.seat(t, "alpha");
        String codex = se.env.ephemeral(t, "codex");
        se.form(t, lead, member);
        se.pushRaw(t, BASE, "X", null, "{\"base\":\"G0\",\"n\":1,\"claim_sha256\":\"" + OwnerFixture.CODE_SHA256 + "\"}");
        se.pushRaw(t, BASE, "X", "sess-codex", "{\"base\":\"G0\",\"sha\":\"X\",\"claim\":\"" + OwnerFixture.CODE + "\"}");
        return new String[] {t, lead, member, codex};
    }

    private record Mail(String kind, String addressKind, String from, String body) {
    }

    private List<Mail> mail(String tenant, String owner) {
        return se.tuples.rdp(tenant, "mailbox/" + owner, Map.of(), 50, null).stream()
            .map(r -> new Mail(r.dims().get("kind"), r.dims().get("address_kind"), r.dims().get("from"), r.body())).toList();
    }

    private OwnerStamper stamperWith(OwnerStamper.NoticeSender sender) {
        return new OwnerStamper(se.env.ids.scope, se.tuples, se.env.groups, se.env.ids.repo, se.env.ids.clock)
            .withNoticeSender(sender);
    }

    /** What {@link StamperEnv#done} does, on {@code stamper}. */
    private void redOn(OwnerStamper stamper, String tenant, String sha) {
        se.doneRowOnly(tenant, BASE, sha, "failure");
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        dims.put("sha", sha);
        dims.put("outcome", "failure");
        stamper.afterOut(tenant, "board/ci/" + BASE + "--done", dims, "{\"state\":\"concluded\",\"sha\":\"" + sha + "\"}");
    }

    @Test
    void aClaimedPushThatGoesRedGivesTheThreadTheRedAndOneNoticeWithBothCalls() {
        String[] f = claimedPush();

        se.done(f[0], BASE, "X", "failure");

        var rows = se.ownerRows(f[0], BASE);
        assertThat(rows).hasSize(1);
        assertThat(rows.getFirst().body()).containsEntry("owner", f[3]).containsEntry("reason", "earliest_suspect");
        var notices = mail(f[0], f[3]);
        assertThat(notices).hasSize(1);
        assertThat(notices.getFirst().kind()).isEqualTo("request");
        assertThat(notices.getFirst().addressKind()).isEqualTo("identity");
        assertThat(notices.getFirst().from()).isEqualTo("engine");
        String text = notices.getFirst().body();
        assertThat(text).contains("CI is red on " + BASE + " at X")
            .contains("tuple_out(subspace=\"board/ci/" + BASE + "--owner\", keys={\"topic\": \"" + BASE + "--owner\"}, "
                + "dims={\"kind\": \"ack\", \"sha\": \"X\"}")
            .contains("dims={\"kind\": \"disclaim\", \"sha\": \"X\"}")
            .contains("nonce=\"ack-X\"").contains("nonce=\"disclaim-X\"")
            .contains("Your push is the earliest suspect")
            .contains("does not acknowledge the red")
            .doesNotContain("<any new value>").doesNotContain("broke");
        assertThat(mail(f[0], f[1])).as("the leader gets nothing").isEmpty();
        assertThat(mail(f[0], f[2])).as("a member gets nothing").isEmpty();
    }

    @Test
    void theSameNoticeSentTwiceIsOneRowBecauseTheNonceIsTheRowsOwn() {
        String[] f = claimedPush();
        List<String[]> sent = new ArrayList<>();
        OwnerStamper[] holder = new OwnerStamper[1];
        holder[0] = stamperWith((tenant, owner, nonce, body) -> {
            sent.add(new String[] {tenant, owner, nonce, body});
            holder[0].sendNotice(tenant, owner, nonce, body);
        });

        redOn(holder[0], f[0], "X");
        String[] first = sent.getFirst();
        holder[0].sendNotice(first[0], first[1], first[2], first[3]);   // a resend of the very same message

        assertThat(sent).hasSize(1);
        assertThat(mail(f[0], f[3])).hasSize(1);
    }

    @Test
    void aSendThatThrowsLeavesTheOwnerRowAndNoStamperErrorFromTheDoneHook() {
        String[] f = claimedPush();
        var failing = stamperWith((tenant, owner, nonce, body) -> { throw new IllegalStateException("mailbox down"); });

        redOn(failing, f[0], "X");

        var rows = se.ownerRows(f[0], BASE);
        assertThat(rows).extracting(StamperEnv.Row::kind).containsExactly("owner");
        assertThat(rows.getFirst().body()).containsEntry("owner", f[3]).containsEntry("reason", "earliest_suspect");
        assertThat(mail(f[0], f[3])).isEmpty();
    }

    @Test
    void aSendThatThrowsFromTheDeadlineEvaluationStartsNoFailSafeAndLeavesTheDeadlineArmed() {
        String[] f = claimedPush();
        var failing = stamperWith((tenant, owner, nonce, body) -> { throw new IllegalStateException("mailbox down"); });
        var timer = new AckDeadlineTimer(new RecordingScheduler(), se.env.ids.clock, failing::onDeadline);
        failing.bind(timer);
        se.doneRowOnly(f[0], BASE, "X", "failure");   // the red landed while no evaluation ran

        failing.onDeadline(f[0], BASE);   // the deadline evaluation opens the episode and posts the owner row

        var rows = se.ownerRows(f[0], BASE);
        assertThat(rows).extracting(StamperEnv.Row::kind).containsExactly("owner");
        assertThat(rows.getFirst().body()).containsEntry("owner", f[3]);
        // The evaluation armed the nudge for next up (10 minutes), which the fail-safe (20 minutes) would have replaced.
        Instant episode = Instant.parse((String) rows.getFirst().get("episode_at"));
        assertThat(timer.armedAt(f[0], BASE)).isEqualTo(episode.plus(Duration.ofMinutes(10)));
    }

    @Test
    void aRebuildAtEngineStartPostsTheOwnerRowAndSendsNoNotice() {
        String[] f = claimedPush();
        se.doneRowOnly(f[0], BASE, "X", "failure");
        List<String> sent = new ArrayList<>();
        var stamper = stamperWith((tenant, owner, nonce, body) -> sent.add(owner));

        stamper.rearm(f[0], BASE);

        assertThat(se.ownerRows(f[0], BASE)).hasSize(1);
        assertThat(sent).isEmpty();
        assertThat(mail(f[0], f[3])).isEmpty();
    }

    @Test
    void anUnclaimedCodexPushIsTheLeadersAsCodexPushUnclaimedAndSendsNothing() {
        String t = se.tenant();
        String lead = se.env.seat(t, "lead");
        String codex = se.env.ephemeral(t, "codex");
        se.form(t, lead);
        se.pushRaw(t, BASE, "X", null, "{\"base\":\"G0\",\"n\":1,\"claim_sha256\":\"" + OwnerFixture.CODE_SHA256 + "\"}");

        se.done(t, BASE, "X", "failure");

        var rows = se.ownerRows(t, BASE);
        assertThat(rows.getFirst().body()).containsEntry("owner", lead).containsEntry("reason", "codex_push_unclaimed");
        assertThat(mail(t, codex)).isEmpty();
        assertThat(mail(t, lead)).isEmpty();
    }

    // ── who is told (the pure rule, with a leader the roster does not list) ─────────────────────────────

    private static OwnerDecision.Post post(String kind, String owner, String reason, boolean refresh) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("owner", owner);
        body.put("reason", reason);
        body.put("refresh", refresh);
        body.put("episode_at", Instant.parse("2026-12-20T12:00:00Z").toString());
        return new OwnerDecision.Post(kind, "X", body);
    }

    private static final GroupView GROUP = new GroupView("push-train", "L", List.of("M"), 20, Map.of());   // L is not in the roster

    @Test
    void onlyAFirstEarliestSuspectRowForAnOwnerWhoIsNeitherLeaderNorMemberIsTold() {
        assertThat(OwnerStamper.noticeTarget(post("owner", "E", "earliest_suspect", false), GROUP)).isEqualTo("E");
        assertThat(OwnerStamper.noticeTarget(post("owner", "L", "earliest_suspect", false), GROUP))
            .as("a leader the roster does not list is still the leader").isNull();
        assertThat(OwnerStamper.noticeTarget(post("owner", "L", "no_record", false), GROUP)).isNull();
        assertThat(OwnerStamper.noticeTarget(post("owner", "M", "earliest_suspect", false), GROUP)).as("a member").isNull();
        assertThat(OwnerStamper.noticeTarget(post("owner", "E", "earliest_suspect", true), GROUP)).as("a refresh").isNull();
        assertThat(OwnerStamper.noticeTarget(post("owner", "E", "handoff", false), GROUP)).isNull();
        assertThat(OwnerStamper.noticeTarget(post("nudge", "E", "earliest_suspect", false), GROUP)).isNull();
        assertThat(OwnerStamper.noticeTarget(post("owner", null, "earliest_suspect", false), GROUP)).isNull();
        assertThat(OwnerStamper.noticeTarget(post("owner", "E", "earliest_suspect", false), null)).isNull();
        assertThat(OwnerStamper.noticeTarget(null, GROUP)).isNull();
    }

    @Test
    void theNoticeNonceIsNameBasedAndNeverRandom() {
        OwnerDecision.Post red = post("owner", "E", "earliest_suspect", false);
        String nonce = OwnerStamper.noticeNonce("t", BASE, red, "E");

        assertThat(OwnerStamper.noticeNonce("t", BASE, red, "E")).as("the same owner row gives the same nonce").isEqualTo(nonce);
        assertThat(OwnerStamper.noticeNonce("t", BASE, post("owner", "E", "earliest_suspect", false), "E")).isEqualTo(nonce);
        assertThat(java.util.UUID.fromString(nonce).version()).as("name-based (3), not random (4)").isEqualTo(3);
        assertThat(OwnerStamper.noticeNonce("t", BASE, red, "F")).as("another owner").isNotEqualTo(nonce);
        assertThat(OwnerStamper.noticeNonce("u", BASE, red, "E")).as("another tenant").isNotEqualTo(nonce);
        assertThat(OwnerStamper.noticeNonce("t", BASE + "2", red, "E")).as("another base").isNotEqualTo(nonce);
        assertThat(OwnerStamper.noticeNonce("t", BASE, new OwnerDecision.Post("owner", "Y", red.body()), "E")).as("another tip")
            .isNotEqualTo(nonce);
        Map<String, Object> later = new LinkedHashMap<>(red.body());
        later.put("episode_at", Instant.parse("2026-12-20T13:00:00Z").toString());
        assertThat(OwnerStamper.noticeNonce("t", BASE, new OwnerDecision.Post("owner", "X", later), "E")).as("another episode")
            .isNotEqualTo(nonce);
    }

    @Test
    void theTwoBoardCallsInTheNoticeCarryDistinctConcreteNonces() {
        String text = OwnerNotice.body(BASE, "0123456789abcdef0123456789abcdef01234567", Instant.parse("2026-12-20T12:20:00Z"));

        assertThat(text).contains("nonce=\"ack-0123456789ab\")").contains("nonce=\"disclaim-0123456789ab\")")
            .doesNotContain("any new value");
    }

    @Test
    void theNoticeBodyIsAPureFunctionOfTheOwnerRow() {
        Instant at = Instant.parse("2026-12-20T12:20:00Z");

        assertThat(OwnerNotice.body(BASE, "X", at)).isEqualTo(OwnerNotice.body(BASE, "X", at))
            .contains("2026-12-20T12:20:00Z").contains("\"sha\": \"X\"");
        assertThat(OwnerNotice.body(BASE, "X", at).getBytes(java.nio.charset.StandardCharsets.UTF_8).length)
            .as("inside the mailbox body cap").isLessThan(4096);
    }
}
