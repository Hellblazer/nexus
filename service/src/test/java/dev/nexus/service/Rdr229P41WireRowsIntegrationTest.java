// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * RDR-229 P4.1 A8 (nexus-p2m1x.35), the wire half: the collection rows the engine sends carry the registry's {@code collection_id}
 * and {@code superseded_by_id}, and {@code superseded_by} is derived from {@code superseded_by_id} once gate 3 has latched ('' for a live
 * row, the successor's CURRENT label, and the fixed marker {@code retired_no_successor} for a tombstone with no live successor, linda's
 * Q4 ruling of 2026-12-05). Before the latch the stored text is what it was, so an install that has not stamped yet answers as before.
 *
 * <p>Both stats routes (full and routing), {@code getCollection}, {@code listCollections} and {@code collectionForTuple} are read with the
 * latch down and up, on the same rows. A marker that read as a label would read, to a released client, as a successor that can be looked
 * up; it must read as "not live" only, which is what any non-empty {@code superseded_by} means to every released reader.
 */
class Rdr229P41WireRowsIntegrationTest extends AtomicWriteTestBase {

    private static final String MARKER = "retired_no_successor";

    private final AtomicBoolean latched = new AtomicBoolean();
    private PgVectorRepository vectors;
    private CatalogRepository gated;

    /** One tenant, five registry rows, each holding one chunk so the stats routes list it. */
    private record Rows(String live, String successor, String withSuccessor, String noSuccessor, String dangling,
                        long liveId, long successorId, long withSuccessorId, long noSuccessorId, long danglingId) {}

    private Rows rows;

