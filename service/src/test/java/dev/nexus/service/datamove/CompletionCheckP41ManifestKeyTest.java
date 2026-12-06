// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.db.P41DropGuard;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C, linda's conditions 1 to 3): {@link CompletionCheck}'s read of the manifest's id key. Before the drop
 * move ({@link P41DropGuard#LABEL}) has {@code completed_at} the key is {@code fk_catalog_chunks_chunk_id}; after it, {@code fk_catalog_chunks_chunk}
 * (the drop move renames it). A completed drop move whose key kept the old name reads as broken. There is no crash window to tolerate: the move is
 * bounded, so {@code VerifyingFinisher} runs its {@code on_complete} in the transaction that writes {@code completed_at}.
 */
class CompletionCheckP41ManifestKeyTest {

    private static final String TABLE = "catalog_document_chunks";
    private static final String OLD = Rdr229SwapMove.childKeyConstraint(TABLE);
    private static final String NEW = Rdr229SwapMove.MANIFEST_KEY_AFTER_P41_DROP;

    @Test
    void theNamesAreTheTwoTheDropMoveBetween() {
        assertThat(OLD).isEqualTo("fk_catalog_chunks_chunk_id");
        assertThat(NEW).isEqualTo("fk_catalog_chunks_chunk");
    }

    @Test
    void beforeTheDropMoveTheOldNameIsRead_afterItOnlyTheNewNameIs() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            String label = Rdr229SwapMove.validationLabel(TABLE);

            // 1. the pre-drop store: no drop row, the old name
            assertThat(PgCatalogProbes.constraintExists(ctx, OLD)).as("non-vacuity: the key has its old name").isTrue();
            assertThat(state(ctx, label).status()).as("pre-drop: the label is complete on the old name (%s)", state(ctx, label))
                .isEqualTo(CompletionCheck.Status.COMPLETE);

            // 2. the key is renamed but the drop move is not complete: only the old name is read. The state cannot be reached by the worker (the move is
            // bounded, so its on_complete and completed_at are one transaction, VerifyingFinisher), so the switch is the one thing this pins.
            ctx.alterTable(DSL.table(DSL.name("nexus", TABLE))).dropConstraint(DSL.name(NEW)).execute();   // the name key, which holds the name
            ctx.alterTable(DSL.table(DSL.name("nexus", TABLE))).renameConstraint(DSL.name(OLD)).to(DSL.name(NEW)).execute();
            assertThat(P41DropMove.registerIfAbsent(ctx, "test")).isTrue();
            assertThat(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(P41DropGuard.LABEL), DATA_MOVES.COMPLETED_AT.isNull()))
                .as("non-vacuity: the drop row is there and open").isEqualTo(1);
            assertThat(state(ctx, label).status()).as("renamed, drop row open: the old name is the one read").isEqualTo(CompletionCheck.Status.INCOMPLETE);

            // 3. completed: the new name is what it reads
            complete(ctx);
            assertThat(state(ctx, label).status()).as("drop complete, new name (%s)", state(ctx, label)).isEqualTo(CompletionCheck.Status.COMPLETE);

            // 4. completed with the old name on the table is broken: the drop move renames the key, so this store is not the one it left
            ctx.alterTable(DSL.table(DSL.name("nexus", TABLE))).renameConstraint(DSL.name(NEW)).to(DSL.name(OLD)).execute();
            var broken = state(ctx, label);
            assertThat(broken.status()).as("drop complete, key still under the old name").isEqualTo(CompletionCheck.Status.INCOMPLETE);
            assertThat(broken.why()).contains(NEW).contains("missing");
        } finally {
            pg.stop();
        }
    }

    /** The legacy name key is also called {@code fk_catalog_chunks_chunk}, so a read that accepts the new name when the old is absent reads this as complete. */
    @Test
    void beforeTheDropMoveAnAbsentIdKeyReadsMissingEvenThoughTheNameKeyHasTheNewName() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            String label = Rdr229SwapMove.validationLabel(TABLE);
            assertThat(PgCatalogProbes.constraintExists(ctx, NEW)).as("non-vacuity: the pre-drop name key carries the new name").isTrue();
            assertThat(state(ctx, label).status()).as("non-vacuity: complete with the id key in place").isEqualTo(CompletionCheck.Status.COMPLETE);

            ctx.alterTable(DSL.table(DSL.name("nexus", TABLE))).dropConstraint(DSL.name(OLD)).execute();
            assertThat(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(P41DropGuard.LABEL))).as("no drop row").isZero();
            var missing = state(ctx, label);
            assertThat(missing.status()).as("id key absent, drop move not registered").isEqualTo(CompletionCheck.Status.INCOMPLETE);
            assertThat(missing.why()).contains(OLD).contains("missing");
        } finally {
            pg.stop();
        }
    }

    @Test
    void theCompletionResultReadsCompleteOnBobsPostDropFixtureWithTheNewName() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            CompletionCheck.Result before = CompletionCheck.evaluate(ctx);
            assertThat(before.gate1()).as("non-vacuity: the pre-drop store's gates hold (they are what the fixture must keep)").isTrue();
            assertThat(before.gate2()).isTrue();

            Rdr229PostDropSchemaFixture.applyShapeOnly(Rdr229PostDropSchemaFixture.Shape.POST2, su);
            assertThat(PgCatalogProbes.constraintExists(ctx, NEW)).as("the fixture's post-drop key has the new name").isTrue();
            assertThat(PgCatalogProbes.constraintExists(ctx, OLD)).isFalse();
            P41DropMove.registerIfAbsent(ctx, "test");
            complete(ctx);

            CompletionCheck.Result after = CompletionCheck.evaluate(ctx);
            // The four stamp labels read INCOMPLETE on any post-step-2 store: their P3.1 CHECKs name the column step 2 drops, so DROP COLUMN takes
            // the CHECK with it and CompletionCheck reads "CHECK ... is missing" for a table that exists. That read is outside the manifest key
            // (linda's condition 2 limits this change to the key's mapping) and is stage B's (T1 p41-phase-c); this pins the set so a fifth
            // unsatisfied label, or the manifest key among them, fails here.
            assertThat(after.labels().stream().filter(l -> !l.satisfied()).map(CompletionCheck.LabelState::label).toList())
                .containsExactlyInAnyOrder("rdr229-stamp-chunks", "rdr229-stamp-catalog_document_chunks", "rdr229-stamp-chunk_orphaned_at",
                    "rdr229-stamp-topic_assignments");
            assertThat(after.labels().stream().filter(l -> !l.satisfied()).map(CompletionCheck.LabelState::why).toList())
                .allSatisfy(why -> assertThat(why).startsWith("CHECK ").endsWith(" is missing"));
            assertThat(after.labels().stream().filter(l -> l.label().equals(Rdr229SwapMove.validationLabel(TABLE))).findFirst().orElseThrow().status())
                .isEqualTo(CompletionCheck.Status.COMPLETE);
        } finally {
            pg.stop();
        }
    }

    private static CompletionCheck.LabelState state(DSLContext ctx, String label) {
        return CompletionCheck.evaluate(ctx).labels().stream().filter(l -> l.label().equals(label)).findFirst()
            .orElseThrow(() -> new AssertionError(label + " is not in the boot read set"));
    }

    private static void complete(DSLContext ctx) {
        assertThat(ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).where(DATA_MOVES.LABEL.eq(P41DropGuard.LABEL)).execute())
            .isEqualTo(1);
    }
}
