// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.sql.SQLTransientConnectionException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.IntConsumer;
import java.util.function.IntSupplier;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * GH #1716, second half: a wide local rerank holds an ONNX admission permit for one sub-batch at a time, not
 * for the whole call, so an interactive embed queued behind it is served within about one sub-batch.
 *
 * <p>Every test drives a {@link PermitScopedReranker} fake whose sub-batches run under latches, so the order
 * of events is fixed by the test and no assertion depends on a wall-clock bound. Waits that only end a
 * failing test (a latch that should open at once) use a large bound.
 */
class AdmissionControlledRerankerPermitScopeTest {

    /** Bound for a wait that must succeed at once; it is the failure time, never part of an assertion. */
    private static final long LONG_WAIT_SECONDS = 30;

    /** A reranker of {@code steps} sub-batches; each takes a permit from the gate and runs until its latch opens. */
    private static final class SteppedFake implements PermitScopedReranker {
        final int steps;
        final List<String> events = Collections.synchronizedList(new ArrayList<>());
        final CountDownLatch[] started;
        final CountDownLatch[] finish;
        volatile IntConsumer afterRelease = i -> { };
        /** Called inside each sub-batch, while its permit is held; the values it returns are kept in order. */
        volatile IntSupplier probeInside = () -> -1;
        final List<Integer> probed = Collections.synchronizedList(new ArrayList<>());
        final List<String> asked = Collections.synchronizedList(new ArrayList<>());
        volatile int throwAt = -1;

        SteppedFake(int steps) {
            this.steps = steps;
            this.started = new CountDownLatch[steps];
            this.finish = new CountDownLatch[steps];
            for (int i = 0; i < steps; i++) {
                started[i] = new CountDownLatch(1);
                finish[i] = new CountDownLatch(1);
            }
        }

        void finishAll() {
            for (CountDownLatch l : finish) l.countDown();
        }

        @Override
        public String modelToken() {
            return "stepped-fake";
        }

        @Override
        public List<Scored> rerank(String query, List<String> documents, Integer topK) {
            return rerank(query, documents, topK, Gate.UNGATED);
        }

        @Override
        public List<Scored> rerank(String query, List<String> documents, Integer topK, Gate gate,
                                   RerankDeadline deadline) {
            List<Scored> out = new ArrayList<>();
            for (int i = 0; i < steps; i++) {
                try (Held permit = gate.acquire(i + 1, steps)) {
                    asked.add((i + 1) + " of " + steps);
                    probed.add(probeInside.getAsInt());
                    events.add("sb" + i + "-start");
                    started[i].countDown();
                    try {
                        assertThat(finish[i].await(LONG_WAIT_SECONDS, TimeUnit.SECONDS)).isTrue();
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        throw new RuntimeException(e);
                    }
                    if (i == throwAt) {
                        throw new IllegalStateException("sub-batch " + i + " failed");
                    }
                    events.add("sb" + i + "-end");
                    out.add(new Scored(i, 1.0 - i));
                }
                afterRelease.accept(i);
            }
            return out;
        }
    }

