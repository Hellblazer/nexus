// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.VecPciRegistryNames;
import dev.nexus.service.datamove.Gate3;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Function;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_MODELS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P3.5c (nexus-p2m1x.25): {@link PciLeafCounting#count} reads the collection's rows by {@code collection_id} from gate 3, so a
 * registry row renamed in place (the chunk rows keep their old label until P4.1) is counted under its NEW label, and by the name before it.
 * The counting transaction is the reconciler's own (the admin role, the tenant bound by {@link PciLeafCounting#begin}).
 */
@Tag("integration")
class PciLeafCountingByIdIntegrationTest extends PciIdIndexSupport {

    private static final int ROWS = 7;
    private static final int CAP = 100;
    private static final Gate3 HELD = () -> true;

    @BeforeAll
    void dropTheRegistryNameKeys() throws Exception {
        asSuperuser(su -> {
            assertThat(VecPciRegistryNames.dropRegistryNameKeys(su)).as("non-vacuity: the registry's name keys exist and are dropped")
                .isNotEmpty();
            return null;
        });
    }

    /** Runs {@code work} in a counting transaction of the tenant's leaf, as the reconciler opens one. */
    private <T> T counting(String tenant, Function<DSLContext, T> work) throws Exception {
        PciCatalog.Leaf leaf = leaf(tenant);
        try (Connection c = adminDs.getConnection()) {
            c.setAutoCommit(false);
            DSLContext tx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(PciLeafCounting.begin(tx, leaf, Duration.ofSeconds(30), PciReconciler.SET_LOCAL_TENANT)).isTrue();
            try {
                return work.apply(tx);
            } finally {
                c.rollback();
            }
        }
    }

    private int count(String tenant, String collection, Gate3 gate3) throws Exception {
        Long id = registryIdOf(tenant, collection);
        Integer n = counting(tenant, tx -> PciLeafCounting.count(tx, 384, collection, id, M384, tenant, CAP, gate3));
        return n;
    }

    /** The registry's id of {@code label} now (the caller of the id overload holds the registry row); null for a label no row holds. */
    private Long registryIdOf(String tenant, String label) throws Exception {
        return asSuperuser(su -> su.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(label))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    /** The collection renamed in place: the id is kept, the chunk rows keep the old label. */
    private void rename(String tenant, String from, String to) throws Exception {
        int renamed = asSuperuser(su -> su.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, to)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(from)).execute());
        assertThat(renamed).isEqualTo(1);
        int carrying = asSuperuser(su -> su.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(to))));
        assertThat(carrying)
            .as("precondition: no chunk row carries the new label").isZero();
    }

    @Test
    void aRenamedCollection_isCountedByItsNewLabelFromGate3_andByTheOldOneBefore() throws Exception {
        String tenant = newTenant("cnt-r");
        collection(tenant, name("cnt-r-old"), ROWS);
        rename(tenant, name("cnt-r-old"), name("cnt-r-new"));

        assertThat(count(tenant, name("cnt-r-new"), HELD)).as("gate 3: the id of the new label").isEqualTo(ROWS);
        assertThat(count(tenant, name("cnt-r-old"), HELD)).as("gate 3: the old label is no collection").isZero();

    }

    @Test
    void theCapStillStopsTheCountOnTheIdPath() throws Exception {
        String tenant = newTenant("cnt-c");
        collection(tenant, name("cnt-c"), ROWS);
        Long id = registryIdOf(tenant, name("cnt-c"));
        int byId = counting(tenant, tx -> PciLeafCounting.count(tx, 384, name("cnt-c"), id, M384, tenant, 3, HELD));
        assertThat(byId).as("limit + 1 rows, as the name path stops").isEqualTo(4);
    }

    @Test
    void aNullIdIsNoCollection_aLabelThatResolvesToNoIdCountsNothing_andNeverFallsBackToTheName() throws Exception {
        String tenant = newTenant("cnt-n");
        collection(tenant, name("cnt-n"), ROWS);
        unstampOneRow(tenant, name("cnt-n"));   // one row with a NULL id beside its name

        assertThat(count(tenant, name("cnt-n"), HELD)).as("the NULL-id row is not in the collection by id").isEqualTo(ROWS - 1);
        assertThat(count(tenant, "", HELD)).as("an empty label resolves to no id").isZero();
        assertThat(count(tenant, name("cnt-n-nothing"), HELD)).as("an unregistered label resolves to no id").isZero();
        // a row carrying a '' name with a NULL id is no collection on either path's id arm
        asSuperuser(su -> su.update(CHUNKS).set(CHUNKS.COLLECTION, "")
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION_ID.isNull()).execute());
        assertThat(count(tenant, "", HELD)).as("the '' row is not found by the id arm: no fall back to the '' name").isZero();
    }

    /**
     * nexus-p2m1x.34: before gate 3 the pre-latch count is by the chunk rows' own name column. P4.0 stage B had it resolve the name to ids, and
     * before the stamp moves run every chunk's {@code collection_id} is NULL, so every collection counted zero and no per-collection index was built
     * until the stamps finished (never, on a store without pg_background). The state under test: chunk rows with a name and a NULL id.
     */
    @Test
    void beforeGate3_theRowsAreCountedByTheirName_whileNoRowCarriesAnId() throws Exception {
        String tenant = newTenant("cnt-u");
        String other = newTenant("cnt-u-other");
        collection(tenant, name("cnt-u"), ROWS);
        collection(other, name("cnt-u"), ROWS + 2);   // the same label under another tenant: never in this tenant's count
        int unstamped = asSuperuser(su -> su.update(CHUNKS).set(CHUNKS.COLLECTION_ID, (Long) null)
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(name("cnt-u"))).execute());
        assertThat(unstamped).as("non-vacuity: every row of the collection is unstamped").isEqualTo(ROWS);

        assertThat(count(tenant, name("cnt-u"), Gate3.never())).as("the name path counts the unstamped rows").isEqualTo(ROWS);
        int capped = counting(tenant, tx -> PciLeafCounting.count(tx, 384, name("cnt-u"), null, M384, tenant, 3, Gate3.never()));
        assertThat(capped).as("the cap stops the name count at limit + 1, with no registry id in hand").isEqualTo(4);
        assertThat(count(tenant, name("cnt-u-nothing"), Gate3.never())).as("a label no row carries counts nothing").isZero();
    }

    private static final String OTHER_MODEL = "pci-count-other-384";

    /** Rows of {@code collection} on {@code tenant} under a second 384-dimension model (its own leaf), unstamped: same tenant, same label, other model. */
    private void otherModelRows(String tenant, String collection, int rows) throws Exception {
        asSuperuser(su -> su.insertInto(EMBEDDING_MODELS, EMBEDDING_MODELS.EMBEDDING_MODEL, EMBEDDING_MODELS.DIMENSION, EMBEDDING_MODELS.PROVIDER)
            .values(OTHER_MODEL, 384, "onnx-local").onConflictDoNothing().execute());
        // the partitions are made by the schema owner, as newTenant does: a partition the superuser made would fail the owner's later create_tenant_partitions
        try (Connection owner = adminDs.getConnection()) {
            owner.setAutoCommit(true);
            DSLContext ctx = DSL.using(owner, SQLDialect.POSTGRES);
            dev.nexus.service.jooq.nexus.Routines.createModelPartition(ctx.configuration(), "nexus.chunks", OTHER_MODEL, true);
            dev.nexus.service.jooq.nexus.Routines.createTenantPartitions(ctx.configuration(), "nexus.chunks", tenant, true, true);
        }
        asSuperuser(su -> {
            var step = su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH,
                CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_384, CHUNKS.METADATA);
            for (int i = 0; i < rows; i++) {
                step = step.values(tenant, collection,
                    dev.nexus.service.db.Chash.fromHex(dev.nexus.service.db.Chash.ofText(tenant + "/other/" + collection + "/" + i).toHex()).toBytes(),
                    OTHER_MODEL, "other " + i, vector(i), org.jooq.JSONB.jsonb("{}"));
            }
            step.execute();
            return null;
        });
    }

    @Test
    void beforeGate3_aSecondModelsRowsOfTheSameLabelAreNotCounted() throws Exception {
        String tenant = newTenant("cnt-m");
        collection(tenant, name("cnt-m"), ROWS);
        otherModelRows(tenant, name("cnt-m"), 5);
        asSuperuser(su -> su.update(CHUNKS).set(CHUNKS.COLLECTION_ID, (Long) null)
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(name("cnt-m"))).execute());

        assertThat(count(tenant, name("cnt-m"), Gate3.never()))
            .as("the leaf's model only: the other model's 5 rows of the same tenant and label are not in the count").isEqualTo(ROWS);
    }

    @Test
    void beforeGate3_aHalfStampedCollectionIsCountedWhole() throws Exception {
        String tenant = newTenant("cnt-h");
        collection(tenant, name("cnt-h"), ROWS);
        int unstamped = asSuperuser(su -> su.update(CHUNKS).set(CHUNKS.COLLECTION_ID, (Long) null)
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(name("cnt-h")))
            .and(CHUNKS.CHASH.in(su.select(CHUNKS.CHASH).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(name("cnt-h"))).orderBy(CHUNKS.CHASH).limit(4)))
            .execute());
        assertThat(unstamped).as("non-vacuity: four rows unstamped, three still stamped").isEqualTo(4);

        assertThat(count(tenant, name("cnt-h"), Gate3.never())).as("every row of the name, stamped or not").isEqualTo(ROWS);
    }
}
