// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.Rdr229LatchedStore;
import dev.nexus.service.db.P41DropGuard;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C, K4 and the bead's accept line): the post-step-2 boot on the REAL {@code on_complete}. The store is
 * the engine's own P4.1 starting state ({@link Rdr229LatchedStore#reach}: gate 3 latched, the name-key drop move complete), seeded with a live
 * registry row, a tombstone, chunks, manifest rows, an orphaned_at record, topics and assignments; the engine is stopped, the drop move is registered and run to completion by the production worker (a finisher that declares stage B, as the combined engine's will; the
 * stopped engine's own Main does not yet), and the engine boots on that store ({@link Rdr229PostDropSchemaFixtureTest} does the same over the fixture's POST2).
 *
 * <p>What the boot reads of the completion check is pinned, not assumed: the manifest's key reads complete under its new name, and the four stamp
 * labels of the chunk family read incomplete ("CHECK ... is missing": their CHECKs named the columns step 2 dropped), which is stage B's to
 * change (T1 p41-phase-c); the latch row written before the drop is what the boot reads.
 */
class P41DropMoveBootIntegrationTest {

    @Test
    void theEngineBootsOverTheRealOnCompleteAndTheCompletionResultIsTheOneStageBInherits() throws Exception {
        String live = "knowledge__p41boot__minilm-l6-v2-384__v2";
        String tombstone = "knowledge__p41boot__minilm-l6-v2-384__v1";
        try (var store = Rdr229LatchedStore.reach()) {
            var world = store.seedWorld("p41-boot", live, tombstone);
            store.stopEngine();
            try (Connection su = store.superuser()) {
                DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                Map<String, Integer> before = rowCounts(ctx);
                for (String t : List.of("catalog_collections", "chunks", "catalog_document_chunks", "chunk_orphaned_at", "topics", "topic_assignments")) {
                    assertThat(before.get(t)).as("non-vacuity: the seed put a row in %s", t).isGreaterThan(0);
                }
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the store is pre-drop").isTrue();

                // the move as the engine leaves it: the row is registered, and the production worker (the finisher of an engine that declares stage B: this test builds
                // it by hand, with Builds(true, true); the engine's own factory is MainDataMoveWorkerBuildsTest's) runs the REAL on_complete and writes completed_at in the one transaction
                assertThat(P41DropMove.registerIfAbsent(ctx, "p41-boot-it")).isTrue();
                completeThroughTheWorker(store.admin(), store.installer(), ctx);
                assertThat(ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropGuard.LABEL)).fetchOne(0)).as("completed by the worker").isNotNull();
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the real on_complete dropped it").isFalse();
                assertThat(rowCounts(ctx)).as("the drop loses no row").isEqualTo(before);

                store.restartEngine();
                assertThat(store.awaitStatus2xx(Duration.ofSeconds(60))).as("the engine boots over the real drop and answers /v1/status (waited up to 60 s)")
                    .isBetween(200, 299);
                Thread.sleep(3000);
                assertThat(store.statusCode()).as("and still answers after the boot work has had time to run").isBetween(200, 299);
                assertThat(rowCounts(ctx)).as("the engine's boot changed no row count").isEqualTo(before);

                var result = CompletionCheck.evaluate(ctx);
                assertThat(result.labels().stream().filter(l -> l.label().equals(Rdr229SwapMove.validationLabel("catalog_document_chunks"))).findFirst()
                    .orElseThrow().status()).as("the manifest key reads complete under its new name").isEqualTo(CompletionCheck.Status.COMPLETE);
                // The four stamp labels read INCOMPLETE here until stage B's column-aware read (nexus-p2m1x.34): their P3.1 CHECKs name the column the
                // drop took with it. With stage B in the tree the check skips a CHECK whose name column is gone, so every label reads satisfied.
                assertThat(result.labels()).as("non-vacuity: the check read its labels").isNotEmpty();
                assertThat(result.labels().stream().filter(l -> !l.satisfied()).map(CompletionCheck.LabelState::label).toList())
                    .as("no label reads incomplete over the real drop (stage B's column-aware read)").isEmpty();
                assertThat(result.gate3Latched()).as("the latch row written before the drop is still what gate 3 reads").isTrue();
                assertThat(world.liveId()).isPositive();
            }
        }
    }

    private static void completeThroughTheWorker(dev.nexus.service.db.AdminConnection admin, dev.nexus.service.db.DmlUtilsInstaller installer, DSLContext ctx) throws Exception {
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        try (var worker = new DataMoveWorker(admin, installer,
                new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0), "p41-boot-test", clock, new MoveStates(clock),
                new DataMoveFailureHandler(admin, "p41-boot-test", clock), new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {
            for (int i = 0; i < 30 && ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropGuard.LABEL)).fetchOne(0) == null; i++) {
                worker.runCycle();
                clock.advance(Duration.ofMinutes(20));
            }
        }
    }

    private static Map<String, Integer> rowCounts(DSLContext ctx) {
        Map<String, Integer> out = new TreeMap<>();
        for (String t : List.of("catalog_collections", "chunks", "catalog_document_chunks", "chunk_orphaned_at", "topics", "topic_assignments",
            "taxonomy_meta", "taxonomy_centroids", "catalog_documents")) {
            out.put(t, ctx.fetchCount(DSL.table(DSL.name("nexus", t))));
        }
        return out;
    }
}
