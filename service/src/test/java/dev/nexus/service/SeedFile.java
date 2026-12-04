// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;
import org.jooq.DataType;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.jooq.types.DayToSecond;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.time.Duration;
import java.util.List;

/**
 * Loads {@code src/test/resources/seed/nexus_seed.sql}, the head-schema seeding file for test substrates (nexus-clfse.2), into one
 * session. The file defines only {@code pg_temp.nx_seed_*} functions (SECURITY INVOKER), so they live as long as the connection and
 * nothing persists; a caller loads it once per connection and calls the functions through typed jOOQ
 * ({@code DSL.function(DSL.name("pg_temp", "nx_seed_collection"), ...)}). Test substrates only: the file is never loaded against
 * production. There is no SQL string in Java: the text is the resource, run by {@link PgContainerHelper}'s one sanctioned raw execute.
 */
public final class SeedFile {

    /** The classpath name of the file. */
    public static final String RESOURCE = "/seed/nexus_seed.sql";

    private SeedFile() {}

    /** The file's text. */
    public static String text() throws Exception {
        try (InputStream in = SeedFile.class.getResourceAsStream(RESOURCE)) {
            if (in == null) {
                throw new IllegalStateException("seed file not found on the test classpath: " + RESOURCE);
            }
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    /** Loads the file into {@code conn}'s session and returns the driver's {@code SQLWarning} messages. */
    public static List<String> load(Connection conn) throws Exception {
        return PgContainerHelper.runSqlText(conn, text());
    }

    // ---- the head-schema branch of the Java seeds (nexus-clfse.2 step 4) ------------------------------------------------

    /**
     * True when the schema is the head layout the file models: the id columns of vectors-068 exist. A container migrated only part
     * way (the pre-walk fixtures, the upgrade rehearsals) keeps the seeds' own older INSERTs; everything at or past vectors-068 goes
     * through the file, so a schema change breaks this one place.
     */
    public static boolean applies(DSLContext ctx) {
        return CollectionIdSeeds.hasIdColumns(ctx);
    }

    private static boolean loaded(DSLContext c) {
        return Boolean.TRUE.equals(c.select(DSL.function("to_regproc", Object.class, DSL.val("pg_temp.nx_seed_tenant")).isNotNull())
            .fetchOne(0, Boolean.class));
    }

    /**
     * Calls {@code pg_temp.<fn>(args)} on {@code ctx}'s connection and returns its one value, loading the file into that session first
     * when it is not there (a probe per call: the functions are per-session, and a rolled-back transaction takes them with it). Load and
     * call share one connection, so a pooled context does not split them.
     */
    static <T> T call(DSLContext ctx, DataType<T> type, String fn, Field<?>... args) {
        return ctx.connectionResult(conn -> {
            DSLContext c = DSL.using(conn, ctx.dialect(), ctx.settings());
            if (!loaded(c)) {
                load(conn);
            }
            Field<T> f = DSL.function(DSL.name("pg_temp", fn), type, args);
            return c.select(f).fetchOne(f);
        });
    }

    private static Field<String> v(String s) {
        return DSL.val(s, SQLDataType.VARCHAR);
    }

    private static Field<String[]> texts(List<String> xs) {
        return DSL.val(xs.toArray(String[]::new), SQLDataType.CLOB.getArrayDataType());
    }

    private static Field<JSONB[]> jsons(List<JSONB> xs) {
        return xs == null ? DSL.val(null, SQLDataType.JSONB.getArrayDataType())
                          : DSL.val(xs.toArray(JSONB[]::new), SQLDataType.JSONB.getArrayDataType());
    }

    private static Field<DayToSecond> interval(Duration d) {
        return DSL.val(DayToSecond.valueOf(d), SQLDataType.INTERVALDAYTOSECOND);
    }

    /** {@code nx_seed_collection}: registers {@code (tenant, name)} and the tenant's partition leaves; returns the registry id. */
    public static long collection(DSLContext ctx, String tenant, String name, String contentType, String ownerId, String model,
                                  String modelVersion, String lifecycleState) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_collection", v(tenant), v(name), v(contentType), v(ownerId), v(model), v(modelVersion),
            DSL.val(null, SQLDataType.INTEGER), v(lifecycleState));
    }

    /** {@code nx_seed_invalid_collection}: a registry row the plain function refuses (an empty name or tenant, a lifecycle that contradicts the name). */
    public static long invalidCollection(DSLContext ctx, String tenant, String name, String contentType, String ownerId, String model,
                                         String lifecycleState) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_invalid_collection", v(tenant), v(name), v(contentType), v(ownerId), v(model), v(""),
            v(lifecycleState));
    }

    /** {@code nx_seed_document}: one live document of {@code collection} (none when {@code null}), with the registry's id. */
    public static void document(DSLContext ctx, String tenant, String tumbler, String collection, String title) {
        call(ctx, SQLDataType.BIGINT, "nx_seed_document", v(tenant), v(tumbler), v(collection), v(title),
            DSL.val(null, SQLDataType.TIMESTAMPWITHTIMEZONE), DSL.val(null, SQLDataType.VARCHAR));
    }

    /**
     * {@code nx_seed_chunks}: {@code chashHex} (64 lowercase hex each), their texts, vector literals ({@code null} entries mean the zero
     * vector of the model's width) and metadata ({@code null} list means none). Returns the distinct chunks written.
     */
    public static int chunks(DSLContext ctx, String tenant, String collection, List<String> chashHex, List<String> chunkTexts,
                             List<String> vectors, List<JSONB> metadata) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_chunks", v(tenant), v(collection), texts(chashHex), texts(chunkTexts),
            vectors == null ? DSL.val(null, SQLDataType.CLOB.getArrayDataType()) : texts(vectors), jsons(metadata)).intValue();
    }

    /** {@code nx_seed_reference_chunks}: reference-only chunks (no text), refreshed on a repeat. */
    public static int referenceChunks(DSLContext ctx, String tenant, String collection, List<String> chashHex, List<String> vectors,
                                      List<JSONB> metadata) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_reference_chunks", v(tenant), v(collection), texts(chashHex),
            vectors == null ? DSL.val(null, SQLDataType.CLOB.getArrayDataType()) : texts(vectors), jsons(metadata)).intValue();
    }

    /** {@code nx_seed_manifest}: manifest rows for {@code chashHex} at successive positions from {@code firstPosition}. */
    public static int manifest(DSLContext ctx, String tenant, String doc, String collection, List<String> chashHex, int firstPosition) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_manifest", v(tenant), v(doc), v(collection), texts(chashHex),
            DSL.val(firstPosition, SQLDataType.INTEGER)).intValue();
    }

    /** {@code nx_seed_age_chunks}: sets {@code last_written_at} to now minus {@code age} on every chunk of the collection; {@code expected} is the count. */
    public static int ageChunks(DSLContext ctx, String tenant, String collection, Duration age, int expected) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_age_chunks", v(tenant), v(collection), interval(age),
            DSL.val(expected, SQLDataType.INTEGER)).intValue();
    }

    /** {@code nx_seed_age_orphans}: sets the orphan record's {@code orphaned_at} to now minus {@code age}; {@code expected} is the count. */
    public static int ageOrphans(DSLContext ctx, String tenant, String collection, Duration age, int expected) {
        return call(ctx, SQLDataType.BIGINT, "nx_seed_age_orphans", v(tenant), v(collection), interval(age),
            DSL.val(expected, SQLDataType.INTEGER)).intValue();
    }
}
