// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_RECORDS;
import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_TOKENS;
import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-253 amendment, Sam 2026-11-19 ("go with option 2, no bridge"; T2 nexus/sam-ruling-rdr253-cloud-seats-option2-2026-11-19):
 * a cloud install's laptop holds only the data credential, so the data credential may promote the ephemeral identity
 * its own identity token names, create a delegated identity whose parent its token names, and create a seat when it
 * carries a live token (the seat starts unheld, stamped {@code created_by identity:<token id>}). Each is fenced by the
 * token and touches no other identity. The tenant credential is unchanged on every route.
 */
class IdentityDataSelfServiceTest extends IdentityFenceHarness {

    private Resp data(String identityToken, String path, Object body) {
        return call(DATA_TOKEN, identityToken, null, "POST", path, body);
    }

    // ── promote ──────────────────────────────────────────────────────────────

    private static Map<String, Object> promotion(Seat owner) {
        return Map.of("name", unique("thread"), "expected_generation", owner.generation(),
            "expected_holder", owner.evidence());
    }

    @Test
    void threadPromotionChecksTheSessionUnderTheWriteLockEvenForATenant() {
        Seat old = bindEphemeral(801);
        String path = "/v1/identity/" + old.id() + "/promote-thread";
        assertThat(post(null, path, promotion(old)).status()).isEqualTo(403);
        Seat moved = clear(old, unique("moved"));
        assertThat(moved.generation()).isEqualTo(old.generation());
        assertThat(post(old.token(), path, promotion(old)).status()).isEqualTo(409);
        assertThat(data(old.token(), path, promotion(old)).status()).isEqualTo(409);
        assertThat(get(null, "/v1/identity/" + old.id()).text("kind")).isEqualTo("ephemeral");
        assertThat(data(moved.token(), path, promotion(moved)).status()).isEqualTo(200);
    }

    @Test
    void threadPromotionRefusesAnEndedHolderAndARepointedIndex() {
        Seat old = bindEphemeral(802);
        String path = "/v1/identity/" + old.id() + "/promote-thread";
        clear(bindEphemeral(803), old.sessionId());
        assertThat(data(old.token(), path, promotion(old)).status()).isEqualTo(409);
        assertThat(seatEvent(old, "end").status()).isEqualTo(200);
        assertThat(post(old.token(), path, promotion(old)).status()).isEqualTo(409);
        assertThat(get(null, "/v1/identity/" + old.id()).text("kind")).isEqualTo("ephemeral");
    }

    @Test
    void threadResumeCannotUndoReleaseOrSessionMovementAtTheSameGeneration() {
        for (boolean release : new boolean[] {true, false}) {
            Seat seat = bindSeat("guarded", release ? 804 : 805);
            Map<String, Object> body = evidence(seat.sessionId(), 806, null);
            body.put("expected_generation", seat.generation());
            body.put("expected_holder", seat.evidence());
            body.put("holder_gone", seat.evidence());
            if (release) {
                assertThat(seatEvent(seat, "release").status()).isEqualTo(200);
            } else {
                clear(seat, unique("other"));
            }
            String path = "/v1/identity/" + seat.id();
            assertThat(data(null, path + "/resume-thread", body).status()).isEqualTo(409);
            assertThat(get(null, path).text("state")).isEqualTo(release ? "unheld" : "live");
        }
    }

    @Test
    void anEphemeralResumeCannotFollowAConcurrentPromotionAndRelease() {
        Seat old = bindEphemeral(810);
        String path = "/v1/identity/" + old.id();
        assertThat(data(old.token(), path + "/promote-thread", promotion(old)).status()).isEqualTo(200);
        assertThat(seatEvent(old, "release").status()).isEqualTo(200);
        Map<String, Object> body = evidence(old.sessionId(), 811, null);
        body.put("event", "resume");
        body.put("expected_generation", old.generation());
        assertThat(data(null, path + "/bind-ephemeral-thread", body).status()).isEqualTo(409);
        assertThat(get(null, path).text("state")).isEqualTo("unheld");
    }

    @Test
    void aDelayedFirstBindCannotOverwriteANamedThread() {
        String sid = unique("first");
        Map<String, Object> body = Map.of("kind", "thread_initial", "created_by", "session",
            "bind", evidence(sid, 812, null));
        Resp first = data(null, "/v1/identity", body);
        assertThat(first.status()).isEqualTo(200);
        Seat named = clear(bindSeat("winner", 813), sid);
        assertThat(data(null, "/v1/identity", body).status()).isEqualTo(409);
        assertThat(get(null, "/v1/identity/sessions/" + sid).text("identity")).isEqualTo(named.id());
    }

    @Test
    void neitherAnEphemeralResumeNorTokenRecoveryCanOverwriteANewerNamedIndex() {
        Seat old = bindEphemeral(814);
        String path = "/v1/identity/" + old.id() + "/bind-ephemeral-thread";
        Map<String, Object> body = new LinkedHashMap<>(old.evidence());
        body.put("expected_generation", old.generation());
        body.put("event", "start");
        assertThat(data(null, path, body).status()).isEqualTo(200);
        Seat named = clear(bindSeat("newer", 815), old.sessionId());
        for (String event : List.of("start", "resume")) {
            body.put("event", event);
            assertThat(data(null, path, body).status()).isEqualTo(409);
            assertThat(get(null, "/v1/identity/sessions/" + old.sessionId()).text("identity")).isEqualTo(named.id());
        }
    }

