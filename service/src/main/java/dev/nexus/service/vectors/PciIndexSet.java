// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.time.Instant;
import java.util.Optional;

/**
 * The set of per-collection HNSW indexes the engine knows to be valid (RDR-227). A single-collection plain
 * search consults it to choose {@code hnsw.ef_search}: a collection with a valid index walks that index at the
 * serving value, any other walks the shared leaf index at the widest value pgvector allows.
 *
 * <p>Step 1 ships only {@link #NONE}, which knows no index, so every single-collection statement that the
 * router sends to HNSW walks the leaf at the widest value. Step 2's read half supplies the real set.
 *
 * <p>Called once per single-collection statement, before the statement's transaction, so an implementation
 * must answer from memory and never query the database.
 */
public interface PciIndexSet {

    /** The empty set: no collection has a valid per-collection index. */
    PciIndexSet NONE = (model, tenant, collection) -> false;

    /**
     * @param model      the embedding model of the leaf the collection lives in
     * @param tenant     the tenant of that leaf
     * @param collection the collection name
     * @return whether a valid per-collection index exists for exactly this (model, tenant, collection)
     */
    boolean hasValidIndex(String model, String tenant, String collection);

    /**
     * A valid per-collection index as the set holds it: the index's own name and since when the set has listed it
     * continuously.
     *
     * @param name  the index name the set read from the catalog
     * @param since when the set first listed this index in an unbroken run of reads ({@link Instant#EPOCH} when the
     *              set keeps no history); a plan check samples an index again when this is later than its last sample
     */
    record ValidIndex(String name, Instant since) { }

    /**
     * The index {@link #hasValidIndex} would answer true for, with its name. The default derives the name from
     * {@link PciCatalog#indexName} and keeps no history, which is right for a set that is not read from the catalog
     * (a test double); a catalog-backed set returns the name it read, so a {@code pci_} index whose hash is not the
     * one this engine would derive is still matched by name.
     */
    default Optional<ValidIndex> validIndex(String model, String tenant, String collection) {
        return hasValidIndex(model, tenant, collection)
            ? Optional.of(new ValidIndex(PciCatalog.indexName(model, tenant, collection), Instant.EPOCH))
            : Optional.empty();
    }

    /**
     * RDR-229 P3.5c: whether a valid id-predicate per-collection index ({@code WHERE collection_id = <id>}, built by P3.4) exists for
     * exactly this (model, tenant, collection id). A reader that selects by id from gate 3 asks this where it asked
     * {@link #hasValidIndex} by name. The default knows none, as {@link #NONE} and a test double do.
     */
    default boolean hasValidIdIndex(String model, String tenant, long collectionId) {
        return false;
    }

    /** The id-predicate index {@link #hasValidIdIndex} would answer true for, with its name (the builder's name shape). */
    default Optional<ValidIndex> validIdIndex(String model, String tenant, long collectionId) {
        return hasValidIdIndex(model, tenant, collectionId)
            ? Optional.of(new ValidIndex(PciCatalog.indexNameById(model, tenant, collectionId), Instant.EPOCH))
            : Optional.empty();
    }

    /**
     * The anchor (RDR-230) on the valid per-collection index for this key, or empty when the set holds none or the
     * index has no parseable anchor yet. The default knows none, as a test double does.
     */
    default Optional<PciCatalog.Anchor> anchor(String model, String tenant, String collection) {
        return Optional.empty();
    }

    /** {@link #anchor} of the valid id-predicate index of this collection id (RDR-229 P3.4); the default knows none. */
    default Optional<PciCatalog.Anchor> anchorById(String model, String tenant, long collectionId) {
        return Optional.empty();
    }

    /**
     * RDR-270: the leaf's required set (the collections the planner requires an id index for), as a reconciler pass last published it, or
     * empty when none was ever computed, it has expired, or this set knows none. {@link PciIndexSweep} serves it from the catalog read on
     * every engine; the default knows none.
     */
    default Optional<LeafRequiredSet> requiredSet(String model, String tenant) {
        return Optional.empty();
    }
}
