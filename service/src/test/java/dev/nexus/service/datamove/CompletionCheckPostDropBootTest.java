// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229LatchedStore;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.time.Duration;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * RDR-229 P4.0 stage B, completion package (nexus-p2m1x.34, requirements 1, 2 and 3 of design section 6 B3): the engine restarted over P4.1's
 * post-step-2 (POST2) and post-step-5 (POST5) schemas ({@link Rdr229PostDropSchemaFixture}, started from the real latched store) samples the
 * completion check without error, reads every label COMPLETE (a stamp label whose name column is absent is complete: its CHECK went with the
 * column), and lifts the boot floor, which reads the latch and the move and changeset records and never a live gate.
 *
 * <p>Before this change POST2 read the four chunk-family labels INCOMPLETE ("CHECK ... is missing", gate 1 and so gate 2 false), and POST5
 * threw 42703 in {@code danglingTombstones}, {@code liveCollections} and {@code supersededByWaiting}, so {@code completion()} stayed null and the
 * floor stayed closed. The assertions are on the result and the floor, never on a bare 2xx of {@code /v1/status} (which answers 200 either way).
 *
 * <p>One latched store for the class (reaching it takes the real engine's two walks): the POST2 test shapes it, the POST5 test goes on to POST5.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class CompletionCheckPostDropBootTest {

    private static final Duration WAIT = Duration.ofSeconds(120);
    private static final String LIVE = "knowledge__p40cmp__minilm-l6-v2-384__v2";
    private static final String TOMBSTONE = "knowledge__p40cmp__minilm-l6-v2-384__v1";
    /** A tombstone the stamp resolved to its fallback: it names no successor, and its superseded_by_id is its own collection_id. */
    private static final String NO_SUCCESSOR = "knowledge__p40gone__minilm-l6-v2-384__v1";

    private Rdr229LatchedStore store;
    private Rdr229LatchedStore.World world;

    @BeforeAll
    void reach() throws Exception {
        store = Rdr229LatchedStore.reach();
        world = store.seedWorld("p40-completion", LIVE, TOMBSTONE);
        try (Connection su = store.superuser()) {
            DSLContext ctx = Rdr229LatchedStore.ctx(su);
            PgContainerHelper.insertCollection(ctx, world.tenant(), NO_SUCCESSOR);
            ctx.update(DSL.table(DSL.name("nexus", "catalog_collections")))
                .set(DSL.field(DSL.name("superseded_by"), String.class), "gone-successor")
                .set(DSL.field(DSL.name("superseded_by_id"), Long.class), DSL.field(DSL.name("collection_id"), Long.class))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(world.tenant()))
                .and(DSL.field(DSL.name("name"), String.class).eq(NO_SUCCESSOR)).execute();
        }
        store.stopEngine();
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    @Test
    @Order(1)
    void onPost2TheRestartedEngineSamplesEveryLabelCompleteAndLiftsTheFloor() throws Exception {
        try (Connection su = store.superuser()) {
            dev.nexus.service.datamove.P41RealDrop.applyIfPending(su);   // the drop move's real on_complete first (the redefined function bodies and the chunk family's names); the fixture's shape goes on top of it. Leg 2 goes on from leg 1's store, so it is already done there.
            Rdr229PostDropSchemaFixture.apply(Shape.POST2, su);
        }
        store.restartEngine();

        CompletionCheck.Result r = assertReadable(Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments"));
        assertThat(r.supersededByCheckPresent()).as("POST2 keeps the registry's superseded_by and its CHECK").isTrue();
        assertRegistryReads(r);
    }

    @Test
    @Order(2)
    void onPost5TheRestartedEngineSamplesEveryLabelCompleteAndLiftsTheFloor() throws Exception {
        store.stopEngine();
        try (Connection su = store.superuser()) {
            dev.nexus.service.datamove.P41RealDrop.applyIfPending(su);   // the drop move's real on_complete first (the redefined function bodies and the chunk family's names); the fixture's shape goes on top of it. Leg 2 goes on from leg 1's store, so it is already done there.
            Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);
        }
        store.restartEngine();

        CompletionCheck.Result r = assertReadable(Rdr229PostDropSchemaFixture.dropList().stream()
            .map(Rdr229PostDropSchemaFixture.DropColumn::table).collect(Collectors.toSet()));
        assertThat(r.supersededByCheckPresent()).as("the registry CHECK went with superseded_by: nothing is missing, so it does not refuse a gate").isTrue();
        assertThat(r.supersededByWaiting()).as("no registry row waits on a CHECK that is gone").isZero();
        assertRegistryReads(r);
    }

    /**
     * The sample is non-null, every label of a table whose name column is gone is COMPLETE with no reason (non-vacuity: at least the tables
     * named were read), no label is INCOMPLETE, gates 1 and 2 hold, the latch is seen, and the floor lifts (it reads the latch and the records).
     */
    private CompletionCheck.Result assertReadable(Set<String> droppedTables) throws Exception {
        CompletionCheck.Result r = store.awaitCompletion(WAIT);
        assertThat(r).as("completion() returns a result after the restart (a 42703 in the sample leaves it null)").isNotNull();
        List<CompletionCheck.LabelState> ofDropped = r.labels().stream().filter(l -> l.table() != null && droppedTables.contains(l.table())).toList();
        assertThat(ofDropped.stream().map(CompletionCheck.LabelState::table).collect(Collectors.toSet()))
            .as("non-vacuity: the stamp labels of the tables that lost their name column were read").containsAll(
                droppedTables.stream().filter(t -> !t.equals("aspect_extraction_queue") && !t.equals("catalog_collections")).collect(Collectors.toSet()));
        assertThat(ofDropped).as("a label whose name column is absent reads COMPLETE, whatever its CHECK did")
            .allSatisfy(l -> {
                assertThat(l.status()).as("%s on %s: %s", l.label(), l.table(), l.why()).isNotEqualTo(CompletionCheck.Status.INCOMPLETE);
            });
        assertThat(r.incomplete()).as("no label of the read set is incomplete").isEmpty();
        assertThat(r.checks()).as("a CHECK that went with its name column is not reported missing").isNotEmpty()
            .allSatisfy(c -> assertThat(c.present()).as("%s on %s", c.constraint(), c.table()).isTrue());
        assertCountsOnGoneColumns(droppedTables);
        assertThat(r.gate1()).as("gate 1 holds").isTrue();
        assertThat(r.gate2()).as("gate 2 holds").isTrue();
        assertThat(r.gate3Latched()).as("the sample sees the latch row").isTrue();
        assertThat(store.awaitBootFloorHeld(WAIT)).as("the floor lifts: it reads the latch and the records, and the sample behind them was readable").isTrue();
        return r;
    }

    /**
     * The violator count of a CHECK row whose name column is gone reads nothing and says zero (it ran {@code nullif(t.collection, '')} and raised
     * 42703). Reached only for a CHECK that is NOT VALID, which a dropped column cannot be, but the counts route calls it for any listed row.
     */
    private void assertCountsOnGoneColumns(Set<String> tablesThatLostTheirColumn) throws Exception {
        int examined = 0;
        try (Connection su = store.superuser()) {
            DSLContext ctx = Rdr229LatchedStore.ctx(su);
            for (P31Checks.Row row : P31Checks.load()) {
                if (row.hasCheck() && !"-".equals(row.nameColumn()) && tablesThatLostTheirColumn.contains(row.table())
                    && !CompletionCheck.columnExists(ctx, row.table(), row.nameColumn())) {
                    CompletionCheck.Violators v = CompletionCheck.count(ctx, row, world.tenant());
                    assertThat(v.counted()).as("%s.%s", row.table(), row.nameColumn()).isTrue();
                    assertThat(v.orphans() + v.unstamped()).as("%s.%s", row.table(), row.nameColumn()).isZero();
                    examined++;
                }
            }
        }
        assertThat(examined).as("non-vacuity: rows whose column is gone were counted").isGreaterThanOrEqualTo(4);
    }

    /** The registry reads of the sample and of the per-tenant counts route, by superseded_by_id: live, dangling and self-pointing tombstones. */
    private void assertRegistryReads(CompletionCheck.Result r) throws Exception {
        assertThat(r.dangling().read()).as("the registry was read").isTrue();
        assertThat(r.dangling().total()).as("one tombstone names no successor").isEqualTo(1);
        assertThat(r.dangling().selfIdTotal()).as("and it is the one the stamp resolved to its own id").isEqualTo(1);
        assertThat(r.dangling().byContentType()).containsEntry("knowledge", 1L);
        try (Connection su = store.superuser()) {
            CompletionTenantCounts.Counts c = CompletionTenantCounts.readIn(Rdr229LatchedStore.ctx(su), world.tenant());
            assertThat(c.registryRows()).as("the tenant's three registry rows (live, tombstone to the live one, tombstone to nothing)").isEqualTo(3);
            assertThat(c.liveCollections()).as("one live collection").isEqualTo(1);
            assertThat(c.supersededByWaiting()).isZero();
            assertThat(c.dangling().total()).as("the tenant's counts agree with the sample on the dangling tombstone").isEqualTo(1);
            assertThat(c.dangling().selfIdTotal()).isEqualTo(1);
        }
    }
}
