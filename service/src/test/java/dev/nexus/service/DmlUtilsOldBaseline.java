// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import liquibase.Contexts;
import liquibase.LabelExpression;
import liquibase.Liquibase;
import liquibase.Scope;
import liquibase.database.Database;
import liquibase.database.DatabaseFactory;
import liquibase.database.jvm.JdbcConnection;
import liquibase.resource.ClassLoaderResourceAccessor;
import liquibase.resource.DirectoryResourceAccessor;
import liquibase.resource.ResourceAccessor;
import liquibase.ui.LoggerUIService;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.time.OffsetDateTime;

/**
 * nexus-azcro: an install of the dml_utils library at 9196f4b, the pin the engine carried before v1.26.0, on a database that
 * has the roles and the extension and no library. The 9196f4b tree is a test resource
 * ({@code vendor-baselines/dml_utils-9196f4b}, the files of {@code db/vendor/dml_utils} at that pin, git history of
 * nexus before nexus-azcro's re-pin); ddl_utils is the current one, which has not moved. Walked as the installer walked it:
 * as {@code dml_utils_owner}, tracking tables {@code liquibase.<library>_databasechangelog} and
 * {@code liquibase.<library>_databasechangeloglock}, filenames {@code db/vendor/<library>/...} (the resource root is the
 * baseline directory, so the paths Liquibase records are the ones production's classpath gave).
 */
public final class DmlUtilsOldBaseline {

    private DmlUtilsOldBaseline() { /* static */ }

    /** The old pin, whose first seven characters name the retired schemas. */
    public static final String OLD_PIN = "9196f4b1c28c326cf81626da182661cb9b364d55";
    public static final String RETIRED_SUFFIX = "_retired_" + OLD_PIN.substring(0, 7);

    private static final String ROOT = "/vendor-baselines/dml_utils-9196f4b";

    /** Applies ddl_utils (current) and dml_utils 9196f4b, as the installer does, over {@code jdbcUrl} as the migration role. */
    public static void install(String jdbcUrl, String admin, String password) throws Exception {
        Path baseline = Path.of(DmlUtilsOldBaseline.class.getResource(ROOT).toURI());
        try (Connection c = DriverManager.getConnection(jdbcUrl, admin, password)) {
            c.setAutoCommit(true);
            var ctx = DSL.using(c, SQLDialect.POSTGRES);
            ctx.select(DSL.function("set_config", String.class, DSL.val("role"), DSL.val("dml_utils_owner"), DSL.val(false)))
                .fetch();
            walk(c, "ddl_utils", new ClassLoaderResourceAccessor());
            walk(c, "dml_utils", new DirectoryResourceAccessor(baseline));
        }
    }

    private static void walk(Connection c, String library, ResourceAccessor resources) throws Exception {
        Database database = DatabaseFactory.getInstance().findCorrectDatabaseImplementation(new JdbcConnection(c));
        database.setLiquibaseSchemaName("liquibase");
        database.setDatabaseChangeLogTableName(library + "_databasechangelog");
        database.setDatabaseChangeLogLockTableName(library + "_databasechangeloglock");
        Liquibase liquibase = new Liquibase("db/vendor/" + library + "/db.changelog-master.xml", resources, database);
        Scope.child(Scope.Attr.ui, new LoggerUIService(),
            () -> liquibase.update(new Contexts(), new LabelExpression()));
    }

    /**
     * A run row of the old install, as a library call leaves one: incomplete, or completed, or archived. Typed
     * INSERT on the run table, for a test that needs a run in a state a real move would take a long time to reach.
     */
    public static void insertRun(DSLContext ctx, String label, boolean completed, boolean archived) {
        OffsetDateTime started = OffsetDateTime.now().minusMinutes(2);
        ctx.insertInto(DSL.table(DSL.name("dml_utils_data", "migration_run")))
            .columns(DSL.field(DSL.name("label"), String.class), DSL.field(DSL.name("sql_text"), String.class),
                DSL.field(DSL.name("chunk_size"), Integer.class), DSL.field(DSL.name("threads"), Integer.class),
                DSL.field(DSL.name("driving_table_schema_name"), String.class),
                DSL.field(DSL.name("driving_table_name"), String.class),
                DSL.field(DSL.name("started_at"), OffsetDateTime.class), DSL.field(DSL.name("completed_at"), OffsetDateTime.class),
                DSL.field(DSL.name("archived_at"), OffsetDateTime.class))
            .values(label, "UPDATE <driving_table> SET n = 1 WHERE <chunking_clause>", 100, 1, "dm_test", "plain_rows", started,
                completed ? OffsetDateTime.now() : null, archived ? OffsetDateTime.now() : null)
            .execute();
    }

    /** Completes the active run of {@code label}. */
    public static void completeRun(DSLContext ctx, String label) {
        ctx.update(DSL.table(DSL.name("dml_utils_data", "migration_run")))
            .set(DSL.field(DSL.name("completed_at"), OffsetDateTime.class), OffsetDateTime.now())
            .where(DSL.field(DSL.name("label"), String.class).eq(label)).execute();
    }
}
