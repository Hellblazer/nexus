// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.TenantExport.ExportTable;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * The checks of the import's rows of the tenant export registry (RDR-248 Step 5, bead nexus-csayy.6), moved out of
 * {@link TenantExportRegistryParityTest}, which is at its size cap; the bodies are unchanged. They read the live catalog the test
 * class loads ({@link TenantExportRegistryParityTest.LiveTable}).
 */
final class TenantExportRegistryParityChecks {

    private TenantExportRegistryParityChecks() {
    }

    /** A soft reference with no S1 rule: the load would not know what a value with no map entry becomes. */
    static List<String> softReferencesWithoutARule(List<ExportTable> tables) {
        List<String> wrong = new ArrayList<>();
        tables.forEach(e -> e.references().forEach(r -> {
            if (!r.foreignKey() && r.softRule() == null) wrong.add(e.name() + "." + r.columns().get(0));
        }));
        return wrong;
    }

    /** A seeded key on a table that is not data, or with a value count that is not the key's columns after tenant_id, or on a non-text key. */
    static List<String> seededKeyProblems(Map<String, TenantExportRegistryParityTest.LiveTable> live, List<ExportTable> tables) {
        List<String> wrong = new ArrayList<>();
        tables.forEach(e -> {
            if (e.seededKeys().isEmpty()) return;
            if (e.exportClass() != TenantExport.ExportClass.DATA) {
                wrong.add(e.name() + ": seeded keys on a table that is not data");
                return;
            }
            List<String> keyColumns = e.primaryKey().stream().map(TenantExport.Column::name).filter(n -> !n.equals("tenant_id")).toList();
            TenantExportRegistryParityTest.LiveTable t = live.get(e.name());
            e.seededKeys().forEach(k -> {
                if (k.values().size() != keyColumns.size()) {
                    wrong.add(e.name() + ": a seeded key has " + k.values().size() + " values, the key has " + keyColumns);
                }
            });
            if (t != null) {
                keyColumns.forEach(c -> {
                    TenantExportRegistryParityTest.LiveColumn col = t.columns().get(c);
                    if (col == null || !"text".equals(col.type())) wrong.add(e.name() + "." + c + ": a seeded key column that is not text");
                });
            }
        });
        return wrong;
    }

    /**
     * A retired entry that names a table or column the live schema still has: it is not retired. The one exception is a column P4.1
     * (RDR-229, nexus-p2m1x.35) drops: a data move or a changeset removes it at each install's own pace, so before it runs the column is
     * live by design. That entry may name a live column only while the table already holds the column's id twin, the thing that makes the
     * column droppable; once the column is gone the entry is retired as any other.
     */
    static List<String> retiredButStillLive(Map<String, TenantExportRegistryParityTest.LiveTable> live, List<TenantExport.Retired> retired) {
        List<String> wrong = new ArrayList<>();
        Map<String, String> twins = p41Twins();
        retired.forEach(r -> {
            TenantExportRegistryParityTest.LiveTable t = live.get(r.table());
            if (t == null) return;
            if (r.column() == null) {
                wrong.add(r.table() + ": retired by " + r.changeset() + " and still a live RLS table");
            } else if (t.columns().containsKey(r.column())) {
                String twin = twins.get(r.table() + "." + r.column());
                if (TenantExport.retiredByP41(r) && twin != null && t.columns().containsKey(twin)) return;
                wrong.add(r.table() + "." + r.column() + ": retired by " + r.changeset() + " and still a live column");
            }
        });
        return wrong;
    }

    /** What P4.1 drops, from the expand's own list: {@code table.column -> its id twin}, the 17 NAME_ID rows and the registry's {@code superseded_by}. */
    static Map<String, String> p41Twins() {
        Map<String, String> out = new TreeMap<>();
        try (java.io.InputStream in = TenantExportRegistryParityChecks.class.getResourceAsStream("/db/rdr229/p31-checks.tsv")) {
            java.io.BufferedReader r = new java.io.BufferedReader(new java.io.InputStreamReader(in, java.nio.charset.StandardCharsets.UTF_8));
            for (String line = r.readLine(); line != null; line = r.readLine()) {
                if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) continue;
                String[] f = line.split("\t");
                if (f[4].equals("NAME_ID")) out.put(f[0] + "." + f[1], f[2]);
            }
        } catch (java.io.IOException e) {
            throw new IllegalStateException(e);
        }
        out.put("catalog_collections.superseded_by", "superseded_by_id");
        return out;
    }
}
