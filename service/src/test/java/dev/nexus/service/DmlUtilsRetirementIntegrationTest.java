// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.LibraryUpgradeBootWork;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.DmlUtilsInstaller.State;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.Clock;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.TimeUnit;

/**
 * nexus-azcro, fix round on 3ca43b00cb: what the retire-by-rename must not do, on a real 9196f4b install
 * ({@link DmlUtilsOldBaseline}). The cases of {@code DmlUtilsInstallIntegrationTest} cover the retire and the three arms of
 * the live predicate; these cover the race between the check and the rename, an unreadable check, the arms the first round
 * missed (superseded, cancelled, paused), a break recorded before a later clean re-pin, what the status names, and the
 * boot_work entries. Each test says which change to the code turns it red.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@Timeout(value = 20, unit = TimeUnit.MINUTES)
class DmlUtilsRetirementIntegrationTest {

    private static final String ADMIN = DmlUtilsTestFixtures.ADMIN;
    private static final String RETIRED = DmlUtilsOldBaseline.RETIRED_SUFFIX;
    private static final String OLD = DmlUtilsOldBaseline.OLD_PIN;
    private static final List<String> DML_SCHEMAS = List.of("dml_utils", "dml_utils_lib", "dml_utils_data");

    private static final Table<?> RUN = table("dml_utils_data", "migration_run");
    private static final Table<?> MOVES = table("nexus", "data_moves");
    private static final Field<String> LABEL = DSL.field(DSL.name("label"), String.class);

    private PostgreSQLContainer<?> pg;
    private HikariDataSource adminPool;
    private Connection su;
    private final List<AutoCloseable> toClose = new ArrayList<>();

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.startDataMove();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        DmlUtilsTestFixtures.createAdmin(su);
        PgContainerHelper.createDataMoveExtensions(su);
        DmlUtilsTestFixtures.bootstrapDmlUtils(su);
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        adminPool = new HikariDataSource(cfg);
        SchemaMigrator.migrate(adminPool, new DmlUtilsInstaller(true));   // the first boot walks nexus, so nexus.data_moves exists
    }

    @AfterAll
    void stop() throws Exception {
        if (adminPool != null) adminPool.close();
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void reset() throws Exception {
        for (String retired : retiredSchemas()) {
            ctx().dropSchema(DSL.name(retired)).cascade().execute();
        }
        DmlUtilsTestFixtures.uninstallDmlUtils(su);
        PgContainerHelper.createDataMoveExtensions(su);
        DmlUtilsTestFixtures.bootstrapDmlUtils(su);
        DmlUtilsOldBaseline.install(pg.getJdbcUrl(), ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
    }

    @AfterEach
    void cleanUp() throws Exception {
        for (AutoCloseable c : toClose) {
            try {
                c.close();
            } catch (Exception ignored) {
                // a connection a test already closed
            }
        }
        toClose.clear();
        ctx().deleteFrom(MOVES).where(LABEL.startsWith("azcro-")).execute();
    }

    // ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────

    private DSLContext ctx() {
        return DSL.using(su, SQLDialect.POSTGRES);
    }

    private static Table<?> table(String schema, String name) {
        return DSL.table(DSL.name(schema, name));
    }

    private DmlUtilsInstaller boot(DmlUtilsInstaller installer) {
        SchemaMigrator.migrate(adminPool, installer);
        return installer;
    }

    private boolean schemaExists(String schema) {
        return ctx().fetchExists(DSL.selectOne().from(table("pg_catalog", "pg_namespace"))
            .where(DSL.field(DSL.name("nspname"), String.class).eq(schema)));
    }

    private List<String> retiredSchemas() {
        return ctx().select(DSL.field(DSL.name("nspname"), String.class)).from(table("pg_catalog", "pg_namespace"))
            .where(DSL.field(DSL.name("nspname"), String.class).likeRegex("_retired_[0-9a-f]{7}$"))
            .orderBy(DSL.field(DSL.name("nspname"))).fetch(0, String.class);
    }

    private String routineKind(String schema, String name) {
        var p = table("pg_catalog", "pg_proc").as("p");
        var n = table("pg_catalog", "pg_namespace").as("n");
        return ctx().select(DSL.field(DSL.name("p", "prokind")).cast(String.class)).from(p).join(n)
            .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(schema))
            .and(DSL.field(DSL.name("p", "proname"), String.class).eq(name)).fetchOne(0, String.class);
    }

    /** A registry row. {@code paused} sets paused_at; {@code supersedes} names the move it replaces (null for none). */
    private void insertMove(String label, boolean paused, String supersedes) throws Exception {
        String template;
        String verification;
        try (var t = DmlUtilsRetirementIntegrationTest.class.getResourceAsStream("/datamove/stamp-template.sql");
             var v = DmlUtilsRetirementIntegrationTest.class.getResourceAsStream("/datamove/verification.sql")) {
            template = new String(t.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).strip();
            verification = new String(v.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).strip();
        }
        ctx().insertInto(MOVES)
            .columns(LABEL, DSL.field(DSL.name("template"), String.class), DSL.field(DSL.name("driving_schema"), String.class),
                DSL.field(DSL.name("driving_table"), String.class), DSL.field(DSL.name("chunk_size"), Integer.class),
                DSL.field(DSL.name("sleep_ms"), Integer.class), DSL.field(DSL.name("statement_timeout_ms"), Integer.class),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("changeset_id"), String.class),
                DSL.field(DSL.name("paused_at"), OffsetDateTime.class), DSL.field(DSL.name("paused_by"), String.class),
                DSL.field(DSL.name("supersedes"), String.class))
            .values(label, template, "dm_test", "plain_rows", 100, 0, 1000, verification, "test-" + label,
                paused ? OffsetDateTime.now() : null, paused ? "a test" : null, supersedes)
            .execute();
    }

    private void failMove(String label) {
        ctx().update(MOVES).set(DSL.field(DSL.name("failed_at"), OffsetDateTime.class), OffsetDateTime.now())
            .set(DSL.field(DSL.name("failure"), String.class), "a permanent failure").where(LABEL.eq(label)).execute();
    }

    private void cancelRun(String label) {
        ctx().update(RUN).set(DSL.field(DSL.name("cancelled_at"), OffsetDateTime.class), OffsetDateTime.now())
            .where(LABEL.eq(label)).execute();
    }

    private void assertNothingRenamed() {
        assertThat(retiredSchemas()).as("nothing was renamed").isEmpty();
        for (String s : DML_SCHEMAS) {
            assertThat(schemaExists(s)).as(s).isTrue();
        }
        assertThat(routineKind("dml_utils", "run_migration_chunks_committing")).as("the old entry point still serves").isEqualTo("p");
    }

    private void assertRetired() {
        assertThat(retiredSchemas()).containsExactlyInAnyOrder("dml_utils_data" + RETIRED, "dml_utils_lib" + RETIRED, "dml_utils" + RETIRED);
        assertThat(routineKind("dml_utils", "run_migration_chunks")).as("v1.26.0 is installed").isEqualTo("p");
    }

    /** A hook whose gap callback runs between the first look at what is live and the rename's transaction, for dml_utils. */
    private static DmlUtilsInstaller.LibraryWalkHook gap(java.util.function.Consumer<Connection> inTheGap) {
        return new DmlUtilsInstaller.LibraryWalkHook() {
            @Override
            public void beforeWalk(Connection conn, String library) { }

            @Override
            public void betweenCheckAndRetirement(Connection conn, String library) {
                if (library.equals("dml_utils")) {
                    inTheGap.accept(conn);
                }
            }
        };
    }

    // ── the race between the check and the rename ───────────────────────────────────────────────────────────

    /**
     * A run opens after the first look and before the rename. The rename's own second look, under the run table's lock, sees it.
     * Red when: the second look (liveInTransaction) is removed.
     */
    @Test
    void aRunThatOpensBetweenTheCheckAndTheRename_defersTheUpgrade_andNothingIsRenamed() {
        DmlUtilsInstaller installer = boot(DmlUtilsInstaller.withHookForTest(true,
            gap(c -> DmlUtilsOldBaseline.insertRun(ctx(), "azcro-gap-run", false, false))));

        assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.DEFERRED);
        assertThat(installer.status().reason()).contains("a run has not completed").doesNotContain("azcro-gap-run");
        assertThat(installer.status().sessionRoleAfter()).isEqualTo(ADMIN);
        assertNothingRenamed();
    }

    /** As above with a worker backend and no run yet. Red when: arm 3 is left out of the second look. */
    @Test
    void aMoveWorkerBackendThatConnectsBetweenTheCheckAndTheRename_defersTheUpgrade() {
        DmlUtilsInstaller installer = boot(DmlUtilsInstaller.withHookForTest(true, gap(c -> toClose.add(openBackend("nexus-data-move-gap")))));

        assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.DEFERRED);
        assertThat(installer.status().reason()).contains("nexus-data-move-gap");
        assertNothingRenamed();
    }

    private Connection openBackend(String applicationName) {
        try {
            Properties props = new Properties();
            props.setProperty("user", ADMIN);
            props.setProperty("password", DmlUtilsTestFixtures.ADMIN_PASSWORD);
            props.setProperty("ApplicationName", applicationName);
            Connection c = DriverManager.getConnection(pg.getJdbcUrl(), props);
            DSL.using(c, SQLDialect.POSTGRES).selectOne().fetch();   // the backend is up and named
            return c;
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * Another session holds a lock on the run table when the rename asks for ACCESS EXCLUSIVE: the wait ends at the installer's
     * lock_timeout and the upgrade is deferred, not failed, with nothing renamed; the next boot, with the lock gone, retires.
     * Red when: the lock is not taken (nothing waits, the rename goes ahead), or its timeout is a failure.
     */
    @Test
    @Timeout(value = 3, unit = TimeUnit.MINUTES)
    void aLockOnTheRunTable_endsInADeferral_notAFailure_andTheNextBootRetires() throws Exception {
        Connection holder = pg.createConnection("");
        toClose.add(holder);
        holder.setAutoCommit(false);
        DmlUtilsInstaller installer = DmlUtilsInstaller.withHookForTest(true, gap(c -> DSL.using(holder, SQLDialect.POSTGRES)
            .selectFrom(RUN).forShare().fetch()));   // ROW SHARE on the run table, held to the end of holder's transaction
        long start = System.nanoTime();

        boot(installer);

        long waitedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
        assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.DEFERRED);
        assertThat(installer.status().reason()).contains("run table is locked");
        assertThat(waitedMs).as("the boot waited for the lock_timeout").isGreaterThanOrEqualTo(4_000);
        assertThat(installer.status().sessionRoleAfter()).isEqualTo(ADMIN);
        assertNothingRenamed();

        holder.rollback();
        DmlUtilsInstaller next = boot(new DmlUtilsInstaller(true));
        assertThat(next.status()).isEqualTo(new DmlUtilsInstaller.Status(State.APPLIED, null, ADMIN));
        assertRetired();
    }

    // ── an unreadable check never reads as "no live move" ───────────────────────────────────────────────────

    /**
     * The registry cannot be read at the first look. Red when: the DataAccessException of the first look is treated as "nothing
     * is live" (the retirement is then tried, which the hook sees; the second look would still defer it, so the hook is the witness).
     */
    @Test
    void aRegistryThatCannotBeReadAtTheFirstLook_defersTheUpgrade() {
        ctx().alterTable(MOVES).renameColumn(DSL.name("supersedes")).to(DSL.name("supersedes_unreadable")).execute();
        try {
            boolean[] reachedTheRename = {false};
            DmlUtilsInstaller installer = boot(DmlUtilsInstaller.withHookForTest(true, gap(c -> reachedTheRename[0] = true)));

            assertThat(reachedTheRename[0]).as("the first look decided: the retirement was never tried").isFalse();
            assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.DEFERRED);
            assertThat(installer.status().reason()).contains("could not read");
            assertNothingRenamed();
        } finally {
            ctx().alterTable(MOVES).renameColumn(DSL.name("supersedes_unreadable")).to(DSL.name("supersedes")).execute();
        }
    }

    /** The registry becomes unreadable after the first look. Red when: the second look's read failure is treated as "nothing is live". */
    @Test
    void aRegistryThatCannotBeReadInTheRenameTransaction_defersTheUpgrade_andRollsBack() {
        DmlUtilsInstaller installer = DmlUtilsInstaller.withHookForTest(true, gap(c ->
            ctx().alterTable(MOVES).renameColumn(DSL.name("supersedes")).to(DSL.name("supersedes_unreadable")).execute()));
        try {
            boot(installer);

            assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.DEFERRED);
            assertThat(installer.status().reason()).contains("could not read");
            assertNothingRenamed();
        } finally {
            ctx().alterTable(MOVES).renameColumn(DSL.name("supersedes_unreadable")).to(DSL.name("supersedes")).execute();
        }
    }

    // ── the arms ────────────────────────────────────────────────────────────────────────────────────────────

    /**
     * A superseded move never resumes, so its unfinished run (and a per-tenant run under it) does not hold the upgrade.
     * Red when: arm 1 stops excluding runs of superseded moves.
     */
    @Test
    void anUnfinishedRunOfASupersededMove_doesNotHoldTheUpgrade() throws Exception {
        insertMove("azcro-old", false, null);
        insertMove("azcro-new", false, "azcro-old");
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-old", false, false);
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-old/acme", false, false);

        assertThat(boot(new DmlUtilsInstaller(true)).status()).isEqualTo(new DmlUtilsInstaller.Status(State.APPLIED, null, ADMIN));
        assertRetired();
    }

    /** The superseding move is open but has no run of its own: nothing holds. A failed move's own run does (see the install test). */
    @Test
    void aFailedMovesUnfinishedRun_stillHoldsTheUpgrade_untilSomethingSupersedesIt() throws Exception {
        insertMove("azcro-failed", false, null);
        failMove("azcro-failed");
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-failed", false, false);

        DmlUtilsInstaller held = boot(new DmlUtilsInstaller(true));
        assertThat(held.status().state()).isEqualTo(State.DEFERRED);
        assertThat(held.status().holds()).containsExactly("azcro-failed");
        assertNothingRenamed();

        insertMove("azcro-fix", false, "azcro-failed");   // the documented fix
        assertThat(boot(new DmlUtilsInstaller(true)).status().state()).isEqualTo(State.APPLIED);
        assertRetired();
    }

    /** Red when: arm 1 stops reading cancelled_at. */
    @Test
    void aCancelledRun_doesNotHoldTheUpgrade() {
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-cancelled", false, false);
        cancelRun("azcro-cancelled");

        assertThat(boot(new DmlUtilsInstaller(true)).status().state()).isEqualTo(State.APPLIED);
        assertRetired();
    }

    /** A paused move is open: it holds the upgrade through its run (arm 2), though the run itself completed. Red when: arm 2 excludes paused moves. */
    @Test
    void aPausedMoveWithAnUnarchivedRun_holdsTheUpgrade() throws Exception {
        insertMove("azcro-paused", true, null);
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-paused", true, false);

        DmlUtilsInstaller installer = boot(new DmlUtilsInstaller(true));

        assertThat(installer.status().state()).isEqualTo(State.DEFERRED);
        assertThat(installer.status().reason()).contains("open move azcro-paused");
        assertThat(installer.status().holds()).containsExactly("azcro-paused");
        assertNothingRenamed();
    }

    /** The status names a move, never a tenant. Red when: the status carries the run label. */
    @Test
    void aPerTenantRunIsNamedByItsMove_inTheReasonAndTheHolds() throws Exception {
        insertMove("azcro-tenanted", false, null);
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-tenanted/acme-corp", false, false);

        DmlUtilsInstaller installer = boot(new DmlUtilsInstaller(true));

        assertThat(installer.status().state()).isEqualTo(State.DEFERRED);
        assertThat(installer.status().holds()).containsExactly("azcro-tenanted");
        assertThat(installer.status().reason()).contains("azcro-tenanted").doesNotContain("acme-corp");
    }

    /**
     * A run no move owns (its label ends in a tenant) holds the upgrade, and the status names it by a fixed phrase: the
     * label, tenant included, reaches the unauthenticated /v1/status otherwise. The engine log keeps the label. Red when:
     * {@code ownerOf} falls back to the run's own label.
     */
    @Test
    void anUnownedRunIsNamedByAFixedPhrase_neverByItsLabel() throws Exception {
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-nobody/acme-corp", false, false);

        DmlUtilsInstaller installer = boot(new DmlUtilsInstaller(true));

        assertUnownedHoldWithoutATenant(installer);
    }

    /**
     * The same with no registry table at all (nothing can own a run). Red when: the no-registry branch of {@code live}
     * names the raw run labels.
     */
    @Test
    void withNoRegistry_anUnfinishedRunIsStillNamedByTheFixedPhrase() throws Exception {
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-nobody/acme-corp", false, false);
        ctx().alterTable(MOVES).renameTo(DSL.name("data_moves_azcro_aside")).execute();
        DmlUtilsInstaller installer;
        try {
            installer = boot(new DmlUtilsInstaller(true));
        } finally {
            ctx().alterTable(table("nexus", "data_moves_azcro_aside")).renameTo(DSL.name("data_moves")).execute();
        }

        assertUnownedHoldWithoutATenant(installer);
    }

    private void assertUnownedHoldWithoutATenant(DmlUtilsInstaller installer) throws Exception {
        assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.DEFERRED);
        assertThat(installer.status().holds()).containsExactly(DmlUtilsInstaller.UNOWNED_RUN);
        assertThat(installer.status().reason()).contains(DmlUtilsInstaller.UNOWNED_RUN).doesNotContain("acme-corp").doesNotContain("azcro-nobody");
        var registry = new BootWorkRegistry(Clock.systemUTC());
        LibraryUpgradeBootWork.report(registry, installer.status(), new AdminConnection(pg.getJdbcUrl(), ADMIN,
            DmlUtilsTestFixtures.ADMIN_PASSWORD), Runnable::run);
        assertThat(registry.snapshot().getFirst().what()).contains(DmlUtilsInstaller.UNOWNED_RUN).doesNotContain("acme-corp")
            .doesNotContain("azcro-nobody");
        assertNothingRenamed();
    }

    /**
     * The read of the retired schemas opens a connection, so it runs on the executor it is given and the boot never waits for
     * it; the deferral entry needs no read and is registered at once. Red when: the read runs on the calling thread.
     */
    @Test
    void theRetiredSchemaReadRunsOnTheGivenExecutor_notOnTheCallingThread() {
        var retired = boot(new DmlUtilsInstaller(true));
        assertRetired();
        var admin = new AdminConnection(pg.getJdbcUrl(), ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        var registry = new BootWorkRegistry(Clock.systemUTC());
        List<Runnable> queued = new ArrayList<>();

        LibraryUpgradeBootWork.report(registry, retired.status(), admin, queued::add);

        assertThat(queued).as("the read was handed to the executor").hasSize(1);
        assertThat(registry.snapshot()).as("and had not run when report returned").isEmpty();
        queued.getFirst().run();
        assertThat(registry.snapshot()).extracting(BootWorkRegistry.Entry::id).containsExactly(LibraryUpgradeBootWork.RETIRED_ID);
    }

    // ── an install the breaks do not know ───────────────────────────────────────────────────────────────────

    /**
     * An engine rolled back from a newer library finds tracking rows its tree lacks that no break dropped or edited. It must
     * not retire that install: FAILED, naming a newer or unknown install, nothing renamed. (A real 9196f4b install, whose
     * orphans are all on record, still retires: every other test of this class.) Red when: the unrecorded-orphan check is
     * removed (the install is then retired), or the bundled break line loses a key (the real install is then refused).
     */
    @Test
    void anInstallWithAChangesetNoBreakKnows_isFailed_andNothingIsRenamed() {
        insertTrackingRow("099-a-later-release-appended-this");

        DmlUtilsInstaller installer = boot(new DmlUtilsInstaller(true));

        assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.FAILED);
        assertThat(installer.status().reason()).contains("newer or unknown install").contains("nothing was renamed")
            .contains("099-a-later-release-appended-this");
        assertNothingRenamed();
    }

    private void insertTrackingRow(String id) {
        var t = table("liquibase", "dml_utils_databasechangelog");
        ctx().insertInto(t).columns(DSL.field(DSL.name("id"), String.class), DSL.field(DSL.name("author"), String.class),
                DSL.field(DSL.name("filename"), String.class), DSL.field(DSL.name("dateexecuted"), OffsetDateTime.class),
                DSL.field(DSL.name("orderexecuted"), Integer.class), DSL.field(DSL.name("exectype"), String.class))
            .values(id, "a-newer-release", "db/vendor/dml_utils/changes/changes.xml", OffsetDateTime.now(), 9999, "EXECUTED")
            .execute();
    }

    // ── lock, then look ─────────────────────────────────────────────────────────────────────────────────────

    /**
     * The run table is locked before the second look, so a session that starts or claims a run waits for the transaction
     * instead of slipping in after the look. A second session asks for a row lock on the run table from inside the
     * transaction, after its lock and before its second look, and must still be waiting a second and a half later; it
     * finishes once the transaction has ended. Mutation run: moving {@code lockRunTable} below the second look (the
     * session then goes straight through, and this fails).
     */
    @Test
    void theRunTableIsLockedBeforeTheSecondLook_soASessionStartingARunWaitsForTheTransaction() throws Exception {
        var pool = java.util.concurrent.Executors.newSingleThreadExecutor();
        Connection other = pg.createConnection("");
        other.setAutoCommit(true);
        toClose.add(other);
        try {
            boolean[] waited = {false};
            java.util.concurrent.Future<?>[] asking = new java.util.concurrent.Future<?>[1];
            DmlUtilsInstaller installer = boot(DmlUtilsInstaller.withHookForTest(true, new DmlUtilsInstaller.LibraryWalkHook() {
                @Override
                public void beforeWalk(Connection conn, String library) { }

                @Override
                public void afterRunTableLock(Connection conn, String library) {
                    if (!library.equals("dml_utils")) {
                        return;
                    }
                    asking[0] = pool.submit(() -> DSL.using(other, SQLDialect.POSTGRES).selectFrom(RUN).forUpdate().fetch());
                    try {
                        asking[0].get(1500, TimeUnit.MILLISECONDS);
                    } catch (java.util.concurrent.TimeoutException expected) {
                        waited[0] = true;
                    } catch (Exception e) {
                        throw new IllegalStateException(e);
                    }
                }
            }));

            assertThat(waited[0]).as("the second session waited behind the lock for the whole of a 1.5 s look").isTrue();
            try {
                asking[0].get(30, TimeUnit.SECONDS);
            } catch (java.util.concurrent.ExecutionException afterTheRename) {
                // it was let in only once the transaction ended, and by then the schema had its retired name
                assertThat(afterTheRename.getCause().getMessage()).contains("does not exist");
            }
            assertThat(installer.status().state()).as("%s", installer.status()).isEqualTo(State.APPLIED);
            assertRetired();
        } finally {
            pool.shutdownNow();
        }
    }

    // ── the pre-check and the break chain ───────────────────────────────────────────────────────────────────

    /**
     * A break recorded before a later clean re-pin: the file's one break ends at a pin that is not the current one, and the
     * install it names is still recognised and retired, under the newest break's old pin. Red when: detection goes back to
     * the break that ends at the current pin.
     */
    @Test
    void aBreakThatDoesNotEndAtTheCurrentPin_stillRecognisesTheOldInstall() {
        String mid = "1111111111111111111111111111111111111111";
        String other = "2222222222222222222222222222222222222222";
        String keys = "changesets=" + String.join("|", bundledKeys());
        String text = "dml_utils." + OLD + "=" + mid + " " + keys + " the first break\ndml_utils." + mid + "=" + other + " changesets=db/vendor/dml_utils/changes/changes.xml::x::y the second break\n";
        DmlUtilsInstaller installer = boot(DmlUtilsInstaller.withHookForTest(true, new DmlUtilsInstaller.LibraryWalkHook() {
            @Override
            public void beforeWalk(Connection conn, String library) { }

            @Override
            public String baselineBreaks() {
                return text;
            }
        }));

        assertThat(installer.status()).isEqualTo(new DmlUtilsInstaller.Status(State.APPLIED, null, ADMIN));
        assertThat(retiredSchemas()).as("named by the newest break's old pin").containsExactlyInAnyOrder(
            "dml_utils_data_retired_1111111", "dml_utils_lib_retired_1111111", "dml_utils_retired_1111111");
    }

    /** The changeset keys of the bundled break: what a real 9196f4b install can hold that the pinned tree lacks. */
    private static List<String> bundledKeys() {
        try (var in = DmlUtilsRetirementIntegrationTest.class.getClassLoader().getResourceAsStream("db/vendor/baseline-breaks.properties")) {
            String line = new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).lines()
                .filter(l -> !l.isBlank() && !l.startsWith("#")).findFirst().orElseThrow();
            return List.of(line.split(" ")[1].substring("changesets=".length()).split("\\|"));
        } catch (java.io.IOException e) {
            throw new java.io.UncheckedIOException(e);
        }
    }

    // ── what an operator is shown ───────────────────────────────────────────────────────────────────────────

    /**
     * The retired schemas stay until an operator drops them; boot_work names them for nx doctor. Red when: the regex misses a
     * retired name, or the entry is not registered.
     */
    @Test
    void retiredSchemasAndADeferral_areStandingBootWorkEntries() throws Exception {
        insertMove("azcro-held", false, null);
        DmlUtilsOldBaseline.insertRun(ctx(), "azcro-held", false, false);
        var admin = new AdminConnection(pg.getJdbcUrl(), ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        var deferred = boot(new DmlUtilsInstaller(true));
        var registry = new BootWorkRegistry(Clock.systemUTC());

        LibraryUpgradeBootWork.report(registry, deferred.status(), admin, Runnable::run);

        assertThat(registry.snapshot()).extracting(BootWorkRegistry.Entry::id).containsExactly(LibraryUpgradeBootWork.DEFERRED_ID);
        var entry = registry.snapshot().getFirst();
        assertThat(entry.what()).startsWith("deferred:").contains("azcro-held");
        assertThat(entry.safeToStop()).isTrue();

        ctx().deleteFrom(RUN).where(LABEL.eq("azcro-held")).execute();
        ctx().deleteFrom(MOVES).where(LABEL.eq("azcro-held")).execute();
        var retired = boot(new DmlUtilsInstaller(true));
        assertThat(retired.status().state()).isEqualTo(State.APPLIED);
        var after = new BootWorkRegistry(Clock.systemUTC());

        LibraryUpgradeBootWork.report(after, retired.status(), admin, Runnable::run);

        assertThat(after.snapshot()).extracting(BootWorkRegistry.Entry::id).containsExactly(LibraryUpgradeBootWork.RETIRED_ID);
        assertThat(after.snapshot().getFirst().what()).contains("dml_utils_retired_9196f4b", "dml_utils_lib_retired_9196f4b",
            "dml_utils_data_retired_9196f4b").contains("never drops");
        assertThat(LibraryUpgradeBootWork.retiredSchemas(ctx())).hasSize(3);

        var clean = new BootWorkRegistry(Clock.systemUTC());
        for (String s : retiredSchemas()) {
            ctx().dropSchema(DSL.name(s)).cascade().execute();
        }
        LibraryUpgradeBootWork.report(clean, retired.status(), admin, Runnable::run);
        assertThat(clean.snapshot()).as("nothing left, nothing said").isEmpty();
    }
}
