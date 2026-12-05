// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.DefaultDataType;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.sql.DriverManager;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.0 option C (nexus-p2m1x.34), review r1 item 4: {@code nexus.data_move_reads_every_row(table)} against what a role really reads. The step
 * calls a table empty only on a read of every tenant's rows, and a role that row-level security narrows reads none of a full table, so the guard's one
 * job is to say true only when the session's own {@code count(*)} is the table's. This is the differential: twelve table shapes, each read by the role
 * the shape is about, and for every one the guard's answer is compared with the rows the role actually counts. The invariant is "guard true implies the
 * count is the seeded count"; the table also pins each shape's answer, so a branch of the guard that stops being exercised shows.
 *
 * <p>The shapes are the ones row-level security can build: no RLS, an owner who is exempt or FORCEd, with no policy or one that admits, a RESTRICTIVE
 * policy that hides rows, a policy for a role the session is not, a member that does not inherit its owner's policy and one that does, BYPASSRLS, a
 * superuser, a policy for PUBLIC, a restrictive policy whose qual is true, and a permissive policy for UPDATE only (it admits no read).
 */
class Rdr229CompleteOnEmptyGuardTest {

    private static final int ROWS = 6;
    private static final String SCHEMA = "coe_diff";
    private static final DefaultDataType<Object> REGCLASS = new DefaultDataType<>(SQLDialect.POSTGRES, Object.class, "regclass");

    private record Pol(String name, PgContainerHelper.PolicyKind kind, String command, String role, boolean qual) {}

    private record Shape(String table, PgContainerHelper.RowSecurityMode[] rls, List<Pol> policies, String role, String password, boolean expected, boolean narrows) {}

    private static boolean guard(DSLContext ctx, String table) {
        return Boolean.TRUE.equals(ctx.select(DSL.function(DSL.name("nexus", "data_move_reads_every_row"), SQLDataType.BOOLEAN,
            DSL.val(SCHEMA + "." + table).cast(REGCLASS))).fetchOne(0, Boolean.class));
    }

    @Test
    void theGuardIsTrueOnlyWhereTheRoleCountsEveryRow_overTwelveTableShapes() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            String pw = "coe_guard_pw";
            try (Connection su = engine.pg.createConnection("")) {
                PgContainerHelper.createLoginRole(su, "coe_own", pw, false);
                PgContainerHelper.createLoginRole(su, "coe_reader", pw, false);
                PgContainerHelper.createLoginRole(su, "coe_other", pw, false);
                PgContainerHelper.createLoginRole(su, "coe_bypass", pw, true);
                PgContainerHelper.createSuperuserLoginRole(su, "coe_su", pw);
                PgContainerHelper.grantRoleMembership(su, "coe_own", "coe_noinherit", false, false);
                PgContainerHelper.grantRoleMembership(su, "coe_own", "coe_inherit", true, false);
                DSL.using(su, SQLDialect.POSTGRES).createSchema(SCHEMA).execute();
                PgContainerHelper.grantSchemaCreate(su, SCHEMA, "coe_own");
                for (String role : List.of("coe_own", "coe_reader", "coe_other", "coe_bypass", "coe_su", "coe_noinherit", "coe_inherit")) {
                    PgContainerHelper.grantSchemaUsage(su, "nexus", role);
                    PgContainerHelper.grantSchemaUsage(su, SCHEMA, role);
                }
            }
            String mpw = PgContainerHelper.MEMBER_PASSWORD;
            var none = new PgContainerHelper.RowSecurityMode[0];
            var enable = new PgContainerHelper.RowSecurityMode[] {PgContainerHelper.RowSecurityMode.ENABLE};
            var force = new PgContainerHelper.RowSecurityMode[] {PgContainerHelper.RowSecurityMode.ENABLE, PgContainerHelper.RowSecurityMode.FORCE};
            var perm = PgContainerHelper.PolicyKind.PERMISSIVE;
            var restr = PgContainerHelper.PolicyKind.RESTRICTIVE;
            List<Shape> shapes = List.of(
                new Shape("coe_d_norls", none, List.of(), "coe_reader", pw, true, false),
                new Shape("coe_d_owner_exempt", enable, List.of(), "coe_own", pw, true, false),
                new Shape("coe_d_force_owner_nopolicy", force, List.of(), "coe_own", pw, false, true),
                new Shape("coe_d_force_owner_policy", force, List.of(new Pol("p_own", perm, "ALL", "coe_own", true)), "coe_own", pw, true, false),
                new Shape("coe_d_restrictive_false", force, List.of(new Pol("p_own", perm, "ALL", "coe_own", true), new Pol("p_no", restr, "ALL", "PUBLIC", false)),
                    "coe_own", pw, false, true),
                new Shape("coe_d_role_scoped", force, List.of(new Pol("p_other", perm, "ALL", "coe_other", true)), "coe_reader", pw, false, true),
                new Shape("coe_d_noinherit_member", force, List.of(new Pol("p_own", perm, "ALL", "coe_own", true)), "coe_noinherit", mpw, false, true),
                new Shape("coe_d_inherit_member", force, List.of(new Pol("p_own", perm, "ALL", "coe_own", true)), "coe_inherit", mpw, true, false),
                new Shape("coe_d_bypassrls", force, List.of(), "coe_bypass", pw, true, false),
                new Shape("coe_d_superuser", force, List.of(), "coe_su", pw, true, false),
                new Shape("coe_d_public_policy", force, List.of(new Pol("p_pub", perm, "SELECT", "PUBLIC", true)), "coe_reader", pw, true, false),
                new Shape("coe_d_restrictive_true", force, List.of(new Pol("p_pub", perm, "ALL", "PUBLIC", true), new Pol("p_rt", restr, "ALL", "PUBLIC", true)),
                    "coe_reader", pw, true, false),
                new Shape("coe_d_update_only", force, List.of(new Pol("p_upd", perm, "UPDATE", "PUBLIC", true)), "coe_reader", pw, false, true));

