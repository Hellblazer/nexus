// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.SharedLabelTestBase;
import dev.nexus.service.datamove.Gate3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35), D3: {@code TaxonomyAnalytics.detectHubsData} counted the collections a hub is projected from by label, so a
 * tombstone and a live row that bear one label were one source: the label resolved to the live holder's discover stamp, which stood for both, so
 * the tombstone, a collection the hub is projected from and never discovered, was not counted. {@code df} counts the two by id; the staleness counts now do too.
 */
class A5SharedLabelTaxonomyTest extends SharedLabelTestBase {

    private static final String TS = "2026-01-01T00:00:00Z";

    private long idOf(String name) throws Exception {
        return su(d -> d.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    @Test
    void aHubProjectedFromATombstoneAndTheLiveHolderOfOneLabelCountsTheUndiscoveredOne() throws Exception {
        String l = label("a5tx-l"), m = label("a5tx-m"), hub = label("a5tx-hub");
        registerCollection(l);
        registerCollection(m);
        registerCollection(hub);
        String d1 = Chash.ofText("a5tx d1 " + seq.incrementAndGet()).toHex();
        String d2 = Chash.ofText("a5tx d2 " + seq.incrementAndGet()).toHex();
        su(d -> {
            PgContainerHelper.insertChunks(d, TENANT, l, List.of(d1), List.of("one"), List.of(new float[384]), List.of(Map.<String, Object>of()));
            PgContainerHelper.insertChunks(d, TENANT, m, List.of(d2), List.of("two"), List.of(new float[384]), List.of(Map.<String, Object>of()));
            return null;
        });
        CollectionRegistry.shared().evictTenant(TENANT);
        var tax = new TaxonomyRepository(tenantScope, Gate3.never());
        long topic = tax.insertTopic(TENANT, "a5tx-topic", null, hub, 0, TS, "t");
        tax.assignTopic(TENANT, d1, topic, "projection", 0.9, l, TS);
        tax.assignTopic(TENANT, d2, topic, "projection", 0.7, m, TS);
        // only M's row, the one that is to hold L, is discovered (written as the writer does, by id: the registry-by-label upsert of
        // recordDiscoverCount needs the step-4 key, which this schema does not have yet)
        long discovered = idOf(m);
        su(d -> d.insertInto(TAXONOMY_META).set(TAXONOMY_META.TENANT_ID, TENANT).set(TAXONOMY_META.COLLECTION_ID, discovered)
            .set(TAXONOMY_META.LAST_DISCOVER_DOC_COUNT, 5).set(TAXONOMY_META.LAST_DISCOVER_AT, java.time.OffsetDateTime.parse(TS)).execute());

        // M's row takes the label L as its live holder; the row that held L is its tombstone
        long was = idOf(l), now = idOf(m);
        retire(was);
        su(d -> d.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, l)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(now)).execute());
        CollectionRegistry.shared().evictTenant(TENANT);

        var hubs = tax.detectHubsData(TENANT, 2);

        assertThat(hubs).hasSize(1);
        assertThat(hubs.get(0)).containsEntry("df", 2)
            .as("two collections feed the hub, and the one that held L before (now its tombstone) was never discovered")
            .containsEntry("never_discovered_count", 1).containsEntry("is_stale", true);
    }
}
