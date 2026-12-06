// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C, K4): the shape the real {@code on_complete} leaves, against the shape
 * {@link Rdr229PostDropSchemaFixture#applyShapeOnly} (POST2) stands in for it, on two stores built the same way
 * ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}). Phases B to F test against the fixture; this keeps the fixture honest: a column, index,
 * constraint, view or trigger the two disagree on is a finding on one side or the other. Function bodies are not compared (the fixture does not
 * redefine the survivors, which is what {@link Rdr229PostDropSchemaFixture#staleBodies} is for).
 */
class P41DropMoveShapeEqualityIntegrationTest {

    @Test
    void theRealOnCompleteLeavesTheShapeTheFixtureStandsInFor() throws Exception {
        Map<String, String> real;
        PostgreSQLContainer<?> a = BootedSchema.startContainer();
        try (Connection su = a.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            su.setAutoCommit(false);
            try {
                // P4.1's starting state includes the name-key drop move (P3.7): the fixture's shaper plays it too (dropNameForeignKeys)
                MoveSql.runOnComplete(su, NameKeyDropMove.onComplete());
                su.commit();
                MoveSql.runOnComplete(su, P41DropMove.onComplete());
                su.commit();
            } catch (Exception e) {
                su.rollback();
                throw e;
            } finally {
                su.setAutoCommit(true);
            }
            real = shape(DSL.using(su, SQLDialect.POSTGRES));
        } finally {
            a.stop();
        }
        Map<String, String> fixture;
        PostgreSQLContainer<?> b = BootedSchema.startContainer();
        try (Connection su = b.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            Rdr229PostDropSchemaFixture.applyShapeOnly(Rdr229PostDropSchemaFixture.Shape.POST2, su);
            fixture = shape(DSL.using(su, SQLDialect.POSTGRES));
        } finally {
            b.stop();
        }
        assertThat(real.size()).as("non-vacuity: the shape read has columns, indexes, constraints, views and triggers").isGreaterThan(500);
        assertThat(real.keySet().stream().map(k -> k.substring(0, k.indexOf(' '))).collect(java.util.stream.Collectors.toSet()))
            .containsExactlyInAnyOrder("col", "idx", "con", "view", "trg");
        TreeSet<String> onlyReal = new TreeSet<>(real.keySet());
        onlyReal.removeAll(fixture.keySet());
        TreeSet<String> onlyFixture = new TreeSet<>(fixture.keySet());
        onlyFixture.removeAll(real.keySet());
        TreeSet<String> differ = new TreeSet<>();
        real.forEach((k, v) -> {
            if (fixture.containsKey(k) && !fixture.get(k).equals(v)) {
                differ.add(k + "\n   real:    " + v + "\n   fixture: " + fixture.get(k));
            }
        });
        assertThat(onlyReal).as("in the real shape only").isEmpty();
        assertThat(onlyFixture).as("in the fixture's shape only").isEmpty();
        assertThat(differ).as("defined differently").isEmpty();
    }

    /** Columns, indexes, constraint definitions, view definitions and options, and trigger names of schema nexus, keyed by kind and identity. */
    private static Map<String, String> shape(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.columnsIn(ctx, List.of("nexus")).forEach(c -> out.put("col " + c.table() + "." + c.column(), c.dataType() + " nullable=" + c.isNullable()));
        PgCatalogProbes.indexesIn(ctx, List.of("nexus")).forEach(i -> out.put("idx " + i.table() + "." + i.indexname(), i.indexdef()));
        PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).forEach(c -> out.put("con " + c.table() + "." + c.conname(), c.definition()));
        for (String v : List.of("live_chunks", "collection_vector_stats")) {
            out.put("view " + v, PgCatalogProbes.viewDefinition(ctx, "nexus", v) + " options=" + Arrays.toString(PgCatalogProbes.relOptions(ctx, "nexus", v)));
        }
        var triggers = DSL.table(DSL.name("information_schema", "triggers"));
        ctx.selectDistinct(DSL.field(DSL.name("event_object_table"), String.class), DSL.field(DSL.name("trigger_name"), String.class),
                DSL.field(DSL.name("action_timing"), String.class), DSL.field(DSL.name("action_orientation"), String.class))
            .from(triggers).where(DSL.field(DSL.name("trigger_schema"), String.class).eq("nexus"))
            .fetch().forEach(r -> out.put("trg " + r.value1() + "." + r.value2(), r.value3() + " " + r.value4()));
        return out;
    }
}
