// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import dev.nexus.service.db.StorageReport;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/** nexus-6np86: the body's {@code free_space} keeps the data volume's figures when only the WAL volume could not be read. */
class StorageHandlerBodyTest {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-11-29T10:00:00Z"), ZoneOffset.UTC);

    private static Map<String, Object> freeSpaceOf(StorageReport.FreeSpace free) {
        var snapshot = new StorageReport.Snapshot(List.of(), null,
            new StorageReport.Relations(false, "n/a", List.of()), new StorageReport.Wal(false, "n/a", null, null), free);
        @SuppressWarnings("unchecked")
        var out = (Map<String, Object>) StorageHandler.body(snapshot, CLOCK).get("free_space");
        return out;
    }

    @Test
    void anUnreadableWalVolumeIsAKeyBesideTheDataVolumesFigures_notInPlaceOfThem() {
        var free = freeSpaceOf(new StorageReport.FreeSpace(true, null, "/pgdata", 100L, 40L, 45L, null,
            "the filesystem of /pgdata/pg_wal could not be read: IOException"));
        assertThat(free).containsEntry("available", true).containsEntry("total_bytes", 100L)
            .containsEntry("usable_bytes", 40L).containsEntry("free_bytes", 45L)
            .containsEntry("wal_volume_reason", "the filesystem of /pgdata/pg_wal could not be read: IOException")
            .doesNotContainKey("wal_volume");
    }

    @Test
    void aReadableWalVolumeHasNoReasonKey() {
        var free = freeSpaceOf(new StorageReport.FreeSpace(true, null, "/pgdata", 100L, 40L, 45L,
            new StorageReport.Volume("/pgdata/pg_wal", 10L, 5L, 6L), null));
        assertThat(free).containsKey("wal_volume").doesNotContainKey("wal_volume_reason");
    }
}
