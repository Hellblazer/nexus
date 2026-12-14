// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.AdminDdlSession;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TokenStore;
import dev.nexus.service.vectors.ChunkConstraintAdmin;
import dev.nexus.service.vectors.ChunkKeyPlan;
import dev.nexus.service.vectors.ChunkKeySweep;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.function.Supplier;

/**
 * RDR-236 Phase 4 Step 3 (nexus-6pfgb.43): the three engine-admin routes that retire the chunk-row metadata keys.
 * Under {@code /v1/admin/chunk-keys}, all POST, none called by anything on its own: an operator or a client verb
 * ({@code nx t3 retire-keys}) sends them, and the upgrade-ladder rung that would run the sweep on every install is a
 * later bead that ships only after a cloud dry run has been read.
 *
 * <pre>
 *   POST /v1/admin/chunk-keys/sweep               the CALLER's tenant, or the tenant a root credential names;
 *                                                 dry run by default
 *   POST /v1/admin/chunk-keys/add-constraints     table-wide, operator (root token) only
 *   POST /v1/admin/chunk-keys/validate-constraints table-wide, operator only
 * </pre>
 *
 * <p><b>Common request fields.</b> {@code allowed_keys} (the CHUNK and ROW keys), {@code bypass_prefixes} (the
 * collection prefixes the allow-list does not apply to) and {@code quarantine_implies} ({@code [by, at]}) are rendered
 * by the client from the Python key table; the engine pins each of them ({@link ChunkKeyPlan#of}): the exact ROW key
 * set by digest, exactly the quarantine and taxonomy prefixes, the implication pair. A list that differs is 400.
 *
 * <p><b>Sweep.</b> {@code dry_run} defaults to <b>true</b>: a request that does not say {@code "dry_run": false} writes
 * nothing, takes no row lock and runs no UPDATE, not even one that is rolled back. It answers per-collection counts (rows
 * with a retired key, rows left alone for a wrong-width chash, the collection's census verdict), the preconditions, the
 * breakdown of {@code generated_nulls} (by content type, by missing key) and {@code null_span_rows} (by column), and the
 * time of the batch SELECT on up to three collections ({@code measure_batch: false} skips it); the projection built from
 * that is a lower bound, since the update half of a batch is not measured. Apply sweeps up to {@code max_batches}
 * batches of {@code batch_size} rows (at most 1000) or {@code budget_seconds}, whichever ends first, in keyset order, and
 * answers {@code done}; the caller loops while it is false. The first call of a run checks the preconditions and
 * answers 409 {@code sweep_preconditions_not_met} with the counts when one stands in the way. The residues in {@link
 * ChunkKeySweep#ACCEPTABLE} may be accepted by naming each with the number of rows accepted, {@code "accept":
 * {"keyless_notes": 3}}: a live count above that number still blocks. A call that carries {@code resume} (the object the
 * previous call returned, signature included) does not repeat the checks or the census, and its time budget starts at
 * once; a {@code resume} whose signature does not verify (edited, another tenant's, or from before an engine restart)
 * is ignored: the answer says {@code resume_ignored: true} and the call ran as a first call, checks and all. The sweep never
 * touches the bypass collections or a row whose chash is not 32 bytes, skips a collection whose census reads {@code
 * legacy-unmanifested} or could not be read, reports a retired {@code taxonomy__} collection as blocked with the reason
 * {@code taxonomy_collection_retired} (RDR-229 P4.3: no longer a bypass collection, and never rewritten), skips a row whose metadata is not an object, and does not set {@code
 * last_written_at}. A run is {@code done} only when a pass from the start finds nothing it can take and nothing is left;
 * rows left by a lock are reported as {@code locked_skipped_rows} and {@code done} stays false.
 * DATA EFFECT: the metadata of every swept row loses its retired keys; nothing else on the row changes.
 *
 * <p><b>The sweep as a job (nexus-v75nw).</b> The preconditions are tenant-wide joins, and on the largest tenant they
 * outlast the edge's origin timeout (about 30 s, a 504), and an apply that sweeps for hours would otherwise be a
 * client loop sending a root request every few seconds (the edge alarms at 20 root requests in 5 minutes). So a
 * request that carries {@code "async": true} is started in the background ({@link ChunkKeysSweepJobs}) and answers 202
 * {@code {job_id, tenant, kind, state, stage, elapsed_ms}} at once, a dry run and an apply alike. {@code GET
 * /v1/admin/chunk-keys/sweep/jobs/{job_id}} then answers the same fields with the latest {@code stage} ({@code
 * collections}, {@code census I/N: COLLECTION}, {@code precondition:NAME}, {@code sampling}, {@code sweeping}), an
 * apply's progress ({@code batches}, {@code rows_swept}, {@code remaining_rows}) and, when {@code state} is {@code
 * done} or {@code failed}, {@code http_status} and {@code body}: the status and body the synchronous call would have
 * answered, counts included. Everything that decides whether the call may run (credential, tenant, plan, the audit sink
 * and a root credential's intent row) happens on the request thread before the 202, so a refusal is the synchronous
 * refusal; the outcome row is written by the job when it ends.
 *
 * <p><b>The apply job is the client loop, run inside the engine.</b> Its first call counts every precondition and
 * refuses on a residue that is not accepted exactly as a synchronous apply does (the outcome is then a 409 {@code
 * sweep_preconditions_not_met} body); it then sweeps batch by batch with the request's {@code max_batches} and {@code
 * budget_seconds} per call, carrying the signed token from one call to the next, until the sweep is done, so what the
 * job sweeps equals what the synchronous loop would reach on the same tenant. A dry run's counts are never handed to an
 * apply: every apply job counts for itself. {@code POST .../jobs/{job_id}/cancel} (the starter only) stops the apply at
 * the next batch boundary, never inside a batch: the outcome carries {@code stopped: "cancelled"} and the counts so
 * far. A job stops by itself after {@link ChunkKeysSweepJobs#MAX_RUNTIME} ({@code stopped: "wall_clock_cap"}). The
 * root audit's outcome row records either, with the counts. One tenant has one running job, dry run or apply: the same
 * request is handed that job, a different one is 409 {@code sweep_job_running}; a full engine is 503 {@code
 * sweep_jobs_busy}; a finished job is only read, never joined. A job can be read only by the credential that started
 * it (404 otherwise, also for an id the engine does not hold: the registry is in memory and an engine restart loses
 * it). An engine that predates the field ignores it and answers the call itself, which a client reads by the absence
 * of {@code job_id}.
 *
 * <p><b>Add and validate</b> are table-wide. Both begin with the probe ({@link ChunkConstraintAdmin#probe}): one pass over
 * {@code nexus.chunks} on the admin session, so a tenant with chunk rows and no {@code service_tokens} row is checked
 * too (the checked set is the default tenant, every known tenant, and every tenant the probe found, named in the
 * response). The probe is only as good as the session: it answers 503 {@code admin_cannot_see_all_tenants} when the admin
 * role is row filtered (neither superuser nor BYPASSRLS, and no permissive true-qual SELECT policy applies), and 503
 * {@code admin_probe_undercount} when its row count for a known tenant is below that tenant's scoped count. {@code add} refuses, naming the tenant, while a tenant has rows the sweep can still
 * take, a {@code chunk_text_hash} or {@code embedding_model} that differs from the column, a chash that is not 32 bytes,
 * a half-stamped quarantine row, or retired-key rows the sweep's own view does not account for. {@code validate} refuses
 * while any tenant holds any of those or any retired key, blocked collections included. They run on the admin connection
 * ({@link ChunkConstraintAdmin}); an engine without one answers 503.
 *
 * <p>DATA EFFECT of add: a write carrying a key outside the allow-list is then refused (SQLSTATE 23514), and so is ANY
 * UPDATE of a row that still holds a retired key, because a NOT VALID CHECK is evaluated on every new row version: the
 * rows the sweep leaves behind (a blocked collection) are frozen until fixed. The response lists them per tenant under
 * {@code left_behind}. Validate changes no data.
 *
 * <p><b>Naming a target tenant, and the audit.</b> A request may carry {@code "tenant": "<id>"}. A tenant credential
 * sweeps its own tenant (naming it is the same as naming none); naming ANOTHER tenant is 403 {@code tenant_mismatch}.
 * A data or mint credential is refused by the scope guard (403, an error text, no reason code) whatever it names. The
 * root credential ({@link RequestContext#isOperator()}, the check the table-wide routes use) may name another tenant:
 * the engine then requires it to be registered (the default tenant; a tenant that holds a {@code service_tokens} row,
 * revoked or expired rows included; or a tenant that holds chunk rows even with no token row; else 422
 * {@code unknown_tenant}, and the wildcard, a name with a control character, and a case or whitespace variant of a real
 * tenant never match), and runs the dry run or the apply in that tenant's scope exactly as a tenant credential would
 * (the tenant GUC is set per batch, so RLS applies the same way).
 *
 * <p><b>Every sweep a root credential makes is audited, whether or not it names a tenant, and naming its own tenant
 * included.</b> Two {@code gc_audit} rows (operation {@code retire_keys_sweep}), both in the TARGET tenant: an
 * <i>intent</i> row ({@code phase: started}: mode, target and caller tenant, the actor, the accept map, batch size,
 * whether the call resumed, and the optional {@code "operator"} label) written before the sweep reads or changes any
 * chunk row (the tenant-registry existence probe of a named tenant is the only statement that runs before it), and an
 * <i>outcome</i> row ({@code finished}, {@code refused} for a 409 preconditions refusal, or {@code failed}) with the
 * counts, in a finally path, so a call that throws in batch N records the rows batches 1..N-1 committed. The actor is a
 * prefix of the credential's hash, never the secret and never the whole hash. Dry run and apply both fail closed: no
 * audit sink is 503 {@code audit_unavailable}; an intent row that cannot be written is 500
 * {@code audit_intent_failed}, in both cases before any read or change; an outcome row that cannot be written after the
 * work is 500 {@code audit_write_failed} with this call's counts, {@code rows_changed} and the continuation; a failure
 * inside the work is 500 {@code sweep_failed} with the partial counts. The answer carries {@code audit}
 * ({@code actor}, {@code intent_id}, {@code outcome_id}). A tenant credential's sweep is not audited. The resume token
 * is signed over the target tenant. The answer's {@code tenant} is the target; a client that asked for a tenant and reads
 * another in the answer is talking to an engine that predates this field.
 *
 * <p><b>Authorization.</b> {@link AuthFilter} has resolved the bearer; the sweep needs a root or tenant credential (a
 * data or mint credential is 403), the table-wide routes need {@link RequestContext#isOperator()}.
 */
