// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.AtomicWriteTestBase;
import dev.nexus.service.db.CombinedWriteService;
import dev.nexus.service.vectors.CceEmbedder.CceStatusException;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.UpstreamAuthException;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.net.URI;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * A manifest write carrying a chunk with empty text reached Voyage voyage-context-3, which answered 400 "Input
 * cannot contain empty strings"; the handler's generic arm turned that into a bare 500 for the whole request.
 * Pinned here:
 * <ul>
 *   <li>a blank chunk that must be embedded is a typed 400 naming EVERY blank chunk by its position in the
 *       REQUEST's {@code chunks} array and its chash, on write_many, append and append_many, and the embedder
 *       is never called. The index tests put duplicates and an unreferenced chunk ahead of the blank one: the
 *       service resolves a deduped, filtered list, so an index taken from that list is wrong;</li>
 *   <li>the refusal is for request-sourced writes only: a re-embed move keeps the behaviour it had, a blank
 *       chunk with a client-supplied vector is accepted, and a stored blank chunk whose text is unchanged still
 *       takes the metadata refresh;</li>
 *   <li>a CCE upstream 400, 413 or 422 is a 422 carrying Voyage's (clipped) message, any other upstream 4xx and
 *       an upstream auth failure are 502, and an upstream 5xx is still the opaque 500.</li>
 * </ul>
 * The upstream is a test {@link Embedder} that throws the same {@link CceStatusException} the real {@code
 * CceEmbedder} throws on a non-2xx (CceEmbedderParallelTest pins that the real one does, against a fake HTTP
 * Voyage); its constructor with an injectable URL is package-private to the vectors package.
 */
class EmptyChunkManifestWriteTest extends AtomicWriteTestBase {

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String VOYAGE_400 =
        "Voyage AI CCE request failed: HTTP 400 body={\"detail\":\"Input cannot contain empty strings\"}";
    private static final String MODEL = "minilm-l6-v2-384";

    /** Counts calls and the texts it is asked for, and throws whatever it is told to, or embeds like the base fake. */
    private static final class ScriptedEmbedder implements Embedder {
        final AtomicInteger calls = new AtomicInteger();
        final List<String> texts = new ArrayList<>();
        volatile RuntimeException toThrow;

        @Override
        public synchronized List<float[]> embed(List<String> in) {
            calls.addAndGet(in.size());
            texts.addAll(in);
            if (toThrow != null) throw toThrow;
            return in.stream().map(t -> {
                float[] v = new float[384];
                v[Math.floorMod(t.hashCode(), 384)] = 1.0f;
                return v;
            }).toList();
        }

        @Override
        public String modelToken() {
            return MODEL;
        }
    }

    private ScriptedEmbedder scripted;
    private CombinedWriteService scriptedSvc;
    private CatalogHandler handler;

    @BeforeEach
    void wire() {
        scripted = new ScriptedEmbedder();
        scriptedSvc = new CombinedWriteService(tenantScope, repo, new EmbedderRouter(scripted, "document"));
        handler = new CatalogHandler(repo, scriptedSvc);
    }

    private record Resp(int status, String body) {
        JsonNode json() throws Exception {
            return JSON.readTree(body);
        }

        String error() throws Exception {
            return json().get("error").asText();
        }
    }

    private Resp post(String route, Map<String, Object> body) throws Exception {
        CapturingExchange ex = new CapturingExchange("POST", URI.create("/v1/catalog/manifest/" + route),
            JSON.writeValueAsString(body));
        RequestContext.set(new RequestContext.Principal(TENANT, null, false, false, "tenant", "test-credential-hash"));
        try {
            handler.handle(ex);
        } finally {
            RequestContext.clear();
        }
        return new Resp(ex.status, ex.bodyString());
    }

    private static Map<String, Object> chunkOf(String text) {
        return chunk(ch(text), text);
    }

