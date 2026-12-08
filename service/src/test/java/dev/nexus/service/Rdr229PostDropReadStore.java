// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.function.Function;

/**
 * RDR-229 P4.1 stage B (nexus-p2m1x.34): a booted, stamped pre-drop store that a read-site test seeds through the real writers and then
 * moves, in place, to the schema the engine meets after P4.1's drops ({@link Rdr229PostDropSchemaFixture}). The seed runs on the pre-drop
 * schema (name and id columns both there, so the dual write fills both); the reads under test run on the shaped schema, where a statement
 * that still names a dropped column fails 42703.
 *
 * <p>Two shapes. {@link #toPost2()}: the chunk family's name columns are gone. {@link #toPost5KeepingRegistryText()}: the shape after
 * P4.1 steps 4 and 5 EXCEPT the registry's {@code superseded_by}, which is put back as the plain text column it was. The registry's reads
 * of {@code superseded_by} ({@code CollectionIds.live}, {@code RegistryRowLocks}, {@code CollectionRegistry}) belong to the registry
 * package of stage B, not to the aspects package; every id-arm read of this package resolves a label through them, so on the true POST5
 * these tests would fail on the registry read and say nothing about this package. When that package has landed, delete the put-back
 * (this method's last statement) and the tests run on the true POST5.
 */
public final class Rdr229PostDropReadStore implements AutoCloseable {

    private final PostgreSQLContainer<?> pg;
    private HikariDataSource pool;

    private Rdr229PostDropReadStore(PostgreSQLContainer<?> pg) {
        this.pg = pg;
    }

    /** A pre-drop store: the real walk, the stamp, every id twin VALID. */
    public static Rdr229PostDropReadStore boot() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        } catch (Exception | Error e) {
            pg.stop();
            throw e;
        }
        return new Rdr229PostDropReadStore(pg);
    }

    public PostgreSQLContainer<?> container() {
        return pg;
    }

    /** Runs {@code work} as the superuser, autocommit, on a connection of its own (row-level security does not filter it). */
    public <T> T su(Function<DSLContext, T> work) throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    /** The service role's pool, opened on first use after the last shaping (a pool opened before it holds plans of the old tables). */
    public synchronized HikariDataSource servicePool() {
        if (pool == null) {
            var cfg = new HikariConfig();
            cfg.setJdbcUrl(pg.getJdbcUrl());
            cfg.setUsername(PgContainerHelper.SVC_USERNAME);
            cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
            cfg.setMaximumPoolSize(4);
            cfg.setAutoCommit(true);
            pool = new HikariDataSource(cfg);
        }
        return pool;
    }

    public synchronized void closePool() {
        if (pool != null) {
            pool.close();
            pool = null;
        }
    }

    /** The schema after P4.1 step 2: the four chunk-family name columns are gone. */
    public void toPost2() throws Exception {
        closePool();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        }
    }

    /** The schema after P4.1 steps 4 and 5, with the registry's {@code superseded_by} put back (class doc). */
    public void toPost5KeepingRegistryText() throws Exception {
        closePool();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su);
            DSL.using(su, SQLDialect.POSTGRES).alterTable(DSL.table(DSL.name("nexus", "catalog_collections")))
                .addColumn(DSL.name("superseded_by"), SQLDataType.CLOB.nullable(false).defaultValue("")).execute();
        }
    }

    @Override
    public void close() {
        closePool();
        pg.stop();
    }
}
