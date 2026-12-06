// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.vectors.ReaperRepository;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35), the reaper's registry reads on a store where a tombstone and a live row share a label
 * ({@link SharedLabelTestBase}). A retire never changes {@code lifecycle_state}, so the tombstone of a label still says {@code live}:
 *
 * <ul>
 *   <li>{@code ReaperRepository.lifecycleStates}: the state of the label is its live holder's;</li>
 *   <li>{@code ReaperRepository.clientMovedOrigins}: an origin is listed only while its live holder is in state {@code live}.</li>
 * </ul>
 */
class A5SharedLabelReaperTest extends SharedLabelTestBase {

    @BeforeAll
    void theChunkManifestKeyGoes() throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            PgContainerHelper.dropCatalogChunksFk(c);
        }
    }

    private ReaperRepository reaper() {
        return new ReaperRepository(tenantScope, () -> true);
    }

    private void setState(long id, String state) throws Exception {
        su(d -> d.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, state)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());
    }

    @Test
    void lifecycleStatesAnswersTheLiveHoldersStateOfASharedLabel() throws Exception {
        Shared s = sharedLabel("a5lc", "a5lc-owner-t", "a5lc-owner-l");
        setState(s.liveId(), "dormant");

        assertThat(reaper().lifecycleStates(TENANT)).containsEntry(s.label(), "dormant");
    }

    @Test
    void anOriginWhoseLiveHolderIsNotLiveIsNotListedForClientExpiry() throws Exception {
        Shared notLive = sharedLabel("a5co-nl", "a5co-owner-t1", "a5co-owner-l1");
        setState(notLive.liveId(), "dormant");   // the tombstone still says live
        Shared live = sharedLabel("a5co-lv", "a5co-owner-t2", "a5co-owner-l2");   // control: a live holder lists
        String q = "quarantine-" + label("a5co-q");
        registerCollection(q);
        su(d -> {
            PgContainerHelper.insertChunks(d, TENANT, q,
                List.of(dev.nexus.service.db.Chash.ofText("a5co 1 " + notLive.label()).toHex(),
                    dev.nexus.service.db.Chash.ofText("a5co 2 " + live.label()).toHex()),
                List.of("a5co 1", "a5co 2"), List.of(new float[384], new float[384]),
                List.of(Map.<String, Object>of("origin_collection", notLive.label()),
                    Map.<String, Object>of("origin_collection", live.label())));
            return null;
        });

        assertThat(reaper().clientMovedOrigins(TENANT, q, "knowledge", 20_000))
            .as("only the origin whose live holder is live; the retired row's state is not the label's")
            .containsExactly(live.label());
    }
}
