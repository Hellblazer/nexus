// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.DriverManager;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;

/**
 * RDR-229 P4.1 step 0, A1 fix round (nexus-p2m1x.35): the boot-time signal for the id NOT NULL CHECKs of vectors-088
 * ({@code db/rdr229/p41-idnn-checks.tsv}, ten rows). One WARN, once per boot, lists each of them that is still NOT VALID, read
 * from {@code pg_constraint.convalidated}: a catalog read, no table scan.
 *
 * <p><b>Why.</b> A row with an empty name and no id satisfies the P3.1 NAME_ID CHECK and violates this one. A NOT VALID CHECK still
 * applies to every new version of a row, so such a row can no longer be updated, and its table's CHECK never validates: the
 * registered moves complete without validating it and the CONTINUE validators (vectors-088-13 to -20) skip it at every boot, each with
 * a named cause in the migration log and nothing at runtime. P4.1's drop gate reads these CHECKs' validity, so this is where an
 * operator sees the table before the gate refuses.
 *
 * <p><b>Why not the completion check.</b> {@link CompletionCheck} is the P3.1 gate reader, polled, and the completion of its labels
 * must not come to depend on these CHECKs ({@code p41-idnn-checks.tsv} header); a not-yet-validated CHECK is also the normal state
 * for a few boots while the stamp moves finish, so the signal says what is open and does not fail anything. A pure read; never
 * throws.
 */
public final class IdNotNullSignal {

    private static final Logger log = LoggerFactory.getLogger(IdNotNullSignal.class);

    /** The classpath location of the list. */
    static final String RESOURCE = "db/rdr229/p41-idnn-checks.tsv";

    private static final int CONNECT_SECONDS = 15;
    private static final int SOCKET_SECONDS = 60;

    private IdNotNullSignal() { /* static */ }

    /** One CHECK of the list. */
    public record Check(String table, String constraint) {
        /** {@code table.constraint}, the form the WARN lists. */
        public String label() {
            return table + "." + constraint;
        }
    }

    /** The ten CHECKs, in file order. */
    public static List<Check> checks() {
        List<Check> rows = new ArrayList<>();
        try (InputStream in = IdNotNullSignal.class.getClassLoader().getResourceAsStream(RESOURCE)) {
            if (in == null) {
                throw new IllegalStateException(RESOURCE + " is not on the classpath");
            }
            BufferedReader reader = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
            for (String line = reader.readLine(); line != null; line = reader.readLine()) {
                if (line.isBlank() || line.startsWith("#") || line.startsWith("table\t")) {
                    continue;
                }
                String[] f = line.split("\t", -1);
                if (f.length != 5) {
                    throw new IllegalStateException(RESOURCE + ": a row has " + f.length + " columns, not five: " + line);
                }
                rows.add(new Check(f[0], f[3]));
            }
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        if (rows.isEmpty()) {
            throw new IllegalStateException(RESOURCE + " lists no row");
        }
        return List.copyOf(rows);
    }

    /**
     * The CHECKs of the list that exist on their own table and are NOT VALID, in file order. A CHECK whose table or constraint is
     * absent (the retired queue on an install without it, a boot before vectors-088 ran) is not listed: nothing is open there.
     */
    public static List<Check> notValid(DSLContext ctx) {
        var con = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("con");
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("cls");
        var ns = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("ns");
        Field<String> conname = DSL.field(DSL.name("con", "conname"), String.class);
        Field<String> relname = DSL.field(DSL.name("cls", "relname"), String.class);
        Field<Boolean> validated = DSL.field(DSL.name("con", "convalidated"), Boolean.class);
        List<Check> all = checks();
        var open = new java.util.HashSet<String>();
        for (var r : ctx.select(conname, relname).from(con)
                .join(cls).on(DSL.field(DSL.name("cls", "oid")).eq(DSL.field(DSL.name("con", "conrelid"))))
                .join(ns).on(DSL.field(DSL.name("ns", "oid")).eq(DSL.field(DSL.name("cls", "relnamespace"))))
                .where(DSL.field(DSL.name("ns", "nspname"), String.class).eq("nexus"))
                .and(validated.isFalse())
                .and(conname.in(all.stream().map(Check::constraint).toList())).fetch()) {
            open.add(r.value2() + "." + r.value1());
        }
        return all.stream().filter(c -> open.contains(c.label())).toList();
    }

    /** The WARN's text for {@code open}; package-private for the test. */
    static String warnLine(List<Check> open, int listed) {
        return "event=rdr229_id_not_null_check_not_valid count=" + open.size() + " of=" + listed + " checks="
            + String.join(",", open.stream().map(Check::label).toList())
            + " detail=\"each CHECK (<id> IS NOT NULL) is NOT VALID until its stamp move has filled every id and its validation has run; "
            + "a row with an empty name and no id (allowed by the P3.1 NAME_ID CHECK, refused by this one) keeps it NOT VALID and cannot be updated; "
            + "P4.1's drop gate needs every one validated\"";
    }

    /**
     * Logs the one WARN of this boot, or nothing when every CHECK that exists is validated. Reads on a short-lived admin connection;
     * a failure is logged once at WARN and swallowed. Returns the CHECKs it listed, for the test.
     */
    public static List<Check> warnAtBoot(AdminConnection admin) {
        Properties props = new Properties();
        props.setProperty("user", admin.user());
        props.setProperty("password", admin.password());
        props.setProperty("ApplicationName", "nexus-rdr229-id-not-null-signal");
        props.setProperty("connectTimeout", Integer.toString(CONNECT_SECONDS));
        props.setProperty("loginTimeout", Integer.toString(CONNECT_SECONDS));
        props.setProperty("socketTimeout", Integer.toString(SOCKET_SECONDS));
        try (Connection conn = DriverManager.getConnection(admin.url(), props)) {
            return warnAtBoot(DSL.using(conn, SQLDialect.POSTGRES));
        } catch (Exception e) {
            log.warn("event=rdr229_id_not_null_signal_failed cause=\"{}\"", String.valueOf(e.getMessage()).replace('\n', ' '));
            return List.of();
        }
    }

    /** {@link #warnAtBoot(AdminConnection)} on a caller's context. */
    public static List<Check> warnAtBoot(DSLContext ctx) {
        List<Check> open = notValid(ctx);
        if (!open.isEmpty()) {
            log.warn(warnLine(open, checks().size()));
        }
        return open;
    }
}
