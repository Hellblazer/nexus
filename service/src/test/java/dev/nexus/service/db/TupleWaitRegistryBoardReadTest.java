// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-264 Step 5 (bead nexus-mm7xj.5): the per-bearer park limit, counted where a park slot is taken. A board-read
 * bearer holds at most {@link TupleWaitRegistry#MAX_BOARD_READ_PARKED} parked calls; the third attempt under one key
 * throws {@link BoardReadParkCapException} (asserted by class and code, never ParkCapExceeded), a null key is never
 * counted, a release drops the count and the entry, and a refusal is counted after its rollback like the other two.
 */
class TupleWaitRegistryBoardReadTest {

    private static final String KEY = "credential-hash-of-one-board-read-bearer";

    @Test
    void theLimitIsTwo() {
        assertThat(TupleWaitRegistry.MAX_BOARD_READ_PARKED).isEqualTo(2);
    }

    @Test
    void aThirdAcquireUnderOneKey_throwsBoardReadParkCap_notParkCapExceeded() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 16);
        registry.tryAcquireParkSlot(null, KEY);
        registry.tryAcquireParkSlot(null, KEY);

        assertThatThrownBy(() -> registry.tryAcquireParkSlot(null, KEY))
            .isExactlyInstanceOf(BoardReadParkCapException.class)
            .isNotInstanceOf(ParkCapExceededException.class)
            .satisfies(e -> {
                BoardReadParkCapException cap = (BoardReadParkCapException) e;
                assertThat(cap.code()).isEqualTo("BoardReadParkCap");
                assertThat(cap.httpStatus()).isEqualTo(429);
                assertThat(cap.getMessage()).as("the detail names the two-call limit").contains("2");
            });
    }

    @Test
    void aRefusal_isRolledBack_andCountedApartFromTheOtherTwoCounters() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 16);
        registry.tryAcquireParkSlot(null, KEY);
        registry.tryAcquireParkSlot(null, KEY);
        assertThat(registry.globalInUse()).isEqualTo(2);
        assertThat(registry.boardReadRefusedCount()).isZero();

        assertThatThrownBy(() -> registry.tryAcquireParkSlot(null, KEY)).isInstanceOf(BoardReadParkCapException.class);

        assertThat(registry.boardReadRefusedCount()).as("the refusal is counted").isEqualTo(1);
        assertThat(registry.globalInUse()).as("the global slot the attempt took is rolled back").isEqualTo(2);
        assertThat(registry.globalRefusedCount()).isZero();
        assertThat(registry.claimantRefusedCount()).isZero();
        assertThat(registry.perBearerTrackedCount()).isEqualTo(1);

        registry.releaseParkSlot(null, KEY);
        registry.releaseParkSlot(null, KEY);
        assertThat(registry.globalInUse()).isZero();
    }

    @Test
    void aNullKey_isNeverCounted_soATenantCallerHasNoBearerLimit() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 16);
        for (int i = 0; i < 5; i++) {
            registry.tryAcquireParkSlot(null, null);
        }
        assertThat(registry.globalInUse()).isEqualTo(5);
        assertThat(registry.perBearerTrackedCount()).as("a null key never makes an entry").isZero();
        assertThat(registry.boardReadRefusedCount()).isZero();
        for (int i = 0; i < 5; i++) {
            registry.releaseParkSlot(null, null);
        }
        assertThat(registry.globalInUse()).isZero();
    }

    @Test
    void theLimitIsPerKey() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 16);
        registry.tryAcquireParkSlot(null, "key-a");
        registry.tryAcquireParkSlot(null, "key-a");
        registry.tryAcquireParkSlot(null, "key-b");
        registry.tryAcquireParkSlot(null, "key-b");
        assertThat(registry.perBearerTrackedCount()).isEqualTo(2);
        assertThatThrownBy(() -> registry.tryAcquireParkSlot(null, "key-a")).isInstanceOf(BoardReadParkCapException.class);
        assertThatThrownBy(() -> registry.tryAcquireParkSlot(null, "key-b")).isInstanceOf(BoardReadParkCapException.class);
    }

    @Test
    void aRelease_dropsTheCount_andTheMapReturnsToEmpty() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 1_000);
        for (int i = 0; i < 200; i++) {
            registry.tryAcquireParkSlot(null, "key-" + i);
        }
        assertThat(registry.perBearerTrackedCount()).isEqualTo(200);
        for (int i = 0; i < 200; i++) {
            registry.releaseParkSlot(null, "key-" + i);
        }
        assertThat(registry.perBearerTrackedCount()).as("an entry is removed when its count reaches zero").isZero();

        registry.tryAcquireParkSlot(null, KEY);
        registry.tryAcquireParkSlot(null, KEY);
        registry.releaseParkSlot(null, KEY);
        registry.tryAcquireParkSlot(null, KEY);   // back to two: allowed, the released slot is free again
        assertThatThrownBy(() -> registry.tryAcquireParkSlot(null, KEY)).isInstanceOf(BoardReadParkCapException.class);
    }

    @Test
    void theGlobalCap_isCheckedFirst_andItsRefusalLeavesTheBearerCountAlone() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 1);
        registry.tryAcquireParkSlot(null, null);   // the one global slot, held by a tenant caller

        assertThatThrownBy(() -> registry.tryAcquireParkSlot(null, KEY)).isInstanceOf(ParkCapExceededException.class);

        assertThat(registry.globalRefusedCount()).isEqualTo(1);
        assertThat(registry.boardReadRefusedCount()).isZero();
        assertThat(registry.perBearerTrackedCount()).as("the refused call left no count behind").isZero();
    }

    @Test
    void aClaimantRefusal_doesNotLeaveABearerCountBehind() {
        TupleWaitRegistry registry = new TupleWaitRegistry(1, 16);
        registry.tryAcquireParkSlot("claimant-a", null);

        assertThatThrownBy(() -> registry.tryAcquireParkSlot("claimant-a", KEY)).isInstanceOf(ParkCapExceededException.class);

        assertThat(registry.perBearerTrackedCount()).isZero();
        assertThat(registry.globalInUse()).isEqualTo(1);
    }

    @Test
    void aBearerRefusal_doesNotLeaveAClaimantSlotBehind() {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 16);
        registry.tryAcquireParkSlot("claimant-a", KEY);
        registry.tryAcquireParkSlot("claimant-b", KEY);

        assertThatThrownBy(() -> registry.tryAcquireParkSlot("claimant-c", KEY)).isInstanceOf(BoardReadParkCapException.class);

        assertThat(registry.perClaimantSnapshot()).doesNotContainKey("claimant-c");
        assertThat(registry.globalInUse()).isEqualTo(2);
    }

    @Test
    void concurrentAcquires_underOneKey_neverHoldMoreThanTwo() throws Exception {
        TupleWaitRegistry registry = new TupleWaitRegistry(4, 1_000);
        int threads = 32;
        AtomicInteger held = new AtomicInteger();
        AtomicInteger peak = new AtomicInteger();
        AtomicInteger refused = new AtomicInteger();
        CountDownLatch go = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            for (int t = 0; t < threads; t++) {
                pool.submit(() -> {
                    go.await();
                    for (int i = 0; i < 200; i++) {
                        try {
                            registry.tryAcquireParkSlot(null, KEY);
                        } catch (BoardReadParkCapException e) {
                            refused.incrementAndGet();
                            continue;
                        }
                        peak.accumulateAndGet(held.incrementAndGet(), Math::max);
                        java.util.concurrent.locks.LockSupport.parkNanos(50_000);
                        held.decrementAndGet();
                        registry.releaseParkSlot(null, KEY);
                    }
                    return null;
                });
            }
            go.countDown();
            pool.shutdown();
            assertThat(pool.awaitTermination(60, TimeUnit.SECONDS)).isTrue();
        } finally {
            pool.shutdownNow();
        }
        assertThat(peak.get()).as("never more than two live at once").isLessThanOrEqualTo(2);
        assertThat(refused.get()).as("non-vacuity: the contention was real").isPositive();
        assertThat(registry.boardReadRefusedCount()).isEqualTo(refused.get());
        assertThat(registry.perBearerTrackedCount()).isZero();
        assertThat(registry.globalInUse()).isZero();
    }
}