    /**
     * The request on {@code route} ({@code write_many}, {@code append} or {@code append_many}): the chunks, in order,
     * and one manifest row per text in {@code referenced}. A chunk whose text is not in {@code referenced} is
     * unreferenced, and the service drops it before it resolves anything.
     */
    private Resp send(String route, Fx f, List<String> chunkTexts, List<String> referenced) throws Exception {
        List<Map<String, Object>> rows = new ArrayList<>();
        for (int i = 0; i < referenced.size(); i++) rows.add(row(i, ch(referenced.get(i))));
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("chunks", chunkTexts.stream().map(EmptyChunkManifestWriteTest::chunkOf).toList());
        if (route.equals("append")) {
            body.put("doc_id", f.docId());
            body.put("rows", rows);
        } else {
            body.put("docs", List.of(doc(f.docId(), rows)));
        }
        return post(route, body);
    }

    private Resp writeOne(Fx f, String text) throws Exception {
        return send("write_many", f, List.of(text), List.of(text));
    }

    private void assertRefusedBeforeEmbedding(Resp r) {
        assertThat(r.status()).as(r.body()).isEqualTo(400);
        assertThat(scripted.calls.get()).as("no embedding call was made").isZero();
    }

    // ── the typed 400 and its index ─────────────────────────────────────────────

    @Test
    void aChunkWithEmptyText_is400NamingIndexAndChash_andNeverReachesTheEmbedder() throws Exception {
        Fx f = fixture("empty");

        Resp r = send("write_many", f, List.of("real text", ""), List.of("real text", ""));

        assertRefusedBeforeEmbedding(r);
        assertThat(r.error()).contains("chunks[1]").contains(ch(""));
        assertThat(chunkCount(f.collection())).as("nothing was written").isZero();
        assertThat(manifestChashes(f.docId())).isEmpty();
    }

    @Test
    void aBlankWhitespaceChunk_isRefusedLikeAnEmptyOne() throws Exception {
        Fx f = fixture("blank");

        Resp r = writeOne(f, "  \n\t ");

        assertRefusedBeforeEmbedding(r);
        assertThat(r.error()).contains("chunks[0]").contains(ch("  \n\t "));
    }

    @Test
    void theSameShapeWithRealText_succeeds() throws Exception {
        Fx f = fixture("control");

        Resp r = writeOne(f, "real text");

        assertThat(r.status()).as(r.body()).isEqualTo(200);
        assertThat(scripted.calls.get()).isEqualTo(1);
        assertThat(manifestChashes(f.docId())).containsExactly(ch("real text"));
    }

    @Test
    void duplicatesAheadOfTheBlank_theIndexIsTheRequestPosition() throws Exception {
        Fx f = fixture("dupA");   // [A, A, blank]: the blank is the 2nd deduped chunk and the 3rd of the request

        Resp r = send("write_many", f, List.of("A", "A", ""), List.of("A", ""));

        assertRefusedBeforeEmbedding(r);
        assertThat(r.error()).contains("chunks[2]").doesNotContain("chunks[1]").contains(ch(""));
    }

    @Test
    void mixedDuplicatesAheadOfTheBlank_theIndexIsTheRequestPosition() throws Exception {
        Fx f = fixture("dupAB");   // [A, B, A, blank]: deduped position 2, request position 3

        Resp r = send("write_many", f, List.of("A", "B", "A", ""), List.of("A", "B", ""));

        assertRefusedBeforeEmbedding(r);
        assertThat(r.error()).contains("chunks[3]").doesNotContain("chunks[2]");
    }

    @Test
    void anUnreferencedChunkAheadOfTheBlank_theIndexIsStillTheRequestPosition_onEveryRoute() throws Exception {
        // [U, A, blank], rows reference A and the blank only: the service resolves [A, blank], where the blank is
        // position 1, but it is chunks[2] of the request.
        for (String route : List.of("write_many", "append", "append_many")) {
            Fx f = fixture("unref-" + route.replace("_", ""));

            Resp r = send(route, f, List.of("U", "A", ""), List.of("A", ""));

            assertRefusedBeforeEmbedding(r);
            assertThat(r.error()).as(route).contains("chunks[2]").doesNotContain("chunks[1]");
            assertThat(chunkCount(f.collection())).as(route + " wrote nothing").isZero();
        }
    }

