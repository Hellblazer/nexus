// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 2, confirm 54310 item 4 and S3): the restart list is derived from the changelogs ({@link P41RestartListDerivedTest}), and this
 * is the falsifier that does not run on made-up XML alone. A drop move completes through the production worker on a real store; the REAL Liquibase then runs, as the
 * engine's next boot does, over (a) the real changelog tree and (b) a test changelog shaped as step 4 and 5 will be ({@code db.changelog-test-p41-restart-waiting.xml}):
 * one changeset that waits for the move and applies, one that waits for the move AND for a table the store never has.
 *
 * <p><b>Item 4.</b> What the restart executes must be exactly the changesets the derivation lists. The test derives the list from the changelog text, runs Liquibase,
 * and asserts every changeset the restart executed is on the derived list and every listed one is applied or accounted for (never a list that misses an executed one).
 * The same assertion is run with a deliberately broken derivation (the test changelog left out of it) and must fail there: the falsifier bites. The real tree today has
 * no changeset that names the move, so (a) examines the whole journal and finds the restart executes nothing, which is the list's state; the day a changeset is added
 * without its list line, it executes at the restart and this assertion names it.
 *
 * <p><b>S3.</b> A CONTINUE skip records nothing, so the journal never shows the continue-skipped changeset applied and the restart entry would ask for ever. The entry
 * asks while the move completed after this engine started (a restart can apply the changesets) and stops once the engine started after the completion and the changeset
 * is still unrecorded: its own boot ran Liquibase with the move complete, and the changeset was skipped for another reason.
 */
class P41RestartLiquibaseIntegrationTest {

    private static final String WORKER = "p41-restart-liquibase-test";
    private static final String WAITING_CHANGELOG = "db/changelog-test/db.changelog-test-p41-restart-waiting.xml";
    private static final String APPLIES = "p41-restart-test-applies";
    private static final String CONTINUE = "p41-restart-test-continue";
    private static final Path REAL_CHANGELOGS = Path.of("src", "main", "resources", "db", "changelog");

    @Test
    void theRestartExecutesExactlyTheDerivedList_andAContinueSkippedChangesetIsNotAskedForAgain() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.setCompleteOnEmpty(su, true);

            // the list as derived from the text: the real tree plus the test changelog
            Map<String, String> files = new LinkedHashMap<>(realChangelogs());
            files.put("test:" + WAITING_CHANGELOG, resource(WAITING_CHANGELOG));
            Set<String> derived = P41RestartListDerivedTest.derive(files).waiting().keySet();
            Set<String> realWaiting = P41RestartListDerivedTest.derive(realChangelogs()).waiting().keySet();
            assertThat(realWaiting).as("non-vacuity: the real tree's waiting changesets are the shipped list (the eleven step-4 ids, Phase E)").isEqualTo(P41RestartChangesets.fromResource())
                .hasSizeGreaterThanOrEqualTo(11);
            Set<String> testWaiting = new TreeSet<>(derived);
            testWaiting.removeAll(realWaiting);
            assertThat(testWaiting).as("non-vacuity: the derivation finds the two test changesets beside the real tree's").containsExactlyInAnyOrder(APPLIES, CONTINUE);

            // before the move: the test changelog runs and records nothing (a CONTINUE skip), and nothing is pending
            PgContainerHelper.runSuperuserTestChangelog(su, WAITING_CHANGELOG, "databasechangelog", Map.of());
            assertThat(journalOf(ctx, testWaiting)).as("before the move completes both are skipped and neither is recorded").isEmpty();
            assertThat(read(ctx, derived, Instant.MIN).pending()).as("the move has not completed: no restart is asked for").isFalse();

            // the drop completes through the production worker, stage B declared
            OffsetDateTime completedAt = completeTheDrop(su, ctx);
            Instant startedBefore = completedAt.toInstant().minusSeconds(60);
            Instant startedAfter = completedAt.toInstant().plusSeconds(1);
            var asked = read(ctx, derived, startedBefore);
            assertThat(asked.dropMoveComplete()).isTrue();
            assertThat(asked.missing()).as("both test changesets (and the real step-4 ones not yet recorded) wait for a restart").contains(APPLIES, CONTINUE);
            assertThat(asked.pending()).as("the move completed after this engine started: a restart can apply them").isTrue();

            // the REAL Liquibase over the real tree, once (the engine's next boot), and over the test changelog
            Map<String, Integer> beforeRestart = journal(ctx);
            assertThat(beforeRestart).as("non-vacuity: the whole journal of the real changelog is examined").hasSizeGreaterThan(100);
            migrateRealTree(su);
            PgContainerHelper.runSuperuserTestChangelog(su, WAITING_CHANGELOG, "databasechangelog", Map.of());
            Map<String, Integer> afterRestart = journal(ctx);
            Set<String> executed = new TreeSet<>(afterRestart.keySet());
            executed.removeAll(beforeRestart.keySet());

