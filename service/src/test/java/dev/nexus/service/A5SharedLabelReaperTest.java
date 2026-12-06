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

    /** A quarantine collection holding one client-moved row per origin label (tagged only with the label, as a client's move writes it). */
    private String quarantineOf(String tag, String... origins) throws Exception {
        String q = "quarantine-" + label(tag);
        registerCollection(q);
        List<String> hexes = new java.util.ArrayList<>();
        List<Map<String, Object>> metas = new java.util.ArrayList<>();
        for (String o : origins) {
            hexes.add(dev.nexus.service.db.Chash.ofText(tag + " " + o).toHex());
            metas.add(Map.<String, Object>of("origin_collection", o));
        }
        su(d -> {
            PgContainerHelper.insertChunks(d, TENANT, q, hexes, hexes.stream().map(h -> "row " + h.substring(0, 6)).toList(),
                hexes.stream().map(h -> new float[384]).toList(), metas);
            return null;
        });
        return q;
    }

    /**
     * The live row's state is set BEFORE the tombstone is built, so the tombstone is the physically last tuple: a read that keeps the last row per label
     * (the put of every row of the tenant) keeps the tombstone's "live", which is what this fails on.
     */
    @Test
    void lifecycleStatesAnswersTheLiveHoldersStateOfASharedLabel() throws Exception {
        Shared s = sharedLabel("a5lc", "a5lc-owner-t", "a5lc-owner-l", "dormant");

        assertThat(reaper().lifecycleStates(TENANT)).containsEntry(s.label(), "dormant");
    }

    @Test
    void anOriginWhoseLiveHolderIsNotLiveIsNotListedForClientExpiry() throws Exception {
        Shared notLive = sharedLabel("a5co-nl", "a5co-owner-t1", "a5co-owner-l1", "dormant");   // the tombstone still says live
        Shared live = sharedLabel("a5co-lv", "a5co-owner-t2", "a5co-owner-l2");   // control: a live holder lists
        String q = quarantineOf("a5co-q", notLive.label(), live.label());

        assertThat(reaper().clientMovedOrigins(TENANT, q, "knowledge", 20_000))
            .as("only the origin whose live holder is live; the retired row's state is not the label's")
            .containsExactly(live.label());
    }

    /**
     * An origin whose only row is a tombstone (a collection superseded and not re-registered) is still listed, as before step 5: the engine's expiry
     * function still accepts it, and its quarantined rows must expire. The retire does not change lifecycle_state, so the tombstone says "live".
     */
    @Test
    void anOriginHeldOnlyByATombstoneIsStillListedForClientExpiry() throws Exception {
        String origin = label("a5co-to");
        retire(registerLive(origin, "a5co-owner-only"));
        String q = quarantineOf("a5co-tq", origin);

        assertThat(reaper().clientMovedOrigins(TENANT, q, "knowledge", 20_000))
            .as("a retired origin with no live holder keeps its quarantined rows expiring")
            .containsExactly(origin);
    }
}
