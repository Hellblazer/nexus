// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.CollectionIds;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.NexusService;
import dev.nexus.service.PgActivityProbe;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.tuples.TemplateRegistry;
import dev.nexus.service.vectors.EmbedResult;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The fixtures of {@link AspectTaskRefsRenameTest} (the verbs that act on a collection's queued {@code aspects} tasks on a store that has not
 * latched gate 3) and {@link AspectTaskRefsOneRowRenameTest} (the one-row rename, which runs only past the latch): a real Postgres, the
 * three kinds of unconsumed task, and the tenant-scoped helpers. The two classes differ only in the state of the store and the repositories built over it.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
abstract class AspectTaskRefsFixture {

    static final String SVC_ROLE = "svc_aspect_task_refs_test";
    static final String SVC_PASS = "svc_aspect_task_refs_test_pass";
    static final String BGE = "bge-base-en-v15-768";
    static final String MINI = "minilm-l6-v2-384";
    static final String WORKER = "worker-1";
    static final ObjectMapper JSON = new ObjectMapper();

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope scope;
    CatalogRepository catalog;
    AspectRepository aspects;
    TupleRepository tuples;
    CombinedWriteService srcSvc;
    CombinedWriteService moveSvc;
    final AtomicInteger seq = new AtomicInteger();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            dev.nexus.service.AspectIdTwinIndexFixture.ensure(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            prepare(DSL.using(su, SQLDialect.POSTGRES));
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(8);
        cfg.setConnectionTimeout(10_000);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        catalog = newCatalog(scope);
        aspects = newAspects(scope);
        tuples = new TupleRepository(scope,
            TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L));
        srcSvc = new CombinedWriteService(scope, catalog, new EmbedderRouter(new Fake(BGE, 768), "document"));
        moveSvc = new CombinedWriteService(scope, catalog, new EmbedderRouter(new Fake(MINI, 384), "document"));
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    // ── fixtures ────────────────────────────────────────────────────────────

    static final class Fake implements Embedder {
        final String token;
        final int dim;

        Fake(String token, int dim) {
            this.token = token;
            this.dim = dim;
        }

        @Override
        public List<float[]> embed(List<String> texts) {
            List<float[]> out = new ArrayList<>(texts.size());
            for (String t : texts) {
                Random r = new Random(t.hashCode());
                float[] v = new float[dim];
                double norm = 0;
                for (int i = 0; i < dim; i++) {
                    v[i] = (float) r.nextGaussian();
                    norm += v[i] * v[i];
                }
                float n = (float) Math.sqrt(norm);
                for (int i = 0; i < dim; i++) v[i] /= n;
                out.add(v);
            }
            return out;
        }

        @Override
        public EmbedResult embedWithUsage(List<String> texts) {
            return new EmbedResult(embed(texts), texts.size());
        }

        @Override
        public String modelToken() {
            return token;
        }
    }

    <T> T su(Function<DSLContext, T> f) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return f.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    String freshTenant(String label) {
        return "atr-" + label + "-" + UUID.randomUUID();
    }

    /** A conformant knowledge collection name, unique per call. */
    String coll(String label) {
        return "knowledge__atr" + label + seq.incrementAndGet() + "__" + MINI + "__v1";
    }

    void register(String tenant, String collection) {
        scope.withTenant(tenant, ctx -> {
            PgContainerHelper.insertCollection(ctx, tenant, collection);
            return null;
        });
    }

    String taskBody(String collection, String docId) {
        return "{\"collection\":\"" + collection + "\",\"source_path\":\"p/" + docId + ".md\",\"doc_id\":\"" + docId
            + "\",\"content_hash\":\"h-" + docId + "\"}";
    }

    byte[] outTask(String tenant, String collection, String docId) {
        return tuples.out(tenant, "aspects", Map.of("queue", "aspects"), Map.of(), taskBody(collection, docId), docId, null);
    }

    record Seeded(String claimedDoc, String deadDoc, String availableDoc, String claimId) {}

    /**
     * One claimed, one dead and one available task naming {@code collection}. Call it before any other task of
     * the tenant is queued: the claims take the oldest available task.
     */
    Seeded seedThree(String tenant, String collection, String prefix) {
        String claimedDoc = prefix + ".1";
        String deadDoc = prefix + ".2";
        String availableDoc = prefix + ".3";
        outTask(tenant, collection, claimedDoc);
        var claimed = tuples.inp(tenant, "aspects", Map.of("queue", "aspects"), WORKER, 600L).orElseThrow();
        outTask(tenant, collection, deadDoc);
        // another claimant: a claimant that already holds a live claim is handed that same claim back by inp
        for (int attempt = 0; attempt < 6; attempt++) {
            var c = tuples.inp(tenant, "aspects", Map.of("queue", "aspects"), "worker-failing", 600L).orElseThrow();
            tuples.nack(tenant, c.claimId(), "worker-failing");
        }
        outTask(tenant, collection, availableDoc);
        Seeded s = new Seeded(claimedDoc, deadDoc, availableDoc, claimed.claimId());
        assertThat(state(tenant, deadDoc).claimState()).as("seed: the dead task is dead").isEqualTo("dead");
        assertThat(state(tenant, claimedDoc).claimState()).as("seed: the claimed task is claimed").isEqualTo("claimed");
        assertThat(state(tenant, availableDoc).claimState()).as("seed: the available task is available").isNull();
        return s;
    }

    record TaskState(String collection, String claimState, String claimant, String claimId) {}

