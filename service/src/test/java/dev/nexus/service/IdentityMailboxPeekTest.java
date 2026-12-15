// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import dev.nexus.service.db.TokenHashing;
import dev.nexus.service.http.TupleHandler;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_BINDINGS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_RECORDS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_SESSIONS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_TOKENS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-268 Step 3 (nexus-c6t9v.1.8): {@code POST /v1/tuples/mailbox_peek}, the owner-only read of the caller's own
 * mailbox. The bar: no read of another identity's mailbox is possible (no token, a stale generation, an ended seat,
 * a subspace supplied in the body), the route never parks, the read moves past what the caller already saw, and the
 * generic {@code rd} and {@code rdp} behave as they did.
 */
class IdentityMailboxPeekTest extends IdentityFenceHarness {

    private static final String PEEK = "/v1/tuples/mailbox_peek";

    private List<String> ids(Resp r) {
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        List<String> out = new ArrayList<>();
        for (JsonNode m : r.json().get("messages")) {
            out.add(m.get("id").asText());
        }
        return out;
    }

    /** The ids of the mail sent to {@code owner}, read through the generic rdp (which is tenant-scoped). */
    private List<String> idsInBox(Seat owner) {
        Resp rdp = post(null, "/v1/tuples/rdp", Map.of("subspace", "mailbox/" + owner.id(),
            "keys_pattern", Map.of("to", owner.id()), "n", 50));
        List<String> out = new ArrayList<>();
        for (JsonNode t : rdp.json().get("tuples")) {
            out.add(t.get("id").asText());
        }
        return out;
    }

    private void send(Seat to, String nonce) {
        assertThat(mailTo(to.id(), nonce, null).status()).isEqualTo(200);
    }

    @Test
    void anOwnerReadsOnlyItsOwnReferencesAndNeverABody() {
        Seat a = bindSeat("peek-a", 300);
        Seat b = bindSeat("peek-b", 301);
        send(a, "a-" + UUID.randomUUID());
        send(b, "b-" + UUID.randomUUID());
        send(b, "b2-" + UUID.randomUUID());

        Resp ra = post(a.token(), PEEK, Map.of());
        Resp rb = post(b.token(), PEEK, Map.of());
        assertThat(ids(ra)).containsExactlyInAnyOrderElementsOf(idsInBox(a)).hasSize(1);
        assertThat(ids(rb)).containsExactlyInAnyOrderElementsOf(idsInBox(b)).hasSize(2);
        assertThat(ids(ra)).doesNotContainAnyElementsOf(ids(rb));
        assertThat(ra.raw()).as("references only: no body").doesNotContain("hello");
        JsonNode first = ra.json().get("messages").get(0);
        assertThat(first.fieldNames()).toIterable().containsExactly("id", "created_at", "from", "sender_session");
        assertThat(first.get("from").asText()).isEqualTo("peer");
    }

    @Test
    void anEphemeralIdentityReadsItsOwnMail() {
        Seat e = bindEphemeral(302);
        send(e, "e-" + UUID.randomUUID());
        assertThat(ids(post(e.token(), PEEK, Map.of()))).hasSize(1);
    }

    @Test
    void aReadWithNoTokenIsRefusedForLeasedAndUnleasedSeatsAlike() {
        Seat leased = bindSeat("peek-leased", 303);
        Seat unleased = bindSeat("peek-unleased", 304, "unleased");
        send(leased, "l-" + UUID.randomUUID());
        send(unleased, "u-" + UUID.randomUUID());
        for (Seat s : List.of(leased, unleased)) {
            Resp r = post(null, PEEK, Map.of());
            assertThat(r.status()).as(s.id() + " " + r.raw()).isEqualTo(403);
            assertThat(r.error()).isEqualTo("identity_token_required");
            assertThat(r.raw()).doesNotContain("messages");
        }
        assertThat(ids(post(unleased.token(), PEEK, Map.of()))).as("with its token an unleased seat reads").hasSize(1);
    }

    @Test
    void aStaleGenerationIsRefusedWithNoMailAndTheNewHolderReadsTheSameReferences() {
        Seat old = bindSeat("peek-stale", 305);
        send(old, "s-" + UUID.randomUUID());
        List<String> before = ids(post(old.token(), PEEK, Map.of()));
        Seat second = resumeInNewProcess(old, 306, false);
        Resp refused = post(old.token(), PEEK, Map.of());
        assertThat(refused.status()).as(refused.raw()).isEqualTo(409);
        assertThat(refused.error()).isEqualTo("generation_superseded");
        assertThat(refused.raw()).doesNotContain(before.get(0));
        assertThat(ids(post(second.token(), PEEK, Map.of()))).as("a restart re-shows pending mail").isEqualTo(before);
    }

