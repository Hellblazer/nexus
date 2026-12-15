// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.PgContainerHelper;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.sql.Connection;
import java.util.Map;
import java.util.Set;

/**
 * The statements the swap-autovacuum tests need that jOOQ cannot write: {@code ALTER SYSTEM} (through {@code db.changelog-test-alter-system.xml}) and the
 * reload that applies it. Only the names on {@link #SETTINGS} and a plain number are accepted.
 */
final class AutovacuumTestSupport {

    /** The server settings the tests change. */
    static final Set<String> SETTINGS = Set.of("autovacuum_naptime");

    private AutovacuumTestSupport() { /* static */ }

    private static void run(Connection su, String verb, String statement) throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-alter-system.xml",
            "databasechangelog_test_alter_system", Map.of("verb", verb, "statement", statement));
        DSL.using(su, SQLDialect.POSTGRES).select(DSL.function("pg_reload_conf", Boolean.class)).fetch();
    }

    static void alterSystemSet(Connection su, String setting, int value) throws Exception {
        require(setting);
        run(su, "set", "SET " + setting + " = " + value);
    }

    static void alterSystemReset(Connection su, String setting) throws Exception {
        require(setting);
        run(su, "reset", "RESET " + setting);
    }

    private static void require(String setting) {
        if (!SETTINGS.contains(setting)) {
            throw new IllegalArgumentException("not a setting the autovacuum tests change: " + setting);
        }
    }
}
