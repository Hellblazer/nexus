// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.TenantExport.Column;
import dev.nexus.service.db.TenantExport.ExportClass;
import dev.nexus.service.db.TenantExport.Retired;
import dev.nexus.service.db.TenantImportPlan.FileTable;
import dev.nexus.service.db.TenantImportPlan.Plan;
import dev.nexus.service.db.TenantImportPlan.TargetColumn;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The compatibility rule of a tenant import (RDR-248 "Import session", Open and "Derived tables and cross-release";
 * bead nexus-csayy.6), without a database: which tables of a file load, which are skipped and why, and which refuse
 * the open naming the table and column. The target here is built from the file itself, then one thing is changed.
 */
class TenantImportPlanTest {

    private static final List<Column> MEMORY = List.of(new Column("id", "bigint"), new Column("tenant_id", "text"),
        new Column("project", "text"), new Column("title", "text"), new Column("note", "text"));
    private static final List<Column> RUNS = List.of(new Column("id", "bigint"), new Column("tenant_id", "text"),
        new Column("question", "text"), new Column("plan_id", "bigint"));
    private static final List<Column> STEPS = List.of(new Column("run_id", "bigint"), new Column("tenant_id", "text"),
        new Column("step_index", "integer"));

    private static List<TargetColumn> target(List<Column> columns) {
        List<TargetColumn> out = new ArrayList<>();
        for (Column c : columns) {
            boolean key = c.name().equals("id") || c.name().equals("tenant_id") || c.name().equals("run_id");
            out.add(new TargetColumn(c.name(), c.type(), key, key && c.name().equals("id")));
        }
        return out;
    }

    private static Map<String, List<TargetColumn>> targets() {
        Map<String, List<TargetColumn>> t = new LinkedHashMap<>();
        t.put("memory", target(MEMORY));
        t.put("nx_answer_runs", target(RUNS));
        t.put("nx_answer_steps", target(STEPS));
        return t;
    }

    private static List<FileTable> file() {
        return List.of(new FileTable("memory", MEMORY), new FileTable("nx_answer_runs", RUNS),
            new FileTable("nx_answer_steps", STEPS));
    }

    private static List<FileTable> with(List<FileTable> file, String table, List<Column> columns) {
        List<FileTable> out = new ArrayList<>();
        for (FileTable t : file) out.add(t.name().equals(table) ? new FileTable(table, columns) : t);
        return out;
    }

