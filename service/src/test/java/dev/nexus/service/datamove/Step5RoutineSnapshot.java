// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.Table;
import org.jooq.impl.DSL;

import java.util.Arrays;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): the functions of one schema as the catalog holds them, key {@code name(identity arguments)}, with every attribute a
 * {@code CREATE OR REPLACE FUNCTION} could change besides the body. The name-lookup tests take one before and one after a boot and compare them: a rewrite must change the body of the
 * 21 and nothing else of any function.
 */
final class Step5RoutineSnapshot {

    /** One function. {@link #attributes} is everything but the body; {@link #src} is {@code prosrc}. */
    record Routine(String identity, String attributes, String src) { }

    private Step5RoutineSnapshot() { }

    private static Table<?> procs() {
        return DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p")
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_language")).as("l")).on(DSL.field(DSL.name("l", "oid")).eq(DSL.field(DSL.name("p", "prolang"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_roles")).as("r")).on(DSL.field(DSL.name("r", "oid")).eq(DSL.field(DSL.name("p", "proowner"))));
    }

    /** Every function of {@code schema}, by identity. */
    static Map<String, Routine> of(DSLContext ctx, String schema) {
        Field<String> name = DSL.field(DSL.name("p", "proname"), String.class);
        Field<String> args = DSL.function("pg_get_function_identity_arguments", String.class, DSL.field(DSL.name("p", "oid")));
        Field<String> result = DSL.function("pg_get_function_result", String.class, DSL.field(DSL.name("p", "oid")));
        Field<String> src = DSL.field(DSL.name("p", "prosrc"), String.class);
        Field<String> lang = DSL.field(DSL.name("l", "lanname"), String.class);
        Field<String> owner = DSL.field(DSL.name("r", "rolname"), String.class);
        Field<Boolean> secdef = DSL.field(DSL.name("p", "prosecdef"), Boolean.class);
        Field<Boolean> strict = DSL.field(DSL.name("p", "proisstrict"), Boolean.class);
        Field<Boolean> retset = DSL.field(DSL.name("p", "proretset"), Boolean.class);
        Field<Boolean> leakproof = DSL.field(DSL.name("p", "proleakproof"), Boolean.class);
        Field<String> volatility = DSL.field(DSL.name("p", "provolatile")).cast(String.class);
        Field<String> parallel = DSL.field(DSL.name("p", "proparallel")).cast(String.class);
        Field<String> kind = DSL.field(DSL.name("p", "prokind")).cast(String.class);
        Field<Float> cost = DSL.field(DSL.name("p", "procost"), Float.class);
        Field<Float> rows = DSL.field(DSL.name("p", "prorows"), Float.class);
        Field<String[]> config = DSL.field(DSL.name("p", "proconfig"), String[].class);
        Field<String> acl = DSL.field(DSL.name("p", "proacl")).cast(String.class);
        Map<String, Routine> out = new TreeMap<>();
        for (Record r : ctx.select(name, args, result, src, lang, owner, secdef, strict, retset, leakproof, volatility, parallel, kind, cost, rows, config, acl)
                .from(procs()).where(DSL.field(DSL.name("n", "nspname"), String.class).eq(schema)).fetch()) {
            String identity = r.get(name) + "(" + r.get(args) + ")";
            String attributes = String.join(" | ", "returns " + r.get(result), "language " + r.get(lang), "owner " + r.get(owner), "secdef " + r.get(secdef),
                "strict " + r.get(strict), "retset " + r.get(retset), "leakproof " + r.get(leakproof), "volatility " + r.get(volatility),
                "parallel " + r.get(parallel), "kind " + r.get(kind), "cost " + r.get(cost), "rows " + r.get(rows),
                "config " + (r.get(config) == null ? "[]" : Arrays.toString(r.get(config))), "acl " + r.get(acl));
            out.put(identity, new Routine(identity, attributes, r.get(src)));
        }
        return out;
    }

    /** The views of {@code schema} whose definition mentions {@code text}, by name. */
    static Map<String, String> viewsNaming(DSLContext ctx, String schema, String text) {
        Map<String, String> out = new TreeMap<>();
        var views = DSL.table(DSL.name("pg_catalog", "pg_views"));
        Field<String> def = DSL.field(DSL.name("definition"), String.class);
        Field<String> view = DSL.field(DSL.name("viewname"), String.class);
        for (Record r : ctx.select(view, def).from(views).where(DSL.field(DSL.name("schemaname"), String.class).eq(schema)).fetch()) {
            if (r.get(def).contains(text)) {
                out.put(r.get(view), r.get(def));
            }
        }
        return out;
    }
}
