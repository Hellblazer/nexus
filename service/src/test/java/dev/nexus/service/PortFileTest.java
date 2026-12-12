// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** {@code NX_SERVICE_PORT_FILE}: the bound port goes to a file, whole or not at all. */
class PortFileTest {

    @TempDir Path dir;

    @Test
    void writesTheDecimalPortAndANewline() throws IOException {
        Path f = dir.resolve("engine.port");
        PortFile.writeIfConfigured(f.toString(), 41234);
        assertThat(Files.readString(f)).isEqualTo("41234\n");
    }

    @Test
    void unsetOrBlankChangesNothing() throws IOException {
        PortFile.writeIfConfigured(null, 41234);
        PortFile.writeIfConfigured("  ", 41234);
        try (Stream<Path> s = Files.list(dir)) {
            assertThat(s).isEmpty();
        }
    }

    @Test
    void replacesAnEarlierFileAndLeavesNoTempFile() throws IOException {
        Path f = dir.resolve("engine.port");
        Files.writeString(f, "stale\n");
        PortFile.writeIfConfigured(f.toString(), 7);
        assertThat(Files.readString(f)).isEqualTo("7\n");
        try (Stream<Path> s = Files.list(dir)) {
            assertThat(s).containsExactly(f);
        }
    }

    @Test
    void theFileIsOwnerOnlyWhereTheFilesystemHasPosixPermissions() throws IOException {
        Path f = dir.resolve("engine.port");
        PortFile.writeIfConfigured(f.toString(), 7);
        if (Files.getFileStore(f).supportsFileAttributeView("posix")) {
            assertThat(PosixFilePermissions.toString(Files.getPosixFilePermissions(f))).isEqualTo("rw-------");
        }
    }

    @Test
    void anUnwritableDirectoryIsAnErrorNotASilentSkip() {
        assertThatThrownBy(() -> PortFile.writeIfConfigured(dir.resolve("no/such/dir/engine.port").toString(), 7))
            .isInstanceOf(IOException.class);
    }

    /** The reason the variable exists: a listener bound to port 0 reports a port nothing else holds. */
    @Test
    void aPortBoundToZeroIsReportedAsTheRealPort() throws IOException {
        Path f = dir.resolve("engine.port");
        try (ServerSocket s = new ServerSocket(0, 10, InetAddress.getLoopbackAddress())) {
            PortFile.writeIfConfigured(f.toString(), s.getLocalPort());
            int reported = Integer.parseInt(Files.readString(f).trim());
            assertThat(reported).isEqualTo(s.getLocalPort()).isPositive();
        }
    }
}
