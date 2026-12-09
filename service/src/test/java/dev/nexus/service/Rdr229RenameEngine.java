// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.CompletionBootWork;
import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.DataMoveWorker;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.IdUniqueIndexPass;
import dev.nexus.service.datamove.NameKeyDropMove;
import dev.nexus.service.datamove.NameKeyDropPass;
import dev.nexus.service.datamove.P35bChangesets;
import dev.nexus.service.datamove.RenameReadiness;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.BackendReaper;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.TokenStore;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.BooleanSupplier;
import java.util.function.Function;

/**
 * RDR-229 P3.7 / residual R9 (nexus-p2m1x.27, nexus-p2m1x.48): a booted engine on a database that survives a restart, for the
 * rename tests. It is {@code Main}'s boot in one JVM: the schema walk (as the migrating role, on the pg_background image),
 * {@link NexusService} over the same database, the real {@link DataMoveWorker}, the real {@link CompletionBootWork} (built with
 * {@link IdUniqueIndexPass#allValid} as gate 3's extra, as {@code Main.startCompletionBootWork} builds it), the production
 * {@link IdUniqueIndexPass} (ticked every 200 ms here; production ticks it every 60 s after 30 s), the production {@link NameKeyDropPass} (every 100 ms)
 * and the engine's LeafIndexPass, which registers the swaps gate 2 waits for. A {@link #restart} stops all of them and boots again on the same
 * database, so a CONTINUE changeset that the first walk skipped (its precondition read an incomplete stamp move) is applied by the second walk, as on
 * an install. The P3.5b changeset list is the real resource ({@code db/rdr229/p35b-continue-changesets.txt}).
 *
 * <p><b>Known limit: the PCI-coverage clause of gate 3 is simulated at its input.</b> The harness engine has no vector repository and no PCI
 * reconciler, so the check reads a {@link CompletionCheck.Gate3Source} that answers "every live registry row is planned and has a VALID id index"
 * ({@link CompletionCheck.IdIndexCoverage}). On a store with nothing to index that is what production reports; a store with collections large enough
 * to build per-collection indexes adds PCI build time before the latch in production, which this harness does not model. Nothing else of gate 3 is
 * faked: the stamp moves, the FK validation moves, the swaps, the id-unique-index pass and its vectors-084 changesets, and the name-key drop move run
 * for real, and the check reads the real registry, CHECKs and databasechangelog. {@link #gate3(boolean)} closes and opens the simulated input, so a
 * test can hold the engine just before the latch.
 *
 * <p>The engine is built through {@code NexusService}'s package-private constructor that takes {@link Gate3} and {@link RenameReadiness} (both
 * read per call), fed from {@link CompletionBootWork#gate3Latched()} and {@link CompletionBootWork#renameReadiness()}.
 */
final class Rdr229RenameEngine implements AutoCloseable {

    static final ObjectMapper MAPPER = new ObjectMapper();
    static final String ROOT = "tok-root-rdr229-rename-0123456789abcdefghij";
    /** The name-key drop move's label (P3.7). */
    static final String DROP_LABEL = "rdr229-name-key-drop";

    final PostgreSQLContainer<?> pg;
    final AdminConnection admin;
    final HttpClient http = TestHttp.client();
    private final AtomicBoolean gate3Open = new AtomicBoolean(true);
    private int boots;
    private int minted;
    private volatile boolean workerAtBoot = true;
    /** RDR-229 P4.0 stage A: whether the engine serves behind the boot floor, as {@code Main} wires it. Off by default: the P3 tests run the dual path. */
    private volatile boolean bootFloor;
    /** RDR-229 P4.0 stage B: serve {@code /v1/vectors} through a {@link dev.nexus.service.vectors.PgVectorRepository} (a fake 384-wide embedder over the latched gate 3); off by default, as before. */
    private volatile boolean vectorServing;
    private volatile boolean tupleSpace;
    /**
     * RDR-229 P4.0: run the engine's passes and the worker on the schedules production gives them ({@code Main}), not the 100-200 ms ones the chain tests
     * use, so a test can bound how long a fresh install waits for its floor. Off by default.
     */
    private volatile boolean productionSchedules;
    private dev.nexus.service.datamove.MoveBootWork moveBootWork;

    DmlUtilsInstaller installer;
    private HikariDataSource ds;
    private NexusService service;
    private BootWorkRegistry bootWork;
    private DataMoveWorker worker;
    private CompletionBootWork check;
    private TenantScope scope;
    private RenameReadiness readiness;
    private NameKeyDropPass registrar;

