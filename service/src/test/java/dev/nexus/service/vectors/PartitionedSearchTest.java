// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.vectors.SearchPartitionPlanner.Arm;
import dev.nexus.service.vectors.SearchPartitionPlanner.ArmKind;
import dev.nexus.service.vectors.SearchPartitionPlanner.Outcome;
import dev.nexus.service.vectors.SearchPartitionPlanner.Plan;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.sql.SQLException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-270 (nexus-w47y6.14, fix round r2): the arm loop of {@link PartitionedSearch#run}, with a stub arm statement so the order of
 * arms and the failures are told by the test, not by a clock: which typed failure wins, what a failed arm stops, which budget is named,
 * and the per-arm phase lines every outcome logs (critique SB1, SB2, significant 5).
 */
class PartitionedSearchTest {

    private static final int SEARCH_BOUND_MS = 30_000;
    private static final long FANOUT_BUDGET_MS = 20_000L;

    private ListAppender<ILoggingEvent> appender;
    private Logger logger;
    private Level savedLevel;

    @BeforeEach
    void captureLog() {
        logger = (Logger) LoggerFactory.getLogger(PartitionedSearch.class);
        savedLevel = logger.getLevel();
        logger.setLevel(Level.DEBUG);
        appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
    }

    @AfterEach
    void releaseLog() {
        logger.detachAppender(appender);
        logger.setLevel(savedLevel);
    }

    private static Plan planOf(String... names) {
        List<Arm> arms = new ArrayList<>();
        for (int i = 0; i < names.length; i++) {
            arms.add(new Arm(names[i], i + 1, ArmKind.PCI, true, true));
        }
        return new Plan(Outcome.PARTITIONED, arms, names.length, 0);
    }

    private static List<String> collections(Plan plan) {
        return plan.arms().stream().map(Arm::collection).toList();
    }

    private static SQLException cancel() {
        return new SQLException("canceling statement due to statement timeout", "57014");
    }

    private static PgVectorRepository.Candidate row(String collection, double distance) {
        return new PgVectorRepository.Candidate(distance, collection + "-id", collection, Map.of("collection", collection));
    }

    private List<PgVectorRepository.Candidate> run(Plan plan, int workers, PartitionedSearch.ArmStatement statement) {
        return PartitionedSearch.run("t", 10, collections(plan), plan, workers, RequestDeadlineProbe.NONE, FANOUT_BUDGET_MS,
            SEARCH_BOUND_MS, statement);
    }

    private List<String> lines(String eventPrefix) {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.startsWith(eventPrefix)).toList();
    }

    private static Map<String, String> kv(String line) {
        var out = new java.util.LinkedHashMap<String, String>();
        for (String tok : line.split(" ")) {
            int eq = tok.indexOf('=');
            if (eq > 0) out.putIfAbsent(tok.substring(0, eq), tok.substring(eq + 1));
        }
        return out;
    }

    // ---- both typed failures at once --------------------------------------------------------------------------------

    /**
     * Two arms run together: one is cut by its own search bound, the other by the fan-out budget. The statement timeout wins, because it
     * is the one a retry will not cure; the exhausted arm's collection is not named in it. A latch holds both arms in flight until each
     * has started, so neither failure stops the other from running.
     */
    @Test
    void whenBothTypedFailuresOccur_theStatementTimeoutWins_andNamesOnlyTheArmThatTimedOut() {
        Plan plan = planOf("a", "b");
        CountDownLatch both = new CountDownLatch(2);
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            both.countDown();
            try {
                assertThat(both.await(10, TimeUnit.SECONDS)).as("both arms were in flight").isTrue();
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
            if (arm.collection().equals("a")) {
                runState.limiter = PgVectorRepository.Limiter.SEARCH;
                throw new RuntimeException(cancel());
            }
            throw new PgVectorRepository.FanoutBudgetSpentException("fan-out budget spent");
        };

        assertThatThrownBy(() -> run(plan, 2, statement))
            .isInstanceOfSatisfying(SearchStatementTimeoutException.class,
                e -> assertThat(e.namedCollections()).as("only the arm its own bound cut").containsExactly("a"));
        assertThat(lines("event=search_partition_failed")).hasSize(1);
        assertThat(lines("event=search_partition_failed").get(0)).contains("reason=search_statement_timeout");
    }

    // ---- a failed arm stops further launches ------------------------------------------------------------------------

    /** One worker, three arms, the first is cut by its bound: the other two never start, and the timeout names the arm that timed out. */
    @Test
    void aTimedOutArm_stopsFurtherLaunches_andTheTimeoutNamesOnlyTheArmsThatTimedOut_notTheUnlaunchedOnes() {
        Plan plan = planOf("a", "b", "c");
        AtomicInteger started = new AtomicInteger();
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            started.incrementAndGet();
            runState.limiter = PgVectorRepository.Limiter.SEARCH;
            throw new RuntimeException(cancel());
        };

        assertThatThrownBy(() -> run(plan, 1, statement))
            .isInstanceOfSatisfying(SearchStatementTimeoutException.class,
                e -> assertThat(e.namedCollections()).containsExactly("a"));
        assertThat(started.get()).as("the loop stopped launching at the first failure").isEqualTo(1);
        assertThat(lines("event=search_partition_arm")).as("an arm that never started has no phases to log").hasSize(1);
    }

    /** One worker, three arms, the first is out of fan-out budget: the other two never start, and the exhaustion names the failed arm and the unlaunched ones. */
    @Test
    void anExhaustedArm_stopsFurtherLaunches_andTheExhaustionNamesTheFailedArmAndTheUnlaunchedOnes() {
        Plan plan = planOf("a", "b", "c");
        AtomicInteger started = new AtomicInteger();
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            started.incrementAndGet();
            throw new PgVectorRepository.FanoutBudgetSpentException("fan-out budget spent");
        };

        assertThatThrownBy(() -> run(plan, 1, statement))
            .isInstanceOfSatisfying(SearchFanoutExhaustedException.class, e -> {
                assertThat(e.unfinishedCollections()).containsExactly("a", "b", "c");
                assertThat(e.cut()).isEqualTo(SearchFanoutExhaustedException.Cut.FANOUT_BUDGET);
            });
        assertThat(started.get()).isEqualTo(1);
    }

    // ---- which budget cut the search --------------------------------------------------------------------------------

    @Test
    void aSpentFanoutBudget_isTheFanoutCut_withTheBoundInTheBodyAndTheMessage() {
        Plan plan = planOf("a");
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            runState.limiter = PgVectorRepository.Limiter.FANOUT;
            throw new RuntimeException(cancel());
        };

        assertThatThrownBy(() -> run(plan, 1, statement))
            .isInstanceOfSatisfying(SearchFanoutExhaustedException.class, e -> {
                assertThat(e.cut()).isEqualTo(SearchFanoutExhaustedException.Cut.FANOUT_BUDGET);
                assertThat(e.getMessage()).contains("fan-out").contains(Long.toString(FANOUT_BUDGET_MS));
                assertThat(e.body()).containsEntry("cut", "fanout_budget").containsEntry("bound_ms", FANOUT_BUDGET_MS);
            });
        assertThat(lines("event=search_partition_failed").get(0)).contains("reason=search_fanout_exhausted").contains("cut=fanout_budget");
    }

    @Test
    void aSpentRequestBudget_isTheRequestCut_namedInTheMessageAndTheBody_withNoFanoutBound() {
        Plan plan = planOf("a");
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            throw new RequestDeadlineExceededException("request budget spent", RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS);
        };

        assertThatThrownBy(() -> run(plan, 1, statement))
            .isInstanceOfSatisfying(SearchFanoutExhaustedException.class, e -> {
                assertThat(e.cut()).isEqualTo(SearchFanoutExhaustedException.Cut.REQUEST_BUDGET);
                assertThat(e.getMessage()).contains("request budget").doesNotContain("fan-out");
                assertThat(e.body()).containsEntry("cut", "request_budget").doesNotContainKey("bound_ms");
            });
    }

    @Test
    void aStatementCutByTheRequestsBound_isTheRequestCut() {
        Plan plan = planOf("a");
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            runState.limiter = PgVectorRepository.Limiter.REQUEST;
            throw new RuntimeException(cancel());
        };

        assertThatThrownBy(() -> run(plan, 1, statement))
            .isInstanceOfSatisfying(SearchFanoutExhaustedException.class,
                e -> assertThat(e.cut()).isEqualTo(SearchFanoutExhaustedException.Cut.REQUEST_BUDGET));
    }

    // ---- the per-arm phase lines and the summary --------------------------------------------------------------------

    private static void phases(PgVectorRepository.ArmRun runState, boolean exact, boolean wide) {
        var ph = runState.phases;
        ph.permitWaitNanos = 3_000_000L;
        ph.setupNanos = 4_000_000L;
        ph.probeNanos = 5_000_000L;
        ph.statementNanos = 6_000_000L;
        ph.exact = exact;
        ph.walkedWide = wide;
        ph.route = exact ? "exact" : "hnsw@1000";
    }

    /** SB2: a successful search logs the five phases of every arm, and its summary says outcome=ok. */
    @Test
    void everyArmLogsItsFivePhases_andTheSummaryLogsOutcomeOk() {
        Plan plan = planOf("a", "b");
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            phases(runState, arm.collection().equals("a"), arm.collection().equals("b"));
            return List.of(row(arm.collection(), 0.1));
        };

        var page = run(plan, 2, statement);

        assertThat(page).hasSize(2);
        var arms = lines("event=search_partition_arm").stream().map(PartitionedSearchTest::kv).toList();
        assertThat(arms).hasSize(2);
        for (var arm : arms) {
            assertThat(arm).containsKeys("collection", "exact", "walked_wide", "route", "permit_wait_ms", "setup_ms", "probe_ms",
                "statement_ms", "outcome").containsEntry("permit_wait_ms", "3").containsEntry("setup_ms", "4")
                .containsEntry("probe_ms", "5").containsEntry("statement_ms", "6").containsEntry("outcome", "ok");
        }
        assertThat(arms.stream().filter(m -> m.get("collection").equals("a")).findFirst().get()).containsEntry("exact", "true").containsEntry("route", "exact");
        var summary = lines("event=search_partitioned");
        assertThat(summary).hasSize(1);
        assertThat(kv(summary.get(0))).containsEntry("arms", "2").containsEntry("outcome", "ok").containsEntry("l", "1");
    }

    /** SB2: the failed search still logs the phases of the arms that ran, with the outcome of each, and a summary with outcome=error. */
    @Test
    void aFailedSearch_stillLogsTheArmPhasesAndASummaryWithOutcomeError() {
        Plan plan = planOf("a", "b");
        CountDownLatch both = new CountDownLatch(2);
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            phases(runState, true, false);
            both.countDown();
            try {
                both.await(10, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
            if (arm.collection().equals("a")) {
                return List.of(row("a", 0.1));
            }
            runState.limiter = PgVectorRepository.Limiter.FANOUT;
            throw new RuntimeException(cancel());
        };

        assertThatThrownBy(() -> run(plan, 2, statement)).isInstanceOf(SearchFanoutExhaustedException.class);

        var arms = lines("event=search_partition_arm").stream().map(PartitionedSearchTest::kv).toList();
        assertThat(arms).as("both arms ran, so both are logged, the failed one too").hasSize(2);
        assertThat(arms.stream().filter(m -> m.get("collection").equals("a")).findFirst().get()).containsEntry("outcome", "ok");
        var failed = arms.stream().filter(m -> m.get("collection").equals("b")).findFirst().get();
        assertThat(failed).containsEntry("outcome", "fanout_exhausted").containsEntry("permit_wait_ms", "3").containsEntry("statement_ms", "6");
        var summary = lines("event=search_partitioned");
        assertThat(summary).as("the failed search has its summary line").hasSize(1);
        assertThat(kv(summary.get(0))).containsEntry("p", "2").containsEntry("o", "0").containsEntry("arms", "2").containsEntry("outcome", "error");
    }

    @Test
    void anArmThatFailsWithAnythingElse_isLoggedAsAnError_andTheSearchRethrowsIt() {
        Plan plan = planOf("a");
        PartitionedSearch.ArmStatement statement = (arm, route, runState, requestDeadline, fanoutDeadline) -> {
            throw new IllegalStateException("boom");
        };

        assertThatThrownBy(() -> run(plan, 1, statement)).isInstanceOf(IllegalStateException.class).hasMessage("boom");
        assertThat(kv(lines("event=search_partition_arm").get(0))).containsEntry("outcome", "error");
        assertThat(kv(lines("event=search_partitioned").get(0))).containsEntry("outcome", "error");
    }
}
