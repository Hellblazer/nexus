// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * {@code Main.main} cannot run in a test, so the {@code NX_SERVICE_PORT_FILE} wiring is pinned on its text: the stale
 * file goes before the pool and the migration, the new one is written after the listener starts and before the boot
 * floor lifts, and both calls exit 1 on a {@code RuntimeException} as well as an {@code IOException} (a bad path is an
 * {@code InvalidPathException}, which would otherwise escape with the listener already serving).
 * {@code PortFileTest} covers what each call does.
 */
class MainPortFileWiringTest {

    @Test
    void theStaleFileGoesBeforeAnythingMigratesAndTheNewOneIsWrittenAfterTheListenerStarts() throws Exception {
        String src = Files.readString(Path.of("src/main/java/dev/nexus/service/Main.java"));
        int clear = src.indexOf("PortFile.clearIfConfigured(");
        int pool = src.indexOf("new HikariDataSource(");
        int start = src.indexOf("        service.start();");
        int write = src.indexOf("PortFile.writeIfConfigured(");
        int floor = src.indexOf("bootFloorBeforeCheck.announce();");

        assertThat(clear).as("Main clears the file").isPositive();
        assertThat(src.indexOf("PortFile.clearIfConfigured(", clear + 1)).as("once").isNegative();
        assertThat(clear).as("before the pool exists").isLessThan(pool);
        assertThat(write).as("the write follows the listener").isGreaterThan(start);
        assertThat(src.indexOf("PortFile.writeIfConfigured(", write + 1)).as("once").isNegative();
        assertThat(write).as("and precedes the boot floor lifting").isLessThan(floor);
    }

    @Test
    void bothCallsExitOnARuntimeExceptionToo() throws Exception {
        String src = Files.readString(Path.of("src/main/java/dev/nexus/service/Main.java"));
        for (String call : new String[] {"PortFile.clearIfConfigured(", "PortFile.writeIfConfigured("}) {
            int at = src.indexOf(call);
            int catchAt = src.indexOf("} catch (", at);
            int exit = src.indexOf("System.exit(1);", catchAt);
            assertThat(src.substring(catchAt, exit)).as(call).contains("catch (IOException | RuntimeException e)")
                .contains("event=port_file_write_failed");
        }
    }
}
