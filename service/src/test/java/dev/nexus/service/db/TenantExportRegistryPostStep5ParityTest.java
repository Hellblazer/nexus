// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.db.TenantExportRegistryParityTest.primaryKeyMismatches;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.P41RealDrop;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.TenantExport.Column;
import dev.nexus.service.db.TenantExport.ExportTable;
import dev.nexus.service.db.TenantExportRegistryParityTest.LiveTable;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 Q5 (nexus-p2m1x.35.6): the export registry's key parity on the schema P4.1 step 5 leaves, split from {@link TenantExportRegistryParityTest} (its line
 * cap). The booted store has not run step 5: its registry is keyed on the name, and the declared key is the UNIQUE beside it, which that class checks. Here the store is
 * the real drop move's on_complete plus the fixture's POST5 shape (every name column and {@code superseded_by} gone, the registry keyed on
 * {@code (tenant_id, collection_id)}), and the declared key is the live primary key, strictly, except for the chunk family's keyless {@code chunks}, read on its id UNIQUE.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TenantExportRegistryPostStep5ParityTest {

    PostgreSQLContainer<?> pg;
    Map<String, LiveTable> post5;

    @BeforeAll
    void shapeAndRead() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            P41RealDrop.apply(su);
            Rdr229PostDropSchemaFixture.applyShapeOnly(Rdr229PostDropSchemaFixture.Shape.POST5, su);
        }
        try (Connection su = pg.createConnection("")) {
            post5 = TenantExportRegistryParityTest.readLiveRlsTables(DSL.using(su, SQLDialect.POSTGRES));
        }
    }

    @AfterAll
    void stop() {
        if (pg != null) pg.stop();
    }

    @Test
    void theRegistryIsKeyedOnTheIdOnTheStoreStep5LeavesAndTheExportReadsTheDeclaredKey() {
        LiveTable registry = post5.get("catalog_collections");
        assertThat(registry.primaryKey()).as("non-vacuity: step 5 moved the registry's primary key").containsExactly("tenant_id", "collection_id");
        assertThat(registry.columns()).as("non-vacuity: superseded_by is gone with step 5").doesNotContainKey("superseded_by");
        ExportTable declared = TenantExport.entry("catalog_collections").orElseThrow();
        assertThat(TenantExport.keyedFor(declared, registry.columns().keySet())).as("no re-key: the declared key is the live key").isSameAs(declared);
    }

    @Test
    void onTheStoreStep5LeavesEveryEntryIsKeyedOnItsLivePrimaryKeyExceptChunksOnItsIdUnique() {
        assertThat(primaryKeyMismatches(post5, TenantExport.TABLES)).isEmpty();
        assertThat(TenantExportRegistryParityTest.uniqueStandIns(post5, TenantExport.TABLES)).as("the tables read on a live UNIQUE, not the primary key: the registry is not among them")
            .containsOnlyKeys("chunks");
        Map<String, List<String>> keyed = new TreeMap<>();
        for (ExportTable t : TenantExport.TABLES) {
            LiveTable live = post5.get(t.name());
            if (live != null) keyed.put(t.name(), TenantExport.keyedFor(t, live.columns().keySet()).primaryKey().stream().map(Column::name).toList());
        }
        assertThat(keyed).as("non-vacuity: the entries examined").hasSizeGreaterThan(40);
        assertThat(keyed.get("catalog_collections")).containsExactly("tenant_id", "collection_id");
    }
}
