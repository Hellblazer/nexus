// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.CollectionRouteFixture.Resp;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import static dev.nexus.service.CollectionRouteFixture.json;
import static dev.nexus.service.CollectionRouteFixture.label;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P3.5a (nexus-p2m1x.23): what the route boundary ({@code CollectionSelectorFilter}) does beyond the per-route checks of
 * {@link CollectionRoutesByIdTest}: a client cannot hand the delete route an id the boundary did not resolve, an id in a query
 * string keeps the other parameters, and a rename by id answers like a rename by label.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionSelectorFilterTest {

    private static final String DELETE = "/v1/catalog/collections/delete";

    CollectionRouteFixture fx;

    @BeforeAll
    void startAll() throws Exception {
        fx = new CollectionRouteFixture();
    }

    @AfterAll
    void stopAll() {
        if (fx != null) fx.close();
    }

    /** Every test starts unlatched, as the fixture does; the rename tests latch their own store (RDR-229 P4.0 stage B: a rename runs past the latch only). */
    @org.junit.jupiter.api.BeforeEach
    void unlatched() {
        fx.gate3.set(false);
        fx.renameWindow.set(dev.nexus.service.datamove.RenameReadiness.Missing.NAME_KEY_DROP_MOVE);
    }

    private void latch() {
        fx.gate3.set(true);
        fx.renameWindow.set(dev.nexus.service.datamove.RenameReadiness.Missing.NONE);
    }

    /**
     * The delete route reads the id the boundary resolved from a private body field. A client that sends that field itself, plain
     * or with an escaped key (which a byte search would miss), gets it removed: the request is a delete by label, of the label it
     * names, and never of another row.
     */
    @Test
    void aClientSuppliedResolvedIdOnTheDeleteRouteIsIgnored() {
        for (String key : new String[] {"resolved_id", "resolved\\u005fid"}) {
            String target = label("sel-target-" + key.length());
            String other = label("sel-other-" + key.length());
            fx.register(target, other);
            long targetId = fx.idOf(target);
            long otherId = fx.idOf(other);

            Resp r = fx.post(DELETE, "{\"name\":" + json(target) + ",\"" + key + "\":" + otherId + "}");

            assertThat(r.status()).as("key %s: %s", key, r.body()).isEqualTo(200);
            assertThat(r.json().path("collection_id").asLong(-1)).as("the row it deleted is the label's").isEqualTo(targetId);
            assertThat(fx.exists(target)).isFalse();
            assertThat(fx.exists(other)).as("the other collection is untouched").isTrue();
        }
    }

    /**
     * Supersede and rename read the ids the boundary resolved from private body fields ({@code resolved_id}, and a supersede's
     * {@code resolved_successor_id}). A client that sends them gets them removed: the request is by label, and the verb never reads
     * the row of an id the client chose. (Kept, either field would make the verb read another collection's row and refuse 409.)
     */
    @Test
    void aClientSuppliedResolvedIdOnTheSupersedeAndRenameRoutesIsIgnored() {
        latch();
        for (String key : new String[] {"resolved_id", "resolved\\u005fsuccessor\\u005fid", "resolved_successor_id"}) {
            String from = label("sel-strip-from-" + key.length());
            String to = label("sel-strip-to-" + key.length());
            String other = label("sel-strip-other-" + key.length());
            String renamed = label("sel-strip-renamed-" + key.length());
            fx.register(from, to, other);
            long otherId = fx.idOf(other);
            long toId = fx.idOf(to);

            Resp sup = fx.post("/v1/catalog/collections/supersede",
                "{\"name\":" + json(from) + ",\"superseded_by\":" + json(to) + ",\"" + key + "\":" + otherId + "}");
            assertThat(sup.status()).as("supersede, key %s: %s", key, sup.body()).isEqualTo(200);
            assertThat(fx.supersededBy(from)).isEqualTo(to);

            Resp ren = fx.post("/v1/catalog/collections/rename",
                "{\"old_name\":" + json(other) + ",\"new_name\":" + json(renamed) + ",\"" + key + "\":" + fx.idOf(to) + "}");
            assertThat(ren.status()).as("rename, key %s: %s", key, ren.body()).isEqualTo(200);
            // the one-row rename renames the row of the label the request named (other), never the row of the id the client chose (to's)
            assertThat(fx.idOf(renamed)).as("the label's row took the new label").isEqualTo(otherId);
            assertThat(fx.exists(other)).as("no row is left under the old label").isFalse();
            assertThat(fx.idOf(to)).as("the id the client sent names a row the rename did not touch").isEqualTo(toId);
        }
    }

    /** An id in a query string is replaced by the label and the other parameters stay, in the handler's own reading of them. */
    @Test
    void anIdInAQueryStringKeepsTheOtherParameters() {
        String x = label("sel-query");
        fx.register(x);
        long id = fx.idOf(x);
        assertThat(fx.post("/v1/taxonomy/topics/insert",
            "{\"collection\":" + json(x) + ",\"label\":\"p35a-topic\",\"doc_count\":1}").status()).isEqualTo(200);

        Resp byId = fx.get("/v1/taxonomy/topics/resolve?label=p35a-topic&collection_id=" + id);
        Resp byLabel = fx.get("/v1/taxonomy/topics/resolve?label=p35a-topic&collection="
            + java.net.URLEncoder.encode(x, java.nio.charset.StandardCharsets.UTF_8));

        assertThat(byId.status()).as(byId.body()).isEqualTo(200);
        assertThat(byId.body()).as("the same topic by id as by label").isEqualTo(byLabel.body());
    }

    /** A request that names only a label is untouched: the same body reaches the handler and the same answer comes back. */
    @Test
    void aRequestWithOnlyALabelIsAnsweredAsBefore() {
        String x = label("sel-label-only");
        fx.register(x);
        long id = fx.idOf(x);
        Resp r = fx.get("/v1/catalog/collections/get?name=" + java.net.URLEncoder.encode(x, java.nio.charset.StandardCharsets.UTF_8));
        assertThat(r.status()).isEqualTo(200);
        JsonNode j = r.json();
        assertThat(j.path("name").asText()).isEqualTo(x);
        assertThat(j.path("collection_id").asLong()).isEqualTo(id);
    }

    /** A rename by id answers with the renamed row, as a rename by label does. */
    @Test
    void aRenameByIdAnswersWithTheRenamedRow() {
        latch();
        String from = label("sel-ren-from");
        String to = label("sel-ren-to");
        fx.register(from);
        long oldId = fx.idOf(from);
        Resp r = fx.post("/v1/catalog/collections/rename", "{\"collection_id\":" + oldId + ",\"new_name\":" + json(to) + "}");
        assertThat(r.status()).as(r.body()).isEqualTo(200);
        assertThat(r.json().path("name").asText()).isEqualTo(to);
        assertThat(r.json().path("collection_id").asLong(-1)).isEqualTo(fx.idOf(to)).isEqualTo(oldId);
        assertThat(r.json().path("ids_stable").asBoolean(false)).as("the one-row rename keeps the id").isTrue();
    }
}
