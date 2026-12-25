// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.List;
import java.util.Map;

/**
 * The partitioned search's rows of {@link TenantKeyedStateGateTest}'s checked tables (RDR-270, nexus-w47y6.14), in their own file
 * because {@link TenantKeyedStateTables} is at its size ceiling. Nothing the partitioned search adds is keyed by tenant: the fields are
 * components of one search's value (a plan, a hook, a merge heap, a decision, an exception), and the required set is part of the PCI
 * index snapshot, which exists only in the mode where the tenant reset route answers 503.
 */
final class PartitionedSearchKeyedStateTable {

    private PartitionedSearchKeyedStateTable() {
    }

    /**
     * Adds the entries to {@code notKeyed} (field to reason); {@code result} is the gate's standing reason for a component of one
     * request's value, {@code pciOff} its reason for PCI index state.
     */
    static void fill(Map<String, String> notKeyed, String result, String pciOff) {
        for (String f : List.of(
            "SearchStatementTimeoutException.named",
            "SearchFanoutExhaustedException.tenant",
            "SearchFanoutExhaustedException.unfinished",
            "SearchPartitionPlanner.Plan.arms",
            "SearchPartitionDecision.outcome",
            "PartitionedSearch.Divert.pci",
            "PciPartitionIndexSet.delegate",
            "SearchPartitionDecision.gated",
            "PartitionedSearch.Divert.tenant",
            "PartitionedSearch.Divert.selection",
            "PartitionedSearch.Divert.plan",
            "PartitionedSearch.Merge.heap")) {
            notKeyed.put(f, result);
        }
        for (String f : List.of(
            "LeafRequiredSet.collectionIds",
            "PciCatalog.Snapshot.requiredSets",
            "PciReconciler.Tally.required")) {
            notKeyed.put(f, pciOff);
        }
        // nexus-w47y6.19: the operator's index rebuild job. One report for the whole engine, keyed by index name (a name embeds a tenant hash,
        // which is why the route is the operator's); it is in memory, forgotten at a restart, and is not tenant state a reset could leave behind.
        notKeyed.put("PciRebuildJob.seen", "the operator job's report: the index names it listed, one job for the whole engine, not per-tenant state");
        notKeyed.put("PciRebuildJob.byIndex", "the operator job's report: the latest outcome per index name, one job for the whole engine, in memory");
        notKeyed.put("PciRebuildJob.expiry", "how long a request waits for a pass: a duration set once at boot, not per-tenant state");
        notKeyed.put("PciReindexPhase.rebuildPassBudget", "the most one pass spends on the operator job: a duration, a test seam, not per-tenant state");
        notKeyed.put("NexusService.pciRebuildJob", "the reconciler's one operator job, bound once at boot; the operator route reads it");
        notKeyed.put("NexusService.pciBuilderState", "a supplier of this engine's builder state, bound once at boot");
        notKeyed.put("PciRequiredSetStore.TENANT", "a jOOQ column handle for the required-set table's tenant_id, a constant; it holds no state");
    }
}