    @Test
    void anEndedOrReleasedSeatIsRefusedWithNoMail() {
        Seat ended = bindSeat("peek-ended", 307);
        Seat released = bindSeat("peek-released", 308);
        send(ended, "x-" + UUID.randomUUID());
        send(released, "y-" + UUID.randomUUID());
        assertThat(seatEvent(ended, "end").status()).isEqualTo(200);
        assertThat(seatEvent(released, "release").status()).isEqualTo(200);
        for (Seat s : List.of(ended, released)) {
            Resp r = post(s.token(), PEEK, Map.of());
            assertThat(r.status()).as(r.raw()).isEqualTo(409);
            assertThat(r.error()).isEqualTo("identity_not_held");
            assertThat(r.raw()).doesNotContain("messages");
        }
    }

    @Test
    void aSubspaceOrAnyOtherFieldInTheBodyIsRefusedAndNoWaitParameterExists() {
        Seat a = bindSeat("peek-sel-a", 309);
        Seat b = bindSeat("peek-sel-b", 310);
        send(b, "b-" + UUID.randomUUID());
        Map<String, Object> aimAtB = new LinkedHashMap<>();
        aimAtB.put("subspace", "mailbox/" + b.id());
        Resp aim = post(a.token(), PEEK, aimAtB);
        assertThat(aim.status()).as(aim.raw()).isEqualTo(400);
        assertThat(aim.raw()).doesNotContain(idsInBox(b).get(0));
        for (String field : List.of("keys_pattern", "claimant", "n", "to", "expected_owner", "timeout_s", "order")) {
            Resp r = post(a.token(), PEEK, Map.of(field, field.equals("timeout_s") || field.equals("n") ? (Object) 5 : "x"));
            assertThat(r.status()).as(field + ": " + r.raw()).isEqualTo(400);
        }
    }

    @Test
    void theReadNeverParksAnEmptyBoxAnswersAtOnce() {
        Seat a = bindSeat("peek-empty", 311);
        long start = System.nanoTime();
        Resp r = post(a.token(), PEEK, Map.of());
        assertThat(ids(r)).isEmpty();
        assertThat((System.nanoTime() - start) / 1_000_000L).as("an empty mailbox is not waited on").isLessThan(2000);
    }

    @Test
    void theSinceCursorMovesPastWhatWasShownAndTheWindowIsEight() {
        Seat a = bindSeat("peek-cursor", 312);
        for (int i = 0; i < 10; i++) {
            send(a, "c" + i + "-" + UUID.randomUUID());
        }
        Resp page1 = post(a.token(), PEEK, Map.of());
        List<String> first = ids(page1);
        assertThat(first).as("one window").hasSize(8);
        JsonNode last = page1.json().get("messages").get(7);
        Map<String, Object> since = Map.of("since", Map.of("created_at", last.get("created_at").asText(),
            "id", last.get("id").asText()));
        List<String> rest = ids(post(a.token(), PEEK, since));
        assertThat(rest).as("the ninth and tenth, nothing already shown").hasSize(2).doesNotContainAnyElementsOf(first);
        assertThat(ids(post(a.token(), PEEK, Map.of()))).as("without a cursor the oldest are shown again").isEqualTo(first);
    }

    @Test
    void anotherTenantsCredentialAndAGetAreRefused() {
        Seat a = bindSeat("peek-tenant", 313);
        send(a, "t-" + UUID.randomUUID());
        Resp other = call(OTHER_TENANT_TOKEN, a.token(), null, "POST", PEEK, Map.of());
        assertThat(other.status()).as(other.raw()).isEqualTo(401);
        assertThat(other.error()).as("another tenant's identity token is as good as unknown: the filter's own 401").isEqualTo("unauthorized");
        assertThat(other.raw()).doesNotContain("messages");
        assertThat(call(TENANT_TOKEN, a.token(), null, "GET", PEEK, null).status()).isEqualTo(405);
    }

    @Test
    void genericRdAndRdpOfAnIdentityMailboxAreUnchanged() {
        Seat owner = bindSeat("peek-generic", 314);
        Seat other = bindSeat("peek-generic-other", 315);
        send(owner, "g-" + UUID.randomUUID());
        Map<String, Object> read = Map.of("subspace", "mailbox/" + owner.id(), "keys_pattern", Map.of("to", owner.id()));
        for (String op : List.of("rd", "rdp")) {
            for (String token : new String[] {null, other.token(), owner.token()}) {
                Resp r = post(token, "/v1/tuples/" + op, read);
                assertThat(r.status()).as(op + " " + r.raw()).isEqualTo(200);
                assertThat(r.json().get("tuples").size()).as(op).isEqualTo(1);
                assertThat(r.json().get("tuples").get(0).get("body").asText()).as("rd still returns the body").startsWith("hello");
            }
        }
        Seat second = resumeInNewProcess(owner, 316, false);
        assertThat(post(owner.token(), "/v1/tuples/rd", read).status()).as("a superseded token's rd is still unchecked").isEqualTo(200);
        assertThat(second.generation()).isEqualTo(2);
    }