public final class ChunkKeysAdminHandler implements HttpHandler {

    public static final String PATH = "/v1/admin/chunk-keys";
    /** The status route of a sweep job: {@code GET /v1/admin/chunk-keys/sweep/jobs/{job_id}}; {@code POST .../cancel} stops it. */
    static final String JOBS_PREFIX = "/sweep/jobs/";
    static final String CANCEL_SUFFIX = "/cancel";
    /** Consecutive apply calls of a job that sweep nothing while rows remain before the job ends (the verb's stall limit). */
    static final int JOB_STALL_LIMIT = 3;

    private static final Logger log = LoggerFactory.getLogger(ChunkKeysAdminHandler.class);
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() { };

    static final int DEFAULT_MAX_BATCHES = 25;
    static final int MAX_MAX_BATCHES = 200;
    static final int DEFAULT_BUDGET_SECONDS = 30;
    static final int MAX_BUDGET_SECONDS = 120;
    static final int MAX_OPERATOR_LABEL = 80;

    private final Supplier<ChunkKeySweep> sweepSource;
    private final ChunkKeysSweepJobs jobs;
    private final Supplier<ChunkConstraintAdmin> constraints;
    private final Supplier<List<String>> tenants;
    private final Supplier<Audit> auditSink;
    /** Whether a credential (the {@code sha256Hex} of the bearer) still resolves: a job asks at each batch boundary. */
    private final java.util.function.Predicate<String> credentialLive;

    /** Where a root-targeted sweep call is recorded: {@code CatalogRepository#recordGcAudit} in the engine. */
    @FunctionalInterface
    public interface Audit {
        long record(String tenant, Map<String, Object> row);
    }

    /** The gc_audit operation of a root-targeted sweep call. */
    public static final String AUDIT_OPERATION = "retire_keys_sweep";

    /**
     * @param sweep       the sweep and its counts
     * @param constraints the admin-connection DDL, bound late; null (or a supplier answering null) is 503 on the
     *                    table-wide routes
     * @param tenants     every tenant that holds a {@code service_tokens} row, revoked or expired ones included
     *                    ({@code TokenStore#listKnownTenants}); the sweep route also accepts a tenant that holds chunk
     *                    rows with no token row, and the table-wide routes add the tenants the probe finds
     */
    public ChunkKeysAdminHandler(ChunkKeySweep sweep, Supplier<ChunkConstraintAdmin> constraints,
                                 Supplier<List<String>> tenants) {
        this(sweep, constraints, tenants, (Supplier<Audit>) () -> null);
    }

    /** As above, with the audit sink a root credential's sweep is recorded through (null: refused, 503). */
    public ChunkKeysAdminHandler(ChunkKeySweep sweep, Supplier<ChunkConstraintAdmin> constraints,
                                 Supplier<List<String>> tenants, Audit audit) {
        this(sweep, constraints, tenants, (Supplier<Audit>) () -> audit);
    }

    /** As above, the sink read per request (it may be bound late or replaced; a supplier answering null: 503). */
    public ChunkKeysAdminHandler(ChunkKeySweep sweep, Supplier<ChunkConstraintAdmin> constraints,
                                 Supplier<List<String>> tenants, Supplier<Audit> auditSink) {
        this(() -> sweep, constraints, tenants, auditSink, new ChunkKeysSweepJobs());
    }

    /**
     * As above, the sweep read per request (a test seam can replace it; null: 503) and the registry the asynchronous
     * dry runs live in, which the engine owns so its tenant reset and its shutdown reach it.
     */
    public ChunkKeysAdminHandler(Supplier<ChunkKeySweep> sweepSource, Supplier<ChunkConstraintAdmin> constraints,
                                 Supplier<List<String>> tenants, Supplier<Audit> auditSink, ChunkKeysSweepJobs jobs) {
        this(sweepSource, constraints, tenants, auditSink, jobs, hash -> true);
    }

    /**
     * As above, with the check a job makes of its starter's credential at each batch boundary: {@code
     * credentialLive} answers whether the bearer (the {@code sha256Hex} of the token) still resolves, as the auth
     * filter resolves it (a revoked or expired token does not). A job whose credential no longer resolves stops like
     * a cancel, with {@code stopped: "credential_revoked"}.
     */
    public ChunkKeysAdminHandler(Supplier<ChunkKeySweep> sweepSource, Supplier<ChunkConstraintAdmin> constraints,
                                 Supplier<List<String>> tenants, Supplier<Audit> auditSink, ChunkKeysSweepJobs jobs,
                                 java.util.function.Predicate<String> credentialLive) {
        this.credentialLive = credentialLive;
        this.sweepSource = sweepSource;
        this.constraints = constraints;
        this.tenants = tenants;
        this.auditSink = auditSink;
        this.jobs = jobs;
    }

    private ChunkKeySweep sweep() {
        return sweepSource.get();
    }

    @Override
    public void handle(HttpExchange ex) throws IOException {
        String tenant = RequestContext.tenant();
        if (tenant == null) {
            HttpUtil.send(ex, 500, "{\"error\":\"internal: tenant not set\"}");
            return;
        }
        String op = ex.getRequestURI().getPath().replaceFirst("^" + PATH, "");
        if (sweep() == null) {
            HttpUtil.send(ex, 503, "{\"error\":\"this engine has no pgvector repository: the chunk-key routes are unavailable\"}");
            return;
        }
        boolean jobRoute = op.startsWith(JOBS_PREFIX);
        String rest = jobRoute ? op.substring(JOBS_PREFIX.length()) : "";
        boolean cancel = jobRoute && rest.endsWith(CANCEL_SUFFIX);
        String jobId = cancel ? rest.substring(0, rest.length() - CANCEL_SUFFIX.length()) : rest;
        if (jobRoute && (jobId.isEmpty() || "cancel".equals(jobId))) {
            // No id: ".../jobs/", ".../jobs//cancel" and ".../jobs/cancel" name no job. Whatever the method, the route
            // is not found (a job id is a UUID, never the word cancel).
            HttpUtil.send(ex, 404, "{\"error\":\"not found\"}");
            return;
        }
        if (!(jobRoute && !cancel ? "GET" : "POST").equals(ex.getRequestMethod().toUpperCase(Locale.ROOT))) {
            HttpUtil.send(ex, 405, "{\"error\":\"method not allowed\"}");
            return;
        }
        try {
            if (jobRoute) {
                handleJob(ex, tenant, jobId, cancel);
                return;
            }
            switch (op) {
                case "/sweep" -> handleSweep(ex, tenant);
                case "/add-constraints" -> handleConstraints(ex, true);
                case "/validate-constraints" -> handleConstraints(ex, false);
                default -> HttpUtil.send(ex, 404, "{\"error\":\"not found\"}");
            }
        } catch (IllegalArgumentException | com.fasterxml.jackson.core.JsonProcessingException e) {
            HttpUtil.send(ex, 400, json(Map.of("error", String.valueOf(e.getMessage()))));
        } catch (AdminDdlSession.Refused e) {
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("error", e.getMessage());
            body.put("reason", e.reason());
            HttpUtil.send(ex, e.status(), json(body));
        } catch (ChunkKeySweep.PreconditionRefused e) {
            HttpUtil.send(ex, 409, json(preconditionBody(e)));
        } catch (Exception e) {
            if (!HttpUtil.sendTypedDbError(ex, e, log, "chunk_keys_admin", "op=" + op + " tenant=" + tenant)) {
                log.error("event=chunk_keys_admin_error op={} tenant={} error={}", op, tenant, e.getMessage(), e);
                HttpUtil.send(ex, 500, "{\"error\":\"internal server error\"}");
            }
        }
    }

    // ---- sweep --------------------------------------------------------------------------------------------------

