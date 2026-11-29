// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-6np86: the parts of {@link StorageReport} that need no database: the {@code pg_ls_waldir()} record text it sums,
 * and the free-space read of a data directory path. The database-backed reads are {@code StorageRouteTest} and
 * {@code StorageRouteWithoutMonitorTest}.
 */
class StorageReportTest {

    @Test
    void walSizeIsTheSecondFieldOfTheRecordText() {
        assertThat(StorageReport.walSize("(000000010000000000000001,16777216,\"2026-11-29 10:00:00+00\")")).isEqualTo(16_777_216L);
        assertThat(StorageReport.walSize("(000000010000000000000002.partial,0,\"2026-11-29 10:00:01.5+00\")")).isZero();
    }

    @Test
    void aRowThatIsNotARecordIsRefused_neverReadAsZero() {
        assertThatThrownBy(() -> StorageReport.walSize(null)).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(() -> StorageReport.walSize("16777216")).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(() -> StorageReport.walSize("(only,two)")).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(() -> StorageReport.walSize("(name,not-a-number,x)")).isInstanceOf(NumberFormatException.class);
    }

    @Test
    void aDirectoryThatExistsGivesTheFileStoresFiguresExactly(@TempDir Path dir) throws IOException {
        var free = StorageReport.freeSpaceOf("/var/lib/postgresql/data", real -> dir.toString());
        var store = Files.getFileStore(dir);
        assertThat(free.available()).isTrue();
        assertThat(free.reason()).isNull();
        assertThat(free.path()).isEqualTo("/var/lib/postgresql/data");
        assertThat(free.totalBytes()).isEqualTo(store.getTotalSpace());
        assertThat(free.usableBytes()).isPositive().isLessThanOrEqualTo(free.totalBytes());
        assertThat(free.freeBytes()).isGreaterThanOrEqualTo(free.usableBytes());
    }

    @Test
    void aDirectoryThatIsNotVisibleIsUnavailableWithItsReason(@TempDir Path dir) {
        var free = StorageReport.freeSpaceOf("/var/lib/postgresql/data", real -> dir.resolve("absent").toString());
        assertThat(free.available()).isFalse();
        assertThat(free.reason()).contains("/var/lib/postgresql/data").contains("not visible to the engine process");
        assertThat(free.path()).isEqualTo("/var/lib/postgresql/data");
        assertThat(free.totalBytes()).isNull();
        assertThat(free.usableBytes()).isNull();
        assertThat(free.freeBytes()).isNull();
    }

    @Test
    void aBlankDataDirectoryIsUnavailable() {
        for (String blank : new String[] {null, "", "  "}) {
            var free = StorageReport.freeSpaceOf(blank, UnaryOperator.identity());
            assertThat(free.available()).isFalse();
            assertThat(free.reason()).contains("no data directory");
        }
    }
}