    // ── the second check, the token's life, the identity's existence, the capability flag ──

    @Test
    void aSeatRebindAfterTheReadDiscardsTheReferencesAndTheNewHolderStillReadsThem() {
        Seat old = bindSeat("peek-race-rebind", 320);
        send(old, "r-" + UUID.randomUUID());
        List<String> pending = idsInBox(old);
        Seat[] second = new Seat[1];
        TupleHandler.setTestOnlyMailboxPeekAfterRead(() -> {
            TupleHandler.setTestOnlyMailboxPeekAfterRead(null);
            second[0] = resumeInNewProcess(old, 321, false);
        });
        try {
            Resp r = post(old.token(), PEEK, Map.of());
            assertThat(r.status()).as(r.raw()).isEqualTo(409);
            assertThat(r.error()).isEqualTo("generation_superseded");
            assertThat(r.raw()).as("no reference in a refusal").doesNotContain(pending.get(0)).doesNotContain("messages");
        } finally {
            TupleHandler.setTestOnlyMailboxPeekAfterRead(null);
        }
        assertThat(ids(post(second[0].token(), PEEK, Map.of()))).isEqualTo(pending);
    }

    @Test
    void aSeatEndedAfterTheReadDiscardsTheReferences() {
        Seat seat = bindSeat("peek-race-end", 322);
        send(seat, "e-" + UUID.randomUUID());
        List<String> pending = idsInBox(seat);
        TupleHandler.setTestOnlyMailboxPeekAfterRead(() -> {
            TupleHandler.setTestOnlyMailboxPeekAfterRead(null);
            assertThat(seatEvent(seat, "end").status()).isEqualTo(200);
        });
        try {
            Resp r = post(seat.token(), PEEK, Map.of());
            assertThat(r.status()).as(r.raw()).isEqualTo(409);
            assertThat(r.error()).isEqualTo("identity_not_held");
            assertThat(r.raw()).doesNotContain(pending.get(0)).doesNotContain("messages");
        } finally {
            TupleHandler.setTestOnlyMailboxPeekAfterRead(null);
        }
    }

    @Test
    void anExpiredIdentityTokenIsA401WithNoMail() {
        Seat seat = bindSeat("peek-expired", 323);
        send(seat, "x-" + UUID.randomUUID());
        assertThat(ids(post(seat.token(), PEEK, Map.of()))).hasSize(1);
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_TOKENS)
            .set(IDENTITY_TOKENS.EXPIRES_AT, OffsetDateTime.now(ZoneOffset.UTC).minusMinutes(1))
            .where(IDENTITY_TOKENS.TOKEN_HASH.eq(TokenHashing.sha256Hex(seat.token()))).execute());
        Resp r = post(seat.token(), PEEK, Map.of());
        assertThat(r.status()).as(r.raw()).isEqualTo(401);
        assertThat(r.raw()).doesNotContain("messages");
    }

    @Test
    void aTokenWhoseIdentityIsGoneIsRefusedWithNoMail() {
        Seat seat = bindEphemeral(324);
        send(seat, "g-" + UUID.randomUUID());
        scope.withTenant(TENANT, ctx -> {
            ctx.deleteFrom(IDENTITY_SESSIONS).where(IDENTITY_SESSIONS.IDENTITY_ID.eq(seat.id())).execute();
            ctx.deleteFrom(IDENTITY_BINDINGS).where(IDENTITY_BINDINGS.IDENTITY_ID.eq(seat.id())).execute();
            return ctx.deleteFrom(IDENTITY_RECORDS).where(IDENTITY_RECORDS.TENANT_ID.eq(TENANT))
                .and(IDENTITY_RECORDS.ID.eq(seat.id())).execute();
        });
        Resp r = post(seat.token(), PEEK, Map.of());
        // The filter resolves the token through the identity's record, so a gone identity is a 401 before the handler runs;
        // the fence's own 404 unknown_identity covers only a record that vanishes between the filter and the check.
        assertThat(r.status()).as(r.raw()).isEqualTo(401);
        assertThat(r.error()).isEqualTo("unauthorized");
        assertThat(r.raw()).doesNotContain("messages");
    }

    @Test
    void theVersionBodyAdvertisesTheMailboxPeekRoute() {
        Resp v = call(TENANT_TOKEN, null, null, "GET", "/version", null);
        assertThat(v.status()).isEqualTo(200);
        assertThat(v.json().path("mailbox_peek_supported").asBoolean(false)).isTrue();
    }
}
