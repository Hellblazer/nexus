// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.function.Consumer;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): a store at one of P4.1's post-drop schemas, with no engine, for a test that calls a
 * repository's public methods directly. The pre-drop store ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}) is seeded through
 * the superuser while the name columns still exist, then shaped by {@link Rdr229PostDropSchemaFixture#applyShapeOnly}; the seeded
 * rows keep their ids and lose their names, which is what an install holds after the drop. The repository then runs through a
 * {@link TenantScope} over the migrating role, the pool {@code NoteUriResidueRepairMovesIntegrationTest} uses.
 *
 * <p>A statement that still names a dropped column fails here with SQLSTATE 42703, which is what the test asserts away.
 */
final class PostDropStore implements AutoCloseable {

    private final PostgreSQLContainer<?> pg;
    private final HikariDataSource pool;
    private final TenantScope scope;
    private final Shape shape;

    private PostDropStore(PostgreSQLContainer<?> pg, HikariDataSource pool, Shape shape) {
        this.pg = pg;
        this.pool = pool;
        this.scope = new TenantScope(pool);
        this.shape = shape;
    }

    /**
     * Boots a pre-drop store, runs {@code seed} over a superuser context while every name column is still there, shapes the store
     * into {@code shape} and opens the pool.
     */
    static PostDropStore reach(Shape shape, Consumer<DSLContext> seed) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try {
            try (Connection su = pg.createConnection("")) {
                Rdr229PostDropSchemaFixture.bootPreDropStore(su);
                seed.accept(DSL.using(su, SQLDialect.POSTGRES));
                Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
            }
            var cfg = new HikariConfig();
            cfg.setJdbcUrl(pg.getJdbcUrl());
            cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
            cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
            cfg.setMaximumPoolSize(4);
            return new PostDropStore(pg, new HikariDataSource(cfg), shape);
        } catch (Exception | Error e) {
            pg.stop();
            throw e;
        }
    }

    /**
     * A store that is still pre-drop (every name column there, the W-B name-from-id triggers in place), seeded as {@link #reach} seeds,
     * for the test that a writer which stopped naming a column leaves that column filled.
     */
    static PostDropStore reachPreDrop(Consumer<DSLContext> seed) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try {
            try (Connection su = pg.createConnection("")) {
                Rdr229PostDropSchemaFixture.bootPreDropStore(su);
                seed.accept(DSL.using(su, SQLDialect.POSTGRES));
            }
            var cfg = new HikariConfig();
            cfg.setJdbcUrl(pg.getJdbcUrl());
            cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
            cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
            cfg.setMaximumPoolSize(4);
            return new PostDropStore(pg, new HikariDataSource(cfg), null);
        } catch (Exception | Error e) {
            pg.stop();
            throw e;
        }
    }

    /**
     * Step 4 for one table, on a store shaped POST2: its W-B name-from-id trigger and function go, then the name columns. The state
     * of {@code chash_remap} or {@code reembed_jobs} after P4.1 step 4, with the registry still carrying {@code superseded_by} (which
     * the repositories of this branch still read), so the write under test is the only statement that can fail with 42703.
     */
    void dropNames(String table, String... columns) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            dev.nexus.service.PgContainerHelper.dropTrigger(su, DSL.table(DSL.name("nexus", table)), "trg_" + table + "_name_from_id");
            dev.nexus.service.PgContainerHelper.dropFunction(su, "nexus", table + "_name_from_id");
            for (String c : columns) {
                ctx.alterTable(DSL.table(DSL.name("nexus", table))).dropColumn(DSL.field(DSL.name(c))).restrict().execute();
            }
        }
    }

    /**
     * A trigger of the shaped store dropped by hand: one whose function body (a routine, Phase C's) still names a column the shape dropped, so a
     * Java write the test is about cannot reach its own commit while it fires.
     */
    void dropTrigger(String table, String trigger) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            dev.nexus.service.PgContainerHelper.dropTrigger(su, DSL.table(DSL.name("nexus", table)), trigger);
        }
    }

    TenantScope scope() {
        return scope;
    }

    Shape shape() {
        return shape;
    }

    /** A superuser connection, in autocommit (the caller closes it): for a read of what the repository wrote. */
    Connection superuser() throws Exception {
        Connection c = pg.createConnection("");
        c.setAutoCommit(true);
        return c;
    }

    @Override
    public void close() {
        pool.close();
        pg.stop();
    }
}
