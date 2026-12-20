// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.http.RerankStage;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * GH #1716: one local rerank has a time limit, the earlier of the request deadline and a configured budget,
 * checked before each sub-batch's permit. Every test uses a fake clock that only the fake step scorer moves
 * (each sub-batch takes {@link #STEP_MS} ms of fake time), so no assertion depends on wall-clock time and no
 * model is loaded. The one real wait is the bounded permit wait of a few milliseconds in the last two
 * tests of the permit section; nothing asserts how long it took.
 */
class RerankDeadlineTest {

    private static final long STEP_MS = 10;
    private static final long T0 = 1_000_000_000L;
    private static final long NO_REQUEST_DEADLINE = RequestDeadlineProbe.NONE;
    private static final String STAGE_LOGGER = "dev.nexus.service.http.RerankStage";

    private final AtomicLong clock = new AtomicLong(T0);
    private final List<int[]> scored = Collections.synchronizedList(new ArrayList<>());
    private final List<Integer> heldInsideSubBatch = Collections.synchronizedList(new ArrayList<>());
    private final List<Integer> heldWhenClockRead = Collections.synchronizedList(new ArrayList<>());
    private ListAppender<ILoggingEvent> logs;
    private Logger stageLogger;
    private LocalOnnxAdmission admission = new LocalOnnxAdmission(2, 600_000);

    @BeforeEach
    void captureStageLog() {
        stageLogger = (Logger) LoggerFactory.getLogger(STAGE_LOGGER);
        logs = new ListAppender<>();
        logs.start();
        stageLogger.addAppender(logs);
    }

    @AfterEach
    void releaseStageLog() {
        stageLogger.detachAppender(logs);
    }

    private static long ns(long ms) {
        return TimeUnit.MILLISECONDS.toNanos(ms);
    }

    /** Sub-batches of 2; each costs STEP_MS of fake time; document i scores i, so a full rerank reverses the input. */
    private CrossEncoderReranker reranker(long budgetMs, long requestDeadlineNanos) {
        var r = new CrossEncoderReranker("model", "tokenizer", 2, false, budgetMs,
                () -> {
                    heldWhenClockRead.add(admission.inFlightCount());
                    return clock.get();
                },
                () -> requestDeadlineNanos);
        r.adoptScorerForTest((query, documents) -> (from, to) -> {
            scored.add(new int[]{from, to});
            heldInsideSubBatch.add(admission.inFlightCount());
            clock.addAndGet(ns(STEP_MS));
            float[] out = new float[to - from];
            for (int i = from; i < to; i++) out[i - from] = i;
            return out;
        });
        return r;
    }

    private static List<String> docs(int n) {
        List<String> out = new ArrayList<>();
        for (int i = 0; i < n; i++) out.add("d" + i);
        return out;
    }

    private static List<Map<String, Object>> rows(String prefix, int n) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("id", prefix + i);
            row.put("content", "doc " + prefix + i);
            out.add(row);
        }
        return out;
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> results(Map<String, Object> envelope) {
        return (List<Map<String, Object>>) envelope.get("results");
    }

    private List<String> deadlineEvents() {
        return logs.list.stream().map(ILoggingEvent::getFormattedMessage)
                .filter(m -> m.contains("event=rerank_deadline_exceeded")).toList();
    }

    // ── (a) the deadline passes after sub-batch k of n ──

    @Test
    void aDeadlinePassingAfterSubBatchThreeOfFiveStopsScoringTakesNoFurtherPermitAndTheStageReturnsTheFusedOrder() {
        // 25 ms of budget, 10 ms a sub-batch: the check before sub-batch four reads 30 ms and refuses.
        var wrapped = new AdmissionControlledReranker(reranker(25, NO_REQUEST_DEADLINE), admission, true);
        var primary = rows("p", 10);

        Map<String, Object> envelope = new RerankStage(wrapped).applyUnion("q", primary, List.of(), null, null, 1000);

        assertThat(scored).as("scoring stopped after three sub-batches")
                .extracting(a -> a[0] + "-" + a[1]).containsExactly("0-2", "2-4", "4-6");
        assertThat(heldInsideSubBatch).as("one permit inside each sub-batch that ran").containsExactly(1, 1, 1);
        assertThat(admission.inFlightCount()).as("permits are balanced: none held").isZero();
        assertThat(envelope.get("rerank_degraded")).isEqualTo(true);
        assertThat((String) envelope.get("rerank_error")).contains("limit=budget", "finished 3 of 5 sub-batches");
        assertThat(results(envelope)).as("the fused order, unchanged").extracting(r -> r.get("id"))
                .containsExactlyElementsOf(primary.stream().map(r -> r.get("id")).toList());
        assertThat(results(envelope)).as("no row carries a score of the finished sub-batches")
                .noneMatch(r -> r.containsKey("rerank_score"));
        assertThat(deadlineEvents()).hasSize(1);
        assertThat(deadlineEvents().get(0)).contains("limit=budget", "call_sub_batches_done=3", "call_sub_batches=5", "elapsed_ms=30");
    }

    @Test
    void theCheckThatDecidesWhetherToTakeAPermitHoldsNoneAndOnlyTheRecheckAfterAGrantHoldsOne() {
        var wrapped = new AdmissionControlledReranker(reranker(25, NO_REQUEST_DEADLINE), admission, true);

        assertThatThrownBy(() -> wrapped.rerank("q", docs(10), null))
                .isInstanceOf(RerankDeadlineExceededException.class);

        // Reads: the start, each pre-acquire check, each wait bound, the elapsed time of the refusal: all
        // permit-free. The one read that holds a permit is the re-check made right after a grant (it gives the
        // permit back if the deadline passed during the wait), once for each of the three sub-batches run.
        assertThat(heldWhenClockRead).isNotEmpty().containsOnly(0, 1);
        assertThat(heldWhenClockRead.stream().filter(h -> h == 1).count()).isEqualTo(3);
        assertThat(heldWhenClockRead.get(heldWhenClockRead.size() - 1)).as("the refusal itself holds none").isZero();
    }

    @Test
    void theGateIsAskedForThreePermitsAndNotAFourth() {
        List<String> asked = new ArrayList<>();
        PermitScopedReranker.Gate counting = (subBatch, subBatches) -> {
            asked.add(subBatch + "/" + subBatches);
            return () -> { };
        };

        assertThatThrownBy(() -> reranker(25, NO_REQUEST_DEADLINE).rerank("q", docs(10), null, counting))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class, e -> {
                    assertThat(e.subBatchesDone()).isEqualTo(3);
                    assertThat(e.subBatches()).isEqualTo(5);
                    assertThat(e.elapsedMs()).isEqualTo(30);
                });
        assertThat(asked).containsExactly("1/5", "2/5", "3/5");
    }

    @Test
    void aDeadlineThatPassesInOneCallOfTheUnionStopsTheLaterCallsAndDropsTheEarlierScores() {
        // A request deadline of 25 ms is shared by the calls of one applyUnion. The vector call (one sub-batch)
        // and the first extras call (two) finish by 30 ms; the second extras call is refused at its first check.
        var wrapped = new AdmissionControlledReranker(reranker(0, T0 + ns(25)), admission, true);
        var primary = rows("p", 2);
        var extras = rows("x", 12);

        Map<String, Object> envelope = new RerankStage(wrapped).applyUnion("q", primary, extras, null, null, 4);

        assertThat(scored).as("the vector call and the first extras call ran; the second was refused first").hasSize(3);
        assertThat(envelope.get("rerank_degraded")).isEqualTo(true);
        List<Object> inputOrder = new ArrayList<>(primary.stream().map(r -> r.get("id")).toList());
        inputOrder.addAll(extras.stream().map(r -> r.get("id")).toList());
        assertThat(results(envelope)).extracting(r -> r.get("id")).as("every row in its input order")
                .containsExactlyElementsOf(inputOrder);
        assertThat(results(envelope)).as("scored and unscored rows are not mixed into one ranking")
                .noneMatch(r -> r.containsKey("rerank_score"));
        assertThat(deadlineEvents()).as("the third extras call never started").hasSize(1);
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void theBudgetIsSpentOnceForTheVectorCallAndTheExtrasCallsOfOneSearch() {
        // 25 ms of budget, no request deadline. The vector call (one sub-batch) ends at 10 ms; the extras call
        // (three sub-batches) is refused before its third, which reads 30 ms. Had the extras call a budget of its
        // own, starting at 10 ms, it would read 30 ms against a limit of 35 ms and finish.
        var wrapped = new AdmissionControlledReranker(reranker(25, NO_REQUEST_DEADLINE), admission, true);
        var primary = rows("p", 2);
        var extras = rows("x", 6);

        Map<String, Object> envelope = new RerankStage(wrapped).applyUnion("q", primary, extras, null, null, 1000);

        assertThat(envelope.get("rerank_degraded")).as("the shared budget ran out in the extras call").isEqualTo(true);
        assertThat(scored).as("one vector sub-batch and two extras sub-batches").hasSize(3);
        assertThat(results(envelope)).noneMatch(r -> r.containsKey("rerank_score"));
        assertThat(deadlineEvents()).hasSize(1);
        assertThat(deadlineEvents().get(0)).contains("limit=budget", "call_sub_batches_done=2", "call_sub_batches=3", "elapsed_ms=30");
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void theBudgetStartsAtTheFirstCallNotWhenTheDeadlineIsMade() {
        var r = reranker(25, NO_REQUEST_DEADLINE);
        RerankDeadline deadline = r.newDeadline();
        clock.addAndGet(ns(1_000));   // time passes before any call needs the deadline (a lazy model load, say)

        assertThat(r.rerank("q", docs(4), null, deadline)).hasSize(4);   // two sub-batches, 20 ms
    }

    @Test
    void directCallsOutsideTheStageKeepABudgetOfTheirOwn() {
        var r = reranker(25, NO_REQUEST_DEADLINE);

        assertThat(r.rerank("q", docs(4), null)).hasSize(4);   // 20 ms of the 25
        assertThat(r.rerank("q", docs(4), null)).as("a second call starts a new budget").hasSize(4);
    }

    // ── (b) the request deadline against the budget ──

    @Test
    void aRequestDeadlineEarlierThanTheBudgetWins() {
        // The budget alone (a million ms) would never expire; the request deadline at 15 ms refuses the check
        // before sub-batch three, which reads 20 ms.
        assertThatThrownBy(() -> reranker(1_000_000, T0 + ns(15)).rerank("q", docs(10), null))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class, e -> {
                    assertThat(e.subBatchesDone()).isEqualTo(2);
                    assertThat(e.subBatches()).isEqualTo(5);
                    assertThat(e.limit()).as("the request deadline tripped, not the budget").isEqualTo("request_deadline");
                });
        assertThat(scored).hasSize(2);
    }

    @Test
    void aBudgetEarlierThanTheRequestDeadlineWins() {
        assertThatThrownBy(() -> reranker(25, T0 + ns(1_000_000)).rerank("q", docs(10), null))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class, e -> {
                    assertThat(e.subBatchesDone()).isEqualTo(3);
                    assertThat(e.limit()).isEqualTo("budget");
                });
    }

    // ── (c) a budget of zero or less disables only the budget ──

    @Test
    void aBudgetOfZeroOrLessInTheConstructorLetsARerankWithNoRequestDeadlineRunToTheEnd() {
        for (long budget : new long[]{0, -1}) {
            scored.clear();
            clock.set(T0);
            // Each sub-batch advances the fake clock 10 ms; five of them take 50 ms, far past any default.
            var result = reranker(budget, NO_REQUEST_DEADLINE).rerank("q", docs(10), null);
            assertThat(result).as("budget " + budget).hasSize(10);
            assertThat(scored).hasSize(5);
        }
    }

    @Test
    void aBudgetOfZeroStillHonoursTheRequestDeadline() {
        assertThatThrownBy(() -> reranker(0, T0 + ns(15)).rerank("q", docs(10), null))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class,
                        e -> assertThat(e.subBatchesDone()).isEqualTo(2));
    }

    // ── (d) a rerank inside its deadline is unchanged ──

    @Test
    void aRerankInsideItsDeadlineReturnsTheSameRankingAsOneWithNoDeadlineAtAll() {
        var bounded = reranker(30_000, T0 + ns(1_000_000)).rerank("q", docs(10), null);
        scored.clear();
        clock.set(T0);
        var unbounded = reranker(0, NO_REQUEST_DEADLINE).rerank("q", docs(10), null);

        assertThat(bounded).isEqualTo(unbounded);
        assertThat(bounded).extracting(Reranker.Scored::index).containsExactly(9, 8, 7, 6, 5, 4, 3, 2, 1, 0);
    }

    @Test
    void theStageDoesNotDegradeARerankInsideItsDeadline() {
        var wrapped = new AdmissionControlledReranker(reranker(30_000, NO_REQUEST_DEADLINE), admission, true);

        Map<String, Object> envelope = new RerankStage(wrapped).applyUnion("q", rows("p", 10), List.of(), null, null, 1000);

        assertThat(envelope.get("rerank_degraded")).isEqualTo(false);
        assertThat(results(envelope)).extracting(r -> r.get("id"))
                .containsExactly("p9", "p8", "p7", "p6", "p5", "p4", "p3", "p2", "p1", "p0");
        assertThat(deadlineEvents()).isEmpty();
        assertThat(admission.inFlightCount()).isZero();
    }

    // ── the wait for a permit is bounded by the deadline ──

    @Test
    @Timeout(5)
    void aWaitForAPermitThatTheDeadlineCutsShortIsADeadlineRefusalNotAnAdmissionTimeout() throws Exception {
        admission.acquireInterruptible();
        admission.acquireInterruptible();   // another caller holds both permits; the interactive wait is 10 minutes
        // The fake clock does not move while the rerank waits, so the 20 ms left is the bound on the real wait.
        var wrapped = new AdmissionControlledReranker(reranker(20, NO_REQUEST_DEADLINE), admission, true);

        assertThatThrownBy(() -> wrapped.rerank("q", docs(10), null))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class, e -> {
                    assertThat(e.subBatchesDone()).isZero();
                    assertThat(e.subBatches()).isEqualTo(5);
                });
        assertThat(scored).isEmpty();
        assertThat(admission.inFlightCount()).as("only the other caller's two permits are out").isEqualTo(2);
        admission.release();
        admission.release();
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    @Timeout(5)
    void aWaitThatTheInteractiveTimeoutEndsBeforeTheDeadlineIsStillAnAdmissionTimeout() throws Exception {
        admission = new LocalOnnxAdmission(1, 30);
        admission.acquireInterruptible();
        var wrapped = new AdmissionControlledReranker(reranker(30_000, NO_REQUEST_DEADLINE), admission, true);

        assertThatThrownBy(() -> wrapped.rerank("q", docs(10), null))
                .isInstanceOf(OnnxAdmissionTimeoutException.class)
                .hasMessageContaining("interactive rerank sub-batch 1 of 5");
        admission.release();
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    @Timeout(5)
    void aWaitLimitEqualToTheInteractiveTimeoutIsClassifiedAsTheDeadlineNotAnAdmissionTimeout() throws Exception {
        admission = new LocalOnnxAdmission(1, 20);   // the interactive wait is 20 ms
        admission.acquireInterruptible();
        // A 20 ms budget on a clock that does not move leaves exactly 20 ms: the deadline bounds the wait, and
        // the interactive timeout ends at the same moment. The deadline is what the caller must be told.
        var wrapped = new AdmissionControlledReranker(reranker(20, NO_REQUEST_DEADLINE), admission, true);

        assertThatThrownBy(() -> wrapped.rerank("q", docs(10), null))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class,
                        e -> assertThat(e.subBatchesDone()).isZero());
        admission.release();
        assertThat(admission.inFlightCount()).isZero();
    }

    @Test
    void aDeadlineThatPassedWhileTheWaitedForPermitWasGrantedGivesThePermitBackAndScoresNothing() {
        AtomicInteger acquired = new AtomicInteger();
        AtomicInteger closed = new AtomicInteger();
        // The permit comes, but only after the whole budget (25 ms) has gone by.
        PermitScopedReranker.Gate slowGate = (subBatch, subBatches) -> {
            acquired.incrementAndGet();
            clock.addAndGet(ns(100));
            return closed::incrementAndGet;
        };

        assertThatThrownBy(() -> reranker(25, NO_REQUEST_DEADLINE).rerank("q", docs(10), null, slowGate))
                .isInstanceOfSatisfying(RerankDeadlineExceededException.class, e -> {
                    assertThat(e.subBatchesDone()).isZero();
                    assertThat(e.limit()).isEqualTo("budget");
                });
        assertThat(scored).as("no sub-batch started past the deadline").isEmpty();
        assertThat(acquired.get()).isEqualTo(1);
        assertThat(closed.get()).as("the permit that was granted is given back").isEqualTo(1);
    }

    // ── the budget knob ──

    @Test
    void theBudgetKnobDefaultsToThirtySecondsAndZeroTurnsItOff() {
        assertThat(CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> null)).isEqualTo(30_000L);
        assertThat(CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> "  ")).isEqualTo(30_000L);
        assertThat(CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> " 1500 ")).isEqualTo(1500L);
        assertThat(CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> "0")).as("zero is the explicit off value").isZero();
        assertThat(CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> {
            assertThat(k).isEqualTo("NX_RERANK_DEADLINE_MS");
            return "7";
        })).isEqualTo(7L);
    }

    @Test
    void aNegativeBudgetIsRefusedAtBootNamingTheVariable() {
        assertThatThrownBy(() -> CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> "-1"))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("NX_RERANK_DEADLINE_MS")
                .hasMessageContaining("-1");
    }

    @Test
    void aBudgetThatIsNotAnIntegerIsRefusedNotCoercedToTheDefault() {
        assertThatThrownBy(() -> CrossEncoderReranker.deadlineBudgetMsFromEnv(k -> "soon"))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("NX_RERANK_DEADLINE_MS");
    }

    @Test
    void theLogLevelOfTheDeadlineEventIsWarn() {
        var wrapped = new AdmissionControlledReranker(reranker(25, NO_REQUEST_DEADLINE), admission, true);
        new RerankStage(wrapped).applyUnion("q", rows("p", 10), List.of(), null, null, 1000);

        assertThat(logs.list).filteredOn(e -> e.getFormattedMessage().contains("rerank_deadline_exceeded"))
                .singleElement().extracting(ILoggingEvent::getLevel).isEqualTo(Level.WARN);
    }
}
