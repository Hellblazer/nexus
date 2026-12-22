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
 * {@link PciRedRemedyFixtureSupport}). The default rebuilds at {@link PciRedRemedyPolicy}'s pair, (16,400), which the planner uses on this fixture's 8000 rows. The tests of the rollback mechanism pin
 * (32,200), a pair the planner skips there, because the mechanism only runs when the planner does not use the rebuilt index.
 */
@Tag("integration")
class PciRedRemedyRollbackIntegrationTest extends PciRedRemedyFixtureSupport {

    /**
     * The pair the planner skips on this fixture's 8000 rows (see {@link #STRONG}): the rollback tests pin it, because the rollback only
     * runs when the planner does not use the rebuilt index. It is not a pair the policy ships any more (nexus-w47y6.1): it is the pair the
     * policy shipped before pci-held-red, and the one a partial index over a quarter of a larger leaf skips as well.
     */
    static final PciRedRemedyPolicy.Choice SKIPPED_PAIR =
        new PciRedRemedyPolicy.Choice(Remedy.REBUILD, new PciCatalog.BuildParams(32, 200), PciRedRemedyPolicy.EXACT_ROUTE_MAX_ROWS);

    /** A pair the planner skips on this fixture that is not the policy's: the pair an earlier engine's policy could have been. */
    static final PciRedRemedyPolicy.Choice OLD_ENGINES_PAIR =
        new PciRedRemedyPolicy.Choice(Remedy.REBUILD, new PciCatalog.BuildParams(28, 200), PciRedRemedyPolicy.EXACT_ROUTE_MAX_ROWS);

