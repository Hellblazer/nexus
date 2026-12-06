// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.PgSession.PciSettings;
import java.sql.Connection;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.1 A3b, the PCI builder's name-predicate build (nexus-p2m1x.35): {@code CREATE INDEX ... WHERE collection = %L} names the
 * chunk leaf's name column, which P4.1 step 2 drops. The build keys on whether the column EXISTS on the leaf: where it does, the name index is built
 * as before; where it does not, the build is REFUSED ({@code DdlOutcome.REJECTED}, nothing sent to the server), never sent to fail with
 * 42703 (the reconciler counts a failure and backs the collection off). The id build is unchanged on every shape, which is also what proves
 * the pass ran against a live leaf. Pre-drop, POST2 and POST5 of {@link Rdr229PostDropSchemaFixture}.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41A3bPciNameBuildTest {

    private static final String TENANT = "p41-a3b-pci";
    private static final String COLL = "knowledge__p41a3bpci__minilm-l6-v2-384__v1";
    private static final String MODEL = "minilm-l6-v2-384";
    private static final String NONCE = "a3bc0de1";

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, long collectionId) {
        void close() {
            ds.close();
            pg.stop();
        }
    }

    private Store pre;
    private Store post2;
    private Store post5;

    @BeforeAll
    void startAll() throws Exception {
        pre = start(null);
        post2 = start(Shape.POST2);
        post5 = start(Shape.POST5);
    }

    @AfterAll
    void stopAll() {
        for (Store s : new Store[] {pre, post2, post5}) {
            if (s != null) s.close();
        }
    }

    private static Store start(Shape shape) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        long id;
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, COLL);
            id = CollectionIds.require(ctx, TENANT, COLL);
            if (shape != null) Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(2);
        cfg.setAutoCommit(true);
        return new Store(pg, new HikariDataSource(cfg), id);
    }

    private static PciBuilderSession builder(Store s) {
        return new PciBuilderSession(s.pg().getJdbcUrl(), s.pg().getUsername(), s.pg().getPassword(), NONCE,
            new PciSettings(true, 200, 600, 16, null, false));
    }

    private static PciCatalog.Leaf leaf(Store s) {
        var hits = new PciCatalog(s.ds()).read().leaves().stream()
            .filter(l -> MODEL.equals(l.model()) && TENANT.equals(l.tenant())).toList();
        assertThat(hits).as("exactly one leaf for (%s, %s)", MODEL, TENANT).hasSize(1);
        return hits.get(0);
    }

    @Test
    void preDrop_theNameIndexIsBuiltAsBefore() {
        try (var pass = builder(pre).open()) {
            assertThat(pass.build(leaf(pre), 384, COLL)).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        assertThat(leaf(pre).indexes().stream().filter(PciCatalog.Index::parsed).map(PciCatalog.Index::collection))
            .containsExactly(COLL);
    }

    @Test
    void post2_theNameBuildIsRefusedBecauseTheLeafHasNoNameColumn_andTheIdBuildStillRuns() {
        assertRefusedNameBuildAndLiveIdBuild(post2);
    }

    @Test
    void post5_theNameBuildIsRefusedBecauseTheLeafHasNoNameColumn_andTheIdBuildStillRuns() {
        assertRefusedNameBuildAndLiveIdBuild(post5);
    }

    private static void assertRefusedNameBuildAndLiveIdBuild(Store s) {
        try (var pass = builder(s).open()) {
            assertThat(pass.build(leaf(s), 384, COLL))
                .as("a name-predicate build on a leaf without the column is refused, not sent to fail with 42703")
                .isEqualTo(PciBuilderSession.DdlOutcome.REJECTED);
            assertThat(pass.buildById(leaf(s), 384, s.collectionId())).isEqualTo(PciBuilderSession.DdlOutcome.DONE);
        }
        var indexes = leaf(s).indexes();
        assertThat(indexes.stream().filter(PciCatalog.Index::parsed)).as("no name index was built").isEmpty();
        assertThat(indexes.stream().filter(PciCatalog.Index::idParsed).map(PciCatalog.Index::collectionId))
            .containsExactly(s.collectionId());
    }
}
