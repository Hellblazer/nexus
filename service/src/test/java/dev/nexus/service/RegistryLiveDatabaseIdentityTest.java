// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.db.RegistryLive;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;

/**
 * RDR-229 P4.0 stage B merge (linda's item 6): {@link RegistryLive}'s answer about a database is that database's, not its URL's. A container that takes
 * the port of one that is gone, or a database dropped and created again under the same URL, must not inherit the old answer ("column gone", which is
 * monotone for a database, is true of the old one and false of the new). No test hook is called: the answer is re-read from the new database because its
 * identity (the database's OID and the server's start time) is not the old one's, and the connection's backend is one the answer has not met.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class RegistryLiveDatabaseIdentityTest {

    private PostgreSQLContainer<?> pg;
    private String adminUrl;

    @BeforeAll
    void start() throws Exception {
        pg = BootedSchema.startContainer();
        adminUrl = pg.getJdbcUrl();
    }

    @AfterAll
    void stop() {
        if (pg != null) {
            pg.stop();
        }
    }

    private String urlOf(String database) {
        return adminUrl.replaceFirst("/[^/?]+(\\?|$)", "/" + database + "$1");
    }

    private Connection open(String database) throws Exception {
        Connection c = DriverManager.getConnection(urlOf(database), pg.getUsername(), pg.getPassword());
        c.setAutoCommit(true);
        return c;
    }

    private void createDatabase(String database) throws Exception {
        try (Connection c = pg.createConnection("")) {
            DSL.using(c, SQLDialect.POSTGRES).createDatabase(DSL.name(database)).execute();
        }
    }

    private void dropDatabaseIfExists(String database) throws Exception {
        try (Connection c = pg.createConnection("")) {
            DSL.using(c, SQLDialect.POSTGRES).dropDatabaseIfExists(DSL.name(database)).execute();
        }
    }

    private static final org.jooq.Table<?> REGISTRY = DSL.table(DSL.name("nexus", "catalog_collections"));

    private void createRegistry(String database, boolean withSupersededByColumn) throws Exception {
        try (Connection c = open(database)) {
            DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
            ctx.createSchema(DSL.name("nexus")).execute();
            var table = ctx.createTable(DSL.name("nexus", "catalog_collections"))
                .column(DSL.name("tenant_id"), SQLDataType.CLOB)
                .column(DSL.name("name"), SQLDataType.CLOB)
                .column(DSL.name("superseded_by_id"), SQLDataType.BIGINT);
            (withSupersededByColumn
                ? table.column(DSL.name("superseded_by"), SQLDataType.CLOB.nullable(false).defaultValue(DSL.inline("")))
                : table).execute();
        }
    }

    @Test
    void aDatabaseReplacedAtTheSameUrlDoesNotInheritTheOldOnesColumnGone() throws Exception {
        dropDatabaseIfExists("ident_a");
        createDatabase("ident_a");
        createRegistry("ident_a", false);   // P4.1 has run on this one: no superseded_by column

        try (Connection c = open("ident_a")) {
            DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(RegistryLive.writeIdOnly(ctx)).as("the first database: the column is gone").isTrue();
            assertThat(RegistryLive.readIdOnly(ctx)).isTrue();
        }

        // the same URL, a new database with the column (an earlier schema): no hook, no wait
        dropDatabaseIfExists("ident_a");
        createDatabase("ident_a");
        createRegistry("ident_a", true);

        try (Connection c = open("ident_a")) {
            DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(RegistryLive.writeIdOnly(ctx)).as("the second database has the column: not id-only, whatever the first said").isFalse();
            assertThat(RegistryLive.readIdOnly(ctx)).isFalse();
        }
    }

    @Test
    void aWriterSeesTheDropAtOnce_notAfterTheSecondTheReadersAnswerLives() throws Exception {
        dropDatabaseIfExists("ident_b");
        createDatabase("ident_b");
        createRegistry("ident_b", true);

        try (Connection c = open("ident_b")) {
            DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
            assertThat(RegistryLive.writeIdOnly(ctx)).as("column present").isFalse();
            ctx.alterTable(REGISTRY).dropColumn(DSL.name("superseded_by")).execute();
            assertThat(RegistryLive.writeIdOnly(ctx)).as("the column dropped a moment ago: a write must not name it").isTrue();
        }
    }
}
