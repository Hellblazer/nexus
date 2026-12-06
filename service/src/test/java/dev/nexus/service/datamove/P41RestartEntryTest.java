// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.datamove.CompletionCheck.P41Restart;
import dev.nexus.service.datamove.CompletionCheck.RenameState;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, Phase D, design step 3; bob T15): once the drop move has completed, the {@code rdr229-restart} entry of {@code boot_work}
 * asks for one restart and names the P4.1 changesets that wait for it, and it leaves the list when they have applied. Hermetic: a scripted reader, as
 * {@code CompletionBootWorkReadinessTest}. The database half (the read of {@code databasechangelog} and the drop move's completion) is
 * {@link P41RestartIntegrationTest}.
 */
class P41RestartEntryTest {

    private static CompletionCheck.Result result(RenameState rename) {
        return new CompletionCheck.Result(true, true, true, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, true, false, false, rename);
    }

    private static RenameState p35bApplied(P41Restart p41) {
        return new RenameState(true, 3, List.of(), false, p41);
    }

    private static final class Scripted implements CompletionBootWork.Reader {
        final AtomicReference<CompletionCheck.Result> next = new AtomicReference<>();

        @Override
        public CompletionCheck.Result read() {
            return next.get();
        }

        @Override
        public void abort() { }

        @Override
        public void close() { }
    }

    private final BootWorkRegistry registry = new BootWorkRegistry(Clock.systemUTC());
    private final Scripted reader = new Scripted();
    private final CompletionBootWork work = new CompletionBootWork(registry, reader, Clock.systemUTC(), Runnable::run);

    private BootWorkRegistry.Entry restartEntry() {
        return registry.snapshot().stream().filter(e -> CompletionBootWork.RESTART_ENTRY_ID.equals(e.id())).findFirst().orElse(null);
    }

    private void sample(RenameState rename) {
        reader.next.set(result(rename));
        assertThat(work.publish()).as("the scripted read answered").isNotNegative();
    }

    @Test
    void afterTheDropMove_theEntryAsksForOneRestart_namingTheChangesetsThatWaitForIt() {
        sample(p35bApplied(new P41Restart(true, 3, List.of("catalog-060-1", "catalog-060-2"))));

        var entry = restartEntry();
        assertThat(entry).as("the entry exists once the move has completed and a listed changeset has not applied").isNotNull();
        assertThat(entry.what()).startsWith("restart the engine once:");   // the client renders what follows the first colon (progress/boot_work.py)
        assertThat(entry.what()).contains("P4.1").contains("catalog-060-1").contains("catalog-060-2").contains("2 of 3");
        assertThat(entry.safeToStop()).as("a restart loses nothing: the entry is not work, and nx upgrade's idle rules skip it by id").isTrue();
    }

    @Test
    void oneRestartApplyingThem_clearsTheEntry() {
        sample(p35bApplied(new P41Restart(true, 3, List.of("a", "b", "c"))));
        assertThat(restartEntry()).isNotNull();

        sample(p35bApplied(new P41Restart(true, 3, List.of("c"))));
        assertThat(restartEntry().what()).as("the entry follows the sample: one left").contains("1 of 3").contains("c");

        sample(p35bApplied(new P41Restart(true, 3, List.of())));
        assertThat(restartEntry()).as("every listed changeset applied: the restart ran, the entry is gone").isNull();
    }

    @Test
    void beforeTheDropMoveCompletes_noRestartIsAsked_theChangesetsCannotApplyYet() {
        sample(p35bApplied(new P41Restart(false, 3, List.of("a", "b", "c"))));

        assertThat(restartEntry()).as("a restart before the move applies nothing: each changeset waits on the move's completed_at").isNull();
    }

    @Test
    void anEmptyList_asksForNothing() {
        sample(p35bApplied(new P41Restart(true, 0, List.of())));

        assertThat(restartEntry()).as("a store with no such changeset has nothing pending").isNull();
        sample(p35bApplied(P41Restart.NONE));
        assertThat(restartEntry()).isNull();
    }

    @Test
    void anUnreadableRenameState_doesNotAskForARestart() {
        sample(new RenameState(false, 0, List.of(), true, new P41Restart(true, 2, List.of("a", "b"))));

        assertThat(restartEntry()).as("a sample that could not be read says nothing about what is pending").isNull();
    }

    @Test
    void theP35bRestartKeepsItsOwnText_whenBothArePending() {
        sample(new RenameState(true, 3, List.of("vectors-075-1"), false, new P41Restart(true, 2, List.of("a"))));

        assertThat(restartEntry().what()).as("P3.5b's changesets come first: the rename waits for them").contains("P3.5b").doesNotContain("P4.1");
    }

    @Test
    void aLongListNamesTheFirstEightAndCountsTheRest() {
        List<String> ids = new ArrayList<>();
        for (int i = 1; i <= 12; i++) {
            ids.add(String.format("catalog-%03d-1", 50 + i));
        }
        sample(p35bApplied(new P41Restart(true, 12, ids)));

        String what = restartEntry().what();
        assertThat(what).contains("12 of 12").contains(ids.get(0)).contains(ids.get(7)).doesNotContain(ids.get(8)).contains("and 4 more");
    }

    @Test
    void theShippedListResourceExists_andEveryIdInItIsShapedLikeAChangesetId() {
        assertThat(P41RestartChangesets.RESOURCE).isEqualTo("db/rdr229/p41-restart-changesets.txt");
        assertThat(P41RestartChangesets.class.getClassLoader().getResource(P41RestartChangesets.RESOURCE)).as("the resource ships").isNotNull();
        // this checks the SHAPE of an id only; that each id is a changeset (and the converse) is P41RestartListDerivedTest's
        assertThat(P41RestartChangesets.fromResource()).as("its authors (Phase E and F) add their ids; none are listed before they exist")
            .allSatisfy(id -> assertThat(id).matches("[a-z0-9]+(-[a-z0-9_]+)+"));   // a step-4 id ends in its table name: rdr229-p41-step4-document_aspects
    }
}
