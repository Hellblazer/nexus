// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.SchemaMigrator;
import liquibase.Contexts;
import liquibase.LabelExpression;
import liquibase.Liquibase;
import liquibase.database.Database;
import liquibase.database.DatabaseFactory;
import liquibase.database.jvm.JdbcConnection;
import liquibase.resource.ClassLoaderResourceAccessor;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

/**
 * RDR-229 P4.2 (nexus-p2m1x.36): {@code catalog-054-1} drops {@code nexus.idx_catalog_collections_legacy} and the column
 * {@code nexus.catalog_collections.legacy_grandfathered} (D5; P3.8 stopped every writer, the P2.8 engine cut dropped the reader's
 * filters). The registry's other columns and rows are untouched.
 *
 * <p>The drop waits for the stamp move {@code rdr229-stamp-catalog_collections} to have completed: a precondition with
 * {@code onFail="CONTINUE"} on its {@code completed_at}. A skip records nothing, so the changeset is retried at every boot. The
 * empty-registry arm (a fresh install drops at boot 1) is settled (Sam, ask rdr229-p40-fresh, option 2) and passes only where the migrating
 * role provably sees every tenant's rows: the owner-read policy exists, or the role is a superuser or has BYPASSRLS.
 *
 * <p>Every test runs as a NOBYPASSRLS, non-superuser owner (the production migration role's shape).
 */
class CatalogCollectionsLegacyGrandfatheredDropTest {

    private static final String ADMIN_ROLE = "nexus_admin_legacydrop";
    private static final String ADMIN_PASS = "nexus_admin_legacydrop_pass";
    private static final String MASTER_CHANGELOG = "db/changelog/db.changelog-master.xml";

    static final String DROP_CHANGESET = "catalog-054-1";
    private static final String STAMP_MOVE = "rdr229-stamp-catalog_collections";
    private static final String COLUMN = "legacy_grandfathered";
    private static final String INDEX = "idx_catalog_collections_legacy";

