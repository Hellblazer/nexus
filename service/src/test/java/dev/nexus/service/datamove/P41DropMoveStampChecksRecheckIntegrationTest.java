// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, critique S2): recheck (b) of the drop move's REAL {@code on_complete} requires every validated CHECK the
 * stamp left on the four dropped chunk-family tables, the ones {@link P41DropMoveIntegrationTest} does not plant: the four NAME_ID stamp CHECKs
 * ({@code p31-checks.tsv}) and topic_assignments' id NOT NULL CHECK ({@code p41-idnn-checks.tsv}). The drop takes a table's NAME_ID CHECK with its name
 * column, so the invariant it proves ("the name and the id agree, row by row") is gone after the move; it is proven before the locks are taken, not
 * assumed from the stamp moves' completion. Each CHECK is planted two ways, missing and NOT VALID; each refusal is 55P03, names the CHECK and changes
 * nothing, and the CHECK is put back validated so the next case starts from the all-clear store. One store, shared (a refusal rolls back whole).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveStampChecksRecheckIntegrationTest {

    static final String READD = "db/changelog-test/db.changelog-test-rdr229-p41-readd-stamp-checks-not-valid.xml";
    static final String READD_BOOK = "databasechangelog_test_p41_stamp";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private String lastMessage;

    static Stream<Arguments> plants() {
        return Stream.of(
                new String[] {"chunks", "chunks_collection_id_check"},
                new String[] {"catalog_document_chunks", "catalog_document_chunks_collection_id_check"},
                new String[] {"chunk_orphaned_at", "chunk_orphaned_at_collection_id_check"},
                new String[] {"topic_assignments", "topic_assignments_source_collection_id_check"},
                new String[] {"topic_assignments", "topic_assignments_source_collection_id_not_null"})
            .flatMap(c -> Stream.of(Arguments.of(c[0], c[1], "missing"), Arguments.of(c[0], c[1], "not validated")));
    }

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    @ParameterizedTest(name = "{1} {2}")
    @MethodSource("plants")
    void aMissingOrNotValidatedStampCheckRefusesTheDropWith55P03NamingItAndChangesNothing(String table, String check, String fault) throws Exception {
        Table<?> t = DSL.table(DSL.name("nexus", table));
        assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("non-vacuity: %s is there and validated before the plant", check).isTrue();
        if (fault.equals("missing")) {
            ctx.alterTable(t).dropConstraint(DSL.name(check)).execute();
            assertThat(PgCatalogProbes.constraintExists(ctx, check)).as("non-vacuity: the plant dropped it").isFalse();
        } else {
            setValidated(table, check, false);
            assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("non-vacuity: the plant left it NOT VALID").isFalse();
        }
        Throwable failure = null;
        try {
            Map<String, String> before = digest();
            String state = refusal();
            assertThat(state).as("the sqlstate of the refusal (%s)", lastMessage).isEqualTo("55P03");
            assertThat(lastMessage).as("the refusal names the CHECK").contains(check);
            assertThat(digest()).as("a refused drop changes nothing").isEqualTo(before);
        } catch (Throwable x) {
            failure = x;
        }
        if (!PgCatalogProbes.constraintExists(ctx, check)) {
            PgContainerHelper.runSuperuserTestChangelog(su, READD, READD_BOOK, Map.of());
        }
        PgContainerHelper.validateConstraintStandalone(su, t, check);
        if (failure != null) {
            throw new AssertionError(failure);
        }
        assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("the CHECK is back, validated, as it was").isTrue();
    }

    /** {@code UPDATE pg_catalog.pg_constraint SET convalidated}: what a CHECK added NOT VALID and never validated looks like. Superuser only; touches exactly one row. */
    private void setValidated(String table, String constraint, boolean validated) {
        Table<?> pgClass = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        Table<?> pgNamespace = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        Field<Object> classOid = DSL.field(DSL.name("c", "oid"));
        int updated = ctx.update(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .set(DSL.field(DSL.name("convalidated"), Boolean.class), validated)
            .where(DSL.field(DSL.name("conname"), String.class).eq(constraint))
            .and(DSL.field(DSL.name("conrelid")).eq(
                DSL.select(classOid).from(pgClass).join(pgNamespace)
                    .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                    .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
                    .and(DSL.field(DSL.name("c", "relname"), String.class).eq(table))))
            .execute();
        assertThat(updated).as("exactly one constraint row marked").isEqualTo(1);
    }

    /** Runs the real on_complete in a transaction that always ends in a rollback on failure; returns the failing statement's SQLSTATE. */
    private String refusal() throws Exception {
        su.setAutoCommit(false);
        try {
            MoveSql.runOnComplete(su, P41DropMove.onComplete());
            su.commit();
            throw new AssertionError("the on_complete was expected to be refused, and it ran to commit");
        } catch (SQLException e) {
            su.rollback();
            lastMessage = e.getMessage();
            return e.getSQLState();
        } finally {
            su.setAutoCommit(true);
        }
    }

    /** The schema, as far as the drop can change it: columns, indexes, constraints, function and view definitions. */
    private Map<String, String> digest() {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.columnsIn(ctx, List.of("nexus")).forEach(c -> out.put("col " + c.table() + "." + c.column(), c.dataType() + c.isNullable()));
        PgCatalogProbes.indexesIn(ctx, List.of("nexus")).forEach(i -> out.put("idx " + i.indexname(), i.indexdef()));
        PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).forEach(c -> out.put("con " + c.table() + "." + c.conname(), c.definition()));
        PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").forEach((k, v) -> out.put("fn " + k, v.definition()));
        for (String v : List.of("live_chunks", "collection_vector_stats")) {
            out.put("view " + v, PgCatalogProbes.viewDefinition(ctx, "nexus", v));
        }
        return out;
    }
}