    private void handleSweep(HttpExchange ex, String callerTenant) throws IOException {
        String scopeName = RequestContext.scope();
        if (!TokenStore.SCOPE_ROOT.equals(scopeName) && !TokenStore.SCOPE_TENANT.equals(scopeName)) {
            // A data or mint credential: the scope guard, whatever tenant the body names (no reason code).
            HttpUtil.send(ex, 403, json(Map.of("error",
                "the sweep needs a tenant or root credential, not scope " + scopeName)));
            return;
        }
        Map<String, Object> body = readBody(ex);
        String named = namedTenant(body);
        boolean root = RequestContext.isOperator();
        if (named != null && !named.equals(callerTenant) && !root) {
            // Only a tenant-scope credential reaches here. Not a hint about whether the tenant exists: it learns
            // nothing about the others.
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("error", "this credential is bound to tenant " + callerTenant + " and may not sweep another "
                + "tenant: only the root credential names a target tenant");
            out.put("reason", "tenant_mismatch");
            log.warn("event=retire_keys_target_refused caller_tenant={} scope={} reason=tenant_mismatch",
                callerTenant, scopeName);
            HttpUtil.send(ex, 403, json(out));
            return;
        }
        String tenant = named == null ? callerTenant : named;
        if (root && !tenant.equals(callerTenant) && !registered(tenant)) {
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("error", "tenant " + tenant + " is not registered on this engine (it holds no credential and "
                + "no chunk row, and is not the default tenant): nothing was swept");
            out.put("reason", "unknown_tenant");
            HttpUtil.send(ex, 422, json(out));
            return;
        }
        // Every sweep a root credential makes is recorded, whether or not the request names a tenant.
        Audit audit = auditSink.get();
        if (root && audit == null) {
            HttpUtil.send(ex, 503, json(Map.of("error",
                "this engine has no audit sink for a root-credential sweep; no chunk row was read or changed",
                "reason", "audit_unavailable")));
            return;
        }
        ChunkKeyPlan plan = plan(body);
        boolean dryRun = !Boolean.FALSE.equals(body.get("dry_run"));
        Map<String, Long> accepted = accepted(body);
        int batchSize = intField(body, "batch_size", ChunkKeySweep.DEFAULT_BATCH, 1, ChunkKeySweep.MAX_BATCH);
        String only = body.get("collection") instanceof String s && !s.isBlank() ? s : null;
        String operatorLabel = operatorLabel(body);
        int maxBatches = dryRun ? 0 : intField(body, "max_batches", DEFAULT_MAX_BATCHES, 1, MAX_MAX_BATCHES);
        int budget = dryRun ? 0 : intField(body, "budget_seconds", DEFAULT_BUDGET_SECONDS, 1, MAX_BUDGET_SECONDS);
        boolean async = Boolean.TRUE.equals(body.get("async"));
        if (async && !dryRun && body.get("resume") != null) {
            // The job runs the whole loop, call 1 included, and counts for itself: a token has no place in it.
            throw new IllegalArgumentException("an asynchronous apply takes no 'resume': the job runs the whole sweep");
        }
        ChunkKeySweep.Resume resume = dryRun ? null : resume(body);

        // The intent row goes in before the sweep reads or changes any chunk row (only the tenant-registry existence
        // probe above ran before it): a sink that cannot be written refuses the call with no chunk read or changed,
        // instead of being found out after the rows are swept.
        Trail trail = null;
        if (root) {
            trail = new Trail(audit, tenant, callerTenant, only, dryRun, accepted, batchSize, resume != null, operatorLabel);
            try {
                trail.intent();
            } catch (RuntimeException e) {
                log.error("event=retire_keys_audit_intent_failed tenant={} caller_tenant={} error={}", tenant,
                    callerTenant, e.getMessage(), e);
                HttpUtil.send(ex, 500, json(Map.of("error",
                    "the audit row for this sweep could not be written; no chunk row was read or changed",
                    "reason", "audit_intent_failed")));
                return;
            }
        }

        if (async) {
            // nexus-v75nw: the counts of a large tenant outlast the edge's origin timeout, and an apply is a loop of
            // calls that the edge would see one by one, so the call answers with a job to poll. An engine that
            // predates the field ignores it and answers the call itself, which is the fallback a client reads by the
            // absence of job_id.
            if (dryRun) {
                startDryRunJob(ex, tenant, callerTenant, root, trail, plan, accepted, batchSize,
                    !Boolean.FALSE.equals(body.get("measure_batch")), only);
            } else {
                startApplyJob(ex, tenant, callerTenant, root, trail, plan, accepted, only, batchSize, maxBatches, budget);
            }
            return;
        }

        Map<String, Object> counts = new LinkedHashMap<>();
        Map<String, Object> out = null;
        ChunkKeySweep.Progress progress = new ChunkKeySweep.Progress();
        RuntimeException failure = null;
        boolean completed = false;
        try {
            if (dryRun) {
                boolean measure = !Boolean.FALSE.equals(body.get("measure_batch"));
                var report = sweep().dryRun(tenant, plan, accepted, batchSize, measure);
                log.info("event=retire_keys_dry_run tenant={} caller_tenant={} sweepable={} blocked={} blocking={}",
                    tenant, callerTenant, report.sweepableRows(), report.blockedRows(), report.blocking());
                counts.putAll(dryRunCounts(report));
                out = dryRunBody(report);
                out.put("dry_run", true);
            } else {
                var applied = sweep().apply(tenant, plan, accepted, only, batchSize, maxBatches,
                    Duration.ofSeconds(budget), resume, progress);
                counts.put("rows_swept", applied.rowsSwept());
                counts.put("batches", applied.batches());
                counts.put("done", applied.done());
                counts.put("remaining_rows", applied.remainingRows());
                counts.put("locked_skipped_rows", applied.lockedSkippedRows());
                counts.put("blocked_collections", applied.blocked().size());
                boolean resumeIgnored = applied.resumeIgnored();
                counts.put("resumed", resume != null && !applied.resumeIgnored());
                counts.put("resume_ignored", resumeIgnored);
                out = new LinkedHashMap<>();
                out.put("tenant", applied.tenant());
                out.put("dry_run", false);
                out.put("rows_swept", applied.rowsSwept());
                out.put("batches", applied.batches());
                out.put("done", applied.done());
                out.put("remaining_rows", applied.remainingRows());
                out.put("locked_skipped_rows", applied.lockedSkippedRows());
                out.put("first_batch_ms", applied.firstBatchMs());
                out.put("elapsed_ms", applied.totalMs());
                out.put("blocked_collections", blockedList(applied.blocked()));
                out.put("resume", applied.resume() == null ? null : resumeBody(applied.resume()));
                out.put("resume_ignored", resumeIgnored);
            }
            completed = true;
        } catch (RuntimeException e) {
            failure = e;
        } finally {
            if (trail != null) {
                if (failure instanceof ChunkKeySweep.PreconditionRefused refused) {
                    counts.put("blocking", refused.report().blocking());
                }
                if ((failure != null || !completed) && !dryRun) {
                    counts.put("rows_swept", progress.rowsSwept());
                    counts.put("batches", progress.batches());
                }
                // Never throws: a failure to write the outcome is reported to the caller, it does not hide the work.
                // An Error that skips the catch leaves failure null and completed false: still a failed call.
                trail.outcome(counts, failure != null || completed ? failure
                    : new IllegalStateException("the sweep did not complete"));
            }
        }

        if (failure != null) {
            if (failure instanceof ChunkKeySweep.PreconditionRefused refused) {
                Map<String, Object> refusal = preconditionBody(refused);
                if (trail != null) {
                    refusal.put("audit", trail.body());
                }
                HttpUtil.send(ex, 409, json(refusal));
                return;
            }
            if (trail == null || failure instanceof IllegalArgumentException) {
                throw failure;   // unchanged mapping for the credentials that are not audited
            }
            // The outcome row is already written. Pool exhaustion (or the admission queue full) keeps the shared
            // mapper's retryable 503, as it does for every other route. Every other error stays sweep_failed: a
            // constraint violation or a lock timeout inside the work must answer with the partial counts, which the
            // shared mapper's generic 409 / opaque 500 would drop.
            if (HttpUtil.isPoolExhausted(failure) && HttpUtil.sendTypedDbError(ex, failure, log, "chunk_keys_admin",
                    "op=/sweep tenant=" + tenant + " rows_swept=" + progress.rowsSwept())) {
                return;
            }
            log.error("event=retire_keys_sweep_failed tenant={} caller_tenant={} rows_swept={} batches={} error={}",
                tenant, callerTenant, progress.rowsSwept(), progress.batches(), failure.getMessage(), failure);
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("tenant", tenant);
            err.put("error", "the sweep failed after " + progress.rowsSwept() + " rows in " + progress.batches()
                + " batches: " + failure.getClass().getSimpleName() + "; the rows counted were committed and are "
                + "not undone; re-run the same command, the sweep takes up where the rows left are");
            err.put("reason", "sweep_failed");
            err.put("dry_run", dryRun);
            err.put("rows_swept", progress.rowsSwept());
            err.put("batches", progress.batches());
            err.put("rows_changed", progress.rowsSwept() > 0);
            err.put("audit", trail.body());
            HttpUtil.send(ex, 500, json(err));
            return;
        }
        if (trail != null) {
            out.put("audit", trail.body());
            if (trail.outcomeFailed) {
                // The work is done and cannot be taken back: say so, with this call's counts and the continuation.
                out.put("error", "the sweep ran but its outcome audit row could not be written; this call's counts "
                    + "are in this answer");
                out.put("reason", "audit_write_failed");
                out.put("rows_changed", !dryRun && ((Number) counts.getOrDefault("rows_swept", 0L)).longValue() > 0);
                HttpUtil.send(ex, 500, json(out));
                return;
            }
        }
        HttpUtil.send(ex, 200, json(out));
    }

