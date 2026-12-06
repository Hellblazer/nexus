// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Phase 1 review (bead nexus-mm7xj.7, critic S1), the tenant import: {@code TenantImportLoad.run} fills an empty
 * tenant from a backup file and posts no notice, in either subspace (a reader reconciles when it starts; the census lists the
 * path as posting none by design). The engine here has the tuple engine on, so a notice could be posted; the same restore on
 * the plain engine would hold the assertion for any code. The memory rows come over the real routes, so the source tenant's own
 * puts post their notices (the {@code tuples} table is not exported, so none of them travels).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class MemoryNoticesImportNegativeTest {

    private ImportTestEnv env;

    @BeforeAll
    void start() throws Exception {
        env = ImportTestEnv.startWithTupleEngine();
    }

    @AfterAll
    void stop() {
        if (env != null) env.close();
    }

    private long notices(String tenant, String project) {
        return env.su(ctx -> ctx.fetchCount(DSL.table(DSL.name("nexus", "tuples")),
            DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)
                .and(DSL.field(DSL.name("subspace"), String.class).eq("notice/memory/" + project))));
    }

    private void put(String token, String project, String title) throws Exception {
        var r = env.callJson("POST", "/v1/memory/put", token,
            ImportTestEnv.MAPPER.writeValueAsString(Map.of("project", project, "title", title, "content", "c " + title)));
        assertThat(r.statusCode()).as(r.body()).isEqualTo(200);
    }

    @Test
    void aTenantImportIntoAnEmptyTenantLeavesNoNoticeInEitherSubspace() throws Exception {
        String srcToken = env.newTenant("t-notice-imp-src");
        for (int i = 0; i < 4; i++) {
            put(srcToken, "threads", "thread-" + i);
            put(srcToken, "asks", "ask-" + i);
        }
        assertThat(notices("t-notice-imp-src", "threads")).as("the engine posts notices: the source's own puts left them")
            .isEqualTo(4);
        assertThat(notices("t-notice-imp-src", "asks")).isEqualTo(4);
        var file = env.export(srcToken);

        String dstToken = env.newTenant("t-notice-imp-dst");
        assertThat(env.restore(dstToken, file).get("status").asText()).isEqualTo("committed");

        assertThat(env.count("memory", "t-notice-imp-dst")).as("the rows came over").isGreaterThanOrEqualTo(8);
        assertThat(notices("t-notice-imp-dst", "threads")).as("no notice in threads").isZero();
        assertThat(notices("t-notice-imp-dst", "asks")).as("no notice in asks").isZero();
    }
}
