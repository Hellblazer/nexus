// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** RDR-270 (nexus-w47y6.19): the rebuild job's state and report, with no database. The work is {@code PciRebuildJobIntegrationTest}'s. */
class PciRebuildJobTest {

    private static final class MovingClock extends Clock {
        private volatile Instant now = Instant.parse("2026-12-22T00:00:00Z");

        void advance(Duration d) {
            now = now.plus(d);
        }

        @Override public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override public Clock withZone(ZoneId zone) {
            return this;
        }

        @Override public Instant instant() {
            return now;
        }
    }

    private static PciRebuildJob.Entry entry(String index, String outcome) {
        return new PciRebuildJob.Entry(index, "leaf", "c", "32/200", outcome, 5);
    }

    @Test
    void noRequest_noReport_andNothingToTake() {
        var job = new PciRebuildJob();
        assertThat(job.status()).isNull();
        assertThat(job.take()).as("the pass finds nothing asked of it: nothing runs by itself").isFalse();
        assertThat(job.stop()).isFalse();
    }

    @Test
    void oneOpenJobAtATime_theSameModeIsHandedBack_theOtherIsAConflict() {
        var job = new PciRebuildJob();
        var first = job.request(false);
        assertThat(first.created()).isTrue();
        assertThat(job.request(false)).isEqualTo(new PciRebuildJob.Started(first.jobId(), false));
        assertThatThrownBy(() -> job.request(true)).isInstanceOf(PciRebuildJob.Conflict.class)
            .satisfies(c -> assertThat(((PciRebuildJob.Conflict) c).jobId()).isEqualTo(first.jobId()));
        assertThat(job.take()).isTrue();
        assertThat(job.request(false).created()).as("still open while running").isFalse();
        assertThat(job.take()).as("a running job is not taken twice").isFalse();
    }

    @Test
    void aRunThatReachedTheEnd_isDone_andTheNextRequestIsANewJob() {
        var job = new PciRebuildJob();
        var first = job.request(false);
        job.take();
        job.found(List.of("a", "b", "c"), 0);
        job.record(entry("a", "rebuilt"));
        job.record(entry("b", "failed:busy"));
        job.record(entry("c", "skipped:anchor_owed"));
        job.end(true);

        Map<String, Object> s = job.status();
        assertThat(s).containsEntry("state", "done").containsEntry("found", 3).containsEntry("rebuilt", 1).containsEntry("failed", 1)
            .containsEntry("skipped", 1).containsEntry("remaining", 0);
        assertThat((List<?>) s.get("entries")).hasSize(3);

        var next = job.request(false);
        assertThat(next.created()).isTrue();
        assertThat(next.jobId()).isNotEqualTo(first.jobId());
        assertThat(job.status()).containsEntry("state", "requested").containsEntry("rebuilt", 0).containsEntry("found", 0);
    }

    /**
     * Resumable, and the counts do not double (reviewer F5): a run the pass cut short goes back to requested and keeps what it did; the next
     * run lists what is left, and an index it retries replaces its earlier entry instead of being counted again.
     */
    @Test
    void aRunTheCutShort_isRequestedAgain_andTheResumedRunsCountsDoNotDouble() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        job.found(List.of("a", "b", "c"), 0);
        job.record(entry("a", "rebuilt"));
        job.record(entry("b", "failed:busy"));
        job.end(false);

        assertThat(job.state()).isEqualTo(PciRebuildJob.State.REQUESTED);
        assertThat(job.status()).containsEntry("rebuilt", 1).containsEntry("failed", 1).containsEntry("remaining", 1);
        assertThat(job.take()).as("the next pass takes it up").isTrue();
        job.found(List.of("b", "c"), 0);   // a passes now; b (failed) and c are what the anchors still show
        job.record(entry("b", "rebuilt"));
        job.record(entry("c", "rebuilt"));
        job.end(true);

