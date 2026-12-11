// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.TenantExport.Column;
import dev.nexus.service.db.TenantExport.ExportTable;
import dev.nexus.service.db.TenantImportPlan.FileTable;
import dev.nexus.service.db.TenantImportPlan.Plan;
import dev.nexus.service.db.TenantImportPlan.TargetColumn;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 Q5 (nexus-p2m1x.35.6): the registry entry declares the key the table has once P4.1 step 5 has run, {@code (tenant_id,
 * collection_id)}, and {@code collection_id} stays a column the import computes ({@link RestoreIdFill}). Without a database: what the
 * declaration is, which key the export reads on a store before and after step 5 (the id key on both), which cursors the route accepts, and that the import's plan
 * still takes a file written before P3.1, which has no {@code collection_id}, and a file written after step 5.
 */
class TenantExportRegistryKeyTest {

    private static final ExportTable REGISTRY = TenantExport.entry("catalog_collections").orElseThrow();

    /** The registry's columns on a store step 5 has not run on: the name is the primary key, the id a UNIQUE beside it. */
    private static final List<String> BEFORE_STEP_5 = List.of("tenant_id", "name", "collection_id", "superseded_by", "superseded_by_id", "embedding_model");
    /** The registry's columns once step 5 has dropped {@code superseded_by} and moved the primary key to the id. */
    private static final List<String> AFTER_STEP_5 = List.of("tenant_id", "name", "collection_id", "superseded_by_id", "embedding_model");

    private static List<String> names(List<Column> key) {
        return key.stream().map(Column::name).toList();
    }

    @Test
    void theRegistryDeclaresTheIdKeyAndNoLongerTheNameKey() {
        assertThat(REGISTRY.primaryKey()).containsExactly(new Column("tenant_id", "text"), new Column("collection_id", "bigint"));
        assertThat(REGISTRY.triggerMaintained()).as("the id is still computed by the import, whatever the key says").contains("collection_id");
        assertThat(RestoreIdFill.computedColumns("catalog_collections")).as("RestoreIdFill owns the map").contains("collection_id");
    }

    @Test
    void theExportKeysTheRegistryOnTheDeclaredIdKeyOnAStoreBeforeStep5AndOnOneAfter() {
        // Sam 2026-12-10 (ask rdr229-q5-pre-step-5-key): the key is the declared one on every store. Before step 5 the table's primary key is the name and the id a
        // UNIQUE beside the tenant (vectors-068); the export orders and pages by that UNIQUE.
        assertThat(TenantExport.keyedFor(REGISTRY, BEFORE_STEP_5)).as("before step 5: no re-key").isSameAs(REGISTRY);
        assertThat(TenantExport.keyedFor(REGISTRY, AFTER_STEP_5)).as("after step 5: the declared key is the table's key").isSameAs(REGISTRY);
        assertThat(names(TenantExport.keyedFor(REGISTRY, BEFORE_STEP_5).primaryKey())).containsExactly("tenant_id", "collection_id");
        assertThat(TenantExport.idTwinKey(REGISTRY)).as("a store that holds only id twins is keyed on the declared id key").isEqualTo(REGISTRY.primaryKey());
    }

    @Test
    void theRoutesCursorCheckTakesTheRegistrysIdCursorOnly() {
        assertThat(TenantExport.cursorKeys(REGISTRY).stream().map(TenantExportRegistryKeyTest::names).toList())
            .containsOnly(List.of("tenant_id", "collection_id"));
        // a chunk-family table keeps its two shapes and gains none
        ExportTable chunks = TenantExport.entry("chunks").orElseThrow();
        assertThat(TenantExport.cursorKeys(chunks)).containsExactly(chunks.primaryKey(), TenantExport.idTwinKey(chunks));
    }

    // ── the import's plan against a file that lacks collection_id ──────────────────────────────────

    /** A registry file as P3.0 wrote it: the label, the successor's label, no id of any kind. */
    private static final List<Column> OLD_FILE = List.of(new Column("tenant_id", "text"), new Column("name", "text"),
        new Column("embedding_model", "text"), new Column("superseded_by", "text"));

    private static Map<String, List<TargetColumn>> registryTarget(boolean withSupersededBy) {
        List<TargetColumn> live = new ArrayList<>(List.of(new TargetColumn("tenant_id", "text", true, false), new TargetColumn("name", "text", true, false),
            new TargetColumn("embedding_model", "text", false, false), new TargetColumn("collection_id", "bigint", true, true),
            new TargetColumn("superseded_by_id", "bigint", false, false)));
        if (withSupersededBy) live.add(new TargetColumn("superseded_by", "text", false, false));
        return Map.of("catalog_collections", live);
    }

    @Test
    void aRegistryFileFromBeforeP31WithNoCollectionIdLoadsOnAStoreBeforeAndAfterStep5() {
        for (boolean before : new boolean[] {true, false}) {
            Plan plan = TenantImportPlan.analyze(List.of(new FileTable("catalog_collections", OLD_FILE)), registryTarget(before), TenantExport.RETIRED);
            assertThat(plan.refusals()).as("target before step 5: %s", before).isEmpty();
            assertThat(plan.tables().get("catalog_collections").loads()).isTrue();
            assertThat(plan.tables().get("catalog_collections").defaultedColumns()).as("the id is filled by the import, not read from the file")
                .contains("collection_id");
        }
    }

    @Test
    void aRegistryFileWithItsOwnCollectionIdLoadsToo() {
        List<Column> after = new ArrayList<>(OLD_FILE.stream().filter(c -> !c.name().equals("superseded_by")).toList());
        after.add(new Column("collection_id", "bigint"));
        after.add(new Column("superseded_by_id", "bigint"));
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("catalog_collections", after)), registryTarget(false), TenantExport.RETIRED);
        assertThat(plan.refusals()).isEmpty();
        assertThat(plan.tables().get("catalog_collections").retiredColumns()).as("the file's id is staged for the map and never loaded: the target's sequence draws it")
            .contains("collection_id");
        assertThat(plan.tables().get("catalog_collections").loadColumns()).doesNotContain("collection_id");
    }

    @Test
    void aRegistryFileWithNeitherNameNorIdIsStillRefusedAsLackingAKeyColumn() {
        // the label is what the fill draws an id for: a file without it is refused as it was when the name was the declared key
        List<Column> noName = OLD_FILE.stream().filter(c -> !c.name().equals("name")).toList();
        Plan plan = TenantImportPlan.analyze(List.of(new FileTable("catalog_collections", noName)), registryTarget(false), TenantExport.RETIRED);
        assertThat(plan.refusals()).singleElement().asString().contains("catalog_collections.name").contains("key or reference");
    }
}
