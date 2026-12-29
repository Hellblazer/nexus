// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.jooq.impl.DSL.table;

/**
 * nexus-qouqu.1.18: the progress deadline cancels the CALL, but the pg_background chunk worker it launched keeps running
 * (statement_timeout, lock_timeout and worker_timeout are 0 in it) and nothing else starts while it lives. Past the bound,
 * measured from when no CALL supervises it, the engine pages the move that owns it, and ends it only if it is waiting on a
 * lock. The page goes once the worker is gone and the move has completed another chunk.
 */
class PriorWorkerBoundIntegrationTest extends PriorWorkerTestBase {

    private static final String SLOW = "slow-stamp-template.sql";

    @Test
    void aWorkerBlockedPastTheBound_isEnded_andThePageGoesOnceTheMoveAdvances() throws Exception {
        String label = "m-held";
        register(label, "plain_rows", 5_000, 0, SLOW);
        var w = quickDeadlineWorker();
        w.priorWorkerBound = Duration.ofSeconds(25);
        w.priorWorkerLockWait = Duration.ofSeconds(2);
        var calls = new AtomicInteger();
        w.beforeCallHook = calls::incrementAndGet;
        holdRows();

        w.runCycle();   // the deadline cancels the CALL
        var survivors = chunkWorkers();
        assertThat(survivors).as("the chunk worker outlives its cancelled CALL: %s %s", w.states().state(label), events("data_move_failed")).hasSize(1);
        int survivor = survivors.get(0);

        w.runCycle();   // inside its bound: the move waits for it
        assertThat(alive(survivor)).isTrue();
        assertThat(calls.get()).as("no CALL while a chunk worker lives").isOne();
        assertThat(listed(status(w, clock))).isEmpty();

        awaitWorkerAge(survivor, w.priorWorkerBound);
        clock.advance(Duration.ofMinutes(5));
        var asItIsEnded = sampleAsTheWorkerIsEnded(w);
        w.runCycle();   // past the bound and waiting on a lock: ended, and the next CALL starts and blocks the same way
        assertThat(alive(survivor)).as("the blocked worker is ended while the lock is still held").isFalse();
        assertThat(calls.get()).isEqualTo(2);
        assertThat(events("data_move_prior_worker_terminated")).singleElement()
            .satisfies(m -> assertThat(m).contains("pid=" + survivor).contains("exited=true"));
        assertThat(events("data_move_needs_operator")).singleElement()
            .satisfies(m -> assertThat(m).contains("label=\"m-held\"").contains("step=prior_worker").contains("is being ended"));
        assertThat(asItIsEnded).singleElement().satisfies(s -> assertThat(step(s)).isEqualTo("prior_worker_gone"));
        JsonNode paged = status(w, clock);
        assertThat(listed(paged)).containsExactly(label);
        assertThat(what(paged, label)).contains("needs an operator");

        release();   // the second CALL's worker commits its chunk
        awaitNoChunkWorkers();
        w.progressLimit = Duration.ofMinutes(5);
        clock.advance(Duration.ofMinutes(20));
        CompletableFuture<Integer> healthy = CompletableFuture.supplyAsync(w::runCycle);
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (w.states().call(label).isEmpty() || progress(label).done() < 3) {
            assertThat(System.nanoTime()).as("the next CALL never completed a chunk").isLessThan(deadline);
            Thread.sleep(50);
        }
        JsonNode recovered = status(w, clock);
        assertThat(DataMoveRuns.activeRun(ctx(), label).completedAt()).as("the move still has chunks left").isNull();
        assertThat(listed(recovered)).as("a move that is advancing again no longer needs an operator").isEmpty();
        assertThat(recovered.get("data_moves_need_operator").asBoolean()).isFalse();
        assertThat(what(recovered, label)).doesNotContain("needs an operator");
        healthy.get();

        var run = DataMoveRuns.activeRun(ctx(), label);
        assertThat(run.completedAt()).isNotNull();
        assertThat(run.done()).isEqualTo(run.total()).isEqualTo(20);
        assertThat(DataMoveRuns.reconciled(ctx(), run.runId())).as("boundaries and affected rows agree").isTrue();
        assertEveryRowMovedOnce("plain_rows", ROWS);
        // the entry the client and nx doctor read is the shape of the fixtures their tests are written against
        assertShape(paged, "ended.json");
        assertThat(recovered.get("data_moves_need_operator_moves")).isEmpty();
    }