    /** The version the harness's registrar passes, as the stage-2 pass passes the engine's own: it lands in the drop move's changeset_id. */
    static final String ENGINE_VERSION = "9.9.9-rename-harness";

    /** A database on the pg_background image with the roles and libraries a data-move engine needs; nothing is walked yet. */
    Rdr229RenameEngine() throws Exception {
        this(true);
    }

    /**
     * {@code libraries} false is an engine with no data-move worker libraries (RDR-229 P4.0, nexus-p2m1x.34): the same container, but the
     * pg_background extension is never created and the library roles are never bootstrapped, so the install reports "pg_background is not installed"
     * and no move can run through dml_utils, as on a bundle older than 0.1.190 or the Python substrates. Only the pgvector
     * extension the walk needs is created.
     */
    Rdr229RenameEngine(boolean libraries) throws Exception {
        this(libraries, false);
    }

    /**
     * {@code oneRole} true is the BYO posture (RDR-246): the migrating role IS {@code nexus_svc}, as in {@code Rdr229P31SingleRoleSupersededByCheckTest},
     * so the owner-read policies of vectors-065 and vectors-070 are skipped, the FORCE row-secured tables show the migrating role no row, and the
     * installer is the one an engine with no separate admin role builds.
     */
    Rdr229RenameEngine(boolean libraries, boolean oneRole) throws Exception {
        this.pg = PgContainerHelper.startDataMove();
        this.oneRole = oneRole;
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            if (libraries) {
                PgContainerHelper.createDataMoveExtensions(su);
            }
            if (oneRole) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, PgContainerHelper.SVC_USERNAME, PgContainerHelper.SVC_PASSWORD);
            } else {
                DmlUtilsTestFixtures.createAdmin(su);
            }
            if (libraries) {
                DmlUtilsTestFixtures.bootstrapDmlUtils(su);
            }
        }
        this.admin = oneRole
            ? new AdminConnection(pg.getJdbcUrl(), PgContainerHelper.SVC_USERNAME, PgContainerHelper.SVC_PASSWORD)
            : new AdminConnection(pg.getJdbcUrl(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
    }

    private final boolean oneRole;

    /** A one-role engine with no worker libraries ({@link #Rdr229RenameEngine(boolean, boolean)}). */
    static Rdr229RenameEngine oneRoleWithoutLibraries() throws Exception {
        return new Rdr229RenameEngine(false, true);
    }

    /** An engine with no worker libraries ({@link #Rdr229RenameEngine(boolean)}); {@code Rdr229RenameEngine.withoutLibraries()}. */
    static Rdr229RenameEngine withoutLibraries() throws Exception {
        return new Rdr229RenameEngine(false);
    }

    // ---- boot and restart -----------------------------------------------------------------------------------------------

    /**
     * Turns the walk's complete-on-empty step (RDR-229 P4.0 option C, {@code vectors-087}) on or off for this database, before the first {@link #boot}.
     * The test containers start with the step OFF ({@code PgContainerRecipe.baseCommand}: {@code nexus.complete_move_on_empty=off}), because the
     * engine suites build a store with rows by walking the changelog on an empty database and then seeding it, and a registration that completes
     * on empty tables would leave nothing open for them to run; so an engine behaves here as it does on an upgraded store, whose tables hold rows, until
     * a test calls {@code completeOnEmpty(true)} and gets what a fresh install gets.
     */
    Rdr229RenameEngine completeOnEmpty(boolean on) {
        if (boots > 0) {
            throw new IllegalStateException("completeOnEmpty is read by the walk: set it before the first boot");
        }
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            PgContainerHelper.setCompleteOnEmpty(c, on);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
        return this;
    }

    /** Whether {@link #boot} starts the data-move worker (default true); false leaves every move open until a test calls {@link #startWorker}. */
    Rdr229RenameEngine workerAtBoot(boolean start) {
        workerAtBoot = start;
        return this;
    }

    /**
     * Serves behind the boot floor, as {@code Main} wires it (RDR-229 P4.0 stage A, nexus-p2m1x.34): the floor reads the check through a reference set only
     * after the listener is up, so the first requests meet the closed floor, and the data moves are reported in {@code boot_work}. Call before {@link #boot}.
     */
    Rdr229RenameEngine bootFloor(boolean on) {
        bootFloor = on;
        return this;
    }

    /** Binds the tuple space (a boot-loaded template registry, as {@code Main} builds it) so the service has a {@code TupleRepository}; off (the default) leaves it null. */
    Rdr229RenameEngine tupleSpace(boolean on) {
        tupleSpace = on;
        return this;
    }

    /** Serves {@code /v1/vectors} through a vector repository (fake embedder, the latched gate 3) instead of answering 503. Call before {@link #boot}. */
    Rdr229RenameEngine vectorServing(boolean on) {
        vectorServing = on;
        return this;
    }

    /** Runs the data-move worker, the id-unique-index pass and the name-key drop pass on production schedules (the leaf pass always does). Call before {@link #boot}. */
    Rdr229RenameEngine productionSchedules(boolean on) {
        productionSchedules = on;
        return this;
    }

    /** How many times the engine has booted (a restart is a second boot). */
    int boots() {
        return boots;
    }

    /** The gate 3 source the next boot hands the check instead of the simulation ({@link #simulatedGate3}); null (the default) keeps the simulation. */
    private volatile CompletionCheck.Gate3Source gate3SourceOverride;

    /**
     * RDR-229 P4.0 stage B: the next boot reads gate 3's PCI clause from {@code source}, a REAL one (a {@code PciReconciler#gate3Source()} the test builds),
     * not the harness's simulation. Call before {@link #boot} or {@link #restart}; {@code null} goes back to the simulation.
     */
    Rdr229RenameEngine gate3Source(CompletionCheck.Gate3Source source) {
        this.gate3SourceOverride = source;
        return this;
    }

    /** Opens or closes the simulated P3.4 input of gate 3, for the next boot and for the running check (read on its next sample). */
    Rdr229RenameEngine gate3(boolean open) {
        gate3Open.set(open);
        return this;
    }

    /** One boot: walk the schema, start the engine, the worker and the completion check. */
    void boot() throws Exception {
        boots++;
        installer = new DmlUtilsInstaller(!oneRole);
        try (HikariDataSource migration = pool(2, "rename-engine-migration")) {
            SchemaMigrator.migrate(migration, installer);
        }
        if (boots == 1) {
            su(ctx -> {
                PgContainerHelper.seedServiceToken(ctx, ROOT, TenantConstants.DEFAULT_TENANT, TokenStore.ROOT_TOKEN_LABEL,
                    TokenStore.SCOPE_ROOT, null, null);
                return null;
            });
        }
        ds = pool(12, "rename-engine-service");
        scope = new TenantScope(ds);
        bootWork = new BootWorkRegistry(Clock.systemUTC());
        // as Main wires it: the latch row is written by the check's own writer (RenameLatchLock exclusive, in its own transaction)
        check = new CompletionBootWork(bootWork, admin, CompletionCheck.ReadSet.boot(),
            gate3SourceOverride != null ? gate3SourceOverride : this::simulatedGate3, java.util.List.of(IdUniqueIndexPass::allValid),
            CompletionCheck.Gate3LatchWriter.IMMEDIATE, dev.nexus.service.datamove.Gate3Latch.readAtBoot(admin), Duration.ZERO,
            this::p35bList);   // ZERO: the coverage is read every sample, so a test can dip the live gate 3 after the latch
        // the one-row regime is exercised here, and this base has no id readers (IdReaders.PRESENT is false until P3.5c): the test-only seam says they are present
        dev.nexus.service.datamove.CompletionBootWorkTestSupport.idReadersPresent(check, () -> true);
        readiness = check.renameReadiness();
        var latched = check;
        var vectorRepo = vectorServing
            ? new dev.nexus.service.vectors.PgVectorRepository(scope, new PgVectorRepositoryContractTest.FakeEmbedder(384),
                new PgVectorRepositoryContractTest.FakeEmbedder(384), latched::gate3Latched)
            : null;
        var tupleTemplates = tupleSpace ? dev.nexus.service.tuples.TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L) : null;
        service = new NexusService(0, ROOT, ds, null, vectorRepo, null, null, tupleTemplates, null, System::getenv,
            () -> dev.nexus.service.db.PgSession.startupPciSettings().enabled(), null, null, latched::gate3Latched, readiness);
        service.bootWork(bootWork);
        var checkRef = new java.util.concurrent.atomic.AtomicReference<CompletionBootWork>();
        if (bootFloor) {
            service.bootFloor(dev.nexus.service.datamove.BootFloor.over(checkRef::get));
        }
        service.start();
        if (workerAtBoot) {
            startWorker();
        }
        check.start();
        checkRef.set(check);
        // P3.3b's pass, as Main starts it: it registers the two swap moves once gate 1 holds, and the worker completes them and their validations; gate 2 of
        // the boot read set (P3.3c) waits for them. Gate 3 itself stays simulated at its input.
        var watchedCheck = check;
        leafPass = new dev.nexus.service.vectors.LeafIndexPass(admin, bootWork, watchedCheck::gate1HoldsOrLatched, ENGINE_VERSION);   // as Main wires it
        leafPass.start();
        startRegistrar();
        startIdUniquePass();
    }

    private dev.nexus.service.datamove.IdUniqueIndexPass idPass;
    private java.util.concurrent.ScheduledExecutorService idPassTicker;

    /**
     * The production {@link dev.nexus.service.datamove.IdUniqueIndexPass} (gate 3 requires its indexes and the vectors-084 changesets,
     * {@code IdUniqueIndexPass#allValid}), gated on gate 2 of the check's latest read as {@code Main.startIdUniqueIndexPass} gates it. Production
     * ticks it every 60 s after 30 s; here {@code runOnce()} is called every 200 ms, so the chain is the same and a test does not wait minutes.
     */
    private void startIdUniquePass() {
        CompletionBootWork watched = check;
        idPass = new dev.nexus.service.datamove.IdUniqueIndexPass(admin, bootWork, watched::gate2HoldsOrLatched);   // as Main wires it
        if (productionSchedules) {
            idPass.onBuilt(watched::onIdIndexPassBuilt);   // as Main wires it
            idPass.start();   // the schedule Main gives it
            return;
        }
        idPassTicker = java.util.concurrent.Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "rename-engine-id-unique-pass");
            t.setDaemon(true);
            return t;
        });
        var pass = idPass;
        idPassTicker.scheduleWithFixedDelay(() -> {
            try {
                pass.runOnce();
            } catch (RuntimeException e) {
                // the pass logs its own failures; a tick that throws is tried again
            }
        }, 200, 200, java.util.concurrent.TimeUnit.MILLISECONDS);
    }

    /**
     * Stops the id-unique-index pass for the rest of this boot and waits for a tick in flight to end, so no {@code CREATE INDEX CONCURRENTLY} of
     * the pass is running when this returns and none starts later. A test that runs DDL by hand on a table the pass indexes (the drop move's
     * {@code ALTER TABLE ... DROP CONSTRAINT}, which production runs only after the pass's indexes are all VALID) calls this first: the ALTER
     * takes its snapshot, then waits for ACCESS EXCLUSIVE behind the build's SHARE UPDATE EXCLUSIVE, and the build then waits for that snapshot
     * (ShareLock on the ALTER's virtual transaction), a deadlock PostgreSQL ends by killing one of them (develop Service CI run 46287843834).
     * {@link #restart} starts the pass again.
     */
    void stopIdUniquePass() throws InterruptedException {
        if (idPassTicker != null) {
            idPassTicker.shutdown();
            if (!idPassTicker.awaitTermination(2, java.util.concurrent.TimeUnit.MINUTES)) {
                throw new AssertionError("the id-unique-index pass's tick did not end within 2 minutes");
            }
            idPassTicker = null;
        }
        if (idPass != null) {
            idPass.close();
            idPass = null;
        }
    }

    private dev.nexus.service.vectors.LeafIndexPass leafPass;

    /** The in-process gate-3 signal the engine's readers read, now. */
    boolean gate3Holds() {
        return check.gate3Latched();
    }

    /** Whether {@code boot_work} lists the restart entry (the P3.5b changesets wait for one restart) in this boot. */
    boolean restartEntryPresent() {
        return bootWork.snapshot().stream().anyMatch(e -> CompletionBootWork.RESTART_ENTRY_ID.equals(e.id()));
    }

    /** How many rows {@code nexus.data_moves} holds under {@code label}. */
    int moveRows(String label) {
        return su(ctx -> ctx.fetchCount(DSL.table(DSL.name("nexus", "data_moves")),
            DSL.field(DSL.name("label"), String.class).eq(label)));
    }

    /** The P3.5b changeset ids the engine waits for: the real list ({@code db/rdr229/p35b-continue-changesets.txt}). */
    static java.util.Set<String> p35bIds() {
        return P35bChangesets.fromResource();
    }

    /** The list the next boot hands the completion check instead of {@link #p35bIds()}; null (the default) keeps that. */
    private volatile java.util.Set<String> p35bOverride;

    /** Replaces the P3.5b changeset list for this engine (call before {@link #boot}); {@code Set.of()} is a build that ships an empty list. */
    Rdr229RenameEngine p35b(java.util.Set<String> ids) {
        this.p35bOverride = ids;
        return this;
    }

    private java.util.Set<String> p35bList() {
        return p35bOverride != null ? p35bOverride : p35bIds();
    }

    /** The production registration pass ({@link NameKeyDropPass}), run every 100 ms; it stops with the engine. */
    private void startRegistrar() {
        CompletionBootWork watched = check;
        registrar = new NameKeyDropPass(admin, watched::latest, ENGINE_VERSION);
        if (productionSchedules) {
            registrar.start();
        } else {
            registrar.start(Duration.ofMillis(100), Duration.ofMillis(100));
        }
    }

    /** Stops the engine, the worker and the check, and boots again on the same database (the engine's restart). */
    void restart() throws Exception {
        stopEngine();
        boot();
    }

    /** Stops the id-unique-index pass (waiting for a tick in flight), then the engine, the worker and the check, and leaves the database (and its container) up: the window a post-drop fixture shapes the store in. {@link #boot} starts it again. */
    void stop() throws InterruptedException {
        stopIdUniquePass();   // waits for a tick in flight: no CREATE INDEX CONCURRENTLY is running when DDL follows (the deadlock stopIdUniquePass documents)
        stopEngine();
    }

    /** Starts the data-move worker (it is started by {@link #boot} already; this is for a test that stopped it). */
    void startWorker() {
        if (worker != null) {
            worker.close();
        }
        worker = DataMoveWorker.create(admin, installer,
            productionSchedules ? DataMoveWorker.Settings.of(null) : new DataMoveWorker.Settings(Duration.ofMillis(100), Duration.ofMillis(100), 0),
            BackendReaper.newApplicationName("rdr229-rename-engine-" + boots), true);
        worker.onMoveCompleted(check::onMoveCompleted);
        check.workerCause(worker::libraryCause);   // as Main wires it
        if (productionSchedules) {
            var watched = check;
            worker.hurryWhile(() -> !watched.bootFloor().held());   // as Main wires it
        }
        worker.start();
        if (bootFloor) {
            if (moveBootWork != null) {
                moveBootWork.close();
            }
            moveBootWork = new dev.nexus.service.datamove.MoveBootWork(bootWork, worker, admin);
            moveBootWork.start();
        }
    }

    /** Stops the data-move worker, so a move that is open stays open: a test stands in the window before it completes. */
    void stopWorker() throws InterruptedException {
        if (worker == null) {
            return;
        }
        worker.close();
        worker.awaitStopped(Duration.ofSeconds(30));
        worker = null;
        if (moveBootWork != null) {
            moveBootWork.close();
            moveBootWork = null;
        }
    }

    private void stopEngine() {
        if (idPassTicker != null) {
            idPassTicker.shutdownNow();
            idPassTicker = null;
        }
        if (idPass != null) {
            idPass.close();
            idPass = null;
        }
        if (leafPass != null) {
            leafPass.close();
            leafPass = null;
        }
        if (registrar != null) {
            registrar.close();
            registrar = null;
        }
        if (moveBootWork != null) {
            moveBootWork.close();
            moveBootWork = null;
        }
        if (worker != null) {
            worker.close();
            worker = null;
        }
        if (check != null) {
            check.close();
            check = null;
        }
        if (service != null) {
            service.stop();
            service = null;
        }
        if (ds != null) {
            ds.close();
            ds = null;
        }
    }

    @Override
    public void close() {
        stopEngine();
        pg.stop();
    }

    private HikariDataSource pool(int size, String name) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(admin.user());
        cfg.setPassword(admin.password());
        cfg.setMaximumPoolSize(size);
        cfg.setPoolName(name + "-" + boots);
        cfg.setAutoCommit(true);
        return new HikariDataSource(cfg);
    }

    /** P3.4's answer, simulated at the input the check reads: every live registry row is planned and has a VALID id index. */
    private Optional<CompletionCheck.IdIndexCoverage> simulatedGate3(DSLContext ctx) {
        if (!gate3Open.get()) {
            return Optional.empty();
        }
        Set<String> live = new TreeSet<>();
        for (Long id : ctx.select(DSL.field(DSL.name("collection_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("superseded_by_id"), Long.class).isNull())   // live, as the validated CHECK equates it with superseded_by = '': works before the drop and after
                .fetch(0, Long.class)) {
            if (id != null) {
                live.add(String.valueOf(id));
            }
        }
        return Optional.of(new CompletionCheck.IdIndexCoverage(live, live, Set.of()));
    }

    // ---- state the engine reports ---------------------------------------------------------------------------------------

    /** A rename guard over the engine's readiness and latched Gate3, as the services build one (read per call; it follows restarts only through a new call). */
    dev.nexus.service.db.RenameGuard guard() {
        return new dev.nexus.service.db.RenameGuard(readiness, new dev.nexus.service.db.CollectionOneRowRename(this::gate3Holds));
    }

    /** The engine's service-role connection pool, for a test that wraps it ({@code CommitThenThrowDataSource}) under its own repository. */
    javax.sql.DataSource dataSource() {
        return ds;
    }

    /** The completion check itself (its durable latch accessor is what the tests read at construction, before any sample). */
    CompletionBootWork completionCheck() {
        return check;
    }

    /** The completion check's latest result, read now. */
    CompletionCheck.Result completion() {
        return check.refresh();
    }

    /** What a rename waits for now (always present; kept as an Optional for the callers). */
    Optional<RenameReadiness.Missing> readiness() {
        check.refresh();
        return Optional.of(readiness.missing());
    }

    /** {@code GET /v1/status}'s {@code rdr229_completion} object (unauthenticated), or a missing node. */
    JsonNode statusCompletion() throws Exception {
        HttpResponse<String> r = http.send(TestHttp.request(url("/v1/status")).GET().build(), HttpResponse.BodyHandlers.ofString());
        return MAPPER.readTree(r.body()).path("rdr229_completion");
    }

    /** {@code GET /v1/status} (unauthenticated), parsed: {@code boot_work}, {@code boot_floor} and the rest. */
    JsonNode status() throws Exception {
        HttpResponse<String> r = http.send(TestHttp.request(url("/v1/status")).GET().build(), HttpResponse.BodyHandlers.ofString());
        return MAPPER.readTree(r.body());
    }

    /** The floor as the engine reads it now, from the check's latest sample. */
    dev.nexus.service.datamove.BootFloor.State floorState() {
        return check.bootFloor();
    }

    /** {@code GET /v1/status}'s {@code catalog_epoch_available}: whether the engine's role can read the cluster epoch a rename answers with. */
    boolean catalogEpochAvailable() throws Exception {
        HttpResponse<String> r = http.send(TestHttp.request(url("/v1/status")).GET().build(), HttpResponse.BodyHandlers.ofString());
        return MAPPER.readTree(r.body()).path("catalog_epoch_available").asBoolean(false);
    }

    /** The rename route's answer parsed: its body as a tree. */
    JsonNode body(Renamed r) throws Exception {
        return MAPPER.readTree(r.body());
    }

    // ---- polling --------------------------------------------------------------------------------------------------------

    /** Polls {@code condition} every 100 ms until it holds or {@code timeout} passes; true when it held. No bare sleep: every wait has this deadline. */
    static boolean await(Duration timeout, BooleanSupplier condition) throws InterruptedException {
        long deadline = System.nanoTime() + timeout.toNanos();
        while (true) {
            if (condition.getAsBoolean()) {
                return true;
            }
            if (System.nanoTime() >= deadline) {
                return false;
            }
            Thread.sleep(100);
        }
    }

    // ---- database --------------------------------------------------------------------------------------------------------

    /** Runs {@code work} as the superuser (bypasses RLS), autocommit, on a connection of its own. */
    <T> T su(Function<DSLContext, T> work) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    /** The engine's own tenant scope (RLS-bound), for repositories a test builds beside the service. */
    TenantScope scope() {
        return scope;
    }

    /** The changeset ids recorded as applied in {@code databasechangelog}. */
    Set<String> appliedChangesets() {
        return su(ctx -> new TreeSet<>(ctx.select(DSL.field(DSL.name("id"), String.class))
            .from(DSL.table(DSL.name("public", "databasechangelog"))).fetch(0, String.class)));
    }

    /** Whether {@code label} has a row in {@code nexus.data_moves} with {@code completed_at} set. */
    boolean moveCompleted(String label) {
        return su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("nexus", "data_moves")))
            .where(DSL.field(DSL.name("label"), String.class).eq(label))
            .and(DSL.field(DSL.name("completed_at"), java.time.OffsetDateTime.class).isNotNull())));
    }

    // ---- tenants and the rename route -----------------------------------------------------------------------------------

    /** A tenant with a token and its partition leaves (its first request is made here, so a test starts clean). */
    String newTenant(String tenant) throws Exception {
        String token = "tok-" + tenant + "-" + (minted++) + "-0123456789abcdefghijklmnopqrstuv";
        su(ctx -> {
            PgContainerHelper.seedServiceToken(ctx, token, tenant, "label-" + tenant);
            PgContainerHelper.ensureTenantPartitions(ctx, tenant);
            return null;
        });
        HttpResponse<String> who = call("GET", "/v1/_whoami", token, null);
        if (who.statusCode() != 200) {
            throw new IllegalStateException("whoami for " + tenant + " answered " + who.statusCode() + ": " + who.body());
        }
        // the tenant's ghost sweep (RDR-204) runs at its first catalog request and deletes a registry row that holds nothing: a test that seeds bare rows
        // afterwards (an empty tombstone is the point of some) must not meet it, so the sweep runs here, on an empty tenant
        HttpResponse<String> warm = bootFloor ? who : call("GET", "/v1/catalog/collections/list", token, null);   // behind the floor the route is refused: whoami ran the sweep
        if (warm.statusCode() != 200) {
            throw new IllegalStateException("the first catalog request for " + tenant + " answered " + warm.statusCode() + ": " + warm.body());
        }
        return token;
    }

    String url(String path) {
        return "http://127.0.0.1:" + service.getPort() + path;
    }

    HttpResponse<String> call(String method, String path, String token, String jsonBody) throws Exception {
        var body = jsonBody == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(jsonBody);
        var b = TestHttp.request(url(path)).method(method, body);
        if (jsonBody != null) {
            b.header("Content-Type", "application/json");
        }
        if (token != null) {
            b.header("Authorization", "Bearer " + token);
        }
        return http.send(b.build(), HttpResponse.BodyHandlers.ofString());
    }

    /** What the rename route answered. {@code reason} and {@code missing} are the refusal contract ({@code rename_refused}, {@code name_key_drop_move}|{@code restart}). */
    record Renamed(int status, String body, String reason, String missing) {
        boolean refused() {
            return status == 409 && "rename_refused".equals(reason);
        }

        @Override
        public String toString() {
            return status + " " + body;
        }
    }

    /** {@code POST /v1/catalog/collections/rename}. {@code extra} adds request fields ({@code content_type}, {@code embedding_model}). */
    Renamed rename(String token, String oldName, String newName, Map<String, String> extra) throws Exception {
        var req = MAPPER.createObjectNode().put("old_name", oldName).put("new_name", newName);
        extra.forEach(req::put);
        return post(token, req);
    }

    /** The same route, naming the source by {@code collection_id} (the route boundary resolves it to its label, RDR-229 P3.5a). */
    Renamed renameById(String token, long collectionId, String newName, Map<String, String> extra) throws Exception {
        var req = MAPPER.createObjectNode().put("collection_id", collectionId).put("new_name", newName);
        extra.forEach(req::put);
        return post(token, req);
    }

    /** The engine under test, for a test that sets the route boundary's seams ({@code collectionSelectorFilter().testHooks}). */
    NexusService service() {
        return service;
    }

    private Renamed post(String token, com.fasterxml.jackson.databind.node.ObjectNode req) throws Exception {
        HttpResponse<String> r = call("POST", "/v1/catalog/collections/rename", token, MAPPER.writeValueAsString(req));
        String reason = null;
        String missing = null;
        try {
            JsonNode n = MAPPER.readTree(r.body());
            reason = n.hasNonNull("reason") ? n.get("reason").asText() : null;
            missing = n.hasNonNull("missing") ? n.get("missing").asText() : null;
        } catch (com.fasterxml.jackson.core.JsonProcessingException notJson) {
            // a body that is not JSON carries no contract fields
        }
        return new Renamed(r.statusCode(), r.body(), reason, missing);
    }

    Renamed rename(String token, String oldName, String newName) throws Exception {
        return rename(token, oldName, newName, Map.of());
    }
}
