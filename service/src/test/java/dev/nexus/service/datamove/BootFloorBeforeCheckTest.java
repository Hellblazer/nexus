// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.BootWorkRegistry;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.util.List;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34): the floor in the window between the listener and {@code completionRef.set}, where the completion check does not exist yet.
 * It was closed there whatever the boot read found; on a latched install whose boot read found nothing awaited it now holds from the first request, and
 * every other case stays closed as before. Once the check exists it answers, never the boot read.
 */
class BootFloorBeforeCheckTest {

    private static final Gate3Latch LATCHED = Gate3Latch.of(true, false);
    private static final BootReadiness NONE = BootReadiness.of(RenameReadiness.Missing.NONE);

    private static final class NoRead implements CompletionBootWork.Reader {
        @Override
        public CompletionCheck.Result read() {
            throw new IllegalStateException("never sampled");
        }

        @Override
        public void abort() { }

        @Override
        public void close() { }
    }

    private static BootFloor over(CompletionBootWork check, Gate3Latch latch, BootReadiness read) {
        return BootFloor.over(() -> check, BootFloor.beforeCheck(latch, read));
    }

    @Test
    void withNoCheckYet_aLatchedInstallWhoseBootReadFoundNothingAwaitedHoldsTheFloor() {
        assertThat(over(null, LATCHED, NONE).state()).isEqualTo(BootFloor.State.HELD);
    }

    @Test
    void withNoCheckYet_everythingElseIsClosedAsBefore() {
        for (var read : List.of(BootReadiness.UNKNOWN, BootReadiness.of(RenameReadiness.Missing.NAME_KEY_DROP_MOVE),
                BootReadiness.of(RenameReadiness.Missing.P35B_RESTART))) {
            assertThat(over(null, LATCHED, read).state()).as("%s", read).isEqualTo(BootFloor.State.UNREAD);
        }
        assertThat(over(null, Gate3Latch.of(false, false), NONE).state()).as("no latch").isEqualTo(BootFloor.State.UNREAD);
        assertThat(BootFloor.beforeCheck(LATCHED, NONE, () -> false).get()).as("the id readers are absent").isEqualTo(BootFloor.State.UNREAD);
        assertThat(BootFloor.over(() -> null).state()).as("the one-argument form is closed while there is no check, as always").isEqualTo(BootFloor.State.UNREAD);
    }

    @Test
    void onceTheCheckExistsItAnswers_aClosedCheckClosesAFloorTheBootReadHeld() {
        var unseeded = new CompletionBootWork(new BootWorkRegistry(Clock.systemUTC()), new NoRead(), Clock.systemUTC(), Runnable::run, LATCHED);
        // a check built without the seed, as one whose boot read said unknown: its own answer is closed, and the fallback does not outvote it
        assertThat(over(unseeded, LATCHED, NONE).state().held()).isFalse();
    }

    /** The completion check failed to start (Main leaves completionRef unset for the whole process): the floor stays on the boot read, call after call. */
    @Test
    void ifTheCheckNeverStarts_aSeededFloorStaysHeldAndAnUnseededOneStaysClosed() {
        var seeded = over(null, LATCHED, NONE);
        var unseeded = over(null, LATCHED, BootReadiness.UNKNOWN);
        for (int i = 0; i < 5; i++) {
            assertThat(seeded.state()).as("call %d", i).isEqualTo(BootFloor.State.HELD);
            assertThat(unseeded.state()).as("call %d", i).isEqualTo(BootFloor.State.UNREAD);
        }
    }

    private static List<String> lifted(Runnable body) {
        var appender = new ListAppender<ILoggingEvent>();
        appender.start();
        var log = (Logger) LoggerFactory.getLogger(BootFloor.class);
        log.addAppender(appender);
        try {
            body.run();
            return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=boot_floor_lifted")).toList();
        } finally {
            log.detachAppender(appender);
            appender.stop();
        }
    }

    @Test
    void announceLogsTheLiftOnceWhenTheFloorHolds_andNothingWhenItDoesNot() {
        var holds = BootFloor.beforeCheck(LATCHED, NONE);
        var closed = BootFloor.beforeCheck(LATCHED, BootReadiness.UNKNOWN);

        List<String> lines = lifted(() -> {
            holds.announce();
            holds.announce();
            closed.announce();
        });

        assertThat(lines).hasSize(1);
        assertThat(lines.get(0)).contains("source=boot_read").containsPattern("elapsed_since_start_ms=\\d+");
    }
}
