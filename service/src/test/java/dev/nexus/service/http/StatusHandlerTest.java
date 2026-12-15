// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.vectors.EmbedActivitySnapshot;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.PciBuilderSession;
import dev.nexus.service.vectors.PciIndexSweep;
import dev.nexus.service.vectors.PciMaintenanceStatus;
import dev.nexus.service.vectors.PciReconciler;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Bead nexus-s71lr, deliverable 2 — {@code GET /v1/status}. Hermetic: a bare
 * {@link HttpServer} bound to {@link StatusHandler} directly, no {@code
 * NexusService}/DataSource/Postgres involved at all (this handler has none of
 * those dependencies), so this suite needs no substrate the fast loop lacks.
 */
class StatusHandlerTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private HttpServer server;
    private String baseUrl;
    private final HttpClient http = HttpClient.newHttpClient();

    private void start(StatusHandler handler) throws Exception {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/status", handler);
        server.start();
        baseUrl = "http://127.0.0.1:" + server.getAddress().getPort();
    }

    @AfterEach
    void stop() {
        if (server != null) server.stop(0);
    }

    private JsonNode get() throws Exception {
        HttpResponse<String> resp = http.send(
                HttpRequest.newBuilder(URI.create(baseUrl + "/v1/status")).GET().build(),
                HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(200);
        return MAPPER.readTree(resp.body());
    }

    @Test
    void noRouterNoSupplier_reportsUnknownModeAndNullActivity() throws Exception {
        start(new StatusHandler(null));
        JsonNode body = get();
        assertThat(body.get("embedding_mode").asText()).isEqualTo("unknown");
        assertThat(body.get("local_embed_activity").isNull()).isTrue();
        assertThat(body.get("embedder_activity").isEmpty()).isTrue();
    }

    @Test
    void withRouterNoSupplier_reportsRealModeAndNullActivity() throws Exception {
        // A trivial local Embedder wired through EmbedderRouter's local-embedder
        // constructor resolves modeName() to "onnx-local" -- exactly the /version
        // handler's own contract, reused here.
        var localEmbedder = new dev.nexus.service.vectors.Embedder() {
            @Override public String modelToken() { return "test-local"; }
            @Override public List<float[]> embed(List<String> texts) { return List.of(); }
        };
        var router = new EmbedderRouter(localEmbedder, "document");
        start(new StatusHandler(router));

        JsonNode body = get();
        assertThat(body.get("embedding_mode").asText()).isEqualTo("onnx-local");
        assertThat(body.get("local_embed_activity").isNull()).isTrue();
        // The fake embedder above does not override activitySnapshot() -> the
        // interface default (null) -> absent from the map, not fabricated.
        assertThat(body.get("embedder_activity").isEmpty()).isTrue();
    }

    @Test
    void embedderActivity_populatesFromRouterWhenAnEmbedderTracksIt() throws Exception {
        // Bead nexus-s71lr pass 3: the majority-posture fix -- cloud embedders
        // (VoyageEmbedder/CceEmbedder) now report through EmbedderRouter's
        // generic modelEmbedders map, not just the local-mode direct supplier.
        // Simulated here with a fake Embedder overriding activitySnapshot(),
        // since a real VoyageEmbedder needs network; the integration proof
        // that VoyageEmbedder/CceEmbedder's OWN activitySnapshot() reads their
        // real tracker lives in VoyageEmbedderBatchSplitTest/
        // CceEmbedderParallelTest.
        EmbedActivitySnapshot fake = new EmbedActivitySnapshot(
                true, 42L, 7L, 3.5, 100L, -1, -1, 0L, 0L);
        var trackedEmbedder = new dev.nexus.service.vectors.Embedder() {
            @Override public String modelToken() { return "voyage-code-3"; }
            @Override public List<float[]> embed(List<String> texts) { return List.of(); }
            @Override public EmbedActivitySnapshot activitySnapshot() { return fake; }
        };
        var router = new EmbedderRouter(trackedEmbedder, "document");
        start(new StatusHandler(router));

        JsonNode body = get();
        // local_embed_activity is unaffected -- no supplier was wired for it.
        assertThat(body.get("local_embed_activity").isNull()).isTrue();
        JsonNode perEmbedder = body.get("embedder_activity").get("voyage-code-3");
        assertThat(perEmbedder).isNotNull();
        assertThat(perEmbedder.get("active").asBoolean()).isTrue();
        assertThat(perEmbedder.get("chunks_done_total").asLong()).isEqualTo(42L);
        assertThat(perEmbedder.get("queue_depth").asInt()).isEqualTo(-1);
        assertThat(perEmbedder.get("thread_width").asInt()).isEqualTo(-1);
        assertThat(perEmbedder.get("deadline_aborts_total").asLong()).isEqualTo(0L);
    }

    @Test
    void deadlineAbortsTotal_isReportedInBothActivityShapes() throws Exception {
        // nexus-8hdg9 phases 3/4 ([additive]): the counter the throughput A/B gate
        // reads. Distinct non-zero values per shape so a swapped source is visible.
        EmbedActivitySnapshot local = new EmbedActivitySnapshot(
                false, 10L, 2L, 1.0, 5_000L, 0, 4, 3L, 5L);
        EmbedActivitySnapshot cloud = new EmbedActivitySnapshot(
                false, 20L, 20L, 2.0, 6_000L, -1, -1, 7L, 11L);
        var trackedEmbedder = new dev.nexus.service.vectors.Embedder() {
            @Override public String modelToken() { return "voyage-context-3"; }
            @Override public List<float[]> embed(List<String> texts) { return List.of(); }
            @Override public EmbedActivitySnapshot activitySnapshot() { return cloud; }
        };
        var router = new EmbedderRouter(trackedEmbedder, "document");
        start(new StatusHandler(router, () -> local));

        JsonNode body = get();
        assertThat(body.get("local_embed_activity").get("deadline_aborts_total").asLong()).isEqualTo(3L);
        assertThat(body.get("embedder_activity").get("voyage-context-3")
                .get("deadline_aborts_total").asLong()).isEqualTo(7L);
        // nexus-u2mlh.2 ([additive]): same two shapes, distinct values again.
        assertThat(body.get("local_embed_activity").get("admission_refusals_total").asLong()).isEqualTo(5L);
        assertThat(body.get("embedder_activity").get("voyage-context-3")
                .get("admission_refusals_total").asLong()).isEqualTo(11L);
    }

    @Test
    void withSupplier_reportsRealSnapshotFields() throws Exception {
        EmbedActivitySnapshot fake = new EmbedActivitySnapshot(
                true, 1024L, 64L, 7.7, 230L, 0, 4, 0L, 0L);
        start(new StatusHandler(null, () -> fake));

        JsonNode body = get();
        JsonNode activity = body.get("local_embed_activity");
        assertThat(activity.isNull()).isFalse();
        assertThat(activity.get("active").asBoolean()).isTrue();
        assertThat(activity.get("chunks_done_total").asLong()).isEqualTo(1024L);
        assertThat(activity.get("sub_batches_total").asLong()).isEqualTo(64L);
        assertThat(activity.get("last_chunks_per_sec").asDouble()).isEqualTo(7.7);
        assertThat(activity.get("last_activity_age_ms").asLong()).isEqualTo(230L);
        assertThat(activity.get("queue_depth").asInt()).isEqualTo(0);
        assertThat(activity.get("thread_width").asInt()).isEqualTo(4);
        assertThat(activity.get("deadline_aborts_total").asLong()).isEqualTo(0L);
    }

    @Test
    void supplierReturningNull_reportsNullActivityNotAFabricatedValue() throws Exception {
        // A supplier is wired, but its own answer is null (e.g. a real
        // Bge768Embedder that has never embedded anything yet still returns a
        // non-null snapshot per EmbedActivityTrackerTest, but this proves the
        // handler itself never fabricates a value when the supplier truly has
        // none to give).
        start(new StatusHandler(null, () -> null));
        JsonNode body = get();
        assertThat(body.get("local_embed_activity").isNull()).isTrue();
    }

    @Test
    void racedEmbedsTotal_topLevelFieldReflectsTheGlobalCounterDelta() throws Exception {
        // RDR-222 Phase 0 (bead nexus-ulrjq), [additive]: raced_embeds_total is a
        // process-wide counter (dev.nexus.service.vectors.RacedEmbedActivity), not
        // per-embedder — asserted here as a DELTA (never an absolute value), since
        // other test classes sharing this JVM/fork may also record against it.
        start(new StatusHandler(null));
        long before = get().get("raced_embeds_total").asLong();

        dev.nexus.service.vectors.RacedEmbedActivity.record(3);

        long after = get().get("raced_embeds_total").asLong();
        assertThat(after - before).isEqualTo(3L);
    }

    @Test
    void requestLedgerCounters_fourTopLevelFieldsReflectTheGlobalCounterDeltas_andNoRowCount() throws Exception {
        // RDR-222 Phase 1 (bead nexus-yye8l.4), [additive]: the four RequestLedger events, same
        // delta discipline as raced_embeds_total. No ledger row count: /v1/status is
        // unauthenticated and the ledger is FORCE RLS.
        start(new StatusHandler(null));
        JsonNode before = get();

        dev.nexus.service.db.RequestLedgerActivity.recordReplay();
        dev.nexus.service.db.RequestLedgerActivity.recordInFlight();
        dev.nexus.service.db.RequestLedgerActivity.recordInFlight();
        dev.nexus.service.db.RequestLedgerActivity.recordKeyReused();
        dev.nexus.service.db.RequestLedgerActivity.recordKeyReused();
        dev.nexus.service.db.RequestLedgerActivity.recordKeyReused();
        dev.nexus.service.db.RequestLedgerActivity.recordTakeover();

        JsonNode after = get();
        assertThat(after.path("request_ledger_replays_total").asLong(-1)
            - before.path("request_ledger_replays_total").asLong(-1)).isEqualTo(1L);
        assertThat(after.path("request_ledger_in_flight_total").asLong(-1)
            - before.path("request_ledger_in_flight_total").asLong(-1)).isEqualTo(2L);
        assertThat(after.path("request_ledger_key_reused_total").asLong(-1)
            - before.path("request_ledger_key_reused_total").asLong(-1)).isEqualTo(3L);
        assertThat(after.path("request_ledger_takeovers_total").asLong(-1)
            - before.path("request_ledger_takeovers_total").asLong(-1)).isEqualTo(1L);

        java.util.List<String> ledgerFields = new java.util.ArrayList<>();
        after.fieldNames().forEachRemaining(f -> {
            if (f.startsWith("request_ledger")) ledgerFields.add(f);
        });
        assertThat(ledgerFields).as("the four counters and nothing else, no row count")
            .containsExactlyInAnyOrder("request_ledger_replays_total", "request_ledger_in_flight_total",
                "request_ledger_key_reused_total", "request_ledger_takeovers_total");
    }

    @Test
    void suppliedVectorMismatchesTotal_topLevelFieldReflectsTheGlobalCounterDelta() throws Exception {
        // RDR-223 P1.5 (bead nexus-z0o2p.6), [additive]: same delta discipline as
        // raced_embeds_total above.
        start(new StatusHandler(null));
        long before = get().get("supplied_vector_mismatches_total").asLong();

        dev.nexus.service.vectors.SuppliedVectorMismatchActivity.record(2);

        long after = get().get("supplied_vector_mismatches_total").asLong();
        assertThat(after - before).isEqualTo(2L);
    }

    @Test
    void chunkMetadataKeyWouldRefuseTotal_topLevelFieldCountsAnOffendingWriteOnce_notACleanOne() throws Exception {
        // RDR-236 Phase 4 Step 2a (bead nexus-6pfgb.66), [additive]: delta discipline, driven through the check.
        start(new StatusHandler(null));
        long before = get().get("chunk_metadata_key_would_refuse_total").asLong();
        var check = new dev.nexus.service.vectors.ChunkKeyAllowlistCheck();
        var clean = java.util.Map.of("chunk_text_hash", "h", "embedding_model", "m");
        var offending = java.util.Map.of("chunk_text_hash", "h", "title", "t", "doc_id", "d");

        check.observe("t", "knowledge-collection", "upsert-chunks", java.util.List.of(clean), 1, null, null);
        assertThat(get().get("chunk_metadata_key_would_refuse_total").asLong()).as("a clean write").isEqualTo(before);

        check.observe("t", "knowledge-collection", "upsert-chunks", java.util.List.of(clean, offending, offending), 3,
            null, null);
        assertThat(get().get("chunk_metadata_key_would_refuse_total").asLong() - before)
            .as("one request counts once, however many chunks or keys offend").isEqualTo(1L);
    }

    @Test
    void chunkMetadataKeyWouldRefuse_routeClassViewNamesOnlyEngineFixedLabels() throws Exception {
        // The route-and-class view: an array of {route, key_class, count}. Its labels are route names and the four
        // key classes, all fixed by the engine, so it is safe on the status route, which has no tenant scope.
        dev.nexus.service.vectors.ChunkKeyAllowlistActivity.resetForTests();
        start(new StatusHandler(null));
        var check = new dev.nexus.service.vectors.ChunkKeyAllowlistCheck();
        var meta = java.util.Map.<String, Object>of("title", "t", "doc_id", "d", "zz_unknown_key", 1);
        check.observe("t", "knowledge-collection", "update-metadata", java.util.List.of(meta), 1, "nx-agent/3", "7.9.0");
        check.observe("t", "knowledge-collection", "update-metadata", java.util.List.of(meta), 1, "nx-agent/3", "7.9.0");

        var s = get();
        assertThat(s.get("chunk_metadata_key_would_refuse_total").asLong()).isEqualTo(2);

        var routeClass = s.get("chunk_metadata_key_would_refuse_by_route_class");
        assertThat(routeClass.isArray()).isTrue();
        assertThat(routeClass).hasSize(3);
        java.util.Set<String> classes = new java.util.TreeSet<>();
        for (var e : routeClass) {
            assertThat(e.get("route").asText()).isEqualTo("update-metadata");
            assertThat(e.get("count").asLong()).isEqualTo(2);
            classes.add(e.get("key_class").asText());
        }
        assertThat(classes).containsExactly("document", "legacy", "other");
    }

    @Test
    void chunkMetadataKeyLogOverflowTotal_countsWritersTheLogLimiterHadNoSlotFor() throws Exception {
        // RDR-236 Phase 4 Step 2b prep (nexus-6pfgb.66), [additive]: past the limiter's key cap new writers share one
        // log line, so the 2b read cannot see them in the log; this engine-fixed count says how many there were.
        dev.nexus.service.vectors.ChunkKeyAllowlistActivity.resetForTests();
        start(new StatusHandler(null));
        assertThat(get().get("chunk_metadata_key_log_overflow_total").asLong()).as("nothing overflowed yet").isZero();
        var check = new dev.nexus.service.vectors.ChunkKeyAllowlistCheck();
        var meta = java.util.Map.<String, Object>of("title", "t");
        int cap = dev.nexus.service.vectors.OwnerlessLogLimiter.MAX_KEYS;
        // Each of the cap distinct writers logs one WARN line; silence the check's logger so the loop stays well inside
        // the limiter's one-minute window (past it, early slots expire and the late writers would find room).
        var checkLogger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(
            dev.nexus.service.vectors.ChunkKeyAllowlistCheck.class);
        var before = checkLogger.getLevel();
        checkLogger.setLevel(ch.qos.logback.classic.Level.OFF);
        try {
            for (int i = 0; i < cap; i++) {
                check.observe("t", "knowledge-c" + i, "upsert-chunks", java.util.List.of(meta), 1, null, null);
            }
            assertThat(get().get("chunk_metadata_key_log_overflow_total").asLong()).as("every writer had a slot").isZero();
            for (int i = 0; i < 3; i++) {
                check.observe("t", "knowledge-late" + i, "upsert-chunks", java.util.List.of(meta), 1, null, null);
            }
        } finally {
            checkLogger.setLevel(before);
        }
        var s = get();
        assertThat(s.get("chunk_metadata_key_log_overflow_total").asLong()).as("three writers had no slot").isEqualTo(3);
        assertThat(s.get("chunk_metadata_key_would_refuse_total").asLong()).as("all were still counted").isEqualTo(cap + 3L);
    }

    @Test
    void chunkMetadataKeyWouldRefuse_statusNeverCarriesAClientSuppliedKeyNameOrUserAgent() throws Exception {
        // GET /v1/status has no tenant scope: any caller sees the whole engine's status. A key name, a User-Agent or
        // a client version comes from one tenant's client, so it must not appear anywhere in the body, whatever the
        // field. The per-tenant detail lives in the rate-limited would-refuse log line.
        dev.nexus.service.vectors.ChunkKeyAllowlistActivity.resetForTests();
        start(new StatusHandler(null));
        var check = new dev.nexus.service.vectors.ChunkKeyAllowlistCheck();
        String secretKey = "tenant_a_secret_key_zq7";
        String secretAgent = "tenant-a-secret-agent-zq7/9";
        String secretVersion = "9.8.7-zq7";
        var meta = java.util.Map.<String, Object>of("title", "t", secretKey, 1);
        check.observe("tenant-a", "knowledge-collection", "upsert-chunks", java.util.List.of(meta), 1, secretAgent,
            secretVersion);
        assertThat(get().get("chunk_metadata_key_would_refuse_total").asLong()).as("the write was counted").isEqualTo(1);

        HttpResponse<String> resp = http.send(
                dev.nexus.service.TestHttp.request(baseUrl + "/v1/status").GET().build(),
                HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(200);
        assertThat(resp.body())
            .as("no client-supplied key name, user agent or client version in the status body")
            .doesNotContain(secretKey).doesNotContain("zq7")
            .doesNotContain("chunk_metadata_key_would_refuse_by_key")
            .doesNotContain("chunk_metadata_key_would_refuse_by_client");
    }

    @Test
    void testTenantResetRoute_isAlwaysPresent_falseUnlessTheRouteIsRegistered() throws Exception {
        // nexus-0bl77, [additive]. On /v1/status and not /version: the conexus image smoke fails on any /version
        // key outside the public contract.
        start(new StatusHandler(null));
        JsonNode off = get();
        assertThat(off.has("test_tenant_reset_route")).as("always present").isTrue();
        assertThat(off.get("test_tenant_reset_route").isBoolean()).isTrue();
        assertThat(off.get("test_tenant_reset_route").asBoolean()).isFalse();
        stop();

        start(new StatusHandler(null).testTenantResetRoute(true));
        assertThat(get().get("test_tenant_reset_route").asBoolean()).isTrue();
    }

    @Test
    void processStartTime_reflectsTheExplicitlyProvidedInstant() throws Exception {
        // RDR-222 Phase 0 fix round (bead nexus-ulrjq, critic #2): production
        // wiring (NexusService) passes VersionHandler's OWN processStartMillis()
        // through the 3-arg constructor — asserted here against VersionHandler's
        // own rendering (startTimeIso), never a second clock source or a second
        // format.
        long fixedMillis = 1_757_500_800_000L; // 2026-09-10T12:00:00Z, arbitrary fixed instant
        start(new StatusHandler(null, null, fixedMillis));

        JsonNode body = get();
        assertThat(body.get("process_start_time").asText())
            .isEqualTo(VersionHandler.startTimeIso(fixedMillis));
    }

    @Test
    void processStartTime_defaultConstructorsStillReportAValidInstant() throws Exception {
        // The 1-arg/2-arg constructors predate process_start_time and are used
        // throughout this file's other tests — they fall back to this handler's
        // own construction time rather than omitting the field, so every
        // existing caller keeps compiling and keeps getting a real value.
        start(new StatusHandler(null));
        JsonNode body = get();
        assertThat(body.get("process_start_time").isTextual()).isTrue();
        // Parses as an ISO instant without throwing.
        java.time.Instant.parse(body.get("process_start_time").asText());
    }

    // ── the reaper's liveness (nexus-wbfpw.56, RDR-192 Phase 3 gate S5), [additive] ─────────────────────────────

    @Test
    void reaper_keyIsAbsentWhenNoReaperSupplierIsWired() throws Exception {
        // The shape an engine that predates the field answers in: a client reads "no key" as "cannot tell".
        start(new StatusHandler(null));
        assertThat(get().has("reaper")).isFalse();
    }

    @Test
    void reaper_reportsTheLastCompletedPassAndTheIntervalItRunsAt() throws Exception {
        var status = new StatusHandler.ReaperStatus(true, 3600L, 600L, java.time.Instant.parse("2026-10-02T07:00:00Z"), 2L);
        start(new StatusHandler(null, null, 0L, null, () -> status));

        JsonNode reaper = get().get("reaper");
        assertThat(reaper.get("enabled").asBoolean()).isTrue();
        assertThat(reaper.get("interval_seconds").asLong()).isEqualTo(3600L);
        assertThat(reaper.get("wall_clock_budget_seconds").asLong()).isEqualTo(600L);
        assertThat(reaper.get("last_completed_pass_at").asText()).isEqualTo("2026-10-02T07:00:00Z");
        assertThat(reaper.get("failed_passes_total").asLong()).isEqualTo(2L);
    }

    @Test
    void reaper_beforeItsFirstPassTheLastCompletedTimeIsNull_notAFabricatedValue() throws Exception {
        var status = new StatusHandler.ReaperStatus(true, 3600L, 600L, null, 0L);
        start(new StatusHandler(null, null, 0L, null, () -> status));

        JsonNode reaper = get().get("reaper");
        assertThat(reaper.get("enabled").asBoolean()).isTrue();
        assertThat(reaper.get("last_completed_pass_at").isNull()).isTrue();
    }

    @Test
    void reaper_reportsWhatTheLastCompletedPassDidWithItsTenants() throws Exception {
        // nexus-wbfpw.55 round 2: a pass completes whatever its tenants did, so the status carries the counts.
        var status = new StatusHandler.ReaperStatus(true, 3600L, 600L, java.time.Instant.parse("2026-10-02T07:00:00Z"),
            0L, new StatusHandler.ReaperStatus.LastPass(3, 1, 2, 1));
        start(new StatusHandler(null, null, 0L, null, () -> status));

        JsonNode lastPass = get().get("reaper").get("last_pass");
        assertThat(lastPass.get("tenants_visited").asInt()).isEqualTo(3);
        assertThat(lastPass.get("tenants_errored").asInt()).isEqualTo(1);
        assertThat(lastPass.get("tenants_refused").asInt()).isEqualTo(2);
        assertThat(lastPass.get("tenants_empty").asInt()).as("appended after the existing three").isEqualTo(1);
        var names = new java.util.ArrayList<String>();
        lastPass.fieldNames().forEachRemaining(names::add);
        assertThat(names).containsExactly("tenants_visited", "tenants_errored", "tenants_refused", "tenants_empty");
    }

    @Test
    void reaper_lastPassIsNullBeforeTheFirstPassAndForAStatusWithNoSummary() throws Exception {
        var status = new StatusHandler.ReaperStatus(true, 3600L, 600L, null, 0L);
        start(new StatusHandler(null, null, 0L, null, () -> status));

        JsonNode reaper = get().get("reaper");
        assertThat(reaper.has("last_pass")).as("the key is always there for an enabled reaper").isTrue();
        assertThat(reaper.get("last_pass").isNull()).isTrue();
    }

    @Test
    void reaper_aSupplierThatReturnsNullSaysTheReaperIsNotRunning() throws Exception {
        start(new StatusHandler(null, null, 0L, null, () -> null));

        JsonNode reaper = get().get("reaper");
        assertThat(reaper.get("enabled").asBoolean()).isFalse();
        assertThat(reaper.has("last_completed_pass_at")).as("nothing to report for a reaper that is not scheduled")
            .isFalse();
    }

    // ── nexus-wbfpw.48, [additive]: chunks_tenant_isolation_intact ──────────────────────────────────────────────

    @Test
    void chunksIsolation_keyIsAbsentWhenNoSupplierIsWired_andWhenTheProbeCouldNotRun() throws Exception {
        start(new StatusHandler(null));
        assertThat(get().has("chunks_tenant_isolation_intact")).as("an engine that predates the field").isFalse();
        stop();
        start(new StatusHandler(null, null, 0L, null, null, () -> null));
        assertThat(get().has("chunks_tenant_isolation_intact")).as("a probe that could not run").isFalse();
    }

    @Test
    void chunksIsolation_reportsTrueAndFalse_asABooleanOnly() throws Exception {
        start(new StatusHandler(null, null, 0L, null, null, () -> Boolean.TRUE));
        assertThat(get().get("chunks_tenant_isolation_intact").isBoolean()).isTrue();
        assertThat(get().get("chunks_tenant_isolation_intact").asBoolean()).isTrue();
        stop();
        start(new StatusHandler(null, null, 0L, null, null, () -> Boolean.FALSE));
        JsonNode body = get();
        assertThat(body.get("chunks_tenant_isolation_intact").asBoolean()).isFalse();
        assertThat(body.toString()).as("an unauthenticated route never names a policy or a role")
            .doesNotContain("chunks_gate_probe_owner_read").doesNotContain("nexus_admin");
    }

    // ── RDR-229 P3.8 (nexus-p2m1x.28), [additive]: collection_tuple_index_present ────────────────────────────────

    @Test
    void collectionTupleIndex_keyIsAbsentWhenNoSupplierIsWired_andWhenTheProbeCouldNotRun() throws Exception {
        start(new StatusHandler(null));
        assertThat(get().has("collection_tuple_index_present")).as("an engine that predates the field").isFalse();
        stop();
        start(new StatusHandler(null).collectionTupleIndex(() -> null));
        assertThat(get().has("collection_tuple_index_present")).as("a probe that could not run").isFalse();
    }

    @Test
    void collectionTupleIndex_reportsTrueAndFalse_asABooleanOnly() throws Exception {
        start(new StatusHandler(null).collectionTupleIndex(() -> Boolean.TRUE));
        assertThat(get().get("collection_tuple_index_present").isBoolean()).isTrue();
        assertThat(get().get("collection_tuple_index_present").asBoolean()).isTrue();
        stop();
        start(new StatusHandler(null).collectionTupleIndex(() -> Boolean.FALSE));
        JsonNode body = get();
        assertThat(body.get("collection_tuple_index_present").isBoolean()).isTrue();
        assertThat(body.get("collection_tuple_index_present").asBoolean()).isFalse();
        assertThat(body.toString()).as("an unauthenticated route never names the index or a collection")
            .doesNotContain("catalog_collections_live_tuple_uq");
    }

    // ── RDR-229 P3.12 (nexus-p2m1x.32), [additive]: live_label_index_present ─────────────────────────────────────

    @Test
    void liveLabelIndex_keyIsAbsentWhenNoSupplierIsWired_andWhenTheProbeCouldNotRun() throws Exception {
        start(new StatusHandler(null));
        assertThat(get().has("live_label_index_present")).as("an engine that predates the field").isFalse();
        stop();
        start(new StatusHandler(null).liveLabelIndex(() -> null));
        assertThat(get().has("live_label_index_present")).as("a probe that could not run").isFalse();
    }

    @Test
    void liveLabelIndex_reportsTrueAndFalse_asABooleanOnly() throws Exception {
        start(new StatusHandler(null).liveLabelIndex(() -> Boolean.TRUE));
        assertThat(get().get("live_label_index_present").isBoolean()).isTrue();
        assertThat(get().get("live_label_index_present").asBoolean()).isTrue();
        stop();
        start(new StatusHandler(null).liveLabelIndex(() -> Boolean.FALSE));
        JsonNode body = get();
        assertThat(body.get("live_label_index_present").isBoolean()).isTrue();
        assertThat(body.get("live_label_index_present").asBoolean()).isFalse();
        assertThat(body.toString()).as("an unauthenticated route never names the index or a collection")
            .doesNotContain("idx_catalog_collections_live_label");
    }

    // ── RDR-229 P3.11 (nexus-p2m1x.31), [additive]: catalog_epoch_available ───────────────────────────────────────

    @Test
    void catalogEpoch_keyIsAbsentWhenNoSupplierIsWired_andWhenTheProbeCouldNotRun() throws Exception {
        start(new StatusHandler(null));
        assertThat(get().has("catalog_epoch_available")).as("an engine that predates the field").isFalse();
        stop();
        start(new StatusHandler(null).catalogEpoch(() -> null));
        assertThat(get().has("catalog_epoch_available")).as("a probe that could not run").isFalse();
    }

    @Test
    void catalogEpoch_reportsTrueAndFalse_asABooleanOnly() throws Exception {
        start(new StatusHandler(null).catalogEpoch(() -> Boolean.TRUE));
        assertThat(get().get("catalog_epoch_available").isBoolean()).isTrue();
        assertThat(get().get("catalog_epoch_available").asBoolean()).isTrue();
        stop();
        start(new StatusHandler(null).catalogEpoch(() -> Boolean.FALSE));
        JsonNode body = get();
        assertThat(body.get("catalog_epoch_available").isBoolean()).isTrue();
        assertThat(body.get("catalog_epoch_available").asBoolean()).isFalse();
    }

    // ── nexus-43ulx.23 (RDR-227 Step 2), [additive]: per_collection_indexes ─────────────────────────────────────

    private static final java.time.Instant READ_AT = java.time.Instant.parse("2026-10-10T08:00:00Z");
    private static final java.time.Instant DDL_AT = java.time.Instant.parse("2026-10-10T07:30:00.987Z");

    private static StatusHandler.PerCollectionIndexes pci(PciIndexSweep.Status sweep, PciReconciler.DdlStatus ddl) {
        return StatusHandler.PerCollectionIndexes.of(sweep, ddl);
    }

    private static PciIndexSweep.Status read(int valid, int invalid, int unparsed, boolean expired) {
        return read(valid, invalid, unparsed, 0, expired);
    }

    private static PciIndexSweep.Status read(int valid, int invalid, int unparsed, int reindexLeftover,
                                             boolean expired) {
        return new PciIndexSweep.Status(true, valid, invalid, unparsed, reindexLeftover, READ_AT, null, 0, expired);
    }

    private StatusHandler withPci(java.util.function.Supplier<StatusHandler.PerCollectionIndexes> supplier) {
        return new StatusHandler(null, null, 0L, null, null, null, supplier);
    }

    @Test
    void perCollectionIndexes_keyIsAbsentWhenNoSupplierIsWired_andWhenTheSupplierHasNothingYet() throws Exception {
        // An engine that predates the field answers without the key, and so does one whose sweep and reconciler are
        // not built yet (the boot window): a client reads "no key" as "cannot tell", never as zero indexes.
        start(new StatusHandler(null));
        assertThat(get().has("per_collection_indexes")).isFalse();
        stop();
        start(withPci(() -> null));
        assertThat(get().has("per_collection_indexes")).isFalse();
    }

    @Test
    void perCollectionIndexes_theHolderReportsEveryField() throws Exception {
        var holder = pci(read(4, 1, 2, 3, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 1, 0, DDL_AT));
        start(withPci(() -> holder));

        JsonNode o = get().get("per_collection_indexes");
        assertThat(o.get("valid").asInt()).isEqualTo(4);
        assertThat(o.get("invalid").asInt()).isEqualTo(1);
        assertThat(o.get("unparsed").asInt()).isEqualTo(2);
        assertThat(o.get("reindex_leftover").asInt()).as("its own counter, next to unparsed (nexus-rn1yd)")
            .isEqualTo(3);
        assertThat(o.get("valid_id").asInt()).as("additive, next to the name counts: the id indexes that serve once latched").isZero();
        assertThat(o.get("invalid_id").asInt()).isZero();
        assertThat(o.get("last_read_at").asText()).isEqualTo("2026-10-10T08:00:00Z");
        assertThat(o.get("expired").asBoolean()).isFalse();
        JsonNode me = o.get("this_engine");
        assertThat(me.get("builder_state").asText()).isEqualTo("ok");
        assertThat(me.get("building").asInt()).isEqualTo(1);
        assertThat(me.get("failing").asInt()).isEqualTo(0);
        assertThat(me.get("last_ddl_pass_at").asText()).as("whole seconds, like the reaper's times")
            .isEqualTo("2026-10-10T07:30:00Z");
    }

    @Test
    void perCollectionIndexes_aNonHolderIsStandbyWithNullBuildingFailingAndPassTime() throws Exception {
        var standby = pci(read(4, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, null));
        start(withPci(() -> standby));

        JsonNode o = get().get("per_collection_indexes");
        assertThat(o.get("valid").asInt()).as("the read half's counts are global, the same on every engine")
            .isEqualTo(4);
        JsonNode me = o.get("this_engine");
        assertThat(me.get("builder_state").asText()).isEqualTo("standby");
        for (String k : new String[] {"building", "failing", "last_ddl_pass_at", "pass_started_at"}) {
            assertThat(me.has(k)).as(k + " is present, not omitted").isTrue();
            assertThat(me.get(k).isNull()).as(k + " is null on this non-holder, which never ran a pass").isTrue();
        }
        assertThat(me.get("pass_in_progress").asBoolean()).isFalse();
    }

    @Test
    void perCollectionIndexes_aStandbyKeepsItsOwnLastPassTime_butNoBuildingFailingOrPassInFlight() throws Exception {
        // This engine completed a pass, then a peer took the lock: its own history stays, the holder-only fields go.
        var standby = pci(read(4, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, DDL_AT));
        start(withPci(() -> standby));

        JsonNode me = get().at("/per_collection_indexes/this_engine");
        assertThat(me.get("builder_state").asText()).isEqualTo("standby");
        assertThat(me.get("last_ddl_pass_at").asText()).isEqualTo("2026-10-10T07:30:00Z");
        assertThat(me.get("building").isNull()).isTrue();
        assertThat(me.get("failing").isNull()).isTrue();
        assertThat(me.get("pass_started_at").isNull()).isTrue();
        assertThat(me.get("pass_in_progress").asBoolean()).isFalse();
    }

    @Test
    void perCollectionIndexes_aPassInFlightShowsItsStartAndTheFlag_whileTheLastPassTimeIsStillNull() throws Exception {
        var running = pci(read(0, 0, 0, false), new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 1, 0,
            null, java.time.Instant.parse("2026-10-10T07:58:30.500Z"), true));
        start(withPci(() -> running));

        JsonNode me = get().at("/per_collection_indexes/this_engine");
        assertThat(me.get("pass_in_progress").asBoolean()).isTrue();
        assertThat(me.get("pass_started_at").asText()).as("whole seconds").isEqualTo("2026-10-10T07:58:30Z");
        assertThat(me.get("last_ddl_pass_at").isNull()).isTrue();
        assertThat(me.get("building").asInt()).isEqualTo(1);
    }

    @Test
    void perCollectionIndexes_noPrivilegeAndAuthFailedRenderAsThePrivilegeAndAuthenticationFailuresTheyAre()
            throws Exception {
        for (var state : new PciBuilderSession.BuilderState[] {PciBuilderSession.BuilderState.NO_PRIVILEGE,
                PciBuilderSession.BuilderState.AUTH_FAILED}) {
            var s = pci(read(2, 0, 0, false), new PciReconciler.DdlStatus(state, 0, 0, DDL_AT));
            start(withPci(() -> s));
            assertThat(get().at("/per_collection_indexes/this_engine/builder_state").asText())
                .isEqualTo(state.wire());
            stop();
        }
    }

    @Test
    void perCollectionIndexes_everyBuilderStateRendersItsWireName() throws Exception {
        for (var state : PciBuilderSession.BuilderState.values()) {
            var s = pci(read(0, 0, 0, false), new PciReconciler.DdlStatus(state, null, null, null));
            start(withPci(() -> s));
            assertThat(get().at("/per_collection_indexes/this_engine/builder_state").asText())
                .isEqualTo(state.wire());
            stop();
        }
        assertThat(java.util.Arrays.stream(PciBuilderSession.BuilderState.values())
            .map(PciBuilderSession.BuilderState::wire).toList())
            .containsExactlyInAnyOrder("ok", "auth_failed", "no_privilege", "off", "standby");
    }

    @Test
    void perCollectionIndexes_aHolderThatNeverRanAPassHasANullPassTime_andABuildingZero() throws Exception {
        var fresh = pci(read(0, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, null));
        start(withPci(() -> fresh));

        JsonNode me = get().at("/per_collection_indexes/this_engine");
        assertThat(me.get("building").asInt()).isEqualTo(0);
        assertThat(me.get("last_ddl_pass_at").isNull()).as("not a fabricated time").isTrue();
    }

    @Test
    void perCollectionIndexes_beforeTheFirstSuccessfulReadTheLastReadTimeIsNull() throws Exception {
        var never = pci(new PciIndexSweep.Status(false, 0, 0, 0, 0, null, null, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OFF, null, null, null));
        start(withPci(() -> never));

        JsonNode o = get().get("per_collection_indexes");
        assertThat(o.has("last_read_at")).isTrue();
        assertThat(o.get("last_read_at").isNull()).isTrue();
        assertThat(o.get("valid").asInt()).isZero();
        assertThat(o.get("expired").asBoolean()).isFalse();
    }

    @Test
    void perCollectionIndexes_aFrozenSetShowsAsExpiredAtTheGlobalLevel() throws Exception {
        var frozen = pci(read(3, 0, 0, true),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, null));
        start(withPci(() -> frozen));

        JsonNode o = get().get("per_collection_indexes");
        assertThat(o.get("expired").asBoolean()).as("an operator can see the router is answering as empty").isTrue();
        assertThat(o.get("valid").asInt()).as("the counts stay the last read's").isEqualTo(3);
        assertThat(o.get("this_engine").has("expired")).as("a global fact, not a per-engine one").isFalse();
    }

    // ── nexus-4lnn1.1.5 (RDR-230 Technical Design 7), [additive]: this_engine.maintenance ───────────────────────

    private static final java.time.Instant MEASURED_AT = java.time.Instant.parse("2026-10-20T08:01:10.456Z");

    private static PciMaintenanceStatus.Entry entry(String index, String state, String reason, int queries,
                                                    Double min, Double mean, int top1, String trigger, String anchor,
                                                    Double sizeRatio, Double deletes) {
        return new PciMaintenanceStatus.Entry(index, state, reason, queries, min, mean, top1, trigger, MEASURED_AT,
            anchor, sizeRatio, deletes);
    }

    /** A green, a red and an unmeasured entry (two queries in its ring), given in the order the engine does not use. */
    private static PciMaintenanceStatus canaryHistory() {
        return PciMaintenanceStatus.phase1(List.of(
            entry("pci_3f9c0a1b2c3d4e5f6a7b8c9d", "green", null, 10, 0.9834, 0.9981, 0, "after_build", "built",
                1.0712, 0.0312),
            entry("pci_bbbbbbbbbbbbbbbbbbbbbbbb", "unmeasured", "no_queries", 2, null, null, 0, "daily", null, null,
                null),
            entry("pci_aaaaaaaaaaaaaaaaaaaaaaaa", "red", null, 10, 0.82, 0.9, 2, "vacuum", "adopted", null, 0.25)));
    }

    /** A green entry and a red one whose anchor holds red_unfixed (nexus-enew7 step 3). */
    private static PciMaintenanceStatus heldCanary() {
        return PciMaintenanceStatus.phase1(List.of(
            entry("pci_3f9c0a1b2c3d4e5f6a7b8c9d", "green", null, 10, 0.9834, 0.9981, 0, "after_build", "built",
                1.0712, 0.0312),
            new PciMaintenanceStatus.Entry("pci_aaaaaaaaaaaaaaaaaaaaaaaa", "red", null, 10, 0.82, 0.95, 2, "after_reindex",
                MEASURED_AT, "built", 1.0, 0.0, true,
                new PciMaintenanceStatus.Held(MEASURED_AT, "rebuild", 0.9536, "rebuild_exhausted m=32 ef_construction=200"))));
    }

    private static StatusHandler.PerCollectionIndexes pciWith(PciIndexSweep.Status sweep, PciReconciler.DdlStatus ddl,
                                                              PciMaintenanceStatus maintenance) {
        return StatusHandler.PerCollectionIndexes.of(sweep, ddl, maintenance);
    }

    @Test
    void maintenance_isAbsentUnlessASourceIsWired_andTheOtherKeysAreUnchangedByItsPresence() throws Exception {
        var ddl = new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT);
        start(withPci(() -> pci(read(1, 0, 0, false), ddl)));
        JsonNode without = get().get("per_collection_indexes");
        assertThat(without.get("this_engine").has("maintenance")).isFalse();
        stop();

        start(withPci(() -> pciWith(read(1, 0, 0, false), ddl, null)));
        assertThat(get().get("per_collection_indexes").get("this_engine").has("maintenance"))
            .as("a null maintenance is the same as none: the key is omitted, never rendered as null").isFalse();
        stop();

        start(withPci(() -> pciWith(read(1, 0, 0, false), ddl, canaryHistory())));
        JsonNode with = get().get("per_collection_indexes");
        assertThat(with.get("this_engine").has("maintenance")).isTrue();
        var withoutIt = with.deepCopy();
        ((com.fasterxml.jackson.databind.node.ObjectNode) withoutIt.get("this_engine")).remove("maintenance");
        assertThat(withoutIt).isEqualTo(without);
    }

    /** RDR-230 Phase 2: the REINDEX half carries this engine's values; an in-flight index is not named on this route. */
    @Test
    void maintenance_reportsTheReindexHalf_andNeverNamesTheIndexInFlight() throws Exception {
        var ddl = new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT);
        var status = PciMaintenanceStatus.of(List.of(), true, "pci_3f9c0a1b2c3d4e5f6a7b8c9d",
            java.time.Instant.parse("2026-11-14T08:00:00.900Z"), 3, 2);
        start(withPci(() -> pciWith(read(1, 0, 0, false), ddl, status)));

        String raw = http.send(dev.nexus.service.TestHttp.request(baseUrl + "/v1/status").GET().build(),
            HttpResponse.BodyHandlers.ofString()).body();
        JsonNode m = MAPPER.readTree(raw).at("/per_collection_indexes/this_engine/maintenance");

        assertThat(m.get("reindex").asText()).isEqualTo("on");
        assertThat(m.get("reindexing").asText()).as("in flight, unnamed").isEqualTo("in_flight");
        assertThat(m.get("last_reindex_at").asText()).isEqualTo("2026-11-14T08:00:00Z");
        assertThat(m.get("reindexes").asInt()).isEqualTo(3);
        assertThat(m.get("unanchored").asInt()).isEqualTo(2);
        assertThat(raw).as("the route is unauthenticated: no pci_ name").doesNotContain("pci_3f9c");
    }

    @Test
    void maintenance_hasExactlyTheDocumentedKeysInOrder_andReindexIsOffInPhase1() throws Exception {
        var ddl = new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT);
        start(withPci(() -> pciWith(read(1, 0, 0, false), ddl, canaryHistory())));

        JsonNode m = get().at("/per_collection_indexes/this_engine/maintenance");

        assertThat(keys(m)).containsExactly("reindex", "reindexing", "last_reindex_at", "reindexes", "unanchored",
            "canary");
        assertThat(m.get("unanchored").asInt()).isZero();
        assertThat(m.get("reindex").asText()).isEqualTo("off");
        assertThat(m.get("reindexing").isNull()).isTrue();
        assertThat(m.get("last_reindex_at").isNull()).isTrue();
        assertThat(m.get("reindexes").asInt()).isZero();
        assertThat(keys(m.get("canary"))).as("counts only: the per-index list is on GET /v1/admin/chunks-leaves")
            .containsExactly("green", "red", "unmeasured", "held", "last_run_at");
        assertThat(m.at("/canary/held").asInt()).as("none of the three entries is held").isZero();
        assertThat(m.at("/canary/green").asInt()).isEqualTo(1);
        assertThat(m.at("/canary/red").asInt()).isEqualTo(1);
        assertThat(m.at("/canary/unmeasured").asInt()).isEqualTo(1);
        assertThat(m.at("/canary/last_run_at").asText()).as("whole seconds, like the other times")
            .isEqualTo("2026-10-20T08:01:10Z");
    }

    /**
     * Sam's ruling of 2026-11-06 (ask pci-names-on-status, option b), on top of his 2026-10-19 one: the route is
     * unauthenticated, so it carries counts and names no index. The list is on the authenticated
     * {@code GET /v1/admin/chunks-leaves}.
     */
    @Test
    void maintenance_namesNoIndex_andCarriesNoIndexesKey() throws Exception {
        var ddl = new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT);
        start(withPci(() -> pciWith(read(1, 0, 0, false), ddl, canaryHistory())));

        HttpResponse<String> resp = http.send(
            HttpRequest.newBuilder(URI.create(baseUrl + "/v1/status")).GET().build(), HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(200);

        assertThat(resp.body()).as("no pci_ name anywhere on the unauthenticated route").doesNotContain("pci_");
        JsonNode canary = MAPPER.readTree(resp.body()).at("/per_collection_indexes/this_engine/maintenance/canary");
        assertThat(canary.has("indexes")).isFalse();
        assertThat(canary.at("/red").asInt()).as("the counts still cover every result").isEqualTo(1);
        assertThat(canary.at("/unmeasured").asInt()).isEqualTo(1);
        assertThat(canary.at("/green").asInt()).isEqualTo(1);
    }

    @Test
    void maintenance_aListLongerThanTheCapStillRendersCountsOverEveryResult() throws Exception {
        var all = new java.util.ArrayList<PciMaintenanceStatus.Entry>();
        for (int n = 0; n < 80; n++) {
            all.add(entry(String.format("pci_%024x", n), n % 10 == 0 ? "red" : "green", null, 10, 0.99, 0.99,
                n % 10 == 0 ? 1 : 0, "daily", "built", 1.0, 0.0));
        }
        var ddl = new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT);
        var status = PciMaintenanceStatus.phase1(all);
        start(withPci(() -> pciWith(read(1, 0, 0, false), ddl, status)));

        JsonNode canary = get().at("/per_collection_indexes/this_engine/maintenance/canary");

        assertThat(canary.get("red").asInt()).isEqualTo(8);
        assertThat(canary.get("green").asInt()).isEqualTo(72);
    }

    private static List<String> keys(JsonNode o) {
        var names = new java.util.ArrayList<String>();
        o.fieldNames().forEachRemaining(names::add);
        return names;
    }

    @Test
    void perCollectionIndexes_hasExactlyTheDocumentedKeysInOrder() throws Exception {
        var holder = pci(read(1, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT));
        start(withPci(() -> holder));

        JsonNode o = get().get("per_collection_indexes");
        var top = new java.util.ArrayList<String>();
        o.fieldNames().forEachRemaining(top::add);
        assertThat(top).containsExactly("valid", "invalid", "unparsed", "reindex_leftover", "valid_id", "invalid_id", "last_read_at", "expired",
            "sweep_seconds", "this_engine");
        var inner = new java.util.ArrayList<String>();
        o.get("this_engine").fieldNames().forEachRemaining(inner::add);
        assertThat(inner).containsExactly("builder_state", "building", "failing", "last_ddl_pass_at",
            "pass_started_at", "pass_in_progress");
    }

    /**
     * The golden fixture the Python doctor row also reads ({@code tests/fixtures/pci_status_bodies.json}): the bodies
     * the engine emits for a holder, a first pass in flight, a standby, an auth failure, a privilege failure, an
     * expired router set and a switched-off engine, plus (nexus-4lnn1.1.5) a holder with canary results, a standby that
     * kept them and an engine that never held the lock, rendered here through the real handler. A field renamed or
     * retyped on this side fails this test until the fixture is updated, and the doctor row's test then reads the
     * updated bodies, so the two halves cannot drift apart unseen.
     */
    @Test
    void perCollectionIndexes_bodiesMatchTheGoldenFixtureThePythonDoctorRowReads() throws Exception {
        JsonNode golden = MAPPER.readTree(java.nio.file.Files.readString(
            java.nio.file.Path.of("..", "tests", "fixtures", "pci_status_bodies.json"))).get("cases");
        var cases = new java.util.LinkedHashMap<String, StatusHandler.PerCollectionIndexes>();
        // A build in flight is a pass in flight: PciReconciler.status() cannot report building 1 without a started pass.
        cases.put("holder", pci(read(4, 1, 2, 1, false), new PciReconciler.DdlStatus(
            PciBuilderSession.BuilderState.OK, 1, 0, DDL_AT, java.time.Instant.parse("2026-10-10T07:58:30.250Z"),
            true)));
        cases.put("first_pass_in_flight", pci(read(0, 1, 0, false), new PciReconciler.DdlStatus(
            PciBuilderSession.BuilderState.OK, 1, 0, null, java.time.Instant.parse("2026-10-10T07:58:30.500Z"), true)));
        // RDR-229 P3.4 (additive valid_id / invalid_id): a latched engine, name indexes retired, three id indexes serving.
        cases.put("latched_id_only", pci(new PciIndexSweep.Status(true, 0, 0, 0, 0, READ_AT, null, 0, false, 3, 0),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT)));
        cases.put("standby", pci(read(4, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, null)));
        cases.put("auth_failed", pci(read(2, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.AUTH_FAILED, null, null, null)));
        cases.put("no_privilege", pci(read(2, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.NO_PRIVILEGE, 0, 0, DDL_AT)));
        cases.put("expired", pci(read(3, 0, 0, true),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, null)));
        cases.put("off", pci(new PciIndexSweep.Status(false, 0, 0, 0, 0, null, null, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OFF, null, null, null)));
        // nexus-4lnn1.1.5: the same bodies with this_engine.maintenance. A holder with one result of each state, a
        // standby that kept the results of its time as the holder, and an engine that never held the lock.
        cases.put("holder_with_canary", pciWith(read(4, 1, 2, 1, false), new PciReconciler.DdlStatus(
            PciBuilderSession.BuilderState.OK, 1, 0, DDL_AT, java.time.Instant.parse("2026-10-10T07:58:30.250Z"), true),
            canaryHistory()));
        cases.put("standby_with_canary_history", pciWith(read(4, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, DDL_AT),
            canaryHistory()));
        // nexus-enew7 step 3: a holder whose one red index is held (a remedy ran and could not lift it): the count only.
        cases.put("holder_with_held_canary", pciWith(read(4, 1, 2, 1, false), new PciReconciler.DdlStatus(
            PciBuilderSession.BuilderState.OK, 1, 0, DDL_AT, java.time.Instant.parse("2026-10-10T07:58:30.250Z"), true),
            heldCanary()));
        cases.put("never_held_lock", pciWith(read(4, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.STANDBY, null, null, null),
            PciMaintenanceStatus.phase1(List.of())));

        var goldenNames = new java.util.ArrayList<String>();
        golden.fieldNames().forEachRemaining(goldenNames::add);
        assertThat(goldenNames).as("the fixture holds exactly the cases rendered here").containsExactlyElementsOf(
            cases.keySet());
        for (var entry : cases.entrySet()) {
            var supplied = entry.getValue();
            start(withPci(() -> supplied));
            assertThat(get().get("per_collection_indexes")).as(entry.getKey()).isEqualTo(golden.get(entry.getKey()));
            stop();
        }
    }

    @Test
    void perCollectionIndexes_reportsThePeriodOfTheDdlPasses() throws Exception {
        // A client judges how stale last_ddl_pass_at may be from this; it is the setting, not a constant.
        var v = pci(read(1, 0, 0, false), new PciReconciler.DdlStatus(
            PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT, null, false, 900));
        start(withPci(() -> v));

        JsonNode pci = get().get("per_collection_indexes");

        assertThat(pci.get("sweep_seconds").isIntegralNumber()).isTrue();
        assertThat(pci.get("sweep_seconds").asLong()).isEqualTo(900);
        assertThat(pci.has("this_engine")).isTrue();
    }

    @Test
    void perCollectionIndexes_isServedFromTheSuppliedValue_oneCallPerRequest() throws Exception {
        // The route reads a cached value: the handler asks the supplier once per request and does no catalog read of
        // its own (it has no data source to read with).
        var calls = new java.util.concurrent.atomic.AtomicInteger();
        var v = pci(read(1, 0, 0, false),
            new PciReconciler.DdlStatus(PciBuilderSession.BuilderState.OK, 0, 0, DDL_AT));
        start(withPci(() -> {
            calls.incrementAndGet();
            return v;
        }));
        get();
        get();
        assertThat(calls.get()).isEqualTo(2);
    }

    @Test
    void nonGetMethodIsRejected() throws Exception {
        start(new StatusHandler(null));
        HttpResponse<String> resp = http.send(
                HttpRequest.newBuilder(URI.create(baseUrl + "/v1/status"))
                        .method("POST", HttpRequest.BodyPublishers.noBody()).build(),
                HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(405);
    }
}