        assertThat(job.status()).containsEntry("state", "done").containsEntry("runs", 2).containsEntry("found", 3)
            .containsEntry("rebuilt", 3).containsEntry("failed", 0).containsEntry("remaining", 0);
        assertThat((List<?>) job.status().get("entries")).as("one entry per index").hasSize(3);
    }

    /**
     * An index an earlier run listed and a later run did not (it was dropped, or passes the gate now) has no entry and never will: a finished
     * report does not call it remaining or found. A stopped job still does, because the work was left undone.
     */
    @Test
    void anIndexAnEarlierRunListedAndALaterOneDidNot_isNotRemainingInADoneReport() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        job.found(List.of("a", "b", "c"), 0);
        job.record(entry("a", "rebuilt"));
        job.end(false);
        assertThat(job.status()).as("between runs it is still to do").containsEntry("found", 3).containsEntry("remaining", 2);

        job.take();
        job.found(List.of("b"), 0);   // c is gone from the list
        job.record(entry("b", "rebuilt"));
        job.end(true);

        assertThat(job.status()).containsEntry("state", "done").containsEntry("remaining", 0).containsEntry("found", 2)
            .containsEntry("rebuilt", 2);

        var stopped = new PciRebuildJob();
        stopped.request(false);
        stopped.take();
        stopped.found(List.of("a", "b"), 0);
        stopped.record(entry("a", "rebuilt"));
        stopped.stop();
        stopped.end(true);
        assertThat(stopped.status()).containsEntry("state", "stopped").containsEntry("remaining", 1).containsEntry("found", 2);
    }

    @Test
    void anAnchorWrittenLate_replacesTheOwedEntry() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        job.found(List.of("a"), 0);
        job.record(entry("a", "rebuilt_anchor_owed"));
        job.record(entry("a", "rebuilt"));
        job.end(true);
        assertThat(job.status()).containsEntry("rebuilt", 1);
        assertThat((List<?>) job.status().get("entries")).hasSize(1);
    }

    @Test
    void aDryRun_countsWhatItWouldRebuild_andRebuildsNone() {
        var job = new PciRebuildJob();
        job.request(true);
        job.take();
        job.found(List.of("a", "b"), 1);
        job.record(entry("a", "would_rebuild"));
        job.record(entry("b", "would_rebuild"));
        job.end(true);
        assertThat(job.status()).containsEntry("dry_run", true).containsEntry("would_rebuild", 2).containsEntry("rebuilt", 0)
            .containsEntry("remaining", 0).containsEntry("leaves_skipped", 1);
    }

    @Test
    void stop_endsARequestedJobAtOnce_andARunningOneAfterItsIndex() {
        var job = new PciRebuildJob();
        job.request(false);
        assertThat(job.stop()).isTrue();
        assertThat(job.state()).isEqualTo(PciRebuildJob.State.STOPPED);
        assertThat(job.take()).isFalse();

        job.request(false);
        job.take();
        assertThat(job.stop()).isTrue();
        assertThat(job.stopRequested()).isTrue();
        assertThat(job.status()).containsEntry("state", "running").containsEntry("stopping", true);
        job.end(true);
        assertThat(job.status()).containsEntry("state", "stopped");
    }

    @Test
    void aRunThatFailed_saysHow() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        job.fail("boom");
        assertThat(job.status()).containsEntry("state", "failed").containsEntry("error", "boom");
        assertThat(job.request(false).created()).isTrue();
    }

    @Test
    void theReportListsAtMostMaxEntries_butCountsEveryIndex() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        for (int i = 0; i < PciRebuildJob.MAX_ENTRIES + 5; i++) {
            job.record(entry("i" + i, "rebuilt"));
        }
        assertThat(job.status()).containsEntry("rebuilt", PciRebuildJob.MAX_ENTRIES + 5);
        assertThat((List<?>) job.status().get("entries")).hasSize(PciRebuildJob.MAX_ENTRIES);
    }

    /** A request no pass takes does not wait for ever: it expires, so it cannot start at a time the operator did not choose. */
    @Test
    void aRequestNoPassTakes_expires_andCannotBeTakenLater() {
        var clock = new MovingClock();
        var job = new PciRebuildJob(clock);
        job.expireAfter(Duration.ofMinutes(30));
        var first = job.request(false);

        clock.advance(Duration.ofMinutes(29));
        assertThat(job.status()).containsEntry("state", "requested");
        clock.advance(Duration.ofMinutes(2));

        assertThat(job.take()).as("an expired request is not taken by a pass that comes late (a rolling deploy moved the lock)").isFalse();
        assertThat(job.status()).containsEntry("state", "expired");
        assertThat((String) job.status().get("error")).contains("no reconciler pass took the request");
        var next = job.request(false);
        assertThat(next.created()).isTrue();
        assertThat(next.jobId()).isNotEqualTo(first.jobId());
    }

    /** A run the pass budget cut short waits for the next pass from the moment it stopped, not from the request: a long job does not expire between its passes. */
    @Test
    void aJobBetweenPasses_waitsFromItsLastRun_notFromTheRequest() {
        var clock = new MovingClock();
        var job = new PciRebuildJob(clock);
        job.expireAfter(Duration.ofMinutes(30));
        job.request(false);
        clock.advance(Duration.ofMinutes(25));
        job.take();
        clock.advance(Duration.ofMinutes(40));   // the run itself is long
        job.end(false);

        clock.advance(Duration.ofMinutes(20));
        assertThat(job.take()).as("20 minutes after the last run: still inside the wait").isTrue();
    }
}
