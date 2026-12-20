// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_RECORDS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-7zu1h: the engine refuses a mailbox row addressed to an identity it has no record of
 * ({@code IdentityFence.mailboxTarget}), for a plain {@code out}, {@code out} with {@code mode=replace} and the
 * {@code reply} of an {@code ack}. The refusal is by absence only: an identity of any state, ended included, still
 * accepts mail, and every other mailbox address (agent ids, seat names, session ids) passes as before.
 */
class IdentityMailTargetTest extends IdentityFenceHarness {

    private static final String UNKNOWN = "i987654321";

    private Resp outTo(String bearer, String to, String nonce, String mode) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", "mailbox/" + to);
        m.put("keys", Map.of("to", to));
        m.put("dims", Map.of("from", "peer"));
        m.put("body", "hello " + nonce);
        m.put("nonce", nonce);
        if (mode != null) {
            m.put("mode", mode);
        }
        return call(bearer, null, null, "POST", "/v1/tuples/out", m);
    }

    private int rows(String to) {
        Resp rd = post(null, "/v1/tuples/rd", Map.of("subspace", "mailbox/" + to, "keys_pattern", Map.of("to", to)));
        assertThat(rd.status()).as(rd.raw()).isEqualTo(200);
        return rd.json().get("tuples").size();
    }

    private void assertUnknownIdentity(Resp r, String id) {
        assertThat(r.status()).as(r.raw()).isEqualTo(404);
        assertThat(r.error()).isEqualTo("unknown_identity");
        assertThat(r.raw()).contains(id);
    }

    /** A claim by {@code owner} on a fresh mail to its own mailbox, and the claim id. */
    private String claimedMail(Seat owner) {
        assertThat(mailTo(owner.id(), "m-" + UUID.randomUUID(), null).status()).isEqualTo(200);
        Resp in = claim("inp", owner.id(), "owner-proc", owner.token());
        assertThat(in.status()).as(in.raw()).isEqualTo(200);
        return in.text("claim_id");
    }

    private Map<String, Object> ack(String claimId, String replyTo) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("claim_id", claimId);
        m.put("claimant", "owner-proc");
        if (replyTo != null) {
            m.put("reply", Map.of("subspace", "mailbox/" + replyTo, "keys", Map.of("to", replyTo),
                "dims", Map.of("from", "owner"), "body", "answer"));
        }
        return m;
    }

    @Test
    void aSendToAnIdentityTheEngineHasNoRecordOfIsRefusedAndNothingIsWritten() {
        for (String bearer : List.of(TENANT_TOKEN, DATA_TOKEN)) {
            assertUnknownIdentity(outTo(bearer, UNKNOWN, "m-plain-" + bearer, null), UNKNOWN);
        }
        assertThat(rows(UNKNOWN)).as("the refused mail was not stored").isZero();
    }

    @Test
    void anOutReplaceToAnUnknownIdentityIsRefusedAndNothingIsWritten() {
        assertUnknownIdentity(outTo(TENANT_TOKEN, UNKNOWN, "m-replace", "replace"), UNKNOWN);
        assertThat(rows(UNKNOWN)).isZero();
    }

    @Test
    void aReplyToAnUnknownIdentityIsRefusedBeforeTheAckAndTheClaimStaysAckable() {
        Seat owner = bindSeat("replier", 200);
        String claimId = claimedMail(owner);

        Resp refused = post(owner.token(), "/v1/tuples/ack", ack(claimId, UNKNOWN));
        assertUnknownIdentity(refused, UNKNOWN);
        assertThat(rows(UNKNOWN)).as("no reply row").isZero();

        Resp ok = post(owner.token(), "/v1/tuples/ack", ack(claimId, null));
        assertThat(ok.status()).as("the refused reply did not consume the claim: " + ok.raw()).isEqualTo(200);
        assertThat(ok.json().get("acked").asBoolean()).isTrue();
    }

    @Test
    void aReplyToAKnownIdentityStillAcksWithTheReply() {
        Seat owner = bindSeat("replier-ok", 201);
        Seat asker = bindSeat("asker", 202);
        String claimId = claimedMail(owner);
        Resp ok = post(owner.token(), "/v1/tuples/ack", ack(claimId, asker.id()));
        assertThat(ok.status()).as(ok.raw()).isEqualTo(200);
        assertThat(ok.text("reply_id")).isNotBlank();
        assertThat(rows(asker.id())).isEqualTo(1);
    }

    @Test
    void anEndedIdentityStillAcceptsMailByOutOutReplaceAndAReply() {
        Seat ended = bindSeat("ended-target", 203);
        assertThat(seatEvent(ended, "end").status()).isEqualTo(200);
        String state = scope.withTenant(TENANT, ctx -> ctx.select(IDENTITY_RECORDS.STATE).from(IDENTITY_RECORDS)
            .where(IDENTITY_RECORDS.TENANT_ID.eq(TENANT)).and(IDENTITY_RECORDS.ID.eq(ended.id()))
            .fetchOne(IDENTITY_RECORDS.STATE));
        assertThat(state).as("the record is there and ended").isEqualTo("ended");

        assertThat(outTo(TENANT_TOKEN, ended.id(), "m-ended-plain", null).status()).isEqualTo(200);
        assertThat(outTo(TENANT_TOKEN, ended.id(), "m-ended-replace", "replace").status()).isEqualTo(200);
        Seat owner = bindSeat("replier-to-ended", 204);
        String claimId = claimedMail(owner);
        Resp reply = post(owner.token(), "/v1/tuples/ack", ack(claimId, ended.id()));
        assertThat(reply.status()).as(reply.raw()).isEqualTo(200);
        assertThat(reply.text("reply_id")).isNotBlank();
        assertThat(rows(ended.id())).as("the mail waits for the identity").isPositive();
    }

    @Test
    void anUnboundSeatStillAcceptsMail() {
        String id = createSeat(unique("never-bound"));
        assertThat(outTo(TENANT_TOKEN, id, "m-unbound", null).status()).isEqualTo(200);
    }

    @Test
    void everyOtherMailboxAddressKindPassesAsBefore() {
        String seatName = unique("a-seat-name");
        createSeat(seatName);
        List<String> addresses = List.of(
            "a22532e9da06b48a0",            // an agent id
            seatName,                        // a seat name
            "sess-" + UUID.randomUUID(),     // a session id
            "I987654321",                    // not the identity grammar: capital
            "i",                             // no digits
            "i12x",                          // trailing text
            "ix987");                        // letters after the i
        for (String to : addresses) {
            assertThat(outTo(TENANT_TOKEN, to, "m-" + UUID.randomUUID(), null).status()).as(to).isEqualTo(200);
            assertThat(outTo(TENANT_TOKEN, to, "m-" + UUID.randomUUID(), "replace").status()).as(to + " replace").isEqualTo(200);
        }
    }

    @Test
    void anIdentityShapedAddressOutsideTheMailboxTemplateIsNotRefusedAsUnknown() {
        // board/<topic> takes any topic: the check is for mailbox/i<digits> only
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", "board/" + UNKNOWN);
        m.put("keys", Map.of("topic", UNKNOWN));
        m.put("dims", Map.of("from", "peer"));
        m.put("body", "post");
        m.put("nonce", "m-board-" + UUID.randomUUID());
        Resp r = post(null, "/v1/tuples/out", m);
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        m.put("mode", "replace");
        m.put("nonce", "m-board-replace-" + UUID.randomUUID());
        Resp replaced = post(null, "/v1/tuples/out", m);
        assertThat(replaced.status()).as(replaced.raw()).isEqualTo(200);
    }

    @Test
    void anAckReplyToAnUnknownIdentityThatTheClaimFenceRefusesStillAnswersTheFence() {
        Seat owner = bindSeat("fenced-replier", 206);
        String claimId = claimedMail(owner);
        Resp tokenless = post(null, "/v1/tuples/ack", ack(claimId, UNKNOWN));
        assertThat(tokenless.status()).as(tokenless.raw()).isEqualTo(403);
        assertThat(tokenless.error()).isEqualTo("identity_token_required");
        Seat peer = bindSeat("fence-peer", 207);
        Resp byPeer = post(peer.token(), "/v1/tuples/ack", ack(claimId, UNKNOWN));
        assertThat(byPeer.status()).as(byPeer.raw()).isEqualTo(403);
        assertThat(byPeer.error()).isEqualTo("not_owner");
        Resp ok = post(owner.token(), "/v1/tuples/ack", ack(claimId, null));
        assertThat(ok.status()).as("the claim was never touched: " + ok.raw()).isEqualTo(200);
    }

    @Test
    void anotherTenantsIdentityIsUnknown() {
        Seat mine = bindSeat("tenant-bound", 205);
        assertThat(outTo(TENANT_TOKEN, mine.id(), "m-same-tenant", null).status()).isEqualTo(200);
        assertUnknownIdentity(outTo(OTHER_TENANT_TOKEN, mine.id(), "m-other-tenant", null), mine.id());
        assertUnknownIdentity(outTo(OTHER_TENANT_TOKEN, mine.id(), "m-other-tenant-replace", "replace"), mine.id());
    }
}
