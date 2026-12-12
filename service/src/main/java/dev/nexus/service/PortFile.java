// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.PosixFilePermissions;

/**
 * {@code NX_SERVICE_PORT_FILE}: after the listener is bound, the engine writes the port it got to this
 * path (decimal, then a newline). With {@code NX_SERVICE_PORT=0} the engine picks the port itself, so a
 * caller that spawned it has no other way to learn the number short of probing for a free port first and
 * handing it over, which leaves a window for another process to take it.
 *
 * <p>The write is a temp file in the same directory, owner-only on a POSIX filesystem, then an atomic
 * rename, so a reader sees no file or the whole number. Unset or blank, nothing is written.
 */
final class PortFile {

    static final String ENV = "NX_SERVICE_PORT_FILE";

    private PortFile() {}

    static void writeIfConfigured(String path, int port) throws IOException {
        if (path == null || path.isBlank()) return;
        Path target = Path.of(path.trim()).toAbsolutePath();
        Path tmp = Files.createTempFile(target.getParent(), ".port-", ".tmp");
        try {
            if (Files.getFileStore(tmp).supportsFileAttributeView("posix")) {
                Files.setPosixFilePermissions(tmp, PosixFilePermissions.fromString("rw-------"));
            }
            Files.writeString(tmp, port + "\n", StandardCharsets.US_ASCII);
            Files.move(tmp, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException | RuntimeException e) {
            Files.deleteIfExists(tmp);
            throw e;
        }
    }
}
