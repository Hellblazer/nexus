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
import java.util.Map;

import static dev.nexus.service.http.IdentityTestEnv.ev;
import static dev.nexus.service.http.IdentityTestEnv.verdictOf;
import static dev.nexus.service.http.IdentityTestEnv.with;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-253 Step 1 (nexus-hczdo.1.1): the {@code gone} route. A client's verdict that the current holder is dead is
 * recorded only when it names the identity's current holder (host, pid, {@code started_at}, {@code proc_start})
 * under the same compare-and-set, so a sweep cannot mark a binding that was rebound a moment earlier. The row
 * carries the dead holder's fields; a repeat is a no-op; a lapsed holder can be reported gone; an ended or released
 * identity has no holder to mark.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class IdentityGoneRouteTest {

    IdentityTestEnv env;

    @BeforeAll
    void up() throws Exception {
        env = IdentityTestEnv.start();
    }

    @AfterAll
    void down() throws Exception {
        env.close();
    }

    private Resp gone(String t, String id, int generation, Map<String, Object> verdict) {
        return env.post(t, "/" + id + "/gone", Map.of("expected_generation", generation, "holder_gone", verdict));
    }

    @Test
    void goneIsRecordedForTheCurrentHolderAndSetsTheStateToLapsedWhateverTheLease() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "alpha");
        Map<String, Object> holder = with(ev("s1", 11, 110), "lease", "unleased");
        env.bind(t, id, "start", 0, holder);
        Resp r = gone(t, id, 1, verdictOf(holder));
        assertThat(r.status()).isEqualTo(200);
        assertThat(r.body().get("recorded")).isEqualTo(true);
        assertThat(r.str("state")).isEqualTo("lapsed");
        assertThat(r.str("gone_at")).isEqualTo(env.clock.instant().toString());
        assertThat(env.events(t, id)).containsExactly("start", "gone");
        var row = env.log(t, id).get(1);
        assertThat(row).containsEntry("event", "gone").containsEntry("host", "h1").containsEntry("pid", 11)
            .containsEntry("proc_start", holder.get("proc_start")).containsEntry("session_id", "s1")
            .containsEntry("generation", 1);
        assertThat(((Number) row.get("started_at")).longValue()).isEqualTo(110L);
        assertThat(row.get("holder_gone")).isNotNull();
    }

    @Test
    void aRepeatedVerdictForTheSameHolderIsANoOp() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "beta");
        Map<String, Object> holder = ev("s1", 12, 120);
        env.bind(t, id, "start", 0, holder);
        gone(t, id, 1, verdictOf(holder));
        env.clock.advance(Duration.ofHours(1));
        Resp again = gone(t, id, 1, verdictOf(holder));
        assertThat(again.status()).isEqualTo(200);
        assertThat(again.body().get("recorded")).isEqualTo(false);
        assertThat(env.events(t, id)).as("no second row").containsExactly("start", "gone");
        assertThat(again.str("gone_at")).as("the clock keeps its first start").isNotEqualTo(env.clock.instant().toString());
    }

    @Test
    void aVerdictIsRefusedOnceTheSeatWasRebound() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "gamma");
        Map<String, Object> old = ev("s1", 13, 130);
        env.bind(t, id, "start", 0, old);
        env.bind(t, id, "end", 1, Map.of());
        env.bind(t, id, "start", 1, ev("s2", 14, 140));
        // The sweep read generation 1 and is late: the compare-and-set refuses it.
        Resp stale = gone(t, id, 1, verdictOf(old));
        assertThat(stale.status()).isEqualTo(409);
        assertThat(stale.error()).isEqualTo("generation_conflict");
        // Even at the current generation the old holder is not the holder any more.
        Resp wrong = gone(t, id, 2, verdictOf(old));
        assertThat(wrong.status()).isEqualTo(409);
        assertThat(wrong.error()).isEqualTo("holder_mismatch");
        assertThat(env.show(t, id)).containsEntry("state", "live");
        assertThat(env.events(t, id)).containsExactly("start", "end", "start");
        // A verdict that differs from the holder in one field only (proc_start) is refused too.
        Resp field = gone(t, id, 2, with(verdictOf(ev("s2", 14, 140)), "proc_start", "2000-01-01T00:00:00Z"));
        assertThat(field.error()).isEqualTo("holder_mismatch");
    }

    @Test
    void aVerdictIsRefusedWhenTheCurrentRowIsAnEndOrARelease() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "delta");
        Map<String, Object> holder = ev("s1", 15, 150);
        env.bind(t, id, "start", 0, holder);
        env.bind(t, id, "release", 1, holder);
        assertThat(gone(t, id, 1, verdictOf(holder)).error()).as("after a release").isEqualTo("not_held");
        env.bind(t, id, "start", 1, holder);
        env.bind(t, id, "end", 2, Map.of());
        assertThat(gone(t, id, 2, verdictOf(holder)).error()).as("after an end").isEqualTo("not_held");
        assertThat(gone(t, "i987654", 1, verdictOf(holder)).status()).isEqualTo(404);
        assertThat(env.post(t, "/" + id + "/gone", Map.of("expected_generation", 2)).status()).isEqualTo(400);
        assertThat(env.post(t, "/" + id + "/gone", Map.of("holder_gone", verdictOf(holder))).status()).isEqualTo(400);
    }

    @Test
    void aLapsedHolderCanBeReportedGoneAndTheLapseRowComesFirst() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "epsilon");
        Map<String, Object> holder = ev("s1", 16, 160);
        env.bind(t, id, "start", 0, holder);
        env.clock.advance(Duration.ofSeconds(400));
        Resp r = gone(t, id, 1, verdictOf(holder));
        assertThat(r.status()).isEqualTo(200);
        assertThat(env.events(t, id)).containsExactly("start", "lapse", "gone");
    }

    @Test
    void aRecordedGoneFreesTheSeatForAnyNewProcessAndARenewalFromTheHolderRevivesIt() {
        String t = IdentityTestEnv.freshTenant();
        String freed = env.createSeat(t, "zeta");
        Map<String, Object> holder = with(ev("s1", 17, 170), "lease", "unleased");
        env.bind(t, freed, "start", 0, holder);
        gone(t, freed, 1, verdictOf(holder));
        Resp next = env.bind(t, freed, "start", 1, ev("s2", 18, 180));
        assertThat(next.status()).as("the recorded verdict frees an unleased seat").isEqualTo(200);
        assertThat(next.integer("generation")).isEqualTo(2);
        assertThat(next.body().get("gone_at")).isNull();

        String revived = env.createSeat(t, "eta");
        Map<String, Object> h2 = ev("s3", 19, 190);
        env.bind(t, revived, "start", 0, h2);
        gone(t, revived, 1, verdictOf(h2));
        Resp renewed = env.post(t, "/" + revived + "/renew", Map.of("generation", 1));
        assertThat(renewed.str("state")).isEqualTo("live");
        assertThat(renewed.body().get("gone_at")).isNull();
        assertThat(env.events(t, revived)).containsExactly("start", "gone", "revive");
    }

    // ── the data credential (RDR-253 amendment, Sam 2026-12-08, ask i256-gone-scope option 1) ──────────────────────

    /** A gone call made with the data credential as the owner of {@code caller} at {@code callerGeneration}. */
    private Resp dataGone(String t, String caller, int callerGeneration, String target, int generation,
                          Map<String, Object> verdict) {
        return env.callAs(IdentityTestEnv.DATA, t, caller, callerGeneration, "POST", "/" + target + "/gone",
            Map.of("expected_generation", generation, "holder_gone", verdict));
    }

    /** A seat held by an unleased process on {@code host}: the caller's own session, whose token the call carries. */
    private String callerSeat(String t, String name, String host, int pid) {
        String id = env.createSeat(t, name);
        env.bind(t, id, "start", 0, with(IdentityTestEnv.evOn(host, "c" + pid, pid, 900L + pid), "lease", "unleased"));
        return id;
    }

    /** A target seat held (leased) on h1, whose lease the test lets run out. */
    private Map<String, Object> target(String t, String id, int pid) {
        Map<String, Object> holder = ev("s" + pid, pid, 500L + pid);
        env.bind(t, id, "start", 0, holder);
        return holder;
    }

    @Test
    void theDataCredentialRecordsGoneForALapsedHolderOnItsOwnHostOnceTheReservationPassed() {
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "caller", "h1", 31);
        String id = env.createSeat(t, "lapsed-target");
        Map<String, Object> holder = target(t, id, 32);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp r = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).as(r.body().toString()).isEqualTo(200);
        assertThat(r.body().get("recorded")).isEqualTo(true);
        assertThat(r.str("state")).isEqualTo("lapsed");
        assertThat(r.str("gone_at")).isEqualTo(env.clock.instant().toString());
        assertThat(env.events(t, id)).containsExactly("start", "lapse", "gone");
        assertThat(dataGone(t, caller, 1, id, 1, verdictOf(holder)).body().get("recorded"))
            .as("a repeat is a no-op, as for the tenant credential").isEqualTo(false);
    }

    @Test
    void aDataGoneWithNoIdentityTokenIsRefused() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "tokenless-target");
        Map<String, Object> holder = target(t, id, 33);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp r = env.call(IdentityTestEnv.DATA, t, "POST", "/" + id + "/gone",
            Map.of("expected_generation", 1, "holder_gone", verdictOf(holder)));
        assertThat(r.status()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("identity_token_required");
        assertThat(env.show(t, id).get("gone_at")).isNull();
        // An unleased caller's tokenless writes elsewhere are accepted unattested; a gone verdict never is.
        callerSeat(t, "unleased-caller", "h1", 34);
        assertThat(env.call(IdentityTestEnv.DATA, t, "POST", "/" + id + "/gone",
            Map.of("expected_generation", 1, "holder_gone", verdictOf(holder))).error()).isEqualTo("identity_token_required");
    }

    @Test
    void aDataGoneWithATokenOfAnIdentityThatDoesNotHoldTheSeatAtThatGenerationIsRefused() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "fence-target");
        Map<String, Object> holder = target(t, id, 35);
        String caller = callerSeat(t, "fence-caller", "h1", 36);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp stale = dataGone(t, caller, 0, id, 1, verdictOf(holder));
        assertThat(stale.status()).isEqualTo(409);
        assertThat(stale.error()).as("a token minted for an earlier generation").isEqualTo("generation_superseded");
        env.bind(t, caller, "end", 1, Map.of());
        Resp ended = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(ended.status()).isEqualTo(409);
        assertThat(ended.error()).as("a token of a seat that was let go").isEqualTo("identity_not_held");
        assertThat(dataGone(t, "i987654", 1, id, 1, verdictOf(holder)).status()).as("an unknown identity").isEqualTo(404);
        assertThat(env.show(t, id).get("gone_at")).isNull();
    }

    @Test
    void aDataGoneFromAnotherHostIsRefused() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "remote-target");
        Map<String, Object> holder = target(t, id, 37);
        String elsewhere = callerSeat(t, "h2-caller", "h2", 38);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp r = dataGone(t, elsewhere, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("other_host");
        assertThat(r.str("caller_host")).isEqualTo("h2");
        assertThat(r.str("holder_host")).isEqualTo("h1");
        assertThat(env.show(t, id).get("gone_at")).isNull();
        // A verdict that names a process that is not the holder still meets the unchanged holder check.
        String local = callerSeat(t, "h1-caller", "h1", 39);
        assertThat(dataGone(t, local, 1, id, 1, with(verdictOf(holder), "pid", 4040)).error()).isEqualTo("holder_mismatch");
    }

    @Test
    void aDataGoneIsRefusedWhileTheHolderIsLiveOrStillReserved() {
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "wait-caller", "h1", 40);
        String id = env.createSeat(t, "wait-target");
        Map<String, Object> holder = target(t, id, 41);
        env.clock.advance(Duration.ofSeconds(100));
        Resp live = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(live.status()).isEqualTo(409);
        assertThat(live.error()).isEqualTo("not_lapsed");
        env.clock.advance(Duration.ofSeconds(300));
        Resp reserved = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(reserved.status()).as("lapsed at 300 s, reserved until 900 s: " + reserved.body()).isEqualTo(409);
        assertThat(reserved.error()).isEqualTo("still_reserved");
        assertThat(reserved.str("reserved_until")).isNotNull();
        assertThat(env.show(t, id).get("gone_at")).isNull();
        assertThat(env.events(t, id)).as("a refused verdict leaves no gone row (the read above wrote the lapse)")
            .doesNotContain("gone");
        env.clock.advance(Duration.ofSeconds(500));
        assertThat(dataGone(t, caller, 1, id, 1, verdictOf(holder)).status()).as("reservation passed").isEqualTo(200);
    }

    @Test
    void theTenantCredentialsGoneIsUnchangedByTheDataRules() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "tenant-path");
        Map<String, Object> holder = target(t, id, 42);
        env.clock.advance(Duration.ofSeconds(10));
        Resp r = gone(t, id, 1, verdictOf(holder));
        assertThat(r.status()).as("no token, no reservation, any host: the tenant credential records at once").isEqualTo(200);
        assertThat(r.body().get("recorded")).isEqualTo(true);
    }

    @Test
    void theReservationBoundaryIsExactlyNineHundredSeconds() {
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "edge-caller", "h1", 43);
        String id = env.createSeat(t, "edge-target");
        Map<String, Object> holder = target(t, id, 44);
        env.clock.advance(Duration.ofSeconds(899));
        Resp early = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(early.status()).as("899 s: lapsed at 300 s, reserved until 900 s: " + early.body()).isEqualTo(409);
        assertThat(early.error()).isEqualTo("still_reserved");
        env.clock.advance(Duration.ofSeconds(1));
        assertThat(dataGone(t, caller, 1, id, 1, verdictOf(holder)).status()).as("900 s").isEqualTo(200);
    }

    @Test
    void anIdentityMayRecordItselfGoneOnceLapsedPastItsReservation() {
        // Pinned, not designed for: a session whose own token names the target is on the target's host and the target
        // is lapsed, so every condition of the ruling holds. It adds no power (the caller holds the identity it marks).
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "self-target");
        Map<String, Object> holder = target(t, id, 45);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp r = dataGone(t, id, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).as(r.body().toString()).isEqualTo(200);
        assertThat(r.body().get("recorded")).isEqualTo(true);
    }

    @Test
    void aDelegatedIdentityIsAValidCallerAndAValidTarget() {
        String t = IdentityTestEnv.freshTenant();
        String parent = callerSeat(t, "dispatcher", "h1", 46);
        Resp child = env.post(t, "/delegated", Map.of("parent", parent, "bind", ev("child-s", 47, 470)));
        assertThat(child.status()).as(child.body().toString()).isEqualTo(200);
        String childId = child.str("id");
        // as the caller: a delegated child's token records a lapsed seat on its host
        String seat = env.createSeat(t, "seat-target");
        Map<String, Object> seatHolder = target(t, seat, 48);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp byChild = dataGone(t, childId, child.integer("generation"), seat, 1, verdictOf(seatHolder));
        assertThat(byChild.status()).as(byChild.body().toString()).isEqualTo(200);
        assertThat(byChild.body().get("recorded")).isEqualTo(true);
        // as the target: a lapsed delegated identity (its lease ran out with its dispatcher) is recorded by a seat's token
        String other = callerSeat(t, "other-dispatcher", "h1", 49);
        Resp child2 = env.post(t, "/delegated", Map.of("parent", other, "bind", ev("child2-s", 50, 500)));
        assertThat(child2.status()).isEqualTo(200);
        env.clock.advance(Duration.ofSeconds(1000));
        Resp asTarget = dataGone(t, other, 1, child2.str("id"), child2.integer("generation"), verdictOf(ev("child2-s", 50, 500)));
        assertThat(asTarget.status()).as(asTarget.body().toString()).isEqualTo(200);
        assertThat(asTarget.body().get("recorded")).isEqualTo(true);
    }

    /** A target seat held by an unleased process on {@code host}; its evidence is returned for the verdict. */
    private Map<String, Object> unleasedTarget(String t, String id, String host, int pid) {
        Map<String, Object> holder = with(IdentityTestEnv.evOn(host, "s" + pid, pid, 500L + pid), "lease", "unleased");
        env.bind(t, id, "start", 0, holder);
        return holder;
    }

    @Test
    void anUnleasedHolderNeverLapsesYetTheDataCredentialRecordsItGoneFromTheHoldersHost() {
        // Sam 2026-12-08, ask unleased-dead-gone option 1: no lapse and no reservation, the caller's host judged it absent.
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "unleased-caller", "h1", 51);
        String id = env.createSeat(t, "unleased-target");
        Map<String, Object> holder = unleasedTarget(t, id, "h1", 52);
        Resp r = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).as(r.body().toString()).isEqualTo(200);
        assertThat(r.body().get("recorded")).isEqualTo(true);
        assertThat(r.str("state")).isEqualTo("lapsed");
        assertThat(env.events(t, id)).as("no lapse row: it never lapsed").containsExactly("start", "gone");
        assertThat(dataGone(t, caller, 1, id, 1, verdictOf(holder)).body().get("recorded"))
            .as("a repeat is a no-op").isEqualTo(false);
    }

    @Test
    void anUnleasedHolderOnAnotherHostIsRefusedOtherHostAndANamedOtherProcessStaysAMismatch() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "unleased-remote");
        Map<String, Object> holder = unleasedTarget(t, id, "h1", 53);
        String elsewhere = callerSeat(t, "h2-caller", "h2", 54);
        Resp r = dataGone(t, elsewhere, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("other_host");
        assertThat(env.show(t, id).get("gone_at")).isNull();
        String local = callerSeat(t, "h1-caller", "h1", 55);
        assertThat(dataGone(t, local, 1, id, 1, with(verdictOf(holder), "pid", 4041)).error()).isEqualTo("holder_mismatch");
        assertThat(env.show(t, id).get("gone_at")).isNull();
    }

    @Test
    void aSessionMayNotRecordItselfGoneWhileItRunsOnAnUnleasedHolder() {
        String t = IdentityTestEnv.freshTenant();
        String id = env.createSeat(t, "unleased-self");
        Map<String, Object> holder = unleasedTarget(t, id, "h1", 56);
        Resp r = dataGone(t, id, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("self_target");
        assertThat(env.show(t, id).get("gone_at")).isNull();
        assertThat(gone(t, id, 1, verdictOf(holder)).status()).as("the tenant credential is unchanged").isEqualTo(200);
    }

    @Test
    void aLeasedHolderThatHasNotLapsedStaysRefusedNotLapsedForTheDataCredential() {
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "leased-caller", "h1", 57);
        String id = env.createSeat(t, "leased-live");
        Map<String, Object> holder = target(t, id, 58);
        Resp r = dataGone(t, caller, 1, id, 1, verdictOf(holder));
        assertThat(r.status()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("not_lapsed");
    }

    @Test
    void anUnleasedEphemeralAndAnUnleasedDelegatedAreRecordedGoneByTheDataCredentialFromTheirHost() {
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "e-caller", "h1", 60);
        Map<String, Object> ephHolder = with(ev("eph-s", 61, 610), "lease", "unleased");
        Resp eph = env.post(t, "", Map.of("kind", "ephemeral", "display_name", "eph", "created_by", "session", "bind", ephHolder));
        assertThat(eph.status()).as(eph.body().toString()).isEqualTo(200);
        assertThat(eph.str("kind")).isEqualTo("ephemeral");
        assertThat(eph.str("lease")).isEqualTo("unleased");
        Resp ephGone = dataGone(t, caller, 1, eph.str("id"), eph.integer("generation"), verdictOf(ephHolder));
        assertThat(ephGone.status()).as(ephGone.body().toString()).isEqualTo(200);
        assertThat(ephGone.body().get("recorded")).isEqualTo(true);
        assertThat(env.events(t, eph.str("id"))).containsExactly("start", "gone");

        Map<String, Object> delHolder = with(ev("del-s", 62, 620), "lease", "unleased");
        Resp del = env.post(t, "/delegated", Map.of("parent", caller, "bind", delHolder));
        assertThat(del.status()).as(del.body().toString()).isEqualTo(200);
        assertThat(del.str("kind")).isEqualTo("delegated");
        assertThat(del.str("lease")).isEqualTo("unleased");
        Resp delGone = dataGone(t, caller, 1, del.str("id"), del.integer("generation"), verdictOf(delHolder));
        assertThat(delGone.status()).as(delGone.body().toString()).isEqualTo(200);
        assertThat(delGone.body().get("recorded")).isEqualTo(true);
        // the same refusals as for a seat: another host's caller is refused (other_host), and so is the target as its own caller (self_target)
        String elsewhere = callerSeat(t, "e-h2", "h2", 63);
        Map<String, Object> remote = with(ev("eph2-s", 64, 640), "lease", "unleased");
        Resp eph2 = env.post(t, "", Map.of("kind", "ephemeral", "display_name", "eph2", "created_by", "session", "bind", remote));
        assertThat(dataGone(t, elsewhere, 1, eph2.str("id"), 1, verdictOf(remote)).error()).isEqualTo("other_host");
        Resp self = dataGone(t, eph2.str("id"), 1, eph2.str("id"), 1, verdictOf(remote));
        assertThat(self.status()).as(self.body().toString()).isEqualTo(409);
        assertThat(self.error()).as("an unleased ephemeral may not record itself gone").isEqualTo("self_target");
    }

    @Test
    void aSessionWronglyRecordedGoneRevivesOnItsNextResumeOrRenew() {
        // The client requires corroborated absence before it reports a verdict, but a wrong one changes no generation, so the
        // engine must let the live process take its seat back quietly: its next resume (same process) or renew revives it.
        String t = IdentityTestEnv.freshTenant();
        String caller = callerSeat(t, "r-caller", "h1", 65);
        String id = env.createSeat(t, "wrongly-gone");
        Map<String, Object> holder = unleasedTarget(t, id, "h1", 66);
        assertThat(dataGone(t, caller, 1, id, 1, verdictOf(holder)).status()).isEqualTo(200);
        assertThat(env.show(t, id).get("gone_at")).isNotNull();
        Resp resumed = env.bind(t, id, "resume", 1, holder);
        assertThat(resumed.status()).as(resumed.body().toString()).isEqualTo(200);
        assertThat(resumed.integer("generation")).as("no new generation").isEqualTo(1);
        assertThat(resumed.str("state")).isEqualTo("live");
        assertThat(resumed.body().get("gone_at")).isNull();

        String id2 = env.createSeat(t, "wrongly-gone-2");
        Map<String, Object> holder2 = unleasedTarget(t, id2, "h1", 67);
        assertThat(dataGone(t, caller, 1, id2, 1, verdictOf(holder2)).status()).isEqualTo(200);
        Resp renewed = env.post(t, "/" + id2 + "/renew", Map.of("generation", 1));
        assertThat(renewed.str("state")).isEqualTo("live");
        assertThat(renewed.body().get("gone_at")).isNull();
        assertThat(env.events(t, id2)).containsExactly("start", "gone", "revive");
    }
}
