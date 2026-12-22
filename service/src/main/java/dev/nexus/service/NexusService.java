package dev.nexus.service;

import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.db.AspectRepository;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ChashRepository;
import dev.nexus.service.db.LadderRepository;
import dev.nexus.service.db.MemoryRepository;
import dev.nexus.service.db.PipelineRepository;
import dev.nexus.service.db.PlanRepository;
import dev.nexus.service.db.RemapRepository;
import dev.nexus.service.db.ScratchRepository;
import dev.nexus.service.db.SweepBounds;
import dev.nexus.service.db.TaxonomyRepository;
import dev.nexus.service.db.TelemetryRepository;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.TokenCache;
import dev.nexus.service.db.TokenStore;
import dev.nexus.service.db.TupleRepository;
import dev.nexus.service.http.AspectHandler;
import dev.nexus.service.http.AuthFilter;
import dev.nexus.service.http.CatalogHandler;
import dev.nexus.service.http.ChashHandler;
import dev.nexus.service.http.HealthHandler;
import dev.nexus.service.http.LivezHandler;
import dev.nexus.service.http.VersionHandler;
import dev.nexus.service.http.LadderHandler;
import dev.nexus.service.http.MemoryHandler;
import dev.nexus.service.http.PipelineHandler;
import dev.nexus.service.http.PlanHandler;
import dev.nexus.service.http.RemapHandler;
import dev.nexus.service.http.ScratchHandler;
import dev.nexus.service.http.SessionTokenHandler;
import dev.nexus.service.http.TaxonomyHandler;
import dev.nexus.service.http.TelemetryHandler;
import dev.nexus.service.http.TokenAdminHandler;
import dev.nexus.service.http.TupleHandler;
import dev.nexus.service.http.VectorHandler;
import dev.nexus.service.http.WhoamiHandler;
import dev.nexus.service.tuples.TemplateRegistry;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.sql.DataSource;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.jooq.nexus.Tables.TUPLE_TENANTS;

/**
 * RDR-152 skeleton service.
 *
 * <p>Binds to {@code 127.0.0.1} (loopback only). Port 0 assigns an ephemeral
 * port — used in tests. Production port is read from config/env (see {@link Main}).
 *
 * <p>Route table:
 * <ul>
 *   <li>{@code GET /health} — no auth; READINESS: DB probe via SELECT 1.</li>
 *   <li>{@code GET /livez} — no auth; LIVENESS only, zero dependencies.</li>
 *   <li>{@code GET /v1/_whoami} — auth filter + tenant extraction + GUC stamp.</li>
 *   <li>{@code /v1/t1/*} — T1 scratch: put/get/search/list/flag/session-close (bead nexus-gmiaf.13).</li>
 * </ul>
 *
 * <p>Auth filter ({@link AuthFilter}) intercepts all {@code /v1/*} routes,
 * enforces Bearer token (constant-time compare), and extracts
 * {@code X-Nexus-Tenant} before dispatch.
 */
public final class NexusService {

    private static final Logger log = LoggerFactory.getLogger(NexusService.class);

    /**
     * How often to run the per-default-tenant TTL sweep (crash-safety backstop).
     *
     * <p>Public (nexus-em75s.3): the RDR-205 tuple-template registry's boot check
     * (a template's {@code retention_seconds} must be exceeded by the claim log's
     * TTL setting by strictly more than one sweep interval) needs this value from
     * {@code dev.nexus.service.tuples}, a different package — widened rather than
     * mirrored so the two stay one source of truth (see AGENTS.md's
     * {@code REQUIRED_ENGINE_VERSION} precedent for the same "widen, don't mirror"
     * rule).
     */
    public static final long SWEEP_INTERVAL_HOURS = 6L;

    /** Age threshold: scratch rows older than this are eligible for TTL sweep. */
    private static final long SWEEP_TTL_HOURS = 24L;

    /**
     * RDR-205 Phase 1 Step 5 (bead nexus-em75s.5): rows per BATCH the tuple sweep
     * moves in one committed transaction ("a few hundred" — RDR-205 §Technical
     * Design "Sweep"; one long transaction across many rows would defeat
     * autovacuum). Applies to every one of the sweep's three arms.
     */
    public static final String TUPLE_SWEEP_BATCH_SIZE_ENV = "NX_TUPLE_SWEEP_BATCH_SIZE";
    public static final int DEFAULT_TUPLE_SWEEP_BATCH_SIZE = 300;

    /**
     * RDR-205 Phase 1 Step 5: cap on BATCHES the tuple sweep issues for ONE
     * tenant in ONE run, summed across its three arms (release, purge-tuples,
     * purge-log). A tenant that hits this cap keeps its OLD {@code
     * last_swept_at} stamp — so it sorts first again next run — and the task
     * moves on to the NEXT tenant in {@code tuple_tenants} order: this bound
     * protects OTHER tenants' forward progress within one run. Distinct from
     * {@value #TUPLE_SWEEP_WALL_CLOCK_BUDGET_SECONDS_ENV} below, which bounds
     * the WHOLE run's wall-clock duration and is checked ONLY at tenant
     * boundaries, before starting the next tenant — never mid-tenant. A
     * tenant already underway always finishes cleanly or hits this cap
     * first; only THEN, at the next tenant boundary, can the wall-clock
     * budget stop the run.
     */
    public static final String TUPLE_SWEEP_MAX_BATCHES_PER_TENANT_ENV = "NX_TUPLE_SWEEP_MAX_BATCHES_PER_TENANT";
    public static final int DEFAULT_TUPLE_SWEEP_MAX_BATCHES_PER_TENANT = 50;

    /**
     * RDR-205 Phase 1 Step 5: wall-clock ceiling for ONE ENTIRE tuple-sweep run,
     * across every tenant. Deliberately well under {@link #SWEEP_INTERVAL_HOURS}
     * (6h): the tuple sweep shares {@link #sweepScheduler}'s single thread with
     * the T1 crash-safety sweep ({@link #runScheduledSweep}), so this budget
     * exists specifically so a large backlog cannot starve that sweep's own
     * turn in the same cycle.
     */
    public static final String TUPLE_SWEEP_WALL_CLOCK_BUDGET_SECONDS_ENV = "NX_TUPLE_SWEEP_WALL_CLOCK_BUDGET_SECONDS";
    public static final long DEFAULT_TUPLE_SWEEP_WALL_CLOCK_BUDGET_SECONDS = 120L;

    /**
     * How far past {@code expires_at} a {@code scope=data} service token must be
     * before the reaper deletes it (nexus-lgiqw).
     *
     * <p>Not arbitrary, and not a round number chosen for comfort: nothing else in
     * the database records that a token was minted, so the row is the only DB
     * evidence of it. What outlives the row is the control plane's
     * {@code engine_data_token_mint_ok} CloudWatch line, retained 30 days. The
     * window must therefore stay SHORTER than that retention so the log always
     * outlives the row; 7 leaves margin if the log retention is cut again.
     */
    private static final long SWEEP_DATA_TOKEN_GRACE_DAYS = 7L;

    /**
     * nexus-4tosp. Consecutive cycles whose data-token arm reaped nothing AND
     * failed for every tenant, before the arm is reported stalled. Three, not
     * one: at {@link #SWEEP_INTERVAL_HOURS} that is 18h, so a single transient
     * DB blip does not raise a wolf — and a check that cries wolf gets blessed
     * reflexively and stops meaning anything, which is the failure mode on the
     * far side of this fix.
     */
    static final int DATA_SWEEP_STALL_CYCLES = 3;

    /** Always-swept tenant; the sweeper additionally loops every token-bearing tenant (nexus-4qq1m). */
    private static final String DEFAULT_TENANT = "default";

    private final HttpServer server;
    private dev.nexus.service.http.CollectionSelectorFilter collectionSelectorFilter;
    /** RDR-229 P4.0 stage A (nexus-p2m1x.34): the boot floor {@code Main} binds before the listener starts; null (a test engine) serves everything. */
    private volatile dev.nexus.service.datamove.BootFloor bootFloor;
    private final TenantScope tenantScope;
    /** RDR-229 P3.5a and P3.5c: the one gate 3 signal Main builds; every repository and the drain below take this instance. */
    private final dev.nexus.service.datamove.Gate3 gate3;
    /**
     * RDR-205 Phase 1 Step 5 (bead nexus-em75s.5): the tuple sweep's tenant
     * enumeration reads {@code nexus.tuple_tenants} directly via a plain
     * DataSource-backed {@link DSLContext} — that table carries no RLS (its own
     * changeset's rationale), and enumeration runs BEFORE any tenant is chosen,
     * so it deliberately does NOT go through {@link TenantScope} (mirrors
     * {@code TokenStore}'s identical carve-out for {@code service_tokens}).
     */
    private final DataSource dataSource;
    private final ScheduledExecutorService sweepScheduler;
    private final TokenStore tokenStore;
    /** Held as a field, not a constructor local, so {@link #runScheduledSweep}
     *  can reach it — the scratch arm of the sweep loop (nexus-lgiqw). */
    private final ScratchRepository scratchRepo;
    private final TokenCache tokenCache;
    /** nexus-4tosp: consecutive cycles the data-token arm failed outright. */
    private final java.util.concurrent.atomic.AtomicInteger consecutiveDataSweepFailures =
        new java.util.concurrent.atomic.AtomicInteger();

    /**
     * nexus-4tosp: PER-TENANT consecutive data-token sweep failures, keyed by
     * tenant and cleared (entry removed) on that tenant's next successful
     * sweep. Complements {@link #consecutiveDataSweepFailures} above, which
     * only trips when EVERY tenant fails in the same cycle and is therefore
     * blind to the bead's headline scenario: one tenant's backlog exceeds the
     * statement bound every cycle while other tenants keep succeeding.
     */
    private final java.util.concurrent.ConcurrentHashMap<String, Integer> dataSweepFailuresByTenant =
        new java.util.concurrent.ConcurrentHashMap<>();

    /** Bead nexus-0bl77: the evictors behind {@code POST /v1/_test/tenant-reset}; see {@link #tenantKeyedState()}. */
    private final List<dev.nexus.service.db.TenantKeyedState> tenantKeyedState;

    /**
     * nexus-4tosp test seam: overrides the per-tenant data-token sweep call
     * (tenant -&gt; deleted count; throw to simulate that tenant's failure) so
     * a unit test can exercise per-tenant escalation without a live 30s
     * statement-timeout race. Null in production, where the real
     * {@link TokenStore#sweepExpiredDataTokens} call is used. Package-private
     * so a same-package test can set it directly.
     */
    java.util.function.Function<String, Integer> dataTokenSweepOverride;

    /**
     * nexus-tyxnh: owns the post-commit purge-trash VACUUM executor; shut down in
     * {@link #stop()} alongside {@code sweepScheduler}.
     */
    private final CatalogRepository catalogRepo;

    /**
     * hygiene-001 follow-on (coordinator scope addition): {@link
     * #runScheduledSweep}'s plans-expiry arm needs it; PlanHandler needs it
     * too, so it is a field rather than a constructor-local like scratchRepo
     * and catalogRepo above.
     */
    private final PlanRepository planRepo;

    /**
     * RDR-205 (bead nexus-em75s.4): null when this instance was constructed
     * without a {@link TemplateRegistry} (every narrower constructor overload
     * below) — {@code /v1/tuples} is then simply not registered (404), and
     * {@link #stop()} skips its shutdown signal.
     */
    private final TupleRepository tupleRepo;
    /** RDR-253 Step 1 (nexus-hczdo.1.1): session identity records; the tuple sweep runs its retention. */
    private final dev.nexus.service.db.IdentityRepository identityRepo;

    /**
     * RDR-192 Step 9 (bead nexus-2x9xa): the state-derived chunk reaper, scheduled on {@link #sweepScheduler}.
     * Null when this instance has no vector backend (nothing to reap) or {@value ChunkReaper#ENABLED_ENV} turns it
     * off.
     */
    private final ChunkReaper chunkReaper;
    /** The /v1/vectors handler, held so Main can bind the query ring to it late (nexus-4lnn1.1.3). */
    private final VectorHandler vectorHandler;

    /** The exact {@link Runnable} handed to {@link #sweepScheduler} for the reaper, or null when none was wired. */
    private final Runnable reaperScheduledTask;

    /**
     * RDR-210 Phase 6 Step 2 (bead nexus-f98bg): the cross-model re-embed job runner, on its own single-thread
     * executor ({@link #reembedExecutor}), not {@link #sweepScheduler}: one batch may run for minutes, and the sweep
     * thread serves the T1 sweep, tuple sweep, ledger retention and the reaper. Null unless {@value #ENGINE_LOCAL_ENV}
     * is exactly {@code 1} (the supervisor sets it for the local engine; the managed engine never sees it) and the
     * engine has an embedder router to move documents with.
     */
    private final dev.nexus.service.reembed.ReembedRunner reembedRunner;

    /**
     * Test-only: when set, the re-embed routes read the served models from here instead of the embedder router
     * (nexus-q6t89), so a route test can serve more models than one fake embedder can, or fewer. Null in production.
     */
    private volatile java.util.function.Supplier<java.util.List<String>> reembedServedModelsForTests;

    /** The single-thread executor the runner runs on, or null when no runner was wired. Shut down by {@link #stop()}. */
    private final ScheduledExecutorService reembedExecutor;

    /** The exact {@link Runnable} handed to {@link #reembedExecutor}, or null when none was wired. */
    private final Runnable reembedScheduledTask;

    /** RDR-222 Phase 1 (nexus-yye8l.3): the request ledger the retention arm prunes. */
    private final dev.nexus.service.db.RequestLedger requestLedger;

    /** Days a finished or lease-expired ledger row is kept, from NX_REQUEST_LEDGER_RETENTION_DAYS (default 7). */
    private final int requestLedgerRetentionDays;

    /** The exact {@link Runnable} handed to {@link #sweepScheduler} for the ledger retention arm. */
    private final Runnable requestLedgerRetentionTask;

    /** The exact {@link Runnable} handed to {@link #sweepScheduler} for the tuple sweep; null without a tuple repo. */
    private final Runnable tupleSweepTask;

    /** The exact {@link Runnable} handed to {@link #sweepScheduler} for the T1 TTL sweep. */
    private final Runnable t1SweepTask;

    /**
     * RDR-227 Step 2 (bead nexus-43ulx.23): the source of {@code GET /v1/status}'s {@code per_collection_indexes}
     * object. Bound late, by {@link #perCollectionIndexes(java.util.function.Supplier)}: the status route is
     * registered in the constructor, and {@code Main} builds the sweep and the reconciler it reads from after the
     * service. Null until bound, and the route omits the key until then.
     */
    private volatile java.util.function.Supplier<dev.nexus.service.http.StatusHandler.PerCollectionIndexes>
        perCollectionIndexes;

    /**
     * nexus-f3yqd.3: the heavy work {@code GET /v1/status}'s {@code boot_work} lists. Bound late, by
     * {@link #bootWork(BootWorkRegistry)}, because the route is registered in the constructor and {@code Main} builds
     * the registry beside the producers. Null until bound, and the route then reports an empty list.
     */
    private volatile BootWorkRegistry bootWork;

    /**
     * RDR-210 Phase 2 Step 4 (bead nexus-un7vj): the boot posture {@code /version} and {@code GET /v1/status}
     * report beside the embedding mode (profile, reranker, degraded-boot description). Bound late, by
     * {@link #embedPosture(dev.nexus.service.http.EmbedPosture)}, because both routes are registered in the
     * constructor. Null until bound; both routes then omit the three keys.
     */
    private volatile dev.nexus.service.http.EmbedPosture embedPosture;

    /**
     * nexus-dxsjc: the source of {@code GET /v1/status}'s {@code chunks_leaf_bloat} object, bound late for the same
     * reason as {@link #perCollectionIndexes}. Null until bound, and the route omits the key until then.
     */
    private volatile java.util.function.Supplier<dev.nexus.service.http.StatusHandler.ChunksLeafBloat>
        chunksLeafBloat;

