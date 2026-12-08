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
            .contains("BootFloor.over(completionRef::get, bootFloorBeforeCheck)");
        assertThat(main.substring(main.lastIndexOf(";", bind - 1) + 1, bind).strip()).as("bound unconditionally: no environment switch turns the floor off").isEmpty();
        assertThat(main).as("completionRef is set where the check is built, after the listener").contains("completionRef.set(completionCheck);");
    }

    /**
     * nexus-p2m1x.34: the readiness read the floor's first answer rests on happens before the listener binds, beside the gate 3 latch read, and its result
     * reaches the one place the completion check is built. Dropping either end compiles and stays green (the floor is then closed until the first sample,
     * 36 s on a restored catalog), so it is pinned on the text.
     */
    @Test
    void theBootReadinessIsReadBeforeTheListener_andReachesTheCheckThroughAtBoot() throws Exception {
        String main = code("Main.java");
        int latch = main.indexOf("Gate3Latch.readAtBoot(adminConnection)");
        int read = main.indexOf("BootReadiness.readAtBoot(adminConnection, gate3Latch)");
        int start = main.indexOf("service.start();");
        assertThat(read).as("Main reads the readiness at boot, over the latch it just read").isPositive();
        assertThat(read).as("after the latch read (it reads only a latched install) and before service.start()").isGreaterThan(latch).isLessThan(start);
        assertThat(main).as("handed to the one factory the check is built through")
            .contains("startCompletionBootWork(bootWork, adminConnection, pciReconciler.gate3Source(), gate3Latch, bootReadiness)")
            .contains("CompletionCheck.Gate3LatchWriter.IMMEDIATE, gate3Latch, bootReadiness);");
    }

    /**
     * nexus-p2m1x.34: between the listener and completionRef.set the floor answers from the boot read ({@code BootFloor.beforeCheck}, built from the same latch and
     * readiness the check is seeded from), and the lift is announced the moment the listener starts serving, not when the check is built.
     */
    @Test
    void theFloorAnswersFromTheBootReadUntilTheCheckExists_andTheLiftIsAnnouncedWhenTheListenerStarts() throws Exception {
        String main = code("Main.java");
        int readiness = main.indexOf("BootReadiness.readAtBoot(adminConnection, gate3Latch)");
        int before = main.indexOf("bootFloorBeforeCheck = dev.nexus.service.datamove.BootFloor.beforeCheck(bootLatch, bootReadiness)");
        int bind = main.indexOf("service.bootFloor(");
        int start = main.indexOf("service.start();");
        int announce = main.indexOf("bootFloorBeforeCheck.announce();");
        int ready = main.indexOf("event=service_ready");
        assertThat(before).as("built from the latch and the boot read").isPositive().isGreaterThan(readiness);
        assertThat(bind).as("and handed to the floor before it is bound").isGreaterThan(before);
        assertThat(announce).as("announced after the listener starts and before service_ready").isGreaterThan(start).isLessThan(ready);
    }

    /** nexus-p2m1x.34: a check that fails to start leaves completionRef unset, and the floor then stays on the boot read; the reference is set nowhere else. */
    @Test
    void aCheckThatFailsToStartLeavesTheFloorOnTheBootRead_completionRefIsSetOnlyWhereTheCheckExists() throws Exception {
        String main = EgressGuardCensus.stripComments(Files.readString(Path.of("src/main/java/dev/nexus/service/Main.java")));
        int guard = main.indexOf("if (completionCheck != null) {");
        assertThat(guard).isPositive();
        assertThat(main.substring(guard, main.indexOf("completionRef.set(completionCheck);") + 40)).as("set inside the null guard, as its first statement")
            .startsWith("if (completionCheck != null) {\n            completionRef.set(completionCheck);");
        assertThat(main.split("completionRef\\.set\\(", -1).length - 1).as("the one place it is set").isEqualTo(1);
        assertThat(Files.readString(Path.of("src/main/java/dev/nexus/service/Main.java"))).as("the choice is written down at the site")
            .contains("floor keeps answering from the boot read for the whole process");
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
