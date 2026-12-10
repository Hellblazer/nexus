// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import org.jooq.DSLContext;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Set;

/**
 * What the P4.1 backup tests (P41-A6) check of the shape they run on, and of a restore onto it. The shape itself is
 * {@link Rdr229PostDropSchemaFixture}'s ({@link ImportTestEnv#startPostDrop}): its drop list is read from {@code db/rdr229/p31-checks.tsv}, and a
 * test of the shape fails on a store of another shape because {@link #shapeViolations} names the columns that disagree.
 */
final class BackupShapeChecks {

    private BackupShapeChecks() {
    }

    /** The name columns the shape drops, from the fixture's drop list: (table, name column, id column), NAME_ID rows, in list order. */
    static List<String[]> droppedNameColumns() {
        List<String[]> out = new java.util.ArrayList<>();
        for (var c : Rdr229PostDropSchemaFixture.dropList()) {
            if (!c.column().equals("superseded_by")) out.add(new String[] {c.table(), c.column(), c.idColumn()});
        }
        return out;
    }

    /**
     * The drop-list columns ({@code table.column}, the registry's {@code superseded_by} included) whose presence disagrees with {@code shape}:
     * present where the shape drops them, absent where it keeps them. Empty means the store is that shape. A table that is absent altogether
     * ({@code aspect_extraction_queue}) agrees with either.
     */
    static List<String> shapeViolations(DSLContext ctx, Rdr229PostDropSchemaFixture.Shape shape) {
        List<String> out = new java.util.ArrayList<>();
        // the fixture's own per-shape set, never a copy of it: a copy drifted once (it read POST4 as POST2; nexus-p2m1x.35)
        Set<Rdr229PostDropSchemaFixture.DropColumn> dropped = Set.copyOf(Rdr229PostDropSchemaFixture.droppedBy(shape));
        for (var c : Rdr229PostDropSchemaFixture.dropList()) {
            if (!PgCatalogProbes.tableExists(ctx, "nexus", c.table())) continue;
            boolean droppedByShape = dropped.contains(c);
            boolean present = PgCatalogProbes.columnExists(ctx, "nexus", c.table(), c.column());
            if (present == droppedByShape) out.add(c.table() + "." + c.column());
        }
        return out;
    }

    /** True when {@code table.column} is absent from the live schema. */
    static boolean columnAbsent(DSLContext ctx, String table, String column) {
        return !PgCatalogProbes.columnExists(ctx, "nexus", table, column);
    }

    /**
     * What a restore must have written in {@code idColumn} of {@code table} for {@code file}, computed from the file alone: for each
     * row its name column's value, looked up in {@code idOfName} (the restored registry's labels to ids), counted. An empty name is
     * {@code null}. A name the registry does not hold is a failure of the caller's setup and throws.
     */
    static java.util.Map<Long, Long> expectedIdCounts(ImportTestEnv.BackupFile file, String table, String nameColumn,
                                                      java.util.Map<String, Long> idOfName) {
        int at = file.columnIndex(table, nameColumn);
        java.util.Map<Long, Long> counts = new java.util.TreeMap<>(java.util.Comparator.nullsFirst(Long::compare));
        for (byte[] page : file.pages.getOrDefault(table, List.of())) {
            for (var row : BinaryCopyTestSupport.parse(page).rows()) {
                byte[] f = row.fields().get(at);
                String name = f == null ? "" : new String(f, StandardCharsets.UTF_8);
                Long id = null;
                if (!name.isEmpty()) {
                    id = idOfName.get(name);
                    if (id == null) throw new AssertionError(table + "." + nameColumn + " names '" + name + "', which the restored registry lacks");
                }
                counts.merge(id, 1L, Long::sum);
            }
        }
        return counts;
    }

    /** The ids {@code tenant}'s rows of {@code table} hold in {@code idColumn}, counted ({@code null} counted too). */
    static java.util.Map<Long, Long> actualIdCounts(DSLContext ctx, String tenant, String table, String idColumn) {
        java.util.Map<Long, Long> counts = new java.util.TreeMap<>(java.util.Comparator.nullsFirst(Long::compare));
        var id = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name(idColumn), Long.class);
        for (var r : ctx.select(id, org.jooq.impl.DSL.count()).from(org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("nexus", table)))
                .where(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("tenant_id"), String.class).eq(tenant)).groupBy(id).fetch()) {
            counts.put(r.value1(), r.value2().longValue());
        }
        return counts;
    }
}
