// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** RDR-270 (nexus-w47y6.19): the rebuild job's state and report, with no database. The work is {@code PciRebuildJobIntegrationTest}'s. */
class PciRebuildJobTest {

    private static PciRebuildJob.Entry entry(String outcome) {
        return new PciRebuildJob.Entry("pci_x", "leaf", "c", "32/200", outcome, 5);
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
        job.found(3, 0);
        job.record(entry("rebuilt"));
        job.record(entry("failed:busy"));
        job.record(entry("skipped:anchor_owed"));
        job.end(true);

        Map<String, Object> s = job.status();
        assertThat(s).containsEntry("state", "done").containsEntry("found", 3).containsEntry("rebuilt", 1).containsEntry("failed", 1)
            .containsEntry("skipped", 1).containsEntry("remaining", 0);
        assertThat((List<?>) s.get("entries")).hasSize(3);

        var next = job.request(false);
        assertThat(next.created()).isTrue();
        assertThat(next.jobId()).isNotEqualTo(first.jobId());
        assertThat(job.status()).containsEntry("state", "requested").containsEntry("rebuilt", 0);
    }

    /** Resumable: a run the pass cut short goes back to requested, keeps what it did, and the next run counts on from there. */
    @Test
    void aRunTheCutShort_isRequestedAgain_andKeepsItsReport() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        job.found(3, 0);
        job.record(entry("rebuilt"));
        job.end(false);

        assertThat(job.state()).isEqualTo(PciRebuildJob.State.REQUESTED);
        assertThat(job.status()).containsEntry("rebuilt", 1).containsEntry("remaining", 2);
        assertThat(job.take()).as("the next pass takes it up").isTrue();
        job.found(2, 0);   // what is left, read from the anchors: the first run's figure stays
        job.record(entry("rebuilt"));
        job.record(entry("rebuilt"));
        job.end(true);
        assertThat(job.status()).containsEntry("state", "done").containsEntry("found", 3).containsEntry("rebuilt", 3)
            .containsEntry("remaining", 0);
    }

    @Test
    void aDryRun_countsWhatItWouldRebuild_andRebuildsNone() {
        var job = new PciRebuildJob();
        job.request(true);
        job.take();
        job.found(2, 1);
        job.record(entry("would_rebuild"));
        job.record(entry("would_rebuild"));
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
    void theReportKeepsAtMostMaxEntries_butCountsAll() {
        var job = new PciRebuildJob();
        job.request(false);
        job.take();
        for (int i = 0; i < PciRebuildJob.MAX_ENTRIES + 5; i++) {
            job.record(entry("rebuilt"));
        }
        assertThat(job.status()).containsEntry("rebuilt", PciRebuildJob.MAX_ENTRIES + 5);
        assertThat((List<?>) job.status().get("entries")).hasSize(PciRebuildJob.MAX_ENTRIES);
    }
}
