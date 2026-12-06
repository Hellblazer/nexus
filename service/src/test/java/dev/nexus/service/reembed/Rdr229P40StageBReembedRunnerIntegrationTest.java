// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.reembed;

import static dev.nexus.service.db.ReembedJobRepository.DONE;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CombinedWriteService;
import dev.nexus.service.db.ReembedJobRepository;
import dev.nexus.service.db.ReembedJobRepository.Job;
import dev.nexus.service.db.ReembedSourceReader;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.EmbedderRouter;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.Callable;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the re-embed runner's half of the merge gate (linda, 2026-12-06): a job's pickup and one tick of
 * {@link ReembedRunner} on the post-drop schemas, which the engine harness of {@code Rdr229P40StageBReadGateIntegrationTest} does not start.
 *
 * <p>The substrate is {@link ReembedFixture}'s (fake seeded embedders with the real tokens and widths, the job repository, the source reader, the catalog and
 * the two combined-write services; no local embedder is needed, the runner takes an {@code Embedder}), on the store {@code
 * Rdr229PostDropSchemaFixture.bootPreDropStore} leaves (stamped, the id twins VALID, gate 3 latched, which the repositories here are told: {@code Gate3} true).
 * The fixture's {@code @BeforeAll} is replaced by one that boots that store instead of the product schema, builds the services latched, and seeds
 * three tenants before the drop (a documents-bearing source and a target each): one for the control, one for POST2, one for POST5.
 *
 * <p>Each round starts a job ({@code ReembedJobRepository.start}) and runs one {@code tick} (the runner's pickup of the planned job and its passes, the
 * cutover that supersedes the source). The control, on the pre-drop store, must finish the job ({@code done}, two documents moved, six chunks embedded).
 * At POST2 and POST5 the same must hold, and the server log, from the first call of the round, must carry no SQLSTATE 42703 or 42883 (a column or function the
 * SQL names that is not there). Every step is attempted on its own and the failures are collected, so one round says everything it found.
 * The round reads nothing through {@link ReembedFixture}'s table helpers (they name {@code chunks.collection}, which POST2 drops); the evidence is the job's
 * own counters and the embedder's call count.
 */
