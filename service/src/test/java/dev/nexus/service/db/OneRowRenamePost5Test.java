// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.LatchedRename;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.function.Function;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2; linda 2026-12-06): the one-row rename runs on the schema P4.1 leaves, where
 * {@code catalog_collections.superseded_by} is gone. The rename runs only past the latch, so after the drop every statement of its body (the row locks,
 * the live-target check, the registry row's own read and update, the tombstone repoint) must go by {@code superseded_by_id}: before the fix
 * {@code CollectionTombstones.lockRowsOfOneRowRename} named the column in an unconditional {@code OR} and failed 42703. The store is a stamped one with a
 * tombstone that names a live row, then the latch row, then {@link Shape#POST5}; nothing is bound.
 *
 * <p>The body is called directly ({@code CollectionOneRowRename.apply}, with the target check the route passes), in a tenant transaction, not through
 * {@code catalog.renameCollection}: that path starts with {@code CatalogRepository.refuseUnderReembedJob}, whose {@code reembed_jobs} name-column read
 * the chash A3b branch makes latch-aware (linda's scope note). A through-the-guard POST5 rename test belongs with that change.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class OneRowRenamePost5Test {

    private static final String TENANT = "one-row-post5";
    private static final String SVC_ROLE = "svc_one_row_post5";
    private static final String SVC_PASS = "svc_one_row_post5_pass";
    private static final String SRC = "knowledge__orp5src__minilm-l6-v2-384__v1";
    private static final String DST = "knowledge__orp5dst__minilm-l6-v2-384__v1";
    private static final String BUSY = "knowledge__orp5busy__minilm-l6-v2-384__v1";
    private static final String OLD = "knowledge__orp5old__minilm-l6-v2-384__v1";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private TenantScope scope;
    private CatalogRepository repo;
    private long srcId;
    private long busyId;
    private long oldId;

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
            PgContainerHelper.insertCollection(ctx, TENANT, SRC);
            srcId = CollectionIds.require(ctx, TENANT, SRC);
            PgContainerHelper.insertCollection(ctx, TENANT, BUSY);
            busyId = CollectionIds.require(ctx, TENANT, BUSY);
            PgContainerHelper.insertCollection(ctx, TENANT, OLD);
            oldId = CollectionIds.require(ctx, TENANT, OLD);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, SRC).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, srcId)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(oldId)).execute();
            LatchedRename.latch(ctx);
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
        RegistryLive.resetForTest();
        CollectionRegistry.evictAll();
        repo = new CatalogRepository(scope, () -> true, LatchedRename.guard());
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

    private Long idOf(String name) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    @Test
    void theStoreIsTheP41Shape() {
        assertThat(this.<Boolean>su(ctx -> RegistryLive.writeIdOnly(ctx))).as("setup: superseded_by is gone, and the database says so").isTrue();
    }

    private CollectionOneRowRename.Outcome rename(String from, String to) {
        return scope.withTenant(TENANT, ctx -> CollectionOneRowRename.apply(ctx, () -> true, TENANT, from, to, null, null, null,
            locked -> CollectionRenameChecks.target(repo, locked, TENANT, to, null), new String[5]));
    }

    /** A live target is an occupied name: refused with no column to read, and nothing changes. */
    @Test
    void aRenameOntoALiveTargetIsRefused_andWritesNothing() {
        assertThatThrownBy(() -> rename(SRC, BUSY))
            .isInstanceOf(CatalogRepository.CollectionMergeRefused.class).hasMessageContaining("target collection already exists");
        assertThat(idOf(SRC)).isEqualTo(srcId);
        assertThat(idOf(BUSY)).isEqualTo(busyId);
    }

    /** The rename keeps the id, a tombstone that names the row by id follows it, and the way back works. */
    @Test
    void theOneRowRenameBodyRunsWithNoSupersededByColumn_andARenameBackToo() {
        var outcome = rename(SRC, DST);

        assertThat(outcome.collectionId()).isEqualTo(srcId);
        assertThat(outcome.counts().get("catalog_collections_renamed")).isEqualTo(1);
        assertThat(idOf(DST)).as("the row keeps its id under the new label").isEqualTo(srcId);
        assertThat(idOf(SRC)).as("no row is left under the old label").isNull();
        assertThat(repo.listCollections(TENANT, null, null)).filteredOn(r -> OLD.equals(r.get("name"))).singleElement()
            .satisfies(r -> assertThat(r.get("superseded_by")).as("the tombstone names its successor by id: the new label follows").isEqualTo(DST));

        rename(DST, SRC);

        assertThat(idOf(SRC)).as("the rename back takes the label again, on the same id").isEqualTo(srcId);
        assertThat(idOf(DST)).isNull();
    }
}
