// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Phase 1 review (bead nexus-mm7xj.7, critic S1), the identity stamp: a {@code /v1/memory/put} by a credential that
 * carries an identity token stamps the row with that identity after the write, and the stamp posts nothing of its own, so the
 * write leaves exactly one notice (the census lists {@code IdentityFenceReads.stampMemory} as a path that posts none by design;
 * this pins it over the real route). It needs the service, so it sits beside, not in, {@link MemoryNoticesNegativeTest}.
 */
class MemoryNoticesStampNegativeTest extends MemoryNoticeHttpHarness {

    @Test
    void aPutByAnIdentityBearingTokenStampsTheRowAndLeavesExactlyOneNotice() {
        Seat seat = bindSeat("notice-stamp", 9101);
        String title = unique("stamped");

        Resp put = post(seat.token(), "/v1/memory/put",
            Map.of("project", "threads", "title", title, "content", "c " + title));

        assertThat(put.status()).as(put.raw()).isEqualTo(200);
        String stamped = scope.withTenant(TENANT, ctx -> ctx.select(MEMORY.IDENTITY).from(MEMORY)
            .where(MEMORY.TENANT_ID.eq(TENANT)).and(MEMORY.ID.eq(put.json().get("id").asLong()))
            .fetchOne(MEMORY.IDENTITY));
        assertThat(stamped).as("the stamp path ran: the row carries the token's identity").isEqualTo(seat.id());
        assertThat(noticesOf("threads", title)).as("the write's one notice, none from the stamp").hasSize(1);
    }
}