    private static Map<String, Object> dryRunCounts(ChunkKeySweep.DryRun report) {
        Map<String, Object> counts = new LinkedHashMap<>();
        counts.put("retired_key_rows", report.retiredRows());
        counts.put("sweepable_rows", report.sweepableRows());
        counts.put("blocked_rows", report.blockedRows());
        counts.put("wrong_width_rows", report.wrongWidthRows());
        counts.put("blocking", report.blocking());
        return counts;
    }

    // ---- the sweep as a job (nexus-v75nw) -----------------------------------------------------------------------

    /**
     * Starts the dry run in the background. Everything that decides whether the call may run (credential, tenant, plan,
     * audit sink and the intent row) was settled by the caller on the request thread, so a refusal is the same answer as
     * the synchronous call's.
     */
    private void startDryRunJob(HttpExchange ex, String tenant, String callerTenant, boolean root, Trail trail,
                                ChunkKeyPlan plan, Map<String, Long> accepted, int batchSize, boolean measure,
                                String only) throws IOException {
        String fingerprint = "dry_run|" + new TreeMap<>(accepted) + "|" + batchSize + "|" + measure + "|" + only + "|"
            + plan.fingerprint();
        startJob(ex, tenant, callerTenant, root, trail, ChunkKeysSweepJobs.Kind.DRY_RUN, fingerprint,
            (job, stage) -> runDryRun(job, tenant, callerTenant, trail, plan, accepted, batchSize, measure, stage));
    }

    /**
     * Starts the apply in the background: the client's call loop, run here. Same fingerprint rule as the dry run, over
     * everything that shapes the loop ({@code max_batches} and {@code budget_seconds} included), so only the same
     * request is handed a running apply.
     */
    private void startApplyJob(HttpExchange ex, String tenant, String callerTenant, boolean root, Trail trail,
                               ChunkKeyPlan plan, Map<String, Long> accepted, String only, int batchSize, int maxBatches,
                               int budget) throws IOException {
        String fingerprint = "apply|" + new TreeMap<>(accepted) + "|" + batchSize + "|" + only + "|" + maxBatches + "|"
            + budget + "|" + plan.fingerprint();
        String credential = RequestContext.credentialHash();   // read here: the job runs on another thread
        startJob(ex, tenant, callerTenant, root, trail, ChunkKeysSweepJobs.Kind.APPLY, fingerprint,
            (job, stage) -> runApply(job, tenant, callerTenant, credential, trail, plan, accepted, only, batchSize,
                maxBatches, budget, stage));
    }

    /**
     * The common start: the job answers 202 with its id. The job ends the root credential's audit with its outcome row,
     * as the synchronous call does; a start that joins an already running job, or is refused for want of room, closes
     * its own intent row on the spot.
     */
    private void startJob(HttpExchange ex, String tenant, String callerTenant, boolean root, Trail trail,
                          ChunkKeysSweepJobs.Kind kind, String fingerprint, ChunkKeysSweepJobs.JobWork work)
            throws IOException {
        ChunkKeysSweepJobs.Started started;
        try {
            started = jobs.start(tenant, callerTenant, root, kind, fingerprint, work);
        } catch (ChunkKeysSweepJobs.Conflict | ChunkKeysSweepJobs.Busy refused) {
            if (trail != null) {
                trail.outcome(new LinkedHashMap<>(), refused);
            }
            boolean conflict = refused instanceof ChunkKeysSweepJobs.Conflict;
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("tenant", tenant);
            err.put("error", refused.getMessage());
            err.put("reason", conflict ? "sweep_job_running" : "sweep_jobs_busy");
            if (refused instanceof ChunkKeysSweepJobs.Conflict c) {
                err.put("job_id", c.jobId());
                err.put("kind", c.kind().wire());
            }
            if (trail != null) {
                err.put("audit", trail.body());
            }
            HttpUtil.send(ex, conflict ? 409 : 503, json(err));
            return;
        }
        if (trail != null && !started.created()) {
            // This request's intent row has no job of its own to write its outcome: close it here.
            trail.outcome(new LinkedHashMap<>(Map.of("joined_job_id", started.job().id())), null);
        }
        noStore(ex);
        HttpUtil.send(ex, 202, json(jobBody(started.job(), false)));
    }

    /** A job answer is the state of one moment: no cache keeps it. */
    private static void noStore(HttpExchange ex) {
        ex.getResponseHeaders().set("Cache-Control", "no-store");
    }

    /**
     * The work of one dry-run job: the dry run, its counts, and (root) the outcome row; the status and body it answers.
     * Failures map as the synchronous call maps them: a pool exhaustion is the retryable 503, an {@link
     * IllegalArgumentException} a 400, anything else {@code sweep_failed}. The job asks at each stage whether it was
     * told to stop (the wall-clock cap, a tenant reset) and ends {@code sweep_job_stopped} if so.
     */
    private ChunkKeysSweepJobs.Outcome runDryRun(ChunkKeysSweepJobs.Job job, String tenant, String callerTenant,
                                                 Trail trail, ChunkKeyPlan plan, Map<String, Long> accepted,
                                                 int batchSize, boolean measure,
                                                 java.util.function.Consumer<String> stage) {
        Map<String, Object> counts = new LinkedHashMap<>();
        Map<String, Object> out = null;
        RuntimeException failure = null;
        boolean completed = false;
        try {
            var report = sweep().dryRun(tenant, plan, accepted, batchSize, measure, name -> {
                String why = job.stopReason();
                if (why != null) {
                    throw new ChunkKeysSweepJobs.Stopped(why);
                }
                stage.accept(name);
            });
            log.info("event=retire_keys_dry_run tenant={} caller_tenant={} sweepable={} blocked={} blocking={} async=true",
                tenant, callerTenant, report.sweepableRows(), report.blockedRows(), report.blocking());
            counts.putAll(dryRunCounts(report));
            out = dryRunBody(report);
            out.put("dry_run", true);
            completed = true;
        } catch (RuntimeException e) {
            failure = e;
        } finally {
            // An Error skips the catch: still a failed call, never a "finished" outcome with empty counts. A job the
            // tenant reset dropped writes no row into the reset tenant.
            if (trail != null && !jobs.evicted(job.id())) {
                trail.outcome(counts, failure != null || completed ? failure
                    : new IllegalStateException("the dry run did not complete"));
            }
        }
        if (failure != null) {
            if (failure instanceof ChunkKeysSweepJobs.Stopped stopped) {
                return stoppedOutcome(stopped, tenant, true, trail);
            }
            if (HttpUtil.isPoolExhausted(failure)) {
                log.warn("event=chunk_keys_admin_pool_exhausted tenant={} dry_run=true async=true error={}", tenant,
                    failure.getMessage());
                return new ChunkKeysSweepJobs.Outcome(503,
                    new LinkedHashMap<>(Map.of("error", "database connection pool exhausted, retry")));
            }
            if (failure instanceof IllegalArgumentException) {
                return new ChunkKeysSweepJobs.Outcome(400,
                    new LinkedHashMap<>(Map.of("error", String.valueOf(failure.getMessage()))));
            }
            log.error("event=retire_keys_sweep_failed tenant={} caller_tenant={} dry_run=true async=true error={}",
                tenant, callerTenant, failure.getMessage(), failure);
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("tenant", tenant);
            err.put("error", "the dry run failed: " + failure.getClass().getSimpleName() + "; nothing was changed; "
                + "re-run the same command");
            err.put("reason", "sweep_failed");
            err.put("dry_run", true);
            err.put("rows_swept", 0L);
            err.put("rows_changed", false);
            if (trail != null) {
                err.put("audit", trail.body());
            }
            return new ChunkKeysSweepJobs.Outcome(500, err);
        }
        if (trail != null) {
            out.put("audit", trail.body());
            if (trail.outcomeFailed) {
                out.put("error", "the sweep ran but its outcome audit row could not be written; this call's counts "
                    + "are in this answer");
                out.put("reason", "audit_write_failed");
                out.put("rows_changed", false);
                return new ChunkKeysSweepJobs.Outcome(500, out);
            }
        }
        return new ChunkKeysSweepJobs.Outcome(200, out);
    }

    /** A dry run that was told to stop at a stage boundary: nothing was written; the cap says so, a reset hides the job. */
    private static ChunkKeysSweepJobs.Outcome stoppedOutcome(ChunkKeysSweepJobs.Stopped stopped, String tenant,
                                                             boolean dryRun, Trail trail) {
        Map<String, Object> err = new LinkedHashMap<>();
        err.put("tenant", tenant);
        err.put("error", "the job was stopped (" + stopped.reason() + ") before it finished; nothing was changed; "
            + "re-run the same command");
        err.put("reason", "sweep_job_stopped");
        err.put("stopped", stopped.reason());
        err.put("dry_run", dryRun);
        err.put("rows_changed", false);
        if (trail != null) {
            err.put("audit", trail.body());
        }
        return new ChunkKeysSweepJobs.Outcome(500, err);
    }

