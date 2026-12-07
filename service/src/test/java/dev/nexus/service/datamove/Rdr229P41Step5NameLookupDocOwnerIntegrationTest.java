// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.jooq.nexus.Routines;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; bob's review and marlowe's ruling, 2026-12-06): {@code nexus.catalog_collection_doc_owner(tenant, label)}, the owner a registry row's documents
 * name, on the store the real path leaves (step 5 applied), where a tombstone and a live row share a label.
 *
 * <p>BEHAVIOUR CHANGE, deliberate: the function reads the LIVE row's documents only. Before, it read the documents of every row of the label, so a label a tombstone still held lent the
 * tombstone's document owner to a NEW collection that reused the label, and mixed the two rows' documents when both existed. A row that reuses a label is a different collection and must
 * not inherit an owner from the tombstone's documents.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5NameLookupDocOwnerIntegrationTest {

    private static final String TENANT = "s5nl-ow";

    private Step5NameLookupEnv env;
    private String model;
    private int worlds;

    @BeforeAll
    void start() throws Exception {
        env = Step5NameLookupEnv.start();
        env.partitions(TENANT);
        model = env.model(768);
    }

    @AfterAll
    void stop() throws Exception {
        if (env != null) env.close();
    }

    private void docsRow(long id, String name, String owner, Long successor) {
        var insert = env.ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "docs").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live");
        if (successor != null) {
            insert.set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        }
        insert.execute();
    }

    @Test
    void theOwnerIsReadFromTheLiveRowsDocuments_notFromTheTombstonesOfItsLabel() {
        int n = ++worlds;
        long base = 9_700_000L + n * 100L;
        String label = "ow-lab-" + n;
        docsRow(base + 1, "ow-succ-" + n, "ow-succ-owner-" + n, null);
        docsRow(base + 2, label, "ow-old-" + n, base + 1);        // T: the tombstone, with two documents of owner 7-<n>
        docsRow(base + 3, label, "ow-live-" + n, null);           // L: the live row, with one document of owner 8-<n>
        env.document(TENANT, "7." + n + ".1", base + 2);
        env.document(TENANT, "7." + n + ".2", base + 2);
        env.document(TENANT, "8." + n + ".1", base + 3);
        assertThat(Routines.catalogCollectionDocOwner(env.ctx.configuration(), TENANT, label))
            .as("the live row's own document names the owner; the tombstone's two documents do not outvote it").isEqualTo("8-" + n);
    }

    @Test
    void aLiveRowWithNoDocuments_getsNoOwnerFromTheTombstonesDocuments() {
        int n = ++worlds;
        long base = 9_700_000L + n * 100L;
        String label = "ow-lab-" + n;
        docsRow(base + 1, "ow-succ-" + n, "ow-succ-owner-" + n, null);
        docsRow(base + 2, label, "ow-old-" + n, base + 1);
        docsRow(base + 3, label, "ow-live-" + n, null);
        env.document(TENANT, "7." + n + ".1", base + 2);
        assertThat(Routines.catalogCollectionDocOwner(env.ctx.configuration(), TENANT, label))
            .as("the live row has no documents: nothing names its owner").isNull();
    }

    @Test
    void aNewRowThatReusesALabelOnlyATombstoneHolds_getsNoOwnerFromIt() {
        int n = ++worlds;
        long base = 9_700_000L + n * 100L;
        String label = "ow-lab-" + n;
        docsRow(base + 1, "ow-succ-" + n, "ow-succ-owner-" + n, null);
        docsRow(base + 2, label, "ow-old-" + n, base + 1);
        env.document(TENANT, "7." + n + ".1", base + 2);
        assertThat(Routines.catalogCollectionDocOwner(env.ctx.configuration(), TENANT, label))
            .as("no live row exists yet, as at the BEFORE INSERT trigger: the tombstone's documents name no owner for it").isNull();
    }

    @Test
    void aNewRowThatReusesALabelOnlyATombstoneHolds_keepsItsOwnWhenRegistered() {
        int n = ++worlds;
        long base = 9_700_000L + n * 100L;
        String label = "ow-lab-" + n;
        docsRow(base + 1, "ow-succ-" + n, "ow-succ-owner-" + n, null);
        docsRow(base + 2, label, "ow-old-" + n, base + 1);
        env.document(TENANT, "7." + n + ".1", base + 2);
        docsRow(base + 3, label, "ow-new-" + n, null);           // the registration the owner-from-documents trigger sees
        assertThat(env.ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(base + 3)).fetchOne(CATALOG_COLLECTIONS.OWNER_ID))
            .as("the new row keeps the owner it was registered with: it did not inherit the tombstone's document owner").isEqualTo("ow-new-" + n);
    }

    /** The trigger fires on UPDATE OF owner_id: a retired row's owner is not re-derived from the LIVE row's documents that now share its label (nexus-p2m1x.35, the owner-from-docs guard). */
    @Test
    void anUpdateOfARetiredRowsOwner_isNotReDerivedFromTheLiveRowsDocuments() {
        int n = ++worlds;
        long base = 9_700_000L + n * 100L;
        String label = "ow-lab-" + n;
        docsRow(base + 1, "ow-succ-" + n, "ow-succ-owner-" + n, null);
        docsRow(base + 2, label, "ow-old-" + n, base + 1);        // T: the tombstone
        docsRow(base + 3, label, "ow-live-" + n, null);           // L: the live row, whose document names owner 8-<n>
        env.document(TENANT, "8." + n + ".1", base + 3);
        env.ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.OWNER_ID, "ow-moved-" + n)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(base + 2)).execute();
        assertThat(env.ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(base + 2)).fetchOne(CATALOG_COLLECTIONS.OWNER_ID))
            .as("the tombstone keeps the owner it was given, not the one the live row's document names").isEqualTo("ow-moved-" + n);
        // the control: the same update of the LIVE row is still derived from its documents
        env.ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.OWNER_ID, "ow-moved-live-" + n)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(base + 3)).execute();
        assertThat(env.ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(base + 3)).fetchOne(CATALOG_COLLECTIONS.OWNER_ID))
            .as("control: a live row's owner is still derived from its documents").isEqualTo("8-" + n);
    }
}