    @Test
    void everyBlankChunkIsNamed_inOneRefusal_includingRepeatsOfOneChash() throws Exception {
        Fx f = fixture("many");   // [blank, A, blank, "  "]: the blank chash twice, and a second blank chash

        Resp r = send("write_many", f, List.of("", "A", "", "  "), List.of("A", "", "  "));

        assertRefusedBeforeEmbedding(r);
        assertThat(r.error()).contains("chunks[0]", "chunks[2]", "chunks[3]").doesNotContain("chunks[1]")
            .contains(ch(""), ch("  "));
    }

    // ── what the refusal does not cover ─────────────────────────────────────────

    @Test
    void aBlankChunkWithASuppliedVector_isAccepted() throws Exception {
        Fx f = fixture("suppl");
        Map<String, Object> blank = new LinkedHashMap<>(chunkOf(""));
        List<Float> vec = new ArrayList<>();
        for (int i = 0; i < 384; i++) vec.add(i == 3 ? 1.0f : 0.0f);
        blank.put("embedding", vec);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("embedding_model", MODEL);
        body.put("chunks", List.of(blank));
        body.put("docs", List.of(doc(f.docId(), List.of(row(0, ch(""))))));

        Resp r = post("write_many", body);

        assertThat(r.status()).as(r.body()).isEqualTo(200);
        assertThat(scripted.calls.get()).as("the supplied vector is stored as it is").isZero();
        assertThat(chunkExists(f.collection(), ch(""))).isTrue();
    }

    @Test
    void aStoredBlankChunkWithUnchangedText_stillTakesTheMetadataRefresh() throws Exception {
        Fx f = fixture("stored");
        // store the blank chunk the only way a blank chunk can be stored now: with a supplied vector
        Map<String, Object> blank = new LinkedHashMap<>(chunk(ch(""), ""));
        List<Float> vec = new ArrayList<>();
        for (int i = 0; i < 384; i++) vec.add(i == 3 ? 1.0f : 0.0f);
        blank.put("embedding", vec);
        blank.put("metadata", Map.of("k", "v1"));
        Map<String, Object> first = new LinkedHashMap<>();
        first.put("collection", f.collection());
        first.put("embedding_model", MODEL);
        first.put("chunks", List.of(blank));
        first.put("docs", List.of(doc(f.docId(), List.of(row(0, ch(""))))));
        assertThat(post("write_many", first).status()).isEqualTo(200);
        assertThat(metadataK(f.collection(), ch(""))).isEqualTo("v1");

        // the same blank text again, no vector, new metadata: the existence partition finds it stored with
        // identical text, so it is metadata-only and never reaches the embedder or the refusal
        Map<String, Object> again = Map.of("chash", ch(""), "text", "", "metadata", Map.of("k", "v2"));
        Map<String, Object> second = new LinkedHashMap<>();
        second.put("collection", f.collection());
        second.put("chunks", List.of(again));
        second.put("docs", List.of(doc(f.docId(), List.of(row(0, ch(""))))));

        Resp r = post("write_many", second);

        assertThat(r.status()).as(r.body()).isEqualTo(200);
        assertThat(scripted.calls.get()).isZero();
        assertThat(metadataK(f.collection(), ch(""))).as("the metadata refresh landed").isEqualTo("v2");
    }

    @Test
    void aReembedMove_keepsItsOldBehaviour_aBlankChunkIsNotRefused() throws Exception {
        // moveDocsCombined carries chunks stored by older writes: a stored blank chunk must not fail the batch.
        String owner = "mv" + seq.incrementAndGet();
        String src = "knowledge__" + owner + "__bge-base-en-v15-768__v1";
        String tgt = "knowledge__" + owner + "__" + MODEL + "__v1";
        registerCollection(src);
        registerCollection(tgt);

        var result = scriptedSvc.moveDocsCombined(TENANT, src, tgt, List.of(chunkOf("")), List.of(), Map.of());

        assertThat(result.response()).isNotNull();
        assertThat(scripted.texts).as("the blank text went on to the embedder, as before").contains("");
    }

    // ── the upstream arms ───────────────────────────────────────────────────────