            // item 4: what the restart executed is the derived list (and the broken derivation fails the same check)
            assertThat(executed).as("the restart applied the test changeset that waited for the move").contains(APPLIES);
            assertThat(unlisted(executed, realWaiting)).as("and, of the real tree, only changesets the derivation lists (the step-4 ones whose other preconditions hold)").containsExactly(APPLIES);
            assertThat(unlisted(executed, derived)).as("every changeset the restart executed is on the derived list").isEmpty();
            Set<String> brokenDerivation = P41RestartListDerivedTest.derive(realChangelogs()).waiting().keySet();
            assertThat(unlisted(executed, brokenDerivation)).as("the falsifier bites: a derivation that misses a waiting changeset leaves an executed one unlisted").containsExactly(APPLIES);

            // applied once: a third run does not execute it again
            PgContainerHelper.runSuperuserTestChangelog(su, WAITING_CHANGELOG, "databasechangelog", Map.of());
            assertThat(journal(ctx)).as("the third run changes nothing").isEqualTo(afterRestart);
            assertThat(journalOf(ctx, Set.of(APPLIES))).as("applied exactly once").hasSize(1);

            // S3: the continue-skipped changeset stays unrecorded; the engine that booted before the completion is asked, the one that booted after is not
            assertThat(journalOf(ctx, Set.of(CONTINUE))).as("a CONTINUE skip records nothing").isEmpty();
            assertThat(read(ctx, derived, startedBefore).pending()).as("an engine that started before the move completed still has a restart to take").isTrue();
            var after = read(ctx, derived, startedAfter);
            assertThat(after.missing()).as("the continue-skipped changeset is still not in the journal, the applied one is").contains(CONTINUE).doesNotContain(APPLIES);
            assertThat(after.pending()).as("the engine started after the move completed: its own boot ran Liquibase with the move complete, so a restart cannot apply it").isFalse();
        } finally {
            pg.stop();
        }
    }

    /** What the restart list holds that the derivation does not. */
    private static List<String> unlisted(Set<String> executed, Set<String> derived) {
        return executed.stream().filter(id -> !derived.contains(id)).sorted().toList();
    }

    private static CompletionCheck.P41Restart read(DSLContext ctx, Set<String> listed, Instant engineStart) {
        return CompletionCheck.evaluate(ctx, CompletionCheck.ReadSet.boot(), CompletionCheck.Gate3Source.NOT_INSTALLED, CompletionCheck.DIRECT, List.of(),
            CompletionCheck.LatchWriter.NONE, P35bChangesets.resource(), () -> listed, engineStart).rename().p41();
    }

    private static OffsetDateTime completeTheDrop(Connection su, DSLContext ctx) throws Exception {
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        assertThat(P41DropMove.registerIfAbsent(ctx, "9.9.9-restart-liquibase")).isTrue();
        try (var worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
                WORKER, clock, new MoveStates(clock), new DataMoveFailureHandler(admin, WORKER, clock),
                new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {
            worker.runCycle();
        }
        OffsetDateTime at = ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(0, OffsetDateTime.class);
        assertThat(at).as("the drop move completed").isNotNull();
        return at;
    }

    /** The engine's walk over the real changelog, as a boot runs it. */
    private static void migrateRealTree(Connection su) {
        var cfg = new HikariConfig();
        try {
            cfg.setJdbcUrl(su.getMetaData().getURL());
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }

    private static Map<String, Integer> journal(DSLContext ctx) {
        return journalOf(ctx, null);
    }

    /** id to row count of the journal's applied rows (EXECUTED, RERAN, MARK_RAN), for {@code ids} or all of them. */
    private static Map<String, Integer> journalOf(DSLContext ctx, Set<String> ids) {
        var log = DSL.table(DSL.name("public", "databasechangelog"));
        var id = DSL.field(DSL.name("id"), String.class);
        var exec = DSL.field(DSL.name("exectype"), String.class);
        var q = ctx.select(id, DSL.count()).from(log).where(exec.in("EXECUTED", "RERAN", "MARK_RAN"));
        var rows = (ids == null ? q : q.and(id.in(ids))).groupBy(id).fetch();
        Map<String, Integer> out = new TreeMap<>();
        rows.forEach(r -> out.put(r.value1(), r.value2()));
        return out;
    }

    private static Map<String, String> realChangelogs() throws IOException {
        var files = new TreeMap<String, String>();
        try (Stream<Path> walk = Files.walk(REAL_CHANGELOGS)) {
            for (Path p : walk.filter(x -> x.toString().endsWith(".xml")).sorted().toList()) {
                files.put(REAL_CHANGELOGS.relativize(p).toString(), Files.readString(p));
            }
        }
        return files;
    }

    private static String resource(String path) throws IOException {
        try (var in = P41RestartLiquibaseIntegrationTest.class.getClassLoader().getResourceAsStream(path)) {
            assertThat(in).as(path).isNotNull();
            return new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
        }
    }
}
