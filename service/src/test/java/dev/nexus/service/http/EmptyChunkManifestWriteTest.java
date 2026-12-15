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
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.net.URI;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * A manifest write (write_many) carrying a chunk with empty text reached Voyage voyage-context-3, which answered
 * 400 "Input cannot contain empty strings"; the handler's generic arm turned that into a bare 500 for the whole
 * request. Pinned here:
 * <ul>
 *   <li>a blank chunk that must be embedded is a typed 400 naming its index and chash, and the embedder is never
 *       called (the live sibling control with the same shape but real text succeeds, so the refusal is not
 *       blanket);</li>
 *   <li>a CCE upstream 4xx is a 422 carrying Voyage's message, an upstream auth failure is a 502, and an
 *       upstream 5xx is still the opaque 500 (the ladder's last arm, unchanged).</li>
 * </ul>
 * The upstream is a test {@link Embedder} that throws the same {@link CceStatusException} the real {@code
 * CceEmbedder} throws on a non-2xx (CceEmbedderParallelTest pins that the real one does, against a fake HTTP
 * Voyage); its constructor with an injectable URL is package-private to the vectors package.
 */
class EmptyChunkManifestWriteTest extends AtomicWriteTestBase {

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String VOYAGE_400 =
        "Voyage AI CCE request failed: HTTP 400 body={\"detail\":\"Input cannot contain empty strings\"}";

    /** Counts calls and throws whatever it is told to, or embeds like the base fake. */
    private static final class ScriptedEmbedder implements Embedder {
        final AtomicInteger calls = new AtomicInteger();
        volatile RuntimeException toThrow;

        @Override
        public List<float[]> embed(List<String> texts) {
            calls.addAndGet(texts.size());
            if (toThrow != null) throw toThrow;
            return texts.stream().map(t -> {
                float[] v = new float[384];
                v[Math.floorMod(t.hashCode(), 384)] = 1.0f;
                return v;
            }).toList();
        }

        @Override
        public String modelToken() {
            return "minilm-l6-v2-384";
        }
    }

    private ScriptedEmbedder scripted;
    private CatalogHandler handler;

    @BeforeEach
    void wire() {
        scripted = new ScriptedEmbedder();
        CombinedWriteService scriptedSvc =
            new CombinedWriteService(tenantScope, repo, new EmbedderRouter(scripted, "document"));
        handler = new CatalogHandler(repo, scriptedSvc);
    }

    private record Resp(int status, String body) {
        JsonNode json() throws Exception {
            return JSON.readTree(body);
        }
    }

    private Resp writeMany(Fx f, List<Map<String, Object>> chunks, List<Map<String, Object>> rows) throws Exception {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("collection", f.collection());
        body.put("chunks", chunks);
        body.put("docs", List.of(doc(f.docId(), rows)));
        CapturingExchange ex = new CapturingExchange("POST", URI.create("/v1/catalog/manifest/write_many"),
            JSON.writeValueAsString(body));
        RequestContext.set(new RequestContext.Principal(TENANT, null, false, false, "tenant", "test-credential-hash"));
        try {
            handler.handle(ex);
        } finally {
            RequestContext.clear();
        }
        return new Resp(ex.status, ex.bodyString());
    }

    private Resp writeOne(Fx f, String text) throws Exception {
        String c = ch(text);
        return writeMany(f, List.of(chunk(c, text)), List.of(row(0, c)));
    }

    @Test
    void aChunkWithEmptyText_is400NamingIndexAndChash_andNeverReachesTheEmbedder() throws Exception {
        Fx f = fixture("empty");
        String good = "real text";
        String empty = "";
        Resp r = writeMany(f,
            List.of(chunk(ch(good), good), chunk(ch(empty), empty)),
            List.of(row(0, ch(good)), row(1, ch(empty))));

        assertThat(r.status()).as(r.body()).isEqualTo(400);
        String error = r.json().get("error").asText();
        assertThat(error).contains("chunks[1]").contains(ch(empty));
        assertThat(scripted.calls.get()).as("no embedding call was made").isZero();
        assertThat(chunkCount(f.collection())).as("nothing was written").isZero();
        assertThat(manifestChashes(f.docId())).isEmpty();
    }

    @Test
    void aBlankWhitespaceChunk_isRefusedLikeAnEmptyOne() throws Exception {
        Fx f = fixture("blank");
        Resp r = writeOne(f, "  \n\t ");

        assertThat(r.status()).as(r.body()).isEqualTo(400);
        assertThat(r.json().get("error").asText()).contains("chunks[0]").contains(ch("  \n\t "));
        assertThat(scripted.calls.get()).isZero();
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
    void anUpstream400_isA422CarryingVoyagesMessage_notABare500() throws Exception {
        Fx f = fixture("up400");
        scripted.toThrow = new CceStatusException(400, VOYAGE_400);

        Resp r = writeOne(f, "text voyage refuses");

        assertThat(r.status()).as(r.body()).isEqualTo(422);
        JsonNode j = r.json();
        assertThat(j.get("error").asText()).contains("Input cannot contain empty strings");
        assertThat(j.get("upstream_status").asInt()).isEqualTo(400);
        assertThat(scripted.calls.get()).as("the upstream really was called").isEqualTo(1);
    }

    @Test
    void anUpstreamAuthFailure_is502WithTheMessage() throws Exception {
        Fx f = fixture("upauth");
        scripted.toThrow = new UpstreamAuthException("Voyage rejected the service key (HTTP 401)");

        Resp r = writeOne(f, "any text");

        assertThat(r.status()).as(r.body()).isEqualTo(502);
        assertThat(r.json().get("error").asText()).contains("Voyage rejected the service key");
    }

    @Test
    void anUpstream5xx_staysTheOpaque500() throws Exception {
        Fx f = fixture("up500");
        scripted.toThrow = new CceStatusException(500, "Voyage AI CCE request failed: HTTP 500 body=boom");

        Resp r = writeOne(f, "any text");

        assertThat(r.status()).as(r.body()).isEqualTo(500);
        assertThat(r.json().get("error").asText()).isEqualTo("internal server error");
    }
}
