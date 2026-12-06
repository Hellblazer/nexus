// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.TenantExport.Column;
import org.junit.jupiter.api.Test;

import java.util.List;

/**
 * RDR-229 P4.1 step 4 (Phase E, nexus-p2m1x.35): {@link RestoreIdFill#idTwin} answers for the excluded tables too. {@code canary_query_ring} is
 * operational and never exported, yet its declared key names {@code collection} and becomes {@code (tenant_id, collection_id, vector_digest)} at
 * step 4; {@link TenantExport#keyedFor} swaps a key column for its twin only where {@code idTwin} knows the pair, so an idTwin read over the
 * exportable tables alone leaves that key naming a column the changeset has dropped.
 */
class RestoreIdFillIdTwinTest {

    @Test
    void anExcludedTablesNameColumnHasItsIdTwin() {
        assertThat(TenantExport.exportable("canary_query_ring")).as("non-vacuity: canary_query_ring is an excluded (never exported) table").isEmpty();
        assertThat(RestoreIdFill.idTwin("canary_query_ring", "collection")).as("the expand's list pairs it").contains("collection_id");
        assertThat(RestoreIdFill.idTwin("chash_remap", "source_collection")).as("an excluded table with two name columns").contains("source_collection_id");
        assertThat(RestoreIdFill.idTwin("chash_remap", "target_collection")).contains("target_collection_id");
        assertThat(RestoreIdFill.idTwin("canary_query_ring", "vector_digest")).as("a column the list does not pair has none").isEmpty();
    }

    @Test
    void theCanaryRingsDeclaredKeyBecomesItsIdKeyOnAStoreWithoutTheNameColumn() {
        var declared = TenantExport.entry("canary_query_ring").orElseThrow();
        assertThat(declared.primaryKey()).extracting(Column::name).as("non-vacuity: the declared key names the collection by name")
            .contains("collection");
        List<String> idOnly = List.of("tenant_id", "collection_id", "vector_digest", "embedding_model", "added_at");
        assertThat(TenantExport.keyedFor(declared, idOnly).primaryKey()).extracting(Column::name)
            .containsExactly("tenant_id", "collection_id", "vector_digest");
        List<String> before = declared.primaryKey().stream().map(Column::name).toList();
        assertThat(TenantExport.keyedFor(declared, before).primaryKey()).extracting(Column::name)
            .as("a store that still has the name column keys as declared").containsExactlyElementsOf(before);
    }
}
