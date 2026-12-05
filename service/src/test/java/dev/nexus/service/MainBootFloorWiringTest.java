// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34): the boot floor as {@code Main} wires it. {@code Main.main} cannot run in a test, and an engine built any other way
 * has no floor (a null floor serves everything), so dropping the wiring would compile and stay green; it is pinned on the text, comments stripped.
 *
 * <p>The order is the point: the completion check is built AFTER {@code service.start()}, so a floor that read the check directly would have nothing to
 * read in the window between the listener and the first sample. The floor Main hands over reads the check through the same reference the gate 3 signal
 * uses, and answers closed while it is unset: no collection route serves with the floor unknown.
 */
class MainBootFloorWiringTest {

    private static String code(String file) throws Exception {
        String src = Files.readString(Path.of("src/main/java/dev/nexus/service/" + file));
        return EgressGuardCensus.stripComments(src);
    }

    @Test
    void theFloorIsBoundBeforeTheListenerStarts_andReadsTheCheckThroughTheOneReference() throws Exception {
        String main = code("Main.java");
        int bind = main.indexOf("service.bootFloor(");
        int start = main.indexOf("service.start();");
        int ref = main.indexOf("completionRef = new java.util.concurrent.atomic.AtomicReference");
        assertThat(bind).as("Main binds the floor").isPositive();
        assertThat(start).isPositive();
        assertThat(bind).as("bound before service.start(): the listener never serves with the floor unbound").isLessThan(start);
        assertThat(ref).isPositive().isLessThan(bind);
        assertThat(main.substring(bind, main.indexOf(";", bind))).as("the floor reads the check through completionRef, closed while it is unset")
            .contains("BootFloor.over(completionRef::get)");
        assertThat(main.substring(main.lastIndexOf(";", bind - 1) + 1, bind).strip()).as("bound unconditionally: no environment switch turns the floor off").isEmpty();
        assertThat(main).as("completionRef is set where the check is built, after the listener").contains("completionRef.set(completionCheck);");
    }

    @Test
    void theFloorFilterFollowsTheAuthFilterOnEveryAuthenticatedContext() throws Exception {
        String service = code("NexusService.java");
        int auth = service.indexOf("new AuthFilter(tokenCache, tokenStore, catalogRepo)");
        int floor = service.indexOf("new dev.nexus.service.http.BootFloorFilter(");
        int guard = service.indexOf("new dev.nexus.service.http.IdempotencyKeyGuard()");
        assertThat(auth).isPositive();
        assertThat(floor).as("the floor filter is in the one filter list every /v1 context takes").isPositive();
        assertThat(floor).as("after authentication (a caller without a token still gets 401), before the guard that would reserve a key").isGreaterThan(auth).isLessThan(guard);
    }

    @Test
    void theStatusRouteReportsTheFloorBesideTheCompletionField() throws Exception {
        String status = code("http/StatusBootWork.java");
        assertThat(status).contains("bootFloor(");
        assertThat(code("http/StatusHandler.java")).contains("boot_floor");
        assertThat(code("NexusService.java")).as("the route reads the floor the service holds").contains("() -> this.bootWork, () -> this.bootFloor)");
    }

    /** RDR-229 P4.0 (Sam 2026-12-05): the floor names a missing worker library only if Main hands the check the worker's cause. */
    @Test
    void theFloorReadsWhyTheWorkerCannotRunAMoveFromTheWorker() throws Exception {
        String main = code("Main.java");
        assertThat(main).as("Main gives the completion check the worker's library cause")
            .contains("completionCheck.workerCause(dataMoveWorker::libraryCause);");
        assertThat(main.indexOf("completionCheck.workerCause(")).as("inside the branch that has both the check and the worker")
            .isGreaterThan(main.indexOf("dataMoveWorker.onMoveCompleted(completionCheck::onMoveCompleted);"));
    }
}
