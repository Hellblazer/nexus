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
import org.jooq.ExecuteContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.DefaultExecuteListener;
import org.jooq.impl.DefaultExecuteListenerProvider;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35, linda's ruling: no trigger for this column): the writers of {@code catalog_collections.superseded_by} on a head-schema
 * store, in the three states {@link RegistryIdOnly} tells apart. The states move one way, so the tests run in order:
 * <ol>
 *   <li>before the latch: every writer sets the label and the id, and the label is the registry's label of the id;</li>
 *   <li>the latch row there and the registry CHECK still standing: the same (the CHECK refuses an id without its label);</li>
 *   <li>the latch row there and the CHECK gone (the state step 5 leaves just before the column drops): every writer sets the id alone and leaves the
 *       text column as it was, and the reads that drove a write by label (the one-row rename's tombstone repoint, the repoint by name) work by id.</li>
 * </ol>
 * The registry's own reads still name the column here; the POST5 shape, where it is gone, is {@link Rdr229P41RegistryWritersPostDropTest}'s.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41RegistryWritersTest extends AtomicWriteTestBase {

    private static final String MODEL = "minilm-l6-v2-384";
    private static final Gate3 NEVER = Gate3.never();
    private static final Gate3 LATCHED = () -> true;

    @BeforeAll
    void forget() {
        RegistryIdOnly.forgetForTests();
    }

    // ---- fixtures ------------------------------------------------------------------------------------------------

    private <T> T su(Function<DSLContext, T> body) throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return body.apply(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    private <T> T inTenant(Function<DSLContext, T> body) {
        return tenantScope.withTenant(TENANT, body::apply);
    }

    private String label(String tag) {
        return "knowledge__" + tag + seq.incrementAndGet() + "__" + MODEL + "__v1";
    }

    /** A live registry row (its own owner, so no two share a tuple). */
    private long live(String name) throws Exception {
        return su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "own-" + seq.incrementAndGet())
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
            return idOf(ctx, name);
        });
    }

    /** A tombstone: {@code name}, naming {@code text} and carrying {@code id} as its successor. */
    private long tombstone(String name, String text, Long id) throws Exception {
        long own = live(name);
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, text)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id == null ? own : id)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(own)).execute());
        return own;
    }

    private static long idOf(DSLContext ctx, String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private record Succ(String text, Long id) { }

    private Succ succ(long collectionId) throws Exception {
        return su(ctx -> {
            var r = ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionId)).fetchOne();
            return new Succ(r.value1(), r.value2());
        });
    }

    private String nameOf(long collectionId) throws Exception {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionId)).fetchOne(CATALOG_COLLECTIONS.NAME));
    }

    // ---- the writers, one method each, run in every state --------------------------------------------------------

    /** The retire: x is superseded by y (casSupersede). */
    private void supersede(Gate3 gate3, boolean idOnly) throws Exception {
        String x = label("ss-x"), y = label("ss-y");
        long xId = live(x), yId = live(y);
        int n = inTenant(ctx -> CollectionTombstones.supersede(ctx, TENANT, x, y, yId, gate3));
        assertThat(n).as("x is retired").isEqualTo(1);
        Succ s = succ(xId);
        assertThat(s.id()).as("the successor's id").isEqualTo(yId);
        assertThat(s.text()).as(idOnly ? "the text column is not written" : "the text is the registry's label of the id").isEqualTo(idOnly ? "" : nameOf(yId));
    }

    /** An import stamps the tombstone of a row just inserted live (stampTombstone). */
    private void stampTombstone(boolean idOnly) throws Exception {
        String x = label("st-x"), y = label("st-y");
        long xId = live(x), yId = live(y);
        inTenant(ctx -> {
            CollectionTombstones.stampTombstone(ctx, TENANT, x, y);
            return null;
        });
        Succ s = succ(xId);
        assertThat(s.id()).as("the successor's id").isEqualTo(yId);
        assertThat(s.text()).as(idOnly ? "the text column is not written" : "the text is the registry's label of the id").isEqualTo(idOnly ? "" : nameOf(yId));
    }

    /** The tombstones that named f's id name g's (repointTombstones, by id). */
    private void repointTombstones(boolean idOnly) throws Exception {
        String f = label("rp-f"), g = label("rp-g");
        long fId = live(f), gId = live(g);
        long t = tombstone(label("rp-t"), f, fId);
        int n = inTenant(ctx -> CollectionTombstones.repointTombstones(ctx, TENANT, fId, gId));
        assertThat(n).isEqualTo(1);
        Succ s = succ(t);
        assertThat(s.id()).as("the new successor's id").isEqualTo(gId);
        assertThat(s.text()).as(idOnly ? "the text column is not written" : "the text is the registry's label of the new id").isEqualTo(idOnly ? f : g);
    }

    /** A tombstone whose successor was deleted and whose label a new row takes (repointTombstonesNaming, by label). */
    private void repointNaming(boolean idOnly) throws Exception {
        String y = label("rn-y");
        long yId = live(y);
        long t = tombstone(label("rn-t"), y, null);   // names y, carries its own id: "retired, no successor"
        int moved = inTenant(ctx -> CollectionTombstones.repointTombstonesNaming(ctx, TENANT, List.of(y)));
        if (idOnly) {
            assertThat(moved).as("no label is stored to name a tombstone by").isZero();
            assertThat(succ(t).id()).as("the tombstone keeps its id").isEqualTo(t);
        } else {
            assertThat(moved).isEqualTo(1);
            assertThat(succ(t).id()).as("the tombstone took the registered row's id").isEqualTo(yId);
        }
    }

    /** x is renamed to n by the one-row rename; a tombstone's id is x's already, its text names x (CollectionOneRowRename.apply). */
    private void oneRowRename(Gate3 gate3, boolean idOnly) throws Exception {
        String x = label("or-x"), n = label("or-n");
        long xId = live(x);
        long t = tombstone(label("or-t"), x, xId);
        inTenant(ctx -> CollectionOneRowRename.apply(ctx, gate3, TENANT, x, n, null, null, null, c -> false, new String[5]));
        assertThat(nameOf(xId)).as("the row is renamed, keeping its id").isEqualTo(n);
        Succ s = succ(t);
        assertThat(s.id()).as("the tombstone's id already was the renamed row's").isEqualTo(xId);
        assertThat(s.text()).as(idOnly ? "no label is rewritten" : "the text names the new label").isEqualTo(idOnly ? x : n);
    }

    /** A mint, with the statements it ran: the insert's column list names superseded_by before the switch and not after it. */
    private void mint(Gate3 gate3, boolean idOnly) throws Exception {
        List<String> sqls = new ArrayList<>();
        Map<String, Object> coll = Map.of("content_type", "knowledge", "owner_id", "mint-owner-" + seq.incrementAndGet(),
            "embedding_model", MODEL, "model_version", "v1");
        Map<String, Object> row = inTenant(ctx -> CollectionMint.mint(spy(ctx, sqls), TENANT, coll, false, gate3));
        String insert = sqls.stream().filter(s -> s.toLowerCase().startsWith("insert into \"nexus\".\"catalog_collections\"")).findFirst().orElseThrow();
        String columns = insert.substring(0, insert.toLowerCase().indexOf(" values"));
        assertThat(columns.contains("\"superseded_by\"")).as("the insert's column list: " + columns).isEqualTo(!idOnly);
        long id = ((Number) row.get("collection_id")).longValue();
        assertThat(succ(id)).as("a minted row is live").isEqualTo(new Succ("", null));
    }

    private static DSLContext spy(DSLContext ctx, List<String> sqls) {
        return DSL.using(ctx.configuration().deriveAppending(new DefaultExecuteListenerProvider(new DefaultExecuteListener() {
            @Override
            public void executeStart(ExecuteContext c) {
                sqls.add(c.sql());
            }
        })));
    }

    // ---- 1: before the latch -------------------------------------------------------------------------------------

    @Test @Order(1) void beforeTheLatch_supersedeWritesTheLabelAndTheId() throws Exception { supersede(NEVER, false); }
    @Test @Order(2) void beforeTheLatch_stampTombstoneWritesTheLabelAndTheId() throws Exception { stampTombstone(false); }
    @Test @Order(3) void beforeTheLatch_repointTombstonesWritesTheLabelAndTheId() throws Exception { repointTombstones(false); }
    @Test @Order(4) void beforeTheLatch_repointNamingMovesADanglingTombstone() throws Exception { repointNaming(false); }
    @Test @Order(5) void beforeTheLatch_theOneRowRenameRewritesTheTombstonesLabel() throws Exception { oneRowRename(NEVER, false); }
    @Test @Order(6) void beforeTheLatch_theMintInsertNamesTheColumn() throws Exception { mint(NEVER, false); }

    // ---- 2: the latch row, the CHECK standing --------------------------------------------------------------------

    @Test
    @Order(10)
    void withTheLatchRowAndTheCheckStanding_everyWriterStillWritesBoth() throws Exception {
        su(ctx -> {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
            return null;
        });
        assertThat(inTenant(RegistryIdOnly::now)).as("the CHECK is still there").isFalse();
        supersede(LATCHED, false);
        stampTombstone(false);
        repointTombstones(false);
        oneRowRename(LATCHED, false);
        mint(LATCHED, false);
    }

    // ---- 3: the CHECK gone ----------------------------------------------------------------------------------------

    @Test
    @Order(20)
    void theCheckIsDropped_theAnswerIsIdOnly() throws Exception {
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, CompletionCheck.SUPERSEDED_BY_CHECK);
        }
        assertThat(inTenant(RegistryIdOnly::now)).isTrue();
    }

    @Test @Order(21) void idOnly_supersedeWritesTheIdAlone() throws Exception { supersede(LATCHED, true); }
    @Test @Order(22) void idOnly_stampTombstoneWritesTheIdAlone() throws Exception { stampTombstone(true); }
    @Test @Order(23) void idOnly_repointTombstonesWritesTheIdAlone() throws Exception { repointTombstones(true); }
    @Test @Order(24) void idOnly_repointNamingHasNoLabelToGoBy() throws Exception { repointNaming(true); }
    @Test @Order(25) void idOnly_theOneRowRenameLeavesTheTombstoneAlone() throws Exception { oneRowRename(LATCHED, true); }
    @Test @Order(26) void idOnly_theMintInsertDoesNotNameTheColumn() throws Exception { mint(LATCHED, true); }
}
