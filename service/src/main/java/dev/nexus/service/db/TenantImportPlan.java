// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.TenantExport.Column;
import dev.nexus.service.db.TenantExport.ExportClass;
import dev.nexus.service.db.TenantExport.ExportTable;
import dev.nexus.service.db.TenantExport.Reference;
import dev.nexus.service.db.TenantExport.Retired;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * What an import does with each table of a backup file, decided from the file's header and the target's live schema
 * alone (RDR-248 "Import session", Open; bead nexus-csayy.6). No database, no I/O: a unit-testable rule set.
 *
 * <p>The rule for a table of the file (N2, the compatibility rule):
 * <ul>
 * <li>a table the registry does not export (unknown, or class {@code excluded}) is REFUSED, unless the registry's
 *     retired list names it, in which case its data is skipped and reported;</li>
 * <li>a file column that is in the target with the same type loads; one the target lacks and the retired list names
 *     is skipped and reported; any other column, or one with another type, is a MISMATCH;</li>
 * <li>a target column the file lacks takes its default; one that is NOT NULL with no default (and is not
 *     {@code tenant_id}, which the load always supplies, nor an id column {@link RestoreIdFill#fillsFrom} fills before the insert)
 *     is a MISMATCH, and so is a key or reference column the file
 *     lacks, because the load cannot rebuild a row's identity without it; so is an id column the target guards with a CHECK ({@link
 *     RestoreIdFill#requiresId}) when the file carries neither that pair's name nor its id (nothing fills it);</li>
 * <li>a MISMATCH on a {@code data} table REFUSES the open, naming the table and column; on a {@code derived} table
 *     it SKIPS the table (rebuildable data never refuses a restore), together with every table that refers to it.</li>
 * </ul>
 * A target table that the file does not carry is simply not loaded (an older file from before the table existed).
 */
public final class TenantImportPlan {

    private TenantImportPlan() {
    }

    /** A column of the live target table: its name, {@code format_type} text, and whether a row may omit it. */
    public record TargetColumn(String name, String type, boolean notNull, boolean hasDefault) {
        boolean mayBeOmitted() {
            return !notNull || hasDefault;
        }
    }

    /** A table as the file's header describes it. */
    public record FileTable(String name, List<Column> columns) {
        public FileTable {
            columns = List.copyOf(columns);
        }
    }

    /**
     * The decision for one file table. {@code loadColumns} are the file columns the load reads (present in the
     * target, same type), in file order; {@code retiredColumns} are staged but never loaded. {@code skipReason} is
     * null for a table that loads.
     */
    public record TablePlan(ExportTable entry, List<Column> fileColumns, List<String> loadColumns,
                            List<String> retiredColumns, List<String> defaultedColumns, String skipReason,
                            boolean tenantScoped) {
        public boolean loads() {
            return skipReason == null;
        }

        public String name() {
            return entry.name();
        }

        TablePlan skipped(String reason) {
            return new TablePlan(entry, fileColumns, loadColumns, retiredColumns, defaultedColumns, reason,
                tenantScoped);
        }
    }

    /** The outcome: the refusals (empty when the file may open) and a plan per file table, in registry order. */
    public record Plan(List<String> refusals, Map<String, TablePlan> tables, List<String> notes) {
        public boolean refused() {
            return !refusals.isEmpty();
        }
    }

    /**
     * A retired column's type is the only type text taken from the file (a known column's is the target's own). It
     * becomes the type of a stage column, so it is checked against an allowlist of the type names {@code format_type}
     * prints, each with at most one {@code (n)} or {@code (p,s)} modifier and any number of {@code []}: nothing else
     * reaches a statement, a quote or a semicolon included.
     */
    private static final java.util.Set<String> TYPE_NAMES = java.util.Set.of(
        "bigint", "integer", "smallint", "boolean", "text", "bytea", "uuid", "jsonb", "json", "real", "double precision",
        "numeric", "character varying", "character", "date", "interval", "inet", "cidr", "macaddr", "tsvector", "oid", "name",
        "bit", "bit varying", "money", "vector", "halfvec",
        "timestamp with time zone", "timestamp without time zone", "time with time zone", "time without time zone");

    private static final Pattern MODIFIER = Pattern.compile("\\(\\d{1,5}(, ?\\d{1,5})?\\)");

    public static boolean plainType(String type) {
        if (type == null || type.length() > 60) return false;
        String t = type;
        while (t.endsWith("[]")) t = t.substring(0, t.length() - 2);
        java.util.regex.Matcher m = MODIFIER.matcher(t);
        if (m.find()) {
            String without = t.substring(0, m.start()) + t.substring(m.end());   // "timestamp(6) with time zone" and "vector(768)"
            if (MODIFIER.matcher(without).find()) return false;
            t = without.replace("  ", " ").trim();
        }
        return TYPE_NAMES.contains(t);
    }

    /**
     * Columns the file carries and the load drops, because the engine assigns them: {@code catalog_collections.collection_id}
     * comes from the column's own sequence on every restored row (RDR-229 P3.8: no route accepts a client-supplied id, and
     * the engine role cannot {@code setval} past one, the doctrine of every other serial key here). The column is staged
     * and reported as skipped. P3.11: the staged value is the SOURCE id of the restore's by-id map ({@link RestoreIdFill}), kept on a
     * stage column before the engine's drawn id replaces it; it is never loaded.
     */
    static final Map<String, Set<String>> SERVER_ASSIGNED = Map.of("catalog_collections", Set.of("collection_id"));

    private static boolean serverAssigned(String table, String column) {
        return SERVER_ASSIGNED.getOrDefault(table, Set.of()).contains(column);
    }

    /**
     * @param file          the file's tables (header order is ignored: the plan is in registry order)
     * @param targetColumns the live columns of every registry table the engine can load, by table name; a table
     *                      absent from the map is one the target no longer has
     * @param retired       the registry's retired list ({@link TenantExport#RETIRED})
     */
    public static Plan analyze(List<FileTable> file, Map<String, List<TargetColumn>> targetColumns,
                               List<Retired> retired) {
        List<String> refusals = new ArrayList<>();
        List<String> notes = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        Map<String, TablePlan> byName = new LinkedHashMap<>();
        Map<String, FileTable> fileByName = new LinkedHashMap<>();
        for (FileTable t : file) {
            if (!seen.add(t.name())) {
                refusals.add("the file lists table " + t.name() + " twice");
                continue;
            }
            fileByName.put(t.name(), t);
        }
        // tables the registry does not export
        for (FileTable t : file) {
            Optional<ExportTable> entry = TenantExport.exportable(t.name());
            if (entry.isEmpty() && !retiredTable(retired, t.name())) {
                refusals.add("table " + t.name() + " is not a table this engine restores, and no changeset retired it");
            }
        }
        // registry order, tables the file carries
        List<ExportTable> inOrder = new ArrayList<>();
        for (ExportTable e : TenantExport.TABLES) {
            if (e.exported() && fileByName.containsKey(e.name())) inOrder.add(e);
        }
        Map<String, String> skipped = new LinkedHashMap<>();
        for (ExportTable e : inOrder) {
            FileTable f = fileByName.get(e.name());
            List<TargetColumn> live = targetColumns.get(e.name());
            if (live == null) {
                if (retiredTable(retired, e.name())) {
                    skipped.put(e.name(), "retired table");
                } else {
                    mismatch(e, "the target has no table " + e.name(), refusals, skipped);
                }
                byName.put(e.name(), new TablePlan(e, f.columns(), List.of(), List.of(), List.of(),
                    skipped.get(e.name()), false));
                continue;
            }
            Map<String, TargetColumn> liveByName = new LinkedHashMap<>();
            live.forEach(c -> liveByName.put(c.name(), c));
            List<String> load = new ArrayList<>();
            List<String> retiredCols = new ArrayList<>();
            List<String> problems = new ArrayList<>();
            Set<String> fileNames = new LinkedHashSet<>();
            for (Column c : f.columns()) {
                fileNames.add(c.name());
                TargetColumn t = liveByName.get(c.name());
                if (serverAssigned(e.name(), c.name())) {
                    // staged, never loaded: the engine's sequence assigns it (see SERVER_ASSIGNED)
                    if (t != null && plainType(c.type())) {
                        retiredCols.add(c.name());
                        continue;
                    }
                }
                if (t == null) {
                    if (retiredColumn(retired, e.name(), c.name())) {
                        if (!plainType(c.type())) {
                            problems.add("retired column " + e.name() + "." + c.name() + " has a type this engine will"
                                + " not stage: " + c.type());
                        } else {
                            retiredCols.add(c.name());
                        }
                    } else {
                        problems.add("column " + e.name() + "." + c.name() + " is not in the target and no changeset"
                            + " retired it");
                    }
                } else if (!t.type().equals(c.type())) {
                    problems.add("column " + e.name() + "." + c.name() + " is " + c.type() + " in the file and "
                        + t.type() + " in the target");
                } else {
                    load.add(c.name());
                }
            }
            // RDR-229 P4.1 step 5: a registry file with no superseded_by was written after the registry changeset (it keys the registry on the id and
            // lets a tombstone share its live row's label); a store whose registry still has the column (steps 1 to 4 done, step 5 pending) would load
            // the tombstones with that column's default and fail on the name key or the check of superseded_by_id, a raw constraint error. A named
            // refusal instead; nothing is staged.
            if (REGISTRY_TABLE.equals(e.name()) && !fileNames.contains(REGISTRY_STEP5_COLUMN) && liveByName.containsKey(REGISTRY_STEP5_COLUMN)) {
                problems.add(REGISTRY_BEFORE_STEP_5);
            }
            List<String> defaulted = new ArrayList<>();
            Set<String> mustHave = identityColumns(e);
            // RDR-229 P4.1 makes the id twins NOT NULL where their name column goes (the chunk family's in step 2, the promoted keys in
            // step 4): a column RestoreIdFill fills before the insert is written whether or not the file has it, but only when the file
            // carries the pair's name or id column (the fill skips a pair with neither, and the NOT NULL column then fails the load)
            for (TargetColumn t : live) {
                if (fileNames.contains(t.name()) || "tenant_id".equals(t.name())) continue;
                if (mustHave.contains(t.name())) {
                    problems.add("column " + e.name() + "." + t.name() + " is a key or reference column the file lacks");
                } else if ((!t.mayBeOmitted() || RestoreIdFill.requiresId(e.name(), t.name()))
                        && !RestoreIdFill.fillsFrom(e.name(), t.name(), fileNames)) {
                    if (RestoreIdFill.isCollectionId(e.name(), t.name())) {
                        // The id of a collection name the file also lacks: nothing fills it, and the target refuses a NULL (the column is NOT NULL
                        // itself from P4.1 step 2 or 4, or a nullable one under CHECK (id IS NOT NULL), the id twins of step 0), so the insert
                        // would fail half way with 23502 or 23514. One wording for both, the rule of A3b (nexus-p2m1x.35.3).
                        problems.add("column " + e.name() + "." + t.name() + " is required by the target (a NULL collection id is refused) and"
                            + " the file carries neither the collection name nor the id of this table: collection required");
                    } else {
                        problems.add("column " + e.name() + "." + t.name() + " is NOT NULL with no default in the target and"
                            + " the file lacks it");
                    }
                } else {
                    defaulted.add(t.name());
                }
            }
            if (!problems.isEmpty()) {
                mismatch(e, String.join("; ", problems), refusals, skipped);
            }
            byName.put(e.name(), new TablePlan(e, f.columns(), load, retiredCols, defaulted, skipped.get(e.name()),
                liveByName.containsKey("tenant_id")));
        }
        // A child that refers by reassigned id to a parent the file does not carry cannot be remapped: its ids would pass
        // through unchanged and could name another tenant's rows. Data refuses, derived is skipped (it is rebuildable).
        for (ExportTable e : inOrder) {
            if (skipped.containsKey(e.name())) continue;
            for (Reference r : e.references()) {
                if (!r.foreignKey() || fileByName.containsKey(r.parentName())) continue;
                Optional<ExportTable> parent = TenantExport.entry(r.parentTable());
                if (parent.isEmpty() || parent.get().reassignedId() == null
                        || !r.parentColumns().contains(parent.get().reassignedId())) continue;
                mismatch(e, "table " + e.name() + " refers to " + r.parentName() + " by id, and the file does not carry "
                    + r.parentName() + ": its ids could not be remapped", refusals, skipped);
                if (skipped.containsKey(e.name())) byName.put(e.name(), byName.get(e.name()).skipped(skipped.get(e.name())));
                break;
            }
        }
        // a skipped table skips every table that refers to it (skipping nx_answer_runs skips nx_answer_steps)
        boolean grew = true;
        while (grew) {
            grew = false;
            for (ExportTable e : inOrder) {
                if (skipped.containsKey(e.name())) continue;
                for (Reference r : e.references()) {
                    if (skipped.containsKey(r.parentName()) && byName.containsKey(r.parentName())) {
                        if (e.exportClass() == ExportClass.DATA) {
                            refusals.add("table " + e.name() + " refers to " + r.parentName() + ", which is skipped: "
                                + skipped.get(r.parentName()));
                        } else {
                            skipped.put(e.name(), "refers to skipped table " + r.parentName());
                            byName.put(e.name(), byName.get(e.name()).skipped(skipped.get(e.name())));
                            grew = true;
                        }
                        break;
                    }
                }
            }
        }
        // a retired table of the file is reported, never staged
        for (FileTable t : file) {
            if (TenantExport.exportable(t.name()).isEmpty() && retiredTable(retired, t.name())) {
                notes.add("table " + t.name() + " is retired: its rows are skipped");
            }
        }
        return new Plan(List.copyOf(refusals), byName, List.copyOf(notes));
    }

    private static final String REGISTRY_TABLE = "catalog_collections";
    private static final String REGISTRY_STEP5_COLUMN = "superseded_by";
    /** The refusal of a registry file written after P4.1 step 5 onto a store that has not run it (the restore-ids round, nexus-p2m1x.35). */
    static final String REGISTRY_BEFORE_STEP_5 = "the file's catalog_collections has no superseded_by, so it was written after P4.1 step 5, and this store's registry still has"
        + " that column (step 5 has not run here): restore it onto a store that has run step 5";

    /** Columns whose absence from the file means the load cannot rebuild a row's identity or its references. */
    private static Set<String> identityColumns(ExportTable e) {
        Set<String> names = new LinkedHashSet<>();
        // A key column the import computes (RDR-229 Q5: the registry's declared key is (tenant_id, collection_id), and RestoreIdFill draws the id) is not
        // required of the file, which a backup from before P3.1 has none of. The label it is drawn for is: the fill reads it from the file's name column.
        List<String> keyComputed = RestoreIdFill.computedColumns(e.name());
        for (Column c : e.primaryKey()) if (!keyComputed.contains(c.name())) names.add(c.name());
        if (REGISTRY_TABLE.equals(e.name())) names.add("name");
        if (e.reassignedId() != null) names.add(e.reassignedId());
        for (Reference r : e.references()) {
            // An id twin under its id foreign key (RDR-229 P3.3a, P3.3c) is a reference the import computes itself
            // (RestoreIdFill, before the insert), so a backup taken before P3.1, which lacks it, still loads. Exactly the
            // columns RestoreIdFill computes are exempt, not every maintained column: one it does not fill stays required.
            List<String> computed = RestoreIdFill.computedColumns(e.name());
            for (String c : r.columns()) if (!computed.contains(c)) names.add(c);
        }
        names.remove("tenant_id");
        return names;
    }

    private static void mismatch(ExportTable e, String why, List<String> refusals, Map<String, String> skipped) {
        if (e.exportClass() == ExportClass.DATA) {
            refusals.add(why);
        } else {
            skipped.put(e.name(), why);
        }
    }

    private static boolean retiredTable(List<Retired> retired, String table) {
        return retired.stream().anyMatch(r -> r.column() == null && r.table().equals(table));
    }

    private static boolean retiredColumn(List<Retired> retired, String table, String column) {
        return retired.stream().anyMatch(r -> r.table().equals(table)
            && (r.column() == null || r.column().equals(column)));
    }
}
