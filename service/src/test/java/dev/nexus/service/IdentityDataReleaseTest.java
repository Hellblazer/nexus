// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.LinkedHashMap;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.IDENTITY_TOKENS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-268 Step 8 (nexus-c6t9v.2.16, Sam's ruling on board ask rdr268-held-thread, 2026-12-18: "add the engine release
 * route"): a data credential may send {@code release} for an EPHEMERAL identity, so a Codex MCP process that lets a thread
 * go for the cap frees the identity its own pid still holds, and another process serving the thread takes it up at once.
 * The fence: the request carries the identity's own live token at its current generation (the identity-token fence,
 * {@code IdentityFence.requireCaller}), that token names the target identity, and the request's process evidence
 * (host, pid, {@code started_at}) names the process that holds it. A seat is not released this way, and the tenant
 * credential's release is unchanged (IdentityBindEventsTest).
 */
class IdentityDataReleaseTest extends IdentityFenceHarness {

    private Resp dataRelease(String token, Seat s, Map<String, Object> evidence) {
        Map<String, Object> body = new LinkedHashMap<>(evidence);
        body.put("event", "release");
        body.put("expected_generation", s.generation());
        return call(DATA_TOKEN, token, null, "POST", "/v1/identity/" + s.id() + "/bind", body);
    }

    private Resp dataRelease(Seat s) {
        return dataRelease(s.token(), s, s.evidence());
    }

    private Map<String, Object> shown(Seat s) {
        Resp r = get(null, "/v1/identity/" + s.id());
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("state", r.text("state"));
        m.put("generation", r.json().get("generation").asInt());
        m.put("holder", r.json().get("holder") == null || r.json().get("holder").isNull() ? null : "held");
        return m;
    }