    /**
     * nexus-i827c: the leaf bloat sweep's view and period, read by the authenticated {@code GET /v1/admin/chunks-leaves}.
     * Bound late by {@link #chunksLeaves(java.util.function.Supplier, java.util.function.Supplier)} for the same reason
     * as {@link #chunksLeafBloat}; null until bound, and the route answers 503 until then.
     */
    private volatile java.util.function.Supplier<dev.nexus.service.vectors.LeafBloatSweep.Status> chunksLeavesView;
    private volatile java.util.function.Supplier<Long> chunksLeavesSweepSeconds;
    /** The recall canary's status for {@code canary_indexes} on that route; null until bound, which omits the key. */
    private volatile java.util.function.Supplier<dev.nexus.service.vectors.PciMaintenanceStatus> chunksLeavesCanary;
    /** nexus-6pfgb.43: the admin-connection DDL behind {@code /v1/admin/chunk-keys/add-constraints} and {@code validate-constraints}; null until {@code Main} binds it. */
    private volatile dev.nexus.service.vectors.ChunkConstraintAdmin chunkConstraintAdmin;
    /** nexus-6pfgb.44: the admin-connection DDL behind {@code /v1/admin/catalog-ttl-check/*}; null until {@code Main} binds it. */
    private volatile dev.nexus.service.db.CatalogTtlCheckAdmin catalogTtlCheckAdmin;
    private final ManifestCheckWiring manifestChecks = new ManifestCheckWiring();   // nexus-6pfgb.42: the admins and routes of /v1/admin/manifest-chunk-index-check/* and manifest-labels-check/*
    /** nexus-f3yqd: the admin-connection VALIDATE behind {@code /v1/admin/validate-constraints}; null until {@code Main} binds it. */
    private volatile dev.nexus.service.db.ChashConstraintValidator chashConstraintValidator;
    /** nexus-w47y6.19: the PCI reconciler's operator rebuild job behind {@code /v1/admin/pci-rebuild} and its builder state; null until {@code Main} binds them. */
    private volatile dev.nexus.service.vectors.PciRebuildJob pciRebuildJob;
    private volatile java.util.function.Supplier<String> pciBuilderState;
    /** nexus-csayy.2 (RDR-248): the tenant export sessions behind {@code /v1/tenant/export}; swapped whole by a test. */
    private volatile dev.nexus.service.db.TenantExportSessions exportSessions;
    private final TenantImportWiring importWiring = new TenantImportWiring();
    /** nexus-f3yqd: the engine-wide validate job, one at a time and never tenant-scoped, so no tenant reset reaches it. */
    private final dev.nexus.service.http.EngineJobs<dev.nexus.service.http.ValidateConstraintsJobs.Progress> validateConstraintsJobs =
        dev.nexus.service.http.ValidateConstraintsJobs.registry(System::currentTimeMillis);
    /**
     * nexus-hbnml: the result of the engine-start drain of the retired aspect queue table, served by
     * {@code GET /v1/status} as {@code aspect_queue_table_present} / {@code aspect_queue_rows_retained}. Null until
     * the drain has run (the keys are omitted), and an engine whose drain was never bound omits them for good.
     */
    private volatile dev.nexus.service.db.AspectQueueDrain.Result aspectQueueDrainResult;
    private volatile dev.nexus.service.db.AspectQueueDrain aspectQueueDrain;
    /** The drain runs this long after boot, on the sweep thread, so it never delays the HTTP bind. */
    static final long ASPECT_QUEUE_DRAIN_DELAY_SECONDS = 5L;
    /**
     * The sink a root credential's retire-keys sweep is recorded through ({@code gc_audit}); {@code null} makes the
     * sweep route refuse a root credential with 503 {@code audit_unavailable}. Bound to the catalog repository at
     * construction of the route; {@link #chunkKeysAudit} replaces it (a test seam: the routes read it per request).
     */
    private volatile dev.nexus.service.http.ChunkKeysAdminHandler.Audit chunkKeysAudit;
    /**
     * nexus-v75nw: the retire-keys dry runs that run in the background (tenant-keyed: a job holds its tenant's counts;
     * {@code ChunkKeysSweepJobs} is the evictor the tenant reset route runs). Built before the route is registered.
     */
    private final dev.nexus.service.http.ChunkKeysSweepJobs chunkKeysJobs = new dev.nexus.service.http.ChunkKeysSweepJobs();
    /**
     * RDR-193 Step 1 (nexus-u5m5g.2): the catalog reconcile jobs, scoped to tenant plus owner (tenant-keyed: a job
     * holds its tenant's staged rows; {@code EngineJobs.reconcile} is the evictor the tenant reset route runs). Built
     * before the routes; the catalog handler runs the reconcile commit on it (Step 2, Part C).
     */
    private final dev.nexus.service.http.EngineJobs<Void> reconcileJobs =
        dev.nexus.service.http.EngineJobs.reconcile(System::currentTimeMillis);
    /**
     * nexus-f3yqd (R2): the manifest fill jobs, scoped to tenant plus kind (tenant-keyed: a job holds its tenant's
     * progress; {@code EngineJobs.manifestFill} is the evictor the tenant reset route runs). The catalog handler runs
     * {@code POST /v1/catalog/manifest/fill} on it.
     */
    private final dev.nexus.service.http.EngineJobs<dev.nexus.service.http.ManifestFillJobs.Progress> manifestFillJobs =
        dev.nexus.service.http.ManifestFillJobs.registry(System::currentTimeMillis);
    /** Test seam: when set, the chunk-keys routes use this sweep instead of the one built over the vector repository. */
    private volatile dev.nexus.service.vectors.ChunkKeySweep chunkKeysSweepForTests;
    /** Test seam (nexus-v75nw): when set, replaces the credential lookup an apply job makes at each boundary. */
    private volatile java.util.function.Predicate<String> chunkKeysCredentialLiveForTests;

    /**
     * RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): what {@code upsert-chunks} does
     * with a chash that has no live manifest row, from {@code NX_OWNERLESS_WRITE_MODE}: unset means
     * log-only, only an explicit {@code enforce} enforces, an invalid value fails the boot (this field
     * initialiser throws out of the constructor). Mutable only through the holder, for tests.
     */
    private final dev.nexus.service.vectors.OwnerlessWritePolicy ownerlessWritePolicy =
            dev.nexus.service.vectors.OwnerlessWritePolicy.fromEnv();

    /**
     * RDR-236 Phase 4 Step 2 (nexus-6pfgb.66): the chunk-metadata allow-list for the vector and catalog handlers; its mode
     * is {@code NX_CHUNK_KEY_CHECK_MODE} (an invalid value fails the boot here). Log windows are per tenant (evicted on reset).
     */
    private final dev.nexus.service.vectors.ChunkKeyAllowlistCheck chunkKeyAllowlistCheck =
            new dev.nexus.service.vectors.ChunkKeyAllowlistCheck();

    /**
     * Convenience constructor: no vector backend (original signature for existing tests).
     * The {@code /v1/vectors/*} routes answer 503 (explicit refusal, never a 404 or NPE).
     *
     * @param port      listen port; 0 for OS-assigned ephemeral (use in tests)
     * @param token     expected bearer token (from NX_SERVICE_TOKEN env or config)
     * @param dataSource pooled connection source (HikariCP in production)
     */
    public NexusService(int port, String token, DataSource dataSource) throws IOException {
        this(port, token, dataSource, null, null);
    }