    @Test
    void aSlowWorkingChunkPastTheBound_isPagedNeverKilled_andOnlyItsOwnMove() throws Exception {
        register("m-slow", "plain_rows", ROWS, 0, "sleeping-stamp-template.sql");   // one chunk, twenty seconds of work
        register("m-behind", "tenant_rows", 50, 0);
        var w = quickDeadlineWorker();
        w.priorWorkerBound = Duration.ofSeconds(8);

        w.runCycle();
        var survivors = chunkWorkers();
        assertThat(survivors).hasSize(1);
        int survivor = survivors.get(0);

        awaitWorkerAge(survivor, w.priorWorkerBound);   // past it by the database's clock too
        clock.advance(Duration.ofMinutes(5));
        w.runCycle();
        w.runCycle();

        assertThat(alive(survivor)).as("a chunk that is working is never ended").isTrue();
        assertThat(events("data_move_prior_worker_terminated")).isEmpty();
        JsonNode paged = status(w, clock);
        assertThat(listed(paged)).as("the move that owns the worker, not the one waiting behind it").containsExactly("m-slow");
        assertThat(what(paged, "m-behind")).doesNotContain("needs an operator");
        assertShape(paged, "overdue.json");

        awaitNoChunkWorkers();   // it commits
        w.progressLimit = Duration.ofMinutes(5);
        clock.advance(Duration.ofMinutes(20));
        w.runCycle();

        assertThat(DataMoveRuns.activeRun(ctx(), "m-slow").completedAt()).isNotNull();
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertThat(listed(status(w, clock))).isEmpty();
    }

    @Test
    void afterARestart_theSurvivingWorkerIsFoundBoundedAndLogged() throws Exception {
        String label = "m-restart";
        register(label, "plain_rows", 25_000, 0);
        holdRows();
        quickDeadlineWorker().runCycle();
        var survivors = chunkWorkers();
        assertThat(survivors).hasSize(1);
        int survivor = survivors.get(0);

        var restarted = quickDeadlineWorker();   // nothing in memory: the row and pg_stat_activity are all it has
        restarted.priorWorkerLockWait = Duration.ofSeconds(1);
        var calls = new AtomicInteger();
        restarted.beforeCallHook = calls::incrementAndGet;
        clock.advance(Duration.ofMinutes(1));
        restarted.runCycle();

        assertThat(events("data_move_prior_worker_found")).anySatisfy(m -> assertThat(m).contains("pid=" + survivor));
        assertThat(events("data_move_waiting_for_prior_workers")).anySatisfy(m -> assertThat(m).contains("pid=" + survivor));
        assertThat(what(status(restarted, clock), label)).startsWith("blocked: m-restart: waiting for earlier chunk workers to exit");
        assertThat(alive(survivor)).as("the bound starts when this engine first sees it").isTrue();

        clock.advance(Duration.ofMinutes(11));
        restarted.runCycle();

        assertThat(alive(survivor)).isFalse();
        assertThat(events("data_move_prior_worker_terminated")).anySatisfy(m -> assertThat(m).contains("pid=" + survivor));
    }

    @Test
    void aBlockedWorkerOfAPausedMoveIsEnded_andThePausedMoveIsNotPaged() throws Exception {
        String label = "m-paused";
        register(label, "plain_rows", 25_000, 0);
        var w = quickDeadlineWorker();
        w.priorWorkerLockWait = Duration.ofSeconds(1);
        holdRows();
        w.runCycle();
        var survivors = chunkWorkers();
        assertThat(survivors).hasSize(1);
        int survivor = survivors.get(0);
        ctx().update(table("nexus", "data_moves"))
            .set(DSL.field(DSL.name("paused_at"), OffsetDateTime.class), OffsetDateTime.now())
            .set(DSL.field(DSL.name("paused_by"), String.class), "test")
            .where(DSL.field(DSL.name("label"), String.class).eq(label)).execute();

        clock.advance(Duration.ofMinutes(1));
        w.runCycle();
        clock.advance(Duration.ofMinutes(11));
        w.runCycle();

        assertThat(alive(survivor)).as("its chunk had committed nothing: ending it loses no work").isFalse();
        assertThat(events("data_move_prior_worker_terminated")).singleElement()
            .satisfies(m -> assertThat(m).contains("paused=true"));
        assertThat(listed(status(w, clock))).isEmpty();
    }

