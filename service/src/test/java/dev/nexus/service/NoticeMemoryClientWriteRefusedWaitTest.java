// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static dev.nexus.service.jooq.nexus.Tables.TUPLE_DELIVERIES;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Phase 1 review (bead nexus-mm7xj.7, CR-S1): a client {@code /wait} with {@code announce} stamps the rows it
 * returns ({@code announced_at} and {@code announce_count} on the row, or a {@code tuple_deliveries} row for a
 * per-subscriber announce), which is a write to the template. The notice template is the engine's alone, so such a
 * {@code /wait} is refused 403 {@code reserved_template} before it reaches the repository, and nothing is stamped. A
 * {@code /wait} without {@code announce} on the same subspace is a read and is unchanged, as is an announce on another
 * template.
 */
class NoticeMemoryClientWriteRefusedWaitTest extends MemoryNoticeHttpHarness {

    private static final String THREADS = "notice/memory/threads";

    private static Map<String, Object> spec(String subspace, Map<String, Object> announce) {
        Map<String, Object> spec = new java.util.LinkedHashMap<>();
        spec.put("subspace", subspace);
        spec.put("keys_pattern", Map.of());
        spec.put("n", 10);
        if (announce != null) {
            spec.put("announce", announce);
        }
        return spec;
    }

    private static Map<String, Object> wait(String subspace, Map<String, Object> announce) {
        return Map.of("subspaces", List.of(spec(subspace, announce)), "timeout_s", 0);
    }

    /** announced_at and announce_count of every row of the subspace, and the tuple_deliveries rows of the tenant. */
    private record Stamps(long stamped, long counted, long deliveries) {
    }

    private Stamps stamps(String subspace) {
        return scope.withTenant(TENANT, ctx -> new Stamps(
            ctx.fetchCount(TUPLES, TUPLES.TENANT_ID.eq(TENANT).and(TUPLES.SUBSPACE.eq(subspace))
                .and(TUPLES.ANNOUNCED_AT.isNotNull())),
            ctx.fetchCount(TUPLES, TUPLES.TENANT_ID.eq(TENANT).and(TUPLES.SUBSPACE.eq(subspace))
                .and(TUPLES.ANNOUNCE_COUNT.gt(0))),
            ctx.fetchCount(TUPLE_DELIVERIES, TUPLE_DELIVERIES.TENANT_ID.eq(TENANT))));
    }

    private void assertRefused(Resp r) {
        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.text("code")).as("the refusal's code: " + r.raw()).isEqualTo("reserved_template");
        assertThat(r.raw()).as("the refusal names the template").contains("notice/memory/<project>");
    }

    @Test
    void aRowLevelAnnounceOnTheNoticeSubspaceIsRefusedAndStampsNothing() {
        put("threads", unique("announce-row"));
        Stamps before = stamps(THREADS);

        Resp r = post(null, "/v1/tuples/wait", wait(THREADS, Map.of("interval_s", 1, "max", 5)));

        assertRefused(r);
        assertThat(stamps(THREADS)).as("no row was stamped").isEqualTo(before);
        assertThat(before.stamped()).as("and none was stamped before either").isZero();
    }

    @Test
    void aPerSubscriberAnnounceOnTheNoticeSubspaceIsRefusedAndWritesNoDelivery() {
        put("threads", unique("announce-sub"));
        Stamps before = stamps(THREADS);

        Resp r = post(null, "/v1/tuples/wait",
            wait(THREADS, Map.of("interval_s", 1, "max", 5, "subscriber", "panel")));

        assertRefused(r);
        assertThat(stamps(THREADS)).as("no tuple_deliveries row, no row stamp").isEqualTo(before);
        assertThat(before.deliveries()).isZero();
    }

    @Test
    void anAnnounceOnTheNoticeSubspaceInALaterSpecIsRefusedWhateverTheSpecBeforeItIs() {
        String to = unique("announce-multi");
        Resp sent = post(null, "/v1/tuples/out", Map.of("subspace", "mailbox/" + to, "keys", Map.of("to", to),
            "dims", Map.of("from", "someone"), "body", "hello", "nonce", unique("n")));
        assertThat(sent.status()).as(sent.raw()).isEqualTo(200);
        put("threads", unique("announce-multi"));
        String mailbox = "mailbox/" + to;
        Stamps threadsBefore = stamps(THREADS);
        Stamps mailboxBefore = stamps(mailbox);
        assertThat(threadsBefore.stamped()).isZero();
        assertThat(mailboxBefore.stamped()).isZero();

        for (Map<String, Object> announce : List.of(Map.<String, Object>of("interval_s", 1, "max", 5),
                Map.<String, Object>of("interval_s", 1, "max", 5, "subscriber", "panel"))) {
            Resp r = post(null, "/v1/tuples/wait",
                Map.of("subspaces", List.of(spec(mailbox, null), spec(THREADS, announce)), "timeout_s", 0));

            assertRefused(r);
            assertThat(stamps(THREADS)).as("no row or delivery on the notice subspace, announce " + announce)
                .isEqualTo(threadsBefore);
            assertThat(stamps(mailbox)).as("none on the benign spec's subspace either, announce " + announce)
                .isEqualTo(mailboxBefore);
        }
    }

    @Test
    void aWaitWithoutAnnounceOnTheNoticeSubspaceStillReads() {
        String title = unique("announce-read");
        put("threads", title);

        Resp r = post(null, "/v1/tuples/wait", wait(THREADS, null));

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.json().get("results").get(0).get("tuples").size()).as(r.raw()).isGreaterThan(0);
    }

    @Test
    void anAnnounceOnAnotherTemplateIsUnchanged() {
        String to = unique("announce-mailbox");
        Resp sent = post(null, "/v1/tuples/out", Map.of("subspace", "mailbox/" + to, "keys", Map.of("to", to),
            "dims", Map.of("from", "someone"), "body", "hello", "nonce", unique("n")));
        assertThat(sent.status()).as(sent.raw()).isEqualTo(200);

        Resp r = post(null, "/v1/tuples/wait", wait("mailbox/" + to, Map.of("interval_s", 1, "max", 5)));

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(r.json().get("results").get(0).get("tuples").size()).as(r.raw()).isEqualTo(1);
    }

    @Test
    void aBoardReadCredentialsAnnounceIsStillRefusedByItsOwnGuard() {
        Resp issued = call(BOOT, null, null, "POST", "/v1/service-tokens/issue",
            Map.of("tenant", TENANT, "label", unique("panel"), "scope", "board-read"));
        assertThat(issued.status()).as(issued.raw()).isEqualTo(200);
        put("threads", unique("announce-br"));
        Stamps before = stamps(THREADS);

        Resp r = call(issued.text("token"), null, null, "POST", "/v1/tuples/wait",
            wait(THREADS, Map.of("interval_s", 1, "max", 5)));

        assertThat(r.status()).as(r.raw()).isEqualTo(403);
        assertThat(r.raw()).contains("'board-read'");
        assertThat(stamps(THREADS)).isEqualTo(before);
    }
}
