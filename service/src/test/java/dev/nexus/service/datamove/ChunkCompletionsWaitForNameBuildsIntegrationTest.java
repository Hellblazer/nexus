// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.jooq.binding.Vector;
import dev.nexus.service.vectors.PciBuilderSession;
import dev.nexus.service.vectors.PciCatalog;
import dev.nexus.service.vectors.PciIndexSweep;
import dev.nexus.service.vectors.PciReconciler;
import dev.nexus.service.vectors.PciReconcilerPasses;
import java.sql.Connection;
import java.sql.DriverManager;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.slf4j.LoggerFactory;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-hnpy4 (the Step 3h leg B "built twice"): the chunks stamp and the chunks swap complete while a REAL name-family build of the REAL
 * reconciler is in flight, and no completion ends it. Before this change both completions ended every builder session (the stamp in
 * {@code validateBeforeClaim}, the swap on its first attempt and after a strike), the build died with 57P01, and the next pass, with gate 2
 * still shut, built the same collection's index again. Here each completion waits for the build (a {@link BuildWait} deferral: no failure, no
 * strike), completes once it has finished, and the next pass finds the index VALID and builds nothing for that collection under either name.
 *
 * <p>The build is held in flight by a session holding ROW EXCLUSIVE on the leaf (a {@code DELETE} that matches nothing), so the
 * {@code CREATE INDEX CONCURRENTLY} parks in "waiting for writers before build", where {@code PciBuilders.building} sees it.
 */
class ChunkCompletionsWaitForNameBuildsIntegrationTest extends Rdr229SwapMovesFixtures {

    private static final String MODEL = "voyage-code-3";
    private static final String HELD_PHASE = "waiting for writers before build";
    private static final String STAMP_CHUNKS = StampLabels.labelFor("chunks");
    private static final PciSettings PCI = new PciSettings(true, 100, 600, 16);

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private final List<AutoCloseable> closers = new ArrayList<>();

    @AfterEach
    void closeAll() throws Exception {
        for (int i = closers.size() - 1; i >= 0; i--) {
            closers.get(i).close();
        }
        closers.clear();
    }

    // ── fixtures ────────────────────────────────────────────────────────────────────────────────────────────

    /** A tenant with leaves (minted by its service token), tracked for the fixture's cleanup. */
    private String tenant(String tag) {
        String tenant = "p33c-" + tag + "-pci";
        tenantsUsed.add(tenant);
        PgContainerHelper.seedServiceToken(ctx(), "tok-" + tenant + "-0123456789abcdef000000", tenant, "hnpy4");
        return tenant;
    }

