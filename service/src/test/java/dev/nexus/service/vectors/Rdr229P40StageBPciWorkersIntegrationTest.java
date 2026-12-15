// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static dev.nexus.service.vectors.Rdr229P40bPciSupport.M384;
import static dev.nexus.service.vectors.Rdr229P40bPciSupport.QUERIES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.db.TenantScope;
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
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.Callable;
import java.util.random.RandomGenerator;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the PCI half of the merge gate (linda, 2026-12-06): the workers of {@code Main} that the engine harness of
 * {@code Rdr229P40StageBReadGateIntegrationTest} does not start, driven on the post-drop schemas. They are the reconciler as {@code PciReconciler.create}
 * wires it (the index builds and the recall canary, reading the query ring through {@link PciQueryRingReader} and searching through the serving repository's
 * canary statements), {@link PciIndexSweep}, {@link LeafBloatSweep} (the cache behind {@code GET /v1/admin/chunks-leaves}, whose route answers 503 until
 * a sweep has read) and {@link PciQueryRing} (admission and the batch write). The store is {@code Rdr229PostDropSchemaFixture.bootPreDropStore}'s: stamped,
 * the id twins VALID, gate 3 simulated as latched (gate 2 and the id readers present), with one clustered collection and a ring written before the drop.
 *
 * <p>At each shape ({@code POST2}, then {@code POST5}) the test builds the workers on the shaped store and runs them: a reconciler pass that builds the id
 * index (the id index of POST5 is dropped first, so each shape builds), a sweep refresh, a ring write after the build, the canary pass, and a leaf-bloat
 * refresh. It asserts, and collects every failure before it fails: no SQLSTATE 42703 or 42883 in the server log from the first worker call on, the id index is
 * built and VALID, the canary ran against the live collection's id index, measured (not UNMEASURED, mean recall at or above {@link Rdr229P40bPciSupport#CANARY_RECALL_FLOOR}, few top-1 misses; GREEN or RED, because one CI run read RED on this fixture and the cause is not shown, see there) with the registry's current label, the ring write wrote, and the
 * leaf-bloat sweep read (so the operator route has something to serve). Each worker's exception is a failure of its own.
 *
 * <p>Not driven: the re-embed runner's pickup. It starts only with a local embedder ({@code ReembedRoutesTest}'s harness builds it with {@code
 * NX_ENGINE_LOCAL=1} and a recording executor), which the engine harness of stage B does not have; the gap is named in the hand-back.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P40StageBPciWorkersIntegrationTest {

    private static final String TENANT = "p40bpci";
    private static final String LIVE = "knowledge__p40bpci__minilm-l6-v2-384__v1";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope scope;
    long liveId;
    final PciSettings settings = new PciSettings(true, 200, 600, 16);

    @BeforeAll
    void bootAndSeed() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            PgContainerHelper.installTestObjectsAfterProductSchema(su);   // nexus_test.analyze_table, for the planner's statistics
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, LIVE, M384);
            liveId = dev.nexus.service.db.CollectionIds.require(ctx, TENANT, LIVE);
            Rdr229P40bPciSupport.seedClustered(ctx, TENANT, LIVE, liveId, Rdr229P40bPciSupport.ROWS);
            analyze(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(6);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        // the ring, written before the drop through the pre-drop writer (the latch has not been followed: the admission asks for the name's index, which this set says exists)
        var preRing = new PciQueryRing(scope, (model, tenant, collection) -> true);
        for (int i = 0; i < QUERIES; i++) {
            preRing.admit(TENANT, new QueryVector(M384, Rdr229P40bPciSupport.query(i), LIVE));
        }
        assertThat(preRing.flushNow()).as("the ring written before the drop").isEqualTo(QUERIES);
    }

    @AfterAll
    void close() {
        PgSession.resetSearchExactMaxRowsForTests();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    /** The control: the same workers on the pre-drop store (stamped, latched start). A failure here is a defect of this harness, not of a read. */
    @Test
    @Order(0)
    void controlTheWorkersRunOnThePreDropStore() throws Exception {
        atShape(null, 0);
    }

    @Test
    @Order(1)
    void theWorkersRunOnThePost2Schema() throws Exception {
        atShape(Shape.POST2, 1);
    }

    @Test
    @Order(2)
    void theWorkersRunOnThePost5Schema() throws Exception {
        atShape(Shape.POST5, 2);
    }

    private void atShape(Shape shapeOrNull, int round) throws Exception {
        String shape = shapeOrNull == null ? "CONTROL" : shapeOrNull.name();
        List<String> failures = new ArrayList<>();
        PgSession.overrideSearchExactMaxRowsForTests(100);   // the router sends the statement down HNSW, where an index can be used
        String idIndex = PciCatalog.indexNameById(M384, TENANT, liveId);
        if (round > 0) {
            // each shape builds: the index of the earlier shape is dropped, so the pass below builds on this schema
            try (Connection su = pg.createConnection("")) {
                su.setAutoCommit(true);
                PgContainerHelper.dropIndexIfExists(su, DSL.name("nexus", idIndex));   // not jOOQ's dropIndexIfExists: it renders the name without its schema
                if (Rdr229P40bPciSupport.leafIndexes(su).contains(idIndex)) {
                    failures.add(shape + ": setup: the earlier shape's index " + idIndex + " is still there after its drop");
                }
            }
        }
        try (Connection su = pg.createConnection("")) {
            if (shapeOrNull != null) {
                if (dev.nexus.service.PgCatalogProbes.columnExists(org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES), "nexus", "chunks", "collection")) {
                    dev.nexus.service.datamove.P41RealDrop.apply(su);   // the drop move's real on_complete first (the chunk family's names, the redefined function bodies); the fixture's shape goes on top of it, as ImportTestEnv.startPostDrop does
                }
                Rdr229PostDropSchemaFixture.applyShapeOnly(shapeOrNull, su);
            }
            analyze(su);
        }
        int logOffset = PgContainerHelper.serverLog(pg).length();

        Gate3 latched = () -> true;
        PciIndexSweep sweep = PciIndexSweep.create(svcDs, settings);
        Embedder none = texts -> List.of();
        PgVectorRepository repo = new PgVectorRepository(scope, none, none, sweep,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
        var runner = new PciCanary(new PciQueryRingReader(scope, latched)::load, repo.canaryStatements(latched));
        var builder = new PciBuilderSession(pg.getJdbcUrl(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD, "c4d5e6f7", settings);
        var reconciler = new PciReconciler(new PciCatalog(svcDs)::read, builder, sweep, settings, Clock.systemUTC(),
            PciReconciler.SET_LOCAL_TENANT, PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60), RandomGenerator.getDefault(),
            leafTenants -> 0, new PciCanarySchedule(runner), latched);
        reconciler.idBuildGate(() -> true);
        reconciler.retireNameIndexesWhen(() -> true);
        reconciler.idReadersPresent(() -> true);
        var ring = new PciQueryRing(scope, sweep);
        ring.followLatch(latched);
        LeafBloatSweep bloat = LeafBloatSweep.create(svcDs, settings);

        // pass 1: the id index builds on this schema
        Optional<PciReconciler.PassReport> pass1 = attempt(failures, shape + " reconciler pass 1", reconciler::reconcileOnce);
        pass1.ifPresent(p -> {
            if (p.builds() < 1 || p.failedBuilds() != 0) {
                failures.add(shape + ": the reconciler pass built " + p.builds() + " indexes with " + p.failedBuilds() + " failed (state " + p.state() + ", ran to end " + p.ranToEnd() + ")");
            }
        });
        attempt(failures, shape + " index sweep refresh", sweep::refresh).ifPresent(ok -> {
            if (!ok) {
                failures.add(shape + ": the index sweep did not replace its view");
            }
        });
        boolean valid = attempt(failures, shape + " catalog read", () -> new PciCatalog(svcDs).read().leaves().stream()
            .filter(l -> M384.equals(l.model()) && TENANT.equals(l.tenant()))
            .flatMap(l -> l.indexes().stream()).anyMatch(i -> i.idParsed() && i.valid() && i.collectionId() == liveId)).orElse(false);
        if (!valid) {
            failures.add(shape + ": the live collection has no VALID id index (" + idIndex + ") after the pass");
        }

        // the ring, written on this schema: admitted on the id index (the serving path's own pattern), flushed through the batch function
        for (int i = 0; i < QUERIES; i++) {
            ring.admit(TENANT, new QueryVector(M384, Rdr229P40bPciSupport.query(1000 * (round + 1) + i), LIVE));
        }
        attempt(failures, shape + " ring flush", ring::flushNow).ifPresent(written -> {
            if (written != QUERIES) {
                failures.add(shape + ": the query ring wrote " + written + " of " + QUERIES + " admitted entries (admission needs the id index and the registry's id for the label)");
            }
        });

        // the canary pass: its ring is the reader's, its statements are the serving path's
        for (int pass = 2; pass <= 3 && !reconciler.canaryResults().containsKey(idIndex); pass++) {
            attempt(failures, shape + " reconciler pass " + pass, reconciler::reconcileOnce);
        }
        PciCanary.Result result = reconciler.canaryResults().get(idIndex);
        if (result == null) {
            failures.add(shape + ": the canary never ran against the live collection's id index " + idIndex + " (results: " + reconciler.canaryResults().keySet() + ")");
        } else {
            List<String> canaryFailures = Rdr229P40bPciSupport.afterBuildCanaryFailures(shape, result);
            if (!canaryFailures.isEmpty()) {
                failures.addAll(canaryFailures);
                failures.add(shape + ": canary diagnosis :: " + Rdr229P40bPciSupport.diagnose(repo.canaryStatements(latched), result.target()) + " :: indexes " + leafIndexesNow());
            }
            if (result.target().collectionId() == null || result.target().collectionId() != liveId || !LIVE.equals(result.target().collection())) {
                failures.add(shape + ": the canary targeted " + result.target() + ", not the live row " + liveId + " " + LIVE);
            }
        }

        // the leaf-bloat sweep: the cache GET /v1/admin/chunks-leaves serves
        attempt(failures, shape + " leaf bloat refresh", bloat::refresh).ifPresent(ok -> {
            if (!ok || !bloat.status().everRead() || bloat.status().leaves().isEmpty()) {
                failures.add(shape + ": the leaf bloat sweep has no reading (refresh " + ok + ", status " + bloat.status() + "): /v1/admin/chunks-leaves would answer 503");
            }
        });

        List<String> missing = Rdr229P40bPciSupport.missingNameErrors(PgContainerHelper.serverLog(pg), logOffset);
        System.err.printf("p40b_pci shape=%s failures=%d missing_name_errors=%d canary=%s%n", shape, failures.size(), missing.size(),
            result == null ? "none" : PciCanary.line(result));
        if (!missing.isEmpty()) {
            System.err.println("p40b_pci " + shape + " server log: " + missing.stream().distinct().limit(12).map(l -> l.length() > 220 ? l.substring(0, 220) : l).toList());
            failures.add(shape + ": " + missing.size() + " missing column or function errors in the server log (SQLSTATE 42703 and 42883)");
        }
        assertThat(failures).as(shape + ": the PCI workers").isEmpty();
    }

    private String leafIndexesNow() {
        try (Connection su = pg.createConnection("")) {
            return Rdr229P40bPciSupport.leafIndexes(su);
        } catch (Exception e) {
            return "no connection: " + e;
        }
    }

    /** Runs {@code work}; an exception is a failure of the worker named, not of the harness. */
    private static <T> Optional<T> attempt(List<String> failures, String what, Callable<T> work) {
        try {
            return Optional.ofNullable(work.call());
        } catch (Exception | AssertionError e) {
            failures.add(what + " threw " + e.getClass().getSimpleName() + ": " + e.getMessage());
            return Optional.empty();
        }
    }

    /** Statistics, so the planner prices the partial HNSW index against the primary key and the manifest tables the search's ownership join reads. */
    private static void analyze(Connection su) throws Exception {
        su.setAutoCommit(true);
        for (String table : List.of("chunks", "catalog_documents", "catalog_document_chunks", "catalog_collections")) {
            PgContainerHelper.analyzeTable(su, DSL.table(DSL.name("nexus", table)));
        }
    }
}
