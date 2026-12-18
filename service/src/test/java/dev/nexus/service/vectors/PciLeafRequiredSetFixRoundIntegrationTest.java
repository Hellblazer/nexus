// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.db.PgSession.PciSettings;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.time.Duration;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.14, fix round r2): what a reconciler pass publishes and what the read half keeps, against a real PostgreSQL in
 * production's shape (the fixtures of {@link PciIdIndexSupport}; the other engine is a second {@link PciIndexSweep} over the same
 * database).
 *
 * <ul>
 *   <li>M1: a leaf the pass skipped publishes nothing and keeps its older row;</li>
 *   <li>SB3: a leaf of small collections computes an empty set and publishes nothing new (an older row of it ages out);</li>
 *   <li>a failed required-set read keeps the index snapshot and the sets the engine already held;</li>
 *   <li>a failed publish never fails the pass, and the pass is still recorded;</li>
 *   <li>the per-leaf line of the row counts of the collections with no index (nexus-w47y6.15).</li>
 * </ul>
 */
@Tag("integration")
class PciLeafRequiredSetFixRoundIntegrationTest extends PciIdIndexSupport {

    private static final Duration PERIOD = Duration.ofSeconds(600);

    private ListAppender<ILoggingEvent> appender;

    @BeforeEach
    void captureLog() {
        var root = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        appender = new ListAppender<>();
        appender.start();
        root.addAppender(appender);
        ((ch.qos.logback.classic.Logger) LoggerFactory.getLogger("dev.nexus.service.vectors")).setLevel(Level.DEBUG);
    }

    @AfterEach
    void releaseLog() throws Exception {
        ((ch.qos.logback.classic.Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME)).detachAppender(appender);
        renameBack();
    }

