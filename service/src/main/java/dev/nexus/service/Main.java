package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.EngineSingletonLock;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.Bge768Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.LocalTokenizers;
import dev.nexus.service.vectors.OrtInitGate;
import dev.nexus.service.vectors.OrtNativeDir;
import dev.nexus.service.vectors.OrtTempSweep;
import dev.nexus.service.vectors.PgVectorRepository;
import java.io.IOException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Entry point for the nexus-service process.
 *
 * <p>Configuration (v1 bootstrap — all from environment):
 * <ul>
 *   <li>{@code NX_SERVICE_PORT} — listen port (default 8080). {@code 0} lets the OS pick one; read it from
 *       {@code NX_SERVICE_PORT_FILE}</li>
 *   <li>{@code NX_SERVICE_PORT_FILE} — optional path the engine writes its bound port to. The engine deletes any file already at that path right after the engine singleton lock check and before the migration, so a file that exists belongs to this boot and an engine refused the lock leaves a live engine's file alone. It writes the file after the listener is bound and serving, before the boot floor lifts: routes can still answer 503 boot_floor, so a caller still waits for readiness. The file holds the decimal port and a newline, written atomically. A clear or a write that fails exits 1.</li>
 *   <li>{@code NX_SERVICE_TOKEN} — bearer token for authentication</li>
 *   <li>{@code NX_DB_URL} — JDBC URL (e.g. {@code jdbc:postgresql://localhost/nexus})</li>
 *   <li>{@code NX_DB_USER} — database user (application / DML role)</li>
 *   <li>{@code NX_DB_PASS} — database password</li>
 *   <li>{@code NX_POOL_SIZE} — HikariCP pool size (default 12, {@link TenantScope#DEFAULT_POOL_SIZE})</li>
 *   <li>{@code NX_DB_ADMIN_URL} — optional JDBC URL for schema migration (defaults to
 *       {@code NX_DB_URL}). Useful when the application role is {@code nexus_svc}
 *       (NOSUPERUSER NOBYPASSRLS) and a separate schema-owner role runs DDL.</li>
 *   <li>{@code NX_DB_ADMIN_USER} — optional migration user (defaults to {@code NX_DB_USER})</li>
 *   <li>{@code NX_DB_ADMIN_PASS} — optional migration password (defaults to {@code NX_DB_PASS})</li>
 * </ul>
 *
 * <p>Vector backend (RDR-155 P4a.2, bead nexus-1k8s1 — pgvector serves every vector
 * route; the Chroma serving backend and its {@code NX_CHROMA_*} wiring are retired):
 * <ul>
 *   <li>{@code NX_VOYAGE_API_KEY} — optional Voyage AI API key. It makes the Voyage
 *       family (CCE voyage-context-3, voyage-code-3) available; it does not by itself
 *       choose a family. The embedder families the boot builds are the PRESENT SET: Voyage
 *       when the key is set, bge-768 when its model files are on disk, both when both
 *       ({@code dual}). A collection is embedded by the family its registered
 *       {@code embedding_model} names, and one whose family is not built is refused with a
 *       422; there is no fallback between families. With neither present the boot fails.</li>
 *   <li>{@code NX_EMBED_PROFILE} — optional, {@code voyage} or {@code bge} (RDR-210): the
 *       family new collections get. Seeds {@code nexus.embedding_profile}; unset keeps
 *       keyed-means-Voyage, keyless-means-bge; any other value fails the boot. A choice
 *       the boot cannot serve boots degraded. The profile also picks the reranker
 *       ({@code BootPlan}): {@code voyage} with a key reranks with Voyage, every other
 *       combination with the local cross-encoder, so a {@code bge} profile sends no rerank
 *       text to Voyage even on a keyed box.</li>
 * </ul>
 *
 * <p>Binds to {@code 127.0.0.1} only (loopback). No external TLS — forward proxy
 * or supervisor is responsible for TLS termination in production.
 */
public final class Main {

    private static final Logger log = LoggerFactory.getLogger(Main.class);

    /**
     * nexus-17jvq: the step {@code main} runs FIRST, before anything can load a DJL class. DJL's tokenizer build
     * calls home to the AWS metadata address and its CUDA path downloads a JNI library; the engine loads only
     * local files. A method of its own (nexus-4lqi7) so the egress witness child runs this step, not a copy of it.
     */
    static void goOfflineAtStartup() {
        LocalTokenizers.goOffline();
    }

    public static void main(String[] args) throws Exception {
        // nexus-37n79: the build's trust-store check asks the built executable what it trusts, and
        // the engine starts nothing for that question.
        if (TrustAnchors.requested(args)) {
            TrustAnchors.print(System.out);
            return;
        }
        // nexus-dngtz.1.11 (RDR-167): the two log paths that bypass logback are made line-safe before anything else starts.
        // An uncaught exception goes through the logback pattern, not the JVM's stderr handler; java.util.logging (Liquibase,
        // and the JDK HttpServer through System.Logger) gets the formatter that escapes control characters. Neither is fatal.
        dev.nexus.service.log.UncaughtExceptionLog.install();
        if (dev.nexus.service.log.LineSafeFormatter.install() == 0) {
            log.warn("event=jul_line_safe_inactive reason=\"no java.util.logging console handler: Liquibase's records are not escaped\"");
        }
        goOfflineAtStartup();
        // nexus-rph82: one clock for the whole process, pinned before any
        // datasource negotiates a session zone. See SchemaMigrator.pinJvmTimeZoneToUtc.
        // nexus-9gaj7: the pin asserts itself and fails loud (System.exit(1))
        // rather than let a silently-ignored TimeZone.setDefault leave every
        // downstream UTC assumption (Liquibase's dateexecuted stamp, tsOrNull,
        // the SET TIME ZONE session pin) quietly wrong.
        try {
            SchemaMigrator.pinJvmTimeZoneToUtc();
        } catch (SchemaMigrator.TimeZonePinFailedException e) {
            log.error("event=jvm_timezone_pin_failed_at_boot error=\"{}\"", e.getMessage(), e);
            System.exit(1);
        }
        // nexus-o5xyx.1: FIRST, before anything can start native ONNX init. A SIGTERM
        // during OrtSession creation otherwise lets onnxruntime-java's own shutdown hook
        // free ORT's logging manager under the live init and the JVM SEGVs (exit 134
        // instead of 143). This defers signal-driven exit until in-flight model inits
        // finish (bounded), before any hook runs; see OrtInitGate.
        OrtInitGate.process().installSignalHandlers();
        // nexus-f9bgu.11: onnxruntime-java leaves a %TEMP%\onnxruntime-java<random> directory
        // per start on Windows (its DLLs are locked at exit, so deleteOnExit loses). Remove
        // the dead ones from earlier runs; Windows only, best effort, never throws.
        OrtTempSweep.sweepAtBoot();
        // nexus-0bl77 (rtg20 phase A): the test-only tenant reset route is refused on a non-loopback bind, before
        // any pool or listener exists. NexusService's constructor checks the same rule for direct constructions.
        try {
            NexusService.verifyTenantResetRouteBind(System::getenv);
        } catch (IllegalStateException e) {
            log.error("event=tenant_reset_route_bind_refused error=\"{}\"", e.getMessage());
            System.exit(1);
        }
        int port   = intEnv("NX_SERVICE_PORT", 8080);
        // RDR-152 bead nexus-gmiaf.32.5: NX_SERVICE_TOKEN is the persistent random
        // root bearer token (minted + persisted by `nx init --service`). Auth resolves
        // bearer→tenant against the service_tokens registry; this token is seeded BOUND
        // to the default tenant (the wildcard bootstrap is retired — no token crosses
        // tenants anymore). Optional: a deployment whose tokens already live in the DB
        // can start without it.
        String token  = System.getenv("NX_SERVICE_TOKEN");
        String dbUrl  = requireEnv("NX_DB_URL");
        String dbUser = requireEnv("NX_DB_USER");
        String dbPass = requireEnv("NX_DB_PASS");
        // nexus-f3yqd.2.18: the database passwords stay out of every log line, stack traces included, and out of the texts the
        // data-move worker records and reports. Set here, before any pool or lock connects and before another thread logs, from
        // the values the migration and the worker use (NX_DB_ADMIN_PASS is what AdminConnection.resolve takes when it is set).
        // A masking install that fails is logged and the engine boots without it: it must never be the reason one does not.
        dev.nexus.service.log.SecretMask.add(dbPass);
        dev.nexus.service.log.SecretMask.add(System.getenv("NX_DB_ADMIN_PASS"));
        try {
            int masking = dev.nexus.service.log.LogMasking.install();   // it logs what it masked and what it could not
            if (masking == 0) {
                log.warn("event=log_masking_inactive reason=\"no appender masks: the engine's log lines are not scrubbed of the passwords\"");
            }
        } catch (Throwable t) {
            log.warn("event=log_masking_not_installed cause=\"{}\"", dev.nexus.service.log.SecretMask.mask(t.toString()));
        }
        int poolSize  = intEnv("NX_POOL_SIZE", TenantScope.DEFAULT_POOL_SIZE);
        // RDR-248 (nexus-csayy.2): the export session tunables, checked before any pool or listener exists, like the
        // other environment values: a bad one is one clean line and exit 1, never a stack trace out of the service's
        // constructor. A session cap the operator SET that the pool cannot carry is refused here too; a cap left unset
        // is clamped to the pool (a pool of 2 carries none, so export is off there) and the boot says so.
        try {
            var exportConfig = dev.nexus.service.db.TenantExportSessions.Config.forPool(System::getenv, poolSize);
            if (exportConfig.maxSessions() == 0) {
                log.warn("event=export_disabled_by_pool_size pool_size={} every export open answers 503 "
                        + "export_capacity_full; raise NX_POOL_SIZE to 3 or more to enable it", poolSize);
            } else if (exportConfig.maxSessions() < dev.nexus.service.db.TenantExportSessions.Config.defaults().maxSessions()
                    && java.util.Objects.requireNonNullElse(System.getenv(dev.nexus.service.db.TenantExportSessions.ENV_MAX_SESSIONS), "").isBlank()) {
                log.warn("event=export_capped_by_pool_size pool_size={} max_sessions={}", poolSize,
                        exportConfig.maxSessions());
            }
        } catch (IllegalArgumentException e) {
            log.error("event=export_env_invalid error=\"{}\"", e.getMessage());
            System.exit(1);
        }

        var hikari = new HikariConfig();
        hikari.setJdbcUrl(dbUrl);
        // nexus-u9zkn: OS-level dead-peer backstop on an idle connection. The read bound on a request in
        // flight is per path, set in PgSession#setLocal; there is no pool-wide socketTimeout. PoolKeepAlive,
        // not PgSession, because this runs before the boot catch below and PgSession's static initializers
        // parse env: a bad value must reach that catch, not escape main as ExceptionInInitializerError.
        dev.nexus.service.db.PoolKeepAlive.apply(hikari, dbUrl);
        hikari.setUsername(dbUser);
        hikari.setPassword(dbPass);
        hikari.setMaximumPoolSize(poolSize);
        hikari.setAutoCommit(true);   // pool default; TenantScope toggles to false per borrow
        // nexus-cbo4a batch 9 item 0 (Sam's directive, 2026-09-05, nexus-zrcj7): the
        // session-search_path connectionInitSql this pool used to carry ("SET search_path
        // TO nexus, t1, public") is retired -- every nexus/t1 table and routine reference
        // already goes through jOOQ generated Tables/Routines, which render fully
        // schema-qualified SQL regardless of session search_path (renderSchema defaults
        // true, unoverridden anywhere in this codebase). The real (undocumented) dependency
        // was the bare pgvector/pg_trgm operators and types in 33 search/hybrid/taxonomy-ANN
        // SQL functions, which now explicitly qualify every such reference as nexus.* (both
        // extensions are relocated into the nexus schema -- see
        // search-path-001-relocate-vector-extensions.xml and search-path-002-qualify-
        // vector-operator-functions.xml) instead of pinning a function-level search_path.
        // nexus-g17tf: per-boot unique application_name so the shutdown hook can
        // terminate THIS process's backends (and only these) via pg_stat_activity.
        String applicationName = dev.nexus.service.db.BackendReaper.newApplicationName(
                dev.nexus.service.http.VersionHandler.resolveReleaseVersion());
        hikari.addDataSourceProperty("ApplicationName", applicationName);
        var ds = new HikariDataSource(hikari);

        // Boot validation of every env-resolved PgSession setting. PgSession resolves them in static
        // initializers, so the FIRST PgSession static call anywhere in the process runs the parse, and a malformed
        // value there arrives as ExceptionInInitializerError. This block is that first call on purpose: it needs
        // only the pool, and it runs before anything else that touches PgSession (LocalOnnxAdmission.fromEnv in
        // the local-model setup below, then the embedding-profile seed through TenantScope), so the one catch
        // below reports the failure as event=pg_session_env_invalid and exits 1 instead of letting a stack trace
        // escape main. MainPciWiringTest pins this order; nexus-43ulx.12 fix round (review I3).
        // nexus-4ktfm review fold: force NX_HNSW_EF_SEARCH validation NOW —
        // PgSession resolves it in a static initializer, and without this
        // boot-time touch a malformed value would surface only at the first
        // query and then poison the class (NoClassDefFoundError) for the
        // process's life, invisible to health checks. Throwable, not Exception:
        // a static-init failure arrives as ExceptionInInitializerError.
        try {
            log.info("event=hnsw_ef_search_floor floor={}",
                     dev.nexus.service.db.PgSession.startupEfSearchFloor());
            // nexus-g17tf: same fail-fast for NX_SEARCH_STATEMENT_TIMEOUT_MS.
            log.info("event=search_statement_timeout timeout_ms={}",
                     dev.nexus.service.db.PgSession.startupSearchStatementTimeoutMs());
            // nexus-wbfpw.47: the search scan budget. Validates NX_HNSW_MAX_SCAN_TUPLES /
            // NX_HNSW_SCAN_MEM_BUDGET_MB, reads the engine role's effective work_mem and
            // derives hnsw.scan_mem_multiplier from the fixed memory budget.
            var scanBudget = dev.nexus.service.db.PgSession.startupScanBudget(
                org.jooq.impl.DSL.using(ds, org.jooq.SQLDialect.POSTGRES));
            log.info("event=hnsw_scan_budget max_scan_tuples={} work_mem_bytes={} "
                     + "mem_budget_bytes={} mem_multiplier={} effective_mem_bytes={}",
                     scanBudget.maxScanTuples(), scanBudget.workMemBytes(),
                     scanBudget.budgetBytes(), scanBudget.memMultiplier(),
                     scanBudget.effectiveMemBytes());
            // nexus-tu8wp.6: same fail-fast for the cardinality router's NX_SEARCH_EXACT_MAX_ROWS.
            log.info("event=search_exact_router max_rows={} filtered_max_rows={} multi_first_pass={}",
                     dev.nexus.service.db.PgSession.startupSearchExactMaxRows(),
                     dev.nexus.service.db.PgSession.startupSearchFilteredExactMaxRows(),
                     dev.nexus.service.vectors.SearchFirstPassSettings.startupMultiEnabled() ? "on" : "off");
            // RDR-270 (nexus-w47y6.14): same fail-fast for the partitioned search's kill switch; only on or off parses.
            log.info("event=search_partition enabled={} env={}",
                     dev.nexus.service.vectors.SearchPartitionSettings.startupEnabled(),
                     dev.nexus.service.vectors.SearchPartitionSettings.ENV);
            // nexus-43ulx.10 (RDR-227): same fail-fast for the four NX_SEARCH_PCI* settings; logs
            // event=pci_settings, plus a WARN when B > T (T > 0).
            dev.nexus.service.db.PgSession.logPciBootSettings(
                dev.nexus.service.db.PgSession.startupPciSettings(),
                dev.nexus.service.db.PgSession.startupSearchExactMaxRows());
            // nexus-r0vkh: same fail-fast for the taxonomy assign bounds.
            log.info("event=taxonomy_assign_bounds statement_timeout_ms={} lock_timeout_ms={}",
                     dev.nexus.service.db.PgSession.startupTaxonomyAssignStatementTimeoutMs(),
                     dev.nexus.service.db.PgSession.startupTaxonomyAssignLockTimeoutMs());
            // nexus-h7kw2: same fail-fast for NX_SHORT_PAGE_COUNT_BUDGET_MS.
            log.info("event=short_page_count_budget budget_ms={}",
                     dev.nexus.service.vectors.ShortPageCountBudget.startupBudgetMs());
            // nexus-u9zkn: same fail-fast for NX_PG_SOCKET_TIMEOUT_MARGIN_SECONDS.
            log.info("event=pg_network_bound margin_ms={} tcp_keep_alive=true",
                     dev.nexus.service.db.PgSession.startupNetworkBoundMarginMs());
        } catch (Throwable t) {
            ds.close();
            // One catch for every env-resolved PgSession bound above (ef_search,
            // the search statement timeout, the scan budget, the taxonomy assign bounds, the network
            // bound margin); the
            // parse's own message names the variable that failed.
            // A static-init failure arrives wrapped; its message is null and the cause names the variable.
            Throwable cause = (t instanceof ExceptionInInitializerError && t.getCause() != null) ? t.getCause() : t;
            log.error("event=pg_session_env_invalid error=\"{}\"", cause.getMessage(), t);
            System.exit(1);
        }

        // nexus-3s5r1: the PostgreSQL 17 floor, before the singleton lock and the schema migration. Below it the
        // engine fails late and cryptically (jsonpath .number() in ManifestPushdown, the numeric ranges); a clear
        // refusal here names the version found and the floor. See PgVersionFloor.
        try {
            dev.nexus.service.db.PgVersionFloor.verifyAtBoot(ds);
        } catch (dev.nexus.service.db.PgVersionFloor.FloorException e) {
            ds.close();
            log.error("event=pg_version_below_floor error=\"{}\"", e.getMessage());
            System.exit(1);
        }

        // ── One engine per database (nexus-5tykh) ────────────────────────────────
        // A session advisory lock on a connection of its own, taken BEFORE the schema migration so a second engine
        // never migrates either. Waits up to NX_ENGINE_SINGLETON_LOCK_WAIT_SECONDS (30) for a holder that is still
        // shutting down, then refuses: the ERROR names the holder's pid and client address. The pool above is already
        // open, so a refusal closes it first, as every other boot refusal here does.
        final EngineSingletonLock singletonLock = bootSingletonLock(ds, dbUrl, dbUser, dbPass, applicationName);
        // NX_SERVICE_PORT_FILE: an earlier engine's file goes now, once the lock check has passed and before the migration, so a
        // file that exists later is this boot's. An engine the lock refused exited above and never reaches this line, so it cannot
        // delete the file of the engine that holds the lock.
        try {
            PortFile.clearIfConfigured(System.getenv(PortFile.ENV));
        } catch (IOException | RuntimeException e) {
            ds.close();
            log.error("event=port_file_clear_failed path=\"{}\" error=\"{}\"", System.getenv(PortFile.ENV), e.toString());
            System.exit(1);
        }

        // ── Schema migration (RDR-152 bead nexus-net63) ───────────────────────
        // Run Liquibase BEFORE the HTTP server binds so the service never serves
        // requests against an unmigrated database.  Fail fast on any error so
        // the process exits non-zero and the supervisor knows not to route traffic.
        //
        // When NX_DB_ADMIN_* are set, use a dedicated single-connection migration
        // pool whose credentials have DDL rights (schema-owner or superuser).
        // Falls back to NX_DB_* when NX_DB_ADMIN_* are absent, covering dev/test
        // setups where the application role also owns the schema.
        // RDR-227: the resolved admin values stay in scope for the per-collection index builder.
        var adminConnection = dev.nexus.service.db.AdminConnection.resolve(System::getenv, dbUrl, dbUser, dbPass);
        // nexus-f3yqd.2.18: the admin password the worker and the migration connect with (added with the others at the top)
        dev.nexus.service.log.SecretMask.add(adminConnection.password());
        var migrationDs = buildMigrationDataSource(adminConnection);
        // nexus-f3yqd.2.11 (RDR-246): the vendored ddl_utils and dml_utils changelogs apply first, as dml_utils_owner,
        // when the engine has a separate admin role; the installer keeps why they did not, for the data-move worker.
        final var dmlUtilsInstaller = dev.nexus.service.db.DmlUtilsInstaller.forEngine(adminConnection.user(), dbUser);
        // nexus-p2m1x.21: a validation with no statement bound outlives the engine that started it (closing the socket does not stop it) and
        // would hold a lock the migration waits on. The singleton lock is ours, so every nexus-data-move-* backend left is an orphan.
        if (singletonLock != null) {
            dev.nexus.service.datamove.DataMoveOrphans.terminateLeftover(adminConnection);
        }
        try {
            SchemaMigrator.migrate(migrationDs, dmlUtilsInstaller);
        } catch (SchemaMigrator.MigrationException e) {
            // Close the migration pool BEFORE System.exit: exit does not run finally blocks,
            // so explicit close here avoids leaking the pool on the error path.
            migrationDs.close();
            log.error("event=schema_migration_failed error=\"{}\"", e.getMessage(), e);
            System.exit(1);
        }
        migrationDs.close();
        // nexus-p2m1x.35 (RDR-229 P4.1 step 0, A1): one WARN listing each id NOT NULL CHECK of vectors-088 still NOT VALID (a catalog read).
        dev.nexus.service.datamove.IdNotNullSignal.warnAtBoot(ds);

        // nexus-wbfpw.48: identity-based tenant-isolation backstop for nexus.chunks, on the SERVICE pool so
        // current_user is the role that actually serves tenant traffic, whatever NX_DB_USER names. Refuses to
        // boot when a permissive policy other than tenant_isolation applies to it (vectors-029's owner
        // policy bound to the wrong role, or a later membership grant): such a role reads every tenant's
        // chunks with no error anywhere. See ChunksIsolationCheck.
        try {
            dev.nexus.service.db.ChunksIsolationCheck.verifyAtStartup(ds);
        } catch (dev.nexus.service.db.ChunksIsolationCheck.IsolationException e) {
            ds.close();
            log.error("event=chunks_isolation_check_failed error=\"{}\"", e.getMessage());
            System.exit(1);
        }

        // nexus-f3yqd.2.16 (RDR-246): the same question of every driving table a registered data move names, whose
        // owner-read policy (a changeset of its own, vectors-029's guard) reads every tenant's rows for the migrating
        // role. The tables come from nexus.data_moves on the ADMIN connection (the service role holds no grant on it);
        // the policies are asked about on the SERVICE pool. See DrivingTableIsolationCheck.
        try {
            dev.nexus.service.db.DrivingTableIsolationCheck.verifyAtStartup(ds, adminConnection);
        } catch (dev.nexus.service.db.DrivingTableIsolationCheck.IsolationException e) {
            ds.close();
            log.error("event=driving_table_isolation_check_failed error=\"{}\"", e.getMessage());
            System.exit(1);
        }

        // nexus-b1adx: the service role must not be BYPASSRLS. vectors-039-1's partition_copy_access skips BYPASSRLS
        // grantees, so such a role would get no DML on any tenant leaf or model partition made after it, and RLS
        // would not bind it. Not part of ChunksIsolationCheck, whose contract passes a BYPASSRLS role on purpose.
        // Runs on the SERVICE pool after the migration. See ServiceRoleBypassRlsCheck.
        try {
            dev.nexus.service.db.ServiceRoleBypassRlsCheck.verifyAtStartup(ds);
        } catch (dev.nexus.service.db.ServiceRoleBypassRlsCheck.BypassRlsException e) {
            ds.close();
            log.error("event=service_role_bypassrls_refused error=\"{}\"", e.getMessage());
            System.exit(1);
        }

        // Root-token provisioning (RDR-152 bead nexus-gmiaf.32.5): seed NX_SERVICE_TOKEN
        // as a BOUND default-tenant row. The transitional wildcard (tenant_id="*") is
        // retired — every token, including the root, is strictly tenant-bound and the
        // client X-Nexus-Tenant header never crosses tenants. Runs AFTER migration (table
        // exists) as the app role (nexus_svc has INSERT via grants-nexus-svc). Idempotent
        // (ON CONFLICT DO NOTHING). No-op when NX_SERVICE_TOKEN is unset.
        // nexus-kjjab: this call was NOT in a try, and main declares `throws Exception`, so
        // any failure here left the JVM on a bare stack trace with HTTP never bound — the
        // one startup step of the three whose failure was un-diagnosable. Report it the way
        // the migration and pooler checks above report theirs.
        try {
            new dev.nexus.service.db.TokenStore(ds, java.time.Clock.systemUTC())
                .ensureBootstrapToken(token, dev.nexus.service.db.TenantConstants.DEFAULT_TENANT);
        } catch (dev.nexus.service.db.TokenStore.BootstrapTokenConflict e) {
            // Deliberate refusal, with a remedy in the message. Exit non-zero rather than
            // bind: a service whose root token does not authenticate is not a running
            // service, and booting anyway would hide the cause behind 401s.
            log.error("event=root_token_seed_refused error=\"{}\"", e.getMessage());
            System.exit(1);
        } catch (RuntimeException e) {
            log.error("event=root_token_seed_failed error=\"{}\"", e.getMessage(), e);
            System.exit(1);
        }

        // Vector backend (RDR-155 P4a.2, bead nexus-1k8s1): pgvector serves every
        // vector route against the SAME Postgres the service already requires — no
        // separate vector store process. Embedders route by the collection's registered
        // embedding_model: the Voyage family when NX_VOYAGE_API_KEY is present, the bge
        // family when its files are on disk, both when both (no fallback between them).
        // PRODUCTION WIRING INVARIANT (P2.2 contract, recorded on nexus-1k8s1):
        // PgVectorRepository takes the ROUTER constructor — wiring a single plain Embedder
        // instead would embed ALL collections with that one model and break
        // Voyage routing (caught only at the first upsert's dim check).
        String voyageKey = System.getenv("NX_VOYAGE_API_KEY");
        EmbedderRouter docEmbedRouter;
        EmbedderRouter qryEmbedRouter;
        // Bead nexus-s71lr, deliverable 2: non-null ONLY when bge is built (in
        // either the bge-only or the dual shape) — null on the Voyage-only shape,
        // where GET /v1/status reports local_embed_activity: null rather than
        // fabricating a value for an embedder that does not exist here.
        java.util.function.Supplier<dev.nexus.service.vectors.EmbedActivitySnapshot> localEmbedActivitySupplier = null;
        dev.nexus.service.vectors.Reranker reranker;

        // RDR-210 Phase 2 Step 1 (nexus-uaovy): build whatever embedder family is
        // PRESENT — bge only, Voyage only, or both. The probe only stats files (it
        // never touches ONNX Runtime; building a session on a missing model file
        // segfaults), so it is safe on the cloud shape (key, no model files).
        boolean voyagePresent = voyageKey != null && !voyageKey.isBlank();
        var presence = dev.nexus.service.vectors.LocalModelProbe.probe(voyageKey);
        log.info("event=embedder_presence bge_present={} voyage_key_present={} bge=\"{}\" "
                + "cross_encoder_present={} cross_encoder=\"{}\"",
                presence.bgePresent(), presence.voyageKeyPresent(), presence.bgeDetail(),
                presence.crossEncoderPresent(), presence.crossEncoderDetail());
        // RDR-210 Phase 2 Step 3 (nexus-qhclj): the embedding profile is a CHOICE the
        // supervisor passes in NX_EMBED_PROFILE (voyage | bge). Unset keeps today's rule
        // (keyed means Voyage, keyless means bge). An invalid value fails the boot loudly,
        // before anything is built; the seed below follows the profile, not what was built.
        dev.nexus.service.vectors.EmbeddingProfile embedProfile;
        try {
            embedProfile = dev.nexus.service.vectors.EmbeddingProfile.resolve(
                    System.getenv(dev.nexus.service.vectors.EmbeddingProfile.ENV), voyagePresent);
        } catch (IllegalArgumentException e) {
            ds.close();
            log.error("event=embed_profile_invalid error=\"{}\"", e.getMessage());
            System.exit(1);
            return;
        }
        log.info("event=embed_profile_resolved profile={} source={}", embedProfile.value(),
                dev.nexus.service.vectors.EmbeddingProfile.parse(
                        System.getenv(dev.nexus.service.vectors.EmbeddingProfile.ENV)).isPresent()
                        ? "NX_EMBED_PROFILE" : "unset_default");
        // RDR-210 Phase 2 Step 4 (nexus-un7vj): every decision about what this boot builds (the three-way
        // bge decision, the reranker the profile picks, the ONNX native directory, the admission gate) is
        // made by value in BootPlan, so a test asserts it without running main. What follows only acts on it.
        var plan = dev.nexus.service.vectors.BootPlan.decide(presence, embedProfile);
        if (plan.bge() == dev.nexus.service.vectors.BootPlan.Bge.FAIL_PARTIAL_NO_KEY) {
            // nexus-ngvxb (RDR-210 TD1, Sam 2026-10-18): exactly one of the bge model and its
            // tokenizer is on disk. Never construct Bge768Embedder or touch ORT for it.
            // Keyless: nothing is servable. Fail loud, naming the missing file(s).
            ds.close();
            log.error("event=bge_partial_install_no_voyage_key error=\"the bge install is partial "
                    + "(exactly one of the model and the tokenizer is on disk) and no Voyage key is "
                    + "set, so no embedder can be built. Repair the install with `"
                    + dev.nexus.service.vectors.BootPlan.PROVISION_COMMAND + "`, or set "
                    + "NX_VOYAGE_API_KEY.\" missing={} bge=\"{}\"",
                    presence.bgeMissing(), presence.bgeDetail());
            System.exit(1);
        }
        if (plan.bge() == dev.nexus.service.vectors.BootPlan.Bge.PARTIAL_DEGRADED) {
            // Keyed: boot with the family that can be served (Voyage only), loudly.
            log.warn("event=bge_partial_install_degraded missing={} bge=\"{}\" serving=voyage_only "
                    + "local_collections=REFUSED_422 hint=\"the local bge install is incomplete; "
                    + "run `" + dev.nexus.service.vectors.BootPlan.PROVISION_COMMAND
                    + "` to repair it, then restart the engine\"",
                    presence.bgeMissing(), presence.bgeDetail());
        }
        if (plan.bge() == dev.nexus.service.vectors.BootPlan.Bge.FAIL_NO_EMBEDDER) {
            // Neither family can be built: a boot failure that names BOTH remedies.
            ds.close();
            log.error("event=no_embedder_available error=\"no embedder family is present: "
                    + "the Voyage key is not set and the bge model files are not on disk. "
                    + "Either set NX_VOYAGE_API_KEY (or persist the key with `nx config set "
                    + "voyage_api_key --stdin` so the supervisor passes it), or provision the "
                    + "local bge model with `" + dev.nexus.service.vectors.BootPlan.PROVISION_COMMAND
                    + "`.\" bge=\"{}\"",
                    presence.bgeDetail());
            System.exit(1);
        }
        // A choice this boot cannot serve boots DEGRADED, never refused (Sam, RDR-210 gate
        // round 1): the profile is still seeded with the chosen family's tokens, the other
        // family serves, and only the chosen family's collections get the 422.
        plan.degradation().ifPresent(d -> log.warn(
                "event=embed_profile_degraded profile={} missing=\"{}\" detail=\"{}\" serving={} "
                + "{}_collections=REFUSED_422 hint=\"{}\"",
                d.chosen().value(), d.missingPiece(), d.detail(), d.serving().value(),
                d.refusedCollections(), d.remedy()));

        // ONNX Runtime is touched ONLY when a local ONNX model file is on disk: the cloud shape (key, no
        // model files) never enters this block, so it extracts nothing and creates no ONNX session. The
        // condition is the files that are PRESENT (bge or cross-encoder), not what will be constructed
        // (BootPlan.loadsOrtNativeDir), because the cross-encoder is built lazily, after this point.
        if (plan.loadsOrtNativeDir()) {
            // nexus-ogccs: log the resolved onnx_models root BEFORE the first local model is
            // built — its fail-loud missing-model path should follow a line saying where the
            // engine looked and why.
            var onnxRoot = dev.nexus.service.vectors.OnnxModelPaths.resolved();
            log.info("event=onnx_model_root root={} source={}",
                    onnxRoot.root(), onnxRoot.source());
            // nexus-8ool4: load ONNX Runtime's native libraries from one per-version directory
            // extracted once under the engine's cache tree, instead of unpacking ~16 MB into a fresh
            // /tmp/onnxruntime-java<random> on every start (a killed engine never deletes it). Sets
            // onnxruntime.native.path unless the operator already did; best effort, never throws;
            // must precede any ORT use.
            OrtNativeDir.applyAtBoot();
        }
        // nexus-00wsf residual, review round 2 (T2 [24238]/[24239]): ONE
        // LocalOnnxAdmission per process, shared by BOTH routers and the
        // reranker below — wrapping "bge" separately per router (round 1's
        // defect) gave each router its own semaphore and doubled the
        // effective bound instead of capping the process-wide total.
        // Document embeds block (bulk indexing is not latency-sensitive);
        // query embeds and reranks use the bounded-timeout acquire so a
        // bulk-indexing burst cannot stall interactive search unboundedly.
        // It wraps only the ONNX members, never the Voyage embedders.
        // RDR-210 Step 4 (nexus-un7vj, nexus-e81g7): built whenever bge OR the cross-encoder is, not only
        // when bge is: a bge-profile engine with no bge files still reranks through the cross-encoder, which
        // shares this gate. fromEnv() reads PgSession, so this stays after the boot validation block above
        // (MainPciWiringTest pins that order).
        dev.nexus.service.vectors.LocalOnnxAdmission localOnnxAdmission = plan.buildsAdmissionGate()
                ? dev.nexus.service.vectors.LocalOnnxAdmission.fromEnv() : null;
        // The local (bge) member, present only when its files are.
        Bge768Embedder bge = null;
        if (plan.buildsBge()) {
            // Local model (RDR-160): bge-768. MiniLM is NOT loaded (Decision 5) — a
            // non-bge row is REFUSED (422), never silently embedded at the wrong dim.
            try {
                bge = new Bge768Embedder();
            } catch (OrtInitGate.ShutdownInProgressException e) {
                // A signal arrived before model init began: the gate is closed and its
                // deferred exit is already running on another thread. Do not start ORT;
                // wait for the exit rather than dying on a stack trace.
                log.info("event=boot_aborted_by_shutdown stage=bge768_init");
                Thread.currentThread().join();
                return;
            }
            // Bead nexus-s71lr: composition-root wiring so the progress log line and
            // GET /v1/status can report REAL queue-depth/thread-width (read from this
            // same admission gate) instead of omitting them. bge itself never looks
            // the gate up — it is handed the reference exactly once, here.
            bge.setAdmissionGate(localOnnxAdmission);
            final Bge768Embedder builtBge = bge;
            localEmbedActivitySupplier = builtBge::activitySnapshot;
        }
        var docLocal = bge == null ? null
                : new dev.nexus.service.vectors.AdmissionControlledEmbedder(bge, localOnnxAdmission, false);
        var qryLocal = bge == null ? null
                : new dev.nexus.service.vectors.AdmissionControlledEmbedder(bge, localOnnxAdmission, true);
        String routerKey = voyagePresent ? voyageKey : null;
        docEmbedRouter = new EmbedderRouter(docLocal, routerKey, "document", embedProfile);
        qryEmbedRouter = new EmbedderRouter(qryLocal, routerKey, "query", embedProfile);

        // One reranker per engine, chosen by the PROFILE (RDR-210 Technical Design 3), not by the key: a
        // voyage profile with a key reranks with Voyage (RDR-188: the same key grants the fused rerank
        // stage, the engine owns ALL Voyage traffic, no new credential surface); every other combination
        // reranks with the local ms-marco cross-encoder, so a bge profile sends no rerank text to Voyage
        // even on a keyed box. NX_RERANK_MODEL (RDR-157 config-via-env) is the SERVER-side successor of the
        // client's embeddings.rerankerModel knob (e.g. rerank-2.5-lite for cost/latency): model choice
        // moved server-side with the traffic — there is deliberately NO per-request model field.
        // The cross-encoder is lazy (its constructor touches no I/O): a not-yet-provisioned model degrades
        // the fused stage LOUD per request instead of failing boot, and is picked up on first rerank once
        // `nx init --service` lands it. It shares localOnnxAdmission (finding 4) and needs no bge embedder.
        String rerankModelEnv = System.getenv("NX_RERANK_MODEL");
        String rerankModel = (rerankModelEnv == null || rerankModelEnv.isBlank())
                ? dev.nexus.service.vectors.VoyageReranker.DEFAULT_MODEL
                : rerankModelEnv.trim();
        reranker = plan.buildReranker(
                () -> new dev.nexus.service.vectors.VoyageReranker(voyageKey, rerankModel),
                dev.nexus.service.vectors.CrossEncoderReranker::new,
                localOnnxAdmission);
        if (plan.crossEncoderFilesMissing()) {
            log.warn("event=cross_encoder_files_absent rerank=SKIPPED_PER_REQUEST voyage_rerank_calls=NONE "
                    + "cross_encoder=\"{}\" hint=\"{}\"",
                    presence.crossEncoderDetail(), plan.crossEncoderProvisionHint());
        }
        // nexus-pebfx.2: LOUD one-line embedding-mode banner. The 2026-06-10 migration ran for hours against
        // silent ONNX-384 fallback because the mode was invisible. RDR-210 Step 4: it names both families
        // (what was built, what is refused), the profile and the reranker; a keyless box, a degraded choice,
        // a partial bge install or an absent cross-encoder logs at WARN and carries the remedy.
        if (plan.loudBanner()) {
            log.warn("event=embedding_mode_banner mode={} models={} profile={} reranker={} rerank_via={} "
                    + "bge={} voyage={} backend=pgvector refused_422={} hint=\"{}\"",
                    docEmbedRouter.modeName(), docEmbedRouter.availableModels(), embedProfile.value(),
                    reranker.modelToken(), plan.rerankVia(), plan.bgeState(),
                    voyagePresent ? "key" : "no_key", plan.refusedFamilies(), plan.bannerHint());
        } else {
            log.info("event=embedding_mode_banner mode={} models={} profile={} reranker={} rerank_via={} "
                    + "bge={} voyage={} backend=pgvector refused_422={}",
                    docEmbedRouter.modeName(), docEmbedRouter.availableModels(), embedProfile.value(),
                    reranker.modelToken(), plan.rerankVia(), plan.bgeState(),
                    voyagePresent ? "key" : "no_key", plan.refusedFamilies());
        }
        var tenantScope = new TenantScope(ds);

        // Embedding profile (RDR-204 Phase 1, bead nexus-ft04v.6): the engine is
        // the only writer of nexus.embedding_profile, and the profile (NX_EMBED_PROFILE,
        // resolved above; the routers hold it) IS what is seeded. Seed the LOCAL
        // tenant's row for every content type now, after the routers exist —
        // idempotent (a second boot in the same mode changes nothing; a boot
        // after a config-driven mode switch overwrites every row). Fail loud,
        // same shape as the root-token seed above: a service whose profile
        // write fails is not in a state bead nexus-ft04v.8's register_collection
        // can trust.
        try {
            docEmbedRouter.seedEmbeddingProfile(
                    tenantScope, dev.nexus.service.db.TenantConstants.DEFAULT_TENANT);
        } catch (RuntimeException e) {
            ds.close();
            log.error("event=embedding_profile_seed_failed error=\"{}\"", e.getMessage(), e);
            System.exit(1);
        }

        // Pooler-mode backstop (nexus-bhzuv): if a PgBouncer is interposed
        // (NX_PGBOUNCER_ADMIN_URL set), refuse to bind unless it reports
        // pool_mode=transaction. SET LOCAL tenant GUCs leak across borrows under
        // session-mode pooling → cross-tenant read. No-op on the direct-PG path.
        // Runs BEFORE service.start(), mirroring the schema-migration fail-fast ordering.
        try {
            dev.nexus.service.db.PoolerModeCheck.verifyAtStartup();
        } catch (dev.nexus.service.db.PoolerModeCheck.PoolerModeException e) {
            ds.close();
            log.error("event=pooler_mode_check_failed error=\"{}\"", e.getMessage(), e);
            System.exit(1);
        }

        // RDR-205 (bead nexus-em75s.4): load + boot-check the tuple template
        // registry BEFORE the service starts serving — a breach (an
        // unparseable/malformed template, or a claim-log TTL that does not
        // exceed some template's retention by strictly more than one sweep
        // interval) refuses to start the process, same fail-fast-at-boot
        // shape as the pooler-mode and HNSW-floor checks above. Same one
        // clock this process pinned to UTC at the very top of main().
        dev.nexus.service.tuples.TemplateRegistry tupleTemplateRegistry;
        try {
            tupleTemplateRegistry = dev.nexus.service.tuples.TemplateRegistry.loadAtBoot(
                    NexusService.SWEEP_INTERVAL_HOURS * 3600L);
        } catch (dev.nexus.service.tuples.TemplateRegistryException e) {
            ds.close();
            log.error("event=tuple_template_registry_load_failed error=\"{}\"", e.getMessage(), e);
            System.exit(1);
            return;
        }

        // RDR-229 P3.4: the gate 3 latch, read here, synchronously, BEFORE the listener binds. The completion check's own sample is asynchronous
        // and can fail, so a reader that went by it could route to stale names after a one-row rename on the first requests of a restart.
        // A read that fails is retried with backoff, and when the database cannot answer in the deadline the engine does not serve (the same
        // fail-fast as every boot step above that cannot read it); it never guesses latched or not.
        dev.nexus.service.datamove.Gate3Latch gate3Latch;
        try {
            gate3Latch = dev.nexus.service.datamove.Gate3Latch.readAtBoot(adminConnection);
        } catch (IllegalStateException e) {
            ds.close();
            log.error("event=rdr229_gate3_latch_boot_read_failed error=\"{}\"", e.getMessage(), e);
            System.exit(1);
            return;
        }
        log.info("event=rdr229_gate3_latch_read latched={} pci_off={}", gate3Latch.latched(), gate3Latch.pciOff());
        // RDR-229 P4.0 (nexus-p2m1x.34): on a latched install the rename readiness, read here too, once, before the listener binds, so the boot floor holds from
        // the first request and not after the completion check's first full sample (36 s measured, bounded only by that sample's coverage scan). One attempt,
        // never a retry and never an exit: a read that fails answers unknown, and the floor then waits for the first sample as it always did.
        final var bootReadiness = dev.nexus.service.datamove.BootReadiness.readAtBoot(adminConnection, gate3Latch);
        // RDR-229 P3.5a and P3.5c: the ONE gate 3 signal (linda 2026-11-23: the latched value, never the live gate 3). The route boundary, the rename guard,
        // the CollectionRegistry instances and the repositories all take this same instance; there is no second lambda. The boot latch is read above, before
        // anything that reads or writes a collection is built or scheduled, so the signal has no unset state: it answers that latch until the completion
        // check starts, then the check's latch (seeded from the same read), which never returns to false.
        final var bootLatch = gate3Latch;
        var completionRef = new java.util.concurrent.atomic.AtomicReference<dev.nexus.service.datamove.CompletionBootWork>();
        dev.nexus.service.datamove.Gate3 gate3 = () -> { var c = completionRef.get(); return c != null ? c.gate3Latched() : bootLatch.latched(); };
        // What a rename still waits for (P3.7's code answers; the check's stub says the name-key drop move is missing until then). The latch row decides the
        // rename's path, except that no row with this readiness complete is latch_row_missing. Unset, before the completion check exists, it answers the
        // drop move is missing: a rename on a latched install is refused until the check can say otherwise (fails closed).
        dev.nexus.service.datamove.RenameReadiness renameReadiness = () -> {
            var c = completionRef.get();
            return c == null ? dev.nexus.service.datamove.RenameReadiness.Missing.NAME_KEY_DROP_MOVE : c.renameReadiness().missing();
        };
        // nexus-43ulx.12 (RDR-227): the router's valid-index set, built from the NX_SEARCH_PCI* settings the boot
        // validation block after the pool (above the schema migration) has already parsed, and handed to the
        // repository as its only index set (the empty default belongs to tests, never to production). RDR-229 P3.5c: the repository
        // takes the one gate 3 signal above, so it is built after the signal and before the service.
        var pciSweep = dev.nexus.service.vectors.PciIndexSweep.create(ds, dev.nexus.service.db.PgSession.startupPciSettings());
        var pgVectorRepo = new PgVectorRepository(tenantScope, docEmbedRouter, qryEmbedRouter, pciSweep, gate3);
        // nexus-wym0l: fix and log the fan-out arm cap against the pool this process runs with.
        pgVectorRepo.startupFanoutArmPermits();
        var service = new NexusService(port, token, ds, docEmbedRouter, pgVectorRepo, reranker,
                localEmbedActivitySupplier, tupleTemplateRegistry, null, System::getenv,
                () -> dev.nexus.service.db.PgSession.startupPciSettings().enabled(), null, null, gate3, renameReadiness);
        // RDR-210 Step 4 (nexus-un7vj): /version and /v1/status report the profile, the reranker and any
        // degraded-boot description beside the embedding mode. Bound before the listener starts.
        service.embedPosture(dev.nexus.service.http.EmbedPosture.of(plan, reranker));
        // nexus-csayy.6 (RDR-248): the import routes open a session only on an engine that holds the singleton lock
        // (null: NX_ENGINE_SINGLETON_LOCK=off, or a pooler, where the lock is skipped).
        service.importWiring().declareSingletonLockHeld(singletonLock != null);
        // Which accessor a reader uses: code that runs before the completion check below exists reads THIS
        // Gate3Latch (latched(), pciOff()), already read, never a guess (the gate3 adapter above does, then reads the check); code wired after it reads completionCheck.gate3Latched(), which is seeded
        // from this same object and sticky once true. The two agree from the first request of the engine, so no reader sees a window.
        // RDR-229 P4.0 stage A (nexus-p2m1x.34): the boot floor, bound BEFORE the listener starts. It reads the completion check through the same reference
        // the gate 3 signal reads, and answers closed while that is unset, so in the window between the listener and the check's first sample no
        // collection-scoped route serves with the floor unknown. The engine never exits at boot for it: the worker and the reconciler below start after
        // service.start() and are what the floor waits for.
        // nexus-p2m1x.34: until completionRef is set (below) the floor answers from the boot read, so a latched install whose readiness was read here holds it
        // from the first request; any other install stays closed in that window, as before.
        final var bootFloorBeforeCheck = dev.nexus.service.datamove.BootFloor.beforeCheck(bootLatch, bootReadiness);
        service.bootFloor(dev.nexus.service.datamove.BootFloor.over(completionRef::get, bootFloorBeforeCheck));
        service.start();
        // NX_SERVICE_PORT_FILE: the bound port, for a caller that asked for port 0. A caller that set the variable waits
        // on the file, so a write that fails is a failed boot, never a silent skip.
        try {
            PortFile.writeIfConfigured(System.getenv(PortFile.ENV), service.getPort());
        } catch (IOException | RuntimeException e) {
            log.error("event=port_file_write_failed path=\"{}\" error=\"{}\"", System.getenv(PortFile.ENV), e.toString());
            System.exit(1);
        }
        bootFloorBeforeCheck.announce();
        // The read half runs in every engine, whatever NX_SEARCH_PCI says: one read now, then one per
        // NX_SEARCH_PCI_SWEEP_SECONDS. Started after the service so the pool is serving; stopped in the
        // shutdown hook after the backend reaper and before ds.close(). Until the first read lands the set is empty and every single-collection
        // statement above the router threshold walks at hnsw.ef_search 1000, the safe direction.
        pciSweep.start();
        // nexus-43ulx.19: the DDL half, on a task of its own beside the read half. It acts only when NX_SEARCH_PCI=1
        // (start() schedules nothing otherwise) and only on the engine that holds the builder lock. Started after
        // the read half so its first refresh() has a set to replace; stopped in the hook right after the listener and
        // before the pool's reaper. A build in flight is not ended (nexus-f3yqd).
        String pciBootNonce = dev.nexus.service.db.BackendReaper.bootNonce(applicationName);
        // nexus-4lnn1.1.3 (RDR-230): the recall canary's query ring. Every engine runs a writer; only the builder-lock
        // holder's pass runs the 30-day delete (tenants: the reaper's, request_ledger_tenants and the pass's leaf tenants). nexus-4lnn1.1.4: the
        // same pass runs the recall canary through pgVectorRepo's serving statement path, on that ring.
        var pciQueryRing = new dev.nexus.service.vectors.PciQueryRing(tenantScope, pciSweep);
        var pciQueryRingExpiry = new dev.nexus.service.vectors.PciQueryRingExpiry(tenantScope, service::ringTenants);
        service.queryRing(pciQueryRing);
        pciQueryRing.start();
        // nexus-f3yqd.3: GET /v1/status's boot_work, the heavy work this engine is doing. Built here, handed to the
        // route and to each producer; the PCI reconciler is the first. The entries name no collection, tenant or
        // index (the route is unauthenticated). Pinned in MainPciWiringTest and NexusServiceBootWorkWiringTest.
        var bootWork = new BootWorkRegistry(java.time.Clock.systemUTC());
        service.bootWork(bootWork);
        var pciReconciler = dev.nexus.service.vectors.PciReconciler.create(ds, adminConnection, pciBootNonce, pciSweep,
                dev.nexus.service.db.PgSession.startupPciSettings(), pciQueryRingExpiry::expireAll, pgVectorRepo,
                tenantScope, gate3).bootWork(bootWork);
        // RDR-229 P3.4: the query ring admits on the id index once the reconciler's latch holds (the name indexes retire), read at each admission.
        pciQueryRing.followLatch(pciReconciler.canaryLatch());
        pciReconciler.start();
        // nexus-43ulx.23: GET /v1/status's per_collection_indexes, served from what the two halves already hold (the
        // sweep's last read, the reconciler's cached status): no catalog query per request. Bound here because the
        // route is registered in NexusService's constructor, before either half exists; the key is omitted until now.
        // nexus-4lnn1.1.5 (RDR-230 Technical Design 7): this_engine.maintenance, the recall canary's latest results from
        // the reconciler's memory (the reindex half reads off until Phase 2). Same rule: no query per request.
        service.perCollectionIndexes(() -> dev.nexus.service.http.StatusHandler.PerCollectionIndexes.of(
                pciSweep.status(), pciReconciler.status(), pciReconciler.maintenance()));

        // nexus-dxsjc (nexus-4lnn1 R4): the per-leaf bloat view of nexus.chunks, read on a task of its own (a statistics
        // read that fails or hangs must not touch the router's index set) and served from its cache by GET /v1/status.
        var leafBloatSweep = dev.nexus.service.vectors.LeafBloatSweep.create(ds, dev.nexus.service.db.PgSession.startupPciSettings());
        leafBloatSweep.start();
        service.chunksLeafBloat(() -> dev.nexus.service.http.StatusHandler.ChunksLeafBloat.of(
                leafBloatSweep.status(), leafBloatSweep.periodSeconds()));
        // nexus-i827c: the same cache, named, on the operator-only GET /v1/admin/chunks-leaves.
        // RDR-230 Phase 1 (Sam, 2026-11-06): plus the recall canary's per-index list, which GET /v1/status does not carry.
        service.chunksLeaves(leafBloatSweep::status, leafBloatSweep::periodSeconds, pciReconciler::maintenance);
        // nexus-w47y6.19: the operator's rebuild of the indexes the partitioned search's build gate leaves out. Bound, never started: the pass runs it when POST /v1/admin/pci-rebuild asks.
        pciReconciler.rebuildJob().expireAfter(java.time.Duration.ofSeconds(3L * pciReconciler.status().sweepSeconds()));   // a request no pass takes in three periods expires
        service.pciRebuild(pciReconciler.rebuildJob(), pciReconciler::rebuildBuilderState);
        // nexus-6pfgb.43: the chunk CHECK add/validate routes run DDL on the admin connection; nothing calls them.
        service.chunkConstraintAdmin(new dev.nexus.service.vectors.ChunkConstraintAdmin(adminConnection, gate3));
        // nexus-6pfgb.44: the same for the catalog TTL CHECK census/add/validate routes; nothing calls them.
        service.catalogTtlCheckAdmin(new dev.nexus.service.db.CatalogTtlCheckAdmin(adminConnection));
        // nexus-6pfgb.42: and for the manifest CHECK census/add/validate routes (chunk_index, labels); nothing calls them.
        service.manifestChecks().bind(adminConnection);
        // nexus-f3yqd: the same for the user-started chash VALIDATE CONSTRAINT job; bound here, started only by a user's POST.
        service.chashConstraintValidator(adminConnection);
        // nexus-hbnml: a retired aspect_extraction_queue table that still holds rows (aspects-005-2 keeps it) is
        // drained onto the aspects tuples once, shortly after boot; the next boot's guard drops the emptied table.
        service.aspectQueueDrain(adminConnection);

        log.info("event=service_ready port={}", service.getPort());

        // nexus-f3yqd.2.13 (RDR-246): the data-move worker works the open moves of nexus.data_moves, one at a time, on its
        // own admin connections, after the listener is bound. It reads the library install the migration above recorded.
        // Never takes the engine down: a worker that cannot start is logged and the engine serves without it.
        // RDR-229 P4.1: the worker and the drop move's registration pass are started together, from ONE build declaration (startDataMoves): the pass registers the move only on an
        // engine that carries P4.0 stage B (NamePathRetired.PRESENT, held by Rdr229NamePathRetiredPinTest) and the B3 requirements on the completion check and the floor
        // (NamePathRetired.B3_PRESENT), and the worker grants the move's on_complete its setting on the same two facts. It reads every condition itself and refuses, naming the cause, until they hold.
        var dataMoves = startDataMoves(adminConnection, dmlUtilsInstaller, applicationName, singletonLock != null,
            dev.nexus.service.datamove.DataMoveWorker.Settings.fromEnv(System::getenv), dev.nexus.service.http.VersionHandler.resolveReleaseVersion());
        var dataMoveWorker = dataMoves.worker();
        var p41DropPass = dataMoves.pass();
        // nexus-f3yqd.2.17: each open or failed move is an entry of /v1/status boot_work, sampled on its own thread
        // because the worker's is in a CALL for hours; nx doctor turns a blocked: or failed: one into a red row.
        var moveBootWork = startMoveBootWork(bootWork, dataMoveWorker, adminConnection);
        // nexus-azcro: a deferred library upgrade and any retired library schemas are standing boot_work entries, so nx doctor can say so (the schema read runs off the boot thread).
        dev.nexus.service.datamove.LibraryUpgradeBootWork.report(bootWork, dmlUtilsInstaller.status(), adminConnection,
            dev.nexus.service.datamove.LibraryUpgradeBootWork.ownThread());
        // 8.7.1: /v1/status says when the re-own move completed (read on the admin connection, which alone reads nexus.data_moves), so nx doctor can tell a first boot from a restart.
        bootWork.reownMoveCompletedAt(dev.nexus.service.db.ReownMoveCompletion.statusSupplier(adminConnection));
        // nexus-p2m1x.17 (RDR-229 P3.1): the boot-time completion check, after the schema walk and on the admin connection.
        // It READS (the session is read-only at the server) and reports where the three gates stand in /v1/status
        // boot_work; no boot-time data migration, the stamp is a visible data move. Never takes the engine down.
        var completionCheck = startCompletionBootWork(bootWork, adminConnection, pciReconciler.gate3Source(), gate3Latch, bootReadiness);
        // The check reads again when a worker's move completes and when a reconciler pass ends; its 60 s poll backs those up.
        // When the check could not start (null) completionRef stays unset and the floor keeps answering from the boot read for the whole process (nexus-p2m1x.34):
        // a latched install whose boot read found nothing awaited keeps serving (those facts are monotone), any other stays closed, as it always was.
        if (completionCheck != null) {
            completionRef.set(completionCheck);
            if (dataMoveWorker != null) {
                dataMoveWorker.onMoveCompleted(completionCheck::onMoveCompleted);
                // RDR-229 P4.0: the floor names the worker libraries as its cause while a move over a table with rows waits for them
                completionCheck.workerCause(dataMoveWorker::libraryCause);
                // RDR-229 P4.0: while the boot floor is closed the worker looks for work every second, not every poll interval, so a fresh install's
                // chain of moves (each registered by a pass and finished here) is not paid a 10 s idle at every link.
                dataMoveWorker.hurryWhile(() -> !completionCheck.bootFloor().held());
            }
            pciReconciler.onPassEnded(completionCheck::onReconcilerPassEnded);
        }
        // nexus-p2m1x.22 (RDR-229 P3.4): the reconciler builds the id-predicate indexes only once gate 2 of that check holds (its
        // latest read; no check, no id build), so a chunk-family on_complete cannot end one.
        pciReconciler.idBuildGate(() -> {
            // RDR-229 P4.0 stage B: gate 2 holds now, or gate 3 has latched (the latch implies gates 1 and 2 held): P4.1's drops never close the id builds
            return completionCheck != null && completionCheck.gate2HoldsOrLatched();
        });
        // linda, 2026-11-22: once gate 3 has LATCHED (the check's cached read of the latch row, never the live gate 3) and the id readers are present (IdReaders.PRESENT, a constant P3.5c flips) the name-predicate indexes retire: a name index is dropped where its collection's id index is VALID, and none is built.
        pciReconciler.retireNameIndexesWhen(() -> singletonLock != null && (gate3Latch.latched() || completionCheck != null && completionCheck.gate3Latched()));
        // nexus-zzbtl: once gate 2 holds (the stamp is complete, or gate 3 has latched) no name-predicate index is built: the boot floor keeps every route that
        // reads one closed until gate 3, and gate 3 needs the id index in any case. Only for an engine that took the lock: with NX_ENGINE_SINGLETON_LOCK=off or a pooler a peer may serve names.
        pciReconciler.stopNameBuildsWhen(() -> singletonLock != null && completionCheck != null && completionCheck.gate2HoldsOrLatched());
        holdNameBuildsWhileCompletionsWait(pciReconciler, dataMoveWorker);
        // A latch written while NX_SEARCH_PCI was off (its row says pci_off) required no id index, so with PCI on now the reconciler builds them first,
        // as if gate 2 held. Readers stay on the id either way.
        pciReconciler.buildIdIndexesFirstWhen(() -> gate3Latch.pciOff() || completionCheck != null && completionCheck.gate3LatchedPciOff());
        // nexus-p2m1x.20 (RDR-229 P3.3b): the per-leaf id unique-index pass, after the engine serves. Not the PCI reconciler's: it runs whether
        // NX_SEARCH_PCI is on or off and starts only when gate 1 of the completion check holds (its latest read; no check, no pass).
        var leafIndexPass = startLeafIndexPass(bootWork, adminConnection, completionCheck);
        // RDR-229 P3.7: the name-key drop move is registered by an engine pass once the completion check's latest read says gate 3 is latched (the check stays read only).
        var nameKeyDropPass = startNameKeyDropPass(adminConnection, completionCheck);
        // nexus-p2m1x.22 (RDR-229 P3.4): the id-keyed UNIQUE arbiters the id-keyed upserts need and the id twins' supporting indexes, after the engine serves, once gate 2 of
        // the completion check holds (its latest read; no check, no pass). Gate 3 requires them.
        var idUniqueIndexPass = startIdUniqueIndexPass(bootWork, adminConnection, completionCheck);

        // Parent-death watchdog (nexus-03bcg): exit if the supervisor (our parent
        // process) dies, so an OOM-killed supervisor leaves no orphaned-but-serving
        // JVM (the orphan would keep /health green while its lease ages out, and a
        // heal-on-next-use re-spawn would then double-spawn a 2nd JVM). Opt-in via
        // NX_SERVICE_PARENT_DEATH_EXIT=1 (set by the supervisor when it spawns us)
        // so standalone/test runs with no supervisor are unaffected. This is the
        // portable (Linux + macOS) complement to the Linux-only PR_SET_PDEATHSIG
        // the supervisor also arms on the child.
        if ("1".equals(System.getenv("NX_SERVICE_PARENT_DEATH_EXIT"))) {
            ProcessHandle.current().parent().ifPresentOrElse(parent -> {
                Thread watchdog = new Thread(() -> {
                    try {
                        parent.onExit().get();   // completes when the supervisor exits
                    } catch (InterruptedException ie) {
                        Thread.currentThread().interrupt();
                        return;
                    } catch (Exception e) {       // onExit unsupported for this handle (RuntimeException)
                        log.warn("event=parent_death_watchdog_error error=\"{}\"", e.toString());
                        return;
                    }
                    log.warn("event=supervisor_exited action=self_exit "
                            + "reason=orphan_prevention parent_pid={}", parent.pid());
                    // halt, not exit: orphan-prevention is a hard kill, not a graceful
                    // shutdown. System.exit would run the shutdown hook → HikariCP
                    // ds.close() can stall ~30s on a dead PG (the OOM path took the
                    // supervisor AND likely PG). On Linux PR_SET_PDEATHSIG SIGKILLs us
                    // first anyway; halt makes the macOS path equally prompt (CRE M-1).
                    Runtime.getRuntime().halt(143);
                }, "parent-death-watchdog");
                watchdog.setDaemon(true);
                watchdog.start();
                log.info("event=parent_death_watchdog_armed parent_pid={}", parent.pid());
            }, () -> log.warn("event=parent_death_watchdog_skipped reason=no_parent_handle"));
        }

        // nexus-43ulx.19: the reconciler's scheduler stops here with shutdownNow() and NO await (an in-flight
        // CREATE INDEX CONCURRENTLY is neither waited for nor ended: it finishes in Postgres, nexus-f3yqd).
        Runnable stopPciReconciler = pciReconciler::stop;

        // Everything the shutdown hook does that does not touch ONNX Runtime. Also the whole
        // cleanup on the gate's expired-bound path (nexus-y6aj0), which ends in libc _exit
        // and so runs no hook: native model work is still live there, so the embedder
        // closes are skipped, and so is ds.close(), which can stall about 30 s on a dead PG
        // (process exit closes the sockets, and the reaper has already ended the backends).
        Runnable stopAllButEmbedders = () -> {
            service.stop();
            if (dataMoveWorker != null) {
                dataMoveWorker.stop();   // cancels a CALL in flight at the server; the run resumes at the next boot
            }
            if (moveBootWork != null) {
                moveBootWork.close();
            }
            if (completionCheck != null) {
                completionCheck.close();
            }
            if (leafIndexPass != null) {
                leafIndexPass.close();   // a build in flight keeps running in Postgres
            }
            if (nameKeyDropPass != null) {
                nameKeyDropPass.close();
            }
            if (p41DropPass != null) {
                p41DropPass.close();
            }
            if (idUniqueIndexPass != null) {
                idUniqueIndexPass.close();   // a build in flight keeps running in Postgres
            }
            stopPciReconciler.run();
            // nexus-g17tf: right after the listener stops and the reconciler's stop
            // (both return at once: neither waits), ahead of the embedder
            // closes (each can wait up to 5s) so the reaper always runs inside a
            // 10s container stop grace. Hikari's close aborts the sockets, and a
            // CPU-bound backend never notices a closed socket; only the postmaster
            // signal pg_terminate_backend sends reaches it. Fresh connection, never
            // a pool borrow (the pool is what the runaways hold). SIGKILL (OOM, an
            // expired grace) runs no hook at all: that path is bounded only by the
            // statement_timeout on the search transactions.
            //
            // nexus-f3yqd: only the pool's backends are ended. The per-collection index builder's backend (admin
            // role, nexus-pci-builder-<nonce>) is left to finish a build in flight: its session holds the builder's
            // advisory lock, so the next engine starts no parallel build, and it adopts the index when it is done.
            // Stopping Postgres itself still ends the build. The call is one 3 s connect plus one 6 s socket read.
            dev.nexus.service.db.BackendReaper.terminateAtShutdown(
                    dbUrl, dbUser, dbPass, applicationName,
                    ds.getHikariPoolMXBean().getActiveConnections());
            // nexus-43ulx.12: end the catalog reads before the pool they borrow from closes. AFTER the reaper and
            // never waiting: a read on a silent socket ignores the interrupt, and the reaper has a 10 s grace to
            // keep; closing the pool below aborts that socket.
            pciSweep.stop();
            leafBloatSweep.stop();
            pciQueryRing.stop();   // nexus-4lnn1.1.3: no flush; what is still queued is lost, as designed
        };
        OrtInitGate.process().onBoundExpired(stopAllButEmbedders);

        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            log.info("event=shutdown_signal");
            stopAllButEmbedders.run();
            // doc and qry routers each hold their OWN AdmissionControlledEmbedder
            // (different acquisition policy — see LocalOnnxAdmission), but both
            // wrap the SAME underlying "bge" delegate, so closing either
            // AdmissionControlledEmbedder.close() reaches the same native ONNX
            // session + tokenizer; a second close is harmless (close() swallows
            // it). But each router owns its OWN CceEmbedder with its OWN bounded
            // virtual-thread executor for the parallel per-chunk fan-out
            // (nexus-9okyk) — both routers must be closed to shut both down.
            docEmbedRouter.close();
            qryEmbedRouter.close();
            ds.close();
            // nexus-5tykh: last, so a successor engine cannot take the lock while this one still ends backends.
            if (singletonLock != null) {
                singletonLock.close();
            }
        }));

        // Block main thread until shutdown
        Thread.currentThread().join();
    }

    /**
     * The one source of the build declaration the engine hands out: {@code NamePathRetired.builds()}. {@link #startDataMoves} reads it once and gives that value to the
     * pass and to the worker; a test replaces it to flip what the engine declares, and restores it.
     */
    static volatile java.util.function.Supplier<dev.nexus.service.datamove.P41DropPass.Builds> buildsSource = dev.nexus.service.datamove.NamePathRetired::builds;

    /** The engine's data-move worker and the drop move's registration pass (either may be null: each is logged and swallowed when it cannot start), and the one declaration both were given. */
    record DataMoves(dev.nexus.service.datamove.DataMoveWorker worker, dev.nexus.service.datamove.P41DropPass pass,
                     dev.nexus.service.datamove.P41DropPass.Builds builds) { }

    /**
     * Starts the worker and the drop pass from one declaration, read once from {@link #buildsSource}. The engine calls this and nothing else to start either, so neither
     * can be given a Builds of its own (fix round 3, folio 54471 item 5): {@code MainDataMoveWorkerBuildsTest} flips the source and checks that the pass and the worker
     * both act on the flipped value.
     */
    static DataMoves startDataMoves(dev.nexus.service.db.AdminConnection admin, dev.nexus.service.db.DmlUtilsInstaller installer, String engineApplicationName,
            boolean singletonLockHeld, dev.nexus.service.datamove.DataMoveWorker.Settings settings, String releaseVersion) {
        var builds = buildsSource.get();
        var worker = startDataMoveWorker(admin, installer, engineApplicationName, singletonLockHeld, settings, builds);
        var pass = dev.nexus.service.datamove.P41DropPass.startForEngine(admin, releaseVersion, builds);
        return new DataMoves(worker, pass, builds);
    }

    /**
     * Starts the data-move worker with its schedule and its build declaration supplied, or returns null when it cannot start. Any failure here is logged and swallowed: the
     * engine serves whether or not a move can run, and every registered move then shows as not worked. {@link #startDataMoves} calls it.
     */
    static dev.nexus.service.datamove.DataMoveWorker startDataMoveWorker(
            dev.nexus.service.db.AdminConnection admin, dev.nexus.service.db.DmlUtilsInstaller installer,
            String engineApplicationName, boolean singletonLockHeld, dev.nexus.service.datamove.DataMoveWorker.Settings settings,
            dev.nexus.service.datamove.P41DropPass.Builds builds) {
        try {
            var worker = dev.nexus.service.datamove.DataMoveWorker.create(admin, installer, settings, engineApplicationName, singletonLockHeld, builds);
            worker.start();
            return worker;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {   // a LinkageError or an initializer failure is the worker's, not the engine's
            log.error("event=data_move_worker_not_started cause=\"{}\"", e.toString(), e);
            return null;
        }
    }

    /**
     * RDR-229 P3.1, P3.3a: the completion check's reporter (the boot read set, CompletionCheck.ReadSet.boot()), or null when it cannot start; never throws. Gate 3 reads P3.4's id-index
     * coverage from the PCI reconciler ({@code PciReconciler#gate3Source}): it holds once every collection that requires one has a VALID id-predicate index.
     */
    private static dev.nexus.service.datamove.CompletionBootWork startCompletionBootWork(BootWorkRegistry bootWork,
            dev.nexus.service.db.AdminConnection admin, dev.nexus.service.datamove.CompletionCheck.Gate3Source gate3,
            dev.nexus.service.datamove.Gate3Latch gate3Latch, dev.nexus.service.datamove.BootReadiness bootReadiness) {
        try {
            // RDR-229 P3.4 (linda, 2026-11-22): gate 3 also requires IdUniqueIndexPass's runtime-built indexes (the
            // arbiters the id-keyed upserts need, and the id twins' supporting indexes); read only after gate 2 and complete PCI coverage.
            var check = dev.nexus.service.datamove.CompletionBootWork.atBoot(bootWork, admin, gate3,
                java.util.List.of(dev.nexus.service.datamove.IdUniqueIndexPass::allValid),
                dev.nexus.service.datamove.CompletionCheck.Gate3LatchWriter.IMMEDIATE, gate3Latch, bootReadiness);
            check.start();
            return check;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.error("event=rdr229_completion_not_started cause=\"{}\"", e.toString(), e);
            return null;
        }
    }

    /**
     * nexus-hnpy4: while a data move gate 2 stands on waits for an index build in flight (it ends none), the reconciler starts no new name build, so a
     * serial name pass cannot keep that completion waiting build after build. No worker (data moves off): nothing to wait on, nothing held.
     */
    public static void holdNameBuildsWhileCompletionsWait(dev.nexus.service.vectors.PciReconciler reconciler, dev.nexus.service.datamove.DataMoveWorker worker) {
        if (worker != null) {
            reconciler.holdNameBuildsWhen(worker::completionWaitingOnBuilds);
        }
    }

    /**
     * RDR-229 P3.3b: the per-leaf unique-index pass, or null when it is not started; never throws. Not started without a completion
     * check (its gate is the check's latest read of gate 1, and there is none to read). Its changeset_id carries the engine's release
     * version ("dev" on an unreleased build). The swap moves it registers carry P3.3c's text ({@code Rdr229SwapMove#spec}). Package-private
     * so a test can call it.
     */
    static dev.nexus.service.vectors.LeafIndexPass startLeafIndexPass(BootWorkRegistry bootWork,
            dev.nexus.service.db.AdminConnection admin, dev.nexus.service.datamove.CompletionBootWork completionCheck) {
        if (completionCheck == null) {
            log.error("event=leaf_index_pass_not_started reason=no_completion_check");
            // No boot_work entry, on purpose (review r2, O6): one would read as work in progress to nx upgrade for as long as the engine
            // runs, and nx doctor has no row for this id. The signal that is read is the ABSENT rdr229_completion status field, which
            // startCompletionBootWork's own error (event=rdr229_completion_not_started) accompanies.
            return null;
        }
        try {
            String version = dev.nexus.service.http.VersionHandler.resolveReleaseVersion();
            var pass = new dev.nexus.service.vectors.LeafIndexPass(admin, bootWork,
                () -> completionCheck.gate1HoldsOrLatched(),   // gate 1 holds now, or gate 3 has latched (RDR-229 P4.0 stage B)
                version == null ? "dev" : version);
            pass.start();
            return pass;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.error("event=leaf_index_pass_not_started cause=\"{}\"", e.toString(), e);
            return null;
        }
    }

    /**
     * RDR-229 P3.7: the name-key drop move's registration pass, or null when it is not started; never throws. Not started without a completion check (it
     * registers from the check's latest read, and there is none to read). The row's changeset_id carries the engine's release version ("dev" on an
     * unreleased build). Package-private so a test can call it.
     */
    static dev.nexus.service.datamove.NameKeyDropPass startNameKeyDropPass(dev.nexus.service.db.AdminConnection admin,
            dev.nexus.service.datamove.CompletionBootWork completionCheck) {
        if (completionCheck == null) {
            log.error("event=name_key_drop_pass_not_started reason=no_completion_check");
            return null;
        }
        try {
            String version = dev.nexus.service.http.VersionHandler.resolveReleaseVersion();
            var pass = new dev.nexus.service.datamove.NameKeyDropPass(admin, completionCheck::latest, version == null ? "dev" : version);
            pass.start();
            return pass;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.error("event=name_key_drop_pass_not_started cause=\"{}\"", e.toString(), e);
            return null;
        }
    }

    /**
     * RDR-229 P3.4: the id unique-index pass, or null when it is not started; never throws. Not started without a completion check (its
     * gate is the check's latest read of gate 2). Package-private so a test can call it.
     */
    static dev.nexus.service.datamove.IdUniqueIndexPass startIdUniqueIndexPass(BootWorkRegistry bootWork,
            dev.nexus.service.db.AdminConnection admin, dev.nexus.service.datamove.CompletionBootWork completionCheck) {
        if (completionCheck == null) {
            log.error("event=id_unique_index_pass_not_started reason=no_completion_check");
            return null;
        }
        try {
            var pass = new dev.nexus.service.datamove.IdUniqueIndexPass(admin, bootWork,
                () -> completionCheck.gate2HoldsOrLatched());   // gate 2 holds now, or gate 3 has latched (RDR-229 P4.0 stage B)
            // gate 3 waits for these indexes: the check reads again as soon as the pass has built, not at its next 60 s poll (RDR-229 P4.0)
            pass.onBuilt(completionCheck::onIdIndexPassBuilt);
            pass.start();
            return pass;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.error("event=id_unique_index_pass_not_started cause=\"{}\"", e.toString(), e);
            return null;
        }
    }

    /** The reporter of {@link #startDataMoveWorker}'s worker, or null when there is no worker or it cannot start; never throws. */
    private static dev.nexus.service.datamove.MoveBootWork startMoveBootWork(BootWorkRegistry bootWork,
            dev.nexus.service.datamove.DataMoveWorker worker, dev.nexus.service.db.AdminConnection admin) {
        if (worker == null) {
            // no worker: say so, or nx doctor reads "no data move is open" from an engine that works none
            dev.nexus.service.datamove.MoveBootWork.reportWorkerNotRunning(bootWork);
            return null;
        }
        try {
            var reporter = new dev.nexus.service.datamove.MoveBootWork(bootWork, worker, admin);
            reporter.start();
            return reporter;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable e) {
            log.error("event=data_move_boot_work_not_started cause=\"{}\"", e.toString(), e);
            // the worker runs and nothing reports its moves: say so, or nx doctor reads green over unseen moves
            dev.nexus.service.datamove.MoveBootWork.reportReporterNotRunning(bootWork);
            return null;
        }
    }

    // ── One engine per database (nexus-5tykh) ────────────────────────────────

    /**
     * The singleton lock, or null when the operator opted out or a pooler is configured (both logged at WARN).
     * Exits 1 (after closing the pool) on an invalid setting, an unreachable database or a holder that outlasts the
     * wait. On success the monitor is running: a lock lost and taken back clears the {@code CollectionRegistry}
     * cache; a lock lost to another engine exits the process with {@link EngineSingletonLock#EXIT_STATUS}.
     */
    private static EngineSingletonLock bootSingletonLock(HikariDataSource ds, String dbUrl, String dbUser,
                                                         String dbPass, String poolApplicationName) {
        String lockApplicationName = poolApplicationName + EngineSingletonLock.NAME_SUFFIX;
        try {
            var settings = EngineSingletonLock.Settings.fromEnv(System::getenv);
            var lock = EngineSingletonLock.acquireAtBoot(settings,
                EngineSingletonLock.jdbcOpener(dbUrl, dbUser, dbPass, lockApplicationName), lockApplicationName)
                .orElse(null);
            if (lock != null) {
                lock.startMonitor(settings.checkInterval(), dev.nexus.service.db.CollectionRegistry::evictAll,
                    // Its own thread: System.exit blocks on the shutdown hook, and the hook closes the lock, which
                    // stops the very thread that called exit.
                    message -> new Thread(() -> System.exit(EngineSingletonLock.EXIT_STATUS),
                        "engine-singleton-lock-exit").start());
            }
            return lock;
        } catch (IllegalArgumentException e) {
            ds.close();
            log.error("event=engine_singleton_lock_env_invalid error=\"{}\"", e.getMessage());
        } catch (EngineSingletonLock.HeldElsewhereException e) {
            ds.close();
            log.error(e.getMessage());
        } catch (EngineSingletonLock.PoolerSuspectedException e) {
            ds.close();
            log.error(e.getMessage());
        } catch (java.sql.SQLException e) {
            ds.close();
            log.error("event=engine_singleton_lock_connect_failed error=\"{}\"", e.getMessage());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            ds.close();
            log.error("event=engine_singleton_lock_interrupted");
        }
        System.exit(1);
        return null;
    }

    // ── Migration datasource factory ─────────────────────────────────────────

    /**
     * Builds a single-connection HikariCP pool for schema migration.
     *
     * <p>Uses {@code NX_DB_ADMIN_*} when present, falling back to the supplied
     * {@code defaultUrl/defaultUser/defaultPass} (the regular application
     * credentials) for dev/test setups where one role owns both DDL and DML.
     *
     * <p>The partial-config guard (all three {@code NX_DB_ADMIN_*} values or none) lives in
     * {@link dev.nexus.service.db.AdminConnection#resolve}, which {@code main} calls once; this method
     * only turns the resolved values into a pool.
     *
     * <p>Pool size 1: Liquibase uses a single connection sequentially.
     */
    private static HikariDataSource buildMigrationDataSource(dev.nexus.service.db.AdminConnection admin) {
        String url = admin.url();
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(url);
        cfg.setUsername(admin.user());
        cfg.setPassword(admin.password());
        cfg.setMaximumPoolSize(1);
        cfg.setMinimumIdle(1);
        cfg.setConnectionTimeout(30_000);
        cfg.setPoolName("nexus-migration");
        // nexus-u9zkn: tcpKeepAlive only. The migration walk has no statement bound (one changeset may
        // rewrite gigabytes in a single transactional statement), so it gets no read bound either.
        dev.nexus.service.db.PoolKeepAlive.apply(cfg, url);
        return new HikariDataSource(cfg);
    }

    private static String requireEnv(String name) {
        String v = System.getenv(name);
        if (v == null) {
            throw new IllegalStateException("Required environment variable not set: " + name);
        }
        return v;
    }

    private static int intEnv(String name, int defaultValue) {
        String v = System.getenv(name);
        if (v == null || v.isBlank()) return defaultValue;
        return Integer.parseInt(v.trim());
    }
}