    /**
     * The shipped default: no override, so {@link PciRedRemedyPolicy#REMEDY} is in force. An index that stays red after its REINDEX is
     * rebuilt once at the policy's (16,400). The planner uses a 16/400 graph on this fixture's 8000 rows (as it uses 16/150, see
     * {@link #STRONG}), so the re-measure reads a value and the rebuild stays: no rollback.
     */
    @Test
    void theShippedDefault_rebuildsOnceAt16And400_andTheCanaryMeasuresIt() throws Exception {
        var fx = new Fixture("default");
        assertThat(PciRedRemedyPolicy.current().remedy()).as("no override is set").isEqualTo(Remedy.REBUILD);
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isEqualTo(new PciCatalog.BuildParams(16, 400));
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.reindexOnRed();

        String rebuild = "event=pci_red_remedy remedy=rebuild index=" + fx.index;
        assertThat(appender.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(l -> l.startsWith(rebuild) && l.endsWith(" m=16 ef_construction=400")).count())
            .as("the remedy rebuilt this index once, at the policy's numbers").isEqualTo(1);
        assertThat(logged("pci_red_remedy remedy=rebuild")).as("and no other index").isEqualTo(1);
        assertThat(logged("event=pci_red_remedy_rollback index=" + fx.index)).as("the planner uses 16/400 here: no rollback").isZero();
        var after = fx.latest();
        assertThat(after.state()).as(PciCanary.line(after)).isEqualTo(State.GREEN);
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=400");
        assertThat(fx.anchor().buildParams()).as("the anchor records the remedy's pair").isEqualTo(new PciCatalog.BuildParams(16, 400));
        assertThat(fx.anchor().exactRoute()).as("REBUILD records no route").isNull();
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
     * (16,200), and the anchor keeps recording it. The legacy case is {@link #theRollback_rebuildsOnceAtThePinnedPair_andRollsBackWhenThePlannerSkipsIt}:
     * an index with no build in its anchor goes back to (16,64), never to the new build's pair.
     */
    @Test
    void aRollback_restoresANewBuildsOwnPair() throws Exception {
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
        assertThat(optionSet(fx.reloptions())).as("not (16,64)").containsExactlyInAnyOrder("m=16", "ef_construction=200");
        assertThat(fx.anchor().buildParams()).as("the new build is recorded again").isEqualTo(PciRedRemedy.NEW_BUILD);
        assertRolledBack(fx);
    }

    /**
     * Adoption reads the index's own reloptions (nexus-w47y6.1) and records the pair the index has: an index built WITH
     * (m=16, ef_construction=200) and found with no anchor is anchored {16,200}, legacy 16/64 or weaker records no field, and any other pair
     * (the unreleased first new build 16/128, an operator's 32/64, 16/100, 24/200, 32/200, 16/400) is recorded as it is, so
     * {@link PciRedRemedy#decide} judges the index by the pair it has and never rebuilds it at a lower m. Its {@code prior_build} is that
     * pair when it is not a build's own, so a rollback restores it and never rewrites it to 16/64; a build's pair has none.
     */
    @Test
    void adoptingAnIndexRecordsTheIndexsOwnPair_andARollbackRestoresIt() throws Exception {
        record Case(String tag, int m, int ef, PciCatalog.BuildParams recorded, boolean remedied) { }
        for (var c : java.util.List.of(
            new Case("adopt16x200", 16, 200, PciRedRemedy.NEW_BUILD, false),
            new Case("adopt24x200", 24, 200, new PciCatalog.BuildParams(24, 200), true),
            new Case("adopt32x200", 32, 200, new PciCatalog.BuildParams(32, 200), true),
            new Case("adopt128", 16, 128, new PciCatalog.BuildParams(16, 128), false),
            new Case("adopt64", 16, 64, null, false),
            new Case("adopt400", 16, 400, new PciCatalog.BuildParams(16, 400), true),
            new Case("adopt32x64", 32, 64, new PciCatalog.BuildParams(32, 64), true),
            new Case("adopt100", 16, 100, new PciCatalog.BuildParams(16, 100), true))) {
            var fx = new Fixture(c.tag());
            fx.buildIndex(c.m(), c.ef());
            fx.reconciler.reconcileOnce();
            fx.reconciler.reconcileOnce();
            var anchor = fx.anchor();
            assertThat(anchor.origin()).as(c.tag()).isEqualTo(PciCatalog.ORIGIN_ADOPTED);
            assertThat(anchor.buildParams()).as(c.tag()).isEqualTo(c.recorded());
            assertThat(PciRedRemedy.remedied(anchor)).as(c.tag()).isEqualTo(c.remedied());
            assertThat(anchor.priorBuild()).as(c.tag() + ": what a rollback restores")
                .isEqualTo(c.remedied() ? c.recorded() : null);
        }
    }

    /**
     * An index someone else built at an m above the policy's (32/200, adopted from its reloptions) that reads red is not rebuilt by the remedy:
     * not raised to 32/400 and not lowered to 16/400. It is held {@code rebuild_exhausted m=32 ef_construction=200}, as the released engine
     * holds it, and a day on nothing runs again. The index is built weak here so the canary reads red, and its anchor records 32/200 as an
     * adoption of a 32/200 index would.
     */
    @Test
    void aRedIndexAtAnMAboveThePolicys_isHeldRebuildExhausted_neverRebuilt() throws Exception {
        var fx = new Fixture("mabove");
        var seen = fx.scriptRebuilds(PciBuilderSession.DdlOutcome.INACTIVE, Set.of());
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reconciler.reconcileOnce();
        fx.reconciler.reconcileOnce();
        var adopted = fx.anchor();
        try (var pass = fx.openPass()) {
            assertThat(pass.write(fx.pciLeaf(), fx.pciIndex(), PciRedRemedy.stamped(adopted, new PciCatalog.BuildParams(32, 200)),
                adopted.relfilenode()).outcome()).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        assertThat(fx.measure().state()).isEqualTo(State.RED);

        fx.dayOn();
        fx.dayOn();

        assertThat(seen).as("the remedy built nothing: no 32/400, no 16/400").isEmpty();
        assertThat(fx.anchor().redUnfixed()).as("held").isNotNull();
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_exhausted m=32 ef_construction=200");
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(fx.anchor().priorBuild()).isEqualTo(new PciCatalog.BuildParams(32, 200));
        assertThat(fx.reconciler.reindexes()).as("only the red-canary REINDEX").isEqualTo(1);
    }

    /**
     * What a released engine's remedy left on a red index it rebuilt once at 16/200: the anchor says {16,200} and the hold says
     * {@code rebuild_exhausted m=16 ef_construction=200}. This engine reads 16/200 as a build's pair and has 16/400 to build, so the hold lifts once
     * and the remedy rebuilds the index at 16/400, which the planner uses and the canary reads green. Only the released hold is lifted: the
     * hold the 16/400 rebuild would write (when it stayed red) names 16/400 and stands.
     */
    @Test
    void aReleasedEnginesExhaustedHoldAt16And200_liftsOnce_andTheRemedyRebuildsAt16And400() throws Exception {
        var fx = new Fixture("releasedexhausted");
        // Any remedy pair that is no build's gets the index to the held state with a real red (the constructor refuses the released engine's own
        // 16/200); the anchor and the hold are then rewritten to what the released engine wrote.
        PciRedRemedyPolicy.overrideForTests(new PciRedRemedyPolicy.Choice(Remedy.REBUILD, new PciCatalog.BuildParams(16, 300),
            PciRedRemedyPolicy.EXACT_ROUTE_MAX_ROWS));
        var seen = new java.util.ArrayList<PciCatalog.BuildParams>();
        boolean[] released = {true};
        fx.reconciler.remedyRebuilderForTests((pass, leaf, index, params) -> {
            seen.add(params);
            // the released engine's rebuild left the index red; this engine's rebuild is a real one
            return pass.rebuildAt(leaf, index, released[0] ? new PciCatalog.BuildParams(WEAK_M, WEAK_EF_CONSTRUCTION) : params);
        });
        fx.buildIndex(WEAK_M, WEAK_EF_CONSTRUCTION);
        fx.reindexOnRed();
        assertThat(seen).hasSize(1);
        var held = fx.anchor();
        assertThat(held.redUnfixed()).isNotNull();
        var red = held.redUnfixed();
        try (var pass = fx.openPass()) {
            assertThat(pass.write(fx.pciLeaf(), fx.pciIndex(), held.withBuildParams(new PciCatalog.BuildParams(16, 200))
                .withRedUnfixed(new PciCatalog.RedUnfixed(red.at(), red.relfilenode(), red.rows(), red.queries(),
                    "rebuild_exhausted m=16 ef_construction=200", red.recall(), red.remedy())), held.relfilenode()).outcome())
                .isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        assertThat(fx.anchor().buildParams()).as("what the released engine recorded").isEqualTo(new PciCatalog.BuildParams(16, 200));
        assertThat(fx.anchor().redUnfixed().reason()).isEqualTo("rebuild_exhausted m=16 ef_construction=200");
        released[0] = false;
        PciRedRemedyPolicy.resetForTests();   // this engine's policy: 16/400
        fx.dayOn();

        assertThat(seen).as("the remedy ran once more, at the policy's pair").containsExactly(new PciCatalog.BuildParams(16, 300),
            new PciCatalog.BuildParams(16, 400));
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=400");
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(16, 400));
        assertThat(fx.anchor().redUnfixed()).as("cured: no hold").isNull();
        fx.dayOn();
        assertThat(seen).as("and only once").hasSize(2);
    }

    /**
     * A build's anchor records what the built index has, through the same rule as adoption: a {@code CREATE INDEX IF NOT EXISTS} that
     * found an old 16/64 index (or an operator's 24/200) and built nothing records that index's own pair, not a new build's.
     */
    @Test
    void aBuildsAnchorRecordsWhatTheIndexActuallyHas() throws Exception {
        for (boolean afterReindex : new boolean[] {false, true}) {
            for (var c : java.util.List.of(new int[] {24, 200}, new int[] {16, 128}, new int[] {16, 64}, new int[] {16, 200})) {
                var fx = new Fixture("buildanchor" + c[0] + "x" + c[1] + (afterReindex ? "r" : ""));
                fx.buildIndex(c[0], c[1]);
                // afterReindex with no earlier anchor in the ledger (the engine restarted, or the index was adopted nowhere yet): nothing to
                // carry, so the pair is read from the index and the build record survives
                try (var pass = fx.openPass()) {
                    assertThat(fx.reconciler.writeAnchor(pass, fx.pciLeaf(), DIM,
                        new PciReconcilePlanner.Build(fx.index, null, fx.collectionId), afterReindex)).isTrue();
                }
                assertThat(fx.anchor().origin()).isEqualTo(PciCatalog.ORIGIN_BUILT);
                var expected = c[0] == 16 && c[1] == 64 ? null : new PciCatalog.BuildParams(c[0], c[1]);
                assertThat(fx.anchor().buildParams()).as("m " + c[0] + " ef_construction " + c[1] + " afterReindex " + afterReindex)
                    .isEqualTo(expected);
            }
        }
    }

    /**
     * The retry of a rollback that did not land restores what the index was before the remedy, not 16/64: the index's reloptions then
     * hold the remedy's pair, so the anchor keeps the pair the remedy replaced ({@code prior_build}). A new build goes back to its own pair.
     */
    @Test
    void aRetriedRollback_restoresANewBuildsOwnPair() throws Exception {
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
        assertThat(optionSet(fx.reloptions())).containsExactlyInAnyOrder("m=16", "ef_construction=200");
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
     * An engine cut moves the policy's pair after a rollback failed at the old one: the index stands at (28,200), unused. The retry
     * fires although the anchor's build is no longer the policy's pair, names the pair it found (28,200) in the hold it writes, and
     * that hold, stale against the new policy, lifts: the next red-canary REINDEX runs the remedy once at the policy's (16,400).
     * (The old engine here is a pair the planner skips on this fixture, so its rollback is the one that failed.)
     */
    @Test
    void aPolicyMovedAfterAFailedRollback_retriesTheRollback_namesTheSkippedPair_andTheStaleHoldLiftsToTheNewPair() throws Exception {
        var fx = new Fixture("movedpair");
        PciRedRemedyPolicy.overrideForTests(OLD_ENGINES_PAIR);   // the old engine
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
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(28, 200));

        PciRedRemedyPolicy.resetForTests();   // the new engine: the shipped pair
        assertThat(PciRedRemedyPolicy.current().rebuildAt()).isEqualTo(new PciCatalog.BuildParams(16, 400));
        fx.dayOn();

        assertThat(logged("event=pci_red_remedy_rollback_retry index=" + fx.index)).as("the owed rollback ran").isEqualTo(1);
        assertThat(seen).hasSize(3);
        assertThat(seen.get(2)).isEqualTo(PciRedRemedy.LEGACY_BUILD);
        var held = fx.anchor().redUnfixed();
        assertThat(held).as("red after the rollback: held").isNotNull();
        assertThat(held.reason()).as("names the pair the planner skipped, not the policy's").isEqualTo("rebuild_unused_rolled_back m=28 ef_construction=200");

        fx.dayOn();

        assertThat(seen.size()).as("the stale hold lifted: one more rebuild, at the policy's pair, which the planner uses here: no rollback").isEqualTo(4);
        assertThat(seen.get(3)).as("at the policy's pair").isEqualTo(new PciCatalog.BuildParams(16, 400));
        assertThat(fx.anchor().buildParams()).isEqualTo(new PciCatalog.BuildParams(16, 400));
        var after = fx.latest();
        assertThat(after.state()).as("measured, not unused: " + PciCanary.line(after)).isNotEqualTo(State.UNMEASURED);

        fx.dayOn();
        fx.dayOn();

        assertThat(seen).as("it ends: a further day brings no further rebuild").hasSize(4);
    }
}
