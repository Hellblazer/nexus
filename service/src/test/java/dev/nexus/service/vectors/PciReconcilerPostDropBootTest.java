// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.Rdr229LatchedStore;
import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciReconciler.PassReport;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.random.RandomGenerator;

/**
 * RDR-229 P4.0 stage B, Pci package (nexus-p2m1x.34): the REAL PCI reconciler, built the way {@code Main} builds it, over P4.1's post-step-2
 * (POST2) and post-step-5 (POST5) schemas ({@link Rdr229PostDropSchemaFixture}, started from the real latched store), with the engine's completion
 * check reading gate 3's PCI clause from {@code reconciler.gate3Source()} and not from the harness's simulation of it.
 *
 * <p>Before this change {@code PciGate3Coverage} and {@code PciIdBuilds} selected {@code catalog_collections.superseded_by} (gone on POST5, 42703)
 * and {@code PciIdBuilds#nullIdCollections} probed {@code nexus.chunks.collection} (gone on POST2, 42703, caught and read as "held back"). The
 * coverage read swallows the error and answers empty, so the sample was non-null and the clause "could not be read"; the id build waited a pass,
 * for ever. The assertions are on what the real source answers (required keys, covered keys), on the pass's build count, and on the engine's
 * own sample, never on a bare 2xx.
 *
 * <p>One latched store for the class: the POST2 test shapes it, the POST5 test goes on to POST5 (the id index POST2's test built stays: it
 * names {@code collection_id} only, and the drop takes no index).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class PciReconcilerPostDropBootTest {

    private static final Duration WAIT = Duration.ofSeconds(120);
    private static final String LIVE = "knowledge__p40pci__minilm-l6-v2-384__v2";
    private static final String TOMBSTONE = "knowledge__p40pci__minilm-l6-v2-384__v1";
    private static final String MODEL = "minilm-l6-v2-384";

    private Rdr229LatchedStore store;
    private Rdr229LatchedStore.World world;
    private HikariDataSource ds;
    private PciReconciler reconciler;
    private CompletionCheck.Gate3Source real;

    @BeforeAll
    void reach() throws Exception {
        store = Rdr229LatchedStore.reach();
        world = store.seedWorld("p40-pci", LIVE, TOMBSTONE);
        store.stopEngine();
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(store.container().getJdbcUrl());
        cfg.setUsername(store.container().getUsername());
        cfg.setPassword(store.container().getPassword());
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        // every index build threshold is one row: the seed's four chunks qualify. Gate 2 holds (the latched store's), gate 3 has latched, and the id readers are present.
        var settings = new PciSettings(true, 1, 600, 16, null, false);
        var builder = new PciBuilderSession(store.container().getJdbcUrl(), store.container().getUsername(), store.container().getPassword(),
            "c4d5e6f8", settings);
        AtomicBoolean latched = new AtomicBoolean();
        Gate3 readGate = () -> {   // monotone: a seen latch stays
            if (!latched.get() && latchRowExists()) {
                latched.set(true);
            }
            return latched.get();
        };
        reconciler = new PciReconciler(new PciCatalog(ds)::read, builder, PciIndexSweep.create(ds, settings), settings, Clock.systemUTC(),
            PciReconciler.SET_LOCAL_TENANT, PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60), RandomGenerator.getDefault(), t -> 0, null, readGate);
        reconciler.idBuildGate(() -> true);
        reconciler.retireNameIndexesWhen(readGate::holds);
        reconciler.idReadersPresent(() -> true);
        reconciler.buildIdIndexesFirstWhen(() -> false);
        real = reconciler.gate3Source();
        store.useGate3Source(real);
    }

    @AfterAll
    void close() {
        if (ds != null) {
            ds.close();
        }
        if (store != null) {
            store.close();
        }
    }

    @Test
    @Order(1)
    void onPost2TheRealCoverageReadsTheRegistryAndTheIdBuildProceeds() throws Exception {
        try (Connection su = store.superuser()) {
            dev.nexus.service.datamove.P41RealDrop.applyIfPending(su);   // the drop move's real on_complete first (the redefined function bodies and the chunk family's names); the fixture's shape goes on top of it. Leg 2 goes on from leg 1's store, so it is already done there.
            Rdr229PostDropSchemaFixture.apply(Shape.POST2, su);
        }
        store.restartEngine();
        assertRealSourceCarriesTheEngineToGate3();
    }

    @Test
    @Order(2)
    void onPost5TheRealCoverageReadsTheRegistryAndTheIdBuildProceeds() throws Exception {
        store.stopEngine();
        dropTheIdIndexPost2Built();   // POST5 starts as POST2 did: the live collection holds rows and no index, so the build is this test's own
        try (Connection su = store.superuser()) {
            dev.nexus.service.datamove.P41RealDrop.applyIfPending(su);   // the drop move's real on_complete first (the redefined function bodies and the chunk family's names); the fixture's shape goes on top of it. Leg 2 goes on from leg 1's store, so it is already done there.
            Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);
        }
        store.restartEngine();
        assertRealSourceCarriesTheEngineToGate3();
    }

    /**
     * The restarted engine's sample is non-null with the real source installed and the floor lifted; the real source reads the registry (it
     * requires the live collection's id index, which does not exist yet, so the clause is UNCOVERED, not unread); one pass of the real reconciler
     * builds that index (the null-id probe does not hold it back); the source then covers it, and the engine's own next sample has gate 3 live.
     */
    private void assertRealSourceCarriesTheEngineToGate3() throws Exception {
        CompletionCheck.Result r = store.awaitCompletion(WAIT);
        assertThat(r).as("completion() returns a result with the real gate 3 source installed").isNotNull();
        assertThat(r.gate3Latched()).as("the sample sees the latch row").isTrue();
        assertThat(store.awaitBootFloorHeld(WAIT)).as("the floor lifts").isTrue();

        String key = PciCatalog.idKey(MODEL, world.tenant(), world.liveId());
        CompletionCheck.IdIndexCoverage before = coverage().orElse(null);
        assertThat(before).as("the REAL source answers (it answers empty when its registry read raises 42703)").isNotNull();
        assertThat(before.planned()).as("it read the registry: the live collection with rows, no index yet, is required").contains(key);
        assertThat(before.validIdIndexed()).doesNotContain(key);

        PassReport pass = null;
        int builds = 0;
        for (int attempt = 0; attempt < 3 && !coverage().map(c -> c.validIdIndexed().contains(key)).orElse(false); attempt++) {
            pass = reconciler.reconcileOnce();
            builds += pass.builds();
            assertThat(pass.failedBuilds()).as("no build failed in the pass").isZero();
        }
        assertThat(pass).as("a pass ran").isNotNull();
        assertNoNameBuildsAndNoNameIndexReachedTheLedger(builds);
        assertThat(coverage().orElseThrow().validIdIndexed()).as("the id build proceeded: the live collection has a VALID id index").contains(key);
        assertThat(coverage().orElseThrow().uncovered()).as("nothing the planner would build is left uncovered").isEmpty();

        long deadline = System.nanoTime() + WAIT.toNanos();
        CompletionCheck.Result after = store.completion();
        while ((after == null || !after.gate3() || !after.gate3Why().isEmpty()) && System.nanoTime() < deadline) {
            Thread.sleep(200);
            after = store.completion();
        }
        assertThat(after).as("the engine's own sample after the build").isNotNull();
        assertThat(after.gate3Why()).as("gate 3 has no reason to refuse once the real source covers every required id index").isEmpty();
        assertThat(after.gate3()).as("gate 3 holds live on the real source").isTrue();
    }

    /**
     * With gate 3 latched and the id readers present, {@code PciReconcilePlanner#planWithIds} plans no name Build, and a name-predicate index (the
     * only one {@code PciAnchorReads#countRows}, {@code writtenSince} and the builder's name template serve) cannot exist on a shape that dropped
     * the name column. The real passes above built {@code builds} indexes: every one is an id index, none is a name index, and the leaf holds no
     * name-parsed index for the anchor ledger to read.
     */
    private void assertNoNameBuildsAndNoNameIndexReachedTheLedger(int builds) {
        var indexes = new PciCatalog(ds).read().leaves().stream().flatMap(l -> l.indexes().stream()).toList();   // every leaf the store has
        long idIndexes = indexes.stream().filter(PciCatalog.Index::idParsed).count();
        assertThat(indexes.stream().filter(PciCatalog.Index::parsed).count()).as("no name-predicate index stands on any leaf").isZero();
        assertThat(builds).as("non-vacuity: the real passes built").isGreaterThanOrEqualTo(1);
        assertThat(idIndexes).as("and every build is an id index that stands (the plan held no name Build)").isGreaterThanOrEqualTo(builds);
    }

    private void dropTheIdIndexPost2Built() throws Exception {
        String name = PciCatalog.indexNameById(MODEL, world.tenant(), world.liveId());
        try (Connection su = store.superuser()) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            var indexes = DSL.table(DSL.name("pg_catalog", "pg_indexes"));
            var found = ctx.select(DSL.field(DSL.name("schemaname"), String.class)).from(indexes)
                .where(DSL.field(DSL.name("indexname"), String.class).eq(name)).fetch(DSL.field(DSL.name("schemaname"), String.class));
            assertThat(found).as("POST2's test built the live collection's id index (non-vacuity of this setup)").hasSize(1);
            ctx.setSchema(found.get(0)).execute();   // jOOQ's dropIndex(Name) renders the bare name: the session's search_path must reach the index's schema
            ctx.dropIndex(DSL.name(name)).execute();
        }
    }

    private Optional<CompletionCheck.IdIndexCoverage> coverage() throws Exception {
        try (Connection admin = ds.getConnection()) {
            admin.setReadOnly(true);   // the check's session is read-only
            // a fresh source per read: the engine's own instance keeps a positive near-latch scan for ten minutes (PciGate3Coverage#SCAN_TTL), which
            // would answer the POST5 read from the POST2 one without touching the registry
            return reconciler.gate3Source().read(DSL.using(admin, SQLDialect.POSTGRES));
        }
    }

    private boolean latchRowExists() {
        try (Connection su = store.superuser()) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            return CompletionCheck.readLatch(ctx, CompletionCheck.GATE3).isPresent();
        } catch (java.sql.SQLException e) {
            return false;
        }
    }
}