    /** {@code collection} registered for {@code tenant} with {@code rows} stamped rows on its voyage-code-3 leaf. */
    private void collection(String tenant, String collection, int rows) {
        PgContainerHelper.insertCollection(ctx(), tenant, collection, MODEL);
        Long cid = CollectionIds.require(ctx(), tenant, collection);
        var step = ctx().insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT,
            CHUNKS.EMBEDDING_1024, CHUNKS.METADATA, CHUNKS.COLLECTION_ID);
        for (int i = 0; i < rows; i++) {
            float[] v = new float[1024];
            v[i % 1024] = 1f;
            v[(i * 7 + 1) % 1024] += 0.5f;
            step = step.values(tenant, collection, Chash.ofText(tenant + "/" + collection + "/" + i).toBytes(), MODEL, "row " + i, Vector.of(v),
                JSONB.jsonb("{}"), cid);
        }
        step.execute();
    }

    private static String leafName(String tenant) {
        return InFlightIndexBuild.leafName(tenant);
    }

    private Connection admin(String applicationName) throws Exception {
        var props = new Properties();
        props.setProperty("user", ADMIN);
        props.setProperty("password", ADMIN_PASSWORD);
        props.setProperty("ApplicationName", applicationName);
        Connection c = DriverManager.getConnection(pg.getJdbcUrl(), props);
        closers.add(c);
        return c;
    }

    /** The reconciler the engine runs, over this database, as the leaves' owner. */
    private PciReconciler reconciler() {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN);
        cfg.setPassword(ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(2);
        cfg.setAutoCommit(true);
        HikariDataSource ds = new HikariDataSource(cfg);
        closers.add(ds);
        return new PciReconciler(new PciCatalog(ds), new PciBuilderSession(pg.getJdbcUrl(), ADMIN, ADMIN_PASSWORD, "hnpy4", PCI),
            PciIndexSweep.create(ds, PCI), PCI);
    }

    /** The stamp move of chunks, back in the (emptied) registry as the walk wrote it. */
    private void registerStampOfChunks() {
        Map<String, Object> walk = stampRows.get("chunks");
        Map<String, Object> row = new LinkedHashMap<>();
        for (String column : List.of("label", "template", "driving_schema", "driving_table", "chunk_size", "sleep_ms", "statement_timeout_ms",
                "verify_statement_timeout_ms", "verification", "on_complete", "changeset_id")) {
            row.put(column, walk.get(column));
        }
        List<Field<?>> columns = new ArrayList<>();
        List<Object> values = new ArrayList<>();
        row.forEach((k, v) -> {
            columns.add(DSL.field(DSL.name(k)));
            values.add(v);
        });
        ctx().deleteFrom(table("nexus", "data_moves")).where(LABEL.eq(STAMP_CHUNKS)).execute();
        ctx().insertInto(table("nexus", "data_moves")).columns(columns).values(values).execute();
    }

    /** The builder session's CREATE INDEX CONCURRENTLY on {@code leaf}, parked behind the blocker: its pid, or null while it is not there. */
    private Integer heldBuildOn(String leaf) {
        return buildOn(leaf, HELD_PHASE);
    }

    /** The builder session's CREATE INDEX CONCURRENTLY on {@code leaf} in {@code phase}: its pid, or null while it is not there. */
    private Integer buildOn(String leaf, String phase) {
        var p = DSL.table(DSL.name("pg_catalog", "pg_stat_progress_create_index")).as("p");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
        return ctx().select(DSL.field(DSL.name("p", "pid"), Integer.class)).from(p)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("p", "relid"))))
            .join(a).on(DSL.field(DSL.name("a", "pid")).eq(DSL.field(DSL.name("p", "pid"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(leaf))
            .and(DSL.field(DSL.name("p", "phase"), String.class).eq(phase))
            .and(DSL.field(DSL.name("a", "application_name"), String.class).startsWith(PciBuilderSession.APPLICATION_NAME_PREFIX))
            .fetchOptional(0, Integer.class).orElse(null);
    }

    private boolean backendAlive(int pid) {
        return ctx().fetchExists(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")), DSL.field(DSL.name("pid"), Integer.class).eq(pid));
    }

    private boolean indexValid(String index) {
        return ctx().fetchExists(DSL.table(DSL.name("pg_catalog", "pg_index")).join(DSL.table(DSL.name("pg_catalog", "pg_class")))
                .on(DSL.field(DSL.name("pg_class", "oid")).eq(DSL.field(DSL.name("pg_index", "indexrelid")))),
            DSL.field(DSL.name("pg_class", "relname"), String.class).eq(index).and(DSL.field(DSL.name("pg_index", "indisvalid"), Boolean.class).isTrue()));
    }

    /** Every formatted log line while {@code body} runs. */
    private static final class Logs implements AutoCloseable {
        private final Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        private final ListAppender<ILoggingEvent> appender = new ListAppender<>();

        Logs() {
            appender.start();
            root.addAppender(appender);
        }

        List<String> lines() {
            synchronized (appender.list) {
                return appender.list.stream().map(ILoggingEvent::getFormattedMessage).toList();
            }
        }

        long count(String event, String collection) {
            return lines().stream().filter(l -> l.contains("event=" + event + " ") && (collection == null || l.contains("collection=" + collection))).count();
        }

        @Override
        public void close() {
            root.detachAppender(appender);
            appender.stop();
        }
    }

    private DataMoveWorker workerOnClock() {
        return workerOnClock(new VerifyingFinisher());
    }

    private DataMoveWorker workerOnClock(VerifyingFinisher finisher) {
        return worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)), finisher, true, clock);
    }

    /** Polls until {@code probe} answers, or 120 s. */
    private static Integer await(java.util.function.Supplier<Integer> probe, CompletableFuture<?> pass) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(120);
        Integer found = null;
        while (found == null && !pass.isDone() && System.nanoTime() < deadline) {
            found = probe.get();
            Thread.sleep(50);
        }
        return found;
    }

    private void cycle(DataMoveWorker w) {
        clock.advance(Duration.ofMinutes(2));
        w.runCycle();
    }

    private String reason(DataMoveWorker w, String label) {
        return w.states().state(label).map(MoveStates.State::reason).orElse("");
    }

    // ── the scenario ────────────────────────────────────────────────────────────────────────────────────────

    @Test
    @Timeout(value = 600, unit = TimeUnit.SECONDS)
    void theStampAndTheSwapWaitForANameBuildInFlight_endNothing_andTheNextPassBuildsThatCollectionNoMore() throws Exception {
        seed("nbw");
        String tenant = tenant("nbw");
        String collection = "code__hnpy4-nbw__voyage-code-3__v1";
        collection(tenant, collection, 300);
        registerSwaps();
        registerStampOfChunks();
        String leaf = leafName(tenant);
        String index = PciCatalog.indexName(MODEL, tenant, collection);

        try (Logs logs = new Logs()) {
            // the reconciler's own pass, its one build held in flight behind a writer on the leaf
            Connection blocker = admin("hnpy4-blocker");
            blocker.setAutoCommit(false);
            DSL.using(blocker, SQLDialect.POSTGRES).deleteFrom(DSL.table(DSL.name("nexus", leaf))).where(DSL.falseCondition()).execute();
            PciReconciler reconciler = reconciler();
            CompletableFuture<PciReconcilerPasses.Pass> pass = CompletableFuture.supplyAsync(() -> PciReconcilerPasses.runOnce(reconciler));
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(120);
            Integer builder = null;
            while (builder == null && !pass.isDone() && System.nanoTime() < deadline) {
                builder = heldBuildOn(leaf);
                Thread.sleep(50);
            }
            assertThat(builder).as("non-vacuity: the pass's name build is in flight on %s (pass done: %s)", leaf, pass.isDone()).isNotNull();
            assertThat(logs.count("pci_build_start", collection)).as("non-vacuity: the build is the reconciler's, by name").isEqualTo(1);

            var w = workerOnClock();
            for (int i = 0; i < 6 && !(reason(w, STAMP_CHUNKS).startsWith(BuildWait.REASON_PREFIX)
                    && reason(w, CHUNKS_SWAP).startsWith(BuildWait.REASON_PREFIX)); i++) {
                cycle(w);
            }

            assertThat(reason(w, STAMP_CHUNKS)).as("the stamp waits for the build").startsWith(BuildWait.REASON_PREFIX);
            assertThat(reason(w, CHUNKS_SWAP)).as("the swap waits for the build").startsWith(BuildWait.REASON_PREFIX);
            assertThat(completedAt(STAMP_CHUNKS)).isNull();
            assertThat(completedAt(CHUNKS_SWAP)).isNull();
            assertThat(logs.count("pci_builders_terminated", null)).as("no completion ended a builder").isZero();
            assertThat(backendAlive(builder)).as("the builder's backend is alive").isTrue();
            assertThat(pass.isDone()).as("the build is still in flight").isFalse();

            blocker.rollback();   // the writer lets go: the build finishes
            PciReconcilerPasses.Pass first = pass.get(120, TimeUnit.SECONDS);
            assertThat(first.builds()).as("the build completed: no 57P01").isEqualTo(1);
            assertThat(first.failedBuilds()).isZero();
            assertThat(indexValid(index)).as("%s is VALID", index).isTrue();

            for (int i = 0; i < 8 && (completedAt(STAMP_CHUNKS) == null || completedAt(CHUNKS_SWAP) == null); i++) {
                cycle(w);
            }
            assertThat(completedAt(STAMP_CHUNKS)).as("the stamp completed once the build was done: %s", reason(w, STAMP_CHUNKS)).isNotNull();
            assertThat(completedAt(CHUNKS_SWAP)).as("the swap completed once the build was done: %s", reason(w, CHUNKS_SWAP)).isNotNull();

            PciReconcilerPasses.Pass next = PciReconcilerPasses.runOnce(reconciler());
            assertThat(next.failedBuilds()).isZero();
            assertThat(logs.count("pci_build_start", collection)).as("the next pass builds %s no more, under either name", collection).isEqualTo(1);
            assertThat(logs.lines().stream().filter(l -> l.contains("57P01")).toList()).as("no backend was ended").isEmpty();
        }
    }

    /**
     * The starvation check: a pass with two name builds on one leaf. While the stamp waits for the first, the reconciler starts no second one
     * ({@code holdNameBuildsWhen}, wired as the engine wires it), so the stamp completes once the first build ends, not after the whole serial pass;
     * the next pass builds the skipped collection, once.
     */
    @Test
    @Timeout(value = 600, unit = TimeUnit.SECONDS)
    void aSerialNamePass_startsNoNewBuildWhileTheStampWaits_andTheSkippedCollectionIsBuiltOnceByTheNextPass() throws Exception {
        seed("nbs");
        String tenant = tenant("nbs");
        String first = "code__hnpy4-nbs-a__voyage-code-3__v1";
        String second = "code__hnpy4-nbs-b__voyage-code-3__v1";
        collection(tenant, first, 300);
        collection(tenant, second, 300);
        registerStampOfChunks();
        String leaf = leafName(tenant);

        try (Logs logs = new Logs()) {
            Connection blocker = admin("hnpy4-blocker-s");
            blocker.setAutoCommit(false);
            DSL.using(blocker, SQLDialect.POSTGRES).deleteFrom(DSL.table(DSL.name("nexus", leaf))).where(DSL.falseCondition()).execute();
            var w = workerOnClock();
            PciReconciler reconciler = reconciler();
            dev.nexus.service.Main.holdNameBuildsWhileCompletionsWait(reconciler, w);   // the engine's own wiring
            CompletableFuture<PciReconcilerPasses.Pass> pass = CompletableFuture.supplyAsync(() -> PciReconcilerPasses.runOnce(reconciler));
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(120);
            Integer builder = null;
            while (builder == null && !pass.isDone() && System.nanoTime() < deadline) {
                builder = heldBuildOn(leaf);
                Thread.sleep(50);
            }
            assertThat(builder).as("non-vacuity: the pass's first name build is in flight").isNotNull();
            String building = logs.count("pci_build_start", first) == 1 ? first : second;
            String skipped = building.equals(first) ? second : first;
            assertThat(logs.count("pci_build_start", null)).as("one build in flight, the other not started").isEqualTo(1);

            for (int i = 0; i < 4 && !reason(w, STAMP_CHUNKS).startsWith(BuildWait.REASON_PREFIX); i++) {
                cycle(w);
            }
            assertThat(reason(w, STAMP_CHUNKS)).as("the stamp waits for the build").startsWith(BuildWait.REASON_PREFIX);
            assertThat(w.completionWaitingOnBuilds()).as("and the worker says a completion waits").isTrue();

            blocker.rollback();
            PciReconcilerPasses.Pass done = pass.get(120, TimeUnit.SECONDS);
            assertThat(done.builds()).as("the pass finished the build in flight and started no other").isEqualTo(1);
            assertThat(logs.lines().stream().filter(l -> l.contains("event=pci_build_skipped reason=completion_waiting") && l.contains("collection=" + skipped)))
                .as("the second build was skipped while the stamp waited").hasSize(1);
            assertThat(logs.count("pci_build_start", skipped)).isZero();

            cycle(w);
            assertThat(completedAt(STAMP_CHUNKS)).as("the stamp completed after one build, not the pass: %s", reason(w, STAMP_CHUNKS)).isNotNull();
            assertThat(w.completionWaitingOnBuilds()).as("nothing waits now").isFalse();

            PciReconciler next = reconciler();
            dev.nexus.service.Main.holdNameBuildsWhileCompletionsWait(next, w);
            assertThat(PciReconcilerPasses.runOnce(next).builds()).as("the next pass builds the skipped collection").isEqualTo(1);
            assertThat(logs.count("pci_build_start", building)).as("%s was built once", building).isEqualTo(1);
            assertThat(logs.count("pci_build_start", skipped)).as("%s was built once", skipped).isEqualTo(1);
            assertThat(logs.count("pci_builders_terminated", null)).isZero();
        }
    }

    /**
     * The window after the stamp's first read: a name build that starts while the completion transaction runs its re-check (which can take
     * seconds) is read again after the re-check, before the VALIDATE on chunks asks for its lock, and the stamp defers for it (path after_recheck)
     * with no lock wait. Before the read, the VALIDATE queued behind the build's SHARE UPDATE EXCLUSIVE, and once the build waited for the
     * completion's snapshot one of them was the deadlock victim.
     */
    @Test
    @Timeout(value = 600, unit = TimeUnit.SECONDS)
    void aNameBuildThatStartsDuringTheStampsRecheck_isSeenBeforeTheValidateLocks_andTheStampDefersForIt() throws Exception {
        seed("nbr");
        String tenant = tenant("nbr");
        String collection = "code__hnpy4-nbr__voyage-code-3__v1";
        collection(tenant, collection, 300);
        registerStampOfChunks();
        String leaf = leafName(tenant);

        try (Logs logs = new Logs()) {
            Connection blocker = admin("hnpy4-blocker-r");
            blocker.setAutoCommit(false);
            PciReconciler reconciler = reconciler();
            var pass = new java.util.concurrent.atomic.AtomicReference<CompletableFuture<PciReconcilerPasses.Pass>>();
            var builder = new java.util.concurrent.atomic.AtomicReference<Integer>();
            var finisher = new VerifyingFinisher();
            finisher.afterRecheckHook = tx -> {
                if (pass.get() != null) {
                    return;
                }
                try {   // the build starts only now: the read before the transaction found none
                    DSL.using(blocker, SQLDialect.POSTGRES).deleteFrom(DSL.table(DSL.name("nexus", leaf))).where(DSL.falseCondition()).execute();
                    pass.set(CompletableFuture.supplyAsync(() -> PciReconcilerPasses.runOnce(reconciler)));
                    builder.set(await(() -> heldBuildOn(leaf), pass.get()));
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            };
            var w = workerOnClock(finisher);
            cycle(w);

            assertThat(builder.get()).as("non-vacuity: the build started inside the stamp's transaction, after its re-check").isNotNull();
            assertThat(reason(w, STAMP_CHUNKS)).as("the stamp saw it before asking for its lock")
                .startsWith(BuildWait.REASON_PREFIX).contains("seen after the completion's re-check");
            assertThat(logs.lines().stream().filter(l -> l.contains("55P03")).toList()).as("no lock wait timed out").isEmpty();
            assertThat(completedAt(STAMP_CHUNKS)).isNull();
            assertThat(backendAlive(builder.get())).isTrue();

            blocker.rollback();
            PciReconcilerPasses.Pass done = pass.get().get(120, TimeUnit.SECONDS);
            assertThat(done.builds()).as("the build completed: no 57P01, no deadlock").isEqualTo(1);
            assertThat(done.failedBuilds()).isZero();
            cycle(w);
            assertThat(completedAt(STAMP_CHUNKS)).as("the stamp completed once the build was done: %s", reason(w, STAMP_CHUNKS)).isNotNull();
            assertThat(logs.count("pci_builders_terminated", null)).isZero();
        }
    }

    /**
     * The adoption's fallback after its lock timed out: a blocker that is building an index now (one that began after the finisher's read) is
     * not ended, and nothing is. The build is parked in "waiting for old snapshots" behind a REPEATABLE READ session that holds no lock on
     * chunks, so the builder is the only blocker: before the progress read, endBlockingBuilders ended it.
     */
    @Test
    @Timeout(value = 600, unit = TimeUnit.SECONDS)
    void theAdoptionsFallback_endsNoBuilderThatIsBuilding() throws Exception {
        seed("nbb");
        String tenant = tenant("nbb");
        String collection = "code__hnpy4-nbb__voyage-code-3__v1";
        collection(tenant, collection, 300);
        String leaf = leafName(tenant);

        try (Logs logs = new Logs()) {
            Connection snapshot = admin("hnpy4-snapshot");
            snapshot.setAutoCommit(false);
            snapshot.setTransactionIsolation(Connection.TRANSACTION_REPEATABLE_READ);
            DSL.using(snapshot, SQLDialect.POSTGRES).selectOne().from(DSL.table(DSL.name("nexus", "data_moves"))).limit(1).fetch();
            PciReconciler reconciler = reconciler();
            CompletableFuture<PciReconcilerPasses.Pass> pass = CompletableFuture.supplyAsync(() -> PciReconcilerPasses.runOnce(reconciler));
            Integer builder = await(() -> buildOn(leaf, "waiting for old snapshots"), pass);
            assertThat(builder).as("non-vacuity: the name build is in flight, parked behind the snapshot (pass done: %s)", pass.isDone()).isNotNull();

            int ended = AdoptionBuilders.endBlockingBuilders(DSL.using(admin("hnpy4-adoption"), SQLDialect.POSTGRES));

            assertThat(ended).as("a building blocker is not ended").isZero();
            assertThat(logs.lines().stream().filter(l -> l.contains("event=rdr229_adoption_blocked_by_building")).toList())
                .as("and the log says why").hasSize(1);
            assertThat(backendAlive(builder)).isTrue();
            assertThat(pass.isDone()).isFalse();

            snapshot.rollback();
            PciReconcilerPasses.Pass done = pass.get(120, TimeUnit.SECONDS);
            assertThat(done.builds()).as("the build completed").isEqualTo(1);
            assertThat(done.failedBuilds()).isZero();
        }
    }
}
