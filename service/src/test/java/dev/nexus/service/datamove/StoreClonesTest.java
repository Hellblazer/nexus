// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.PgContainerHelper;
import liquibase.exception.CommandExecutionException;
import liquibase.exception.DatabaseException;
import liquibase.exception.MigrationFailedException;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertThrows;

class StoreClonesTest {
    private static final Table<?> PROBE = DSL.table(DSL.name("store_clones_probe"));
    private static final Field<String> VALUE = DSL.field(DSL.name("probe_value"), String.class);

    @Test
    void copiesBusyTemplateAndDropsBothIndependentClones() throws Exception {
        var blocker = new AtomicReference<Connection>();
        var pauses = new AtomicInteger();
        try (var stores = StoreClones.boot(su -> {
            PgContainerHelper.createDataMoveExtensions(su);
            var template = DSL.using(su, SQLDialect.POSTGRES);
            template.createTable(PROBE).column(VALUE).execute();
            template.insertInto(PROBE, VALUE).values("seed").execute();
        }, () -> {
            pauses.incrementAndGet();
            blocker.get().close();
        })) {
            Connection first;
            try (var templateSession = stores.openTemplate()) {
                blocker.set(templateSession);
                first = stores.copy();
            }
            Connection second = stores.copy();
            assertThat(pauses.get()).isEqualTo(1);
            String firstName = first.getCatalog();
            String secondName = second.getCatalog();
            assertThat(firstName).isNotEqualTo(secondName);

            try (var su = stores.openTemplate()) {
                var firstCopy = DSL.using(first, SQLDialect.POSTGRES);
                var secondCopy = DSL.using(second, SQLDialect.POSTGRES);
                var template = DSL.using(su, SQLDialect.POSTGRES);
                assertThat(firstCopy.select(VALUE).from(PROBE).fetchSingle().value1()).isEqualTo("seed");
                assertThat(secondCopy.select(VALUE).from(PROBE).fetchSingle().value1()).isEqualTo("seed");

                firstCopy.update(PROBE).set(VALUE, "first copy").execute();
                secondCopy.update(PROBE).set(VALUE, "second copy").execute();
                assertThat(template.select(VALUE).from(PROBE).fetchSingle().value1()).isEqualTo("seed");
                template.update(PROBE).set(VALUE, "template").execute();
                assertThat(firstCopy.select(VALUE).from(PROBE).fetchSingle().value1()).isEqualTo("first copy");
                assertThat(secondCopy.select(VALUE).from(PROBE).fetchSingle().value1()).isEqualTo("second copy");

                stores.dropCopies();
                assertThat(first.isClosed()).isTrue();
                assertThat(second.isClosed()).isTrue();
                var name = DSL.field(DSL.name("datname"), String.class);
                assertThat(template.select(name).from(DSL.table(DSL.name("pg_catalog", "pg_database")))
                    .where(name.in(firstName, secondName)).fetch(name)).isEmpty();
                assertThat(template.select(VALUE).from(PROBE).fetchSingle().value1()).isEqualTo("template");
            }
        }
    }

    @Test
    void retriesLiquibaseCloneWhenPostgresReportsTheTemplateIsBusy() throws Exception {
        String template = "store_clones_retry_template";
        String destination = "store_clones_retry_copy";
        try (var pg = BootedSchema.startContainer()) {
            try (Connection ctl = pg.createConnection("")) {
                PgContainerHelper.createDatabase(ctl, template);
                String templateUrl = pg.getJdbcUrl().replace("/" + pg.getDatabaseName(), "/" + template);
                try (Connection blocker = DriverManager.getConnection(templateUrl, pg.getUsername(), pg.getPassword())) {
                    AtomicInteger attempts = new AtomicInteger();
                    StoreClones.retryClone(() -> {
                        attempts.incrementAndGet();
                        PgContainerHelper.cloneDatabase(ctl, template, destination);
                    }, blocker::close);
                    assertThat(attempts.get()).isEqualTo(2);
                }
                String copyUrl = pg.getJdbcUrl().replace("/" + pg.getDatabaseName(), "/" + destination);
                try (Connection copy = DriverManager.getConnection(copyUrl, pg.getUsername(), pg.getPassword())) {
                    assertThat(copy.getCatalog()).isEqualTo(destination);
                }
            }
        }
    }

    @Test
    void propagatesAnotherSqlStateEvenWithBusyText() {
        assertNoRetry(wrappedMigrationFailure(new SQLException("55006: template is being accessed", "42501")));
    }

    @Test
    void propagatesAnErrorWithBusyTextAndNoSqlCause() {
        assertNoRetry(wrappedMigrationFailure(new IllegalStateException("55006: template is being accessed")));
    }

    @Test
    void propagatesBusySqlStateOutsideTheChangeset() {
        assertNoRetry(new CommandExecutionException(new DatabaseException(new SQLException("busy", "55006"))));
    }

    @Test
    void boundsRetriesAndPropagatesTheLastFailureWithItsCause() {
        var lastCause = new SQLException("still busy", "55006");
        var failures = List.of(
            wrappedMigrationFailure(new SQLException("first attempt", "55006")),
            wrappedMigrationFailure(new SQLException("second attempt", "55006")),
            wrappedMigrationFailure(lastCause));
        AtomicInteger attempts = new AtomicInteger();
        AtomicInteger pauses = new AtomicInteger();
        var thrown = assertThrows(CommandExecutionException.class, () -> StoreClones.retryClone(
            () -> { throw failures.get(attempts.getAndIncrement()); },
            pauses::incrementAndGet));

        assertThat(thrown).isSameAs(failures.getLast()).hasRootCause(lastCause);
        assertThat(attempts.get()).isEqualTo(3);
        assertThat(pauses.get()).isEqualTo(2);
    }

    private static void assertNoRetry(CommandExecutionException exception) {
        AtomicInteger attempts = new AtomicInteger();
        AtomicInteger pauses = new AtomicInteger();
        var thrown = assertThrows(CommandExecutionException.class, () -> StoreClones.retryClone(() -> {
            attempts.incrementAndGet();
            throw exception;
        }, pauses::incrementAndGet));

        assertThat(thrown).isSameAs(exception);
        assertThat(attempts.get()).isEqualTo(1);
        assertThat(pauses.get()).isZero();
    }

    private static CommandExecutionException wrappedMigrationFailure(Throwable cause) {
        var migration = new MigrationFailedException();
        migration.initCause(new DatabaseException(cause));
        return new CommandExecutionException(migration);
    }
}
