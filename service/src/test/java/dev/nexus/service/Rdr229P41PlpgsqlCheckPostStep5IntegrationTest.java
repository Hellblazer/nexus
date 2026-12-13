// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.P41Step5Support;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.images.builder.ImageFromDockerfile;
import org.testcontainers.utility.DockerImageName;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.Connection;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

/**
 * RDR-229 P4.1, Phase H (nexus-p2m1x.35, review round 1): {@code plpgsql_check} over the store step 5 leaves. The text scan of {@code Rdr229P41PgProcBodyCheckIntegrationTest} is a
 * heuristic and the recompile probe covers only LANGUAGE sql; PostgreSQL checks a plpgsql body against its tables only when the body runs. {@code plpgsql_check} resolves every
 * name in a plpgsql body statically, so a body that still reads a dropped column is an error finding here.
 *
 * <p>{@link PlpgsqlCheckGateTest} walks a fresh master on an image with the extension, where P4.1 does not apply (its changesets are guarded by the moves). This store needs
 * pg_background (the drop move), so its image is {@link PgBackgroundImage}'s plus the same pinned {@code plpgsql_check} package ({@link PlpgsqlCheckGateTest#PLPGSQL_CHECK_INSTALL}),
 * built through the Docker daemon the suite already uses and kept after the run. The store is {@link P41Step5Support#bootRealPost2} then {@link P41Step5Support#migrate}.
 *
 * <p>What fails it: an error-level finding in any routine of schema {@code nexus}, except the run-time temp table errors of the three movers that {@link PlpgsqlCheckGateTest} already
 * allows by name; a scan that examined none; and a planted plpgsql function that reads {@code nexus.topics.collection}, which the analyser must report (the positive control).
 * Owner: tamsin (nexus-p2m1x.35); the incident it answers: the pyrrho recompile incident of 2026-12-06.
 *
 * <p>A blind spot, stated in {@link PlpgsqlCheckGateTest}: three movers ({@code gc_quarantine_orphans}, {@code gc_quarantine_orphans_bounded}, {@code reaper_quarantine_chunks}) create a
 * TEMP TABLE in the body and read it afterwards, and the analyser skips every statement that touches a relation that does not exist when it runs. A dropped column read in one of those
 * statements is not seen here (the sixteen allowed errors are of this kind). It is the text scan of {@code Rdr229P41PgProcBodyCheckIntegrationTest} that reads those three bodies, and
 * their run-time tests ({@code GcQuarantineOrphansBoundedTest}, {@code PgVectorRepositoryGcQuarantineTest}, {@code ChunkReaperIntegrationTest}).
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41PlpgsqlCheckPostStep5IntegrationTest {

    private static PostgreSQLContainer<?> pg;
    private static Connection su;

    /** The floor of plpgsql routines the analyser must have examined (measured 63 on chas 2026-12-13; the class javadoc names owner and incident; lowering it is Sam's call). */
    private static final int SCANNED_FLOOR = 60;

    @BeforeAll
    static void boot() throws Exception {
        DockerImageName base = PgBackgroundImage.dockerImageName();
        String week = PlpgsqlCheckGateTest.isoWeek(java.time.LocalDate.now(java.time.ZoneOffset.UTC));
        String tag = PlpgsqlCheckGateTest.PLPGSQL_CHECK_REPO + "-pgbg:" + week + "-" + recipeHash(base.asCanonicalNameString());
        String image = new ImageFromDockerfile(tag, false)
            .withDockerfileFromBuilder(b -> b
                .from(base.asCanonicalNameString())
                .label("nexus.plpgsql-check.week", week)
                .run(PlpgsqlCheckGateTest.PLPGSQL_CHECK_INSTALL)
                .build())
            .get();
        pg = FreshDatabases.fresh(PgContainerHelper.newContainer(DockerImageName.parse(image)));
        pg.start();
        su = pg.createConnection("");
        P41Step5Support.bootRealPost2(su);
        P41Step5Support.migrate(su);
        su.setAutoCommit(true);
        PgContainerHelper.createPlpgsqlCheckExtension(su);
    }

    @AfterAll
    static void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private static String recipeHash(String base) throws Exception {
        byte[] d = MessageDigest.getInstance("SHA-256").digest((base + "\n" + PlpgsqlCheckGateTest.PLPGSQL_CHECK_INSTALL).getBytes(StandardCharsets.UTF_8));
        return HexFormat.of().formatHex(d).substring(0, 12);
    }

    @Test
    @Order(1)
    void noRoutineOfSchemaNexusHasAnErrorFindingAfterStep5() throws Exception {
        List<PlpgsqlCheck.Finding> findings = PlpgsqlCheck.findFindings(su, List.of("nexus"));
        Set<String> scanned = PlpgsqlCheck.scannedRoutines(su, List.of("nexus"));
        System.err.printf("P41-PLPGSQL-CHECK after step 5: routines_scanned=%d findings=%d errors=%d%n", scanned.size(), findings.size(),
            findings.stream().filter(f -> f.level().equals("error")).count());
        assertThat(scanned.size()).as("non-vacuity: plpgsql routines the analyser examines (zero is a failure)").isPositive().isGreaterThanOrEqualTo(SCANNED_FLOOR);
        assertThat(scanned).as("the scan covers the routines that were rewritten at step 4 and step 5").contains("nexus.gc_quarantine_orphans", "nexus.catalog_reconcile_commit");
        List<String> errors = findings.stream().filter(f -> f.level().equals("error"))
            .filter(f -> PlpgsqlCheckGateTest.ALLOWED_IN_VECTORS_030.stream().noneMatch(a -> a.matches(f)))
            .map(PlpgsqlCheck.Finding::describe).toList();
        assertThat(errors).as("plpgsql_check errors in schema nexus after step 5 (a body that resolves to a dropped column is one)").isEmpty();
    }

    @Test
    @Order(2)
    void thePositiveControl_aPlantedPlpgsqlFunctionReadingADroppedColumnIsAnErrorFinding() throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-plpgsql-planted-reader.xml",
            "databasechangelog_test_plpgsql_planted_reader", Map.of());
        Set<String> found = new TreeSet<>();
        PlpgsqlCheck.findFindings(su, List.of("nexus")).stream().filter(f -> f.function().equals("zz_planted_reader") && f.level().equals("error"))
            .forEach(f -> found.add(f.message()));
        assertThat(found).as("plpgsql_check reports the planted reader of the dropped nexus.topics.collection as an error").isNotEmpty();
    }
}
