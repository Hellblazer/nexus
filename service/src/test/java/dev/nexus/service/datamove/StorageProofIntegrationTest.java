// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34), the one-role route: {@link StorageProof} says a table holds no row because its heap has no block, a proof that does not
 * read a row and so is not narrowed by row-level security. It is sound (a tuple, live, dead or in flight, occupies a block) and conservative (a table
 * whose rows were deleted and not yet vacuumed still has blocks), and for a partitioned table it sums the tree.
 */
class StorageProofIntegrationTest extends DataMoveIntegrationBase {

    private static final String SCRATCH = "sp_scratch";

    private void freshScratch() {
        ctx().dropTableIfExists(table("dm_test", SCRATCH)).execute();
        ctx().createTable(DSL.name("dm_test", SCRATCH)).column("id", SQLDataType.BIGINT)
            .storage("WITH (autovacuum_enabled = false)").execute();
    }

    @Test
    void aTableNeverWritten_isEmpty() {
        freshScratch();
        assertThat(StorageProof.of(ctx(), "dm_test", SCRATCH)).isEqualTo(StorageProof.Proof.EMPTY);
    }

    @Test
    void aTableWithARow_hasPages() {
        freshScratch();
        ctx().insertInto(table("dm_test", SCRATCH)).columns(DSL.field(DSL.name("id"), Long.class)).values(1L).execute();
        assertThat(StorageProof.of(ctx(), "dm_test", SCRATCH)).isEqualTo(StorageProof.Proof.HAS_PAGES);
    }

    @Test
    void aTableWhoseRowsWereDeletedAndNotVacuumed_stillHasPages_theConservativeSide() {
        freshScratch();
        ctx().insertInto(table("dm_test", SCRATCH)).columns(DSL.field(DSL.name("id"), Long.class)).values(1L).execute();
        ctx().deleteFrom(table("dm_test", SCRATCH)).execute();
        assertThat(ctx().fetchCount(table("dm_test", SCRATCH))).as("non-vacuity: no row is left").isZero();
        assertThat(StorageProof.of(ctx(), "dm_test", SCRATCH)).isEqualTo(StorageProof.Proof.HAS_PAGES);
    }

    @Test
    void aTruncatedTable_isEmptyAgain() {
        freshScratch();
        ctx().insertInto(table("dm_test", SCRATCH)).columns(DSL.field(DSL.name("id"), Long.class)).values(1L).execute();
        ctx().truncate(table("dm_test", SCRATCH)).execute();
        assertThat(StorageProof.of(ctx(), "dm_test", SCRATCH)).isEqualTo(StorageProof.Proof.EMPTY);
    }

    @Test
    void aPartitionedTree_isEmptyOnlyWhenEveryLeafIs() {
        ctx().truncate(table("dm_test", "leafed")).execute();
        assertThat(StorageProof.of(ctx(), "dm_test", "leafed")).as("every leaf truncated").isEqualTo(StorageProof.Proof.EMPTY);
        ctx().insertInto(table("dm_test", "leafed"))
            .columns(DSL.field(DSL.name("model"), String.class), DSL.field(DSL.name("tenant_id"), String.class), DSL.field(DSL.name("id"), Long.class))
            .values("m1", "acme", 1L).execute();
        assertThat(StorageProof.of(ctx(), "dm_test", "leafed")).as("one row in one leaf; the parent's own heap is empty")
            .isEqualTo(StorageProof.Proof.HAS_PAGES);
    }

    @Test
    void aTableRowSecurityHidesRowsOf_hasPagesWhoseOwnerReadIsNarrowed() {
        assertThat(ctx().fetchCount(table("dm_test", "forced_noread"))).as("non-vacuity: the table has rows").isPositive();
        assertThat(StorageProof.of(ctx(), "dm_test", "forced_noread")).isEqualTo(StorageProof.Proof.HAS_PAGES);
    }

    @Test
    void aTableThatIsNotThere_isUnknown_neverEmpty() {
        assertThat(StorageProof.of(ctx(), "dm_test", "no_such_table")).isEqualTo(StorageProof.Proof.UNKNOWN);
        assertThat(StorageProof.of(ctx(), "no_such_schema", "leafed")).isEqualTo(StorageProof.Proof.UNKNOWN);
    }
}
