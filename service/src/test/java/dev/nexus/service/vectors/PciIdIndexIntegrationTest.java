// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciReconciler.PassReport;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P3.4 (nexus-p2m1x.22): the reconciler builds each collection's HNSW index on {@code collection_id} beside the
 * name-predicate one: the deparsed predicate, the build before and after gate 2, the null-id and killed-build holds, the
 * backoff, the anchor and the REINDEX of an id index, the null-id scan, and which query shapes the index serves. The fixtures
 * are {@link PciIdIndexSupport}'s; gate 3 and its latch are {@link PciIdGate3IntegrationTest}.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class PciIdIndexIntegrationTest extends PciIdIndexSupport {

    // -- the deparsed predicate --------------------------------------------------------------------------

    @Test
    void theIdPredicateDeparsesAsThePatternExpects_andTheIndexIsReadBackByItsIdNotItsName() throws Exception {
        String tenant = newTenant("deparse");
        long id = collection(tenant, name("deparse"), 300);
        PciSettings s = settings(16);
        var builder = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, s);
        PciCatalog.Leaf leaf = leaf(tenant);

        try (var pass = builder.open()) {
            assertThat(pass.buildById(leaf, 384, id)).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }

        String predicate = asSuperuser(su -> su.select(DSL.function(DSL.name("pg_catalog", "pg_get_expr"), SQLDataType.CLOB,
                    DSL.field(DSL.name("i", "indpred")), DSL.field(DSL.name("i", "indrelid"))))
            .from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(PciCatalog.indexNameById(M384, tenant, id)))
            .fetchOne(0, String.class));
        assertThat(predicate).isEqualTo("(collection_id = '" + id + "'::bigint)");
        var read = leaf(tenant).indexes().stream().filter(PciCatalog.Index::idParsed).toList();
        assertThat(read).hasSize(1);
        assertThat(read.get(0).collectionId()).isEqualTo(id);
        assertThat(read.get(0).valid()).isTrue();
        assertThat(read.get(0).name()).isEqualTo(PciCatalog.indexNameById(M384, tenant, id));
        assertThat(PciBuilderSession.Pass.ownsForComment(leaf(tenant), read.get(0)))
            .as("the ownership check accepts the id-hash name").isTrue();
        assertThat(PciBuilderSession.Pass.ownsForComment(leaf(tenant),
            new PciCatalog.Index(read.get(0).name(), true, null, null, null, null, id + 1)))
            .as("and refuses an id whose hash is not the name").isFalse();
    }

    // -- before gate 2 ---------------------------------------------------------------------------------------

    @Test
    void beforeGate2_noIdBuildIsPlannedOrStarted_andTheNameIndexIsBuiltAsToday() throws Exception {
        String tenant = newTenant("pre");
        collection(tenant, name("pre"), 300);
        PciReconciler r = reconciler(settings(16));
        gate2 = false;

        PassReport pass = r.reconcileOnce();

        assertThat(pass.builds()).as("the name index only").isEqualTo(1);
        assertThat(validNameIndexed(tenant)).containsExactly(name("pre"));
        assertThat(validIdIndexed(tenant)).isEmpty();
        assertThat(hasInvalidId(tenant)).isFalse();
        assertThat(uncovered(r, tenant)).as("planned, and no VALID id index: gate 3 cannot hold").hasSize(1);
    }

    /**
     * nexus-p2m1x.34: the 3h release gate's symptom was {@code processed_leaves=4 builds=0}. Before the stamp moves have run every chunk's id is NULL; the
     * count must still see the collection's rows (by name, before gate 3), or no per-collection index is built until the stamps finish.
     */
    @Test
    void beforeGate3_aCollectionOfOnlyUnstampedRowsAboveTheThreshold_isCounted_andItsNameIndexIsBuilt() throws Exception {
        String tenant = newTenant("unst");
        collection(tenant, name("unst"), 300);
        int unstamped = asSuperuser(su -> su.update(CHUNKS).set(CHUNKS.COLLECTION_ID, (Long) null)
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(name("unst"))).execute());
        assertThat(unstamped).as("non-vacuity: every row is unstamped").isEqualTo(300);
        PciReconciler r = reconciler(settings(16));
        gate2 = false;
        gate3 = false;

        PassReport pass = r.reconcileOnce();

        assertThat(pass.builds()).as("the count saw 300 rows over the threshold B=200: a build is started").isEqualTo(1);
        assertThat(validNameIndexed(tenant)).containsExactly(name("unst"));
    }

    // -- the transition --------------------------------------------------------------------------------------

    @Test
    void afterGate2_theIdIndexIsBuiltBesideTheNameIndex_andGate3ReadsItAsCovered() throws Exception {
        String tenant = newTenant("go");
        long id = collection(tenant, name("go"), 300);
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();                                   // gate 2 not held: the name index
        gate2 = true;

        PassReport pass = r.reconcileOnce();

        assertThat(pass.builds()).isEqualTo(1);
        assertThat(validNameIndexed(tenant)).as("the name index is not dropped").containsExactly(name("go"));
        assertThat(validIdIndexed(tenant)).containsExactly(id);
        assertThat(uncovered(r, tenant)).as("covered").isEmpty();
        var coverage = coverage(r).orElseThrow();
        assertThat(coverage.validIdIndexed()).contains(PciCatalog.idKey(M384, tenant, id));
        // A further pass changes nothing.
        PassReport again = r.reconcileOnce();
        assertThat(again.builds()).isZero();
        assertThat(again.drops()).isZero();
    }

    /** nexus-zzbtl: on an upgrade from a pre-PCI store the stamp completes first; the passes after it build ids only. */
    @Test
    void afterGate2_withTheNameFamilyStopped_onlyTheIdIndexIsBuilt_andGate3ReadsItAsCovered() throws Exception {
        String tenant = newTenant("stop");
        long id = collection(tenant, name("stop"), 300);
        long heldId = collection(tenant, name("held"), 300);
        unstampOneRow(tenant, name("held"));
        PciReconciler r = reconciler(settings(16));
        gate2 = true;
        stopNames = true;

        PassReport pass = r.reconcileOnce();

        assertThat(pass.builds()).as("the stamped collection's id index; the unstamped one waits").isEqualTo(1);
        assertThat(validNameIndexed(tenant)).as("no name index is built after the stamp").isEmpty();
        assertThat(validIdIndexed(tenant)).containsExactly(id);
        assertThat(uncovered(r, tenant)).as("the held-back collection is planned and uncovered: gate 3 cannot hold").hasSize(1);

        stamp(tenant, name("held"));
        r.reconcileOnce();
        assertThat(validNameIndexed(tenant)).isEmpty();
        assertThat(validIdIndexed(tenant)).containsExactlyInAnyOrder(id, heldId);
        assertThat(uncovered(r, tenant)).as("covered by id indexes alone").isEmpty();
        PassReport again = r.reconcileOnce();
        assertThat(again.builds()).isZero();
        assertThat(again.drops()).isZero();
    }

    /**
     * The upgrade rehearsal (scripts/upgrade_rehearsal.py) reads the build-start line with these three patterns, EVENT_BUILD_START, _INDEX_FIELD_RE,
     * _BY_ID_RE and _GATE2_RE, and judges a name index by the gate2 value on it. The same patterns are asserted here against the engine's own output, and
     * tests/test_upgrade_rehearsal_pci_keyed.py pins this text against the script's.
     */
    static final String REHEARSAL_BUILD_START = "event=pci_build_start";
    static final String REHEARSAL_INDEX_FIELD = "\\bindex=(pci_[0-9a-f]{24})\\b";
    static final String REHEARSAL_BY_ID_FIELD = "\\bby_id=(true|false)\\b";
    static final String REHEARSAL_GATE2_FIELD = "\\bgate2=(true|false)\\b";
    /** The rehearsal's key column of its validity read (VALIDITY_SQL), byte for byte; the Python test pins it against the script. */
    static final String REHEARSAL_VALIDITY_SQL =
        "select c.relname, i.indisvalid, "
        + "coalesce(pg_get_expr(i.indpred, i.indrelid) like '(collection\\_id = %' escape '\\', false) "
        + "from pg_index i join pg_class c on c.oid = i.indexrelid "
        + "where c.relname like 'pci\\_%' escape '\\'";

    private static java.util.regex.Matcher field(String pattern, String line) {
        var m = java.util.regex.Pattern.compile(pattern).matcher(line);
        return m.find() ? m : null;
    }

    /**
     * nexus-zzbtl, review S1: a pass that reads gate 2 false at its start plans a name build for every large collection and builds them one at a time;
     * the stamp can complete while it runs. The stop is re-read before each name build: here the gate flips once the first name index is valid, so the
     * pass ends after one name build and the next pass builds the id indexes of all three, and no further name index.
     */
    @Test
    void aGateThatFlipsMidPass_skipsTheRemainingNameBuilds_andTheNextPassBuildsTheIds() throws Exception {
        String tenant = newTenant("flip");
        long a = collection(tenant, name("flipa"), 300);
        long b = collection(tenant, name("flipb"), 300);
        long c = collection(tenant, name("flipc"), 300);
        PciReconciler r = reconciler(settings(16));
        var root = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        var logs = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        logs.start();
        root.addAppender(logs);
        try {
            flipPass(tenant, a, b, c, r, logs);
        } finally {
            root.detachAppender(logs);
        }
    }

    private void flipPass(String tenant, long a, long b, long c, PciReconciler r,
                          ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent> logs) throws Exception {
        // the stamp "completes" when the first name index lands: gate 2 holds from then on, and the lock is held (stopNames follows it)
        r.idBuildGate(() -> !validNameIndexed(tenant).isEmpty());
        r.stopNameBuildsWhen(() -> !validNameIndexed(tenant).isEmpty());

        PassReport first = r.reconcileOnce();

        assertThat(first.builds()).as("one name build began before the flip; the other two planned ones are skipped").isEqualTo(1);
        assertThat(validNameIndexed(tenant)).hasSize(1);
        assertThat(validIdIndexed(tenant)).isEmpty();
        var lines = logs.list.stream().map(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage).toList();
        var starts = lines.stream().filter(m -> m.startsWith(REHEARSAL_BUILD_START)).toList();
        assertThat(starts).as("one start line, for the one name build that ran").hasSize(1);
        assertThat(field(REHEARSAL_INDEX_FIELD, starts.get(0))).as("the rehearsal's index field").isNotNull();
        assertThat(field(REHEARSAL_BY_ID_FIELD, starts.get(0)).group(1)).as("by_id").isEqualTo("false");
        assertThat(field(REHEARSAL_GATE2_FIELD, starts.get(0)).group(1)).as("gate2 as that build began").isEqualTo("false");
        assertThat(lines.stream().filter(m -> m.startsWith("event=pci_build_skipped reason=name_family_stopped")).toList())
            .as("the two name builds the stop skipped, each naming its index").hasSize(2)
            .allSatisfy(m -> assertThat(field(REHEARSAL_INDEX_FIELD, m)).isNotNull());
        logs.list.clear();

        PassReport second = r.reconcileOnce();

        assertThat(second.builds()).as("the id indexes of all three; no second name index").isEqualTo(3);
        assertThat(validNameIndexed(tenant)).hasSize(1);
        assertThat(validIdIndexed(tenant)).containsExactlyInAnyOrder(a, b, c);
        assertThat(uncovered(r, tenant)).isEmpty();
        var idStarts = logs.list.stream().map(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage)
            .filter(m -> m.startsWith(REHEARSAL_BUILD_START)).toList();
        assertThat(idStarts).hasSize(3).allSatisfy(m -> {
            assertThat(field(REHEARSAL_BY_ID_FIELD, m).group(1)).isEqualTo("true");
            assertThat(field(REHEARSAL_GATE2_FIELD, m).group(1)).isEqualTo("true");
        });
        // the rehearsal's key column, on real PG: the name index reads false, each id index true
        var names = leaf(tenant).indexes().stream().filter(i -> i.parsed() || i.idParsed()).collect(
            java.util.stream.Collectors.toMap(PciCatalog.Index::name, PciCatalog.Index::idParsed));
        assertThat(names.values().stream().filter(Boolean::booleanValue)).hasSize(3);
        var keyColumn = asSuperuser(su -> su.resultQuery(REHEARSAL_VALIDITY_SQL).fetch().stream()
            .collect(java.util.stream.Collectors.toMap(row -> row.get(0, String.class), row -> row.get(2, Boolean.class))));
        names.forEach((index, isId) -> assertThat(keyColumn.get(index)).as("key column of %s", index).isEqualTo(isId));
    }

    /** nexus-zzbtl, review M4: the planner's flags are read once, at the start of a pass; a pass with nothing to build reads each supplier once. */
    @Test
    void theGateAndTheStopAreReadOncePerPass_whenNoNameBuildIsPlanned() throws Exception {
        String tenant = newTenant("once");
        String other = newTenant("once2");                   // a second leaf: the flags are read once per pass, not once per leaf
        long id = collection(tenant, name("once"), 300);
        long otherId = collection(other, name("once2"), 300);
        PciReconciler r = reconciler(settings(16));
        gate2 = true;
        stopNames = true;
        r.reconcileOnce();                                   // builds the id indexes
        assertThat(validIdIndexed(tenant)).containsExactly(id);
        assertThat(validIdIndexed(other)).containsExactly(otherId);
        var gateReads = new java.util.concurrent.atomic.AtomicInteger();
        var stopReads = new java.util.concurrent.atomic.AtomicInteger();
        r.idBuildGate(() -> { gateReads.incrementAndGet(); return true; });
        r.stopNameBuildsWhen(() -> { stopReads.incrementAndGet(); return true; });

        PassReport pass = r.reconcileOnce();

        assertThat(pass.builds()).isZero();
        assertThat(gateReads.get()).as("gate 2, once").isEqualTo(1);
        assertThat(stopReads.get()).as("the stop, once").isEqualTo(1);
    }

    @Test
    void beforeGate2_theFlagBuildsNothingDifferent_theNameIndexIsStillBuilt() throws Exception {
        String tenant = newTenant("stoppre");
        collection(tenant, name("stoppre"), 300);
        PciReconciler r = reconciler(settings(16));
        gate2 = false;
        stopNames = true;

        PassReport pass = r.reconcileOnce();

        assertThat(pass.builds()).isEqualTo(1);
        assertThat(validNameIndexed(tenant)).containsExactly(name("stoppre"));
        assertThat(validIdIndexed(tenant)).isEmpty();
    }

    @Test
    void aCollectionWithANullIdRow_getsNoIdIndex_keepsItsNameIndex_andGate3DoesNotCountItComplete() throws Exception {
        String tenant = newTenant("null");
        collection(tenant, name("null"), 300);
        long okId = collection(tenant, name("ok"), 300);
        unstampOneRow(tenant, name("null"));
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();
        gate2 = true;

        PassReport pass = r.reconcileOnce();

        assertThat(validNameIndexed(tenant)).containsExactlyInAnyOrder(name("null"), name("ok"));
        assertThat(validIdIndexed(tenant)).as("only the stamped collection").containsExactly(okId);
        assertThat(pass.builds()).isEqualTo(1);
        assertThat(uncovered(r, tenant)).as("the null-id collection is planned and uncovered").hasSize(1);

        // Once its last null row is stamped the next pass builds it and gate 3 reads complete.
        long nullId = stamp(tenant, name("null"));
        r.reconcileOnce();
        assertThat(validIdIndexed(tenant)).containsExactlyInAnyOrder(okId, nullId);
        assertThat(uncovered(r, tenant)).isEmpty();
    }

    @Test
    void aKilledIdBuild_isLeftInvalid_gate3DoesNotHold_theNameIndexStays_andTheNextPassDropsAndRebuildsIt() throws Exception {
        String tenant = newTenant("kill");
        long id = collection(tenant, name("kill"), 300);
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();
        gate2 = true;

        try (HeldWrite held = new HeldWrite(tenant)) {
            CompletableFuture<PassReport> pass = CompletableFuture.supplyAsync(r::reconcileOnce, async);
            await(() -> hasInvalidId(tenant), "the concurrent id build's invalid index");
            terminateBuilder();
            held.close();
            PassReport ended = pass.get(60, TimeUnit.SECONDS);
            assertThat(ended.ranToEnd()).as("the pass is over").isFalse();
        }

        assertThat(hasInvalidId(tenant)).as("the killed CIC left its invalid id index").isTrue();
        assertThat(validNameIndexed(tenant)).as("the name index is not dropped").containsExactly(name("kill"));
        assertThat(validIdIndexed(tenant)).isEmpty();
        assertThat(uncovered(r, tenant)).as("gate 3 is false between the kill and the next pass").hasSize(1);
        assertThat(coverage(r).orElseThrow().invalidIdIndexed()).as("the INVALID id index is reported").hasSize(1);

        PassReport next = r.reconcileOnce();
        assertThat(next.drops()).as("the invalid index is dropped").isEqualTo(1);
        assertThat(next.builds()).as("and built again from the start in the same pass").isEqualTo(1);
        assertThat(validIdIndexed(tenant)).containsExactly(id);
        assertThat(hasInvalidId(tenant)).isFalse();
        assertThat(uncovered(r, tenant)).isEmpty();
    }

    // -- S2: backoff, the hysteresis band and an INVALID index keep gate 3 shut ---------------------------------

    void cancelBuilder() throws Exception {
        asSuperuser(su -> su.select(DSL.function("pg_cancel_backend", SQLDataType.BOOLEAN,
                DSL.field(DSL.name("pid"), Integer.class)))
            .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
            .where(DSL.field(DSL.name("application_name"), String.class)
                .eq(PciBuilderSession.builderApplicationName(NONCE)))
            .fetch());
    }

    boolean builderRunningCreateIndex() {
        try {
            return asSuperuser(su -> su.fetchExists(DSL.selectOne()
                .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                .where(DSL.field(DSL.name("application_name"), String.class)
                    .eq(PciBuilderSession.builderApplicationName(NONCE)))
                .and(DSL.field(DSL.name("state"), String.class).eq("active"))
                .and(DSL.field(DSL.name("query"), String.class).likeIgnoreCase("CREATE INDEX%"))));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    @Test
    void aFailedIdBuildThatIsBackedOff_keepsGate3Shut_andIsNotBuiltAgainWhileBackedOff() throws Exception {
        String tenant = newTenant("backoff");
        long id = collection(tenant, name("backoff"), 300);
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();
        gate2 = true;
        PassReport failed;
        try (HeldWrite held = new HeldWrite(tenant)) {
            CompletableFuture<PassReport> pass = CompletableFuture.supplyAsync(r::reconcileOnce, async);
            await(this::builderRunningCreateIndex, "the builder's CREATE INDEX CONCURRENTLY");
            cancelBuilder();                     // the statement fails (57014), the session carries on: charged to backoff
            held.close();
            failed = pass.get(60, TimeUnit.SECONDS);
        }
        assertThat(failed.failedBuilds()).isEqualTo(1);
        assertThat(r.trackedFailures()).as("backed off").isEqualTo(1);
        assertThat(uncovered(r, tenant)).as("gate 3 stays false").hasSize(1);

        PassReport next = r.reconcileOnce();     // the backoff has not lapsed: the invalid index is dropped, nothing is built

        assertThat(next.builds()).as("backed off: not built again").isZero();
        assertThat(validIdIndexed(tenant)).isEmpty();
        assertThat(validNameIndexed(tenant)).containsExactly(name("backoff"));
        assertThat(uncovered(r, tenant)).as("a backed-off collection with a name index still holds gate 3 shut").hasSize(1);
        assertThat(id).isPositive();
    }

    @Test
    void aCollectionInTheHysteresisBand_keepsGate3ShutUntilItsIdIndexIsBuilt_andThenGetsOne() throws Exception {
        String tenant = newTenant("band");
        long id = collection(tenant, name("band"), 300);
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();                                       // the name index, at 300 rows
        assertThat(validNameIndexed(tenant)).containsExactly(name("band"));
        // Rows fall into B/2 .. B-1 (B is 200): the name index is kept.
        deleteRows(tenant, name("band"), 150);
        gate2 = true;

        assertThat(uncovered(r, tenant)).as("a name index with no id index").hasSize(1);
        r.reconcileOnce();

        assertThat(validNameIndexed(tenant)).as("kept in the band").containsExactly(name("band"));
        assertThat(validIdIndexed(tenant)).as("and the id index is built so gate 3 is reachable").containsExactly(id);
        assertThat(uncovered(r, tenant)).isEmpty();
    }

    // -- S6: the id index has the name index's lifecycle: anchor, REINDEX ----------------------------------------

    @Test
    void anIdBuildGetsItsAnchorComment() throws Exception {
        String tenant = newTenant("anchor");
        long id = collection(tenant, name("anchor"), 300);
        PciReconciler r = reconciler(reindexSettings());
        r.reconcileOnce();
        gate2 = true;

        r.reconcileOnce();

        PciCatalog.Index index = idIndex(tenant);
        assertThat(index.collectionId()).isEqualTo(id);
        assertThat(index.anchor()).as("the id index is anchored like a name index").isPresent();
        var anchor = index.anchor().orElseThrow();
        assertThat(anchor.origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
        assertThat(anchor.rows()).as("the rows its predicate selects").isEqualTo(300);
        assertThat(anchor.bytes()).isPositive();
        assertThat(anchor.relfilenode()).as("stamped with the storage it was written against").isNotNull();
        assertThat(anchor.buildParams()).as("a new build records the pair it was made at (nexus-w47y6.1)").isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(PciRedRemedy.remedied(anchor)).as("a new build is not the remedy's").isFalse();
    }

    @Test
    void aNameBuildGetsItsAnchorWithTheNewBuildsPair() throws Exception {
        String tenant = newTenant("namepair");
        collection(tenant, name("namepair"), 300);
        PciReconciler r = reconciler(reindexSettings());

        r.reconcileOnce();                                       // gate 2 not held: the name index is built

        PciCatalog.Index index = leaf(tenant).indexes().stream().filter(PciCatalog.Index::parsed).findFirst().orElseThrow();
        assertThat(index.anchor()).as("the name index is anchored").isPresent();
        assertThat(index.anchor().orElseThrow().buildParams()).as("a name build records the new pair (nexus-w47y6.1)")
            .isEqualTo(PciRedRemedy.NEW_BUILD);
    }

    @Test
    void aReindexOfAnIdIndex_runs_keepsItValid_andWritesAFreshAnchor() throws Exception {
        String tenant = newTenant("reindex");
        long id = collection(tenant, name("reindex"), 300);
        PciReconciler r = reconciler(reindexSettings());
        r.reconcileOnce();
        gate2 = true;
        r.reconcileOnce();
        r.reconcileOnce();
        var before = idIndex(tenant).anchor().orElseThrow();
        assertThat(before.rows()).isEqualTo(300);
        // Over a quarter of the rows go (80 of 300): deletes since build. A restarted engine sees it through the anchor.
        deleteRows(tenant, name("reindex"), 80);
        PciReconciler restarted = reconciler(reindexSettings());

        for (int pass = 0; pass < 4 && idIndex(tenant).anchor().orElseThrow().rows() != 220; pass++) {
            restarted.reconcileOnce();        // at most one REINDEX a pass: the name index and the id index take turns
        }

        PciCatalog.Index after = idIndex(tenant);
        assertThat(after.valid()).as("the REINDEX leaves it valid").isTrue();
        assertThat(after.collectionId()).isEqualTo(id);
        assertThat(after.anchor().orElseThrow().rows()).as("a fresh anchor counts the rows now").isEqualTo(220);
        assertThat(after.anchor().orElseThrow().builtAt()).isAfter(before.builtAt());
        assertThat(after.anchor().orElseThrow().relfilenode()).as("new storage").isNotEqualTo(before.relfilenode());
        assertThat(before.buildParams()).isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(after.anchor().orElseThrow().buildParams()).as("the REINDEX keeps the index's options, and the anchor says so")
            .isEqualTo(PciRedRemedy.NEW_BUILD);
    }

    // -- S4: the null-id scan -------------------------------------------------------------------------------------

    @Test
    void theNullIdScanIsSkippedWhileTheChecksAreValidated_andRunsWhenOneIsMissingOrNotValid() throws Exception {
        String tenant = newTenant("checks");
        collection(tenant, name("checks"), 300);
        var candidate = List.of(new PciReconcilePlanner.RegistryRow(name("checks"), "live", "", idOf(tenant, name("checks"))));
        unstampOneRow(tenant, name("checks"));
        try (Connection admin = adminDs.getConnection()) {
            DSLContext ctx = DSL.using(admin, SQLDialect.POSTGRES);
            assertThat(PciIdBuilds.checksValidated(ctx)).as("both CHECKs are absent in this class").isFalse();
            assertThat(PciIdBuilds.nullIdCollections(ctx, leaf(tenant), candidate)).as("scanned, and found").containsExactly(name("checks"));

            stamp(tenant, name("checks"));
            asSuperuser(su -> { P31CheckReplay.restore(su, CHUNKS_CHECKS); return null; });   // the changeset's own text: both NOT VALID
            try {
                assertThat(PciIdBuilds.checksValidated(ctx)).as("present but NOT VALID").isFalse();
                asSuperuser(su -> {
                    P31CheckReplay.lift(su, CHUNKS_CHECKS);
                    // added validated (every row is stamped), as the stamp move's on_complete leaves them
                    su.alterTable(CHUNKS).add(DSL.constraint(DSL.name("chunks_collection_id_check"))
                        .check(DSL.field(DSL.nullif(CHUNKS.COLLECTION, "").isNull()).eq(DSL.field(CHUNKS.COLLECTION_ID.isNull())))).execute();
                    su.alterTable(CHUNKS).add(DSL.constraint(DSL.name("chunks_collection_id_not_null"))
                        .check(CHUNKS.COLLECTION_ID.isNotNull())).execute();
                    return null;
                });
                assertThat(PciIdBuilds.checksValidated(ctx)).as("both validated: no row can have a null id").isTrue();
                assertThat(PciIdBuilds.nullIdCollections(ctx, leaf(tenant), candidate)).as("no scan").isEmpty();
            } finally {
                asSuperuser(su -> { P31CheckReplay.lift(su, CHUNKS_CHECKS); return null; });
            }
        }
    }

    @Test
    void aNullIdProbeThatFails_holdsBackOnlyTheIdBuild_andTheCountingTransactionSurvives() throws Exception {
        String tenant = newTenant("probe");
        long id = collection(tenant, name("probe"), 300);
        PciCatalog.Leaf leaf = leaf(tenant);
        var candidate = List.of(new PciReconcilePlanner.RegistryRow(name("probe"), "live", "", id));
        try (Connection holder = pg.createConnection("")) {
            holder.setAutoCommit(false);
            // An uncommitted rename of the leaf holds ACCESS EXCLUSIVE on it until the rollback below.
            DSL.using(holder, SQLDialect.POSTGRES).alterTable(DSL.table(DSL.name(leaf.schema(), leaf.name())))
                .renameTo(DSL.name(leaf.name() + "_held")).execute();
            try (Connection c = adminDs.getConnection()) {
                c.setAutoCommit(false);
                DSLContext tx = DSL.using(c, SQLDialect.POSTGRES);
                tx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val("lock_timeout"), DSL.val("200ms"), DSL.inline(true)))
                    .fetch();

                var held = PciIdBuilds.nullIdCollections(tx, leaf, candidate);

                assertThat(held).as("a probe that fails answers: held back (fail closed)").containsExactly(name("probe"));
                assertThat(tx.selectOne().fetchOne(0, Integer.class)).as("the transaction was not aborted").isEqualTo(1);
                c.rollback();
            }
            holder.rollback();
        }
    }

    // -- elsinore's _by_id search functions: which query shapes use the id-predicate partial index ----------------

    /** The ANN query vector as pgvector text, 384 wide. */
    static String vectorText() {
        StringBuilder b = new StringBuilder("[");
        for (int i = 0; i < 384; i++) {
            b.append(i == 0 ? "" : ",").append(i == 5 ? "1" : "0");
        }
        return b.append(']').toString();
    }

    long idxScan(String index) throws Exception {
        return asSuperuser(su -> su.select(DSL.field(DSL.name("idx_scan"), Long.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_stat_user_indexes")))
            .where(DSL.field(DSL.name("indexrelname"), String.class).eq(index)).fetchOne(0, Long.class));
    }

    @Test
    void whichByIdQueryShapesUseTheIdPredicatePartialIndex() throws Exception {
        String tenant = newTenant("shapes");
        long id = collection(tenant, name("shapes"), 400);
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();
        gate2 = true;
        r.reconcileOnce();
        String index = PciCatalog.indexNameById(M384, tenant, id);
        assertThat(validIdIndexed(tenant)).as("non-vacuity: the id index exists and is valid").containsExactly(id);
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-id-index-plan-shapes.xml",
                "databasechangelog_test_id_shapes", java.util.Map.of("svcRole", PgContainerHelper.SVC_USERNAME));
        }
        java.util.Map<String, String> plans = new java.util.LinkedHashMap<>();
        try (Connection svc = svcDs.getConnection()) {
            DSLContext ctx = DSL.using(svc, SQLDialect.POSTGRES);
            for (String shape : List.of("a", "b", "c", "d")) {
                plans.put(shape, ctx.select(DSL.function(DSL.name("nexus", "test_id_shape_plan"), SQLDataType.CLOB, DSL.val(shape),
                    DSL.val(tenant), DSL.val(M384), DSL.val(id), DSL.val(vectorText()))).fetchOne(0, String.class));
            }
        }
        // plpgsql: eight calls on one session, the index's idx_scan read after each. The plan cache keeps a custom plan for the first five calls and
        // may then adopt a generic one, which cannot prove the statement implies the partial index's predicate.
        java.util.Map<String, String> perCall = new java.util.LinkedHashMap<>();
        for (String mode : List.of("direct", "execute")) {
            try (Connection svc = svcDs.getConnection()) {
                svc.setAutoCommit(true);
                DSLContext ctx = DSL.using(svc, SQLDialect.POSTGRES);
                StringBuilder used = new StringBuilder();
                for (int call = 1; call <= 8; call++) {
                    long before = idxScan(index);
                    ctx.select(DSL.function(DSL.name("nexus", "test_id_shape_call"), SQLDataType.BIGINT, DSL.val(mode), DSL.val(tenant),
                        DSL.val(M384), DSL.val(id), DSL.val(vectorText()))).fetchOne(0, Long.class);
                    used.append(idxScan(index) > before ? 'I' : '-');
                }
                perCall.put(mode, used.toString());
            }
        }
        String own = "Index Scan using " + leaf(tenant).name() + "_embedding_384_idx";
        // Measured on PG 17 with enable_seqscan, enable_bitmapscan and enable_sort off (see the changelog), as nexus_svc with the tenant qual, 400 rows.
        assertThat(plans.get("a")).as("(a) collection_id = 42, an int4 literal: the partial index serves it").contains("Index Scan using " + index);
        assertThat(plans.get("b")).as("(b) collection_id = 42::bigint").contains("Index Scan using " + index);
        assertThat(plans.get("c")).as("(c) PREPAREd $1 bigint, force_generic_plan: the planner cannot prove the predicate, so the leaf's own HNSW index serves it")
            .doesNotContain(index).contains(own);
        assertThat(plans.get("d")).as("(d) the same, force_custom_plan: the partial index again").contains("Index Scan using " + index);
        assertThat(perCall.get("direct")).as("(e) a plpgsql variable used directly: every call, the sixth to the eighth included (I = the partial index served the call)")
            .isEqualTo("IIIIIIII");
        assertThat(perCall.get("execute")).as("(f) EXECUTE format('... = %L', v): every call").isEqualTo("IIIIIIII");
    }
}
