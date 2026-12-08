// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.ReembedJobRepository.Job;
import org.junit.jupiter.api.Test;

import java.util.UUID;

/**
 * 8.7.1 [additive]: the status row of a job names a deleted source by {@code source_label} beside the stand-in {@code source_collection} keeps for it.
 * The key is present only when the job carries a label; a live source, and a job that recorded none, send no such key.
 */
class ReembedStatusRowSourceLabelTest {

    private static Job job(String source, String sourceLabel) {
        return new Job(UUID.randomUUID(), source, "docs__o__voyage-context-3__v1", "done", "deleted", "", 1, null, 3, 0, 0, 0, 0, null,
            false, false, null, null, null, null, null, 7L, 8L, true, false, "bge-base-en-v15-768", sourceLabel);
    }

    @Test
    void aDeletedSourcesRowCarriesItsLabelBesideTheStandIn() {
        var row = ReembedHandler.row(job("(deleted collection 7)", "docs__o__bge-base-en-v15-768__v1"));
        assertThat(row).containsEntry("source_collection", "(deleted collection 7)")
            .containsEntry("source_label", "docs__o__bge-base-en-v15-768__v1");
    }

    @Test
    void aRowWithNoRecordedLabelSendsNoKey() {
        assertThat(ReembedHandler.row(job("(deleted collection 7)", null))).doesNotContainKey("source_label");
        assertThat(ReembedHandler.row(job("docs__o__bge-base-en-v15-768__v1", null))).doesNotContainKey("source_label");
    }
}