    @Test
    void anUpstream400_isA422CarryingVoyagesMessage_notABare500() throws Exception {
        Fx f = fixture("up400");
        scripted.toThrow = new CceStatusException(400, VOYAGE_400);

        Resp r = writeOne(f, "text voyage refuses");

        assertThat(r.status()).as(r.body()).isEqualTo(422);
        assertThat(r.error()).contains("Input cannot contain empty strings");
        assertThat(r.json().get("upstream_status").asInt()).isEqualTo(400);
        assertThat(scripted.calls.get()).as("the upstream really was called").isEqualTo(1);
    }

    @Test
    void anUpstream413Or422_isA422() throws Exception {
        for (int status : new int[] {413, 422}) {
            Fx f = fixture("up" + status);
            scripted.toThrow = new CceStatusException(status, "Voyage AI CCE request failed: HTTP " + status);

            Resp r = writeOne(f, "text " + status);

            assertThat(r.status()).as(r.body()).isEqualTo(422);
            assertThat(r.json().get("upstream_status").asInt()).isEqualTo(status);
        }
    }

    @Test
    void anyOtherUpstream4xx_isAnOperatorSideFailure_502() throws Exception {
        for (int status : new int[] {402, 404, 409}) {
            Fx f = fixture("up" + status);
            scripted.toThrow = new CceStatusException(status, "Voyage AI CCE request failed: HTTP " + status);

            Resp r = writeOne(f, "text " + status);

            assertThat(r.status()).as(r.body()).isEqualTo(502);
            assertThat(r.json().get("upstream_status").asInt()).isEqualTo(status);
        }
    }

    @Test
    void anUpstreamAuthFailure_is502WithTheMessage() throws Exception {
        Fx f = fixture("upauth");
        scripted.toThrow = new UpstreamAuthException("Voyage rejected the service key (HTTP 401)");

        Resp r = writeOne(f, "any text");

        assertThat(r.status()).as(r.body()).isEqualTo(502);
        assertThat(r.error()).contains("Voyage rejected the service key");
    }

    @Test
    void anUpstream5xx_staysTheOpaque500() throws Exception {
        Fx f = fixture("up500");
        scripted.toThrow = new CceStatusException(500, "Voyage AI CCE request failed: HTTP 500 body=boom");

        Resp r = writeOne(f, "any text");

        assertThat(r.status()).as(r.body()).isEqualTo(500);
        assertThat(r.error()).isEqualTo("internal server error");
    }

    @Test
    void anEchoedUpstreamBody_isClippedTo500Chars_inBothArms() throws Exception {
        String huge = "x".repeat(5000);
        Fx f = fixture("clip422");
        scripted.toThrow = new CceStatusException(400, huge);
        Resp r422 = writeOne(f, "clip me");
        assertThat(r422.status()).isEqualTo(422);
        assertThat(r422.error()).hasSizeLessThanOrEqualTo(503).endsWith("...");

        Fx g = fixture("clip502");
        scripted.toThrow = new UpstreamAuthException(huge);
        Resp r502 = writeOne(g, "clip me too");
        assertThat(r502.status()).isEqualTo(502);
        assertThat(r502.error()).hasSizeLessThanOrEqualTo(503).endsWith("...");
    }

    @Test
    void aNullUpstreamMessage_isAnAnswerNotAnNpe() throws Exception {
        Fx f = fixture("nullmsg");
        scripted.toThrow = new CceStatusException(400, null);
        Resp r422 = writeOne(f, "null message");
        assertThat(r422.status()).as(r422.body()).isEqualTo(422);
        assertThat(r422.error()).isNotBlank();

        Fx g = fixture("nullauth");
        scripted.toThrow = new UpstreamAuthException(null);
        Resp r502 = writeOne(g, "null auth message");
        assertThat(r502.status()).as(r502.body()).isEqualTo(502);
        assertThat(r502.error()).isNotBlank();
    }

    // ── reads ───────────────────────────────────────────────────────────────────

    private String metadataK(String collection, String hexChash) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            return DSL.using(su, SQLDialect.POSTGRES)
                .select(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "k")).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT))
                .and(CHUNKS.COLLECTION.eq(collection))
                .and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(hexChash)))
                .fetchOne(0, String.class);
        }
    }
}
