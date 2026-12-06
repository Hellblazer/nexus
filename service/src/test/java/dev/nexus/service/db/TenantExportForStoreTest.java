// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.TenantExport.ExportTable;
import dev.nexus.service.db.TenantExport.Reference;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

/**
 * RDR-229 P4.1 Phase E restore-ids (nexus-p2m1x.35): {@link TenantExport#forStore} reads a registry entry as the store has it. No database: the live
 * columns are given, and the entries are the real ones of {@link TenantExport#TABLES}.
 */
class TenantExportForStoreTest {

    private static ExportTable entry(String name) {
        return TenantExport.TABLES.stream().filter(t -> t.name().equals(name)).findFirst().orElseThrow();
    }

    private static List<String> columnsOf(ExportTable t) {
        List<String> out = new ArrayList<>(t.namedColumns());
        out.add("tenant_id");
        return out;
    }

    private static boolean namesColumn(ExportTable t, String column) {
        return t.references().stream().anyMatch(r -> r.columns().contains(column));
    }

    @Test
    void whereTheNameColumnIsGoneAndItsIdTwinIsLiveTheEntryNamesTheIdAndNoNameForeignKey() {
        for (String name : List.of("document_aspects", "document_highlights", "topics", "taxonomy_meta")) {
            ExportTable declared = entry(name);
            assertThat(namesColumn(declared, "collection")).as("non-vacuity: %s declares the name foreign key", name).isTrue();
            List<String> live = new ArrayList<>(columnsOf(declared));
            live.remove("collection");
            live.add("collection_id");
            ExportTable shaped = TenantExport.forStore(declared, live);
            assertThat(namesColumn(shaped, "collection")).as("%s: no reference on the gone name column", name).isFalse();
            assertThat(shaped.references()).as("%s: the id foreign key stays", name)
                .anySatisfy(r -> assertThat(r.columns()).contains("collection_id"));
            assertThat(shaped.namedColumns()).as("%s: nothing names a column the store lacks", name).allMatch(live::contains);
        }
    }

    @Test
    void aStoreThatStillHasTheNameColumnKeepsTheEntryAsDeclared() {
        ExportTable declared = entry("topics");
        List<String> live = new ArrayList<>(columnsOf(declared));
        live.add("collection_id");
        assertThat(live).contains("collection");
        assertThat(TenantExport.forStore(declared, live)).as("name live: every reference stays").isSameAs(declared);
    }

    @Test
    void aNameColumnWhoseIdTwinIsNotLiveStaysNamedSoTheParityCheckStillFindsIt() {
        ExportTable declared = entry("topics");
        List<String> live = new ArrayList<>(columnsOf(declared));
        live.remove("collection");
        live.remove("collection_id");
        assertThat(live).doesNotContain("collection_id");
        assertThat(namesColumn(TenantExport.forStore(declared, live), "collection")).as("no id twin to name instead: the gap stays visible").isTrue();
    }

    @Test
    void aColumnThatIsNotAP41NameColumnStaysNamedWhenItIsGone() {
        ExportTable declared = entry("topics");
        List<String> live = new ArrayList<>(columnsOf(declared));
        live.remove("parent_id");
        live.remove("collection");
        live.add("collection_id");
        ExportTable shaped = TenantExport.forStore(declared, live);
        assertThat(shaped.references().stream().filter(r -> r.columns().contains("parent_id")).count()).as("parent_id is not retired by P4.1: its reference stays").isEqualTo(1);
    }

    @Test
    void everyEntryDeclaringANameReferenceTheStoreLacksNamesItsIdTwinInsteadOnAnIdOnlyStore() {
        // an id-only store: every P4.1 name column gone, every id twin live
        Set<String> names = new TreeSet<>();
        TenantExport.RETIRED.stream().filter(TenantExport::retiredByP41).forEach(r -> names.add(r.table() + "." + r.column()));
        int checked = 0;
        for (ExportTable declared : TenantExport.TABLES) {
            List<String> live = new ArrayList<>(columnsOf(declared));
            live.removeIf(c -> names.contains(declared.name() + "." + c));
            for (String n : names) {
                if (!n.startsWith(declared.name() + ".")) continue;
                String column = n.substring(declared.name().length() + 1);
                RestoreIdFill.idTwin(declared.name(), column).ifPresent(live::add);
            }
            ExportTable shaped = TenantExport.forStore(declared, live);
            for (Reference r : shaped.references()) {
                for (String c : r.columns()) {
                    assertThat(names).as("%s: %s is a name column the id-only store lacks", declared.name(), c).doesNotContain(declared.name() + "." + c);
                }
            }
            if (!shaped.equals(declared)) checked++;
        }
        assertThat(checked).as("non-vacuity: entries that changed").isGreaterThanOrEqualTo(5);
    }
}
