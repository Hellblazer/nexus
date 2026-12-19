// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.AtomicWriteTestBase;
import dev.nexus.service.vectors.ChunkKeyAllowlistActivity;
import dev.nexus.service.vectors.ChunkKeyAllowlistCheck;
import dev.nexus.service.vectors.ChunkKeyCheckMode;
import dev.nexus.service.vectors.ChunkKeyCheckPolicy;
import dev.nexus.service.vectors.OwnerlessWriteMode;
import dev.nexus.service.vectors.OwnerlessWritePolicy;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.net.URI;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the chunk-metadata allow-list in ENFORCE mode, over the five client
 * routes that write chunk metadata, against a real Postgres. A request whose incoming chunk metadata names a key
 * outside the CHUNK set, for a collection outside the bypass prefixes, gets the typed 422
 * {@code chunk_metadata_key_refused} and NOTHING is written, embedded or recorded: the assertions read the database,
 * not the response. The control cases show the refusal does not fire on clean keys, on a bypass-prefix collection,
 * on the keys the check does not inspect, or in log-only mode, where the same request writes exactly as before.
 */
class ChunkKeyEnforceTest extends AtomicWriteTestBase {

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String EVENT = "chunk_metadata_key_would_refuse";

    private CatalogHandler catalog;
    private ChunkKeyAllowlistCheck check;
    private VectorHandler vectors;
    private ChunkKeyCheckPolicy policy;
    private ListAppender<ILoggingEvent> appender;
    private Logger logger;

    @BeforeAll
    void wireHandlers() {
        policy = new ChunkKeyCheckPolicy(ChunkKeyCheckMode.ENFORCE);
        check = new ChunkKeyAllowlistCheck(policy);
        catalog = new CatalogHandler(repo, svc, null, check);
        var vectorRepo = new PgVectorRepository(tenantScope, embedder, embedder);
        vectors = new VectorHandler(null, vectorRepo, null, new OwnerlessWritePolicy(OwnerlessWriteMode.ENFORCE),
            null, check);
    }

    @BeforeEach
    void enforceAndCaptureLog() {
        policy.set(ChunkKeyCheckMode.ENFORCE);
        ChunkKeyAllowlistActivity.resetForTests();
        logger = (Logger) LoggerFactory.getLogger(ChunkKeyAllowlistCheck.class);
        appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
    }

    @AfterEach
    void releaseLog() {
        logger.detachAppender(appender);
    }

    private record Resp(int status, String body) {
        JsonNode json() throws Exception {
            return JSON.readTree(body);
        }
    }

    private Resp send(com.sun.net.httpserver.HttpHandler handler, String path, Map<String, Object> body)
            throws Exception {
        CapturingExchange ex = new CapturingExchange("POST", URI.create(path), JSON.writeValueAsString(body));
        ex.requestHeaders.add("User-Agent", "nx-test-agent/9");
        ex.requestHeaders.add(VectorHandler.CLIENT_VERSION_HEADER, "7.99.0");
        RequestContext.set(new RequestContext.Principal(TENANT, null, false, false, "tenant", "test-credential-hash"));
        try {
            handler.handle(ex);
        } finally {
            RequestContext.clear();
        }
        return new Resp(ex.status, ex.bodyString());
    }

