// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): recheck (b) of the drop move's on_complete requires the id twins of the name indexes that go with
 * their columns, which {@link IdUniqueIndexPass} builds by CREATE INDEX CONCURRENTLY after boot (a Liquibase changeset does not, so a fresh install has
 * them only once the pass has run): catalog_documents' three and catalog_document_chunks' one. (topic_assignments' fifth is in
 * {@link P41DropMoveIntegrationTest}; {@link P41DropMoveRecheckPinsSpecsTest} holds all five to the pass's specs.) Each refusal is 55P03, names the
 * index, and changes nothing.
 *
 * <p>A copy of the booted store for each test: a recheck that does NOT refuse commits the drop, which would leave every later test of a shared store on the
 * dropped schema.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveIdIndexRecheckIntegrationTest {

    private StoreClones stores;
    private Connection su;
    private DSLContext ctx;
    private String lastMessage;

    static Stream<Arguments> faults() {
        return Stream.of("idx_catalog_documents_collection_id_live", "idx_catalog_documents_collection_id_sensitive_live",
                "idx_catalog_documents_collection_id", "idx_catalog_chunks_collection_id")
            .flatMap(index -> Stream.of(Arguments.of(index, "missing"), Arguments.of(index, "invalid")));
    }

    @BeforeAll
    void boot() throws Exception {
        stores = StoreClones.boot(Rdr229PostDropSchemaFixture::bootPreDropStore);
    }

    @BeforeEach
    void copy() throws Exception {
        su = stores.copy();
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterEach
    void dropCopy() throws Exception {
        stores.dropCopies();
    }

    @AfterAll
    void stop() throws Exception {
        if (stores != null) {
            stores.close();
        }
    }

    @ParameterizedTest(name = "{0} {1}")
    @MethodSource("faults")
    void aMissingOrInvalidIdIndexRefusesTheDropWith55P03AndChangesNothing(String index, String fault) throws Exception {
        assertThat(IdUniqueIndexPass.SPECS.stream().map(IdUniqueIndexPass.Spec::index)).as("non-vacuity: the pass builds it").contains(index);
        assertThat(PgCatalogProbes.indexIsValid(ctx, index)).as("non-vacuity: the pass has built %s, valid, before the plant", index).isTrue();
        if (fault.equals("missing")) {
            PgContainerHelper.dropIndex(su, "nexus", index);
            assertThat(PgCatalogProbes.indexExists(ctx, "nexus", index)).as("non-vacuity: the plant dropped it").isFalse();
        } else {
            PgContainerHelper.markIndexInvalid(su, "nexus", index);
            assertThat(PgCatalogProbes.indexIsValid(ctx, index)).as("non-vacuity: the plant left it INVALID").isFalse();
        }
        Map<String, String> before = digest();
        String state = refusal();
        assertThat(state).as("the sqlstate of the refusal (%s)", lastMessage).isEqualTo("55P03");
        assertThat(lastMessage).as("the refusal names the index").contains(index);
        assertThat(digest()).as("a refused drop changes nothing").isEqualTo(before);
    }

    /** Runs the real on_complete in a transaction that always ends in a rollback on failure; returns the failing statement's SQLSTATE. */
    private String refusal() throws Exception {
        su.setAutoCommit(false);
        try {
            P41RealDrop.apply(su);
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