    /**
     * The work of one apply job: the synchronous client loop, inside the engine. Call 1 carries no token and counts
     * every precondition (a residue that is not accepted refuses the job exactly as it refuses a synchronous apply);
     * the later calls carry the token the previous one returned, each with the request's {@code max_batches} and
     * {@code budget_seconds}, until the sweep is done. The stop request (cancel, the wall-clock cap, a tenant reset,
     * the starter's credential no longer resolving) is asked before every batch and never inside one, so a stopped job
     * holds whole batches only; it is also asked at each stage of call 1's count, where a stop sweeps nothing and ends
     * the job {@code stopped} with no rows counted ({@code remaining_rows} null). The credential is looked up again at
     * each of those points, as the synchronous loop authenticates on every call. Three calls in a row
     * that sweep nothing while rows remain (a writer's locks) end the job unfinished, as the verb's loop gives up.
     * Failures map as the synchronous call maps them, with the rows the committed batches swept.
     */
    private ChunkKeysSweepJobs.Outcome runApply(ChunkKeysSweepJobs.Job job, String tenant, String callerTenant,
                                                String credential, Trail trail, ChunkKeyPlan plan,
                                                Map<String, Long> accepted, String only, int batchSize, int maxBatches,
                                                int budgetSeconds, java.util.function.Consumer<String> stage) {
        long t0 = System.nanoTime();
        ChunkKeySweep sweep = sweep();   // one instance for the whole loop: its token verifies only against itself
        Map<String, Object> counts = new LinkedHashMap<>();
        java.util.concurrent.atomic.AtomicReference<String> stopReason = new java.util.concurrent.atomic.AtomicReference<>();
        // Call 1's count: a stop asked at one of its stages ends the job there (nothing is swept yet), as the dry run
        // job ends. The "sweeping" stage that closes the count is left to the batch check, which keeps the counts.
        java.util.function.Consumer<String> countStage = name -> {
            if (!"sweeping".equals(name)) {
                String why = stopWhy(job, credential);
                if (why != null) {
                    throw new ChunkKeysSweepJobs.Stopped(why);
                }
            }
            stage.accept(name);
        };
        ChunkKeySweep.Applied last = null;
        ChunkKeySweep.Resume resume = null;
        ChunkKeySweep.Progress current = null;
        long rows = 0;
        int batches = 0;
        int calls = 0;
        int stalled = 0;
        long firstBatchMs = 0;
        boolean stalledOut = false;
        boolean stoppedByRequest = false;
        boolean completed = false;
        long sweptTotal;
        int batchesTotal;
        RuntimeException failure = null;
        try {
            while (true) {
                final long rowsBefore = rows;
                final int batchesBefore = batches;
                current = new ChunkKeySweep.Progress(
                    () -> {
                        String why = stopWhy(job, credential);
                        if (why != null) {
                            stopReason.set(why);
                        }
                        return why != null;
                    },
                    p -> job.progress(batchesBefore + p.batches(), rowsBefore + p.rowsSwept(), p.remaining()),
                    countStage);
                ChunkKeySweep.Applied a = sweep.apply(tenant, plan, accepted, only, batchSize, maxBatches,
                    Duration.ofSeconds(budgetSeconds), resume, current);
                calls++;
                rows += a.rowsSwept();
                batches += a.batches();
                if (calls == 1) {
                    firstBatchMs = a.firstBatchMs();
                }
                last = a;
                job.progress(batches, rows, a.remainingRows());
                if (a.done()) {
                    break;
                }
                if (current.stopped()) {
                    stoppedByRequest = true;
                    break;
                }
                stalled = a.rowsSwept() == 0 ? stalled + 1 : 0;
                if (stalled >= JOB_STALL_LIMIT) {
                    stalledOut = true;
                    break;
                }
                resume = a.resume();
            }
            completed = true;
        } catch (ChunkKeysSweepJobs.Stopped stopped) {
            // Told to stop at a stage of call 1's count: nothing was swept, and the count did not finish.
            stoppedByRequest = true;
            stopReason.set(stopped.reason());
            completed = true;
        } catch (RuntimeException e) {
            failure = e;
        } finally {
            // The rows of the call that did not finish: its batches 1..N-1 committed. An Error skips the catch and
            // still lands here with completed false: a failed outcome row, never a "finished" one with empty counts.
            sweptTotal = rows + (!completed && current != null ? current.rowsSwept() : 0);
            batchesTotal = batches + (!completed && current != null ? current.batches() : 0);
            if (completed) {
                counts.put("rows_swept", rows);
                counts.put("batches", batches);
                counts.put("calls", calls);
                counts.put("done", last != null && last.done());
                counts.put("remaining_rows", last == null ? null : last.remainingRows());
                counts.put("locked_skipped_rows", last == null ? 0L : last.lockedSkippedRows());
                counts.put("blocked_collections", last == null ? 0 : last.blocked().size());
                if (stoppedByRequest) {
                    counts.put("stopped", stopReason.get());
                    counts.put("cancelled", "cancelled".equals(stopReason.get()));
                }
                if (stalledOut) {
                    counts.put("stalled", true);
                }
            } else {
                counts.put("rows_swept", sweptTotal);
                counts.put("batches", batchesTotal);
                counts.put("calls", calls);
                if (failure instanceof ChunkKeySweep.PreconditionRefused refused) {
                    counts.put("blocking", refused.report().blocking());
                }
            }
            if (trail != null && !jobs.evicted(job.id())) {
                // Never throws: a failure to write the outcome is reported to the caller, it does not hide the work.
                trail.outcome(counts, failure != null || completed ? failure
                    : new IllegalStateException("the sweep did not complete"));
            }
        }

        if (failure != null) {
            if (failure instanceof ChunkKeySweep.PreconditionRefused refused) {
                Map<String, Object> refusal = preconditionBody(refused);
                if (trail != null) {
                    refusal.put("audit", trail.body());
                }
                return new ChunkKeysSweepJobs.Outcome(409, refusal);
            }
            if (HttpUtil.isPoolExhausted(failure)) {
                log.warn("event=chunk_keys_admin_pool_exhausted tenant={} dry_run=false async=true rows_swept={} error={}",
                    tenant, sweptTotal, failure.getMessage());
                Map<String, Object> busy = new LinkedHashMap<>();
                busy.put("error", "database connection pool exhausted, retry");
                busy.put("rows_swept", sweptTotal);
                busy.put("rows_changed", sweptTotal > 0);
                return new ChunkKeysSweepJobs.Outcome(503, busy);
            }
            if (failure instanceof IllegalArgumentException && sweptTotal == 0) {
                return new ChunkKeysSweepJobs.Outcome(400,
                    new LinkedHashMap<>(Map.of("error", String.valueOf(failure.getMessage()))));
            }
            log.error("event=retire_keys_sweep_failed tenant={} caller_tenant={} rows_swept={} batches={} async=true error={}",
                tenant, callerTenant, sweptTotal, batchesTotal, failure.getMessage(), failure);
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("tenant", tenant);
            err.put("error", "the sweep failed after " + sweptTotal + " rows in " + batchesTotal
                + " batches: " + failure.getClass().getSimpleName() + "; the rows counted were committed and are "
                + "not undone; re-run the same command, the sweep takes up where the rows left are");
            err.put("reason", "sweep_failed");
            err.put("dry_run", false);
            err.put("rows_swept", sweptTotal);
            err.put("batches", batchesTotal);
            err.put("rows_changed", sweptTotal > 0);
            if (trail != null) {
                err.put("audit", trail.body());
            }
            return new ChunkKeysSweepJobs.Outcome(500, err);
        }

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tenant", tenant);
        out.put("dry_run", false);
        out.put("rows_swept", rows);
        out.put("batches", batches);
        out.put("calls", calls);
        out.put("done", last != null && last.done());
        out.put("remaining_rows", last == null ? null : last.remainingRows());
        out.put("locked_skipped_rows", last == null ? 0L : last.lockedSkippedRows());
        out.put("first_batch_ms", firstBatchMs);
        out.put("elapsed_ms", Duration.ofNanos(System.nanoTime() - t0).toMillis());
        out.put("blocked_collections", last == null ? List.of() : blockedList(last.blocked()));
        out.put("resume", null);
        out.put("resume_ignored", false);
        if (stoppedByRequest) {
            out.put("stopped", stopReason.get());
            out.put("cancelled", "cancelled".equals(stopReason.get()));
        }
        if (stalledOut) {
            out.put("stalled", true);
        }
        if (trail != null) {
            out.put("audit", trail.body());
            if (trail.outcomeFailed) {
                out.put("error", "the sweep ran but its outcome audit row could not be written; this call's counts "
                    + "are in this answer");
                out.put("reason", "audit_write_failed");
                out.put("rows_changed", rows > 0);
                return new ChunkKeysSweepJobs.Outcome(500, out);
            }
        }
        return new ChunkKeysSweepJobs.Outcome(200, out);
    }

