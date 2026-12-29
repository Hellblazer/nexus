// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.vectors.EmbedActivitySnapshot;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.OwnerlessWriteActivity;
import dev.nexus.service.vectors.OwnerlessWritePolicy;
import dev.nexus.service.vectors.RacedEmbedActivity;
import dev.nexus.service.vectors.SuppliedVectorMismatchActivity;

import java.io.IOException;
import java.util.Map;
import java.util.function.Supplier;
import dev.nexus.service.db.AspectQueueDrain;

/**
 * GET /v1/status — bead nexus-s71lr, deliverable 2. Live embed-activity counters
 * so a client can poll "is the engine still embedding, or has it hung?" without
 * tailing logs — the wire-level twin of the {@code event=bge768_embed_progress}
 * / {@code event=embed_progress} log lines. No authentication required, same
 * posture as {@link HealthHandler} / {@link VersionHandler}: this is operational
 * telemetry, not user data, and crosses no trust boundary the log lines
 * themselves don't already cross.
 *
 * <p>Additive: a NEW route, no existing endpoint's shape changed. See
 * {@code docs/wire-contract-pending.md}'s nexus-s71lr entry.
 *
 * <p>Returns 200:
 * <pre>{"embedding_mode":"onnx-local",
 *  "local_embed_activity":{"active":true,"chunks_done_total":1024,
 *    "sub_batches_total":64,"last_chunks_per_sec":7.7,
 *    "last_activity_age_ms":230,"queue_depth":0,"thread_width":4,
 *    "deadline_aborts_total":0,"admission_refusals_total":0},
 *  "embedder_activity":{"bge-base-en-v15-768":{...same shape...}},
 *  "raced_embeds_total":0,
 *  "supplied_vector_mismatches_total":0,
 *  "process_start_time":"2026-09-12T09:00:00Z"}</pre>
 *
 * <p>{@code reaper} (RDR-192 Phase 3 gate S5, bead nexus-wbfpw.56, ADDITIVE) is the engine reaper's liveness:
 * {@code {"enabled":true,"interval_seconds":3600,"wall_clock_budget_seconds":600,"last_completed_pass_at":"2026-10-02T07:00:00Z"|null,
 * "failed_passes_total":0,"last_pass":{"tenants_visited":3,"tenants_errored":0,"tenants_refused":0,"tenants_empty":1}|null}}, or
 * {@code {"enabled":false}} when no reaper is scheduled in this process. {@code last_pass} says what the last completed
 * pass did with its tenants, because a pass completes whatever they did; {@code tenants_empty} (nexus-wbfpw.73,
 * ADDITIVE, last key) counts the visited tenants that held no chunk, which a client subtracts from {@code tenants_visited}
 * before judging whether the pass worked on anything. See {@link ReaperStatus}.
 *
 * <p>{@code supplied_vector_mismatches_total} (RDR-223 P1.5, bead nexus-z0o2p.6, ADDITIVE) is
 * a process-wide, lifetime counter (see {@link SuppliedVectorMismatchActivity}) of client-supplied
 * vectors the combined write routes did not store because the chash already had a stored vector
 * for the same text and the two differed. Top-level for the same reason as {@code
 * raced_embeds_total}: it has no embedder dimension.
 *
 * <p>{@code raced_embeds_total} (RDR-222 Phase 0, bead nexus-ulrjq, ADDITIVE) is a
 * process-wide, lifetime counter (see {@link RacedEmbedActivity}) of chashes a
 * write's existence partition found ABSENT that another concurrent writer had
 * already committed by the time this write's own INSERT ran — a duplicate embed
 * (RDR-181's existence-check-then-embed window). Deliberately a TOP-LEVEL field,
 * not folded into {@code local_embed_activity}/{@code embedder_activity}: unlike
 * every field in those two shapes, it has no embedder dimension — it is a
 * DB-write-layer count, identical across every embedder, so nesting it per
 * embedder would misrepresent it as per-embedder data. It counts the raced embeds of
 * COMMITTED writes only (see {@link RacedEmbedActivity}'s "When it counts").
 *
 * <p>{@code process_start_time} (RDR-222 Phase 0 fix round, bead nexus-ulrjq,
 * critic #2, ADDITIVE) is the SAME value {@code /version}'s field of the same
 * name reports ({@link VersionHandler#appendProcessUptimeFields}, nexus-904y8) —
 * reused verbatim, never a second {@code System.currentTimeMillis()} sample at
 * this handler's own construction, so the two routes never disagree about when
 * the process started. Answers the restart-fragility gap a window reader of
 * {@code raced_embeds_total} otherwise has no way to close: a counter that reads
 * lower on a later poll, or resets to a small number, is indistinguishable from
 * "nothing raced in this window" unless the reader can also see that the process
 * restarted between the two reads.
 *
 * <p>{@code deadline_aborts_total} (nexus-8hdg9 phases 3/4, ADDITIVE, in
 * every entry of both shapes) counts embed calls the embedder aborted at a
 * cooperative request-deadline check point. The throughput A/B gate reads it
 * and requires ZERO on a healthy run.
 *
 * <p>{@code admission_refusals_total} (nexus-u2mlh.2, ADDITIVE, in every entry
 * of both shapes) counts embed calls refused before queueing because the
 * batches already waiting made the request's deadline unreachable. Only the
 * CCE embedder refuses; every other embedder reports 0.
 *
 * <p>{@code embedding_mode} mirrors {@code /version}'s field (via the SAME
 * {@link EmbedderRouter#modeName()}) so a caller does not need a second probe
 * to know which posture it is reading.
 *
 * <p>{@code local_embed_activity} is the ORIGINAL (deliverable 2) field:
 * {@code null} when bge is not built (Voyage-only) or when no local admission-gate-wired
 * embedder is supplied — never a fabricated value. Kept unchanged for any
 * caller already reading it.
 *
 * <p>{@code embedder_activity} (bead nexus-s71lr pass 3, ADDITIVE — see the
 * updated docs/wire-contract-pending.md entry) is a map keyed by each
 * embedder's own {@link dev.nexus.service.vectors.Embedder#modelToken()},
 * covering EVERY embedder {@code embedderRouter} dispatches to — bge768 when
 * built (redundant with {@code local_embed_activity} but included for
 * uniformity) AND, the majority posture this pass closes, the Voyage family's
 * voyage-code-3 / voyage-context-3 / voyage-3 when a key is present. An embedder that does not
 * track activity (the MiniLM parity-test embedder, test fakes) is simply absent
 * from the map, never reported with a fabricated value. Empty {@code {}}
 * when {@code embedderRouter} is null or reports nothing.
 *
 * <p>{@code embedding_profile}, {@code reranker} and {@code embedding_degraded} (RDR-210 Phase 2 Step 4,
 * bead nexus-un7vj, ADDITIVE, after {@code embedder_activity}; see {@link EmbedPosture}) say which family
 * new collections get, which reranker serves search, and what a choice the boot cannot serve is missing.
 * Omitted when no posture is bound. {@code local_embed_activity} is non-null whenever bge is built.
 */
public final class StatusHandler implements HttpHandler {

    private final EmbedderRouter embedderRouter;   // nullable — mode "unknown"
    private final Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier; // nullable
    private final long processStartMillis;
    private final OwnerlessWritePolicy ownerlessWritePolicy;   // nullable — mode field omitted
    private final Supplier<ReaperStatus> reaperStatus;          // nullable — "reaper" key omitted
    private final Supplier<Boolean> chunksTenantIsolationIntact; // nullable — key omitted
    private final Supplier<PerCollectionIndexes> perCollectionIndexes; // nullable — key omitted
    private final Supplier<ChunksLeafBloat> chunksLeafBloat;           // nullable — key omitted

