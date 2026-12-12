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
 * {@code NX_SERVICE_PORT_FILE}: the engine writes the port it bound to this path. With
 * {@code NX_SERVICE_PORT=0} the engine picks the port itself, so a caller that spawned it has no other way to learn
 * the number short of probing for a free port first and handing it over, which leaves a window for another process
 * to take it.
 *
 * <p>Contract: The engine deletes any file already at that path right after the engine singleton lock check and before the migration, so a file that exists belongs to this boot and an engine refused the lock leaves a live engine's file alone. It writes the file after the listener is bound and serving, before the boot floor lifts: routes can still answer 503 boot_floor, so a caller still waits for readiness. The file holds the decimal port and a newline, written atomically. A clear or a write that fails exits 1.
 *
 * <p>The write is a temp file in the same directory, owner-only on a POSIX filesystem, then an atomic rename, so a
 * reader sees no file or the whole number. Unset or blank, nothing is deleted or written.
 */
final class PortFile {

    static final String ENV = "NX_SERVICE_PORT_FILE";

    private PortFile() {}

    /** After the lock check, before the migration: remove a file left by an earlier engine, so one that exists later belongs to this boot. */
    static void clearIfConfigured(String path) throws IOException {
        if (path == null || path.isBlank()) return;
        Files.deleteIfExists(Path.of(path.trim()).toAbsolutePath());
    }

    /** After the listener is bound and serving: write {@code port} and a newline, atomically. */
    static void writeIfConfigured(String path, int port) throws IOException {
        if (path == null || path.isBlank()) return;
        Path tmp = null;
        try {
            Path target = Path.of(path.trim()).toAbsolutePath();
            tmp = Files.createTempFile(target.getParent(), ".port-", ".tmp");
            if (Files.getFileStore(tmp).supportsFileAttributeView("posix")) {
                Files.setPosixFilePermissions(tmp, PosixFilePermissions.fromString("rw-------"));
            }
            Files.writeString(tmp, port + "\n", StandardCharsets.US_ASCII);
            Files.move(tmp, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException | RuntimeException e) {
            if (tmp != null) {
                try {
                    Files.deleteIfExists(tmp);
                } catch (IOException suppressed) {
                    e.addSuppressed(suppressed);
                }
            }
            throw e;
        }
    }
}
