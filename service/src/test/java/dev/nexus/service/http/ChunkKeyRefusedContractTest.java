// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import dev.nexus.service.vectors.ChunkKeyAllowlistCheck;
import dev.nexus.service.vectors.ChunkKeyCheckMode;
import dev.nexus.service.vectors.ChunkKeyCheckPolicy;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the wire contract of the 422 {@code chunk_metadata_key_refused}, pinned
 * without a database. A client at 8.5.8 or older shows only the body's {@code error}, so the prose carries what the
 * client needs; the reason is in the vocabulary javadoc beside {@code ownerless_chunk_write} (the client keeps its own
 * copy of the values in {@code engine_reasons.py}); and {@code /v1/status} names
 * the mode in exactly the two spellings the gates assert.
 */
class ChunkKeyRefusedContractTest {

    private static ChunkKeyAllowlistCheck.Refusal refusalOf(String... keys) {
        Map<String, Object> meta = new LinkedHashMap<>();
        meta.put("chunk_text_hash", "h");
        for (String k : keys) {
            meta.put(k, "v");
        }
        return new ChunkKeyAllowlistCheck(new ChunkKeyCheckPolicy(ChunkKeyCheckMode.ENFORCE))
            .observe("t", "code__prose__minilm-l6-v2-384__v1", "upsert-chunks", java.util.List.of(meta), 1, null, null);
    }

    @Test
    void theProseNamesEachKeyItsHomeTheUpgradeAndThatARetryWillNotHelp() {
        String error = HttpUtil.chunkKeyRefusedError(refusalOf("title", "page_number", "doc_id", "zz_unknown"), "7.9.0");

        assertThat(error).contains("title").contains("page_number").contains("doc_id").contains("zz_unknown")
            .contains("catalog").contains("manifest").contains("retired")
            .contains("8.0.0").containsIgnoringCase("upgrade").contains("nx self install")
            .contains("Retrying").contains("will not help").contains("nothing was written");
        assertThat(HttpUtil.CHUNK_KEY_CLIENT_MIN_VERSION).isEqualTo("8.0.0");
    }

    @Test
    void aClientAtOrAboveTheFloorIsToldItIsABugNotThatItIsOld() {
        var refusal = refusalOf("title");
        for (String v : new String[] {"8.0.0", "8.5.9", "9.1.0", "8.0.0.dev1"}) {
            String error = HttpUtil.chunkKeyRefusedError(refusal, v);
            assertThat(error).as(v).contains("title").contains("(version " + v + ")").containsIgnoringCase("bug")
                .containsIgnoringCase("report").contains("will not help").doesNotContain("older")
                .doesNotContainIgnoringCase("upgrade");
        }
        for (String v : new String[] {"7.99.0", "7.11.2", null, "", "not-a-version"}) {
            String error = HttpUtil.chunkKeyRefusedError(refusal, v);
            assertThat(error).as(String.valueOf(v)).contains("older").containsIgnoringCase("upgrade").contains("8.0.0")
                .doesNotContainIgnoringCase("bug");
        }
    }

    @Test
    void theRequestsClientVersionIsRepeatedWhenPresentAndCleanedBecauseItIsClientText() {
        var refusal = refusalOf("title");

        assertThat(HttpUtil.chunkKeyRefusedError(refusal, "7.9.8")).contains("(version 7.9.8)");
        assertThat(HttpUtil.chunkKeyRefusedError(refusal, null)).doesNotContain("(version");
        assertThat(HttpUtil.chunkKeyRefusedError(refusal, "  ")).doesNotContain("(version");
        String forged = HttpUtil.chunkKeyRefusedError(refusal, "1.0\" injected=1\n" + "9".repeat(200));
        assertThat(forged).doesNotContain("\"").doesNotContain("\n").doesNotContain(" injected=1");
        assertThat(forged.replaceAll("(?s).*\\(version ([^)]*)\\).*", "$1").length()).isLessThanOrEqualTo(40);
    }

    @Test
    void aCutKeyListSaysHowManyMoreOffended() {
        String[] many = new String[150];
        for (int i = 0; i < many.length; i++) {
            many[i] = "zz_key_" + String.format("%03d", i);
        }
        String error = HttpUtil.chunkKeyRefusedError(refusalOf(many), "7.9.8");
        assertThat(error).contains("zz_key_000").contains("zz_key_099").doesNotContain("zz_key_100").contains("and 50 more");
    }

    @Test
    void theReasonIsInTheVocabularyJavadocBesideOwnerlessChunkWrite() throws Exception {
        // The reason list in this javadoc is where the vocabulary lives; the client copies its values from it.
        String src = Files.readString(Path.of("src/main/java/dev/nexus/service/http/HttpUtil.java"));
        int ownerless = src.indexOf("<li>{@code ownerless_chunk_write}");
        int refused = src.indexOf("<li>{@code chunk_metadata_key_refused}");
        assertThat(ownerless).as("the ownerless entry is in the vocabulary list").isPositive();
        assertThat(refused).as("the new reason is in the vocabulary list").isPositive();
        String between = src.substring(Math.min(ownerless, refused) + 1, Math.max(ownerless, refused));
        assertThat(between).as("no other reason sits between the two entries").doesNotContain("<li>{@code ");
        assertThat(src).contains("static final String CHUNK_METADATA_KEY_REFUSED_REASON = \"chunk_metadata_key_refused\"");
    }

    @Test
    void statusReportsTheModeAsExactlyLogOnlyOrEnforce() throws Exception {
        for (ChunkKeyCheckMode mode : ChunkKeyCheckMode.values()) {
            var policy = new ChunkKeyCheckPolicy(mode);
            var ex = new CapturingExchange("GET", java.net.URI.create("/v1/status"), "");
            new StatusHandler(null).chunkKeyCheckPolicy(policy).handle(ex);
            var json = new com.fasterxml.jackson.databind.ObjectMapper().readTree(ex.bodyString());
            assertThat(json.get("chunk_key_check_mode").asText()).isEqualTo(mode == ChunkKeyCheckMode.ENFORCE ? "enforce" : "log-only");
        }
        var ex = new CapturingExchange("GET", java.net.URI.create("/v1/status"), "");
        new StatusHandler(null).handle(ex);
        var unbound = new com.fasterxml.jackson.databind.ObjectMapper().readTree(ex.bodyString());
        for (String counter : new String[] {"chunk_metadata_key_would_refuse_total", "chunk_metadata_key_refused_total",
                "chunk_metadata_key_checked_total", "chunk_metadata_key_check_failed_total"}) {
            assertThat(unbound.get(counter).isNumber()).as(counter + " is an always-present number").isTrue();
        }
        assertThat(unbound.has("chunk_key_check_mode"))
            .as("an unbound handler omits the key").isFalse();
    }
}