    private volatile Supplier<EmbedPosture> embedPosture;              // nullable — keys omitted
    private volatile dev.nexus.service.vectors.ChunkKeyCheckPolicy chunkKeyCheckPolicy;   // nullable — key omitted

    /**
     * RDR-236 Phase 4 Step 2c (bead nexus-6pfgb.66), [additive]: bind the chunk-key allow-list's mode policy, so
     * {@code chunk_key_check_mode} is reported. Unbound omits the key; a client reads that as "cannot tell". A
     * setter, like {@link #embedPosture}, because the handler already has more constructor tiers than it needs.
     */
    public StatusHandler chunkKeyCheckPolicy(dev.nexus.service.vectors.ChunkKeyCheckPolicy policy) {
        this.chunkKeyCheckPolicy = policy;
        return this;
    }

    /**
     * RDR-210 Phase 2 Step 4 (bead nexus-un7vj), [additive]: bind the boot posture ({@link EmbedPosture}:
     * {@code embedding_profile}, {@code reranker}, {@code embedding_degraded}). Unbound, or a supplier that
     * returns null, omits the three keys; a client reads that as "cannot tell". A setter, not another
     * constructor tier, because the handler is built before the posture exists.
     */
    public StatusHandler embedPosture(Supplier<EmbedPosture> embedPosture) {
        this.embedPosture = embedPosture;
        return this;
    }

    private volatile Supplier<AspectQueueDrain.Result> aspectQueue;       // nullable — keys omitted

    /**
     * Bead nexus-hbnml, [additive]: the retired {@code aspect_extraction_queue} table as the engine-start drain
     * left it. {@code aspect_queue_table_present} (bool) and {@code aspect_queue_rows_retained} (the rows still in
     * it; {@code -1} when it is present and its rows could not be counted; {@code 0} otherwise), plus
     * {@code aspect_queue_rows_retained_reasons} (reason to count) when rows remain. Absent = an engine that
     * predates the field, or one whose drain has not run yet. A client must not read an absent key as zero.
     */
    public StatusHandler aspectQueue(Supplier<AspectQueueDrain.Result> aspectQueue) {
        this.aspectQueue = aspectQueue;
        return this;
    }

    private volatile Supplier<Boolean> collectionTupleIndex;               // nullable — key omitted

    /**
     * RDR-229 P3.8 (nexus-p2m1x.28), [additive]: {@code collection_tuple_index_present} (bool): whether the partial
     * UNIQUE index {@code catalog_collections_live_tuple_uq} on the collection registry exists. The changeset that
     * builds it waits for the re-own data move and for no duplicate live tuple, so {@code false} means it has not been
     * built yet, not that something failed. Absent = an engine that predates the field, or a probe that could not
     * run; a client must not read an absent key as false. One boolean, no tenant, collection or tuple text.
     */
    public StatusHandler collectionTupleIndex(Supplier<Boolean> collectionTupleIndex) {
        this.collectionTupleIndex = collectionTupleIndex;
        return this;
    }

    private volatile Supplier<String> reownMoveCompletedAt;                // nullable — key omitted

    /**
     * 8.7.1, [additive]: {@code reown_move_completed_at} (ISO-8601 UTC string, whole seconds): when the re-own data move
     * ({@code rdr229-reown-repo-stems-from-curator}) completed, beside {@code process_start_time}. The live-tuple unique index
     * ({@code collection_tuple_index_present}) waits for that move and builds at the first start after it, so a process that started after this
     * instant has restarted since the move completed, and an index still absent then did not build (a first boot starts before the move completes).
     * Absent = an engine that predates the field, a move that is open, failed or unregistered, or a read that could not run; a client must not read an
     * absent key as a time. One instant, no tenant, collection or move text.
     */
    public StatusHandler reownMoveCompletedAt(Supplier<String> reownMoveCompletedAt) {
        this.reownMoveCompletedAt = reownMoveCompletedAt;
        return this;
    }

    private volatile Supplier<Boolean> liveLabelIndex;                    // nullable — key omitted

    /**
     * RDR-229 P3.12 (nexus-p2m1x.32), [additive]: {@code live_label_index_present} (bool): whether the partial UNIQUE
     * index {@code idx_catalog_collections_live_label} on the collection registry (catalog-053-1) exists and is valid.
     * That changeset is {@code failOnError="false"}, so {@code false} means it never built (or was left invalid) on this
     * install. Absent = an engine that predates the field, or a probe that could not run; a client must not read an
     * absent key as false. One boolean, no tenant, collection or label text.
     */
    public StatusHandler liveLabelIndex(Supplier<Boolean> liveLabelIndex) {
        this.liveLabelIndex = liveLabelIndex;
        return this;
    }

    private volatile Supplier<Boolean> catalogEpoch;                      // nullable — key omitted

    /**
     * RDR-229 P3.11 (nexus-p2m1x.31), [additive]: {@code catalog_epoch_available} (bool): whether the engine's role can
     * read the cluster facts the catalog epoch is made of ({@code pg_control_system()}, {@code pg_control_checkpoint()}
     * and {@code pg_postmaster_start_time()}). {@code false} means the engine sends no {@code catalog_epoch}, so a client
     * keys its id cache by label. Absent = an engine that predates the field, or a probe that could not run; a client must
     * not read an absent key as false. One boolean, no tenant, collection or cluster value.
     */
    public StatusHandler catalogEpoch(Supplier<Boolean> catalogEpoch) {
        this.catalogEpoch = catalogEpoch;
        return this;
    }

