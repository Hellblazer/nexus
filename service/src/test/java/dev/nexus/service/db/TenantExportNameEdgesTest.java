// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.TenantExport.ExportTable;
import dev.nexus.service.db.TenantExport.Reference;
import org.junit.jupiter.api.Test;

import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 restore-ids (nexus-p2m1x.35), the A5 census's label-keyed foreign-key edges of the export registry (T2 nexus/rdr229-p41-a5-label-census-2026-12-06): every
 * entry that still declares a foreign key to {@code catalog_collections (tenant_id, name...)}, and why each is safe to keep declared once labels can be shared (after step 5 a
 * tombstone carries its live row's label). No database. The set is pinned, so an edge added or removed fails here until its reason is written or dropped.
 *
 * <p>Why none of them is read, in one place. The EXPORT reads an entry's key through {@link TenantExport#keyedFor} (the id key where a name is gone, and the registry's declared id key on every store, before
 * step 5 on the UNIQUE beside its name key) and its columns from the live table; it never reads a reference. The IMPORT reads references in six places, and none can act on a name edge to the registry:
 * {@code TenantImportPlan} (the parent-missing check and the key/reference columns the file must carry) acts only on a parent with a reassigned id (the registry has none) and
 * on columns the TARGET has (a dropped name column is never demanded); its skip propagation and {@code TenantImportLoad}'s act on the parent table's name, the same for the id
 * edge; {@code TenantImportLoad}'s id remap needs {@code parent.reassignedId()} and so skips the registry; {@code TenantImportStaging}'s soft-parent scan reads soft rules only.
 * {@link TenantExport#loadOrderViolations} reads the parent's position, which a name and an id edge to the same table share. Every collection id of a row goes through
 * {@code CollectionIdMap} (the registry stage's (file id, drawn id) pairs), never through a label: the shared-label round trip of
 * {@code Rdr229P41Step4SharedLabelRestoreTest} places each child of a live row and a tombstone of one label on its own new id.
 */
class TenantExportNameEdgesTest {

    private static final String KEPT = "kept declared: the head store still has this foreign key, so the parity check on it requires the entry to declare it; "
        + "nothing on the export or import side reads it (class doc)";

    /** edge ({@code table(columns)}) to why it stays. */
    private static final Map<String, String> EDGES = Map.of(
        "chunks(tenant_id,collection,embedding_model)", KEPT + "; chunks round-trips by id in the shared-label test",
        "document_aspects(tenant_id,collection)", KEPT + "; document_aspects round-trips by id in the shared-label test",
        "document_highlights(tenant_id,collection)", KEPT + "; document_highlights round-trips by id in the shared-label test",
        "topics(tenant_id,collection)", KEPT + "; topics round-trips by id in the shared-label test",
        "topic_assignments(tenant_id,source_collection)", KEPT + "; topic_assignments round-trips by id in the shared-label test",
        "taxonomy_meta(tenant_id,collection)", KEPT + "; taxonomy_meta round-trips by id in the shared-label test",
        "canary_query_ring(tenant_id,collection,embedding_model)", "kept declared: canary_query_ring is an excluded (operational) table, never exported or restored, so no side reads its edge");

    @Test
    void everyLabelKeyedForeignKeyEdgeToTheRegistryIsNamedWithItsReason() {
        Map<String, String> found = new TreeMap<>();
        for (ExportTable t : TenantExport.TABLES) {
            for (Reference r : t.references()) {
                if (r.foreignKey() && "catalog_collections".equals(r.parentName()) && r.parentColumns().contains("name")) {
                    found.put(t.name() + "(" + String.join(",", r.columns()) + ")", "");
                }
            }
        }
        assertThat(found.keySet()).as("non-vacuity and completeness: the label-keyed edges the registry declares").isEqualTo(new TreeMap<>(EDGES).keySet());
        EDGES.forEach((edge, reason) -> assertThat(reason).as(edge).hasSizeGreaterThan(40));
    }

    @Test
    void theLoadOrderIsTheSameForTheNameAndTheIdEdgeToTheRegistry() {
        // the one place a reference decides something at the table level: both edges name the registry, which loads first
        assertThat(TenantExport.loadOrderViolations(TenantExport.TABLES)).isEmpty();
    }
}