    private List<String> lines(String eventPrefix) {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.startsWith(eventPrefix)).toList();
    }

    private PciReconciler reconcilerAt(PciSettings s, Clock clock) {
        var builder = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, s);
        var r = new PciReconciler(catalog, builder, PciIndexSweep.create(svcDs, s), s, clock, PciReconciler.SET_LOCAL_TENANT,
            PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60));
        r.idBuildGate(() -> gate2);
        r.retireNameIndexesWhen(() -> gate3);
        r.buildIdIndexesFirstWhen(() -> pciOffLatch);
        r.idReadersPresent(() -> readers);
        return r;
    }

    private PciIndexSweep otherEngine(PciSettings s, Clock clock) {
        return new PciIndexSweep(() -> catalog.read(), s, clock, catalog.readBound());
    }

    /** The table is made unreadable and unwritable to the engine, the way a missing or locked-out table is. */
    private void renameAway() throws Exception {
        asSuperuser(su -> su.alterTable(DSL.name("nexus", "pci_leaf_required_set")).renameTo(DSL.name("pci_leaf_required_set_away")).execute());
    }

    private void renameBack() throws Exception {
        asSuperuser(su -> {
            if (su.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("information_schema", "tables")))
                    .where(DSL.field(DSL.name("table_name"), String.class).eq("pci_leaf_required_set_away")))) {
                su.alterTable(DSL.name("nexus", "pci_leaf_required_set_away")).renameTo(DSL.name("pci_leaf_required_set")).execute();
            }
            return null;
        });
    }

    // ---- M1 ----------------------------------------------------------------------------------------------------------

    /**
     * M1 (review r1): the pass puts a leaf's set into the publication only once the leaf was reconciled. A leaf skipped by a
     * {@code DataAccessException} after its set was computed (the anchor read, failed here through the ledger's test hook, the last
     * statements of the leaf's counting transaction) publishes nothing, so its older row keeps its older time: it is not refreshed for a
     * leaf the pass did not reconcile.
     */
    @Test
    void aLeafSkippedAfterItsSetWasComputed_publishesNothing_andKeepsItsOlderRow() throws Exception {
        String tenant = newTenant("m1");
        collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, clock).reconcileOnce();
        var first = otherEngine(s, clock);
        first.refresh();
        assertThat(first.requiredSet(M384, tenant)).as("non-vacuity: the first pass published").isPresent();
        var firstAt = first.requiredSet(M384, tenant).get().computedAt();
        clock.advance(PERIOD);
        var second = reconcilerAt(s, clock);
        var anchorReads = new java.util.concurrent.atomic.AtomicInteger();
        second.ledger.readHookForTests = tx -> {
            anchorReads.incrementAndGet();
            throw new org.jooq.exception.DataAccessException("injected: the anchor read of the leaf failed");
        };

        var report = second.reconcileOnce();

        assertThat(anchorReads.get()).as("non-vacuity: the leaf reached its anchor read, after its set was computed").isEqualTo(1);
        assertThat(report.skippedLeaves()).as("the pass skipped the leaf").isEqualTo(1);
        assertThat(lines("event=pci_count_failed")).hasSize(1);
        var other = otherEngine(s, clock);
        other.refresh();
        assertThat(other.requiredSet(M384, tenant)).isPresent();
        assertThat(other.requiredSet(M384, tenant).get().computedAt()).as("the skipped leaf was not republished").isEqualTo(firstAt);
    }

    // ---- SB3 ---------------------------------------------------------------------------------------------------------

    /**
     * SB3 (critique): a leaf whose collections are all below B has an empty required set; the pass publishes no new row for it (it only
     * upserts, so an older row would age out), so a leaf that never had one reads no_snapshot and the planner answers it as such. The other leaf of the same pass, with a collection at B, is the control: it has a row.
     */
    @Test
    void aLeafOfSmallCollections_publishesNoRow_andThePlannerReadsNoSnapshot() throws Exception {
        String small = newTenant("sb3-small");
        collection(small, name("s1"), 10);
        collection(small, name("s2"), 10);
        collection(small, name("s3"), 10);
        String big = newTenant("sb3-big");
        long bigId = collection(big, name("b"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();

        var report = reconcilerAt(s, clock).reconcileOnce();

        assertThat(report.ranToEnd()).isTrue();
        var other = otherEngine(s, clock);
        other.refresh();
        assertThat(other.requiredSet(M384, big)).as("control: the leaf with a qualifier has its row").isPresent();
        assertThat(other.requiredSet(M384, big).get().collectionIds()).containsExactly(bigId);
        assertThat(other.requiredSet(M384, small)).as("nothing qualifies: no row").isEmpty();
        var selection = List.of(name("s1"), name("s2"), name("s3")).stream()
            .map(n -> {
                try {
                    return new SearchPartitionPlanner.Selected(n, idOf(small, n));
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            }).toList();
        var plan = SearchPartitionPlanner.plan(true, M384, small, selection, other.requiredSet(M384, small), other);
        assertThat(plan.outcome()).isEqualTo(SearchPartitionPlanner.Outcome.NO_SNAPSHOT);
    }

    // ---- a failed required-set read ----------------------------------------------------------------------------------

    /**
     * Review M6: a read that cannot read the required-set table still yields the index snapshot (the savepoint keeps the transaction
     * that read it committable), and the sets the engine already held stand. Before, the failed read answered "no rows" and cleared
     * every set until the next read.
     */
    @Test
    void aFailedRequiredSetRead_stillYieldsTheIndexSnapshot_andKeepsTheSetsAlreadyHeld() throws Exception {
        String tenant = newTenant("m6");
        long a = collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, clock).reconcileOnce();
        var other = otherEngine(s, clock);
        assertThat(other.refresh()).isTrue();
        assertThat(other.requiredSet(M384, tenant)).as("non-vacuity: the set is held").isPresent();
        renameAway();

        boolean replaced = other.refresh();

        assertThat(replaced).as("the index snapshot was read and replaced").isTrue();
        assertThat(other.hasValidIdIndex(M384, tenant, a)).as("the index catalog is read: the id index is there").isTrue();
        assertThat(other.requiredSet(M384, tenant)).as("the set the engine held stands").isPresent();
        assertThat(other.requiredSet(M384, tenant).get().collectionIds()).containsExactly(a);
        assertThat(lines("event=pci_required_set_read_failed")).hasSize(1);
        assertThat(lines("event=pci_sweep_read_failed")).as("the read as a whole did not fail").isEmpty();
    }

    /** A first read that cannot read the table has the index snapshot and no sets (no_snapshot: the safe reading). */
    @Test
    void aFirstReadThatCannotReadTheTable_hasTheIndexSnapshot_andNoSets() throws Exception {
        String tenant = newTenant("m6first");
        long a = collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        reconcilerAt(s, clock).reconcileOnce();
        renameAway();

        var other = otherEngine(s, clock);
        assertThat(other.refresh()).isTrue();

        assertThat(other.hasValidIdIndex(M384, tenant, a)).isTrue();
        assertThat(other.requiredSet(M384, tenant)).isEmpty();
    }

    // ---- a failed publish --------------------------------------------------------------------------------------------

    /**
     * Review significant 5: a publish that fails is logged and never fails the pass: the builds landed, the pass ran to its end and its
     * time is recorded ({@code lastDdlPassAt}, which the pass's status and its gate 1 read).
     */
    @Test
    void aPublishFailure_doesNotFailThePass_andThePassIsStillRecorded() throws Exception {
        String tenant = newTenant("pubfail");
        long a = collection(tenant, name("a"), B + 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();
        var r = reconcilerAt(s, clock);
        assertThat(r.status().lastDdlPassAt()).as("non-vacuity: no pass yet").isNull();
        renameAway();

        var report = r.reconcileOnce();

        assertThat(report.ranToEnd()).isTrue();
        assertThat(validIdIndexed(tenant)).as("the pass's build landed").containsExactly(a);
        assertThat(lines("event=pci_required_set_publish_failed")).hasSize(1);
        assertThat(lines("event=pci_required_set_published")).isEmpty();
        assertThat(r.status().lastDdlPassAt()).as("the pass is recorded").isEqualTo(clock.instant());
    }

    // ---- nexus-w47y6.15 ----------------------------------------------------------------------------------------------

    /**
     * Bead .15: one line per leaf per pass names the counts of the collections that had no index when the pass counted them, so
     * Step 3b sizes from the engine's log. The built collection is on it (it had none when counted); a leaf with nothing to count logs nothing.
     */
    @Test
    void thePassLogsTheRowCountsOfTheCollectionsWithNoIndex_oneLinePerLeaf() throws Exception {
        String tenant = newTenant("unidx");
        collection(tenant, name("big"), B + 10);
        collection(tenant, name("tiny"), 10);
        gate2 = true;
        PciSettings s = settings(16);
        var clock = new PciReconcilerIntegrationTest.MutableClock();

        reconcilerAt(s, clock).reconcileOnce();

        var mine = lines("event=pci_unindexed_counts").stream().filter(l -> l.contains(" tenant=" + tenant + " ")).toList();
        assertThat(mine).as("one line for the leaf").hasSize(1);
        assertThat(mine.get(0)).contains(" collections=2 ").contains(" count_cap=" + (B + 1))
            .contains(name("big") + ":" + (B + 1)).contains(name("tiny") + ":10");

        appender.list.clear();
        clock.advance(PERIOD);
        reconcilerAt(s, clock).reconcileOnce();

        var again = lines("event=pci_unindexed_counts").stream().filter(l -> l.contains(" tenant=" + tenant + " ")).toList();
        assertThat(again).as("the second pass: the big one now has an index, only the tiny one is on the line").hasSize(1);
        assertThat(again.get(0)).contains(" collections=1 ").contains(name("tiny") + ":10").doesNotContain(name("big"));
    }
}