    @Test
    void replacingAnOldThreadBindingCannotOverwriteAConcurrentResume() {
        Seat old = bindSeat("competing", 807);
        Seat current = resumeInNewProcess(old, 808, true);
        Map<String, Object> body = Map.of("kind", "thread_replacement", "created_by", "session",
            "previous_identity", old.id(), "previous_generation", old.generation(),
            "bind", evidence(old.sessionId(), 809, null));
        assertThat(data(null, "/v1/identity", body).status()).isEqualTo(409);
        assertThat(get(null, "/v1/identity/sessions/" + old.sessionId()).text("identity")).isEqualTo(current.id());
    }

    @Test
    void theDataCredentialPromotesTheEphemeralItsOwnTokenNames() {
        Seat e = bindEphemeral(201);
        String name = unique("self-promoted");
        Resp r = data(e.token(), "/v1/identity/" + e.id() + "/promote", Map.of("name", name));
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        Resp shown = get(null, "/v1/identity/" + e.id());
        assertThat(shown.text("kind")).isEqualTo("seat");
        assertThat(shown.text("name")).isEqualTo(name);
    }

    @Test
    void theDataCredentialMayNotPromoteAnotherIdentitysEphemeral() {
        Seat mine = bindEphemeral(202);
        Seat theirs = bindEphemeral(203);
        Resp r = data(mine.token(), "/v1/identity/" + theirs.id() + "/promote", Map.of("name", unique("stolen")));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("not_owner");
        assertThat(get(null, "/v1/identity/" + theirs.id()).text("kind")).as("untouched").isEqualTo("ephemeral");
    }

    @Test
    void aDataPromoteWithNoTokenIsRefused() {
        Seat e = bindEphemeral(204);
        Resp r = data(null, "/v1/identity/" + e.id() + "/promote", Map.of("name", unique("tokenless")));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
        assertThat(get(null, "/v1/identity/" + e.id()).text("kind")).isEqualTo("ephemeral");
    }

    @Test
    void aDataPromoteOfAHeldSeatIsNotEphemeral() {
        Seat s = bindSeat("already-seat", 205);
        Resp r = data(s.token(), "/v1/identity/" + s.id() + "/promote", Map.of("name", unique("again")));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("not_ephemeral");
    }

    @Test
    void aDataPromoteWithASupersededTokenIsRefused() {
        Seat first = bindSeat("superseded", 206);
        resumeInNewProcess(first, 207, true);
        Resp r = data(first.token(), "/v1/identity/" + first.id() + "/promote", Map.of("name", unique("late")));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("generation_superseded");
    }

    @Test
    void aDataPromoteAfterTheEphemeralEndedIsRefused() {
        Seat e = bindEphemeral(208);
        assertThat(seatEvent(e, "end").status()).isEqualTo(200);
        Resp r = data(e.token(), "/v1/identity/" + e.id() + "/promote", Map.of("name", unique("ended")));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("identity_not_held");
    }

    // ── delegated ────────────────────────────────────────────────────────────

    private static Map<String, Object> childBind(int pid) {
        return evidence("child-" + pid, pid, null);
    }

    @Test
    void theDataCredentialDelegatesFromTheIdentityItsTokenNames() {
        Seat parent = bindSeat("parent", 211);
        Resp r = data(parent.token(), "/v1/identity/delegated", Map.of("parent", parent.id(), "bind", childBind(212)));
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(get(null, "/v1/identity/" + r.text("id")).text("parent")).isEqualTo(parent.id());
        assertThat(r.text("identity_token")).as("the child gets its own token").isNotBlank();
    }

    @Test
    void theDataCredentialMayNotDelegateFromAnotherIdentity() {
        Seat mine = bindSeat("mine", 213);
        Seat other = bindSeat("other", 214);
        Resp r = data(mine.token(), "/v1/identity/delegated", Map.of("parent", other.id(), "bind", childBind(215)));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("not_owner");
    }

    @Test
    void aDataDelegationWithNoTokenIsRefused() {
        Seat parent = bindSeat("tokenless-parent", 216);
        Resp r = data(null, "/v1/identity/delegated", Map.of("parent", parent.id(), "bind", childBind(217)));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
    }

    /** A delegated child of {@code parent}, created through the data credential: its id, generation, token and evidence. */
    private record Child(String id, int generation, String token, Map<String, Object> evidence) { }

    private Child child(Seat parent, int pid) {
        Map<String, Object> ev = childBind(pid);
        Resp made = data(parent.token(), "/v1/identity/delegated", Map.of("parent", parent.id(), "bind", ev));
        assertThat(made.status()).as(made.raw()).isEqualTo(200);
        return new Child(made.text("id"), made.json().get("generation").asInt(), made.text("identity_token"), ev);
    }

    private Map<String, Object> bindBody(Map<String, Object> ev, String event, int generation) {
        Map<String, Object> body = new LinkedHashMap<>(ev);
        body.put("event", event);
        body.put("expected_generation", generation);
        return body;
    }