    @Test
    void aFileWhoseColumnsAllMatchLoadsEveryTable() {
        Plan plan = TenantImportPlan.analyze(file(), targets(), List.of());
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().values()).allMatch(TenantImportPlan.TablePlan::loads);
        assertThat(plan.tables().get("memory").loadColumns()).containsExactly("id", "tenant_id", "project", "title", "note");
    }

    @Test
    void aDataColumnTheTargetLacksAndNoChangesetRetiredIsRefusedByName() {
        List<Column> newer = new ArrayList<>(MEMORY);
        newer.add(new Column("from_a_newer_engine", "text"));
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", newer), targets(), List.of());
        assertThat(plan.refusals()).singleElement().asString()
            .contains("memory.from_a_newer_engine").contains("not in the target");
    }

    @Test
    void aDataColumnWithAnotherTypeIsRefusedNamingBothTypes() {
        List<Column> retyped = new ArrayList<>(MEMORY);
        retyped.set(2, new Column("project", "integer"));
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", retyped), targets(), List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("memory.project").contains("integer").contains("text");
    }

    @Test
    void aTargetColumnTheFileLacksTakesItsDefaultWhenItMayBeOmitted() {
        List<Column> older = new ArrayList<>(MEMORY);
        older.removeIf(c -> c.name().equals("note"));   // nullable in the target
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", older), targets(), List.of());
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().get("memory").defaultedColumns()).containsExactly("note");
        assertThat(plan.tables().get("memory").loadColumns()).doesNotContain("note");
    }

    @Test
    void aNotNullColumnWithNoDefaultTheFileLacksIsRefused() {
        Map<String, List<TargetColumn>> t = targets();
        List<TargetColumn> strict = new ArrayList<>(t.get("memory"));
        strict.set(4, new TargetColumn("note", "text", true, false));
        t.put("memory", strict);
        List<Column> older = new ArrayList<>(MEMORY);
        older.removeIf(c -> c.name().equals("note"));
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", older), t, List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("memory.note").contains("NOT NULL");
    }

    @Test
    void anIdTwinUnderItsIdKeyThatAFileFromBeforeP31LacksIsFilledNotRefused() {
        // RDR-229 P3.3a: taxonomy_meta.collection_id is the reference of its id foreign key, and the import computes it
        // (RestoreIdFill), so a backup taken before P3.1 loads without it. The name column beside it is still required.
        List<Column> older = List.of(new Column("tenant_id", "text"), new Column("collection", "text"));
        Map<String, List<TargetColumn>> t = Map.of("taxonomy_meta", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("collection", "text", true, false), new TargetColumn("collection_id", "bigint", false, false)));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", older)), t, List.of());
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().get("taxonomy_meta").defaultedColumns()).containsExactly("collection_id");

        Plan noName = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", List.of(new Column("tenant_id", "text"),
            new Column("collection_id", "bigint")))), t, List.of());
        assertThat(noName.refusals()).singleElement().asString().contains("taxonomy_meta.collection").contains("key or reference");
    }

    @Test
    void aChildIdKeyTwinThatAFileFromBeforeP31LacksIsFilledNotRefused() {
        // RDR-229 P3.3c: catalog_document_chunks.collection_id is the reference of its child id key into the chunks id key,
        // and the import computes it (RestoreIdFill), so a backup taken before P3.1 loads without it. The name columns of
        // the chunks key beside it are still required.
        List<Column> older = List.of(new Column("tenant_id", "text"), new Column("doc_id", "text"),
            new Column("position", "integer"), new Column("collection", "text"), new Column("chash", "bytea"),
            new Column("embedding_model", "text"));
        List<TargetColumn> live = new ArrayList<>();
        for (Column c : older) live.add(new TargetColumn(c.name(), c.type(), true, false));
        live.add(new TargetColumn("collection_id", "bigint", false, false));
        Map<String, List<TargetColumn>> t = Map.of("catalog_document_chunks", live);
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("catalog_document_chunks", older)), t, List.of());
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().get("catalog_document_chunks").loads()).isTrue();
        assertThat(plan.tables().get("catalog_document_chunks").defaultedColumns()).containsExactly("collection_id");

        List<Column> noChash = older.stream().filter(c -> !c.name().equals("chash")).toList();
        Plan refused = TenantImportPlan.analyze(List.of(new FileTable("catalog_document_chunks", noChash)), t, List.of());
        assertThat(refused.refusals()).singleElement().asString().contains("catalog_document_chunks.chash")
            .contains("key or reference");
    }

    @Test
    void anIdColumnP41MadeNotNullThatAFileFromBeforeP31LacksIsFilledNotRefused() {
        // RDR-229 P4.1 (P41-A6): the shape P4.1 leaves has no name column and its id twins NOT NULL with no default (catalog_document_chunks in
        // step 2, taxonomy_meta where the twin is the promoted key in step 4). A file from before P3.1 has no id: RestoreIdFill computes it before
        // the insert, so the plan lists it as defaulted and does not call it a mismatch. A column the fill does NOT compute stays required.
        List<Column> older = List.of(new Column("tenant_id", "text"), new Column("collection", "text"));
        Map<String, List<TargetColumn>> t = Map.of("taxonomy_meta", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("collection_id", "bigint", true, false), new TargetColumn("note", "text", true, false)));
        List<Retired> nameGone = List.of(new Retired("taxonomy_meta", "collection", "p41-drop"));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", older)), t, nameGone);
        assertThat(plan.refusals()).singleElement().asString().contains("taxonomy_meta.note").doesNotContain("collection_id");

        Map<String, List<TargetColumn>> noNote = Map.of("taxonomy_meta", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("collection_id", "bigint", true, false)));
        Plan filled = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", older)), noNote, nameGone);
        assertThat(filled.refusals()).isEmpty();
        assertThat(filled.tables().get("taxonomy_meta").defaultedColumns()).containsExactly("collection_id");
    }

    @Test
    void anIdColumnNeitherItsNameNorItsIdIsInTheFileIsRefusedNotLeftToFailMidLoad() {
        // RDR-229 P4.1 (P41-A6 fix round): RestoreIdFill skips a pair whose name column and id column are both absent from the file, so a
        // NOT NULL id twin of such a file is written by nobody and the load fails with 23502 half way. The plan refuses it up front.
        List<Column> neither = List.of(new Column("tenant_id", "text"));
        Map<String, List<TargetColumn>> t = Map.of("taxonomy_meta", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("collection_id", "bigint", true, false)));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", neither)), t, List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("taxonomy_meta.collection_id");

        List<Column> idOnly = List.of(new Column("tenant_id", "text"), new Column("collection_id", "bigint"));
        assertThat(TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", idOnly)), t, List.of()).refusals())
            .as("the file's own id column is filled through the map").isEmpty();
    }

    @Test
    void anIdTheTargetGuardsWithACheckOnlyIsRefusedWhenNeitherItsNameNorItsIdIsInTheFile() {
        // nexus-p2m1x.35.3: the P4.1 step-0 id twins are nullable columns under CHECK (id IS NOT NULL) (vectors-088, p41-idnn-checks.tsv), so the
        // target's column list shows no NOT NULL and the rule above does not fire. The expand's lists name them, and the plan reads those
        // lists (RestoreIdFill.requiresId): no DB round trip. A pair whose id the target lets be NULL stays unrefused.
        List<Column> neither = List.of(new Column("tenant_id", "text"));
        Map<String, List<TargetColumn>> t = Map.of("taxonomy_meta", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("collection_id", "bigint", false, false)));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", neither)), t, List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("taxonomy_meta.collection_id").contains("collection required");

        List<Column> idOnly = List.of(new Column("tenant_id", "text"), new Column("collection_id", "bigint"));
        assertThat(TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", idOnly)), t, List.of()).refusals()).isEmpty();

        Map<String, List<TargetColumn>> nullable = Map.of("catalog_documents", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("physical_collection_id", "bigint", false, false)));
        assertThat(TenantImportPlan.analyze(List.of(new FileTable("catalog_documents", neither)), nullable, List.of()).refusals())
            .as("an id the target lets be NULL is not required").isEmpty();
    }

    @Test
    void aPromotedIdNotNullInTheTargetIsRefusedWithTheCollectionRequiredWordingToo() {
        // nexus-p2m1x.35.3 review: after P4.1 step 2 and 4 the id twin is NOT NULL itself (the chunk family, the promoted keys), so the plan's
        // NOT NULL branch fires first. It names the collection, as the CHECK-only branch does, because the docs promise "collection required".
        List<Column> neither = List.of(new Column("tenant_id", "text"));
        Map<String, List<TargetColumn>> t = Map.of("taxonomy_meta", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("collection_id", "bigint", true, false)));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("taxonomy_meta", neither)), t, List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("taxonomy_meta.collection_id").contains("collection required");

        Map<String, List<TargetColumn>> other = Map.of("memory", List.of(new TargetColumn("tenant_id", "text", true, false),
            new TargetColumn("note", "text", true, false)));
        assertThat(TenantImportPlan.analyze(List.of(new FileTable("memory", neither)), other, List.of()).refusals())
            .as("a column that is not a collection id keeps the generic NOT NULL wording").singleElement().asString()
            .contains("memory.note").contains("NOT NULL").doesNotContain("collection required");
    }

    @Test
    void aKeyColumnTheFileLacksIsRefusedEvenWhenTheTargetWouldDefaultIt() {
        List<Column> noId = new ArrayList<>(MEMORY);
        noId.removeIf(c -> c.name().equals("id"));
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", noId), targets(), List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("memory.id").contains("key or reference");
    }

    @Test
    void aRetiredColumnIsSkippedAndReportedNotRefused() {
        List<Column> older = new ArrayList<>(MEMORY);
        older.add(new Column("legacy_flag", "boolean"));
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", older), targets(),
            List.of(new Retired("memory", "legacy_flag", "memory-099")));
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().get("memory").retiredColumns()).containsExactly("legacy_flag");
        assertThat(plan.tables().get("memory").loadColumns()).doesNotContain("legacy_flag");
    }

    /**
     * RDR-229 P4.2 (nexus-p2m1x.36), RDR-248 "a migration that drops an exported column states its effect on old backups": a file
     * written before catalog-054-1 carries {@code catalog_collections.legacy_grandfathered}; the engine that dropped the column
     * skips that one column, reports it, and loads every other column of the table.
     */
    @Test
    void anOldBundlesLegacyGrandfatheredColumnIsSkippedByTheShippedRetiredList() {
        List<Column> registry = List.of(new Column("tenant_id", "text"), new Column("name", "text"),
            new Column("content_type", "text"), new Column("legacy_grandfathered", "boolean"));
        List<Column> now = registry.stream().filter(c -> !c.name().equals("legacy_grandfathered")).toList();
        Map<String, List<TargetColumn>> t = new LinkedHashMap<>();
        t.put("catalog_collections", target(now));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("catalog_collections", registry)), t, TenantExport.RETIRED);
        assertThat(plan.refusals()).as("an old backup is not refused for the dropped column").isEmpty();
        assertThat(plan.tables().get("catalog_collections").retiredColumns()).containsExactly("legacy_grandfathered");
        assertThat(plan.tables().get("catalog_collections").loadColumns()).containsExactly("tenant_id", "name", "content_type");
        assertThat(TenantExport.RETIRED).contains(new Retired("catalog_collections", "legacy_grandfathered", "catalog-054-1"));
    }

    @Test
    void aRetiredColumnWhoseTypeIsNotAPlainTypeNameIsRefusedBecauseItBecomesAStageColumnType() {
        List<Column> hostile = new ArrayList<>(MEMORY);
        hostile.add(new Column("legacy_flag", "boolean); drop table nexus.memory; --"));
        Plan plan = TenantImportPlan.analyze(with(file(), "memory", hostile), targets(),
            List.of(new Retired("memory", "legacy_flag", "memory-099")));
        assertThat(plan.refusals()).singleElement().asString().contains("legacy_flag").contains("will not stage");
    }

    @Test
    void onlyTypeNamesOnTheAllowlistAreAcceptedWithAtMostOneModifierAndArrayBrackets() {
        for (String ok : List.of("bigint", "text", "boolean", "timestamp with time zone", "timestamp(6) with time zone",
                "character varying(255)", "numeric(10,2)", "numeric(10, 2)", "bigint[]", "text[][]", "double precision",
                "vector(768)", "halfvec(1024)", "jsonb", "uuid", "bytea")) {
            assertThat(TenantImportPlan.plainType(ok)).as(ok).isTrue();
        }
        for (String bad : List.of("", "text; drop", "text'", "\"x\"", "text --", "a(b)", "int, int", "x".repeat(81),
                "public.vector(768)", "pg_catalog.text", "mytype", "text text", "bigint(1)(2)", "numeric(1,2,3)", "text()",
                "boolean); drop table nexus.memory; --", "timestamp with time zone; select 1", "Text", "text\n")) {
            assertThat(TenantImportPlan.plainType(bad)).as(bad).isFalse();
        }
    }

    @Test
    void aChildWhoseReassignedIdParentIsNotInTheFileIsRefusedForDataAndSkippedForDerived() {
        // memory + a derived child of nx_answer_runs without nx_answer_runs, and a data child of topics without topics
        Map<String, List<TargetColumn>> t = targets();
        List<Column> assignments = List.of(new Column("tenant_id", "text"), new Column("topic_id", "bigint"));
        t.put("topic_assignments", target(assignments));
        List<FileTable> f = new ArrayList<>(file());
        f.removeIf(x -> x.name().equals("nx_answer_runs"));
        f.add(new FileTable("topic_assignments", assignments));
        Plan plan = TenantImportPlan.analyze(f, t, List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("topic_assignments").contains("topics").contains("by id");
        assertThat(plan.tables().get("nx_answer_steps").skipReason()).contains("nx_answer_runs").contains("by id");
        assertThat(plan.tables().get("memory").loads()).isTrue();
    }

    @Test
    void aTableTheRegistryDoesNotExportIsRefusedUnlessRetired() {
        List<FileTable> f = new ArrayList<>(file());
        f.add(new FileTable("gc_audit", List.of(new Column("id", "bigint"))));   // an excluded table
        assertThat(TenantImportPlan.analyze(f, targets(), List.of()).refusals()).singleElement().asString()
            .contains("gc_audit").contains("no changeset retired it");
        Plan retired = TenantImportPlan.analyze(f, targets(), List.of(new Retired("gc_audit", null, "x-1")));
        assertThat(retired.refusals()).isEmpty();
        assertThat(retired.notes()).singleElement().asString().contains("gc_audit");
    }

    @Test
    void aDerivedTableWithAMismatchedColumnIsSkippedWithTheTablesThatReferToIt() {
        List<Column> retyped = new ArrayList<>(RUNS);
        retyped.set(2, new Column("question", "integer"));
        Plan plan = TenantImportPlan.analyze(with(file(), "nx_answer_runs", retyped), targets(), List.of());
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().get("nx_answer_runs").skipReason()).contains("nx_answer_runs.question");
        assertThat(plan.tables().get("nx_answer_steps").skipReason()).contains("refers to skipped table nx_answer_runs");
        assertThat(plan.tables().get("memory").loads()).isTrue();
        assertThat(TenantExport.entry("nx_answer_runs").orElseThrow().exportClass()).isEqualTo(ExportClass.DERIVED);
    }

    @Test
    void aTableTheTargetNoLongerHasIsRefusedForDataAndSkippedForDerived() {
        Map<String, List<TargetColumn>> t = targets();
        t.remove("memory");
        t.remove("nx_answer_runs");
        Plan plan = TenantImportPlan.analyze(file(), t, List.of());
        assertThat(plan.refusals()).singleElement().asString().contains("no table memory");
        assertThat(plan.tables().get("nx_answer_runs").skipReason()).contains("no table nx_answer_runs");
        assertThat(plan.tables().get("nx_answer_steps").skipReason()).contains("refers to skipped table");
    }

    @Test
    void aTableListedTwiceIsRefused() {
        List<FileTable> twice = new ArrayList<>(file());
        twice.add(file().get(0));
        assertThat(TenantImportPlan.analyze(twice, targets(), List.of()).refusals()).singleElement().asString()
            .contains("memory twice");
    }

    @Test
    void thePlanIsInRegistryOrderWhateverTheFilesOrder() {
        List<FileTable> reversed = new ArrayList<>(file());
        java.util.Collections.reverse(reversed);
        assertThat(TenantImportPlan.analyze(reversed, targets(), List.of()).tables().keySet())
            .containsExactly("memory", "nx_answer_runs", "nx_answer_steps");
    }
}
