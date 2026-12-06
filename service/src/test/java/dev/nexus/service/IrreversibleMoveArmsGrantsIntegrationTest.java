// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.MoveArming;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.sql.DriverManager;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, review 7f85e7be7f finding 2): {@code nexus.irreversible_move_arms} is the operator's word that a restore
 * point exists. The application role must not be able to write the arm row (INSERT) or retract it (DELETE), and holds no privilege on the table at all:
 * the table is admin-connection only, like {@code nexus.data_moves}. The pass that reads it does so on the admin connection ({@link MoveArming#armed}).
 * Each test migrates a fresh database as a non-superuser owner, as production's admin role does.
 */
class IrreversibleMoveArmsGrantsIntegrationTest {

    private static final String ADMIN_ROLE = "nexus_admin_arms_grants";
    private static final String ADMIN_PASS = "nexus_admin_arms_grants_pw";
    private static final String SVC = "nexus_svc";
    private static final String ARMS = "nexus.irreversible_move_arms";

    private static void migrate(String url) {
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(url);
        cfg.setUsername(ADMIN_ROLE);
        cfg.setPassword(ADMIN_PASS);
        cfg.setMaximumPoolSize(2);
        try (var ds = new com.zaxxer.hikari.HikariDataSource(cfg)) {
            SchemaMigrator.migrate(ds);
        }
    }

    /** The SQLSTATE of the statement run as nexus_svc (SET ROLE on a superuser session), or null when it succeeded. */
    private static String asSvc(Connection su, java.util.function.Consumer<DSLContext> statement) {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        ctx.set(DSL.name("role"), DSL.inline(SVC)).execute();
        try {
            statement.accept(ctx);
            return null;
        } catch (DataAccessException e) {
            return e.sqlState();
        } finally {
            ctx.set(DSL.name("role"), DSL.inline("none")).execute();
        }
    }

    @Test
    void theApplicationRoleCannotWriteOrRetractAnArmRow_andTheAdminConnectionReadsIt() throws Exception {
        try (var pg = PgContainerHelper.startEmptyDatabase(); Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            migrate(pg.getJdbcUrl());
            var arms = DSL.table(DSL.name("nexus", MoveArming.TABLE));
            try (Connection admin = DriverManager.getConnection(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS)) {
                DSLContext actx = DSL.using(admin, SQLDialect.POSTGRES);
                assertThat(MoveArming.armed(actx, "rdr229-p41-drop")).as("non-vacuity: nothing is armed yet").isFalse();
                actx.insertInto(arms).columns(DSL.field(DSL.name("move_label")), DSL.field(DSL.name("armed_by")), DSL.field(DSL.name("restore_point")))
                    .values("rdr229-p41-drop", "operator", "pgbackrest-target-1").execute();
                assertThat(MoveArming.armed(actx, "rdr229-p41-drop")).as("the admin connection writes and reads the arm row").isTrue();
            }
            assertThat(asSvc(su, c -> c.insertInto(arms).columns(DSL.field(DSL.name("move_label")), DSL.field(DSL.name("armed_by")),
                DSL.field(DSL.name("restore_point"))).values("forged", "svc", "none").execute()))
                .as("nexus_svc cannot INSERT an arm row").isEqualTo("42501");
            assertThat(asSvc(su, c -> c.deleteFrom(arms).execute())).as("nexus_svc cannot DELETE (retract) an arm row").isEqualTo("42501");
            assertThat(asSvc(su, c -> c.selectFrom(arms).fetch())).as("nexus_svc cannot even read it").isEqualTo("42501");
            try (Connection admin = DriverManager.getConnection(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS)) {
                assertThat(MoveArming.armed(DSL.using(admin, SQLDialect.POSTGRES), "rdr229-p41-drop")).as("the refused statements changed nothing").isTrue();
            }
            assertThat(asSvc(su, c -> c.selectFrom(DSL.table(DSL.name("nexus", "data_moves"))).limit(1).fetch()))
                .as("non-vacuity: the sibling exclusion (data_moves) holds the same way").isEqualTo("42501");
            assertThat(asSvc(su, c -> c.selectFrom(DSL.table(DSL.name("nexus", "catalog_collections"))).limit(1).fetch()))
                .as("non-vacuity: nexus_svc still reads an ordinary table (the loop ran)").isNull();
        }
    }

    @Test
    void aGrantAnOlderEngineMadeIsTakenBackAtTheNextBoot() throws Exception {
        try (var pg = PgContainerHelper.startEmptyDatabase(); Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            migrate(pg.getJdbcUrl());
            try (Connection admin = DriverManager.getConnection(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS)) {
                // an engine whose grants loop has no exclusion (a rollback) re-grants DML on every table the admin owns
                DSL.using(admin, SQLDialect.POSTGRES).grant(DSL.privilege("SELECT"), DSL.privilege("INSERT"), DSL.privilege("UPDATE"), DSL.privilege("DELETE"))
                    .on(DSL.table(DSL.name("nexus", MoveArming.TABLE))).to(DSL.role(DSL.name(SVC))).execute();
            }
            var arms = DSL.table(DSL.name("nexus", MoveArming.TABLE));
            assertThat(asSvc(su, c -> c.selectFrom(arms).fetch())).as("non-vacuity: the stale grant is in place").isNull();
            migrate(pg.getJdbcUrl());
            assertThat(asSvc(su, c -> c.selectFrom(arms).fetch())).as("the next boot's grants changeset takes it back").isEqualTo("42501");
        }
    }
}