    @BeforeAll
    void fixtureRows() {
        Embedder none = new Embedder() {
            @Override public List<float[]> embed(List<String> texts) { throw new UnsupportedOperationException("never embeds"); }
            @Override public void close() { }
        };
        vectors = new PgVectorRepository(tenantScope, none, none, latched::get);
        gated = new CatalogRepository(tenantScope, latched::get, RenameGuard.open());
        int n = seq.incrementAndGet();
        String live = "code__p41live" + n + "__minilm-l6-v2-384__v1";
        String successor = "code__p41succ" + n + "__minilm-l6-v2-384__v1";
        String withSuccessor = "code__p41old" + n + "__minilm-l6-v2-384__v1";
        String noSuccessor = "code__p41gone" + n + "__minilm-l6-v2-384__v1";
        String dangling = "code__p41dangle" + n + "__minilm-l6-v2-384__v1";
        tenantScope.withTenant(TENANT, ctx -> {
            for (String c : List.of(live, successor, withSuccessor, noSuccessor, dangling)) {
                PgContainerHelper.insertCollection(ctx, TENANT, c);
                PgContainerHelper.insertChunks(ctx, TENANT, c, List.of(Chash.ofText("p41 " + c).toHex()), List.of("t"),
                    List.of(new float[384]), List.of(Map.of()));
            }
            // A tombstone whose successor exists. Its stored text is stale on purpose: the wire label comes from the id.
            ctx.update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "stale-text-of-a-former-label")
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CollectionIds.idOf(TENANT, successor))
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(withSuccessor)).execute();
            // A tombstone that names no successor: its own id, the text of a dead successor (the R7 shape).
            ctx.update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "code__a-label-that-died__minilm-l6-v2-384__v1")
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CollectionIds.idOf(TENANT, noSuccessor))
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(noSuccessor)).execute();
            return null;
        });
        long liveId = idOf(live);
        long successorId = idOf(successor);
        long withSuccessorId = idOf(withSuccessor);
        long noSuccessorId = idOf(noSuccessor);
        // A tombstone whose successor id names no row (a dangling id): no live successor either.
        long danglingId = idOf(dangling);
        tenantScope.withTenant(TENANT, ctx -> ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "code__never-existed__minilm-l6-v2-384__v1")
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, 9_000_000_000L + n)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(dangling)).execute());
        rows = new Rows(live, successor, withSuccessor, noSuccessor, dangling, liveId, successorId, withSuccessorId, noSuccessorId, danglingId);
    }

    private long idOf(String label) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(label)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private static Map<String, Map<String, Object>> byName(List<Map<String, Object>> list) {
        Map<String, Map<String, Object>> out = new LinkedHashMap<>();
        for (var r : list) out.put((String) r.get("name"), r);
        return out;
    }

    private static long id(Object o) {
        return ((Number) o).longValue();
    }

    // ---- collRow: getCollection, listCollections ----------------------------------------------------------------

    @Test
    void collectionRowsCarryTheirIdAndTheSuccessorIdBeforeAndAfterTheLatch() {
        for (boolean gate : new boolean[] {false, true}) {
            latched.set(gate);
            var list = byName(gated.listCollections(TENANT, null, null));
            var live = gated.getCollection(TENANT, rows.live());
            assertThat(live).as("gate %s: getCollection", gate).isNotNull();
            assertThat(live.containsKey("superseded_by_id")).as("gate %s: the key is always sent, null on a live row", gate).isTrue();
            assertThat(live.get("superseded_by_id")).isNull();
            assertThat(id(live.get("collection_id"))).isEqualTo(rows.liveId());
            assertThat(list.get(rows.live()).containsKey("superseded_by_id")).isTrue();
            assertThat(list.get(rows.live()).get("superseded_by_id")).isNull();
            assertThat(list.get(rows.live()).get("superseded_by")).as("gate %s: a live row's text", gate).isEqualTo("");

            for (var tomb : List.of(gated.getCollection(TENANT, rows.withSuccessor()), list.get(rows.withSuccessor()))) {
                assertThat(id(tomb.get("collection_id"))).isEqualTo(rows.withSuccessorId());
                assertThat(id(tomb.get("superseded_by_id"))).as("gate %s: names its successor by id", gate).isEqualTo(rows.successorId());
            }
            for (var tomb : List.of(gated.getCollection(TENANT, rows.noSuccessor()), list.get(rows.noSuccessor()))) {
                assertThat(id(tomb.get("superseded_by_id"))).as("gate %s: a retired row with no successor names itself", gate)
                    .isEqualTo(rows.noSuccessorId());
            }
        }
    }

    @Test
    void theWireLabelIsDerivedFromTheSuccessorIdOnceGate3Latches() {
        latched.set(false);
        assertThat(gated.getCollection(TENANT, rows.withSuccessor()).get("superseded_by"))
            .as("before the latch: the stored text, as every released engine sent it").isEqualTo("stale-text-of-a-former-label");
        assertThat(gated.getCollection(TENANT, rows.noSuccessor()).get("superseded_by"))
            .isEqualTo("code__a-label-that-died__minilm-l6-v2-384__v1");

        latched.set(true);
        for (var viaGet : List.of(true, false)) {
            Map<String, Object> withSucc = viaGet ? gated.getCollection(TENANT, rows.withSuccessor())
                : byName(gated.listCollections(TENANT, null, null)).get(rows.withSuccessor());
            assertThat(withSucc.get("superseded_by")).as("the successor's current label, found by id").isEqualTo(rows.successor());
            Map<String, Object> noSucc = viaGet ? gated.getCollection(TENANT, rows.noSuccessor())
                : byName(gated.listCollections(TENANT, null, null)).get(rows.noSuccessor());
            assertThat(noSucc.get("superseded_by")).as("no live successor: the fixed marker, never the dead label").isEqualTo(MARKER);
            Map<String, Object> dangling = viaGet ? gated.getCollection(TENANT, rows.dangling())
                : byName(gated.listCollections(TENANT, null, null)).get(rows.dangling());
            assertThat(dangling.get("superseded_by")).as("an id that names no row is no successor").isEqualTo(MARKER);
            Map<String, Object> live = viaGet ? gated.getCollection(TENANT, rows.live())
                : byName(gated.listCollections(TENANT, null, null)).get(rows.live());
            assertThat(live.get("superseded_by")).isEqualTo("");
        }
        // A released client reads any non-empty superseded_by as "not live": the marker is non-empty, the live row's is not.
        assertThat((String) gated.getCollection(TENANT, rows.noSuccessor()).get("superseded_by")).isNotEmpty();
    }

    // ---- the stats routes -------------------------------------------------------------------------------------

    @Test
    void bothStatsRoutesCarryTheIdsAndTheDerivedLabel() {
        for (boolean gate : new boolean[] {false, true}) {
            latched.set(gate);
            for (boolean routing : new boolean[] {false, true}) {
                var list = routing ? vectors.collectionRouting(TENANT, null) : vectors.collectionStats(TENANT, null);
                var by = byName(list);
                String where = "gate " + gate + (routing ? " routing" : " full");
                assertThat(id(by.get(rows.live()).get("collection_id"))).as(where).isEqualTo(rows.liveId());
                assertThat(by.get(rows.live()).containsKey("superseded_by_id")).as(where + ": absent on a live row, as superseded_by is").isFalse();
                assertThat(by.get(rows.live()).containsKey("superseded_by")).isFalse();
                assertThat(id(by.get(rows.withSuccessor()).get("superseded_by_id"))).as(where).isEqualTo(rows.successorId());
                assertThat(id(by.get(rows.noSuccessor()).get("superseded_by_id"))).as(where).isEqualTo(rows.noSuccessorId());
                assertThat(id(by.get(rows.noSuccessor()).get("collection_id"))).isEqualTo(rows.noSuccessorId());
                if (gate) {
                    assertThat(by.get(rows.withSuccessor()).get("superseded_by")).as(where).isEqualTo(rows.successor());
                    assertThat(by.get(rows.noSuccessor()).get("superseded_by")).as(where).isEqualTo(MARKER);
                    assertThat(by.get(rows.dangling()).get("superseded_by")).as(where).isEqualTo(MARKER);
                } else {
                    assertThat(by.get(rows.withSuccessor()).get("superseded_by")).as(where + ": the stored text").isEqualTo("stale-text-of-a-former-label");
                }
            }
        }
    }

    @Test
    void theRoutingLifecycleFilterStillLeavesATombstoneOut() {
        latched.set(true);
        assertThat(byName(vectors.collectionRouting(TENANT, "live")).keySet())
            .contains(rows.live(), rows.successor()).doesNotContain(rows.withSuccessor(), rows.noSuccessor(), rows.dangling());
    }

    // ---- collectionForTuple ----------------------------------------------------------------------------------

    @Test
    void theTupleRowCarriesItsIdsToo() {
        latched.set(true);
        var row = gated.collectionForTuple(TENANT, "code", rows.live().split("__")[1], "minilm-l6-v2-384");
        assertThat(row).isNotNull();
        assertThat(row.containsKey("superseded_by_id")).isTrue();
        assertThat(row.get("superseded_by_id")).isNull();
        assertThat(row.get("superseded_by")).isEqualTo("");
    }

    // ---- A8 fix round -------------------------------------------------------------------------------------------

    /**
     * F1: a tombstone the stamp has not reached (a non-blank {@code superseded_by}, a NULL {@code superseded_by_id}; the rows the
     * {@code superseded_by_id} CHECK is held back for) sends its STORED text from gate 3 too, never the marker and never {@code ''}: with no id there is
     * nothing to derive a successor from, and '' would read as live.
     */
    private static final String CHECK_CHANGELOG = "db/changelog/vectors-068-collection-id-expand.xml";
    private static final String CHECK_CHANGESET = "vectors-068-19";

    @Test
    void aTombstoneWithNoIdYetSendsItsStoredTextAtGate3() {
        int n = seq.incrementAndGet();
        String unstamped = "code__p41unstamped" + n + "__minilm-l6-v2-384__v1";
        String text = "code__p41-its-successor" + n + "__minilm-l6-v2-384__v1";
        tenantScope.withTenant(TENANT, ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, unstamped);
            PgContainerHelper.insertChunks(ctx, TENANT, unstamped, List.of(Chash.ofText("p41 " + unstamped).toHex()), List.of("t"),
                List.of(new float[384]), List.of(Map.of()));
            return null;
        });
        // The superseded_by_id CHECK ties a tombstone to an id on every new write, so the row this test needs (the rows the CHECK is held back
        // for on an install the stamp has not reached) is made with the CHECK off, and the CHECK is put back as it was.
        try (var c = pg.createConnection("")) {
            c.setAutoCommit(true);
            var su = org.jooq.impl.DSL.using(c, org.jooq.SQLDialect.POSTGRES);
            PgContainerHelper.replayChangesetRollback(c, CHECK_CHANGELOG, CHECK_CHANGESET);
            try {
                su.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, text).setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(unstamped)).execute();
                assertWireText(unstamped, text);
            } finally {
                su.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "").setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(unstamped)).execute();
                PgContainerHelper.replayChangeset(c, CHECK_CHANGELOG, CHECK_CHANGESET);
            }
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private void assertWireText(String unstamped, String text) {
        for (boolean gate : new boolean[] {false, true}) {
            latched.set(gate);
            assertThat(gated.getCollection(TENANT, unstamped).get("superseded_by")).as("getCollection, gate " + gate).isEqualTo(text);
            assertThat(byName(vectors.collectionStats(TENANT)).get(unstamped).get("superseded_by")).as("stats, gate " + gate).isEqualTo(text);
            assertThat(gated.getCollection(TENANT, unstamped).get("superseded_by_id")).as("no id to send").isNull();
        }
    }

    /** The marker is the wire's word for "retired, no successor": a collection may not be registered under it (a user label, a NEW row). */
    @Test
    void aCollectionCannotBeRegisteredUnderTheNoSuccessorMarker() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", MARKER);
        m.put("content_type", "code");
        m.put("owner_id", "p41");
        m.put("embedding_model", "minilm-l6-v2-384");
        m.put("model_version", "v1");
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> gated.upsertCollection(TENANT, m, true))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("reserved");
        int written = tenantScope.withTenant(TENANT, ctx -> ctx.fetchCount(CATALOG_COLLECTIONS,
            CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(MARKER))));
        assertThat(written).as("nothing was written").isZero();
    }
}
