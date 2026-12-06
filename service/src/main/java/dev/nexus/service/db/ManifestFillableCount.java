// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.jooq.nexus.tables.CatalogDocumentChunks;
import dev.nexus.service.jooq.nexus.tables.CatalogDocuments;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record3;
import org.jooq.Select;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

/**
 * nexus-f3yqd: the strict, bounded count behind {@code GET /v1/catalog/manifest/fillable?kind=labels|spans&limit=N}:
 * how many manifest rows the two upgrade rungs (manifest section labels, manifest spans) would fill, in one tenant-scoped
 * read-only statement in place of each rung's client-side walk and by-id chunk reads (T2
 * {@code nexus/rung-detect-route-spec-2026-11-10}, sections 2 to 4, route R1).
 *
 * <p>A row counts when it passes the guards both rungs share ({@link ManifestFillablePredicates}: a live, non-alias,
 * non-orphan-minted document; the one live holder of the chash with no tombstoned holder; a chunk row at the manifest
 * row's own collection and embedding model; the chunk's {@code indexed_at} READ and within five minutes of the
 * document's; the chunk's title names the document) AND the guard of its kind:
 * <ul>
 *   <li>{@link Kind#LABELS}: {@code labels_written} is false, the chunk carries a label key, and every label value it
 *       carries is one the client sends as a plain string or integer (see {@link #labelValuesAreScalar});</li>
 *   <li>{@link Kind#SPANS}: the chunk RECORDS a value (the Python {@code manifest_span} rule, by value) for at least
 *       one span column the manifest row holds NULL, and contradicts none of the columns the row holds
 *       (see {@link #spansFillable}).</li>
 * </ul>
 *
 * <p>BEHAVIOUR POINT, against {@link CatalogRepository#manifestSectionLabelFillable}: this count is STRICT about the
 * chunk stamp. The older count counts a stamp it cannot read, which is right for a count that only decides whether to
 * run a scan; a count that must equal what a fill writes must not count a row the fill would refuse. The rows where
 * the two differ are stamps Python's {@code fromisoformat} reads and the engine's patterns do not (the date-only and
 * basic formats, an hour-only stamp); producers write {@code isoformat()}, so the expected number of them is about zero.
 *
 * <p>Where SQL cannot say what Python says, the row is left out of {@code fillable} and not guessed at (the spec's
 * section 6): a label value that is not a string, null or integer (the client sends it as found and the engine coerces
 * it; a falsy non-string it turns into the empty label), and a span or page value outside the INTEGER range of the
 * columns (the client would send it and the write would fail). Every such row errs toward a FALSE CONVERGED, so the
 * route also counts them: {@code edge} is the number of rows that pass every guard of {@code fillable} EXCEPT those
 * two edges (a chunk stamp the strict form rejects; a label or page value the SQL form cannot decide), so a client can
 * read {@code fillable == 0 && edge > 0} as "scan once to see" and {@code fillable == 0 && edge == 0} as converged. A
 * stamp that is readable and outside the skew, and a stamp that is absent, are NOT edge rows: both rungs refuse them.
 * Not covered: a Windows client's {@code os.path.basename} also splits on a backslash, which the title guard does not;
 * the engine cannot see which client wrote the title.
 *
 * <p>The values a span or page is recorded as are bounded to the INTEGER range of the manifest columns: up to ten digits
 * and no more than 2147483647 (2147483648 below zero). The bound is applied through a CASE after the shape check, never
 * as a conjunct beside it: PostgreSQL may evaluate the operands of an AND in any order, and the cast is safe only for a
 * string already known to be an integer of at most ten digits (a {@code bigint}).
 *
 * <p>BOUNDS: as {@link CatalogSensitiveReads}, the same {@code statement_timeout} and the same test hook; a count that
 * outlasts it is SQLSTATE {@link CatalogRepository#QUERY_CANCELED} and the route answers 503. ONE statement counts both
 * {@code fillable} and {@code edge}: the LIMIT applies to the RELAXED candidate rows (every guard, the lenient stamp, no
 * value check), and {@code count(*) FILTER (WHERE strict)} and {@code FILTER (WHERE NOT strict)} count over at most
 * {@code limit} of them. A pending backlog (the upgrade case this route exists for) therefore stops at {@code limit}
 * rows, and the converged case, which cannot stop early, is one full pass. {@code capped} is true when the relaxed rows
 * returned equal {@code limit}: then BOTH counts are lower bounds ("at least these"), and a client must read capped as
 * pending whatever the numbers say (capped with {@code fillable} 0 and {@code edge} equal to {@code limit} is the case:
 * the sample was all edge rows, and strict rows may lie beyond it). Only a result that is not capped is exact, and only
 * an uncapped {@code fillable == 0 && edge == 0} is converged.
 *
 * <p>The manifest-only prefilter ({@code labels_written = false}; a NULL span column) is a top-level conjunct on the
 * manifest row alone, so the planner applies it at the manifest scan, before any join to chunks.
 */
