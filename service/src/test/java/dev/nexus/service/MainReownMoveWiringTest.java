// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * 8.7.1 (nexus-p2m1x.35): {@code /v1/status}'s {@code reown_move_completed_at} as {@code Main} wires it. {@code Main.main} cannot run in a test, and a
 * registry with no source answers null (the key is omitted, which a client reads as "cannot tell"), so deleting the one {@code Main} line that binds the
 * admin-connection read would compile and leave every other test green while {@code nx doctor} lost its first-boot signal; it is pinned on the text,
 * comments stripped, as {@link MainBootFloorWiringTest} pins the floor.
 */
class MainReownMoveWiringTest {

    private static String code(String file) throws Exception {
        return EgressGuardCensus.stripComments(Files.readString(Path.of("src/main/java/dev/nexus/service/" + file)));
    }

    @Test
    void mainBindsTheReownMoveReadOnTheAdminConnectionIntoTheBootWorkRegistry() throws Exception {
        String main = code("Main.java");
        String bind = "bootWork.reownMoveCompletedAt(dev.nexus.service.db.ReownMoveCompletion.statusSupplier(adminConnection));";
        assertThat(main).as("Main binds the re-own move read, on the admin connection (the only role that reads nexus.data_moves)").contains(bind);
        assertThat(main.indexOf(bind)).as("after the registry is built and handed to the service")
            .isGreaterThan(main.indexOf("service.bootWork(bootWork);"));
        assertThat(main.substring(main.lastIndexOf(";", main.indexOf(bind) - 1) + 1, main.indexOf(bind)).strip())
            .as("bound unconditionally: no branch or environment switch skips it").isEmpty();
    }

    @Test
    void theStatusRouteReadsTheRegistryAndEmitsTheKey() throws Exception {
        assertThat(code("http/StatusBootWork.java")).as("the route's supplier reads the registry per request")
            .contains(".reownMoveCompletedAt(() -> { var w = bootWork.get(); return w == null ? null : w.reownMoveCompletedAt(); })");
        assertThat(code("http/StatusHandler.java")).as("the route emits the key").contains("reown_move_completed_at");
        assertThat(code("BootWorkRegistry.java")).contains("public String reownMoveCompletedAt()");
    }
}
