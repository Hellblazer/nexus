// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_MODELS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;

import dev.nexus.service.db.Chash;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.VectorSeeds;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.Record;
import org.jooq.Result;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): the store the name-lookup function tests run on. It is the store the real path leaves: the real drop's {@code on_complete}, the
 * POST2 shape, the drop move planted complete, then ONE real Liquibase boot ({@link P41Step5Support#migrate}), so step 4, the name-lookup functions changeset and step 5's registry
 * changeset have all applied. A tombstone and a live row can share tenant, label and model here, which is the point of the tests. The calls are the statements of
 * {@code rdr229/p41-step5-name-lookup-calls.txt} (one {@code key TAB statement} per line, {@code ?} binds), run through jOOQ's plain-SQL entry with a variable the gates do not read as inline SQL.
 */
final class Step5NameLookupEnv implements AutoCloseable {

    private static final String CALLS = "/rdr229/p41-step5-name-lookup-calls.txt";
    private static final Map<String, String> STATEMENTS = load();

    final PostgreSQLContainer<?> pg;
    final Connection su;
    final DSLContext ctx;

    private Step5NameLookupEnv(PostgreSQLContainer<?> pg, Connection su) {
        this.pg = pg;
        this.su = su;
        this.ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    /** The real post-step-5 store. */
    static Step5NameLookupEnv start() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        Connection su = pg.createConnection("");
        P41Step5Support.bootRealPost2(su);
        P41Step5Support.migrate(su);
        return new Step5NameLookupEnv(pg, su);
    }

    /** The store the real drop leaves BEFORE any later boot: the old registry shape (the name key still in force), no step 4, no step 5. */
    static Step5NameLookupEnv startPre() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        Connection su = pg.createConnection("");
        P41Step5Support.bootRealPost2(su);
        return new Step5NameLookupEnv(pg, su);
    }

    /** Boots the real changelog tree once more, as the engine's next start does. */
    void migrate() throws Exception {
        P41Step5Support.migrate(su);
    }

    @Override
    public void close() throws Exception {
        su.close();
        pg.stop();
    }

    private static Map<String, String> load() {
        Map<String, String> out = new HashMap<>();
        try (InputStream in = Step5NameLookupEnv.class.getResourceAsStream(CALLS)) {
            if (in == null) {
                throw new IllegalStateException(CALLS + " is not on the test classpath");
            }
            for (String line : new String(in.readAllBytes(), StandardCharsets.UTF_8).split("\n")) {
                if (line.isBlank() || line.startsWith("#")) {
                    continue;
                }
                int tab = line.indexOf('\t');
                out.put(line.substring(0, tab), line.substring(tab + 1).trim());
            }
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return out;
    }

    /** The rows of the statement {@code key} with {@code binds}. */
    Result<Record> call(String key, Object... binds) {
        String stmt = STATEMENTS.get(key);
        if (stmt == null) {
            throw new IllegalArgumentException("no statement " + key + " in " + CALLS);
        }
        return ctx.resultQuery(stmt, binds).fetch();
    }

    /** The session's tenant setting, which the functions that read {@code nexus.tenant} use. */
    void tenant(String tenant) {
        call("setTenant", tenant);
    }

    /** A model the registry knows at {@code dim}. */
    String model(int dim) {
        return ctx.select(EMBEDDING_MODELS.EMBEDDING_MODEL).from(EMBEDDING_MODELS).where(EMBEDDING_MODELS.DIMENSION.eq(dim))
            .orderBy(EMBEDDING_MODELS.EMBEDDING_MODEL).limit(1).fetchOne(EMBEDDING_MODELS.EMBEDDING_MODEL);
    }

    void partitions(String tenant) {
        PgContainerHelper.ensureTenantPartitions(ctx, tenant);
    }

    /** A registry row with its id given; {@code successor} null makes it live. */
    void row(String tenant, long id, String name, String model, String owner, Long successor) {
        row(tenant, id, name, model, owner, successor, "live");
    }

    /** As above with the row's lifecycle state ({@code quarantine} for a sibling). */
    void row(String tenant, long id, String name, String model, String owner, Long successor, String lifecycle) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, tenant).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, lifecycle);
        if (successor != null) {
            insert.set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        }
        insert.execute();
    }

    /** The chash a test names {@code tag} (distinct per tag). */
    static byte[] chash(String tag) {
        return Chash.ofText("step5-name-lookup/" + tag).toBytes();
    }

    static String hex(byte[] chash) {
        return Chash.fromSha256Bytes(chash).toHex();
    }

    /** A {@code dim}-wide chunk of {@code collectionId}. */
    void chunk(String tenant, long collectionId, String model, int dim, byte[] chash, float fill) {
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, tenant).set(CHUNKS.CHASH, chash).set(CHUNKS.EMBEDDING_MODEL, model)
            .set(CHUNKS.COLLECTION_ID, collectionId).set(CHUNKS.CHUNK_TEXT, "seed " + hex(chash))
            .set(VectorSeeds.chunkEmbedding(dim), VectorSeeds.vec(dim, fill)).execute();
    }

    /** A {@code dim}-wide chunk last written {@code ageDays} ago, carrying {@code metadata} (a JSON object). */
    void chunk(String tenant, long collectionId, String model, int dim, byte[] chash, float fill, int ageDays, String metadata) {
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, tenant).set(CHUNKS.CHASH, chash).set(CHUNKS.EMBEDDING_MODEL, model)
            .set(CHUNKS.COLLECTION_ID, collectionId).set(CHUNKS.CHUNK_TEXT, "seed " + hex(chash))
            .set(VectorSeeds.chunkEmbedding(dim), VectorSeeds.vec(dim, fill)).set(CHUNKS.METADATA, JSONB.valueOf(metadata))
            .set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minusDays(ageDays)).execute();
    }

    /** True when the chunk {@code chash} is held by the registry row {@code collectionId}. */
    boolean holds(String tenant, long collectionId, byte[] chash) {
        return ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION_ID.eq(collectionId)).and(CHUNKS.CHASH.eq(chash)));
    }

    /** The live (not superseded) registry row of {@code name}, or null. */
    Long liveId(String tenant, String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.NAME.eq(name)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    /** A live catalog document {@code tumbler} of the registry row {@code collectionId}. */
    void document(String tenant, String tumbler, long collectionId) {
        ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, tenant).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, "fixture " + tumbler).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, collectionId).execute();
    }

    /** A manifest row of {@code doc} at position 0 for a chunk of {@code collectionId}. */
    void manifest(String tenant, String doc, long collectionId, String model, byte[] chash) {
        ctx.insertInto(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, chash)
            .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, collectionId).execute();
    }

    /** A topic of {@code collectionId}; returns its id. */
    long topic(String tenant, long collectionId, String label) {
        return ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, tenant).set(TOPICS.LABEL, label).set(TOPICS.COLLECTION_ID, collectionId)
            .set(TOPICS.CREATED_AT, OffsetDateTime.now()).returning(TOPICS.ID).fetchOne().getId();
    }

    /** A centroid of {@code topic} in {@code collectionId}. */
    void centroid(String tenant, long collectionId, String model, int dim, long topic, float fill) {
        ctx.insertInto(TAXONOMY_CENTROIDS).set(TAXONOMY_CENTROIDS.TENANT_ID, tenant).set(TAXONOMY_CENTROIDS.TOPIC_ID, topic)
            .set(TAXONOMY_CENTROIDS.EMBEDDING_MODEL, model).set(TAXONOMY_CENTROIDS.LABEL, "centroid")
            .set(VectorSeeds.centroidEmbedding(dim), VectorSeeds.vec(dim, fill)).set(TAXONOMY_CENTROIDS.COLLECTION_ID, collectionId).execute();
    }
}