    TaskState state(String tenant, String docId) {
        var rows = su(ctx -> ctx.select(TUPLES.BODY, TUPLES.CLAIM_STATE, TUPLES.CLAIMANT, TUPLES.CLAIM_ID)
            .from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq("aspects")).and(TUPLES.CONSUMED_AT.isNull())
            .fetch());
        for (var r : rows) {
            try {
                JsonNode body = JSON.readTree(r.value1());
                if (docId.equals(body.path("doc_id").asText())) {
                    return new TaskState(body.path("collection").asText(), r.value2(), r.value3(), r.value4());
                }
            } catch (com.fasterxml.jackson.core.JsonProcessingException notJson) {
                // a body that is not JSON names no document
            }
        }
        throw new AssertionError("no unconsumed task for doc " + docId);
    }

    /** The collection every unconsumed task of the tenant names, by doc id. */
    Map<String, String> collectionsByDoc(String tenant) {
        var rows = su(ctx -> ctx.select(TUPLES.BODY).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq("aspects")).and(TUPLES.CONSUMED_AT.isNull())
            .fetch(TUPLES.BODY));
        Map<String, String> out = new java.util.TreeMap<>();
        for (String b : rows) {
            try {
                JsonNode n = JSON.readTree(b);
                out.put(n.path("doc_id").asText(), n.path("collection").asText());
            } catch (com.fasterxml.jackson.core.JsonProcessingException notJson) {
                // a body that is not JSON names no document
            }
        }
        return out;
    }

    /** All three tasks name {@code collection}; the claim and the dead letter are intact. */
    void assertThreeNamed(String tenant, Seeded s, String collection) {
        TaskState claimed = state(tenant, s.claimedDoc());
        assertThat(claimed.collection()).as("claimed task names the new collection").isEqualTo(collection);
        assertThat(claimed.claimState()).as("claimed task is still claimed").isEqualTo("claimed");
        assertThat(claimed.claimant()).as("claimed task is still held by its worker").isEqualTo(WORKER);
        assertThat(claimed.claimId()).as("claimed task keeps its claim id").isEqualTo(s.claimId());
        TaskState dead = state(tenant, s.deadDoc());
        assertThat(dead.collection()).as("dead task names the new collection").isEqualTo(collection);
        assertThat(dead.claimState()).as("dead task is still dead").isEqualTo("dead");
        TaskState available = state(tenant, s.availableDoc());
        assertThat(available.collection()).as("available task names the new collection").isEqualTo(collection);
        assertThat(available.claimState()).as("available task is still unclaimed").isNull();
    }

    /** The store's state before the repositories are built: nothing here, a latched store in {@link AspectTaskRefsOneRowRenameTest}. Superuser context. */
    void prepare(DSLContext su) {
    }

    /** The catalog repository the fixtures and the tests drive. */
    CatalogRepository newCatalog(TenantScope s) {
        return new CatalogRepository(s);
    }

    /** The aspect repository the fixtures and the tests drive. */
    AspectRepository newAspects(TenantScope s) {
        return new AspectRepository(s);
    }

    // ── shared by the rename and the re-home scenarios ──────────────────────

    TupleRepository.OutResult reenqueue(String tenant, String collection, String docId) {
        return tuples.outReplace(tenant, "aspects", Map.of("queue", "aspects"), Map.of(), taskBody(collection, docId),
            docId, null, null, null);
    }

    boolean registered(String tenant, String name) {
        return su(ctx -> ctx.fetchExists(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(tenant),
            CATALOG_COLLECTIONS.NAME.eq(name)));
    }

    // ── a re-embed move's fixtures (the combined write, as DocumentMoveTest) ─

    void seedDocument(String tenant, String collection, String docId) {
        catalog.upsertDocument(tenant, Map.of("tumbler", docId, "title", "title-" + docId, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", collection, "chunk_count", 0));
        String text = "document " + docId + " chunk lorem ipsum";
        String chash = Chash.ofText(text).toHex();
        var r = srcSvc.writeManyCombined(tenant, collection,
            List.of(Map.of("chash", chash, "text", text, "metadata", Map.of())),
            List.of(Map.of("doc_id", docId, "rows", List.of(Map.of("position", 0, "chash", chash, "chunk_index", 0)))),
            null, false, false);
        assertThat((List<?>) r.response().get("failed_doc_ids")).as("client write of " + docId).isEmpty();
    }

    void move(String tenant, String src, String tgt, String docId) {
        List<Map<String, Object>> rows = new ArrayList<>();
        List<String> order = new ArrayList<>();
        for (Map<String, Object> m : catalog.getManifest(tenant, docId)) {
            String chash = (String) m.get("chash");
            int position = ((Number) m.get("position")).intValue();
            order.add(chash);
            rows.add(Map.of("position", position, "chash", chash, "chunk_index", position));
        }
        List<byte[]> keys = order.stream().map(h -> Chash.fromHex(h).toBytes()).toList();
        List<Map<String, Object>> chunks = new ArrayList<>();
        su(ctx -> ctx.select(CHUNKS.CHASH, CHUNKS.CHUNK_TEXT).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(src)).and(CHUNKS.CHASH.in(keys)).fetch())
            .forEach(r -> chunks.add(Map.of("chash", HexFormat.of().formatHex(r.value1()), "text", r.value2(),
                "metadata", Map.of())));
        var response = moveSvc.moveDocsCombined(tenant, src, tgt, chunks,
            List.of(Map.of("doc_id", docId, "rows", rows)), Map.of(docId, order)).response();
        assertThat((List<?>) response.get("failed_doc_ids")).as("move of " + docId).isEmpty();
    }
}
