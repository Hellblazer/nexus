// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;

/**
 * RDR-264 Step 4: the real service over HTTP, with the helpers a notice test needs: a memory write by route, the notices
 * of a project in the credential's tenant, and the stored timestamp of a row. A test uses unique titles, so it reads only
 * its own notices.
 */
abstract class MemoryNoticeHttpHarness extends IdentityFenceHarness {

    static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'").withZone(ZoneOffset.UTC);

    /** One notice: its tuple id, op, title (null on a reconcile), ts, and the instant it was stamped. */
    record Notice(String id, String op, String title, String ts, OffsetDateTime createdAt) {
    }

    protected List<Notice> notices(String project) {
        return scope.withTenant(TENANT, ctx -> ctx.select(TUPLES.ID, TUPLES.BODY, TUPLES.CREATED_AT).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(TENANT)).and(TUPLES.SUBSPACE.eq("notice/memory/" + project))
            .orderBy(TUPLES.CREATED_AT, TUPLES.ID).fetch().map(r -> {
                try {
                    JsonNode b = MAPPER.readTree(r.get(TUPLES.BODY));
                    return new Notice(HexFormat.of().formatHex(r.get(TUPLES.ID)), b.get("op").asText(),
                        b.get("title").isNull() ? null : b.get("title").asText(),
                        b.get("ts").isNull() ? null : b.get("ts").asText(), r.get(TUPLES.CREATED_AT));
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            }));
    }

    protected List<Notice> noticesOf(String project, String title) {
        return notices(project).stream().filter(n -> title.equals(n.title())).toList();
    }

    protected String rowTs(String project, String title) {
        OffsetDateTime t = scope.withTenant(TENANT, ctx -> ctx.select(MEMORY.TIMESTAMP).from(MEMORY)
            .where(MEMORY.TENANT_ID.eq(TENANT)).and(MEMORY.PROJECT.eq(project)).and(MEMORY.TITLE.eq(title))
            .fetchOne(MEMORY.TIMESTAMP));
        return t == null ? null : TS.format(t);
    }

    /** {@code POST /v1/memory/put}; returns the row id. */
    protected long put(String project, String title) {
        return put(project, title, "content of " + title, null, null);
    }

    protected long put(String project, String title, String content, String replaces, Integer ttl) {
        Map<String, Object> body = new LinkedHashMap<>(Map.of("project", project, "title", title, "content", content));
        if (replaces != null) {
            body.put("replaces", replaces);
        }
        if (ttl != null) {
            body.put("ttl", ttl);
        }
        Resp r = post(null, "/v1/memory/put", body);
        if (r.status() != 200) {
            throw new IllegalStateException("put " + project + "/" + title + ": " + r.raw());
        }
        return r.json().get("id").asLong();
    }

    /** {@code POST /v1/memory/import} with the client's own timestamp. */
    protected Resp importRow(String project, String title, String timestamp, Integer ttl) {
        Map<String, Object> body = new LinkedHashMap<>(Map.of("project", project, "title", title,
            "content", "imported " + title, "timestamp", timestamp));
        if (ttl != null) {
            body.put("ttl", ttl);
        }
        return post(null, "/v1/memory/import", body);
    }
}