public final class ManifestFillableCount {

    /** The most rows one call counts; the route answers 400 above it. Same bound as the section-label count. */
    public static final int MAX_LIMIT = CatalogRepository.FILLABLE_COUNT_MAX_LIMIT;

    /** The limit a call without one uses. */
    public static final int DEFAULT_LIMIT = 1_000;

    /** The title rule the count applies ({@code _title_names_document}, nexus-l8o33), echoed so a client can tell it from an older rule. */
    public static final String RULE = "title rule 2";

    /** The chunk-stamp form the count applies: unreadable is not counted. */
    public static final String STAMP = "strict";

    /** Which rung's rows are counted. */
    public enum Kind {
        LABELS("labels"), SPANS("spans");

        private final String wire;

        Kind(String wire) {
            this.wire = wire;
        }

        public String wire() {
            return wire;
        }

        /** The kind named on the wire (exact, lower case), or null. */
        public static Kind parse(String wire) {
            for (Kind k : values()) if (k.wire.equals(wire)) return k;
            return null;
        }
    }

    /**
     * The answer: {@code capped} means the scan stopped at {@code limit} candidate rows, so {@code fillable} and
     * {@code edge} are BOTH lower bounds and a client must read capped as pending; {@code edge} is the count of rows
     * that pass every guard but an edge the SQL form cannot decide, see the class comment.
     */
    public record Result(Kind kind, int fillable, int limit, boolean capped, int edge) {}

    private final CatalogRepository repo;

    public ManifestFillableCount(CatalogRepository repo) {
        this.repo = repo;
    }

    // ── the predicates of one kind ──────────────────────────────────────────

