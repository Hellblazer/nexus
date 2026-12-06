// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.CollectionRow;
import dev.nexus.service.db.ReembedJobRepository;
import dev.nexus.service.db.RegistryLive;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.datamove.Gate3;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;
import java.util.function.Function;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2; linda's POST5 item): every registry row read, not only the liveness predicate, runs on the schema P4.1
 * leaves, where {@code catalog_collections.superseded_by} is gone. Before the fix {@code CollectionIds.require} (the write transaction's
 * {@code lockForWrite} then {@code fillOrNull}), {@code readLabels}, {@code readSharedForWrite}/{@code lockForCleanup} ({@code readLocked}) and the cache-miss read
 * under {@code lookup} each selected the dropped column and failed 42703. The row's {@code supersededBy} is derived from {@code superseded_by_id}: the
 * successor's label, and empty for a live row.
 *
 * <p>The store is a stamped one (the P4.1 starting point, {@code bootPreDropStore}), then {@link Shape#POST5}. Nothing is bound or primed: the form
 * {@link RegistryLive} picks comes from the database, which has no {@code superseded_by} column.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class RegistryLivePost5Test {

    private static final String TENANT = "reg-live-post5";
    private static final String SVC_ROLE = "svc_reg_live_post5";
    private static final String SVC_PASS = "svc_reg_live_post5_pass";
    private static final String LIVE = "knowledge__rlp5live__minilm-l6-v2-384__v1";
    private static final String OTHER = "knowledge__rlp5other__minilm-l6-v2-384__v1";
    private static final String OLD = "knowledge__rlp5old__minilm-l6-v2-384__v1";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private TenantScope scope;
    private long liveId;
    private long otherId;
    private long oldId;
    private final UUID job = UUID.nameUUIDFromBytes("rlp5-job".getBytes());

    @BeforeAll
    void start() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            PgContainerHelper.installTestObjectsAfterProductSchema(su);
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, LIVE);
            liveId = CollectionIds.require(ctx, TENANT, LIVE);
            PgContainerHelper.insertCollection(ctx, TENANT, OTHER);
            otherId = CollectionIds.require(ctx, TENANT, OTHER);
            PgContainerHelper.insertCollection(ctx, TENANT, OLD);
            oldId = CollectionIds.require(ctx, TENANT, OLD);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, LIVE).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, liveId)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(oldId)).execute();
            OffsetDateTime now = OffsetDateTime.now();
            ctx.insertInto(REEMBED_JOBS).set(REEMBED_JOBS.TENANT_ID, TENANT).set(REEMBED_JOBS.JOB_ID, job).set(REEMBED_JOBS.STATE, "planned")
                .set(REEMBED_JOBS.STARTED_AT, now).set(REEMBED_JOBS.UPDATED_AT, now)
                .set(REEMBED_JOBS.SOURCE_COLLECTION, LIVE).set(REEMBED_JOBS.TARGET_COLLECTION, OTHER)
                .set(REEMBED_JOBS.SOURCE_COLLECTION_ID, liveId).set(REEMBED_JOBS.TARGET_COLLECTION_ID, otherId).execute();
            return null;
        });
        try (Connection c = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, c);
        }
        var config = new HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new HikariDataSource(config);
        scope = new TenantScope(svcDs);
        RegistryLive.resetForTest();   // nothing is bound or primed: the form comes from the database alone
        CollectionRegistry.evictAll();
    }

    @AfterAll
    void stop() {
        CollectionRegistry.evictAll();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private <T> T su(Function<DSLContext, T> work) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    /** A POST5 store with no binding at all gets the id-only form, on each way a statement reaches the database. */
    @Test
    void aStoreWithNoBindingGetsTheIdOnlyForm_onADataSourceAndOnAConnection() {
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).as("a plain connection").isTrue();
        assertThat(this.<Boolean>su(ctx -> RegistryLive.writeIdOnly(ctx))).as("the column is gone: writers write the id alone").isTrue();
        assertThat(scope.<Boolean>withTenant(TENANT, ctx -> RegistryLive.readIdOnly(ctx))).as("a tenant scope's transaction").isTrue();
        DSLContext overDataSource = DSL.using(svcDs, SQLDialect.POSTGRES);
        assertThat(RegistryLive.readIdOnly(overDataSource)).as("a DataSource").isTrue();
        // the statement the readers build is rendered by the database it runs on: no column that is not there
        String sql = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CollectionRegistry.notSuperseded()).getSQL());
        assertThat(sql).contains("superseded_by_id").doesNotContain("\"superseded_by\"");
        // run over the pool with no tenant stamped (RLS shows no row), so what is asserted is that the statement runs: no 42703 on the missing column
        assertThatCode(() -> overDataSource.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CollectionRegistry.notSuperseded()).fetch()).doesNotThrowAnyException();
    }

    @Test
    void theStoreIsTheP41Shape() {
        boolean columnThere = su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("information_schema", "columns")))
            .where(DSL.field(DSL.name("table_name"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("column_name"), String.class).eq("superseded_by"))));
        assertThat(columnThere).as("setup: superseded_by is gone").isFalse();
    }

    /** {@code CollectionIds.require} -> {@code lockForWrite} -> {@code fillOrNull}: the write transaction's registry check. */
    @Test
    void requireRunsAndAnswersTheRowsId() {
        Long required = scope.withTenant(TENANT, ctx -> CollectionIds.require(ctx, TENANT, LIVE));
        assertThat(required).isEqualTo(liveId);
        String oldSuperseded = scope.withTenant(TENANT, ctx -> CollectionRegistry.requireForWrite(ctx, TENANT, OLD)).supersededBy();
        assertThat(oldSuperseded)
            .as("a tombstone's supersededBy is derived from its id: the successor's label").isEqualTo(LIVE);
    }

    @Test
    void readLabelsDerivesSupersededByFromTheId() {
        var rows = scope.withTenant(TENANT, ctx -> CollectionRegistry.shared().readLabels(ctx, TENANT, List.of(LIVE, OLD, OTHER)));
        assertThat(rows.get(LIVE).isSuperseded()).isFalse();
        assertThat(rows.get(LIVE).supersededBy()).isEmpty();
        assertThat(rows.get(OLD).isSuperseded()).isTrue();
        assertThat(rows.get(OLD).supersededBy()).isEqualTo(LIVE);
        assertThat(rows.get(OTHER).collectionId()).isEqualTo(otherId);
    }

    /** {@code readLocked}, through {@code readSharedForWrite} and {@code lockForCleanup}. */
    @Test
    void readLockedRunsAndDerivesSupersededByFromTheId() {
        List<CollectionRow> rows = scope.withTenant(TENANT, ctx -> CollectionRegistry.readSharedForWrite(ctx, TENANT, List.of(LIVE, OLD)));
        assertThat(rows).extracting(CollectionRow::collectionId).containsExactly(liveId, oldId);
        assertThat(rows.get(1).supersededBy()).isEqualTo(LIVE);
        assertThat(rows.get(0).supersededBy()).isEmpty();
        scope.withTenant(TENANT, ctx -> {
            CollectionRegistry.lockForCleanup(ctx, TENANT, List.of(oldId), List.of(LIVE));
            return null;
        });
    }

    @Test
    void lookupAndGetCollectionAndTheJobsIdOfRunWithNoNameColumn() {
        CollectionRegistry.evictAll();
        assertThat(CollectionRegistry.lookup(scope, TENANT, LIVE).collectionId()).isEqualTo(liveId);
        var got = new CatalogRepository(scope, Gate3.never(), RenameGuard.open()).getCollection(TENANT, LIVE);
        assertThat(((Number) got.get("collection_id")).longValue()).isEqualTo(liveId);
        var jobs = new ReembedJobRepository(scope, () -> true);
        assertThat(jobs.setLastError(TENANT, job, "planned", "post5")).isTrue();
        String lastError = su(ctx -> ctx.select(REEMBED_JOBS.LAST_ERROR).from(REEMBED_JOBS).where(REEMBED_JOBS.JOB_ID.eq(job)).fetchOne(REEMBED_JOBS.LAST_ERROR));
        assertThat(lastError).isEqualTo("post5");
    }
}