    /**
     * Why an apply job should stop at its next boundary, or null. The starter's credential is looked up first: one
     * that no longer resolves (revoked, or past its expiry) stops the job like a cancel ({@code credential_revoked}),
     * so a job does not outlive the authority it was started under. Then the job's own reasons (cancel, the cap, a
     * tenant reset).
     */
    private String stopWhy(ChunkKeysSweepJobs.Job job, String credential) {
        if (credential != null && !credentialLive.test(credential)) {
            job.stopFor("credential_revoked");
        }
        return job.stopReason();
    }

    /**
     * {@code GET /v1/admin/chunk-keys/sweep/jobs/{id}}: 200 with {@code {job_id, tenant, kind, state, stage,
     * elapsed_ms}} and, for an apply, {@code batches}, {@code rows_swept} and {@code remaining_rows}; once the job has
     * ended also {@code http_status} and {@code body}, the status and body the synchronous call would have answered (a
     * client treats a non-200 {@code http_status} as it would that answer). 404 for an id the engine does not hold, and
     * for one another credential started: it learns nothing about other callers' jobs.
     *
     * <p>{@code POST .../{id}/cancel} (the credential that started the job) asks a running apply to stop at its next
     * batch boundary and answers the job as a poll does, with {@code cancel_accepted} (false when the job had ended).
     * A dry run is not cancellable (409 {@code sweep_job_not_cancellable}): it writes nothing and ends by itself.
     */
    private void handleJob(HttpExchange ex, String callerTenant, String id, boolean cancel) throws IOException {
        // The answer is one moment's state: never cached, found or not.
        noStore(ex);
        String scopeName = RequestContext.scope();
        if (!TokenStore.SCOPE_ROOT.equals(scopeName) && !TokenStore.SCOPE_TENANT.equals(scopeName)) {
            HttpUtil.send(ex, 403, json(Map.of("error",
                "the sweep needs a tenant or root credential, not scope " + scopeName)));
            return;
        }
        ChunkKeysSweepJobs.Job job = id.isEmpty() || id.contains("/") || id.contains("..") ? null : jobs.find(id);
        if (job == null || !job.startedBy(callerTenant, RequestContext.isOperator())) {
            HttpUtil.send(ex, 404, json(Map.of("error", "no such sweep job on this engine (it may have expired, "
                + "or the engine restarted): start the command again", "reason", "sweep_job_not_found")));
            return;
        }
        if (!cancel) {
            HttpUtil.send(ex, 200, json(jobBody(job, true)));
            return;
        }
        if (job.kind() != ChunkKeysSweepJobs.Kind.APPLY) {
            HttpUtil.send(ex, 409, json(Map.of("error", "a dry run writes nothing and cannot be cancelled; it ends by "
                + "itself", "reason", "sweep_job_not_cancellable", "job_id", job.id())));
            return;
        }
        boolean accepted = job.requestCancel();
        log.info("event=retire_keys_job_cancel job={} tenant={} caller_tenant={} accepted={}", job.id(), job.tenant(),
            callerTenant, accepted);
        Map<String, Object> m = jobBody(job, true);
        m.put("cancel_accepted", accepted);
        if (accepted && RequestContext.isOperator()) {
            // A root credential's sweep is recorded in gc_audit; so is the root credential that stopped it. The cancel
            // is already in force: a sink that cannot take the row is reported, it does not undo the stop.
            m.put("cancel_audit_id", recordCancel(job, callerTenant));
        }
        HttpUtil.send(ex, 200, json(m));
    }

    /** The gc_audit row naming the root credential that cancelled {@code job}; its id, or null when it was not written. */
    private Long recordCancel(ChunkKeysSweepJobs.Job job, String callerTenant) {
        Audit audit = auditSink.get();
        String hash = RequestContext.credentialHash();
        String actor = "root:" + (hash == null ? "unknown" : hash.substring(0, Math.min(16, hash.length())));
        if (audit == null) {
            log.error("event=retire_keys_cancel_audit_failed job={} tenant={} actor={} error=no audit sink", job.id(),
                job.tenant(), actor);
            return null;
        }
        Map<String, Object> details = new LinkedHashMap<>();
        details.put("phase", "cancel_requested");
        details.put("mode", "apply");
        details.put("target_tenant", job.tenant());
        details.put("caller_tenant", callerTenant);
        details.put("scope", RequestContext.scope());
        details.put("job_id", job.id());
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("operation", AUDIT_OPERATION);
        row.put("collection", "");
        row.put("actor", actor);
        row.put("dry_run", false);
        row.put("details", details);
        try {
            return audit.record(job.tenant(), row);
        } catch (RuntimeException e) {
            log.error("event=retire_keys_cancel_audit_failed job={} tenant={} actor={} error={}", job.id(), job.tenant(),
                actor, e.getMessage(), e);
            return null;
        }
    }