    /**
     * Waits for a state, never asserts a duration. The state is "a thread is parked in the semaphore's queue",
     * which has no event to latch on: the thread cannot signal after it parks, and signalling before would race.
     */
    private static void awaitTrue(BooleanSupplier condition, String what) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(LONG_WAIT_SECONDS);
        while (!condition.getAsBoolean()) {
            assertThat(System.nanoTime()).as("waiting for " + what).isLessThan(deadline);
            Thread.sleep(1);
        }
    }

    /** An interactive embed: waits at the admission, records the grant, holds the permit until told to release. */
    private static final class QueuedEmbed {
        final CountDownLatch granted = new CountDownLatch(1);
        final CountDownLatch mayRelease = new CountDownLatch(1);

        Runnable body(LocalOnnxAdmission admission, List<String> events) {
            return () -> {
                try {
                    assertThat(admission.tryAcquire(admission.queryTimeoutMs())).isTrue();
                    events.add("embed-granted");
                    granted.countDown();
                    mayRelease.await(LONG_WAIT_SECONDS, TimeUnit.SECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new RuntimeException(e);
                } finally {
                    admission.release();
                }
            };
        }
    }

    // ── 1 and 2: the queued embed is served between sub-batches, ahead of the rerank's next acquire ──

    @Test
    void anEmbedQueuedDuringSubBatchOneIsGrantedBeforeSubBatchTwoStarts() throws Exception {
        // One permit and an embed timeout of 10 minutes: the embed cannot succeed by timing, only by being
        // handed the permit between sub-batches.
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 600_000);
        SteppedFake fake = new SteppedFake(3);
        var rerank = new AdmissionControlledReranker(fake, admission, true);
        var embed = new QueuedEmbed();

        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<List<Reranker.Scored>> reranked = pool.submit(() -> rerank.rerank("q", List.of("a", "b", "c"), null));
            assertThat(fake.started[0].await(LONG_WAIT_SECONDS, TimeUnit.SECONDS)).isTrue();
            Future<?> embedded = pool.submit(embed.body(admission, fake.events));
            awaitTrue(() -> admission.queueLength() == 1, "the embed to queue behind sub-batch one");

            fake.finish[0].countDown();   // sub-batch one ends and gives its permit back

            assertThat(embed.granted.await(LONG_WAIT_SECONDS, TimeUnit.SECONDS))
                    .as("the queued embed is granted the permit when sub-batch one ends").isTrue();
            // The embed holds the only permit and has not let go, so sub-batch two cannot have started: the
            // rerank's re-acquire queued behind the embed instead of taking the permit back.
            assertThat(fake.events).containsExactly("sb0-start", "sb0-end", "embed-granted");
            assertThat(fake.started[1].getCount()).as("sub-batch two has not started").isEqualTo(1);

            embed.mayRelease.countDown();
            fake.finishAll();
            embedded.get(LONG_WAIT_SECONDS, TimeUnit.SECONDS);
            assertThat(reranked.get(LONG_WAIT_SECONDS, TimeUnit.SECONDS)).hasSize(3);
            assertThat(fake.events).containsExactly(
                    "sb0-start", "sb0-end", "embed-granted", "sb1-start", "sb1-end", "sb2-start", "sb2-end");
            assertThat(admission.inFlightCount()).as("every permit is back").isZero();
            assertThat(admission.queueLength()).isZero();
        } finally {
            fake.finishAll();
            embed.mayRelease.countDown();
            pool.shutdownNow();
        }
    }

    @Test
    void aRerankHoldsExactlyOnePermitInsideEachSubBatchAndNoneBetweenThem() {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(2, 600_000);
        SteppedFake fake = new SteppedFake(4);
        fake.finishAll();
        fake.probeInside = admission::inFlightCount;
        List<Integer> heldBetweenBatches = Collections.synchronizedList(new ArrayList<>());
        fake.afterRelease = i -> heldBetweenBatches.add(admission.inFlightCount());
        var rerank = new AdmissionControlledReranker(fake, admission, true);

        assertThat(rerank.rerank("q", List.of("a"), null)).hasSize(4);

        assertThat(fake.probed).as("one permit inside each sub-batch").containsExactly(1, 1, 1, 1);
        assertThat(fake.asked).containsExactly("1 of 4", "2 of 4", "3 of 4", "4 of 4");
        assertThat(heldBetweenBatches).as("none between sub-batches").containsExactly(0, 0, 0, 0);
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void theAdmissionSemaphoreIsFairSoAReleasingThreadCannotReacquireAheadOfAQueuedWaiter() throws Exception {
        // The reranker releases and immediately asks again. With an unfair semaphore that second ask can win
        // the permit before the woken waiter does; the interleave above would then depend on thread scheduling.
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 600_000);
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try {
            for (int round = 0; round < 50; round++) {
                admission.acquireInterruptible();
                var waiter = new QueuedEmbed();
                Future<?> queued = pool.submit(waiter.body(admission, Collections.synchronizedList(new ArrayList<>())));
                awaitTrue(() -> admission.queueLength() == 1, "the waiter to queue");

                admission.release();
                boolean reacquired = admission.tryAcquire(0);

                assertThat(reacquired).as("round " + round + ": the releaser took the permit back past a waiter").isFalse();
                assertThat(waiter.granted.await(LONG_WAIT_SECONDS, TimeUnit.SECONDS)).isTrue();
                waiter.mayRelease.countDown();
                queued.get(LONG_WAIT_SECONDS, TimeUnit.SECONDS);
                assertThat(admission.inFlightCount()).isZero();
            }
        } finally {
            pool.shutdownNow();
        }
    }

    // ── 3: a refused, interrupted or failed step leaves the permit count balanced ──

    @Test
    void aRefusedReacquireMidRerankFailsTheWholeCallWithTheTypedExceptionAndLeaksNoPermit() throws Exception {
        // 50 ms is the interactive wait of the refused acquire; no assertion depends on how long it took.
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 50);
        SteppedFake fake = new SteppedFake(3);
        fake.finishAll();
        // After sub-batch one the rerank gave its permit back; another caller (this test) takes it and keeps it.
        fake.afterRelease = i -> {
            if (i == 0) {
                try {
                    assertThat(admission.tryAcquire(0)).isTrue();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new RuntimeException(e);
                }
            }
        };
        var rerank = new AdmissionControlledReranker(fake, admission, true);

        assertThatThrownBy(() -> rerank.rerank("q", List.of("a"), null))
                .as("no partial scores: the call throws")
                .isInstanceOf(OnnxAdmissionTimeoutException.class)
                .hasRootCauseInstanceOf(SQLTransientConnectionException.class)
                .hasMessageContaining("interactive rerank sub-batch 2 of 3");
        assertThat(fake.events).as("only sub-batch one ran").containsExactly("sb0-start", "sb0-end");
        assertThat(admission.inFlightCount()).as("the rerank holds nothing; the other caller holds one").isEqualTo(1);

        admission.release();   // the other caller is done
        assertThat(admission.inFlightCount()).as("balanced: no leak, no double release").isZero();
    }

    @Test
    void aRefusalAtTheFirstSubBatchNamesSubBatchOneSoItReadsDifferentlyFromALateOne() throws Exception {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 50);
        admission.acquireInterruptible();   // another caller holds the only permit
        SteppedFake fake = new SteppedFake(3);
        fake.finishAll();
        var rerank = new AdmissionControlledReranker(fake, admission, true);

        assertThatThrownBy(() -> rerank.rerank("q", List.of("a"), null))
                .isInstanceOf(OnnxAdmissionTimeoutException.class)
                .hasMessageContaining("interactive rerank sub-batch 1 of 3");
        assertThat(fake.events).isEmpty();
        admission.release();
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void anInterruptMidRerankEndsTheCallKeepsTheInterruptFlagAndLeaksNoPermit() throws Exception {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 600_000);
        SteppedFake fake = new SteppedFake(3);
        fake.finishAll();
        fake.afterRelease = i -> {
            if (i == 0) {
                try {
                    assertThat(admission.tryAcquire(0)).isTrue();   // another caller holds the permit
                } catch (InterruptedException e) {
                    throw new RuntimeException(e);
                }
                Thread.currentThread().interrupt();                 // and this thread is interrupted while it waits
            }
        };
        var rerank = new AdmissionControlledReranker(fake, admission, true);
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try {
            Future<Boolean> flagAfter = pool.submit(() -> {
                try {
                    rerank.rerank("q", List.of("a"), null);
                    return null;
                } catch (PermitScopedReranker.AdmissionInterruptedException e) {
                    return Thread.currentThread().isInterrupted();
                }
            });
            assertThat(flagAfter.get(LONG_WAIT_SECONDS, TimeUnit.SECONDS))
                    .as("the call ended with AdmissionInterruptedException and the interrupt flag set").isTrue();
        } finally {
            pool.shutdownNow();
        }
        assertThat(fake.events).containsExactly("sb0-start", "sb0-end");
        assertThat(admission.inFlightCount()).as("only the other caller's permit is out").isEqualTo(1);
        admission.release();
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void aDelegateFailureMidSubBatchGivesTheSubBatchPermitBack() {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 600_000);
        SteppedFake fake = new SteppedFake(3);
        fake.finishAll();
        fake.throwAt = 1;
        var rerank = new AdmissionControlledReranker(fake, admission, true);

        assertThatThrownBy(() -> rerank.rerank("q", List.of("a"), null))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("sub-batch 1 failed");
        assertThat(admission.inFlightCount()).as("the failed sub-batch's permit is back").isZero();
        assertThat(admission.queueLength()).isZero();
    }

    @Test
    void closingAHeldPermitTwiceGivesItBackOnceAndDoesNotInflateTheSemaphore() throws Exception {
        for (boolean interactive : new boolean[]{true, false}) {
            LocalOnnxAdmission admission = new LocalOnnxAdmission(2, 600_000);
            List<Integer> heldInside = new ArrayList<>();
            Reranker twiceClosing = new PermitScopedReranker() {
                @Override public String modelToken() { return "twice-closing"; }
                @Override public List<Scored> rerank(String q, List<String> d, Integer k) {
                    return rerank(q, d, k, Gate.UNGATED);
                }
                @Override public List<Scored> rerank(String q, List<String> d, Integer k, Gate gate,
                                                     RerankDeadline deadline) {
                    Held held = gate.acquire(1, 1);
                    heldInside.add(admission.inFlightCount());
                    held.close();
                    held.close();
                    return List.of(new Scored(0, 1.0));
                }
            };

            new AdmissionControlledReranker(twiceClosing, admission, interactive).rerank("q", List.of("a"), null);

            assertThat(heldInside).as("one permit inside").containsExactly(1);
            assertThat(admission.inFlightCount())
                    .as("interactive=" + interactive + ": permits back to the starting count, not one more").isZero();
            // The observable harm of an extra release: a third permit would be granted from a 2-permit gate.
            assertThat(admission.tryAcquire(0)).isTrue();
            assertThat(admission.tryAcquire(0)).isTrue();
            assertThat(admission.tryAcquire(0)).as("a third permit is not available").isFalse();
        }
    }

    @Test
    void theBlockingPolicyAlsoTakesOnePermitPerSubBatchAndNoneBetween() {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 600_000);
        SteppedFake fake = new SteppedFake(3);
        fake.finishAll();
        fake.probeInside = admission::inFlightCount;
        List<Integer> between = Collections.synchronizedList(new ArrayList<>());
        fake.afterRelease = i -> between.add(admission.inFlightCount());
        var rerank = new AdmissionControlledReranker(fake, admission, false);

        assertThat(rerank.rerank("q", List.of("a"), null)).hasSize(3);

        assertThat(fake.probed).containsExactly(1, 1, 1);
        assertThat(between).containsExactly(0, 0, 0);
        assertThat(admission.inFlightCount()).isZero();
    }

    // ── 4: a delegate that does not sub-batch keeps one permit for the whole call ──

    @Test
    void aDelegateThatIsNotPermitScopedKeepsOnePermitForTheWholeCall() {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(2, 600_000);
        List<Integer> heldDuring = new ArrayList<>();
        Reranker plain = new Reranker() {
            @Override public String modelToken() { return "plain"; }
            @Override public List<Scored> rerank(String q, List<String> d, Integer k) {
                heldDuring.add(admission.inFlightCount());
                return List.of(new Scored(0, 1.0));
            }
        };

        assertThat(new AdmissionControlledReranker(plain, admission, true).rerank("q", List.of("a"), null)).hasSize(1);

        assertThat(heldDuring).as("one permit while the delegate runs").containsExactly(1);
        assertThat(admission.inFlightCount()).as("released after").isZero();
    }

    @Test
    void aFailingNonScopedDelegateStillReleasesItsPermit() {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 600_000);
        Reranker failing = new Reranker() {
            @Override public String modelToken() { return "failing"; }
            @Override public List<Scored> rerank(String q, List<String> d, Integer k) {
                throw new RerankUpstreamException("boom");
            }
        };

        assertThatThrownBy(() -> new AdmissionControlledReranker(failing, admission, true).rerank("q", List.of("a"), null))
                .isInstanceOf(RerankUpstreamException.class);
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void aNonScopedDelegateStillFailsLoudWhenTheFirstAcquireIsRefused() throws Exception {
        LocalOnnxAdmission admission = new LocalOnnxAdmission(1, 50);
        admission.acquireInterruptible();   // the one permit is taken
        Reranker plain = new Reranker() {
            @Override public String modelToken() { return "plain"; }
            @Override public List<Scored> rerank(String q, List<String> d, Integer k) {
                throw new AssertionError("must not run without a permit");
            }
        };

        assertThatThrownBy(() -> new AdmissionControlledReranker(plain, admission, true).rerank("q", List.of("a"), null))
                .isInstanceOf(OnnxAdmissionTimeoutException.class)
                .hasMessageContaining("for interactive rerank after")
                .hasMessageNotContaining("sub-batch");
        admission.release();
        assertThat(admission.inFlightCount()).isZero();
    }
}