            // the tables: created and filled by their owner before row security is switched on, then read by the shape's role
            try (Connection own = DriverManager.getConnection(engine.pg.getJdbcUrl(), "coe_own", pw)) {
                own.setAutoCommit(true);
                DSLContext ctx = DSL.using(own, SQLDialect.POSTGRES);
                for (Shape s : shapes) {
                    Table<?> t = DSL.table(DSL.name(SCHEMA, s.table()));
                    ctx.createTable(DSL.name(SCHEMA, s.table())).column("id", SQLDataType.INTEGER).column("tenant_id", SQLDataType.VARCHAR).execute();
                    for (int i = 1; i <= ROWS; i++) {
                        ctx.insertInto(t, DSL.field(DSL.name("id"), Integer.class), DSL.field(DSL.name("tenant_id"), String.class)).values(i, "t" + (i % 3)).execute();
                    }
                }
            }
            try (Connection su = engine.pg.createConnection("")) {
                su.setAutoCommit(true);
                DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                for (Shape s : shapes) {
                    Table<?> t = DSL.table(DSL.name(SCHEMA, s.table()));
                    for (String role : List.of("coe_reader", "coe_other", "coe_bypass", "coe_noinherit", "coe_inherit")) {
                        ctx.grant(DSL.privilege("SELECT")).on(t).to(DSL.role(role)).execute();
                    }
                    for (var mode : s.rls()) {
                        PgContainerHelper.setRowSecurity(su, t, mode);
                    }
                    for (Pol p : s.policies()) {
                        PgContainerHelper.createPolicy(su, t, p.name(), p.kind(), p.command(), p.role(), p.qual());
                    }
                }
            }

            List<String> answers = new ArrayList<>();
            int trueShapes = 0;
            int narrowedShapes = 0;
            for (Shape s : shapes) {
                try (Connection c = DriverManager.getConnection(engine.pg.getJdbcUrl(), s.role(), s.password())) {
                    c.setAutoCommit(true);
                    DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
                    boolean g = guard(ctx, s.table());
                    int counted = ctx.fetchCount(DSL.table(DSL.name(SCHEMA, s.table())));
                    answers.add(s.table() + " as " + s.role() + ": guard=" + g + " count=" + counted);
                    if (g) {
                        assertThat(counted).as(s.table() + " as " + s.role() + ": the guard says this role reads every row, so its count is the table's").isEqualTo(ROWS);
                        trueShapes++;
                    }
                    assertThat(g).as(s.table() + " as " + s.role() + " [" + String.join("; ", answers) + "]").isEqualTo(s.expected());
                    if (s.narrows()) {
                        assertThat(counted).as(s.table() + " as " + s.role() + ": non-vacuity, row security really narrows this read").isLessThan(ROWS);
                        narrowedShapes++;
                    }
                }
            }
            assertThat(trueShapes).as("non-vacuity: the guard said true on several shapes").isGreaterThanOrEqualTo(6);
            assertThat(narrowedShapes).as("non-vacuity: and false on the ones row security narrows").isEqualTo(5);
        }
    }
}
