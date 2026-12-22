// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.Optional;

/**
 * RDR-270 (nexus-w47y6.19): the index set a partitioned search sees. It is the engine's set with {@link PciBuildGate} applied: an index
 * whose anchor does not record a build the gate takes is not valid here, and has no anchor (so no exact route) either. The planner reads
 * this set, so a member of the leaf's required set that is gated out shuts the gate ({@code gate_shut}), as a required index that is not built
 * does. {@link PartitionedSearch.Divert} goes further: when ANY collection of the search, in or out of the required set, has an index the
 * gate leaves out, the whole request is {@code gate_shut}, because that index still exists and an arm for its collection would let Postgres
 * pick it. A collection with no index at all keeps its outside-set arm.
 *
 * <p>Only the partitioned search is given this set. A search of one collection reads the engine's own set and still uses an older index.
 * It answers from memory, as {@link PciIndexSet} requires.
 */
final class PciPartitionIndexSet implements PciIndexSet {

    private final PciIndexSet delegate;

    PciPartitionIndexSet(PciIndexSet delegate) {
        this.delegate = java.util.Objects.requireNonNull(delegate, "delegate");
    }

    @Override
    public boolean hasValidIndex(String model, String tenant, String collection) {
        return delegate.hasValidIndex(model, tenant, collection) && PciBuildGate.passes(delegate.anchor(model, tenant, collection));
    }

    @Override
    public Optional<ValidIndex> validIndex(String model, String tenant, String collection) {
        return hasValidIndex(model, tenant, collection) ? delegate.validIndex(model, tenant, collection) : Optional.empty();
    }

    @Override
    public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
        return delegate.hasValidIdIndex(model, tenant, collectionId) && PciBuildGate.passes(delegate.anchorById(model, tenant, collectionId));
    }

    @Override
    public Optional<ValidIndex> validIdIndex(String model, String tenant, long collectionId) {
        return hasValidIdIndex(model, tenant, collectionId) ? delegate.validIdIndex(model, tenant, collectionId) : Optional.empty();
    }

    @Override
    public Optional<PciCatalog.Anchor> anchor(String model, String tenant, String collection) {
        return hasValidIndex(model, tenant, collection) ? delegate.anchor(model, tenant, collection) : Optional.empty();
    }

    @Override
    public Optional<PciCatalog.Anchor> anchorById(String model, String tenant, long collectionId) {
        return hasValidIdIndex(model, tenant, collectionId) ? delegate.anchorById(model, tenant, collectionId) : Optional.empty();
    }

    @Override
    public Optional<LeafRequiredSet> requiredSet(String model, String tenant) {
        return delegate.requiredSet(model, tenant);
    }

    /**
     * Whether the engine holds a valid index for this id that the gate leaves out: the reason an arm or a required-set member reads as
     * having none. An index the engine holds none for is not gated out, it is missing.
     */
    boolean gatedOutById(String model, String tenant, long collectionId) {
        return delegate.hasValidIdIndex(model, tenant, collectionId) && !PciBuildGate.passes(delegate.anchorById(model, tenant, collectionId));
    }

    /** What the gate read of the anchor of this id's index, for a log line. */
    String describeById(String model, String tenant, long collectionId) {
        return PciBuildGate.describe(delegate.anchorById(model, tenant, collectionId));
    }
}