    private List<String> lines() {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.contains("event=" + EVENT)).toList();
    }

    /** One chunk's metadata naming one key of each class beside the two the client may write. */
    private static Map<String, Object> offendingMetadata(String chash) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("chunk_text_hash", chash);
        m.put("embedding_model", "minilm-l6-v2-384");
        m.put("title", "a.py");
        m.put("page_number", 3);
        m.put("doc_id", "1.2.3");
        m.put("zz_unknown_key", "x");
        return m;
    }

    private static Map<String, Object> cleanMetadata(String chash) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("chunk_text_hash", chash);
        m.put("embedding_model", "minilm-l6-v2-384");
        return m;
    }

    private static Map<String, Object> chunkWith(String chash, String text, Map<String, Object> metadata) {
        Map<String, Object> c = new LinkedHashMap<>();
        c.put("chash", chash);
        c.put("text", text);
        c.put("metadata", metadata);
        return c;
    }

    private Map<String, Object> writeManyBody(Fx f, String text, Map<String, Object> metadata) {
        String chash = ch(text);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("chunks", List.of(chunkWith(chash, text, metadata)));
        body.put("docs", List.of(doc(f.docId(), List.of(row(0, chash)))));
        return body;
    }

    private Map<String, Object> storedMetadata(String collection, String hexChash) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var json = DSL.using(su, SQLDialect.POSTGRES).select(CHUNKS.METADATA).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT))
                .and(CHUNKS.COLLECTION.eq(collection))
                .and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(hexChash)))
                .fetchOne(CHUNKS.METADATA);
            @SuppressWarnings("unchecked")
            Map<String, Object> m = JSON.readValue(json.data(), Map.class);
            return m;
        }
    }

    /**
     * Everything a refused request must leave untouched, read from the database and the embedder: the tenant's chunk
     * rows (every collection), manifest rows, the full content of every catalog document row, and the embed calls. The
     * five chunk routes make no request-ledger claim (only the keyed sweeps do), so there is no ledger row to compare. A refusal is all-or-nothing, so the whole tenant is compared, not one collection.
     */
    private record Effects(long chunks, long manifestRows, List<String> manifestOfDoc, List<String> documents,
                           int embedCalls) { }

    private Effects effects(Fx f) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            long chunks = dsl.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT));
            long manifest = dsl.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT));
            List<String> docs = dsl.selectFrom(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .orderBy(CATALOG_DOCUMENTS.TUMBLER).fetch().map(Object::toString);
            return new Effects(chunks, manifest, manifestChashes(f.docId()), docs, embedder.calls.get());
        }
    }

    private void assertRefusedBody(Resp r, String route, String collection, int refusedChunks, int requested)
            throws Exception {
        assertThat(r.status()).as("body: %s", r.body()).isEqualTo(422);
        JsonNode b = r.json();
        assertThat(b.fieldNames()).toIterable().containsExactlyInAnyOrder("reason", "error", "route", "collection",
            "collection_id", "refused", "refused_chunks", "requested_count");
        assertThat(b.get("reason").asText()).isEqualTo("chunk_metadata_key_refused");
        assertThat(b.get("route").asText()).isEqualTo(route);
        assertThat(b.get("collection").asText()).isEqualTo(collection);
        assertThat(b.get("collection_id").isNull()).as("the request named the collection by label").isTrue();
        assertThat(b.get("refused_chunks").asInt()).isEqualTo(refusedChunks);
        assertThat(b.get("requested_count").asInt()).isEqualTo(requested);
        Map<String, String[]> byKey = new LinkedHashMap<>();
        for (JsonNode k : b.get("refused")) {
            assertThat(k.fieldNames()).toIterable().containsExactlyInAnyOrder("key", "class", "home");
            byKey.put(k.get("key").asText(), new String[] {k.get("class").asText(), k.get("home").asText()});
        }
        assertThat(byKey.keySet()).containsExactlyInAnyOrder("title", "page_number", "doc_id", "zz_unknown_key");
        assertThat(byKey.get("title")).containsExactly("DOCUMENT", "catalog");
        assertThat(byKey.get("page_number")).containsExactly("POSITION", "manifest");
        assertThat(byKey.get("doc_id")).containsExactly("LEGACY", "retired");
        assertThat(byKey.get("zz_unknown_key")).containsExactly("UNKNOWN", "none");
        String error = b.get("error").asText();
        assertThat(error).contains("title").contains("page_number").contains("doc_id").contains("zz_unknown_key")
            .contains("catalog").contains("manifest").contains("chunk_text_hash").contains("embedding_model")
            .as("the prose stands on its own: the version the request carried, the upgrade and that a retry will not help")
            .contains("7.99.0").contains("8.0.0").containsIgnoringCase("upgrade").contains("will not help");
    }

    // ── write_many, append, append_many ──────────────────────────────────────────────────────────────

    @Test
    void writeMany_withOffendingKeys_is422AndWritesEmbedsAndRecordsNothing() throws Exception {
        Fx f = fixture("cke-wm");
        String text = "cke-wm-text-" + f.docId();
        Effects before = effects(f);

        Resp r = send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, text, offendingMetadata(ch(text))));

        assertRefusedBody(r, "manifest/write_many", f.collection(), 1, 1);
        assertThat(effects(f)).as("nothing written, embedded or recorded").isEqualTo(before);
        assertThat(chunkExists(f.collection(), ch(text))).isFalse();
        assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).as("the 2b counter still fires").isEqualTo(1);
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isEqualTo(1);
        assertThat(lines()).as("and so does the log line").hasSize(1);
    }

    @Test
    void writeMany_aCleanChunkBesideAnOffendingOne_isNotWrittenEither() throws Exception {
        Fx f = fixture("cke-mix");
        String clean = "cke-mix-clean-" + f.docId();
        String bad = "cke-mix-bad-" + f.docId();
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("chunks", List.of(chunkWith(ch(clean), clean, cleanMetadata(ch(clean))),
            chunkWith(ch(bad), bad, offendingMetadata(ch(bad)))));
        body.put("docs", List.of(doc(f.docId(), List.of(row(0, ch(clean)), row(1, ch(bad))))));
        Effects before = effects(f);

        Resp r = send(catalog, "/v1/catalog/manifest/write_many", body);

        assertRefusedBody(r, "manifest/write_many", f.collection(), 1, 2);
        assertThat(effects(f)).isEqualTo(before);
        assertThat(chunkExists(f.collection(), ch(clean))).as("the whole request is refused").isFalse();
    }

    @Test
    void append_withOffendingKeys_is422AndWritesNothing() throws Exception {
        Fx f = fixture("cke-ap");
        String text = "cke-ap-text-" + f.docId();
        String chash = ch(text);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("doc_id", f.docId());
        body.put("chunks", List.of(chunkWith(chash, text, offendingMetadata(chash))));
        body.put("rows", List.of(row(0, chash)));
        Effects before = effects(f);

        Resp r = send(catalog, "/v1/catalog/manifest/append", body);

        assertRefusedBody(r, "manifest/append", f.collection(), 1, 1);
        assertThat(effects(f)).isEqualTo(before);
    }

    @Test
    void appendMany_withOffendingKeys_is422AndWritesNothing() throws Exception {
        Fx f = fixture("cke-apm");
        String text = "cke-apm-text-" + f.docId();
        String chash = ch(text);
        Map<String, Object> d = new LinkedHashMap<>();
        d.put("doc_id", f.docId());
        d.put("rows", List.of(row(0, chash)));
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("docs", List.of(d));
        body.put("chunks", List.of(chunkWith(chash, text, offendingMetadata(chash))));
        Effects before = effects(f);

        Resp r = send(catalog, "/v1/catalog/manifest/append_many", body);

        assertRefusedBody(r, "manifest/append_many", f.collection(), 1, 1);
        assertThat(effects(f)).isEqualTo(before);
    }

    @Test
    void appendMany_severalDocuments_onlyTheLastChunkOffends_noEarlierDocumentIsWritten() throws Exception {
        Fx f = fixture("cke-apm-multi");
        String d2 = freshDoc("cke-apm-multi", f.collection());
        String d3 = freshDoc("cke-apm-multi", f.collection());
        String t1 = "cke-apm-m1-" + f.docId(), t2 = "cke-apm-m2-" + f.docId(), t3 = "cke-apm-m3-" + f.docId();
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("docs", List.of(doc(f.docId(), List.of(row(0, ch(t1)))), doc(d2, List.of(row(0, ch(t2)))),
            doc(d3, List.of(row(0, ch(t3))))));
        body.put("chunks", List.of(chunkWith(ch(t1), t1, cleanMetadata(ch(t1))),
            chunkWith(ch(t2), t2, cleanMetadata(ch(t2))), chunkWith(ch(t3), t3, offendingMetadata(ch(t3)))));
        Effects before = effects(f);

        Resp r = send(catalog, "/v1/catalog/manifest/append_many", body);

        assertRefusedBody(r, "manifest/append_many", f.collection(), 1, 3);
        assertThat(effects(f)).as("no earlier document was written").isEqualTo(before);
        assertThat(manifestChashes(d2)).isEmpty();
        assertThat(manifestChashes(d3)).isEmpty();
        assertThat(chunkCount(f.collection())).isZero();
    }

    @Test
    void writeMany_severalDocuments_onlyTheLastChunkOffends_noEarlierDocumentIsWritten() throws Exception {
        Fx f = fixture("cke-wm-multi");
        String d2 = freshDoc("cke-wm-multi", f.collection());
        String d3 = freshDoc("cke-wm-multi", f.collection());
        String t1 = "cke-wm-m1-" + f.docId(), t2 = "cke-wm-m2-" + f.docId(), t3 = "cke-wm-m3-" + f.docId();
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("docs", List.of(doc(f.docId(), List.of(row(0, ch(t1)))), doc(d2, List.of(row(0, ch(t2)))),
            doc(d3, List.of(row(0, ch(t3))))));
        body.put("chunks", List.of(chunkWith(ch(t1), t1, cleanMetadata(ch(t1))),
            chunkWith(ch(t2), t2, cleanMetadata(ch(t2))), chunkWith(ch(t3), t3, offendingMetadata(ch(t3)))));
        Effects before = effects(f);

        Resp r = send(catalog, "/v1/catalog/manifest/write_many", body);

        assertRefusedBody(r, "manifest/write_many", f.collection(), 1, 3);
        assertThat(effects(f)).as("no earlier document was written").isEqualTo(before);
        assertThat(manifestChashes(d2)).isEmpty();
        assertThat(manifestChashes(d3)).isEmpty();
        assertThat(chunkCount(f.collection())).isZero();
    }

    // ── upsert-chunks and update-metadata ────────────────────────────────────────────────────────────

    /** Seed one OWNED chunk with clean metadata (so upsert-chunks passes its ownership check) and return its chash. */
    private String seedOwned(Fx f, String tag) throws Exception {
        String text = tag + "-text-" + f.docId();
        String chash = ch(text);
        assertThat(send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, text, cleanMetadata(chash))).status())
            .isEqualTo(200);
        return chash;
    }

    @Test
    void upsertChunks_withOffendingKeys_is422AndLeavesTheStoredRowAsItWas() throws Exception {
        Fx f = fixture("cke-up");
        String chash = seedOwned(f, "cke-up");
        Map<String, Object> storedBefore = storedMetadata(f.collection(), chash);
        Effects before = effects(f);

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("ids", List.of(chash));
        body.put("documents", List.of("cke-up-changed-text"));
        body.put("metadatas", List.of(offendingMetadata(chash)));
        Resp r = send(vectors, "/v1/vectors/upsert-chunks", body);

        assertRefusedBody(r, "upsert-chunks", f.collection(), 1, 1);
        assertThat(effects(f)).isEqualTo(before);
        assertThat(storedMetadata(f.collection(), chash)).isEqualTo(storedBefore);
        assertThat(chunkText(f.collection(), chash)).as("the text was not replaced").doesNotContain("changed");
    }

    @Test
    void upsertChunks_theKeyRefusalComesBeforeTheOwnershipRefusal() throws Exception {
        Fx f = fixture("cke-up-own");
        String chash = ch("cke-never-seeded-" + f.docId());   // no manifest row: ownerless as well as offending
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("ids", List.of(chash));
        body.put("documents", List.of("cke-never-seeded-" + f.docId()));
        body.put("metadatas", List.of(offendingMetadata(chash)));

        Resp r = send(vectors, "/v1/vectors/upsert-chunks", body);

        assertRefusedBody(r, "upsert-chunks", f.collection(), 1, 1);
    }

    @Test
    void updateMetadata_withOffendingKeys_is422AndLeavesTheStoredRowAsItWas() throws Exception {
        Fx f = fixture("cke-um");
        String chash = seedOwned(f, "cke-um");
        Map<String, Object> storedBefore = storedMetadata(f.collection(), chash);
        Effects before = effects(f);

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("ids", List.of(chash));
        body.put("metadatas", List.of(offendingMetadata(chash)));
        Resp r = send(vectors, "/v1/vectors/update-metadata", body);

        assertRefusedBody(r, "update-metadata", f.collection(), 1, 1);
        assertThat(effects(f)).isEqualTo(before);
        assertThat(storedMetadata(f.collection(), chash)).isEqualTo(storedBefore);
    }

    // ── the check runs before any lookup of the collection, the document or the chunk ────────────────────

    @Test
    void aNonexistentDocumentChunkAndCollectionWithABadKeyStillGetsThe422_onEveryRoute() throws Exception {
        // The smoke control sends a made-up doc_id or id to each route: no row is looked up before the check, so the
        // refusal wins over unregistered_collection and over a missing document. Only request SHAPE errors (a
        // non-canonical chash, a missing field) come first, and those are 400s that write nothing.
        String ghost = "code__ckeghost__minilm-l6-v2-384__v1";   // never registered
        String text = "cke-ghost-text";
        String chash = ch(text);
        Map<String, Object> chunk = chunkWith(chash, text, offendingMetadata(chash));
        Map<String, Object> d = new LinkedHashMap<>();
        d.put("doc_id", "9.9.9.ghost");
        d.put("rows", List.of(row(0, chash)));

        Map<String, Object> append = new LinkedHashMap<>();
        append.put("collection", ghost);
        append.put("doc_id", "9.9.9.ghost");
        append.put("chunks", List.of(chunk));
        append.put("rows", List.of(row(0, chash)));
        Map<String, Object> appendMany = new LinkedHashMap<>();
        appendMany.put("collection", ghost);
        appendMany.put("docs", List.of(d));
        appendMany.put("chunks", List.of(chunk));
        Map<String, Object> writeMany = new LinkedHashMap<>(appendMany);
        Map<String, Object> upsert = new LinkedHashMap<>();
        upsert.put("collection", ghost);
        upsert.put("ids", List.of(chash));
        upsert.put("documents", List.of(text));
        upsert.put("metadatas", List.of(offendingMetadata(chash)));
        Map<String, Object> update = new LinkedHashMap<>();
        update.put("collection", ghost);
        update.put("ids", List.of(chash));
        update.put("metadatas", List.of(offendingMetadata(chash)));

        record Case(String route, com.sun.net.httpserver.HttpHandler handler, String path, Map<String, Object> body) { }
        for (Case c : List.of(
                new Case("manifest/append", catalog, "/v1/catalog/manifest/append", append),
                new Case("manifest/append_many", catalog, "/v1/catalog/manifest/append_many", appendMany),
                new Case("manifest/write_many", catalog, "/v1/catalog/manifest/write_many", writeMany),
                new Case("upsert-chunks", vectors, "/v1/vectors/upsert-chunks", upsert),
                new Case("update-metadata", vectors, "/v1/vectors/update-metadata", update))) {
            Fx f = fixture("cke-ghost");
            Effects before = effects(f);
            Resp r = send(c.handler(), c.path(), c.body());
            assertThat(r.status()).as("%s: %s", c.route(), r.body()).isEqualTo(422);
            assertThat(r.json().get("reason").asText()).as(c.route()).isEqualTo("chunk_metadata_key_refused");
            assertThat(r.json().get("route").asText()).isEqualTo(c.route());
            assertThat(effects(f)).as(c.route()).isEqualTo(before);
        }
    }

    @Test
    void aNonCanonicalChashIdIsA400BeforeTheCheck_andWritesNothing() throws Exception {
        Fx f = fixture("cke-badid");
        Map<String, Object> upsert = new LinkedHashMap<>();
        upsert.put("collection", f.collection());
        upsert.put("ids", List.of("not-a-chash"));
        upsert.put("documents", List.of("t"));
        upsert.put("metadatas", List.of(offendingMetadata("x")));
        Effects before = effects(f);
        Resp r = send(vectors, "/v1/vectors/upsert-chunks", upsert);
        assertThat(r.status()).as(r.body()).isEqualTo(400);
        assertThat(effects(f)).isEqualTo(before);
    }

    // ── the counters and the log line ───────────────────────────────────────────────────────────────────

    @Test
    void theCheckedCounterCountsEveryExaminedRequest_theRefusedOneOnlyTheRefusals() throws Exception {
        Fx f = fixture("cke-count");
        String text = "cke-count-text-" + f.docId();
        assertThat(send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, text, cleanMetadata(ch(text)))).status())
            .isEqualTo(200);
        assertThat(ChunkKeyAllowlistActivity.checkedTotal()).isEqualTo(1);
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();

        String t2 = "cke-count-bad-" + f.docId();
        assertThat(send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, t2, offendingMetadata(ch(t2)))).status())
            .isEqualTo(422);
        assertThat(ChunkKeyAllowlistActivity.checkedTotal()).isEqualTo(2);
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isEqualTo(1);

        // a bypass-prefix collection is not examined
        for (String prefix : dev.nexus.service.vectors.ChunkKeyPlan.BYPASS_PREFIXES) {
            String bypass = prefix + "code" + "_".repeat(2) + "ckecount" + "_".repeat(2) + "minilm-l6-v2-384" + "_".repeat(2) + "v1";
            registerCollection(bypass);
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("collection", bypass);
            body.put("ids", List.of(ch("cke-count-bypass-" + prefix)));
            body.put("metadatas", List.of(offendingMetadata("x")));
            send(vectors, "/v1/vectors/update-metadata", body);
        }
        assertThat(ChunkKeyAllowlistActivity.checkedTotal()).as("bypass collections are not examined").isEqualTo(2);
    }

    /**
     * RDR-229 P4.3 (nexus-p2m1x.39): a collection named {@code taxonomy__...} was exempt and is now an ordinary one to the
     * route, so a write that carries a key outside the allow-list gets the typed 422 every other collection gets.
     */
    @Test
    void aTaxonomyNamedCollectionIsNoLongerExempt_itsOffendingWriteGetsTheTyped422() throws Exception {
        String taxonomy = "taxonomy" + "_".repeat(2) + "code" + "_".repeat(2) + "ckretired" + "_".repeat(2)
            + "minilm-l6-v2-384" + "_".repeat(2) + "v1";
        registerCollection(taxonomy);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", taxonomy);
        body.put("ids", List.of(ch("cke-retired")));
        body.put("metadatas", List.of(offendingMetadata(ch("cke-retired"))));

        Resp r = send(vectors, "/v1/vectors/update-metadata", body);

        assertThat(r.status()).as("body: %s", r.body()).isEqualTo(422);
        assertThat(r.json().get("reason").asText()).isEqualTo("chunk_metadata_key_refused");
        assertThat(r.json().get("collection").asText()).isEqualTo(taxonomy);
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isEqualTo(1);
    }

    @Test
    void theLogLineSaysItWasRefusedOnlyInEnforce_andTheLogOnlyLineIsUnchanged() throws Exception {
        Fx f = fixture("cke-logfield");
        String t1 = "cke-logfield-1-" + f.docId();
        send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, t1, offendingMetadata(ch(t1))));
        assertThat(lines()).hasSize(1);
        assertThat(lines().get(0)).contains("refused=true").contains("event=chunk_metadata_key_would_refuse");

        policy.set(ChunkKeyCheckMode.LOG_ONLY);
        Fx g = fixture("cke-logfield2");
        String t2 = "cke-logfield-2-" + g.docId();
        send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(g, t2, offendingMetadata(ch(t2))));
        assertThat(lines()).hasSize(2);
        assertThat(lines().get(1)).doesNotContain("refused=").doesNotContain("mode=")
            .endsWith("suppressed_since_last=0");
    }

    // ── an internal error of the check fails OPEN and is counted (Sam, T2 nexus [50250]) ─────────────────

    @Test
    void anInternalErrorOfTheCheckInEnforceLetsTheWriteThrough_countsItAndRefusesNothing() throws Exception {
        Fx f = fixture("cke-failopen");
        String text = "cke-failopen-text-" + f.docId();
        String chash = ch(text);
        check.setFaultForTests(() -> { throw new IllegalStateException("forced internal error"); });
        try {
            Resp r = send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, text, offendingMetadata(chash)));

            assertThat(r.status()).as("fail open: the write proceeds, body: %s", r.body()).isEqualTo(200);
            assertThat(chunkExists(f.collection(), chash)).as("the row was written").isTrue();
            assertThat(ChunkKeyAllowlistActivity.checkFailedTotal()).isEqualTo(1);
            assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();
            assertThat(ChunkKeyAllowlistActivity.checkedTotal()).as("a failed check examined nothing").isZero();
        } finally {
            check.setFaultForTests(null);
        }
    }

    // ── Step 3 pin: a legacy-keyed row already stored is not made unwritable by enforce ───────────────────

    @Test
    void aChunkRowThatAlreadyStoresALegacyKeyStillTakesACleanWrite_andKeepsItsLegacyKey() throws Exception {
        // The Step 3 sweep removes legacy keys from stored rows; until it runs, such rows exist. Enforce inspects the
        // INCOMING keys only, so a clean write to one is accepted and the stored legacy key is left as it was.
        Fx f = fixture("cke-legacy-row");
        String chash = seedOwned(f, "cke-legacy-row");
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            Map<String, Object> stored = storedMetadata(f.collection(), chash);
            stored.put("title", "legacy-title");
            DSL.using(su, SQLDialect.POSTGRES).update(CHUNKS).set(CHUNKS.METADATA, org.jooq.JSONB.valueOf(JSON.writeValueAsString(stored)))
                .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION.eq(f.collection()))
                .and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(chash))).execute();
        }
        assertThat(storedMetadata(f.collection(), chash)).as("non-vacuity: the legacy key is on the row").containsKey("title");

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("ids", List.of(chash));
        String replacement = "cke-legacy-row-REPLACED-" + f.docId();
        body.put("documents", List.of(replacement));
        body.put("metadatas", List.of(cleanMetadata(chash)));
        assertThat(chunkText(f.collection(), chash)).as("non-vacuity: the stored text is not the replacement")
            .isNotEqualTo(replacement);
        Resp r = send(vectors, "/v1/vectors/upsert-chunks", body);

        assertThat(r.status()).as("body: %s", r.body()).isEqualTo(200);
        assertThat(chunkText(f.collection(), chash)).as("the incoming write landed: the row now holds its text")
            .isEqualTo(replacement);
        assertThat(storedMetadata(f.collection(), chash)).containsEntry("title", "legacy-title");
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();
    }

    // ── what is not refused ──────────────────────────────────────────────────────────────────────────

    @Test
    void control_cleanKeysAreAcceptedInEnforce() throws Exception {
        Fx f = fixture("cke-clean");
        String text = "cke-clean-text-" + f.docId();

        Resp r = send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, text, cleanMetadata(ch(text))));

        assertThat(r.status()).as("body: %s", r.body()).isEqualTo(200);
        assertThat(chunkExists(f.collection(), ch(text))).isTrue();
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();
        assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).isZero();
    }

    @Test
    void control_aBypassPrefixCollectionIsAcceptedInEnforce_butTheSameWriteElsewhereIsRefused() throws Exception {
        for (String prefix : dev.nexus.service.vectors.ChunkKeyPlan.BYPASS_PREFIXES) {
            String bypass = prefix + "code" + "_".repeat(2) + "ckebypass" + "_".repeat(2) + "minilm-l6-v2-384"
                + "_".repeat(2) + "v1";
            registerCollection(bypass);
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("collection", bypass);
            body.put("ids", List.of(ch("cke-bypass-" + prefix)));
            body.put("metadatas", List.of(offendingMetadata(ch("cke-bypass-" + prefix))));
            Resp r = send(vectors, "/v1/vectors/update-metadata", body);
            assertThat(r.status()).as("bypass prefix %s, body: %s", prefix, r.body()).isEqualTo(200);
        }
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();

        Fx f = fixture("cke-nonbypass");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("ids", List.of(ch("cke-nonbypass")));
        body.put("metadatas", List.of(offendingMetadata(ch("cke-nonbypass"))));
        assertThat(send(vectors, "/v1/vectors/update-metadata", body).status()).isEqualTo(422);
    }

    @Test
    void control_deleteKeysAreNotInspected_onUpdateMetadataUpsertAndTheCombinedRoute() throws Exception {
        Fx f = fixture("cke-del");
        String chash = seedOwned(f, "cke-del");

        Map<String, Object> um = new LinkedHashMap<>();
        um.put("collection", f.collection());
        um.put("ids", List.of(chash));
        um.put("metadatas", List.of(Map.of()));
        um.put("delete_keys", List.of("title", "doc_id", "zz_unknown_key"));
        Resp r1 = send(vectors, "/v1/vectors/update-metadata", um);
        assertThat(r1.status()).as("update-metadata, body: %s", r1.body()).isEqualTo(200);

        Map<String, Object> up = new LinkedHashMap<>();
        up.put("collection", f.collection());
        up.put("ids", List.of(chash));
        up.put("documents", List.of("cke-del-text-" + f.docId()));
        up.put("metadatas", List.of(cleanMetadata(chash)));
        up.put("delete_keys", List.of("title", "doc_id", "zz_unknown_key"));
        Resp r2 = send(vectors, "/v1/vectors/upsert-chunks", up);
        assertThat(r2.status()).as("upsert-chunks, body: %s", r2.body()).isEqualTo(200);

        String text = "cke-del-merge-" + f.docId();
        Fx g = fixture("cke-del2");
        Map<String, Object> wm = writeManyBody(g, text, cleanMetadata(ch(text)));
        wm.put("metadata_merge", true);
        wm.put("metadata_delete_keys", List.of("title", "doc_id", "zz_unknown_key"));
        Resp r3 = send(catalog, "/v1/catalog/manifest/write_many", wm);
        assertThat(r3.status()).as("write_many, body: %s", r3.body()).isEqualTo(200);

        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();
        assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).isZero();
    }

    // ── log-only: exactly as before ──────────────────────────────────────────────────────────────────

    @Test
    void logOnly_withOffendingKeys_writesAsBefore_countsAndLogs_andRefusesNothing() throws Exception {
        policy.set(ChunkKeyCheckMode.LOG_ONLY);
        Fx f = fixture("cke-log");
        String text = "cke-log-text-" + f.docId();
        String chash = ch(text);

        Resp r = send(catalog, "/v1/catalog/manifest/write_many", writeManyBody(f, text, offendingMetadata(chash)));

        assertThat(r.status()).as("body: %s", r.body()).isEqualTo(200);
        assertThat(storedMetadata(f.collection(), chash)).containsKeys("title", "page_number", "doc_id",
            "zz_unknown_key");
        assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).isEqualTo(1);
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).as("log-only refuses nothing").isZero();
        assertThat(lines()).hasSize(1);

        // and the other four routes, in log-only
        String owned = seedOwned(f, "cke-log-own");
        Map<String, Object> um = new LinkedHashMap<>();
        um.put("collection", f.collection());
        um.put("ids", List.of(owned));
        um.put("metadatas", List.of(Map.of("title", "renamed", "zz_unknown_key", "x")));
        assertThat(send(vectors, "/v1/vectors/update-metadata", um).status()).isEqualTo(200);
        assertThat(ChunkKeyAllowlistActivity.refusedTotal()).isZero();
    }

    @Test
    void anUnsetEnvironmentBuildsALogOnlyCheck() throws Exception {
        ChunkKeyCheckMode.setEnvReaderForTests(name -> null);
        try {
            var check = new ChunkKeyAllowlistCheck();
            var refusal = check.observe(TENANT, "code__cke-unset__minilm-l6-v2-384__v1", "update-metadata",
                new ArrayList<>(List.of(offendingMetadata("h"))), 1, null, null);
            assertThat(refusal).as("unset is log-only: counted, never refused").isNull();
            assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).isEqualTo(1);
        } finally {
            ChunkKeyCheckMode.setEnvReaderForTests(null);
        }
    }
}