    /**
     * Embed-only constructor (parity-gate mode, nexus-gmiaf.21): {@code /v1/vectors/embed}
     * is live, every storage/query route answers 503.
     *
     * @param port              listen port; 0 for OS-assigned ephemeral (use in tests)
     * @param token             expected bearer token
     * @param dataSource        pooled connection source
     * @param docEmbedderRouter EmbedderRouter for {@code /v1/vectors/embed} (may be null)
     */
    public NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, null);
    }

    /**
     * Deprecated 6-arg bridge for pre-P4a callers (RDR-155 P4a.2, bead nexus-1k8s1).
     *
     * <p>The fourth parameter is the RETIRED Chroma vector-repository slot —
     * the Phase 4a serving cutover removed Chroma from the serving wiring, so the
     * slot survives only because the locked P4a.1 contract suite
     * ({@code PgVectorServingContractTest}) pins this call shape with {@code null}
     * in the slot. Passing anything non-null fails loud.
     *
     * @param retiredChromaRepositorySlot MUST be null — the Chroma serving backend
     *                                    is retired (pgvector serves all vector routes)
     * @deprecated use {@link #NexusService(int, String, DataSource, EmbedderRouter,
     *             PgVectorRepository)}; this bridge is deleted with the Phase 4b
     *             Chroma removal (gated on P5.G)
     */
    @Deprecated(forRemoval = true)
    public NexusService(int port, String token, DataSource dataSource,
                        Object retiredChromaRepositorySlot,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository) throws IOException {
        // Validation happens INSIDE the delegation expression so it runs BEFORE
        // any resource creation — a post-this() check would leak the bound
        // HTTP socket and the started sweep-scheduler thread on rejection
        // (P4a.2 dual-review finding M-1/A-1).
        this(port, token, dataSource,
             requireRetiredSlotNull(retiredChromaRepositorySlot, docEmbedderRouter),
             pgVectorRepository);
    }

    /** Fail-loud gate for the retired Chroma slot; returns the router unchanged. */
    private static EmbedderRouter requireRetiredSlotNull(
            Object retiredChromaRepositorySlot, EmbedderRouter docEmbedderRouter) {
        if (retiredChromaRepositorySlot != null) {
            throw new IllegalArgumentException(
                "the Chroma repository slot is retired (RDR-155 Phase 4a): vector serving "
                + "routes exclusively through PgVectorRepository — pass null or use the "
                + "5-arg constructor");
        }
        return docEmbedderRouter;
    }

    /**
     * The address the HTTP server binds. Defaults to loopback ({@code 127.0.0.1});
     * {@code NX_SERVICE_BIND} overrides it (e.g. {@code 0.0.0.0}) for container
     * hosting where a peer must reach the service across a network namespace.
     *
     * <p><strong>Security:</strong> the service has no external TLS (forward proxy
     * / supervisor terminates TLS in production). Binding beyond loopback exposes a
     * token-authed but plaintext service, so a non-loopback bind is logged loudly
     * and is intended only for trusted container networking.
     */
    static String resolveBindHost() {
        return resolveBindHost(System.getenv("NX_SERVICE_BIND"));
    }

    /** Pure resolution (testable): {@code null}/blank is loopback; see {@link EngineBind#resolveBindHost}. */
    static String resolveBindHost(String envValue) {
        return EngineBind.resolveBindHost(envValue);
    }

    /**
     * RDR-210 Phase 6 Step 2 (bead nexus-f98bg): set by the local supervisor ({@code storage_service_daemon.py}) on the
     * engine it spawns. Only an engine whose environment carries it runs the re-embed job runner; the supervisor is the
     * only launcher in this repository that sets it, and the managed engine is not started by it.
     */
    static final String ENGINE_LOCAL_ENV = "NX_ENGINE_LOCAL";

    /**
     * True only for the value {@code 1} after trimming surrounding whitespace, as {@link #tenantResetRouteEnabled}:
     * any other value leaves it off.
     */
    static boolean localEngineEnabled(java.util.function.Function<String, String> env) {
        String raw = env.apply(ENGINE_LOCAL_ENV);
        return raw != null && raw.trim().equals("1");
    }

    /** First runner pass after boot, so a job left {@code running} or in {@code cutover} resumes promptly. */
    private static final long REEMBED_INITIAL_DELAY_SECONDS = 5L;

    /** Pause between the end of one runner pass and the start of the next; {@link #kickReembed()} cuts it short. */
    private static final long REEMBED_INTERVAL_SECONDS = 30L;

    /** Bead nexus-0bl77 (rtg20 phase A): the flag that registers {@code POST /v1/_test/tenant-reset}. */
    static final String TENANT_RESET_ROUTE_ENV = "NX_TEST_TENANT_RESET_ROUTE";

    /** True only for the exact value {@code 1}: any other value, including {@code true}, leaves the route absent. */
    static boolean tenantResetRouteEnabled(java.util.function.Function<String, String> env) {
        String raw = env.apply(TENANT_RESET_ROUTE_ENV);
        return raw != null && raw.trim().equals("1");
    }

    /**
     * Boot refusal (bead nexus-0bl77): the test-only tenant reset route is operator-gated, but it is still a
     * route that wipes a tenant's cached state, so it is never allowed on an engine reachable beyond loopback.
     *
     * @throws IllegalStateException when the flag is on and {@code NX_SERVICE_BIND} resolves to anything but
     *         {@code 127.0.0.1} or {@code ::1}
     */
    static void verifyTenantResetRouteBind(java.util.function.Function<String, String> env) {
        EngineBind.verifyTenantResetRouteBind(env);
    }

    /**
     * Full constructor — the production wiring (RDR-155 P4a.2, bead nexus-1k8s1).
     *
     * @param port              listen port; 0 for OS-assigned ephemeral (use in tests)
     * @param token             expected bearer token
     * @param dataSource        pooled connection source
     * @param docEmbedderRouter optional EmbedderRouter for {@code /v1/vectors/embed}
     *                          (may be null — /embed answers 503, the pinned
     *                          absent-router invariant)
     * @param pgVectorRepository optional PgVectorRepository serving every
     *                          {@code /v1/vectors/*} storage/query route (may be null —
     *                          those routes answer 503)
     */
    public NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, null);
    }

    /**
     * Full constructor with the fused-rerank scorer (RDR-188, bead nexus-9o6y2.2).
     *
     * @param port              listen port; 0 for OS-assigned ephemeral (use in tests)
     * @param token             expected bearer token
     * @param dataSource        pooled connection source
     * @param docEmbedderRouter optional EmbedderRouter for {@code /v1/vectors/embed}
     *                          (may be null — /embed answers 503, the pinned
     *                          absent-router invariant)
     * @param pgVectorRepository optional PgVectorRepository serving every
     *                          {@code /v1/vectors/*} storage/query route (may be null —
     *                          those routes answer 503)
     * @param reranker          optional scorer for the fused rerank stage on the search
     *                          routes (may be null — {@code rerank=true} requests
     *                          degrade LOUD with a structured {@code rerank_error})
     */
    public NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, reranker, null);
    }

    /**
     * Full constructor, additionally wired for {@code GET /v1/status} (bead
     * nexus-s71lr, deliverable 2).
     *
     * @param localEmbedActivitySupplier reads the live {@code
     *        Bge768Embedder.activitySnapshot()} when bge is built
     *        (see {@code Main.java}); {@code null} when bge is not built (Voyage-only) or any
     *        caller that has no local embedder to report on — {@code
     *        StatusHandler} reports {@code local_embed_activity: null} rather
     *        than fabricating a value.
     */
    public NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker,
                        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, reranker,
                localEmbedActivitySupplier, null);
    }

    /**
     * Full constructor, additionally wired for RDR-205's Linda tuple space
     * (bead nexus-em75s.4).
     *
     * @param tupleTemplateRegistry the boot-loaded, boot-checked template
     *        registry ({@code TemplateRegistry.loadAtBoot}, called from
     *        {@code Main.java} BEFORE this constructor is ever reached — a
     *        breach refuses to start the process there, never here). May be
     *        null: {@code /v1/tuples} is then simply not registered (404),
     *        not a 503 stub — unlike the optional embed/vector backends
     *        above, a null registry here means the feature was never
     *        loaded, not that it degraded.
     */
    public NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker,
                        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier,
                        TemplateRegistry tupleTemplateRegistry) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, reranker, localEmbedActivitySupplier,
                tupleTemplateRegistry, null);
    }

    /**
     * The full constructor with a seam for the sweep scheduler (nexus-2x9xa, round 3). Null makes the real
     * single-thread scheduler. A test passes a scheduler that RECORDS what is registered on it, so a wiring test
     * can fail when the reaper's {@code scheduleWithFixedDelay} call is deleted: a test that only runs the reaper's
     * task body cannot see that the schedule call is gone. Package-private: production never passes one.
     */
    NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker,
                        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier,
                        TemplateRegistry tupleTemplateRegistry,
                        ScheduledExecutorService sweepSchedulerOverride) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, reranker, localEmbedActivitySupplier,
                tupleTemplateRegistry, sweepSchedulerOverride, System::getenv,
                () -> dev.nexus.service.db.PgSession.startupPciSettings().enabled());
    }

    /**
     * The constructor with the two inputs of the test-only tenant reset route as seams (bead nexus-0bl77): the
     * environment {@code NX_TEST_TENANT_RESET_ROUTE} and {@code NX_SERVICE_BIND} are read from, and whether
     * {@code NX_SEARCH_PCI} is on. Package-private: production passes {@code System::getenv} and the boot-resolved
     * PCI setting through the constructor above.
     */
    NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker,
                        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier,
                        TemplateRegistry tupleTemplateRegistry,
                        ScheduledExecutorService sweepSchedulerOverride,
                        java.util.function.Function<String, String> env,
                        java.util.function.BooleanSupplier pciEnabled) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, reranker, localEmbedActivitySupplier,
                tupleTemplateRegistry, sweepSchedulerOverride, env, pciEnabled, null, null);
    }

    /**
     * The constructor with the re-embed runner's two seams (bead nexus-f98bg): the executor it is scheduled on, so a
     * wiring test can record what is registered (null makes the real {@code reembed-runner} thread), and the bounds it
     * works to (null is {@link dev.nexus.service.reembed.ReembedRunner.Settings#DEFAULT}). Package-private.
     */
    NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker,
                        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier,
                        TemplateRegistry tupleTemplateRegistry,
                        ScheduledExecutorService sweepSchedulerOverride,
                        java.util.function.Function<String, String> env,
                        java.util.function.BooleanSupplier pciEnabled,
                        ScheduledExecutorService reembedExecutorOverride,
                        dev.nexus.service.reembed.ReembedRunner.Settings reembedSettings) throws IOException {
        this(port, token, dataSource, docEmbedderRouter, pgVectorRepository, reranker, localEmbedActivitySupplier,
                tupleTemplateRegistry, sweepSchedulerOverride, env, pciEnabled, reembedExecutorOverride, reembedSettings,
                dev.nexus.service.datamove.Gate3.never(), () -> dev.nexus.service.datamove.RenameReadiness.Missing.NAME_KEY_DROP_MOVE);
    }

    /**
     * RDR-229 P3.5a (nexus-p2m1x.23): the gate-3 signal and what a rename from gate 3 waits for, each read per call. The
     * constructors above pass {@code Gate3.never()} and a readiness that says the drop move is missing (the state before any latch; a
     * ready readiness with no latch row is refused as an inconsistency). Package-private. The service builds one
     * {@code RenameGuard} over them for every rename primitive, and a {@code CollectionRegistry} over {@code gate3} for the
     * route boundary.
     */
    NexusService(int port, String token, DataSource dataSource,
                        EmbedderRouter docEmbedderRouter,
                        PgVectorRepository pgVectorRepository,
                        dev.nexus.service.vectors.Reranker reranker,
                        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier,
                        TemplateRegistry tupleTemplateRegistry,
                        ScheduledExecutorService sweepSchedulerOverride,
                        java.util.function.Function<String, String> env,
                        java.util.function.BooleanSupplier pciEnabled,
                        ScheduledExecutorService reembedExecutorOverride,
                        dev.nexus.service.reembed.ReembedRunner.Settings reembedSettings,
                        dev.nexus.service.datamove.Gate3 gate3,
                        dev.nexus.service.datamove.RenameReadiness renameReadiness) throws IOException {
        // RDR-229 P3.5a: the one rename entry point (RenameGuard.runRename), over the rename readiness and the catalog's one-row rename (P3.7's CollectionOneRowRename).
        var renameGuard = new dev.nexus.service.db.RenameGuard(renameReadiness, new dev.nexus.service.db.CollectionOneRowRename(gate3));
        // Before anything binds or touches the database: a refused configuration must not half-start.
        verifyTenantResetRouteBind(env);
        final boolean tenantResetRoute = tenantResetRouteEnabled(env);
        this.tenantScope = new TenantScope(dataSource);
        this.gate3 = java.util.Objects.requireNonNull(gate3, "gate3");
        this.dataSource = dataSource;

        // Token lifecycle (RDR-152 bead nexus-gmiaf.32.2): resolve bearer→tenant
        // server-side against the service_tokens registry (RLS-off, read pre-context
        // via a plain DataSource path), fronted by a bounded positive cache. The
        // constructor performs NO DB writes — bootstrap-token provisioning is an
        // explicit post-migration step (see Main.seedBootstrapToken / Phase E
        // nexus-gmiaf.32.5), so constructing the service has no schema side effect.
        // The `token` parameter is retained for source/signature compatibility but is
        // no longer the auth secret (auth is registry-backed).
        this.tokenStore = new TokenStore(dataSource, java.time.Clock.systemUTC());
        this.tokenCache = new TokenCache(tokenStore, java.time.Clock.systemUTC());

        // RDR-264: the notice poster finds the tuple repository through this holder, filled below; no tuple engine leaves it empty.
        var noticeTuples  = new java.util.concurrent.atomic.AtomicReference<TupleRepository>();
        var memoryNotices = new dev.nexus.service.db.MemoryNotices(noticeTuples::get);
        var memoryRepo    = new MemoryRepository(tenantScope, memoryNotices);
        var memoryImports = new dev.nexus.service.db.MemoryImports(tenantScope, memoryNotices);
        // Field, not a constructor local (mirrors scratchRepo/catalogRepo above):
        // runScheduledSweep's plan-expiry arm (hygiene-001 follow-on) needs it.
        this.planRepo     = new PlanRepository(tenantScope);
        var telemetryRepo = new TelemetryRepository(tenantScope, gate3, renameGuard);
        this.scratchRepo  = new ScratchRepository(tenantScope);
        var taxonomyRepo  = new TaxonomyRepository(tenantScope, gate3, renameGuard); var taxonomyCoverage = new dev.nexus.service.db.TaxonomyCoverage(tenantScope); // RDR-134 Step 2
        var taxonomyCentroidRepo = new dev.nexus.service.vectors.TaxonomyCentroidRepository(tenantScope, gate3);
        var aspectRepo    = new AspectRepository(tenantScope, gate3, renameGuard);
        var chashRepo     = new ChashRepository(tenantScope, gate3, renameGuard);
        var remapRepo     = new RemapRepository(tenantScope, gate3);
        var ladderRepo    = new LadderRepository(tenantScope);
        var pipelineRepo  = new PipelineRepository(tenantScope, gate3);
        this.catalogRepo  = new CatalogRepository(tenantScope, gate3, renameGuard);
        this.identityRepo = new dev.nexus.service.db.IdentityRepository(tenantScope, java.time.Clock.systemUTC(), memoryNotices);
        var identityFence = new dev.nexus.service.http.IdentityFence(new dev.nexus.service.db.IdentityFenceReads(tenantScope)); // RDR-253

        this.server = HttpServer.create(
            new InetSocketAddress(resolveBindHost(), port), /* backlog */ 10);

        // /health — unauthenticated. READINESS: includes a DB probe.
        server.createContext("/health", new HealthHandler(dataSource));
        // /livez — unauthenticated. LIVENESS: no dependency of any kind, so a
        // saturated pool cannot make a live process look dead (nexus-hubc0 /
        // nexus-7f7gb). This is the supervisor's restart authority; /health is
        // not, because a 503 from it means "alive but not serving".
        server.createContext("/livez", new LivezHandler());

        // /version — unauthenticated app+schema+embedding-mode handshake
        // (nexus-pebfx.4 + nexus-pebfx.5)
        var versionHandler = new VersionHandler(dataSource, docEmbedderRouter)
                .embedPosture(() -> this.embedPosture);
        server.createContext("/version", versionHandler);

        // /v1/status — unauthenticated live embed-activity counters (bead
        // nexus-s71lr, deliverable 2). Same no-auth posture as /health and
        // /version: operational telemetry, not user data. Deliberately
        // OUTSIDE the /v1/* auth-filter block below. RDR-222 Phase 0 fix round
        // (bead nexus-ulrjq, critic #2): process_start_time reuses versionHandler's
        // OWN already-computed instant (constructed one line above, so this reads
        // it, never a fresh System.currentTimeMillis() sample at a different
        // moment) -- the "no second clock source" requirement in one place.
        server.createContext("/v1/status",
                dev.nexus.service.http.StatusBootWork.bind(new dev.nexus.service.http.StatusHandler(docEmbedderRouter, localEmbedActivitySupplier,
                        versionHandler.processStartMillis(), ownerlessWritePolicy, this::reaperStatus,
                        dev.nexus.service.db.ChunksIsolationCheck.statusSupplier(dataSource, java.time.Clock.systemUTC()),
                        this::perCollectionIndexesStatus, this::chunksLeafBloatStatus)
                        .embedPosture(() -> this.embedPosture).chunkKeyCheckPolicy(chunkKeyAllowlistCheck.policy()), () -> this.bootWork, () -> this.bootFloor)
                        .aspectQueue(() -> this.aspectQueueDrainResult).testTenantResetRoute(tenantResetRoute)
                        .collectionTupleIndex(dev.nexus.service.db.CollectionTupleIndexProbe.statusSupplier(dataSource)).liveLabelIndex(dev.nexus.service.db.LiveLabelIndexProbe.statusSupplier(dataSource)).catalogEpoch(dev.nexus.service.db.CatalogEpochStatus.statusSupplier(dataSource)));

        // /v1/install-ping — unauthenticated anonymous daily client beacon
        // (nexus-h5olw). Local-mode installs have no tenant or token, and they
        // are the population this exists to count, so it sits OUTSIDE the
        // /v1/* auth-filter block with /v1/status. Global table, no RLS.
        server.createContext("/v1/install-ping",
                dev.nexus.service.http.InstallPingHandler.fromEnv(
                        new dev.nexus.service.db.InstallPingRepository(dataSource, java.time.Clock.systemUTC()),
                        java.time.Clock.systemUTC()));

        // /v1/* — auth filter applied. catalogRepo wires RDR-204 Phase 1's
        // per-tenant ghost sweep + dormant marking (bead nexus-ft04v.3), fired
        // from AuthFilter.doFilter at each tenant's first request after boot.
        // IdempotencyKeyGuard (RDR-222 Phase 1, nexus-yye8l.5) follows AuthFilter on every context: an
        // Idempotency-Key on a route that cannot use it is a 400, never an ignored key.
        // RDR-229 P3.5a: CollectionSelectorFilter resolves collection_id to the label on the collection-taking routes.
        collectionSelectorFilter = new dev.nexus.service.http.CollectionSelectorFilter(dev.nexus.service.db.CollectionRegistry.shared(), tenantScope);
        // RDR-229 P4.0 stage A (nexus-p2m1x.34): the boot floor's route boundary, after authentication and before the guard that would reserve a key.
        var authFilter = List.of(new AuthFilter(tokenCache, tokenStore, catalogRepo),
                new dev.nexus.service.http.BootFloorFilter(() -> this.bootFloor),
                new dev.nexus.service.http.IdempotencyKeyGuard(), collectionSelectorFilter);

        var whoamiCtx = server.createContext("/v1/_whoami", new WhoamiHandler(tenantScope));
        whoamiCtx.getFilters().addAll(authFilter);

        // /v1/admin/chunks-leaves — the leaves of nexus.chunks that need attention, NAMED (nexus-i827c). The
        // unauthenticated /v1/status names none (Sam, 2026-10-19), so the names live here, behind the auth filter and
        // an operator (root token) check in the handler itself. The sweep it reads is bound late, like status's.
        var chunksLeavesCtx = server.createContext(dev.nexus.service.http.ChunksLeavesHandler.PATH,
                new dev.nexus.service.http.ChunksLeavesHandler(
                        () -> { var v = chunksLeavesView; return v == null ? null : v.get(); },
                        () -> { var v = chunksLeavesSweepSeconds; return v == null ? null : v.get(); },
                        () -> { var v = chunksLeavesCanary; return v == null ? null : v.get(); }));
        chunksLeavesCtx.getFilters().addAll(authFilter);

        // /v1/admin/storage — database sizes, the largest relations, the WAL directory and the data directory's free
        // space (nexus-6np86). Operator (root token) only, checked in the handler, behind the auth filter.
        var storageCtx = server.createContext(dev.nexus.service.http.StorageHandler.PATH,
                new dev.nexus.service.http.StorageHandler(new dev.nexus.service.db.StorageReport(tenantScope, env))); // env: NX_PG_DATA_DIR, the data directory the engine is told about
        storageCtx.getFilters().addAll(authFilter);

        // /v1/schema/chash-conformance — whether the two poison tables' chash width CHECKs are validated, read from
        // pg_constraint in one catalog statement (nexus-f3yqd), for nx doctor's chash row. Any authenticated token reads it
        // (a managed user's doctor holds a tenant data token); only the root token sees the partition counts, which would
        // reveal how many tenants share the engine.
        var chashConformanceCtx = server.createContext(dev.nexus.service.http.ChashConformanceHandler.PATH,
                new dev.nexus.service.http.ChashConformanceHandler(
                        new dev.nexus.service.db.ChashConformanceConstraints(tenantScope), tenantScope, gate3));
        chashConformanceCtx.getFilters().addAll(authFilter);

        // /v1/requests/<id> — RDR-222 Phase 1 request status (bead nexus-yye8l.4). The one
        // RequestLedger instance; the keyed sweep forms (nexus-yye8l.5) take this same one.
        var requestLedger = new dev.nexus.service.db.RequestLedger(tenantScope, dataSource);
        this.requestLedger = requestLedger;
        var requestsCtx = server.createContext("/v1/requests",
                new dev.nexus.service.http.RequestHandler(requestLedger));
        requestsCtx.getFilters().addAll(authFilter);

        // /v1/memory, plans, telemetry, t1, taxonomy, aspects, chash, remap, ladder, pipeline, identity: one place.
        dev.nexus.service.http.TenantDataRoutes.register(server, authFilter, memoryRepo, memoryImports, planRepo, telemetryRepo,
                scratchRepo, taxonomyRepo, taxonomyCentroidRepo, taxonomyCoverage, aspectRepo, chashRepo, remapRepo,
                ladderRepo, pipelineRepo, identityRepo, tokenStore.identityTokens(), identityFence, tenantScope);

        // /v1/catalog/* — catalog endpoints (bead nexus-gmiaf.18). The
        // combined-write orchestration seam (nexus-kl2z6 increment 1) rides
        // the SAME embedder router VectorHandler/PgVectorRepository use —
        // null when no router is wired (matches every other embed-dependent
        // capability's absent-backend 503, never a partially-wired NPE).
        var combinedWriteService = docEmbedderRouter != null
            ? new dev.nexus.service.db.CombinedWriteService(tenantScope, catalogRepo, docEmbedderRouter, gate3)
            : null;
        var catalogCtx = server.createContext("/v1/catalog",
                new CatalogHandler(catalogRepo, combinedWriteService, reconcileJobs, chunkKeyAllowlistCheck, manifestFillJobs, taxonomyCoverage));
        catalogCtx.getFilters().addAll(authFilter);

        // /v1/tenants/* + /v1/service-tokens/* — token lifecycle admin (bead nexus-gmiaf.32.3).
        // Shares the live tokenStore + tokenCache so revoke invalidates the cache AuthFilter reads.
        var tokenAdmin = new TokenAdminHandler(tokenStore, tokenCache, java.time.Clock.systemUTC());
        var tenantsCtx = server.createContext("/v1/tenants", tokenAdmin);
        tenantsCtx.getFilters().addAll(authFilter);
        var svcTokensCtx = server.createContext("/v1/service-tokens", tokenAdmin);
        svcTokensCtx.getFilters().addAll(authFilter);

        // /v1/sessions/* — per-session token mint/close (bead nexus-gmiaf.32.4). Tenant from
        // the authenticated bearer; the MCP lifespan mints on session start, closes on end.
        var sessionsCtx = server.createContext("/v1/sessions", new SessionTokenHandler(tokenStore));
        sessionsCtx.getFilters().addAll(authFilter);

        // /v1/data-tokens/* — short-TTL per-tenant DATA tokens minted JIT by a
        // scope=mint credential (nexus-x1h07, conexus RDR-005 A1). Rate-limited
        // + TTL-ceilinged from env; the AuthFilter confines mint credentials to
        // exactly this surface.
        // The limiter is held here (not built inside the handler) so the tenant reset route can evict a
        // tenant's buckets (nexus-0bl77).
        var mintRateLimiter = dev.nexus.service.http.MintRateLimiter.fromEnv(java.time.Clock.systemUTC());
        var dataTokensCtx = server.createContext("/v1/data-tokens",
                dev.nexus.service.http.DataTokenHandler.fromEnv(tokenStore, mintRateLimiter));
        dataTokensCtx.getFilters().addAll(authFilter);

        // /v1/vectors/* — vector endpoints (bead nexus-gmiaf.20; hybrid: RDR-155 P3.2;
        // pgvector serving cutover: RDR-155 P4a.2, bead nexus-1k8s1). Always registered:
        // the handler answers an explicit 503 per route when its backend (pgvector
        // repository for storage/query, embedder router for /embed) is absent — a
        // missing backend is a refusal, never a 404 that masquerades as an unknown route.
        this.vectorHandler = new VectorHandler(docEmbedderRouter, pgVectorRepository, reranker,
                ownerlessWritePolicy, requestLedger, chunkKeyAllowlistCheck, taxonomyCoverage);
        var vectorCtx = server.createContext("/v1/vectors", this.vectorHandler);
        vectorCtx.getFilters().addAll(authFilter);
        log.info("event=vector_endpoints_registered has_embed_router={} has_pgvector={} has_reranker={}",
                docEmbedderRouter != null, pgVectorRepository != null, reranker != null);

        // /v1/admin/chunk-keys/* — RDR-236 Phase 4 Step 3 (nexus-6pfgb.43): the retire-keys sweep and the table-wide
        // add/validate of the chunk CHECKs. Registered always, so an engine without a pgvector repository answers 503
        // rather than a 404 that reads as an unknown route. Nothing in the engine calls these routes; the admin
        // connection the constraint routes run on is bound late, from Main (chunkConstraintAdmin).
        this.chunkKeysAudit = catalogRepo::recordGcAudit;
        final dev.nexus.service.vectors.ChunkKeySweep chunkKeySweep = pgVectorRepository == null ? null
                : new dev.nexus.service.vectors.ChunkKeySweep(tenantScope, pgVectorRepository, gate3);
        var chunkKeysCtx = server.createContext(dev.nexus.service.http.ChunkKeysAdminHandler.PATH,
                new dev.nexus.service.http.ChunkKeysAdminHandler(
                        () -> chunkKeysSweepForTests != null ? chunkKeysSweepForTests : chunkKeySweep,
                        () -> chunkConstraintAdmin,
                        tokenStore::listKnownTenants,
                        () -> chunkKeysAudit,
                        chunkKeysJobs,
                        // A job looks its starter's credential up again at each batch boundary, as the auth filter does.
                        hash -> chunkKeysCredentialLiveForTests != null ? chunkKeysCredentialLiveForTests.test(hash)
                                : tokenCache.resolve(hash).isPresent()));
        chunkKeysCtx.getFilters().addAll(authFilter);

        // /v1/admin/catalog-ttl-check/* (nexus-6pfgb.44) and the manifest CHECK routes (nexus-6pfgb.42), RDR-236: operator steps; nothing calls them, Main binds their admin connections late.
        server.createContext(dev.nexus.service.http.CatalogTtlCheckHandler.PATH,
                new dev.nexus.service.http.CatalogTtlCheckHandler(
                        () -> catalogTtlCheckAdmin, tokenStore::listKnownTenants, tenantScope)).getFilters().addAll(authFilter);
        manifestChecks.register(server, authFilter, tokenStore::listKnownTenants, tenantScope);

        // /v1/admin/validate-constraints — the user-started VALIDATE CONSTRAINT job of the chash width CHECKs (nexus-f3yqd),
        // root token only; never started by the engine. The admin connection it runs on is bound late, from Main.
        var validateConstraintsCtx = server.createContext(dev.nexus.service.http.ValidateConstraintsHandler.PATH,
                new dev.nexus.service.http.ValidateConstraintsHandler(() -> chashConstraintValidator, validateConstraintsJobs));
        validateConstraintsCtx.getFilters().addAll(authFilter);

        // /v1/admin/pci-rebuild — the user-started rebuild of the per-collection indexes the partitioned search's build gate leaves out (nexus-w47y6.19),
        // root token only; never started by the engine. The job is the reconciler's, bound late from Main.
        server.createContext(dev.nexus.service.http.PciRebuildHandler.PATH,
                new dev.nexus.service.http.PciRebuildHandler(() -> pciRebuildJob, () -> { var s = pciBuilderState; return s == null ? null : s.get(); }))
            .getFilters().addAll(authFilter);

        // /v1/tuples/* — RDR-205 Linda tuple space (bead nexus-em75s.4). Registered only when a boot-checked
        // TemplateRegistry was supplied (see the constructor javadoc above): else the route is absent (404), no 503 stub.
        dev.nexus.service.board.BoardOwnerWiring boardOwner = null;   // RDR-252 Step 3: the owner stamper, started with the sweeps below
        if (tupleTemplateRegistry != null) {
            this.tupleRepo = TupleRepository.fromEnv(tenantScope, tupleTemplateRegistry);
            noticeTuples.set(tupleRepo);
            boardOwner = new dev.nexus.service.board.BoardOwnerWiring(tenantScope, tupleRepo, identityRepo, java.time.Clock.systemUTC());
            var tuplesCtx = server.createContext("/v1/tuples", new TupleHandler(tupleRepo, identityFence, boardOwner.hook(), dev.nexus.service.board.AckIdentity.counting(identityRepo)));
            tuplesCtx.getFilters().addAll(authFilter);
        } else {
            this.tupleRepo = null;
        }

        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());

        // TTL sweep: crash-safety backstop for sessions that never called session-close.
        // nexus-4qq1m: CROSS-TENANT — loops every tenant that has ever held a
        // service token (revoked included) through the RLS-scoped per-tenant
        // sweep, plus the default tenant. Stays on the nexus_svc role; no
        // BYPASSRLS connection is required because token-bearing tenants are
        // enumerable from service_tokens (read pre-tenant by design) and any
        // tenant that wrote scratch necessarily presented a token.
        this.sweepScheduler = sweepSchedulerOverride != null ? sweepSchedulerOverride
            : Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "t1-ttl-sweep");
                t.setDaemon(true);
                return t;
            });
        if (boardOwner != null) { boardOwner.start(this.sweepScheduler, new dev.nexus.service.board.BoardOwnerTenants(this::reaperTenants, () -> listTupleSweepTenants(SweepBounds.STATEMENT_TIMEOUT).stream().map(TupleTenantCursor::tenantId).toList())); }   // RDR-252 Step 3: deadline timer and its rebuild
        // The first pass runs ChunkReaper.INITIAL_DELAY after boot, not a full interval (nexus-d94qm, the tuple sweep's
        // sibling): with a six-hour first delay an engine that lives less than six hours never expires T1 rows.
        this.t1SweepTask = surviving("t1_scheduled_sweep_failed", () -> runScheduledSweep(OffsetDateTime.now(ZoneOffset.UTC)));
        this.sweepScheduler.scheduleAtFixedRate(
            this.t1SweepTask, ChunkReaper.INITIAL_DELAY.toSeconds(),
            TimeUnit.HOURS.toSeconds(SWEEP_INTERVAL_HOURS), TimeUnit.SECONDS
        );

        // RDR-205 Phase 1 Step 5 (bead nexus-em75s.5): a SECOND scheduled task on
        // the SAME sweepScheduler, at the SAME cadence, SEPARATE from
        // runScheduledSweep above — that method builds its token-derived tenant
        // set once before its arms; this task's tenant set comes from
        // nexus.tuple_tenants instead (§Technical Design "Sweep"). Only scheduled
        // when this instance was actually wired with a TemplateRegistry — a null
        // tupleRepo mirrors /v1/tuples's own null-registry posture (the feature
        // was never loaded, not that it degraded).
        if (this.tupleRepo != null) {
            this.tupleSweepTask = surviving("tuple_scheduled_sweep_failed",
                () -> runScheduledTupleSweep(OffsetDateTime.now(ZoneOffset.UTC)));
            // The first pass runs ChunkReaper.INITIAL_DELAY after boot, not a full interval (nexus-d94qm, shakeout F5):
            // with a six-hour first delay an engine process that lives less than six hours never sweeps. The
            // cloud census showed expired rows days old (board/ci/nexus-develop ~2,100, directory/* from
            // 2026-10-18); the ledger retention task below and the reaper start the same way, for the same reason.
            this.sweepScheduler.scheduleAtFixedRate(
                this.tupleSweepTask, ChunkReaper.INITIAL_DELAY.toSeconds(),
                TimeUnit.HOURS.toSeconds(SWEEP_INTERVAL_HOURS), TimeUnit.SECONDS
            );
            log.info("event=tuple_sweep_scheduled initial_delay_seconds={} interval_seconds={}",
                ChunkReaper.INITIAL_DELAY.toSeconds(), TimeUnit.HOURS.toSeconds(SWEEP_INTERVAL_HOURS));
        } else {
            this.tupleSweepTask = null;
        }

        // RDR-222 Phase 1 (bead nexus-yye8l.3): the request-ledger retention arm, on the SAME sweepScheduler, every
        // SWEEP_INTERVAL_HOURS. The first pass runs ChunkReaper.INITIAL_DELAY after boot, not a full interval, as the
        // reaper's does: an engine that restarts more often than every six hours must still prune. It is not gated
        // on the vector backend or the tuple registry: the ledger is a plain table.
        this.requestLedgerRetentionDays = dev.nexus.service.db.RequestLedger.resolveRetentionDays(System::getenv);
        this.requestLedgerRetentionTask = surviving("request_ledger_retention_failed",
            () -> runScheduledLedgerRetention(OffsetDateTime.now(ZoneOffset.UTC)));
        this.sweepScheduler.scheduleAtFixedRate(
            this.requestLedgerRetentionTask, ChunkReaper.INITIAL_DELAY.toSeconds(),
            TimeUnit.HOURS.toSeconds(SWEEP_INTERVAL_HOURS), TimeUnit.SECONDS
        );

        // RDR-192 Step 9 (bead nexus-2x9xa): the state-derived chunk reaper, a THIRD scheduled task on the SAME
        // sweepScheduler, at its own interval (NX_REAPER_INTERVAL_SECONDS, default one hour). It recomputes what
        // is reapable from the manifest on every pass, so it is the safety net for the post-commit sweep's
        // fail-open paths and keeps no drop set. It quarantines, never hard-deletes. Tenants are the ones the T1
        // sweep visits: the default tenant plus every token-bearing tenant (nexus.chunks is FORCE RLS, so a
        // tenant cannot be enumerated from the chunks table itself).
        // The same pass also expires the quarantine it filled (reaper_expire_quarantine, 14 days, only the chunks
        // it tagged; the client's gc_expire_quarantine skips those in turn), and, for quarantine-knowledge__*
        // siblings only, the rows a client moved (reaper_expire_client_quarantine, nexus-wbfpw.75), so ONE kill switch
        // (NX_REAPER_ENABLED) and ONE wall-clock budget cover both. The first pass runs ChunkReaper.INITIAL_DELAY
        // after boot, not a full interval: an engine that restarts more often than hourly must still reap.
        ChunkReaper.Settings reaperSettings = ChunkReaper.Settings.fromEnv(System::getenv);
        if (pgVectorRepository != null && reaperSettings.enabled()) {
            var reaperStore = new dev.nexus.service.vectors.ReaperRepository(tenantScope, gate3);
            ChunkReaper reaper = new ChunkReaper(
                reaperStore, pgVectorRepository, catalogRepo,
                new dev.nexus.service.db.Rdr192BackfillGate(ladderRepo, ChunkReaper.emptyTenantProbe(reaperStore)),
                this::reaperTenants, reaperSettings, java.time.Clock.systemUTC());
            this.chunkReaper = reaper;
            // The Runnable the scheduler runs, held in a field so a test runs THAT object and not a copy of its
            // body: a test that called reaper.run() directly stayed green with the schedule turned into a no-op.
            this.reaperScheduledTask = surviving("reaper_scheduled_run_failed", reaper::run);
            this.sweepScheduler.scheduleWithFixedDelay(
                this.reaperScheduledTask,
                ChunkReaper.INITIAL_DELAY.toSeconds(), reaperSettings.interval().toSeconds(), TimeUnit.SECONDS
            );
            log.info("event=reaper_scheduled initial_delay_seconds={} interval_seconds={} batch_size={} "
                    + "floor_fraction={} floor_min_chunks={} census_timeout_seconds={} wall_clock_budget_seconds={} "
                    + "quarantine_retention_days={} floor_exempt_collections={} "
                    + "client_quarantine_retention_days={}",
                ChunkReaper.INITIAL_DELAY.toSeconds(), reaperSettings.interval().toSeconds(),
                reaperSettings.batchSize(), reaperSettings.floorFraction(), reaperSettings.floorMinChunks(),
                reaperSettings.censusTimeout().toSeconds(), reaperSettings.wallClockBudget().toSeconds(),
                reaperSettings.quarantineRetention().toDays(), new java.util.TreeSet<>(reaperSettings.floorExemptCollections()),
                reaperSettings.clientQuarantineRetention().toDays());
        } else {
            this.chunkReaper = null;
            this.reaperScheduledTask = null;
            log.info("event=reaper_not_scheduled has_pgvector={} enabled={}",
                pgVectorRepository != null, reaperSettings.enabled());
        }

        // RDR-210 Phase 6 Step 2 (bead nexus-f98bg): the re-embed job runner, local engine only. Its own thread
        // (a batch can run for minutes). The first pass runs a few seconds after boot, which is the boot pickup of
        // any job left planned, running or in cutover; the control routes wake it through kickReembed().
        // Tenants are the reaper's: the default tenant plus every token-bearing one, since the job tables are FORCE RLS.
        var reembedJobs = new dev.nexus.service.db.ReembedJobRepository(tenantScope, gate3);
        var reembedReader = new dev.nexus.service.db.ReembedSourceReader(tenantScope, gate3);
        if (localEngineEnabled(env) && combinedWriteService != null) {
            var runner = new dev.nexus.service.reembed.ReembedRunner(
                reembedJobs,
                reembedReader, catalogRepo, combinedWriteService,
                this::reaperTenants,
                reembedSettings != null ? reembedSettings : dev.nexus.service.reembed.ReembedRunner.Settings.DEFAULT);
            this.reembedRunner = runner;
            this.reembedExecutor = reembedExecutorOverride != null ? reembedExecutorOverride
                : Executors.newSingleThreadScheduledExecutor(r -> {
                    Thread t = new Thread(r, "reembed-runner");
                    t.setDaemon(true);
                    return t;
                });
            // Held in a field so a test runs THIS object, as reaperScheduledTask: a test that called runner.tick()
            // directly stayed green with the schedule turned into a no-op.
            this.reembedScheduledTask = surviving("reembed_runner_failed", runner::tick);
            this.reembedExecutor.scheduleWithFixedDelay(this.reembedScheduledTask,
                REEMBED_INITIAL_DELAY_SECONDS, REEMBED_INTERVAL_SECONDS, TimeUnit.SECONDS);
            log.info("event=reembed_runner_scheduled initial_delay_seconds={} interval_seconds={}",
                REEMBED_INITIAL_DELAY_SECONDS, REEMBED_INTERVAL_SECONDS);
        } else {
            this.reembedRunner = null;
            this.reembedExecutor = null;
            this.reembedScheduledTask = null;
            log.info("event=reembed_runner_not_scheduled engine_local={} has_embedder={}",
                localEngineEnabled(env), combinedWriteService != null);
        }

        // The re-embed job control routes (nexus-f98bg, Step 2). Always registered, so an engine without a runner
        // answers 503 naming local mode rather than a 404 that reads as an unknown route. The longest-prefix context
        // wins over /v1/vectors above.
        String reembedUnavailable = reembedRunner != null ? null
            : !localEngineEnabled(env)
                ? "re-embed jobs run only on a local engine: this engine was not started with " + ENGINE_LOCAL_ENV
                    + "=1 (local mode)"
                : "re-embed jobs need an embedder and this engine has none";
        var reembedCtx = server.createContext(dev.nexus.service.http.ReembedHandler.PATH,
                new dev.nexus.service.http.ReembedHandler(reembedJobs, catalogRepo, reembedReader,
                        reembedUnavailable, this::kickReembed, () -> {
                            var override = reembedServedModelsForTests;
                            if (override != null) {
                                return override.get();
                            }
                            return docEmbedderRouter == null ? null : docEmbedderRouter.availableModels();
                        }));
        reembedCtx.getFilters().addAll(authFilter);

        // RDR-248 (nexus-csayy.2): the tenant export session routes. Always registered; sessions come from the env.
        this.exportSessions = new dev.nexus.service.db.TenantExportSessions(dataSource,
                dev.nexus.service.db.TenantExportSessions.Config.forDataSource(System::getenv, dataSource), java.time.Clock.systemUTC());
        server.createContext(dev.nexus.service.http.TenantExportHandler.PATH,
                new dev.nexus.service.http.TenantExportHandler(() -> exportSessions, versionHandler::engineVersion,
                        versionHandler::schemaChangesetCount)).getFilters().addAll(authFilter);
        importWiring.register(server, authFilter, dataSource, () -> exportSessions, versionHandler::schemaChangesetCount, () -> docEmbedderRouter == null ? null : docEmbedderRouter.availableModels());

        // Bead nexus-0bl77 (rtg20 phase A): the test-only tenant reset route. Registered LAST so every structure it
        // evicts (tuple repo, reaper) is already assigned; absent (404) unless NX_TEST_TENANT_RESET_ROUTE=1.
        this.tenantKeyedState = List.copyOf(tenantKeyedState(mintRateLimiter, pgVectorRepository, boardOwner));
        if (tenantResetRoute) {
            var resetCtx = server.createContext(dev.nexus.service.http.TenantResetHandler.PATH,
                    new dev.nexus.service.http.TenantResetHandler(this.tenantKeyedState, pciEnabled));
            resetCtx.getFilters().addAll(authFilter);
            log.warn("event=test_tenant_reset_route_enabled path={} evictors={}",
                    dev.nexus.service.http.TenantResetHandler.PATH,
                    this.tenantKeyedState.stream().map(dev.nexus.service.db.TenantKeyedState::name).toList());
        }
    }

    /** How long the tuple evictor waits for an aborted tenant's parked waits to leave before dropping its groups. */
    private static final java.time.Duration TENANT_RESET_TUPLE_BOUND = java.time.Duration.ofSeconds(5);

    /**
     * Every JVM structure keyed by tenant, with the call that clears a tenant from it (bead nexus-0bl77). The names
     * are the ones {@code TenantKeyedStateGateTest} lists against the fields they clear; adding a tenant-keyed
     * structure means adding it here AND to that table, or the gate fails.
     */
    private List<dev.nexus.service.db.TenantKeyedState> tenantKeyedState(
            dev.nexus.service.http.MintRateLimiter mintRateLimiter, PgVectorRepository pgVectorRepository, dev.nexus.service.board.BoardOwnerWiring boardOwner) {
        // TokenCache FIRST (code review B3): it is the one that closes the dead test's bearer. Evicting it before the
        // tuple evictor, which may wait up to TENANT_RESET_TUPLE_BOUND, keeps the window in which the old token still
        // authenticates as short as the first call, instead of the length of that wait.
        return List.of(
            dev.nexus.service.db.TenantKeyedState.of("TokenCache", tokenCache::invalidateTenant),
            dev.nexus.service.db.TenantKeyedState.of("TupleWaitRegistry",
                t -> tupleRepo == null ? 0 : tupleRepo.abortTenantWaiters(t, TENANT_RESET_TUPLE_BOUND)),
            dev.nexus.service.db.TenantKeyedState.of("CollectionRegistry",
                dev.nexus.service.db.CollectionRegistry.shared()::evictTenant),
            dev.nexus.service.db.TenantKeyedState.of("CatalogRepository.ghostSweepCheckedTenants",
                catalogRepo::evictGhostSweepTenant),
            dev.nexus.service.db.TenantKeyedState.of("MintRateLimiter", mintRateLimiter::evictTenant),
            dev.nexus.service.db.TenantKeyedState.of("OwnerlessLogLimiter",
                t -> (pgVectorRepository == null ? 0 : pgVectorRepository.evictOwnerlessLogTenant(t))
                    + chunkKeyAllowlistCheck.evictTenant(t)),
            dev.nexus.service.db.TenantKeyedState.of("ChunkReaper",
                t -> chunkReaper == null ? 0 : chunkReaper.evictTenant(t)),
            dev.nexus.service.db.TenantKeyedState.of("NexusService.dataSweepFailuresByTenant",
                t -> dataSweepFailuresByTenant.remove(t) != null ? 1 : 0),
            dev.nexus.service.db.TenantKeyedState.of("ChunkKeysSweepJobs", chunkKeysJobs::evictTenant),
            dev.nexus.service.db.TenantKeyedState.of("TenantExportSessions", t -> exportSessions.evictTenant(t)),
            dev.nexus.service.db.TenantKeyedState.of("TenantImportSessions", importWiring::evictTenant),
            dev.nexus.service.db.TenantKeyedState.of("EngineJobs.reconcile", reconcileJobs::evictTenant),
            dev.nexus.service.db.TenantKeyedState.of("EngineJobs.manifestFill", manifestFillJobs::evictTenant), dev.nexus.service.db.TenantKeyedState.of("TaxonomyCoverage", t -> taxonomyCoverage().evictTenant(t)),
            dev.nexus.service.db.TenantKeyedState.of("AckDeadlineTimer", t -> boardOwner == null ? 0 : boardOwner.timer().evictTenant(t)),
            dev.nexus.service.db.TenantKeyedState.of("ValidateConstraintsJobs", t -> dev.nexus.service.http.ValidateConstraintsJobs.forgetTenant(validateConstraintsJobs, t)));
    }

    public TenantImportWiring importWiring() { return importWiring; }   // nexus-csayy.6: the import sessions and the singleton-lock fact
    public dev.nexus.service.db.TenantExportSessions exportSessions() { return exportSessions; }   // an import test builds its sessions over these

    /** Test seam (nexus-csayy.2): replace the export sessions (a test's own bounds and clock); the old ones close. */
    public void exportSessions(dev.nexus.service.db.TenantExportSessions replacement) { var old = exportSessions; exportSessions = replacement; old.close(); }

    /** The evictors the tenant reset route runs, in order; empty-safe, built whether or not the route is enabled. */
    List<dev.nexus.service.db.TenantKeyedState> tenantKeyedState() {
        return tenantKeyedState;
    }

    /**
     * The reaper's tenants: the default tenant plus every tenant that holds a row in {@code service_tokens}, as
     * {@link #runScheduledSweep}. {@code nexus.chunks} is FORCE RLS, so a tenant cannot be enumerated from the chunks
     * table itself. A tenant with chunks and no {@code service_tokens} row (a scope=data JIT token row is deleted 7
     * days after it expires, so an idle cloud tenant can lose its last one) is NOT visited until it holds a token
     * again: the safe direction, a liveness gap, never a wrong deletion.
     */
    private List<String> reaperTenants() {
        var out = new java.util.LinkedHashSet<String>();
        out.add(DEFAULT_TENANT);
        out.addAll(tokenStore.listKnownTenants(SweepBounds.STATEMENT_TIMEOUT));
        return List.copyOf(out);
    }

    /**
     * The tenants the query ring's 30-day delete visits (nexus-4lnn1.1.3): {@link #reaperTenants()} together with
     * every tenant in {@code request_ledger_tenants}, the set ledger retention visits. If reading the registry
     * throws, the reaper's tenants are still returned. A tenant with ring rows, no {@code service_tokens} row and no
     * ledger row (a search writes no ledger row; only the keyed sweep routes do) is not in this list; the reconciler
     * adds the tenants of its catalog snapshot's leaves, which reach it (nexus-4lnn1.1.7).
     */
    List<String> ringTenants() {
        var tenants = new java.util.LinkedHashSet<String>(reaperTenants());
        try {
            tenants.addAll(requestLedger.ledgerTenants(SweepBounds.STATEMENT_TIMEOUT));
        } catch (RuntimeException e) {
            log.warn("event=request_ledger_tenants_list_failed; the query ring expires for the reaper tenants only "
                    + "this pass", e);
        }
        return List.copyOf(tenants);
    }

    /** Bind the recall canary's query ring to the vector routes (Main, once the router's index set exists). */
    void queryRing(dev.nexus.service.vectors.PciQueryRing ring) {
        vectorHandler.queryRing(ring);
    }

    /** The scheduled reaper, or null when none was wired. Package-private for the wiring test. */
    ChunkReaper chunkReaper() {
        return chunkReaper;
    }

    /**
     * The very {@link Runnable} the scheduler runs for the reaper, or null when none was wired. Package-private: the
     * wiring test runs THIS object, so a schedule turned into a no-op fails it.
     */
    Runnable reaperScheduledTask() {
        return reaperScheduledTask;
    }

    /** Test seam for the re-embed routes' served-models read (nexus-q6t89); null restores the router. */
    void setReembedServedModelsForTests(java.util.function.Supplier<java.util.List<String>> served) {
        this.reembedServedModelsForTests = served;
    }

    /** The re-embed job runner, or null when none was wired (not the local engine, or no embedder). Package-private. */
    dev.nexus.service.reembed.ReembedRunner reembedRunner() {
        return reembedRunner;
    }

    /**
     * The very {@link Runnable} the runner's executor runs, or null when no runner was wired. Package-private: the
     * wiring test runs this object, so it fails when the schedule is a no-op.
     */
    Runnable reembedScheduledTask() {
        return reembedScheduledTask;
    }

    /**
     * Ask the runner to run now instead of waiting out its interval; a no-op when no runner is wired. For the
     * control routes that start, resume or abort a job. The single runner thread serialises it with a scheduled pass.
     */
    void kickReembed() {
        ScheduledExecutorService executor = reembedExecutor;
        if (executor != null && !executor.isShutdown()) {
            executor.execute(reembedScheduledTask);
        }
    }

    /**
     * The reaper's liveness as {@code GET /v1/status} reports it: null when none is scheduled in this process (the
     * route then says {@code enabled:false}). Read through a method, not a captured field, because the status route
     * is registered before the reaper is built.
     */
    dev.nexus.service.http.StatusHandler.ReaperStatus reaperStatus() {
        ChunkReaper r = chunkReaper;
        if (r == null) return null;
        ChunkReaper.LastPass last = r.lastPass();
        return new dev.nexus.service.http.StatusHandler.ReaperStatus(true, r.settings().interval().toSeconds(),
            r.settings().wallClockBudget().toSeconds(), r.lastCompletedPassAt(), r.failedPassesTotal(),
            last == null ? null : new dev.nexus.service.http.StatusHandler.ReaperStatus.LastPass(
                last.tenantsVisited(), last.tenantsErrored(), last.tenantsRefused(), last.tenantsEmpty()));
    }

    /**
     * Bind the source of {@code per_collection_indexes} on {@code GET /v1/status} (nexus-43ulx.23). {@code Main}
     * calls it once the sweep and the reconciler exist; the supplier must answer from values those hold, with no
     * catalog query, because the route is unauthenticated and polled.
     */
    public void perCollectionIndexes(
            java.util.function.Supplier<dev.nexus.service.http.StatusHandler.PerCollectionIndexes> supplier) {
        this.perCollectionIndexes = supplier;
    }

    /**
     * Bind the registry behind {@code GET /v1/status}'s {@code boot_work} (nexus-f3yqd.3). {@code Main} builds one and
     * hands it here and to the producers; the route reads {@link BootWorkRegistry#snapshot}, memory only.
     */
    public void bootWork(BootWorkRegistry registry) {
        this.bootWork = registry;
    }

    /**
     * Bind the boot posture ({@code embedding_profile}, {@code reranker}, {@code embedding_degraded}) that
     * {@code /version} and {@code GET /v1/status} report (nexus-un7vj). {@code Main} calls it once, before
     * {@link #start()}; null unbinds, and both routes then omit the keys.
     */
    public void embedPosture(dev.nexus.service.http.EmbedPosture posture) {
        this.embedPosture = posture;
    }

    /**
     * Bind the source of {@code chunks_leaf_bloat} on {@code GET /v1/status} (nexus-dxsjc). {@code Main} calls it once
     * the leaf bloat sweep exists; the supplier must answer from the sweep's cache, with no catalog query.
     */
    public void chunksLeafBloat(
            java.util.function.Supplier<dev.nexus.service.http.StatusHandler.ChunksLeafBloat> supplier) {
        this.chunksLeafBloat = supplier;
    }

    /**
     * Bind the source of {@code GET /v1/admin/chunks-leaves} (nexus-i827c). {@code Main} calls it once the leaf bloat
     * sweep exists; {@code view} must answer from the sweep's cache, with no catalog query.
     */
    public void chunksLeaves(java.util.function.Supplier<dev.nexus.service.vectors.LeafBloatSweep.Status> view,
                             java.util.function.Supplier<Long> sweepSeconds) {
        chunksLeaves(view, sweepSeconds, null);
    }

    /**
     * As above, with the recall canary's status (RDR-230 Phase 1, Sam, 2026-11-06): its per-index entries are the
     * {@code canary_indexes} key of this operator-only route, which {@code GET /v1/status} does not carry. {@code canary}
     * must answer from the reconciler's memory; a null supplier, or one answering null, omits the key.
     */
    public void chunksLeaves(java.util.function.Supplier<dev.nexus.service.vectors.LeafBloatSweep.Status> view,
                             java.util.function.Supplier<Long> sweepSeconds,
                             java.util.function.Supplier<dev.nexus.service.vectors.PciMaintenanceStatus> canary) {
        this.chunksLeavesView = view;
        this.chunksLeavesSweepSeconds = sweepSeconds;
        this.chunksLeavesCanary = canary;
    }

    /**
     * Bind the admin-connection DDL behind the chunk-constraint routes (nexus-6pfgb.43). {@code Main} calls it once,
     * with the same {@code NX_DB_ADMIN_*} values the migrator and the index builder use; until then the routes answer
     * 503.
     */
    public void chunkConstraintAdmin(dev.nexus.service.vectors.ChunkConstraintAdmin admin) {
        this.chunkConstraintAdmin = admin;
    }

    /** Bind the admin-connection DDL behind the catalog TTL CHECK routes (nexus-6pfgb.44); {@code Main} calls it once, until then they answer 503. */
    public void catalogTtlCheckAdmin(dev.nexus.service.db.CatalogTtlCheckAdmin admin) {
        this.catalogTtlCheckAdmin = admin;
    }

    /** Bind the reconciler's rebuild job and builder state behind {@code /v1/admin/pci-rebuild} (nexus-w47y6.19); until then the route answers 503. */
    public void pciRebuild(dev.nexus.service.vectors.PciRebuildJob job, java.util.function.Supplier<String> builderState) {
        this.pciBuilderState = builderState;
        this.pciRebuildJob = job;
    }

    /** The manifest CHECK routes' admin binding (nexus-6pfgb.42); {@code Main} binds it once, until then they answer 503. */
    public ManifestCheckWiring manifestChecks() { return manifestChecks; }

    /**
     * Bind the admin-connection VALIDATE behind {@code POST /v1/admin/validate-constraints} (nexus-f3yqd). {@code Main} calls
     * it once, with the same {@code NX_DB_ADMIN_*} values; until then the route answers 503. Binding runs nothing: the job
     * starts only when a user sends the POST.
     */
    public void chashConstraintValidator(dev.nexus.service.db.ChashConstraintValidator validator) {
        this.chashConstraintValidator = validator;
    }

    /**
     * As {@link #chashConstraintValidator(dev.nexus.service.db.ChashConstraintValidator)} over {@code admin}, with this
     * service's tenant scope and known-tenant list, so a refused table's bad rows can be counted by tenant.
     */
    public void chashConstraintValidator(dev.nexus.service.db.AdminConnection admin) {
        this.chashConstraintValidator = new dev.nexus.service.db.ChashConstraintValidator(admin, tenantScope,
            tokenStore::listKnownTenants, gate3);
    }

    /**
     * Bind the engine-start drain of the retired {@code aspect_extraction_queue} table (nexus-hbnml) and schedule it
     * once, {@value #ASPECT_QUEUE_DRAIN_DELAY_SECONDS} seconds after the call, on the sweep thread. {@code Main}
     * calls it once with the same {@code NX_DB_ADMIN_*} values the migrator uses (the table's owner, which can count
     * every tenant's rows). Idempotent: a boot with no table, or an empty one, does nothing but record that.
     */
    public void aspectQueueDrain(dev.nexus.service.db.AdminConnection admin) {
        aspectQueueDrain(new dev.nexus.service.db.AspectQueueDrain(tenantScope, tupleRepo,
            new dev.nexus.service.db.AspectQueueDrain.AdminCensus(admin), this::reaperTenants, gate3));
    }

    /** {@link #aspectQueueDrain(dev.nexus.service.db.AdminConnection)} with the drain supplied (tests). */
    void aspectQueueDrain(dev.nexus.service.db.AspectQueueDrain drain) {
        this.aspectQueueDrain = drain;
        this.sweepScheduler.schedule(surviving("aspect_queue_drain_failed", this::runAspectQueueDrain),
            ASPECT_QUEUE_DRAIN_DELAY_SECONDS, TimeUnit.SECONDS);
    }

    /** Runs the bound drain now and records its result. Package-private: the scheduled task and the tests run THIS. */
    dev.nexus.service.db.AspectQueueDrain.Result runAspectQueueDrain() {
        var drain = aspectQueueDrain;
        if (drain == null) {
            return null;
        }
        var result = drain.run();
        this.aspectQueueDrainResult = result;
        return result;
    }

    /** The last drain result, or null before the drain has run (keys omitted). */
    dev.nexus.service.db.AspectQueueDrain.Result aspectQueueDrainStatus() {
        return aspectQueueDrainResult;
    }

    /**
     * Replace the sink behind the retire-keys sweep's root audit (nexus-6pfgb.43): tests use it to make the audit
     * unavailable ({@code null}) or failing; production leaves the catalog repository's {@code recordGcAudit} bound.
     */
    public void chunkKeysAudit(dev.nexus.service.http.ChunkKeysAdminHandler.Audit audit) {
        this.chunkKeysAudit = audit;
    }

    /**
     * Test seam (nexus-v75nw): serve the chunk-keys routes from {@code sweep}, so a test can make the count slow; null
     * restores the engine's own.
     */
    void chunkKeysSweepForTests(dev.nexus.service.vectors.ChunkKeySweep sweep) {
        this.chunkKeysSweepForTests = sweep;
    }

    /**
     * Test seam (nexus-v75nw): replaces the credential lookup an apply job makes at each boundary (it is given the
     * bearer's hash), so a test can hold the job at a boundary; null restores the token cache's.
     */
    void chunkKeysCredentialLiveForTests(java.util.function.Predicate<String> live) {
        this.chunkKeysCredentialLiveForTests = live;
    }

    /** Test seam (nexus-v75nw): the registry the asynchronous dry runs live in, to run the tenant reset's evictor. */
    dev.nexus.service.http.ChunkKeysSweepJobs chunkKeysJobsForTests() {
        return chunkKeysJobs;
    }

    dev.nexus.service.http.EngineJobs<Void> reconcileJobsForTests() {
        return reconcileJobs;
    }

    /** Test seam (nexus-f3yqd): the registry the manifest fill jobs live in, to stop one at a batch boundary. */
    dev.nexus.service.http.EngineJobs<dev.nexus.service.http.ManifestFillJobs.Progress> manifestFillJobsForTests() {
        return manifestFillJobs;
    }

    /** Test seam (nexus-f3yqd): the registry the chash VALIDATE job lives in. */
    dev.nexus.service.http.EngineJobs<dev.nexus.service.http.ValidateConstraintsJobs.Progress> validateConstraintsJobsForTests() {
        return validateConstraintsJobs;
    }

    /** The sink bound now (see {@link #chunkKeysAudit(dev.nexus.service.http.ChunkKeysAdminHandler.Audit)}). */
    public dev.nexus.service.http.ChunkKeysAdminHandler.Audit chunkKeysAudit() {
        return chunkKeysAudit;
    }

    /** The bound object, or null before {@link #chunksLeafBloat(java.util.function.Supplier)} (key omitted). */
    dev.nexus.service.http.StatusHandler.ChunksLeafBloat chunksLeafBloatStatus() {
        var supplier = chunksLeafBloat;
        return supplier == null ? null : supplier.get();
    }

    /** The bound object, or null before {@link #perCollectionIndexes(java.util.function.Supplier)} (key omitted). */
    dev.nexus.service.http.StatusHandler.PerCollectionIndexes perCollectionIndexesStatus() {
        var supplier = perCollectionIndexes;
        return supplier == null ? null : supplier.get();
    }

    /**
     * A scheduled task that cannot end its own schedule. {@code scheduleAtFixedRate} and
     * {@code scheduleWithFixedDelay} both suppress every later run of a task whose {@link Runnable} threw, and the
     * three scheduled tasks (T1 sweep, tuple sweep, chunk reaper) share one thread, so an {@link Error}
     * (OutOfMemoryError, StackOverflowError, NoClassDefFoundError) caught by a {@code catch (Exception)} that does
     * not cover it stops the task for the life of the process, with no log line and no alarm
     * (nexus-wbfpw.56, RDR-192 Phase 3 gate S5). Everything is caught here and logged; the schedule stays alive.
     */
    static Runnable surviving(String event, Runnable task) {
        return () -> {
            try {
                task.run();
            } catch (Throwable t) {
                if (t instanceof Error) {
                    log.error("event={} error_class={} error={}", event, t.getClass().getName(), t.getMessage(), t);
                } else {
                    log.warn("event={} error={}", event, t.getMessage(), t);
                }
            }
        };
    }

    /**
     * One cycle of the request-ledger retention arm (RDR-222 Phase 1, bead nexus-yye8l.3): one
     * {@code withTenant} delete pass per tenant, cutoff = {@code now} minus the retention days. Tenants are
     * {@link #reaperTenants()} (the default tenant plus every tenant in {@code service_tokens}) together with every
     * tenant in {@code request_ledger_tenants}, which a BEFORE INSERT trigger on the ledger fills with the tenant of
     * each ledger row (nexus-yye8l.21; vectors-046 also backfilled the tenants already holding rows). The second set
     * is what reaches a tenant that lost its last token: the ledger is FORCE RLS, so its tenants cannot be listed
     * from the ledger itself. If reading that set throws, it is logged and the cycle still runs the reaper's
     * tenants. Not {@link #runScheduledTupleSweep}'s
     * {@code tuple_tenants}, which is tuple-specific, and no other tenant enumeration changes. A live lease is
     * later than the cutoff, so a running attempt's row is never deleted. A tenant's failure is logged and the
     * next still runs. Package-private so a test drives the exact method the scheduler runs.
     */
    List<dev.nexus.service.db.RequestLedger.RetentionPass> runScheduledLedgerRetention(OffsetDateTime now) {
        var tenants = new java.util.LinkedHashSet<String>(reaperTenants());
        try {
            tenants.addAll(requestLedger.ledgerTenants(SweepBounds.STATEMENT_TIMEOUT));
        } catch (RuntimeException e) {
            // The registry read failed: still run the passes for the reaper's tenants this cycle, and the next
            // cycle reads the registry again. A thrown list read must not skip tenants that need no registry.
            log.warn("event=request_ledger_tenants_list_failed; retention runs for the reaper tenants only this cycle", e);
        }
        return requestLedger.retainAll(List.copyOf(tenants), now.minusDays(requestLedgerRetentionDays));
    }

    /** The one request ledger the keyed handlers and the status route share. Package-private so a route test can drive its claim seam. */
    dev.nexus.service.db.RequestLedger requestLedgerForTests() {
        return requestLedger;
    }

    /** The Runnable the scheduler runs for the tuple sweep, or null without a tuple repo. Package-private for the wiring test. */
    Runnable tupleSweepTask() {
        return tupleSweepTask;
    }

    /** The Runnable the scheduler runs for the T1 TTL sweep. Package-private for the wiring test. */
    Runnable t1SweepTask() {
        return t1SweepTask;
    }

    /** The Runnable the scheduler runs for ledger retention. Package-private for the wiring test. */
    Runnable requestLedgerRetentionTask() {
        return requestLedgerRetentionTask;
    }

    /** The tenant set the scheduled reaper visits. Package-private for the wiring test. */
    List<String> reaperTenantsForTests() {
        return reaperTenants();
    }

    /**
     * Start the HTTP server (non-blocking).
     *
     * <p>RDR-229 Phase 3 blocking row 15 (nexus-p2m1x.22): the registry's caches are process-wide, so a row another engine in this
     * JVM cached from another database must not answer this engine's first request. Before serving, the engine empties them
     * ({@link dev.nexus.service.db.CollectionRegistry#evictAll}); an evict only ever sends the next lookup to the database, so it
     * is safe whatever was cached. A JVM serves one engine in production (EngineSingletonLock); a test fork runs many in turn.
     */
    public void start() {
        int dropped = dev.nexus.service.db.CollectionRegistry.evictAll();
        if (dropped > 0) {
            log.info("event=registry_cache_evicted_at_start rows={}", dropped);
        }
        server.start();
        log.info("event=service_started port={}", getPort());
    }

    /**
     * One cycle of the {@code t1-ttl-sweep} loop, extracted from the scheduler
     * lambda so the WIRING is testable and not merely the three methods it calls.
     *
     * <p>nexus-lgiqw: before this extraction nothing exercised the loop at all —
     * every arm's own unit test passed while nothing proved the scheduler invoked
     * it, so removing an arm would have left the whole suite green. The counters
     * are returned rather than only logged for the same reason: the aggregate line
     * is the reaper's tripwire, and a tripwire nothing asserts on is not one.
     *
     * <p>Package-private and time-injected deliberately. The scheduler passes the
     * real clock; tests pass a fixed instant.
     *
     * @param now the cycle's reference instant
     * @return per-arm deletion counts for this cycle
     */
    // EVERY ARM IS BOUNDED BY SweepBounds.STATEMENT_TIMEOUT (nexus-lgiqw). Read its
    // javadoc before changing any of this; the short version:
    //
    // This cycle is single-threaded across every tenant and all three arms, so one
    // blocked statement used to stall the entire cycle, for every other tenant, with
    // no ceiling — and silently, because this is a daemon thread with no exception,
    // no restart, and no alarm on the ABSENCE of the completion line below.
    // The bound is passed to EVERY arm rather than just the newest: bounding one of
    // three leaves the cycle unbounded and buys only an arm that behaves differently
    // from its siblings. The hazard belongs to the loop, so the bound does too.
    //
    // A cancelled statement is safe here because every sweep is idempotent and
    // cumulative — the rows simply wait for the next cycle, and the per-tenant catch
    // blocks below turn PostgreSQL's 57014 into a logged warning without abandoning
    // the remaining tenants or arms.
    SweepCounts runScheduledSweep(OffsetDateTime now) {
        return runScheduledSweep(now, SweepBounds.STATEMENT_TIMEOUT);
    }

    /**
     * As {@link #runScheduledSweep(OffsetDateTime)}, with the per-statement bound
     * injected. Production always passes {@link SweepBounds#STATEMENT_TIMEOUT};
     * tests pass a short one so that "a blocked statement does not stall the cycle"
     * is a fast assertion rather than a thirty-second one.
     */
    SweepCounts runScheduledSweep(OffsetDateTime now, java.time.Duration statementTimeout) {
        OffsetDateTime cutoff = now.minusHours(SWEEP_TTL_HOURS);
        var tenants = new java.util.LinkedHashSet<String>();
        tenants.add(DEFAULT_TENANT);
        // Bounded too, and deliberately: this runs BEFORE any arm, so an unbounded
        // enumeration would stall the cycle where no per-arm bound can reach it.
        tenants.addAll(tokenStore.listKnownTenants(statementTimeout));
        int total = 0;
        int totalSessionTokens = 0;
        int totalDataTokens = 0;
        // nexus-4tosp: a cycle counts as a data-arm failure only when NO tenant
        // succeeded. One bad tenant among healthy ones is the case the per-tenant
        // catch already handles correctly and must not trip the stall counter.
        boolean dataArmSucceededForAnyTenant = false;
        boolean dataArmFailedForAnyTenant = false;
        // nexus-4tosp: per-CYCLE counts for the run-summary heartbeat below —
        // distinct from the cumulative per-tenant streaks in
        // dataSweepFailuresByTenant, which persist across cycles.
        int dataArmFailedTenantsThisCycle = 0;
        int dataArmStalledTenantsThisCycle = 0;
        for (String tenant : tenants) {
            try {
                int deleted = scratchRepo.sweepTenant(tenant, cutoff, statementTimeout);
                total += deleted;
                log.info("event=t1_scheduled_sweep tenant={} deleted={}", tenant, deleted);
            } catch (Exception ex) {
                // One tenant's failure must not starve the rest of the fleet's sweep.
                log.warn("event=t1_scheduled_sweep_tenant_failed tenant={} error={}",
                    tenant, ex.getMessage(), ex);
            }
            // nexus-t23zk: expired session_tokens backstop, riding the SAME
            // per-tenant loop and schedule as the scratch sweep above (one
            // extra query per tenant, no new thread). closeSession alone
            // leaves a permanent row behind whenever a minting process dies
            // without calling it (crashed MCP, killed dispatch, reboot) —
            // inert (auth checks expires_at live) but otherwise never deleted.
            try {
                int sessionDeleted = tokenStore.sweepExpiredSessions(
                    tenant, now.toInstant(), statementTimeout);
                totalSessionTokens += sessionDeleted;
            } catch (Exception ex) {
                log.warn("event=t1_scheduled_session_sweep_tenant_failed tenant={} error={}",
                    tenant, ex.getMessage(), ex);
            }
            // nexus-lgiqw: expired scope=data service_tokens reaper, riding
            // this SAME loop and schedule for the same reason as the session
            // arm above. The JIT mint path writes a short-TTL row per (tenant,
            // TTL window) and nothing ever deleted one — expiry was read-time
            // filtering only, so the table grew monotonically (14,308 rows,
            // 14,307 expired, ~313/day, measured 2026-08-25).
            //
            // WHY THIS LOOP CANNOT MISS A TENANT — state this explicitly,
            // because the property is invisible after the fact and a
            // well-meaning refactor that sourced `tenants` from a tenants
            // table instead would silently break it: `tenants` is
            // {DEFAULT_TENANT} ∪ tokenStore.listKnownTenants(), and
            // listKnownTenants() is SELECT DISTINCT tenant_id FROM
            // service_tokens — the very table this arm sweeps. Any tenant
            // holding a sweepable row is in the list by construction.
            try {
                int dataDeleted = dataTokenSweepOverride != null
                    ? dataTokenSweepOverride.apply(tenant)
                    : tokenStore.sweepExpiredDataTokens(
                        tenant, now.toInstant(), Duration.ofDays(SWEEP_DATA_TOKEN_GRACE_DAYS),
                        statementTimeout);
                totalDataTokens += dataDeleted;
                dataArmSucceededForAnyTenant = true;
                // nexus-4tosp: per-tenant recovery. Only worth an INFO line
                // when the tenant had actually crossed the stall threshold —
                // a reset after 1-2 ordinary failures is not news.
                Integer priorFailures = dataSweepFailuresByTenant.remove(tenant);
                if (priorFailures != null && priorFailures >= DATA_SWEEP_STALL_CYCLES) {
                    log.info("event=t1_data_token_sweep_tenant_recovered tenant={} after_failures={}",
                        tenant, priorFailures);
                }
            } catch (Exception ex) {
                dataArmFailedForAnyTenant = true;
                dataArmFailedTenantsThisCycle++;
                log.warn("event=t1_scheduled_data_token_sweep_tenant_failed tenant={} error={}",
                    tenant, ex.getMessage(), ex);
                // nexus-4tosp: per-tenant stall escalation, distinct from the
                // fleet-wide ERROR below. Fires every cycle at or past the
                // threshold (not just on the crossing) so the alarm keeps
                // signaling until the tenant recovers.
                int streak = dataSweepFailuresByTenant.merge(tenant, 1, Integer::sum);
                // Fires on EVERY cycle at/past the threshold, unlike the fleet-wide
                // t1_scheduled_data_token_sweep_stalled gate below, which fires once on
                // the crossing: this arm runs every 6 h and is read from the log window
                // alone (conexus's DATA EFFECTS row), so a once-only line scrolls out of
                // a 24 h window while the tenant is still stalled. Four lines a day per
                // stalled tenant is the intended noise level (nexus-4tosp).
                if (streak >= DATA_SWEEP_STALL_CYCLES) {
                    dataArmStalledTenantsThisCycle++;
                    log.error("event=t1_data_token_sweep_tenant_stalled tenant={} consecutive_failures={} "
                            + "last_error=\"{}\"",
                        tenant, streak, ex.getMessage());
                }
            }
            // hygiene-001 follow-on (coordinator scope addition): plans whose
            // read-time expiry predicate (PlanRepository.notExpiredCondition,
            // shared with listActivePlans/searchPlans/listPlans) says NOT
            // active are filtered out of every read but were never deleted by
            // any sweep — riding this SAME per-tenant loop and 6h schedule,
            // same reasoning as the session/data-token arms above.
            try {
                int plansDeleted = planRepo.deleteExpiredPlans(tenant, statementTimeout);
                log.info("event=plan_ttl_sweep tenant={} deleted={}", tenant, plansDeleted);
            } catch (Exception ex) {
                log.warn("event=plan_ttl_sweep_tenant_failed tenant={} error={}",
                    tenant, ex.getMessage(), ex);
            }
        }
        // nexus-4tosp: ONE line per scheduled run, unconditional (a zero-
        // failure cycle included), so "scheduler never fired" is
        // distinguishable from "fired and failed" from outside the logs.
        log.info("event=t1_scheduled_data_token_sweep_run tenants={} failed={} stalled={}",
            tenants.size(), dataArmFailedTenantsThisCycle, dataArmStalledTenantsThisCycle);
        // Emitted unconditionally, zero-delete cycles included: a cycle that
        // swept nothing must be distinguishable from a cycle that did not run.
        //
        // total_data_tokens_deleted is a BREADCRUMB, not a tripwire. Steady state
        // is ~80 per cycle, so an order-of-magnitude departure means the cadence
        // slipped or accrual changed shape — but this is a log line and NOTHING
        // ALERTS ON IT. It makes that diagnosis possible for someone already
        // looking; it does not detect anything on its own. The design notes for
        // nexus-lgiqw originally called it a tripwire, which claimed a property
        // no code here provides.
        log.info("event=t1_scheduled_sweep_complete tenants={} total_deleted={} "
                + "total_session_tokens_deleted={} total_data_tokens_deleted={}",
            tenants.size(), total, totalSessionTokens, totalDataTokens);

        // nexus-4tosp. The per-tenant catch above is correct and stays: one
        // tenant's failure must not starve the fleet. What was missing is any
        // consequence for it happening EVERY cycle.
        //
        // THIS IS DIAGNOSIS, NOT DETECTION -- do not mistake it for the alarm.
        // There are three failure modes and this counter sees exactly one:
        //   reaped                      sweep_complete present, counts sane
        //   installed but never reaping failure events every cycle   <- this
        //   scheduler never fired       NOTHING at all               <- BLIND
        // If the sweep thread dies or the JVM wedges there are no failures to
        // count, so this counter reads ZERO -- indistinguishable from healthy,
        // silent in the reassuring direction, which is the same shape as the
        // bug it is fixing. The DETECTOR is the ABSENCE of the unconditional
        // t1_scheduled_sweep_complete heartbeat below, alarmed over a window
        // longer than one period; that covers all three modes. This counter
        // only tells you WHICH one, once that alarm fires.
        // (Design credit: conexus-a4, 2026-08-27, who caught that the counter
        // alone reproduces the defect one level up.)
        if (dataArmFailedForAnyTenant && !dataArmSucceededForAnyTenant) {
            int streak = consecutiveDataSweepFailures.incrementAndGet();
            // ERROR only on the crossing, not every cycle after: a line repeated
            // forever is noise, and noise is how a real signal gets blessed away.
            if (streak == DATA_SWEEP_STALL_CYCLES) {
                log.error("event=t1_scheduled_data_token_sweep_stalled consecutive_cycles={} "
                        + "tenants={} — the data-token arm has reaped NOTHING for {} "
                        + "consecutive cycles; expired tokens are accruing unreaped",
                    streak, tenants.size(), streak);
            }
        } else if (dataArmSucceededForAnyTenant) {
            consecutiveDataSweepFailures.set(0);
        }
        return new SweepCounts(tenants.size(), total, totalSessionTokens, totalDataTokens);
    }

    /** Per-arm deletion counts from one {@link #runScheduledSweep} cycle. */
    record SweepCounts(int tenants, int scratch, int sessionTokens, int dataTokens) { }

    // ── tuple sweep (RDR-205 Phase 1 Step 5, bead nexus-em75s.5) ────────────────

    /** One {@code nexus.tuple_tenants} row's sweep-order key. */
    record TupleTenantCursor(String tenantId, OffsetDateTime lastSweptAt) { }

    /**
     * Enumerate every tenant from the non-RLS {@code nexus.tuple_tenants} table,
     * least-recently-swept first ({@code last_swept_at} ASC NULLS FIRST — a
     * never-swept tenant before any swept one), {@code tenant_id} as the
     * tie-break — RDR-205 §Technical Design "Sweep". Bounded by {@code
     * statementTimeout} on THIS statement too (the doctrine {@link
     * #runScheduledSweep}'s own comment states for the token-loop enumeration:
     * bounding one of three arms leaves the cycle unbounded — here, bounding
     * the writes but not the enumeration would do the same). A plain
     * DataSource-backed {@link DSLContext}, not routed through {@link
     * TenantScope}: {@code tuple_tenants} carries no RLS (its own changeset's
     * rationale — it names tenants but holds no tenant-owned data of its own),
     * and this enumeration runs BEFORE any tenant is chosen — the same carve-out
     * {@code TokenStore#listKnownTenants} takes for {@code service_tokens}.
     */
    private List<TupleTenantCursor> listTupleSweepTenants(Duration statementTimeout) {
        return DSL.using(dataSource, SQLDialect.POSTGRES).transactionResult(cfg -> {
            DSLContext tx = DSL.using(cfg);
            SweepBounds.applyStatementTimeout(tx, statementTimeout);
            return tx.select(TUPLE_TENANTS.TENANT_ID, TUPLE_TENANTS.LAST_SWEPT_AT)
                    .from(TUPLE_TENANTS)
                    .orderBy(TUPLE_TENANTS.LAST_SWEPT_AT.asc().nullsFirst(), TUPLE_TENANTS.TENANT_ID.asc())
                    .fetch(r -> new TupleTenantCursor(
                            r.get(TUPLE_TENANTS.TENANT_ID), r.get(TUPLE_TENANTS.LAST_SWEPT_AT)));
        });
    }

    /**
     * Stamp {@code tuple_tenants.last_swept_at = now} for a tenant whose sweep
     * finished CLEANLY this run — the ONLY time this is called (a cut-short
     * tenant keeps its old stamp, per RDR-205 §Technical Design "Sweep").
     */
    private void stampTupleTenantSwept(String tenant, OffsetDateTime now, Duration statementTimeout) {
        DSL.using(dataSource, SQLDialect.POSTGRES).transaction(cfg -> {
            DSLContext tx = DSL.using(cfg);
            SweepBounds.applyStatementTimeout(tx, statementTimeout);
            tx.update(TUPLE_TENANTS)
                    .set(TUPLE_TENANTS.LAST_SWEPT_AT, now)
                    .where(TUPLE_TENANTS.TENANT_ID.eq(tenant))
                    .execute();
        });
    }

    /**
     * Why a {@link #runScheduledTupleSweep} run finished with unswept work remaining
     * (RDR-205 Phase 1 review, bead nexus-em75s.7, replacing the prior plain {@code
     * boolean budgetExhausted}): {@code NONE} when every tenant this run reached
     * completed all three arms; {@code TENANT_CAP} when a tenant's own {@code
     * maxBatchesPerTenant} was reached (self-limiting — the run moves on to the next
     * tenant in the SAME run, never starves the rest); {@code TENANT_ERROR} when a
     * tenant's own arms threw; {@code WALL_CLOCK} when the run's {@code
     * wallClockBudget} was exhausted BEFORE starting the next tenant — the wall clock
     * is checked ONLY at that tenant boundary, never mid-tenant, so a tenant already
     * underway always finishes cleanly or hits its own {@code TENANT_CAP} first; this
     * is the one cause that stops the WHOLE run outright (see
     * {@link #runScheduledTupleSweep(OffsetDateTime, Duration, int, int, Duration)}).
     * Declared in ascending severity ({@link Enum#ordinal()} order) so a run touching
     * more than one incomplete tenant reports the worst cause it reached — the enum
     * constant order below IS that severity order, checked via {@code ordinal()} at
     * every incompleteness site, so reordering these constants changes precedence.
     */
    enum TupleSweepIncompleteCause { NONE, TENANT_CAP, TENANT_ERROR, WALL_CLOCK }

    /**
     * One counted outcome record for the tuple sweep's scheduled run, in the
     * RDR-204 ghost sweep's convention (its RECORD, not its trigger — see
     * {@code CatalogRepository.GhostSweepResult}). {@code scanned} is the
     * release arm's candidate count ({@code == released + deadLettered}, same
     * shape as the ghost sweep's own {@code scanned == } the sum of its
     * dispositions); {@code oldestLastSweptAt} reports the TRUE oldest {@code
     * last_swept_at} across {@code nexus.tuple_tenants} after the run (RDR-205 Phase 1
     * review, bead nexus-em75s.7, Sam's ruling — a tenant is stamped ONLY on a clean
     * finish; see {@code stampTupleTenantSwept} below): {@code now} when every tenant
     * reached this run finished cleanly and was freshly stamped (nothing older
     * remains); the FIRST cut-short tenant's ORIGINAL, unchanged stamp — {@code null}
     * when that tenant had never been swept before — when the run leaves one behind;
     * or {@code null} outright when {@code nexus.tuple_tenants} has no rows at all
     * (nothing has ever called {@code out}).
     *
     * <p>{@code purgeExamined} / {@code logPurgeExamined} (RDR-205 Phase 1 follow-on,
     * bead nexus-em75s.38, review finding M9): the purge-tuples and purge-log arms'
     * own candidate-SELECT row counts ({@link
     * dev.nexus.service.db.TupleRepository.PurgeBatchResult#examined}), independent
     * of {@code purged} / {@code logRowsPurged} (those arms' delete-affected-row
     * counts). {@code scanned} was already this shape for the release arm — {@link
     * dev.nexus.service.db.TupleRepository.ReleaseBatchResult#scanned} is the
     * release-arm SELECT's own row count, captured before either disposition is
     * decided, not derived by summing {@code released + deadLettered} after the
     * fact; it always EQUALS that sum only because the release arm's per-row logic
     * has no third outcome, an invariant of that arm's control flow, not a
     * definitional identity of the field. Before this fix, the purge arms had no
     * counterpart at all: {@code purged}/{@code logRowsPurged} were the ONLY signal
     * for those two arms, and both are delete-affected-row counts — so a purge
     * arm whose SELECT predicate silently matched nothing (a broken predicate, a
     * wrong tenant scope, a dropped index) was reported identically to a genuinely
     * idle table, in both cases zero.
     *
     * <p><b>Reading an all-zero run</b> (documented here, not asserted in code — this
     * record cannot see {@code nexus.tuple_tenants} on its own): a run where {@code
     * scanned}, {@code purgeExamined}, and {@code logPurgeExamined} are ALL zero
     * across every tenant visited is the ordinary healthy-idle state, and every
     * tenant reached is freshly stamped {@code oldestLastSweptAt == now} to prove it
     * (per the paragraph above). If a caller instead finds {@code
     * nexus.tuple_tenants} carrying rows whose {@code last_swept_at} is OLD despite
     * a report of all three examined counts at zero for the run cycle that should
     * have reached them, that combination — stale stamps alongside a report that
     * found nothing to examine — is the broken-arm signal this fix exists to make
     * visible: either the tenant enumeration itself is wrong, or an arm never
     * reached its own SELECT.
     */
    record TupleSweepRunResult(
            int tenantsVisited, OffsetDateTime oldestLastSweptAt,
            int scanned, int released, int deadLettered,
            int purged, int purgeExamined, int logRowsPurged, int logPurgeExamined,
            TupleSweepIncompleteCause incompleteCause) { }

    /**
     * One cycle of the tuple sweep's scheduled task (RDR-205 Phase 1 Step 5,
     * bead nexus-em75s.5) — a SECOND scheduled task on {@link #sweepScheduler}
     * at {@link #SWEEP_INTERVAL_HOURS}, separate from {@link
     * #runScheduledSweep} because that method builds its token-derived tenant
     * set once before its arms. Returns an all-zero, {@code tenantsVisited=0}
     * result when this instance was constructed without a {@link
     * TemplateRegistry} ({@code tupleRepo} is then null — mirrors {@code
     * /v1/tuples}'s own null-registry posture).
     */
    TupleSweepRunResult runScheduledTupleSweep(OffsetDateTime now) {
        return runScheduledTupleSweep(now, SweepBounds.STATEMENT_TIMEOUT,
                TupleSweepSettings.batchSize(), TupleSweepSettings.maxBatchesPerTenant(),
                Duration.ofSeconds(TupleSweepSettings.wallClockBudgetSeconds()));
    }

    /**
     * RDR-205 Phase 1 follow-on (bead nexus-em75s.34): this tenant's total
     * per-visit batch cap ({@code maxBatchesPerTenant}), split into three
     * roughly-equal PER-ARM shares — release (arm index 0), purge-tuples (arm
     * index 1), purge-log (arm index 2) — so no single arm can spend the WHOLE
     * per-tenant budget and starve the other two.
     *
     * <p>THE BUG THIS CLOSES: before this split, all three arms in {@link
     * #runScheduledTupleSweep(OffsetDateTime, Duration, int, int, Duration)}
     * shared ONE counter and ONE cap check, gated on a single {@code complete}
     * flag. A tenant whose release-arm backlog alone exceeded {@code
     * maxBatchesPerTenant} would exhaust the shared cap inside arm 1's own
     * {@code while} loop; arms 2 and 3's loops were guarded on that same {@code
     * complete} flag, so their loop bodies never executed even once for that
     * tenant THIS visit — a release-heavy tenant could starve its own purge
     * arms indefinitely, run after run, even though its purge backlogs were
     * small enough to drain trivially on their own.
     *
     * <p>THE RULE (documented here because it is a real design choice, not the
     * only defensible one): {@code maxBatchesPerTenant} STAYS THE TOTAL across
     * all three arms — the meaning {@value #TUPLE_SWEEP_MAX_BATCHES_PER_TENANT_ENV}'s
     * own javadoc already documents ("summed across its three arms") and that a
     * deployer may already have tuned against real per-visit DB load — rather
     * than becoming a PER-ARM cap, which would silently TRIPLE a tenant's
     * worst-case batch (and therefore row-lock/statement) spend per visit with
     * no change to the env var's value. The three shares this method returns
     * always sum to exactly {@code maxBatchesPerTenant}; nothing here grows the
     * ceiling a deployer already tuned, so an operator watching per-visit load
     * against that ceiling sees no discontinuity from this fix.
     *
     * <p>The split is even with the remainder (0, 1, or 2 leftover batches)
     * going to the earlier arms first — arbitrary but deterministic, and
     * irrelevant once {@code maxBatchesPerTenant} is large enough that ±1 batch
     * does not matter (the production default is 50; every value used in this
     * file's own tests is 3 or larger). Below 3, at least one arm's share is
     * 0 — that arm gets no batches at all this visit, an unavoidable
     * consequence of splitting a cap smaller than the arm count.
     */
    static int tupleSweepArmBatchShare(int maxBatchesPerTenant, int armIndex) {
        int share = maxBatchesPerTenant / 3;
        int remainder = maxBatchesPerTenant % 3;
        return share + (armIndex < remainder ? 1 : 0);
    }

    /**
     * The worse (higher {@link Enum#ordinal()}) of two {@link
     * TupleSweepIncompleteCause} values (fix round, coordinator: sweep-arm
     * isolation). {@link #runScheduledTupleSweep} calls this once per arm's
     * cap-break or catch, the same ordinal-max rule the outer per-run
     * aggregation already applies across TENANTS, now also applied across the
     * three ARMS within one tenant — so a tenant whose arm 1 merely hits its
     * batch-share cap (TENANT_CAP) and whose arm 2 then THROWS (TENANT_ERROR)
     * reports the worse TENANT_ERROR, never silently downgraded back to
     * TENANT_CAP by a later arm's own cap-break reassigning the field.
     */
    private static TupleSweepIncompleteCause worseTupleSweepCause(
            TupleSweepIncompleteCause a, TupleSweepIncompleteCause b) {
        return a.ordinal() >= b.ordinal() ? a : b;
    }

    /**
     * As {@link #runScheduledTupleSweep(OffsetDateTime)}, with every tunable
     * injected — production passes the real settings; tests pass small ones so
     * the budget scenarios (RDR-205 §Test Plan) are fast assertions rather than
     * million-row ones.
     *
     * <p>TWO BOUNDS, because this task shares {@link #sweepScheduler}'s single
     * thread with the T1 crash-safety sweep and would otherwise starve it: (1)
     * {@code statementTimeout}, applied to EVERY statement this task issues,
     * including {@link #listTupleSweepTenants}'s own enumeration; (2) this
     * task's own budget — {@code maxBatchesPerTenant} caps batches spent on ONE
     * tenant before moving to the NEXT tenant in the SAME run (that tenant keeps
     * its old stamp, per RDR-205 §Technical Design "Sweep" — a cut-short tenant
     * is stamped only on a clean finish — and sorts first again next run); {@code
     * wallClockBudget} caps the WHOLE run and is checked ONLY at a tenant
     * boundary, before starting the next tenant — NEVER mid-tenant. A tenant
     * already underway always finishes cleanly or hits {@code maxBatchesPerTenant}
     * first; only then, at the next boundary, can the wall clock stop the task
     * outright. Neither bound is ever checked mid-batch: every batch call is one
     * committed transaction, so the task always stops AT a batch boundary,
     * never inside one.
     *
     * <p>PER-ARM SHARES (RDR-205 Phase 1 follow-on, bead nexus-em75s.34): {@code
     * maxBatchesPerTenant} is split three ways via {@link
     * #tupleSweepArmBatchShare} — release, purge-tuples, purge-log each get their
     * OWN counter checked against their OWN share, so a tenant with a large
     * release-arm backlog can no longer exhaust the whole per-tenant cap on arm 1
     * alone and leave arms 2/3 unrun this visit (see that method's javadoc for the
     * full rationale and the split rule).
     */
    TupleSweepRunResult runScheduledTupleSweep(OffsetDateTime now, Duration statementTimeout,
                                                int batchSize, int maxBatchesPerTenant,
                                                Duration wallClockBudget) {
        if (tupleRepo == null) {
            return new TupleSweepRunResult(0, null, 0, 0, 0, 0, 0, 0, 0, TupleSweepIncompleteCause.NONE);
        }
        long deadlineNanos = System.nanoTime() + wallClockBudget.toNanos();
        List<TupleTenantCursor> tenants = listTupleSweepTenants(statementTimeout);

        int tenantsVisited = 0;
        int scanned = 0;
        int released = 0;
        int deadLettered = 0;
        int purged = 0;
        int purgeExamined = 0;
        int logRowsPurged = 0;
        int logPurgeExamined = 0;
        TupleSweepIncompleteCause cause = TupleSweepIncompleteCause.NONE;
        OffsetDateTime oldestRemaining = null;
        boolean oldestRemainingSet = false;

        for (TupleTenantCursor cursor : tenants) {
            if (System.nanoTime() >= deadlineNanos) {
                // Wall clock exhausted: never START a new tenant — the task stops at
                // THIS tenant boundary, and ONLY here (the three arms below carry no
                // wall-clock check of their own, per RDR-205 §Technical Design "Sweep":
                // a tenant already underway always finishes cleanly or hits its own
                // maxBatchesPerTenant cap first). Zero progress was spent on this
                // tenant, so its pre-run stamp is still accurate. Guarded on
                // !oldestRemainingSet: tenants are visited least-recently-swept first,
                // so an EARLIER tenant left unstamped this run (TENANT_CAP or
                // TENANT_ERROR) already holds the true oldest remaining stamp — this
                // cursor's own (later) stamp must not overwrite it.
                cause = TupleSweepIncompleteCause.WALL_CLOCK;
                if (!oldestRemainingSet) {
                    oldestRemaining = cursor.lastSweptAt();
                    oldestRemainingSet = true;
                }
                break;
            }
            String tenant = cursor.tenantId();
            boolean complete = true;
            TupleSweepIncompleteCause tenantCause = TupleSweepIncompleteCause.NONE;

            // nexus-em75s.34 / fix round (coordinator, sweep-isolation critical): each
            // arm below gets its OWN counter checked against its OWN share of
            // maxBatchesPerTenant (see tupleSweepArmBatchShare's javadoc for the split
            // rule and the starvation this fixes) AND its OWN try/catch — arm 1 no
            // longer shares one try block with arms 2/3. Before this fix an EXCEPTION
            // thrown by arm 1 (as opposed to merely hitting its own batch-share cap,
            // which was already isolated) propagated out of one shared try block and
            // skipped arms 2 and 3 entirely for that tenant that tick, leaving
            // last_swept_at stale so the SAME tenant sorted first again next run and
            // failed the same way forever. Each arm below now fails CONTAINED: logged
            // with its own name and the tenant, `complete`/`tenantCause` updated to the
            // WORST cause seen across arms (ordinal-max, the same rule the outer
            // per-run aggregation below already uses across tenants), and the
            // following arm(s) still run regardless.

            // Arm 1: release lapsed claims nobody re-took. No wall-clock check here or
            // in arms 2/3 below — maxBatchesPerTenant (split into per-arm shares) is
            // the only bound WITHIN a tenant; the wall clock is checked only at the
            // tenant boundary above.
            try {
                int releaseShare = tupleSweepArmBatchShare(maxBatchesPerTenant, 0);
                int releaseBatches = 0;
                boolean releaseDrained = false;
                while (!releaseDrained) {
                    if (releaseBatches >= releaseShare) {
                        complete = false;
                        tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_CAP);
                        break;
                    }
                    TupleRepository.ReleaseBatchResult r =
                            tupleRepo.releaseLapsedClaimsBatch(tenant, batchSize, statementTimeout);
                    releaseBatches++;
                    scanned += r.scanned();
                    released += r.released();
                    deadLettered += r.deadLettered();
                    if (r.scanned() < batchSize) {
                        releaseDrained = true; // drained
                    }
                }
            } catch (Exception ex) {
                complete = false;
                tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_ERROR);
                log.warn("event=tuple_sweep_arm_failed arm=release tenant={} error={}",
                        tenant, ex.getMessage(), ex);
            }

            // Arm 2: purge expired / consumed-past-retention tuples. Runs regardless
            // of whether arm 1 above hit its own share or threw.
            try {
                int purgeShare = tupleSweepArmBatchShare(maxBatchesPerTenant, 1);
                int purgeBatches = 0;
                boolean purgeDrained = false;
                while (!purgeDrained) {
                    if (purgeBatches >= purgeShare) {
                        complete = false;
                        tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_CAP);
                        break;
                    }
                    TupleRepository.PurgeBatchResult r2 =
                            tupleRepo.purgeExpiredTuplesBatch(tenant, batchSize, statementTimeout);
                    purgeBatches++;
                    purged += r2.purged();
                    purgeExamined += r2.examined();
                    if (r2.examined() < batchSize) {
                        purgeDrained = true;
                    }
                }
            } catch (Exception ex) {
                complete = false;
                tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_ERROR);
                log.warn("event=tuple_sweep_arm_failed arm=purge_tuples tenant={} error={}",
                        tenant, ex.getMessage(), ex);
            }

            // Arm 3: purge claim-log rows past their own (longer) TTL. Runs
            // regardless of whether arms 1/2 above hit their own share or threw.
            try {
                int logPurgeShare = tupleSweepArmBatchShare(maxBatchesPerTenant, 2);
                int logPurgeBatches = 0;
                boolean logPurgeDrained = false;
                while (!logPurgeDrained) {
                    if (logPurgeBatches >= logPurgeShare) {
                        complete = false;
                        tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_CAP);
                        break;
                    }
                    TupleRepository.PurgeBatchResult r3 =
                            tupleRepo.purgeOldClaimLogBatch(tenant, batchSize, statementTimeout);
                    logPurgeBatches++;
                    logRowsPurged += r3.purged();
                    logPurgeExamined += r3.examined();
                    if (r3.examined() < batchSize) {
                        logPurgeDrained = true;
                    }
                }
            } catch (Exception ex) {
                complete = false;
                tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_ERROR);
                log.warn("event=tuple_sweep_arm_failed arm=purge_log tenant={} error={}",
                        tenant, ex.getMessage(), ex);
            }

            // Arm 4 (RDR-253 Step 1, nexus-hczdo.1.1): identity retention, tombstones and binding-row pruning. One bounded
            // pass per visit (IdentityRetention.PASS_LIMIT); failure is contained like the arms above.
            try {
                identityRepo.runRetention(tenant, statementTimeout);
            } catch (Exception ex) {
                complete = false;
                tenantCause = worseTupleSweepCause(tenantCause, TupleSweepIncompleteCause.TENANT_ERROR);
                log.warn("event=tuple_sweep_arm_failed arm=identity_retention tenant={} error={}",
                        tenant, ex.getMessage(), ex);
            }

            tenantsVisited++;
            // RDR-205 Phase 1 review, Sam's ruling (nexus-em75s.7, superseding the prior
            // "stamp on any progress" fix): stamp ONLY on a clean finish, per RDR-205
            // §Technical Design "Sweep" verbatim — a tenant cut short (TENANT_CAP or
            // TENANT_ERROR) keeps its OLD stamp and therefore sorts first again next
            // run. This is safe against starvation WITHOUT stamping partial progress,
            // because TENANT_CAP and TENANT_ERROR never stop the whole run (only
            // WALL_CLOCK does, and only at the NEXT tenant boundary, never mid-tenant):
            // a tenant that keeps hitting its own cap still yields the run to every
            // OTHER tenant within the SAME run, so the rest are reached; the arms are
            // also idempotent and cumulative, so the cut-short tenant's own backlog
            // still shrinks run over run even while unstamped, and completes within a
            // bounded number of runs.
            if (complete) {
                stampTupleTenantSwept(tenant, now, statementTimeout);
            } else if (!oldestRemainingSet) {
                // Cut short (cap or error): its pre-run stamp is still accurate and, by
                // visitation order (least-recently-swept first), is the oldest remaining
                // stamp after the run — the FIRST such tenant encountered, so a later
                // cut-short tenant here must never overwrite it.
                oldestRemaining = cursor.lastSweptAt();
                oldestRemainingSet = true;
            }
            if (!complete && tenantCause.ordinal() > cause.ordinal()) {
                cause = tenantCause;
            }
        }

        if (!oldestRemainingSet) {
            // Every tenant reached this run finished cleanly and was freshly stamped:
            // "oldest last_swept_at after the run" is trivially `now`, or null if there
            // is no tuple_tenants row to report at all.
            oldestRemaining = tenants.isEmpty() ? null : now;
        }

        log.info("event=tuple_sweep_run tenants_visited={} oldest_last_swept_at={} scanned={} released={} "
                + "dead_lettered={} purged={} purge_examined={} log_rows_purged={} log_purge_examined={} "
                + "incomplete_cause={}",
            tenantsVisited, oldestRemaining, scanned, released, deadLettered, purged, purgeExamined,
            logRowsPurged, logPurgeExamined, cause);

        return new TupleSweepRunResult(tenantsVisited, oldestRemaining, scanned, released, deadLettered,
                purged, purgeExamined, logRowsPurged, logPurgeExamined, cause);
    }

    /**
     * nexus-4tosp: consecutive cycles whose data-token arm failed for every
     * tenant. Zero whenever any tenant last succeeded.
     *
     * <p>Package-private ON PURPOSE. It exists so the threshold behaviour is
     * assertable by value rather than by the absence of a stall, which is what
     * let the original defect ship. It is NOT a production surface: nothing in
     * the deployment reads the engine's /health body (the ALB probes the edge's
     * own /healthz -- fan-out was deliberately rejected, conexus-dn4; the
     * redeploy poll hits /version and discards the body), so publishing this
     * there would have been an inert guard wearing the look of a live one.
     */
    int consecutiveDataSweepFailures() {
        return consecutiveDataSweepFailures.get();
    }

    /**
     * nexus-4tosp: true once the data-token arm has failed outright for
     * {@link #DATA_SWEEP_STALL_CYCLES} consecutive cycles. Clears on the first
     * cycle that reaps for any tenant — a latched flag would be a wolf-crier.
     * Package-private for the same reason as above: assertable, not published.
     */
    boolean dataSweepStalled() {
        return consecutiveDataSweepFailures.get() >= DATA_SWEEP_STALL_CYCLES;
    }

    /**
     * nexus-4tosp: per-tenant consecutive data-token sweep failures for the
     * given tenant. Zero once that tenant has succeeded (or never failed).
     * Package-private for the same reason as {@link #consecutiveDataSweepFailures()}:
     * assertable by value, not a production surface.
     */
    int dataSweepFailuresForTenant(String tenant) {
        return dataSweepFailuresByTenant.getOrDefault(tenant, 0);
    }

    /** Stop the HTTP server, TTL sweep scheduler, and purge-trash VACUUM
     *  executor immediately. */
    public void stop() {
        sweepScheduler.shutdownNow();
        chunkKeysJobs.shutdown();
        reconcileJobs.shutdown();
        manifestFillJobs.shutdown();
        validateConstraintsJobs.shutdown();
        importWiring.close();   // a held import transaction must not outlive the engine's pool
        exportSessions.close();   // a held export snapshot must not outlive the engine's pool
        if (chashConstraintValidator != null) {
            chashConstraintValidator.cancelRunning();   // a VALIDATE must not outlive the engine that asked for it
        }
        // The runner's executor too; an in-flight batch is interrupted, and a job left running resumes from its
        // cursor on the next boot.
        if (reembedExecutor != null) {
            reembedExecutor.shutdownNow();
        }
        // RDR-205 (bead nexus-em75s.4): signal every parked rd/in BEFORE the HTTP
        // server stops, so they return the probe result instead of riding out
        // their budget past process exit.
        if (tupleRepo != null) {
            tupleRepo.shutdown();
        }
        catalogRepo.close();
        server.stop(0);
        // row 15, critic S6: the registry's caches are process-wide and carry no database identity, so a stopped engine leaves none of
        // its rows behind for a repository (or an engine) on another database in this JVM; start() empties them too
        dev.nexus.service.db.CollectionRegistry.evictAll();
        log.info("event=service_stopped");
    }

    /** The ownerless-write policy this service applies; tests flip it between enforce and log-only. */
    public dev.nexus.service.vectors.OwnerlessWritePolicy ownerlessWritePolicy() {
        return ownerlessWritePolicy;
    }

    /** The chunk-key allow-list's mode holder; the test seam (nexus-6pfgb.66). */
    public dev.nexus.service.vectors.ChunkKeyCheckPolicy chunkKeyCheckPolicy() { return chunkKeyAllowlistCheck.policy(); }
    public dev.nexus.service.db.TaxonomyCoverage taxonomyCoverage() { return vectorHandler.taxonomyCoverage(); } // RDR-134 Step 2: shared by the vector, taxonomy and catalog handlers

    /**
     * Binds the boot floor: while it is closed the collection-scoped routes answer 503 {@code boot_floor} and {@code /v1/status} reports
     * {@code boot_floor}. {@code Main} calls this before {@link #start}, with a floor that is closed while the completion check does not exist yet.
     */
    public NexusService bootFloor(dev.nexus.service.datamove.BootFloor floor) {
        this.bootFloor = floor;
        return this;
    }

    /** The collection route boundary's filter, for a test that sets its seams (RDR-229 P3.5a). */
    public dev.nexus.service.http.CollectionSelectorFilter collectionSelectorFilter() {
        return collectionSelectorFilter;
    }

    /**
     * Actual bound port. Useful when constructed with port 0.
     */
    public int getPort() {
        return server.getAddress().getPort();
    }

    /**
     * The live token cache the AuthFilter reads on every request. Phase C's
     * revoke/rotate endpoint MUST call {@code getTokenCache().invalidate(hash)} on this
     * instance for immediate revocation — allocating a separate TokenCache would no-op
     * against the cache actually serving requests (RDR-152 bead nexus-gmiaf.32.2).
     */
    public TokenCache getTokenCache() {
        return tokenCache;
    }

    /** The token store backing auth resolution (shared seam for Phase C/E lifecycle ops). */
    public TokenStore getTokenStore() {
        return tokenStore;
    }
}
