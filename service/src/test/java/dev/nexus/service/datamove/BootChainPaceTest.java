// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.vectors.LeafIndexPass;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34): how the boot chain's background passes are paced while their gate is closed. The chain from a fresh install's first
 * walk to a lifted floor runs through the leaf index pass (gate 1), the id-unique-index pass (gate 2) and the name-key drop pass (the latch), each of
 * which reads its gate from memory and opens no connection while it is closed. Their old first tick (30 s, 30 s and 5 s) and period (60 s, 60 s
 * and 10 s) put a fresh install's floor at 103 s measured on production schedules; while a gate is closed each now looks again every second, and
 * a gate that holds is acted on at once. These tests open no database: a closed gate never connects.
 */
class BootChainPaceTest {

    private static final AdminConnection NO_DATABASE = new AdminConnection("jdbc:postgresql://127.0.0.1:1/none", "u", "p");
    private static final long WINDOW_MS = 3_600;

    private static void sleepWindow() throws InterruptedException {
        Thread.sleep(WINDOW_MS);
    }

    @Test
    void theIdUniqueIndexPass_runsItsFirstTickAtOnce_andLooksAtAClosedGateEverySecond() throws Exception {
        var polls = new AtomicInteger();
        try (var pass = new IdUniqueIndexPass(NO_DATABASE, new BootWorkRegistry(Clock.systemUTC()), () -> {
            polls.incrementAndGet();
            return false;
        })) {
            pass.start();
            sleepWindow();
            assertThat(polls.get()).as("gate 2 read at least three times in %d ms (the first tick was at 30 s, the next at 90 s)", WINDOW_MS)
                .isGreaterThanOrEqualTo(3);
        }
    }

    @Test
    void theLeafIndexPass_runsItsFirstTickSoon_andLooksAtAClosedGateEverySecond() throws Exception {
        var polls = new AtomicInteger();
        try (var pass = new LeafIndexPass(NO_DATABASE, new BootWorkRegistry(Clock.systemUTC()), () -> {
            polls.incrementAndGet();
            return false;
        }, "9.9.9-pace-test")) {
            pass.start();
            sleepWindow();
            assertThat(polls.get()).as("gate 1 read at least twice in %d ms (the first tick was at 30 s, the next at 90 s)", WINDOW_MS)
                .isGreaterThanOrEqualTo(2);
        }
    }

    @Test
    void theNameKeyDropPass_looksForTheLatchEverySecondWhileItIsNotWritten() throws Exception {
        var reads = new AtomicInteger();
        try (var pass = new NameKeyDropPass(NO_DATABASE, () -> {
            reads.incrementAndGet();
            return null;
        }, "9.9.9-pace-test")) {
            pass.start();
            sleepWindow();
            assertThat(reads.get()).as("the check's latest read at least twice in %d ms (the first tick was at 5 s, the next at 15 s)", WINDOW_MS)
                .isGreaterThanOrEqualTo(2);
        }
    }
}
