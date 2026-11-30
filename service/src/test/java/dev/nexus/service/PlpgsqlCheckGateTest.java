// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.images.builder.ImageFromDockerfile;
import org.testcontainers.utility.DockerImageName;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-225 (nexus-3wh8d.8): a static-analysis gate over the nexus schema's PL/pgSQL routines, run with the
 * {@code plpgsql_check} extension. PostgreSQL checks a plpgsql body against its tables only when the body runs,
 * so a write site that missed the {@code embedding_model} column or kept a three-column conflict target would
 * surface only when some path executed it (the RDR's "a write site missed in the rewrite" failure mode). This
 * gate catches an arity mismatch or a conflict target that matches no unique constraint at build time. It cannot
 * see an INSERT that omits a NOT NULL column (the omitted column is not a static error), so a writer that never
 * lists {@code embedding_model} is caught only by the runtime write-family tests.
 *
 * <p>The database is the FULL master changelog walked into an image built {@code FROM} the engine tests' own
 * pgvector image plus the {@code postgresql-17-plpgsql-check} package, then {@code CREATE EXTENSION
 * plpgsql_check}, so it holds only the LIVE body of every function. The shared {@link PgContainerHelper#IMAGE}
 * is not changed; this class has its own container.
 *
 * <ol>
 *   <li>Every function {@code vectors-030-1} defines or redefines: zero findings at any level (warnings
 *       included), except the findings in {@link #ALLOWED_IN_VECTORS_030}, each with its reason.</li>
 *   <li>Every other live plpgsql routine in the nexus schema: zero findings at level {@code error}. There is no
 *       ratchet over legacy warnings.</li>
 * </ol>
 */
class PlpgsqlCheckGateTest {

    private static final String ADMIN = "nexus_admin_plcheck";
    private static final String ADMIN_PASS = "nexus_admin_plcheck_pass";

    /** A finding accepted in a vectors-030 function, with why. A null field matches anything; an entry that matches nothing fails the gate. */
    record Allowed(String function, String level, String messageContains, String reason) {
        boolean matches(PlpgsqlCheck.Finding f) {
            return (function == null || function.equals(f.function()))
                && (level == null || level.equals(f.level()))
                && (messageContains == null || f.message().contains(messageContains));
        }
    }

    /** Findings accepted in the functions vectors-030-1 defines, one by one. */
    static final List<Allowed> ALLOWED_IN_VECTORS_030 = List.of(
        // The three GC/reaper movers create a TEMP TABLE inside the body and read it afterwards. The relation does
        // not exist when the analyser runs, so every later reference is reported. These are the bodies' own run-time
        // tables (vectors-022, vectors-024), not missing objects. The analyser skips the statements over those
        // tables, so a column dropped from the INSERT list of one of these three movers is NOT caught here: they
        // are covered by their runtime tests (GcQuarantineOrphansBoundedTest, PgVectorRepositoryGcQuarantineTest,
        // ChunkReaperIntegrationTest).
        new Allowed("gc_quarantine_orphans", "error", "_wbfpw16_victim", "run-time TEMP TABLE the body creates"),
        new Allowed("gc_quarantine_orphans_bounded", "error", "_a6mon_victim", "run-time TEMP TABLE the body creates"),
        new Allowed("reaper_quarantine_chunks", "error", "_x9_victim", "run-time TEMP TABLE the body creates"),
        // p_quarantined_at is used in each of these three, inside the INSERT ... SELECT that reads the temp table
        // the analyser cannot resolve; it skips the statement's expressions and so sees no use.
        new Allowed("gc_quarantine_orphans", "warning extra", "unused parameter \"p_quarantined_at\"", "used in the statement over the run-time temp table"),
        new Allowed("gc_quarantine_orphans_bounded", "warning extra", "unused parameter \"p_quarantined_at\"", "used in the statement over the run-time temp table"),
        new Allowed("reaper_quarantine_chunks", "warning extra", "unused parameter \"p_quarantined_at\"", "used in the statement over the run-time temp table"),
        // RDR-229 P3.5b (vectors-077-49, -56, -87): the registry ids these movers resolve once from the labels they are
        // passed are read, as static SQL, only in statements that also name the run-time temp table, so the analyser
        // skips every read and reports the variable as never read. Same cause as p_quarantined_at above; a variable
        // that is also read in a statement the analyser does see (v_origin_id in the bounded mover and the reaper)
        // reports nothing.
        new Allowed("gc_quarantine_orphans", "warning extra", "never read variable \"v_origin_id\"", "read only in statements over the run-time temp table"),
        new Allowed("gc_quarantine_orphans", "warning extra", "never read variable \"v_quarantine_id\"", "read only in statements over the run-time temp table"),
        new Allowed("gc_quarantine_orphans_bounded", "warning extra", "never read variable \"v_quar_id\"", "read only in statements over the run-time temp table"),
        new Allowed("reaper_quarantine_chunks", "warning extra", "never read variable \"v_quar_id\"", "read only in statements over the run-time temp table"),
        // Legacy lines carried verbatim from catalog-043 and its predecessors: a text, integer or bigint
        // assigned from an expression of a near type. A cast would change a body this changeset otherwise leaves as it was.
        new Allowed("gc_restore_rereferenced", "performance", "target type is different type than source type", "legacy line carried verbatim (catalog-043)"),
        new Allowed("gc_restore_rereferenced_bounded", "performance", "target type is different type than source type", "legacy line carried verbatim (catalog-043)"),
        // The privilege keyword comes from aclexplode and the grantee goes through quote_ident; neither is caller text.
        new Allowed("partition_copy_access", "security", "text type variable is not sanitized", "privilege keyword from aclexplode, grantee quote_ident'ed"));

    static PostgreSQLContainer<?> pg;
    static List<PlpgsqlCheck.Finding> findings;
    static java.util.Set<String> scanned;
    static long buildMillis;

    /**
     * What the plpgsql_check image adds to the product's Postgres image. The version is pinned since the image's
     * rebuild on chas on 2026-11-29 picked up 2.11.1 (Service CI run 46246477188): 2.11 reports a
     * new level, {@code security extra} (unqualified identifiers, no SET search_path), whenever {@code all_warnings}
     * is on, and neither {@code security_warnings => false} nor {@code extra_security_warnings_level => 0} turns it
     * off, so 2.11 fails this gate on about 1,900 findings in functions it passed before. Moving to 2.11 changes
     * the gate's criterion. When pgdg stops serving this version the image build fails loudly; it never falls back.
     */
    static final String PLPGSQL_CHECK_INSTALL =
        "apt-get update && apt-get install -y --no-install-recommends postgresql-17-plpgsql-check=2.10.16-1.pgdg12+2"
            + " && rm -rf /var/lib/apt/lists/*";

    static final String PLPGSQL_CHECK_REPO = "nexus-test/pg17-plpgsql-check";

    /** The ISO week the image is built for (UTC), e.g. {@code 2026-W43}. */
    static String isoWeek(java.time.LocalDate day) {
        return String.format("%d-W%02d", day.get(java.time.temporal.IsoFields.WEEK_BASED_YEAR),
            day.get(java.time.temporal.IsoFields.WEEK_OF_WEEK_BASED_YEAR));
    }

    /**
     * The image's tag: the week plus its recipe's hash. The image is kept after the run (Testcontainers
     * deletes a built image at exit by default), so the daemon's build cache answers the rest of the week's
     * Service CI jobs instead of repeating the apt download and the layer write on each (nexus-aca0q.2: about
     * 40 MB of container writes per job on chas). The cache keys on the base image's ID and the instructions,
     * not the tag, so the week also goes INTO the recipe (a LABEL before the RUN): a new week misses the cache
     * and the image is rebuilt with the pinned plpgsql_check. The pool's weekly prune never removes a tagged image, so the
     * build removes this repo's older tags itself ({@link #removeOlderTags}).
     */
    static String plpgsqlCheckImageName(String week) {
        try {
            byte[] digest = java.security.MessageDigest.getInstance("SHA-256")
                .digest((PgContainerHelper.IMAGE + "\n" + week + "\n" + PLPGSQL_CHECK_INSTALL).getBytes(StandardCharsets.UTF_8));
            return PLPGSQL_CHECK_REPO + ":" + week + "-" + java.util.HexFormat.of().formatHex(digest).substring(0, 12);
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Remove this repo's tags other than {@code keep}. Best effort: a tag in use by a running job's container
     *  is refused by the daemon and stays; nothing here can fail the gate. */
    static void removeOlderTags(String keep) {
        try {
            var docker = org.testcontainers.DockerClientFactory.instance().client();
            for (var img : docker.listImagesCmd().withReferenceFilter(PLPGSQL_CHECK_REPO).exec()) {
                for (String tag : img.getRepoTags() == null ? new String[0] : img.getRepoTags()) {
                    if (tag.startsWith(PLPGSQL_CHECK_REPO + ":") && !tag.equals(keep)) {
                        try {
                            docker.removeImageCmd(tag).exec();
                        } catch (RuntimeException e) {
                            System.out.println("PLPGSQL_CHECK kept older image " + tag + ": " + e.getMessage());
                        }
                    }
                }
            }
        } catch (RuntimeException e) {
            System.out.println("PLPGSQL_CHECK could not list older images: " + e.getMessage());
        }
    }

    @Test
    void the_image_tag_carries_the_iso_week_and_changes_with_it() {
        assertThat(isoWeek(java.time.LocalDate.of(2026, 10, 20))).isEqualTo("2026-W43");
        assertThat(isoWeek(java.time.LocalDate.of(2027, 1, 1))).isEqualTo("2026-W53");
        assertThat(plpgsqlCheckImageName("2026-W43")).startsWith(PLPGSQL_CHECK_REPO + ":2026-W43-")
            .isNotEqualTo(plpgsqlCheckImageName("2026-W44"));
    }

    @BeforeAll
    static void walkAndCheck() throws Exception {
        long t0 = System.nanoTime();
        String week = isoWeek(java.time.LocalDate.now(java.time.ZoneOffset.UTC));
        var image = new ImageFromDockerfile(plpgsqlCheckImageName(week), false)
            .withDockerfileFromBuilder(b -> b
                .from(PgContainerHelper.IMAGE)
                .label("nexus.plpgsql-check.week", week)
                .run(PLPGSQL_CHECK_INSTALL)
                .build());
        String imageName = image.get();
        removeOlderTags(imageName);
        buildMillis = (System.nanoTime() - t0) / 1_000_000;
        pg = PgContainerHelper.newContainer(DockerImageName.parse(imageName));
        pg.start();
        Hygiene001NotNullMigrationRlsTest.bootstrapAdminRole(pg, ADMIN, ADMIN_PASS);
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN);
        cfg.setPassword(ADMIN_PASS);
        cfg.setMaximumPoolSize(2);
        try (var ds = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(ds);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.createPlpgsqlCheckExtension(su);
            findings = PlpgsqlCheck.findFindings(su, List.of("nexus"));
            scanned = PlpgsqlCheck.scannedRoutines(su, List.of("nexus"));
        }
    }

    @AfterAll
    static void stop() {
        if (pg != null) pg.stop();
    }

    /** The nexus functions vectors-030-1 creates or replaces: the part-A objects and every step 7.8 redefinition. */
    static java.util.Set<String> vectors030Functions() throws IOException {
        Path xml = Path.of("src", "main", "resources", "db", "changelog", "vectors-030-model-tenant-partition-functions.xml");
        String text = Files.readString(xml, StandardCharsets.UTF_8);
        Matcher m = Pattern.compile("CREATE\\s+OR\\s+REPLACE\\s+FUNCTION\\s+nexus\\.(\\w+)", Pattern.CASE_INSENSITIVE).matcher(text);
        var names = new TreeSet<String>();
        while (m.find()) names.add(m.group(1));
        return names;
    }

    @Test
    void measuredBaseline_isReported() throws Exception {
        Map<String, Long> byLevel = findings.stream().collect(Collectors.groupingBy(PlpgsqlCheck.Finding::level, TreeMap::new, Collectors.counting()));
        var v030 = vectors030Functions();
        long inV030 = findings.stream().filter(f -> v030.contains(f.function())).count();
        PartitionScratch.evidence("PLPGSQL_CHECK baseline: image build " + buildMillis + " ms; findings by level over schema nexus " + byLevel
            + "; in the " + v030.size() + " vectors-030 functions: " + inV030);
        System.out.println("PLPGSQL_CHECK baseline: image build " + buildMillis + " ms; findings by level " + byLevel + "; in vectors-030 functions: " + inV030);
        findings.stream().filter(f -> !v030.contains(f.function())).forEach(f -> System.out.println("PLPGSQL_CHECK legacy " + f.describe()));
        findings.stream().filter(f -> v030.contains(f.function())).forEach(f -> System.out.println("PLPGSQL_CHECK v030 " + f.describe()));
        assertThat(v030).as("the file defines the part-A and 7.8 functions").hasSizeGreaterThanOrEqualTo(20);
    }

    @Test
    void everyFunctionVectors030Defines_hasNoFindingsAtAnyLevel_beyondTheAllowList() throws Exception {
        var v030 = vectors030Functions();
        List<PlpgsqlCheck.Finding> mine = findings.stream().filter(f -> v030.contains(f.function())).toList();
        List<PlpgsqlCheck.Finding> unexpected = new ArrayList<>();
        boolean[] used = new boolean[ALLOWED_IN_VECTORS_030.size()];
        for (var f : mine) {
            boolean ok = false;
            for (int i = 0; i < ALLOWED_IN_VECTORS_030.size(); i++) {
                if (ALLOWED_IN_VECTORS_030.get(i).matches(f)) {
                    ok = true;
                    used[i] = true;
                }
            }
            if (!ok) unexpected.add(f);
        }
        assertThat(unexpected.stream().map(PlpgsqlCheck.Finding::describe).toList())
            .as("plpgsql_check findings in functions vectors-030-1 defines (all_warnings on)").isEmpty();
        for (int i = 0; i < used.length; i++) {
            assertThat(used[i]).as("allow-list entry matched nothing, so it is stale: %s", ALLOWED_IN_VECTORS_030.get(i)).isTrue();
        }
    }

    /**
     * RDR-222 Amendment A1 (nexus-1579m): {@code nexus.gc_expire_quarantine_bounded} is defined by vectors-035, not
     * vectors-030, so the all-levels test above does not cover it and the test below checks it at {@code error}
     * only. It is new code with no legacy lines to carry, so it is held to the stricter standard here: no finding
     * at any level. It is not vacuous: its first run reported {@code v_rows bigint := 0} (an int literal into a
     * bigint, a "target type is different type than source type" finding) in the body, which the body now avoids.
     */
    @Test
    void gcExpireQuarantineBounded_hasNoFindingAtAnyLevel() throws Exception {
        // Non-vacuity: "no finding" says nothing about a function the scan never reached (a rename, a changed
        // selection). The control is that the function is in the scanned set; it is red with the name misspelt.
        assertThat(scanned).as("the scan examined the function (positive control)").contains("nexus." + GC_EXPIRE_BOUNDED);
        var mine = findings.stream().filter(f -> f.function().equals(GC_EXPIRE_BOUNDED))
            .map(PlpgsqlCheck.Finding::describe).toList();
        assertThat(mine).as("plpgsql_check findings in nexus.gc_expire_quarantine_bounded (all_warnings on)").isEmpty();
    }

    @Test
    void theScannedSetCoversEveryFindingTheAnalyserReported() {
        // The scanned-set query is a typed copy of the findings query's selection; a finding for a routine it
        // misses means the copy has drifted and its positive controls mean less than they say. One direction
        // only: it catches the copy omitting a routine that has findings, not the SQL file narrowing its
        // selection or the copy omitting a clean routine, so a positive control proves the function exists
        // under the copy's selection, which matches plpgsql-check-findings.sql as of nexus-1579m.
        var withFindings = findings.stream().map(f -> f.schema() + "." + f.function()).collect(Collectors.toCollection(TreeSet::new));
        assertThat(scanned).as("scanned set").isNotEmpty().containsAll(withFindings);
    }

    static final String GC_EXPIRE_BOUNDED = "gc_expire_quarantine_bounded";

    @Test
    void everyOtherLivePlpgsqlRoutineInNexus_hasNoFindingAtLevelError() throws Exception {
        var v030 = vectors030Functions();
        var errors = findings.stream().filter(f -> !v030.contains(f.function()))
            .filter(f -> f.level().equals("error")).map(PlpgsqlCheck.Finding::describe).toList();
        assertThat(errors).as("plpgsql_check errors in routines vectors-030-1 does not define").isEmpty();
    }
}