    @Test
    void duringALongHealthyCall_theSamplerLiftsThePage() throws Exception {
        String label = "m-sampled";
        register(label, "plain_rows", 5_000, 0, SLOW);
        var w = quickDeadlineWorker();
        w.priorWorkerLockWait = Duration.ofSeconds(1);
        holdRows();
        w.runCycle();
        assertThat(chunkWorkers()).hasSize(1);

        clock.advance(Duration.ofMinutes(11));
        w.progressLimit = Duration.ofMinutes(5);
        // the sweep of this pass ends the worker and finds no new chunk; the lock then goes just before the CALL
        w.beforeCallHook = () -> {
            try {
                release();
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        };
        CompletableFuture<Integer> healthy = CompletableFuture.supplyAsync(w::runCycle);
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (events("data_move_needs_operator").isEmpty() || progress(label).done() < 2) {
            assertThat(System.nanoTime()).as("the CALL never completed a chunk").isLessThan(deadline);
            Thread.sleep(50);
        }

        JsonNode during = status(w, clock);
        assertThat(DataMoveRuns.activeRun(ctx(), label).completedAt()).as("the CALL is still running").isNull();
        assertThat(listed(during)).isEmpty();
        assertThat(what(during, label)).doesNotContain("needs an operator");
        healthy.get();
    }

    @Test
    void aWorkerPagedWhileItsWaitWasYoung_readsGoneFromTheMomentItIsBeingEnded() throws Exception {
        String label = "m-young";
        register(label, "plain_rows", 25_000, 0);
        var w = quickDeadlineWorker();
        w.priorWorkerLockWait = Duration.ofSeconds(15);
        holdRows();
        w.runCycle();
        var survivors = chunkWorkers();
        assertThat(survivors).hasSize(1);
        int survivor = survivors.get(0);

        clock.advance(Duration.ofMinutes(11));
        w.runCycle();   // past the bound, its wait a few seconds old: paged, not ended
        assertThat(alive(survivor)).isTrue();
        assertThat(events("data_move_needs_operator")).singleElement()
            .satisfies(m -> assertThat(m).contains("is still working past its bound").contains("lasted 15 s"));
        assertThat(step(status(w, clock))).isEqualTo("prior_worker");

        awaitWorkerAge(survivor, w.priorWorkerLockWait.plusSeconds(3));
        var asItIsEnded = sampleAsTheWorkerIsEnded(w);
        w.runCycle();

        assertThat(alive(survivor)).isFalse();
        assertThat(asItIsEnded).singleElement().satisfies(s -> assertThat(step(s)).isEqualTo("prior_worker_gone"));
    }

    /** The status bodies read at the point where the sweep has marked a move and is about to end its worker. */
    private List<JsonNode> sampleAsTheWorkerIsEnded(DataMoveWorker w) {
        var samples = new ArrayList<JsonNode>();
        w.priorWorkers.beforeEndHook = () -> {
            w.priorWorkers.beforeEndHook = null;
            try {
                samples.add(status(w, clock));
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        };
        return samples;
    }

    private static String step(JsonNode status) {
        return status.get("data_moves_need_operator_moves").get(0).get("step").asText();
    }

    /** The status body's need-operator entry has the keys and value types of {@code tests/fixtures/.../<fixture>}. */
    private static void assertShape(JsonNode real, String fixture) throws Exception {
        Path root = Path.of("").toAbsolutePath();
        while (root != null && !Files.isDirectory(root.resolve("service/src/main/java"))) {
            root = root.getParent();
        }
        assertThat(root).isNotNull();
        JsonNode pinned = new ObjectMapper().readTree(Files.readString(
            root.resolve("tests/fixtures/data_moves_need_operator_status").resolve(fixture)));
        JsonNode r = real.get("data_moves_need_operator_moves").get(0);
        JsonNode f = pinned.get("data_moves_need_operator_moves").get(0);
        List<String> realKeys = new ArrayList<>();
        r.fieldNames().forEachRemaining(realKeys::add);
        List<String> pinnedKeys = new ArrayList<>();
        f.fieldNames().forEachRemaining(pinnedKeys::add);
        assertThat(realKeys).containsExactlyInAnyOrderElementsOf(pinnedKeys);
        for (String key : pinnedKeys) {
            assertThat(r.get(key).getNodeType()).as("the type of " + key).isEqualTo(f.get(key).getNodeType());
        }
        assertThat(r.get("step").asText()).isEqualTo(f.get("step").asText());
    }
}
