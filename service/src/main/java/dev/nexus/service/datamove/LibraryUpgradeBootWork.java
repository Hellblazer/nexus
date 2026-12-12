// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.List;
import java.util.Properties;

/**
 * nexus-azcro: what a retire-by-rename leaves for an operator to see, as two standing {@code /v1/status} {@code boot_work}
 * entries that {@code nx doctor} reads. Neither is work: both are {@code safe_to_stop}, and the upgrade tooling's idle rule
 * ignores them ({@code engine_busy_reason}), as it does the RDR-229 restart notice, because restarting is what clears the first
 * and nothing in the engine clears the second.
 *
 * <ul>
 *   <li>{@value #DEFERRED_ID}: this boot found the old dml_utils baseline and a live move, so it did not install v1.26.0
 *       ({@link DmlUtilsInstaller.State#DEFERRED}). Names the moves that hold the upgrade (move labels only, never a
 *       tenant); the engine log has the run labels.</li>
 *   <li>{@value #RETIRED_ID}: schemas an earlier boot renamed aside ({@code <name>_retired_<old pin>}) are still in the
 *       database. The engine never drops them; the entry names them so the doctor can show the DROP.</li>
 * </ul>
 */
public final class LibraryUpgradeBootWork {

    private static final Logger log = LoggerFactory.getLogger(LibraryUpgradeBootWork.class);

    private LibraryUpgradeBootWork() { /* static */ }

    /** The {@code boot_work} id of a deferred library upgrade. */
    public static final String DEFERRED_ID = "data-move-library-upgrade";
    /** The {@code boot_work} id of retired library schemas left in the database. */
    public static final String RETIRED_ID = "data-move-library-retired";

    static final String ON_STOP = "nothing is lost; a restart after the moves end installs the upgrade";
    static final String ON_STOP_RETIRED = "nothing runs here; the schemas stay until an operator drops them";

    private static final int CONNECT_SECONDS = 5;

    /**
     * Registers what this boot left, from the installer's last status and a read of the database. Never throws: a read that
     * cannot run is logged and the retired entry is left out.
     */
    public static void report(BootWorkRegistry registry, DmlUtilsInstaller.Status status, AdminConnection admin) {
        if (status.state() == DmlUtilsInstaller.State.DEFERRED) {
            registry.register(DEFERRED_ID, deferredWhat(status.holds()), null, null, null, true, ON_STOP);
        }
        List<String> retired = retiredSchemas(admin);
        if (!retired.isEmpty()) {
            registry.register(RETIRED_ID, retiredWhat(retired), null, null, null, true, ON_STOP_RETIRED);
        }
    }

    static String deferredWhat(List<String> holds) {
        return "deferred: the data-move library upgrade waits for "
            + (holds.isEmpty() ? "a live data move (the engine log has event=data_move_library_upgrade_deferred)"
                : "move " + String.join(", ", holds))
            + "; restart the engine after it ends";
    }

    static String retiredWhat(List<String> schemas) {
        return "retired library schemas remain: " + String.join(", ", schemas) + " (the engine never drops them)";
    }

    /** The retired library schemas in the database ({@code dml_utils_retired_9196f4b} and its siblings), sorted; empty when none or unreadable. */
    static List<String> retiredSchemas(AdminConnection admin) {
        Properties props = new Properties();
        props.setProperty("user", admin.user());
        props.setProperty("password", admin.password());
        props.setProperty("loginTimeout", Integer.toString(CONNECT_SECONDS));
        props.setProperty("connectTimeout", Integer.toString(CONNECT_SECONDS));
        props.setProperty("socketTimeout", Integer.toString(CONNECT_SECONDS));
        props.setProperty("ApplicationName", "nexus-status-library-retired");
        try (Connection conn = DriverManager.getConnection(admin.url(), props)) {
            conn.setReadOnly(true);
            return retiredSchemas(DSL.using(conn, SQLDialect.POSTGRES));
        } catch (SQLException | RuntimeException e) {
            log.warn("event=data_move_library_retired_unreadable error={}", e.getMessage());
            return List.of();
        }
    }

    /** As above, on an open connection. */
    public static List<String> retiredSchemas(DSLContext ctx) {
        var name = DSL.field(DSL.name("nspname"), String.class);
        return ctx.select(name).from(DSL.table(DSL.name("pg_catalog", "pg_namespace")))
            .where(name.likeRegex("^(dml|ddl)_utils(_lib|_data)?_retired_[0-9a-f]{7}$")).orderBy(name).fetch(0, String.class);
    }
}
