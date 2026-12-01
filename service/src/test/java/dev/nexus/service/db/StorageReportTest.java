// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.exception.DataAccessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.FileStore;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.FileAttributeView;
import java.nio.file.attribute.FileStoreAttributeView;
import java.sql.SQLException;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-6np86: the parts of {@link StorageReport} that need no database: the {@code pg_ls_waldir()} record text it sums,
 * the free-space read of the {@code NX_PG_DATA_DIR} directory, and the SQLSTATEs that make a part "unavailable" and not
 * an error. The database-backed reads are {@code StorageRouteTest} and {@code StorageRouteWithoutMonitorTest}.
 */
class StorageReportTest {

    private static final StorageReport.StoreLookup REAL = Files::getFileStore;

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
        assertThatThrownBy(() -> StorageReport.walSize("(name,not-a-number,x)")).isInstanceOf(IllegalStateException.class);
    }

    @Test
    void aWalRowThatDoesNotParseMakesWalUnavailableWithAReason_notAnError() {
        var wal = StorageReport.walOf(List.of("(000000010000000000000001,16777216,\"t\")", "(garbage"));
        assertThat(wal.available()).isFalse();
        assertThat(wal.reason()).contains("not a record");
        assertThat(wal.bytes()).isNull();
        assertThat(wal.segments()).isNull();
        var numeric = StorageReport.walOf(List.of("(name,12x,\"t\")"));
        assertThat(numeric.available()).isFalse();
        assertThat(numeric.reason()).contains("not a number");
    }

    @Test
    void parsedWalRowsAreSummed() {
        var wal = StorageReport.walOf(List.of("(a,16777216,\"t\")", "(b,16777216,\"t\")", "(c,0,\"t\")"));
        assertThat(wal.available()).isTrue();
        assertThat(wal.bytes()).isEqualTo(33_554_432L);
        assertThat(wal.segments()).isEqualTo(3);
    }

    // ── free space: the NX_PG_DATA_DIR contract ──────────────────────────────

    @Test
    void aDirectoryThatExistsGivesTheFileStoresFiguresExactly(@TempDir Path dir) throws IOException {
        var free = StorageReport.freeSpaceOf(dir.toString(), REAL);
        var store = Files.getFileStore(dir);
        assertThat(free.available()).isTrue();
        assertThat(free.reason()).isNull();
        assertThat(free.path()).isEqualTo(dir.toString());
        assertThat(free.totalBytes()).isEqualTo(store.getTotalSpace());
        assertThat(free.usableBytes()).isPositive().isLessThanOrEqualTo(free.totalBytes());
        assertThat(free.freeBytes()).isGreaterThanOrEqualTo(free.usableBytes());
        assertThat(free.walVolume()).as("no pg_wal here, so no second volume").isNull();
    }

    @Test
    void aPgWalOnTheSameFilesystemIsNotReportedTwice(@TempDir Path dir) throws IOException {
        Files.createDirectory(dir.resolve("pg_wal"));
        assertThat(StorageReport.freeSpaceOf(dir.toString(), REAL).walVolume()).isNull();
    }

    @Test
    void aPgWalOnAnotherFilesystemIsASecondEntryWithItsOwnFigures(@TempDir Path dir) throws IOException {
        Path wal = Files.createDirectory(dir.resolve("pg_wal"));
        var other = new FakeStore(1_000L, 400L, 450L);
        var free = StorageReport.freeSpaceOf(dir.toString(), p -> p.equals(wal) ? other : Files.getFileStore(p));
        assertThat(free.available()).isTrue();
        assertThat(free.walVolume()).isEqualTo(new StorageReport.Volume(wal.toString(), 1_000L, 400L, 450L));
        assertThat(free.totalBytes()).as("the data directory's own figures are unchanged").isEqualTo(Files.getFileStore(dir).getTotalSpace());
    }

    @Test
    void aPgWalWhoseFilesystemCannotBeReadLeavesTheDataVolumeFigureIntact_andOnlyTheWalVolumeIsUnavailable(@TempDir Path dir)
            throws IOException {
        Path wal = Files.createDirectory(dir.resolve("pg_wal"));
        var free = StorageReport.freeSpaceOf(dir.toString(), p -> {
            if (p.equals(wal)) {
                throw new IOException("stale handle");
            }
            return Files.getFileStore(p);
        });
        var store = Files.getFileStore(dir);
        assertThat(free.available()).as("the data directory's figure stands").isTrue();
        assertThat(free.reason()).isNull();
        assertThat(free.path()).isEqualTo(dir.toString());
        assertThat(free.totalBytes()).isEqualTo(store.getTotalSpace());
        assertThat(free.usableBytes()).isPositive();
        assertThat(free.freeBytes()).isNotNull();
        assertThat(free.walVolume()).isNull();
        assertThat(free.walVolumeReason()).contains(wal.toString()).contains("could not be read").contains("IOException");
    }

    @Test
    void theWalVolumeReasonIsAbsentWhenPgWalIsReadable(@TempDir Path dir) throws IOException {
        Files.createDirectory(dir.resolve("pg_wal"));
        assertThat(StorageReport.freeSpaceOf(dir.toString(), REAL).walVolumeReason()).isNull();
        assertThat(StorageReport.freeSpaceOf(dir.toString(), REAL).walVolume()).isNull();
    }

    @Test
    void aMissingPgWalSaysSoInTheWalVolumeReason_notSilence(@TempDir Path dir) {
        var free = StorageReport.freeSpaceOf(dir.toString(), REAL);
        assertThat(free.available()).as("the data directory's figure stands").isTrue();
        assertThat(free.walVolume()).isNull();
        assertThat(free.walVolumeReason()).contains(dir.resolve("pg_wal").toString()).contains("does not exist");
    }

    @Test
    void aPgWalThatIsAFileNotADirectorySaysSoInTheWalVolumeReason(@TempDir Path dir) throws IOException {
        Files.writeString(dir.resolve("pg_wal"), "x");
        var free = StorageReport.freeSpaceOf(dir.toString(), REAL);
        assertThat(free.available()).isTrue();
        assertThat(free.walVolume()).isNull();
        assertThat(free.walVolumeReason()).contains(dir.resolve("pg_wal").toString()).contains("not a directory");
    }

    /**
     * The cloud shape: PGDATA is mode 0700 and owned by postgres, the engine runs as another uid, so it can stat the data
     * directory itself but not look inside it. Before nexus-6np86's follow-up the check read false there and the WAL volume
     * vanished with no reason.
     */
    @Test
    void aPgWalInsideADirectoryTheEngineCannotSearchSaysPermissionDeniedInTheWalVolumeReason(@TempDir Path dir) throws IOException {
        Path data = Files.createDirectory(dir.resolve("pgdata"));
        Files.createDirectory(data.resolve("pg_wal"));
        Files.setPosixFilePermissions(data, java.util.Set.of());
        try {
            // not a skip: a run that cannot stage the denial (root ignores file modes) would pass without testing it
            assertThat(Files.isReadable(data.resolve("pg_wal")))
                .as("this test needs a user that file modes bind (not root): the denial cannot be staged here").isFalse();
            var free = StorageReport.freeSpaceOf(data.toString(), REAL);
            assertThat(free.available()).as("the data directory's own figure stands").isTrue();
            assertThat(free.walVolume()).isNull();
            assertThat(free.walVolumeReason()).contains(data.resolve("pg_wal").toString()).contains("cannot be searched").contains("permission denied");
        } finally {
            Files.setPosixFilePermissions(data, java.nio.file.attribute.PosixFilePermissions.fromString("rwx------"));
        }
    }

    /** A symlinked pg_wal is how a WAL volume is attached; the link must be followed, never read as "not a directory". */
    @Test
    void aSymlinkedPgWalIsFollowed_andItsTargetsFilesystemIsTheWalVolume(@TempDir Path dir) throws IOException {
        Path target = Files.createDirectory(dir.resolve("walvolume"));
        Path data = Files.createDirectory(dir.resolve("pgdata"));
        Path link = Files.createSymbolicLink(data.resolve("pg_wal"), target);
        var other = new FakeStore(1_000L, 400L, 450L);
        var free = StorageReport.freeSpaceOf(data.toString(), p -> p.equals(link) ? other : Files.getFileStore(p));
        assertThat(free.walVolumeReason()).isNull();
        assertThat(free.walVolume()).isEqualTo(new StorageReport.Volume(link.toString(), 1_000L, 400L, 450L));
    }

    @Test
    void aSymlinkedPgWalOnTheSameFilesystemHasNeitherVolumeNorReason(@TempDir Path dir) throws IOException {
        Path target = Files.createDirectory(dir.resolve("walvolume"));
        Path data = Files.createDirectory(dir.resolve("pgdata"));
        Files.createSymbolicLink(data.resolve("pg_wal"), target);
        var free = StorageReport.freeSpaceOf(data.toString(), REAL);
        assertThat(free.walVolume()).isNull();
        assertThat(free.walVolumeReason()).isNull();
    }

    @Test
    void unsetOrBlankIsUnavailable_withAReasonThatNamesTheVariableAndTheMount() {
        for (String blank : new String[] {null, "", "  "}) {
            var free = StorageReport.freeSpaceOf(blank, REAL);
            assertThat(free.available()).isFalse();
            assertThat(free.reason()).contains("NX_PG_DATA_DIR is unset").contains("bind-mounted");
            assertThat(free.path()).isNull();
            assertThat(free.totalBytes()).isNull();
        }
    }

    @Test
    void aPathTheEngineCannotSeeIsUnavailableWithItsReason(@TempDir Path dir) {
        String missing = dir.resolve("absent").toString();
        var free = StorageReport.freeSpaceOf(missing, REAL);
        assertThat(free.available()).isFalse();
        assertThat(free.reason()).contains("NX_PG_DATA_DIR names " + missing).contains("cannot see");
        assertThat(free.path()).isEqualTo(missing);
        assertThat(free.totalBytes()).isNull();
        assertThat(free.usableBytes()).isNull();
        assertThat(free.freeBytes()).isNull();
    }

    @Test
    void aRegularFileIsNotADataDirectory(@TempDir Path dir) throws IOException {
        Path f = Files.writeString(dir.resolve("afile"), "x");
        assertThat(StorageReport.freeSpaceOf(f.toString(), REAL).available()).isFalse();
    }

    // ── the SQLSTATEs that mean "not now" ────────────────────────────────────

    private static DataAccessException failure(String sqlState) {
        return new DataAccessException("boom", new SQLException("boom", sqlState));
    }

    @Test
    void aFullLockTableMakesRelationsUnavailable_likeALockWaitAndAStatementBound() {
        for (String state : new String[] {"53200", "55P03", "57014"}) {
            var r = StorageReport.unreadableRelations(failure(state));
            assertThat(r.available()).as(state).isFalse();
            assertThat(r.reason()).as(state).isNotBlank();
            assertThat(r.rows()).isEmpty();
        }
        assertThat(StorageReport.unreadableRelations(failure("53200")).reason()).contains("lock table is full");
    }

    @Test
    void anyOtherRelationsFailureStillPropagates() {
        assertThatThrownBy(() -> StorageReport.unreadableRelations(failure("XX000"))).isInstanceOf(DataAccessException.class);
        assertThatThrownBy(() -> StorageReport.unreadableRelations(new DataAccessException("no state")))
            .isInstanceOf(DataAccessException.class);
    }

    @Test
    void aDatabaseListThatCannotBeReadIsAReason_andAnUnstatedFailurePropagates() {
        assertThat(StorageReport.databasesUnreadable(failure("55P03"))).contains("lock");
        assertThat(StorageReport.databasesUnreadable(failure("57014"))).contains("bound");
        assertThat(StorageReport.databasesUnreadable(failure("3D000"))).contains("dropped");
        assertThat(StorageReport.databasesUnreadable(failure("XX000"))).contains("XX000");
        assertThatThrownBy(() -> StorageReport.databasesUnreadable(new DataAccessException("no state")))
            .isInstanceOf(DataAccessException.class);
    }

    /** A filesystem that is not the one under test: {@code equals} is identity. */
    private static final class FakeStore extends FileStore {
        private final long total;
        private final long usable;
        private final long unallocated;

        FakeStore(long total, long usable, long unallocated) {
            this.total = total;
            this.usable = usable;
            this.unallocated = unallocated;
        }

        @Override public String name() { return "fake"; }
        @Override public String type() { return "fake"; }
        @Override public boolean isReadOnly() { return false; }
        @Override public long getTotalSpace() { return total; }
        @Override public long getUsableSpace() { return usable; }
        @Override public long getUnallocatedSpace() { return unallocated; }
        @Override public boolean supportsFileAttributeView(Class<? extends FileAttributeView> type) { return false; }
        @Override public boolean supportsFileAttributeView(String name) { return false; }
        @Override public <V extends FileStoreAttributeView> V getFileStoreAttributeView(Class<V> type) { return null; }
        @Override public Object getAttribute(String attribute) { return null; }
    }
}
