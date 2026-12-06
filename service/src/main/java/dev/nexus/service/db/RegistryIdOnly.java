// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.CompletionCheck;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the one answer to "does the registry take its successor by {@code superseded_by_id} alone now?", the
 * switch of every writer of {@code catalog_collections.superseded_by} (and of the reads that drive those writes). While the column exists, a writer
 * sets the text and the id (the two-column reads still run); once it is gone, the id alone.
 *
 * <p><b>The rule</b>, read from the database: the {@code superseded_by} column is absent, and nothing else. The latch row and the registry CHECK
 * ({@value CompletionCheck#SUPERSEDED_BY_CHECK}) are not read: a hand downstep can leave the latch row there and the CHECK gone while the column
 * still stands, and writers that stopped writing the text then would make a new tombstone read as live to the readers that still read it. A
 * {@code true} is kept per database, because the column does not come back; a {@code false} is read again on every call.
 *
 * <p>Replace {@link #now} with a delegation to the merged signal; every site calls it and nothing else decides.
 */
public final class RegistryIdOnly {

    /** The registry table and column the answer is about. */
    private static final String TABLE = "catalog_collections";
    private static final String COLUMN = "superseded_by";

    /** The databases whose answer has been true, by JDBC URL. */
    private static final Map<String, Boolean> TRUE_BY_DATABASE = new ConcurrentHashMap<>();

    private RegistryIdOnly() { /* static */ }

    /** Whether the registry is written (and these writers' reads are made) by {@code superseded_by_id} alone, in {@code ctx}'s database. */
    public static boolean now(DSLContext ctx) {
        return read(ctx);   // the one line to replace with the merged signal
    }

    private static boolean read(DSLContext ctx) {
        String database = ctx.connectionResult(c -> c.getMetaData().getURL());
        if (database != null && TRUE_BY_DATABASE.containsKey(database)) {
            return true;
        }
        boolean idOnly = !columnExists(ctx);
        if (idOnly && database != null) {
            TRUE_BY_DATABASE.put(database, Boolean.TRUE);
        }
        return idOnly;
    }

    /** Test hook: a test container can reuse the port of one that is gone, so a test that makes the answer true forgets it first. */
    static void forgetForTests() {
        TRUE_BY_DATABASE.clear();
    }

    private static boolean columnExists(DSLContext ctx) {
        var a = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx.fetchExists(DSL.selectOne().from(a)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("a", "attrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq(TABLE))
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq(COLUMN))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
    }
}
