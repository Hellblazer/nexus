// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.14, review M5): {@code nexus.drop_tenant_partitions(tenant)} also deletes the tenant's
 * {@code nexus.pci_leaf_required_set} rows (vectors-098-2), as vectors-097-3 does for {@code chunk_pending_sweep}: the table has no
 * foreign key, so nothing else removes a dropped tenant's published sets. Run as the schema owner of a store migrated by a non-superuser
 * role, the shape of {@link DropTenantPartitionsIntegrationTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class DropTenantPartitionsRequiredSetIntegrationTest {

    private static final String GONE = "p270-drop-a";
    private static final String BYSTANDER = "p270-drop-b";
    private static final String MODEL_A = "minilm-l6-v2-384";
    private static final String MODEL_B = "voyage-code-3";

    private static final org.jooq.Table<?> TABLE = DSL.table(DSL.name("nexus", "pci_leaf_required_set"));
    private static final org.jooq.Field<String> MODEL = DSL.field(DSL.name("embedding_model"), String.class);
    private static final org.jooq.Field<String> TENANT = DSL.field(DSL.name("tenant_id"), String.class);
    private static final org.jooq.Field<Long[]> IDS = DSL.field(DSL.name("required_ids"), org.jooq.impl.SQLDataType.BIGINT.getArrayDataType());
    private static final org.jooq.Field<Integer> QUALIFYING = DSL.field(DSL.name("qualifying_count"), Integer.class);
    private static final org.jooq.Field<Integer> CAP = DSL.field(DSL.name("cap"), Integer.class);
    private static final org.jooq.Field<java.time.OffsetDateTime> AT = DSL.field(DSL.name("computed_at"), java.time.OffsetDateTime.class);

    PostgreSQLContainer<?> pg;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.startMigratedByOwner();
    }

    @AfterAll
    void stop() {
        if (pg != null) pg.stop();
    }

    private static DSLContext dsl(Connection c) {
        return DSL.using(c, SQLDialect.POSTGRES);
    }

    private void publish(DSLContext su, String model, String tenant, long id) {
        su.insertInto(TABLE, MODEL, TENANT, IDS, QUALIFYING, CAP, AT)
            .values(model, tenant, new Long[] {id}, 1, 16, java.time.OffsetDateTime.now())
            .execute();
    }

    private int rows(DSLContext su, String tenant) {
        return su.fetchCount(TABLE, TENANT.eq(tenant));
    }

    @Test
    void droppingATenant_deletesItsPublishedRequiredSets_andLeavesAnotherTenantsAlone() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = dsl(su);
            PgContainerHelper.seedServiceToken(ctx, "tok-" + GONE, GONE, "p270drop");
            PgContainerHelper.seedServiceToken(ctx, "tok-" + BYSTANDER, BYSTANDER, "p270drop");
            publish(ctx, MODEL_A, GONE, 1);
            publish(ctx, MODEL_B, GONE, 2);
            publish(ctx, MODEL_A, BYSTANDER, 3);
            assertThat(rows(ctx, GONE)).as("non-vacuity: the tenant has a row per leaf").isEqualTo(2);
        }

        int dropped;
        try (Connection admin = DriverManager.getConnection(pg.getJdbcUrl(), PgContainerHelper.TEMPLATE_OWNER, PgContainerHelper.TEMPLATE_OWNER_PASSWORD)) {
            dropped = PartitionScratch.dropTenantPartitions(dsl(admin), GONE);
        }

        assertThat(dropped).as("non-vacuity: the tenant had leaves to drop").isPositive();
        try (Connection su = pg.createConnection("")) {
            assertThat(rows(dsl(su), GONE)).as("the dropped tenant's published sets are gone").isZero();
            assertThat(rows(dsl(su), BYSTANDER)).as("another tenant's set stays").isEqualTo(1);
        }
    }
}
