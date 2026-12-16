// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.List;
import java.util.Optional;

/**
 * RDR-270 Step 2 SKELETON (nexus-w47y6.13): the partition planner of a multi-collection {@code /v1/vectors/search}. The tests of
 * Step 2 compile against these types; Step 3 (nexus-w47y6.14) gives them behaviour. Every method throws until then.
 *
 * <p>The planner runs after the router's whole-selection probe has sent the search to the walk. It reads the leaf's snapshot
 * ({@link PciIndexSet#requiredSet}) and the in-memory PCI set, and answers an {@link Outcome} and, for
 * {@link Outcome#PARTITIONED}, one {@link Arm} per selected collection.
 */
public final class SearchPartitionPlanner {

    private SearchPartitionPlanner() { }

    /** The most collections a partitioned search takes: {@link PgVectorRepository#MAX_FANOUT_COLLECTIONS}. */
    public static final int MAX_ARMS = 256;

    /** What a trigger search did, as {@code event=search_partition_decision outcome=...} says it. */
    public enum Outcome {
        PARTITIONED, GATE_SHUT, NO_SNAPSHOT, OVER_CAP, OVER_256,
        /** {@code NX_SEARCH_PARTITION=off} (nexus-w47y6.7). */
        OFF,
        /** The search failed (nexus-w47y6.7). */
        ERROR;

        /** The lower-case word the decision line carries, e.g. {@code gate_shut}. */
        public String wire() {
            throw new UnsupportedOperationException("RDR-270 Step 3 (nexus-w47y6.14): Outcome.wire");
        }
    }

    /** Which route an arm takes. */
    public enum ArmKind {
        /** In the leaf's required set, valid PCI, no exact-route anchor: walks its own index (forceHnsw). */
        PCI,
        /** In the required set, valid PCI WITH an exact-route anchor: today's single-collection route (research-26). */
        ANCHORED,
        /** Not in the required set: its own single-collection route, using its PCI when it still has a valid one. */
        OUTSIDE_SET
    }

    /** One selected collection and its registry id. */
    public record Selected(String name, long id) { }

    /**
     * One arm. {@code hasValidPci} is the plan-time answer; {@code forceHnsw} says the arm skips the router probe and walks that
     * index (true for {@link ArmKind#PCI}, and for an {@link ArmKind#OUTSIDE_SET} arm whose PCI is valid and has no anchor).
     */
    public record Arm(String collection, long collectionId, ArmKind kind, boolean hasValidPci, boolean forceHnsw) { }

    /**
     * The plan. {@code arms} is empty unless {@code outcome} is {@link Outcome#PARTITIONED}. {@code pci} is P (arms with a valid
     * PCI at plan time), {@code outside} is O (outside-set arms with none), and {@code arms.size() == P + O == N}.
     */
    public record Plan(Outcome outcome, List<Arm> arms, int pci, int outside) { }

    /**
     * @param enabled   {@code NX_SEARCH_PARTITION} is not {@code off}
     * @param selection the selected collections in request order, de-duplicated
     * @param required  the leaf's snapshot as the read half serves it; empty when none was ever computed or it has expired
     * @param pci       the in-memory PCI set (validity and exact-route anchors, read by registry id)
     */
    public static Plan plan(boolean enabled, String model, String tenant, List<Selected> selection,
                            Optional<LeafRequiredSet> required, PciIndexSet pci) {
        throw new UnsupportedOperationException("RDR-270 Step 3 (nexus-w47y6.14): SearchPartitionPlanner.plan");
    }
}
