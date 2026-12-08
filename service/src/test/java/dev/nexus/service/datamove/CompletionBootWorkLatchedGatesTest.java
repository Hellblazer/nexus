// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.util.List;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, design section 6 B3 requirement 4 and the build constant): the passes whose work gates 1 and 2 wait on
 * (the leaf index pass, the id unique-index pass, the reconciler's id builds) read "the gate holds now, or gate 3 has latched". The latch is
 * written only after gate 3 held, which implies gates 1 and 2 did, and it is sticky, so a live gate that falls afterwards (every boot after P4.1's
 * drops, when a sample cannot read a label) never stops an id build. Hermetic: a scripted reader, no database.
 */
class CompletionBootWorkLatchedGatesTest {

    private static final class Scripted implements CompletionBootWork.Reader {
        volatile CompletionCheck.Result next;

        @Override
        public CompletionCheck.Result read() {
            if (next == null) {
                throw new IllegalStateException("the database cannot answer");
            }
            return next;
        }

        @Override
        public void abort() { }

        @Override
        public void close() { }
    }

    private static CompletionCheck.Result result(boolean gate1, boolean gate2, boolean latched) {
        return new CompletionCheck.Result(gate1, gate2, false, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, latched, false, false, CompletionCheck.RenameState.NOT_READ);
    }

    private static CompletionBootWork work(Scripted reader) {
        return new CompletionBootWork(new BootWorkRegistry(Clock.systemUTC()), reader, Clock.systemUTC(), Runnable::run);
    }

    @Test
    void beforeAnySampleAndBeforeTheLatchNeitherGateHolds() {
        var work = work(new Scripted());

        assertThat(work.latest()).as("non-vacuity: nothing was sampled").isNull();
        assertThat(work.gate1HoldsOrLatched()).isFalse();
        assertThat(work.gate2HoldsOrLatched()).isFalse();
    }

    @Test
    void beforeTheLatchTheLiveGateIsRead() {
        var reader = new Scripted();
        var work = work(reader);

        reader.next = result(true, false, false);
        work.publish();
        assertThat(work.gate1HoldsOrLatched()).as("gate 1 holds now").isTrue();
        assertThat(work.gate2HoldsOrLatched()).as("gate 2 does not").isFalse();

        reader.next = result(true, true, false);
        work.publish();
        assertThat(work.gate2HoldsOrLatched()).isTrue();

        reader.next = result(false, false, false);
        work.publish();
        assertThat(work.gate1HoldsOrLatched()).as("a live gate that falls before the latch closes the pass, as it always did").isFalse();
        assertThat(work.gate2HoldsOrLatched()).isFalse();
    }

    @Test
    void onceGate3HasLatchedBothHold_whateverTheLiveGatesSayAfterwards_andStayHeldThroughAnUnreadableSample() {
        var reader = new Scripted();
        var work = work(reader);

        reader.next = result(false, false, true);
        work.publish();
        assertThat(work.latest().gate1() || work.latest().gate2()).as("non-vacuity: both live gates read false").isFalse();
        assertThat(work.gate1HoldsOrLatched()).as("gate 3 has latched: gate 1 held").isTrue();
        assertThat(work.gate2HoldsOrLatched()).as("and gate 2").isTrue();

        reader.next = null;   // the next sample cannot be read at all
        assertThat(work.publish()).isEqualTo(-1);
        assertThat(work.gate1HoldsOrLatched()).as("sticky: the latch does not go back").isTrue();
        assertThat(work.gate2HoldsOrLatched()).isTrue();
    }

    @Test
    void theBuildConstantP41DropPassChecksIsAConstantReadThroughPresent() throws Exception {
        // The value is the merge commit's to set (it flips once every stage B package has landed); this holds whichever it is.
        assertThat(NamePathRetired.present()).as("present() answers the constant").isEqualTo(NamePathRetired.PRESENT);
        String src = Files.readString(Path.of("src/main/java/dev/nexus/service/datamove/NamePathRetired.java"));
        assertThat(src).as("a compile-time constant, read through present() so no caller holds an inlined copy")
            .containsPattern("public static final boolean PRESENT = (true|false);").contains("return PRESENT;");
    }
}
