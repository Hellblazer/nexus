// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.vectors.Rdr229ChunksFk;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * RDR-229 P3.3c (nexus-p2m1x.21), nexus-2tlol: the per-leaf route to {@code chunks_collection_id_fk} over a few hundred chunks leaves, built on
 * purpose. This class exists because {@link Rdr229ChunksFkIntegrationTest} and {@link Rdr229ChunksFkHardeningIntegrationTest} used to reach that
 * size by accident: each scenario's partitions piled up across the tests of a class (up to 224 and 328 leaves, empty and populated), so the
 * swap, the per-leaf validation and the adoption ran at that scale although no test said so. {@link Rdr229SwapMovesFixtures#removeScenario} now drops
 * every scenario's partitions, those tests run at the size a scenario has (a few leaves), and the scale is asserted here.
 *
 * <p>What one test at {@value #LEAVES}+ leaves covers, each step on every leaf and not on a sample: the chunks swap adds a key to every
 * leaf inside its 1400 ms statement bound (the leaf loop is in that one statement), registers one validation move per leaf, and the adoption
 * move; each leaf's move validates its own key (leaves with rows and empty ones alike); the adoption move adds the parent key, and PostgreSQL
 * adopts every leaf key under it (one key per leaf, validated, with a parent) and attaches the key to every model partition in between.
 *
 * <p>Not covered at this scale: the held-lock windows of {@link Rdr229ChunksFkHardeningIntegrationTest} (an adoption lock wait, a builder
 * on one leaf, a writer during the validations) run over a few leaves only; this test is the plain path.
 *
 * <p>Tagged integration: 408 s on qwent at lab-4c8g (2026-12-20, about 1.3 s a leaf), more than the main suite should carry. One test method, so the leaves are built once.
 */
@Tag("integration")
class Rdr229ChunksFkManyLeavesIntegrationTest extends Rdr229SwapMovesFixtures {

    /** The leaves of chunks the test builds up to: the 224 and 328 the two classes reached by accident, between them. */
    static final int LEAVES = 300;

    /** Scenarios seeded through {@link #seed}: each leaves three populated leaves (one chunk each) among its tenants' empty ones. */
    static final int SEEDED_SCENARIOS = 3;

    @Test
    void theSwapTheLeafValidationsAndTheAdoptionCoverEveryOneOfAFewHundredLeaves() throws Exception {
        for (int i = 0; i < SEEDED_SCENARIOS; i++) {
            seed("many" + i);
        }
        // the rest are leaves of tenants with no rows, the way the service creates them (create_tenant_partitions, one leaf under every model partition)
        for (int i = 0; chunkLeaves().size() < LEAVES; i++) {
            String tenant = "p33c-many-empty-" + i;
            tenantsUsed.add(tenant);
            createTenantLeaves(tenant);
        }
        List<String> leaves = chunkLeaves();
        List<String> withRows = leaves.stream().filter(l -> ctx().fetchExists(table("nexus", l))).toList();
        assertThat(leaves).as("non-vacuity: a few hundred leaves").hasSizeGreaterThanOrEqualTo(LEAVES);
        assertThat(withRows).as("non-vacuity: leaves with rows, to be validated row by row").hasSizeGreaterThanOrEqualTo(3 * SEEDED_SCENARIOS);
        assertThat(leaves.size() - withRows.size()).as("non-vacuity: and many more empty ones").isGreaterThan(withRows.size());

        // the swap: a NOT VALID key on every leaf, one validation move per leaf, one adoption move, no parent key
        registerSwaps();
        runSwaps(new VerifyingFinisher());
        assertThat(completedAt(CHUNKS_SWAP)).as("the swap completed: its statement added every leaf's key inside the bound").isNotNull();
        assertThat(moves(LABEL_F.eq(CHUNKS_SWAP)).get(0).get("failed_at")).as("and did not fail").isNull();
        assertThat(compositeOnId()).as("no parent key before every leaf is validated").isEmpty();
        assertThat(leafMoves()).as("one validation move per leaf: the number of moves is the number of leaves").hasSameSizeAs(leaves);
        assertThat(leafMoves().stream().map(m -> (String) m.get("label")).toList()).as("and one for each leaf, none skipped")
            .containsExactlyInAnyOrderElementsOf(leaves.stream().map(l -> Rdr229ChunksFk.LEAF_LABEL_PREFIX + l).toList());
        assertThat(adoptMoves()).as("one adoption move").hasSize(1);
        assertLeafKeys(leaves, false, "NOT VALID until its move runs");

        // the validations, with the adoption move held: every leaf's own key validates in its own completion
        pause(Rdr229ChunksFk.ADOPT_LABEL);
        var worker = productionWorker(new VerifyingFinisher());
        long deadline = System.nanoTime() + 600_000L * 1_000_000L;   // a bound on the host, not a count of cycles: a slow one needs more
        while (completedLeafMoves() < leaves.size() && System.nanoTime() < deadline) {
            worker.runCycle();
        }
        assertThat(completedLeafMoves()).as("every leaf's validation move completed").isEqualTo(leaves.size());
        assertLeafKeys(leaves, true, "validated by its own move");
        assertThat(compositeOnId()).as("the adoption move is held: still no parent key").isEmpty();

        // the adoption: the parent key is added and adopts every leaf key
        resume(Rdr229ChunksFk.ADOPT_LABEL);
        runUntilComposite(new VerifyingFinisher());
        assertThat(completedAt(Rdr229ChunksFk.ADOPT_LABEL)).as("the adoption move completed").isNotNull();
        assertThat(compositeOnId()).as("the parent key is there, and valid").singleElement().satisfies(fk -> assertThat(fk.validated()).isTrue());
        assertThat(chunkLeaves()).as("no leaf appeared or went while the moves ran").isEqualTo(leaves);
        assertThat(leafMoves()).as("the adoption registered no further leaf move").hasSameSizeAs(leaves);
        Map<String, List<LeafFk>> keys = assertLeafKeys(leaves, true, "validated");
        List<String> notAdopted = leaves.stream().filter(l -> keys.get(l).get(0).parentId() == 0).toList();
        assertThat(notAdopted).as("every leaf key is adopted by the parent key (conparentid set), none stands alone").isEmpty();
        List<String> middle = chunkModelPartitions();
        assertThat(middle).as("non-vacuity: model partitions between the parent and its leaves").isNotEmpty();
        Map<String, List<LeafFk>> middleKeys = compositeKeysOn(middle).stream().collect(Collectors.groupingBy(LeafFk::leaf));
        assertThat(middle.stream().filter(m -> !middleKeys.containsKey(m) || middleKeys.get(m).stream().anyMatch(f -> f.parentId() == 0)).toList())
            .as("every model partition got the key from the parent's ADD, attached to it").isEmpty();
    }

    private long completedLeafMoves() {
        return leafMoves().stream().filter(m -> m.get("completed_at") != null).count();
    }

    /**
     * Every leaf has exactly one key to the registry on the composite's columns, named for the leaf, and each is {@code validated} or not as
     * given. The offenders are listed together, so a failure names every leaf that was missed and not the first. Returns the keys by leaf.
     */
    private Map<String, List<LeafFk>> assertLeafKeys(List<String> leaves, boolean validated, String state) {
        Map<String, List<LeafFk>> byLeaf = leafFks().stream().collect(Collectors.groupingBy(LeafFk::leaf));
        assertThat(byLeaf.keySet()).as("every leaf has a key to the registry, none was skipped").containsExactlyInAnyOrderElementsOf(leaves);
        List<String> wrong = leaves.stream().filter(l -> {
            List<LeafFk> ofLeaf = byLeaf.get(l);
            return ofLeaf.size() != 1 || ofLeaf.get(0).validated() != validated
                || !ofLeaf.get(0).name().equals(l + Rdr229ChunksFk.LEAF_CONSTRAINT_SUFFIX);
        }).toList();
        assertThat(wrong).as("leaves without exactly one key named <leaf>_cid_fk, %s", state).isEmpty();
        return byLeaf;
    }
}