    /**
     * The deploy setting read from {@code env}; null when its value is neither on nor off. The engine does not refuse to start on such a value
     * ({@code MoveArming.armRequired} throws, and the drop pass that reads it records the refusal), so the status route answers by leaving the key out.
     */
    private static Boolean armRequiredFromEnv(java.util.function.Function<String, String> env) {
        try {
            return dev.nexus.service.datamove.MoveArming.armRequired(env);
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    private volatile java.util.function.Function<String, String> environment = System::getenv;

    /** The environment the default reading of the arm setting uses (the process environment unless a test says otherwise). */
    public StatusHandler environment(java.util.function.Function<String, String> environment) {
        this.environment = environment;
        return this;
    }

    private volatile Supplier<Boolean> irreversibleMoveArmRequired = () -> armRequiredFromEnv(environment);   // default: the setting itself; null supplier or value: key omitted

    /**
     * RDR-229 P4.1 (nexus-p2m1x.35, plan K9), [additive]: {@code irreversible_move_arm_required} (bool): the engine's deploy setting
     * ({@code NX_IRREVERSIBLE_MOVE_ARM_REQUIRED}, {@code MoveArming}), true when an irreversible data move registers only after an operator has written an arm
     * row. The operator's runbook step 0 reads it from the running engine before the held arming changeset may ship. Default false (off means automatic). Absent = an
     * engine that predates the field; a client must not read an absent key as false. One boolean, no tenant, collection or move text.
     */
    public StatusHandler irreversibleMoveArmRequired(Supplier<Boolean> irreversibleMoveArmRequired) {
        this.irreversibleMoveArmRequired = irreversibleMoveArmRequired;
        return this;
    }

    private volatile Supplier<java.util.List<dev.nexus.service.BootWorkRegistry.Entry>> bootWork;   // null: always []

    /**
     * Bead nexus-f3yqd.3, [additive]: bind the source of {@code boot_work}, the heavy work this engine is doing, one
     * entry each: {@code id}, {@code what}, {@code started_at} (ISO-8601 UTC), {@code done}, {@code total},
     * {@code unit}, {@code safe_to_stop}, {@code on_stop} and {@code step} (null, or {@code what}, {@code done},
     * {@code total}, {@code unit}). Always present on an engine that carries it: an empty list is idle, so a client
     * tells "idle" from "an engine that predates the field" (no key). The engine sends no durations; the client
     * derives rate and time left. A {@code total} of null means "not known yet" (a producer that cannot
     * count its work up front sends no total until it can). Entries name no collection, tenant or index: this route
     * is unauthenticated (see {@link dev.nexus.service.vectors.PciReconciler#bootWork}). A supplier must answer from
     * memory ({@link dev.nexus.service.BootWorkRegistry#snapshot}), with no query per request. Unbound, the list is
     * empty.
     */
    public StatusHandler bootWork(Supplier<java.util.List<dev.nexus.service.BootWorkRegistry.Entry>> bootWork) {
        this.bootWork = bootWork;
        return this;
    }

    private volatile Supplier<String> rdr229Completion;   // null: key omitted

    /**
     * RDR-229 P3.1 (fix round A), [additive]: bind the source of {@code rdr229_completion}, the boot-time completion check's
     * state as one JSON object (gates, missing CHECKs, VALIDATEs that wait, the dangling-tombstone pre-flight; shape in
     * {@code CompletionStatusJson}). It is its own field and not a {@code boot_work} entry because it is not work in
     * progress. A supplier answers from memory; null, or a supplier that returns null (not read yet), omits the key, and a
     * client reads that as "not known".
     */
    public StatusHandler rdr229Completion(Supplier<String> rdr229Completion) {
        this.rdr229Completion = rdr229Completion;
        return this;
    }

    private volatile Supplier<String> bootFloor;   // null: key omitted

    /**
     * RDR-229 P4.0 stage A (nexus-p2m1x.34), [additive]: bind the source of {@code boot_floor}, {@code {"held":bool,"missing":[names]}}: whether the
     * engine serves collection-scoped routes yet and, if not, which conditions it waits for (the spelling of the 409 {@code rename_refused}'s
     * {@code missing}, plus {@code gate3_latch}). From memory; a supplier that returns null omits the key (an engine with no floor).
     */
    public StatusHandler bootFloor(Supplier<String> bootFloor) {
        this.bootFloor = bootFloor;
        return this;
    }

    private volatile Supplier<java.util.List<dev.nexus.service.BootWorkRegistry.NeedsOperator>> dataMovesNeedOperator;

    /**
     * RDR-246 (nexus-p2m1x.22), [additive]: bind the source of {@code data_moves_need_operator}, the data moves whose worker has
     * failed them transiently {@code MoveRetryPolicy.NEEDS_OPERATOR_AT} times in a row, or lock- or statement-timed-out at
     * {@code on_complete} {@code MoveRetryPolicy.NEEDS_OPERATOR_AT_ON_COMPLETE} times in a row, or a chunk worker of
     * one of whose earlier CALLs is past its bound (nexus-qouqu.1.18: {@code step} is then {@code prior_worker}, or
     * {@code prior_worker_gone} once that worker has gone and no chunk has committed since,
     * {@code next_retry_at} is null, and {@code last_attempt_at} is null when the move has no failed pass). Present whenever bound:
     * {@code data_moves_need_operator} (a boolean), {@code data_moves_need_operator_labels} (their labels) and
     * {@code data_moves_need_operator_moves}, one object each: {@code label}, {@code retries}, {@code last_attempt_at} and
     * {@code next_retry_at} (ISO-8601 UTC; the engine computes the second, so a client does not repeat the backoff),
     * {@code sqlstate} (null when unknown), {@code statement_timeout_ms}, {@code terminates_index_builds} (an attempt ends
     * in-flight index builds), {@code step} (the stage of the last failure this engine saw, or null), {@code bound_ms} (the
     * bound that failure missed when it was a timeout, else null) and {@code retry_in_progress} (a retry runs now, so
     * {@code next_retry_at} is past). No run, tenant or server text. The moves keep
     * retrying; this says a human should look. A supplier answers from memory
     * ({@link dev.nexus.service.BootWorkRegistry#dataMovesNeedOperator()}). Unbound, the keys are omitted.
     */
    public StatusHandler dataMovesNeedOperator(
            Supplier<java.util.List<dev.nexus.service.BootWorkRegistry.NeedsOperator>> dataMovesNeedOperator) {
        this.dataMovesNeedOperator = dataMovesNeedOperator;
        return this;
    }

    private volatile boolean testTenantResetRoute;

    /**
     * Bead nexus-0bl77, [additive]: whether this engine registered the test-only
     * {@code POST /v1/_test/tenant-reset} route ({@code NX_TEST_TENANT_RESET_ROUTE=1}). Reported as
     * {@code test_tenant_reset_route}, always present, so the cloud client-path gate can assert it is {@code false}
     * there (an engine older than the route omits the key; the gate treats absent and {@code false} alike). It is
     * on this route and not on {@code /version} because the conexus image smoke fails on any {@code /version} key
     * outside the public contract, and this route carries no such allowlist.
     */
    public StatusHandler testTenantResetRoute(boolean enabled) {
        this.testTenantResetRoute = enabled;
        return this;
    }

    public StatusHandler(EmbedderRouter embedderRouter) {
        this(embedderRouter, null);
    }

    /**
     * @param embedderRouter             the doc-side router; supplies {@code
     *                                    embedding_mode} exactly like {@link
     *                                    VersionHandler}, and (pass 3) {@code
     *                                    embedder_activity} via {@link
     *                                    EmbedderRouter#embedActivitySnapshots()}.
     *                                    Null -> "unknown" mode, empty activity map.
     * @param localEmbedActivitySupplier reads the live snapshot from the
     *                                    process's {@code Bge768Embedder}
     *                                    (only when bge is built) for the ORIGINAL
     *                                    {@code local_embed_activity} field.
     *                                    Null on the Voyage-only shape, where there
     *                                    is no local embedder to read from ->
     *                                    {@code local_embed_activity} is
     *                                    omitted as JSON {@code null}, never
     *                                    fabricated.
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier) {
        // No real deploy correlates against this handler's own construction time
        // (this 2-arg ctor predates process_start_time and every caller of it,
        // production included through NexusService's OWN 3-arg wiring, either
        // passes VersionHandler's real value below or is a test that only checks
        // the field's presence/format) — a fresh sample here is a reasonable
        // fallback, never presented as if it were VersionHandler's own value.
        this(embedderRouter, localEmbedActivitySupplier, System.currentTimeMillis());
    }

    /**
     * @param processStartMillis RDR-222 Phase 0 fix round (bead nexus-ulrjq,
     *                                    critic #2): the SAME instant {@link
     *                                    VersionHandler#processStartMillis()}
     *                                    reports — production wiring MUST pass
     *                                    that handler's own value here, never a
     *                                    fresh {@code System.currentTimeMillis()}
     *                                    (a second clock source the two routes
     *                                    could then disagree on).
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier,
            long processStartMillis) {
        this(embedderRouter, localEmbedActivitySupplier, processStartMillis, null);
    }

    /**
     * @param ownerlessWritePolicy RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the policy
     *                             {@code VectorHandler} applies to ownerless chunk writes, so
     *                             {@code ownerless_write_mode} can say which mode this process runs.
     *                             Null omits that one field; the two counters are always present.
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier,
            long processStartMillis,
            OwnerlessWritePolicy ownerlessWritePolicy) {
        this(embedderRouter, localEmbedActivitySupplier, processStartMillis, ownerlessWritePolicy, null);
    }

    /**
     * What the engine reaper reports on this route (RDR-192 Phase 3 gate S5, bead nexus-wbfpw.56, [additive]):
     * the one durable sign that it is alive, since a pass with nothing to move writes no {@code gc_audit} row and a
     * cloud operator has no engine log. {@code lastCompletedPassAt} is null before the first pass and is NOT moved by
     * a pass that died; a client flags it when it is older than a few {@code intervalSeconds}.
     *
     * @param enabled              the reaper is scheduled in this process
     * @param intervalSeconds      the delay between the end of one pass and the start of the next
     * @param wallClockBudgetSeconds the longest one pass runs (its wall-clock budget), so a client can tell a slow
     *                             pass from a dead reaper: completions are at most interval plus this far apart
     * @param lastCompletedPassAt  when the last pass that ran to the end finished; null before the first
     * @param failedPassesTotal    passes since boot that died or could not list their tenants
     * @param lastPass             what the last COMPLETED pass did with its tenants (nexus-wbfpw.55 round 2); null
     *                             before the first. A pass completes whatever its tenants did, so this is what tells
     *                             a reaper that works from one whose every tenant was refused or errored
     */
    public record ReaperStatus(boolean enabled, long intervalSeconds, long wallClockBudgetSeconds,
                               java.time.Instant lastCompletedPassAt, long failedPassesTotal, LastPass lastPass) {
        /** A reaper that reports no pass summary (what an engine wired without one answers in). */
        public ReaperStatus(boolean enabled, long intervalSeconds, long wallClockBudgetSeconds,
                            java.time.Instant lastCompletedPassAt, long failedPassesTotal) {
            this(enabled, intervalSeconds, wallClockBudgetSeconds, lastCompletedPassAt, failedPassesTotal, null);
        }

        /**
         * @param tenantsVisited tenants the pass reached (a wall-clock cut leaves the rest for the next pass)
         * @param tenantsErrored tenants where the tenant, a collection or a quarantine sibling threw
         * @param tenantsRefused tenants the RDR-192 backfill gate kept out whole
         * @param tenantsEmpty   visited tenants that were neither refused nor errored and held no chunk anywhere
         *                       (nexus-wbfpw.73, appended last; an engine without it omits the key)
         */
        public record LastPass(int tenantsVisited, int tenantsErrored, int tenantsRefused, int tenantsEmpty) {}
    }

    /**
     * @param reaperStatus RDR-192 Phase 3 gate S5 (nexus-wbfpw.56): the reaper's liveness. Null omits the
     *                     {@code reaper} key altogether (what an engine predating the field answers in, so tests
     *                     and older wirings read as "cannot tell"); a supplier that returns null reports
     *                     {@code {"enabled":false}} (no reaper is scheduled in this process).
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier,
            long processStartMillis,
            OwnerlessWritePolicy ownerlessWritePolicy,
            Supplier<ReaperStatus> reaperStatus) {
        this(embedderRouter, localEmbedActivitySupplier, processStartMillis, ownerlessWritePolicy, reaperStatus,
            null);
    }

    /**
     * @param chunksTenantIsolationIntact nexus-wbfpw.48 ([additive]): whether no permissive policy on
     *                     nexus.chunks other than tenant_isolation applies to the role this engine serves
     *                     tenant traffic as (ChunksIsolationCheck). Null supplier omits the
     *                     {@code chunks_tenant_isolation_intact} key (a wiring that cannot ask); a supplier
     *                     that returns null omits it too (a probe that could not run). A boolean only: this
     *                     route is unauthenticated, so it never names a policy or a role.
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier,
            long processStartMillis,
            OwnerlessWritePolicy ownerlessWritePolicy,
            Supplier<ReaperStatus> reaperStatus,
            Supplier<Boolean> chunksTenantIsolationIntact) {
        this(embedderRouter, localEmbedActivitySupplier, processStartMillis, ownerlessWritePolicy, reaperStatus,
            chunksTenantIsolationIntact, null);
    }

    /**
     * What the per-collection index machinery reports on this route (RDR-227 Step 2, bead nexus-43ulx.23,
     * [additive]). Two halves with different scopes, kept apart so no reader takes an engine's own state for a
     * global fact:
     *
     * <ul>
     *   <li>the READ half's last catalog read, global (the same on every engine, up to when each last read):
     *       {@code valid}, {@code invalid}, {@code unparsed}, {@code reindex_leftover} (nexus-rn1yd), {@code valid_id} and
     *       {@code invalid_id} (RDR-229 P3.4, [additive]: the id-predicate indexes, which serve once gate 3 has latched and the
     *       name indexes retire, so {@code valid} alone reads 0 then), {@code last_read_at},
     *       and {@code expired}, true when
     *       the set is older than three sweep periods plus the read bound and so is answering as empty;</li>
     *   <li>{@code this_engine}, the DDL half of THIS process only.</li>
     * </ul>
     *
     * <p>Served from values the sweep and the reconciler already hold; the route runs no catalog query.
     *
     * @param valid      parsed {@code pci_} name-predicate indexes with {@code indisvalid} true at the last read
     * @param invalid    parsed name-predicate indexes with {@code indisvalid} false (a failed or in-flight build)
     * @param unparsed   {@code pci_} indexes that failed any part of the name-and-definition rule, EXCLUDING the
     *                   {@code reindexLeftover} ones
     * @param reindexLeftover invalid REINDEX CONCURRENTLY leftovers ({@code _ccnew}/{@code _ccold}) of a builder
     *                   index, which the reconciler drops; counted apart from {@code unparsed}, never in both
     * @param validId    id-predicate indexes with {@code indisvalid} true at the last read ({@code valid_id}, directly after {@code reindex_leftover})
     * @param invalidId  id-predicate indexes with {@code indisvalid} false, a leftover of one included ({@code invalid_id}): a failed or in-flight id build
     * @param lastReadAt when the last successful read finished; null before the first
     * @param expired    the set is older than {@code 3 * period + readBound} and the router ignores it
     * @param thisEngine this process's DDL half
     * @param sweepSeconds the period of the DDL passes ({@code NX_SEARCH_PCI_SWEEP_SECONDS}); a client reads it to
     *                   judge how old {@code last_ddl_pass_at} may be before it is a stall
     */
    public record PerCollectionIndexes(int valid, int invalid, int unparsed, int reindexLeftover, int validId,
                                       int invalidId, java.time.Instant lastReadAt, boolean expired, ThisEngine thisEngine,
                                       long sweepSeconds) {

        /**
         * @param builderState  {@code ok}, {@code auth_failed}, {@code no_privilege}, {@code off} or {@code standby}
         *                      ({@code standby}: a peer engine holds the builder lock)
         * @param building      1 while this engine's build runs, 0 otherwise; null unless this engine holds the lock
         * @param failing       collections with three or more consecutive failed builds on this engine; null unless
         *                      this engine holds the lock
         * @param lastDdlPassAt when this engine's last lock-holding pass that processed a leaf finished; kept when
         *                      the engine is standby now, null only before its first
         * @param passStartedAt when the lock-holding pass in flight started; null when none is (always on a
         *                      non-holder)
         * @param passInProgress whether a lock-holding pass is in flight, so a long first pass is visible while
         *                      {@code lastDdlPassAt} is still null
         * @param maintenance   nexus-4lnn1.1.5 ([additive], RDR-230 Technical Design 7): the {@code maintenance}
         *                      object, the canary's latest results and the reindex half (off in Phase 1). Null omits
         *                      the key: an engine, or a wiring, with no canary source. Entries carry the opaque
         *                      {@code pci_} name and no collection or tenant name, because this route is
         *                      unauthenticated: it renders the canary's counts only, not its per-index entries.
         */
        public record ThisEngine(String builderState, Integer building, Integer failing,
                                 java.time.Instant lastDdlPassAt, java.time.Instant passStartedAt,
                                 boolean passInProgress,
                                 dev.nexus.service.vectors.PciMaintenanceStatus maintenance) {
            public ThisEngine(String builderState, Integer building, Integer failing, java.time.Instant lastDdlPassAt,
                              java.time.Instant passStartedAt, boolean passInProgress) {
                this(builderState, building, failing, lastDdlPassAt, passStartedAt, passInProgress, null);
            }

            public ThisEngine(String builderState, Integer building, Integer failing, java.time.Instant lastDdlPassAt) {
                this(builderState, building, failing, lastDdlPassAt, null, false);
            }
        }

        /** The object as the sweep's last read and the reconciler's status say it, with no maintenance object. */
        public static PerCollectionIndexes of(dev.nexus.service.vectors.PciIndexSweep.Status sweep,
                                              dev.nexus.service.vectors.PciReconciler.DdlStatus ddl) {
            return of(sweep, ddl, null);
        }

        /** As above with the {@code maintenance} object; a null one omits the key. */
        public static PerCollectionIndexes of(dev.nexus.service.vectors.PciIndexSweep.Status sweep,
                                              dev.nexus.service.vectors.PciReconciler.DdlStatus ddl,
                                              dev.nexus.service.vectors.PciMaintenanceStatus maintenance) {
            return new PerCollectionIndexes(sweep.valid(), sweep.invalid(), sweep.unparsed(),
                sweep.reindexLeftover(), sweep.validId(), sweep.invalidId(), sweep.lastReadAt(), sweep.expired(),
                new ThisEngine(ddl.builderState().wire(), ddl.building(), ddl.failing(), ddl.lastDdlPassAt(),
                    ddl.passStartedAt(), ddl.passInProgress(), maintenance),
                ddl.sweepSeconds());
        }
    }

    /**
     * @param perCollectionIndexes nexus-43ulx.23 ([additive]): the {@code per_collection_indexes} object. A null
     *                     supplier omits the key (an engine, or a wiring, that predates it); a supplier that returns
     *                     null omits it too (the sweep and reconciler are not built yet). A client reads a missing
     *                     key as "cannot tell", never as zero indexes.
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier,
            long processStartMillis,
            OwnerlessWritePolicy ownerlessWritePolicy,
            Supplier<ReaperStatus> reaperStatus,
            Supplier<Boolean> chunksTenantIsolationIntact,
            Supplier<PerCollectionIndexes> perCollectionIndexes) {
        this(embedderRouter, localEmbedActivitySupplier, processStartMillis, ownerlessWritePolicy, reaperStatus,
            chunksTenantIsolationIntact, perCollectionIndexes, null);
    }

    /**
     * What the leaf bloat view reports on this route (nexus-dxsjc, HNSW maintenance policy nexus-4lnn1 R4,
     * [additive]): the {@code chunks_leaf_bloat} object. Served from {@link dev.nexus.service.vectors.LeafBloatSweep}'s
     * cache; the route runs no catalog query (RDR-227).
     *
     * <p><b>Aggregates only.</b> This route is unauthenticated, and a cloud engine has a leaf per tenant per model,
     * so the object carries COUNTS over every leaf and nothing per leaf: no leaf name (it carries a hash of the
     * tenant), no per-leaf row count, no per-leaf {@code pci_} index. That is Sam's ruling of 2026-10-19. The engine
     * still computes the per-leaf state (the pinned and starved rules need it) and names a leaf in its log
     * ({@code event=chunks_leaf_bloat_leaf}, which is not public). Naming leaves over HTTP waits for an
     * authenticated admin read.
     *
     * <p><b>Overdue, not a fraction.</b> A leaf is overdue when {@code dead_rows > overdue_base_rows +
     * overdue_scale_factor x rows}, rows being the larger of {@code live + dead} and {@code pg_class.reltuples}:
     * autovacuum's own trigger (1000 + 0.05 x rows, vectors-034) with the scale doubled. An overdue leaf is {@code waiting} (no vacuum finished since, for less than
     * {@code overdue_warn_after_seconds}), {@code pinned} (a vacuum finished since the leaf became overdue and the
     * dead rows remain) or {@code starved} (overdue that long with no vacuum finished). {@code overdue} counts the
     * leaves in any of the three states.
     *
     * @param lastReadAt         when the last successful read finished; null before the first
     * @param expired            the view is older than three sweep periods plus the read bound; the counts are the
     *                           last read's and must not be trusted as current
     * @param sweepSeconds       the read period ({@code NX_SEARCH_PCI_SWEEP_SECONDS}), to judge how old a read may be
     * @param everRead           a read has succeeded since the engine started
     * @param consecutiveFailures failed reads since the last successful one (or since boot when none has succeeded)
     * @param leavesTotal        leaves the last read saw
     * @param policyUnset        leaves missing at least one of the four autovacuum parameters
     * @param autovacuumDisabled leaves with {@code autovacuum_enabled} off
     * @param overdue            leaves overdue on the last read, in any state
     * @param pinned             leaves in state {@code pinned}
     * @param starved            leaves in state {@code starved}
     * @param maxOverdueForSeconds the longest any leaf has been overdue, in whole seconds; 0 when none is
     */
    public record ChunksLeafBloat(java.time.Instant lastReadAt, boolean expired, long sweepSeconds, boolean everRead,
                                  int consecutiveFailures, int leavesTotal, int policyUnset, int autovacuumDisabled,
                                  int overdue, int pinned, int starved, long maxOverdueForSeconds) {

        /** The object as the sweep's last read says it: counts over every leaf, no leaf named. */
        public static ChunksLeafBloat of(dev.nexus.service.vectors.LeafBloatSweep.Status sweep, long sweepSeconds) {
            var all = sweep.leaves();
            int unset = 0;
            int disabled = 0;
            int overdue = 0;
            int pinned = 0;
            int starved = 0;
            long longest = 0;
            for (var l : all) {
                unset += l.leaf().policySet() ? 0 : 1;
                disabled += l.leaf().autovacuumEnabled() ? 0 : 1;
                if (l.overdue()) {
                    overdue++;
                    longest = Math.max(longest, l.overdueForSeconds());
                }
                var state = l.state();
                pinned += state == dev.nexus.service.vectors.LeafBloatSweep.OverdueState.PINNED ? 1 : 0;
                starved += state == dev.nexus.service.vectors.LeafBloatSweep.OverdueState.STARVED ? 1 : 0;
            }
            return new ChunksLeafBloat(sweep.lastReadAt(), sweep.expired(), sweepSeconds, sweep.everRead(),
                sweep.consecutiveFailures(), all.size(), unset, disabled, overdue, pinned, starved, longest);
        }
    }

    /**
     * @param chunksLeafBloat nexus-dxsjc ([additive]): the {@code chunks_leaf_bloat} object. A null supplier omits the
     *                     key (an engine, or a wiring, that predates it); a supplier that returns null omits it too
     *                     (the sweep is not built yet). A client reads a missing key as "cannot tell".
     */
    public StatusHandler(
            EmbedderRouter embedderRouter,
            Supplier<EmbedActivitySnapshot> localEmbedActivitySupplier,
            long processStartMillis,
            OwnerlessWritePolicy ownerlessWritePolicy,
            Supplier<ReaperStatus> reaperStatus,
            Supplier<Boolean> chunksTenantIsolationIntact,
            Supplier<PerCollectionIndexes> perCollectionIndexes,
            Supplier<ChunksLeafBloat> chunksLeafBloat) {
        this.chunksLeafBloat = chunksLeafBloat;
        this.embedderRouter = embedderRouter;
        this.localEmbedActivitySupplier = localEmbedActivitySupplier;
        this.processStartMillis = processStartMillis;
        this.ownerlessWritePolicy = ownerlessWritePolicy;
        this.reaperStatus = reaperStatus;
        this.chunksTenantIsolationIntact = chunksTenantIsolationIntact;
        this.perCollectionIndexes = perCollectionIndexes;
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        if (!"GET".equalsIgnoreCase(exchange.getRequestMethod())) {
            HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}");
            return;
        }
        StringBuilder body = new StringBuilder(384);
        body.append("{\"embedding_mode\":")
            .append(HttpUtil.jsonString(embedderRouter != null ? embedderRouter.modeName() : "unknown"));

        EmbedActivitySnapshot snap = localEmbedActivitySupplier != null
                ? localEmbedActivitySupplier.get() : null;
        body.append(",\"local_embed_activity\":");
        if (snap != null) {
            appendSnapshot(body, snap);
        } else {
            body.append("null");
        }

        body.append(",\"embedder_activity\":{");
        Map<String, EmbedActivitySnapshot> perEmbedder = embedderRouter != null
                ? embedderRouter.embedActivitySnapshots() : Map.of();
        boolean first = true;
        for (Map.Entry<String, EmbedActivitySnapshot> e : perEmbedder.entrySet()) {
            if (!first) body.append(',');
            first = false;
            body.append(HttpUtil.jsonString(e.getKey())).append(':');
            appendSnapshot(body, e.getValue());
        }
        body.append('}');

        // RDR-210 Phase 2 Step 4 (bead nexus-un7vj), [additive]: the profile, the reranker and the degraded-boot
        // description, the same three keys /version reports.
        Supplier<EmbedPosture> postureSource = embedPosture;
        EmbedPosture posture = postureSource != null ? postureSource.get() : null;
        if (posture != null) {
            posture.appendFields(body);
        }

        // RDR-222 Phase 0 (bead nexus-ulrjq), [additive]: process-wide lifetime
        // counter, not per-embedder — see this class's own javadoc. Counts raced embeds of
        // COMMITTED writes only, from both feeders (RacedEmbedActivity): a rolled-back or
        // deadlock-retried attempt adds nothing, and the combined-write feeder has done so
        // only since nexus-wbfpw.66.
        body.append(",\"raced_embeds_total\":").append(RacedEmbedActivity.total());

        // RDR-223 P1.5 (bead nexus-z0o2p.6), [additive]: same shape and lifetime as the
        // raced-embed counter above.
        body.append(",\"supplied_vector_mismatches_total\":").append(SuppliedVectorMismatchActivity.total());

        // RDR-222 Phase 1 (bead nexus-yye8l.4), [additive]: the four RequestLedger claim
        // outcomes since boot, same shape as the raced-embed counter. No ledger row count: this
        // route is unauthenticated and the ledger is FORCE RLS.
        var ledger = dev.nexus.service.db.RequestLedgerActivity.snapshot();
        body.append(",\"request_ledger_replays_total\":").append(ledger.replays());
        body.append(",\"request_ledger_in_flight_total\":").append(ledger.inFlight());
        body.append(",\"request_ledger_key_reused_total\":").append(ledger.keyReused());
        body.append(",\"request_ledger_takeovers_total\":").append(ledger.takeovers());

        // RDR-223 Phase 3 Step 2 (bead nexus-z0o2p.24), [additive]: requests the ownerless-write
        // check refused (enforce) or let through and counted (log-only), since boot, plus the mode
        // this process runs. A log-only run's reader asks "did anything write ownerless?" here.
        body.append(",\"ownerless_writes_refused_total\":").append(OwnerlessWriteActivity.refusedTotal());
        body.append(",\"ownerless_writes_would_refuse_total\":").append(OwnerlessWriteActivity.wouldRefuseTotal());
        if (ownerlessWritePolicy != null) {
            body.append(",\"ownerless_write_mode\":")
                .append(HttpUtil.jsonString(ownerlessWritePolicy.mode().wire()));
        }

        // RDR-236 Phase 4 Step 2a (bead nexus-6pfgb.66), [additive]: client chunk-metadata writes that named a key
        // outside the allow-list and were let through, since boot (log mode: nothing is refused yet). One count per
        // request, never rate limited; the log line is the sample, this is the complete signal. The total and the
        // counts by route and class only: this route has no tenant scope, so no key name or client text goes here
        // (the per-key and per-client detail is in the log line). ChunkKeyStatusJson names the shapes.
        body.append(ChunkKeyStatusJson.fields());
        // RDR-236 Phase 4 Step 2c (bead nexus-6pfgb.66), [additive]: the mode this process runs, the twin of
        // ownerless_write_mode ("log-only" or "enforce"). Absent = an engine, or a wiring, that predates it.
        var chunkKeyPolicy = chunkKeyCheckPolicy;
        if (chunkKeyPolicy != null) {
            body.append(",\"chunk_key_check_mode\":").append(HttpUtil.jsonString(chunkKeyPolicy.mode().wire()));
        }

        // nexus-0bl77, [additive]: always present; true only when the test-only tenant reset route is registered.
        body.append(",\"test_tenant_reset_route\":").append(testTenantResetRoute);

        // RDR-192 Phase 3 gate S5 (bead nexus-wbfpw.56), [additive]: the engine reaper's liveness. Absent key =
        // an engine (or wiring) that predates it; {"enabled":false} = no reaper in this process.
        if (reaperStatus != null) {
            ReaperStatus r = reaperStatus.get();
            body.append(",\"reaper\":");
            if (r == null) {
                body.append("{\"enabled\":false}");
            } else {
                body.append("{\"enabled\":").append(r.enabled())
                    .append(",\"interval_seconds\":").append(r.intervalSeconds())
                    .append(",\"wall_clock_budget_seconds\":").append(r.wallClockBudgetSeconds())
                    .append(",\"last_completed_pass_at\":");
                if (r.lastCompletedPassAt() == null) {
                    body.append("null");
                } else {
                    body.append(HttpUtil.jsonString(
                        r.lastCompletedPassAt().truncatedTo(java.time.temporal.ChronoUnit.SECONDS).toString()));
                }
                body.append(",\"failed_passes_total\":").append(r.failedPassesTotal());
                body.append(",\"last_pass\":");
                if (r.lastPass() == null) {
                    body.append("null");
                } else {
                    body.append("{\"tenants_visited\":").append(r.lastPass().tenantsVisited())
                        .append(",\"tenants_errored\":").append(r.lastPass().tenantsErrored())
                        .append(",\"tenants_refused\":").append(r.lastPass().tenantsRefused())
                        .append(",\"tenants_empty\":").append(r.lastPass().tenantsEmpty()).append('}');
                }
                body.append('}');
            }
        }

        // RDR-227 Step 2 (bead nexus-43ulx.23), [additive]: the per-collection index set the router reads and this
        // engine's builder. Absent = an engine that predates it, or one whose sweep is not built yet.
        if (perCollectionIndexes != null) {
            PerCollectionIndexes p = perCollectionIndexes.get();
            if (p != null) {
                appendPerCollectionIndexes(body, p);
            }
        }

        // nexus-dxsjc (nexus-4lnn1 R4), [additive]: aggregate bloat of nexus.chunks leaves, from
        // the sweep's cache. Absent = an engine that predates it, or a sweep not built yet.
        if (chunksLeafBloat != null) {
            ChunksLeafBloat b = chunksLeafBloat.get();
            if (b != null) {
                appendChunksLeafBloat(body, b);
            }
        }

        // nexus-f3yqd.3, [additive]: the heavy work in flight; [] when idle. Always present.
        appendBootWork(body, bootWork == null ? java.util.List.of() : bootWork.get());

        // RDR-246 (nexus-p2m1x.22), [additive]: the data moves that need an operator; beside boot_work, never in it.
        if (dataMovesNeedOperator != null) {
            appendDataMovesNeedOperator(body, dataMovesNeedOperator.get());
        }

        // RDR-229 P3.1 (fix round A), [additive]: the completion check's state; absent until it has read.
        Supplier<String> completion = rdr229Completion;
        String completionJson = completion == null ? null : completion.get();
        if (completionJson != null) {
            body.append(",\"rdr229_completion\":").append(completionJson);
        }
        // RDR-229 P4.0 stage A, [additive]: the boot floor; absent on an engine that has none.
        Supplier<String> floorSource = bootFloor;
        String floorJson = floorSource == null ? null : floorSource.get();
        if (floorJson != null) {
            body.append(",\"boot_floor\":").append(floorJson);
        }

        // nexus-wbfpw.48, [additive]: false when a permissive policy other than tenant_isolation on
        // nexus.chunks applies to the role this engine serves traffic as (it would read or write every tenant's
        // chunks), or when row security on nexus.chunks is not enabled and forced or tenant_isolation is gone.
        // Absent = an engine that predates the field, or a probe that could not run.
        if (chunksTenantIsolationIntact != null) {
            Boolean intact = chunksTenantIsolationIntact.get();
            if (intact != null) {
                body.append(",\"chunks_tenant_isolation_intact\":").append(intact);
            }
        }

        // nexus-hbnml, [additive]: the retired aspect queue table, after the engine-start drain.
        Supplier<AspectQueueDrain.Result> aq = aspectQueue;
        if (aq != null) {
            AspectQueueDrain.Result r = aq.get();
            if (r != null) {
                body.append(",\"aspect_queue_table_present\":").append(r.tablePresent());
                body.append(",\"aspect_queue_rows_retained\":").append(r.rowsRetained());
                if (r.rowsRetained() != 0 && !r.reasons().isEmpty()) {
                    body.append(",\"aspect_queue_rows_retained_reasons\":{");
                    boolean firstReason = true;
                    for (var e : new java.util.TreeMap<>(r.reasons()).entrySet()) {
                        if (!firstReason) body.append(',');
                        firstReason = false;
                        body.append(HttpUtil.jsonString(e.getKey())).append(':').append(e.getValue());
                    }
                    body.append('}');
                }
            }
        }

        // RDR-229 P3.8 (nexus-p2m1x.28), [additive]: is the live-tuple unique index built? Absent = cannot tell.
        Supplier<Boolean> tupleIndex = collectionTupleIndex;
        if (tupleIndex != null) {
            Boolean present = tupleIndex.get();
            if (present != null) {
                body.append(",\"collection_tuple_index_present\":").append(present);
            }
        }

        // 8.7.1, [additive]: when the re-own move completed (nx doctor compares it with process_start_time). Absent = cannot tell.
        Supplier<String> reownCompleted = reownMoveCompletedAt;
        if (reownCompleted != null) {
            String at = reownCompleted.get();
            if (at != null) {
                body.append(",\"reown_move_completed_at\":").append(HttpUtil.jsonString(at));
            }
        }

        // RDR-229 P3.12 (nexus-p2m1x.32), [additive]: is the live-label unique index built and valid? Absent = cannot tell.
        Supplier<Boolean> labelIndex = liveLabelIndex;
        if (labelIndex != null) {
            Boolean present = labelIndex.get();
            if (present != null) {
                body.append(",\"live_label_index_present\":").append(present);
            }
        }

        // RDR-229 P3.11 (nexus-p2m1x.31), [additive]: can the engine's role read the catalog epoch's cluster facts? Absent = cannot tell.
        Supplier<Boolean> epoch = catalogEpoch;
        if (epoch != null) {
            Boolean available = epoch.get();
            if (available != null) {
                body.append(",\"catalog_epoch_available\":").append(available);
            }
        }

        // RDR-229 P4.1 (nexus-p2m1x.35, K9), [additive]: does the deploy require an arm row before the irreversible drop registers? Absent = cannot tell.
        Supplier<Boolean> armRequired = irreversibleMoveArmRequired;
        if (armRequired != null) {
            Boolean required = armRequired.get();
            if (required != null) {
                body.append(",\"irreversible_move_arm_required\":").append(required);
            }
        }

        // RDR-222 Phase 0 fix round (bead nexus-ulrjq, critic #2), [additive]:
        // VersionHandler.startTimeIso is the SAME rendering /version's field of
        // the same name uses — no second format, no second clock read here.
        body.append(",\"process_start_time\":")
            .append(HttpUtil.jsonString(VersionHandler.startTimeIso(processStartMillis)));

        body.append('}');
        HttpUtil.send(exchange, 200, body.toString());
    }

    private static void appendBootWork(StringBuilder body,
                                       java.util.List<dev.nexus.service.BootWorkRegistry.Entry> work) {
        body.append(",\"boot_work\":[");
        boolean first = true;
        for (var e : work == null ? java.util.List.<dev.nexus.service.BootWorkRegistry.Entry>of() : work) {
            if (!first) body.append(',');
            first = false;
            body.append("{\"id\":").append(HttpUtil.jsonString(e.id()))
                .append(",\"what\":").append(HttpUtil.jsonString(e.what()))
                .append(",\"started_at\":");
            appendSeconds(body, e.startedAt());
            body.append(",\"done\":").append(e.done())
                .append(",\"total\":").append(e.total())
                .append(",\"unit\":").append(e.unit() == null ? "null" : HttpUtil.jsonString(e.unit()))
                .append(",\"safe_to_stop\":").append(e.safeToStop())
                .append(",\"on_stop\":").append(HttpUtil.jsonString(e.onStop()))
                .append(",\"step\":");
            var st = e.step();
            if (st == null) {
                body.append("null");
            } else {
                body.append("{\"what\":").append(HttpUtil.jsonString(st.what()))
                    .append(",\"done\":").append(st.done())
                    .append(",\"total\":").append(st.total())
                    .append(",\"unit\":").append(st.unit() == null ? "null" : HttpUtil.jsonString(st.unit()))
                    .append('}');
            }
            if (e.reasonClass() != null) {   // nexus-f3yqd.2.23, [additive]: absent unless the producer classed the entry
                body.append(",\"reason_class\":").append(HttpUtil.jsonString(e.reasonClass()));
            }
            body.append('}');
        }
        body.append(']');
    }

    private static void appendDataMovesNeedOperator(StringBuilder body,
                                                    java.util.List<dev.nexus.service.BootWorkRegistry.NeedsOperator> moves) {
        body.append(",\"data_moves_need_operator\":").append(!moves.isEmpty()).append(",\"data_moves_need_operator_labels\":[");
        for (int i = 0; i < moves.size(); i++) {
            body.append(i == 0 ? "" : ",").append(HttpUtil.jsonString(moves.get(i).label()));
        }
        body.append("],\"data_moves_need_operator_moves\":[");
        for (int i = 0; i < moves.size(); i++) {
            var m = moves.get(i);
            body.append(i == 0 ? "" : ",").append("{\"label\":").append(HttpUtil.jsonString(m.label()))
                .append(",\"retries\":").append(m.retries()).append(",\"last_attempt_at\":");
            appendSeconds(body, m.lastAttemptAt());
            body.append(",\"next_retry_at\":");
            appendSeconds(body, m.nextRetryAt());
            body.append(",\"sqlstate\":").append(m.sqlstate() == null ? "null" : HttpUtil.jsonString(m.sqlstate()))
                .append(",\"statement_timeout_ms\":").append(m.statementTimeoutMs())
                .append(",\"terminates_index_builds\":").append(m.terminatesIndexBuilds())
                .append(",\"step\":").append(m.step() == null ? "null" : HttpUtil.jsonString(m.step()))
                .append(",\"bound_ms\":").append(m.boundMs() < 0 ? "null" : Integer.toString(m.boundMs()))
                .append(",\"retry_in_progress\":").append(m.retryInProgress()).append('}');
        }
        body.append(']');
    }

    private static void appendPerCollectionIndexes(StringBuilder body, PerCollectionIndexes p) {
        body.append(",\"per_collection_indexes\":{\"valid\":").append(p.valid())
            .append(",\"invalid\":").append(p.invalid())
            .append(",\"unparsed\":").append(p.unparsed())
            .append(",\"reindex_leftover\":").append(p.reindexLeftover())
            .append(",\"valid_id\":").append(p.validId())
            .append(",\"invalid_id\":").append(p.invalidId())
            .append(",\"last_read_at\":");
        appendSeconds(body, p.lastReadAt());
        body.append(",\"expired\":").append(p.expired())
            .append(",\"sweep_seconds\":").append(p.sweepSeconds())
            .append(",\"this_engine\":{\"builder_state\":")
            .append(HttpUtil.jsonString(p.thisEngine().builderState()))
            .append(",\"building\":").append(p.thisEngine().building())
            .append(",\"failing\":").append(p.thisEngine().failing())
            .append(",\"last_ddl_pass_at\":");
        appendSeconds(body, p.thisEngine().lastDdlPassAt());
        body.append(",\"pass_started_at\":");
        appendSeconds(body, p.thisEngine().passStartedAt());
        body.append(",\"pass_in_progress\":").append(p.thisEngine().passInProgress());
        if (p.thisEngine().maintenance() != null) {
            appendMaintenance(body, p.thisEngine().maintenance());
        }
        body.append("}}");
    }

    /**
     * nexus-4lnn1.1.5 ([additive]): {@code this_engine.maintenance}. Counts only: this route is unauthenticated, so the
     * canary's per-index entries (the {@code pci_} names) are not rendered here; they are the {@code canary_indexes} key
     * of the authenticated {@code GET /v1/admin/chunks-leaves} (Sam, 2026-11-06).
     */
    private static void appendMaintenance(StringBuilder body, dev.nexus.service.vectors.PciMaintenanceStatus m) {
        body.append(",\"maintenance\":{\"reindex\":").append(HttpUtil.jsonString(m.reindex()))
            // The status route is unauthenticated and names no pci_ index (Sam, 2026-11-06): a name is an unsalted hash of
            // tenant and collection. The wire says only that one is in flight; the name is in the log line.
            .append(",\"reindexing\":").append(m.reindexing() == null ? "null" : HttpUtil.jsonString("in_flight"))
            .append(",\"last_reindex_at\":");
        appendSeconds(body, m.lastReindexAt());
        var c = m.canary();
        body.append(",\"reindexes\":").append(m.reindexes())
            .append(",\"unanchored\":").append(m.unanchored())
            .append(",\"canary\":{\"green\":").append(c.green())
            .append(",\"red\":").append(c.red())
            .append(",\"unmeasured\":").append(c.unmeasured())
            // nexus-enew7 step 3: a count of the indexes a remedy could not lift, never a name, a recall or a remedy (this route is unauthenticated).
            .append(",\"held\":").append(c.held())
            .append(",\"last_run_at\":");
        appendSeconds(body, c.lastRunAt());
        body.append("}}");
    }

    private static void appendChunksLeafBloat(StringBuilder body, ChunksLeafBloat b) {
        body.append(",\"chunks_leaf_bloat\":{\"last_read_at\":");
        appendSeconds(body, b.lastReadAt());
        body.append(",\"expired\":").append(b.expired())
            .append(",\"sweep_seconds\":").append(b.sweepSeconds())
            .append(",\"ever_read\":").append(b.everRead())
            .append(",\"consecutive_failures\":").append(b.consecutiveFailures())
            .append(",\"overdue_base_rows\":")
            .append(dev.nexus.service.vectors.LeafBloatCatalog.OVERDUE_BASE_ROWS)
            .append(",\"overdue_scale_factor\":")
            .append(java.math.BigDecimal.valueOf(dev.nexus.service.vectors.LeafBloatCatalog.OVERDUE_SCALE_FACTOR)
                .setScale(2, java.math.RoundingMode.HALF_UP).toPlainString())
            .append(",\"overdue_warn_after_seconds\":")
            .append(dev.nexus.service.vectors.LeafBloatSweep.OVERDUE_WARN_AFTER.toSeconds())
            .append(",\"leaves_total\":").append(b.leavesTotal())
            .append(",\"policy_unset\":").append(b.policyUnset())
            .append(",\"autovacuum_disabled\":").append(b.autovacuumDisabled())
            .append(",\"overdue\":").append(b.overdue())
            .append(",\"pinned\":").append(b.pinned())
            .append(",\"starved\":").append(b.starved())
            .append(",\"max_overdue_for_seconds\":").append(b.maxOverdueForSeconds())
            .append('}');
    }

    /** A time in whole seconds, as the reaper's are, or JSON null. */
    private static void appendSeconds(StringBuilder body, java.time.Instant at) {
        if (at == null) {
            body.append("null");
        } else {
            body.append(HttpUtil.jsonString(at.truncatedTo(java.time.temporal.ChronoUnit.SECONDS).toString()));
        }
    }

    private static void appendSnapshot(StringBuilder body, EmbedActivitySnapshot snap) {
        body.append('{')
            .append("\"active\":").append(snap.active())
            .append(",\"chunks_done_total\":").append(snap.chunksDoneTotal())
            .append(",\"sub_batches_total\":").append(snap.subBatchesTotal())
            .append(",\"last_chunks_per_sec\":").append(snap.lastChunksPerSec())
            .append(",\"last_activity_age_ms\":").append(snap.lastActivityAgeMs())
            .append(",\"queue_depth\":").append(snap.queueDepth())
            .append(",\"thread_width\":").append(snap.threadWidth())
            // nexus-8hdg9 phases 3/4, [additive]: the A/B gate asserts this is 0 on a
            // healthy run. Present in every entry, local_embed_activity included.
            .append(",\"deadline_aborts_total\":").append(snap.deadlineAbortsTotal())
            // nexus-u2mlh.2, [additive]: requests refused before queueing because the
            // batches already waiting made their deadline unreachable.
            .append(",\"admission_refusals_total\":").append(snap.admissionRefusalsTotal())
            .append('}');
    }
}