    @Test
    void aFreshInstallHasNeitherTheColumnNorTheIndex_andTheChangesetIsRecorded() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    assertGone(su);
                    assertThat(changesetRecorded(su, DROP_CHANGESET))
                        .as("an empty registry has no row for the stamp move to wait on: the drop runs on the first boot").isTrue();
                }
            }
        } finally {
            pg.stop();
        }
    }

    @Test
    void aRegistryWithRowsWaitsForTheStampMove_thenDropsBothAndKeepsTheRows() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, DROP_CHANGESET);
                try (Connection su = pg.createConnection("")) {
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", COLUMN))
                        .as("premise: the walk to the drop leaves the column").isTrue();
                    assertThat(PgCatalogProbes.indexExists(ctx, "nexus", INDEX)).as("premise: and the index").isTrue();
                    insertCollection(su, "t1", "docs__owner1__voyage-context-3__v1");
                    insertCollection(su, "t1", "docs__legacyslug");
                }

                // Boot with a registry row and the stamp move still open: skipped, UNRECORDED (CONTINUE, never MARK_RAN).
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", COLUMN)).isTrue();
                    assertThat(changesetRecorded(su, DROP_CHANGESET)).as("a CONTINUE skip records nothing").isFalse();
                    assertThat(changesetRecorded(su, "grants-nexus-svc-1")).as("the walk went on").isTrue();
                    completeStampMove(su);
                }

                // The worker has completed the move; the next boot drops.
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    assertGone(su);
                    assertThat(changesetRecorded(su, DROP_CHANGESET)).isTrue();
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                        .orderBy(CATALOG_COLLECTIONS.NAME).fetch(CATALOG_COLLECTIONS.NAME))
                        .as("the drop removes the column, never a row").containsExactly("docs__legacyslug",
                            "docs__owner1__voyage-context-3__v1");
                }
            }
        } finally {
            pg.stop();
        }
    }

    /**
     * Where vectors-065-1 was MARK_RAN (the single-role posture) the owner-read policy is absent and tenant_isolation shows the migrating role an
     * empty table whatever it holds, so "no row" proves nothing: the changeset waits for the stamp move instead of dropping on an unseen registry.
     */
    @Test
    void withoutTheOwnerReadPolicyAnEmptyLookingRegistryIsNotEmpty_theDropWaits() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, DROP_CHANGESET);
                try (Connection su = pg.createConnection("")) {
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_policy")))
                        .where(DSL.field(DSL.name("polname"), String.class).eq("catalog_collections_owner_read"))))
                        .as("premise: the walk to the drop installed the owner-read policy for the migrating role").isTrue();
                    PgContainerHelper.dropPolicy(su, CATALOG_COLLECTIONS, "catalog_collections_owner_read");
                }

                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", COLUMN))
                        .as("the registry is empty and the policy is gone: the migrating role cannot tell, so the drop is skipped").isTrue();
                    assertThat(changesetRecorded(su, DROP_CHANGESET)).as("a CONTINUE skip records nothing").isFalse();
                    PgContainerHelper.createPolicyUsingTrue(su, CATALOG_COLLECTIONS, "catalog_collections_owner_read",
                        PgContainerHelper.PolicyKind.PERMISSIVE, "SELECT", ADMIN_ROLE);
                }

                // The policy is back: the next boot sees the empty registry and drops.
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    assertGone(su);
                    assertThat(changesetRecorded(su, DROP_CHANGESET)).isTrue();
                }
            }
        } finally {
            pg.stop();
        }
    }

    /** The registry takes a write and answers a read with no legacy_grandfathered anywhere (the P3.8 shape of a row). */
    @Test
    void theRegistryReadsAndWritesAfterTheDrop() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    assertGone(su);
                    insertCollection(su, "t1", "code__owner1__voyage-code-3__v1");
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.DISPLAY_NAME, "renamed")
                        .where(CATALOG_COLLECTIONS.NAME.eq("code__owner1__voyage-code-3__v1")).execute()).isEqualTo(1);
                    assertThat(ctx.select(CATALOG_COLLECTIONS.DISPLAY_NAME).from(CATALOG_COLLECTIONS)
                        .where(CATALOG_COLLECTIONS.NAME.eq("code__owner1__voyage-code-3__v1")).fetchOne(0)).isEqualTo("renamed");
                    assertThat(ctx.fetchCount(CATALOG_COLLECTIONS)).isEqualTo(1);
                }
            }
        } finally {
            pg.stop();
        }
    }

    // ── assertions and fixtures ─────────────────────────────────────────────────

    private static void assertGone(Connection su) {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", COLUMN)).as("the column is dropped").isFalse();
        assertThat(PgCatalogProbes.indexExists(ctx, "nexus", INDEX)).as("the index is dropped").isFalse();
    }

    private static void insertCollection(Connection su, String tenant, String name) {
        DSL.using(su, SQLDialect.POSTGRES)
            .insertInto(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME,
                CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL,
                CATALOG_COLLECTIONS.MODEL_VERSION, CATALOG_COLLECTIONS.LIFECYCLE_STATE)
            .values(tenant, name, name.startsWith("code") ? "code" : "docs", "1.1",
                name.startsWith("code") ? "voyage-code-3" : "voyage-context-3", "v1", "live")
            .execute();
    }

    /** The worker's part: rdr229-stamp-catalog_collections (registered by vectors-070) completes. */
    private static void completeStampMove(Connection su) {
        assertThat(DSL.using(su, SQLDialect.POSTGRES).update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now())
            .where(DATA_MOVES.LABEL.eq(STAMP_MOVE)).execute())
            .as("the stamp move is registered by the walk").isEqualTo(1);
    }

    private static HikariDataSource adminPool(PostgreSQLContainer<?> pg) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN_ROLE);
        cfg.setPassword(ADMIN_PASS);
        cfg.setMaximumPoolSize(2);
        cfg.setPoolName("nexus-admin-legacydrop");
        return new HikariDataSource(cfg);
    }

    private static void migrateUpTo(HikariDataSource ds, String changesetId) throws Exception {
        try (Connection conn = ds.getConnection()) {
            Database database = DatabaseFactory.getInstance().findCorrectDatabaseImplementation(new JdbcConnection(conn));
            try (Liquibase liquibase = new Liquibase(MASTER_CHANGELOG, new ClassLoaderResourceAccessor(), database)) {
                List<liquibase.changelog.ChangeSet> unrun = liquibase.listUnrunChangeSets(new Contexts(), new LabelExpression());
                int idx = -1;
                for (int i = 0; i < unrun.size(); i++) {
                    if (changesetId.equals(unrun.get(i).getId())) {
                        idx = i;
                        break;
                    }
                }
                assertThat(idx).as("%s must be pending in the HEAD changelog", changesetId).isGreaterThanOrEqualTo(0);
                liquibase.update(idx, new Contexts(), new LabelExpression());
            }
        }
    }

    private static boolean changesetRecorded(Connection conn, String changesetId) {
        return DSL.using(conn, SQLDialect.POSTGRES).fetchExists(
            DSL.selectOne().from(DSL.table(DSL.name("public", "databasechangelog")))
                .where(DSL.field(DSL.name("id"), String.class).eq(changesetId)));
    }
}
