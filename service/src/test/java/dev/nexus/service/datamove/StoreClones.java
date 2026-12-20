// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.CollectionRegistry;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;
import java.util.ArrayList;
import java.util.List;

/**
 * One booted store, built once per class on a data-move container and copied per test ({@code CREATE DATABASE ... TEMPLATE}, as
 * {@code P41DropPassIntegrationTest} does), where a test used to boot a container of its own. The copy carries the schema, the rows, the
 * extension and the tracking tables; the cluster is shared, so a test that changes a role or a role setting resets it before it ends.
 *
 * <p>A database's ACL and its {@code ALTER DATABASE ... SET} values are not copied: {@link #copy} runs the bootstrap again (it restores
 * {@code dml_utils_owner}'s CREATE on the database) and a test that wants {@code complete_move_on_empty} sets it on its copy.
 */
final class StoreClones implements AutoCloseable {

    /** Builds the template on the container's own database, through a superuser connection that is closed before the first copy. */
    @FunctionalInterface
    interface Prepare {
        void on(Connection su) throws Exception;
    }

    private static final String CONTROL_DB = "store_clones_ctl";
    private static final String SESSIONS_IN_USE = "55006";
    private static final int DROP_ATTEMPTS = 20;

    private final PostgreSQLContainer<?> pg;
    private final String template;
    private final List<Connection> sessions = new ArrayList<>();
    private final List<String> copies = new ArrayList<>();
    private int made;

    private StoreClones(PostgreSQLContainer<?> pg) {
        this.pg = pg;
        this.template = pg.getDatabaseName();
    }

    static StoreClones boot(Prepare prepare) throws Exception {
        var stores = new StoreClones(BootedSchema.startContainer());
        try {
            try (Connection su = stores.pg.createConnection("")) {
                prepare.on(su);
            }
            try (Connection su = stores.pg.createConnection("")) {
                PgContainerHelper.createDatabase(su, CONTROL_DB);
            }
        } catch (Exception | Error e) {
            stores.close();
            throw e;
        }
        return stores;
    }

    /** A superuser session, in autocommit, on a new copy of the template. {@link #dropCopies} ends it and drops the copy. */
    Connection copy() throws Exception {
        String db = "store_clone_" + (++made);
        try (Connection ctl = DriverManager.getConnection(urlFor(CONTROL_DB), pg.getUsername(), pg.getPassword())) {
            for (int attempt = 1; ; attempt++) {
                try {
                    PgContainerHelper.cloneDatabase(ctl, template, db);
                    break;
                } catch (DataAccessException e) {
                    if (!SESSIONS_IN_USE.equals(e.sqlState()) || attempt >= DROP_ATTEMPTS) {
                        throw e;
                    }
                    Thread.sleep(100);   // a session on the template that is still ending
                }
            }
        }
        copies.add(db);
        CollectionRegistry.evictAll();   // its caches carry no database identity
        Connection su = session(db);
        DmlUtilsTestFixtures.createAdmin(su);         // the database ACL is not copied: the admin's CREATE on it
        DmlUtilsTestFixtures.bootstrapDmlUtils(su);   // and the library owner's
        return su;
    }

    /** Another superuser session on the same database as {@code su}, which {@link #dropCopies} ends. */
    Connection sessionOf(Connection su) throws Exception {
        return open(su.getMetaData().getURL());
    }

    /** Ends every session {@link #copy} and {@link #sessionOf} opened and drops the copies. */
    void dropCopies() throws Exception {
        for (Connection c : sessions) {
            c.close();
        }
        sessions.clear();
        try (Connection ctl = DriverManager.getConnection(urlFor(CONTROL_DB), pg.getUsername(), pg.getPassword())) {
            for (String db : copies) {
                drop(ctl, db);
            }
        }
        copies.clear();
    }

    /** Ends the sessions and stops the container, which takes every copy with it. */
    @Override
    public void close() throws Exception {
        try {
            for (Connection c : sessions) {
                c.close();
            }
            sessions.clear();
        } finally {
            pg.stop();
        }
    }

    private Connection session(String db) throws Exception {
        return open(urlFor(db));
    }

    private Connection open(String url) throws Exception {
        Connection c = DriverManager.getConnection(url, pg.getUsername(), pg.getPassword());
        c.setAutoCommit(true);
        sessions.add(c);
        return c;
    }

    private String urlFor(String db) {
        return "jdbc:postgresql://" + pg.getHost() + ":" + pg.getMappedPort(PostgreSQLContainer.POSTGRESQL_PORT) + "/" + db;
    }

    /** A pg_background worker or a closing pool can outlive its test by a moment: end what is left on the copy and try again. */
    private static void drop(Connection ctl, String db) throws Exception {
        var datname = DSL.field(DSL.name("datname"), String.class);
        var pid = DSL.field(DSL.name("pid"), Integer.class);
        for (int attempt = 1; ; attempt++) {
            try {
                PgContainerHelper.dropDatabaseIfExists(ctl, db);
                return;
            } catch (DataAccessException e) {
                if (!SESSIONS_IN_USE.equals(e.sqlState()) || attempt >= DROP_ATTEMPTS) {
                    throw e;
                }
                DSL.using(ctl, SQLDialect.POSTGRES)
                    .select(DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, pid))
                    .from(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")))
                    .where(datname.eq(db)).and(pid.ne(DSL.function("pg_backend_pid", SQLDataType.INTEGER)))
                    .fetch();
                Thread.sleep(100);
            }
        }
    }
}
