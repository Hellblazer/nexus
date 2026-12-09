// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.vectors.PciCanary.Hit;
import dev.nexus.service.vectors.PciCanary.Leg;
import dev.nexus.service.vectors.PciCanary.Result;
import dev.nexus.service.vectors.PciCanary.State;
import dev.nexus.service.vectors.PciCanary.Target;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.BiFunction;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-230 P1.3 (nexus-4lnn1.1.4): the canary's scoring and its unmeasured reasons, against scripted statements. No
 * database: the substrate half (the real serving path, the real planner, a real index) is
 * {@code PciPlanAndRecallIntegrationTest}.
 */
class PciCanaryTest {

    static final String MODEL = "minilm-l6-v2-384";
    static final Target TARGET = new Target("nexus.chunks_x", "t1", MODEL, "knowledge__c__minilm-l6-v2-384__v1",
        "pci_abc");
    static final String PLAN_USING = "Limit  (cost=1.00..2.00 rows=40 width=8)\n  ->  Index Scan using pci_abc on chunks_x";
    static final String PLAN_SEQ = "Limit  (cost=1.00..2.00 rows=40 width=8)\n  ->  Seq Scan on chunks_x";

    ListAppender<ILoggingEvent> logs;
    Logger logger;

    @BeforeEach
    void capture() {
        logger = (Logger) LoggerFactory.getLogger(PciCanary.class);
        logs = new ListAppender<>();
        logs.start();
        logger.addAppender(logs);
    }

    @AfterEach
    void release() {
        logger.detachAppender(logs);
        logs.stop();
    }

    static float[] vec(float seed) {
        return new float[] {seed, 1f, 2f};
    }

