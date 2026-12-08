package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.Clock;
import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * A 42703 (undefined_column) inside an export page read is a closed session only when the table's shape changed under the session
 * (the drop move's on_complete, which {@code Rdr229P41ExportTest} runs for real). Any other 42703 is a bug in a statement and fails loudly:
 * it is not turned into "open a new session", which would hide it behind a retry that fails the same way.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TenantExportUndefinedColumnTest {

    private static final String A = "t-export-42703";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private TenantExportSessions sessions;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.ensureTenantPartitions(DSL.using(su, SQLDialect.POSTGRES), A);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        sessions = new TenantExportSessions(ds, TenantExportSessions.Config.defaults().withLockTimeoutMs(300)
            .withSweepInterval(Duration.ofHours(1)), Clock.systemUTC());
    }

    @AfterAll
    void stop() {
        if (sessions != null) sessions.close();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    @Test
    void aWrongColumnWithTheShapeUnchangedIsNotAClosedSession() {
        var session = sessions.open(A).session();
        var memory = TenantExport.exportable("memory").orElseThrow();
        // a statement of the read that names a column the table never had: the planted bug
        sessions.reads().beforeCopyForTests = ctx -> ctx.select(DSL.field(DSL.name("memory", "no_such_column"))).from(DSL.table(DSL.name("nexus", "memory"))).fetch();
        try {
            assertThatThrownBy(() -> sessions.reads().page(session.snapshotId(), A, memory, null, 1 << 20, 100))
                .as("the planted 42703 reaches the caller as what it is")
                .isInstanceOf(DataAccessException.class)
                .isNotInstanceOf(TenantExportReads.SnapshotGoneException.class)
                .satisfies(e -> {
                    SQLException sql = null;
                    for (Throwable c = e; c != null && sql == null; c = c.getCause()) {
                        if (c instanceof SQLException s) sql = s;
                    }
                    assertThat((Object) sql).isNotNull();
                    assertThat(sql.getSQLState()).isEqualTo("42703");
                });
        } finally {
            sessions.reads().beforeCopyForTests = null;
        }
        assertThat(sessions.reads().page(session.snapshotId(), A, memory, null, 1 << 20, 100).done())
            .as("non-vacuity: with the plant removed the same read works").isTrue();
    }
}
