// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.jooq.types.DayToSecond;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.TreeSet;

import static dev.nexus.service.jooq.nexus.Routines.reaperOwnsQuarantinedRow;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.jooq.impl.DSL.jsonbGetAttributeAsText;

/**
 * nexus-clfse.2 step 2: {@code seed/nexus_seed.sql}, the one head-schema seeding file for test substrates, run on the real
 * migrated schema.
 *
 * <p>The file defines only {@code pg_temp.nx_seed_*} functions, so a session loads it ({@link SeedFile#load}) and then
 * calls them; nothing persists. Every case loads it into ONE session (the functions live and die with the connection) and calls the
 * functions through typed jOOQ ({@code DSL.function(DSL.name("pg_temp", ...))}), as a gate or probe would: as the schema owner (the
 * superuser the schema was migrated under, which is also the role of the stopped-substrate mvv run) and, in
 * {@link #theServiceRoleHoldsTempAndRunsTheFile}, as {@code nexus_svc}.
 *
 * <p>What is pinned: the rows exist with the registry's ids ({@code collection_id}, {@code physical_collection_id}); each function raises on a
 * duplicate or a mismatched call (never a silent {@code DO NOTHING}); a quarantine seeded through the file is the engine's own work
 * ({@code gc_quarantine_orphans_bounded}) and reads as client-owned to {@code gc_expire_quarantine}; and the file creates nothing outside
 * {@code pg_temp}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class NexusSeedHelperTest {

    private static final String M768 = "bge-base-en-v15-768";
    private static final String M384 = "minilm-l6-v2-384";
    private static final String M1024 = "voyage-code-3";
    private static final DateTimeFormatter STAMP =
        DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'").withZone(ZoneOffset.UTC);

    /** Every function the file must define, by name. A function added to the file is added here in the same change. */
    private static final List<String> FUNCTIONS = List.of(
        "nx_seed_tenant", "nx_seed__collection", "nx_seed_collection", "nx_seed_document", "nx_seed__chunks", "nx_seed_chunks",
        "nx_seed_invalid_chunks", "nx_seed_chunk_metadata", "nx_seed_reference_chunks",
        "nx_seed_manifest",
        "nx_seed_topics", "nx_seed_aspects", "nx_seed_centroids",
        "nx_seed_age_chunks", "nx_seed_age_orphans", "nx_seed_age_document_deleted", "nx_seed_age_quarantine",
        "nx_seed_quarantine",
        "nx_seed_invalid_collection", "nx_seed_invalid_collection_owner", "nx_seed_invalid_source_uri");

    PostgreSQLContainer<?> pg;
    Connection su;
    DSLContext ctx;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(c);
        }
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        SeedFile.load(su);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    // ---- plumbing -----------------------------------------------------------------------------------------------------

    static String seedText() throws Exception {
        return SeedFile.text();
    }

    private static Field<String> v(String s) {
        return DSL.val(s, SQLDataType.VARCHAR);
    }

    private static Field<Integer> i(int n) {
        return DSL.val(n, SQLDataType.INTEGER);
    }

    private static Field<Long> l(long n) {
        return DSL.val(n, SQLDataType.BIGINT);
    }

    private static Field<String[]> texts(String... xs) {
        return DSL.val(xs, SQLDataType.CLOB.getArrayDataType());
    }

    private static Field<JSONB[]> jsons(String... xs) {
        return DSL.val(Arrays.stream(xs).map(JSONB::valueOf).toArray(JSONB[]::new), SQLDataType.JSONB.getArrayDataType());
    }

    private static Field<DayToSecond> days(int n) {
        return DSL.val(new DayToSecond(n), SQLDataType.INTERVALDAYTOSECOND);
    }

    private static Field<OffsetDateTime> at(OffsetDateTime t) {
        return DSL.val(t, SQLDataType.TIMESTAMPWITHTIMEZONE);
    }

    private static String hex(int n) {
        return "%02x".formatted(n) + "00".repeat(30) + "%02x".formatted(n ^ 0x5a);
    }

    private static byte[] bytes(String hex) {
        return java.util.HexFormat.of().parseHex(hex);
    }

    /** A pgvector literal of {@code dim} components, all {@code fill}. */
    private static String vec(int dim, float fill) {
        return VectorSeeds.vec(dim, fill).toString();
    }

    /** Calls {@code pg_temp.<fn>(args)} on {@code c} and returns its one value. */
    private static Long callOn(DSLContext c, String fn, Field<?>... args) {
        return c.select(DSL.function(DSL.name("pg_temp", fn), SQLDataType.BIGINT, args)).fetchOne(0, Long.class);
    }

    private Long call(String fn, Field<?>... args) {
        return callOn(ctx, fn, args);
    }

    private void expectRaise(String fragment, String fn, Field<?>... args) {
        assertThatThrownBy(() -> call(fn, args))
            .as(fn + " raises " + fragment)
            .isInstanceOf(DataAccessException.class)
            .rootCause().isInstanceOf(SQLException.class).hasMessageContaining(fragment);
    }

    /** The registry's id of {@code (tenant, name)}. */
    private long cid(String tenant, String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant), CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private long seedCollection(String tenant, String name, String model) {
        int dim = model.equals(M384) ? 384 : model.equals(M1024) ? 1024 : 768;
        return call("nx_seed_collection", v(tenant), v(name), v("knowledge"), v("own-" + tenant), v(model), v("v1"), i(dim), v("live"));
    }

    private void seedChunks(String tenant, String collection, String[] chashes, String... textsOf) {
        call("nx_seed_chunks", v(tenant), v(collection), texts(chashes), texts(textsOf));
    }

    private Record chunk(String tenant, String collection, String chashHex) {
        return ctx.selectFrom(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(tenant), CHUNKS.COLLECTION.eq(collection), CHUNKS.CHASH.eq(bytes(chashHex)))
            .fetchOne();
    }

    private int chunkCount(String tenant, String collection) {
        return ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(tenant), CHUNKS.COLLECTION.eq(collection));
    }

    // ---- TEMP --------------------------------------------------------------------------------------------------------

    @Test
    void theServiceRoleHoldsTempAndRunsTheFile() throws Exception {
        // The design rests on TEMP: the owner (a superuser) has it implicitly, and the runtime role must have it too.
        assertThat(ctx.select(DSL.function("has_database_privilege", Boolean.class, DSL.inline("nexus_svc"),
            DSL.function("current_database", String.class), DSL.inline("TEMP"))).fetchOne(0, Boolean.class)).isTrue();
        String tenant = "seed-svc";
        try (Connection svc = DriverManager.getConnection(pg.getJdbcUrl(), PgContainerHelper.SVC_USERNAME, PgContainerHelper.SVC_PASSWORD)) {
            svc.setAutoCommit(true);
            SeedFile.load(svc);
            PgContainerHelper.setTenant(svc, "nexus.tenant", tenant, false);
            Long id = callOn(DSL.using(svc, SQLDialect.POSTGRES), "nx_seed_collection", v(tenant), v("svc-coll"), v("knowledge"), v("own"), v(M768));
            assertThat(id).isPositive();
        }
        assertThat(cid(tenant, "svc-coll")).isPositive();
    }

    // ---- collection ----------------------------------------------------------------------------------------------------

    @Test
    void aCollectionRowCarriesItsIdAndAnIdenticalRepeatReturnsIt() {
        String t = "seed-coll";
        long id = seedCollection(t, "c1", M768);
        assertThat(id).isEqualTo(cid(t, "c1"));
        Record row = ctx.selectFrom(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t), CATALOG_COLLECTIONS.NAME.eq("c1")).fetchOne();
        assertThat(row.get(CATALOG_COLLECTIONS.CONTENT_TYPE)).isEqualTo("knowledge");
        assertThat(row.get(CATALOG_COLLECTIONS.OWNER_ID)).isEqualTo("own-seed-coll");
        assertThat(row.get(CATALOG_COLLECTIONS.EMBEDDING_MODEL)).isEqualTo(M768);
        assertThat(row.get(CATALOG_COLLECTIONS.MODEL_VERSION)).isEqualTo("v1");
        assertThat(row.get(CATALOG_COLLECTIONS.DIMENSION)).isEqualTo(768);
        assertThat(row.get(CATALOG_COLLECTIONS.LIFECYCLE_STATE)).isEqualTo("live");
        assertThat(seedCollection(t, "c1", M768)).isEqualTo(id);
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(t))).isEqualTo(1);
        // the tenant's chunk leaves exist, so a chunk of this tenant routes
        assertThat(call("nx_seed_tenant", v(t))).isZero();
    }

    @Test
    void aCollectionThatExistsWithOtherAttributesRaises() {
        String t = "seed-coll-mismatch";
        seedCollection(t, "c1", M768);
        expectRaise("differs", "nx_seed_collection", v(t), v("c1"), v("knowledge"), v("another-owner"), v(M768), v("v1"), i(768), v("live"));
        expectRaise("differs", "nx_seed_collection", v(t), v("c1"), v("docs"), v("own-" + t), v(M768), v("v1"), i(768), v("live"));
        assertThat(ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(t), CATALOG_COLLECTIONS.NAME.eq("c1")).fetchOne(0, String.class)).isEqualTo("own-" + t);
    }

    @Test
    void aLifecycleThatContradictsTheNameAndAnUnknownModelAreRefused() {
        String t = "seed-coll-bad";
        expectRaise("lifecycle", "nx_seed_collection", v(t), v("quarantine-x"), v("knowledge"), v("own"), v(M768), v("v1"), i(768), v("live"));
        expectRaise("lifecycle", "nx_seed_collection", v(t), v("plain"), v("knowledge"), v("own"), v(M768), v("v1"), i(768), v("quarantine"));
        expectRaise("model", "nx_seed_collection", v(t), v("plain"), v("knowledge"), v("own"), v("no-such-model"), v("v1"), i(768), v("live"));
        expectRaise("dimension", "nx_seed_collection", v(t), v("plain"), v("knowledge"), v("own"), v(M768), v("v1"), i(384), v("live"));
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(t))).isZero();
        // a quarantine-named row with a quarantine lifecycle is coherent
        assertThat(call("nx_seed_collection", v(t), v("quarantine-x"), v("knowledge"), v("own"), v(M768), v("v1"), i(768), v("quarantine"))).isPositive();
    }

    // ---- document ------------------------------------------------------------------------------------------------------

    @Test
    void aDocumentCarriesThePhysicalCollectionIdAndADuplicateRaises() {
        String t = "seed-doc";
        long id = seedCollection(t, "c1", M768);
        assertThat(call("nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc one"))).isEqualTo(1);
        Record doc = ctx.selectFrom(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("1.1.1")).fetchOne();
        assertThat(doc.get(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION)).isEqualTo("c1");
        assertThat(doc.get(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID)).isEqualTo(id);
        assertThat(doc.get(CATALOG_DOCUMENTS.TITLE)).isEqualTo("Doc one");
        assertThat(doc.get(CATALOG_DOCUMENTS.DELETED_AT)).isNull();
        assertThat(doc.get(CATALOG_DOCUMENTS.SOURCE_URI)).isEmpty();
        expectRaise("1.1.1", "nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc one again"));
        expectRaise("not registered", "nx_seed_document", v(t), v("1.1.2"), v("unregistered"), v("x"));
        expectRaise("nx_seed_invalid_source_uri", "nx_seed_document", v(t), v("1.1.3"), v("c1"), v("x"),
            DSL.inline((OffsetDateTime) null, SQLDataType.TIMESTAMPWITHTIMEZONE), v("chroma://c1//abs/x.md"));
        assertThat(call("nx_seed_document", v(t), v("1.1.4"), v("c1"), v("Gone"), at(OffsetDateTime.now()), v("file:///r/g.md"))).isEqualTo(1);
        Record gone = ctx.selectFrom(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("1.1.4")).fetchOne();
        assertThat(gone.get(CATALOG_DOCUMENTS.DELETED_AT)).isNotNull();
        assertThat(gone.get(CATALOG_DOCUMENTS.SOURCE_URI)).isEqualTo("file:///r/g.md");
        assertThat(ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(t))).isEqualTo(2);
    }

    // ---- chunks --------------------------------------------------------------------------------------------------------

    @Test
    void chunksTakeTheRegisteredModelAndIdAndTheRightEmbeddingColumnAtEveryWidth() {
        String t = "seed-chunks";
        long id768 = seedCollection(t, "c768", M768);
        long id384 = seedCollection(t, "c384", M384);
        long id1024 = seedCollection(t, "c1024", M1024);
        assertThat(call("nx_seed_chunks", v(t), v("c768"), texts(hex(1), hex(2)), texts("a", "b"))).isEqualTo(2);
        assertThat(call("nx_seed_chunks", v(t), v("c384"), texts(hex(3)), texts("c"), texts(vec(384, 0.25f)))).isEqualTo(1);
        assertThat(call("nx_seed_chunks", v(t), v("c1024"), texts(hex(4)), texts("d"), texts(vec(1024, 0.5f)), jsons("{\"k\":\"v\"}"))).isEqualTo(1);

        Record r768 = chunk(t, "c768", hex(1));
        assertThat(r768.get(CHUNKS.COLLECTION_ID)).isEqualTo(id768);
        assertThat(r768.get(CHUNKS.EMBEDDING_MODEL)).isEqualTo(M768);
        assertThat(r768.get(CHUNKS.EMBEDDING_384)).isNull();
        assertThat(r768.get(CHUNKS.EMBEDDING_1024)).isNull();
        // the default vector is the zero vector of the registered width
        assertThat(r768.get(CHUNKS.EMBEDDING_768)).isEqualTo(VectorSeeds.vec(768, 0f));
        Record r384 = chunk(t, "c384", hex(3));
        assertThat(r384.get(CHUNKS.COLLECTION_ID)).isEqualTo(id384);
        assertThat(r384.get(CHUNKS.EMBEDDING_MODEL)).isEqualTo(M384);
        assertThat(r384.get(CHUNKS.EMBEDDING_384)).isEqualTo(VectorSeeds.vec(384, 0.25f));
        assertThat(r384.get(CHUNKS.EMBEDDING_768)).isNull();
        Record r1024 = chunk(t, "c1024", hex(4));
        assertThat(r1024.get(CHUNKS.COLLECTION_ID)).isEqualTo(id1024);
        assertThat(r1024.get(CHUNKS.EMBEDDING_MODEL)).isEqualTo(M1024);
        assertThat(r1024.get(CHUNKS.EMBEDDING_1024)).isEqualTo(VectorSeeds.vec(1024, 0.5f));
        assertThat(ctx.select(jsonbGetAttributeAsText(CHUNKS.METADATA, "k")).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c1024")).fetchOne(0, String.class)).isEqualTo("v");
        // a chunk has no owner until a manifest row is written
        assertThat(ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t))).isZero();
    }

    @Test
    void aRepeatWriteFollowsTheStoreRouteAndABadCallRaises() {
        String t = "seed-chunks-conflict";
        seedCollection(t, "c1", M768);
        call("nx_seed_chunks", v(t), v("c1"), texts(hex(10)), texts("first"), DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()),
            jsons("{\"a\":1,\"keep\":\"old\"}"));
        call("nx_seed_age_chunks", v(t), v("c1"), days(40), i(1));
        ctx.update(CHUNKS).set(CHUNKS.RETENTION, "reference-only").setNull(CHUNKS.CHUNK_TEXT).where(CHUNKS.TENANT_ID.eq(t)).execute();
        // the same chash again: text and vector replaced, metadata merged (stored || incoming), retention reset, last_written_at restamped
        assertThat(call("nx_seed_chunks", v(t), v("c1"), texts(hex(10)), texts("second"), texts(vec(768, 0.125f)), jsons("{\"a\":2,\"b\":3}"))).isEqualTo(1);
        assertThat(chunkCount(t, "c1")).isEqualTo(1);
        Record r = chunk(t, "c1", hex(10));
        assertThat(r.get(CHUNKS.CHUNK_TEXT)).isEqualTo("second");
        assertThat(r.get(CHUNKS.RETENTION)).isEqualTo("full");
        assertThat(r.get(CHUNKS.METADATA)).isEqualTo(JSONB.valueOf("{\"a\":2,\"b\":3,\"keep\":\"old\"}"));
        assertThat(r.get(CHUNKS.LAST_WRITTEN_AT)).isAfter(OffsetDateTime.now().minusHours(1));
        assertThat(r.get(CHUNKS.EMBEDDING_768)).isEqualTo(VectorSeeds.vec(768, 0.125f));
        // duplicate ids in one call collapse first-wins, and the returned count is the distinct count
        assertThat(call("nx_seed_chunks", v(t), v("c1"), texts(hex(11), hex(11), hex(12)), texts("x", "y", "z"))).isEqualTo(2);
        assertThat(chunk(t, "c1", hex(11)).get(CHUNKS.CHUNK_TEXT)).isEqualTo("x");

        expectRaise("arrays", "nx_seed_chunks", v(t), v("c1"), texts(hex(13), hex(14)), texts("only-one"));
        expectRaise("chash", "nx_seed_chunks", v(t), v("c1"), texts("not-hex"), texts("t"));
        expectRaise("384", "nx_seed_chunks", v(t), v("c1"), texts(hex(13)), texts("t"), texts(vec(384, 0.1f)));
        expectRaise("not registered", "nx_seed_chunks", v(t), v("unregistered"), texts(hex(13)), texts("t"));
        assertThat(chunkCount(t, "c1")).isEqualTo(3);
    }

    @Test
    void referenceOnlyChunksCarryNoTextRefreshOnARepeatAndRaiseOnABadCall() {
        String t = "seed-ref-chunks";
        long id = seedCollection(t, "c1", M768);
        assertThat(call("nx_seed_reference_chunks", v(t), v("c1"), texts(hex(20), hex(21)), texts(vec(768, 0.5f), vec(768, 0.25f)),
            jsons("{\"k\":1}", "{}"))).isEqualTo(2);
        Record r = chunk(t, "c1", hex(20));
        assertThat(r.get(CHUNKS.CHUNK_TEXT)).isNull();
        assertThat(r.get(CHUNKS.RETENTION)).isEqualTo("reference-only");
        assertThat(r.get(CHUNKS.COLLECTION_ID)).isEqualTo(id);
        assertThat(r.get(CHUNKS.EMBEDDING_MODEL)).isEqualTo(M768);
        assertThat(r.get(CHUNKS.EMBEDDING_768)).isEqualTo(VectorSeeds.vec(768, 0.5f));
        assertThat(r.get(CHUNKS.METADATA)).isEqualTo(JSONB.valueOf("{\"k\": 1}"));
        // a repeat refreshes the embedding and REPLACES the metadata; text and retention stay
        assertThat(call("nx_seed_reference_chunks", v(t), v("c1"), texts(hex(20)), texts(vec(768, 0.75f)), jsons("{\"other\":2}"))).isEqualTo(1);
        r = chunk(t, "c1", hex(20));
        assertThat(r.get(CHUNKS.EMBEDDING_768)).isEqualTo(VectorSeeds.vec(768, 0.75f));
        assertThat(r.get(CHUNKS.METADATA)).isEqualTo(JSONB.valueOf("{\"other\": 2}"));
        assertThat(r.get(CHUNKS.CHUNK_TEXT)).isNull();
        assertThat(r.get(CHUNKS.RETENTION)).isEqualTo("reference-only");
        assertThat(chunkCount(t, "c1")).isEqualTo(2);
        expectRaise("chash", "nx_seed_reference_chunks", v(t), v("c1"), texts("not-hex"));
        expectRaise("not registered", "nx_seed_reference_chunks", v(t), v("unregistered"), texts(hex(22)));
        expectRaise("arrays", "nx_seed_reference_chunks", v(t), v("c1"), texts(hex(22), hex(23)), texts(vec(768, 0.5f)));
        expectRaise("reserved", "nx_seed_reference_chunks", v(t), v("c1"), texts(hex(22)), texts(vec(768, 0.5f)), jsons("{\"quarantined_at\":\"x\"}"));
        expectRaise("768", "nx_seed_reference_chunks", v(t), v("c1"), texts(hex(22)), texts(vec(384, 0.5f)));
        assertThat(chunkCount(t, "c1")).isEqualTo(2);
    }

    @Test
    void forgedChunksMetadataMergesAndABlankRegistryRowAreTheInvalidFunctionsWork() {
        String t = "seed-forged";
        seedCollection(t, "c1", M768);
        String quarantine = "quarantine-forged";
        call("nx_seed_invalid_collection", v(t), v(quarantine), v("knowledge"), v("own"), v(M768), v("v1"), v("quarantine"));
        String stamped = "{\"quarantined_at\":\"2026-01-01T00:00:00Z\"}";
        // the plain function refuses both shapes; the invalid one writes them, counted
        expectRaise("quarantine", "nx_seed_chunks", v(t), v(quarantine), texts(hex(60)), texts("x"));
        expectRaise("reserved", "nx_seed_chunks", v(t), v("c1"), texts(hex(60)), texts("x"), DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()), jsons(stamped));
        assertThat(call("nx_seed_invalid_chunks", v(t), v(quarantine), texts(hex(60)), texts("x"),
            DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()), jsons(stamped))).isEqualTo(1);
        assertThat(call("nx_seed_invalid_chunks", v(t), v("c1"), texts(hex(61)), texts("y"),
            DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()), jsons(stamped))).isEqualTo(1);
        assertThat(chunk(t, quarantine, hex(60)).get(CHUNKS.METADATA)).isEqualTo(JSONB.valueOf(stamped));
        assertThat(chunk(t, "c1", hex(61)).get(CHUNKS.CHUNK_TEXT)).isEqualTo("y");

        // the metadata merge: stored || incoming, nothing else touched, a missing chash raises and writes nothing
        seedChunks(t, "c1", new String[] {hex(62)}, "m");
        call("nx_seed_age_chunks", v(t), v("c1"), days(40), i(2));
        OffsetDateTime before = chunk(t, "c1", hex(62)).get(CHUNKS.LAST_WRITTEN_AT);
        assertThat(call("nx_seed_chunk_metadata", v(t), v("c1"), texts(hex(62), hex(62)), jsons("{\"legacy\":1}", "{\"ignored\":2}"))).isEqualTo(1);
        Record merged = chunk(t, "c1", hex(62));
        assertThat(merged.get(CHUNKS.METADATA)).isEqualTo(JSONB.valueOf("{\"legacy\": 1}"));
        assertThat(merged.get(CHUNKS.LAST_WRITTEN_AT)).isEqualTo(before);
        assertThat(merged.get(CHUNKS.CHUNK_TEXT)).isEqualTo("m");
        expectRaise("a row is missing", "nx_seed_chunk_metadata", v(t), v("c1"), texts(hex(62), hex(63)), jsons("{}", "{}"));
        expectRaise("reserved", "nx_seed_chunk_metadata", v(t), v("c1"), texts(hex(62)), jsons(stamped));

        // a document that names no collection, and an empty name or tenant written on purpose
        assertThat(call("nx_seed_document", v(t), v("1.9.1"), DSL.inline((String) null, SQLDataType.VARCHAR), v("No collection"))).isEqualTo(1);
        var doc = ctx.selectFrom(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("1.9.1")).fetchOne();
        assertThat(doc.get(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION)).isEmpty();
        assertThat(doc.get(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID)).isNull();
        expectRaise("empty one", "nx_seed_collection", v(t), v(""), v("knowledge"), v("own"), v(M768), v("v1"), i(768), v("live"));
        assertThat(call("nx_seed_invalid_collection", v(t), v(""), v("knowledge"), v(t), v(M768), v(""), v("live"))).isPositive();
        assertThat(call("nx_seed_invalid_collection", v(""), v("blank-tenant-coll"), v("knowledge"), v("own"), v(M768), v(""), v("live"))).isPositive();
    }

    // ---- manifest ------------------------------------------------------------------------------------------------------

    @Test
    void aManifestOwnsChunksWithTheIdAndModelAndAMismatchRaises() {
        String t = "seed-manifest";
        long id = seedCollection(t, "c1", M768);
        seedChunks(t, "c1", new String[] {hex(20), hex(21), hex(22)}, "a", "b", "c");
        call("nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc"));
        assertThat(call("nx_seed_manifest", v(t), v("1.1.1"), v("c1"), texts(hex(20), hex(21)), i(5))).isEqualTo(2);
        var rows = ctx.selectFrom(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t), CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("1.1.1"))
            .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION).fetch();
        assertThat(rows).hasSize(2);
        for (int k = 0; k < 2; k++) {
            assertThat(rows.get(k).get(CATALOG_DOCUMENT_CHUNKS.POSITION)).isEqualTo(5 + k);
            assertThat(rows.get(k).get(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX)).isEqualTo(5 + k);
            assertThat(rows.get(k).get(CATALOG_DOCUMENT_CHUNKS.COLLECTION)).isEqualTo("c1");
            assertThat(rows.get(k).get(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID)).isEqualTo(id);
            assertThat(rows.get(k).get(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL)).isEqualTo(M768);
        }
        // a chunk that does not exist, a document that does not exist, a repeat of a position, an unregistered collection
        expectRaise("chunk", "nx_seed_manifest", v(t), v("1.1.1"), v("c1"), texts(hex(99)), i(7));
        expectRaise("document", "nx_seed_manifest", v(t), v("9.9.9"), v("c1"), texts(hex(22)), i(0));
        expectRaise("position", "nx_seed_manifest", v(t), v("1.1.1"), v("c1"), texts(hex(22)), i(5));
        expectRaise("not registered", "nx_seed_manifest", v(t), v("1.1.1"), v("unregistered"), texts(hex(22)), i(9));
        assertThat(ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t))).isEqualTo(2);
    }

    // ---- topics, centroids, aspects -------------------------------------------------------------------------------------

    @Test
    void topicsCentroidsAndAspectsCarryTheIdAndRaiseOnAMismatch() {
        String t = "seed-topics";
        long id = seedCollection(t, "c1", M768);
        call("nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc"));
        assertThat(call("nx_seed_topics", v(t), v("c1"), texts("alpha", "beta"))).isEqualTo(2);
        var topics = ctx.selectFrom(TOPICS).where(TOPICS.TENANT_ID.eq(t)).orderBy(TOPICS.LABEL).fetch();
        assertThat(topics).extracting(rec -> rec.get(TOPICS.LABEL)).containsExactly("alpha", "beta");
        assertThat(topics).extracting(rec -> rec.get(TOPICS.COLLECTION_ID)).containsOnly(id);
        assertThat(call("nx_seed_centroids", v(t), v("c1"), texts("alpha", "beta"))).isEqualTo(2);
        var centroids = ctx.selectFrom(TAXONOMY_CENTROIDS).where(TAXONOMY_CENTROIDS.TENANT_ID.eq(t)).orderBy(TAXONOMY_CENTROIDS.LABEL).fetch();
        assertThat(centroids).hasSize(2);
        for (var c : centroids) {
            assertThat(c.get(TAXONOMY_CENTROIDS.COLLECTION_ID)).isEqualTo(id);
            assertThat(c.get(TAXONOMY_CENTROIDS.EMBEDDING_MODEL)).isEqualTo(M768);
            long topic = ctx.select(TOPICS.ID).from(TOPICS)
                .where(TOPICS.TENANT_ID.eq(t), TOPICS.COLLECTION.eq("c1"), TOPICS.LABEL.eq(c.get(TAXONOMY_CENTROIDS.LABEL))).fetchOne(TOPICS.ID);
            assertThat(c.get(TAXONOMY_CENTROIDS.TOPIC_ID)).isEqualTo(topic);
        }
        expectRaise("topic", "nx_seed_centroids", v(t), v("c1"), texts("no-such-topic"));
        expectRaise("alpha", "nx_seed_centroids", v(t), v("c1"), texts("alpha"));     // a centroid exists already
        expectRaise("alpha", "nx_seed_topics", v(t), v("c1"), texts("alpha"));        // a label already names a topic
        expectRaise("not registered", "nx_seed_topics", v(t), v("unregistered"), texts("x"));

        assertThat(call("nx_seed_aspects", v(t), v("c1"), v("1.1.1"), v("p/doc.md"), v("file:///r/doc.md"))).isEqualTo(1);
        Record a = ctx.selectFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(t)).fetchOne();
        assertThat(a.get(DOCUMENT_ASPECTS.COLLECTION)).isEqualTo("c1");
        assertThat(a.get(DOCUMENT_ASPECTS.COLLECTION_ID)).isEqualTo(id);
        assertThat(a.get(DOCUMENT_ASPECTS.DOC_ID)).isEqualTo("1.1.1");
        assertThat(a.get(DOCUMENT_ASPECTS.SOURCE_PATH)).isEqualTo("p/doc.md");
        assertThat(a.get(DOCUMENT_ASPECTS.SOURCE_URI)).isEqualTo("file:///r/doc.md");
        expectRaise("p/doc.md", "nx_seed_aspects", v(t), v("c1"), v("1.1.1"), v("p/doc.md"), v("file:///r/doc.md"));   // same source_path
        expectRaise("9.9.9", "nx_seed_aspects", v(t), v("c1"), v("9.9.9"), v("p/other.md"), v("file:///r/o.md"));      // no such document
        assertThat(ctx.fetchCount(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID.eq(t))).isEqualTo(1);
    }

    // ---- required counts, and refusals ---------------------------------------------------------------------------------

    @Test
    void theCountedFunctionsRequireTheCountAsked() {
        String t = "seed-required";
        seedCollection(t, "c1", M768);
        seedChunks(t, "c1", new String[] {hex(70), hex(71)}, "a", "b");
        OffsetDateTime stamp = OffsetDateTime.now().minusDays(10);
        // no count at all is no function: the parameter has no default
        expectRaise("does not exist", "nx_seed_age_chunks", v(t), v("c1"), days(40));
        expectRaise("does not exist", "nx_seed_age_orphans", v(t), v("c1"), days(40));
        expectRaise("does not exist", "nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(stamp));
        // a NULL count is refused, not read as "at least one"
        expectRaise("required", "nx_seed_age_chunks", v(t), v("c1"), days(40), DSL.val((Integer) null, SQLDataType.INTEGER));
        expectRaise("required", "nx_seed_age_orphans", v(t), v("c1"), days(40), DSL.val((Integer) null, SQLDataType.INTEGER));
        expectRaise("required", "nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(stamp), DSL.val((Long) null, SQLDataType.BIGINT));
        // nothing moved
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), between(CHUNKS.LAST_WRITTEN_AT, 39, 41))).isZero();
        assertThat(chunkCount(t, "c1")).isEqualTo(2);
    }

    @Test
    void aNullAgeIsRefusedAndDoesNotUndeleteADocument() {
        String t = "seed-null-age";
        seedCollection(t, "c1", M768);
        call("nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Gone"), at(OffsetDateTime.now()));
        expectRaise("age", "nx_seed_age_document_deleted", v(t), v("1.1.1"), DSL.val((DayToSecond) null, SQLDataType.INTERVALDAYTOSECOND));
        assertThat(ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("1.1.1"),
            CATALOG_DOCUMENTS.DELETED_AT.isNotNull())).as("the document is still deleted").isEqualTo(1);
        // the chunk and orphan agings refuse a NULL age too
        seedChunks(t, "c1", new String[] {hex(72)}, "a");
        expectRaise("age", "nx_seed_age_chunks", v(t), v("c1"), DSL.val((DayToSecond) null, SQLDataType.INTERVALDAYTOSECOND), i(1));
        expectRaise("age", "nx_seed_age_orphans", v(t), v("c1"), DSL.val((DayToSecond) null, SQLDataType.INTERVALDAYTOSECOND), i(1));
    }

    @Test
    void aQuarantineIsSeededOnlyByNxSeedQuarantine() {
        String t = "seed-no-forge";
        seedCollection(t, "c1", M768);
        // a quarantine-lifecycle collection, whatever its name says, takes no plain chunk
        call("nx_seed_collection", v(t), v("quarantine-q"), v("knowledge"), v("own-q"), v(M768), v("v1"), i(768), v("quarantine"));
        call("nx_seed_invalid_collection", v(t), v("plain-but-quarantine"), v("knowledge"), v("own-p"), v(M768), v("v1"), v("quarantine"));
        expectRaise("quarantine", "nx_seed_chunks", v(t), v("quarantine-q"), texts(hex(73)), texts("x"));
        expectRaise("quarantine", "nx_seed_chunks", v(t), v("plain-but-quarantine"), texts(hex(73)), texts("x"));
        // the keys only the quarantine functions write are refused in metadata
        for (String key : List.of("quarantined_at", "quarantined_by", "reaper_quarantined_at", "origin_collection", "origin_collection_id")) {
            expectRaise("reserved", "nx_seed_chunks", v(t), v("c1"), texts(hex(73)), texts("x"), DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()),
                jsons("{\"" + key + "\":\"x\"}"));
        }
        // a second chunk's metadata in the same call is checked too
        expectRaise("reserved", "nx_seed_chunks", v(t), v("c1"), texts(hex(73), hex(74)), texts("x", "y"), DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()),
            jsons("{}", "{\"quarantined_by\":\"engine-reaper\"}"));
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t))).isZero();
        // ordinary metadata is unaffected
        assertThat(call("nx_seed_chunks", v(t), v("c1"), texts(hex(73)), texts("x"), DSL.inline((String[]) null, SQLDataType.CLOB.getArrayDataType()),
            jsons("{\"title\":\"t\"}"))).isEqualTo(1);
    }

    private static final Table<?> LATCH = DSL.table(DSL.name("nexus", "rdr229_gate_latch"));
    private static final Field<String> LATCH_GATE = DSL.field(DSL.name("nexus", "rdr229_gate_latch", "gate"), String.class);

    private void latchGate3(boolean on) {
        if (on) {
            ctx.insertInto(LATCH).columns(LATCH_GATE, DSL.field(DSL.name("latched_at"), OffsetDateTime.class), DSL.field(DSL.name("engine_version"), String.class))
                .values("gate3", OffsetDateTime.now(), "seed-test").execute();
        } else {
            ctx.deleteFrom(LATCH).where(LATCH_GATE.eq("gate3")).execute();
        }
    }

    @Test
    void theConflictArmFollowsTheRouteOnTheNameKeyBeforeGate3() {
        String t = "seed-arm-name";
        long id1 = seedCollection(t, "c1", M768);
        long id2 = call("nx_seed_collection", v(t), v("c2"), v("knowledge"), v("other-owner"), v(M768), v("v1"), i(768), v("live"));
        assertThat(ctx.fetchCount(LATCH, LATCH_GATE.eq("gate3"))).as("gate 3 is not latched on this clone").isZero();
        seedChunks(t, "c1", new String[] {hex(80)}, "first");
        // the row's id drifts to c2's; the route's conflict arm sets collection_id back to the registry's
        ctx.update(CHUNKS).set(CHUNKS.COLLECTION_ID, id2).where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c1")).execute();
        assertThat(call("nx_seed_chunks", v(t), v("c1"), texts(hex(80)), texts("second"))).isEqualTo(1);
        assertThat(chunkCount(t, "c1")).isEqualTo(1);
        assertThat(chunk(t, "c1", hex(80)).get(CHUNKS.COLLECTION_ID)).isEqualTo(id1);
        assertThat(chunk(t, "c1", hex(80)).get(CHUNKS.CHUNK_TEXT)).isEqualTo("second");
    }

    @Test
    void theConflictArmFollowsTheRouteOnTheIdKeyOnceGate3Holds() {
        String t = "seed-arm-id";
        long id1 = seedCollection(t, "c1", M768);
        call("nx_seed_collection", v(t), v("c2"), v("knowledge"), v("other-owner"), v(M768), v("v1"), i(768), v("live"));
        seedChunks(t, "c1", new String[] {hex(81)}, "first");
        // A plain migrated database has no id UNIQUE on the parent: LeafIndexPass adds it on a running engine, and the route reads the latch
        // only once it has. So the state gate 3 implies is made here, as the pass does (ADD CONSTRAINT on the parent, adopting the leaves'
        // id indexes), and undone after.
        ctx.alterTable(CHUNKS).add(DSL.constraint("nx_seed_test_cid_uq").unique(CHUNKS.TENANT_ID, CHUNKS.COLLECTION_ID, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL)).execute();
        latchGate3(true);
        try {
            // the row's NAME drifts to c2; the id key arbitrates, and the id arm sets the name back as well as the id
            ctx.update(CHUNKS).set(CHUNKS.COLLECTION, "c2").where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c1")).execute();
            assertThat(call("nx_seed_chunks", v(t), v("c1"), texts(hex(81)), texts("second"))).isEqualTo(1);
            assertThat(chunkCount(t, "c1")).isEqualTo(1);
            assertThat(chunkCount(t, "c2")).isZero();
            Record r = chunk(t, "c1", hex(81));
            assertThat(r.get(CHUNKS.COLLECTION_ID)).isEqualTo(id1);
            assertThat(r.get(CHUNKS.CHUNK_TEXT)).isEqualTo("second");
        } finally {
            latchGate3(false);
            ctx.alterTable(CHUNKS).dropConstraint("nx_seed_test_cid_uq").execute();
        }
    }

    // ---- as the service role, and the exception path ---------------------------------------------------------------------

    @Test
    void asTheServiceRoleASeedIntoAnotherTenantIsRefusedAndItsLeavesRollBack() throws Exception {
        String a = "seed-svc-a";
        String b = "seed-svc-b";
        try (Connection svc = DriverManager.getConnection(pg.getJdbcUrl(), PgContainerHelper.SVC_USERNAME, PgContainerHelper.SVC_PASSWORD)) {
            svc.setAutoCommit(true);
            SeedFile.load(svc);
            PgContainerHelper.setTenant(svc, "nexus.tenant", a, false);
            DSLContext svcCtx = DSL.using(svc, SQLDialect.POSTGRES);
            assertThat(callOn(svcCtx, "nx_seed_collection", v(a), v("c1"), v("knowledge"), v("own"), v(M768))).isPositive();
            TreeSet<String> before = persistentObjects(ctx);
            assertThatThrownBy(() -> callOn(svcCtx, "nx_seed_collection", v(b), v("c1"), v("knowledge"), v("own"), v(M768)))
                .isInstanceOf(DataAccessException.class)
                .rootCause().isInstanceOf(SQLException.class).hasMessageContaining("row-level security");
            assertThat(persistentObjects(ctx)).as("the refused seed left no partition leaf of tenant b").isEqualTo(before);
            assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(b))).isZero();
        }
    }

    @Test
    void aQuarantineThatRaisesLeavesTheCallersTimeoutsAlone() throws Exception {
        String t = "seed-quar-exc";
        seedCollection(t, "c1", M768);
        seedChunks(t, "c1", new String[] {hex(90), hex(91)}, "a", "b");
        OffsetDateTime stamp = OffsetDateTime.now().minusDays(10);
        su.setAutoCommit(false);
        try {
            var settings = DSL.concat(currentSetting("statement_timeout"), DSL.inline("|"), currentSetting("lock_timeout"));
            String before = ctx.select(settings).fetchOne(0, String.class);
            java.sql.Savepoint sp = su.setSavepoint();
            // the engine runs (and sets its timeouts), then the count asked for is not the count moved, and the call raises
            expectRaise("expected 5", "nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(stamp), l(5));
            su.rollback(sp);
            assertThat(ctx.select(settings).fetchOne(0, String.class)).isEqualTo(before);
            assertThat(chunkCount(t, "c1")).as("the raising call moved nothing").isEqualTo(2);
            // and the next call in the same transaction works and also restores
            assertThat(call("nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(stamp), l(2))).isEqualTo(2);
            assertThat(ctx.select(settings).fetchOne(0, String.class)).isEqualTo(before);
        } finally {
            su.rollback();
            su.setAutoCommit(true);
        }
    }

    // ---- aging ---------------------------------------------------------------------------------------------------------

    private static Condition between(Field<OffsetDateTime> f, int minDays, int maxDays) {
        return f.lt(OffsetDateTime.now().minusDays(minDays)).and(f.gt(OffsetDateTime.now().minusDays(maxDays)));
    }

    @Test
    void agingMovesTimestampsBackWithCountedUpdates() {
        String t = "seed-age";
        seedCollection(t, "c1", M768);
        seedChunks(t, "c1", new String[] {hex(30), hex(31), hex(32)}, "a", "b", "c");
        call("nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc"));
        call("nx_seed_manifest", v(t), v("1.1.1"), v("c1"), texts(hex(30), hex(31), hex(32)), i(0));

        assertThat(call("nx_seed_age_chunks", v(t), v("c1"), days(40), i(3))).isEqualTo(3);
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), between(CHUNKS.LAST_WRITTEN_AT, 39, 41))).isEqualTo(3);
        // the count asked for is the count written; none matched is also a raise (an aging that moved nothing is vacuous)
        expectRaise("expected 2", "nx_seed_age_chunks", v(t), v("c1"), days(40), i(2));
        expectRaise("no rows", "nx_seed_age_chunks", v(t), v("no-such"), days(40), i(1));

        // dropping a manifest row leaves a chunk_orphaned_at record; the aging moves it back
        ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t), CATALOG_DOCUMENT_CHUNKS.POSITION.eq(2)).execute();
        assertThat(ctx.fetchCount(CHUNK_ORPHANED_AT, CHUNK_ORPHANED_AT.TENANT_ID.eq(t))).isEqualTo(1);
        assertThat(call("nx_seed_age_orphans", v(t), v("c1"), days(45), i(1))).isEqualTo(1);
        assertThat(ctx.fetchCount(CHUNK_ORPHANED_AT, CHUNK_ORPHANED_AT.TENANT_ID.eq(t), between(CHUNK_ORPHANED_AT.ORPHANED_AT, 44, 46))).isEqualTo(1);
        expectRaise("expected 5", "nx_seed_age_orphans", v(t), v("c1"), days(45), i(5));

        // a deleted document's deleted_at is back-dated; a live document is refused
        call("nx_seed_document", v(t), v("1.1.2"), v("c1"), v("Gone"), at(OffsetDateTime.now()));
        assertThat(call("nx_seed_age_document_deleted", v(t), v("1.1.2"), days(10))).isEqualTo(1);
        assertThat(ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("1.1.2"),
            between(CATALOG_DOCUMENTS.DELETED_AT, 9, 11))).isEqualTo(1);
        expectRaise("not deleted", "nx_seed_age_document_deleted", v(t), v("1.1.1"), days(10));
        expectRaise("9.9.9", "nx_seed_age_document_deleted", v(t), v("9.9.9"), days(10));
    }

    // ---- quarantine ----------------------------------------------------------------------------------------------------

    private static Field<String> currentSetting(String name) {
        return DSL.function("current_setting", SQLDataType.VARCHAR, DSL.inline(name));
    }

    @Test
    void aQuarantineSeededThroughTheFileIsTheEnginesOwnAndReadsAsClientOwned() throws Exception {
        String t = "seed-quar";
        long origin = seedCollection(t, "c1", M768);
        // two orphans (no manifest row) and one owned chunk, which must stay
        seedChunks(t, "c1", new String[] {hex(40), hex(41), hex(42)}, "o1", "o2", "owned");
        call("nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc"));
        call("nx_seed_manifest", v(t), v("1.1.1"), v("c1"), texts(hex(42)), i(0));
        OffsetDateTime stamp = OffsetDateTime.now().minusDays(10);

        // a quarantine sibling that does not say quarantine, or a count that is not the one moved, is refused and moves nothing
        expectRaise("quarantine-", "nx_seed_quarantine", v(t), v("c1"), v("plain-sibling"), at(stamp), l(2));
        expectRaise("expected 3", "nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(stamp), l(3));
        assertThat(chunkCount(t, "c1")).isEqualTo(3);

        // the timeouts the engine function sets for its transaction do not leak into the caller's
        su.setAutoCommit(false);
        try {
            var settings = DSL.concat(currentSetting("statement_timeout"), DSL.inline("|"), currentSetting("lock_timeout"));
            String before = ctx.select(settings).fetchOne(0, String.class);
            assertThat(call("nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(stamp), l(2))).isEqualTo(2);
            assertThat(ctx.select(settings).fetchOne(0, String.class)).isEqualTo(before);
            su.commit();
        } finally {
            su.rollback();
            su.setAutoCommit(true);
        }

        assertThat(chunkCount(t, "c1")).isEqualTo(1);
        assertThat(chunkCount(t, "quarantine-c1")).isEqualTo(2);
        long qid = cid(t, "quarantine-c1");
        assertThat(ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(t), CATALOG_COLLECTIONS.NAME.eq("quarantine-c1")).fetchOne(0, String.class)).isEqualTo("quarantine");
        // the engine function stamped origin_collection_id and the caller's back-dated quarantined_at; the file wrote no metadata
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION_ID.eq(qid),
            jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection_id").eq(Long.toString(origin)),
            jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection").eq("c1"),
            jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_at").eq(STAMP.format(stamp)))).isEqualTo(2);
        // the file adds no quarantined_by / reaper_quarantined_at tag, so the reaper does not own the rows
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("quarantine-c1"),
            DSL.condition(reaperOwnsQuarantinedRow(CHUNKS.METADATA)))).isZero();
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("quarantine-c1"),
            jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_by").isNotNull()
                .or(jsonbGetAttributeAsText(CHUNKS.METADATA, "reaper_quarantined_at").isNotNull()))).isZero();
        // aging the stamp: counted, the form the engine writes, and a stamp the rows did not have is never invented
        expectRaise("expected 3", "nx_seed_age_quarantine", v(t), v("quarantine-c1"), days(20), i(3));
        expectRaise("an age is required", "nx_seed_age_quarantine", v(t), v("quarantine-c1"), DSL.val(null, SQLDataType.INTERVALDAYTOSECOND), i(2));
        expectRaise("no stamped row", "nx_seed_age_quarantine", v(t), v("c1"), days(20), i(1));
        assertThat(call("nx_seed_age_quarantine", v(t), v("quarantine-c1"), days(20), i(2))).isEqualTo(2);
        for (String aged : ctx.select(jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_at")).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("quarantine-c1")).fetch(0, String.class)) {
            // the engine's form (UTC ISO to the second), 20 days back from now, give or take the seconds the call took
            assertThat(aged).matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z");
            assertThat(java.time.Instant.parse(aged)).isBetween(
                java.time.Instant.now().minus(java.time.Duration.ofDays(20)).minusSeconds(30),
                java.time.Instant.now().minus(java.time.Duration.ofDays(20)).plusSeconds(30));
        }
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t), CHUNKS.COLLECTION.eq("c1"),
            jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_at").isNotNull())).as("the owned chunk got no stamp").isZero();
        // and the engine's client-quarantine expiry sees them: it expires exactly the two (the reaper's expiry would have left them)
        var expired = ctx.selectFrom(GC_EXPIRE_QUARANTINE.call(768, t, "quarantine-c1", "c1", STAMP.format(OffsetDateTime.now().minusDays(1)), 1.0, 1_000_000, true))
            .fetchOne();
        assertThat(expired.get(GC_EXPIRE_QUARANTINE.EXPIRED)).isEqualTo(2L);
        assertThat(chunkCount(t, "quarantine-c1")).isZero();
        // the owned chunk was never a victim
        assertThat(chunkCount(t, "c1")).isEqualTo(1);
    }

    @Test
    void aQuarantineOfAnUnregisteredOriginRaises() {
        expectRaise("not registered", "nx_seed_quarantine", v("seed-quar-none"), v("nope"), v("quarantine-nope"),
            at(OffsetDateTime.now().minusDays(10)), l(1));
    }

    // ---- invalid state -------------------------------------------------------------------------------------------------

    @Test
    void theInvalidFunctionsWriteTheContradictionTheyAreNamedFor() {
        String t = "seed-invalid";
        long id = call("nx_seed_invalid_collection", v(t), v("not-a-quarantine"), v("knowledge"), v("own"), v(M768), v("v1"), v("quarantine"));
        assertThat(id).isEqualTo(cid(t, "not-a-quarantine"));
        assertThat(ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(0, String.class)).isEqualTo("quarantine");
        long id2 = call("nx_seed_invalid_collection", v(t), v("quarantine-but-live"), v("knowledge"), v("own2"), v(M768), v("v1"), v("live"));
        assertThat(ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id2)).fetchOne(0, String.class)).isEqualTo("live");
        expectRaise("differs", "nx_seed_invalid_collection", v(t), v("not-a-quarantine"), v("knowledge"), v("own"), v(M768), v("v1"), v("live"));

        // an owner the name does not carry
        assertThat(call("nx_seed_invalid_collection_owner", v(t), v("not-a-quarantine"), v("row-owner"))).isEqualTo(1);
        assertThat(ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(0, String.class)).isEqualTo("row-owner");
        expectRaise("no-such", "nx_seed_invalid_collection_owner", v(t), v("no-such"), v("x"));

        // a chroma:// source_uri on a document the plain seed would refuse
        call("nx_seed_document", v(t), v("1.1.1"), v("not-a-quarantine"), v("Doc"));
        assertThat(call("nx_seed_invalid_source_uri", v(t), v("1.1.1"), v("chroma://gate-stem//abs/path/r.md"))).isEqualTo(1);
        assertThat(ctx.select(CATALOG_DOCUMENTS.SOURCE_URI).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(t), CATALOG_DOCUMENTS.TUMBLER.eq("1.1.1")).fetchOne(0, String.class))
            .isEqualTo("chroma://gate-stem//abs/path/r.md");
        expectRaise("9.9.9", "nx_seed_invalid_source_uri", v(t), v("9.9.9"), v("chroma://x//y"));
    }

    // ---- nothing persists ----------------------------------------------------------------------------------------------

    private static final Table<?> PG_PROC = DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p");
    private static final Table<?> PG_CLASS = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
    private static final Table<?> PG_NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");

    private static Condition nsOf(String rel, String column) {
        return DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name(rel, column)));
    }

    /** Every proc and relation outside the session temp schemas, as {@code kind|schema|name|args-or-relkind}. */
    private static TreeSet<String> persistentObjects(DSLContext c) {
        Field<String> nsp = DSL.field(DSL.name("n", "nspname"), String.class);
        Condition persistent = nsp.notLike("pg\\_temp\\_%", '\\').and(nsp.notLike("pg\\_toast\\_temp\\_%", '\\'));
        TreeSet<String> out = new TreeSet<>();
        Field<String> proname = DSL.field(DSL.name("p", "proname"), String.class);
        Field<String> args = DSL.function("pg_get_function_identity_arguments", String.class, DSL.field(DSL.name("p", "oid")));
        c.select(nsp, proname, args).from(PG_PROC).join(PG_NAMESPACE).on(nsOf("p", "pronamespace"))
            .where(persistent).forEach(r -> out.add("proc|" + r.value1() + "|" + r.value2() + "|" + r.value3()));
        Field<String> relname = DSL.field(DSL.name("c", "relname"), String.class);
        Field<String> relkind = DSL.field(DSL.name("c", "relkind"), String.class);
        c.select(nsp, relname, relkind).from(PG_CLASS).join(PG_NAMESPACE).on(nsOf("c", "relnamespace"))
            .where(persistent).forEach(r -> out.add("rel|" + r.value1() + "|" + r.value2() + "|" + r.value3()));
        return out;
    }

    @Test
    void theFileCreatesNothingOutsidePgTemp() throws Exception {
        String t = "seed-nopersist";
        try (Connection c2 = pg.createConnection("")) {
            c2.setAutoCommit(true);
            DSLContext x = DSL.using(c2, SQLDialect.POSTGRES);
            // The one DDL the file may do is the engine's own create_tenant_partitions, called by nx_seed_tenant: the leaves a tenant's
            // first token creates. It is explicit, and taken before the snapshot; everything after it is diffed.
            TreeSet<String> beforeLeaves = persistentObjects(x);
            SeedFile.load(c2);
            assertThat(persistentObjects(x)).as("loading the file creates no persistent object").isEqualTo(beforeLeaves);
            assertThat(callOn(x, "nx_seed_tenant", v(t))).as("a fresh tenant's leaves").isPositive();
            TreeSet<String> before = persistentObjects(x);
            TreeSet<String> leaves = new TreeSet<>(before);
            leaves.removeAll(beforeLeaves);
            assertThat(leaves).as("nx_seed_tenant made the tenant's partition leaves (tables, their indexes and toast tables) and no function")
                .isNotEmpty().allMatch(o -> o.startsWith("rel|"));

            // every function is one this session's pg_temp holds, SECURITY INVOKER, and no nx_seed_ function exists in any persistent schema
            // (other live sessions' pg_temp schemas show in pg_proc too, so this session's own is selected by pg_my_temp_schema())
            Field<String> name = DSL.field(DSL.name("p", "proname"), String.class);
            Field<Boolean> secdef = DSL.field(DSL.name("p", "prosecdef"), Boolean.class);
            List<String> defined = new ArrayList<>();
            x.select(name, secdef).from(PG_PROC)
                .where(name.like("nx\\_seed\\_%", '\\'),
                    DSL.field(DSL.name("p", "pronamespace")).eq(DSL.function("pg_my_temp_schema", Object.class)))
                .forEach(r -> defined.add(r.value1() + "|" + r.value2()));
            assertThat(defined).containsExactlyInAnyOrderElementsOf(FUNCTIONS.stream().map(f -> f + "|false").toList());
            Field<String> nsp = DSL.field(DSL.name("n", "nspname"), String.class);
            assertThat(x.fetchCount(DSL.selectOne().from(PG_PROC).join(PG_NAMESPACE).on(nsOf("p", "pronamespace"))
                .where(name.like("nx\\_seed\\_%", '\\'), nsp.notLike("pg\\_temp\\_%", '\\'))))
                .as("nx_seed_ functions outside a pg_temp schema").isZero();

            // run every function once, then diff again: calling them creates no object either (the engine function's temp table is pg_temp's)
            callOn(x, "nx_seed_collection", v(t), v("c1"), v("knowledge"), v("own"), v(M768), v("v1"), i(768), v("live"));
            callOn(x, "nx_seed_chunks", v(t), v("c1"), texts(hex(50), hex(51)), texts("a", "b"));
            callOn(x, "nx_seed_document", v(t), v("1.1.1"), v("c1"), v("Doc"));
            callOn(x, "nx_seed_document", v(t), v("1.1.2"), v("c1"), v("Gone"), at(OffsetDateTime.now()));
            callOn(x, "nx_seed_manifest", v(t), v("1.1.1"), v("c1"), texts(hex(50)), i(0));
            callOn(x, "nx_seed_topics", v(t), v("c1"), texts("tp"));
            callOn(x, "nx_seed_centroids", v(t), v("c1"), texts("tp"));
            callOn(x, "nx_seed_aspects", v(t), v("c1"), v("1.1.1"), v("p.md"), v("file:///r/p.md"));
            callOn(x, "nx_seed_age_chunks", v(t), v("c1"), days(40), i(2));
            x.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(t)).execute();
            callOn(x, "nx_seed_age_orphans", v(t), v("c1"), days(40), i(1));
            callOn(x, "nx_seed_age_document_deleted", v(t), v("1.1.2"), days(5));
            callOn(x, "nx_seed_quarantine", v(t), v("c1"), v("quarantine-c1"), at(OffsetDateTime.now().minusDays(10)), l(2));
            callOn(x, "nx_seed_invalid_collection", v(t), v("odd"), v("knowledge"), v("own"), v(M768), v("v1"), v("quarantine"));
            callOn(x, "nx_seed_invalid_collection_owner", v(t), v("odd"), v("other"));
            callOn(x, "nx_seed_invalid_source_uri", v(t), v("1.1.1"), v("chroma://c1//abs/x.md"));
            assertThat(persistentObjects(x)).as("calling every function creates no persistent object").isEqualTo(before);
        }
    }

    @Test
    void theFileDefinesNoStatementOtherThanCreateFunctionInPgTemp() throws Exception {
        // the file is data-free and persistence-free by construction: its only statements are CREATE [OR REPLACE] FUNCTION pg_temp.nx_seed_*
        String text = seedText();
        String noComments = text.replaceAll("(?m)^\\s*--.*$", "");
        // strip dollar-quoted bodies (a body may hold a nested $q$ literal, so the closing tag must equal the opening one), then every remaining statement must be a pg_temp function definition
        String skeleton = noComments.replaceAll("(?s)(\\$[a-z_]*\\$).*?\\1", "\\$\\$");
        int statements = 0;
        for (String stmt : skeleton.split(";")) {
            String s = stmt.strip();
            if (s.isEmpty()) continue;
            statements++;
            assertThat(s).as("statement outside the allowed shape: " + s).matches("(?s)CREATE OR REPLACE FUNCTION pg_temp\\.nx_seed_[a-z_0-9]+\\(.*");
            assertThat(s).as("SECURITY INVOKER is stated").contains("SECURITY INVOKER");
            assertThat(s).doesNotContain("SECURITY DEFINER");
        }
        assertThat(statements).as("one definition per function").isEqualTo(FUNCTIONS.size());
        assertThat(text).containsIgnoringCase("TEST SUBSTRATE ONLY");
        // FORMAT only: the header names a changeset id. That it is the changelog's last schema changeset is SeedSchemaGuardTest's check.
        assertThat(text).containsPattern("Follows the schema through changeset (?:[a-z]+(?:-[a-z]+)*-[0-9]+-[0-9]+|rdr229-p41-step[45]-[a-z0-9_]+|rdr229-p4g-[a-z0-9-]+)");
        assertThat(text).as("the header says what is enforced and what is not").contains("NOT ENFORCED");
    }
}