    private Map<String, Object> jobBody(ChunkKeysSweepJobs.Job job, boolean withOutcome) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("job_id", job.id());
        m.put("tenant", job.tenant());
        m.put("kind", job.kind().wire());
        m.put("state", job.state().wire());
        m.put("stage", job.stage());
        m.put("elapsed_ms", job.elapsedMs(jobs.nowMs()));
        if (job.kind() == ChunkKeysSweepJobs.Kind.APPLY) {
            m.put("batches", job.batches());
            m.put("rows_swept", job.rowsSwept());
            m.put("remaining_rows", job.remaining() < 0 ? null : job.remaining());
        }
        if (job.state() == ChunkKeysSweepJobs.State.RUNNING) {
            String stopping = job.stopReason();
            if (stopping != null) {
                m.put("stopping", stopping);
            }
        }
        ChunkKeysSweepJobs.Outcome outcome = job.outcome();
        if (withOutcome && outcome != null) {
            m.put("http_status", outcome.httpStatus());
            m.put("body", outcome.body());
        }
        return m;
    }

    private static Map<String, Object> preconditionBody(ChunkKeySweep.PreconditionRefused e) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("error", e.getMessage());
        body.put("reason", "sweep_preconditions_not_met");
        body.put("blocking", e.report().blocking());
        body.put("report", dryRunBody(e.report()));
        return body;
    }

    /** The {@code tenant} field of the request: absent is null; present it must be a non-blank string. */
    private static String namedTenant(Map<String, Object> body) {
        Object v = body.get("tenant");
        if (v == null) {
            return null;
        }
        if (!(v instanceof String s) || s.isBlank()) {
            throw new IllegalArgumentException("'tenant' must be a non-blank string naming the tenant to sweep");
        }
        return s;
    }

    /** The optional {@code operator} label: who the person behind the shared root credential is. */
    private static String operatorLabel(Map<String, Object> body) {
        Object v = body.get("operator");
        if (v == null) {
            return null;
        }
        if (!(v instanceof String s) || s.isBlank() || s.length() > MAX_OPERATOR_LABEL
                || s.chars().anyMatch(Character::isISOControl)) {
            throw new IllegalArgumentException("'operator' must be a printable string of at most "
                + MAX_OPERATOR_LABEL + " characters naming who runs the sweep");
        }
        return s.strip();
    }

    /**
     * The tenants a root credential may target: the default tenant, a tenant that holds a {@code service_tokens} row
     * (a revoked or expired row still counts), or a tenant that holds chunk rows without one (a data-only tenant
     * whose tokens aged out, e.g.). A name with a control character is never registered; the wildcard is refused.
     * The chunk-row test is a tenant-scoped existence probe ({@link ChunkKeySweep#hasChunkRows}: stops at the first
     * row, under a short statement bound, reads no content), exact on the tenant string, so a case or whitespace
     * variant of a real tenant holds none. It is the ONE statement of a root sweep that runs before the intent row:
     * the registry check comes first so that audit rows are only ever written inside a registered tenant.
     */
    private boolean registered(String tenant) {
        if (TenantConstants.BOOTSTRAP_ANY_TENANT.equals(tenant) || tenant.chars().anyMatch(Character::isISOControl)) {
            return false;
        }
        return TenantConstants.DEFAULT_TENANT.equals(tenant) || tenants.get().contains(tenant)
            || sweep().hasChunkRows(tenant);
    }

    /**
     * The gc_audit rows of one root sweep call, both in the TARGET tenant: an intent row before the first read
     * ({@code phase: started}, the request: mode, accept map, batch size, resumed, operator label) and an outcome row
     * after the work ({@code finished}, {@code refused} or {@code failed}, with the counts; a failed call carries the
     * partial counts of the batches that did commit). The actor is a prefix of the credential's hash, never the secret
     * and never the whole hash; one shared root token names no person, hence the optional {@code operator} label.
     */
    private final class Trail {
        private final Audit audit;
        private final String target;
        private final String callerTenant;
        private final String collection;
        private final boolean dryRun;
        private final Map<String, Long> accepted;
        private final int batchSize;
        private final boolean resumed;
        private final String operatorLabel;
        private final String actor;
        /** The credential's scope, read on the request thread: a job writes its outcome row on another thread. */
        private final String scope = RequestContext.scope();
        private long intentId = -1;
        private long outcomeId = -1;
        boolean outcomeFailed;

        Trail(Audit audit, String target, String callerTenant, String collection, boolean dryRun, Map<String, Long> accepted,
              int batchSize, boolean resumed, String operatorLabel) {
            this.audit = audit;
            this.target = target;
            this.callerTenant = callerTenant;
            this.collection = collection;
            this.dryRun = dryRun;
            this.accepted = accepted;
            this.batchSize = batchSize;
            this.resumed = resumed;
            this.operatorLabel = operatorLabel;
            String hash = RequestContext.credentialHash();
            this.actor = "root:" + (hash == null ? "unknown" : hash.substring(0, Math.min(16, hash.length())));
        }

        void intent() {
            Map<String, Object> details = details("started");
            details.put("accept", new LinkedHashMap<>(accepted));
            details.put("batch_size", batchSize);
            details.put("resumed", resumed);
            if (operatorLabel != null) {
                details.put("operator", operatorLabel);
            }
            intentId = write(details);
        }

        /** Never throws; {@link #outcomeFailed} says whether the row went in. */
        void outcome(Map<String, Object> counts, RuntimeException failure) {
            String phase = failure == null ? "finished"
                : failure instanceof ChunkKeySweep.PreconditionRefused ? "refused" : "failed";
            Map<String, Object> details = details(phase);
            details.put("intent_audit_id", intentId);
            details.put("counts", counts);
            if (failure != null) {
                // The class and a code, never the message: it can carry SQL or row detail a tenant credential can read
                // back through gc_audit/list; the full text is in the engine log.
                details.put("failure", failure.getClass().getSimpleName());
            }
            if (operatorLabel != null) {
                details.put("operator", operatorLabel);
            }
            try {
                outcomeId = write(details);
            } catch (RuntimeException e) {
                outcomeFailed = true;
                log.error("event=retire_keys_audit_failed tenant={} caller_tenant={} phase={} intent_id={} counts={} "
                        + "error={}", target, callerTenant, phase, intentId, counts, e.getMessage(), e);
            }
        }

        Map<String, Object> body() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("actor", actor);
            m.put("tenant", target);
            m.put("intent_id", intentId);
            m.put("outcome_id", outcomeFailed ? null : outcomeId);
            return m;
        }

        private Map<String, Object> details(String phase) {
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("phase", phase);
            details.put("mode", dryRun ? "dry-run" : "apply");
            details.put("target_tenant", target);
            details.put("caller_tenant", callerTenant);
            details.put("scope", scope);
            return details;
        }

        private long write(Map<String, Object> details) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("operation", AUDIT_OPERATION);
            row.put("collection", collection == null ? "" : collection);
            row.put("actor", actor);
            row.put("dry_run", dryRun);
            row.put("details", details);
            return audit.record(target, row);
        }
    }

    static Map<String, Object> dryRunBody(ChunkKeySweep.DryRun r) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tenant", r.tenant());
        out.put("collections", collections(r.collections()));
        Map<String, Object> totals = new LinkedHashMap<>();
        totals.put("retired_key_rows", r.retiredRows());
        totals.put("sweepable_rows", r.sweepableRows());
        totals.put("blocked_rows", r.blockedRows());
        totals.put("wrong_width_rows", r.wrongWidthRows());
        out.put("totals", totals);
        out.put("preconditions", new LinkedHashMap<>(r.preconditions()));
        out.put("precondition_details", r.details());
        out.put("acceptable_residues", ChunkKeySweep.ACCEPTABLE);
        out.put("accepted", new LinkedHashMap<>(r.accepted()));
        List<Map<String, Object>> blockingDetail = new ArrayList<>();
        for (String name : r.blocking()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("name", name);
            m.put("count", r.preconditions().getOrDefault(name, 0L));
            m.put("accepted", r.accepted().get(name));
            blockingDetail.add(m);
        }
        out.put("blocking", r.blocking());
        out.put("blocking_detail", blockingDetail);
        out.put("applicable", r.blocking().isEmpty());
        out.put("batch_size", r.batchSize());
        if (r.samples().isEmpty()) {
            out.put("batch_cost", null);
        } else {
            Map<String, Object> cost = new LinkedHashMap<>();
            List<Map<String, Object>> samples = new ArrayList<>();
            long selectTotal = 0;
            for (var s : r.samples()) {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("collection", s.collection());
                m.put("rows", s.rows());
                m.put("select_ms", s.selectMs());
                samples.add(m);
                selectTotal += s.selectMs();
            }
            long meanSelectMs = selectTotal / r.samples().size();
            long batches = r.batchSize() == 0 ? 0 : (r.sweepableRows() + r.batchSize() - 1) / r.batchSize();
            cost.put("samples", samples);
            cost.put("select_ms", meanSelectMs);
            cost.put("update_ms", null);
            cost.put("measures", "the batch SELECT only; nothing was locked, updated or rolled back");
            cost.put("projected_seconds", batches * meanSelectMs / 1000.0);
            cost.put("projection_is_lower_bound", true);
            out.put("batch_cost", cost);
        }
        return out;
    }

    private static List<Map<String, Object>> collections(List<ChunkKeySweep.CollectionCount> cs) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (var c : cs) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("collection", c.collection());
            m.put("retired_key_rows", c.retiredRows());
            m.put("wrong_width_rows", c.wrongWidthRows());
            m.put("sweepable_rows", c.sweepableRows());
            m.put("legacy_unmanifested", c.legacyUnmanifested());
            m.put("blocked", c.blockedReason());
            out.add(m);
        }
        return out;
    }

    private static List<Map<String, Object>> blockedList(List<ChunkKeySweep.Blocked> blocked) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (var b : blocked) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("collection", b.collection());
            m.put("blocked", b.reason());
            m.put("retired_key_rows", b.retiredRows());
            out.add(m);
        }
        return out;
    }

    private static Map<String, Object> resumeBody(ChunkKeySweep.Resume r) {
        Map<String, Object> m = new LinkedHashMap<>();
        if (r.cursor() == null) {
            m.put("cursor", null);
        } else {
            Map<String, Object> c = new LinkedHashMap<>();
            c.put("collection", r.cursor().collection());
            c.put("chash", r.cursor().chash());
            if (r.cursor().collectionId() != null) {
                c.put("collection_id", r.cursor().collectionId());   // from gate 3 (additive; I6's named list): the signature covers it, so the token must carry it back
            }
            m.put("cursor", c);
        }
        m.put("collections", r.collections());
        m.put("blocked", blockedList(r.blocked()));
        m.put("remaining", r.remaining());
        m.put("sig", r.sig());
        return m;
    }

    // ---- table-wide ---------------------------------------------------------------------------------------------

    private void handleConstraints(HttpExchange ex, boolean add) throws IOException {
        if (!RequestContext.isOperator()) {
            HttpUtil.send(ex, 403, json(Map.of("error",
                "operator privilege required: the constraint routes need the root token")));
            return;
        }
        ChunkConstraintAdmin admin = constraints == null ? null : constraints.get();
        if (admin == null) {
            HttpUtil.send(ex, 503, json(Map.of("error",
                "this engine has no admin connection bound for the chunk constraints")));
            return;
        }
        Map<String, Object> body = readBody(ex);
        ChunkKeyPlan plan = plan(body);

        // The authoritative look: every tenant with chunk rows, read on the admin session before any DDL. The probe
        // refuses a session that cannot see every row; and as a second line, a tenant-scoped count of each tenant the
        // engine knows is taken FIRST (a concurrent insert then only makes the probe larger) and the probe may not be
        // below it for any of them.
        Set<String> checked = new TreeSet<>();
        checked.add(TenantConstants.DEFAULT_TENANT);
        checked.addAll(tenants.get());
        Map<String, Long> scoped = new LinkedHashMap<>();
        for (String t : checked) {
            scoped.put(t, sweep().rowCount(t));
        }
        List<ChunkConstraintAdmin.TenantProbe> probe = admin.probe(plan);
        List<String> undercounted = undercounted(probe, scoped);
        if (!undercounted.isEmpty()) {
            throw new AdminDdlSession.Refused(503, "admin_probe_undercount",
                "the table-wide probe counted fewer chunk rows than a tenant-scoped count for tenant(s) "
                    + undercounted + ": the admin session is not reading every row, so no constraint check can be "
                    + "trusted. Nothing was changed; if rows were deleted while this ran, retry");
        }
        long rowsExamined = 0;
        for (var p : probe) {
            checked.add(p.tenant());
            rowsExamined += p.rows();
        }

        List<Map<String, Object>> offenders = new ArrayList<>();
        List<Map<String, Object>> leftBehind = new ArrayList<>();
        boolean anyUnswept = false;
        for (var p : probe) {
            Map<String, Object> row = new LinkedHashMap<>();
            if (add) {
                if (p.retiredRows() > 0) {
                    var cols = sweep().collectionsOf(p.tenant(), plan);
                    long seen = cols.stream().mapToLong(ChunkKeySweep.CollectionCount::retiredRows).sum();
                    long sweepable = cols.stream().mapToLong(ChunkKeySweep.CollectionCount::sweepableRows).sum();
                    if (sweepable > 0) {
                        row.put("unswept_rows", sweepable);
                        anyUnswept = true;
                    }
                    if (seen != p.retiredRows()) {
                        // The probe and the tenant-scoped view disagree: rows the sweep cannot account for.
                        row.put("unaccounted_rows", Math.abs(p.retiredRows() - seen));
                    }
                    List<Map<String, Object>> blocked = new ArrayList<>();
                    for (var c : cols) {
                        if (c.blocked()) {
                            Map<String, Object> m = new LinkedHashMap<>();
                            m.put("collection", c.collection());
                            m.put("retired_key_rows", c.retiredRows() - c.wrongWidthRows());
                            m.put("blocked", c.blockedReason());
                            blocked.add(m);
                        }
                    }
                    if (!blocked.isEmpty()) {
                        Map<String, Object> lb = new LinkedHashMap<>();
                        lb.put("tenant", p.tenant());
                        lb.put("blocked_collections", blocked);
                        leftBehind.add(lb);
                    }
                }
            } else if (p.retiredRows() > 0) {
                row.put("retired_key_rows", p.retiredRows());
            }
            if (p.hashMismatch() > 0) {
                row.put("chunk_text_hash_mismatch", p.hashMismatch());
            }
            if (p.modelMismatch() > 0) {
                row.put("embedding_model_mismatch", p.modelMismatch());
            }
            if (p.wrongWidth() > 0) {
                row.put("wrong_width_rows", p.wrongWidth());
            }
            if (p.quarantineBreach() > 0) {
                row.put("quarantine_implication_violations", p.quarantineBreach());
            }
            if (!row.isEmpty()) {
                Map<String, Object> named = new LinkedHashMap<>();
                named.put("tenant", p.tenant());
                named.putAll(row);
                offenders.add(named);
            }
        }
        if (!offenders.isEmpty()) {
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("error", "refused: tenant(s) "
                + offenders.stream().map(o -> String.valueOf(o.get("tenant"))).toList()
                + (add ? " are not ready for the constraints" : " still break a constraint"));
            out.put("reason", add && anyUnswept ? "tenant_unswept" : "tenant_violates_constraint");
            out.put("tenants", offenders);
            out.put("tenants_checked", new ArrayList<>(checked));
            out.put("table_rows_examined", rowsExamined);
            HttpUtil.send(ex, 409, json(out));
            return;
        }
        List<ChunkConstraintAdmin.Action> actions = add
            ? admin.add(plan, Boolean.TRUE.equals(body.get("replace"))) : admin.validate();
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tenants_checked", new ArrayList<>(checked));
        out.put("table_rows_examined", rowsExamined);
        if (add) {
            out.put("left_behind", leftBehind);
        }
        List<Map<String, Object>> list = new ArrayList<>();
        for (var a : actions) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("name", a.name());
            m.put("action", a.action());
            if (a.after() != null) {
                m.put("present", a.after().present());
                m.put("validated", a.after().validated());
                m.put("definition", a.after().definition());
            }
            if (a.warning() != null) {
                m.put("warning", a.warning());
            }
            if (a.expectedDefinition() != null) {
                m.put("expected_definition", a.expectedDefinition());
            }
            list.add(m);
        }
        out.put("constraints", list);
        HttpUtil.send(ex, 200, json(out));
    }

    /** The tenants whose probe row count is below their tenant-scoped count (a tenant the probe omits counts 0). */
    static List<String> undercounted(List<ChunkConstraintAdmin.TenantProbe> probe, Map<String, Long> scoped) {
        Map<String, Long> seen = new TreeMap<>();
        for (var p : probe) {
            seen.merge(p.tenant(), p.rows(), Long::sum);
        }
        return undercounted(seen, scoped);
    }

    /**
     * The same comparison over the table-wide counts per tenant ({@code seen}); shared with the catalog TTL CHECK
     * routes (nexus-6pfgb.44), which count a different table.
     */
    static List<String> undercounted(Map<String, Long> seen, Map<String, Long> scoped) {
        List<String> out = new ArrayList<>();
        for (var e : scoped.entrySet()) {
            if (seen.getOrDefault(e.getKey(), 0L) < e.getValue()) {
                out.add(e.getKey());
            }
        }
        return out;
    }

    // ---- request parsing ----------------------------------------------------------------------------------------

    private static Map<String, Object> readBody(HttpExchange ex) throws IOException {
        byte[] bytes = ex.getRequestBody().readAllBytes();
        if (bytes.length == 0) {
            throw new IllegalArgumentException("request body is required");
        }
        return MAPPER.readValue(bytes, MAP_TYPE);
    }

    private static ChunkKeyPlan plan(Map<String, Object> body) {
        return ChunkKeyPlan.of(stringList(body, "allowed_keys", true), stringList(body, "bypass_prefixes", true),
            stringList(body, "quarantine_implies", true));
    }

    /** {@code "accept": {"NAME": N}}: each name an acceptable residue, each N a non-negative integer. */
    private static Map<String, Long> accepted(Map<String, Object> body) {
        Object v = body.get("accept");
        Map<String, Long> out = new TreeMap<>();
        if (v == null) {
            return out;
        }
        if (!(v instanceof Map<?, ?> raw)) {
            throw new IllegalArgumentException("'accept' must be an object of residue name to the number of rows "
                + "accepted, e.g. {\"keyless_notes\": 3}");
        }
        for (Map.Entry<?, ?> e : raw.entrySet()) {
            String name = String.valueOf(e.getKey());
            if (!ChunkKeySweep.ACCEPTABLE.contains(name)) {
                throw new IllegalArgumentException("accept names " + name + ", which is not an acceptable residue ("
                    + ChunkKeySweep.ACCEPTABLE + ")");
            }
            if (!(e.getValue() instanceof Number n) || n.longValue() < 0 || n.doubleValue() != n.longValue()) {
                throw new IllegalArgumentException("accept." + name + " must be a non-negative integer (the rows "
                    + "accepted)");
            }
            out.put(name, n.longValue());
        }
        return out;
    }

    private static ChunkKeySweep.Resume resume(Map<String, Object> body) {
        Object v = body.get("resume");
        if (v == null) {
            return null;
        }
        if (!(v instanceof Map<?, ?> m)) {
            throw new IllegalArgumentException("'resume' must be the object a previous apply call returned");
        }
        @SuppressWarnings("unchecked")
        Map<String, Object> r = (Map<String, Object>) m;
        ChunkKeySweep.Cursor cursor = null;
        Object c = r.get("cursor");
        if (c != null) {
            if (!(c instanceof Map<?, ?> cm) || !(cm.get("collection") instanceof String col)
                    || !(cm.get("chash") instanceof String hash) || hash.length() != 64 || !isHex(hash)) {
                throw new IllegalArgumentException("resume.cursor must be {collection, chash} with a 64-hex chash");
            }
            Long cursorId = null;
            if (cm.get("collection_id") != null) {
                if (!(cm.get("collection_id") instanceof Number idn) || idn.longValue() < 0 || idn.doubleValue() != idn.longValue()) {
                    throw new IllegalArgumentException("resume.cursor.collection_id must be a non-negative integer");
                }
                cursorId = idn.longValue();
            }
            cursor = new ChunkKeySweep.Cursor(col, hash, cursorId);
        }
        List<String> collections = stringList(r, "collections", true);
        List<ChunkKeySweep.Blocked> blocked = new ArrayList<>();
        if (r.get("blocked") instanceof List<?> bl) {
            for (Object o : bl) {
                if (!(o instanceof Map<?, ?> bm) || !(bm.get("collection") instanceof String col)) {
                    throw new IllegalArgumentException("resume.blocked must hold {collection, blocked, retired_key_rows}");
                }
                String reason = bm.get("blocked") instanceof String s ? s : "";
                long rows = bm.get("retired_key_rows") instanceof Number n ? n.longValue() : 0L;
                blocked.add(new ChunkKeySweep.Blocked(col, reason, rows));
            }
        }
        long remaining = r.get("remaining") instanceof Number n ? n.longValue() : 0L;
        String sig = r.get("sig") instanceof String s ? s : null;
        return new ChunkKeySweep.Resume(cursor, collections, blocked, remaining, sig);
    }

    private static boolean isHex(String s) {
        try {
            HexFormat.of().parseHex(s);
            return true;
        } catch (IllegalArgumentException e) {
            return false;
        }
    }

    private static List<String> stringList(Map<String, Object> body, String field, boolean required) {
        Object v = body.get(field);
        if (v == null) {
            if (required) {
                throw new IllegalArgumentException("'" + field + "' is required");
            }
            return List.of();
        }
        if (!(v instanceof List<?> raw)) {
            throw new IllegalArgumentException("'" + field + "' must be an array of strings");
        }
        List<String> out = new ArrayList<>();
        for (Object o : raw) {
            if (!(o instanceof String s)) {
                throw new IllegalArgumentException("'" + field + "' must hold only strings");
            }
            out.add(s);
        }
        return out;
    }

    private static int intField(Map<String, Object> body, String field, int dflt, int lo, int hi) {
        Object v = body.get(field);
        if (v == null) {
            return dflt;
        }
        if (!(v instanceof Integer i)) {
            throw new IllegalArgumentException("'" + field + "' must be an integer");
        }
        return Math.max(lo, Math.min(hi, i));
    }

    private static String json(Object value) throws IOException {
        return MAPPER.writeValueAsString(value);
    }
}
