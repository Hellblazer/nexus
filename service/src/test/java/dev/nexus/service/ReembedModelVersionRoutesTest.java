// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.CollectionRouteFixture.Resp;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.UUID;

import static dev.nexus.service.CollectionRouteFixture.json;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_PROFILE;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.3 (nexus-p2m1x.37, Sam's ruling 2026-12-05, ask {@code rdr229-p43-engine-reads} choice 2): the two engine name reads are retired
 * properly. This class covers the first half, the request side: {@code POST /v1/vectors/reembed/plan} and {@code /jobs} take an optional
 * {@code model_version} (a positive integer, stored as {@code v<n>}), and a target registered by the start gets that version, not the one a name
 * says. A request without it keeps the name read as the fallback an older client needs. The second half, {@code reembed_jobs.source_embedding_model},
 * is filled at job start (tested here) and backfilled by the move {@code rdr229-reembed-source-model}
 * ({@code ReembedSourceModelBackfillMoveIntegrationTest}); {@code TargetSelectionTest} covers {@code foreignOrigin} reading it.
 *
 * <p>The plan and the start refuse identically, so each shared case runs on both routes.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ReembedModelVersionRoutesTest {

    private static final String PLAN = "/v1/vectors/reembed/plan";
    private static final String JOBS = "/v1/vectors/reembed/jobs";
    private static final String BGE = "bge-base-en-v15-768";
    private static final String MINI = "minilm-l6-v2-384";

    /** The column the P4.3 migration adds; read by name so this class compiles against the schema it is red against. */
    private static final Field<String> SOURCE_MODEL = DSL.field(DSL.name("source_embedding_model"), String.class);

    CollectionRouteFixture fx;
    int n;

    @BeforeAll
    void startAll() throws Exception {
        fx = new CollectionRouteFixture(true);
        fx.asSuperuser(ctx -> ctx.insertInto(EMBEDDING_PROFILE, EMBEDDING_PROFILE.TENANT_ID, EMBEDDING_PROFILE.CONTENT_TYPE,
                EMBEDDING_PROFILE.EMBEDDING_MODEL, EMBEDDING_PROFILE.DIMENSION)
            .values(fx.tenant, "knowledge", MINI, 384).onConflictDoNothing().execute());
    }

    @AfterAll
    void stopAll() {
        if (fx != null) fx.close();
    }

    private String owner() {
        return "p43own" + (n++);
    }

    private static String name(String owner, String model, int version) {
        return "knowledge__" + owner + "__" + model + "__v" + version;
    }

    /** A registered bge source for a fresh owner; the profile (minilm) makes the target a registration. */
    private String source(String owner) {
        String source = name(owner, BGE, 1);
        fx.register(source);
        return source;
    }

    private static String body(String source, String target, String modelVersionJson) {
        return "{\"source_collection\":" + json(source)
            + (target == null ? "" : ",\"target_collection\":" + json(target))
            + (modelVersionJson == null ? "" : ",\"model_version\":" + modelVersionJson) + "}";
    }

    private String modelVersionOf(String label) {
        return fx.asSuperuser(ctx -> ctx.select(CATALOG_COLLECTIONS.MODEL_VERSION).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant)).and(CATALOG_COLLECTIONS.NAME.eq(label))
            .fetchOne(CATALOG_COLLECTIONS.MODEL_VERSION));
    }

    // ---- the request field ---------------------------------------------------------------------------------------------------------

    /** The version a start registers its target at is the request's, whatever the minted name says. */
    @Test
    void aStartWithModelVersion_registersTheTargetAtThatVersion_notTheOneItsNameSays() {
        String owner = owner();
        String source = source(owner);
        String target = name(owner, MINI, 1);

        Resp r = fx.post(JOBS, body(source, target, "4"));

        assertThat(r.status()).as(r.body()).isEqualTo(201);
        assertThat(r.json().path("target_action").asText()).isEqualTo("registered");
        assertThat(modelVersionOf(target)).as("the request's version, in the row's own shape").isEqualTo("v4");
    }

    /** With a version in hand the name need not carry one, so a target name that is not conformant is accepted. */
    @ParameterizedTest
    @ValueSource(strings = {PLAN, JOBS})
    void aNameThatIsNotConformantIsAcceptedWhenTheRequestCarriesTheVersion_onPlanAndStartAlike(String route) {
        String owner = owner();
        String source = source(owner);
        String target = "legacy_target_" + owner;

        Resp r = fx.post(route, body(source, target, "1"));

        assertThat(r.status()).as(r.body()).isIn(200, 201);
        if (route.equals(JOBS)) {
            assertThat(modelVersionOf(target)).isEqualTo("v1");
        } else {
            assertThat(fx.exists(target)).as("the plan writes nothing").isFalse();
        }
    }

    /** The fallback for a client that predates the field: the version read off a conformant name, as before. */
    @Test
    void aStartWithoutModelVersion_readsTheVersionOffTheConformantName_theFallbackForOlderClients() {
        String owner = owner();
        String source = source(owner);
        String target = name(owner, MINI, 3);

        Resp r = fx.post(JOBS, body(source, target, null));

        assertThat(r.status()).as(r.body()).isEqualTo(201);
        assertThat(modelVersionOf(target)).isEqualTo("v3");
    }

    @ParameterizedTest
    @ValueSource(strings = {PLAN, JOBS})
    void aNameThatIsNotConformantStaysRefusedWithoutTheField(String route) {
        String owner = owner();
        String source = source(owner);
        String target = "legacy_target_" + owner;

        Resp r = fx.post(route, body(source, target, null));

        assertThat(r.status()).as(r.body()).isEqualTo(400);
        assertThat(r.json().path("error").asText()).contains(target).contains("conformant");
        assertThat(fx.exists(target)).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {PLAN, JOBS})
    void aModelVersionThatIsNotAPositiveInteger_is400_andNothingIsRegistered(String route) {
        String owner = owner();
        String source = source(owner);
        for (String bad : new String[] {"0", "-1", "1.5", "\"v1\"", "\"1\"", "true", "[1]", "2147483648", "9223372036854775807"}) {
            String target = name(owner, MINI, 1);

            Resp r = fx.post(route, body(source, target, bad));

            assertThat(r.status()).as("model_version %s: %s", bad, r.body()).isEqualTo(400);
            assertThat(r.json().path("error").asText()).as(bad).contains("model_version").contains("positive integer");
            assertThat(fx.exists(target)).as("model_version %s registered nothing", bad).isFalse();
        }
    }

    /**
     * The newest-version ordering casts the stored digits to a 32-bit integer ({@code CatalogRepository.COL_VERSION_NUM}), so the largest
     * version a registration can carry is Integer.MAX_VALUE; that one is accepted and registers.
     */
    @Test
    void theLargestVersionTheOrderingCanCast_isAccepted() {
        String owner = owner();
        String source = source(owner);
        String target = name(owner, MINI, 1);

        Resp r = fx.post(JOBS, body(source, target, "2147483647"));

        assertThat(r.status()).as(r.body()).isEqualTo(201);
        assertThat(modelVersionOf(target)).isEqualTo("v2147483647");
    }

    /** A model_version beside a target the start does not register (a live sibling) changes nothing: it is read only by a registration. */
    @Test
    void aStartThatUsesALiveTargetIgnoresTheVersion_itNeverRepointsARow() {
        String owner = owner();
        String source = source(owner);
        String live = name(owner, MINI, 1);
        fx.register(live);
        fx.asSuperuser(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v2")
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant)).and(CATALOG_COLLECTIONS.NAME.eq(live)).execute());

        Resp r = fx.post(JOBS, body(source, null, "9"));

        assertThat(r.status()).as(r.body()).isEqualTo(201);
        assertThat(r.json().path("target_action").asText()).isEqualTo("existing");
        assertThat(modelVersionOf(live)).as("an existing row's version is never re-pointed (the row was set to v2, off the v1 and the v9)").isEqualTo("v2");
    }

    // ---- the job row's source model -------------------------------------------------------------------------------------------------

    /** The column is filled at job start from the locked source row, the job's own record of the model it moves out of. */
    @Test
    void aStartFillsTheSourceModelOfTheJobRow() {
        String owner = owner();
        String source = source(owner);

        Resp r = fx.post(JOBS, body(source, name(owner, MINI, 1), "1"));

        assertThat(r.status()).as(r.body()).isEqualTo(201);
        UUID jobId = UUID.fromString(r.json().path("job_id").asText());
        String stored = fx.asSuperuser(ctx -> ctx.select(SOURCE_MODEL).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(fx.tenant)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).fetchOne(SOURCE_MODEL));
        assertThat(stored).as("the source row's embedding_model at job start").isEqualTo(BGE);
    }
}
