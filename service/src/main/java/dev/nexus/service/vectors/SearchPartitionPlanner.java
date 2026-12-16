// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/**
 * RDR-270 (nexus-w47y6.14): the partition planner of a multi-collection {@code /v1/vectors/search}. It is a pure function of memory:
 * the selection, the leaf's published required set and the in-memory per-collection index set. It reads no database, no clock and no
 * environment, and it logs nothing; {@link SearchPartitionDecision} writes the decision line.
 *
 * <p>It runs after the router's whole-selection probe has sent the search to the walk, and answers an {@link Outcome} and, for
 * {@link Outcome#PARTITIONED}, one {@link Arm} per selected collection.
 *
 * <p><b>Outcome precedence</b> (nexus-w47y6.7), the first that holds: {@link Outcome#OFF} (the kill switch), {@link Outcome#OVER_256}
 * (more collections than {@link #MAX_ARMS}; the batched route has no cap of its own, so today's single statement answers it),
 * {@link Outcome#NO_SNAPSHOT} (the leaf has no published required set, or it has expired), {@link Outcome#OVER_CAP} (the leaf's qualifying
 * collections exceed {@code NX_SEARCH_PCI_MAX_PER_LEAF}, so the planner's cap trimmed the set it builds for and a capped set does not stand
 * for the leaf), {@link Outcome#GATE_SHUT} (a collection of the required set has no valid index), else {@link Outcome#PARTITIONED}.
 */
public final class SearchPartitionPlanner {

    private SearchPartitionPlanner() { }

    /** The most collections a partitioned search takes: {@link PgVectorRepository#MAX_FANOUT_COLLECTIONS}. */
    public static final int MAX_ARMS = PgVectorRepository.MAX_FANOUT_COLLECTIONS;

    /** What a trigger search did, as {@code event=search_partition_decision outcome=...} says it. */
    public enum Outcome {
        PARTITIONED, GATE_SHUT, NO_SNAPSHOT, OVER_CAP, OVER_256,
        /** {@code NX_SEARCH_PARTITION=off} (nexus-w47y6.7). */
        OFF,
        /** The search failed (nexus-w47y6.7). */
        ERROR;

        /** The lower-case word the decision line carries, e.g. {@code gate_shut}. */
        public String wire() {
            return name().toLowerCase(java.util.Locale.ROOT);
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
    public record Plan(Outcome outcome, List<Arm> arms, int pci, int outside) {
        static Plan of(Outcome outcome) {
            return new Plan(outcome, List.of(), 0, 0);
        }
    }

    /**
     * @param enabled   {@code NX_SEARCH_PARTITION} is not {@code off}
     * @param selection the selected collections in request order, de-duplicated
     * @param required  the leaf's snapshot as the read half serves it; empty when none was ever computed or it has expired
     * @param pci       the in-memory PCI set (validity and exact-route anchors, read by registry id)
     */
    public static Plan plan(boolean enabled, String model, String tenant, List<Selected> selection,
                            Optional<LeafRequiredSet> required, PciIndexSet pci) {
        if (!enabled) {
            return Plan.of(Outcome.OFF);
        }
        if (selection.size() > MAX_ARMS) {
            return Plan.of(Outcome.OVER_256);
        }
        if (required.isEmpty()) {
            return Plan.of(Outcome.NO_SNAPSHOT);
        }
        LeafRequiredSet set = required.get();
        if (set.qualifyingCount() > set.cap()) {
            return Plan.of(Outcome.OVER_CAP);
        }
        for (long id : set.collectionIds()) {
            if (!pci.hasValidIdIndex(model, tenant, id)) {
                return Plan.of(Outcome.GATE_SHUT);
            }
        }
        Set<Long> seen = new LinkedHashSet<>();
        List<Arm> arms = new ArrayList<>(selection.size());
        int p = 0;
        int o = 0;
        for (Selected s : selection) {
            if (!seen.add(s.id()) && s.id() >= 0) {
                continue;
            }
            boolean inSet = set.collectionIds().contains(s.id());
            boolean valid = pci.hasValidIdIndex(model, tenant, s.id());
            boolean anchored = valid && PciExactRoute.maxRows(pci.anchorById(model, tenant, s.id())) > 0;
            ArmKind kind = inSet ? (anchored ? ArmKind.ANCHORED : ArmKind.PCI) : ArmKind.OUTSIDE_SET;
            arms.add(new Arm(s.name(), s.id(), kind, valid, valid && !anchored));
            if (valid) {
                p++;
            } else {
                o++;
            }
        }
        return new Plan(Outcome.PARTITIONED, List.copyOf(arms), p, o);
    }
}
