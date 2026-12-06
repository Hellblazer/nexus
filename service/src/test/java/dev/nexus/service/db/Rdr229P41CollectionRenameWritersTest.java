// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.AtomicWriteTestBase;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.Gate3;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): {@link CollectionRename#retireAndRegister}, the name-path rename's retire, insert and revive, on a head-schema store
 * before the latch (both columns are written, the label equal to the registry's label of the id) and with the latch row and the CHECK gone (the id
 * alone; the text column is left as it was). A rename there and back is the revive: the retired X is revived by the second rename, whose WHERE
 * and whose live-target check go by the id when the text is no longer written.
 *
 * <p>The name path runs before the latch in production, so the id-only arm is the one a rename takes once the column is gone; the class calls the
 * step directly, as its other tests do. This file is the CollectionRename commit's own, kept apart so it can be dropped with {@code CollectionRename}.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41CollectionRenameWritersTest extends AtomicWriteTestBase {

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

    private String label(String tag) {
        return "knowledge__" + tag + seq.incrementAndGet() + "__" + MODEL + "__v1";
    }

    private long live(String name) throws Exception {
        su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "own-" + seq.incrementAndGet())
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
            return null;
        });
        return idOf(name);
    }

    private long idOf(String name) throws Exception {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private record Succ(String text, Long id) { }

    private Succ succ(String name) throws Exception {
        return su(ctx -> {
            var r = ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne();
            return new Succ(r.value1(), r.value2());
        });
    }

    private void rename(String from, String to, Gate3 gate3) {
        Field<String> contentType = CATALOG_COLLECTIONS.CONTENT_TYPE;
        Field<String> owner = CATALOG_COLLECTIONS.OWNER_ID;
        tenantScope.withTenant(TENANT, ctx -> {
            CollectionRename.retireAndRegister(ctx, TENANT, from, to, null, contentType, owner, new LinkedHashMap<>(), new String[5], gate3);
            return null;
        });
    }

    /** x to y, then y back to x (the revive of the retired x): the rows after each leg. */
    private void thereAndBack(Gate3 gate3, boolean idOnly) throws Exception {
        String x = label("rn-x"), y = label("rn-y");
        long xId = live(x);

        rename(x, y, gate3);
        long yId = idOf(y);
        assertThat(yId).as("y is a new row").isNotEqualTo(xId);
        assertThat(succ(x)).as("x retired by y's id" + (idOnly ? ", no text" : ", with y's label"))
            .isEqualTo(new Succ(idOnly ? "" : y, yId));
        assertThat(succ(y)).as("y is live").isEqualTo(new Succ("", null));

        rename(y, x, gate3);
        assertThat(idOf(x)).as("x is revived, keeping its id").isEqualTo(xId);
        assertThat(succ(x)).as("x is live again").isEqualTo(new Succ("", null));
        assertThat(succ(y).id()).as("y is retired by x's id").isEqualTo(xId);
    }

    @Test
    @Order(1)
    void beforeTheLatch_theRenameWritesTheLabelAndTheId() throws Exception {
        thereAndBack(Gate3.never(), false);
    }

    @Test
    @Order(2)
    void withTheLatchRowAndTheCheckGone_theRenameWritesTheIdAlone() throws Exception {
        su(ctx -> {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
            return null;
        });
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, CompletionCheck.SUPERSEDED_BY_CHECK);
        }
        assertThat(tenantScope.withTenant(TENANT, RegistryIdOnly::now)).isTrue();

        thereAndBack(() -> true, true);
    }
}