@Tag("integration")
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P40StageBReembedRunnerIntegrationTest extends ReembedFixture {

    private static final int DOCS = 2;
    private static final int PER_DOC = 3;

    private final Gate3 latched = () -> true;
    private Fx control;
    private Fx post2;
    private Fx post5;

    /** Replaces the fixture's: the booted pre-drop store, the services latched, and three seeded tenants. */
    @BeforeAll
    @Override
    void startFixture() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(8);
        cfg.setConnectionTimeout(10_000);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        catalog = new CatalogRepository(scope, latched, RenameGuard.open());
        jobs = new ReembedJobRepository(scope, latched);
        reader = new ReembedSourceReader(scope, latched);
        srcEmbed = new Fake(BGE, 768);
        tgtEmbed = new Fake(MINI, 384);
        srcSvc = new CombinedWriteService(scope, catalog, new EmbedderRouter(srcEmbed, "document"), latched);
        moveSvc = new CombinedWriteService(scope, catalog, new EmbedderRouter(tgtEmbed, "document"), latched);
        control = seeded("ctl");
        post2 = seeded("p2");
        post5 = seeded("p5");
    }

    private Fx seeded(String tag) {
        Fx fx = pair(tag);
        seedDocs(fx, DOCS, PER_DOC);
        return fx;
    }

    /** The registration reaches the leaves of the tenant's chunks, as a store walked to the partitioned layout needs. */
    @Override
    void register(String tenant, String collection) {
        su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, tenant);
            return null;
        });
        super.register(tenant, collection);
    }

    @Test
    @Order(0)
    void controlTheRunnerMovesAJobOnThePreDropStore() throws Exception {
        round(null, control);
    }

    @Test
    @Order(1)
    void theRunnerMovesAJobOnThePost2Schema() throws Exception {
        round(Shape.POST2, post2);
    }

    @Test
    @Order(2)
    void theRunnerMovesAJobOnThePost5Schema() throws Exception {
        round(Shape.POST5, post5);
    }

    private void round(Shape shapeOrNull, Fx fx) throws Exception {
        String shape = shapeOrNull == null ? "CONTROL" : shapeOrNull.name();
        List<String> failures = new ArrayList<>();
        if (shapeOrNull != null) {
            try (Connection su = pg.createConnection("")) {
                if (dev.nexus.service.PgCatalogProbes.columnExists(org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES), "nexus", "chunks", "collection")) {
                    dev.nexus.service.datamove.P41RealDrop.apply(su);   // the drop move's real on_complete first (the chunk family's names, the redefined function bodies); the fixture's shape goes on top of it, as ImportTestEnv.startPostDrop does
                }
                Rdr229PostDropSchemaFixture.applyShapeOnly(shapeOrNull, su);
            }
        }
        int logOffset = PgContainerHelper.serverLog(pg).length();
        int embeddedBefore = tgtEmbed.calls.get();

        Optional<Job> started = attempt(failures, shape + " job start", () -> startJob(fx, null, false));
        attempt(failures, shape + " runner tick (the pickup of the planned job)", () -> {
            runner(fx, ONE_DOC_PER_BATCH).tick();
            return true;
        });
        started.ifPresent(s -> attempt(failures, shape + " job read", () -> job(fx, s.jobId())).ifPresent(done -> {
            if (!DONE.equals(done.state())) {
                failures.add(shape + ": the job is " + done.state() + ", not " + DONE + " after one tick (failure_reason " + done.failureReason() + ")");
            }
            if (done.documentsMoved() != DOCS) {
                failures.add(shape + ": the job moved " + done.documentsMoved() + " of " + DOCS + " documents (skipped " + done.documentsSkipped() + ")");
            }
            if (done.chunksEmbedded() != DOCS * PER_DOC) {
                failures.add(shape + ": the job embedded " + done.chunksEmbedded() + " of " + DOCS * PER_DOC + " chunks");
            }
        }));
        int embedded = tgtEmbed.calls.get() - embeddedBefore;
        if (embedded != DOCS * PER_DOC) {
            failures.add(shape + ": the target embedder was called for " + embedded + " chunks, not " + DOCS * PER_DOC);
        }

        List<String> missing = missingNameErrors(PgContainerHelper.serverLog(pg), logOffset);
        System.err.printf("p40b_reembed shape=%s failures=%d missing_name_errors=%d embedded=%d%n", shape, failures.size(), missing.size(), embedded);
        if (!missing.isEmpty()) {
            System.err.println("p40b_reembed " + shape + " server log: " + missing.stream().distinct().limit(12)
                .map(l -> l.length() > 220 ? l.substring(0, 220) : l).toList());
            failures.add(shape + ": " + missing.size() + " missing column or function errors in the server log (SQLSTATE 42703 and 42883)");
        }
        assertThat(failures).as(shape + ": the re-embed runner").isEmpty();
    }

    /** The server log lines, from {@code offset} on, that say a column or function the SQL names is not there. */
    static List<String> missingNameErrors(String serverLog, int offset) {
        List<String> out = new ArrayList<>();
        for (String line : serverLog.substring(Math.min(offset, serverLog.length())).split("\n")) {
            if (line.contains("ERROR:") && line.contains("does not exist") && (line.contains("column") || line.contains("function"))) {
                out.add(line.strip());
            }
        }
        return out;
    }

    /** Runs {@code work}; an exception is a failure of the step named. */
    private static <T> Optional<T> attempt(List<String> failures, String what, Callable<T> work) {
        try {
            return Optional.ofNullable(work.call());
        } catch (Exception | AssertionError e) {
            failures.add(what + " threw " + e.getClass().getSimpleName() + ": " + e.getMessage());
            return Optional.empty();
        }
    }
}
