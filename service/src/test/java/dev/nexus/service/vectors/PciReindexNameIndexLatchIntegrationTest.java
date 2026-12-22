// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.jooq.binding.Vector;
import dev.nexus.service.vectors.PciCanary.Result;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciCanary.Target;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Clock;
import java.time.Instant;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, P41-R fix round): a DONE REINDEX re-measures the canary in the family the serving statement selects by, "a name index before the
 * latch, an id index once it holds" ({@code PciReindexPhase.reindexOne}). After the latch a name index (collection id null) is NOT re-measured: the canary
 * refuses a name target once gate 3 has latched ({@code PciCanary.Target.selector}), so a re-measure would end in ERROR and a {@code pci_canary_failed} warning on
 * every such REINDEX. Before the latch a name index is still re-measured. The runner here refuses a name target once latched, as the real canary does, so a re-measure
 * that is wrongly attempted shows as a call and as the warning.
 *
 * <p>A class of its own: {@code PciReindexIntegrationTest} is at the test-file size cap.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class PciReindexNameIndexLatchIntegrationTest {

    private static final String ADMIN_ROLE = PgContainerHelper.TEMPLATE_OWNER;
    private static final String ADMIN_PASS = PgContainerHelper.TEMPLATE_OWNER_PASSWORD;
    private static final String M384 = "minilm-l6-v2-384";
    private static final String NONCE = "b1c2d3e6";
    private static final PciSettings ON = new PciSettings(true, 200, 600, 16);
    private static final String TENANT = "pcireindex-namelatch";
    private static final String COLL = "knowledge__pcireindex-namelatch__minilm-l6-v2-384__v1";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private HikariDataSource adminDs;
    private PciCatalog catalog;

    /** A canary that records every measure and refuses a name target once {@link #latched}, as {@code PciCanary.Target.selector} does. */
    private static final class LatchAwareRunner implements PciCanarySchedule.Runner {
        volatile boolean latched;
        final List<Target> measured = new CopyOnWriteArrayList<>();

        @Override
        public Result run(Target target, String trigger) {
            measured.add(target);
            if (latched && target.collectionId() == null) {
                throw new IllegalStateException("a name-predicate index target is retired once gate 3 has latched (index " + target.index() + ")");
            }
            return new Result(target, trigger, State.GREEN, null, 10, 1.0, 1.0, 0, Instant.now(), null, null);
        }
    }

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.startMigratedByOwner();
        var adminCfg = new HikariConfig();
        adminCfg.setJdbcUrl(pg.getJdbcUrl());
        adminCfg.setUsername(ADMIN_ROLE);
        adminCfg.setPassword(ADMIN_PASS);
        adminCfg.setMaximumPoolSize(2);
        adminDs = new HikariDataSource(adminCfg);
        var svcCfg = new HikariConfig();
        svcCfg.setJdbcUrl(pg.getJdbcUrl());
        svcCfg.setUsername(PgContainerHelper.SVC_USERNAME);
        svcCfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        svcCfg.setMaximumPoolSize(4);
        svcCfg.setAutoCommit(true);
        svcDs = new HikariDataSource(svcCfg);
        catalog = new PciCatalog(svcDs);
    }

    @AfterAll
    @SuppressWarnings("deprecation")
    void stopAll() throws Exception {
        if (adminDs != null) {
            try (Connection owner = adminDs.getConnection()) {
                owner.setAutoCommit(true);
                dev.nexus.service.jooq.nexus.Routines.dropTenantPartitions(DSL.using(owner, SQLDialect.POSTGRES).configuration(), TENANT);
            }
            adminDs.close();
        }
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @Test
    @Timeout(value = 300, unit = TimeUnit.SECONDS)
    @SuppressWarnings("deprecation")
    void aNameIndexReindex_isReMeasuredBeforeTheLatch_andNotAfterIt_andNeverLogsACanaryFailure() throws Exception {
        built();
        PciCatalog.Leaf leaf = leaf();
        var idx = leaf.indexes().stream().filter(i -> i.parsed() && i.valid()).findFirst().orElseThrow();
        assertThat(idx.collectionId()).as("non-vacuity: the index is a name index").isNull();

        var runner = new LatchAwareRunner();
        var schedule = new PciCanarySchedule(runner, Clock.systemUTC(), System::nanoTime);
        var reindex = new PciReconcilePlanner.Reindex(idx.name(), COLL, PciReconcilePlanner.Trigger.DELETES_SINCE_BUILD, 1000);
        var subject = new PciReindexState.Subject(leaf, 384, idx, new PciReconciler.IndexReading(null, 1000, 250, 0, Instant.now()));
        var phase = new PciReindexPhase(new PciReindexState(), schedule, Clock.systemUTC(), (pass, l, dim, build, after) -> true, (pass, l, index, at, queries) -> true);

        var appender = new ListAppender<ILoggingEvent>();
        appender.start();
        var logger = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(PciReindexPhase.class);
        logger.setLevel(Level.DEBUG);
        logger.addAppender(appender);
        try {
            // before the latch: a name index is re-measured, with a name target
            phase.idCanaryWhen(() -> false);
            try (PciBuilderSession.Pass pass = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open()) {
                assertThat(phase.reindexOne(pass, subject, reindex, null)).as("the REINDEX finished").isTrue();
            }
            assertThat(runner.measured).as("before the latch the name index is re-measured").hasSize(1);
            assertThat(runner.measured.get(0).collectionId()).isNull();
            assertThat(failures(appender)).as("and nothing failed").isZero();

            // after the latch: the name index is not re-measured, so the canary's refusal is never reached and nothing is logged as failed
            runner.latched = true;
            phase.idCanaryWhen(() -> true);
            try (PciBuilderSession.Pass pass = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open()) {
                assertThat(phase.reindexOne(pass, subject, reindex, null)).as("the REINDEX finished").isTrue();
            }
            assertThat(runner.measured).as("after the latch a name index is not re-measured").hasSize(1);
            assertThat(failures(appender)).as("and pci_canary_failed is not logged").isZero();
        } finally {
            logger.detachAppender(appender);
        }
    }



    /**
     * A rollback owed (the remedy's rebuild stands and the canary read it unused) is retried with no REINDEX first. For a NAME index after the latch the
     * canary refuses its target, so the retry restores the build's numbers and does not measure: the same rule as the DONE path of {@code reindexOne}. Before
     * the latch, and for an id index, it measures as before.
     */
    @Test
    @Timeout(value = 300, unit = TimeUnit.SECONDS)
    void aRollbackRetryOfANameIndex_restoresTheNumbersButIsNotMeasuredAfterTheLatch_andIsBefore() throws Exception {
        built();
        PciCatalog.Leaf leaf = leaf();
        var idx = leaf.indexes().stream().filter(i -> i.parsed() && i.valid()).findFirst().orElseThrow();
        assertThat(idx.collectionId()).as("non-vacuity: the index is a name index").isNull();

        var runner = new LatchAwareRunner();
        var schedule = new PciCanarySchedule(runner, Clock.systemUTC(), System::nanoTime);
        var reindex = new PciReconcilePlanner.Reindex(idx.name(), COLL, PciReconcilePlanner.Trigger.REBUILD_ROLLBACK, 1000);
        var subject = new PciReindexState.Subject(leaf, 384, idx, new PciReconciler.IndexReading(null, 1000, 250, 0, Instant.now()));
        var state = new PciReindexState();
        var noted = new CopyOnWriteArrayList<PciCatalog.BuildParams>();
        var marks = new PciReindexPhase.RemedyMarks() {
            @Override public PciCatalog.Anchor anchor(PciCatalog.Leaf l, String index) {
                return null;
            }

            @Override public boolean unfixed(PciBuilderSession.Pass pass, PciCatalog.Leaf l, PciCatalog.Index index, Instant at, List<String> queries, String reason) {
                return false;
            }

            @Override public void noteBuild(PciCatalog.Leaf l, String index, PciCatalog.BuildParams params, PciCatalog.BuildParams prior) {
                noted.add(params);
            }

            @Override public boolean route(PciBuilderSession.Pass pass, PciCatalog.Leaf l, PciCatalog.Index index, Instant at, int maxRows) {
                return false;
            }
        };
        var phase = new PciReindexPhase(state, schedule, Clock.systemUTC(), (pass, l, dim, build, after) -> true, (pass, l, index, at, queries) -> true, marks);
        var restored = new CopyOnWriteArrayList<PciCatalog.BuildParams>();
        phase.rebuilderForTests((pass, l, index, params) -> {
            restored.add(params);
            return PciBuilderSession.DdlOutcome.DONE;
        });

        var appender = new ListAppender<ILoggingEvent>();
        appender.start();
        var logger = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(PciReindexPhase.class);
        logger.setLevel(Level.DEBUG);
        logger.addAppender(appender);
        try {
            // before the latch: restored and measured, with a name target
            phase.idCanaryWhen(() -> false);
            try (PciBuilderSession.Pass pass = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open()) {
                assertThat(phase.reindexOne(pass, subject, reindex, null)).as("the retry ran").isTrue();
            }
            assertThat(restored).as("before the latch the numbers are restored").hasSize(1);
            assertThat(runner.measured).as("and the name index is measured").hasSize(1);

            // after the latch: restored, not measured, no failure logged, and the retry still reports that it ran
            runner.latched = true;
            phase.idCanaryWhen(() -> true);
            try (PciBuilderSession.Pass pass = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open()) {
                assertThat(phase.reindexOne(pass, subject, reindex, null)).as("the retry ran: the numbers are back").isTrue();
            }
            assertThat(restored).as("after the latch the numbers are restored").hasSize(2);
            assertThat(runner.measured).as("and the name index is not measured: the canary would refuse its target").hasSize(1);
            assertThat(appender.list.stream().filter(e -> e.getFormattedMessage().contains("rollback_retry_failed")).count()).as("no retry_failed").isZero();
            assertThat(failures(appender)).as("no pci_canary_failed").isZero();
            assertThat(state.backedOff(idx.name(), Instant.now())).as("the retry did not back the index off").isFalse();

            // and the planner does not owe the rollback again: the engine's anchor now records the restored numbers (the build the phase noted, null here: the
            // anchor held no earlier build), written fresh, and the phase's state holds the attempt
            assertThat(noted).as("the phase noted the restored build, never the remedy's").hasSize(2).containsOnlyNulls();
            Instant now = Instant.now();
            var remedy = PciRedRemedyPolicy.Choice.of(PciRedRemedyPolicy.Remedy.REBUILD);
            PciRedRemedyPolicy.overrideForTests(remedy);
            try {
                var stale = new PciCanary.Result(runner.measured.get(0), "daily", State.UNMEASURED, PciCanary.INDEX_NOT_USED, 0, null, null, 0, now, null, null);
                var owedAnchor = new PciCatalog.Anchor(now.minus(java.time.Duration.ofDays(3)), 250, 1000, PciCatalog.ORIGIN_BUILT, null, null, remedy.rebuildAt(), null);
                var restoredAnchor = new PciCatalog.Anchor(now, 250, 1000, PciCatalog.ORIGIN_BUILT, null, null, noted.get(1), null);
                // control: the same stale canary, an anchor at the remedy's numbers a day old, and an engine with no attempt on record: the rollback IS owed
                var control = new PciReindexState().candidates(List.of(look(leaf, idx, owedAnchor)), java.util.Set.of(), java.util.Set.of(idx.name()),
                    n -> stale, now, new java.util.HashMap<>()).get(0);
                assertThat(PciReindexPolicy.rollbackOwed(control, now)).as("control: owed before the retry").isTrue();
                assertThat(PciReindexPolicy.trigger(control, now)).contains(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK);
                // after the retry: the next pass, and the one after the one-day floor has passed on the test clock
                for (int pass = 0; pass < 2; pass++) {
                    var after = state.candidates(List.of(look(leaf, idx, restoredAnchor)), java.util.Set.of(), java.util.Set.of(idx.name()),
                        n -> stale, now, new java.util.HashMap<>()).get(0);
                    for (Instant at : List.of(now, now.plus(java.time.Duration.ofHours(25)), now.plus(java.time.Duration.ofDays(3)))) {
                        assertThat(PciReindexPolicy.rollbackOwed(after, at)).as("pass %d at %s: not owed after the unmeasured rollback", pass, at).isFalse();
                        assertThat(PciReindexPolicy.trigger(after, at)).as("pass %d at %s: the planner does not pick it", pass, at)
                            .isNotEqualTo(java.util.Optional.of(PciReconcilePlanner.Trigger.REBUILD_ROLLBACK));
                    }
                }
            } finally {
                PciRedRemedyPolicy.resetForTests();
            }
        } finally {
            logger.detachAppender(appender);
        }
    }

    private static PciReindexState.Look look(PciCatalog.Leaf leaf, PciCatalog.Index idx, PciCatalog.Anchor anchor) {
        return new PciReindexState.Look(leaf, 384, java.util.Map.of(idx.name(), new PciReconciler.IndexReading(anchor, 1000, 250, 0, Instant.now())));
    }

    private boolean built;

    /** The tenant, its collection with 250 rows, and a NAME index over it, built once for the class. */
    @SuppressWarnings("deprecation")
    private synchronized void built() throws Exception {
        if (built) {
            return;
        }
        try (Connection owner = adminDs.getConnection()) {
            owner.setAutoCommit(true);
            dev.nexus.service.jooq.nexus.Routines.createTenantPartitions(DSL.using(owner, SQLDialect.POSTGRES).configuration(), "nexus.chunks", TENANT, true, true);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, TENANT, COLL, M384);
            Long cid = CollectionIds.require(ctx, TENANT, COLL);
            var step = ctx.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_384,
                CHUNKS.METADATA, CHUNKS.COLLECTION_ID);
            for (int i = 0; i < 250; i++) {
                float[] v = new float[384];
                v[i % 384] = 1f;
                v[(i * 7 + 1) % 384] += 0.5f;
                step = step.values(TENANT, COLL, Chash.ofText(TENANT + "/" + COLL + "/" + i).toBytes(), M384, "row " + i, Vector.of(v), JSONB.jsonb("{}"), cid);
            }
            step.onConflictDoNothing().execute();
        }
        try (var pass = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, ON).open()) {
            assertThat(pass.build(leaf(), 384, COLL)).as("a NAME index is built").isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        built = true;
    }

    private static long failures(ListAppender<ILoggingEvent> appender) {
        return appender.list.stream().filter(e -> e.getFormattedMessage().contains("event=pci_canary_failed")).count();
    }

    private PciCatalog.Leaf leaf() {
        List<PciCatalog.Leaf> hits = catalog.read().leaves().stream().filter(l -> M384.equals(l.model()) && TENANT.equals(l.tenant())).toList();
        assertThat(hits).as("exactly one leaf for (%s, %s)", M384, TENANT).hasSize(1);
        return hits.get(0);
    }
}
