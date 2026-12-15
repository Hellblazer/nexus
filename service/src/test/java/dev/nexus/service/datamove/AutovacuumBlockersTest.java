// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.AutovacuumBlockers.Holder;
import org.junit.jupiter.api.Test;

import java.util.List;

/**
 * swap-autovacuum: when the holders of a lock an {@code on_complete} timed out behind are ordinary autovacuum workers alone, and in every other case,
 * which the failure handler then counts as before.
 */
class AutovacuumBlockersTest {

    private static final String LEAF = "chunks_bge_000";

    private static Holder autovacuum(int pid, String relation, String query, boolean aged) {
        return new Holder(pid, AutovacuumBlockers.BACKEND_TYPE, query, relation, aged);
    }

    private static Holder client(int pid, String relation) {
        return new Holder(pid, "client backend", "ALTER TABLE nexus.chunks ...", relation, false);
    }

    @Test
    void anAutovacuumWorkerAlone_isAutovacuumOnly_andNamesItsPidAndRelation() {
        var hold = AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(4242, LEAF, "autovacuum: VACUUM nexus." + LEAF, false)));

        assertThat(hold).isNotNull();
        assertThat(hold.pids()).isEqualTo("4242");
        assertThat(hold.relations()).isEqualTo(LEAF);
    }

    @Test
    void severalAutovacuumWorkersAndRelations_areListedByPid_withoutRepeats() {
        var hold = AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(77, LEAF, null, false),
            autovacuum(77, LEAF + "_pkey", null, false),
            autovacuum(12, "chunks_bge_001", null, false)));

        assertThat(hold).isNotNull();
        assertThat(hold.pids()).isEqualTo("12,77");
        assertThat(hold.relations()).contains(LEAF, LEAF + "_pkey", "chunks_bge_001");
    }

    @Test
    void anAutovacuumWorkerAndAnotherBackend_isCounted() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, false), client(2, LEAF)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(client(2, LEAF), autovacuum(1, LEAF, null, false)))).isNull();
    }

    @Test
    void anotherBackendAlone_isCounted() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(client(2, LEAF)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(new Holder(3, null, null, LEAF, false)))).as("no backend type seen").isNull();
    }

    @Test
    void aVacuumThatPreventsWraparound_isCounted_whetherItsQuerySaysSoOrTheCatalogDoes() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(1, LEAF, "autovacuum: VACUUM nexus." + LEAF + " (to prevent wraparound)", false))))
            .as("the query says so").isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, "<insufficient privilege>", true))))
            .as("the query is hidden from this role, the table's age is past autovacuum_freeze_max_age").isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, true)))).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(1, LEAF, null, false), autovacuum(2, "chunks_bge_001", "autovacuum: VACUUM x (to prevent wraparound)", false))))
            .as("one of two is a wraparound vacuum").isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(
            autovacuum(1, LEAF + "_pkey", null, false), autovacuum(1, LEAF, null, true))))
            .as("one aged row of a pid decides for the pid").isNull();
    }

    @Test
    void aHiddenQueryOfAYoungTable_isAnOrdinaryAutovacuum() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, "<insufficient privilege>", false)))).isNotNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of(autovacuum(1, LEAF, null, false)))).isNotNull();
    }

    @Test
    void noHolder_isCounted_theAutovacuumEndedBeforeTheRead() {
        assertThat(AutovacuumBlockers.autovacuumOnly(List.of())).isNull();
        assertThat(AutovacuumBlockers.autovacuumOnly(null)).isNull();
    }
}
