// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35): gate 3's PCI coverage read ({@code PciGate3Coverage}) keyed the registry by label, so once a tombstone shares a
 * live collection's label (step 5 allows it) the tombstone replaced the live row in the map: the live collection's valid id index stopped being
 * required and covered, and the clause read "nothing to index" where one collection holds an index. The coverage read keeps both rows by id and
 * answers a label with its live holder.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class A5SharedLabelPciCoverageTest extends PciIdIndexSupport {

    @org.junit.jupiter.api.BeforeAll
    void dropTheRegistryNameKeys() throws Exception {
        asSuperuser(su -> {
            assertThat(dev.nexus.service.VecPciRegistryNames.dropRegistryNameKeys(su)).as("non-vacuity: the registry's name keys are dropped").isNotEmpty();
            // and the two unique keys on the name (what step 5 swaps for the id key), so a tombstone and a live row can share a label
            su.connection(c -> {
                dev.nexus.service.PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, "catalog_collections_pk");
                dev.nexus.service.PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, "catalog_collections_tenant_name_model_uq");
            });
            return null;
        });
    }

    @Test
    void aTombstoneThatSharesTheLabelDoesNotHideTheLiveCollectionsIdIndex() throws Exception {
        String tenant = newTenant("a5sh");
        String label = name("a5sh");
        long live = collection(tenant, label, 300);   // qualifies (>= B)
        PciReconciler r = reconciler(settings(2));
        r.reconcileOnce();
        gate2 = true;
        r.reconcileOnce();
        assertThat(validIdIndexed(tenant)).as("setup: the planner built the live collection's id index").containsExactly(live);
        String key = PciCatalog.idKey(M384, tenant, live);
        assertThat(coverage(r).orElseThrow().planned()).as("control, before the tombstone: the index is required and covered").containsExactly(key);

        addTombstoneOf(tenant, label);

        var read = coverage(r).orElseThrow();

        assertThat(read.planned()).as("the live holder's id index is still required").containsExactly(key);
        assertThat(read.uncovered()).as("and still covered").doesNotContain(key);
        assertThat(read.nothingToIndex()).as("a leaf that holds an index is not 'nothing to index'").isFalse();
    }

    /** A retired row of {@code label}, the physically later tuple: registered under another label and renamed and retired in one UPDATE. */
    private void addTombstoneOf(String tenant, String label) throws Exception {
        long tomb = asSuperuser(su -> su.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, tenant).set(CATALOG_COLLECTIONS.NAME, name("a5sh-tmp" + seqTomb.incrementAndGet()))
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "a5sh-old-owner" + seqTomb.get())
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, M384).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "")
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId());
        asSuperuser(su -> su.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, label)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "retired-" + tomb).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, tomb)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tomb)).execute());
    }

    private final java.util.concurrent.atomic.AtomicInteger seqTomb = new java.util.concurrent.atomic.AtomicInteger();

    /**
     * The name-keyed arm (a collection whose index is still the name-predicate one, built before gate 2): the label resolves to its live holder, so the
     * collection is required and, having no id index yet, uncovered. A label-keyed map that the tombstone overwrote skipped it as "going away".
     */
    @Test
    void aNameIndexedCollectionWhoseLabelATombstoneSharesIsStillRequired() throws Exception {
        String tenant = newTenant("a5nm");
        String label = name("a5nm");
        long live = collection(tenant, label, 300);
        PciReconciler r = reconciler(settings(2));
        r.reconcileOnce();   // gate 2 is not open: the name-predicate index is built
        String key = PciCatalog.idKey(M384, tenant, live);
        assertThat(coverage(r).orElseThrow().planned()).as("control: the name-indexed collection is required before the tombstone").containsExactly(key);
        addTombstoneOf(tenant, label);

        var read = coverage(r).orElseThrow();

        assertThat(read.planned()).as("still required through its label's live holder").containsExactly(key);
        assertThat(read.uncovered()).as("and uncovered: it has no id index yet").contains(key);
    }

    /**
     * The near-latch scan: a collection at the threshold with no index of either kind is required once everything that holds an index is covered. The
     * scan walks the registry's rows by id, so a tombstone that shares the label does not hide it.
     */
    @Test
    void anUnindexedCollectionAtTheThresholdIsFoundByTheScanWhenATombstoneSharesItsLabel() throws Exception {
        String tenant = newTenant("a5sc");
        collection(tenant, name("a5sc-idx"), 300);
        PciReconciler r = reconciler(settings(16));
        r.reconcileOnce();
        gate2 = true;
        r.reconcileOnce();
        assertThat(uncovered(r, tenant)).as("setup: everything that holds an index is covered, so the scan runs").isEmpty();
        String label = name("a5sc-plain");
        long plain = collection(tenant, label, 300);   // at the threshold, no index of either kind
        String key = PciCatalog.idKey(M384, tenant, plain);
        assertThat(uncovered(r, tenant)).as("control: the scan finds it before the tombstone").containsExactly(key);
        addTombstoneOf(tenant, label);

        assertThat(uncovered(r, tenant)).as("and after: the tombstone sharing its label does not hide it").containsExactly(key);
    }
}
