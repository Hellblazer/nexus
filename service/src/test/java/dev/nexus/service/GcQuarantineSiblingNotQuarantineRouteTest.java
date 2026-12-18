// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgVectorRepositoryContractTest.FakeEmbedder;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.G (nexus-p2m1x.39): the quarantine mover refuses a live collection that bears the quarantine sibling's name with SQLSTATE 22023, and the
 * routes of {@code POST /v1/vectors/gc/quarantine-orphans} answer it as a typed 409 that carries the remedy, in every form of the call (plain, bounded,
 * floored, keyed). Before this the refusal reached an HTTP caller as the generic 422 "unrepresentable data rejected by the database", with the remedy only
 * in the engine log. Over real HTTP through the RLS-subject service role, fixtures by substrate SQL.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class GcQuarantineSiblingNotQuarantineRouteTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String TOKEN = "tok-gcsq-tenant-0123456789abcdef000000";
    private static final String SVC_ROLE = "svc_gcsq_route";
    private static final String SVC_PASS = "svc_gcsq_route_pass";
    private static final String TENANT = "gcsq-route";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private NexusService service;
    private HttpClient http;
    private final AtomicInteger seq = new AtomicInteger();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "gcsq");
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        FakeEmbedder embedder = new FakeEmbedder(384);
        var scope = new TenantScope(svcDs);
        var repo = new PgVectorRepository(scope, embedder, embedder);
        service = new NexusService(0, TOKEN, svcDs, null, repo);
        service.start();
        http = TestHttp.client();
        http.send(TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list")
            .header("Authorization", "Bearer " + TOKEN).GET().build(), HttpResponse.BodyHandlers.ofString());
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private HttpResponse<String> post(Map<String, Object> body, String key) throws Exception {
        var b = TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/vectors/gc/quarantine-orphans")
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json");
        if (key != null) b.header("Idempotency-Key", key);
        return http.send(b.POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body))).build(),
            HttpResponse.BodyHandlers.ofString());
    }

    private void su(java.util.function.Consumer<DSLContext> work) throws Exception {
        try (Connection c = pg.createConnection("")) {
            work.accept(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    private record Fixture(String origin, String sibling, String hex, long originId, long squatterId) {}

    /** An origin holding one reapable chunk, and a LIVE collection of another tuple that bears the origin's quarantine sibling name. */
    private Fixture newFixture() throws Exception {
        int n = seq.incrementAndGet();
        String origin = "knowledge__gcsq" + n + "__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        String hex = Chash.ofText(origin + "/orphan").toHex();
        long[] ids = new long[2];
        su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, origin);
            ids[0] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(origin))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            String model = ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(ids[0])).and(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
                .fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL);
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, sibling)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "gcsq-squatter-" + n)
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
            ids[1] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(sibling))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            PgContainerHelper.insertChunks(ctx, TENANT, origin, List.of(hex), List.of("orphan"),
                List.of(new float[384]), List.of(Map.<String, Object>of("title", "orphan")));
            ctx.update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minus(ReapableFixtures.PAST_GRACE))
                .where(CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION.eq(origin))).execute();
        });
        return new Fixture(origin, sibling, hex, ids[0], ids[1]);
    }

    private static Map<String, Object> req(Fixture f, Object... kv) {
        var m = new LinkedHashMap<String, Object>();
        m.put("collection", f.origin());
        m.put("quarantine_collection", f.sibling());
        m.put("quarantined_at", "2026-12-18T00:00:00Z");
        m.put("sample_limit", 20);
        for (int i = 0; i < kv.length; i += 2) m.put((String) kv[i], kv[i + 1]);
        return m;
    }

    private void assertTypedRefusal(String form, HttpResponse<String> r, Fixture f) throws Exception {
        assertThat(r.statusCode()).as("%s: %s", form, r.body()).isEqualTo(409);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.path("reason").asText()).as("%s: the stable key", form).isEqualTo("quarantine_sibling_not_quarantine");
        assertThat(body.path("sqlstate").asText()).isEqualTo("22023");
        assertThat(body.path("remedy").asText()).as("%s: the remedy rides the body, not only the engine log; this store is pre-drop, so the pre-drop remedy (W3)", form)
            .isEqualTo(dev.nexus.service.db.QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_REMEDY)
            .contains("nx collection delete").contains("reports the collection not found").contains("holds no chunks").doesNotContain("nx collection info");
        assertThat(body.path("detail").asText()).as("%s: names the row and the origin", form)
            .contains("is not a quarantine collection").contains(f.sibling()).contains(f.origin());
        su(ctx -> {
            assertThat(ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(f.originId()))))
                .as("%s: nothing moved, the chunk is still in the origin", form).isTrue();
            assertThat(ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(f.squatterId()))))
                .as("%s: the live row that bears the sibling's name took nothing", form).isFalse();
        });
    }

    @Test
    void everyFormOfTheCall_answersATyped409WithTheRemedy() throws Exception {
        Fixture f = newFixture();

        assertTypedRefusal("plain", post(req(f), null), f);
        assertTypedRefusal("bounded", post(req(f, "row_limit", 10), null), f);
        assertTypedRefusal("floored", post(req(f, "floor_fraction", 1.0, "floor_min_chunks", 1000), null), f);
        assertTypedRefusal("keyed bounded", post(req(f, "row_limit", 10), UUID.randomUUID().toString()), f);
    }

    /**
     * Round 4 (D3): the second refusal of the pre-drop movers rides the same typed 409 and the same stable reason, with its own remedy. A collection that was renamed away from the sibling's
     * name keeps its chunks' name column (the one-row rename does not rewrite it), so the shape is a registry row under another label whose chunk reads {@code quarantine-<origin>}. The chunk
     * name keys are dropped here as a latched install has them (the keys stay in production; only the foreign keys onto the registry go).
     */
    @Test
    void aRenamedSquattersChunks_areAtyped409WithTheSameReasonAndTheirOwnRemedy() throws Exception {
        int n = seq.incrementAndGet();
        String origin = "knowledge__gcsq-held" + n + "__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        String renamed = "knowledge__gcsq-held-sq" + n + "__minilm-l6-v2-384__v1";
        String hex = Chash.ofText(origin + "/orphan").toHex();
        String squatterHex = Chash.ofText(origin + "/squatter").toHex();
        long[] ids = new long[2];
        su(ctx -> {
            RegistryRenameSupport.dropForeignKeysOntoTheRegistry(ctx);
            for (var key : CHUNKS.getKeys()) {
                if (!key.getFields().contains(CHUNKS.COLLECTION)) continue;
                for (var fk : key.getReferences()) ctx.alterTable(fk.getTable()).dropConstraintIfExists(fk.getName()).execute();
            }
            PgContainerHelper.insertCollection(ctx, TENANT, origin);
            PgContainerHelper.insertCollection(ctx, TENANT, renamed);
            PgContainerHelper.insertChunks(ctx, TENANT, origin, List.of(hex), List.of("orphan"),
                List.of(new float[384]), List.of(Map.<String, Object>of("title", "orphan")));
            PgContainerHelper.insertChunks(ctx, TENANT, renamed, List.of(squatterHex), List.of("squatter"),
                List.of(new float[384]), List.of(Map.<String, Object>of("title", "squatter")));
            ids[0] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(origin)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            ids[1] = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(renamed)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            // the one-row rename's leftover: the chunk's name column still reads the label the collection was renamed away from
            ctx.update(CHUNKS).set(CHUNKS.COLLECTION, sibling).where(CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(ids[1]))).execute();
            ctx.update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minus(ReapableFixtures.PAST_GRACE))
                .where(CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(ids[0]))).execute();
        });

        var body = new LinkedHashMap<String, Object>();
        body.put("collection", origin);
        body.put("quarantine_collection", sibling);
        body.put("quarantined_at", "2026-12-18T00:00:00Z");
        var r = post(body, null);

        assertThat(r.statusCode()).as(r.body()).isEqualTo(409);
        JsonNode b = MAPPER.readTree(r.body());
        assertThat(b.path("reason").asText()).as("one stable key for both refusals").isEqualTo("quarantine_sibling_not_quarantine");
        assertThat(b.path("sqlstate").asText()).isEqualTo("22023");
        assertThat(b.path("detail").asText()).contains(dev.nexus.service.db.QuarantineOrigin.SIBLING_NAME_HELD_MARKER).contains(sibling).contains(origin);
        assertThat(b.path("remedy").asText()).as("the remedy of this refusal: no rename before the P4.1 name-column drop").isEqualTo(dev.nexus.service.db.QuarantineOrigin.SIBLING_NAME_HELD_REMEDY)
            .doesNotContain("--force-prefix-change");
        su(ctx -> {
            assertThat(ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(ids[0]))))
                .as("nothing moved, the orphan is still in the origin").isTrue();
            assertThat(ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(ids[1]))))
                .as("the renamed collection keeps its chunk").isTrue();
            assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(sibling))))
                .as("no sibling was left registered by the refused call").isZero();
        });
    }

    @Test
    void aCallThatIsNotRefused_isUntouched() throws Exception {
        // the control: the same route, an origin whose sibling name is free, moves and answers 200 (the new arm matches the one refusal only)
        int n = seq.incrementAndGet();
        String origin = "knowledge__gcsq-ok" + n + "__minilm-l6-v2-384__v1";
        String hex = Chash.ofText(origin + "/orphan").toHex();
        su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, origin);
            PgContainerHelper.insertChunks(ctx, TENANT, origin, List.of(hex), List.of("orphan"),
                List.of(new float[384]), List.of(Map.<String, Object>of("title", "orphan")));
            ctx.update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minus(ReapableFixtures.PAST_GRACE))
                .where(CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION.eq(origin))).execute();
        });
        var body = new LinkedHashMap<String, Object>();
        body.put("collection", origin);
        body.put("quarantine_collection", "quarantine-" + origin);
        body.put("quarantined_at", "2026-12-18T00:00:00Z");
        var r = post(body, null);
        assertThat(r.statusCode()).as(r.body()).isEqualTo(200);
        assertThat(MAPPER.readTree(r.body()).path("moved").asInt()).isEqualTo(1);
    }
}
