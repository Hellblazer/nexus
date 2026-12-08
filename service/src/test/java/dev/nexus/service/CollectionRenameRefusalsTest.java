// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionMint;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.function.Function;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2): the two refusals of the deleted {@code CollectionRenameTupleTest} that the one-row rename still owes, on a
 * latched store. The name path that test drove is retired; {@code CollectionRenameChecks.shared} (the live-target refusal) and the one-row body's tuple
 * check ({@code CollectionMint.refuseHeldTuple}) run on the one-row path, with the live-tuple partial UNIQUE index present and absent as before. A
 * refusal writes nothing: the source keeps its id and its label, and the new label has no row.
 *
 * <p>As a NOBYPASSRLS service role, as the engine runs, through {@link LatchedRename} (the guard whose readiness is complete, over a store with the
 * latch row).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionRenameRefusalsTest {

    private static final String TENANT = "rename-refusals-tenant";
    private static final String SVC_ROLE = "svc_rename_refusals";
    private static final String SVC_PASS = "svc_rename_refusals_pass";
    private static final String MODEL = "bge-base-en-v15-768";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    CatalogRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        su(ctx -> {
            LatchedRename.latch(ctx);
            return null;
        });
        var config = new HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new HikariDataSource(config);
        repo = new CatalogRepository(new TenantScope(svcDs), () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void indexAbsent() {
        su(ctx -> {
            CollectionMintSupport.dropIndex(ctx);
            return null;
        });
    }

    private <T> T su(Function<DSLContext, T> work) {
        try (Connection c = pg.createConnection("")) {
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private void indexState(boolean present) {
        if (present) {
            su(ctx -> {
                CollectionMintSupport.createIndex(ctx);
                return null;
            });
        }
        assertThat(su(CollectionMintSupport::indexPresent)).as("guard: the index state under test").isEqualTo(present);
    }

    private void register(String name, String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", name);
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        repo.upsertCollection(TENANT, m, true);
    }

    private Record row(String name) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.OWNER_ID)
            .from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne());
    }

    private void assertLiveWithId(String name, String owner, long id) {
        Record r = row(name);
        assertThat(r).as("row %s", name).isNotNull();
        assertThat(r.get(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)).as("%s is live", name).isNull();
        assertThat(r.get(CATALOG_COLLECTIONS.COLLECTION_ID)).as("%s keeps its id", name).isEqualTo(id);
        assertThat(r.get(CATALOG_COLLECTIONS.OWNER_ID)).isEqualTo(owner);
    }

    /** A live row of the new label is an occupied name: refused, and neither row changes. */
    private void assertRenameOntoALiveTargetIsRefused(String suffix) {
        String xOwner = "rf-busy-x-owner-" + suffix;
        String yOwner = "rf-busy-y-owner-" + suffix;
        register("busy-x-" + suffix, xOwner);
        register("busy-y-" + suffix, yOwner);
        long xId = row("busy-x-" + suffix).get(CATALOG_COLLECTIONS.COLLECTION_ID);
        long yId = row("busy-y-" + suffix).get(CATALOG_COLLECTIONS.COLLECTION_ID);

        assertThatThrownBy(() -> repo.renameCollection(TENANT, "busy-x-" + suffix, "busy-y-" + suffix))
            .isInstanceOf(CatalogRepository.CollectionMergeRefused.class).hasMessageContaining("target collection already exists");

        assertLiveWithId("busy-x-" + suffix, xOwner, xId);
        assertLiveWithId("busy-y-" + suffix, yOwner, yId);
    }

    @Test
    void aRenameOntoALiveTargetIsRefusedAndWritesNothing_withTheIndexPresent() {
        indexState(true);
        assertRenameOntoALiveTargetIsRefused("on");
    }

    @Test
    void aRenameOntoALiveTargetIsRefusedAndWritesNothing_withTheIndexAbsent() {
        indexState(false);
        assertRenameOntoALiveTargetIsRefused("off");
    }

    /** A rename whose new owner puts the row on a tuple another collection holds is refused, naming both. */
    private void assertRenameOntoAHeldTupleIsRefusedNamingBoth(String suffix) {
        String heldOwner = "rf-held-owner-" + suffix;
        String moverOwner = "rf-mover-owner-" + suffix;
        register("held-holder-" + suffix, heldOwner);
        register("mover-" + suffix, moverOwner);
        long moverId = row("mover-" + suffix).get(CATALOG_COLLECTIONS.COLLECTION_ID);

        assertThatThrownBy(() -> repo.renameCollection(TENANT, "mover-" + suffix, "moved-" + suffix, null, "knowledge", heldOwner))
            .as("a rename whose new owner puts the row on a tuple another collection holds")
            .isInstanceOf(CollectionMint.LiveTupleConflict.class)
            .hasMessageContaining("held-holder-" + suffix).hasMessageContaining("moved-" + suffix);

        assertLiveWithId("mover-" + suffix, moverOwner, moverId);
        assertThat(row("moved-" + suffix)).as("nothing was written under the new label").isNull();
    }

    @Test
    void aRenameOntoATupleAnotherCollectionHoldsIsRefusedNamingBoth_withTheIndexAbsent() {
        indexState(false);
        assertRenameOntoAHeldTupleIsRefusedNamingBoth("off");
    }

    @Test
    void aRenameOntoATupleAnotherCollectionHoldsIsRefusedNamingBoth_withTheIndexPresent() {
        indexState(true);
        assertRenameOntoAHeldTupleIsRefusedNamingBoth("on");
    }

    /** Non-vacuity: with no conflict the same rename succeeds on this store, so a refusal above is the check and not the setup. */
    @Test
    void theSameRenameWithNoConflictSucceeds() {
        indexState(true);
        register("free-x", "rf-free-owner");
        long id = row("free-x").get(CATALOG_COLLECTIONS.COLLECTION_ID);

        repo.renameCollection(TENANT, "free-x", "free-y");

        assertLiveWithId("free-y", "rf-free-owner", id);
        assertThat(row("free-x")).as("the one-row rename keeps the id and leaves no tombstone under the old label").isNull();
    }
}
