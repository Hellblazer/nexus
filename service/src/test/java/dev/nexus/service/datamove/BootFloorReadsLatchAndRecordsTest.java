// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.util.List;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, design section 6 B3 requirement 3): the boot floor reads the gate 3 latch and the move and changeset
 * records (the drop move's {@code completed_at}, every P3.5b changeset applied, the id readers present), never a live gate. After P4.1's drops
 * the live gates are not the floor's to read: they can read false for a reason that has nothing to do with whether the engine may serve (a gate
 * that fell back after it held), and the latch is the sticky record that they held. Hermetic: a scripted reader, no database.
 */
class BootFloorReadsLatchAndRecordsTest {

    private static final class Scripted implements CompletionBootWork.Reader {
        volatile CompletionCheck.Result next;

        @Override
        public CompletionCheck.Result read() {
            return next;
        }

        @Override
        public void abort() { }

        @Override
        public void close() { }
    }

    private static CompletionCheck.Result result(boolean gate1, boolean gate2, boolean gate3, boolean latched, CompletionCheck.RenameState rename) {
        return new CompletionCheck.Result(gate1, gate2, gate3, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, latched, false, false, rename);
    }

    private static CompletionBootWork published(CompletionCheck.Result r) {
        var reader = new Scripted();
        reader.next = r;
        var work = new CompletionBootWork(new BootWorkRegistry(Clock.systemUTC()), reader, Clock.systemUTC(), Runnable::run);
        work.publish();
        return work;
    }

    private static final CompletionCheck.RenameState RECORDS_COMPLETE = new CompletionCheck.RenameState(true, 3, List.of());

    @Test
    void theFloorHoldsOnTheLatchAndTheRecords_whateverEveryLiveGateSays() {
        var work = published(result(false, false, false, true, RECORDS_COMPLETE));

        assertThat(work.latest().gate1() || work.latest().gate2() || work.latest().gate3())
            .as("non-vacuity: every live gate reads false in this sample").isFalse();
        assertThat(work.bootFloor().held()).as("the latch and the records hold, so the floor holds").isTrue();
    }

    @Test
    void aLiveGate3WithoutTheLatchDoesNotLiftTheFloor() {
        var work = published(result(true, true, true, false, RECORDS_COMPLETE));

        assertThat(work.bootFloor().held()).as("gate 3 holds now but has not latched: the floor reads the latch").isFalse();
        assertThat(work.bootFloor().missing()).contains(BootFloor.GATE3_LATCH);
    }

    @Test
    void theRecordsMatterToo_theLatchAloneDoesNotLiftIt() {
        var work = published(result(true, true, true, true, new CompletionCheck.RenameState(false, 3, List.of())));

        assertThat(work.bootFloor().held()).as("latched, but the name-key drop move has no completed_at").isFalse();
        assertThat(work.bootFloor().missing()).doesNotContain(BootFloor.GATE3_LATCH);
    }
}