    private void setState(String id, String state) {
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_RECORDS).set(IDENTITY_RECORDS.STATE, state)
            .set(IDENTITY_RECORDS.LAPSED_AT, "lapsed".equals(state) ? OffsetDateTime.now(ZoneOffset.UTC) : null)
            .where(IDENTITY_RECORDS.TENANT_ID.eq(TENANT)).and(IDENTITY_RECORDS.ID.eq(id)).execute());
    }

    /**
     * nexus-j1zen (found while building nexus-o5x5r): the data credential alone could bring an ended delegated child back
     * with {@code start}, because that bind needs no token and acquire did not check the kind. A delegated identity
     * is not started or resumed from the data credential (round 2 widened this to every state: see the live-child test).
     */
    @Test
    void aDataStartWithNoTokenMayNotReviveAnEndedDelegatedChild() {
        Seat parent = bindSeat("revive-parent", 218);
        Child c = child(parent, 219);
        assertThat(data(null, "/v1/identity/" + c.id() + "/bind", bindBody(c.evidence(), "end", c.generation())).status()).isEqualTo(200);
        String bind = "/v1/identity/" + c.id() + "/bind";

        Resp r = data(null, bind, bindBody(childBind(220), "start", c.generation()));

        assertThat(r.text("identity_token")).as(r.raw()).isNull();
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("delegated_not_restartable");
        assertThat(get(null, "/v1/identity/" + c.id()).text("state")).as("still ended").isEqualTo("ended");
    }

    @Test
    void aDataResumeMayNotReviveAnEndedDelegatedChildEitherWithOrWithoutTheChildsOwnToken() {
        Seat parent = bindSeat("resume-parent", 221);
        Child c = child(parent, 222);
        assertThat(data(null, "/v1/identity/" + c.id() + "/bind", bindBody(c.evidence(), "end", c.generation())).status()).isEqualTo(200);
        String bind = "/v1/identity/" + c.id() + "/bind";

        for (String token : new String[] {null, c.token(), parent.token()}) {
            Resp r = data(token, bind, bindBody(c.evidence(), "resume", c.generation()));
            assertThat(r.status()).as("resume with token " + (token == null ? "none" : "given") + ": " + r.raw()).isEqualTo(403);
            assertThat(r.text("identity_token")).isNull();
        }
        Resp fork = data(c.token(), bind, bindBody(childBind(223), "fork", c.generation()));
        assertThat(fork.status()).as("a fork of an ended child is no way back either: " + fork.raw()).isGreaterThanOrEqualTo(400);
        assertThat(fork.text("identity_token")).isNull();
        assertThat(get(null, "/v1/identity/" + c.id()).text("state")).isEqualTo("ended");
    }

    @Test
    void aDataStartOrResumeMayNotBringBackALapsedDelegatedChildButRenewStillExtendsItWithNoToken() {
        Seat parent = bindSeat("lapse-parent", 224);
        Child c = child(parent, 225);
        String bind = "/v1/identity/" + c.id() + "/bind";
        setState(c.id(), "lapsed");

        for (String event : new String[] {"start", "resume"}) {
            Resp r = data(null, bind, bindBody(c.evidence(), event, c.generation()));
            assertThat(r.status()).as("lapsed " + event + ": " + r.raw()).isEqualTo(403);
            assertThat(r.error()).isEqualTo("delegated_not_restartable");
            assertThat(r.text("identity_token")).isNull();
        }
        assertThat(get(null, "/v1/identity/" + c.id()).text("state")).as("not revived").isEqualTo("lapsed");

        Resp renewed = data(null, "/v1/identity/" + c.id() + "/renew", Map.of("generation", c.generation()));
        assertThat(renewed.status()).as("the dispatcher's renewal revives it: " + renewed.raw()).isEqualTo(200);
        assertThat(renewed.text("identity_token")).as("a renewal hands out no token").isNull();
        assertThat(get(null, "/v1/identity/" + c.id()).text("state")).isEqualTo("live");
    }

    /**
     * nexus-j1zen, review round 2: a tokenless renew revives a lapsed child, and a live child needs no renew, so a start or
     * resume that names the holder's own host, pid and started_at (all readable on the board) must not hand out a token in
     * either state.
     */
    @Test
    void aRenewedLapsedChildAndALiveChildAreNotStartedOrResumedWithTheHoldersOwnEvidence() {
        Seat parent = bindSeat("evidence-parent", 237);
        Child lapsed = child(parent, 238);
        setState(lapsed.id(), "lapsed");
        assertThat(data(null, "/v1/identity/" + lapsed.id() + "/renew", Map.of("generation", lapsed.generation())).status())
            .isEqualTo(200);
        Child live = child(parent, 239);

        for (Child c : new Child[] {lapsed, live}) {
            for (String event : new String[] {"start", "resume"}) {
                Resp r = data(null, "/v1/identity/" + c.id() + "/bind", bindBody(c.evidence(), event, c.generation()));
                assertThat(r.status()).as(c.id() + " " + event + ": " + r.raw()).isEqualTo(403);
                assertThat(r.error()).isEqualTo("delegated_not_restartable");
                assertThat(r.text("identity_token")).as(c.id() + " " + event + " returns no token").isNull();
            }
        }
        assertThat(get(null, "/v1/identity/" + lapsed.id()).text("state")).isEqualTo("live");
        assertThat(get(null, "/v1/identity/" + live.id()).text("state")).isEqualTo("live");
    }

    @Test
    void theParentsOwnLiveChildIsStillRenewedRefreshedAndEnded() {
        Seat parent = bindSeat("live-parent", 226);
        Child c = child(parent, 227);
        String bind = "/v1/identity/" + c.id() + "/bind";

        assertThat(data(null, "/v1/identity/" + c.id() + "/renew", Map.of("generation", c.generation())).status()).isEqualTo(200);
        Resp refreshed = data(c.token(), bind, bindBody(c.evidence(), "refresh", c.generation()));
        assertThat(refreshed.status()).as(refreshed.raw()).isEqualTo(200);
        assertThat(refreshed.text("identity_token")).isNotBlank();
        Resp stranger = data(null, bind, bindBody(childBind(228), "start", c.generation()));
        assertThat(stranger.status()).as("a data start of a delegated child is refused whoever sends it: " + stranger.raw()).isEqualTo(403);
        assertThat(stranger.error()).isEqualTo("delegated_not_restartable");
        assertThat(stranger.text("identity_token")).isNull();
        assertThat(data(null, bind, bindBody(c.evidence(), "end", c.generation())).status()).isEqualTo(200);
        assertThat(get(null, "/v1/identity/" + c.id()).text("state")).isEqualTo("ended");
    }

    @Test
    void theTenantCredentialKeepsItsRulesForADelegatedChild() {
        Seat parent = bindSeat("tenant-parent", 229);
        Child c = child(parent, 230);
        String bind = "/v1/identity/" + c.id() + "/bind";
        assertThat(post(null, bind, bindBody(c.evidence(), "end", c.generation())).status()).isEqualTo(200);

        Resp r = post(null, bind, bindBody(childBind(231), "start", c.generation()));

        assertThat(r.status()).as("the tenant credential is the operator's: " + r.raw()).isEqualTo(200);
        assertThat(r.text("identity_token")).isNotBlank();
    }

    @Test
    void aSeatRestartedByTheDataCredentialAfterItEndedStillStartsAndGetsAToken() {
        Seat seat = bindSeat("restart-seat", 232);
        assertThat(seatEvent(seat, "end").status()).isEqualTo(200);
        Map<String, Object> ev = evidence("sess-restart-232", 233, null);

        Resp r = data(null, "/v1/identity/" + seat.id() + "/bind", bindBody(ev, "start", seat.generation()));

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("identity_token")).as("a seat's start from the data credential is unchanged").isNotBlank();
    }

    @Test
    void aNewChildIsStillCreatedThroughTheDataCredentialAfterAnotherEnded() {
        Seat parent = bindSeat("again-parent", 234);
        Child first = child(parent, 235);
        assertThat(data(null, "/v1/identity/" + first.id() + "/bind", bindBody(first.evidence(), "end", first.generation())).status())
            .isEqualTo(200);

        Child second = child(parent, 236);

        assertThat(second.id()).isNotEqualTo(first.id());
        assertThat(second.token()).isNotBlank();
    }

    // ── create a seat ────────────────────────────────────────────────────────

    @Test
    void theDataCredentialCreatesAnUnheldSeatStampedWithItsTokensIdentity() {
        Seat caller = bindEphemeral(221);
        String name = unique("made-by-data");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("kind", "seat");
        body.put("name", name);
        body.put("created_by", "identity:i999999");      // the body may not name another creator
        Resp r = data(caller.token(), "/v1/identity", body);
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        Resp shown = get(null, "/v1/identity/" + r.text("id"));
        assertThat(shown.text("created_by")).isEqualTo("identity:" + caller.id());
        assertThat(shown.text("state")).as("it starts unheld: it touches no identity").isEqualTo("unheld");
    }

    @Test
    void aDataSeatCreateWithNoTokenIsRefused() {
        Resp r = data(null, "/v1/identity", Map.of("kind", "seat", "name", unique("tokenless-seat"), "created_by", "sam"));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
    }

    @Test
    void aDataSeatCreateWithATokenWhoseIdentityWasLetGoIsRefused() {
        Seat caller = bindEphemeral(222);
        assertThat(seatEvent(caller, "end").status()).isEqualTo(200);
        Resp r = data(caller.token(), "/v1/identity", Map.of("kind", "seat", "name", unique("after-end"), "created_by", "x"));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("identity_not_held");
    }

    @Test
    void aDataSeatCreateOrDelegationWithASupersededTokenIsRefused() {
        Seat first = bindSeat("superseded-create", 223);
        resumeInNewProcess(first, 224, true);
        Resp seat = data(first.token(), "/v1/identity", Map.of("kind", "seat", "name", unique("late-seat"), "created_by", "x"));
        assertThat(seat.status()).as(seat.raw()).isEqualTo(409);
        assertThat(seat.error()).isEqualTo("generation_superseded");
        Resp child = data(first.token(), "/v1/identity/delegated", Map.of("parent", first.id(), "bind", childBind(225)));
        assertThat(child.status()).as(child.raw()).isEqualTo(409);
        assertThat(child.error()).isEqualTo("generation_superseded");
    }

    @Test
    void aDataDelegationNamingNoParentIsABadRequestNotAWrite() {
        Seat caller = bindSeat("no-parent", 226);
        Resp r = data(caller.token(), "/v1/identity/delegated", Map.of("bind", childBind(227)));
        assertThat(r.status()).as(r.raw()).isEqualTo(400);
    }

    @Test
    void aDataDelegationMayNotTakeASessionAnotherIdentityHolds() {
        Seat parent = bindSeat("session-parent", 228);
        Seat other = bindEphemeral(229);
        Map<String, Object> bind = new LinkedHashMap<>(childBind(230));
        bind.put("session_id", other.sessionId());          // the other identity's session
        Resp r = data(parent.token(), "/v1/identity/delegated", Map.of("parent", parent.id(), "bind", bind));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("session_held");
        assertThat(get(null, "/v1/identity/sessions/" + other.sessionId()).text("identity")).as("unchanged").isEqualTo(other.id());
    }

    @Test
    void theTenantCredentialStillCannotStampAnIdentityCreator() {
        Resp r = post(null, "/v1/identity", Map.of("kind", "seat", "name", unique("forged"), "created_by", "identity:i77"));
        assertThat(r.status()).as("only a data credential's own token writes an identity: creator").isEqualTo(400);
        assertThat(r.error()).isEqualTo("bad_created_by");
    }

    // ── the cap (Sam 2026-11-19, engine 0.1.198: "cap 5") ──────────────────────

    private Resp dataSeat(String token, String stem) {
        return data(token, "/v1/identity", Map.of("kind", "seat", "name", unique(stem), "created_by", "x"));
    }

    @Test
    void anIdentityCreatesAtMostFiveSeatsThroughTheDataCredential() {
        Seat caller = bindEphemeral(251);
        for (int i = 0; i < 5; i++) {
            Resp r = dataSeat(caller.token(), "capped-" + i);
            assertThat(r.status()).as("seat " + (i + 1) + ": " + r.raw()).isEqualTo(200);
        }
        Resp sixth = dataSeat(caller.token(), "capped-6");
        assertThat(sixth.status()).as(sixth.raw()).isEqualTo(409);
        assertThat(sixth.error()).isEqualTo("seat_limit");
    }

    @Test
    void theCapIsPerIdentityAndTheTenantCredentialIsUncapped() {
        Seat full = bindEphemeral(252);
        for (int i = 0; i < 5; i++) {
            assertThat(dataSeat(full.token(), "full-" + i).status()).isEqualTo(200);
        }
        assertThat(dataSeat(full.token(), "full-over").error()).isEqualTo("seat_limit");
        Seat other = bindEphemeral(253);
        assertThat(dataSeat(other.token(), "other").status()).as("another identity has its own five").isEqualTo(200);
        for (int i = 0; i < 6; i++) {
            Resp t = post(null, "/v1/identity", Map.of("kind", "seat", "name", unique("tenant-uncapped-" + i), "created_by", "sam"));
            assertThat(t.status()).as("the tenant credential has no cap: " + t.raw()).isEqualTo(200);
        }
    }

    // ── refresh and fork need the identity's own live token (Sam 2026-11-19, option A; engine 0.1.198) ──

    private Resp dataBind(String token, Seat s, String event, Map<String, Object> extra) {
        Map<String, Object> body = new LinkedHashMap<>(s.evidence());
        body.put("event", event);
        body.put("expected_generation", s.generation());
        body.putAll(extra);
        return data(token, "/v1/identity/" + s.id() + "/bind", body);
    }

    @Test
    void aDataRefreshWithTheIdentitysOwnLiveTokenMintsANewOne() {
        Seat s = bindSeat("refresh-own", 261);
        Resp r = dataBind(s.token(), s, "refresh", Map.of());
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("identity_token")).isNotBlank();
    }

    @Test
    void aDataRefreshWithNoTokenIsRefusedEvenNamingTheHolderProcess() {
        Seat s = bindSeat("refresh-tokenless", 262);
        Resp r = dataBind(null, s, "refresh", Map.of());          // s.evidence() names the holder's host, pid and start
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
    }

    @Test
    void aDataRefreshWithAnotherIdentitysTokenIsRefused() {
        Seat victim = bindSeat("refresh-victim", 263);
        Seat other = bindSeat("refresh-other", 264);
        Resp r = dataBind(other.token(), victim, "refresh", Map.of());
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("not_owner");
    }

    @Test
    void aDataRefreshWithASupersededTokenIsRefused() {
        Seat first = bindSeat("refresh-superseded", 265);
        Seat second = resumeInNewProcess(first, 266, true);
        Resp r = data(first.token(), "/v1/identity/" + first.id() + "/bind",
            new LinkedHashMap<>(Map.of("event", "refresh", "expected_generation", second.generation())));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("generation_superseded");
    }

    @Test
    void aDataForkNeedsTheIdentitysOwnLiveTokenToo() {
        Seat s = bindSeat("fork-guard", 267);
        Map<String, Object> fork = Map.of("session_id", "sess-fork-" + s.pid(), "prior_session_id", s.sessionId());
        Resp tokenless = dataBind(null, s, "fork", fork);
        assertThat(tokenless.status()).as(tokenless.raw()).isEqualTo(403);
        assertThat(tokenless.error()).isEqualTo("identity_token_required");
        Resp own = dataBind(s.token(), s, "fork", fork);
        assertThat(own.status()).as(own.raw()).isEqualTo(200);
    }

    @Test
    void theTenantCredentialStillRefreshesWithoutAToken() {
        Seat s = bindSeat("tenant-refresh", 268);
        assertThat(seatEvent(s, "refresh").status()).as("the tenant credential is the trust boundary").isEqualTo(200);
    }

    @Test
    void aDataRefreshCannotReviveASeatWhoseHolderWasRecordedGone() {
        Seat s = bindSeat("refresh-lapsed-gone", 271);
        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_RECORDS).set(IDENTITY_RECORDS.STATE, "lapsed")
            .set(IDENTITY_RECORDS.LAPSED_AT, now).set(IDENTITY_RECORDS.GONE_AT, now)
            .where(IDENTITY_RECORDS.TENANT_ID.eq(TENANT)).and(IDENTITY_RECORDS.ID.eq(s.id())).execute());
        Resp r = dataBind(s.token(), s, "refresh", Map.of());
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("identity_not_held");
        assertThat(get(null, "/v1/identity/" + s.id()).text("state")).as("not revived by a stale token").isEqualTo("lapsed");
    }

    @Test
    void aDataRefreshOfAnEndedIdentityIsRefused() {
        Seat e = bindEphemeral(272);
        assertThat(seatEvent(e, "end").status()).isEqualTo(200);
        Resp r = dataBind(e.token(), e, "refresh", Map.of());
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("identity_not_held");
    }

    @Test
    void aDataRefreshWithAnExpiredTokenIsRefusedWithNoGrace() {
        Seat s = bindSeat("refresh-expired", 273);
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_TOKENS)
            .set(IDENTITY_TOKENS.EXPIRES_AT, OffsetDateTime.now(ZoneOffset.UTC).minusMinutes(1))
            .where(IDENTITY_TOKENS.IDENTITY_ID.eq(s.id())).execute());
        Resp r = dataBind(s.token(), s, "refresh", Map.of());
        assertThat(r.status()).as("the bind route ignores an expired token, so the fence sees none: " + r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
    }

    @Test
    void theCapCountsACreatedSeatThatWasLaterBound() {
        Seat caller = bindEphemeral(274);
        String firstId = null;
        for (int i = 0; i < 5; i++) {
            Resp r = dataSeat(caller.token(), "bound-later-" + i);
            assertThat(r.status()).isEqualTo(200);
            if (firstId == null) firstId = r.text("id");
        }
        Map<String, Object> start = new LinkedHashMap<>(evidence("sess-bound-" + firstId, 275, null));
        start.put("event", "start");
        start.put("expected_generation", 0);
        assertThat(post(null, "/v1/identity/" + firstId + "/bind", start).status()).isEqualTo(200);
        assertThat(dataSeat(caller.token(), "bound-later-6").error()).as("counted in every state").isEqualTo("seat_limit");
    }

    @Test
    void concurrentCreatesOfOneIdentityCannotPassTheCap() throws Exception {
        Seat caller = bindEphemeral(276);
        for (int i = 0; i < 4; i++) {
            assertThat(dataSeat(caller.token(), "race-pre-" + i).status()).isEqualTo(200);
        }
        int racers = 8;
        ExecutorService pool = Executors.newFixedThreadPool(racers);
        CountDownLatch go = new CountDownLatch(1);
        List<Future<Resp>> results = new ArrayList<>();
        try {
            for (int i = 0; i < racers; i++) {
                int n = i;
                results.add(pool.submit(() -> {
                    go.await();
                    return dataSeat(caller.token(), "race-" + n);
                }));
            }
            go.countDown();
            int ok = 0;
            int limited = 0;
            for (Future<Resp> f : results) {
                Resp r = f.get();
                if (r.status() == 200) ok++;
                else if ("seat_limit".equals(r.error())) limited++;
            }
            assertThat(ok).as("exactly one create takes the fifth place").isEqualTo(1);
            assertThat(limited).isEqualTo(racers - 1);
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    void anUnleasedOwnersTokenlessForkIsRefusedThoughItsOtherWritesStayOpen() {
        // The boundary is a decision (folio/marginalia 2026-11-19): the fence lets a Desktop (unleased) owner write its
        // families without a token, labelled unattested; the five routes that mint a token or make an identity
        // (refresh, fork, promote, delegated and seat create) need the caller's own live token, unleased or not.
        Seat desktop = bindSeat("desktop", 281, "unleased");
        Resp fork = dataBind(null, desktop, "fork", Map.of("session_id", "sess-desktop-fork", "prior_session_id", desktop.sessionId()));
        assertThat(fork.status()).as(fork.raw()).isEqualTo(403);
        assertThat(fork.error()).isEqualTo("identity_token_required");
        Resp join = call(DATA_TOKEN, null, null, "POST", "/v1/identity/" + desktop.id() + "/memberships",
            Map.of("group", unique("crew"), "role", "member"));
        assertThat(join.status()).as("an unleased owner's tokenless membership write stays open: " + join.raw()).isEqualTo(200);
        assertThat(join.headers().firstValue("X-Nexus-Unattested")).as("labelled unattested").hasValue("true");
    }

    // ── what stays as it was ─────────────────────────────────────────────────

    @Test
    void purgeStaysTenantOnlyEvenWithAToken() {
        Seat s = bindSeat("tenant-only", 231);
        Resp r = data(s.token(), "/v1/identity/" + s.id() + "/purge", Map.of("operator", true));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("forbidden");
    }

    // ── rename (Sam 2026-12-21, own seat only) ───────────────────────────────────────────────────────────────

    private void putThreadsEntry(String title, String identityId) {
        scope.withTenant(TENANT, ctx -> ctx.insertInto(MEMORY)
            .set(MEMORY.TENANT_ID, TENANT).set(MEMORY.PROJECT, "threads").set(MEMORY.TITLE, title)
            .set(MEMORY.CONTENT, "identity: " + identityId + "\n## the work\nstate: running\n")
            .set(MEMORY.TIMESTAMP, OffsetDateTime.now(ZoneOffset.UTC)).execute());
    }

    private List<String> threadsTitles() {
        return scope.withTenant(TENANT, ctx -> ctx.select(MEMORY.TITLE).from(MEMORY)
            .where(MEMORY.TENANT_ID.eq(TENANT)).and(MEMORY.PROJECT.eq("threads")).fetch(MEMORY.TITLE));
    }

    @Test
    void theDataCredentialRenamesTheSeatItsOwnTokenNamesAndTheBoardEntryFollows() {
        Seat s = bindSeat("rename-own", 291);
        putThreadsEntry(s.name(), s.id());
        String to = unique("renamed-own");
        Resp r = data(s.token(), "/v1/identity/rename", Map.of("old", s.name(), "new", to));
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("name")).isEqualTo(to);
        assertThat(r.text("renamed_from")).isEqualTo(s.name());
        assertThat(r.json().path("board_entries_retitled").asInt()).isEqualTo(1);
        assertThat(get(null, "/v1/identity/" + s.id()).text("name")).isEqualTo(to);
        assertThat(get(null, "/v1/identity/alias/" + s.name()).text("state")).isEqualTo("retired");
        assertThat(threadsTitles()).contains(to).doesNotContain(s.name());
        // The seat's own token still holds: a rename is no new binding.
        Seat renamed = new Seat(s.id(), to, s.generation(), s.token(), s.sessionId(), s.pid(), s.evidence());
        String again = unique("renamed-twice");
        assertThat(data(renamed.token(), "/v1/identity/rename", Map.of("old", s.id(), "new", again)).status()).isEqualTo(200);
    }

    @Test
    void aDataRenameWithAnotherIdentitysTokenIsRefusedAndNothingChanges() {
        Seat mine = bindSeat("rename-mine", 292);
        Seat theirs = bindSeat("rename-theirs", 293);
        Resp r = data(mine.token(), "/v1/identity/rename", Map.of("old", theirs.name(), "new", unique("stolen-name")));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("not_owner");
        Resp byId = data(mine.token(), "/v1/identity/rename", Map.of("old", theirs.id(), "new", unique("stolen-id")));
        assertThat(byId.status()).as(byId.raw()).isEqualTo(403);
        assertThat(byId.error()).isEqualTo("not_owner");
        assertThat(get(null, "/v1/identity/" + theirs.id()).text("name")).isEqualTo(theirs.name());
    }

    @Test
    void aDataRenameWithNoTokenIsRefused() {
        Seat s = bindSeat("rename-tokenless", 294);
        Resp r = data(null, "/v1/identity/rename", Map.of("old", s.name(), "new", unique("tokenless-new")));
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
        assertThat(get(null, "/v1/identity/" + s.id()).text("name")).isEqualTo(s.name());
    }

    @Test
    void aDataRenameWithASupersededTokenIsRefused() {
        Seat first = bindSeat("rename-superseded", 295);
        resumeInNewProcess(first, 296, true);
        Resp r = data(first.token(), "/v1/identity/rename", Map.of("old", first.name(), "new", unique("late")));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("generation_superseded");
        assertThat(get(null, "/v1/identity/" + first.id()).text("name")).isEqualTo(first.name());
    }

    @Test
    void aDataRenameToATakenNameIsTheExistingCollisionAndKeepsTheName() {
        Seat s = bindSeat("rename-collide", 297);
        Seat other = bindSeat("rename-collide-other", 298);
        Resp r = data(s.token(), "/v1/identity/rename", Map.of("old", s.name(), "new", other.name()));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("name_taken");
        assertThat(get(null, "/v1/identity/" + s.id()).text("name")).isEqualTo(s.name());
    }

    @Test
    void aDataRenameOfAnUnknownNameIs404AndOfAnEphemeralIsNotASeat() {
        Seat e = bindEphemeral(299);
        Resp unknown = data(e.token(), "/v1/identity/rename", Map.of("old", unique("nobody"), "new", unique("x")));
        assertThat(unknown.status()).as(unknown.raw()).isEqualTo(404);
        assertThat(unknown.error()).isEqualTo("unknown_name");
        Resp eph = data(e.token(), "/v1/identity/rename", Map.of("old", e.id(), "new", unique("eph-new")));
        assertThat(eph.status()).as(eph.raw()).isEqualTo(409);
        assertThat(eph.error()).isEqualTo("not_a_seat");
    }

    @Test
    void aDataRenameWithTheTokenOfASeatThatEndedOrWasReleasedIsRefused() {
        // All seats of this harness share host h1; the refusal is the fence's, not a host check.
        Seat ended = bindSeat("rename-ended", 303);
        assertThat(seatEvent(ended, "end").status()).isEqualTo(200);
        Resp r = data(ended.token(), "/v1/identity/rename", Map.of("old", ended.name(), "new", unique("after-end")));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("identity_not_held");
        Seat released = bindSeat("rename-released", 304);
        assertThat(seatEvent(released, "release").status()).isEqualTo(200);
        Resp rr = data(released.token(), "/v1/identity/rename", Map.of("old", released.name(), "new", unique("after-release")));
        assertThat(rr.status()).as(rr.raw()).isEqualTo(409);
        assertThat(rr.error()).isEqualTo("identity_not_held");
        assertThat(get(null, "/v1/identity/" + ended.id()).text("name")).isEqualTo(ended.name());
    }

    @Test
    void aDataRenameNamingARetiredAliasInGraceIsUnknownName() {
        Seat s = bindSeat("rename-retired", 305);
        String second = unique("second-name");
        assertThat(post(null, "/v1/identity/rename", Map.of("old", s.name(), "new", second)).status()).isEqualTo(200);
        Resp r = data(s.token(), "/v1/identity/rename", Map.of("old", s.name(), "new", unique("third-name")));
        assertThat(r.status()).as(r.raw()).isEqualTo(404);
        assertThat(r.error()).isEqualTo("unknown_name");
        assertThat(get(null, "/v1/identity/" + s.id()).text("name")).isEqualTo(second);
    }

    @Test
    void aDataRenameOfADelegatedIdentityWithItsOwnTokenIsNotASeat() {
        Seat parent = bindSeat("rename-parent", 306);
        Child c = child(parent, 307);
        Resp r = data(c.token(), "/v1/identity/rename", Map.of("old", c.id(), "new", unique("child-new")));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("not_a_seat");
    }

    @Test
    void aDataRenameWhoseBoardTitleIsTakenRollsTheAliasBack() {
        Seat s = bindSeat("rename-board", 308);
        String to = unique("board-taken");
        putThreadsEntry(s.name(), s.id());
        putThreadsEntry(to, "i999999");
        Resp r = data(s.token(), "/v1/identity/rename", Map.of("old", s.name(), "new", to));
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("board_title_taken");
        assertThat(get(null, "/v1/identity/" + s.id()).text("name")).isEqualTo(s.name());
        assertThat(get(null, "/v1/identity/alias/" + s.name()).text("state")).isEqualTo("live");
        assertThat(get(null, "/v1/identity/alias/" + to).status()).isEqualTo(404);
    }

    @Test
    void theTenantCredentialStillRenamesAnySeatWithNoToken() {
        Seat s = bindSeat("rename-tenant", 300);
        String to = unique("tenant-renamed");
        Resp r = post(null, "/v1/identity/rename", Map.of("old", s.name(), "new", to));
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(get(null, "/v1/identity/" + s.id()).text("name")).isEqualTo(to);
    }

    // ── gone (Sam 2026-12-08, ask i256-gone-scope option 1) ─────────────────────────────────────────────────────

    private Resp dataGone(String identityToken, Seat target) {
        return data(identityToken, "/v1/identity/" + target.id() + "/gone", Map.of("expected_generation",
            target.generation(), "holder_gone", Map.of("host", "h1", "pid", target.pid(),
                "started_at", target.evidence().get("started_at"), "proc_start", target.evidence().get("proc_start"))));
    }

    private void lapseLongAgo(Seat s) {
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_RECORDS)
            .set(IDENTITY_RECORDS.LAST_RENEWAL, OffsetDateTime.now(ZoneOffset.UTC).minusSeconds(2000))
            .where(IDENTITY_RECORDS.TENANT_ID.eq(TENANT)).and(IDENTITY_RECORDS.ID.eq(s.id())).execute());
    }

    @Test
    void theDataCredentialRecordsGoneForALapsedHolderOnItsHostWithItsOwnToken() {
        Seat caller = bindSeat("gone-caller", 251);
        Seat target = bindSeat("gone-target", 252);
        assertThat(dataGone(null, target).error()).as("no token").isEqualTo("identity_token_required");
        Resp live = dataGone(caller.token(), target);
        assertThat(live.status()).as(live.raw()).isEqualTo(409);
        assertThat(live.error()).as("the holder is live").isEqualTo("not_lapsed");
        lapseLongAgo(target);
        Resp r = dataGone(caller.token(), target);
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.json().path("recorded").asBoolean()).isTrue();
        assertThat(r.text("state")).isEqualTo("lapsed");
        assertThat(r.text("gone_at")).isNotNull();
    }

    @Test
    void aDataGoneWithAnExpiredOrUnknownTokenIs401ItIsNotIgnored() {
        // Unlike a bind, /gone does not treat an expired token as none: AuthFilter answers 401 (body error
        // "unauthorized"; the reason "identity_token_expired" is only logged), on an engine before this change as well.
        Seat caller = bindSeat("gone-expired-caller", 256);
        Seat target = bindSeat("gone-expired-target", 257);
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_TOKENS)
            .set(IDENTITY_TOKENS.EXPIRES_AT, OffsetDateTime.now(ZoneOffset.UTC).minusMinutes(1))
            .where(IDENTITY_TOKENS.IDENTITY_ID.eq(caller.id())).execute());
        Resp expired = dataGone(caller.token(), target);
        assertThat(expired.status()).as(expired.raw()).isEqualTo(401);
        assertThat(expired.error()).isEqualTo("unauthorized");
        Resp unknown = dataGone("not-a-token", target);
        assertThat(unknown.status()).as(unknown.raw()).isEqualTo(401);
        assertThat(unknown.error()).isEqualTo("unauthorized");
    }

    @Test
    void aDataGoneWithASupersededIdentitysTokenIsRefused() {
        Seat target = bindSeat("gone-target-2", 253);
        Seat first = bindSeat("gone-superseded", 254);
        resumeInNewProcess(first, 255, true);
        lapseLongAgo(target);
        Resp r = dataGone(first.token(), target);
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("generation_superseded");
        assertThat(get(null, "/v1/identity/" + target.id()).text("gone_at")).isNull();
    }

    @Test
    void theTenantCredentialStillPromotesCreatesAndDelegatesWithoutAToken() {
        Seat e = bindEphemeral(241);
        assertThat(post(null, "/v1/identity/" + e.id() + "/promote", Map.of("name", unique("tenant-promoted"))).status())
            .isEqualTo(200);
        Resp seat = post(null, "/v1/identity", Map.of("kind", "seat", "name", unique("tenant-seat"), "created_by", "sam"));
        assertThat(seat.status()).isEqualTo(200);
        assertThat(get(null, "/v1/identity/" + seat.text("id")).text("created_by")).isEqualTo("sam");
        Seat parent = bindSeat("tenant-parent", 242);
        assertThat(post(null, "/v1/identity/delegated", Map.of("parent", parent.id(), "bind", childBind(243))).status())
            .isEqualTo(200);
    }

    @Test
    void theVersionBodyAdvertisesSelfServiceSeats() {
        Resp v = call(TENANT_TOKEN, null, null, "GET", "/version", null);
        assertThat(v.status()).isEqualTo(200);
        assertThat(v.json().path("identity_self_seat_supported").asBoolean(false)).isTrue();
    }
}
