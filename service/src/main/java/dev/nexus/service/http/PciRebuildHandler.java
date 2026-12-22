// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.vectors.PciRebuildJob;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.function.Supplier;

/**
 * RDR-270 (nexus-w47y6.19): the operator's job that rebuilds the per-collection indexes the partitioned search's build gate leaves out
 * (every index whose anchor does not record m 16 and ef_construction 200 or more), at m 16 and ef_construction 200. Sam's ruling of 2026-12-22:
 * only when the operator starts it, never at boot.
 *
 * <ul>
 *   <li>{@code POST /v1/admin/pci-rebuild} {@code {dry_run?: bool}} answers 202 {@code {job_id, created}}. {@code dry_run} (default false) lists
 *       what a run would rebuild and changes nothing. A start while a job of the same mode is open is handed that job ({@code created: false});
 *       one of the other mode is 409.</li>
 *   <li>{@code GET /v1/admin/pci-rebuild} answers 200 with the latest job's report ({@link PciRebuildJob#status}) and {@code builder_state}, or
 *       404 when none was requested since the engine started.</li>
 *   <li>{@code DELETE /v1/admin/pci-rebuild} stops it: at once when it has not started, else after the index it is rebuilding. 200 with the
 *       report, or 404 when there is no job to stop.</li>
 * </ul>
 *
 * <p>The request is carried out by the reconciler's pass on the engine that holds the builder lock ({@code builder_state} says whether this
 * engine does): a job on an engine that does not stays {@code requested}. The pass runs every {@code NX_SEARCH_PCI_SWEEP_SECONDS} (600 by
 * default), so a job starts within that, and it needs {@code NX_SEARCH_PCI=1}. Poll the {@code GET} for the report. Operator (root token) only: the
 * report names indexes, which embed a tenant hash.
 */
public final class PciRebuildHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(PciRebuildHandler.class);
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() { };

    /** The route's path; {@code NexusService} mounts the handler here, behind {@code AuthFilter}. */
    public static final String PATH = "/v1/admin/pci-rebuild";

    private final Supplier<PciRebuildJob> job;
    private final Supplier<String> builderState;

    /**
     * @param job          the reconciler's job, bound late; null (or a supplier answering null) is 503
     * @param builderState this engine's builder state ({@code ok}, {@code standby}, {@code off}, ...), for the report
     */
    public PciRebuildHandler(Supplier<PciRebuildJob> job, Supplier<String> builderState) {
        this.job = job;
        this.builderState = builderState;
    }

    @Override
    public void handle(HttpExchange ex) throws IOException {
        String path = ex.getRequestURI().getPath();
        if (!PATH.equals(path) && !(PATH + "/").equals(path)) {
            HttpUtil.send(ex, 404, "{\"error\":\"not found\"}");
            return;
        }
        String method = ex.getRequestMethod().toUpperCase(Locale.ROOT);
        if (!("POST".equals(method) || "GET".equals(method) || "DELETE".equals(method))) {
            HttpUtil.send(ex, 405, "{\"error\":\"method not allowed\"}");
            return;
        }
        if (!RequestContext.isOperator()) {
            HttpUtil.send(ex, 403, "{\"error\":\"operator privilege required: the index rebuild job needs the root token\"}");
            return;
        }
        PciRebuildJob j = job == null ? null : job.get();
        if (j == null) {
            HttpUtil.send(ex, 503, "{\"error\":\"this engine has no index reconciler (NX_SEARCH_PCI is off, or it is still starting)\"}");
            return;
        }
        ex.getResponseHeaders().set("Cache-Control", "no-store");
        switch (method) {
            case "POST" -> start(ex, j);
            case "DELETE" -> stop(ex, j);
            default -> report(ex, j, 200);
        }
    }

    private void start(HttpExchange ex, PciRebuildJob j) throws IOException {
        Map<String, Object> body;
        try (InputStream in = ex.getRequestBody()) {
            byte[] bytes = in.readAllBytes();
            body = bytes.length == 0 ? Map.of() : MAPPER.readValue(bytes, MAP_TYPE);
        } catch (JsonProcessingException e) {
            body = null;
        }
        if (body == null) {
            HttpUtil.send(ex, 400, "{\"error\":\"the body must be a JSON object\"}");
            return;
        }
        Object rawDry = body.get("dry_run");
        if (rawDry != null && !(rawDry instanceof Boolean)) {
            HttpUtil.send(ex, 400, "{\"error\":\"dry_run must be true or false\"}");
            return;
        }
        boolean dryRun = Boolean.TRUE.equals(rawDry);
        PciRebuildJob.Started started;
        try {
            started = j.request(dryRun);
        } catch (PciRebuildJob.Conflict c) {
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("error", c.getMessage());
            err.put("job_id", c.jobId());
            send(ex, 409, err);
            return;
        }
        log.info("event=pci_rebuild_requested job_id={} dry_run={} created={}", started.jobId(), dryRun, started.created());
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("job_id", started.jobId());
        out.put("created", started.created());
        send(ex, 202, out);
    }

    private void stop(HttpExchange ex, PciRebuildJob j) throws IOException {
        if (!j.stop()) {
            HttpUtil.send(ex, 404, "{\"error\":\"no open index rebuild job to stop\"}");
            return;
        }
        log.info("event=pci_rebuild_stop_requested");
        report(ex, j, 200);
    }

    private void report(HttpExchange ex, PciRebuildJob j, int status) throws IOException {
        Map<String, Object> m = j.status();
        if (m == null) {
            HttpUtil.send(ex, 404, "{\"error\":\"no index rebuild job was requested since this engine started\"}");
            return;
        }
        Map<String, Object> out = new LinkedHashMap<>(m);
        out.put("builder_state", builderState == null ? null : builderState.get());
        send(ex, status, out);
    }

    private static void send(HttpExchange ex, int status, Map<String, Object> body) throws IOException {
        try {
            HttpUtil.send(ex, status, MAPPER.writeValueAsString(body));
        } catch (JsonProcessingException e) {
            throw new IOException(e);
        }
    }
}