    static Field<String> metaText(String key) {
        return DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, key);
    }

    static Field<String> metaType(String key) {
        return DSL.function("jsonb_typeof", SQLDataType.VARCHAR, DSL.jsonbGetAttribute(CHUNKS.METADATA, key));
    }

    private static final long INT4_MAX = Integer.MAX_VALUE;
    private static final long INT4_MIN = Integer.MIN_VALUE;

    /**
     * The key holds a JSON integer of the given shape (a number written without fraction or exponent; not a string, bool
     * or null) that fits INTEGER. TOTAL: false, never NULL, for an absent key or any other value. The range test is a CASE
     * arm after the shape test (see the class comment), so the bigint cast never meets a string that is not an integer of
     * at most ten digits.
     */
    private static Condition intIn(String key, String shapeRegex, long lo, long hi) {
        Condition shape = metaType(key).eq("number").and(metaText(key).likeRegex(shapeRegex));
        Field<Boolean> inRange = DSL.field(DSL.cast(metaText(key), SQLDataType.BIGINT).between(lo).and(hi));
        return DSL.condition(DSL.when(shape, inRange).otherwise(DSL.inline(false)));
    }

    /** A JSON integer from one to 2147483647 ({@code manifest_span} records it): it fits INTEGER. */
    static Condition positiveInt(String key) {
        return intIn(key, "^[1-9][0-9]{0,9}$", 1, INT4_MAX);
    }

    /** A JSON integer of either sign that fits INTEGER. */
    static Condition anyInt(String key) {
        return intIn(key, "^-?[0-9]{1,10}$", INT4_MIN, INT4_MAX);
    }

    static Field<Integer> asInt(String key) {
        return DSL.cast(metaText(key), SQLDataType.INTEGER);
    }

    /**
     * Labels: the value of each label key the chunk carries is one the client sends as a plain scalar. A string or a JSON
     * null is a title or type (null is the empty label); an absent key is the empty label; {@code page_number} is a
     * JSON integer, a JSON null (no page) or absent. Anything else (a number or object where a title goes, a string or
     * fraction where a page goes) is left alone: the client sends it as found and the engine coerces it, which SQL does
     * not guess at (bucket {@code label_value_not_scalar}).
     */
    static Condition labelValuesAreScalar() {
        Condition title = metaType("section_title").isNull().or(metaType("section_title").in("string", "null"));
        Condition type = metaType("section_type").isNull().or(metaType("section_type").in("string", "null"));
        Condition page = metaType("page_number").isNull().or(metaType("page_number").eq("null"))
            .or(anyInt("page_number"));
        return title.and(type).and(page);
    }

    /** The labels rung's guard on the row and the chunk, WITHOUT the value-form check: written is false and a label key is present. */
    private static Condition labelsPending() {
        return ManifestFillablePredicates.hasLabelKey();
    }

    /**
     * Spans: the value the chunk RECORDS for each span column ({@code manifest_span}'s rule, by value: a line is recorded
     * when it is a positive integer, the char end likewise, and the char start when it is a positive integer or an
     * integer beside a recorded end; 0 is "not recorded" otherwise). The row is fillable when it holds NULL in at
     * least one column the chunk records, and no column holds a value the chunk contradicts (a chunk row that
     * describes another position is not trusted for any column).
     */
    private static Condition spansFillable(CatalogDocumentChunks row) {
        return spansFillable(row, recordedLineStart(), recordedLineEnd(), recordedCharStart(), recordedCharEnd());
    }

    /**
     * {@link #spansFillable(CatalogDocumentChunks)} over the four recorded values given: the chunk's own
     * ({@link #recordedLineStart} and the rest), or the values the fill job's batch subquery already read from it, so
     * the job's recheck of a target row (nexus-f3yqd, R2) is this predicate and not a second copy of it.
     */
    static Condition spansFillable(CatalogDocumentChunks row, Field<Integer> recLineStart, Field<Integer> recLineEnd,
                                   Field<Integer> recCharStart, Field<Integer> recCharEnd) {
        Condition fills = row.LINE_START.isNull().and(recLineStart.isNotNull())
            .or(row.LINE_END.isNull().and(recLineEnd.isNotNull()))
            .or(row.CHAR_START.isNull().and(recCharStart.isNotNull()))
            .or(row.CHAR_END.isNull().and(recCharEnd.isNotNull()));
        // Each term is a conjunction with both sides NOT NULL, so it is TRUE or FALSE, never NULL, and the NOT is safe.
        Condition disagrees = row.LINE_START.isNotNull().and(recLineStart.isNotNull()).and(row.LINE_START.ne(recLineStart))
            .or(row.LINE_END.isNotNull().and(recLineEnd.isNotNull()).and(row.LINE_END.ne(recLineEnd)))
            .or(row.CHAR_START.isNotNull().and(recCharStart.isNotNull()).and(row.CHAR_START.ne(recCharStart)))
            .or(row.CHAR_END.isNotNull().and(recCharEnd.isNotNull()).and(row.CHAR_END.ne(recCharEnd)));
        return fills.and(DSL.not(disagrees));
    }

    /** The line start the chunk records ({@code manifest_span}: a positive integer), or NULL. */
    static Field<Integer> recordedLineStart() {
        return DSL.when(positiveInt("line_start"), asInt("line_start"));
    }

    /** The line end the chunk records (a positive integer), or NULL. */
    static Field<Integer> recordedLineEnd() {
        return DSL.when(positiveInt("line_end"), asInt("line_end"));
    }

    /** The char end the chunk records (a positive integer), or NULL. */
    static Field<Integer> recordedCharEnd() {
        return DSL.when(positiveInt("chunk_end_char"), asInt("chunk_end_char"));
    }

    /** The char start the chunk records (a positive integer, or an integer beside a recorded end), or NULL. */
    static Field<Integer> recordedCharStart() {
        return DSL.when(
            positiveInt("chunk_start_char").or(anyInt("chunk_start_char").and(positiveInt("chunk_end_char"))),
            asInt("chunk_start_char"));
    }

    /** The manifest-only prefilter of a kind: redundant with the guards below, but a conjunct on the manifest row alone, so the planner can apply it at the manifest scan. */
    static Condition manifestPrefilter(CatalogDocumentChunks row, Kind kind) {
        return kind == Kind.LABELS
            ? row.LABELS_WRITTEN.isFalse()
            : row.LINE_START.isNull().or(row.LINE_END.isNull()).or(row.CHAR_START.isNull()).or(row.CHAR_END.isNull());
    }

    /**
     * The manifest row, its document and its chunk row, joined as the count and the fill job both read them: the
     * document by tumbler, the chunk row at the manifest row's own collection and embedding model and chash. The collection is matched
     * by the collection id (RDR-229 P3.5c, linda; P4.0 stage B: only by id, the name columns are P4.1's to drop): after a one-row rename
     * the chunk's stored name is stale, and a name join would pair no chunk with its manifest row. A NULL id matches nothing. {@code gate3}
     * is read by no one here and stays for the callers' signatures.
     */
    static Table<?> joined(CatalogDocumentChunks row, CatalogDocuments doc, dev.nexus.service.datamove.Gate3 gate3) {
        java.util.Objects.requireNonNull(gate3, "gate3");
        Condition sameCollection = CHUNKS.COLLECTION_ID.eq(row.COLLECTION_ID);
        return row.join(doc).on(doc.TENANT_ID.eq(row.TENANT_ID).and(doc.TUMBLER.eq(row.DOC_ID)))
            .join(CHUNKS).on(CHUNKS.TENANT_ID.eq(row.TENANT_ID)
                .and(CHUNKS.EMBEDDING_MODEL.eq(row.EMBEDDING_MODEL))
                .and(sameCollection).and(CHUNKS.CHASH.eq(row.CHASH)));
    }

    /**
     * The RELAXED candidate rows of {@code kind} for {@code tenant} over {@link #joined}: every guard but the two edges
     * (the lenient stamp, no value-form check). The count and the fill job's pick both start here, and {@link #strict}
     * says which of these a fill writes.
     */
    static Condition candidates(DSLContext ctx, String tenant, Kind kind, CatalogDocumentChunks row,
                                CatalogDocuments doc) {
        return row.TENANT_ID.eq(tenant)
            .and(CHUNKS.TENANT_ID.eq(tenant))
            .and(manifestPrefilter(row, kind))
            .and(row.CHASH.isNotNull())
            .and(ManifestFillablePredicates.liveOwnDocument(doc))
            .and(ManifestFillablePredicates.attributableLenient(doc))
            .and(ManifestFillablePredicates.namesDocument(doc))
            .and(kind == Kind.LABELS ? labelsPending() : spansFillable(row))
            .and(ManifestFillablePredicates.soleLiveOwner(ctx, tenant, row));
    }

    /**
     * The strict form: the relaxed candidates that also pass the strict stamp and, for labels, the scalar value forms.
     * These are the rows {@code fillable} counts and the fill job writes. NULL-safe: a row whose strict form is NULL is
     * not strict, so it is an edge row and never in neither count.
     */
    static Condition strict(Kind kind, CatalogDocuments doc) {
        return DSL.condition(DSL.coalesce(DSL.field(
            ManifestFillablePredicates.attributableStrict(doc)
                .and(kind == Kind.LABELS ? labelValuesAreScalar() : DSL.trueCondition())), DSL.inline(false)));
    }

    /**
     * The statement: one row of three counts over at most {@code limit} manifest rows of {@code tenant} that pass every
     * guard but the two edges (the "relaxed" rows): {@code fillable}, those that also pass the strict forms,
     * {@code edge}, those that do not, and the number of relaxed rows seen (equal to {@code limit} means capped). Public
     * so a plan-shape test can explain the exact statement the route runs.
     */
    public static Select<Record3<Integer, Integer, Integer>> query(DSLContext ctx, String tenant, Kind kind, int limit, dev.nexus.service.datamove.Gate3 gate3) {
        var row = CATALOG_DOCUMENT_CHUNKS;
        var doc = CATALOG_DOCUMENTS;
        var candidates = ctx.select(DSL.field(strict(kind, doc)).as("strict_ok"))
            .from(joined(row, doc, gate3))
            .where(candidates(ctx, tenant, kind, row, doc))
            .limit(limit)
            .asTable("candidates");
        Condition ok = DSL.condition(candidates.field("strict_ok", Boolean.class));
        return ctx.select(DSL.count().filterWhere(ok), DSL.count().filterWhere(DSL.not(ok)), DSL.count())
            .from(candidates);
    }

    /**
     * @param limit stops the scan at this many relaxed candidate rows (1 to {@link #MAX_LIMIT}); when it is reached the
     *              result is capped and both counts are lower bounds
     * @throws IllegalArgumentException when {@code limit} is outside that range
     */
    public Result count(String tenant, Kind kind, int limit) {
        if (limit < 1 || limit > MAX_LIMIT) {
            throw new IllegalArgumentException("limit must be 1.." + MAX_LIMIT);
        }
        var counts = repo.tenantScope().withTenant(tenant, ctx -> {
            PgSession.setLocal(ctx, "statement_timeout", Integer.toString(Integer.getInteger(
                CatalogRepository.FILLABLE_COUNT_TIMEOUT_PROPERTY, CatalogRepository.FILLABLE_COUNT_TIMEOUT_MS)));
            return query(ctx, tenant, kind, limit, repo.gate3()).fetchOne();
        });
        return new Result(kind, counts.value1(), limit, counts.value3() >= limit, counts.value2());
    }
}
