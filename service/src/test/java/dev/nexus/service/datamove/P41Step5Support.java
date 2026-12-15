// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): what the step-5 tests share. The store is the one the real path leaves: the stamped pre-drop store, the drop move's real
 * {@code on_complete} ({@link P41RealDrop}), the POST2 shape on top (the chunk family's names gone), the drop move planted complete; a {@link #migrate} then walks the real
 * Liquibase tree, so step 4's eleven changesets and step 5's registry changeset apply at that one boot.
 */
public final class P41Step5Support {

    static final String DROP = "rdr229-p41-drop";
    static final String NAME_KEY_DROP = "rdr229-name-key-drop";
    public static final String STEP5_ID = "rdr229-p41-step5-catalog_collections";
    public static final String NAME_LOOKUP_ID = "rdr229-p41-step5-name-lookup-functions";
    static final String NAME_LOOKUP_FILE = "db/changelog/vectors-095-rdr229-p41-step5-name-lookup-functions.xml";
    static final String STEP5_FILE = "db/changelog/vectors-095-rdr229-p41-step5-registry.xml";
    static final String DROP_LIST = "/rdr229/p41-step5-drop-list.tsv";
    static final String DISPOSITIONS = "/rdr229/p35b-reader-dispositions.tsv";

    private P41Step5Support() { }

    /** The store the real drop leaves at POST2, the drop move planted complete, nothing migrated since. */
    public static void bootRealPost2(Connection su) throws Exception {
        bootRealPost2(su, c -> { });
    }

    /** What a test does to the stamped pre-drop store, before the drop move's on_complete runs: seeds rows by name and id, which the drop then carries forward. */
    @FunctionalInterface
    public interface PreDropSeed {
        void seed(Connection su) throws Exception;
    }

    /** {@link #bootRealPost2(Connection)} with {@code seed} run on the stamped pre-drop store first, so the rows it writes go through the real drop, step 4 and step 5 as an install's rows do. */
    public static void bootRealPost2(Connection su, PreDropSeed seed) throws Exception {
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        seed.seed(su);
        P41RealDrop.apply(su);   // the drop move's real on_complete (it redefines the functions into their id-only bodies) before the shape goes on top, as ImportTestEnv.startPostDrop
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        plantTheCompletedDropMove(DSL.using(su, SQLDialect.POSTGRES));
    }

    /**
     * {@link #bootRealPost2}'s store without the drop move's on_complete: the POST2 shape (the name columns and keys the drop move takes are gone), the drop move and the name-key drop move planted
     * complete, and every function body the changelog's last definer's. The store the P3.5b reader census describes (its objects are the changelog's last definers); after {@link #migrate} it is also
     * the store step 4 and step 5 leave, with the 44 name-path functions dropped.
     */
    public static void bootPost2WithTheChangelogBodies(Connection su) throws Exception {
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        plantTheCompletedDropMove(DSL.using(su, SQLDialect.POSTGRES));
    }

    /** The drop move and the name-key drop move, both complete: step 5's precondition (vectors-095) needs both. */
    public static void plantTheCompletedDropMove(DSLContext ctx) {
        for (String label : List.of(DROP, NAME_KEY_DROP)) {
            ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, label).set(DATA_MOVES.TEMPLATE, "the template text of a move")
                .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
                .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
                .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + label + ":test")
                .set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
        }
    }

    /** The engine's next boot over the real changelog tree. */
    public static void migrate(Connection su) throws Exception {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(su.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }

    /** One drop-list overload: {@code name} and the identity argument types, in the order {@code pg_get_function_identity_arguments} prints them. */
    record Overload(String name, String types, String source) {
        /** {@code name(types)}, the form {@code to_regprocedure} reads (the schema is added by the caller). */
        String identity() {
            return name + "(" + types + ")";
        }
    }

    /** The frozen drop list ({@code p41-step5-drop-list.tsv}), in file order. */
    static List<Overload> dropList() {
        List<Overload> out = new ArrayList<>();
        for (String line : lines(DROP_LIST)) {
            String[] f = line.split("\t", -1);
            if (f.length != 2) throw new IllegalStateException("a drop-list row has the identity and the source, TAB separated: " + line);
            int open = f[0].indexOf('(');
            out.add(new Overload(f[0].substring(0, open), f[0].substring(open + 1, f[0].length() - 1), f[1]));
        }
        return out;
    }

    /** The non-comment, non-blank lines of a test resource. */
    static List<String> lines(String resource) {
        try (var in = P41Step5Support.class.getResourceAsStream(resource)) {
            if (in == null) throw new IllegalStateException("missing " + resource);
            List<String> out = new ArrayList<>();
            for (String line : new String(in.readAllBytes(), StandardCharsets.UTF_8).split("\n")) {
                if (line.isBlank() || line.startsWith("#")) continue;
                out.add(line);
            }
            return out;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** True when a test resource is on the classpath. */
    static boolean present(String resource) {
        return P41Step5Support.class.getResource(resource) != null;
    }

    private static final Pattern DROP_FUNCTION = Pattern.compile("DROP\\s+FUNCTION\\s+(?:IF\\s+EXISTS\\s+)?nexus\\.(\\w+)\\(([^)]*)\\)\\s+RESTRICT", Pattern.CASE_INSENSITIVE);

    /** The overloads the DROP FUNCTION statements of the changeset file name, as (name, types), the types whitespace-normalised. */
    static List<Overload> dropsOf(String changelogText) {
        List<Overload> out = new ArrayList<>();
        Matcher m = DROP_FUNCTION.matcher(changelogText);
        while (m.find()) {
            out.add(new Overload(m.group(1), m.group(2).trim().replaceAll("\\s+", " "), "changeset"));
        }
        return out;
    }

    /** The identity argument types of a signature that carries parameter names ({@code p_query nexus.vector, p_n integer}): the names removed. */
    static String typesOnly(String identityArguments) {
        List<String> parts = new ArrayList<>();
        int depth = 0;
        StringBuilder cur = new StringBuilder();
        for (char c : identityArguments.toCharArray()) {
            if (c == '(' || c == '[') depth++;
            if (c == ')' || c == ']') depth--;
            if (c == ',' && depth == 0) {
                parts.add(cur.toString().trim());
                cur.setLength(0);
            } else {
                cur.append(c);
            }
        }
        if (!cur.toString().isBlank()) parts.add(cur.toString().trim());
        Map<Integer, String> types = new LinkedHashMap<>();
        int i = 0;
        for (String p : parts) {
            types.put(i++, p.replaceFirst("^p_[a-z0-9_]+\\s+", ""));
        }
        return String.join(", ", types.values());
    }
}
