// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35): the registry-parity checks of {@link TenantExportRegistryParityTest}, run against a store an integration test of
 * another package has shaped (the real step-4 changesets applied), restricted to the lines that name one of {@code tables}. The checks are package-private there;
 * this is the one public way to ask them about a given store.
 */
public final class TenantExportParityBridge {

    private TenantExportParityBridge() { }

    /** Check name to the mismatches that name one of {@code tables}, for every check that reads the live columns, keys, references or triggers of a table. */
    public static Map<String, List<String>> mismatches(DSLContext ctx, Set<String> tables) {
        var live = TenantExportRegistryParityTest.readLiveRlsTables(ctx);
        var all = TenantExport.TABLES;
        Map<String, List<String>> checks = new LinkedHashMap<>();
        checks.put("primaryKey", TenantExportRegistryParityTest.primaryKeyMismatches(live, all));
        checks.put("reassignedId", TenantExportRegistryParityTest.reassignedIdMismatches(live, all));
        checks.put("foreignKey", TenantExportRegistryParityTest.foreignKeyMismatches(live, all));
        checks.put("softReference", TenantExportRegistryParityTest.softReferenceProblems(live, all));
        checks.put("goneColumns", TenantExportRegistryParityTest.goneColumns(live, all));
        checks.put("trigger", TenantExportRegistryParityTest.triggerMismatches(live, all));
        Map<String, List<String>> out = new LinkedHashMap<>();
        checks.forEach((check, lines) -> {
            List<String> mine = new ArrayList<>();
            for (String line : lines) {
                for (String t : tables) {
                    if (line.startsWith(t) && (line.length() == t.length() || !Character.isLetterOrDigit(line.charAt(t.length())) && line.charAt(t.length()) != '_')) {
                        mine.add(line);
                        break;
                    }
                }
            }
            out.put(check, mine);
        });
        return out;
    }

    /** The live table's primary key (first) and its UNIQUE keys, read from the catalog, for a test of another package. */
    public static List<List<String>> liveKeys(DSLContext ctx, String table) {
        var t = TenantExportRegistryParityTest.readLiveRlsTables(ctx).get(table);
        List<List<String>> out = new ArrayList<>();
        out.add(t.primaryKey());
        out.addAll(t.uniqueKeys());
        return out;
    }

    /** How many live RLS tables the reader found (non-vacuity for a caller). */
    public static int liveTables(DSLContext ctx) {
        return TenantExportRegistryParityTest.readLiveRlsTables(ctx).size();
    }
}
