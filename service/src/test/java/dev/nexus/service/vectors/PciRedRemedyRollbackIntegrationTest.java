// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.spi.ILoggingEvent;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciRedRemedyPolicy.Remedy;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-enew7 step 2, the shipped default and the rollback, against a real PostgreSQL (the fixture is
 * {@link PciRedRemedyFixtureSupport}). The default rebuilds at {@link PciRedRemedyPolicy}'s pair. The tests of the rollback mechanism pin
 * (32,200), a pair the planner skips on this fixture's 8000 rows, because the mechanism only runs when the planner does not use the
 * rebuilt index.
 */
@Tag("integration")
class PciRedRemedyRollbackIntegrationTest extends PciRedRemedyFixtureSupport {

    /**
     * The pair the planner skips on this fixture's 8000 rows (see {@link #STRONG}): the rollback tests pin it, because the rollback only
     * runs when the planner does not use the rebuilt index. It is the pair the policy shipped before pci-held-red, and the one a
     * partial index over a quarter of a larger leaf skips as well.
     */
    static final PciRedRemedyPolicy.Choice SKIPPED_PAIR =
        new PciRedRemedyPolicy.Choice(Remedy.REBUILD, new PciCatalog.BuildParams(32, 200), PciRedRemedyPolicy.EXACT_ROUTE_MAX_ROWS);

