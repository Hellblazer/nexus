// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.StorageReport;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.time.Clock;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * {@code GET /v1/admin/storage} (nexus-6np86): database sizes, the largest relations, the WAL directory and the data
 * directory's free space, so disk headroom is known without an external dashboard. What each figure is, and how a
 * deployment that cannot give one reports it, is {@link StorageReport}'s.
 *
 * <p><b>Authorization.</b> Operator only, as {@link ChunksLeavesHandler} and for the same reason, and by the same two
 * layers: {@link AuthFilter} answers 401 to a missing, malformed, revoked or expired credential and 403 to a
 * mint-scoped one, and {@link RequestContext#isOperator()} (the persistent root token, resolved server-side) is checked
 * here, so a valid tenant-bound token is a 403. Nothing in the answer is tenant data, but the figures span every tenant:
 * a partition's name embeds its tenant's hash and its size is that tenant's footprint, the database list names the
 * cluster's other databases, and the free-space figures are the shared host's. A tenant token therefore sees none of it,
 * and a refusal names no relation.
 *
 * <p><b>Body</b> ({@code *_bytes} are integers):
 * <pre>
 * { "read_at": ISO-8601 UTC, to the second,
 *   "databases": [ {"name", "size_bytes", "current"} ],               largest first; empty when unreadable
 *   "databases_reason": "...",                                         only when "databases" could not be read
 *   "relations": { "available": true, "limit": 20, "schemas": ["nexus","t1"],
 *                  "rows": [ {"schema","name","kind","table_bytes","index_bytes","total_bytes"} ] }
 *               | { "available": false, "reason": "..." },
 *   "wal":        { "available": true, "bytes", "segments" } | { "available": false, "reason": "..." },
 *   "free_space": { "available": true, "exact": true, "path", "total_bytes", "usable_bytes", "free_bytes",
 *                   "wal_volume": {"path","total_bytes","usable_bytes","free_bytes"},   wal_volume only when pg_wal is on another filesystem
 *                   "wal_volume_reason": "..." }   only when pg_wal is missing, is not a directory, cannot be searched (permission denied) or its filesystem could not be read; the figures above stand
 *               | { "available": false, "reason": "...", "path": the NX_PG_DATA_DIR value, when set } }
 * </pre>
 * A part the deployment cannot give is {@code available: false} with the reason and a 200, never an error: the WAL read
 * needs {@code pg_monitor}, and free space needs {@code NX_PG_DATA_DIR} set to a data directory the engine process can
 * see (an engine in a container needs it bind-mounted). An older engine answers 404.
 */
public final class StorageHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(StorageHandler.class);
    private static final ObjectMapper MAPPER = new ObjectMapper();

    /** The route's path; {@code NexusService} mounts the handler here, behind {@link AuthFilter}. */
    public static final String PATH = "/v1/admin/storage";

    private final StorageReport report;
    private final Clock clock;

    public StorageHandler(StorageReport report) {
        this(report, Clock.systemUTC());
    }

    StorageHandler(StorageReport report, Clock clock) {
        this.report = report;
        this.clock = clock;
    }

    @Override
    public void handle(HttpExchange ex) throws IOException {
        if (!"GET".equalsIgnoreCase(ex.getRequestMethod())) {
            HttpUtil.send(ex, 405, "{\"error\":\"method not allowed\"}");
            return;
        }
        if (!RequestContext.isOperator()) {
            log.debug("event=admin_storage_denied reason=operator_required tenant={}", RequestContext.tenant());
            HttpUtil.send(ex, 403, "{\"error\":\"operator privilege required: this read needs the root token\"}");
            return;
        }
        String tenant = RequestContext.tenant();
        if (tenant == null) {
            HttpUtil.send(ex, 500, "{\"error\":\"internal: tenant not set\"}");
            return;
        }
        StorageReport.Snapshot snapshot;
        try {
            snapshot = report.read(tenant);
        } catch (RuntimeException e) {
            if (!HttpUtil.sendTypedDbError(ex, e, log, "admin_storage", "tenant=" + tenant)) {
                log.error("event=admin_storage_error tenant={} error={}", tenant, e.getMessage(), e);
                HttpUtil.send(ex, 500, "{\"error\":\"internal server error\"}");
            }
            return;
        }
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(body(snapshot, clock)));
    }

    /** The response body for {@code snapshot}; package-visible so a test can read it without a server. */
    static Map<String, Object> body(StorageReport.Snapshot snapshot, Clock clock) {
        var body = new LinkedHashMap<String, Object>();
        body.put("read_at", clock.instant().truncatedTo(ChronoUnit.SECONDS).toString());
        var databases = new ArrayList<Map<String, Object>>();
        for (StorageReport.Database d : snapshot.databases()) {
            var row = new LinkedHashMap<String, Object>();
            row.put("name", d.name());
            row.put("size_bytes", d.sizeBytes());
            row.put("current", d.current());
            databases.add(row);
        }
        body.put("databases", databases);
        if (snapshot.databasesReason() != null) {
            body.put("databases_reason", snapshot.databasesReason());
        }
        body.put("relations", relations(snapshot.relations()));
        body.put("wal", wal(snapshot.wal()));
        body.put("free_space", freeSpace(snapshot.freeSpace()));
        return body;
    }

    private static Map<String, Object> relations(StorageReport.Relations r) {
        var out = new LinkedHashMap<String, Object>();
        out.put("available", r.available());
        if (!r.available()) {
            out.put("reason", r.reason());
            return out;
        }
        out.put("limit", StorageReport.RELATION_LIMIT);
        out.put("schemas", StorageReport.SCHEMAS);
        List<Map<String, Object>> rows = new ArrayList<>();
        for (StorageReport.Relation rel : r.rows()) {
            var row = new LinkedHashMap<String, Object>();
            row.put("schema", rel.schema());
            row.put("name", rel.name());
            row.put("kind", rel.kind().equals("m") ? "materialized_view" : "table");
            row.put("table_bytes", rel.tableBytes());
            row.put("index_bytes", rel.indexBytes());
            row.put("total_bytes", rel.totalBytes());
            rows.add(row);
        }
        out.put("rows", rows);
        return out;
    }

    private static Map<String, Object> wal(StorageReport.Wal w) {
        var out = new LinkedHashMap<String, Object>();
        out.put("available", w.available());
        if (w.available()) {
            out.put("bytes", w.bytes());
            out.put("segments", w.segments());
        } else {
            out.put("reason", w.reason());
        }
        return out;
    }

    private static Map<String, Object> freeSpace(StorageReport.FreeSpace f) {
        var out = new LinkedHashMap<String, Object>();
        out.put("available", f.available());
        if (f.available()) {
            out.put("exact", true);
            out.put("path", f.path());
            out.put("total_bytes", f.totalBytes());
            out.put("usable_bytes", f.usableBytes());
            out.put("free_bytes", f.freeBytes());
            if (f.walVolume() != null) {
                var wal = new LinkedHashMap<String, Object>();
                wal.put("path", f.walVolume().path());
                wal.put("total_bytes", f.walVolume().totalBytes());
                wal.put("usable_bytes", f.walVolume().usableBytes());
                wal.put("free_bytes", f.walVolume().freeBytes());
                out.put("wal_volume", wal);
            }
            if (f.walVolumeReason() != null) {
                out.put("wal_volume_reason", f.walVolumeReason());
            }
        } else {
            out.put("reason", f.reason());
            if (f.path() != null) {
                out.put("path", f.path());
            }
        }
        return out;
    }
}
