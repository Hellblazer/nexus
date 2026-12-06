// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.AtomicWriteTestBase;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.HashMap;
import java.util.Map;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A3a (nexus-p2m1x.35): {@link CatalogRepository#upsertCollection} and the two collection imports on the head schema while the registry still has
 * {@code superseded_by} ({@link RegistryIdOnly#now} false): the INSERT and the revive arm write the text and the id, as before the switch. The id-only
 * write is {@link Rdr229P41UpsertCollectionPostDropTest}'s (the column is gone there).
 */
class Rdr229P41UpsertCollectionWritersTest extends AtomicWriteTestBase {

    private static final String MODEL = "minilm-l6-v2-384";

    @BeforeAll
    void forget() {
        RegistryIdOnly.forgetForTests();
    }

    private <T> T su(Function<DSLContext, T> body) throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return body.apply(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    private static Map<String, Object> body(String name, String owner) {
        Map<String, Object> m = new HashMap<>();
        m.put("name", name);
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    private record Succ(String text, Long id) { }

    private Succ succ(String name) throws Exception {
        return su(ctx -> {
            var r = ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
                .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne();
            return new Succ(r.value1(), r.value2());
        });
    }

    @Test
    void beforeTheSwitch_theAnswerIsFalse() {
        assertThat(tenantScope.withTenant(TENANT, RegistryIdOnly::now)).isFalse();
    }

    @Test
    void aNewRow_isInsertedLive_withTheTextAndNoId() throws Exception {
        String name = "knowledge__a3an" + seq.incrementAndGet() + "__" + MODEL + "__v1";
        repo.upsertCollection(TENANT, body(name, "a3a-new-owner"));
        assertThat(succ(name)).isEqualTo(new Succ("", null));
    }

    @Test
    void aTombstone_isRevivedByClearingBothColumns() throws Exception {
        String name = "knowledge__a3av" + seq.incrementAndGet() + "__" + MODEL + "__v1";
        repo.upsertCollection(TENANT, body(name, "a3a-rev-owner"));
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "gone-" + name)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, DSL.field(DSL.name("collection_id"), Long.class))
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).execute());
        assertThat(succ(name).text()).startsWith("gone-");

        repo.upsertCollection(TENANT, body(name, "a3a-rev-owner"));

        assertThat(succ(name)).as("the text and the id are both cleared").isEqualTo(new Succ("", null));
    }

    @Test
    void anImportedTombstone_writesTheTextAndTheSuccessorsId() throws Exception {
        String live = "knowledge__a3il" + seq.incrementAndGet() + "__" + MODEL + "__v1";
        String one = "knowledge__a3io" + seq.incrementAndGet() + "__" + MODEL + "__v1";
        String many = "knowledge__a3ib" + seq.incrementAndGet() + "__" + MODEL + "__v1";
        repo.upsertCollection(TENANT, body(live, "a3a-imp-owner"));
        var t1 = body(one, "a3a-imp-owner");
        t1.put("superseded_by", live);
        repo.importCollection(TENANT, t1);
        var t2 = body(many, "a3a-imp-owner");
        t2.put("superseded_by", live);
        repo.importCollectionsBatchReport(TENANT, java.util.List.of(t2));
        Long liveId = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(live)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        assertThat(succ(one)).isEqualTo(new Succ(live, liveId));
        assertThat(succ(many)).isEqualTo(new Succ(live, liveId));
    }
}
