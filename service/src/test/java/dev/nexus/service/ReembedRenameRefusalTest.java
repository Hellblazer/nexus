// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.ReembedJobRepository;
import dev.nexus.service.db.ReembedJobRepository.Job;
import dev.nexus.service.db.ReembedJobRepository.Transition;
import dev.nexus.service.db.TenantConstants;
import dev.nexus.service.db.TenantScope;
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
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.db.ReembedJobRepository.ABORTED;
import static dev.nexus.service.db.ReembedJobRepository.CUTOVER;
import static dev.nexus.service.db.ReembedJobRepository.FAILED;
import static dev.nexus.service.db.ReembedJobRepository.PAUSED;
import static dev.nexus.service.db.ReembedJobRepository.PLANNED;
import static dev.nexus.service.db.ReembedJobRepository.RUNNING;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-210 Phase 6 Step 2 (bead nexus-f98bg, ruling 4 of {@code plan-nexus-f98bg-rulings}): a collection that a
 * re-embed job in a lock state holds as its source or its target is not renamed underneath it. The refusal is a
 * 409 that names the job, from {@code POST /v1/catalog/collections/rename}, over HTTP on a real Postgres as
 * {@code CatalogHandlerRenameTest} drives it. A job that has finished holds nothing.
 *
 * <p>The handler's own earlier guards answer first where they apply (a missing source is 404, a live target 409
 * "already exists"), so each case here is one the handler would otherwise let through: the held name is the
 * registered source, a registered target, or an unregistered new name.
 *
 * <p>Run: {@code -Dtest=ReembedRenameRefusalTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ReembedRenameRefusalTest {

    private static final String TOKEN = "reembed-rename-refusal-token-123";
    private static final String SVC_ROLE = "svc_reembed_rename";
    private static final String SVC_PASS = "svc_reembed_rename_pass";
    private static final String TENANT = TenantConstants.DEFAULT_TENANT;
    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() { };

    private PostgreSQLContainer<?> pg;
    private com.zaxxer.hikari.HikariDataSource svcDs;
    private NexusService service;
    private HttpClient http;
    private ObjectMapper mapper;
    private ReembedJobRepository jobs;
    private final AtomicInteger seq = new AtomicInteger();

    @BeforeAll
    void startAll() throws Exception {
        mapper = new ObjectMapper();
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            // RDR-229 P4.0 stage B: a rename is the one-row rename, past the gate 3 latch, or it is refused with the latch named. This class pins
            // the refusal a job's hold adds, so its store is latched: the job's refusal is not masked by the latch's.
            su.setAutoCommit(true);
            LatchedRename.latchForService(DSL.using(su, SQLDialect.POSTGRES));
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "test-bound");
        }
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);
        service = LatchedRename.latchedService(TOKEN, svcDs);
        service.start();
        http = TestHttp.client();
        jobs = new ReembedJobRepository(new TenantScope(svcDs));
        // The tenant's first request runs the once-per-process ghost sweep, which deletes registered-but-empty
        // collections: burn it before any collection below is registered (see CatalogHandlerRenameTest).
        http.send(TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list")
            .header("Authorization", "Bearer " + TOKEN).GET().build(), HttpResponse.BodyHandlers.ofString());
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private String name(String prefix) {
        return "rnref" + seq.incrementAndGet() + "__" + prefix;
    }

    private void register(String... names) throws Exception {
        try (Connection su = pg.createConnection("")) {
            for (String n : names) {
                LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, n);
            }
        }
    }

    /**
     * Starts a job over two names, registering any the registry does not hold yet: a job row carries both ends' registry
     * ids (RDR-229 P3.1), so {@code start} refuses an unregistered name, and a job can no longer hold one. A name this
     * test already registered is left as it is ({@code insertCollection} does nothing on a conflict).
     */
    private Job startJob(String src, String tgt) {
        try {
            register(src, tgt);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
        return jobs.start(TENANT, src, tgt, null, false, false);
    }

    private HttpResponse<String> post(String path, String json) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> rename(String from, String to) throws Exception {
        return post("/v1/catalog/collections/rename", "{\"old_name\":\"" + from + "\",\"new_name\":\"" + to + "\"}");
    }

    private HttpResponse<String> rehome(String source, String target) throws Exception {
        return post("/v1/catalog/collections/rehome", "{\"source\":\"" + source + "\",\"target\":\"" + target + "\"}");
    }

    /** The satellite and statistics routes that rewrite a collection name in {@code {old, new}} form. */
    private static final java.util.List<String> NAME_REWRITING_ROUTES = java.util.List.of(
        "/v1/chash/rename_collection",
        "/v1/taxonomy/rename_collection",
        "/v1/telemetry/rename_collection",
        "/v1/aspects/rename_collection",
        "/v1/aspects/highlights/rename_collection");

    private void assert409Naming(HttpResponse<String> resp, Job job) throws Exception {
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(409);
        Map<String, Object> body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body.get("job_id")).as(resp.body()).isEqualTo(job.jobId().toString());
        assertThat(String.valueOf(body.get("error"))).contains("re-embed job").contains(job.jobId().toString())
            .contains(job.sourceCollection()).contains(job.targetCollection());
    }

    @Test
    void renamingTheSourceOfAJobInAnyLockState_isRefused409NamingTheJob() throws Exception {
        for (String state : ReembedJobRepository.LOCK_STATES) {
            String src = name("src");
            String tgt = name("tgt");
            String elsewhere = name("elsewhere");
            register(src);
            Job job = inState(src, tgt, state);

            assert409Naming(rename(src, elsewhere), job);
        }
    }

    @Test
    void renamingTheRegisteredTargetOfAJob_isRefused409NamingTheJob() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        register(tgt);
        Job job = startJob(src, tgt);

        assert409Naming(rename(tgt, name("elsewhere")), job);
    }

    /**
     * A job holds a collection by its id. A job whose ends' registry rows are gone (a source the job's own cutover deleted) keeps the ids and, from
     * P4.1 (nexus-p2m1x.34 stage B), no names, so it holds no label: a rename onto one of those labels is a rename onto a name no collection has.
     */
    @Test
    void renamingOntoTheLabelOfAnEndWhoseRegistryRowIsGone_isNotHeldByTheJob() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        String free = name("free");
        String free2 = name("free2");
        register(free);
        register(free2);
        startJob(src, tgt);
        // A job row carries both ends' registry ids, so start registered both names (RDR-229 P3.1). The two registry rows go away after the
        // start, as a source the job's own cutover deleted does.
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSL.using(su, SQLDialect.POSTGRES).deleteFrom(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.in(src, tgt)).execute();
        }

        assertThat(rename(free, tgt).statusCode()).as("the job holds the deleted collection's id, not the label").isEqualTo(200);
        assertThat(rename(free2, src).statusCode()).isEqualTo(200);
    }

    @Test
    void aCollectionNoJobHolds_renamesAsBefore_whileAnotherJobHoldsItsNeighbours() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        String free = name("free");
        String renamed = name("renamed");
        register(free);
        startJob(src, tgt);

        var resp = rename(free, renamed);

        assertThat(resp.statusCode()).isEqualTo(200);
        assertThat(mapper.readValue(resp.body(), MAP_T)).containsKey("renamed");
    }

    @Test
    void onceTheJobHasFinished_theRenameIsAllowed() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        String renamed = name("renamed");
        register(src);
        Job job = startJob(src, tgt);
        assert409Naming(rename(src, renamed), job);

        jobs.applyTransition(TENANT, job.jobId(), PLANNED, null, ABORTED, Transition.NONE).orElseThrow();

        assertThat(rename(src, renamed).statusCode()).isEqualTo(200);
    }

    // ── rehome (C3 fix round: the rename guard did not cover it) ─────────────

    @Test
    void rehomingTheSourceOfAJobInAnyLockState_isRefused409NamingTheJob_andMovesNothing() throws Exception {
        for (String state : ReembedJobRepository.LOCK_STATES) {
            String src = name("src");
            String tgt = name("tgt");
            String elsewhere = name("elsewhere");
            register(src, elsewhere);
            Job job = inState(src, tgt, state);

            // the job's source is the collection being moved OUT of
            assert409Naming(rehome(src, elsewhere), job);
        }
    }

    @Test
    void rehomingOntoTheTargetOfAJob_isRefused409NamingTheJob() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        String free = name("free");
        register(tgt, free);
        Job job = startJob(src, tgt);

        // the job's target is the collection being moved ONTO
        assert409Naming(rehome(free, tgt), job);
    }

    @Test
    void aRehomeNoJobHolds_isUnchanged_whileAnotherJobHoldsItsNeighbours() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        String a = name("a");
        String b = name("b");
        register(a, b);
        startJob(src, tgt);

        var resp = rehome(a, b);

        assertThat(resp.statusCode()).as(resp.body()).isNotEqualTo(409);
        assertThat(resp.body()).doesNotContain("re-embed job");
    }

    // ── the other routes that rewrite a collection name ──────────────────────

    /**
     * RDR-229 P4.0 stage B: a per-store {@code rename_collection} route rewrites nothing; it is a no-op that answers 200 only once the registry
     * rename has moved the label. The job's hold is the catalog rename's (the tests above), so while the job holds a source the registry does
     * not move, and a per-store route for that pair answers 409 {@code rename_not_in_registry}: it never reports a rewrite that did not happen.
     */
    @Test
    void everyOtherNameRewritingRoute_isNotInTheRegistry_whileAJobHoldsTheSource() throws Exception {
        for (String route : NAME_REWRITING_ROUTES) {
            String src = name("src");
            String tgt = name("tgt");
            String elsewhere = name("elsewhere");
            register(src);
            Job job = startJob(src, tgt);
            assert409Naming(rename(src, elsewhere), job);

            var resp = post(route, "{\"old\":\"" + src + "\",\"new\":\"" + elsewhere + "\"}");

            assertThat(resp.statusCode()).as(route + ": " + resp.body()).isEqualTo(409);
            assertThat(mapper.readValue(resp.body(), MAP_T).get("reason")).as(route).isEqualTo("rename_not_in_registry");
        }
    }

    @Test
    void everyOtherNameRewritingRoute_isNotInTheRegistry_whenTheRenameOntoTheTargetOfAJobWasRefused() throws Exception {
        for (String route : NAME_REWRITING_ROUTES) {
            String src = name("src");
            String tgt = name("tgt");
            String free = name("free");
            register(free);
            startJob(src, tgt);
            // the job's target is a registered collection, so the catalog rename onto it is refused as a rename onto a live label
            assertThat(rename(free, tgt).statusCode()).isEqualTo(409);

            var resp = post(route, "{\"old\":\"" + free + "\",\"new\":\"" + tgt + "\"}");

            assertThat(resp.statusCode()).as(route + ": " + resp.body()).isEqualTo(409);
            assertThat(mapper.readValue(resp.body(), MAP_T).get("reason")).as(route).isEqualTo("rename_not_in_registry");
        }
    }

    @Test
    void theOtherRoutesAnswerNormallyOnceTheJobHasFinished() throws Exception {
        String src = name("src");
        String tgt = name("tgt");
        String moved = name("moved");
        register(src);
        Job job = startJob(src, tgt);
        jobs.applyTransition(TENANT, job.jobId(), PLANNED, null, ABORTED, Transition.NONE).orElseThrow();
        assertThat(rename(src, moved).statusCode()).as("the catalog rename runs once the job is over").isEqualTo(200);

        // the registry holds the renamed label now, so each per-store route is the no-op it is in the one-row regime
        for (String route : NAME_REWRITING_ROUTES) {
            var resp = post(route, "{\"old\":\"" + src + "\",\"new\":\"" + moved + "\"}");
            assertThat(resp.statusCode()).as(route + " after the job finished: " + resp.body()).isEqualTo(200);
            assertThat(resp.body()).doesNotContain("re-embed job");
        }
    }

    private Job inState(String src, String tgt, String state) {
        Job job = startJob(src, tgt);
        if (state.equals(PLANNED)) {
            return job;
        }
        Job running = jobs.applyTransition(TENANT, job.jobId(), PLANNED, null, RUNNING, Transition.NONE).orElseThrow();
        return switch (state) {
            case RUNNING -> running;
            case PAUSED -> jobs.applyTransition(TENANT, job.jobId(), RUNNING, null, PAUSED, Transition.NONE).orElseThrow();
            case CUTOVER -> jobs.applyTransition(TENANT, job.jobId(), RUNNING, null, CUTOVER, Transition.NONE).orElseThrow();
            case FAILED -> jobs.applyTransition(TENANT, job.jobId(), RUNNING, null, FAILED,
                Transition.failed("batch_failed", "x")).orElseThrow();
            default -> throw new IllegalArgumentException(state);
        };
    }
}
