// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4): the notices through the real service over HTTP. A {@code POST /v1/memory/put}
 * to {@code threads} or {@code asks} leaves its notice in the writer's tenant, with a {@code ts} that cut to whole
 * seconds is what {@code /v1/memory/get} shows for the row; a read posts nothing; another project posts nothing.
 */
class MemoryNoticesRouteTest extends IdentityFenceHarness {

    private List<JsonNode> notices(String project) {
        return scope.withTenant(TENANT, ctx -> ctx.select(TUPLES.ID, TUPLES.BODY).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(TENANT)).and(TUPLES.SUBSPACE.eq("notice/memory/" + project))
            .orderBy(TUPLES.CREATED_AT, TUPLES.ID).fetch().map(r -> {
                try {
                    return MAPPER.readTree(r.get(TUPLES.BODY));
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            }));
    }

    private List<JsonNode> noticesOf(String project, String title) {
        return notices(project).stream().filter(n -> title.equals(n.get("title").asText())).toList();
    }

    private Resp put(String project, String title) {
        return post(null, "/v1/memory/put", Map.of("project", project, "title", title, "content", "c " + title));
    }

    @Test
    void aPutToThreadsLeavesAnUpsertNoticeWhoseTsCutToSecondsIsWhatGetShows() {
        String title = unique("route-put");

        Resp put = put("threads", title);

        assertThat(put.status()).as(put.raw()).isEqualTo(200);
        var found = noticesOf("threads", title);
        assertThat(found).hasSize(1);
        assertThat(found.get(0).get("op").asText()).isEqualTo("upsert");
        assertThat(found.get(0).get("project").asText()).isEqualTo("threads");
        Resp got = get(null, "/v1/memory/get?project=threads&title=" + title);
        assertThat(got.status()).as(got.raw()).isEqualTo(200);
        String ts = found.get(0).get("ts").asText();
        assertThat(ts.substring(0, 19) + "Z").as("cut to whole seconds, the fraction dropped").isEqualTo(got.text("timestamp"));
    }

    @Test
    void aPutToAsksLeavesANoticeInTheAsksSubspace() {
        String title = unique("route-ask");

        assertThat(put("asks", title).status()).isEqualTo(200);

        assertThat(noticesOf("asks", title)).hasSize(1);
        assertThat(noticesOf("threads", title)).isEmpty();
    }

    @Test
    void aGetPostsNoNoticeEvenThoughItTracksAccess() {
        String title = unique("route-get");
        assertThat(put("threads", title).status()).isEqualTo(200);
        int before = notices("threads").size();

        assertThat(get(null, "/v1/memory/get?project=threads&title=" + title).status()).isEqualTo(200);
        assertThat(get(null, "/v1/memory/list?project=threads").status()).isEqualTo(200);

        assertThat(notices("threads")).hasSize(before);
    }

    @Test
    void aPutToAnotherProjectLeavesNoNotice() {
        String title = unique("route-other");
        int threads = notices("threads").size();
        int asks = notices("asks").size();

        assertThat(put("rdr-264", title).status()).isEqualTo(200);

        assertThat(notices("threads")).hasSize(threads);
        assertThat(notices("asks")).hasSize(asks);
    }

    @Test
    void theNoticeIsInTheWritersTenantOnly() {
        String title = unique("route-tenant");
        assertThat(put("threads", title).status()).isEqualTo(200);

        long other = scope.withTenant(OTHER_TENANT, ctx -> ctx.fetchCount(TUPLES,
            TUPLES.TENANT_ID.eq(OTHER_TENANT).and(TUPLES.SUBSPACE.eq("notice/memory/threads"))));

        assertThat(other).isZero();
    }
}
