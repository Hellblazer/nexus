// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * The schema RDR-229 P4.1 leaves ("post5": the 17 collection-name columns and {@code catalog_collections.superseded_by} dropped, the
 * registry keyed on {@code (tenant_id, collection_id)} with one live row per label), made by the test changelog {@value #CHANGELOG} on a migrated test schema, for
 * the tenant backup tests of P41-A6.
 *
 * <p>TODO(P41-A6): replace this class with {@code Rdr229PostDropSchemaFixture} (T2 nexus/rdr229-p41-plan-2026-12-05, Phase 0, branch
 * {@code feature/nexus-p2m1x.35-phase0}) once that lands; its {@code post5} shape is this one. This copy is the minimum a restore
 * needs: the columns, the keys the restore reads, and no trigger or view that still names a dropped column.
 */
final class Post5ShapeForBackups {

    private static final String LIST = "/db/rdr229/p31-checks.tsv";

    private Post5ShapeForBackups() {
    }

    /** The name columns the shape drops, from the expand's own list: (table, name column, id column), NAME_ID rows, in list order. */
    static List<String[]> droppedNameColumns() {
        Set<String> seen = new LinkedHashSet<>();
        java.util.ArrayList<String[]> out = new java.util.ArrayList<>();
        try (InputStream in = Post5ShapeForBackups.class.getResourceAsStream(LIST)) {
            BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
            for (String line = r.readLine(); line != null; line = r.readLine()) {
                if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) continue;
                String[] f = line.split("\t");
                if (f[4].equals("NAME_ID") && seen.add(f[0] + "." + f[1])) out.add(new String[] {f[0], f[1], f[2]});
            }
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        return out;
    }

    static final String CHANGELOG = "db/changelog-test/db.changelog-test-p41-post5-backups.xml";

    /** Applies the shape to {@code env}'s database as the superuser, through the test changelog (no SQL text here). */
    static void apply(ImportTestEnv env) {
        try (java.sql.Connection su = env.pg.createConnection("")) {
            PgContainerHelper.runSuperuserTestChangelog(su, CHANGELOG, "databasechangelog_test_p41_post5", java.util.Map.of());
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    static final String CHANGELOG_POST2 = "db/changelog-test/db.changelog-test-p41-post2-backups.xml";

    /** Applies the post2 shape (the four chunk-family name columns gone, the rest still there) to {@code env}'s database. */
    static void applyPost2(ImportTestEnv env) {
        try (java.sql.Connection su = env.pg.createConnection("")) {
            PgContainerHelper.runSuperuserTestChangelog(su, CHANGELOG_POST2, "databasechangelog_test_p41_post2", java.util.Map.of());
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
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