    static List<PciQueryRingReader.RingEntry> ring(int n) {
        List<PciQueryRingReader.RingEntry> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            out.add(new PciQueryRingReader.RingEntry(MODEL, vec(i), OffsetDateTime.now()));
        }
        return out;
    }

    /** Hits id0..id(n-1) at distance 0.001 * (index + 1): the exact order. */
    static List<Hit> exactPage(int n) {
        List<Hit> hits = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            hits.add(new Hit("id" + i, 0.001 * (i + 1)));
        }
        return hits;
    }

    /** Scripted statements: the HNSW page for (query, k) comes from {@code hnsw}, the exact page is {@link #exactPage}. */
    static final class Script implements PciCanary.Statements {
        final BiFunction<Integer, Integer, List<Hit>> hnsw;
        final AtomicInteger hnswCalls = new AtomicInteger();
        final AtomicInteger exactCalls = new AtomicInteger();
        final List<Boolean> explained = new ArrayList<>();
        String plan = PLAN_USING;
        boolean routedExact;
        int exactRows = 120;
        RuntimeException failAt;

        Script(BiFunction<Integer, Integer, List<Hit>> hnsw) {
            this.hnsw = hnsw;
        }

        @Override
        public Leg hnsw(Target target, float[] query, int k, boolean explain) {
            if (failAt != null) {
                throw failAt;
            }
            hnswCalls.incrementAndGet();
            explained.add(explain);
            int q = (int) query[0];
            return new Leg(hnsw.apply(q, k), explain ? plan : null, routedExact);
        }

        @Override
        public List<Hit> exact(Target target, float[] query, int k) {
            exactCalls.incrementAndGet();
            return exactPage(Math.min(exactRows, k));
        }
    }

    static List<Hit> perfect(int q, int k) {
        return exactPage(k);
    }

    PciCanary canary(int queriesInRing, PciCanary.Statements statements) {
        return new PciCanary((t, c) -> ring(queriesInRing), statements);
    }

    PciCanary canary(PciCanary.RingSource ring, PciCanary.Statements statements) {
        return new PciCanary(ring, statements);
    }

    // -- scoring -----------------------------------------------------------------------------------------

    @Test
    void perfectPages_areGreen_withRecallOne_andOneStatementPerQueryPerK() {
        Script script = new Script(PciCanaryTest::perfect);

        Result r = canary(10, script).run(TARGET, "after_build");

        assertThat(r.state()).isEqualTo(State.GREEN);
        assertThat(r.queries()).isEqualTo(10);
        assertThat(r.minRecall()).isEqualTo(1.0);
        assertThat(r.meanRecall()).isEqualTo(1.0);
        assertThat(r.top1Misses()).isZero();
        assertThat(r.redSample()).as("only a red run keeps its sample").isNull();
        assertThat(script.hnswCalls.get()).as("five k per query").isEqualTo(50);
        assertThat(script.exactCalls.get()).as("one exact statement per query").isEqualTo(10);
        assertThat(script.explained.get(0)).as("the first HNSW statement is explained").isTrue();
        assertThat(script.explained.subList(1, 50)).as("and no other").doesNotContain(true);
    }

    @Test
    void aTieAtTheKthDistance_isNotAMiss() {
        // The page returns id(k) in place of id(k-1) at the same distance as the k-th exact row.
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k));
            page.set(k - 1, new Hit("tied-" + k, 0.001 * k));
            return page;
        });

        Result r = canary(3, script).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.GREEN);
        assertThat(r.meanRecall()).isEqualTo(1.0);
    }

    @Test
    void aRowPastTheKthDistance_isAMiss_andLowersRecallBy1OverK() {
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k));
            page.set(k - 1, new Hit("far-" + k, 0.001 * k + 0.5));
            return page;
        });

        Result r = canary(3, script).run(TARGET, "daily");

        // One miss in every page: recall (k-1)/k at k = 40, 60, 80, 100, 120.
        double expected = (39d / 40 + 59d / 60 + 79d / 80 + 99d / 100 + 119d / 120) / 5;
        assertThat(r.meanRecall()).isCloseTo(expected, org.assertj.core.data.Offset.offset(1e-12));
        assertThat(r.minRecall()).isCloseTo(39d / 40, org.assertj.core.data.Offset.offset(1e-12));
        assertThat(r.top1Misses()).isZero();
        assertThat(r.state()).as("one miss per page of k=40..120 is a mean of %s, below the 0.99 bar", r.meanRecall())
            .isEqualTo(State.RED);
    }

    @Test
    void aMeanAboveTheBarButBelowOne_isGreen() {
        // One row past the k-th distance in the k=120 page only: recall 119/120 there, 1.0 at every other k.
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k));
            if (k == 120) {
                page.set(k - 1, new Hit("far-" + k, 0.001 * k + 0.5));
            }
            return page;
        });

        Result r = canary(3, script).run(TARGET, "daily");

        double expected = (4 + 119d / 120) / 5;
        assertThat(r.meanRecall()).isCloseTo(expected, org.assertj.core.data.Offset.offset(1e-12));
        assertThat(r.meanRecall()).as("between the bar and 1").isGreaterThan(0.99).isLessThan(1.0);
        assertThat(r.top1Misses()).isZero();
        assertThat(r.state()).as("a mean of %s is at or above the 0.99 bar", r.meanRecall()).isEqualTo(State.GREEN);
    }

    @Test
    void aTop1Miss_isRedEvenWhenTheMeanIsAbove099() {
        // Every page has the exact top-k except the nearest row, replaced by a row at the k-th distance (a tie, so
        // recall stays 1.0), but the NEAREST row is absent and nothing is as near.
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k).subList(1, k));
            page.add(new Hit("tied-" + k, 0.001 * k));
            return page;
        });

        Result r = canary(3, script).run(TARGET, "vacuum");

        assertThat(r.top1Misses()).as("each of the three queries").isEqualTo(3);
        assertThat(r.state()).isEqualTo(State.RED);
        assertThat(r.meanRecall()).as("the tie fills the page: the mean alone would not turn this red")
            .isEqualTo(1.0);
        assertThat(r.redSample()).hasSize(3);
    }

    @Test
    void aMeanBelowTheBar_isRed_withoutAnyTop1Miss() {
        // The nearest row is there; a tenth of every page is replaced by far rows.
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k));
            for (int i = k - k / 10; i < k; i++) {
                page.set(i, new Hit("far-" + i, 5.0 + i));
            }
            return page;
        });

        Result r = canary(4, script).run(TARGET, "after_build");

        assertThat(r.top1Misses()).isZero();
        assertThat(r.meanRecall()).isCloseTo(0.9, org.assertj.core.data.Offset.offset(1e-9));
        assertThat(r.state()).isEqualTo(State.RED);
        assertThat(r.minRecall()).isCloseTo(0.9, org.assertj.core.data.Offset.offset(1e-9));
    }

    /** The HNSW page of query {@code outlier} lacks its nearest row (a tie fills the page); every other is exact. */
    private static Script oneOutlier(int outlier) {
        return new Script((q, k) -> {
            if (q != outlier) {
                return exactPage(k);
            }
            List<Hit> page = new ArrayList<>(exactPage(k).subList(1, k));
            page.add(new Hit("tied-" + k, 0.001 * k));
            return page;
        });
    }

    @Test
    void aRedRun_namesTheQueriesThatReadRedThemselves_theOutlierAlone() {
        Result r = canary(5, oneOutlier(2)).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.RED);
        assertThat(r.top1Misses()).isEqualTo(1);
        assertThat(r.redSample()).as("the whole run").hasSize(5);
        assertThat(r.redQueries()).as("only the outlier").hasSize(1);
        assertThat(r.redQueries().get(0)).isEqualTo(vec(2));
    }

    @Test
    void aMeanDrivenRed_namesTheQueryWhoseOwnMeanIsBelowTheBar() {
        // Query 1 alone has a tenth of every page replaced by far rows: its mean is 0.9, the others are 1.0, the run's
        // mean is 0.98, below the bar, and no query has a top-1 miss.
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k));
            if (q == 1) {
                for (int i = k - k / 10; i < k; i++) {
                    page.set(i, new Hit("far-" + i, 5.0 + i));
                }
            }
            return page;
        });

        Result r = canary(5, script).run(TARGET, "daily");

        assertThat(r.top1Misses()).isZero();
        assertThat(r.state()).isEqualTo(State.RED);
        assertThat(r.redQueries()).hasSize(1);
        assertThat(r.redQueries().get(0)).isEqualTo(vec(1));
    }

    @Test
    void aGreenRun_hasNoRedQueries() {
        Result r = canary(5, new Script(PciCanaryTest::perfect)).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.GREEN);
        assertThat(r.redSample()).isNull();
        assertThat(r.redQueries()).isNull();
    }

    @Test
    void aShortPage_countsAgainstRecall() {
        Script script = new Script((q, k) -> exactPage(k / 2));

        Result r = canary(3, script).run(TARGET, "daily");

        assertThat(r.meanRecall()).isCloseTo(0.5, org.assertj.core.data.Offset.offset(1e-9));
        assertThat(r.state()).isEqualTo(State.RED);
        assertThat(r.top1Misses()).isZero();
    }

    @Test
    void aCollectionSmallerThanK_isScoredAgainstTheRowsItHas() {
        Script script = new Script((q, k) -> exactPage(Math.min(k, 50)));
        script.exactRows = 50;

        Result r = canary(3, script).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.GREEN);
        assertThat(r.meanRecall()).isEqualTo(1.0);
    }

    // -- the unmeasured reasons ----------------------------------------------------------------------------

    @Test
    void twoQueries_areUnmeasuredNoQueries_andTheResultCarriesTwo() {
        Script script = new Script(PciCanaryTest::perfect);

        Result r = canary(2, script).run(TARGET, "after_build");

        assertThat(r.state()).isEqualTo(State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("no_queries");
        assertThat(r.queries()).isEqualTo(2);
        assertThat(r.minRecall()).isNull();
        assertThat(r.meanRecall()).isNull();
        assertThat(script.hnswCalls.get()).as("no statement ran").isZero();
        assertThat(PciCanary.line(r)).contains("queries=2").contains("state=unmeasured").contains("reason=no_queries");
    }

    @Test
    void identicalVectors_countOnce_soThreeEntriesOfTwoDistinctQueriesAreNoQueries() {
        List<PciQueryRingReader.RingEntry> entries = new ArrayList<>();
        entries.add(new PciQueryRingReader.RingEntry(MODEL, vec(1), OffsetDateTime.now()));
        entries.add(new PciQueryRingReader.RingEntry(MODEL, vec(1), OffsetDateTime.now()));
        entries.add(new PciQueryRingReader.RingEntry(MODEL, vec(2), OffsetDateTime.now()));
        entries.add(new PciQueryRingReader.RingEntry("another-model", vec(3), OffsetDateTime.now()));
        entries.add(new PciQueryRingReader.RingEntry(MODEL, null, OffsetDateTime.now()));

        Result r = canary((t, c) -> entries, new Script(PciCanaryTest::perfect)).run(TARGET, "daily");

        assertThat(r.reason()).isEqualTo("no_queries");
        assertThat(r.queries()).isEqualTo(2);
    }

    @Test
    void thePlanThatDoesNotNameTheIndex_isUnmeasuredIndexNotUsed_andWarnsWithTheTopNode() {
        Script script = new Script(PciCanaryTest::perfect);
        script.plan = PLAN_SEQ;

        Result r = canary(5, script).run(TARGET, "after_build");

        assertThat(r.state()).isEqualTo(State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("index_not_used");
        assertThat(r.queries()).isEqualTo(5);
        assertThat(script.hnswCalls.get()).as("stopped at the first statement").isEqualTo(1);
        assertThat(script.exactCalls.get()).isZero();
        assertThat(logs.list).anySatisfy(e -> {
            assertThat(e.getLevel().toString()).isEqualTo("WARN");
            assertThat(e.getFormattedMessage()).contains("event=pci_canary_index_not_used")
                .contains("index=pci_abc").contains("top=\"Limit\"").contains("Seq Scan on chunks_x");
        });
    }

    @Test
    void aStatementTheRouterSentExact_isIndexNotUsed() {
        Script script = new Script(PciCanaryTest::perfect);
        script.routedExact = true;

        Result r = canary(5, script).run(TARGET, "daily");

        assertThat(r.reason()).isEqualTo("index_not_used");
        assertThat(r.detail()).isEqualTo("routed_exact");
    }

    @Test
    void aMissingPlan_isAnError_notAGreen() {
        Script script = new Script(PciCanaryTest::perfect);
        script.plan = null;

        Result r = canary(5, script).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("error");
        assertThat(r.queries()).isEqualTo(5);
    }

    @Test
    void aFailingStatement_isUnmeasuredError_andNeverThrows() {
        Script script = new Script(PciCanaryTest::perfect);
        script.failAt = new IllegalStateException("no search permit within 10000 ms");

        Result r = canary(5, script).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("error");
        assertThat(r.queries()).isEqualTo(5);
        assertThat(r.top1Misses()).isZero();
    }

    /** A driver error can quote the value that failed, and in the canary's statements that value is a query vector. */
    @Test
    void anErrorLine_neverCarriesAVectorTheDriverQuoted() {
        String quoted = "[0.1234567,0.2345678,0.3456789,0.4567891,0.5678912]";
        Script script = new Script(PciCanaryTest::perfect);
        script.failAt = new IllegalStateException("invalid input syntax for type vector: " + quoted);

        canary(5, script).run(TARGET, "daily");
        canary((t, c) -> {
            throw new IllegalStateException("could not read ring near " + quoted);
        }, new Script(PciCanaryTest::perfect)).run(TARGET, "daily");

        var failed = logs.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.contains("event=pci_canary_failed")).toList();
        assertThat(failed).as("both failures were logged").hasSize(2);
        assertThat(failed).allSatisfy(m -> assertThat(m).doesNotContain("0.1234567").doesNotContain("0.5678912")
            .contains("[vector]"));
    }

    @Test
    void aFailingRingRead_isUnmeasuredError_withZeroQueries() {
        Result r = canary((t, c) -> {
            throw new IllegalStateException("db down");
        }, new Script(PciCanaryTest::perfect)).run(TARGET, "daily");

        assertThat(r.state()).isEqualTo(State.UNMEASURED);
        assertThat(r.reason()).isEqualTo("error");
        assertThat(r.queries()).isZero();
    }

    @Test
    void anEmptyExactPage_isAnError_notAGreen() {
        Script script = new Script((q, k) -> List.of());
        script.exactRows = 0;

        Result r = canary(4, script).run(TARGET, "daily");

        assertThat(r.reason()).isEqualTo("error");
        assertThat(r.detail()).isEqualTo("exact_empty");
    }

    @Test
    void aRunThatPassesItsLimit_endsAsAnError() {
        AtomicLong clock = new AtomicLong();
        Script script = new Script((q, k) -> {
            clock.addAndGet(PciCanaryPolicy.RUN_LIMIT.toNanos() + 1);
            return exactPage(k);
        });

        Result r = new PciCanary((t, c) -> ring(5), script, java.time.Clock.systemUTC(), clock::get).run(TARGET, "daily");

        assertThat(r.reason()).isEqualTo("error");
        assertThat(r.detail()).isEqualTo("run_limit");
        assertThat(r.queries()).isEqualTo(5);
    }

    // -- the log line ---------------------------------------------------------------------------------------

    @Test
    void theLogLine_hasEveryField() {
        Result green = canary(4, new Script(PciCanaryTest::perfect)).run(TARGET, "vacuum");

        assertThat(PciCanary.line(green)).isEqualTo("event=pci_canary index=pci_abc collection="
            + TARGET.collection() + " tenant=t1 trigger=vacuum queries=4 min_recall=1.0000 mean_recall=1.0000 "
            + "top1_misses=0 state=green");
    }

    @Test
    void policyConstants_areTheDecidedOnes() {
        assertThat(PciCanaryPolicy.KS).containsExactly(40, 60, 80, 100, 120);
        assertThat(PciCanaryPolicy.EXACT_K).isEqualTo(120);
        assertThat(PciCanaryPolicy.MAX_QUERIES).isEqualTo(10);
        assertThat(PciCanaryPolicy.MIN_QUERIES).as("Sam, decision 2 and gate finding S4").isEqualTo(3);
        assertThat(PciCanaryPolicy.RED_MEAN_BELOW).isEqualTo(0.99);
        assertThat(PciCanaryPolicy.VACUUM_MIN_INTERVAL).hasHours(6);
        assertThat(PciCanaryPolicy.STALE_AFTER).hasHours(24);
        assertThat(PciCanaryPolicy.PASS_BUDGET).hasSeconds(60);
    }

    // -- the re-measure after a REINDEX (RDR-230 Technical Design 3, nexus-4lnn1.1.10) --------------------------------

    static List<float[]> sample(int n) {
        List<float[]> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            out.add(vec(i));
        }
        return out;
    }

    @Test
    void remeasure_runsTheGivenQueries_andNeverReadsTheRing() {
        AtomicInteger ringReads = new AtomicInteger();
        Script script = new Script(PciCanaryTest::perfect);
        PciCanary canary = new PciCanary((t, c) -> {
            ringReads.incrementAndGet();
            return ring(0);
        }, script);

        Result r = canary.remeasure(TARGET, "after_reindex", sample(10));

        assertThat(r.state()).isEqualTo(State.GREEN);
        assertThat(r.trigger()).isEqualTo("after_reindex");
        assertThat(r.queries()).isEqualTo(10);
        assertThat(ringReads.get()).as("the same in-memory queries, not the ring's").isZero();
        assertThat(script.hnswCalls.get()).isEqualTo(50);
        assertThat(script.exactCalls.get()).isEqualTo(10);
    }

    @Test
    void remeasure_withFewerThanThreeQueries_isUnmeasured_noQueries() {
        PciCanary canary = canary(0, new Script(PciCanaryTest::perfect));

        Result r = canary.remeasure(TARGET, "after_reindex", sample(2));

        assertThat(r.state()).isEqualTo(State.UNMEASURED);
        assertThat(r.reason()).isEqualTo(PciCanary.NO_QUERIES);
        assertThat(r.queries()).isEqualTo(2);
    }

    @Test
    void remeasure_scoresLikeARun_aRedSampleStaysRedUntilTheIndexIsRight() {
        // A page that misses the nearest row at every k: a top-1 miss, red.
        Script script = new Script((q, k) -> {
            List<Hit> page = new ArrayList<>(exactPage(k + 1));
            page.remove(0);
            return page;
        });
        PciCanary canary = canary(0, script);
        List<float[]> red = sample(10);

        Result still = canary.remeasure(TARGET, "after_reindex", red);

        assertThat(still.state()).isEqualTo(State.RED);
        assertThat(still.top1Misses()).isEqualTo(10);
        assertThat(still.redSample()).as("a red re-measure keeps its sample for the next one").hasSize(10);
        assertThat(canary(0, new Script(PciCanaryTest::perfect)).remeasure(TARGET, "after_reindex", red).state())
            .as("the same queries on a good index").isEqualTo(State.GREEN);
    }

    /**
     * {@code PciCanarySchedule#remeasure}: the REINDEX's measurement goes through the runner (with the sample when there
     * is one, the ring's queries when there is not), is recorded as the index's latest result, consumes a pending
     * trigger, stamps the last run, and keeps a no-queries result pending.
     */
    @Test
    void theSchedulesRemeasure_runsTheRunnerWithTheSample_andRecordsTheResultLikeAScheduledRun() {
        List<List<float[]>> sampled = new ArrayList<>();
        List<String> ringRuns = new ArrayList<>();
        PciCanary real = canary(10, new Script(PciCanaryTest::perfect));
        PciCanarySchedule.Runner spy = new PciCanarySchedule.Runner() {
            @Override public Result run(Target target, String trigger) {
                ringRuns.add(trigger);
                return real.run(target, trigger);
            }

            @Override public Result remeasure(Target target, String trigger, List<float[]> queries) {
                sampled.add(queries);
                return real.remeasure(target, trigger, queries);
            }
        };
        var schedule = new PciCanarySchedule(spy, java.time.Clock.systemUTC(), System::nanoTime);
        schedule.built(TARGET.index());
        assertThat(schedule.pending(TARGET.index())).isEqualTo(PciCanarySchedule.AFTER_BUILD);
        List<float[]> redSample = sample(10);

        Result withSample = schedule.remeasure(TARGET, redSample);

        assertThat(sampled).as("the sample reached the runner").containsExactly(redSample);
        assertThat(ringRuns).isEmpty();
        assertThat(withSample.state()).isEqualTo(State.GREEN);
        assertThat(withSample.trigger()).isEqualTo(PciCanarySchedule.AFTER_REINDEX);
        assertThat(schedule.latest(TARGET.index())).isSameAs(withSample);
        assertThat(schedule.results()).containsKey(TARGET.index());
        assertThat(schedule.pending(TARGET.index())).as("a measured result consumes the pending trigger").isNull();
        // Run due now? it was just measured: nothing is due.
        assertThat(schedule.runPass(List.of(TARGET)).ran()).isZero();

        // No sample (the canary was not red): the runner measures through the ring, labelled after_reindex.
        Result viaRing = schedule.remeasure(TARGET, null);
        assertThat(ringRuns).containsExactly(PciCanarySchedule.AFTER_REINDEX);
        assertThat(viaRing.trigger()).isEqualTo(PciCanarySchedule.AFTER_REINDEX);
        assertThat(schedule.latest(TARGET.index())).isSameAs(viaRing);
    }

    @Test
    void theSchedulesRemeasure_withTooFewQueries_staysPending_forTheNextPassToTry() {
        PciCanary real = canary(0, new Script(PciCanaryTest::perfect));
        var schedule = new PciCanarySchedule(real, java.time.Clock.systemUTC(), System::nanoTime);

        Result r = schedule.remeasure(TARGET, sample(1));

        assertThat(r.reason()).isEqualTo(PciCanary.NO_QUERIES);
        assertThat(schedule.pending(TARGET.index())).isEqualTo(PciCanarySchedule.AFTER_REINDEX);
    }

    /**
     * RDR-229 P4.1 (nexus-p2m1x.35, P41-R): a name-predicate target is read at STATEMENT time. Once gate 3 has latched the name family is retired (the drop
     * removes the name columns), so a target built before the latch and run after it is refused and never reaches the name {@code plain_search}.
     */
    @Test
    void aNameTargetIsRefusedOnceGate3Holds_andStillSelectsByNameBefore() {
        dev.nexus.service.datamove.Gate3 latched = () -> true;
        assertThat(TARGET.collectionId()).as("the fixture is a name-predicate target").isNull();

        org.assertj.core.api.Assertions.assertThatThrownBy(() -> TARGET.selector(latched, null))
            .isInstanceOf(IllegalStateException.class)
            .hasMessageContaining("name-predicate index target is retired once gate 3 has latched");

        CollectionSelector before = TARGET.selector(dev.nexus.service.datamove.Gate3.never(), null);
        assertThat(before.byId()).as("gate 3 has not latched: the name selector, as before").isFalse();
        assertThat(before.names()).containsExactly(TARGET.collection());
    }
}
