// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P3.1 (nexus-p2m1x.17), residual R5 (nexus-p2m1x.44): the operator down-step, {@code db/rdr229/p31-downstep.sql},
 * generated from {@code db/rdr229/p31-checks.tsv} by {@code scripts/rdr229_p31_downstep.py} and run by conexus before a
 * pre-P3.1 engine starts (the cloud revert is relay-mediated and conexus-owned; a local install has no rollback).
 *
 * <p>Run against a real PostgreSQL walked by the product changelog, through {@code db.changelog-test-p31-downstep.xml} (the
 * operator's own file, no SQL text here):
 * <ul>
 *   <li>the three write shapes a pre-P3.1 engine makes (a chunk INSERT with the collection set and collection_id NULL, a
 *       supersede UPDATE with superseded_by_id NULL, a carrier INSERT) fail with 23514 before, succeed after;</li>
 *   <li>no listed constraint remains on ANY relation afterwards: the partitioned {@code chunks} parent and its two-level
 *       leaves included, NOT VALID and validated alike;</li>
 *   <li>the id columns and the identity column stay (an old engine ignores them) and {@code nexus.data_moves} is not
 *       touched; a second run changes nothing; a store that kept the queue table has its CHECK dropped, and one without it
 *       is not an error.</li>
 * </ul>
 */
class Rdr229P31DownStepIntegrationTest {

    private static final Path LIST = Path.of("src", "main", "resources", "db", "rdr229", "p31-checks.tsv");
    private static final Path P41_LIST = Path.of("src", "main", "resources", "db", "rdr229", "p41-idnn-checks.tsv");
    private static final String DOWN_STEP = "db/changelog-test/db.changelog-test-p31-downstep.xml";
    private static final String TENANT = "p31-down";
    private static final String COLLECTION = "code__p31-down__voyage-code-3__v1";
    private static final String OTHER = "code__p31-down-b__voyage-code-3__v1";
    private static final String QUEUE = "aspect_extraction_queue";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    record Row(String table, String idColumn, String constraint) { }

    private static List<Row> checks() throws IOException {
        List<Row> rows = new ArrayList<>();
        for (String line : Files.readAllLines(LIST)) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) continue;
            String[] f = line.split("\t");
            if (!f[3].equals("-")) rows.add(new Row(f[0], f[2], f[3]));
        }
        return rows;
    }

    /** One database per case (a clone of the migrated template, so cheap): each case needs the P3.1 constraints in place. */
    @BeforeEach
    void start() throws Exception {
        pg = PgContainerHelper.start();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterEach
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private void runDownStep() throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su, DOWN_STEP, "databasechangelog_test_p31_downstep", Map.of());
    }

    /** Every pg_constraint row of this name on any relation: the parent, and a partition leaf's copy. */
    private int constraintRows(String name) {
        return ctx.fetchCount(DSL.table(DSL.name("pg_catalog", "pg_constraint")),
            DSL.field(DSL.name("conname"), String.class).eq(name));
    }

    private static String sqlState(Action a) {
        try {
            a.run();
        } catch (Exception e) {
            for (Throwable t = e; t != null; t = t.getCause()) {
                if (t instanceof SQLException se && se.getSQLState() != null) return se.getSQLState() + ": " + se.getMessage();
            }
            throw new AssertionError("failed without a SQLSTATE: " + e, e);
        }
        return "ok";
    }

    private interface Action {
        void run() throws Exception;
    }

    private static byte[] hex(String h) {
        return dev.nexus.service.db.Chash.fromHex(h).toBytes();
    }

    @Test
    void thePreP31WriteShapesFailWith23514BeforeTheDownStep_andSucceedAfterIt() throws Exception {
        PgContainerHelper.insertCollection(ctx, TENANT, COLLECTION);
        PgContainerHelper.insertCollection(ctx, TENANT, OTHER);
        var chunks = dev.nexus.service.jooq.nexus.Tables.CHUNKS;
        var registry = DSL.table(DSL.name("nexus", "catalog_collections"));
        var tenant = DSL.field(DSL.name("tenant_id"), String.class);
        var name = DSL.field(DSL.name("name"), String.class);
        var supersededBy = DSL.field(DSL.name("superseded_by"), String.class);
        var topics = DSL.table(DSL.name("nexus", "topics"));

        Action chunkInsert = () -> ctx.insertInto(chunks)
            .set(chunks.TENANT_ID, TENANT).set(chunks.COLLECTION, COLLECTION).set(chunks.CHASH, hex("44".repeat(32)))
            .set(chunks.EMBEDDING_MODEL, PgContainerHelper.collectionModel(ctx, TENANT, COLLECTION))
            .set(chunks.CHUNK_TEXT, "text").set(chunks.EMBEDDING_1024, Vector.of(new float[1024])).execute();
        Action supersede = () -> ctx.update(registry).set(supersededBy, OTHER)
            .where(tenant.eq(TENANT).and(name.eq(COLLECTION))).execute();
        Action carrier = () -> ctx.insertInto(topics).set(tenant, TENANT)
            .set(DSL.field(DSL.name("label"), String.class), "l").set(DSL.field(DSL.name("collection"), String.class), OTHER)
            .set(DSL.field(DSL.name("created_at"), OffsetDateTime.class), OffsetDateTime.now()).execute();

        assertThat(sqlState(chunkInsert)).as("chunk INSERT, collection set, collection_id NULL").startsWith("23514")
            .contains("chunks_collection_id_check");
        assertThat(sqlState(supersede)).as("supersede UPDATE, superseded_by_id NULL").startsWith("23514")
            .contains("catalog_collections_superseded_by_id_check");
        assertThat(sqlState(carrier)).as("carrier INSERT, id NULL").startsWith("23514").contains("topics_collection_id_check");

        runDownStep();

        assertThat(sqlState(chunkInsert)).as("after the down-step the old engine's chunk INSERT passes").isEqualTo("ok");
        assertThat(sqlState(supersede)).as("and its supersede UPDATE").isEqualTo("ok");
        assertThat(sqlState(carrier)).as("and its carrier INSERT").isEqualTo("ok");
    }

    private static List<Row> p41Checks() throws IOException {
        List<Row> rows = new ArrayList<>();
        for (String line : Files.readAllLines(P41_LIST)) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) continue;
            String[] f = line.split("\t");
            rows.add(new Row(f[0], f[2], f[3]));
        }
        return rows;
    }

    /**
     * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35): vectors-088's CHECK ({@code <id> IS NOT NULL}) is violated by every pre-P3.1 write, which sets the
     * name and no id, exactly as the P3.1 CHECKs are. So the down-step drops them too (p41-idnn-checks.tsv, read by the same generator), or the old
     * engine's carrier INSERT would fail 23514 on them after the P3.1 CHECKs are gone.
     */
    @Test
    void theP41IdNotNullChecksAreDroppedByTheDownStepToo_andAnOldEnginesWritesPassOnEveryOne() throws Exception {
        List<Row> rows = p41Checks();
        assertThat(rows).as("non-vacuity: the eleven tables vectors-088-1 to -10 and -22 guard").hasSize(11);
        long present = rows.stream().filter(r -> constraintRows(r.constraint()) > 0).count();
        assertThat(present).as("non-vacuity: every listed CHECK of a table that exists is there before: 10 (the queue is absent)").isEqualTo(10);

        PgContainerHelper.insertCollection(ctx, TENANT, COLLECTION);
        var topics = DSL.table(DSL.name("nexus", "topics"));
        Action carrier = () -> ctx.insertInto(topics).set(DSL.field(DSL.name("tenant_id"), String.class), TENANT)
            .set(DSL.field(DSL.name("label"), String.class), "l").set(DSL.field(DSL.name("collection"), String.class), COLLECTION)
            .set(DSL.field(DSL.name("created_at"), OffsetDateTime.class), OffsetDateTime.now()).execute();
        assertThat(sqlState(carrier)).as("an old engine's carrier INSERT, id NULL, is refused before the down-step").startsWith("23514");

        runDownStep();

        for (Row r : rows) {
            assertThat(constraintRows(r.constraint())).as("%s on any relation after the down-step", r.constraint()).isZero();
        }
        assertThat(sqlState(carrier)).as("and passes after it: no vectors-088 CHECK is left to refuse it").isEqualTo("ok");
    }

    @Test
    void noListedConstraintRemainsOnAnyRelation_chunksLeavesAndNotValidAndValidatedAlike() throws Exception {
        PgContainerHelper.insertCollection(ctx, TENANT + "-leaf", "code__p31-down-leaf__voyage-code-3__v1");   // creates leaves
        List<Row> rows = checks();
        assertThat(rows).as("non-vacuity: 20 listed CHECKs").hasSize(20);

        // Validated and NOT VALID both: validate a few before the run (an empty table validates at once).
        PgContainerHelper.validateConstraint(su, DSL.table(DSL.name("nexus", "document_highlights")), "document_highlights_collection_id_check");
        PgContainerHelper.validateConstraint(su, DSL.table(DSL.name("nexus", "chunks")), "chunks_collection_id_not_null");

        List<String> present = new ArrayList<>();
        int onLeaves = 0;
        for (Row r : rows) {
            int n = constraintRows(r.constraint());
            if (n > 0) present.add(r.constraint());
            if (r.table().equals("chunks") && n > 1) onLeaves++;
        }
        assertThat(present).as("non-vacuity: every listed constraint of a table that exists is there before: 19 (the queue is absent)")
            .hasSize(19);
        assertThat(onLeaves).as("non-vacuity: the chunks CHECKs are also on the leaves (the parent's drop recurses)").isEqualTo(2);

        runDownStep();

        for (Row r : rows) {
            assertThat(constraintRows(r.constraint())).as("%s on any relation after the down-step", r.constraint()).isZero();
        }
    }

    @Test
    void theIdColumnsAndTheIdentityColumnStay_theRegistryOfMovesIsNotTouched_andASecondRunChangesNothing() throws Exception {
        Table<?> moves = DSL.table(DSL.name("nexus", "data_moves"));
        // the walk itself registered the stamp moves (vectors-070): the registry the down-step must leave alone
        List<String> before = ctx.select(DSL.field(DSL.name("xmin")).cast(org.jooq.impl.SQLDataType.VARCHAR),
                DSL.field(DSL.name("label"), String.class)).from(moves).fetch(r -> r.value1() + ":" + r.value2());
        // the registry also holds develop's moves (the walk registers them too); the stamp moves are the ones this cut owns:
        // one per table that carries a CHECK, the queue's only while its table exists
        int stampMoves = PgCatalogProbes.tableExists(ctx, "nexus", QUEUE) ? 16 : 15;
        assertThat(before.stream().filter(row -> row.contains(":rdr229-stamp-")).count())
            .as("non-vacuity: the walk registered exactly the %d stamp moves this schema carries", stampMoves)
            .isEqualTo(stampMoves);

        runDownStep();
        assertThatCode(this::runDownStep).as("a second run: IF EXISTS everywhere").doesNotThrowAnyException();

        assertThat(ctx.select(DSL.field(DSL.name("xmin")).cast(org.jooq.impl.SQLDataType.VARCHAR),
                DSL.field(DSL.name("label"), String.class)).from(moves).fetch(r -> r.value1() + ":" + r.value2()))
            .as("the registry of moves is untouched: within the window no stamp has completed, nothing has to re-attach")
            .containsExactlyInAnyOrderElementsOf(before);
        for (Row r : checks()) {
            if (r.table().equals(QUEUE)) continue;
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", r.table(), r.idColumn()))
                .as("%s.%s stays: an old engine ignores a column it does not know", r.table(), r.idColumn()).isTrue();
        }
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "collection_id")).isTrue();
        ctx.deleteFrom(moves).execute();
    }

    @Test
    void aStoreThatKeptTheQueueTableHasItsCheckDropped_andOneWithoutItIsNotAnError() throws Exception {
        assertThat(PgCatalogProbes.tableExists(ctx, "nexus", QUEUE)).isFalse();
        assertThatCode(this::runDownStep).as("the queue table is absent: IF EXISTS on the table").doesNotThrowAnyException();

        RetiredAspectQueueTable.restore(ctx);
        try {
            PgContainerHelper.replayChangeset(su, P31CheckReplay.CHANGELOG, "vectors-068-18");
            assertThat(constraintRows("aspect_extraction_queue_collection_id_check")).as("non-vacuity").isEqualTo(1);
            runDownStep();
            assertThat(constraintRows("aspect_extraction_queue_collection_id_check")).isZero();
        } finally {
            RetiredAspectQueueTable.drop(ctx);
        }
    }

    // ---- RDR-229 P4.1 (P41-A7, nexus-p2m1x.35, plan K5): the refusals -------------------------------------------------------------------

    private static final String P41_DROP = dev.nexus.service.db.P41DropGuard.LABEL;
    private static final String READD = "db/changelog-test/db.changelog-test-p31-readd.xml";

    /** Each listed constraint name with the number of pg_constraint rows (parent and leaf copies) that bear it. */
    private Map<String, Integer> listedConstraintRows() throws IOException {
        Map<String, Integer> out = new java.util.TreeMap<>();
        for (Row r : checks()) out.put(r.constraint(), constraintRows(r.constraint()));
        return out;
    }

    private void registerMove(String label, java.util.function.Consumer<org.jooq.InsertSetMoreStep<dev.nexus.service.jooq.nexus.tables.records.DataMovesRecord>> more) {
        registerMoveOn(ctx, label, more);
    }

    private static void registerMoveOn(DSLContext on, String label,
                                       java.util.function.Consumer<org.jooq.InsertSetMoreStep<dev.nexus.service.jooq.nexus.tables.records.DataMovesRecord>> more) {
        var step = on.insertInto(DATA_MOVES)
            .set(DATA_MOVES.LABEL, label)
            .set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus")
            .set(DATA_MOVES.DRIVING_TABLE, "chunks")
            .set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50)
            .set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move")
            .set(DATA_MOVES.CHANGESET_ID, "engine:" + P41_DROP + ":test");
        more.accept(step);
        step.execute();
    }

    @Test
    void onceTheP41DropMoveIsRegisteredTheDownStepRefusesInEveryStateOfThatRowAndChangesNothing() throws Exception {
        Map<String, Integer> before = listedConstraintRows();
        assertThat(before.values().stream().mapToInt(Integer::intValue).sum()).as("non-vacuity: constraints exist before").isGreaterThan(19);
        record State(String name, java.util.function.Consumer<org.jooq.InsertSetMoreStep<dev.nexus.service.jooq.nexus.tables.records.DataMovesRecord>> set) { }
        List<State> states = List.of(
            new State("just registered", m -> { }),
            new State("paused", m -> m.set(DATA_MOVES.PAUSED_AT, OffsetDateTime.now()).set(DATA_MOVES.PAUSED_BY, "rdr229 down-step")),
            new State("failed", m -> m.set(DATA_MOVES.FAILED_AT, OffsetDateTime.now()).set(DATA_MOVES.FAILURE, "a failure")),
            new State("completed", m -> m.set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now())));
        for (State state : states) {
            registerMove(P41_DROP, state.set());
            try {
                assertThat(sqlState(this::runDownStep)).as("the down-step with the drop move %s", state.name())
                    .startsWith("55000").contains("down-step refused").contains(P41_DROP);
                assertThat(listedConstraintRows()).as("a refused down-step changes no constraint (%s)", state.name()).isEqualTo(before);
            } finally {
                ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41_DROP)).execute();
            }
        }
    }

    @Test
    void theDownStepIsUnchangedWhenNoRowBearsTheP41DropLabel_aNeighbouringLabelDoesNotRefuseIt() throws Exception {
        // the label is matched exactly: a move that merely begins with it, or any other rdr229 move, is not the drop move
        registerMove(P41_DROP + "-not-this-one", m -> { });
        registerMove("rdr229-p41-dro", m -> { });
        try {
            Map<String, Integer> before = listedConstraintRows();
            assertThat(before.values().stream().mapToInt(Integer::intValue).sum()).as("non-vacuity").isGreaterThan(19);
            runDownStep();
            assertThat(listedConstraintRows().values()).as("every listed constraint is gone").containsOnly(0);
        } finally {
            ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.in(P41_DROP + "-not-this-one", "rdr229-p41-dro")).execute();
        }
    }

    @Test
    void everyVectors068RollbackRefusesOnceTheP41DropMoveIsRegistered_andRunsAsBeforeWithoutIt() throws Exception {
        List<String> changesets = new ArrayList<>();
        for (int i = 1; i <= 19; i++) if (i != 2 && i != 17) changesets.add("vectors-068-" + i);   // 068-2 and 068-17 have an empty rollback
        Map<String, Integer> before = listedConstraintRows();
        assertThat(before.values().stream().mapToInt(Integer::intValue).sum()).as("non-vacuity: constraints exist before").isGreaterThan(19);

        registerMove(P41_DROP, m -> { });
        int refused = 0;
        try {
            for (String id : changesets) {
                String outcome = sqlState(() -> PgContainerHelper.replayChangesetRollback(su, P31CheckReplay.CHANGELOG, id));
                assertThat(outcome).as("the rollback of %s with the drop move registered", id).startsWith("55000").contains("rollback refused");
                refused++;
            }
            assertThat(listedConstraintRows()).as("no refused rollback dropped anything").isEqualTo(before);
        } finally {
            ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41_DROP)).execute();
        }
        assertThat(refused).as("non-vacuity: every rollback that drops something was tried").isEqualTo(17);

        // without the drop move they run as before, in the reverse order a Liquibase rollback runs them (068-1's registry key is the target
        // of the later id-twin foreign keys, so alone on a store at head it fails on that dependency, and not with the refusal)
        List<String> reversed = new ArrayList<>(changesets);
        java.util.Collections.reverse(reversed);
        for (String id : reversed) {
            String outcome = sqlState(() -> PgContainerHelper.replayChangesetRollback(su, P31CheckReplay.CHANGELOG, id));
            if (id.equals("vectors-068-1")) assertThat(outcome).as("068-1 is not refused by the drop move").doesNotStartWith("55000");
            else assertThat(outcome).as("the rollback of %s without the drop move", id).isEqualTo("ok");
        }
        assertThat(listedConstraintRows().values()).as("without the drop move the rollbacks drop every listed constraint").containsOnly(0);
    }

    // ---- the registration lock (nexus-p2m1x.35, agreed with linda; S1 of the A6/A7 critique) -----------------------------------------

    private void runReadd() throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su, READD, "databasechangelog_test_p31_readd", Map.of());
    }

    /**
     * A registration in flight: another connection takes the registration lock, the way Phase B's registration will, and the guard under
     * test starts on this one. It must WAIT (an unlocked guard would read an empty data_moves and go on to drop the CHECKs), then, once the
     * registration commits, see its row and refuse with 55000 and change nothing.
     */
    private String guardWaitsForARegistrationInFlight(Action guard) throws Exception {
        Map<String, Integer> before = listedConstraintRows();
        try (Connection registrar = pg.createConnection("")) {
            registrar.setAutoCommit(false);
            DSLContext on = DSL.using(registrar, SQLDialect.POSTGRES);
            dev.nexus.service.db.P41DropGuard.lockRegistration(on);
            registerMoveOn(on, P41_DROP, m -> { });   // inserted, not committed: the guard cannot see it
            var pool = java.util.concurrent.Executors.newSingleThreadExecutor();
            try {
                var outcome = pool.submit(() -> sqlState(guard));
                Thread.sleep(1200);
                assertThat(outcome.isDone()).as("the guard waits on the registration lock, it does not read data_moves past it").isFalse();
                registrar.commit();
                String result = outcome.get(30, java.util.concurrent.TimeUnit.SECONDS);
                assertThat(listedConstraintRows()).as("a guard that waited and then refused changed nothing").isEqualTo(before);
                return result;
            } finally {
                pool.shutdownNow();
                ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41_DROP)).execute();
            }
        }
    }

    @Test
    void theDownStepTakesTheRegistrationLockBeforeItLooksAtDataMoves() throws Exception {
        assertThat(guardWaitsForARegistrationInFlight(this::runDownStep)).startsWith("55000").contains("down-step refused");
    }

    @Test
    void theReaddTakesTheRegistrationLockBeforeItLooksAtDataMoves() throws Exception {
        runDownStep();   // the re-add follows a down-step that ran
        assertThat(guardWaitsForARegistrationInFlight(this::runReadd)).startsWith("55000").contains("re-add refused");
    }

    @Test
    void everyVectors068RollbackGuardTakesTheRegistrationLockBeforeItLooksAtDataMoves() throws Exception {
        int tried = 0;
        for (int i = 1; i <= 19; i++) {
            if (i == 2 || i == 17) continue;
            String id = "vectors-068-" + i;
            assertThat(guardWaitsForARegistrationInFlight(() -> PgContainerHelper.replayChangesetRollback(su, P31CheckReplay.CHANGELOG, id)))
                .as(id).startsWith("55000").contains("rollback refused");
            tried++;
        }
        assertThat(tried).as("non-vacuity").isEqualTo(17);
    }

    // ---- the re-add refuses on a store past the drop (S4 of the critique) ------------------------------------------------------------

    @Test
    void theReaddRefusesOnceTheP41DropMoveIsRegistered_andAddsNothing() throws Exception {
        runDownStep();
        assertThat(listedConstraintRows().values()).containsOnly(0);
        registerMove(P41_DROP, m -> { });
        try {
            assertThat(sqlState(this::runReadd)).startsWith("55000").contains("re-add refused").contains(P41_DROP);
            assertThat(listedConstraintRows().values()).as("a refused re-add adds no CHECK").containsOnly(0);
        } finally {
            ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41_DROP)).execute();
        }
        assertThat(sqlState(this::runReadd)).as("without the row it runs as before").isEqualTo("ok");
        assertThat(listedConstraintRows().values().stream().filter(n -> n > 0).count()).as("non-vacuity: the CHECKs are back").isGreaterThan(15);
    }

    @Test
    void theReaddRefusesWhenANameColumnOfAnExistingTableIsGone_andAddsNothing() throws Exception {
        runDownStep();
        // a store past the drop of one name column: the down-step removed the CHECK that named it, so the drop goes through
        ctx.alterTable(DSL.table(DSL.name("nexus", "topics"))).dropColumn(DSL.field(DSL.name("collection"))).cascade().execute();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "topics", "collection")).as("non-vacuity: the column is gone").isFalse();
        assertThat(sqlState(this::runReadd)).startsWith("55000").contains("re-add refused").contains("nexus.topics.collection is absent");
        assertThat(listedConstraintRows().values()).as("a refused re-add adds no CHECK, not even the ones before the absent column").containsOnly(0);
    }
}
