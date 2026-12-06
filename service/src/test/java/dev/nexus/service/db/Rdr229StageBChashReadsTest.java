// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

import static dev.nexus.service.db.StageBSeeds.A;
import static dev.nexus.service.db.StageBSeeds.B;
import static dev.nexus.service.db.StageBSeeds.C;
import static dev.nexus.service.db.StageBSeeds.TENANT;
import static dev.nexus.service.db.StageBSeeds.c;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): {@link ChashRepository}'s reads on the schema after P4.1 step 2, where {@code chunks.collection}
 * and {@code catalog_document_chunks.collection} are gone. Each read answers from the collection id, whatever gate 3 says: the
 * name arm is a column the store no longer has.
 *
 * <p>The rows are seeded before the shape drops the name columns (A holds c1, c2, c3; B holds c1, c4; C holds nothing), so a
 * statement that still names {@code chunks.collection} fails here with 42703 and not with an empty answer.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229StageBChashReadsTest {

    /** Both signals: gate 3 not latched (the name arm's old home) and latched. The answer is the same. */
    private static final List<Gate3> GATES = List.of(Gate3.never(), () -> true);

    private PostDropStore store;

    @BeforeAll
    void reachPost2() throws Exception {
        store = PostDropStore.reach(Shape.POST2, StageBSeeds::chunks);
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    private List<ChashRepository> repos() {
        return GATES.stream().map(g -> new ChashRepository(store.scope(), g)).toList();
    }

    @Test
    void lookupNamesEveryCollectionHoldingTheChashByTheRegistrysLabelOfItsId() {
        for (var repo : repos()) {
            List<Map<String, String>> rows = repo.lookup(TENANT, c(1));
            assertThat(rows).extracting(r -> r.get("collection")).containsExactlyInAnyOrder(A, B);
            assertThat(rows).allSatisfy(r -> assertThat(r.get("created_at")).matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z"));
            assertThat(repo.lookup(TENANT, c(3))).extracting(r -> r.get("collection")).containsExactly(A);
            assertThat(repo.lookup(TENANT, c(4))).extracting(r -> r.get("collection")).containsExactly(B);
            assertThat(repo.lookup(TENANT, c(99))).as("an unknown chash").isEmpty();
        }
    }

    @Test
    void distinctCollectionsListsTheCollectionsThatHoldChunksAndNotTheEmptyOne() {
        for (var repo : repos()) {
            assertThat(repo.distinctCollections(TENANT)).containsExactlyInAnyOrder(A, B).doesNotContain(C);
        }
    }

    @Test
    void countForCollectionCountsTheChunkRowsOfTheLabelsId() {
        for (var repo : repos()) {
            assertThat(repo.countForCollection(TENANT, A)).isEqualTo(3);
            assertThat(repo.countForCollection(TENANT, B)).isEqualTo(2);
            assertThat(repo.countForCollection(TENANT, C)).isZero();
            assertThat(repo.countForCollection(TENANT, "sbs-unregistered")).as("a label with no registry row names no id").isZero();
        }
    }

    @Test
    void registeredChashesForCollectionListsTheDistinctDigestsOfTheLabelsId() {
        for (var repo : repos()) {
            Set<String> a = repo.registeredChashesForCollection(TENANT, A);
            assertThat(a).isEqualTo(Set.of(c(1), c(2), c(3)).stream().map(Chash::toHex).collect(Collectors.toSet()));
            assertThat(repo.registeredChashesForCollection(TENANT, B))
                .isEqualTo(Set.of(c(1), c(4)).stream().map(Chash::toHex).collect(Collectors.toSet()));
            assertThat(repo.registeredChashesForCollection(TENANT, C)).isEmpty();
        }
    }

    @Test
    void isEmptyReadsNoCollectionColumn() {
        for (var repo : repos()) {
            assertThat(repo.isEmpty(TENANT)).isFalse();
            assertThat(repo.isEmpty("sbs-no-such-tenant")).isTrue();
        }
    }
}
