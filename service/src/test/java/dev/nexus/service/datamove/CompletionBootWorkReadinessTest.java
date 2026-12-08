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
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * RDR-229 P3.7 (nexus-p2m1x.27), the rename readiness the engine hands the one {@link dev.nexus.service.db.RenameGuard}
 * ({@link CompletionBootWork#renameReadiness()}): total, cheap and fail closed (linda 2026-11-23). It answers from the last sample, never reads the
 * database itself, never throws, and says {@code readiness_unreadable} where it cannot know; the last NONE stands across a failed read (its facts are
 * monotone); and it waits for P3.5c's id readers ({@code IdReaders.present()}). Hermetic: a scripted reader, no database. The decision whether a rename
 * consults it at all is the guard's, from the latch row it reads in the rename's own transaction.
 */
class CompletionBootWorkReadinessTest {

    private static CompletionCheck.Result result(CompletionCheck.RenameState rename) {
        return new CompletionCheck.Result(true, true, true, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, true, false, false, rename);
    }

    /** {@link #result} with the latch as the sample reports it. */
    private static CompletionCheck.Result resultLatched(boolean latched, CompletionCheck.RenameState rename) {
        return new CompletionCheck.Result(true, true, true, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, latched, false, false, rename);
    }

    /** A reader that answers whatever {@code next} holds: a result, or a failure when it holds null. */
    private static final class Scripted implements CompletionBootWork.Reader {
        final AtomicReference<CompletionCheck.Result> next = new AtomicReference<>();
        final AtomicInteger reads = new AtomicInteger();

        @Override
        public CompletionCheck.Result read() {
            reads.incrementAndGet();
            var r = next.get();
            if (r == null) {
                throw new IllegalStateException("the database cannot answer");
            }
            return r;
        }

        @Override
        public void abort() { }

        @Override
        public void close() { }
    }

    private static CompletionBootWork work(Scripted reader) {
        return new CompletionBootWork(new BootWorkRegistry(Clock.systemUTC()), reader, Clock.systemUTC(), Runnable::run);
    }

    /**
     * folio's round-3 critique: with no sample (the check cannot read) the readiness answers readiness_unreadable, never NONE; a read that throws
     * publishes nothing and leaves the answer as it was; and it costs no read of its own (it answers from the last sample).
     */
    @Test
    void theReadinessFailsClosedWhenTheCheckCannotBeRead_andNeverYieldsNoneFromAnError() {
        var reader = new Scripted();
        var work = work(reader);

        assertThat(work.publish()).as("an unreadable check publishes nothing").isEqualTo(-1);

        assertThat(work.latest()).isNull();
        assertThat(work.renameReadiness().missing()).as("no sample is not ready, and never NONE from an error")
            .isEqualTo(RenameReadiness.Missing.READINESS_UNREADABLE);
        int before = reader.reads.get();
        for (int i = 0; i < 5; i++) {
            work.renameReadiness().missing();
        }
        assertThat(reader.reads.get()).as("the readiness reads no database of its own: it answers from the last sample").isEqualTo(before);
    }

    /**
     * linda's census of 19d19081dc, item 1: the readiness waits for P3.5c's readers. Everything else complete and the id readers absent
     * ({@code IdReaders.present()} false) is {@code p35c_readers_absent}: in the readiness and in the status field. P3.5c is in this base, so the default
     * is present and the same state reads NONE; the test-only seam makes the readers absent again.
     */
    @Test
    void aReadyInstallReadsNone_whenTheIdReadersArePresent_andP35cReadersAbsentWhenTheyAreNot() {
        var reader = new Scripted();
        reader.next.set(result(new CompletionCheck.RenameState(true, 1, List.of())));
        var work = work(reader);
        work.publish();

        assertThat(dev.nexus.service.vectors.IdReaders.present()).as("non-vacuity: this base carries P3.5c's id readers").isTrue();
        assertThat(work.renameReadiness().missing()).as("complete, and the default is IdReaders.present(): ready").isEqualTo(RenameReadiness.Missing.NONE);
        assertThat(work.statusJson()).as("the status field says so").contains("\"rename_missing\":\"none\"");

        CompletionBootWorkTestSupport.idReadersPresent(work, () -> false);

        assertThat(work.renameReadiness().missing()).as("with the readers absent the same state waits for them")
            .isEqualTo(RenameReadiness.Missing.P35C_READERS_ABSENT);
        assertThat(work.statusJson()).contains("\"rename_missing\":\"p35c_readers_absent\"");
    }

    /**
     * The rename reads one signal: the service's gate 3 signal (the flag the service's Gate3 reads) is set before the sample is published, and a sample that
     * read the latch row answers NONE only while the flag is set too, so a rename that takes the one-row path never meets helpers that still take the label
     * forms. The window is held open here with the test seam (publish cannot produce it): the rename waits as for an unreadable readiness until the signal
     * is set (tamsin's review r5, linda).
     */
    @Test
    void theReadinessIsNoneOnlyWhileTheServicesGate3SignalIsSet() {
        var reader = new Scripted();
        var work = work(reader);
        CompletionBootWorkTestSupport.idReadersPresent(work, () -> true);
        var complete = new CompletionCheck.RenameState(true, 1, List.of());
        CompletionBootWorkTestSupport.holdGate3Signal(work, true);
        reader.next.set(resultLatched(true, complete));   // reads NONE and the latch row; the signal is held back
        work.publish();

        assertThat(work.latest().readinessMissing()).as("non-vacuity: the sample itself reads NONE").isEqualTo(RenameReadiness.Missing.NONE);
        assertThat(work.latest().gate3Latched()).as("non-vacuity: the sample read the latch row").isTrue();
        assertThat(work.gate3Latched()).as("non-vacuity: the service's signal is held back").isFalse();
        assertThat(work.renameReadiness().missing()).as("none is not answered while the signal lags the latch row (no new wire value: unreadable)")
            .isEqualTo(RenameReadiness.Missing.READINESS_UNREADABLE);

        CompletionBootWorkTestSupport.holdGate3Signal(work, false);
        work.publish();
        assertThat(work.gate3Latched()).as("the sample set the signal").isTrue();
        assertThat(work.renameReadiness().missing()).as("with the signal set the same readiness is NONE").isEqualTo(RenameReadiness.Missing.NONE);
    }

    /**
     * A lost latch row (a partial restore) on an install whose name-key drop move completed: the sample reads NONE, has not seen the latch row and the flag
     * is not set. The readiness keeps its real answer, NONE, so RenameGuard refuses latch_row_missing instead of taking the name path and minting an id
     * (tamsin's review r5): the belt above waits only when the sample read the latch row.
     */
    @Test
    void aLostLatchRowKeepsItsRealReadiness_soTheGuardRefusesLatchRowMissing() {
        var reader = new Scripted();
        var work = work(reader);
        CompletionBootWorkTestSupport.idReadersPresent(work, () -> true);
        reader.next.set(resultLatched(false, new CompletionCheck.RenameState(true, 1, List.of())));
        work.publish();

        assertThat(work.gate3Latched()).as("non-vacuity: no latch row, no signal").isFalse();
        assertThat(work.renameReadiness().missing()).as("the lost latch row is not hidden behind unreadable").isEqualTo(RenameReadiness.Missing.NONE);
        // RenameGuard.decide(false, NONE) refuses latch_row_missing; Rdr229P37RestartTest's lost-row case runs that end to end on an engine.
    }

    /** The facts behind NONE are monotone: a read that fails after a NONE does not take it back, and one that read something missing does. */
    @Test
    void theLastNoneStandsAcrossAFailedRead_butNotAcrossAReadThatSaysSomethingIsMissing() {
        var reader = new Scripted();
        var work = work(reader);
        CompletionBootWorkTestSupport.idReadersPresent(work, () -> true);
        reader.next.set(result(new CompletionCheck.RenameState(true, 1, List.of())));
        work.publish();
        assertThat(work.renameReadiness().missing()).as("non-vacuity: ready").isEqualTo(RenameReadiness.Missing.NONE);

        reader.next.set(result(CompletionCheck.RenameState.UNREADABLE));   // a sample whose own readiness read timed out
        work.publish();
        assertThat(work.renameReadiness().missing()).as("an unreadable sample after a NONE keeps answering NONE").isEqualTo(RenameReadiness.Missing.NONE);

        reader.next.set(result(new CompletionCheck.RenameState(false, 1, List.of())));   // a sample that read the drop move as incomplete
        work.publish();
        assertThat(work.renameReadiness().missing()).as("a read that says something is missing is believed")
            .isEqualTo(RenameReadiness.Missing.NAME_KEY_DROP_MOVE);
    }

    /**
     * linda's Q3 ruling on folio's r3 critique (F3), the first half: BEFORE any sample read NONE, a read error is never NONE. An unreadable sample (its own
     * readiness read failed or timed out) and an error while the readiness is computed (the catch arm) both answer readiness_unreadable.
     */
    @Test
    void beforeTheFirstReadySample_aReadErrorIsReadinessUnreadable_neverNone() {
        var reader = new Scripted();
        var work = work(reader);
        CompletionBootWorkTestSupport.idReadersPresent(work, () -> true);
        reader.next.set(result(CompletionCheck.RenameState.UNREADABLE));
        work.publish();
        assertThat(work.latest()).as("non-vacuity: a sample was published").isNotNull();
        assertThat(work.renameReadiness().missing()).as("an unreadable sample before any NONE").isEqualTo(RenameReadiness.Missing.READINESS_UNREADABLE);

        CompletionBootWorkTestSupport.idReadersPresent(work, () -> {
            throw new IllegalStateException("the readiness cannot be computed");
        });
        assertThat(work.renameReadiness().missing()).as("an error while the readiness is computed, before any NONE")
            .isEqualTo(RenameReadiness.Missing.READINESS_UNREADABLE);
    }

    /**
     * linda's Q3 ruling, the second half: AFTER a sample read NONE, a read error keeps NONE (the facts behind it are monotone), whether the error is an
     * unreadable sample or an error while the readiness is computed (the catch arm).
     */
    @Test
    void afterTheFirstReadySample_aReadErrorKeepsNone() {
        var reader = new Scripted();
        var work = work(reader);
        CompletionBootWorkTestSupport.idReadersPresent(work, () -> true);
        reader.next.set(result(new CompletionCheck.RenameState(true, 1, List.of())));
        work.publish();
        assertThat(work.renameReadiness().missing()).as("non-vacuity: ready").isEqualTo(RenameReadiness.Missing.NONE);

        reader.next.set(result(CompletionCheck.RenameState.UNREADABLE));
        work.publish();
        assertThat(work.renameReadiness().missing()).as("an unreadable sample after a NONE").isEqualTo(RenameReadiness.Missing.NONE);

        CompletionBootWorkTestSupport.idReadersPresent(work, () -> {
            throw new IllegalStateException("the readiness cannot be computed");
        });
        assertThat(work.renameReadiness().missing()).as("an error while the readiness is computed, after a NONE").isEqualTo(RenameReadiness.Missing.NONE);
    }

    /**
     * folio's r3 confirmation review S6: the status field {@code rename_missing} (what {@code nx doctor} shows) says what the rename path says. After a
     * sample read the readiness as NONE, an unreadable sample still reports {@code none}, because renames keep running on the monotone NONE; before any
     * NONE, an unreadable sample reports {@code readiness_unreadable}; a sample that reads something missing is believed.
     */
    @Test
    void theStatusFieldReportsTheReadinessTheRenamePathReads_monotoneAcrossAnUnreadableSample() {
        var reader = new Scripted();
        var work = work(reader);
        CompletionBootWorkTestSupport.idReadersPresent(work, () -> true);

        reader.next.set(result(CompletionCheck.RenameState.UNREADABLE));
        work.publish();
        assertThat(work.statusJson()).as("an unreadable sample before any NONE: the rename path refuses, and so does the field")
            .contains("\"rename_missing\":\"readiness_unreadable\"");

        reader.next.set(result(new CompletionCheck.RenameState(true, 1, List.of())));
        work.publish();
        assertThat(work.statusJson()).as("non-vacuity: ready").contains("\"rename_missing\":\"none\"");

        reader.next.set(result(CompletionCheck.RenameState.UNREADABLE));
        work.publish();
        assertThat(work.renameReadiness().missing()).as("the rename path still runs").isEqualTo(RenameReadiness.Missing.NONE);
        assertThat(work.statusJson()).as("so the status field says none, not refused").contains("\"rename_missing\":\"none\"");

        reader.next.set(result(new CompletionCheck.RenameState(false, 1, List.of())));
        work.publish();
        assertThat(work.statusJson()).as("a sample that reads something missing is believed, in the field as in the rename path")
            .contains("\"rename_missing\":\"name_key_drop_move\"");
    }

    // ---- nexus-p2m1x.34: the boot read seeds the readiness, so the floor does not wait for the first full sample -------------------------------------------

    /** A reader whose first read never answers (the first sample's coverage scan, 36 s measured and bounded only by its own budget): it parks until closed. */
    private static final class NeverReturns implements CompletionBootWork.Reader {
        final CountDownLatch entered = new CountDownLatch(1);
        final CountDownLatch never = new CountDownLatch(1);

        @Override
        public CompletionCheck.Result read() {
            entered.countDown();
            try {
                never.await();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            throw new IllegalStateException("closed before the first sample answered");
        }

        @Override
        public void abort() { }

        @Override
        public void close() {
            never.countDown();
        }
    }

    private static final Gate3Latch LATCHED = Gate3Latch.of(true, false);
    private static final BootReadiness BOOT_NONE = BootReadiness.of(RenameReadiness.Missing.NONE);

    private static CompletionBootWork latchedWork(CompletionBootWork.Reader reader, Gate3Latch latch) {
        var w = new CompletionBootWork(new BootWorkRegistry(Clock.systemUTC()), reader, Clock.systemUTC(), null, latch);
        CompletionBootWorkTestSupport.idReadersPresent(w, () -> true);
        return w;
    }

    /**
     * The red-first case (the observation: develop 934aa3cf2e on a restored catalog, floor closed with readiness_unreadable for 36.2 s after the first
     * /health 200). A latched install whose boot read says nothing is awaited holds the floor while the first sample is still running: the reader has
     * been entered and has not returned, and nothing is published.
     */
    @Test
    void aLatchedInstallWhoseBootReadSaysNoneHoldsTheFloorWhileTheFirstSampleIsStillRunning() throws Exception {
        var reader = new NeverReturns();
        var work = latchedWork(reader, LATCHED);
        try {
            assertThat(work.bootFloor().held()).as("non-vacuity: without the seed the floor waits for a sample").isFalse();
            assertThat(work.bootFloor().missing()).containsExactly("readiness_unreadable");

            work.seedFromBootRead(LATCHED, BOOT_NONE);
            work.start();
            assertThat(reader.entered.await(10, TimeUnit.SECONDS)).as("the first sample is running").isTrue();

            assertThat(work.latest()).as("and has published nothing").isNull();
            assertThat(work.statusJson()).as("so the status field is still absent").isNull();
            assertThat(work.bootFloor()).as("the floor holds before the first sample").isEqualTo(BootFloor.State.HELD);
            assertThat(work.renameReadiness().missing()).as("the same monotone NONE a first ready sample would have set").isEqualTo(RenameReadiness.Missing.NONE);
        } finally {
            work.close();
        }
    }

    @Test
    void aBootReadThatFailedOrFoundSomethingMissingSeedsNothing_theFloorWaitsForTheFirstSampleAsBefore() {
        for (var read : List.of(BootReadiness.UNKNOWN, BootReadiness.of(RenameReadiness.Missing.NAME_KEY_DROP_MOVE),
                BootReadiness.of(RenameReadiness.Missing.P35B_RESTART), BootReadiness.of(RenameReadiness.Missing.P35C_READERS_ABSENT))) {
            var work = latchedWork(new Scripted(), LATCHED);
            work.seedFromBootRead(LATCHED, read);
            assertThat(work.bootFloor().held()).as("%s", read).isFalse();
            assertThat(work.bootFloor().missing()).as("%s", read).containsExactly("readiness_unreadable");
        }
    }

    @Test
    void withoutTheLatchTheBootReadSeedsNothing_andWithoutTheIdReadersNeitherDoes() {
        var unlatched = latchedWork(new Scripted(), Gate3Latch.of(false, false));
        unlatched.seedFromBootRead(Gate3Latch.of(false, false), BOOT_NONE);
        assertThat(unlatched.bootFloor().missing()).as("no latch: the floor still names the latch, and the readiness").containsExactly("gate3_latch", "readiness_unreadable");

        var noReaders = latchedWork(new Scripted(), LATCHED);
        CompletionBootWorkTestSupport.idReadersPresent(noReaders, () -> false);
        noReaders.seedFromBootRead(LATCHED, BOOT_NONE);
        assertThat(noReaders.bootFloor().held()).as("the id readers are absent: nothing seeds").isFalse();
    }

    @Test
    void aSampleThatReadsSomethingMissingAfterTheSeedIsBelieved_theSeedIsOnlyTheFirstAnswer() {
        var reader = new Scripted();
        var work = latchedWork(reader, LATCHED);
        work.seedFromBootRead(LATCHED, BOOT_NONE);
        assertThat(work.bootFloor().held()).as("non-vacuity: seeded").isTrue();

        reader.next.set(resultLatched(true, new CompletionCheck.RenameState(false, 1, List.of())));   // the drop move reads incomplete
        work.publish();

        assertThat(work.renameReadiness().missing()).isEqualTo(RenameReadiness.Missing.NAME_KEY_DROP_MOVE);
        assertThat(work.bootFloor().held()).as("a read that says something is missing closes it again").isFalse();
        assertThat(work.bootFloor().missing()).containsExactly("name_key_drop_move");
    }

    private static final dev.nexus.service.db.AdminConnection UNREACHABLE = new dev.nexus.service.db.AdminConnection("jdbc:postgresql://127.0.0.1:1/none", "u", "p");

    private static CompletionBootWork builtAtBoot(Gate3Latch latch, BootReadiness read) {
        // the production factory Main calls, built and not started: no connection is made (as MainLeafIndexPassGuardTest builds it)
        return CompletionBootWork.atBoot(new BootWorkRegistry(Clock.systemUTC()), UNREACHABLE, CompletionCheck.Gate3Source.NOT_INSTALLED,
            List.of(), CompletionCheck.Gate3LatchWriter.IMMEDIATE, latch, read);
    }

    /** The hop the seed tests above skip: Main hands the boot read to the factory, and the factory must hand it to the seed. */
    @Test
    void theProductionFactoryCarriesTheBootReadToTheSeed_aLatchedNoneHoldsTheFloor_anUnknownDoesNot() {
        var seeded = builtAtBoot(LATCHED, BOOT_NONE);
        var unknown = builtAtBoot(LATCHED, BootReadiness.UNKNOWN);
        var unlatched = builtAtBoot(Gate3Latch.of(false, false), BOOT_NONE);
        try {
            assertThat(seeded.bootFloor().held()).as("latched and the boot read says nothing is awaited: held before any sample").isTrue();
            assertThat(unknown.bootFloor().held()).as("an unknown boot read: closed until the first sample").isFalse();
            assertThat(unknown.bootFloor().missing()).containsExactly("readiness_unreadable");
            assertThat(unlatched.bootFloor().held()).as("no latch: closed").isFalse();
        } finally {
            seeded.close();
            unknown.close();
            unlatched.close();
        }
    }

    private static List<String> capturedFloorLines(Runnable body) {
        var appender = new ListAppender<ILoggingEvent>();
        appender.start();
        var loggers = List.of((Logger) LoggerFactory.getLogger(CompletionBootWork.class), (Logger) LoggerFactory.getLogger(BootFloor.class));
        loggers.forEach(l -> l.addAppender(appender));
        try {
            body.run();
            return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=boot_floor_lifted")
                || m.contains("event=rdr229_completion_first_sample")).toList();
        } finally {
            loggers.forEach(l -> l.detachAppender(appender));
            appender.stop();
        }
    }

    /** Q5: one boot_floor_lifted per process, logged when the listener starts serving on the boot read; the seed and the samples after it log no second one. */
    @Test
    void theFloorLiftsOnce_fromTheBootReadWhenItSeeded_andTheFirstSampleIsTimedOnce() {
        var reader = new Scripted();
        reader.next.set(resultLatched(true, new CompletionCheck.RenameState(true, 1, List.of())));
        var work = latchedWork(reader, LATCHED);

        var beforeCheck = BootFloor.beforeCheck(LATCHED, BOOT_NONE);
        List<String> lines = capturedFloorLines(() -> {
            beforeCheck.announce();   // Main, right after service.start(): the moment clients can pass
            work.seedFromBootRead(LATCHED, BOOT_NONE);
            beforeCheck.announce();
            work.publish();
            work.publish();
        });

        assertThat(lines.stream().filter(m -> m.contains("event=boot_floor_lifted"))).as("exactly one lift line, whoever lifted it").hasSize(1)
            .allSatisfy(m -> assertThat(m).contains("source=boot_read").containsPattern("elapsed_since_start_ms=\\d+"));
        assertThat(lines.stream().filter(m -> m.contains("event=rdr229_completion_first_sample"))).as("the first sample is timed once")
            .hasSize(1).allSatisfy(m -> assertThat(m).contains("outcome=ok").containsPattern("elapsed_ms=\\d+"));
    }

    @Test
    void withoutASeedTheFirstReadySampleLiftsTheFloor_oneLineWithSourceSample() {
        var reader = new Scripted();
        reader.next.set(resultLatched(true, new CompletionCheck.RenameState(true, 1, List.of())));
        var work = latchedWork(reader, LATCHED);

        List<String> lines = capturedFloorLines(() -> {
            work.publish();
            work.publish();
        });

        assertThat(lines.stream().filter(m -> m.contains("event=boot_floor_lifted"))).hasSize(1).allSatisfy(m -> assertThat(m).contains("source=sample"));
    }

    @Test
    void aClosedFloorLogsNoLift() {
        var reader = new Scripted();
        reader.next.set(resultLatched(true, new CompletionCheck.RenameState(false, 1, List.of())));
        var work = latchedWork(reader, LATCHED);

        List<String> lines = capturedFloorLines(work::publish);

        assertThat(lines.stream().filter(m -> m.contains("event=boot_floor_lifted"))).as("the drop move is incomplete: the floor did not lift").isEmpty();
    }

    /** The first sample is timed on its first attempt, whatever it answers: one that throws (36 s then an error is the case worth knowing) logs outcome=unreadable. */
    @Test
    void theFirstSamplesTimeIsLoggedWhenItsReadThrows_andOnlyForTheFirstAttempt() {
        var reader = new Scripted();   // next is null: the read throws
        var work = latchedWork(reader, LATCHED);

        List<String> lines = capturedFloorLines(() -> {
            assertThat(work.publish()).as("non-vacuity: the first read failed").isEqualTo(-1);
            reader.next.set(resultLatched(true, new CompletionCheck.RenameState(true, 1, List.of())));
            work.publish();
        });

        assertThat(lines.stream().filter(m -> m.contains("event=rdr229_completion_first_sample"))).as("one line, for the first attempt").hasSize(1)
            .allSatisfy(m -> assertThat(m).contains("outcome=unreadable").containsPattern("elapsed_ms=\\d+"));
    }
}
