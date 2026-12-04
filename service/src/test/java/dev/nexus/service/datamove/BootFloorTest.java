// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.util.List;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicReference;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34): the boot floor. The engine serves collection-scoped routes only once gate 3 has latched, the name-key drop
 * move has {@code completed_at} and every P3.5b changeset has applied; until then it names what is missing. The floor reads the completion check's
 * latest sample, so it lifts in the running process when the worker records a {@code completed_at} or a reconciler pass ends (RDR-229 item 6), and
 * it is closed, never open, while no sample exists. Hermetic: an injected reader, a direct executor.
 */
class BootFloorTest {

    private static final Executor DIRECT = Runnable::run;

    private static final class Reads implements CompletionBootWork.Reader {
        volatile boolean gate3Latched;
        volatile CompletionCheck.RenameState rename = CompletionCheck.RenameState.NOT_READ;
        volatile boolean fail;

        @Override
        public CompletionCheck.Result read() {
            if (fail) {
                throw new IllegalStateException("the read failed");
            }
            return new CompletionCheck.Result(true, true, gate3Latched, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
                CompletionCheck.Dangling.UNREAD, false, gate3Latched, false, false, rename);
        }

        @Override
        public void abort() { }

        @Override
        public void close() { }
    }

    private static CompletionBootWork work(Reads reader) {
        return new CompletionBootWork(new BootWorkRegistry(Clock.systemUTC()), reader, Clock.systemUTC(), DIRECT);
    }

    private static final CompletionCheck.RenameState DONE = new CompletionCheck.RenameState(true, 3, List.of());

    @Test
    void beforeTheFirstSampleTheFloorIsClosedAndSaysItWasNotRead() {
        var work = work(new Reads());

        var state = work.bootFloor();

        assertThat(state.held()).as("no sample yet: closed, never open").isFalse();
        assertThat(state.missing()).contains("readiness_unreadable");
    }

    @Test
    void theFloorNamesEveryConditionThatIsMissing() {
        var reader = new Reads();
        var work = work(reader);
        work.publish();

        assertThat(work.bootFloor().missing()).as("gate 3 and the drop move").containsExactly("gate3_latch", "name_key_drop_move");

        reader.gate3Latched = true;
        work.publish();
        assertThat(work.bootFloor().missing()).as("latched, the drop move still runs").containsExactly("name_key_drop_move");

        reader.rename = new CompletionCheck.RenameState(true, 3, List.of("vectors-078-8"));
        work.publish();
        assertThat(work.bootFloor().missing()).as("the move done, a P3.5b changeset waits for the restart").containsExactly("restart");

        reader.rename = DONE;
        work.publish();
        assertThat(work.bootFloor().held()).isTrue();
        assertThat(work.bootFloor().missing()).isEmpty();
    }

    @Test
    void theFloorLiftsWhenTheWorkerRecordsACompletion_withoutARestart() {
        var reader = new Reads();
        reader.gate3Latched = true;
        reader.rename = new CompletionCheck.RenameState(false, 3, List.of());
        var work = work(reader);
        work.publish();
        assertThat(work.bootFloor().held()).as("the drop move has not completed").isFalse();

        reader.rename = DONE;   // the worker's finish recorded completed_at
        work.onMoveCompleted();

        assertThat(work.bootFloor().held()).as("re-read on the event alone, in this process").isTrue();
    }

    @Test
    void theFloorLiftsWhenAReconcilerPassEnds() {
        var reader = new Reads();
        reader.rename = DONE;
        var work = work(reader);
        work.publish();
        assertThat(work.bootFloor().missing()).as("gate 3 has not latched").containsExactly("gate3_latch");

        reader.gate3Latched = true;   // P3.4's id indexes became VALID in the pass that just ended
        work.onReconcilerPassEnded();

        assertThat(work.bootFloor().held()).isTrue();
    }

    @Test
    void onceHeldAnUnreadableSampleDoesNotCloseTheFloor() {
        var reader = new Reads();
        reader.gate3Latched = true;
        reader.rename = DONE;
        var work = work(reader);
        work.publish();
        assertThat(work.bootFloor().held()).isTrue();

        reader.fail = true;
        work.publish();

        assertThat(work.bootFloor().held()).as("the facts are monotone: a drop move that completed stays complete").isTrue();
    }

    @Test
    void theFloorBeforeTheCheckExistsIsClosed_theWindowBetweenTheListenerAndTheFirstSample() {
        var ref = new AtomicReference<CompletionBootWork>();
        BootFloor floor = BootFloor.over(ref::get);

        assertThat(floor.state().held()).as("Main builds the check after service.start(): until then no route serves").isFalse();
        assertThat(floor.state().missing()).containsExactly("readiness_unreadable");

        var reader = new Reads();
        reader.gate3Latched = true;
        reader.rename = DONE;
        var work = work(reader);
        ref.set(work);
        assertThat(floor.state().held()).as("the check exists but has not sampled: still closed").isFalse();
        work.publish();
        assertThat(floor.state().held()).isTrue();
    }

    @Test
    void theFloorIsOnUnlessTheEnvironmentSaysOff_aTypoNeverOpensTheEngine() {
        assertThat(BootFloor.enabled(k -> null)).as("unset: on").isTrue();
        assertThat(BootFloor.enabled(k -> "off")).isFalse();
        assertThat(BootFloor.enabled(k -> "OFF")).isFalse();
        assertThat(BootFloor.enabled(k -> "of")).as("a typo is on").isTrue();
        assertThat(BootFloor.enabled(k -> "0")).as("only the word off turns it off").isTrue();
        assertThat(BootFloor.enabled(k -> "on")).isTrue();
        assertThat(BootFloor.OFF_ENV).isEqualTo("NX_BOOT_FLOOR");
    }

    @Test
    void theStatusFieldAndTheRefusalBodyNameTheFloorAndNoCollectionOrTenant() {
        var state = BootFloor.State.refused(List.of("gate3_latch", "name_key_drop_move"));

        assertThat(state.statusJson()).isEqualTo("{\"held\":false,\"missing\":[\"gate3_latch\",\"name_key_drop_move\"]}");
        assertThat(BootFloor.State.HELD.statusJson()).isEqualTo("{\"held\":true,\"missing\":[]}");
        assertThat(state.refusalBody()).contains("\"reason\":\"boot_floor\"").contains("\"missing\":[\"gate3_latch\",\"name_key_drop_move\"]")
            .contains("\"error\":\"");
    }
}
