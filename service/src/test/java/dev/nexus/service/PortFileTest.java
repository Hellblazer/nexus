// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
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

    @Test
    void bootStartRemovesAFileAnEarlierEngineLeft() throws IOException {
        Path f = dir.resolve("engine.port");
        Files.writeString(f, "41234\n");
        PortFile.clearIfConfigured(f.toString());
        assertThat(f).doesNotExist();
    }

    @Test
    void clearingAnAbsentFileOrAnUnsetPathIsNotAnError() throws IOException {
        PortFile.clearIfConfigured(dir.resolve("never-written").toString());
        PortFile.clearIfConfigured(null);
        PortFile.clearIfConfigured(" ");
    }

    @Test
    void clearLeavesAFileAtAnUnsetPathAlone() throws IOException {
        Path f = dir.resolve("engine.port");
        Files.writeString(f, "41234\n");
        PortFile.clearIfConfigured(null);
        assertThat(Files.readString(f)).isEqualTo("41234\n");
    }

    /** A path the platform refuses is a RuntimeException from Path.of; Main must see it, not lose it. */
    @Test
    void aMalformedPathSurfacesAsAnExceptionAndLeavesNothingBehind() throws IOException {
        assertThatThrownBy(() -> PortFile.writeIfConfigured(dir.resolve("a") + "\0b", 7))
            .isInstanceOf(RuntimeException.class);
        assertThatThrownBy(() -> PortFile.clearIfConfigured(dir.resolve("a") + "\0b"))
            .isInstanceOf(RuntimeException.class);
        try (Stream<Path> s = Files.list(dir)) {
            assertThat(s).isEmpty();
        }
    }
}
