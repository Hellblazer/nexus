// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35; T2 nexus rdr229-p41-a1-twin-critique-2026-12-05, C1): the census of the plain (non-unique) indexes that
 * go with a dropped name column. A DROP COLUMN takes every index that names the column, in its key, its INCLUDE list or its predicate, and a reader
 * that used the index then reads the table. {@link Rdr229ArbiterTwinCensusIntegrationTest} covers the UNIQUE indexes (the upserts' arbiters) and
 * {@link IdKeyIndexCensus} the foreign keys' supporting indexes; this covers the rest.
 *
 * <p><b>The rule.</b> Every VALID non-unique index of schema {@code nexus}, on a top-level table (not a partition, so a chunk leaf's {@code pci_}
 * index is Phase B's own check) of the drop list, that names a drop-list column of its table in a key column, an INCLUDE column or its predicate,
 * has either an id twin or a reason in {@link #EXEMPT}. The twin is another VALID index of the same table with the same key, INCLUDE list, sort
 * options and predicate once each drop-list column is replaced by its id column ({@code <column>_id}): the name index
 * {@code (tenant_id, assigned_by, source_collection)} has the twin {@code (tenant_id, assigned_by, source_collection_id)}. The twin is read from
 * the live catalog, never from {@link IdUniqueIndexPass#SPECS}, so a spec that was never built, or was built and then went INVALID, is found.
 *
 * <p><b>The drop list is a parameter</b>: step 2 drops the four chunk-family columns, step 4 the eleven tables' others, step 5 the registry's
 * {@code superseded_by}. Phase B's drop registration (not yet written) passes the whole of {@link #P41_FULL}, so every step's twins are checked
 * before anything is dropped; a step-4 changeset's SQL precondition cannot call this check. An index on a table outside the list is not looked at. {@code empty} is the census passing; each {@link Finding} names an index and says which half
 * is missing.
 */
public final class NonUniqueTwinCensus {

    /** A drop-list column: the name column that goes, on its table. Its id counterpart is {@code <column>_id} (every pair in {@code p31-checks.tsv}). */
    public record DropColumn(String table, String column) {
        public DropColumn {
            Objects.requireNonNull(table, "table");
            Objects.requireNonNull(column, "column");
        }

        public String idColumn() {
            return column + "_id";
        }
    }

    /** An index the census found with neither a twin nor a reason. */
    public record Finding(String table, String index, String problem) { }

    /**
     * The whole of P4.1's drop list, read from {@code db/rdr229/p31-checks.tsv} (never typed here): the 17 NAME_ID name columns of 15 tables and the
     * registry's {@code superseded_by}.
     */
    public static final List<DropColumn> P41_FULL = P31Checks.load().stream()
        .filter(r -> r.kind().equals("NAME_ID") || r.kind().equals("SUPERSEDED"))
        .map(r -> new DropColumn(r.table(), r.nameColumn()))
        .toList();

    /**
     * Name-holding non-unique indexes that need no id twin, by index name, each with its reason. A name here that no longer names a drop-list column is
     * stale, and the census test says so.
     */
    public static final Map<String, String> EXEMPT = Map.of(
        "idx_doc_aspects_collection",
        "(tenant_id, collection) is served after the drop by the arbiter twin idx_doc_aspects_id_source_path_uq, UNIQUE on (tenant_id, collection_id, source_path) "
            + "(ArbiterTwins), whose leading columns are the id twin of this key: a read of one collection's aspects takes its prefix, the same range with one more "
            + "column in each entry. The census cannot see a prefix, so the reason is written here (RDR-229 P4.1 A1, critique C1(3), found by the census's first run)",
        "idx_topics_tenant_collection_count",
        "(tenant_id, collection, doc_count DESC) serves getAllTopics and getUnreviewedTopics, which read one collection's topics ordered by doc_count. A collection "
            + "holds few topics (each is a cluster of its documents, tens to low thousands), so with the index gone with the column, the id-keyed read takes the "
            + "tenant_id, collection_id prefix of idx_topics_tenant_collection_id and sorts those few rows. No id twin with doc_count is built (RDR-229 P4.1 A1, critique C1(2))");

    private static final Table<?> INDEX = DSL.table(DSL.name("pg_catalog", "pg_index"));
    private static final Table<?> CLASS = DSL.table(DSL.name("pg_catalog", "pg_class"));
    private static final Table<?> NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace"));

    private static final Field<Long> INDEXRELID = DSL.field(DSL.name("i", "indexrelid"), Long.class);
    private static final Field<String> TABLE = DSL.field(DSL.name("t", "relname"), String.class);
    private static final Field<String> INDEX_NAME = DSL.field(DSL.name("x", "relname"), String.class);
    private static final Field<Integer> NKEYATTS = DSL.field(DSL.name("i", "indnkeyatts"), Integer.class);
    private static final Field<Integer> NATTS = DSL.field(DSL.name("i", "indnatts"), Integer.class);
    private static final Field<Boolean> VALID = DSL.field(DSL.name("i", "indisvalid"), Boolean.class);
    private static final Field<Boolean> UNIQUE = DSL.field(DSL.name("i", "indisunique"), Boolean.class);
    private static final Field<String> OPTIONS = DSL.cast(DSL.field(DSL.name("i", "indoption")), SQLDataType.VARCHAR);
    private static final Field<String> PREDICATE = DSL.function(DSL.name("pg_catalog", "pg_get_expr"), String.class,
        DSL.field(DSL.name("i", "indpred")), DSL.field(DSL.name("i", "indrelid")));
    private static final Field<Integer> POSITION = DSL.field(DSL.name("g", "k"), Integer.class);
    private static final Field<String> COLUMN_DEF = DSL.function(DSL.name("pg_catalog", "pg_get_indexdef"), String.class,
        DSL.field(DSL.name("i", "indexrelid")), POSITION, DSL.inline(true));

    private NonUniqueTwinCensus() { /* static */ }

    /** One VALID index: its table, name, whether it is UNIQUE (a unique index is a twin too, never a name index of this census), key count, columns (key then INCLUDE, as {@code pg_get_indexdef} deparses each), sort options and predicate. */
    private record Plain(String table, String name, boolean unique, int keyColumns, List<String> columns, List<String> options, String predicate) { }

    /** As {@link #unsupported(DSLContext, List, Map)} with this class's {@link #EXEMPT}. */
    public static List<Finding> unsupported(DSLContext ctx, List<DropColumn> dropList) {
        return unsupported(ctx, dropList, EXEMPT);
    }

    /** As {@link #unsupported(DSLContext, List)}, on a connection. */
    public static List<Finding> unsupported(Connection conn, List<DropColumn> dropList) {
        return unsupported(DSL.using(conn, SQLDialect.POSTGRES), dropList, EXEMPT);
    }

    /**
     * The indexes of the tables of {@code dropList} that name one of its columns and have neither a VALID twin nor an entry of {@code exemptions} (a
     * test passes its own to show an entry is what holds a finding back), in table then index order. A list that names no table is empty.
     */
    public static List<Finding> unsupported(DSLContext ctx, List<DropColumn> dropList, Map<String, String> exemptions) {
        List<Finding> out = new ArrayList<>();
        for (Examined e : examine(ctx, dropList)) {
            if (!e.twinned() && !exemptions.containsKey(e.index().name())) {
                out.add(new Finding(e.index().table(), e.index().name(), "no VALID id twin of " + describe(e.wanted()) + " and no reason in the exemptions"));
            }
        }
        return out;
    }

    /**
     * The names of the indexes the census looks at for {@code dropList}: the VALID non-unique indexes that name a drop-list column. A caller asserts a
     * known index is among them, so an empty answer (a list that names no table, a schema with none) is not read as a pass.
     */
    public static List<String> nameHolding(DSLContext ctx, List<DropColumn> dropList) {
        return examine(ctx, dropList).stream().map(e -> e.index().name()).toList();
    }

    /** A name-holding index, the shape its twin must have, and whether one is there. */
    private record Examined(Plain index, Plain wanted, boolean twinned) { }

    private static List<Examined> examine(DSLContext ctx, List<DropColumn> dropList) {
        Map<String, Map<String, String>> idOf = new LinkedHashMap<>();   // table -> name column -> id column
        for (DropColumn d : dropList) {
            idOf.computeIfAbsent(d.table(), t -> new LinkedHashMap<>()).put(d.column(), d.idColumn());
        }
        List<Examined> out = new ArrayList<>();
        for (Map.Entry<String, Map<String, String>> table : new java.util.TreeMap<>(idOf).entrySet()) {
            List<Plain> indexes = plainIndexes(ctx, table.getKey());
            for (Plain index : indexes) {
                if (index.unique() || !namesAnyOf(index, table.getValue().keySet())) {
                    continue;
                }
                Plain wanted = replaced(index, table.getValue());
                out.add(new Examined(index, wanted, indexes.stream().anyMatch(other -> !other.name().equals(index.name()) && sameShape(other, wanted))));
            }
        }
        return out;
    }

    /** The VALID indexes of {@code nexus.<table>} (a top-level table), in name order. */
    private static List<Plain> plainIndexes(DSLContext ctx, String table) {
        var rows = ctx.select(INDEXRELID, INDEX_NAME, UNIQUE, NKEYATTS, NATTS, OPTIONS, PREDICATE, POSITION, COLUMN_DEF)
            .from(INDEX.as("i")
                    .join(CLASS.as("t")).on(DSL.field(DSL.name("t", "oid")).eq(DSL.field(DSL.name("i", "indrelid"))))
                    .join(CLASS.as("x")).on(DSL.field(DSL.name("x", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
                    .join(NAMESPACE.as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("t", "relnamespace")))),
                DSL.generateSeries(DSL.inline(1), NATTS).as("g", "k"))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(TABLE.eq(table))
            .and(VALID)
            .and(DSL.field(DSL.name("t", "relispartition"), Boolean.class).isFalse())
            .orderBy(INDEX_NAME, POSITION)
            .fetch();
        Map<Long, List<Record>> byIndex = new LinkedHashMap<>();
        rows.forEach(r -> byIndex.computeIfAbsent(r.get(INDEXRELID), k -> new ArrayList<>()).add(r));
        List<Plain> out = new ArrayList<>();
        for (List<Record> index : byIndex.values()) {
            Record first = index.get(0);
            String[] options = first.get(OPTIONS).trim().split("\\s+");   // int2vector as text: "0 3"
            List<String> columns = new ArrayList<>();
            for (Record r : index) {
                columns.add(r.get(COLUMN_DEF));
            }
            out.add(new Plain(table, first.get(INDEX_NAME), first.get(UNIQUE), first.get(NKEYATTS), List.copyOf(columns),
                List.of(options).subList(0, Math.min(options.length, first.get(NKEYATTS))), first.get(PREDICATE)));
        }
        return out;
    }

    private static boolean namesAnyOf(Plain index, Set<String> nameColumns) {
        for (String text : texts(index)) {
            for (String column : nameColumns) {
                if (word(column).matcher(text).find()) {
                    return true;
                }
            }
        }
        return false;
    }

    private static List<String> texts(Plain index) {
        List<String> all = new ArrayList<>(index.columns());
        if (index.predicate() != null) {
            all.add(index.predicate());
        }
        return all;
    }

    /** {@code column} as a whole identifier: {@code collection} is not {@code source_collection} or {@code collection_id} (an underscore is a word character). */
    private static Pattern word(String column) {
        return Pattern.compile("\\b" + Pattern.quote(column) + "\\b");
    }

    /** The shape the twin of {@code index} has: each name column of the drop list replaced by its id column, in the columns and the predicate. */
    private static Plain replaced(Plain index, Map<String, String> idOf) {
        List<String> columns = new ArrayList<>();
        for (String c : index.columns()) {
            columns.add(replace(c, idOf));
        }
        return new Plain(index.table(), index.name(), index.unique(), index.keyColumns(), columns, index.options(),
            index.predicate() == null ? null : replace(index.predicate(), idOf));
    }

    private static String replace(String text, Map<String, String> idOf) {
        String out = text;
        for (Map.Entry<String, String> e : idOf.entrySet()) {
            out = word(e.getKey()).matcher(out).replaceAll(Matcher.quoteReplacement(e.getValue()));
        }
        return out;
    }

    private static boolean sameShape(Plain a, Plain b) {
        return a.keyColumns() == b.keyColumns() && a.columns().equals(b.columns()) && a.options().equals(b.options())
            && Objects.equals(a.predicate(), b.predicate());
    }

    private static String describe(Plain p) {
        return "(" + String.join(", ", p.columns()) + ")" + (p.predicate() == null ? "" : " WHERE " + p.predicate());
    }
}
