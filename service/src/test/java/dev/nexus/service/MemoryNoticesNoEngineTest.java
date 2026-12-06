// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.tuples.TemplateRegistry;
import org.junit.jupiter.api.Test;

import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4): with no tuple engine the service boots with no poster, and a threads write
 * commits and posts nothing (no error, no notice).
 */
class MemoryNoticesNoEngineTest extends IdentityFenceHarness {

    @Override
    protected TemplateRegistry registry() {
        return null;
    }

    @Test
    void aThreadsPutCommitsAndPostsNothingWhenTheTupleEngineIsOff() {
        String title = unique("noengine");

        Resp put = post(null, "/v1/memory/put", Map.of("project", "threads", "title", title, "content", "c"));

        assertThat(put.status()).as(put.raw()).isEqualTo(200);
        assertThat(get(null, "/v1/memory/get?project=threads&title=" + title).status()).isEqualTo(200);
        long rows = scope.withTenant(TENANT, ctx -> ctx.fetchCount(TUPLES, TUPLES.TENANT_ID.eq(TENANT)));
        assertThat(rows).isZero();
    }
}
