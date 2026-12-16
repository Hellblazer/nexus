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
        notKeyed.put("PciRequiredSetStore.TENANT", "a jOOQ column handle for the required-set table's tenant_id, a constant; it holds no state");
    }
}
