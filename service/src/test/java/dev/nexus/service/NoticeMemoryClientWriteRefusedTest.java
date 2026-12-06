// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.db.TokenStore;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 3 (bead nexus-mm7xj.3): the notice template {@code notice/memory/<project>} is the engine's alone.
 * Over a real HTTP round trip through the real {@code AuthFilter} and handlers on a real PostgreSQL, a client
 * {@code out} (plain or {@code mode=replace}) and a client {@code ack} reply whose subspace resolves to that
 * template are answered 403 with code {@code reserved_template}, whatever the credential, and the answer names the
 * template. A refused ack consumes nothing and leaves its claim in place. Other templates are unaffected. The
 * remaining routes cannot reach the subspace: the template declares {@code take.enabled: false}, so {@code in} and
 * {@code inp} are refused, and {@code nack}, {@code renew} and {@code release} take a claim id that only a take can
 * mint.
 */
class NoticeMemoryClientWriteRefusedTest extends IdentityFenceHarness {

    private static final String BOARD_CI_TOKEN = "notice-guard-board-ci-token";
    private static final String TEMPLATE = "notice/memory/<project>";

    @BeforeAll
    void seedBoardCiToken() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), BOARD_CI_TOKEN, TENANT,
                "board-ci", TokenStore.SCOPE_BOARD_CI, null, null);
        }
    }

    private static Map<String, Object> noticeOut(String project) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", "notice/memory/" + project);
        m.put("keys", Map.of("project", project));
        m.put("dims", Map.of("op", "upsert"));
        m.put("body", "{\"project\":\"" + project + "\",\"title\":\"forged\",\"op\":\"upsert\",\"ts\":null}");
        m.put("nonce", UUID.randomUUID().toString());
        return m;
    }

    private JsonNode rows(String subspace) {
        Resp r = post(null, "/v1/tuples/rdp", Map.of("subspace", subspace, "keys_pattern", Map.of(), "n", 50));
        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        return r.json().get("tuples");
    }

    private void assertRefused(Resp r) {
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.text("code")).as("the refusal's code: " + r.raw()).isEqualTo("reserved_template");
        assertThat(r.raw()).as("the refusal names the template").contains(TEMPLATE);
    }

    /** A mailbox row sent and claimed, so an ack has a live claim to carry its reply. */
    private String claimedWork(String inbox) {
        Resp sent = post(null, "/v1/tuples/out", Map.of("subspace", "mailbox/" + inbox, "keys", Map.of("to", inbox),
            "dims", Map.of("from", "someone"), "body", "work", "nonce", UUID.randomUUID().toString()));
        assertThat(sent.status()).as(sent.raw()).isEqualTo(200);
        Resp claim = post(null, "/v1/tuples/inp", Map.of("subspace", "mailbox/" + inbox, "keys_pattern",
            Map.of("to", inbox), "claimant", "w", "lease_s", 60));
        assertThat(claim.status()).as(claim.raw()).isEqualTo(200);
        return claim.text("claim_id");
    }

    private static Map<String, Object> ackWithReply(String claimId, String replySubspace, Map<String, String> keys,
                                                    Map<String, String> dims) {
        return Map.of("claim_id", claimId, "claimant", "w", "reply", Map.of(
            "subspace", replySubspace, "keys", keys, "dims", dims, "body", "{}"));
    }

    @Test
    void aTenantOutToTheThreadsNoticeSubspaceIsRefused() {
        Resp r = post(null, "/v1/tuples/out", noticeOut("threads"));

        assertRefused(r);
        assertThat(rows("notice/memory/threads")).as("nothing was written").isEmpty();
    }

    @Test
    void aTenantOutToTheAsksNoticeSubspaceIsRefused() {
        Resp r = post(null, "/v1/tuples/out", noticeOut("asks"));

        assertRefused(r);
        assertThat(rows("notice/memory/asks")).as("nothing was written").isEmpty();
    }

    @Test
    void aReplaceModeOutIsRefusedToo() {
        Map<String, Object> body = noticeOut("threads");
        body.put("mode", "replace");

        assertRefused(post(null, "/v1/tuples/out", body));
        assertThat(rows("notice/memory/threads")).isEmpty();
    }

    @Test
    void aThirdProjectValueResolvesToTheTemplateAndIsRefusedAsReservedNotAsASchemaError() {
        // The guard matches the resolved template, never the subspace's spelling or the key's value.
        assertRefused(post(null, "/v1/tuples/out", noticeOut("other")));
    }

    @Test
    void aTenantAckReplyToTheThreadsNoticeSubspaceIsRefusedAndConsumesNothing() {
        String inbox = "noticeack" + UUID.randomUUID().toString().substring(0, 8);
        String claimId = claimedWork(inbox);

        Resp r = post(null, "/v1/tuples/ack", ackWithReply(claimId, "notice/memory/threads",
            Map.of("project", "threads"), Map.of("op", "upsert")));

        assertRefused(r);
        assertThat(rows("notice/memory/threads")).as("no reply was written").isEmpty();
        Resp renew = post(null, "/v1/tuples/renew", Map.of("claim_id", claimId, "claimant", "w", "lease_s", 60));
        assertThat(renew.status()).as("the claim is still live: " + renew.raw()).isEqualTo(200);
        Resp plain = post(null, "/v1/tuples/ack", Map.of("claim_id", claimId, "claimant", "w"));
        assertThat(plain.status()).as("an ack with no reply still consumes it: " + plain.raw()).isEqualTo(200);
    }

    @Test
    void aBoardCiScopedTokenGetsTheSameCodeNotTheScopeRefusal() {
        // "Whatever the token": the reserved-template refusal comes before the board-ci scope refusal, which has no code.
        Resp r = call(BOARD_CI_TOKEN, null, null, "POST", "/v1/tuples/out", noticeOut("threads"));

        assertRefused(r);
    }

    @Test
    void anOutToTheBoardThreadsTopicIsUnchanged() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", "board/threads");
        m.put("keys", Map.of("topic", "threads"));
        m.put("dims", Map.of("from", "peer", "kind", "note"));
        m.put("body", "hello");
        m.put("nonce", UUID.randomUUID().toString());

        Resp r = post(null, "/v1/tuples/out", m);

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("id")).isNotBlank();
    }

    @Test
    void anAckReplyToTheBoardThreadsTopicIsUnchanged() {
        String inbox = "noticeack" + UUID.randomUUID().toString().substring(0, 8);
        String claimId = claimedWork(inbox);

        Resp r = post(null, "/v1/tuples/ack", ackWithReply(claimId, "board/threads", Map.of("topic", "threads"),
            Map.of("from", "peer", "kind", "note")));

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.text("reply_id")).isNotBlank();
    }

    @Test
    void aClaimOnTheNoticeSubspaceIsRefusedBecauseTheTemplateIsNotTakeable() {
        for (String op : new String[] {"in", "inp"}) {
            Resp r = post(null, "/v1/tuples/" + op, Map.of("subspace", "notice/memory/threads", "keys_pattern",
                Map.of(), "claimant", "w", "lease_s", 60));

            assertThat(r.status()).as(op + ": " + r.raw()).isEqualTo(422);
            assertThat(r.error()).as(op).isEqualTo("TakeDisabled");
        }
    }
}