    /**
     * The shipped default: no override, so {@link PciRedRemedyPolicy#REMEDY} is in force. An index that stays red after its REINDEX is
     * rebuilt once at the policy's (16,200). On this fixture's 8000 rows the planner uses a 16/200 graph (every m=16 pair is used, see
     * {@link #STRONG}), so the re-measure reads a verdict and no rollback runs: green is cured with the pair in the anchor, red is held
     * as {@code rebuild_exhausted}. Two REINDEXes are counted, the red-canary one and the rebuild.
     */
    @Test
    void theShippedDefault_rebuildsOnceAt16And200_andTheCanaryMeasuresIt() throws Exception {
        var fx = new Fixture("default");
        assertThat(PciRedRemedyPolicy.current().remedy()).as("no override is set").isEqualTo(Remedy.REBUILD);
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.reindexOnRed();

        String rebuild = "event=pci_red_remedy remedy=rebuild index=" + fx.index;
        assertThat(appender.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(l -> l.startsWith(rebuild) && l.endsWith(" m=16 ef_construction=200")).count())
            .as("the remedy rebuilt this index once, at the policy's numbers").isEqualTo(1);
        assertThat(logged("pci_red_remedy remedy=rebuild")).as("and no other index").isEqualTo(1);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).as("the planner uses 16/200: no rollback").isZero();
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=200");
        var anchor = fx.anchor();
        assertThat(anchor.buildParams()).as("the anchor says what the index is").isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(anchor.exactRoute()).as("REBUILD records no route").isNull();
        var latest = fx.latest();
        assertThat(latest.state()).as(PciCanary.line(latest)).isIn(State.GREEN, State.RED);
        if (latest.state() == State.RED) {
            assertThat(anchor.redUnfixed().reason()).isEqualTo("rebuild_exhausted m=16 ef_construction=200");
        } else {
            assertThat(anchor.redUnfixed()).as("green: cured, nothing held").isNull();
        }
        assertThat(fx.reconciler.reindexes()).as("the red-canary REINDEX and the rebuild").isEqualTo(2);
        assertThat(fx.reconciler.maintenance().lastReindexAt()).isEqualTo(fx.clock.instant());
    }

    /**
     * The rollback when the planner skips the rebuilt pair (pinned (32,200), see {@link #SKIPPED_PAIR}): the re-measure reads
     * {@code unmeasured index_not_used} and the rebuild is rolled back to the build's own (16,64), which on this fixture usually reads
     * green (cured, nothing held) and was red in one run observed (held with the reason). Three REINDEXes are counted: the red-canary
     * one, the rebuild, the rollback.
     */
    @Test
    void theRollback_rebuildsOnceAtThePinnedPair_andRollsBackWhenThePlannerSkipsIt() throws Exception {
        var fx = new Fixture("skipped");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.reindexOnRed();

        String rebuild = "event=pci_red_remedy remedy=rebuild index=" + fx.index;
        assertThat(appender.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(l -> l.startsWith(rebuild) && l.endsWith(" m=32 ef_construction=200")).count())
            .as("the remedy rebuilt this index once, at the pinned numbers").isEqualTo(1);
        assertThat(logged("pci_red_remedy remedy=rebuild")).as("and no other index").isEqualTo(1);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).as("the planner skipped it: rolled back once").isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).as("back at the build's own numbers").containsExactlyInAnyOrder("m=16", "ef_construction=64");
        var anchor = fx.anchor();
        assertThat(anchor.buildParams()).as("the anchor records no build: the rollback restored what it had").isNull();
        assertThat(anchor.origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
        assertThat(anchor.exactRoute()).as("REBUILD records no route").isNull();
        assertRolledBackAndMeasured(fx);   // (16,64) usually reads green here: cured, nothing held; a red build is held
        assertThat(logged("pci_red_remedied remedy=rebuild_rolled_back")).isEqualTo(fx.latest().state() == State.GREEN ? 1 : 0);

        // maintenance.reindexes and last_reindex_at count every REINDEX the engine finished: the red-canary one, the rebuild, the rollback
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
        var status = fx.reconciler.maintenance();
        assertThat(status.reindexes()).isEqualTo(3);
        assertThat(status.lastReindexAt()).isEqualTo(fx.clock.instant());
    }

    /**
     * The rollback where the earlier parameters are still red, as production's (16,64) is: the index ends held as
     * {@code red_unfixed} with the reason, and a later pass does not rebuild it again ("once"). The seam makes the rollback's own
     * rebuild land on the weak parameters the fixture's red comes from.
     */
    @Test
    void aRollbackThatLeavesItRed_holdsTheIndexWithTheReason_andTheRemedyDoesNotRunAgain() throws Exception {
        var fx = new Fixture("rollbackred");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> calls[0]++ == 0
            ? pass.rebuildAt(leaf, index, params)
            : pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION)));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(calls[0]).as("the rebuild and the rollback").isEqualTo(2);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=" + WEAK_M, "ef_construction=" + WEAK_EF_CONSTRUCTION);
        var anchor = fx.anchor();
        assertThat(anchor.redUnfixed()).as("the index ends held").isNotNull();
        assertThat(anchor.redUnfixed().reason()).isEqualTo("rebuild_unused_rolled_back m=32 ef_construction=200");
        assertThat(anchor.buildParams()).isNull();
        assertThat(fx.reconciler.reindexes()).as("the red-canary REINDEX, the rebuild, the rollback").isEqualTo(3);

        // "once": a day on, the hold keeps the same index, the same red queries and the same size from being rebuilt again
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(calls[0]).as("no second rebuild").isEqualTo(2);
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_unused_rolled_back m=32 ef_construction=200");
    }

    /**
     * A rollback that loses to a lock leaves the index at the numbers the planner skips, and the hold says so. Nothing else would put it
     * back (its canary reads unmeasured, never red), so a day on the engine retries the rollback with no REINDEX first, at the build's
     * own numbers, and the index is green again and counted once more.
     */
    @Test
    void aRollbackThatCannotRun_leavesTheIndexRebuilt_holdsItWithTheOutcome_andIsRetriedADayLater() throws Exception {
        var fx = new Fixture("rollbackbusy");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.BUSY, Set.of(1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);

        fx.reindexOnRed();

        assertThat(seen).as("the rebuild and one rollback attempt").hasSize(2);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=32", "ef_construction=200");
        assertThat(logged("event=pci_red_remedy_rollback_failed index=" + fx.index)).isEqualTo(1);
        assertThat(fx.anchor().redUnfixed()).isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_unused_rollback_busy");
        assertThat(fx.anchor().buildParams()).as("the anchor says what the index is").isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(fx.reconciler.reindexes()).as("the red-canary REINDEX and the rebuild").isEqualTo(2);
        assertThat(fx.latest().reason()).as("the canary reads it unused, not red").isEqualTo("index_not_used");

        fx.clock.advance(Duration.ofHours(1));
        fx.reconciler.reconcileOnce();
        assertThat(seen).as("the 24 hour floor holds the retry").hasSize(2);

        fx.dayOn();

        assertThat(logged("event=pci_red_remedy_rollback_retry index=" + fx.index)).isEqualTo(1);
        assertThat(seen).as("one more rebuild: the rollback").hasSize(3);
        assertThat(seen.get(2)).as("at the build's own numbers").isEqualTo(PciRedRemedy.LEGACY_BUILD);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=64");
        assertThat(fx.anchor().buildParams()).as("the anchor records no build again").isNull();
        assertRolledBackAndMeasured(fx);   // the planner uses it now; a green read ends the failed rollback's hold
        assertThat(fx.reconciler.reindexes()).as("the retry's REINDEX counts").isEqualTo(3);

        fx.dayOn();
        assertThat(seen).as("it does not loop").hasSize(3);
    }

    /**
     * A rollback that keeps failing is tried once a day, not once a pass: each attempt, landed or not, restarts the red-canary
     * floor. Whether the failed attempt's ALTER landed before its REINDEX ended does not matter to the retry, which runs both
     * statements again.
     */
    @Test
    void aRollbackThatKeepsFailing_isRetriedOncePerDay_untilItLands() throws Exception {
        var fx = new Fixture("rollbackagain");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.CONNECTION_LOST, Set.of(1, 2));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(seen).hasSize(2);

        fx.dayOn();
        assertThat(seen).as("the first retry fails too").hasSize(3);
        fx.clock.advance(Duration.ofHours(1));
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        assertThat(seen).as("not again within the day, though it failed").hasSize(3);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=32", "ef_construction=200");

        fx.dayOn();
        assertThat(seen).as("the next day it lands").hasSize(4);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=64");
        assertRolledBackAndMeasured(fx);
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
    }

    /**
     * A pass that ended during the rollback writes no hold either (nothing is live to write it). The retry does not read the hold,
     * so an index with none is retried all the same.
     */
    @Test
    void aRollbackThatLeftNoHold_isRetriedAllTheSame() throws Exception {
        var fx = new Fixture("rollbacknohold");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.INACTIVE, Set.of(1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(seen).hasSize(2);
        try (var pass = fx.openPass()) {
            assertThat(fx.reconciler.ledger.clearRedUnfixed(pass, fx.pciLeaf(), fx.pciIndex())).as("the hold written is removed").isTrue();
        }
        assertThat(fx.anchor().redUnfixed()).as("as a dead pass leaves it: none").isNull();
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(32, 200));

        fx.dayOn();

        assertThat(seen).hasSize(3);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=64");
        assertThat(fx.anchor().buildParams()).isNull();
        assertRolledBackAndMeasured(fx);
    }

    /**
     * The rollback restores what the anchor says the index had before the rebuild, not the build's own numbers: an index an earlier
     * remedy run had put at (16,150) goes back to (16,150), and the anchor keeps recording it.
     */
    @Test
    void aRollback_restoresTheAnchorsEarlierBuild_notTheDefaults() throws Exception {
        var fx = new Fixture("rollbackprior");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.BUSY, Set.of());
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        var adopted = fx.anchor();
        try (var pass = fx.openPass()) {
            assertThat(pass.write(fx.pciLeaf(), fx.pciIndex(), adopted.withBuildParams(STRONG), adopted.relfilenode()).outcome())
                .isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        assertThat(fx.anchor().buildParams()).as("the anchor records the earlier remedy's build").isEqualTo(STRONG);

        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();

        assertThat(seen).as("the rebuild at the target, then the rollback").containsExactly(new PciCatalog.BuildParams(32, 200), STRONG);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).isEqualTo(1);
        assertThat(optionSet(fx.reloptions())).as("not (16,64)").containsExactlyInAnyOrder("m=16", "ef_construction=150");
        assertThat(fx.anchor().buildParams()).as("the earlier build is recorded again").isEqualTo(STRONG);
        assertRolledBackAndMeasured(fx);
    }

    /**
     * A new build records its own pair (nexus-w47y6.1), so a rollback after the remedy's rebuild puts the index back at that pair,
     * (16,128), and the anchor keeps recording it. The legacy case is {@link #theRollback_rebuildsOnceAtThePinnedPair_andRollsBackWhenThePlannerSkipsIt}:
     * an index with no build in its anchor goes back to (16,64), never to the new build's 128.
     */
    @Test
    void aRollback_restoresANewBuildsOwn128() throws Exception {
        var fx = new Fixture("rollbacknewbuild");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.BUSY, Set.of());
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        var adopted = fx.anchor();
        try (var pass = fx.openPass()) {
            assertThat(pass.write(fx.pciLeaf(), fx.pciIndex(), adopted.withBuildParams(PciRedRemedy.NEW_BUILD), adopted.relfilenode()).outcome())
                .isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        assertThat(fx.anchor().buildParams()).as("the anchor records a new build's pair").isEqualTo(PciRedRemedy.NEW_BUILD);

        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();

        assertThat(seen).as("the first remedy at the target, then the rollback to the new build's pair")
            .containsExactly(new PciCatalog.BuildParams(32, 200), PciRedRemedy.NEW_BUILD);
        assertThat(optionSet(fx.reloptions())).as("not (16,64)").containsExactlyInAnyOrder("m=16", "ef_construction=128");
        assertThat(fx.anchor().buildParams()).as("the new build is recorded again").isEqualTo(PciRedRemedy.NEW_BUILD);
        assertRolledBackAndMeasured(fx);
    }

    /**
     * Adoption reads the index's own reloptions (nexus-w47y6.1) and records only the pair the engine itself builds: an index built WITH
     * (m=16, ef_construction=128) and found with no anchor is anchored {16,128}. Every other pair records nothing (legacy 16/64, weaker,
     * or an operator's 32/64, 16/100, 16/200): such an index is not the remedy's, so it is owed no rollback and a retried rollback never
     * rewrites it to 16/64.
     */
    @Test
    void adoptingAnIndexRecordsOnlyTheNewBuildsPair() throws Exception {
        record Case(String tag, int m, int ef, PciCatalog.BuildParams recorded) { }
        for (var c : java.util.List.of(
            new Case("adopt128", 16, 128, PciRedRemedy.NEW_BUILD),
            new Case("adopt64", 16, 64, null),
            new Case("adopt200", 16, 200, null),
            new Case("adopt32x64", 32, 64, null),
            new Case("adopt100", 16, 100, null))) {
            var fx = new Fixture(c.tag());
            fx.buildIndex(c.m(), c.ef());
            fx.reconciler.reconcileOnce();
            fx.reconciler.reconcileOnce();
            var anchor = fx.anchor();
            assertThat(anchor.origin()).as(c.tag()).isEqualTo(PciCatalog.ORIGIN_ADOPTED);
            assertThat(anchor.buildParams()).as(c.tag()).isEqualTo(c.recorded());
            assertThat(PciRedRemedy.remedied(anchor)).as(c.tag() + " is not the remedy's").isFalse();
        }
    }

    /**
     * A build's anchor records what the built index has, through the same rule as adoption: a {@code CREATE INDEX IF NOT EXISTS} that
     * found an old 16/64 index (or an operator's 16/200) and built nothing must not stamp it as a new build.
     */
    @Test
    void aBuildsAnchorRecordsWhatTheIndexActuallyHas() throws Exception {
        for (var c : java.util.List.of(new int[] {16, 128}, new int[] {16, 64}, new int[] {16, 200})) {
            var fx = new Fixture("buildanchor" + c[1]);
            fx.buildIndex(c[0], c[1]);
            try (var pass = fx.openPass()) {
                assertThat(fx.reconciler.writeAnchor(pass, fx.pciLeaf(), DIM,
                    new PciReconcilePlanner.Build(fx.index, null, fx.collectionId), false)).isTrue();
            }
            assertThat(fx.anchor().origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
            assertThat(fx.anchor().buildParams()).as("ef_construction " + c[1])
                .isEqualTo(c[1] == 128 ? PciRedRemedy.NEW_BUILD : null);
        }
    }

    /**
     * The retry of a rollback that did not land restores what the index was before the remedy, not 16/64: the index's reloptions then
     * hold the remedy's pair, so the anchor keeps the pair the remedy replaced ({@code prior_build}). A new build goes back to 128.
     */
    @Test
    void aRetriedRollback_restoresANewBuildsOwn128() throws Exception {
        var fx = new Fixture("retrynewbuild");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.INACTIVE, Set.of(1));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        var adopted = fx.anchor();
        try (var pass = fx.openPass()) {
            assertThat(pass.write(fx.pciLeaf(), fx.pciIndex(), adopted.withBuildParams(PciRedRemedy.NEW_BUILD), adopted.relfilenode()).outcome())
                .isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        fx.clock.advance(Duration.ofHours(25));
        fx.reconciler.reconcileOnce();
        assertThat(seen).as("the rebuild landed, the rollback did not").hasSize(2);
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(fx.anchor().priorBuild()).as("the anchor keeps what the remedy replaced").isEqualTo(PciRedRemedy.NEW_BUILD);
        try (var pass = fx.openPass()) {
            fx.reconciler.ledger.clearRedUnfixed(pass, fx.pciLeaf(), fx.pciIndex());
        }

        fx.dayOn();

        assertThat(seen).hasSize(3);
        assertThat(seen.get(2)).as("the retry restores the new build's pair").isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=128");
        assertThat(fx.anchor().buildParams()).isEqualTo(PciRedRemedy.NEW_BUILD);
        assertThat(fx.anchor().priorBuild()).as("restored: nothing to keep").isNull();
    }

    /**
     * A hold recorded by a rollback lifts on growth, not on a new red query: the planner skipping the remedy's index is a fact
     * about the size. The red set changes here (a different ring, and the index stays red), yet the remedy does not run again.
     */
    @Test
    void aRolledBackHold_doesNotLiftWhenTheRedSetChanges_soTheRemedyDoesNotRunAgain() throws Exception {
        var fx = new Fixture("rollbacknewred");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);
        int[] calls = {0};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> calls[0]++ == 0
            ? pass.rebuildAt(leaf, index, params)
            : pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION)));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        var held = fx.anchor().redUnfixed();
        assertThat(held).isNotNull();
        assertThat(held.reason()).startsWith(PciRedRemedy.ROLLED_BACK);
        assertThat(calls[0]).isEqualTo(2);

        fx.swapRing(6);
        fx.dayOn();
        fx.dayOn();

        var now = fx.latest();
        assertThat(now.state()).as("still red, on the new ring: " + PciCanary.line(now)).isEqualTo(State.RED);
        assertThat(held.queries().containsAll(PciQueryRing.queryIds(now.redQueries())))
            .as("the red set is not one the hold lists (else this test shows nothing)").isFalse();
        assertThat(calls[0]).as("no second rebuild: a new red query does not lift the hold").isEqualTo(2);
        assertThat(fx.reconciler.reindexes()).isEqualTo(3);
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo(held.reason());
    }

    /**
     * An engine cut moves the policy's pair after a rollback failed at the old one: the index stands at (32,200), unused. The retry
     * fires although the anchor's build is no longer the policy's pair, names the pair it found (32,200) in the hold it writes, and
     * that hold, stale against the new policy, lifts: the next red-canary REINDEX runs the remedy once at the policy's (16,200).
     */
    @Test
    void aPolicyMovedAfterAFailedRollback_retriesTheRollback_namesTheSkippedPair_andTheStaleHoldLiftsToTheNewPair() throws Exception {
        var fx = new Fixture("movedpair");
        PciRedRemedyPolicy.overrideForTests(SKIPPED_PAIR);   // the old engine
        var seen = new java.util.ArrayList<PciCatalog.BuildParams>();
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> {
            int n = seen.size();
            seen.add(params);
            return switch (n) {
                case 1 -> PciBuilderSession.DdlOutcome.BUSY;   // the old engine's rollback does not land
                case 2 -> pass.rebuildAt(leaf, index, new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION));   // the retry's: still red
                default -> pass.rebuildAt(leaf, index, params);
            };
        });
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(seen).as("the rebuild and the rollback that did not land").hasSize(2);
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(32, 200));

        PciRedRemedyPolicy.resetForTests();   // the new engine: the shipped pair
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isEqualTo(new PciCatalog.BuildParams(16, 200));
        fx.dayOn();

        assertThat(logged("event=pci_red_remedy_rollback_retry index=" + fx.index)).as("the owed rollback ran").isEqualTo(1);
        assertThat(seen).hasSize(3);
        assertThat(seen.get(2)).isEqualTo(PciRedRemedy.LEGACY_BUILD);
        var held = fx.anchor().redUnfixed();
        assertThat(held).as("red after the rollback: held").isNotNull();
        assertThat(held.reason()).as("names the pair the planner skipped, not the policy's").isEqualTo("rebuild_unused_rolled_back m=32 ef_construction=200");

        fx.dayOn();

        assertThat(seen).as("the stale hold lifted: one more rebuild").hasSize(4);
        assertThat(seen.get(3)).as("at the policy's pair").isEqualTo(new PciCatalog.BuildParams(16, 200));

        fx.dayOn();
        fx.dayOn();

        assertThat(seen).as("it ends: a further day brings no further rebuild").hasSize(4);
    }
}