    @Test
    void theDataCredentialReleasesTheEphemeralItsOwnTokenNamesAndHeldByThatProcess() {
        Seat e = bindEphemeral(301);
        Resp r = dataRelease(e);
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("state")).isEqualTo("unheld");
        assertThat(r.json().get("generation").asInt()).as("a release keeps the generation").isEqualTo(e.generation());
        assertThat(r.json().get("holder").isNull()).isTrue();
        assertThat(r.text("identity_token")).as("a release leaves the caller holding nothing, so no token").isNull();
        assertThat(shown(e)).containsEntry("state", "unheld").containsEntry("holder", null);
        assertThat(dataRelease(e).error()).as("the token fences nothing now: the identity is not held")
            .isEqualTo("identity_not_held");
    }

    @Test
    void aDataReleaseFromAnotherHostIsRefused() {
        Seat e = bindEphemeral(302);
        Map<String, Object> elsewhere = new LinkedHashMap<>(e.evidence());
        elsewhere.put("host", "h2");
        Resp r = dataRelease(e.token(), e, elsewhere);
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("other_host");
        assertThat(shown(e)).containsEntry("state", "live").containsEntry("holder", "held");
    }

    @Test
    void aDataReleaseWithASupersededTokenIsRefusedAndTheNewHoldersIdentityStaysHeld() {
        Seat first = bindEphemeral(303);
        Seat second = resumeInNewProcess(first, 304, true);
        Resp r = dataRelease(first.token(), first, first.evidence());
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(r.error()).isEqualTo("generation_superseded");
        assertThat(shown(second)).containsEntry("state", "live").containsEntry("generation", second.generation());
    }

    @Test
    void aDataReleaseWithAnExpiredOrUnknownTokenCountsAsNoTokenAndIsRefused() {
        Seat e = bindEphemeral(305);
        scope.withTenant(TENANT, ctx -> ctx.update(IDENTITY_TOKENS)
            .set(IDENTITY_TOKENS.EXPIRES_AT, OffsetDateTime.now(ZoneOffset.UTC).minusMinutes(1))
            .where(IDENTITY_TOKENS.IDENTITY_ID.eq(e.id())).execute());
        // A bind route treats an expired or unknown identity token as none (AuthFilter), so the fence answers as for none.
        Resp expired = dataRelease(e);
        assertThat(expired.status()).as(expired.raw()).isEqualTo(403);
        assertThat(expired.error()).isEqualTo("identity_token_required");
        Resp unknown = dataRelease("not-a-token", e, e.evidence());
        assertThat(unknown.status()).as(unknown.raw()).isEqualTo(403);
        assertThat(unknown.error()).isEqualTo("identity_token_required");
        assertThat(shown(e)).containsEntry("state", "live");
    }

    @Test
    void aDataReleaseWithNoTokenOrAnotherIdentitysTokenIsRefused() {
        Seat e = bindEphemeral(306);
        Seat other = bindEphemeral(307);
        Resp none = dataRelease(null, e, e.evidence());
        assertThat(none.status()).as(none.raw()).isEqualTo(403);
        assertThat(none.error()).isEqualTo("identity_token_required");
        Resp theirs = dataRelease(other.token(), e, e.evidence());
        assertThat(theirs.status()).as(theirs.raw()).isEqualTo(403);
        assertThat(theirs.error()).isEqualTo("not_owner");
        assertThat(shown(e)).containsEntry("state", "live").containsEntry("holder", "held");
        assertThat(shown(other)).containsEntry("state", "live");
    }

    @Test
    void aDataReleaseOfASeatIsRefusedWhateverTheToken() {
        Seat s = bindSeat("data-release-seat", 308);
        Resp r = dataRelease(s);
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.error()).isEqualTo("forbidden");
        assertThat(shown(s)).as("the seat stays held").containsEntry("state", "live").containsEntry("holder", "held");
        // The tenant credential's own release of the same seat is unchanged.
        Resp tenant = post(null, "/v1/identity/" + s.id() + "/bind", releaseBody(s));
        assertThat(tenant.status()).as(tenant.raw()).isEqualTo(200);
        assertThat(tenant.text("state")).isEqualTo("unheld");
    }

    @Test
    void aDataReleaseNamingAProcessThatIsNotTheHolderIsRefused() {
        Seat e = bindEphemeral(309);
        Map<String, Object> otherPid = new LinkedHashMap<>(e.evidence());
        otherPid.put("pid", 4309);
        Resp pid = dataRelease(e.token(), e, otherPid);
        assertThat(pid.status()).as(pid.raw()).isEqualTo(409);
        assertThat(pid.error()).isEqualTo("held");
        Map<String, Object> otherStart = new LinkedHashMap<>(e.evidence());
        otherStart.put("started_at", 99L);
        Resp started = dataRelease(e.token(), e, otherStart);
        assertThat(started.status()).as(started.raw()).isEqualTo(409);
        assertThat(started.error()).isEqualTo("held");
        Resp nobody = dataRelease(e.token(), e, Map.of());
        assertThat(nobody.status()).as("a release that names no process proves nothing: " + nobody.raw()).isEqualTo(400);
        assertThat(nobody.error()).isEqualTo("missing_evidence");
        assertThat(shown(e)).containsEntry("state", "live").containsEntry("holder", "held");
    }

    private Resp dataEvent(String event, Seat s, String token) {
        Map<String, Object> body = new LinkedHashMap<>(s.evidence());
        body.put("event", event);
        body.put("expected_generation", s.generation());
        return call(DATA_TOKEN, token, null, "POST", "/v1/identity/" + s.id() + "/bind", body);
    }

    private Resp dataRenew(Seat s) {
        return call(DATA_TOKEN, null, null, "POST", "/v1/identity/" + s.id() + "/renew", Map.of("generation", s.generation()));
    }

    @Test
    void theOldHoldersRenewRefreshAndEndAreRefusedWhileTheIdentityIsFreeAndAfterAnotherProcessTakesItUp() {
        Seat old = bindEphemeral(330);
        assertThat(dataRelease(old).status()).isEqualTo(200);

        // The identity is free: the process that released it holds nothing, whatever token and generation it still has.
        Resp freeRenew = dataRenew(old);
        assertThat(freeRenew.status()).as(freeRenew.raw()).isEqualTo(409);
        assertThat(freeRenew.error()).isEqualTo("not_held");
        Resp freeRefresh = dataEvent("refresh", old, old.token());
        assertThat(freeRefresh.status()).as(freeRefresh.raw()).isEqualTo(409);
        assertThat(freeRefresh.error()).isEqualTo("identity_not_held");
        Resp freeEnd = dataEvent("end", old, old.token());
        assertThat(freeEnd.status()).as(freeEnd.raw()).isEqualTo(409);
        assertThat(freeEnd.error()).isEqualTo("not_held");
        assertThat(shown(old)).containsEntry("state", "unheld").containsEntry("holder", null);

        // Another process resumes at once: the old holder is superseded on every route it still has.
        String sid = "sess-" + java.util.UUID.randomUUID();
        Map<String, Object> ev = evidence(sid, 331, null);
        Map<String, Object> body = new LinkedHashMap<>(ev);
        body.put("event", "resume");
        body.put("expected_generation", old.generation());
        Resp resumed = post(null, "/v1/identity/" + old.id() + "/bind", body);
        assertThat(resumed.status()).as(resumed.raw()).isEqualTo(200);
        Resp renew = dataRenew(old);
        assertThat(renew.status()).as(renew.raw()).isEqualTo(409);
        assertThat(renew.error()).isEqualTo("generation_superseded");
        Resp refresh = dataEvent("refresh", old, old.token());
        assertThat(refresh.status()).as(refresh.raw()).isEqualTo(409);
        assertThat(refresh.error()).isEqualTo("generation_superseded");
        Resp end = dataEvent("end", old, old.token());
        assertThat(end.status()).as(end.raw()).isEqualTo(409);
        assertThat(end.error()).isEqualTo("generation_superseded");
        Resp release = dataRelease(old);
        assertThat(release.status()).as(release.raw()).isEqualTo(409);
        assertThat(shown(old)).containsEntry("state", "live").containsEntry("holder", "held")
            .containsEntry("generation", old.generation() + 1);
    }

    @Test
    void aDataReleaseWithAVerdictInPlaceOfTheHolderIsStillRefused() {
        Seat e = bindEphemeral(310);
        Map<String, Object> stranger = new LinkedHashMap<>(e.evidence());
        stranger.put("pid", 4310);
        stranger.put("holder_gone", Map.of("host", "h1", "pid", 310, "started_at", e.evidence().get("started_at"),
            "proc_start", e.evidence().get("proc_start")));
        Resp r = dataRelease(e.token(), e, stranger);
        assertThat(r.status()).as(r.raw()).isEqualTo(409);
        assertThat(shown(e)).containsEntry("state", "live").containsEntry("holder", "held");
    }

    @Test
    void afterAReleaseTheSameIdentityResumesFromAnotherProcessAtOnceWithItsAddressAndQueuedMail() {
        Seat e = bindEphemeral(311);
        assertThat(mailTo(e.id(), "m-before", null).status()).isEqualTo(200);
        assertThat(dataRelease(e).status()).isEqualTo(200);
        assertThat(mailTo(e.id(), "m-between", null).status()).as("a send to a released ephemeral still lands").isEqualTo(200);

        // A new process resumes with no verdict: the identity is unheld, so nobody is to be proven gone.
        String sid = e.sessionId();
        Map<String, Object> ev = evidence(sid, 312, null);
        Map<String, Object> body = new LinkedHashMap<>(ev);
        body.put("event", "resume");
        body.put("expected_generation", e.generation());
        Resp resumed = post(null, "/v1/identity/" + e.id() + "/bind", body);
        assertThat(resumed.status()).as(resumed.raw()).isEqualTo(200);
        assertThat(resumed.text("id")).as("the same identity, so the same address").isEqualTo(e.id());
        assertThat(resumed.text("state")).isEqualTo("live");
        assertThat(resumed.json().get("generation").asInt()).isEqualTo(e.generation() + 1);
        String token = resumed.text("identity_token");
        assertThat(token).isNotBlank();

        // Both messages wait for the new holder: the one sent while it was held, and the one sent while it was free.
        Resp first = claim("inp", e.id(), "new-process-1", token);
        Resp second = claim("inp", e.id(), "new-process-2", token);
        assertThat(first.status()).as(first.raw()).isEqualTo(200);
        assertThat(second.status()).as(second.raw()).isEqualTo(200);
        assertThat(first.raw() + second.raw()).contains("m-before").contains("m-between");
        assertThat(dataRelease(e.token(), e, e.evidence()).error()).as("the old process's token is superseded now")
            .isEqualTo("generation_superseded");
    }

    // ── the tenant credential (local mode's client; Sam's ruling 2026-12-18, coordinator: "cover local mode too") ──────────

    private Resp tenantRelease(Seat s, Map<String, Object> evidence) {
        Map<String, Object> body = new LinkedHashMap<>(evidence);
        body.put("event", "release");
        body.put("expected_generation", s.generation());
        return post(null, "/v1/identity/" + s.id() + "/bind", body);
    }

    @Test
    void theTenantCredentialReleasesAnEphemeralNamingTheHoldersOwnProcessAndTheSameIdentityResumesAtOnce() {
        Seat e = bindEphemeral(321);
        assertThat(mailTo(e.id(), "m-tenant", null).status()).isEqualTo(200);
        Resp r = tenantRelease(e, e.evidence());
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("state")).isEqualTo("unheld");
        assertThat(r.json().get("generation").asInt()).isEqualTo(e.generation());
        Map<String, Object> body = new LinkedHashMap<>(evidence(e.sessionId(), 322, null));
        body.put("event", "resume");
        body.put("expected_generation", e.generation());
        Resp resumed = post(null, "/v1/identity/" + e.id() + "/bind", body);
        assertThat(resumed.status()).as(resumed.raw()).isEqualTo(200);
        assertThat(resumed.text("id")).isEqualTo(e.id());
        assertThat(resumed.json().get("generation").asInt()).isEqualTo(e.generation() + 1);
        Resp mail = claim("inp", e.id(), "new-process", resumed.text("identity_token"));
        assertThat(mail.status()).as(mail.raw()).isEqualTo(200);
        assertThat(mail.raw()).contains("m-tenant");
    }

    @Test
    void aTenantReleaseOfAnEphemeralNamingAnotherProcessOrAnotherHostOrNoneIsRefused() {
        Seat e = bindEphemeral(323);
        Map<String, Object> otherPid = new LinkedHashMap<>(e.evidence());
        otherPid.put("pid", 4323);
        Resp pid = tenantRelease(e, otherPid);
        assertThat(pid.status()).as(pid.raw()).isEqualTo(409);
        assertThat(pid.error()).isEqualTo("held");
        Map<String, Object> otherStart = new LinkedHashMap<>(e.evidence());
        otherStart.put("started_at", 99L);
        assertThat(tenantRelease(e, otherStart).error()).isEqualTo("held");
        Map<String, Object> otherHost = new LinkedHashMap<>(e.evidence());
        otherHost.put("host", "h2");
        Resp host = tenantRelease(e, otherHost);
        assertThat(host.status()).as(host.raw()).isEqualTo(403);
        assertThat(host.error()).isEqualTo("other_host");
        assertThat(tenantRelease(e, Map.of()).status()).as("no process named").isEqualTo(400);
        Map<String, Object> stranger = new LinkedHashMap<>(otherPid);
        stranger.put("holder_gone", Map.of("host", "h1", "pid", 323, "started_at", e.evidence().get("started_at"),
            "proc_start", e.evidence().get("proc_start")));
        assertThat(tenantRelease(e, stranger).status()).as("an ephemeral is released by its holder, not on a verdict").isEqualTo(409);
        assertThat(shown(e)).containsEntry("state", "live").containsEntry("holder", "held");
    }

    @Test
    void aTenantReleaseOfADelegatedIdentityIsStillNotASeat() {
        Seat parent = bindSeat("tenant-release-parent", 324);
        Resp child = post(null, "/v1/identity/delegated", Map.of("parent", parent.id(), "bind", evidence("kid-324", 325, null)));
        assertThat(child.status()).as(child.raw()).isEqualTo(200);
        Map<String, Object> body = new LinkedHashMap<>(evidence("kid-324", 325, null));
        body.put("event", "release");
        body.put("expected_generation", child.json().get("generation").asInt());
        Resp r = post(null, "/v1/identity/" + child.text("id") + "/bind", body);
        assertThat(r.status()).as(r.raw()).isEqualTo(400);
        assertThat(r.error()).isEqualTo("not_a_seat");
    }

    @Test
    void aTenantSeatReleaseIsUnchanged() {
        Seat s = bindSeat("tenant-seat-release", 326);
        Map<String, Object> stranger = new LinkedHashMap<>(s.evidence());
        stranger.put("pid", 4326);
        assertThat(tenantRelease(s, stranger).error()).as("a stranger without a verdict is refused").isEqualTo("held");
        Resp own = tenantRelease(s, s.evidence());
        assertThat(own.status()).as(own.raw()).isEqualTo(200);
        assertThat(own.text("state")).isEqualTo("unheld");
        Seat t = bindSeat("tenant-seat-release-2", 327);
        Resp noProcess = tenantRelease(t, Map.of());
        assertThat(noProcess.status()).as("a seat release that names no process is still the holder-must-be-proven 409: " + noProcess.raw())
            .isEqualTo(409);
    }

    private static Map<String, Object> releaseBody(Seat s) {
        Map<String, Object> body = new LinkedHashMap<>(s.evidence());
        body.put("event", "release");
        body.put("expected_generation", s.generation());
        return body;
    }
}
