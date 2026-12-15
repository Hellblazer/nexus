// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.db.CatalogRows.*;
import dev.nexus.service.datamove.Gate3;
import static dev.nexus.service.db.CatalogOptFields.*;

import static dev.nexus.service.jooq.nexus.Tables.CANARY_QUERY_RING;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_LINKS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_META;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_OWNERS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_RECONCILE_ROWS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_RECONCILE_RUNS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_SENSITIVITY_CHANGES;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_STATS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_CONFORMANCE_REPORT;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.COLLECTION_DOC_COUNTS;
import static dev.nexus.service.jooq.nexus.Tables.COLLECTION_HEALTH_META;
import static dev.nexus.service.jooq.nexus.Tables.COLLECTION_VECTOR_STATS;
import static dev.nexus.service.jooq.nexus.Tables.COVERAGE_BY_CONTENT_TYPE;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_MODELS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_PROFILE;
import static dev.nexus.service.jooq.nexus.Tables.GC_AUDIT;
import static dev.nexus.service.jooq.nexus.Tables.HOOK_FAILURES;
import static dev.nexus.service.jooq.nexus.Tables.LINKS_BY_TYPE_COUNTS;
import static dev.nexus.service.jooq.nexus.Tables.MANIFEST_VERIFY;
import static dev.nexus.service.jooq.nexus.Tables.RELEVANCE_LOG;
import static dev.nexus.service.jooq.nexus.Tables.SEARCH_TELEMETRY;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.jooq.binding.Vector;
import dev.nexus.service.vectors.ChunkSensitivity;
import dev.nexus.service.vectors.DimTables;
import dev.nexus.service.vectors.RacedEmbedActivity;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.DeleteConditionStep;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.Query;
import org.jooq.Record;
import org.jooq.Record3;
import org.jooq.ResultQuery;
import org.jooq.SelectField;
import org.jooq.Table;
import org.jooq.TableField;
import org.jooq.UpdateSetMoreStep;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Function;

/**
 * RDR-152 bead nexus-gmiaf.18 — Catalog store repository.
 *
 * <p>Mirrors CatalogStore (SQLite) for the Postgres service tier.
 * Tables: catalog_owners, catalog_documents, catalog_links,
 * catalog_document_chunks, catalog_collections, catalog_meta.
 *
 * <p>FTS: catalog_documents.fts_vector is a GENERATED ALWAYS STORED tsvector:
 * title=english (stemmed) || author/corpus/file_path=simple (exact).
 * Search uses OR'd tsquery: plainto_tsquery('english',q) OR plainto_tsquery('simple',q)
 * so PG >= FTS5 (superset per the OPTION B intentional-upgrade decision).
 *
 * <p>All methods route through TenantScope.withTenant for RLS.
 */
public final class CatalogRepository {

    private static final Logger log = LoggerFactory.getLogger(CatalogRepository.class);

    /**
     * RDR-159 P-1a: the fixed set of schema-qualified relations the migration
     * count-verification may count. A relation not in this set is never
     * counted (whitelist guard against arbitrary relation names).
     *
     * <p>The javadoc previously claimed this mirrors {@code
     * nexus.migration.orchestrator._VERIFY_TABLES} on the Python side; that
     * module (and the whole SQLite-era migration orchestrator it lived in)
     * was deleted as part of the RDR-158 P4 SQLite retirement, so the symbol
     * no longer exists to mirror. There is currently no {@code src/nexus/}
     * caller of {@link dev.nexus.service.http.CatalogHandler}'s {@code
     * /verify/relation-counts} route at all (the Python
     * {@code relation_counts()} client method is presently callerless) — this
     * set is retained for whichever migration-verify caller replaces the
     * retired orchestrator.
     *
     * <p><b>nexus-20agh:</b> deliberately does NOT include {@code
     * nexus.chash_index} — dropped by the {@code rdr187-001-drop-chash-index}
     * changeset (RDR-187). Unlike {@link
     * SchemaMigrator#CHASH_LEN_CONSTRAINTS}'s {@code chash_index} entry (which
     * is a PRE-migration preflight that genuinely runs, on an aged box, in the
     * window before that same changeset applies), this whitelist backs an
     * HTTP-served verification route, and {@code Main} runs {@link
     * SchemaMigrator#migrate} to completion — including the drop — BEFORE the
     * HTTP server ever binds. So no caller, aged box or otherwise, can ever
     * reach this route while {@code chash_index} still exists: there is no
     * mid-migration window here to protect, only a table that is unqualified
     * gone by the time anything could ask about it. Whitelisting it anyway
     * would guarantee an unhandled "relation does not exist" SQL error the
     * one time a stale caller's relation list still names it, instead of the
     * intended silent-omit/INDETERMINATE contract below.
     */
    private static final Set<String> VERIFY_RELATIONS = Set.of(
        "nexus.memory",
        "nexus.plans",
        "nexus.topics",
        "nexus.topic_assignments",
        "nexus.topic_links",
        "nexus.hook_failures",
        "nexus.nx_answer_runs",
        "nexus.catalog_owners",
        "nexus.catalog_documents",
        "nexus.catalog_collections",
        "nexus.catalog_document_chunks",
        "nexus.catalog_links"
    );

    /**
     * nexus-te885.10 + critique (soundness classes): relations whose counts are
     * served for OBSERVABILITY and the verify-fill watermark's target-shrank
     * invalidation guard ONLY — a count match here is NOT a parity signal
     * (DO-NOTHING dedup collapse + live target-side writes make count equality
     * ambiguous; relevance_log additionally has a rolling TTL sweep). Callers
     * treating "count returned" as "safe for parity" for these relations are
     * WRONG by contract, not just by convention.
     */
    private static final Set<String> COUNT_ONLY_RELATIONS = Set.of(
        "nexus.relevance_log",
        "nexus.search_telemetry",
        "nexus.tier_writes"
    );

    static final ObjectMapper MAPPER = new ObjectMapper()
        .configure(com.fasterxml.jackson.databind.DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false);
    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {};

    // ── Retained hand-built fields (type-skew vs generated jOOQ Tables) ────────
    // nexus-xtmtf: every OTHER plain table/column reference in this class was
    // deduped onto dev.nexus.service.jooq.nexus.Tables.* (CATALOG_OWNERS,
    // CATALOG_DOCUMENTS, CATALOG_LINKS, CATALOG_DOCUMENT_CHUNKS,
    // CATALOG_COLLECTIONS, CATALOG_META — see the static imports above). These
    // four remain hand-built because the generated column type differs from
    // the wire-response value type this class already returns, and switching
    // would either change the JSON shape callers see or force a matching
    // change to the paired EXCLUDED.* fragment (out of scope: EXCLUDED
    // fragments are not plain column references). Wire shapes must not change
    // in this commit — see nexus-xtmtf dedup report.

    // type-skew vs generated (String vs JSONB) — wire shape pinned, see nexus-xtmtf report
    static final Field<String>  F_DOC_META    = DSL.field(DSL.name("catalog_documents","metadata"), String.class);
    // type-skew vs generated (String vs JSONB) — wire shape pinned, see nexus-xtmtf report
    static final Field<String> F_LNK_META   = DSL.field(DSL.name("catalog_links","metadata"), String.class);
    // type-skew vs generated (String vs OffsetDateTime) — wire shape pinned, see nexus-xtmtf report
    static final Field<String>  F_COL_SUPAT  = DSL.field(DSL.name("catalog_collections","superseded_at"), String.class);
    // type-skew vs generated (String vs OffsetDateTime) — wire shape pinned, see nexus-xtmtf report
    static final Field<String>  F_COL_CRTAT  = DSL.field(DSL.name("catalog_collections","created_at"), String.class);

    // ── EXCLUDED field helpers (avoids the set() overload ambiguity) ───────────

    // These must use the unqualified column name for EXCLUDED pseudo-table references
    private static final Field<String>  EX_OWN_NAME   = DSL.field("EXCLUDED.name",         String.class);
    private static final Field<String>  EX_OWN_TYPE   = DSL.field("EXCLUDED.owner_type",   String.class);
    private static final Field<String>  EX_OWN_REPO   = DSL.field("EXCLUDED.repo_hash",    String.class);
    private static final Field<String>  EX_OWN_DESC   = DSL.field("EXCLUDED.description",  String.class);
    private static final Field<String>  EX_OWN_ROOT   = DSL.field("EXCLUDED.repo_root",    String.class);
    private static final Field<String>  EX_OWN_HEAD   = DSL.field("EXCLUDED.head_hash",    String.class);
    // GREATEST for next_seq on owner ETL import: never downgrade a live-advanced sequence
    // counter on re-import. A faithful migration must carry next_seq from the source so the
    // first post-cutover registerDocument does not collide with an already-imported tumbler.
    // nexus-zrcj7: retired from a raw DSL.field("GREATEST(catalog_owners.next_seq,
    // EXCLUDED.next_seq)", ...) template onto jOOQ core's typed DSL.greatest(...) --
    // same idiom already used at this file's claimNextSeqAtomic-family site (line ~1680,
    // DSL.greatest(CATALOG_OWNERS.NEXT_SEQ, DSL.val(highWater))) -- combined with
    // DSL.excluded(...), jOOQ's typed accessor for the ON CONFLICT pseudo-table (already
    // used throughout this file for every other EXCLUDED.* merge column).
    private static final Field<Long>    EX_OWN_SEQ_GREATEST =
        DSL.greatest(CATALOG_OWNERS.NEXT_SEQ, DSL.excluded(CATALOG_OWNERS.NEXT_SEQ));

    private static final Field<String>  EX_DOC_TITLE  = DSL.field("EXCLUDED.title",        String.class);
    private static final Field<String>  EX_DOC_AUTHOR = DSL.field("EXCLUDED.author",       String.class);
    private static final Field<Integer> EX_DOC_YEAR   = DSL.field("EXCLUDED.year",         Integer.class);
    private static final Field<String>  EX_DOC_CTYPE  = DSL.field("EXCLUDED.content_type", String.class);
    private static final Field<String>  EX_DOC_FPATH  = DSL.field("EXCLUDED.file_path",    String.class);
    private static final Field<String>  EX_DOC_CORPUS = DSL.field("EXCLUDED.corpus",       String.class);
    private static final Field<Integer> EX_DOC_CHUNKS = DSL.field("EXCLUDED.chunk_count",  Integer.class);
    private static final Field<String>  EX_DOC_HEAD   = DSL.field("EXCLUDED.head_hash",    String.class);
    // nexus-cefa1.2: EX_DOC_IDXAT (a hand-built Field<String> EXCLUDED shim) retired —
    // CATALOG_DOCUMENTS.INDEXED_AT is timestamptz now (catalog-031-1-documents-temporal),
    // so the ON CONFLICT merge uses DSL.excluded(CATALOG_DOCUMENTS.INDEXED_AT) directly,
    // which auto-derives the correct generated OffsetDateTime type.
    private static final Field<String>  EX_DOC_META   = DSL.field("EXCLUDED.metadata",     String.class);
    private static final Field<Double>  EX_DOC_SMTIME = DSL.field("EXCLUDED.source_mtime", Double.class);
    private static final Field<String>  EX_DOC_ALIAS  = DSL.field("EXCLUDED.alias_of",     String.class);
    private static final Field<String>  EX_DOC_URI    = DSL.field("EXCLUDED.source_uri",   String.class);
    private static final Field<Integer> EX_DOC_BIBY   = DSL.field("EXCLUDED.bib_year",     Integer.class);
    private static final Field<String>  EX_DOC_BIAU   = DSL.field("EXCLUDED.bib_authors",  String.class);
    private static final Field<String>  EX_DOC_BIVE   = DSL.field("EXCLUDED.bib_venue",    String.class);
    private static final Field<Integer> EX_DOC_BICC   = DSL.field("EXCLUDED.bib_citation_count", Integer.class);
    private static final Field<String>  EX_DOC_BIS2   = DSL.field("EXCLUDED.bib_semantic_scholar_id", String.class);
    private static final Field<String>  EX_DOC_BIOA   = DSL.field("EXCLUDED.bib_openalex_id", String.class);
    private static final Field<String>  EX_DOC_BIDOI  = DSL.field("EXCLUDED.bib_doi",      String.class);
    // nexus-cefa1.2: EX_DOC_BIAT retired for the same reason as EX_DOC_IDXAT above —
    // CATALOG_DOCUMENTS.BIB_ENRICHED_AT is timestamptz now; use
    // DSL.excluded(CATALOG_DOCUMENTS.BIB_ENRICHED_AT) at the ON CONFLICT merge site.
    // GREATEST for source_mtime ETL. nexus-zrcj7: retired from a raw DSL.field(
    // "GREATEST(catalog_documents.source_mtime, EXCLUDED.source_mtime)", ...) template
    // onto typed DSL.greatest(...) + DSL.excluded(...) -- same conversion as
    // EX_OWN_SEQ_GREATEST above.
    private static final Field<Double>  EX_DOC_SMTIME_GREATEST =
        DSL.greatest(CATALOG_DOCUMENTS.SOURCE_MTIME, DSL.excluded(CATALOG_DOCUMENTS.SOURCE_MTIME));
    // nexus-rfvyy.6.4 (RDR-243): the document sensitivity flag is one-way on every ON CONFLICT DO UPDATE arm
    // because no arm assigns it at all: a conflicting write leaves the stored value alone, so it cannot lower
    // it. The raise (false to true) is a separate UPDATE after the upsert, see raiseWrittenRows. Only the
    // audited route (POST /v1/catalog/sensitivity, nexus-rfvyy.6.5) clears the flag.

    private static final Field<String>  EX_LNK_FSPAN  = DSL.field("EXCLUDED.from_span",   String.class);
    private static final Field<String>  EX_LNK_TSPAN  = DSL.field("EXCLUDED.to_span",     String.class);
    private static final Field<String>  EX_LNK_META   = DSL.field("EXCLUDED.metadata",    String.class);

    /**
     * nexus-s4e1n — the canonical link-merge metadata fold, in SQL.
     *
     * <p>Ports the local {@code catalog_links.py} merge (recovered from the
     * pre-deletion tree) verbatim:
     * <pre>
     *   existing_meta = json.loads(row.metadata) if row.metadata else {}
     *   existing_meta.update(meta)                     # incoming wins per key
     *   co = existing_meta.get("co_discovered_by", [])
     *   if created_by != row.created_by and created_by not in co:
     *       co.append(created_by)
     *   existing_meta["co_discovered_by"] = co
     * </pre>
     * The pre-fix {@code metadata = EXCLUDED.metadata} was a data-loss bug in
     * both directions: it dropped every previously merged key, and it wrote
     * SQL NULL whenever the second caller carried no metadata of its own.
     * {@code src/nexus/mcp/catalog.py} advertises this fold ("Duplicate links
     * are merged with co_discovered_by tracking") for service mode too.
     *
     * <p>{@code jsonb_build_object()} / {@code jsonb_build_array()} rather than
     * the literals {@code '{}'::jsonb} / {@code '[]'::jsonb}: jOOQ plain-SQL
     * templates treat braces as placeholder syntax, and the builder functions
     * produce the identical empty values without them.
     *
     * <p>The {@code jsonb_typeof(...) = 'array'} guard keeps a caller who
     * stored a non-array under that key from crashing the whole upsert — the
     * bad value is replaced rather than concatenated into.
     */
    private static final String LNK_META_BASE =
        "(coalesce(catalog_links.metadata, jsonb_build_object()) "
        + "|| coalesce(EXCLUDED.metadata, jsonb_build_object()))";
    private static final String LNK_META_CO_EXISTING =
        "(case when jsonb_typeof(" + LNK_META_BASE + " -> 'co_discovered_by') = 'array' "
        + "then " + LNK_META_BASE + " -> 'co_discovered_by' else jsonb_build_array() end)";
    private static final Field<String> LNK_META_FOLD = DSL.field(
        LNK_META_BASE + " || jsonb_build_object('co_discovered_by', "
        + "case when EXCLUDED.created_by is not null and EXCLUDED.created_by <> '' "
        + "      and EXCLUDED.created_by is distinct from catalog_links.created_by "
        + "      and not (" + LNK_META_CO_EXISTING + " @> to_jsonb(EXCLUDED.created_by)) "
        + "then " + LNK_META_CO_EXISTING + " || jsonb_build_array(EXCLUDED.created_by) "
        + "else " + LNK_META_CO_EXISTING + " end)",
        String.class);

    private static final Field<String>  EX_COL_CTYPE  = DSL.field("EXCLUDED.content_type", String.class);
    private static final Field<String>  EX_COL_OWNER  = DSL.field("EXCLUDED.owner_id",    String.class);
    private static final Field<String>  EX_COL_EMBD   = DSL.field("EXCLUDED.embedding_model", String.class);
    private static final Field<String>  EX_COL_MVER   = DSL.field("EXCLUDED.model_version", String.class);
    private static final Field<String>  EX_COL_DNAME  = DSL.field("EXCLUDED.display_name", String.class);
    private static final Field<String>  EX_COL_SUPAT  = DSL.field("EXCLUDED.superseded_at",  String.class);
    private static final Field<String>  EX_COL_CRTAT  = DSL.field("EXCLUDED.created_at",     String.class);

    private static final Field<String>  EX_META_VAL   = DSL.field("EXCLUDED.value",       String.class);
    private static final Field<String>  EX_CHK_CHASH  = DSL.field("EXCLUDED.chash",       String.class);
    // RDR-180 (nexus-jxizy.7): bytea chash columns carried as hex in Java —
    // the ChashHex converted type binds/fetches through the codec uniformly.
    private static final Field<String>  CHK_CHASH_HEX   = ChashHex.hex(CATALOG_DOCUMENT_CHUNKS.CHASH);
    // RDR-191 (nexus-o8dil.48): CHUNKS_384/768/1024 unified into nexus.chunks
    // (vectors-004-unify-chunks.xml) -- one hex-chash field now serves every
    // call site that used to pick a per-dim variant of this constant
    // (resolveSpan/resolveChash below; formerly C384_CHASH_HEX/C768_CHASH_HEX/
    // C1024_CHASH_HEX, three identical expressions once the underlying table
    // became one).
    private static final Field<String>  CHUNKS_CHASH_HEX = ChashHex.hex(CHUNKS.CHASH);
    // nexus-eslkl / nexus-nl3fn: the engine-side mirror of the client's
    // is_note_shaped(entry) predicate (indexer_utils.py) — a manifest-less
    // MCP store_put / nx store put note's OWN catalog_documents row stamps
    // its identity chash into metadata->>'doc_id' (catalog/store_hook.py
    // ::catalog_store_hook_tracked, meta={"doc_id": doc_id}). nexus-zrcj7:
    // formerly a raw-template DSL.field("{0} ->> 'doc_id'", ...) -- retired
    // onto jOOQ core's typed JSONB accessor (DSL.jsonbGetAttributeAsText),
    // verified present in jOOQ 3.20/3.21 via Context7 (json-attribute-
    // access-as-text; the API is overloaded for both JSON and JSONB, per
    // the manual's own "Most JSON functions ... are overloaded to provide
    // both JSON and JSONB variants" note) -- no raw SQL text involved.
    //
    // TEXT, deliberately NOT compared to a ChashHex-converted chash field
    // directly: ChashHex's Converter operates ONLY at the JDBC value-binding
    // layer (Java String <-> byte[] when a VALUE is bound), never by
    // rewriting the SQL for a bare field-to-field reference — a call site
    // comparing DOC_META_DOC_ID.eq(CHUNKS_CHASH_HEX) renders literally as
    // `metadata->>'doc_id' = chunks.chash` (text = bytea) and PostgreSQL
    // rejects it with no implicit cast. Every call site instead compares
    // against `encode(chunks.chash, 'hex')` (an explicit TEXT-to-TEXT
    // comparison, via DSL.function -- see sweepChunks).
    private static final Field<String>  DOC_META_DOC_ID =
        DSL.jsonbGetAttributeAsText(CATALOG_DOCUMENTS.METADATA, "doc_id");
    private static final Field<Integer> EX_CHK_IDX   = DSL.field("EXCLUDED.chunk_index",  Integer.class);
    private static final Field<Integer> EX_CHK_LST   = DSL.field("EXCLUDED.line_start",   Integer.class);
    private static final Field<Integer> EX_CHK_LEN   = DSL.field("EXCLUDED.line_end",     Integer.class);
    private static final Field<Integer> EX_CHK_CST   = DSL.field("EXCLUDED.char_start",   Integer.class);
    private static final Field<Integer> EX_CHK_CEN   = DSL.field("EXCLUDED.char_end",     Integer.class);

    private final TenantScope tenantScope;
    /** The one latched gate-3 signal Main builds (RDR-229 P3.5a, P3.5c), read per statement: a delete scopes its purge by the row's id once it holds; the readers switch to the id and the upserts to the id key on it. */
    private final Gate3 gate3;

    /**
     * Dedicated single-thread daemon executor for {@link #applyPostPurgeVacuum}'s
     * post-commit VACUUM work (nexus-tyxnh). MUST NOT run on the HTTP request
     * thread: the production incident that motivated nexus-0ys55 reported
     * chunks_1024 ALONE took 195s to vacuum, while the Python client's shared
     * httpx timeout is 30s — running synchronously means the client times out
     * mid-VACUUM, sees an apparent failure for a purge that already committed, and
     * a reasonable retry starts a SECOND concurrent vacuum sequence against the
     * same tables during exactly the incident window this bead exists to help
     * with. Single-threaded so at most one vacuum sequence ever runs per engine
     * instance; {@link #vacuumInProgress} is the fast-fail guard that keeps a
     * second {@code purgeTrash} call from queuing behind it instead of reporting
     * {@code already-running} immediately. Mirrors the {@code sweepScheduler} /
     * {@code rekeyJobs} daemon-executor idiom in {@link
     * dev.nexus.service.NexusService}.
     */
    private final ExecutorService vacuumExecutor;

    /**
     * Single-flight guard for {@link #applyPostPurgeVacuum} (nexus-tyxnh): true
     * while a purge-trash VACUUM sequence is running on {@link #vacuumExecutor}.
     * Scoped to this {@link CatalogRepository} instance, matching the executor's
     * own scope (one instance per running engine).
     */
    private final AtomicBoolean vacuumInProgress = new AtomicBoolean(false);

    private final RenameGuard renameGuard;

    /** For tests: no gate 3 and no rename refusal. Production uses the three-argument form (the one shape, RDR-229 P3.5a and P3.5c). */
    public CatalogRepository(TenantScope tenantScope) {
        this(tenantScope, dev.nexus.service.datamove.Gate3.never(), RenameGuard.open());
    }

    public CatalogRepository(TenantScope tenantScope, dev.nexus.service.datamove.Gate3 gate3, RenameGuard renameGuard) {
        this.gate3 = java.util.Objects.requireNonNull(gate3, "gate3");
        this.renameGuard = java.util.Objects.requireNonNull(renameGuard, "renameGuard");
        this.tenantScope = tenantScope;
        this.vacuumExecutor = Executors.newSingleThreadExecutor(r -> {
            Thread t = new Thread(r, "purge-trash-vacuum");
            t.setDaemon(true);
            return t;
        });
    }

    /** The scope this repository runs in, for the sibling repositories split out of it (CatalogLinksRepository). */
    TenantScope tenantScope() { return tenantScope; }

    /** The gate-3 signal this repository was built with: the siblings split out of it and the catalog routes' readers take this one instance. */
    public Gate3 gate3() { return gate3; }

    /**
     * Test-only (nexus-tyxnh): observe whether a purge-trash VACUUM sweep is
     * currently running on {@link #vacuumExecutor}. Lets a test bounded-poll for
     * the async sweep's completion (submit, then poll this until false, then
     * assert on database state) instead of a fixed sleep — same idiom as {@link
     * dev.nexus.service.vectors.PgVectorRepository}'s {@code *ForTests} counters.
     */
    public boolean isVacuumInProgressForTests() {
        return vacuumInProgress.get();
    }

    /**
     * Test-only (nexus-tyxnh): force the single-flight guard's state directly, so
     * a test can exercise {@link #applyPostPurgeVacuum}'s {@code already-running}
     * branch deterministically without needing a genuinely slow VACUUM in flight
     * (this class's only realistic way to make one artificially slow would be a
     * multi-GB fixture — disproportionate for testing a boolean CAS). Callers
     * MUST reset to {@code false} afterward (e.g. in a {@code finally}) or every
     * subsequent {@code purgeTrash} call on this instance reports
     * {@code already-running} forever.
     */
    public void setVacuumInProgressForTests(boolean inProgress) {
        vacuumInProgress.set(inProgress);
    }

    /**
     * Shuts down {@link #vacuumExecutor} (nexus-tyxnh). Called from {@link
     * dev.nexus.service.NexusService#stop()} alongside its other executor
     * teardowns ({@code sweepScheduler.shutdownNow()}, {@code rekeyJobs.close()}).
     * Idempotent (repeated {@code shutdownNow()} calls are a no-op past the
     * first); safe to call even when no vacuum was ever submitted.
     */
    public void close() {
        vacuumExecutor.shutdownNow();
    }

    // ══════════════════════════════════════════════════════════════════════════
    // UNIQUE-KEY COMPLETENESS (nexus-0ehwe / pbawi / jq53b / z3ssg)
    // ══════════════════════════════════════════════════════════════════════════
    //
    // An INSERT ... ON CONFLICT takes exactly ONE conflict target — naming two in one
    // statement is a PostgreSQL *syntax* error, verified against PG 17. So on a table
    // with more than one CALLER-determined unique key, every key the arbiter does not
    // name is an unhandled 23505 path. Both catalog tables in this class are in that
    // position, and each separates one ADDRESS key from one or more IDENTITY keys:
    //
    //   catalog_owners     address (tenant_id, tumbler_prefix)             = catalog_owners_pk
    //                      identity (tenant_id, name, owner_type)          = catalog_owners_unique_name_type
    //                      alias    (tenant_id, repo_hash) partial         = idx_catalog_owners_repo_hash
    //   catalog_documents  address (tenant_id, tumbler)                    = catalog_documents_pk
    //                      identity (tenant_id, source_uri) live-only      = ux_catalog_documents_live_source_uri
    //
    // The arbiter keeps naming the ADDRESS (or, at the register sites, the identity).
    // The keys it does NOT name are handled HERE, by resolving them BEFORE the write —
    // the same prevent-rather-than-catch stance claimNextSeq takes for the tumbler PK —
    // with UniqueRaceRetry as the belt for the residual READ COMMITTED race.
    //
    // NOTE: catalog_links also carries two unique keys, but its PK is (tenant_id, id)
    // with id BIGSERIAL and no insert site supplies it, so that key cannot collide.
    // Server-generated keys are exempt; caller-determined ones are not. That, not
    // "the arbiter matches the only unique key", is why catalog_links is clean.

    /** Address key of {@code catalog_owners} (catalog-001-baseline.xml:46). */
    static final String OWNERS_PK = "catalog_owners_pk";
    /** Identity key of {@code catalog_owners} (catalog-001-baseline.xml:47). */
    static final String OWNERS_NAME_TYPE = "catalog_owners_unique_name_type";
    /** Alias key of {@code catalog_owners}, partial (catalog-001-baseline.xml:51). */
    static final String OWNERS_REPO_HASH = "idx_catalog_owners_repo_hash";
    /** Address key of {@code catalog_documents} (catalog-001-baseline.xml:96). */
    static final String DOCUMENTS_PK = "catalog_documents_pk";
    /** Identity key of {@code catalog_documents}, partial (catalog-016:153). */
    static final String DOCUMENTS_LIVE_SOURCE_URI = "ux_catalog_documents_live_source_uri";

    /** The {@code catalog_owners} keys no owner-site arbiter names. */
    static final String[] OWNER_NON_ARBITRATED = {OWNERS_NAME_TYPE, OWNERS_REPO_HASH};
    /** The {@code catalog_documents} keys the address-arbitrated sites do not name. */
    static final String[] DOCUMENT_NON_ARBITRATED = {DOCUMENTS_LIVE_SOURCE_URI};

    /**
     * The owner address that already holds this identity, or {@code null}.
     *
     * <p>Resolution order is {@code (name, owner_type)} then {@code repo_hash}, and the
     * two must AGREE: if the identity key and the alias key point at different owners,
     * there is no single "the existing owner" and proceeding would pick one arbitrarily.
     * That disagreement is itself refused.
     *
     * <p>{@code repo_hash} is only consulted when non-blank, mirroring the partial
     * index's own predicate ({@code repo_hash IS NOT NULL AND repo_hash != ''}) — a
     * blank hash is not an identity and must not alias every other blank-hash owner
     * onto one row.
     */
    private static String resolveOwnerAddress(DSLContext ctx, String tenant,
                                              String name, String ownerType, String repoHash) {
        String byIdentity = null;
        if (name != null && !name.isBlank() && ownerType != null && !ownerType.isBlank()) {
            byIdentity = ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX).from(CATALOG_OWNERS)
                            .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                                   .and(CATALOG_OWNERS.NAME.eq(name))
                                   .and(CATALOG_OWNERS.OWNER_TYPE.eq(ownerType)))
                            .limit(1)
                            .fetchOne(CATALOG_OWNERS.TUMBLER_PREFIX);
        }
        String byRepoHash = null;
        if (repoHash != null && !repoHash.isBlank()) {
            byRepoHash = ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX).from(CATALOG_OWNERS)
                            .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                                   .and(CATALOG_OWNERS.REPO_HASH.eq(repoHash)))
                            .limit(1)
                            .fetchOne(CATALOG_OWNERS.TUMBLER_PREFIX);
        }
        if (byIdentity != null && byRepoHash != null && !byIdentity.equals(byRepoHash)) {
            throw new CatalogIdentityConflictException(
                OWNERS_REPO_HASH, "repo_hash=" + repoHash, byRepoHash, byIdentity);
        }
        return byIdentity != null ? byIdentity : byRepoHash;
    }

    /**
     * Refuse a write that would give one owner identity to two addresses.
     *
     * <p>Called with the address the caller ASKED for. A resolution to that same address
     * is the ordinary idempotent case and returns quietly; a resolution to a DIFFERENT
     * address is the rename/merge hazard and is refused by name.
     */
    private static void guardOwnerIdentity(DSLContext ctx, String tenant, String attemptedPrefix,
                                           String name, String ownerType, String repoHash) {
        String existing = resolveOwnerAddress(ctx, tenant, name, ownerType, repoHash);
        if (existing != null && !existing.equals(attemptedPrefix)) {
            boolean viaRepoHash = repoHash != null && !repoHash.isBlank()
                && ctx.fetchExists(ctx.selectOne().from(CATALOG_OWNERS)
                    .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                           .and(CATALOG_OWNERS.REPO_HASH.eq(repoHash))
                           .and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(existing))));
            throw new CatalogIdentityConflictException(
                viaRepoHash ? OWNERS_REPO_HASH : OWNERS_NAME_TYPE,
                viaRepoHash ? "repo_hash=" + repoHash
                            : "owner name=" + name + " owner_type=" + ownerType,
                existing, attemptedPrefix);
        }
    }

    /**
     * The tumbler of the LIVE document that already holds {@code sourceUri}, or
     * {@code null}.
     *
     * <p>Scoped to live rows and non-empty URIs to match the partial index's predicate
     * exactly ({@code deleted_at IS NULL AND source_uri <> ''}). A tombstoned row does
     * NOT hold its source_uri — re-registering it is legal and must not be refused.
     */
    private static String liveTumblerForSourceUri(DSLContext ctx, String tenant, String sourceUri) {
        if (sourceUri == null || sourceUri.isEmpty()) return null;
        return ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
                  .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                         .and(CATALOG_DOCUMENTS.SOURCE_URI.eq(sourceUri))
                         .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                  .limit(1)
                  .fetchOne(CATALOG_DOCUMENTS.TUMBLER);
    }

    /**
     * Refuse an address-arbitrated document write that would move a live
     * {@code source_uri} onto a second row.
     *
     * <p>Guards BOTH arms of the upsert, which is the half nexus-z3ssg named and the
     * half that is easy to miss: a fresh INSERT at a new tumbler carrying an
     * already-live source_uri violates the index, AND an insert whose PK conflict is
     * cleanly HANDLED then violates it again from the DO UPDATE arm, because that arm
     * sets {@code source_uri} from the excluded row. Both were reproduced against PG 17
     * before this guard was written.
     */
    private static void guardDocumentIdentity(DSLContext ctx, String tenant,
                                              String attemptedTumbler, String sourceUri) {
        String existing = liveTumblerForSourceUri(ctx, tenant, sourceUri);
        if (existing != null && !existing.equals(attemptedTumbler)) {
            throw new CatalogIdentityConflictException(
                DOCUMENTS_LIVE_SOURCE_URI, "source_uri=" + sourceUri, existing, attemptedTumbler);
        }
    }

    // ══════════════════════════════════════════════════════════════════════════
    // OWNERS
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * The DO UPDATE assignments for {@code upsertOwner}, PRESERVE-ON-OMIT when the row was
     * reached by identity rather than by address (nexus-upg3s).
     *
     * <p><strong>The bug this exists to prevent.</strong> Resolving a prefix-less payload onto
     * an existing owner makes the INSERT conflict on the PK and take the DO UPDATE arm. That
     * arm used to assign EVERY column from EXCLUDED unconditionally — so a payload that merely
     * OMITTED a field wrote emptiness over the incumbent's value ({@code s()} yields null for
     * an absent key, {@code nne()} yields ""). The reachable shape is not exotic:
     * {@code register_owner("nexus", "repo")} in http_catalog_client sends exactly
     * {@code {name, owner_type}}, because that client builds its payload omit-if-falsy.
     *
     * <p>Before the identity-converge change, that same payload allocated a FRESH prefix,
     * collided on {@code catalog_owners_unique_name_type}, and rolled back — a loud 23505 that
     * changed nothing. Converging made the statement REACH a row it could never reach before,
     * which turned a safe no-op into a silent partial overwrite.
     *
     * <p>{@code repo_root} is the severe one: {@code deriveSourceUri} anchors every derived
     * source_uri on it (RDR-096 / nexus-3e4s), so blanking it makes the idempotency lookup miss
     * and already-registered files draw NEW tumblers — the duplicate-document class
     * catalog-016 exists to prevent, and one the partial unique index cannot catch because the
     * resulting URIs genuinely differ.
     *
     * <p><strong>Scope, deliberately narrow.</strong> Only the converge path preserves. When the
     * caller supplied an EXPLICIT prefix it named this row on purpose, and the blind overwrite
     * there is pre-existing behaviour that this change does not touch — widening the fix to
     * that path is a separate decision, not a bug fix.
     *
     * <p>Presence, not truthiness, is the test: a caller that explicitly sends {@code ""} means
     * to clear the field and still can.
     */
    private static Map<Field<?>, Object> ownerUpdateSet(Map<String, Object> o, boolean converged) {
        Map<Field<?>, Object> upd = new LinkedHashMap<>();
        // Identity columns: always assigned. On the converge path these are what we matched
        // on, so EXCLUDED already carries the incumbent's own values.
        upd.put(CATALOG_OWNERS.NAME, EX_OWN_NAME);
        upd.put(CATALOG_OWNERS.OWNER_TYPE, EX_OWN_TYPE);
        if (!converged || o.containsKey("repo_hash"))   upd.put(CATALOG_OWNERS.REPO_HASH, EX_OWN_REPO);
        if (!converged || o.containsKey("description")) upd.put(CATALOG_OWNERS.DESCRIPTION, EX_OWN_DESC);
        if (!converged || o.containsKey("repo_root"))   upd.put(CATALOG_OWNERS.REPO_ROOT, EX_OWN_ROOT);
        if (!converged || o.containsKey("head_hash"))   upd.put(CATALOG_OWNERS.HEAD_HASH, EX_OWN_HEAD);
        // nexus-cw262: any live upsert (register/converge) is affirmative evidence the
        // owner is in active use again — clear deactivated_at unconditionally, the same
        // way a repo that was census-flagged path_vanished and later remounted/re-cloned
        // self-heals back into the default owner list the next time `nx index repo`
        // registers into it. Explicit `POST /owners/reactivate` exists for the no-write
        // correction case (Hal manually undoing a batch deactivation); this is the
        // automatic path.
        upd.put(CATALOG_OWNERS.DEACTIVATED_AT, null);
        return upd;
    }

    /**
     * nexus-ecjo8: refuse an owner row without {@code name} or {@code owner_type} before it
     * reaches the INSERT. Both columns are NOT NULL, so such a row can never be written; left
     * to the database it came back as a bare 409 {@code sqlstate 23502} that named neither the
     * field nor the defect. Absent or non-string is refused; an explicit {@code ""} is still a
     * value the column accepts and is not changed here. Thrown as
     * {@link IllegalArgumentException}, which the handler ladder maps to a 400 carrying this
     * message.
     */
    private static void requireOwnerIdentityFields(Map<String, Object> o) {
        for (String field : new String[] {"name", "owner_type"}) {
            if (s(o, field) == null) {
                throw new IllegalArgumentException(
                    "owner row requires '" + field + "' (missing, null or not a string; catalog_owners."
                    + field + " is NOT NULL)");
            }
        }
    }

    /** Upsert an owner row. ON CONFLICT update all mutable fields. */
    public void upsertOwner(String tenant, Map<String, Object> o) {
        // nexus-45ykb: the wildcard sentinel '*' can never be a registered owner. Enforce
        // it independently here (not merely transitively via AuthFilter) so the invariant
        // holds even if a future internal/admin path reaches this repository outside the
        // request filter — consistent with TokenStore.rejectWildcard at the mint surface.
        if (TenantConstants.isWildcard(tenant)) {
            throw new IllegalArgumentException(
                "tenant '*' is a reserved sentinel and cannot own catalog entries");
        }
        requireOwnerIdentityFields(o);
        UniqueRaceRetry.run("upsertOwner", OWNER_NON_ARBITRATED, () ->
        tenantScope.withTenant(tenant, ctx -> {
            // nexus-0cy4b: tumbler_prefix is NOT NULL. The SQLite catalog
            // (Catalog.register_owner) assigns the owner prefix server-side; the
            // HTTP client sends none and expects the same here. Mirror it: reuse
            // the existing owner's prefix for this repo (idempotent), else
            // allocate 1.{MAX+1}. An explicit prefix (ETL/import) is honoured.
            String prefix = s(o, "tumbler_prefix");
            String name = s(o, "name");
            String ownerType = s(o, "owner_type");
            String repoHash = s(o, "repo_hash");

            // nexus-jq53b, Hal decision (a) 2026-07-28: (tenant, name, owner_type) IS
            // an identity key, so register_owner is idempotent BY it. Resolve it BEFORE
            // allocating, not after — the pre-fix order allocated a fresh prefix first,
            // which made the ON CONFLICT (tenant_id, tumbler_prefix) arbiter miss the
            // existing row and let catalog_owners_unique_name_type fire as a raw 23505.
            // That is reachable with no concurrency at all: registering the same
            // name+type twice was enough (the nexus-aqbrk sequential repro).
            String existing = resolveOwnerAddress(ctx, tenant, name, ownerType, repoHash);
            // nexus-upg3s: did this call land on an EXISTING row purely by IDENTITY — no
            // address given, none allocated? That is the one case where the caller never
            // named this row, so an OMITTED field means "leave it alone", not "blank it".
            // See the DO UPDATE below; this flag is the whole reason it is conditional.
            boolean convergedOnExisting = false;
            if (prefix == null || prefix.isBlank()) {
                prefix = existing;
                if (prefix == null || prefix.isBlank()) {
                    // nexus-wtzzq (GH #1522): a fresh prefix is max + 1 over the
                    // tenant's owners, and two first-time registrations in the
                    // same instant computed the same number: the second INSERT
                    // landed ON CONFLICT (tenant_id, tumbler_prefix) DO UPDATE on
                    // the first's row and renamed it to its own repo, so the first
                    // repo's name was gone when its client read the prefix back
                    // ("server did not return prefix"; its retry then took the
                    // next number). Serialise allocation per tenant with a
                    // transaction-scoped advisory lock, taken BEFORE the max read
                    // so the second allocator sees the first's committed row.
                    // Same typed idiom as TaxonomyRepository's persist lock.
                    // Bounded wait (review of e6c19f7b0, Significant 1): the
                    // taxonomy persist lock and the sweep gate both cap their
                    // in-transaction waits after nexus-n2ls1's indefinite hang.
                    ctx.select(DSL.function("set_config", String.class,
                               DSL.val("lock_timeout"), DSL.val("5000"), DSL.val(true)))
                       .fetch();
                    ctx.select(DSL.function("pg_advisory_xact_lock", Object.class,
                               DSL.function("hashtext", Integer.class, DSL.val("catalog_owners/" + tenant))))
                       .fetch();
                    // Next owner number: MAX(int after the first dot) + 1 over
                    // '1.%' owners. RLS scopes this to the tenant.
                    // nexus-zrcj7 (Sam's no-SQL-strings-in-Java directive, step 4
                    // widened-scan follow-up): retired from a raw DSL.field(
                    // "CAST(split_part(tumbler_prefix, '.', 2) AS INTEGER)", ...)
                    // template onto DSL.splitPart(...) + Field.cast(SQLDataType.INTEGER)
                    // -- jOOQ 3.21 has a typed splitPart(Field<String>, String, int)
                    // wrapper (verified via Context7), so this needs no raw text at all.
                    Integer maxNum = ctx.select(
                            DSL.coalesce(
                                DSL.max(DSL.splitPart(CATALOG_OWNERS.TUMBLER_PREFIX, ".", 2)
                                    .cast(SQLDataType.INTEGER)),
                                DSL.inline(0)))
                        .from(CATALOG_OWNERS)
                        .where(CATALOG_OWNERS.TUMBLER_PREFIX.like("1.%"))
                        .fetchOne(0, Integer.class);
                    prefix = "1." + ((maxNum == null ? 0 : maxNum) + 1);
                } else {
                    convergedOnExisting = true;
                }
            } else {
                // An EXPLICIT prefix is an address. Honour it — but not by silently
                // stealing an identity that already belongs to a different owner, and
                // not by routing a rename through this path (Hal's jq53b constraint 1).
                guardOwnerIdentity(ctx, tenant, prefix, name, ownerType, repoHash);
            }
            ctx.insertInto(CATALOG_OWNERS,
                    CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE,
                    CATALOG_OWNERS.REPO_HASH, CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH)
               .values(tenant,
                       prefix, s(o,"name"), s(o,"owner_type"),
                       s(o,"repo_hash"), s(o,"description"), nne(s(o,"repo_root")),
                       s(o,"head_hash"))
               .onConflict(CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX)
               .doUpdate()
               .set(ownerUpdateSet(o, convergedOnExisting))
               .execute();
            return null;
        }));
    }

    /** Return all ACTIVE (non-deactivated) owners for tenant as list of maps. */
    public List<Map<String, Object>> listOwners(String tenant) {
        return listOwners(tenant, false);
    }

    /**
     * Return owners for tenant as list of maps (nexus-cw262: {@code
     * includeDeactivated} audit option). Default read path ({@code
     * includeDeactivated=false}, what {@link #listOwners(String)} and
     * {@code GET /v1/catalog/owners/list} use) excludes deactivated owners
     * — the entire point of the deactivate route is that a dead owner
     * stops appearing here, so doctor's git-hooks walk and the 7kl32
     * census stop re-surfacing the same debris every run.
     */
    public List<Map<String, Object>> listOwners(String tenant, boolean includeDeactivated) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition cond = includeDeactivated ? DSL.trueCondition() : CATALOG_OWNERS.DEACTIVATED_AT.isNull();
            // nexus-0ehwe item 3: next_seq on the LIST too — the drift check
            // must be able to sweep EVERY owner without N round trips.
            return ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                       CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH,
                       CATALOG_OWNERS.NEXT_SEQ, CATALOG_OWNERS.DEACTIVATED_AT)
               .from(CATALOG_OWNERS)
               .where(cond)
               .fetch()
               .map(r -> ownerRow(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(), r.value6(), r.value7(),
                                  r.value8(), r.value9()));
        });
    }

    /** Find owner by repo_hash. Returns null if not found. */
    public Map<String, Object> ownerByRepoHash(String tenant, String repoHash) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                               CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH)
                       .from(CATALOG_OWNERS)
                       .where(CATALOG_OWNERS.REPO_HASH.eq(repoHash))
                       .fetchOne();
            return r != null ? ownerRow(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(), r.value6(), r.value7()) : null;
        });
    }

    /** Find owners by name. */
    public List<Map<String, Object>> ownersByName(String tenant, String name) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                       CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH)
               .from(CATALOG_OWNERS)
               .where(CATALOG_OWNERS.NAME.eq(name))
               .fetch()
               .map(r -> ownerRow(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(), r.value6(), r.value7()))
        );
    }

    /** Update head_hash for an owner. */
    public int setOwnerHeadHash(String tenant, String tumblerPrefix, String headHash) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.update(CATALOG_OWNERS)
               .set(CATALOG_OWNERS.HEAD_HASH, headHash)
               .where(CATALOG_OWNERS.TUMBLER_PREFIX.eq(tumblerPrefix))
               .execute()
        );
    }

    // ══════════════════════════════════════════════════════════════════════════
    // DOCUMENTS
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Upsert a document. ON CONFLICT (tenant_id, tumbler) update all mutable fields.
     *
     * <p>nexus-mqd6t (Hal ruling, tombstone NON-RESURRECTION): this is the ONE
     * sanctioned way a tombstoned row comes back. {@link #updateDocument}
     * refuses tombstoned targets outright ({@code deleted_at IS NULL} in its
     * WHERE), so an incidental field write can never resurrect a deleted
     * document; an EXPLICIT register of the same tumbler clears the tombstone
     * here. Before this, a register addressed at a tombstoned tumbler updated
     * every column and left {@code deleted_at} set — the row was written and
     * then stayed invisible to every reader, silently.
     */
    public void upsertDocument(String tenant, Map<String, Object> request) {
        String metaJson = jsonOrNull(request.get("metadata"));
        // nexus-rfvyy.6.6: strict, and before any write: a non-boolean flag is a 400, never read as false.
        final boolean incomingSensitive = sensitiveFlag(request);
        UniqueRaceRetry.run("upsertDocument", DOCUMENT_NON_ARBITRATED, () ->
        tenantScope.withTenant(tenant, ctx -> {
            final Map<String, Object> d = DocumentCollectionRef.normalize(ctx, tenant, request);   // RDR-229 P3.5a D1: the id, resolved in this transaction
            // nexus-0ehwe arbiter class / nexus-z3ssg shape. This statement arbitrates
            // the ADDRESS key (tenant_id, tumbler) and sets source_uri from the excluded
            // row, so it can violate ux_catalog_documents_live_source_uri on BOTH arms:
            // a fresh INSERT at a new tumbler carrying an already-live source_uri, and an
            // insert whose PK conflict is cleanly HANDLED and whose DO UPDATE arm then
            // moves that source_uri onto a second live row. Both reproduce on PG 17.
            guardDocumentIdentity(ctx, tenant, s(d, "tumbler"), sourceUriOf(d));
            var written = ctx.insertInto(CATALOG_DOCUMENTS,
                    CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.AUTHOR, CATALOG_DOCUMENTS.YEAR,
                    CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.CORPUS, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.CHUNK_COUNT,
                    CATALOG_DOCUMENTS.HEAD_HASH, CATALOG_DOCUMENTS.INDEXED_AT, F_DOC_META, CATALOG_DOCUMENTS.SOURCE_MTIME, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SOURCE_URI,
                    CATALOG_DOCUMENTS.BIB_YEAR, CATALOG_DOCUMENTS.BIB_AUTHORS, CATALOG_DOCUMENTS.BIB_VENUE, CATALOG_DOCUMENTS.BIB_CITATION_COUNT,
                    CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID, CATALOG_DOCUMENTS.BIB_OPENALEX_ID, CATALOG_DOCUMENTS.BIB_DOI, CATALOG_DOCUMENTS.BIB_ENRICHED_AT, CATALOG_DOCUMENTS.SENSITIVE)
               .values(tenant, s(d,"tumbler"), s(d,"title"), s(d,"author"), i(d,"year"),
                       nne(s(d,"content_type")), nne(s(d,"file_path")), nne(s(d,"corpus")),
                       DocumentCollectionRef.idOf(ctx, tenant, d), ni(i(d,"chunk_count"), 0),
                       nne(s(d,"head_hash")), tsOrNull(s(d,"indexed_at")),
                       jsonbVal(metaJson),
                       nd(dbl(d,"source_mtime")), nne(s(d,"alias_of")), sourceUriOf(d),
                       ni(i(d,"bib_year"), 0), nne(s(d,"bib_authors")),
                       nne(s(d,"bib_venue")), ni(i(d,"bib_citation_count"), 0),
                       nne(s(d,"bib_semantic_scholar_id")), nne(s(d,"bib_openalex_id")),
                       nne(s(d,"bib_doi")), tsOrNull(s(d,"bib_enriched_at")),
                       incomingSensitive)
               .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER)
               .doUpdate()
               .set(CATALOG_DOCUMENTS.TITLE,  EX_DOC_TITLE)
               .set(CATALOG_DOCUMENTS.AUTHOR, EX_DOC_AUTHOR)
               .set(CATALOG_DOCUMENTS.YEAR,   EX_DOC_YEAR)
               .set(CATALOG_DOCUMENTS.CONTENT_TYPE,  EX_DOC_CTYPE)
               .set(CATALOG_DOCUMENTS.FILE_PATH,  EX_DOC_FPATH)
               .set(CATALOG_DOCUMENTS.CORPUS, EX_DOC_CORPUS)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, DSL.excluded(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID))
               .set(CATALOG_DOCUMENTS.CHUNK_COUNT, EX_DOC_CHUNKS)
               .set(CATALOG_DOCUMENTS.HEAD_HASH,   EX_DOC_HEAD)
               .set(CATALOG_DOCUMENTS.INDEXED_AT,  DSL.excluded(CATALOG_DOCUMENTS.INDEXED_AT))
               .set(F_DOC_META,   EX_DOC_META)
               .set(CATALOG_DOCUMENTS.SOURCE_MTIME, EX_DOC_SMTIME)
               .set(CATALOG_DOCUMENTS.ALIAS_OF,  EX_DOC_ALIAS)
               .set(CATALOG_DOCUMENTS.SOURCE_URI,    EX_DOC_URI)
               .set(CATALOG_DOCUMENTS.BIB_YEAR,   EX_DOC_BIBY)
               .set(CATALOG_DOCUMENTS.BIB_AUTHORS,   EX_DOC_BIAU)
               .set(CATALOG_DOCUMENTS.BIB_VENUE,   EX_DOC_BIVE)
               .set(CATALOG_DOCUMENTS.BIB_CITATION_COUNT,   EX_DOC_BICC)
               .set(CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID,   EX_DOC_BIS2)
               .set(CATALOG_DOCUMENTS.BIB_OPENALEX_ID,   EX_DOC_BIOA)
               .set(CATALOG_DOCUMENTS.BIB_DOI,  EX_DOC_BIDOI)
               .set(CATALOG_DOCUMENTS.BIB_ENRICHED_AT,   DSL.excluded(CATALOG_DOCUMENTS.BIB_ENRICHED_AT))
               // nexus-rfvyy.6.4 (RDR-243): no SENSITIVE assignment on this arm (see raiseWrittenRows), so the
               // un-tombstone arm below keeps the old row's flag too.
               // nexus-mqd6t: explicit un-tombstone (see the javadoc above).
               // TOMBSTONE-EXEMPT (nexus-mqd6t): the ONE sanctioned resurrection --
               // deliberately unconditional, no WHERE guard applies to an ON
               // CONFLICT DO UPDATE arm. See TombstoneFilterGateTest.TOMBSTONE_EXEMPT.
               .set(CATALOG_DOCUMENTS.DELETED_AT, (java.time.OffsetDateTime) null)
               .returningResult(CATALOG_DOCUMENTS.TUMBLER, ROW_INSERTED)
               .fetch();
            raiseWrittenRows(ctx, tenant, incomingSensitive ? List.of(s(d, "tumbler")) : List.of(), SENS_REASON_UPSERT_RAISE, gate3);
            // nexus-rfvyy.6.24: a row this statement inserted (not updated) inherits from a sensitive tombstone
            // of its source_uri.
            if (Boolean.TRUE.equals(written.get(0).value2())) {
                auditFreshRows(ctx, tenant, java.util.Map.of(s(d, "tumbler"), sourceUriOf(d)),
                    incomingSensitive ? java.util.Set.of(s(d, "tumbler")) : java.util.Set.of(),
                    SENS_REASON_UPSERT_INHERIT, SENS_REASON_UPSERT_SET, gate3);
            }
            return null;
        }));
    }

    /**
     * Atomically claim the next sequence number for an owner and register a document.
     *
     * <p>Uses SELECT ... FOR UPDATE on catalog_owners to claim next_seq atomically,
     * increments it, then inserts the document with tumbler = ownerPrefix + "." + seq.
     * Returns the assigned tumbler string.
     *
     * <p>If the owner does not exist, one is created with next_seq=1 and tumbler derived
     * from the owner_prefix directly (the owner should have been registered first).
     */
    /**
     * RDR-096 source_uri derivation at the REGISTER boundary (nexus-78n33
     * critique Critical 2): {@code file://<abspath>} from {@code file_path}
     * when the caller sent no {@code source_uri}. Mirrors the Python
     * {@code Catalog._normalize_source_uri} — which only ran on the
     * local-SQLite path, so every service-mode registration from the
     * dominant {@code nx index repo} pipeline arrived with {@code ''} and
     * silently bypassed the catalog-016 unique-index backstop. Deriving
     * HERE makes the identity rule live beside the index that enforces it,
     * for every wire client.
     *
     * <p>Relative {@code file_path} anchors on the OWNER's {@code repo_root}
     * (the nexus-3e4s contamination fix) via pure LEXICAL normalization —
     * the server must never resolve against its own filesystem/CWD. A
     * relative path with no known repo_root stays shapeless ({@code ''}),
     * exactly like the Python legacy-entry rule (those rows keep the
     * owner-scoped file_path idempotency, unguarded — the honest residual).
     */
    public static String deriveSourceUri(String sourceUri, String filePath, String repoRoot) {
        // RDR-231: a legacy chroma:// note URI is stored as nx-note://, so the idempotency
        // lookup, the insert and the race-loser lookup all see the stored spelling.
        if (!sourceUri.isEmpty() || filePath.isEmpty()) return NoteUri.canonical(sourceUri);
        java.nio.file.Path p = java.nio.file.Paths.get(filePath);
        if (!p.isAbsolute()) {
            if (repoRoot == null || repoRoot.isEmpty()) return "";
            java.nio.file.Path root = java.nio.file.Paths.get(repoRoot);
            if (!root.isAbsolute()) return "";
            p = root.resolve(filePath);
        }
        return "file://" + p.normalize();
    }

    /**
     * nexus-e7cys: {@link #deriveSourceUri(String, String, String)} plus the
     * nexus-3e4s cross-project containment guard, restored engine-side.
     *
     * <p>The local arm ({@code catalog.py}, deleted at RDR-158 P4) REJECTED an
     * explicit {@code file://} {@code source_uri} whose path did not resolve
     * inside a {@code "repo"} owner's {@code repo_root} — the signature of a
     * ~6,500-row contamination class where one project's owner accumulated
     * rows whose source_uri lived in a DIFFERENT project's working tree. The
     * port to this class kept the RECOMBINATION leg (relative {@code
     * file_path} anchored on {@code repoRoot}, which is inherently
     * containment-safe by construction) but dropped the REJECTION leg: an
     * explicit {@code source_uri} was returned verbatim, unchecked.
     *
     * <p>This overload restores the rejection leg with ONE deliberate
     * departure from the local arm: it is LEXICAL, never REALPATH. The local
     * guard resolved symlinks on both sides (tolerating e.g. macOS's
     * {@code /private/var} vs {@code /var}) because it ran on the SAME
     * filesystem the paths described. This server does not — a
     * {@code file://} URI names a path on the CALLING client's filesystem,
     * and resolving it against the server's own filesystem would be
     * resolving against the wrong machine entirely (or, worse, silently
     * "succeeding" against a same-named path that happens to exist on the
     * server host by coincidence). A normalize()-then-{@code startsWith()}
     * prefix check is the honest engine-side equivalent; the local arm's
     * symlink tolerance is deliberately NOT restored here.
     *
     * <p>Scope, matching the local arm exactly: only {@code "repo"} owners
     * with a non-empty {@code repoRoot} enforce the check; {@code "curator"}
     * owners and pre-existing repo owners with no {@code repoRoot} pass
     * through. Only {@code file://} URIs carry a filesystem identity to
     * compare — {@code https://}, {@code nx-note://} and every other scheme pass
     * through unchanged (a legacy {@code chroma://} note URI was already stored as {@code nx-note://} by the
     * 3-arg overload). {@code allowCrossProject} is the wire form of the local
     * arm's {@code NEXUS_CATALOG_ALLOW_CROSS_PROJECT=1} escape hatch (see
     * {@code src/nexus/catalog/types.py:143}): the CLIENT reads its own
     * environment and populates this field, since the server has no access
     * to the client's environment.
     */
    public static String deriveSourceUri(String sourceUri, String filePath, String repoRoot,
                                          String ownerType, boolean allowCrossProject) {
        String derived = deriveSourceUri(sourceUri, filePath, repoRoot);
        if (!sourceUri.isEmpty()) {
            // derived == sourceUri whenever sourceUri was non-empty (the 3-arg
            // method's own early return) — this is exactly the explicit-uri
            // (rejection-leg) case; the recombination leg never reaches here.
            checkCrossProjectContainment(derived, ownerType, repoRoot, allowCrossProject);
        }
        return derived;
    }

    /** Thrown by {@link #checkCrossProjectContainment}; maps to 400 like {@link DanglingEndpointException}. */
    public static final class CrossProjectSourceUriException extends IllegalArgumentException {
        private static final long serialVersionUID = 1L;

        CrossProjectSourceUriException(String message) {
            super(message);
        }
    }

    private static void checkCrossProjectContainment(
            String sourceUri, String ownerType, String repoRoot, boolean allowCrossProject) {
        if (sourceUri == null || sourceUri.isEmpty()) return;
        if (!"repo".equals(ownerType)) return;
        if (repoRoot == null || repoRoot.isEmpty()) return;

        java.net.URI uri;
        try {
            uri = java.net.URI.create(sourceUri);
        } catch (IllegalArgumentException e) {
            // Malformed URI is a different bug class; not this guard's job.
            return;
        }
        if (!"file".equals(uri.getScheme())) return;
        String rawPath = uri.getPath();
        if (rawPath == null || rawPath.isEmpty()) return;

        java.nio.file.Path filePath = java.nio.file.Paths.get(rawPath).normalize();
        java.nio.file.Path root = java.nio.file.Paths.get(repoRoot).normalize();
        if (filePath.startsWith(root)) return;

        if (allowCrossProject) {
            // nexus-e7cys: the override was actually EXERCISED (the check would
            // have failed without it) — log so the bypass leaves an audit trail,
            // matching the local arm's "never the right answer for normal
            // indexing" framing of the env-var escape hatch.
            log.warn("event=cross_project_source_uri_override_used repo_root={} source_uri={}",
                      repoRoot, sourceUri);
            return;
        }
        throw new CrossProjectSourceUriException(
            "cross-project source_uri rejected (nexus-3e4s/nexus-e7cys): "
            + "owner repo_root=" + repoRoot + " but source_uri=" + sourceUri
            + " normalizes to " + filePath + ", which is outside the owner's "
            + "repo_root. This is the signature of the contamination bug "
            + "class. Pass allow_cross_project=true to bypass for emergency "
            + "recovery.");
    }

    private String ownerRepoRoot(org.jooq.DSLContext ctx, String tenant, String ownerPrefix) {
        String root = ctx.select(CATALOG_OWNERS.REPO_ROOT).from(CATALOG_OWNERS)
                         .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                                .and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(ownerPrefix)))
                         .fetchOne(CATALOG_OWNERS.REPO_ROOT);
        return root != null ? root : "";
    }

    /**
     * Ensure the owner row at {@code ownerPrefix} exists, and return its
     * {@code repo_root} (nexus-0ehwe arbiter class).
     *
     * <p>Replaces a blind {@code INSERT ... ON CONFLICT (tenant_id, tumbler_prefix) DO
     * NOTHING} at both register sites. That insert named only the ADDRESS key, so it was
     * exposed to both of {@code catalog_owners}' other unique keys: an owner whose
     * {@code (name, owner_type)} already lives at a different prefix raised a raw 23505
     * that no arm caught (nexus-jq53b), and it is a documented TOCTOU guard that fires
     * under exactly the concurrency the register path sees (nexus-z3ssg).
     *
     * <p>Costs no extra round trip. The SELECT that decides whether the row exists is
     * the SAME one both callers already made for {@code repo_root} via
     * {@link #ownerRepoRoot}; {@code repo_root} is {@code NOT NULL DEFAULT ''}, so a
     * {@code null} here unambiguously means "no row at this address" rather than "row
     * with an empty root".
     */
    private static String ensureOwnerRow(DSLContext ctx, String tenant, String ownerPrefix,
                                         String ownerName, String ownerType) {
        String repoRoot = ctx.select(CATALOG_OWNERS.REPO_ROOT).from(CATALOG_OWNERS)
                             .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                                    .and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(ownerPrefix)))
                             .fetchOne(CATALOG_OWNERS.REPO_ROOT);
        if (repoRoot != null) return repoRoot;

        // Creating the row: its identity must not already belong to another address.
        guardOwnerIdentity(ctx, tenant, ownerPrefix, ownerName, ownerType, null);
        ctx.insertInto(CATALOG_OWNERS, CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX,
                       CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                       CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT,
                       CATALOG_OWNERS.HEAD_HASH, CATALOG_OWNERS.NEXT_SEQ)
           .values(tenant, ownerPrefix, ownerName, ownerType, null, null, "", null, 0L)
           .onConflict(CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX)
           .doNothing()
           .execute();
        return "";
    }

    /**
     * Outcome of a {@code registerDocument}/{@code registerDocumentMany} call
     * (nexus-vfef0): the assigned/matched {@code tumbler} plus whether THIS
     * call minted it. {@code created=false} covers every leg that hands back
     * a PRE-EXISTING row — an idempotency-leg hit (source_uri or file_path)
     * or an ON-CONFLICT race-loser (a concurrent first-put race winner beat
     * this call's INSERT) — so a caller's compensating rollback on a later
     * failure (e.g. the client's {@code rollback_minted_catalog_entry}) can
     * tell "I minted this, it's safe to delete on failure" from "this row
     * predates my call, deleting it would destroy someone else's document."
     * Before this record existed, the wire response carried no such signal
     * at all and every leg looked identical to a caller.
     *
     * <p><b>Batch intra-alias caveat</b> (see {@link #registerDocumentManyWithOutcome}):
     * when a batch call contains two entries that alias to the SAME newly-
     * minted tumbler (same source_uri, intra-batch dedup), BOTH entries'
     * outcomes report {@code created=true} for that one shared row — this
     * is correct for BATCH-LEVEL accounting only ("this call's INSERT
     * activity created N rows"). It is NOT safe to treat as a per-index
     * mint signal for INDEPENDENT per-entry delete-on-failure compensation:
     * a future caller that rolled back entry A's tumbler on A's own
     * failure, and separately rolled back entry B's (identical) tumbler on
     * B's own failure, would issue two deletes against one row — the
     * second a no-op at best, but the pattern is a double-delete bug
     * waiting to happen if the delete ever gains side effects keyed on
     * "did a row exist to delete." A per-entry rollback consumer must
     * dedup by tumbler across the batch first.
     */
    public record RegisterOutcome(String tumbler, boolean created) {}

    /**
     * Register a document, returning only the assigned/matched tumbler.
     *
     * <p>Thin wrapper over {@link #registerDocumentWithOutcome} for callers
     * that only need the tumbler (the majority of call sites). See that
     * method for the {@code created} signal (nexus-vfef0).
     */
    public String registerDocument(String tenant, String ownerPrefix, Map<String, Object> fields) {
        return registerDocumentWithOutcome(tenant, ownerPrefix, fields).tumbler();
    }

    /**
     * Register a document, returning both the assigned/matched tumbler and
     * whether THIS call minted it. See {@link RegisterOutcome} for the exact
     * {@code created} contract (nexus-vfef0).
     */
    public RegisterOutcome registerDocumentWithOutcome(String tenant, String ownerPrefix, Map<String, Object> fields) {
        return registerDocumentWithOutcome(tenant, ownerPrefix, fields, false);
    }

    /** As above; {@code bornOnly} (set by resolve_or_register alone, never by a request body) makes the flag one that only a NEW row takes. */
    public RegisterOutcome registerDocumentWithOutcome(String tenant, String ownerPrefix, Map<String, Object> request, boolean bornOnly) {
        if (TenantConstants.isWildcard(tenant)) {
            throw new IllegalArgumentException(
                "tenant '*' is a reserved sentinel and cannot own catalog entries");
        }
        // nexus-rfvyy.6.6: the request's own sensitivity flag, strictly and before any write: a non-boolean
        // value is a 400, never read as false. A re-registration of a LIVE row writes none of the request's
        // other fields, so the flag is raised on the matched row explicitly (raiseSensitivity), and a request
        // that carries no flag, or false, never lowers it.
        final boolean requestedSensitive = sensitiveFlag(request);
        final boolean raiseOnMatch = requestedSensitive && !bornOnly;   // resolve_or_register: only a NEW row takes the flag
        return UniqueRaceRetry.run("registerDocument", OWNER_NON_ARBITRATED, () ->
        tenantScope.withTenant(tenant, ctx -> {
            final Map<String, Object> fields = DocumentCollectionRef.normalize(ctx, tenant, request);   // RDR-229 P3.5a D1
            // Ensure owner row exists. Resolve-first (nexus-0ehwe arbiter class): the
            // blind DO-NOTHING upsert this replaces named only the address key and was
            // exposed to catalog_owners' other two. Same round-trip count — this SELECT
            // is the repo_root lookup that used to happen a few lines below.
            String ownerType = s(fields, "owner_type", "repo");
            String repoRoot = ensureOwnerRow(ctx, tenant, ownerPrefix,
                s(fields, "owner_name", ownerPrefix),
                ownerType);

            // Idempotency check BEFORE claiming a sequence number — avoids permanent seq gaps
            // on re-registration of existing documents.
            // Idempotency check: only match LIVE (non-tombstoned) docs.
            // A tombstoned source_uri re-registration allocates a NEW tumbler;
            // the trash entry is left untouched (users can restore or purge it separately).
            // nexus-e7cys: cross-project containment guard on an explicit source_uri;
            // allow_cross_project is the wire form of the client's
            // NEXUS_CATALOG_ALLOW_CROSS_PROJECT env-var escape hatch.
            String srcUri = deriveSourceUri(
                s(fields, "source_uri", ""),
                s(fields, "file_path", ""),
                repoRoot, ownerType, bool(fields, "allow_cross_project", false));
            if (!srcUri.isEmpty()) {
                var existing = ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
                                  .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                         .and(CATALOG_DOCUMENTS.SOURCE_URI.eq(srcUri))
                                         .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                                  .fetchOne();
                if (existing != null) {
                    if (raiseOnMatch) raiseSensitivity(ctx, tenant, List.of(existing.value1()), SENS_REASON_REGISTER_RAISE, gate3);
                    return new RegisterOutcome(existing.value1(), false);
                }
            }
            String filePath = s(fields, "file_path", "");
            if (!filePath.isEmpty()) {
                var existing = ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
                                  .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                         .and(CATALOG_DOCUMENTS.FILE_PATH.eq(filePath))
                                         .and(CATALOG_DOCUMENTS.TUMBLER.startsWith(ownerPrefix + "."))
                                         .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                                  .fetchOne();
                if (existing != null) {
                    if (raiseOnMatch) raiseSensitivity(ctx, tenant, List.of(existing.value1()), SENS_REASON_REGISTER_RAISE, gate3);
                    return new RegisterOutcome(existing.value1(), false);
                }
            }

            // nexus-rfvyy.6.4 (RDR-243): delete-then-re-index keeps the protection. The new tumbler takes the flag
            // from the most recent TOMBSTONED row of the same source_uri while that tombstone exists (purge-trash
            // removes it; the audited route can still clear the new row). A file_path-only registration has no
            // source_uri and no predecessor identity, so it inherits nothing.
            final Predecessor predecessor = srcUri.isEmpty() ? null : mostRecentTombstoned(ctx, tenant, srcUri);
            final boolean inherited = predecessor != null && predecessor.sensitive();
            final boolean newRowSensitive = requestedSensitive || inherited;

            // No existing document — atomically claim the next sequence number
            long seq = ctx.select(CATALOG_OWNERS.NEXT_SEQ).from(CATALOG_OWNERS)
                          .where(CATALOG_OWNERS.TENANT_ID.eq(tenant).and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(ownerPrefix)))
                          .forUpdate()
                          .fetchOne(CATALOG_OWNERS.NEXT_SEQ);

            // nexus-0ehwe: floor past a drifted counter instead of colliding.
            long claimed = claimNextSeq(ctx, tenant, ownerPrefix, seq);

            String tumbler = ownerPrefix + "." + claimed;

            // Insert document
            String metaJson = jsonOrNull(fields.get("meta"));
            int inserted = ctx.insertInto(CATALOG_DOCUMENTS,
                    CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.AUTHOR, CATALOG_DOCUMENTS.YEAR,
                    CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.CORPUS, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.CHUNK_COUNT,
                    CATALOG_DOCUMENTS.HEAD_HASH, CATALOG_DOCUMENTS.INDEXED_AT, F_DOC_META, CATALOG_DOCUMENTS.SOURCE_MTIME, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SOURCE_URI,
                    CATALOG_DOCUMENTS.BIB_YEAR, CATALOG_DOCUMENTS.BIB_AUTHORS, CATALOG_DOCUMENTS.BIB_VENUE, CATALOG_DOCUMENTS.BIB_CITATION_COUNT,
                    CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID, CATALOG_DOCUMENTS.BIB_OPENALEX_ID, CATALOG_DOCUMENTS.BIB_DOI, CATALOG_DOCUMENTS.BIB_ENRICHED_AT,
                    CATALOG_DOCUMENTS.SENSITIVE)
               .values(tenant, tumbler,
                       s(fields, "title", ""),
                       nne(s(fields, "author", null)),
                       ni(i(fields,"year"), 0),
                       nne(s(fields,"content_type", "")),
                       nne(s(fields,"file_path", "")),
                       nne(s(fields,"corpus", "")),
                       DocumentCollectionRef.idOf(ctx, tenant, fields),
                       ni(i(fields,"chunk_count"), 0),
                       nne(s(fields,"head_hash", "")),
                       tsOrNull(s(fields,"indexed_at", "")),
                       jsonbVal(metaJson),
                       nd(dbl(fields,"source_mtime")),
                       nne(s(fields,"alias_of", "")),
                       srcUri,
                       ni(i(fields,"bib_year"), 0),
                       nne(s(fields,"bib_authors", "")),
                       nne(s(fields,"bib_venue", "")),
                       ni(i(fields,"bib_citation_count"), 0),
                       nne(s(fields,"bib_semantic_scholar_id", "")),
                       nne(s(fields,"bib_openalex_id", "")),
                       nne(s(fields,"bib_doi", "")),
                       tsOrNull(s(fields,"bib_enriched_at", "")),
                       newRowSensitive)
               // nexus-78n33: TOCTOU backstop. Two concurrent registrations of
               // the same NEW source_uri can both pass the idempotency SELECT
               // above (READ COMMITTED); the partial unique index
               // ux_catalog_documents_live_source_uri (catalog-016) makes the
               // loser's INSERT a no-op instead of a duplicate. The loser then
               // returns the winner's tumbler below. The already-claimed seq
               // is burned — an accepted, race-only gap (the common
               // re-registration path still returns before claiming).
               .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.SOURCE_URI)
               .where(CATALOG_DOCUMENTS.DELETED_AT.isNull()
                      .and(CATALOG_DOCUMENTS.SOURCE_URI.ne("")))
               .doNothing()
               .execute();
            // (jOOQ execute() returns the affected rowcount; DO NOTHING on a
            // lost race yields 0. Only non-empty source_uri rows can engage
            // the partial-index arbiter, so inserted==0 implies srcUri set.)
            if (inserted == 0) {
                // Our INSERT was the conflict loser — hand back the winner.
                // Review (78n33): if the winner has ALSO vanished by now (a
                // concurrent tombstone in the microsecond gap between our
                // no-op'd INSERT and this SELECT), returning our own tumbler
                // would fabricate a document that was never persisted — the
                // silent-fallback class. FAIL LOUD instead; the caller
                // retries into a now-clear registration.
                var winner = ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
                                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                       .and(CATALOG_DOCUMENTS.SOURCE_URI.eq(srcUri))
                                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                                .fetchOne();
                if (winner == null) {
                    throw new IllegalStateException(
                        "registerDocument race lost for source_uri=" + srcUri
                        + " but no live winner exists (concurrent tombstone?) — "
                        + "refusing to return a never-persisted tumbler; retry");
                }
                log.info("event=register_document_race_lost tenant={} source_uri={} winner={}",
                    tenant, srcUri, winner.value1());
                // The winner is a live row we did not write: a flagged request still raises it.
                if (raiseOnMatch) raiseSensitivity(ctx, tenant, List.of(winner.value1()), SENS_REASON_REGISTER_RAISE, gate3);
                return new RegisterOutcome(winner.value1(), false);
            }
            // nexus-rfvyy.6.23 (Sam 2026-11-05): a fresh row born flagged is audited too, so a later clear shows
            // the set that preceded it. One row either way (the flag changes once): the inheritance names its
            // predecessor when there is one (it takes precedence, as for upsert and import), else the request
            // is the reason. Actor 'engine': this repository call has no caller principal in scope (see
            // SENS_ACTOR_ENGINE).
            if (inherited) {
                recordSensitivityChange(ctx, tenant, tumbler, false, true,
                    SENS_REASON_REGISTER_INHERIT + " predecessor=" + predecessor.tumbler());
            } else if (requestedSensitive) {
                recordSensitivityChange(ctx, tenant, tumbler, false, true, SENS_REASON_REGISTER_SET);
            }
            return new RegisterOutcome(tumbler, true);
        }));
    }

    /**
     * Batch variant of {@link #registerDocument} (nexus-9dvqy, duoak.11 sink #2).
     *
     * <p>Registers N documents under one owner in a SINGLE transaction, returning
     * their tumblers in INPUT ORDER. The per-doc {@code registerDocument} path pays
     * one {@code SELECT next_seq FOR UPDATE} owner-row lock per call — 2,133 serial
     * WAN round-trips on a --force index (333s / 16% of the duoak.11 gate wall), all
     * queued on the SAME owner lock (so client concurrency cannot help). This claims
     * the whole contiguous sequence block under ONE lock acquisition and inserts all
     * new rows in one multi-row INSERT.
     *
     * <p>Idempotency matches the single-doc path exactly: a doc whose {@code source_uri}
     * (then {@code file_path}) already maps to a LIVE (non-tombstoned) document returns
     * that existing tumbler and does NOT consume a sequence number — so a re-registration
     * leaves no seq gap. Only genuinely-new docs draw from the claimed block.
     *
     * <p>Caller (the HTTP handler) caps the batch under the PostgreSQL 32767 bind-param
     * ceiling; with ~24 columns per row the safe cap is 1000 rows (24000 params).
     *
     * <p>Thin wrapper over {@link #registerDocumentManyWithOutcome} for
     * callers that only need tumblers. See that method for the per-entry
     * {@code created} signal (nexus-vfef0).
     */
    public java.util.List<String> registerDocumentMany(
            String tenant, String ownerPrefix, java.util.List<java.util.Map<String, Object>> docs) {
        return registerDocumentManyWithOutcome(tenant, ownerPrefix, docs).stream()
            .map(RegisterOutcome::tumbler)
            .toList();
    }

    /**
     * Batch-register, returning per-entry {@link RegisterOutcome} (tumbler +
     * {@code created}) aligned 1:1 with {@code docs} (nexus-vfef0). An entry
     * resolved via the pre-batch idempotency lookup, or an ON-CONFLICT
     * cross-transaction race loser, reports {@code created=false} — the row
     * predates this call (or was minted by a concurrent winner). An entry
     * whose own INSERT landed reports {@code true}. An intra-batch alias of
     * another NEW entry in the SAME call (two docs sharing one source_uri)
     * MIRRORS whichever outcome its first occurrence resolved to — usually
     * {@code true} (the shared row's INSERT landed), {@code false} only if
     * that first occurrence itself lost a cross-transaction race. See the
     * batch intra-alias caveat on {@link RegisterOutcome} before treating
     * this per-entry flag as a per-index rollback signal: two aliased
     * entries reporting {@code created=true} for the SAME tumbler is
     * correct for batch-level accounting but is not two independent mints.
     */
    public java.util.List<RegisterOutcome> registerDocumentManyWithOutcome(
            String tenant, String ownerPrefix, java.util.List<java.util.Map<String, Object>> requested) {
        if (TenantConstants.isWildcard(tenant)) {
            throw new IllegalArgumentException(
                "tenant '*' is a reserved sentinel and cannot own catalog entries");
        }
        if (requested == null || requested.isEmpty()) {
            return java.util.List.of();
        }
        return UniqueRaceRetry.run("registerDocumentMany", OWNER_NON_ARBITRATED, () ->
        tenantScope.withTenant(tenant, ctx -> {
            final java.util.List<java.util.Map<String, Object>> docs = DocumentCollectionRef.normalizeAll(ctx, tenant, requested);   // RDR-229 P3.5a D1
            // nexus-oub13: per-step wall timing — the live duoak.11 re-gate
            // measured ~38s/page client-side with no way to tell which step
            // (or whether the server at all) was the sink. One structured
            // line per page; negligible overhead at page granularity.
            long tStart = System.nanoTime();
            // Ensure owner row exists — once. Resolve-first, same as the single-doc
            // path (nexus-0ehwe arbiter class); this is also the repo_root lookup.
            // One owner_type for the whole batch — the owner row is ensured ONCE
            // from docs[0], so a per-doc re-read below could silently diverge from
            // the owner's registered type if a caller ever sent mixed values
            // (review 2026-08-01 finding on nexus-e7cys's batch guard).
            String batchOwnerType = s(docs.get(0), "owner_type", "repo");
            String repoRoot = ensureOwnerRow(ctx, tenant, ownerPrefix,
                s(docs.get(0), "owner_name", ownerPrefix),
                batchOwnerType);
            long tOwner = System.nanoTime();

            // Batch idempotency: fetch existing LIVE docs for every source_uri and
            // file_path in the batch in ONE query per direction, then join locally.
            // nexus-78n33: source_uri is DERIVED (RDR-096, file_path anchored on
            // the owner's repo_root) when the caller sent none — see
            // deriveSourceUri. The derived value is used for lookup, insert,
            // and race patching alike.
            String[] uriOf = new String[docs.size()];
            java.util.List<String> srcUris = new java.util.ArrayList<>();
            java.util.List<String> filePaths = new java.util.ArrayList<>();
            for (int i = 0; i < docs.size(); i++) {
                var d = docs.get(i);
                // nexus-e7cys: per-doc containment guard, same as the single-doc path.
                uriOf[i] = deriveSourceUri(
                    s(d, "source_uri", ""), s(d, "file_path", ""), repoRoot,
                    batchOwnerType, bool(d, "allow_cross_project", false));
                if (!uriOf[i].isEmpty()) srcUris.add(uriOf[i]);
                String fp = s(d, "file_path", "");
                if (!fp.isEmpty()) filePaths.add(fp);
            }
            java.util.Map<String, String> tumblerBySrcUri = new java.util.HashMap<>();
            if (!srcUris.isEmpty()) {
                ctx.select(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.TUMBLER)
                   .from(CATALOG_DOCUMENTS)
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.SOURCE_URI.in(srcUris))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                   .fetch()
                   .forEach(r -> tumblerBySrcUri.putIfAbsent(r.value1(), r.value2()));
            }
            java.util.Map<String, String> tumblerByFilePath = new java.util.HashMap<>();
            if (!filePaths.isEmpty()) {
                ctx.select(CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.TUMBLER)
                   .from(CATALOG_DOCUMENTS)
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.FILE_PATH.in(filePaths))
                          .and(CATALOG_DOCUMENTS.TUMBLER.startsWith(ownerPrefix + "."))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                   .fetch()
                   .forEach(r -> tumblerByFilePath.putIfAbsent(r.value1(), r.value2()));
            }

            long tLookup = System.nanoTime();

            // Resolve each doc to an existing tumbler or mark it NEW (input order).
            // (In-memory joins; timed into resolve_ms so the warm-rerun case
            // doesn't mislabel this as seq-update time — review M-1.)
            String[] out = new String[docs.size()];
            // nexus-vfef0: per-entry created flag, aligned with out[]. Default
            // false covers the pre-batch idempotency hit (existing != null,
            // just below) with no further action needed.
            boolean[] created = new boolean[docs.size()];
            java.util.List<Integer> newIdx = new java.util.ArrayList<>();
            // nexus-78n33: intra-batch source_uri dedup. Two NEW docs in the
            // SAME batch sharing a source_uri would otherwise both be
            // assigned tumblers, and the catalog-016 partial unique index
            // would drop the second row's INSERT (ON CONFLICT DO NOTHING) —
            // returning a tumbler that points at no document. First
            // occurrence wins; later duplicates alias to its tumbler.
            java.util.Map<String, Integer> firstNewBySrcUri = new java.util.HashMap<>();
            java.util.Map<Integer, Integer> aliasOfIdx = new java.util.HashMap<>();
            // nexus-rfvyy.6.4 (RDR-243): the sensitivity flag each entry asks for. An intra-batch alias folds its
            // request into the entry that actually inserts the row (the flag is an OR over everything that names
            // the document); an entry that resolves to a LIVE row raises that row instead (raiseTargets, below).
            final boolean[] wantsSensitive = new boolean[docs.size()];
            for (int i = 0; i < docs.size(); i++) wantsSensitive[i] = sensitiveFlag(docs.get(i));
            java.util.Set<String> raiseTargets = new java.util.LinkedHashSet<>();
            for (int i = 0; i < docs.size(); i++) {
                var d = docs.get(i);
                String su = uriOf[i];
                String fp = s(d, "file_path", "");
                String existing = null;
                if (!su.isEmpty()) existing = tumblerBySrcUri.get(su);
                if (existing == null && !fp.isEmpty()) existing = tumblerByFilePath.get(fp);
                if (existing != null) {
                    out[i] = existing;
                    if (wantsSensitive[i]) raiseTargets.add(existing);
                } else if (!su.isEmpty() && firstNewBySrcUri.containsKey(su)) {
                    int first = firstNewBySrcUri.get(su);
                    aliasOfIdx.put(i, first);
                    if (wantsSensitive[i]) wantsSensitive[first] = true;
                } else {
                    if (!su.isEmpty()) firstNewBySrcUri.put(su, i);
                    newIdx.add(i);
                }
            }

            long tResolve = System.nanoTime();
            long tClaim = tResolve;
            long tInsert = tResolve;
            if (!newIdx.isEmpty()) {
                // Claim a contiguous seq block under ONE FOR UPDATE lock.
                long seq = ctx.select(CATALOG_OWNERS.NEXT_SEQ).from(CATALOG_OWNERS)
                              .where(CATALOG_OWNERS.TENANT_ID.eq(tenant).and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(ownerPrefix)))
                              .forUpdate()
                              .fetchOne(CATALOG_OWNERS.NEXT_SEQ);
                tClaim = System.nanoTime();
                // nexus-0ehwe, SECOND claim site: floor the cursor past a
                // drifted counter exactly as the single-doc path does, or a
                // batch into a wedged owner collides on (tenant_id, tumbler)
                // with no ON CONFLICT arm and 409s the whole batch.
                long cursor = Math.max(seq, highestChildSeq(ctx, tenant, ownerPrefix));
                if (cursor != seq) {
                    log.warn("event=next_seq_drift_healed_batch tenant={} owner={} next_seq={} floored_to={}",
                        tenant, ownerPrefix, seq, cursor);
                }

                // nexus-rfvyy.6.4 (RDR-243): delete-then-re-index keeps the protection. ONE query over the new
                // entries' source URIs finds each URI's most recent TOMBSTONED row; a sensitive one makes the
                // new row sensitive (and is audited below, naming the predecessor, once the row is known to
                // be ours).
                java.util.Map<String, Predecessor> predecessorOf = mostRecentTombstonedMany(
                    ctx, tenant, newIdx.stream().map(ix -> uriOf[ix]).filter(u -> !u.isEmpty()).distinct().toList());
                java.util.Map<Integer, Predecessor> inheritedBy = new java.util.HashMap<>();

                // RDR-229 P3.1: a collection with no registry row is refused (typed, 422) before the INSERT is built.
                final Map<String, Long> collectionIds = new HashMap<>();
                var insert = ctx.insertInto(CATALOG_DOCUMENTS,
                        CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.AUTHOR, CATALOG_DOCUMENTS.YEAR,
                        CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.CORPUS, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.CHUNK_COUNT,
                        CATALOG_DOCUMENTS.HEAD_HASH, CATALOG_DOCUMENTS.INDEXED_AT, F_DOC_META, CATALOG_DOCUMENTS.SOURCE_MTIME, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SOURCE_URI,
                        CATALOG_DOCUMENTS.BIB_YEAR, CATALOG_DOCUMENTS.BIB_AUTHORS, CATALOG_DOCUMENTS.BIB_VENUE, CATALOG_DOCUMENTS.BIB_CITATION_COUNT,
                        CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID, CATALOG_DOCUMENTS.BIB_OPENALEX_ID, CATALOG_DOCUMENTS.BIB_DOI, CATALOG_DOCUMENTS.BIB_ENRICHED_AT,
                        CATALOG_DOCUMENTS.SENSITIVE);
                for (int idx : newIdx) {
                    var fields = docs.get(idx);
                    cursor += 1;
                    String tumbler = ownerPrefix + "." + cursor;
                    out[idx] = tumbler;
                    Predecessor pred = uriOf[idx].isEmpty() ? null : predecessorOf.get(uriOf[idx]);
                    boolean rowSensitive = wantsSensitive[idx] || (pred != null && pred.sensitive());
                    if (pred != null && pred.sensitive()) inheritedBy.put(idx, pred);
                    // Tentative: this row's own INSERT is about to run. Only
                    // non-empty source_uri rows can lose the cross-transaction
                    // race below (see the TOCTOU backstop comment ahead), so
                    // this is already final truth for every empty-source_uri
                    // NEW row.
                    created[idx] = true;
                    String metaJson = jsonOrNull(fields.get("meta"));
                    insert = insert.values(tenant, tumbler,
                            s(fields, "title", ""),
                            nne(s(fields, "author", null)),
                            ni(i(fields, "year"), 0),
                            nne(s(fields, "content_type", "")),
                            nne(s(fields, "file_path", "")),
                            nne(s(fields, "corpus", "")),
                            DocumentCollectionRef.idOf(ctx, tenant, fields, collectionIds),
                            ni(i(fields, "chunk_count"), 0),
                            nne(s(fields, "head_hash", "")),
                            tsOrNull(s(fields, "indexed_at", "")),
                            jsonbVal(metaJson),
                            nd(dbl(fields, "source_mtime")),
                            nne(s(fields, "alias_of", "")),
                            uriOf[idx],
                            ni(i(fields, "bib_year"), 0),
                            nne(s(fields, "bib_authors", "")),
                            nne(s(fields, "bib_venue", "")),
                            ni(i(fields, "bib_citation_count"), 0),
                            nne(s(fields, "bib_semantic_scholar_id", "")),
                            nne(s(fields, "bib_openalex_id", "")),
                            nne(s(fields, "bib_doi", "")),
                            tsOrNull(s(fields, "bib_enriched_at", "")),
                            rowSensitive);
                }
                // nexus-78n33: same TOCTOU backstop as the single-doc path —
                // a row whose source_uri was registered by a CONCURRENT
                // transaction between our lookup and this INSERT becomes a
                // no-op against the catalog-016 partial unique index instead
                // of a duplicate. Detected below by rowcount; the affected
                // out[] slots are patched to the winners' tumblers.
                int inserted = insert
                    .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.SOURCE_URI)
                    .where(CATALOG_DOCUMENTS.DELETED_AT.isNull()
                           .and(CATALOG_DOCUMENTS.SOURCE_URI.ne("")))
                    .doNothing()
                    .execute();
                tInsert = System.nanoTime();

                // Advance next_seq by exactly the number of new docs claimed.
                // (Race-dropped rows still consume their seq — an accepted,
                // race-only gap; the block was claimed under FOR UPDATE.)
                ctx.update(CATALOG_OWNERS)
                   .set(CATALOG_OWNERS.NEXT_SEQ, cursor)
                   .where(CATALOG_OWNERS.TENANT_ID.eq(tenant).and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(ownerPrefix)))
                   .execute();

                if (inserted < newIdx.size()) {
                    // At least one row lost the cross-transaction race: its
                    // assigned tumbler points at no document. Re-resolve every
                    // uri-bearing NEW row; winners overwrite (a non-conflicted
                    // row re-resolves to its own fresh tumbler — harmless).
                    log.info("event=register_many_race_lost tenant={} owner={} dropped={}",
                        tenant, ownerPrefix, newIdx.size() - inserted);
                    java.util.Map<String, String> winners = new java.util.HashMap<>();
                    if (!firstNewBySrcUri.isEmpty()) {
                        ctx.select(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.TUMBLER)
                           .from(CATALOG_DOCUMENTS)
                           .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                  .and(CATALOG_DOCUMENTS.SOURCE_URI.in(firstNewBySrcUri.keySet()))
                                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                           .fetch()
                           .forEach(r -> winners.put(r.value1(), r.value2()));
                    }
                    for (var e : firstNewBySrcUri.entrySet()) {
                        String winner = winners.get(e.getKey());
                        if (winner == null) {
                            // Our own inserted rows are visible to this
                            // same-transaction SELECT, so a missing uri means
                            // BOTH our row was conflict-dropped AND the winner
                            // has since been tombstoned. Returning the
                            // pre-assigned (never-persisted) tumbler would be
                            // the silent-fallback class — FAIL LOUD (review
                            // 78n33); the batch retries into a clear state.
                            throw new IllegalStateException(
                                "registerDocumentMany race lost for source_uri=" + e.getKey()
                                + " but no live winner exists (concurrent tombstone?) — "
                                + "refusing to return a never-persisted tumbler; retry");
                        }
                        int idx = e.getValue();
                        // nexus-vfef0: out[idx] still holds THIS call's
                        // pre-assigned tumbler at this point. If the re-
                        // resolved winner differs, our own INSERT lost the
                        // cross-transaction race — the row belongs to a
                        // concurrent caller, not us.
                        if (!winner.equals(out[idx])) {
                            created[idx] = false;
                            // The winner is a live row we did not write: a flagged request still raises it.
                            if (wantsSensitive[idx]) raiseTargets.add(winner);
                        }
                        out[idx] = winner;
                    }
                }
                // nexus-rfvyy.6.4: a row that inherited the flag from its tombstoned predecessor is audited,
                // naming the predecessor, once the row is known to be OURS (a race loser inserted nothing).
                for (var e : inheritedBy.entrySet()) {
                    if (created[e.getKey()]) {
                        recordSensitivityChange(ctx, tenant, out[e.getKey()], false, true,
                            SENS_REASON_REGISTER_INHERIT + " predecessor=" + e.getValue().tumbler());
                    }
                }
                // nexus-rfvyy.6.23: a row born flagged by its request is audited as register_set (one row per row;
                // a row that also inherited was audited as the inheritance above, which takes precedence).
                for (int idx : newIdx) {
                    if (created[idx] && wantsSensitive[idx] && !inheritedBy.containsKey(idx)) {
                        recordSensitivityChange(ctx, tenant, out[idx], false, true, SENS_REASON_REGISTER_SET);
                    }
                }
            }
            // nexus-rfvyy.6.4: raise every live row a flagged request named (UPDATE ... WHERE NOT sensitive, one
            // statement, one audit row per row actually raised).
            raiseSensitivity(ctx, tenant, raiseTargets, SENS_REASON_REGISTER_RAISE, gate3);
            // Fill intra-batch aliases from their winning row's final tumbler
            // and created flag (nexus-vfef0): an alias never ran its own
            // INSERT, so its created status mirrors whichever outcome the
            // first occurrence in this batch resolved to.
            for (var e : aliasOfIdx.entrySet()) {
                out[e.getKey()] = out[e.getValue()];
                created[e.getKey()] = created[e.getValue()];
            }
            long tEnd = System.nanoTime();
            log.info("event=register_many_timing tenant={} owner={} docs={} new={} "
                    + "owner_upsert_ms={} lookup_ms={} resolve_ms={} claim_ms={} "
                    + "insert_ms={} seq_update_ms={} total_ms={}",
                tenant, ownerPrefix, docs.size(), newIdx.size(),
                (tOwner - tStart) / 1_000_000,
                (tLookup - tOwner) / 1_000_000,
                (tResolve - tLookup) / 1_000_000,
                (tClaim - tResolve) / 1_000_000,
                (tInsert - tClaim) / 1_000_000,
                (tEnd - tInsert) / 1_000_000,
                (tEnd - tStart) / 1_000_000);

            var result = new java.util.ArrayList<RegisterOutcome>(docs.size());
            for (int i = 0; i < docs.size(); i++) {
                result.add(new RegisterOutcome(out[i], created[i]));
            }
            return result;
        }));
    }

    /** Fetch a document by tumbler. Returns null if not found. */
    public Map<String, Object> getDocument(String tenant, String tumbler) {
        return getDocument(tenant, tumbler, false);
    }

    /**
     * Maximum {@code alias_of} hops before {@link #resolveAliasTarget} gives up
     * (nexus-ekaxn; matches the local {@code resolve_alias(max_hops=16)} the
     * service client declared and never implemented).
     */
    private static final int MAX_ALIAS_HOPS = 16;

    /**
     * Fetch a document by tumbler, optionally following the {@code alias_of}
     * chain to its canonical target (nexus-ekaxn).
     *
     * <p>{@code followAlias=false} is the DEFAULT and is byte-for-byte the
     * pre-fix behaviour, so a client that sends no {@code follow_alias} param
     * sees exactly what it saw before.
     *
     * @param followAlias when true, hop {@code alias_of} up to
     *                    {@value #MAX_ALIAS_HOPS} times, stopping early on a
     *                    cycle or a pointer that resolves to nothing.
     */
    public Map<String, Object> getDocument(String tenant, String tumbler, boolean followAlias) {
        return tenantScope.withTenant(tenant, ctx -> {
            String target = followAlias ? resolveAliasTarget(ctx, tenant, tumbler) : tumbler;
            var r = ctx.select(documentFields(gate3))
                       .from(CATALOG_DOCUMENTS)
                       .where(CATALOG_DOCUMENTS.TUMBLER.eq(target).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                       .fetchOne();
            return r != null ? docRowFromRecord(r.intoMap()) : null;
        });
    }

    /**
     * Highest child sequence actually in use under *ownerPrefix*, INCLUDING
     * tombstoned rows (nexus-0ehwe).
     *
     * <p>Tombstones matter: the only unique key on {@code catalog_documents} is
     * {@code (tenant_id, tumbler)}, and it does NOT exclude soft-deleted rows —
     * unlike the partial {@code source_uri} index. So a tumbler belonging to a
     * deleted document is still taken, and an allocator that ignores tombstones
     * will hand it out again and collide.
     *
     * <p>Returns 0 when the owner has no numeric children, which makes the
     * caller's {@code max(next_seq, high_water) + 1} degrade to plain
     * {@code next_seq + 1}.
     */
    static long highestChildSeq(DSLContext ctx, String tenant, String ownerPrefix) {
        // TOMBSTONE-EXEMPT (nexus-mqd6t): tumbler allocator -- the tumbler PK
        // does not exclude tombstones, and filtering would re-issue an
        // already-taken child sequence number to a NEW document. See
        // TombstoneFilterGateTest.TOMBSTONE_EXEMPT.
        // tumbler is "<prefix>.<n>"; the child segment starts one char past the dot.
        // nexus-zrcj7: retired the two raw-template DSL.field/DSL.condition
        // "substring(tumbler FROM {0})" calls onto typed DSL --
        // Field.substring(int) (jOOQ core, renders identically to Postgres's
        // substring(field, pos)), .cast(Long.class), and .likeRegex(...)
        // (renders to Postgres's `~` operator -- confirmed via Context7,
        // jOOQ 3.21 manual's like-regex-predicate dialect table). The CAST
        // only ever runs over rows the WHERE clause's likeRegex has already
        // confirmed are all-digits, exactly as before.
        int childStart = ownerPrefix.length() + 2;
        Field<String> childSegment = CATALOG_DOCUMENTS.TUMBLER.substring(childStart);
        Field<Long> childSeq = childSegment.cast(Long.class);
        Long max = ctx.select(DSL.coalesce(DSL.max(childSeq), 0L))
               .from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                      .and(CATALOG_DOCUMENTS.TUMBLER.like(ownerPrefix + ".%"))
                      // digits only — a deeper address like "1.2.3" is not a child seq
                      .and(childSegment.likeRegex("^[0-9]+$")))
               .fetchOne(0, Long.class);
        return max == null ? 0L : max;
    }

    /**
     * Claim the next tumbler sequence for *ownerPrefix*, self-healing past a
     * drifted counter (nexus-0ehwe items 1 + 2).
     *
     * <p>THE WEDGE THIS REMOVES. {@code registerDocument} used to claim
     * {@code next_seq} and insert; the INSERT's only ON CONFLICT arbiter is
     * {@code (tenant_id, source_uri)}, so a {@code (tenant_id, tumbler)}
     * collision had no arm and escaped as a bare {@code 409 integrity
     * constraint violation}. The {@code next_seq} increment shared the failing
     * transaction and rolled back WITH it, so the allocator never advanced:
     * one drifted owner was a PERMANENT, TOTAL outage for that owner, and retry
     * could never clear it (nexus-pbawi fixed one owner by hand).
     *
     * <p>Rather than catch the collision and retry, this prevents it: the claim
     * is {@code max(next_seq, highest_child_seq) + 1}, so a counter that has
     * fallen behind its own children is floored on the FIRST attempt. Monotonic
     * by construction — it can only raise, and can never re-issue a tumbler —
     * which is the same guarantee {@code EX_OWN_SEQ_GREATEST} gives the ETL
     * import path.
     *
     * <p>Runs inside the caller's {@code SELECT ... FOR UPDATE} on the owner
     * row, so two concurrent registrations cannot both claim the same value.
     */
    private static long claimNextSeq(DSLContext ctx, String tenant, String ownerPrefix, long nextSeq) {
        long highWater = highestChildSeq(ctx, tenant, ownerPrefix);
        long claim = Math.max(nextSeq, highWater) + 1;
        if (claim != nextSeq + 1) {
            log.warn("event=next_seq_drift_healed tenant={} owner={} next_seq={} high_water={} claimed={}",
                tenant, ownerPrefix, nextSeq, highWater, claim);
        }
        ctx.update(CATALOG_OWNERS)
           .set(CATALOG_OWNERS.NEXT_SEQ, claim)
           .where(CATALOG_OWNERS.TENANT_ID.eq(tenant).and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(ownerPrefix)))
           .execute();
        return claim;
    }

    /**
     * One-shot sweep: floor {@code next_seq} for EVERY owner in *tenant* to at least its
     * own high-water mark (nexus-0ehwe item 5).
     *
     * <p><strong>Why this exists on top of the claim-time self-heal.</strong>
     * {@link #claimNextSeq} floors a drifted owner the moment it is next WRITTEN to — but
     * an owner that is never registered into again stays drifted forever, invisibly. The
     * doctor check ({@code _check_next_seq_drift} in {@code src/nexus/health.py}) can only
     * ever REPORT that; nothing converged it. This sweep is the converge verb: same floor
     * primitive ({@code max(next_seq, high_water)}, monotonic, tombstone-inclusive,
     * matching {@code EX_OWN_SEQ_GREATEST}'s guarantee on the ETL path), applied to every
     * owner in one pass, reporting exactly which owners were actually below their
     * high-water mark — so the blast radius of a drift incident is KNOWN rather than
     * guessed (nexus-pbawi's owner 1.12 was found only because an operator happened to
     * suspect it).
     *
     * <p><strong>Concurrency.</strong> The owner list is read in one transaction, then each
     * owner is probed and floored in its OWN short transaction under {@code SELECT ... FOR
     * UPDATE} on that owner's row (the same locking discipline as the registration claim
     * path), so the lock never accumulates across the sweep and a live
     * {@code registerDocument} blocked on that row waits out one single-owner probe+floor,
     * not the remainder of the sweep. The floor
     * itself is the atomic {@code UPDATE ... SET next_seq = GREATEST(next_seq, ?) WHERE
     * next_seq < ?}: PostgreSQL evaluates both against the row's value AT UPDATE TIME, so a
     * concurrent {@link #claimNextSeq} that has already advanced {@code next_seq} past the
     * computed high-water mark makes this a no-op rather than a regression — monotonic,
     * can-only-raise. Atomicity ACROSS owners is deliberately not provided: each owner's
     * floor is independently idempotent, and a sweep interrupted midway simply leaves the
     * owners it already reached healed.
     *
     * @return {@code {"checked": int, "healed": int, "owners": [{"tumbler_prefix",
     *         "next_seq", "high_water", "floored_to"}, ...]}} — {@code owners} lists ONLY
     *         the owners that were actually drifted (and successfully floored);
     *         {@code checked} counts owners actually examined (one deleted between the
     *         list and its probe is skipped and not counted).
     *
     * <p>nexus-cw262 audit: this sweep queries {@code CATALOG_OWNERS.TUMBLER_PREFIX}
     * directly (not via {@link #listOwners(String)} / {@link #ownersByType}), so it is
     * unaffected by those methods' new default deactivated-owner exclusion and
     * deliberately continues to cover EVERY owner regardless of {@code
     * deactivated_at}. next_seq drift-floor repair is orthogonal to owner
     * liveness/visibility — a deactivated owner can still receive late-arriving
     * writes via an explicit tumbler_prefix (e.g. ETL replay), and floor convergence
     * is monotonic/idempotent either way, so excluding deactivated owners here would
     * only reintroduce the exact invisible-drift failure mode this sweep exists to
     * close, for no offsetting benefit.
     */
    public Map<String, Object> sweepNextSeqDrift(String tenant) {
        List<String> prefixes = tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX)
               .from(CATALOG_OWNERS)
               .where(CATALOG_OWNERS.TENANT_ID.eq(tenant))
               .fetch(CATALOG_OWNERS.TUMBLER_PREFIX));

        int checked = 0;
        List<Map<String, Object>> healed = new ArrayList<>();
        for (String prefix : prefixes) {
            Map<String, Object> h = tenantScope.withTenant(tenant,
                ctx -> sweepOneOwner(ctx, tenant, prefix));
            if (h == null) continue;   // deleted between the list and its probe — not examined
            checked++;
            if (!h.isEmpty()) healed.add(h);
        }

        log.info("event=next_seq_drift_sweep_summary tenant={} checked={} healed={}",
            tenant, checked, healed.size());
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("checked", checked);
        result.put("healed", healed.size());
        result.put("owners", healed);
        return result;
    }

    /**
     * Probe ONE owner and floor it if drifted, inside the caller's (short) transaction.
     * Returns {@code null} if the owner vanished since it was listed, an empty map if it
     * was examined and healthy (or lost the floor race to a concurrent claim — no longer
     * drifted either way), or the healed-owner report row.
     */
    private static Map<String, Object> sweepOneOwner(DSLContext ctx, String tenant, String prefix) {
        // FOR UPDATE before computing high water — the same locking discipline as
        // registerDocument's claim path, so a concurrent registration cannot land a new
        // child between the high-water scan and the floor and leave the report stale.
        Long beforeSeq = ctx.select(CATALOG_OWNERS.NEXT_SEQ).from(CATALOG_OWNERS)
                             .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                                    .and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(prefix)))
                             .forUpdate()
                             .fetchOne(CATALOG_OWNERS.NEXT_SEQ);
        if (beforeSeq == null) return null;

        long highWater = highestChildSeq(ctx, tenant, prefix);
        if (!NextSeqDriftReads.drifted(beforeSeq, highWater)) return Map.of();   // healthy: not drifted (the predicate GET /owners/next_seq_drift reads)

        int updated = ctx.update(CATALOG_OWNERS)
            .set(CATALOG_OWNERS.NEXT_SEQ, DSL.greatest(CATALOG_OWNERS.NEXT_SEQ, DSL.val(highWater)))
            .where(CATALOG_OWNERS.TENANT_ID.eq(tenant)
                   .and(CATALOG_OWNERS.TUMBLER_PREFIX.eq(prefix))
                   .and(CATALOG_OWNERS.NEXT_SEQ.lt(highWater)))
            .execute();
        if (updated == 0) return Map.of();   // lost the race to a concurrent claim

        log.warn("event=next_seq_drift_healed_sweep tenant={} owner={} next_seq={} high_water={} floored_to={}",
            tenant, prefix, beforeSeq, highWater, highWater);
        Map<String, Object> h = new LinkedHashMap<>();
        h.put("tumbler_prefix", prefix);
        h.put("next_seq", beforeSeq);
        h.put("high_water", highWater);
        h.put("floored_to", highWater);
        return h;
    }

    /**
     * Walk {@code alias_of} from *tumbler* to the canonical document tumbler
     * (nexus-ekaxn). Bounded at {@value #MAX_ALIAS_HOPS} hops and cycle-safe
     * (a visited set, so A→B→A terminates on the row it started from rather
     * than spinning).
     *
     * <p>Fail-SOFT by construction, and deliberately so: a pointer that names a
     * missing or tombstoned row resolves to the LAST live row on the chain, not
     * to null. Returning null would turn "this alias is stale" into "this
     * document does not exist" for every caller — a strictly worse answer than
     * the alias row itself, which is what the pre-fix behaviour already gave.
     *
     * @return the canonical tumbler, or *tumbler* itself when it is not an alias
     */
    private static String resolveAliasTarget(DSLContext ctx, String tenant, String tumbler) {
        String current = tumbler;
        Set<String> seen = new LinkedHashSet<>();
        seen.add(current);
        for (int hop = 0; hop < MAX_ALIAS_HOPS; hop++) {
            String next = ctx.select(CATALOG_DOCUMENTS.ALIAS_OF)
                             .from(CATALOG_DOCUMENTS)
                             .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                    .and(CATALOG_DOCUMENTS.TUMBLER.eq(current))
                                    .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                             .fetchOne(CATALOG_DOCUMENTS.ALIAS_OF);
            if (next == null || next.isBlank()) return current;   // not an alias: the common exit
            if (!seen.add(next)) {
                // A cycle is corrupt data, not a routine shape.
                log.warn("event=alias_chain_cycle tenant={} start={} stopped_at={} repeated={}",
                    tenant, tumbler, current, next);
                return current;
            }
            // A pointer at a row that is gone (or tombstoned) stops the walk on
            // the last row that actually exists.
            boolean liveTarget = ctx.fetchExists(
                ctx.selectOne().from(CATALOG_DOCUMENTS)
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.TUMBLER.eq(next))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())));
            if (!liveTarget) {
                // critique C2: the fail-soft substitution is defensible, SILENCE
                // about it is not — this is a broken pointer in the graph and the
                // caller is about to receive a DIFFERENT row than it addressed.
                log.warn("event=alias_target_not_live tenant={} start={} resolved_to={} broken_pointer={}",
                    tenant, tumbler, current, next);
                return current;
            }
            current = next;
        }
        log.warn("event=alias_chain_hop_limit tenant={} start={} stopped_at={} max_hops={}",
            tenant, tumbler, current, MAX_ALIAS_HOPS);
        return current;
    }

    /**
     * Resolve a 4-segment chunk address to its document + chunk metadata
     * (nexus-gc2ze). Mirrors the local {@code Catalog._DocumentOps.resolve_chunk}
     * contract (catalog_docs.py): chunks are implicit addresses — the catalog
     * tracks document-level rows only, and chunk sub-addresses are resolved on
     * demand from the document's {@code chunk_count}. This is a pure lookup +
     * range-check over an existing document row: it delegates entirely to
     * {@link #getDocument}, so there is no new SQL to audit here.
     *
     * <p>{@code chunkCount} of 0 (or absent) means the count is not yet known
     * — the bounds check is skipped in that case, mirroring the local
     * Python's {@code if entry.chunk_count and chunk_idx >= entry.chunk_count}.
     *
     * <p><b>Staleness invariant (nexus-ojazb).</b> This bounds check trusts
     * {@code documents.chunk_count} as an up-to-date mirror of the manifest
     * ({@code catalog_document_chunks}) row count. That is true for every
     * PRODUCTION manifest writer: {@link #writeManifestRows} (REPLACE, used by
     * {@code writeManifest}/{@code writeManifestMany}), {@link
     * #appendManifestChunks}, and {@link #purgeManifest} each fold {@code
     * documents.chunk_count} in the SAME transaction as their manifest
     * delete/insert (nexus-b6enc F5, nexus-e4gel), so a manifest written
     * through any of those three has no read-after-write staleness window —
     * pinned by {@code resolveChunk_writtenThroughNormalManifestPath_resolvesLastChunk}.
     * {@link #buildUpdateDocumentQuery} (the {@code /update} endpoint)
     * independently re-derives the count from the manifest via {@link
     * #reDerivedChunkCount} whenever the caller does not name {@code
     * chunk_count} explicitly, so a plain document update cannot desync it
     * either.
     *
     * <p><b>Residual exposure.</b> The ETL import legs — {@link #importChunk}
     * and {@link #importChunksBatch} (the {@code POST /v1/catalog/import/chunk}
     * route) — insert/upsert manifest rows directly and do NOT fold {@code
     * chunk_count}; a document whose manifest was populated ONLY through that
     * leg (with no explicit {@code chunk_count} on registration/update and no
     * follow-up {@link #resyncChunkCount}) can have a stale (typically 0,
     * skipping the bounds check) count relative to the true manifest size.
     * As of this writing that route has no caller anywhere in {@code
     * src/nexus/} — it exists for a since-retired SQLite-era migration chain
     * (RDR-158 P4) — so the window is real but currently unexercised in
     * production. A future ETL/migration caller of {@code import/chunk} MUST
     * call {@link #resyncChunkCount} (or set an explicit {@code chunk_count})
     * once its import completes, or reintroduce the same fold this method's
     * three production writers already carry.
     *
     * @param tenant      tenant identifier
     * @param docTumbler  the document tumbler (chunk segment already stripped
     *                    by the caller — {@link dev.nexus.service.http.CatalogHandler})
     * @param chunkIndex  the chunk's position within the document
     * @return {@code {document_tumbler, chunk_index, physical_collection,
     *         title, content_type}} or {@code null} if the document is
     *         missing or {@code chunkIndex} is out of range
     */
    public Map<String, Object> resolveChunk(String tenant, String docTumbler, int chunkIndex) {
        var doc = getDocument(tenant, docTumbler);
        if (doc == null) return null;
        Object rawCount = doc.get("chunk_count");
        long chunkCount = rawCount instanceof Number ? ((Number) rawCount).longValue() : 0L;
        if (chunkCount > 0 && chunkIndex >= chunkCount) return null;
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("document_tumbler",    docTumbler);
        m.put("chunk_index",         chunkIndex);
        m.put("physical_collection", doc.getOrDefault("physical_collection", ""));
        m.put("title",               doc.getOrDefault("title", ""));
        m.put("content_type",        doc.getOrDefault("content_type", ""));
        return m;
    }

    /**
     * Settable columns for {@link #updateDocument} (wave review, SQL audit CRITICAL):
     * request JSON keys become SET targets via {@code DSL.field(DSL.name(...))}, so
     * WITHOUT this whitelist any body key was an arbitrary-column write from
     * {@code POST /v1/catalog/update} — including {@code tenant_id} (re-homing a
     * document across tenants) and lifecycle columns like {@code created_at}.
     * The set mirrors the local {@code Catalog.update} mutable surface
     * ({@link #documentFields()} minus the identity/lifecycle columns:
     * tumbler, tenant_id, deleted_at, created_at). Unknown keys fail loud with
     * {@code IllegalArgumentException} → 400, never a silent skip.
     */
    private static final Set<String> UPDATABLE_DOC_COLUMNS = Set.of(
        "title", "author", "year", "content_type", "file_path", "corpus",
        "physical_collection", "physical_collection_id", "chunk_count", "head_hash", "indexed_at",
        "meta", "metadata", "meta_delete_keys", "source_mtime", "alias_of", "source_uri",
        "bib_year", "bib_authors", "bib_venue", "bib_citation_count",
        "bib_semantic_scholar_id", "bib_openalex_id", "bib_doi", "bib_enriched_at");

    /**
     * Update mutable document fields. Only non-null fields in the map are updated.
     * Refuses to update tombstoned documents (returns 0).
     * Silently strips {@code deleted_at} from the input map — callers must use
     * {@code document_trash} / {@code document_restore} to manage the tombstone column.
     *
     * <p>RDR-231: a collection move (the fields set a non-blank {@code physical_collection} and no non-null
     * {@code source_uri}) rewrites a note's URI to name the new collection, and a rewrite onto a URI a live
     * document already holds is refused before anything is written ({@link SourceUriCollision}, 409). The alias is
     * resolved once, and shared with the SET builder; an update that is not a move resolves it only in the SET builder.
     */
    public int updateDocument(String tenant, String tumbler, Map<String, Object> request) {
        if (request.isEmpty()) return 0;
        return tenantScope.withTenant(tenant, ctx -> {
            final Map<String, Object> fields = DocumentCollectionRef.normalize(ctx, tenant, request);   // RDR-229 P3.5a D1: the move's id, resolved in this transaction
            String movedTo = moveTarget(fields);
            Map<String, String> resolved = null;
            if (movedTo != null) {
                String target = aliasTarget(ctx, tenant, tumbler, fields, null);
                resolved = Map.of(tumbler, target);
                refuseCollectionMoveCollisions(ctx, tenant, Map.of(target, movedTo));
            }
            Query query = buildUpdateDocumentQuery(ctx, tenant, tumbler, fields, resolved);
            return query == null ? 0 : query.execute();
        });
    }

    /**
     * Batch-update mutable document fields for N documents in ONE round trip
     * (nexus-xedhp, duoak.11 follow-up to the register_many fix above).
     *
     * <p>{@code writer.update()} per changed doc was the WAN-round-trip sink:
     * a HEAD bump (any new git commit) flips every indexed doc's stored
     * {@code head_hash} to "changed", forcing the indexer's catalog hook
     * through one serial {@code POST /update} per file — 175.5s / 1718 files
     * (~102ms/file) on this repo's own shakeout. Each entry in *updates*
     * carries the same shape as {@link #updateDocument}'s {@code fields} map
     * plus a {@code "tumbler"} key identifying the row.
     *
     * <p>Executed as ONE {@code ctx.batch(...)} — i.e. one JDBC
     * {@code Statement.addBatch()}/{@code executeBatch()} round trip to
     * Postgres, not N sequential {@code execute()} calls. This is standard
     * JDBC batching, the same mechanism used for heterogeneous-shape batch
     * writes throughout the JDBC ecosystem; jOOQ's {@code batch(Query...)}
     * groups identical-SQL queries into one {@code PreparedStatement} batch
     * and any remaining distinct-SQL queries into one {@code Statement}
     * batch, flushing everything via a single {@code executeBatch()} — never
     * a per-query round trip. (An attempt at a single hand-built
     * multi-row {@code UPDATE ... FROM (VALUES ...)} statement was tried
     * here first and reverted: jOOQ's typed {@code DSL.values(RowN...)} API
     * requires uniform per-column types across all rows, which this
     * whitelist's heterogeneous optional fields can't satisfy without
     * fighting Postgres's NULL-parameter type-inference rules; the raw-SQL
     * {@code DSL.table("(VALUES {0})", ...)} template compiles but its
     * `.field(...)` accessors don't resolve column metadata at all — this
     * specific failure (a {@code NullPointerException} on the returned
     * field) was reproduced against the real Postgres testcontainer suite
     * below. The tests below verify functional correctness, per-entry
     * failure isolation, and idempotency — NOT round-trip count or
     * statement count; the "one JDBC round trip" claim for {@code
     * ctx.batch(...)} on heterogeneous SQL is drawn from jOOQ's documented
     * {@code batch(Query...)} behavior, not independently measured here.)
     *
     * <p>Per-doc failure isolation mirrors {@code register_many}: a single
     * malformed entry (missing tumbler, non-updatable column) is excluded
     * from the batch and marked {@code -1} in the result rather than
     * aborting the whole call — the caller's existing per-file try/except
     * ghost-class-isolation contract depends on partial-batch survivability.
     *
     * <p>RDR-231: if any entry moves a note's collection onto a URI a live document already holds, or two
     * entries rewrite to one URI, the WHOLE request is refused before anything is written
     * ({@link SourceUriCollision}, 409); a refusal is not a per-entry {@code -1}.
     *
     * @return per-index update counts aligned 1:1 with the input list:
     *         {@code 1} updated, {@code 0} not found/tombstoned/no-op,
     *         {@code -1} malformed entry (build-time rejection, never sent).
     */
    public List<Integer> updateDocumentsMany(String tenant, List<Map<String, Object>> requested) {
        if (requested.isEmpty()) return List.of();
        return tenantScope.withTenant(tenant, ctx -> {
            final List<Map<String, Object>> updates = DocumentCollectionRef.normalizeAll(ctx, tenant, requested);   // RDR-229 P3.5a D1
            Integer[] resultSlots = new Integer[updates.size()];
            var queries = new ArrayList<Query>();
            var queryIndexes = new ArrayList<Integer>();  // index into `updates` for each entry in `queries`

            // nexus-ekaxn: ONE alias-resolution query for the whole batch (see
            // batchAliasTargets) — never one per document.
            var batchTumblers = new ArrayList<String>(updates.size());
            for (var upd : updates) {
                if (upd.get("tumbler") instanceof String t && !t.isBlank()) batchTumblers.add(t);
            }
            Map<String, String> aliasTargets = batchAliasTargets(ctx, tenant, batchTumblers);

            // RDR-231: every row's collection-move collision is checked before the batch is built;
            // one refusal refuses the whole request (409) and nothing is written. Per target tumbler a move in
            // ANY entry counts (two entries may address one document), the last move's collection standing.
            Map<String, String> moves = new LinkedHashMap<>();
            for (var upd : updates) {
                if (upd.get("tumbler") instanceof String t && !t.isBlank()) {
                    Map<String, Object> f = new LinkedHashMap<>(upd);
                    f.remove("tumbler");
                    String movedTo = moveTarget(f);
                    if (movedTo != null) {
                        moves.put(aliasTarget(ctx, tenant, t, f, aliasTargets), movedTo);
                    }
                }
            }
            refuseCollectionMoveCollisions(ctx, tenant, moves);

            for (int i = 0; i < updates.size(); i++) {
                var upd = updates.get(i);
                Object tumblerObj = upd.get("tumbler");
                if (!(tumblerObj instanceof String tumbler) || tumbler.isBlank()) {
                    resultSlots[i] = -1;
                    continue;
                }
                Map<String, Object> fields = new LinkedHashMap<>(upd);
                fields.remove("tumbler");
                Query query;
                try {
                    query = buildUpdateDocumentQuery(ctx, tenant, tumbler, fields, aliasTargets);
                } catch (IllegalArgumentException e) {
                    resultSlots[i] = -1;
                    continue;
                }
                if (query == null) {
                    resultSlots[i] = 0;
                    continue;
                }
                queryIndexes.add(i);
                queries.add(query);
            }
            if (!queries.isEmpty()) {
                int[] batchResults = ctx.batch(queries).execute();
                for (int q = 0; q < queryIndexes.size(); q++) {
                    resultSlots[queryIndexes.get(q)] = batchResults[q];
                }
            }
            return java.util.Arrays.asList(resultSlots);
        });
    }

    /**
     * The row an update ADDRESSED at *tumbler* must actually write (nexus-ekaxn).
     *
     * <p>An update addressed to an ALIAS must land on the CANONICAL target, not
     * on the alias row. Only the engine can fix this half — the client cannot
     * make {@code WHERE tumbler = ?} mean anything else.
     *
     * <p>CARVE-OUT: a write that SETS {@code alias_of} is a write about the
     * pointer itself, so it must NOT hop. Without it, re-pointing an existing
     * alias would rewrite its current canonical target's {@code alias_of}
     * instead — turning a pointer edit into silent corruption of the row it
     * points at.
     *
     * @param prefetched batch-resolved targets from
     *                   {@link #batchAliasTargets}, or null to resolve
     *                   single-doc (one extra SELECT)
     */
    private static String aliasTarget(DSLContext ctx, String tenant, String tumbler,
                                      Map<String, Object> fields, Map<String, String> prefetched) {
        if (fields.containsKey("alias_of")) return tumbler;
        if (prefetched != null) return prefetched.getOrDefault(tumbler, tumbler);
        return resolveAliasTarget(ctx, tenant, tumbler);
    }

    /**
     * RDR-231: the collection a field map MOVES a document to, or null when it is not a move: it sets
     * {@code physical_collection} (non-blank) and carries no non-null {@code source_uri}. A caller's own non-null
     * source_uri is stored as sent, canonicalized, and takes no part in the move rewrite or its check; an explicit
     * JSON null counts as absent, as the SET builder skips a null value.
     */
    private static String moveTarget(Map<String, Object> fields) {
        return fields.get("physical_collection") instanceof String c && !c.isBlank()
                && fields.get("source_uri") == null ? c : null;
    }

    /**
     * RDR-231: refuse a collection update whose note URI rewrite would land on a URI a live
     * document already holds, or on one another row of the same request rewrites to. A row whose
     * URI the move leaves unchanged (file://, https://, nxexp://, a note already there) is skipped,
     * so a document never collides with itself. Two reads for the whole request: the moving rows,
     * then the holders of every rewritten URI.
     */
    private void refuseCollectionMoveCollisions(DSLContext ctx, String tenant, Map<String, String> moves) {
        if (moves.isEmpty()) return;
        Map<String, String> rewrittenBy = new LinkedHashMap<>();  // rewritten URI -> moving tumbler
        for (var r : ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3))
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                    .and(CATALOG_DOCUMENTS.TUMBLER.in(moves.keySet()))
                    .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetch()) {
            String newColl = moves.get(r.value1());
            String rewritten = NoteUri.moveTo(r.value2(), r.value3(), newColl);
            if (rewritten == null || rewritten.equals(r.value2())) continue;
            String other = rewrittenBy.putIfAbsent(rewritten, r.value1());
            if (other != null) {
                throw new SourceUriCollision("moving document " + r.value1() + " to " + newColl,
                    rewritten, other, newColl + " (moved by the same request)");
            }
        }
        if (rewrittenBy.isEmpty()) return;
        for (var h : ctx.select(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.TUMBLER, CollectionIdReads.docLabel(gate3))
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                    .and(CATALOG_DOCUMENTS.SOURCE_URI.in(rewrittenBy.keySet()))
                    .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetch()) {
            String mover = rewrittenBy.get(h.value1());
            if (!h.value2().equals(mover)) {
                throw new SourceUriCollision("moving document " + mover + " to " + moves.get(mover),
                    h.value1(), h.value2(), h.value3());
            }
        }
    }

    /**
     * Resolve alias targets for a WHOLE batch in ONE query (nexus-ekaxn meets
     * nexus-xedhp).
     *
     * <p>Load-bearing for {@link #updateDocumentsMany}: a per-entry
     * {@link #resolveAliasTarget} would add one SELECT per document, which is
     * precisely the N-round-trip cost that method exists to remove (175.5s /
     * 1718 files on this repo's own shakeout). One {@code WHERE tumbler IN (?)}
     * covers the batch; only the RARE genuinely-aliased rows then pay a chain
     * walk. Tumblers absent from the result (unknown or tombstoned) map to
     * themselves, so the UPDATE matches 0 rows — the same answer as before.
     */
    private static Map<String, String> batchAliasTargets(
        DSLContext ctx, String tenant, List<String> tumblers
    ) {
        Map<String, String> out = new LinkedHashMap<>();
        if (tumblers.isEmpty()) return out;
        var rows = ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.ALIAS_OF)
                      .from(CATALOG_DOCUMENTS)
                      .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                             .and(CATALOG_DOCUMENTS.TUMBLER.in(tumblers))
                             .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                      .fetch();
        for (var r : rows) {
            String alias = r.value2();
            out.put(r.value1(), (alias == null || alias.isBlank())
                ? r.value1()
                : resolveAliasTarget(ctx, tenant, r.value1()));
        }
        return out;
    }

    private Query buildUpdateDocumentQuery(
        DSLContext ctx, String tenant, String tumbler, Map<String, Object> fields
    ) {
        return buildUpdateDocumentQuery(ctx, tenant, tumbler, fields, null);
    }

    /**
     * Shared SET-clause builder for {@link #updateDocument} and
     * {@link #updateDocumentsMany} — same column whitelist, same
     * {@code deleted_at}-strip, same {@code meta} jsonb-merge semantics.
     * Returns {@code null} when *fields* yields no settable column (mirrors
     * {@code updateDocument}'s 0-row short-circuit).
     */
    // TOMBSTONE-FILTER-WIDEN (nexus-mqd6t): the ctx.update(CATALOG_DOCUMENTS)
    // initiator below and its .where(...DELETED_AT.isNull()...) guard are
    // different Java statements -- the SET clause is built across a loop over
    // *fields*. ONE query, split across statements; see
    // TombstoneFilterGateTest.WIDEN.
    private Query buildUpdateDocumentQuery(
        DSLContext ctx, String tenant, String tumbler, Map<String, Object> fields,
        Map<String, String> prefetchedAliasTargets
    ) {
        String target = aliasTarget(ctx, tenant, tumbler, fields, prefetchedAliasTargets);
        for (String key : fields.keySet()) {
            // deleted_at keeps its documented silent-strip contract (callers must use
            // trash/restore); every OTHER unknown key is a caller error — fail loud.
            if (!"deleted_at".equals(key) && !UPDATABLE_DOC_COLUMNS.contains(key)) {
                throw new IllegalArgumentException(
                    "updateDocument: column not updatable: '" + key
                    + "' (allowed: " + UPDATABLE_DOC_COLUMNS + ")");
            }
        }
        final List<String> metaDeleteKeys = CatalogMetaDeleteKeys.of(fields);
        var step = ctx.update(CATALOG_DOCUMENTS);
        UpdateSetMoreStep<?> more = null;
        for (var e : fields.entrySet()) {
            if (e.getValue() == null) continue;
            if ("meta_delete_keys".equals(e.getKey())) continue;   // not a column: folded into the meta SET below (nexus-zir6y)
            // Strip deleted_at — must not be settable via updateDocument
            if ("deleted_at".equals(e.getKey()) || DocumentCollectionRef.ID.equals(e.getKey())) continue;   // the id is stamped below, from the resolved row
            // RDR-229 P4.1 step 4 drops catalog_documents.physical_collection: a move writes the id alone (the SET below, which replaces this placeholder), and the
            // W-B trigger fills the name from it while the column exists. The placeholder keeps a move that names nothing else a statement to run.
            if ("physical_collection".equals(e.getKey())) {
                more = (more == null) ? step.set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                                      : more.set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3));
                // the owner trigger of a store whose vectors-078-4 is not recorded is UPDATE OF physical_collection, deleted_at: a statement that names the id alone does not fire it, so
                // the move names deleted_at too (unchanged: the WHERE says it is null), as completeMove does
                more = more.set(CATALOG_DOCUMENTS.DELETED_AT, CATALOG_DOCUMENTS.DELETED_AT);
                continue;
            }
            // metadata is a jsonb column: callers pass it as an object (or JSON
            // string) under "meta"/"metadata". A bare set() of a Map fails with
            // "LinkedHashMap is not supported in dialect POSTGRES"; JSON-encode and
            // bind as jsonb, mirroring upsertDocument (RDR-168 nexus-njrcn.7).
            // nexus-ke45f: MERGE, not replace — local Catalog.update() does
            // dict.update (add/overwrite keys, never remove), and every
            // writer.update(meta=...) caller (enrich write-back, catalog
            // hook, dt stamp, remediation) is written against that
            // contract; the bare SET silently dropped pre-existing keys
            // in service mode. jsonb_concat == the || operator.
            if ("meta".equals(e.getKey()) || "metadata".equals(e.getKey())) {
                // nexus-zir6y: meta_delete_keys come out of the stored value first, then the incoming keys land, so a key named
                // in both is set (the order the chunk-metadata merge and the manifest writes use).
                Field<String> merged = DSL.function("jsonb_concat", String.class,
                    CatalogMetaDeleteKeys.strip(DSL.coalesce(F_DOC_META, jsonbVal("{}")), metaDeleteKeys),
                    jsonbVal(jsonOrNull(e.getValue())));
                more = (more == null)
                    ? step.set(F_DOC_META, merged)
                    : more.set(F_DOC_META, merged);
                continue;
            }
            // nexus-cefa1.2: indexed_at / bib_enriched_at are timestamptz now
            // (catalog-031-1-documents-temporal) — the generic untyped DSL.field(...)
            // fallback below would bind the caller's raw JSON string straight against
            // a typed OffsetDateTime column. Parse strictly (same helper the write
            // paths use) and bind the real typed field instead.
            if ("indexed_at".equals(e.getKey())) {
                var ts = tsOrNull(String.valueOf(e.getValue()));
                more = (more == null) ? step.set(CATALOG_DOCUMENTS.INDEXED_AT, ts)
                                       : more.set(CATALOG_DOCUMENTS.INDEXED_AT, ts);
                continue;
            }
            if ("bib_enriched_at".equals(e.getKey())) {
                var ts = tsOrNull(String.valueOf(e.getValue()));
                more = (more == null) ? step.set(CATALOG_DOCUMENTS.BIB_ENRICHED_AT, ts)
                                       : more.set(CATALOG_DOCUMENTS.BIB_ENRICHED_AT, ts);
                continue;
            }
            if ("source_uri".equals(e.getKey())) {
                // RDR-231: the caller's URI in its stored spelling.
                String uri = NoteUri.canonical(String.valueOf(e.getValue()));
                more = (more == null) ? step.set(CATALOG_DOCUMENTS.SOURCE_URI, uri) : more.set(CATALOG_DOCUMENTS.SOURCE_URI, uri);
                continue;
            }
            @SuppressWarnings("unchecked")
            Field<Object> f = (Field<Object>) DSL.field(DSL.name("catalog_documents", e.getKey()));
            more = (more == null) ? step.set(f, e.getValue()) : more.set(f, e.getValue());
        }
        if (!metaDeleteKeys.isEmpty() && fields.get("meta") == null && fields.get("metadata") == null) {
            // nexus-zir6y: keys to remove and nothing to merge in.
            Field<String> stripped = CatalogMetaDeleteKeys.strip(DSL.coalesce(F_DOC_META, jsonbVal("{}")), metaDeleteKeys);
            more = (more == null) ? step.set(F_DOC_META, stripped) : more.set(F_DOC_META, stripped);
        }
        if (more == null) return null;
        // RDR-231 collection update: a moved note's URI names its new collection. The old collection
        // is the row's own physical_collection, read by the SET from the pre-UPDATE row, never a
        // caller value. A caller-sent source_uri was stored above instead.
        String movedTo = moveTarget(fields);
        if (movedTo != null) {
            more = more.set(CATALOG_DOCUMENTS.SOURCE_URI,
                NoteUri.moveTo(CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3), movedTo));
        }
        // nexus-e4gel / nexus-zq79 F4: when the caller does NOT name chunk_count,
        // re-derive it from the manifest — the manifest IS the count's source of
        // truth (nexus-b6enc F5, already enforced by writeManifestRows /
        // purgeManifest). Without this an /update that follows a manifest change
        // pins a stale count until someone calls /manifest/resync by hand. An
        // EXPLICIT chunk_count still wins (the orphan-backfill paths depend on
        // asserting a count the manifest does not yet carry).
        //
        // nexus-8o06q / nexus-6pfgb.9: NOT on a meta-only update. e4gel's rule exists for the
        // /update that FOLLOWS a manifest change (head_hash, physical_collection); a stamp that
        // names only meta (RDR-236 Phase 1's frecency write) follows no manifest change, and
        // re-deriving there erased the chunk_count-above-manifest gap the manifest heal reads
        // to mark a lost manifest row for re-index, so any index run hid the gap from the heal.
        if (!fields.containsKey("chunk_count") && !isMetaOnlyUpdate(fields)) {
            more = more.set(CATALOG_DOCUMENTS.CHUNK_COUNT, reDerivedChunkCount(ctx, tenant, target));
        }
        // nexus-927mo: /update must refresh indexed_at when it CHANGES head_hash —
        // the same re-index-refresh contract the manifest write paths already
        // enforce via stampIndexedAt (nexus-p5qk8/GH #1397), which this method
        // never shared. Before this, a head_hash-only update (re-index that
        // finds an unchanged chunk set, so no manifest write follows) left
        // indexed_at frozen at the last manifest write or register time, and
        // `nx catalog show` last_indexed never advanced for that class of
        // re-index. A no-op update (same head_hash resubmitted) must NOT stamp —
        // only an actual change advances it — so this compares against the OLD
        // row's head_hash via a single-statement CASE (mirrors
        // reDerivedChunkCount immediately above: no read-then-write race with a
        // concurrent writer, and updateDocumentsMany's ctx.batch(...) inherits it
        // for free since it is folded into the same Query). An explicit
        // caller-supplied indexed_at still wins outright — checked here, before
        // this SET is added, exactly like chunk_count's explicit-wins rule.
        if (!fields.containsKey("indexed_at") && fields.get("head_hash") != null) {
            more = more.set(CATALOG_DOCUMENTS.INDEXED_AT,
                             stampedIndexedAtOnHeadHashChange(String.valueOf(fields.get("head_hash"))));
        }
        // RDR-229 P3.1, P4.1 step 4: a caller that moves the collection writes the id alone (the loop above skips physical_collection; the W-B trigger fills the name while the
        // column exists); every other update keeps the row's id, stamping a row the move has not reached.
        Object movedColl = fields.get("physical_collection");
        if (movedColl != null && !CatalogIdStamps.liveDocumentExists(ctx, tenant, target)) return null;   // unknown tumbler: no-op
        more = more.set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, movedColl != null
            ? DSL.val(DocumentCollectionRef.idOf(ctx, tenant, fields, String.valueOf(movedColl)), Long.class) : CatalogIdStamps.keepDocumentId(gate3));
        // AND deleted_at IS NULL: refuse to update tombstoned documents
        return more.where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.TUMBLER.eq(target))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()));
    }

    /**
     * True when the update applies nothing but {@code meta}/{@code metadata}: every other key
     * is absent, null or the stripped {@code deleted_at}. Such an update says nothing about
     * the manifest, so {@link #buildUpdateDocumentQuery} leaves chunk_count alone (nexus-8o06q).
     */
    private static boolean isMetaOnlyUpdate(Map<String, Object> fields) {
        boolean sawMeta = false;
        for (var e : fields.entrySet()) {
            if (e.getValue() == null || "deleted_at".equals(e.getKey())) continue;
            if (!"meta".equals(e.getKey()) && !"metadata".equals(e.getKey()) && !"meta_delete_keys".equals(e.getKey())) return false;
            sawMeta = true;
        }
        return sawMeta;
    }

    /**
     * The head_hash-triggered indexed_at refresh used by
     * {@link #buildUpdateDocumentQuery} (nexus-927mo). {@code IS DISTINCT FROM}
     * is the null-safe comparison — a document whose head_hash has never been
     * set (empty string, per {@link #registerDocument}'s default) still counts
     * a first real head_hash as a change.
     */
    private static Field<java.time.OffsetDateTime> stampedIndexedAtOnHeadHashChange(String newHeadHash) {
        return DSL.when(CATALOG_DOCUMENTS.HEAD_HASH.isDistinctFrom(newHeadHash),
                        DSL.val(java.time.OffsetDateTime.now(java.time.ZoneOffset.UTC)))
                  .otherwise(CATALOG_DOCUMENTS.INDEXED_AT);
    }

    /**
     * Correlated {@code SELECT count(*)} over a document's manifest rows, used
     * as a SET expression so the fold happens inside the same statement (no
     * read-then-write race with a concurrent manifest writer).
     *
     * <p>A-1 constraint: stays unfiltered ONLY because every caller already
     * guards the OUTER update's WHERE with {@code DELETED_AT.isNull()} (see
     * {@link #buildUpdateDocumentQuery}, {@link #writeManifestRows}, {@link
     * #appendManifestChunks}) — filtering this subquery in isolation would
     * silently zero the count instead of failing loud on those guarded
     * D-5/eldyi paths. Do not filter it here.
     */
    // TOMBSTONE-EXEMPT (nexus-mqd6t): see the A-1 constraint above. See
    // TombstoneFilterGateTest.TOMBSTONE_EXEMPT.
    private static Field<Integer> manifestRowCount(DSLContext ctx, String tenant, String tumbler) {
        return DSL.field(ctx.selectCount().from(CATALOG_DOCUMENT_CHUNKS)
                            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                                   .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(tumbler))));
    }

    /**
     * The re-derivation used by {@link #buildUpdateDocumentQuery} — the manifest
     * count, EXCEPT that it will not zero a positive stored count against an
     * EMPTY manifest (Hal decision 2026-07-30, the "H2 guard").
     *
     * <p>WHY THE ASYMMETRY. {@code chunk_count > 0} with an empty manifest is not
     * noise — it is the GH #1371 / GH #1397 damage signature, and it is the ONLY
     * discriminator {@code nx catalog reconcile} has: {@code manifest_heal.py}
     * sorts unrebuildable documents into {@code lost} ("chunks LOST — a real
     * gap") versus {@code never_chunked} ("expected: nothing to rebuild") on
     * exactly this field. An unguarded re-derivation lets any INCIDENTAL update
     * — a routine head_hash bump on an unrelated file — silently rewrite a real
     * data-loss event as routine noise, while the underlying content stays
     * unindexed. The document would still be found and rebuilt, but the operator
     * would be told nothing was wrong.
     *
     * <p>WHAT THIS DOES NOT BREAK. The nexus-zq79 F4 contract this implements
     * only ever moves the count UPWARD (a manifest landed rows that
     * documents.chunk_count never learned about); its pin exercises 0 -> 5. The
     * guard is inert in that direction. And zeroing remains fully available on
     * the paths that MEAN it: an explicit {@code chunk_count} in the update wins
     * outright (caller intent), and {@code purgeManifest} folds the count to 0
     * itself. What is refused is only the incidental, unasked-for zeroing.
     *
     * <p>Expressed as a SQL CASE rather than a read-then-decide so the whole
     * thing stays one statement — no extra round trip on the single-doc path,
     * no read-then-write race with a concurrent manifest writer, and
     * {@code updateDocumentsMany} inherits it for free.
     */
    private static Field<Integer> reDerivedChunkCount(DSLContext ctx, String tenant, String tumbler) {
        Field<Integer> derived = manifestRowCount(ctx, tenant, tumbler);
        return DSL.when(derived.eq(0).and(CATALOG_DOCUMENTS.CHUNK_COUNT.gt(0)),
                        CATALOG_DOCUMENTS.CHUNK_COUNT)
                  .otherwise(derived);
    }

    /**
     * Tombstone a document by tumbler (RDR-156 P1.2 soft delete).
     * Sets deleted_at = NOW() (PG server clock, same clock as purge_trash) instead of
     * physically deleting, so fk-001 CASCADE chains (manifest, aspects, highlights, queue)
     * do NOT fire. AND deleted_at IS NULL: idempotent — double-tombstone does not reset
     * the purge age clock.
     * Returns 1 if tombstoned, 0 if not found or already tombstoned.
     */
    // ⚠ TRIPWIRE (nexus-7n553, RDR-164 P4 open gap): deleteDocument /
    // deleteDocumentsMany are SOFT tombstones by design. If you ever add a
    // per-document HARD delete (trash-empty, GC), fk-001 cascades only the
    // four FK children — topic_assignments has NO document-rooted FK (its
    // doc_id is a chunk chash, not a tumbler) and WILL orphan silently. A
    // hard path must explicitly purge that doc's assignments by its
    // manifest chashes (deleteCollection does the collection-scoped
    // equivalent at line ~1917). Pinned by CatalogDocumentCascadeTest.
    // TOMBSTONE-EXEMPT note (nexus-mqd6t): this method's DELETED_AT.isNull()
    // WHERE guard is IDEMPOTENCY (double-tombstone must not reset the purge
    // age clock), a different reason than the read-invisibility concern this
    // gate otherwise enforces -- it passes TombstoneFilterGateTest on its own
    // merits (the guard is present) and is not a TOMBSTONE_EXEMPT table entry.
    public int deleteDocument(String tenant, String tumbler) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.update(CATALOG_DOCUMENTS)
               .set(CATALOG_DOCUMENTS.DELETED_AT, DSL.currentOffsetDateTime())
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .execute()
        );
    }

    /**
     * Batch-tombstone N documents in ONE round trip (nexus-xedhp follow-up:
     * completes the update_many/register_many/delete_many batch trio).
     *
     * <p>Unlike {@link #updateDocumentsMany}, every row shares the identical
     * {@code SET deleted_at = NOW()} — no per-row heterogeneous values, so a
     * plain {@code WHERE tumbler = ANY(?)} multi-row match is both simplest
     * and a genuine single SQL statement (no VALUES-table / batch-API
     * ambiguity to navigate). {@code RETURNING tumbler} identifies exactly
     * which of the input tumblers were actually tombstoned (already-deleted
     * or non-existent tumblers are silently excluded, same as the single-doc
     * {@link #deleteDocument}'s idempotent 0-return).
     *
     * @return the SET of tumblers that were tombstoned by this call (a
     *         subset of *tumblers*; order not significant — callers map
     *         membership, not position, unlike updateDocumentsMany's
     *         positional contract, since there's only one outcome shape
     *         here: deleted or not).
     *
     * <p>TOMBSTONE-EXEMPT note (nexus-mqd6t): same idempotency rationale as
     * {@link #deleteDocument} — passes on its own merits, not a {@code
     * TombstoneFilterGateTest.TOMBSTONE_EXEMPT} table entry.
     */
    public Set<String> deleteDocumentsMany(String tenant, List<String> tumblers) {
        if (tumblers.isEmpty()) return Set.of();
        return tenantScope.withTenant(tenant, ctx ->
            new java.util.HashSet<>(ctx.update(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.DELETED_AT, DSL.currentOffsetDateTime())
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                .where(CATALOG_DOCUMENTS.TUMBLER.in(tumblers)
                       .and(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .returning(CATALOG_DOCUMENTS.TUMBLER)
                .fetch(CATALOG_DOCUMENTS.TUMBLER))
        );
    }

    /**
     * Restore a tombstoned document by tumbler (nexus-dkymw — Sam's 2026-09-07
     * ruling: bless tombstones as the recovery story rather than resurrecting
     * RDR-106 Option A backups). {@code nexus.document_restore(tumbler text)}
     * (catalog-003-soft-delete.xml, RDR-156 P1.2) has existed engine-side since
     * that changeset with no caller anywhere in the stack — this method and
     * {@code POST /v1/catalog/restore} are that caller, the same "SQL function
     * with no route" gap {@link #purgeTrash}/{@code nexus.purge_trash} closed
     * for the reclaim side (nexus-3ck2g).
     *
     * <p>Clears {@code deleted_at} (sets it to {@code NULL}), making the
     * document live again. Mirrors {@link #deleteDocument}'s direct-jOOQ-DSL
     * shape rather than invoking the plpgsql function via a generated {@code
     * Routines} call — {@link #deleteDocument} already established that the
     * Java-side tombstone writer re-implements the SQL function's predicate
     * rather than delegating to it, and this keeps the trash/restore pair
     * symmetric.
     *
     * <p>The {@code AND deleted_at IS NOT NULL} guard is idempotent in the
     * OPPOSITE direction from {@link #deleteDocument}'s own {@code
     * DELETED_AT.isNull()} guard: restoring an already-live document, an
     * unknown tumbler, or a tombstone that {@link #purgeTrash} has already
     * physically reclaimed (nothing left to clear — see that method's
     * grace-window contract) is all a no-op, returning 0 rather than
     * resurrecting a row that was never tombstoned or no longer exists.
     *
     * @return 1 if restored, 0 if not found, already live, or purged
     */
    // TOMBSTONE-EXEMPT (nexus-dkymw): this method's DELETED_AT.isNotNull()
    // WHERE guard is the mirror image of deleteDocument's DELETED_AT.isNull()
    // guard -- idempotency in the RESTORE direction, not the read-invisibility
    // concern TombstoneFilterGateTest's scanDocAndChunkSites otherwise
    // enforces. It is the SECOND sanctioned un-tombstone alongside
    // upsertDocument's ON CONFLICT arm (nexus-mqd6t Hal ruling), this one
    // reachable via an explicit operator verb rather than re-registration.
    // scanSetDeletedSites's self-guard token is the literal substring
    // "DELETED_AT.isNull(", which "DELETED_AT.isNotNull(" does not contain,
    // so this needs a named TOMBSTONE_EXEMPT entry (see that table) rather
    // than passing on the literal-token self-guard deleteDocument gets for
    // free.
    public int restoreDocument(String tenant, String tumbler) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.update(CATALOG_DOCUMENTS)
               .set(CATALOG_DOCUMENTS.DELETED_AT, (java.time.OffsetDateTime) null)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler).and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull()))
               .execute()
        );
    }

    /**
     * Per-dim stranded-chunk count (nexus-3ck2g E3) — the SELECT-only mirror of
     * {@code nexus.purge_trash}'s Step 1-3 DELETE predicate. As of nexus-erwvd this
     * mirrors catalog-026-purge-trash-chunk-age.xml's grace-window-scoped predicate
     * (NOT catalog-003-soft-delete.xml's original, superseded, age-independent one): a
     * chunk row is stranded iff it has at least one manifest row ({@code
     * catalog_document_chunks}) AND none of its manifest rows PROTECT it, where a
     * manifest row protects when its owning document is either LIVE ({@code deleted_at
     * IS NULL}) or TOMBSTONED but still inside the {@code older_than} grace window
     * ({@code deleted_at > NOW() - older_than}) — the exact complement of {@code
     * nexus.purge_trash}'s own Step 4 purge predicate, same as the SQL function's Steps
     * 1-3. This is the logical negation of the live_chunks predicate ({@link
     * dev.nexus.service.vectors.PgVectorRepository}'s inlined {@code
     * liveChunksPredicate}) widened by the grace window, restricted to manifest-backed
     * chunks — manifest-less chunks (RDR-145 MCP/{@code store_put} note chunks) are
     * never stranded by construction (the {@code hasManifest} EXISTS excludes them,
     * same safety contract {@code purge_trash} itself enforces).
     *
     * <p><b>PARITY OBLIGATION (nexus-erwvd, cf. nexus-5uoxu's preview-lies class):</b>
     * this method and {@code nexus.purge_trash}'s chunk-sweep predicate
     * (catalog-026-purge-trash-chunk-age.xml) are TWO INDEPENDENT implementations of
     * the SAME predicate — one Java/jOOQ, one plpgsql — and must be kept in lock-step
     * by hand. A future edit to either predicate (a new protection condition, a
     * different age comparison) MUST be mirrored in the other, or the dry-run preview
     * ({@link #purgeTrashPreview}) will silently diverge from what {@link #purgeTrash}
     * actually sweeps again. {@code CatalogPurgeTrashTest}'s parity pin
     * (preview's {@code chunks_384_stranded} vs. rows actually removed by execute in
     * the same call) is the mechanical backstop for this obligation — see that test.
     */
    // nexus-msz9i: this method deliberately RETAINS the old two-subquery liveness shape
    // (hasManifest AND NOT hasProtectingManifest) that PgVectorRepository#liveChunksPredicate
    // was rewritten away from. That shape makes PostgreSQL build hashed SubPlans which seq-scan
    // the ENTIRE catalog_document_chunks manifest once per call — a cost fixed per query and
    // linear in total manifest size. Acceptable HERE and not worth the churn: this is a
    // diagnostics/reporting count (purge-trash dry-run preview and the stranded-chunk census,
    // ~3 calls per explicit operator-invoked report), not a serving read path, and unlike the
    // predicate it is computing the DEAD set as its result rather than filtering rows by it.
    // If this ever moves onto a hot path — a periodic health poll, a dashboard refresh, a
    // per-request census — port it to the dead-set form first; see
    // PgVectorRepository#liveChunksPredicate and T2 nexus/msz9i-explain-verdict for the
    // plan evidence and the FK-dependent equivalence argument.
    private long strandedChunkCount(
            DSLContext ctx, String tenant, DimTables.ChunkTable ch, int olderThanDays) {
        return strandedChunkCount(ctx, tenant, ch, olderThanDays, null);
    }

    /**
     * nexus-zewg3: {@code collection}-scoping overload of {@link
     * #strandedChunkCount(DSLContext, String, DimTables.ChunkTable, int)}. Restricts the
     * OUTPUT rows to chunks physically located in {@code collection} ({@code null} keeps
     * the original tenant-wide behavior, the 4-arg overload above).
     *
     * <p><b>GH #1546 (nexus-ky9ps):</b> the {@code hasManifest}/{@code
     * hasProtectingManifest} predicates are now scoped to {@code ch}'s OWN collection
     * ({@code CATALOG_DOCUMENT_CHUNKS.COLLECTION.eq(ch.collection())}), mirroring
     * {@code nexus.purge_trash}'s own chunk-sweep anti-join (vectors-017-3, GH #1546) —
     * they used to match a manifest row in ANY collection, so an identical chash under a
     * LIVE document in a DIFFERENT collection could mask a chunk whose OWN collection's
     * only manifest row points at an agable tombstone, silently under-counting the
     * stranded population. Because {@code ch.collection()} is a correlated reference to
     * the SAME outer row the final {@code selectCount()} examines (not the {@code
     * collection} filter parameter), the predicate's result is identical whether or not
     * {@code collection} narrows the outer rows — the report-bucket filter and the
     * liveness decision stay independent exactly as before, just both now scoped to the
     * examined row's actual collection instead of the query-time filter or no scope at
     * all.
     */
    private long strandedChunkCount(
            DSLContext ctx, String tenant, DimTables.ChunkTable ch, int olderThanDays, String collection) {
        Field<Long> chId = ch.table().field(CHUNKS.COLLECTION_ID);
        // nexus-erwvd: same server-side, olderThanInterval-derived threshold expression
        // agedTombstoneCount uses (nexus-ff85q) — identical dialect, identical clock, no
        // second Java-computed cutoff to drift against the SQL function's own NOW() call.
        Field<OffsetDateTime> threshold = agedThreshold(olderThanDays);
        Condition hasManifest = DSL.exists(
            ctx.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
               .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(ch.tenantId())
                      .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(chId))
                      .and(CHK_CHASH_HEX.eq(ch.chash()))));
        Condition hasProtectingManifest = DSL.exists(
            ctx.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
               .join(CATALOG_DOCUMENTS)
                 .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                     .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID)))
               .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(ch.tenantId())
                      .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(chId))
                      .and(CHK_CHASH_HEX.eq(ch.chash()))
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()
                           .or(CATALOG_DOCUMENTS.DELETED_AT.gt(threshold)))));
        Condition where = ch.tenantId().eq(tenant)
                   // RDR-191 D1 hazard: ch.table() is now the SAME physical
                   // nexus.chunks for all three dims -- table membership no
                   // longer implies dim. Without this guard, all three
                   // strandedChunkCount(384/768/1024) calls below would
                   // report the IDENTICAL whole-collection count instead of
                   // their own per-dim slice (the callers sum them, so a
                   // missed guard here silently triples the reported total).
                   .and(ch.embedding().isNotNull())
                   .and(hasManifest).and(hasProtectingManifest.not());
        if (collection != null) {
            where = where.and(chId.eq(CollectionIdReads.idOfLabel(tenant, collection)));
        }
        Long count = ctx.selectCount().from(ch.table())
            .where(where)
            .fetchOne(0, Long.class);
        return count != null ? count : 0L;
    }

    /**
     * The {@code older_than} argument for {@code nexus.purge_trash(interval)}, in EXACT
     * DAYS (nexus-ff85q).
     *
     * <p>⚠ DO NOT reintroduce {@code YearToSecond.valueOf(Duration.ofDays(n))} here. jOOQ
     * normalises a {@link java.time.Duration} into an interval's year/month/day fields
     * using FIXED 30-day months and 365.25-day years, so {@code Duration.ofDays(30)}
     * renders as {@code '+0-1 +0'} — literally {@code interval '1 mon'} — and
     * {@code Duration.ofDays(365)} renders as {@code '+1-0 +5'} ({@code '1 year 5 days'}).
     * PostgreSQL then evaluates {@code NOW() - interval '1 mon'} with CALENDAR arithmetic,
     * which is 28-31 real days depending on the month, NOT the 30 the caller asked for.
     * That mismatch is the nexus-ff85q production defect: a purge advertised as "older
     * than 30 days" silently applied a different cut point than the dry-run preview did,
     * and skipped every tombstone in the gap (63 previewed, 2 purged).
     *
     * <p>Putting the whole magnitude in the DAY field leaves nothing for jOOQ to
     * normalise: PostgreSQL receives {@code '+0-0 +30 00:00:00'} and {@code NOW() - that}
     * is exactly 30×24h. Pinned by {@code CatalogPurgeTrashPopulationParityTest}.
     */
    private static org.jooq.types.YearToSecond olderThanInterval(int olderThanDays) {
        return new org.jooq.types.YearToSecond(
            new org.jooq.types.YearToMonth(0, 0),
            new org.jooq.types.DayToSecond(olderThanDays));
    }

    /**
     * The identical {@code NOW() - {interval}} threshold expression {@link #strandedChunkCount}
     * and {@link #agedTombstoneCount} both need (nexus-ff85q) — one shared, typed-DSL
     * definition rather than two copies drifting apart. nexus-zrcj7: retired from a raw
     * {@code DSL.field("now() - {0}", ...)} template onto {@code DSL.currentOffsetDateTime()
     * .sub(Number)} (jOOQ core's generic Field arithmetic — {@code org.jooq.types.Interval}
     * subtypes, including {@link org.jooq.types.YearToSecond}, extend {@code java.lang.Number}
     * specifically so they compose with it). {@code currentOffsetDateTime()} renders to
     * Postgres's {@code now()} (confirmed via Context7, jOOQ 3.21 manual's current-timestamp
     * dialect table) — same server clock, same value, as before.
     */
    private static Field<OffsetDateTime> agedThreshold(int olderThanDays) {
        return DSL.currentOffsetDateTime().sub(olderThanInterval(olderThanDays));
    }

    /**
     * Aged-tombstone document count (nexus-3ck2g E3) — mirrors {@code nexus.purge_trash}'s
     * Step 4 WHERE ({@code deleted_at IS NOT NULL AND deleted_at <= NOW() - older_than}).
     *
     * <p>The threshold is evaluated SERVER-SIDE, from the identical {@code NOW() - {interval}}
     * expression and the identical {@link #olderThanInterval} argument the function itself
     * receives (nexus-ff85q). It deliberately does NOT compute a Java-clock threshold: that
     * made this count a SECOND, independently-written definition of one population, and the
     * two definitions drifted — by up to a day per month of threshold on the interval units
     * alone, plus whatever app-host/DB-host clock skew exists in a cloud deployment. One
     * population needs one predicate; this is that predicate, in the same dialect and on the
     * same clock as the DELETE it previews.
     */
    private static long agedTombstoneCount(DSLContext ctx, String tenant, int olderThanDays) {
        Field<OffsetDateTime> threshold = agedThreshold(olderThanDays);
        // TOMBSTONE-EXEMPT (nexus-mqd6t): this read's whole PURPOSE (nexus-3ck2g E3) is
        // counting the TOMBSTONED population itself (deleted_at IS NOT NULL), mirroring
        // nexus.purge_trash's own Step 4 WHERE -- the inverse of every other CATALOG_DOCUMENTS
        // read this gate polices, which must exclude tombstones. See
        // TombstoneFilterGateTest.TOMBSTONE_EXEMPT's "agedTombstoneCount" entry.
        Long count = ctx.selectCount().from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull())
                   .and(CATALOG_DOCUMENTS.DELETED_AT.le(threshold)))
            .fetchOne(0, Long.class);
        return count != null ? count : 0L;
    }

    /**
     * POST /v1/catalog/purge-trash dry-run preview (nexus-3ck2g E3): count-only,
     * mutates nothing. Mirrors {@code nexus.purge_trash}'s own predicates via SELECT
     * COUNT so a caller can see what a real purge would sweep before authorizing one
     * (reconcile-stale gate pattern — LIVE INVOCATION is Hal-gated on the client side).
     */
    public Map<String, Object> purgeTrashPreview(String tenant, int olderThanDays) {
        return tenantScope.withTenant(tenant, ctx -> {
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("dry_run", true);
            out.put("documents_purged", agedTombstoneCount(ctx, tenant, olderThanDays));
            out.put("chunks_384_stranded", strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(384), olderThanDays));
            out.put("chunks_768_stranded", strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(768), olderThanDays));
            out.put("chunks_1024_stranded", strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(1024), olderThanDays));
            return out;
        });
    }

    /**
     * Tombstone-protected chunk count for a collection (nexus-zewg3, follow-up to
     * nexus-dkymw's alive-set ruling). {@code chashesForCollection}'s alive-set no
     * longer excludes a tombstoned document's chashes (Sam's 2026-09-07 ruling), so
     * {@code nx t3 gc}'s orphan sweep now leaves a chash referenced ONLY by a pending
     * tombstone untouched — it is not garbage, but it is also not something {@code nx
     * t3 gc} will ever reclaim; only {@code nexus.purge_trash}'s own chunk sweep, once
     * the tombstone ages past its {@code --older-than-days} window, does that. An
     * operator reading {@code nx t3 gc}'s report has no way to tell "kept alive by a
     * live document" from "kept alive only by a tombstone nobody will purge for weeks"
     * without this count.
     *
     * <p>Reuses {@link #strandedChunkCount}'s exact anti-join — the SAME predicate
     * {@code nexus.purge_trash}'s own chunk-sweep DELETE uses, tenant-wide — called with
     * {@code olderThanDays=0} so {@code hasProtectingManifest} collapses to "referenced
     * by a LIVE document's manifest row IN THE SAME COLLECTION" only (a tombstone's
     * {@code deleted_at} is always at or before the instant this query runs, so {@code
     * deleted_at > NOW() - 0 days} is false for every real tombstone; see {@link
     * #agedThreshold}). That is deliberate, not an arbitrary choice of window: {@code nx
     * t3 gc}'s alive-set itself is NOT grace-window-aware (it does not filter {@code
     * deleted_at} at all, per the {@code chashesForCollection} javadoc above), so
     * "tombstone-protected" here means "held alive by a tombstone of ANY age, whether or
     * not that tombstone has yet cleared whatever {@code --older-than-days} value a
     * future {@code purge_trash} call is given" — exactly the report line's own wording
     * ("once past its --older-than-days window").
     *
     * <p><b>GH #1546 (nexus-ky9ps), UPDATED:</b> both the {@code collection} filter and
     * the manifest match are now scoped to the SAME collection (the examined row's own
     * {@code ch.collection()}, per the collection-scoping overload's own javadoc) — a
     * chash tombstoned in one collection but live-referenced from a document in ANOTHER
     * collection is now correctly counted HERE as protected (matching purge_trash's own
     * fixed predicate, vectors-017-3): the chash's row in the tombstoned collection is
     * no longer masked by the live manifest row elsewhere, so it contributes to this
     * count instead of the previous, buggy 0. (Prior to this fix, the collection filter
     * was output-side only and the manifest match was collection-blind, so this exact
     * cross-collection scenario silently under-reported — the same gap GH #1546 closes
     * in the SQL search functions.)
     *
     * <p>One indexed SQL query per dim (three total, summed) inside a single
     * transaction — cheaper than the rejected client-side cut's tenant-wide {@code
     * list_trash} page-through plus a full-collection {@code get_manifests} pass, and
     * it can never disagree with {@code purge_trash}'s own predicate because it IS
     * that predicate (Significant 2 of the same critique).
     */
    public long tombstoneProtectedChunkCount(String tenant, String collection) {
        return tenantScope.withTenant(tenant, ctx ->
            strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(384), 0, collection)
            + strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(768), 0, collection)
            + strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(1024), 0, collection));
    }

    /**
     * POST /v1/catalog/purge-trash execute (nexus-3ck2g E3): invokes the
     * {@code nexus.purge_trash(interval)} stored function (catalog-003-soft-delete.xml)
     * under the request tenant's RLS GUC — {@link TenantScope#withTenant} always stamps
     * {@code nexus.tenant} via {@code set_config(..., true)} before this runs, so the
     * function's own GUC guard (raises on unset/empty tenant) is satisfied by
     * construction; there is no unscoped call path. The per-dim stranded-chunk and
     * aged-tombstone counts are computed FIRST, in the SAME transaction as the
     * function call (same pattern as {@link #manifestBackfill}'s routine invocation) —
     * the closest achievable snapshot of what the mutation is about to sweep, modulo
     * the ordinary read-committed race against a concurrent write in the same instant
     * (no data-safety impact either way; purge_trash's own WHERE is authoritative for
     * what actually gets deleted, these counts are reporting only).
     *
     * <p>PARTIAL PURGES ARE NEVER SILENT (nexus-ff85q): the aged-tombstone count is
     * measured in this same transaction, immediately before the function runs, and is
     * returned as {@code documents_eligible} alongside {@code documents_purged}. Under
     * identical state the two are equal by construction — both now derive from the same
     * {@link #olderThanInterval} argument and the same server clock. A difference means the
     * purge took a strict SUBSET of what it found, which is what production saw (63
     * eligible, 2 purged, reported as success); it is logged at WARN and is visible on the
     * wire so {@code nx catalog purge-trash} can say so instead of printing a bare
     * completion. Not an exception: a concurrent committed tombstone/restore between the
     * two statements is a legitimate (if rare) read-committed cause, and aborting a purge
     * that has ALREADY deleted rows would be worse than reporting the discrepancy.
     *
     * <p>POST-COMMIT VACUUM, ASYNCHRONOUS (nexus-0ys55, made async by nexus-tyxnh):
     * after the transaction above commits (inside {@link TenantScope#withTenant}'s own
     * return path), {@link #applyPostPurgeVacuum} SUBMITS a {@code VACUUM (ANALYZE)}
     * sweep of every table the DELETE above swept — {@code nexus.chunks} (unified,
     * RDR-191), {@code catalog_document_chunks} (fk-001 CASCADE), and
     * {@code catalog_documents} itself — to {@link #vacuumExecutor} and returns
     * IMMEDIATELY; it does NOT wait for the vacuum to finish. Deliberately OUTSIDE
     * the {@code withTenant} lambda: VACUUM
     * cannot run inside a transaction block, and by the time this method's caller sees
     * the map, {@code withTenant} has already committed and returned the connection to
     * the pool.
     *
     * <p>WHY ASYNC (nexus-tyxnh, substantive-critique Critical): the production
     * incident that motivated nexus-0ys55 reported chunks_1024 ALONE took 195s to
     * vacuum manually. Running the 5-table sweep synchronously on the HTTP request
     * thread would hold the response open past the Python client's 30s shared httpx
     * timeout — the client sees an apparent failure for a purge that already
     * committed, and a reasonable operator retry risks a SECOND vacuum sequence
     * running concurrently against the same tables during exactly the incident window
     * this bead exists to help with. Submitting the work and returning immediately
     * removes that failure mode entirely: the response always returns promptly, and
     * {@link #vacuumInProgress} (single-flight) makes a concurrent retry report
     * {@code already-running} rather than queueing a second sweep.
     *
     * <p>Gated by {@link #VACUUM_THRESHOLD_ROWS} — see that constant's javadoc — and
     * reported in the envelope as {@code vacuum} (one of {@code "scheduled"} /
     * {@code "already-running"} / {@code "skipped:below-threshold"}) plus
     * {@code skipped_reason} (a human-readable detail string, null only when {@code
     * vacuum == "scheduled"}). Per-table durations and the permission-skip detection
     * ({@link TenantScope#vacuumAnalyze}'s {@code getWarnings()} check) are NOT part
     * of the synchronous response — they cannot be known until the async sweep
     * actually runs — and land instead in the {@code event=purge_trash_vacuum_complete}
     * / {@code event=purge_trash_vacuum_failed} structured log lines the executor
     * writes on completion; that log is the operator's completion signal.
     */
    public Map<String, Object> purgeTrash(String tenant, int olderThanDays) {
        long[] totalRowsAffectedHolder = new long[1];
        // nexus-wbfpw.66: nexus.purge_trash hard-deletes documents, and the fk-001 cascade deletes
        // their catalog_document_chunks rows, which fires vectors-021-3's chunk-locking trigger; whole
        // transaction retried on 40P01. The holder is assigned once per attempt, at the end of the
        // lambda, and the VACUUM below runs only after the committed attempt returns.
        Map<String, Object> out = manifestWriteTxn(tenant, "catalog.purgeTrash", ctx -> {
            // RDR-229 P3.5a (row 14): the registry rows of the collections the purge reaches, FOR KEY SHARE in id order, before it deletes
            TrashPurgeRegistryReads.lockCollectionsOfAgedTombstones(ctx, tenant, agedThreshold(olderThanDays), gate3);
            long chunks384  = strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(384), olderThanDays);
            long chunks768  = strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(768), olderThanDays);
            long chunks1024 = strandedChunkCount(ctx, tenant, DimTables.CHUNKS.get(1024), olderThanDays);
            long eligible   = agedTombstoneCount(ctx, tenant, olderThanDays);

            // nexus-pvkbv: the purge deletes the aged tombstones' manifest rows (the fk-001 cascade), and a sole
            // remaining holder with no span would then show the departed writer's. The aged set is gone after
            // the purge, so the clear runs before it, in the same transaction.
            DepartedWriterSpans.clearBeforeTrashPurge(ctx, tenant, agedThreshold(olderThanDays), gate3);

            Long purgedRaw = dev.nexus.service.jooq.nexus.Routines.purgeTrash(
                ctx.configuration(), olderThanInterval(olderThanDays));
            long purged = purgedRaw != null ? purgedRaw : 0L;

            if (purged != eligible) {
                log.warn("event=purge_trash_partial tenant={} older_than_days={} "
                         + "documents_eligible={} documents_purged={}",
                         tenant, olderThanDays, eligible, purged);
            }

            // Best available proxy for "rows this run actually swept": purge_trash's
            // own bigint return is document-count-only (no per-table chunk-sweep counts
            // come back across the SQL-function boundary without changing its
            // signature), but chunks384/768/1024 above are computed in the SAME
            // transaction immediately before the routine call — the identical
            // eligible-vs-purged snapshot pattern this method already uses for
            // documents. Read-committed race caveat applies equally to both.
            totalRowsAffectedHolder[0] = purged + chunks384 + chunks768 + chunks1024;

            Map<String, Object> m = new LinkedHashMap<>();
            m.put("dry_run", false);
            m.put("documents_purged", purged);
            m.put("documents_eligible", eligible);
            m.put("chunks_384_stranded", chunks384);
            m.put("chunks_768_stranded", chunks768);
            m.put("chunks_1024_stranded", chunks1024);
            return m;
        });

        applyPostPurgeVacuum(out, tenant, olderThanDays, totalRowsAffectedHolder[0]);
        return out;
    }

    /**
     * Rows-affected threshold below which {@link #applyPostPurgeVacuum} skips VACUUM
     * entirely (nexus-0ys55). Guards against paying VACUUM's own I/O + lock-acquisition
     * cost (a dedicated connection, five sequential table-level VACUUM statements) on a
     * trivial or near-empty purge cycle, where the resulting dead-tuple bloat is
     * negligible regardless. Chosen well below the production cycles that motivated
     * this bead: the relay that filed it purged 63 documents / swept 285 chunks in one
     * cycle (348 rows), and the incident that bumped it to P1 purged 11,594 documents
     * (~60k dead tuples, 195s to VACUUM chunks_1024 alone) — both clear this threshold
     * by well over an order of magnitude, so every cycle with real cleanup work gets
     * vacuumed; only genuinely tiny/empty runs are skipped.
     */
    private static final long VACUUM_THRESHOLD_ROWS = 10L;

    /**
     * Schema-qualified tables {@code purge_trash} bulk-deletes from, in the order
     * VACUUM is applied (nexus-0ys55). {@code catalog_document_chunks} is included even
     * though the SQL function never names it explicitly — its rows are removed via
     * fk-001's {@code ON DELETE CASCADE} when {@code catalog_documents} rows are
     * deleted (catalog-003-soft-delete.xml Step 4), so it accumulates dead tuples from
     * the SAME purge cycle (production evidence: +18,210 dead tuples on
     * catalog_document_chunks alongside +41,358 on chunks_1024 in the same 11,594-doc
     * purge).
     *
     * <p>LOCKSTEP (nexus-0ys55, retargeted RDR-191 nexus-o8dil.48): must name the SAME
     * THREE tables as {@link TenantScope#VACUUM_ALLOWED_TABLES} (this is the list
     * {@link TenantScope#vacuumAnalyze} validates any call against) and the
     * {@code grants-005-chunks-unify-maintain} changeset in {@code grants-nexus-svc.xml}
     * (the MAINTAIN grant that lets {@code nexus_svc} actually vacuum these tables
     * rather than PostgreSQL warning-and-skipping every one of them; supersedes the
     * retired {@code grants-003-purge-vacuum-maintain}'s five-table/three-dim list).
     * {@code TenantScopeVacuumMaintainGrantParityTest} pins the Java-side half of that
     * agreement. Package-private (not private) so that test can read it directly.
     */
    static final List<String> PURGE_VACUUM_TABLES = List.of(
        "nexus.chunks",
        "nexus.catalog_document_chunks",
        "nexus.catalog_documents");

    /**
     * Decides whether to SUBMIT the post-commit VACUUM step for {@link #purgeTrash}
     * and mutates {@code out} in place with {@code vacuum} (one of {@code "scheduled"}
     * / {@code "already-running"} / {@code "skipped:below-threshold"}) plus {@code
     * skipped_reason} (nullable String, populated whenever {@code vacuum != "scheduled"}).
     * Returns to the caller IMMEDIATELY in every case — never blocks on the vacuum
     * itself (nexus-tyxnh). Never throws: submission failure (executor rejection) is
     * caught and reported the same as any other skip, never surfaced as a failed HTTP
     * response for an already-committed purge.
     */
    private void applyPostPurgeVacuum(Map<String, Object> out, String tenant, int olderThanDays,
                                       long totalRowsAffected) {
        if (totalRowsAffected < VACUUM_THRESHOLD_ROWS) {
            out.put("vacuum", "skipped:below-threshold");
            out.put("skipped_reason",
                "rows_affected=" + totalRowsAffected + " below threshold=" + VACUUM_THRESHOLD_ROWS);
            return;
        }
        if (!vacuumInProgress.compareAndSet(false, true)) {
            out.put("vacuum", "already-running");
            out.put("skipped_reason",
                "a purge-trash VACUUM is already in progress for this engine instance; "
                + "re-run later rather than retrying now — this call did NOT start a second sweep");
            log.info("event=purge_trash_vacuum_already_running tenant={} older_than_days={} rows_affected={}",
                tenant, olderThanDays, totalRowsAffected);
            return;
        }
        try {
            vacuumExecutor.submit(() -> runPostPurgeVacuum(tenant, olderThanDays, totalRowsAffected));
            out.put("vacuum", "scheduled");
            out.put("skipped_reason", null);
        } catch (RuntimeException e) {
            // Submission itself failed (e.g. executor rejected the task after
            // shutdown) — never leave vacuumInProgress stuck true for a sweep that
            // never actually started.
            vacuumInProgress.set(false);
            log.error("event=purge_trash_vacuum_submit_failed tenant={} older_than_days={} rows_affected={}",
                tenant, olderThanDays, totalRowsAffected, e);
            out.put("vacuum", "skipped:submit-failed");
            out.put("skipped_reason", "vacuum_submit_failed: " + e.getMessage());
        }
    }

    /**
     * The actual VACUUM work, run on {@link #vacuumExecutor} — never on the HTTP
     * request thread (nexus-tyxnh). Per-table durations and the permission-skip
     * detection ({@link TenantScope#vacuumAnalyze}'s {@code getWarnings()} check,
     * surfaced via {@link TenantScope.TableVacuumResult#detail()}) land in the
     * structured log lines below; this is the ONLY place that information is
     * reported — the synchronous HTTP response ({@link #applyPostPurgeVacuum}) never
     * sees it, since it returns before this method runs. Always releases {@link
     * #vacuumInProgress} in a {@code finally}, success or failure, so a single stuck
     * sweep can never wedge every future purge-trash call into {@code
     * already-running} forever.
     */
    private void runPostPurgeVacuum(String tenant, int olderThanDays, long totalRowsAffected) {
        try {
            Map<String, TenantScope.TableVacuumResult> results = tenantScope.vacuumAnalyze(PURGE_VACUUM_TABLES);
            boolean allVacuumed = results.values().stream().allMatch(TenantScope.TableVacuumResult::vacuumed);
            log.info("event=purge_trash_vacuum_complete tenant={} older_than_days={} rows_affected={} "
                    + "all_vacuumed={} results={}",
                tenant, olderThanDays, totalRowsAffected, allVacuumed, results);
        } catch (RuntimeException e) {
            log.error("event=purge_trash_vacuum_failed tenant={} older_than_days={} rows_affected={}",
                tenant, olderThanDays, totalRowsAffected, e);
        } finally {
            vacuumInProgress.set(false);
        }
    }

    /**
     * FTS search over title/author/corpus/file_path using OR'd tsquery.
     * Optionally filter by content_type. Returns up to limit results.
     *
     * <p><strong>Order contract (nexus-fgxmk):</strong> results are ordered by
     * {@code tumbler} — the TEXT column's string order, stable across heap
     * churn — NOT by relevance and NOT numeric: it coincides with
     * registration order only while every segment stays single-digit
     * ({@code "1.9.10"} sorts before {@code "1.9.2"}). The contract is
     * determinism, which is what {@code [0]} callers were missing; a caller
     * that needs the newest or oldest match must order by the parsed tumbler
     * itself. Before this the statement had no
     * {@code ORDER BY} at all, so a seq scan emitted physical ctid order:
     * insertion order on a fresh table, and arbitrary once free-space reuse
     * set in (measured: the same query returned two matching rows reversed
     * fourteen tests apart on one xdist worker). Callers that indexed
     * {@code [0]} were relying on heap placement.
     *
     * <p>Matching is broader than a title lookup: {@code plainto_tsquery
     * ('english', ...)} drops stopwords, so "Paper A" reduces to {@code
     * 'paper'} and matches "Paper B" too (the {@code 'simple'} leg keeps the
     * stopword lexeme, so the exact title still matches — it is just not the
     * only match). A caller that needs the document whose title IS the query
     * filters client-side: {@code HttpCatalogClient.find_by_title_exact}.
     */
    // TOMBSTONE-FILTER-WIDEN (nexus-mqd6t): the WHERE Condition is assembled
    // into a local variable in an earlier statement (folding the FTS match
    // with DELETED_AT.isNull()) and applied via .where(where) in the
    // ctx.select(...) initiator's own statement below. See
    // TombstoneFilterGateTest.WIDEN.
    public List<Map<String, Object>> searchDocuments(String tenant, String query,
                                                      String contentType, int limit) {
        if (query == null || query.isBlank()) return List.of();
        return tenantScope.withTenant(tenant, ctx -> {
            // nexus-8gue1: third leg matches the catalog-015 separator-
            // normalized segment — 'RDR-021' must find a doc whose only
            // searchable text is the basename 'rdr-021.md' / its path
            // (plainto_tsquery('RDR-021') = 'rdr' & '-021', which the
            // opaque filename lexeme never satisfies). Skipped when the
            // query has no separator: translate() would be a no-op and the
            // leg identical to the plain simple leg.
            //
            // nexus-23wlw census: EVERY leg is folded, because catalog-017
            // folds the STORED column. Both halves are required and a
            // one-sided change is silently wrong in a way tests without an
            // accented query would not catch — the stored lexemes become
            // folded, so an unfolded query stops matching accented input that
            // matched before. Injection safety is unchanged: fold_diacritics
            // and translate wrap the BIND PARAMETER, never the literal.
            //
            // nexus-zrcj7: the whole three-leg OR expression above used to be a
            // raw DSL.condition("...", DSL.val(query)) template (two variants,
            // separator vs no-separator). Retired onto catalog-035's
            // nexus.catalog_fts_match(fts_vector, query, has_separator) SQL
            // function -- the exact same semantics, now server-side, called
            // through jOOQ's OWN generated Routines class (review finding,
            // code-review round: a manual DSL.function(DSL.name(...)) call
            // duplicates what codegen already produces, unlike this file's
            // own Routines.purgeTrash call and BackendReaper's
            // Tables.X.call() table-function wiring). p_fts_vector's SQL
            // type (tsvector) has no jOOQ-recognized mapping, so codegen
            // types the parameter Field<Object> and marks the generated
            // overload @Deprecated ("Unknown data type") -- expected and
            // harmless here, not a defect to work around; .coerce(Object
            // .class) reinterprets the wildcard Field<?> from
            // CATALOG_DOCUMENTS.field("fts_vector") as Field<Object> with no
            // SQL rendering change (jOOQ 3.21 manual: coerce changes the
            // Java type "without affecting the rendered SQL"). The third
            // leg's AND-short-circuit inside the function replaces the
            // Java-side hasSeparator branch on which SQL TEXT used to be
            // chosen.
            boolean hasSeparator = query.chars()
                .anyMatch(c -> c == '/' || c == '.' || c == '-' || c == '_');
            Condition ftsMatch = DSL.condition(
                dev.nexus.service.jooq.nexus.Routines.catalogFtsMatch(
                    CATALOG_DOCUMENTS.field("fts_vector").coerce(Object.class),
                    DSL.val(query), DSL.val(hasSeparator)));
            Condition where = ftsMatch.and(CATALOG_DOCUMENTS.DELETED_AT.isNull());
            if (contentType != null && !contentType.isBlank()) {
                where = where.and(CATALOG_DOCUMENTS.CONTENT_TYPE.eq(contentType));
            }
            return ctx.select(documentFields(gate3))
                      .from(CATALOG_DOCUMENTS)
                      .where(where)
                      // nexus-fgxmk: a stated, stable order. See the javadoc.
                      .orderBy(CATALOG_DOCUMENTS.TUMBLER)
                      .limit(limit <= 0 ? 200 : limit)
                      .fetch()
                      .map(r -> docRowFromRecord(r.intoMap()));
        });
    }

    /** Return all documents for this tenant (paginated). */
    public List<Map<String, Object>> listDocuments(String tenant, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3))
               .from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.DELETED_AT.isNull())
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit <= 0 ? 200 : limit)
               .offset(offset)
               .fetch()
               .map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /** Count all documents for this tenant. */
    public long countDocuments(String tenant) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.selectCount().from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.DELETED_AT.isNull())
               .fetchOne(0, Long.class)
        );
    }

    /**
     * GET /v1/catalog/trash (nexus-dkymw) — this tenant's tombstoned
     * documents, newest-tombstoned first. The read-only counterpart to
     * {@link #restoreDocument}: lets an operator see what is restorable
     * (and its {@code deleted_at} age relative to whatever {@code
     * --older-than-days} they intend to purge with) before calling
     * {@code nx catalog restore}. No {@code purge_eligible_at} field —
     * {@code nexus.purge_trash}'s grace window is an operator-supplied
     * {@code older_than_days} argument at PURGE time (see {@link
     * #purgeTrash}), not a stored per-row or per-tenant configuration
     * value, so there is no fixed horizon this listing could stamp onto
     * a row in advance.
     *
     * <p>Each entry carries {@code file_path} (nexus-wbfpw.35 fix round 2): the
     * client's backfill verbs register a document per stored chunk path, and a
     * path that matches a tombstoned document here is a deliberate delete, not
     * a gap to fill. The title cannot stand in for it (a backfill-minted title
     * is the file name, the indexer's is not).
     */
    // TOMBSTONE-EXEMPT (nexus-dkymw): same rationale as agedTombstoneCount
    // below (nexus-3ck2g E3) -- this read's whole PURPOSE is listing the
    // TOMBSTONED population itself (deleted_at IS NOT NULL), the inverse of
    // every other CATALOG_DOCUMENTS read this gate polices, which must
    // EXCLUDE tombstones.
    public List<Map<String, Object>> listTrash(String tenant, int limit, int offset) {
        Field<String> trashColl = CollectionIdReads.docLabel(gate3);
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE,
                       trashColl, CATALOG_DOCUMENTS.CORPUS,
                       CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH,
                       CATALOG_DOCUMENTS.DELETED_AT, CATALOG_DOCUMENTS.SENSITIVE, CATALOG_DOCUMENTS.ALIAS_OF)
               .from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull()))
               // TUMBLER breaks ties: a batch delete stamps every row with one
               // transaction timestamp, so deleted_at alone leaves the order inside
               // a tie to the planner, and an OFFSET page boundary inside a tie
               // can skip a tombstone (nexus-wbfpw.35 fix round 3). The client's
               // revival guard pages this whole listing and must see every row.
               .orderBy(CATALOG_DOCUMENTS.DELETED_AT.desc(), CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit <= 0 ? 200 : limit)
               .offset(offset)
               .fetch()
               .map(r -> {
                   Map<String, Object> m = new LinkedHashMap<>();
                   m.put("tumbler", r.get(CATALOG_DOCUMENTS.TUMBLER));
                   m.put("title", r.get(CATALOG_DOCUMENTS.TITLE));
                   m.put("physical_collection", r.get(trashColl));
                   m.put("corpus", r.get(CATALOG_DOCUMENTS.CORPUS));
                   m.put("content_type", r.get(CATALOG_DOCUMENTS.CONTENT_TYPE));
                   m.put("file_path", r.get(CATALOG_DOCUMENTS.FILE_PATH));
                   m.put("deleted_at", r.get(CATALOG_DOCUMENTS.DELETED_AT));
                   // nexus-rfvyy.9 item 2: a tombstone keeps its flag, and no live-only read (/show, /resolve_many)
                   // returns a tombstone, so the trash listing is where a client learns it (nx catalog trash
                   // withholds a flagged one's title).
                   m.put("sensitive", Boolean.TRUE.equals(r.get(CATALOG_DOCUMENTS.SENSITIVE)));
                   // A merged duplicate's own flag is unset while its canonical holds the content; the client follows
                   // alias_of to the canonical's flag (its canonical is usually live, so a live read answers).
                   String aliasOf = r.get(CATALOG_DOCUMENTS.ALIAS_OF);
                   m.put("alias_of", aliasOf == null || aliasOf.isEmpty() ? null : aliasOf);
                   return m;
               })
        );
    }

    /**
     * RDR-159 P-1a (nexus-0wz93): tenant-scoped row counts for the fixed set
     * of migration-verify relations.
     *
     * <p>Backs the {@code nexus.migration} count verification — a safe
     * replacement for the legacy admin-psql shell-out (RDR-152 bars a direct
     * Python PG connection). Each count runs under the request tenant's RLS
     * GUC via {@link TenantScope}, so the result reflects exactly the tenant's
     * migrated rows.
     *
     * <p>Relation names are whitelisted against {@link #VERIFY_RELATIONS}: an
     * unrecognised relation is silently omitted from the result (never a SQL
     * passthrough — the names are not user-authored beyond this fixed set).
     * The caller treats a missing relation as INDETERMINATE, never a pass.
     *
     * <p>TOMBSTONE-EXEMPT note (nexus-mqd6t): this is a migration physical
     * row-count verify, deliberately including tombstones — it counts real
     * rows in the named relation, whatever that relation is, not "documents
     * visible to a reader." Not a {@code TombstoneFilterGateTest.TOMBSTONE_EXEMPT}
     * table entry: the table it selects from is resolved dynamically ({@code
     * DSL.table(DSL.name(...))} from the caller's relation string), so the
     * literal {@code CATALOG_DOCUMENTS} token this gate scans for never
     * appears here — structurally outside the gate's reach, not a suppressed
     * violation.
     */
    public Map<String, Long> relationCounts(String tenant, List<String> relations) {
        return tenantScope.withTenant(tenant, ctx -> {
            Map<String, Long> out = new LinkedHashMap<>();
            for (String rel : relations) {
                if (rel == null || !(VERIFY_RELATIONS.contains(rel) || COUNT_ONLY_RELATIONS.contains(rel))) {
                    continue;  // whitelist guard — no arbitrary relation counts
                }
                String[] parts = rel.split("\\.", 2);
                Table<?> table = parts.length == 2
                    ? DSL.table(DSL.name(parts[0], parts[1]))
                    : DSL.table(DSL.name(parts[0]));
                Long count = ctx.selectCount().from(table).fetchOne(0, Long.class);
                out.put(rel, count != null ? count : 0L);
            }
            return out;
        });
    }

    /** RDR-159 dim → chunks_&lt;dim&gt; routing; {@link #requireSupportedDim} accepts only these. */
    private static final Set<Integer> MANIFEST_DIMS = Set.of(384, 768, 1024);

    // RDR-191 Phase 6 (nexus-o8dil.33): manifestBackfill/manifestOrphanReport/
    // manifestOrphanCount, and the nexus.manifest_backfill()/manifest_orphans(dim)
    // SQL functions they wrapped, are RETIRED here — the manifest-chunk FK
    // (catalog-029, VALIDATEd, deployed engine-service-v0.1.76) makes the
    // dangling state they detected unreachable (a dangling INSERT or a DELETE
    // of a still-referenced chunk is now rejected at the source). See
    // catalog-030-retire-manifest-verify.xml's header for the full trace.

    /**
     * Read-only census of the population the (now-retired) {@code
     * manifest_orphans}/{@code manifest_verify_all} functions structurally
     * could never see (T2 nexus/chroma-residue-plan-2026-08-10 §C2): manifest
     * rows with {@code collection IS NULL}. EXPLICITLY NOT RETIRED alongside
     * them (RDR-191 Decision item 4's own carve-out) — the manifest-chunk FK
     * does not cover this population either (PostgreSQL {@code MATCH SIMPLE}
     * exempts any row with a NULL key column from enforcement entirely), so
     * this census remains the ONLY visibility into a population that is
     * permanently unenforced by any mechanism, schema or code.
     *
     * <p>Splits the total into:
     * <ul>
     *   <li>{@code total} — every live-document manifest row with {@code
     *       collection IS NULL}.
     *   <li>{@code backfillable} — the subset whose owning document HAS a
     *       {@code physical_collection}. The now-retired {@code
     *       nexus.manifest_backfill()} used to stamp exactly this subset
     *       (its WHERE clause, catalog-004-manifest-functions.xml changeset
     *       2, was {@code physical_collection IS NOT NULL AND != ''}); with
     *       that function gone and catalog-025's {@code collection NOT NULL}
     *       promotion in place, no NEW row can ever land in this bucket
     *       again — {@code backfillable} on a post-Phase-7 install measures a
     *       structurally-empty population, not a live remedy path.
     * </ul>
     * {@code total - backfillable} is the population backfill could NEVER
     * reach even when it existed: ghost/sourceless documents
     * (physical_collection NULL or empty — see {@code
     * CatalogRepository#register}'s ghost-element contract).
     * catalog-014-manifest-collection-stamp.xml's changeset comment states
     * this in so many words: "ghost docs (physical_collection empty) ... are
     * skipped, matching manifest_backfill()'s semantics."
     *
     * <p>Tombstone-aware ({@code d.deleted_at IS NULL}). Both counts are read
     * in the SAME tenant-scoped transaction so they are mutually consistent.
     * NEVER mutates.
     */
    public Map<String, Long> manifestNullCollectionReport(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            var joinCondition = CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID));

            Long total = ctx.selectCount()
                .from(CATALOG_DOCUMENT_CHUNKS)
                .join(CATALOG_DOCUMENTS).on(joinCondition)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.isNull())
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetchOne(0, Long.class);

            Long backfillable = ctx.selectCount()
                .from(CATALOG_DOCUMENT_CHUNKS)
                .join(CATALOG_DOCUMENTS).on(joinCondition)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.isNull())
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                       .and(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID.isNotNull()))
                .fetchOne(0, Long.class);

            Map<String, Long> out = new LinkedHashMap<>();
            out.put("total", total != null ? total : 0L);
            out.put("backfillable", backfillable != null ? backfillable : 0L);
            return out;
        });
    }

    private static void requireSupportedDim(int dim) {
        if (!MANIFEST_DIMS.contains(dim)) {
            throw new IllegalArgumentException(
                "unsupported dim " + dim + " — supported values: 384, 768, 1024");
        }
    }

    /**
     * RDR-180 (bead nexus-du2dw): per-table chash width-conformance report for
     * one dim — the engine-route counterpart to the LOCAL-ONLY nexus_diag psql
     * probe ({@code nexus.db.diag_connection}, nexus-y3wuu), for managed/cloud
     * installs with no direct substrate access.
     *
     * <p>Invokes the {@code nexus.chash_conformance_report(dim)} stored
     * function (rdr180-021), which returns one row per covered table
     * ({@code chunks_<dim>}, and {@code catalog_document_chunks} filtered to
     * that dim's model-token collections — same IN-list routing caveat as
     * {@link #manifestOrphanReport}) with {@code total}, {@code
     * non_conformant} (octet_length(chash) &lt;&gt; 32 — the era-safe RDR-180
     * predicate), and {@code sample_chashes} (hex-encoded, capped at 20 by the
     * function itself).
     *
     * <p>SECURITY INVOKER + FORCE RLS: tenant-scoped, NOT the cross-tenant
     * BYPASSRLS view the local install-binary gate reads — see the
     * changeset's header for why that is the correct scoping for a
     * managed-mode tenant's own self-service check.
     *
     * <p>Returns {@code List<Map<String,Object>>} with keys {@code
     * table_name}/{@code total}/{@code non_conformant}/{@code
     * sample_chashes}. {@code dim} must be 384/768/1024 (validated here so an
     * unsupported dim is a clean IllegalArgumentException → 400, not a
     * PL/pgSQL RAISE → 500).
     */
    public List<Map<String, Object>> chashConformanceReport(String tenant, int dim) {
        requireSupportedDim(dim);
        return tenantScope.withTenant(tenant, ctx ->
            ctx.selectFrom(CHASH_CONFORMANCE_REPORT.call(dim))
               .fetch()
               .map(org.jooq.Record::intoMap));
    }

    /**
     * nexus-xoimv: {@code limit <= 0} means UNBOUNDED (no LIMIT clause
     * applied beyond this large sentinel) — the absent-from-query-string
     * default every {@code documentsBy*} filter method below preserves, so an
     * existing caller that never sent {@code limit} keeps its pre-xoimv
     * unbounded behaviour. An explicit positive {@code limit} is honored
     * verbatim. {@code offset} is applied unconditionally (0 is the standard
     * no-op). Kept as a real, very large {@code LIMIT} value (rather than
     * omitting the clause) so every filter method can share one
     * {@code .orderBy(TUMBLER).limit(n).offset(o)} shape — the same
     * ternary-into-limit() convention {@link #listDocuments} already uses.
     */
    private static final int NO_LIMIT = Integer.MAX_VALUE;

    /** Documents by physical_collection. {@code limit <= 0} is unbounded (nexus-xoimv). */
    public List<Map<String, Object>> documentsByCollection(
            String tenant, String collection, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CollectionIdReads.docIs(gate3, tenant, collection)
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * Documents by file_path (exact). {@code limit <= 0} is unbounded
     * (nexus-xoimv). Gained an explicit {@code ORDER BY tumbler} in the same
     * change — previously unordered, so paginating it had no stable cursor.
     */
    public List<Map<String, Object>> documentsByFilePath(
            String tenant, String filePath, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.FILE_PATH.eq(filePath).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * Documents by source_uri (exact). {@code limit <= 0} is unbounded
     * (nexus-xoimv). Gained an explicit {@code ORDER BY tumbler} in the same
     * change — previously unordered, so paginating it had no stable cursor.
     */
    public List<Map<String, Object>> documentsBySourceUri(
            String tenant, String uri, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.SOURCE_URI.eq(NoteUri.canonical(uri))  // RDR-231
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /** Documents by owner tumbler prefix. {@code limit <= 0} is unbounded (nexus-xoimv). */
    public List<Map<String, Object>> documentsByOwner(
            String tenant, String ownerPrefix, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TUMBLER.like(ownerPrefix + ".%").and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * Every live document whose {@code title} equals {@code title} exactly (byte for byte),
     * optionally narrowed to the descendants of an owner tumbler prefix, to one
     * {@code content_type}, and to documents with exactly {@code chunkCount} chunks (bead
     * nexus-gacz0; {@code 0} is the ghost filter {@code store_put}'s reconcile asks for). The
     * exact-title lookup the full-text {@link #searchDocuments} cannot be: that matches tokens,
     * so a title made of common words drags in every document sharing them and the caller has to
     * page the lot to filter client-side.
     *
     * <p>Unbounded by design, like the other {@code documentsBy*} filters with no explicit
     * limit: the contract is "every" match, and an exact title under one owner is a handful of
     * rows. Ordered by tumbler, which is text order under the database's collation (a locale
     * collation such as en_US.utf8 sorts across the dots), the order {@link #searchDocuments}
     * states, so a caller switching from one to the other sees the same sequence.
     *
     * <p>Index: {@code idx_catalog_documents_title_md5_live} (catalog-045), a partial index on
     * {@code (tenant_id, md5(title)) WHERE deleted_at IS NULL}. The query states
     * {@code md5(title) = md5(?)} beside the exact equality so the planner can use it; the
     * equality stays, so an md5 collision cannot widen a match. Measured on a tenant of
     * 250,000 documents, 95 percent live, beside a second tenant a tenth the size: 22 to 35 ms
     * as a parallel sequential scan without the index (3 to 4 ms at 25,000), 0.02 to 0.05 ms
     * with it. The owner prefix does NOT narrow the scan by itself: {@code tumbler} is plain
     * TEXT, the database collation is a locale one, and a {@code LIKE 'p.%'} prefix on a non-C
     * collation cannot become a range on the {@code (tenant_id, tumbler)} key, so it is a filter
     * over the title index's few rows.
     * The owner prefix is LIKE-escaped, so a {@code %} or {@code _} in it matches itself.
     */
    public List<Map<String, Object>> documentsByTitle(
            String tenant, String title, String ownerPrefix, String contentType, Integer chunkCount) {
        if (title == null || title.isEmpty()) return List.of();
        return tenantScope.withTenant(tenant, ctx ->
            documentsByTitleQuery(ctx, title, ownerPrefix, contentType, chunkCount, gate3)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * The statement {@link #documentsByTitle} runs, built once so a plan-shape test explains the
     * product's own query and not a copy of it.
     */
    static ResultQuery<Record> documentsByTitleQuery(
            DSLContext ctx, String title, String ownerPrefix, String contentType, Integer chunkCount, Gate3 gate3) {
        Condition ownerCond = (ownerPrefix == null || ownerPrefix.isBlank())
            ? DSL.noCondition()
            : CATALOG_DOCUMENTS.TUMBLER.like(escapeLike(ownerPrefix) + ".%", '\\');
        Condition typeCond = (contentType == null || contentType.isBlank())
            ? DSL.noCondition()
            : CATALOG_DOCUMENTS.CONTENT_TYPE.eq(contentType);
        // A NULL chunk_count reads as 0 on the wire (docRowFromRecord), so 0 must match it too.
        Condition chunkCond = chunkCount == null
            ? DSL.noCondition()
            : DSL.coalesce(CATALOG_DOCUMENTS.CHUNK_COUNT, 0).eq(chunkCount);
        Condition md5Cond = DSL.md5(CATALOG_DOCUMENTS.TITLE).eq(DSL.md5(DSL.val(title)));
        return ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
            .where(md5Cond.and(CATALOG_DOCUMENTS.TITLE.eq(title)).and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                .and(ownerCond).and(typeCond).and(chunkCond))
            .orderBy(CATALOG_DOCUMENTS.TUMBLER);
    }

    private static String escapeLike(String s) {
        return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_");
    }

    /**
     * Documents by owner tumbler prefix AND file_path (exact). GH #1350 Fix B.
     *
     * <p>The combined predicate is the correct behaviour for
     * {@code GET /list?owner=X&file_path=Y}: the owner-only path returns the
     * full owner list, which caused {@code HttpCatalogClient.by_file_path} to
     * mis-attribute a new file to an unrelated doc (silent manifest overwrite).
     *
     * <p>{@code limit <= 0} is unbounded (nexus-xoimv).
     */
    public List<Map<String, Object>> documentsByOwnerAndFilePath(
            String tenant, String ownerPrefix, String filePath, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TUMBLER.like(ownerPrefix + ".%").and(CATALOG_DOCUMENTS.FILE_PATH.eq(filePath))
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * Batch owner-agnostic file_path lookup (nexus-1vc0n): for each of N
     * file_paths, EVERY live document that names it, in one round trip.
     *
     * <p>Backs the batched {@code nx index repo} registrar's cross-owner
     * mint announcement. The per-document announce
     * ({@code nexus.catalog.path_ambiguity.announce_cross_owner_mint}, one
     * owner-agnostic {@code /list?file_path=} per MINT) is deliberately NOT
     * called inside {@code indexer._catalog_hook}'s batched
     * {@code register_many} loop — that would turn one round trip into
     * N+1. This route is what makes the bulk form possible: one request
     * carrying every path in the batch's misses, one response naming every
     * existing document per path.
     *
     * <p>Owner-agnostic and tombstone-filtered, same read contract as
     * {@link #documentsByFilePath} — several documents legitimately share
     * one file_path (one file catalogued under two owners is a normal
     * steady state, nexus-yzij1), so each entry in the result is a LIST,
     * not a single winner. The caller
     * ({@code HttpCatalogClient.find_all_by_file_paths}) decides what to
     * do with more than one, exactly as {@code find_all_by_file_path}
     * does for the single-path form.
     *
     * @return {@code {file_path -> [document rows]}}; a file_path with no
     *         live document is absent from the map.
     */
    public Map<String, List<Map<String, Object>>> documentsByFilePaths(
            String tenant, List<String> filePaths) {
        if (filePaths == null || filePaths.isEmpty()) return Map.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
                          .where(CATALOG_DOCUMENTS.FILE_PATH.in(filePaths)
                              .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                          .orderBy(CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.TUMBLER)
                          .fetch();
            Map<String, List<Map<String, Object>>> result = new LinkedHashMap<>();
            for (var r : rows) {
                Map<String, Object> doc = docRowFromRecord(r.intoMap());
                String filePath = (String) doc.get("file_path");
                if (filePath != null) {
                    result.computeIfAbsent(filePath, k -> new ArrayList<>()).add(doc);
                }
            }
            return result;
        });
    }

    /** Documents by content_type. {@code limit <= 0} is unbounded (nexus-xoimv). */
    public List<Map<String, Object>> documentsByContentType(
            String tenant, String contentType, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.CONTENT_TYPE.eq(contentType).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /** Documents by corpus. {@code limit <= 0} is unbounded (nexus-xoimv). */
    public List<Map<String, Object>> documentsByCorpus(
            String tenant, String corpus, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.CORPUS.eq(corpus).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .limit(limit > 0 ? limit : NO_LIMIT)
               .offset(offset)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * Descendants: all documents with tumbler starting with prefix + "."
     *
     * <p>Complete by construction — one unbounded scan of {@code
     * catalog_documents}, no LIMIT/OFFSET to under- or over-shoot. That
     * completeness guarantee holds regardless of indexing. Whether the
     * {@code LIKE 'prefix.%'} predicate is index-accelerated is a separate
     * question: it can use the {@code catalog_documents_pk} B-tree on
     * {@code (tenant_id, tumbler)} only under a "C" (or {@code
     * text_pattern_ops}) collation. The local PG bundle is provisioned with
     * {@code initdb --no-locale} (C collation — confirmed index-accelerated
     * there), but the managed cloud PostgreSQL's collation is not
     * provisioned or verified anywhere in this codebase and no {@code
     * text_pattern_ops} index exists here — so on the managed deployment
     * this remains index-acceleration UNVERIFIED, not confirmed slow, not
     * confirmed fast (substantive critique 2026-08-10, T2
     * nexus/chroma-residue-C1-T0.1-critique-2026-08-10, finding 2).
     */
    public List<Map<String, Object>> descendants(String tenant, String prefix) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TUMBLER.like(prefix + ".%").and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .fetch().map(r -> docRowFromRecord(r.intoMap()))
        );
    }

    /**
     * Set alias_of for a document. Guarded — silent 0-row no-op on a
     * tombstoned target (nexus-eldyi).
     *
     * <p><b>Locking (nexus-z4rpi round 4, batch-4 item 2).</b> Takes {@link
     * #lockDocumentRow} FOR UPDATE on *tumbler* before writing, giving this
     * write the SAME serialization priority {@link #mergeDocuments} and
     * {@link #upsertLink} already hold on the same row — a concurrent
     * merge of this document now waits for this call (or vice versa)
     * instead of racing an unlocked statement. This is belt-and-braces
     * rather than closing a lost-update gap: a bare single-statement
     * {@code UPDATE} has no read-then-decide-then-write sequence to
     * corrupt (Postgres's own implicit per-statement row lock already
     * makes two concurrent blind UPDATEs to the same row resolve
     * deterministically, last-committer-wins, with no torn state possible
     * either way) — the lock's value is ordering priority against
     * mergeDocuments' lock-then-validate sequence, not correctness of this
     * statement alone.
     *
     * <p><b>Premise note:</b> despite the name, this method is NOT the
     * engine path behind {@code nx catalog update --alias-of} — grep of
     * {@code CatalogHandler}'s route table shows no route bound to {@code
     * setAlias}. The real {@code --alias-of} path is {@link
     * #updateDocument}/{@link #buildUpdateDocumentQuery}'s alias_of-SET
     * carve-out (nexus-ekaxn), reached via {@code /update}; that path is a
     * single-row blind write too (alias_of-SET always targets *tumbler*
     * itself, never hops), so the SAME reasoning applies there without a
     * separate lock. setAlias has zero production (HTTP-reachable)
     * callers today — Java-level test callers only — but the lock is
     * added here regardless, both because it was explicitly asked for and
     * to keep intent consistent for any future caller.
     */
    public int setAlias(String tenant, String tumbler, String aliasOf) {
        return tenantScope.withTenant(tenant, ctx -> {
            lockDocumentRow(ctx, tenant, tumbler, true);
            return ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.ALIAS_OF, nne(aliasOf))
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler).and(CATALOG_DOCUMENTS.DELETED_AT.isNull())).execute();
        });
    }

    /**
     * The merge txn refused a request that would corrupt the identity graph
     * (a self-merge, a cycle, an already-aliased duplicate pointing
     * elsewhere, or a tumbler this tenant cannot see — cross-tenant reads
     * a "not found", which RLS already makes structurally indistinguishable
     * from a genuinely absent document, and that IS the refusal: neither
     * tumbler is ever resolved outside the caller's own tenant scope).
     *
     * <p>TYPED so the handler can map it to a 409 with this message intact,
     * mirroring {@link CollectionMergeRefused} / {@link RehomeRefused}.
     */
    public static final class MergeRefused extends RuntimeException {
        public MergeRefused(String message) { super(message); }
    }

    /**
     * Lock one {@code catalog_documents} row by tumbler, discarding its
     * content — a pure locking primitive shared by {@link #mergeDocuments}
     * ({@code exclusive=true}, FOR UPDATE — it writes the row) and {@link
     * #upsertLink} ({@code exclusive=false}, FOR KEY SHARE — it only needs
     * to block a concurrent WRITER, never other concurrent readers or
     * fellow link-creators sharing the same endpoint; FOR KEY SHARE
     * conflicts with FOR UPDATE but not with itself or with FOR SHARE).
     * Locking a tumbler with NO matching row is a harmless no-op — nothing
     * to lock, and the caller's own existence check runs afterward.
     */
    private static void lockDocumentRow(DSLContext ctx, String tenant, String tumbler, boolean exclusive) {
        var query = ctx.selectOne().from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)));
        if (exclusive) {
            query.forUpdate().fetch();
        } else {
            query.forKeyShare().fetch();
        }
    }

    /**
     * Lock every DISTINCT, non-blank tumbler among *tumblers* via {@link
     * #lockDocumentRow}, in ascending string order — the ONE global lock
     * order {@link #mergeDocuments} and {@link #upsertLink} both use, so no
     * combination of the two (merge-vs-merge, merge-vs-link-write,
     * link-write-vs-link-write) can deadlock against the other: whichever
     * of two overlapping-endpoint calls acquires the lower tumbler's lock
     * first always tries for the higher one next, never the reverse.
     */
    static void lockDocumentRowsSorted(DSLContext ctx, String tenant, boolean exclusive, String... tumblers) {
        var distinct = new java.util.TreeSet<String>();
        for (String t : tumblers) {
            if (t != null && !t.isBlank()) distinct.add(t);
        }
        for (String t : distinct) {
            lockDocumentRow(ctx, tenant, t, exclusive);
        }
    }

    /**
     * Retry bound for {@link #resolveAndLockLinkEndpoints}'s stale-under-lock
     * recovery loop. Bounded for the same reason {@link #MAX_ALIAS_HOPS} is:
     * a chain that never stabilizes is corrupt data or an adversarial
     * concurrent-merge storm, not a shape to loop on forever.
     */
    private static final int MAX_LINK_ENDPOINT_LOCK_ROUNDS = 8;

    /** One document row's alias_of, read under a FOR KEY SHARE lock taken in
     *  the SAME query — {@code aliasOf} is {@code ""} (never null) when the
     *  row is not itself an alias. */
    private record LockedDocRow(String tumbler, String aliasOf) {}

    /**
     * Lock one {@code catalog_documents} row FOR KEY SHARE and read its
     * {@code alias_of} in the SAME statement (nexus-z4rpi round 4, batch-4
     * item 3): one round trip does what {@link #lockDocumentRow} (the lock)
     * plus a separate {@code alias_of} SELECT plus a liveness existence
     * check used to take three for — a live row's {@code
     * WHERE ... DELETED_AT IS NULL} match IS the liveness answer, so a
     * non-null result already proves liveness with no extra query.
     *
     * @return {@code null} when no LIVE row matches *tumbler* in this tenant
     *         (missing or tombstoned); otherwise the locked row's alias_of
     */
    private static LockedDocRow lockAndReadDocRow(DSLContext ctx, String tenant, String tumbler) {
        if (tumbler == null || tumbler.isBlank()) return null;
        // fetchOne(Record) — not fetchOne(Field) — because fetchOne(Field)
        // returns null for BOTH "no row matched" and "the row's alias_of
        // column is SQL NULL"; those are different outcomes here (the
        // second one is a live, non-aliased row) and only fetchOne(Record)
        // (null record = no row; a present record's field = the real value,
        // possibly null) tells them apart.
        var rec = ctx.select(CATALOG_DOCUMENTS.ALIAS_OF)
            .from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler))
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
            .forKeyShare()
            .fetchOne();
        if (rec == null) return null;
        String aliasOf = rec.value1();
        return new LockedDocRow(tumbler, aliasOf == null ? "" : aliasOf);
    }

    /**
     * Lock the DISTINCT, non-blank tumblers among *tumblers* FOR KEY SHARE,
     * one at a time, in ascending string order — reusing {@link
     * #lockDocumentRowsSorted}'s exact deadlock-avoidance discipline
     * (sequential single-row statements, sorted, never one multi-row
     * statement: Postgres does not guarantee a multi-row {@code FOR KEY
     * SHARE}'s internal lock-acquisition order follows an {@code ORDER BY},
     * only its OUTPUT order — relying on that for cross-call ordering would
     * silently reopen the deadlock this method exists to close). Returns
     * only the tumblers that resolved to a live row; a missing/tombstoned
     * tumbler is simply absent from the map, not a null entry.
     */
    private static Map<String, LockedDocRow> lockAndReadDocRowsSorted(DSLContext ctx, String tenant, String... tumblers) {
        var distinct = new java.util.TreeSet<String>();
        for (String t : tumblers) {
            if (t != null && !t.isBlank()) distinct.add(t);
        }
        Map<String, LockedDocRow> out = new LinkedHashMap<>();
        for (String t : distinct) {
            LockedDocRow row = lockAndReadDocRow(ctx, tenant, t);
            if (row != null) out.put(t, row);
        }
        return out;
    }

    /** {@link #resolveAndLockLinkEndpoints}'s result: each side's RESOLVED
     *  (post-alias-chain) tumbler, locked FOR KEY SHARE, plus whether that
     *  resolved row is live. A blank/null input tumbler resolves to itself,
     *  not-live, with no lock taken (nothing to lock). */
    private record ResolvedLinkEndpoints(String from, boolean fromLive, String to, boolean toLive) {}

    /**
     * Resolve BOTH {@code upsertLink} endpoints through their alias chains
     * AND lock the resolved (not the raw) targets, closing the gap the
     * simpler raw-endpoint lock left open (nexus-z4rpi round 4, batch-4
     * code review 2026-09-23): a link whose RAW endpoint is an
     * already-settled alias pointing at a document concurrently being
     * merged elsewhere must not commit against the pre-merge target.
     *
     * <p><b>Two-phase, retried under contention.</b> Each attempt (1) walks
     * the alias chain UNLOCKED via {@link #resolveAliasTarget} — cheap, and
     * correct in the overwhelmingly common uncontended case — to get a
     * candidate resolved tumbler for each side, then (2) locks BOTH
     * candidates together via {@link #lockAndReadDocRowsSorted} (sorted,
     * deadlock-safe against {@link #mergeDocuments}' own up-front sorted
     * FOR UPDATE pair-lock — see that method's javadoc) and re-reads their
     * {@code alias_of} in the SAME query. If EITHER locked candidate's
     * freshly-read {@code alias_of} is non-blank, a concurrent merge raced
     * us: it aliased our candidate AFTER the unlocked resolve but the walk
     * never saw it. Re-seed that side from the fresh alias_of and retry —
     * bounded by {@link #MAX_LINK_ENDPOINT_LOCK_ROUNDS} attempts, each one a
     * COMPLETE sorted-pair lock (never a partial, cross-attempt lock
     * accumulation — that would be the multi-round scheme this method
     * deliberately does NOT use, precisely because a chain whose later hop
     * resolves to a SMALLER tumbler than an earlier one locked would violate
     * the sorted-order invariant across attempts and reopen the deadlock).
     *
     * <p>Once a round finds both candidates stable under lock (blank
     * alias_of, or absent = not live), those candidates and their liveness
     * are the answer: the FOR KEY SHARE lock held for the rest of this
     * transaction guarantees a concurrent merge cannot re-alias either one
     * before this call commits (mergeDocuments needs a conflicting FOR
     * UPDATE lock on the SAME row first).
     */
    private static ResolvedLinkEndpoints resolveAndLockLinkEndpoints(
            DSLContext ctx, String tenant, String rawFrom, String rawTo) {
        String seedFrom = rawFrom;
        String seedTo = rawTo;
        boolean fromBlank = seedFrom == null || seedFrom.isBlank();
        boolean toBlank = seedTo == null || seedTo.isBlank();
        for (int attempt = 0; attempt < MAX_LINK_ENDPOINT_LOCK_ROUNDS; attempt++) {
            String candFrom = fromBlank ? seedFrom : resolveAliasTarget(ctx, tenant, seedFrom);
            String candTo = toBlank ? seedTo : resolveAliasTarget(ctx, tenant, seedTo);

            Map<String, LockedDocRow> locked = lockAndReadDocRowsSorted(ctx, tenant, candFrom, candTo);

            LockedDocRow fromRow = fromBlank ? null : locked.get(candFrom);
            LockedDocRow toRow = toBlank ? null : locked.get(candTo);
            boolean fromLive = !fromBlank && fromRow != null;
            boolean toLive = !toBlank && toRow != null;
            boolean fromStale = fromLive && !fromRow.aliasOf().isEmpty();
            boolean toStale = toLive && !toRow.aliasOf().isEmpty();

            if (!fromStale && !toStale) {
                return new ResolvedLinkEndpoints(candFrom, fromLive, candTo, toLive);
            }
            log.warn("event=link_endpoint_resolve_raced tenant={} attempt={} from_stale={} to_stale={}",
                tenant, attempt, fromStale, toStale);
            if (fromStale) seedFrom = fromRow.aliasOf();
            if (toStale) seedTo = toRow.aliasOf();
        }
        throw new IllegalStateException(
            "link endpoint resolution did not stabilize after " + MAX_LINK_ENDPOINT_LOCK_ROUNDS
            + " attempts (tenant=" + tenant + ", from=" + rawFrom + ", to=" + rawTo
            + ") — an unusually persistent run of concurrent merges kept re-aliasing an endpoint"
            + " out from under this link write.");
    }

    /**
     * Collapse a duplicate catalog entry into its canonical one in ONE
     * transaction (nexus-z4rpi): the client-side recipe this replaces was
     * three non-atomic {@code /update} calls —
     * {@code update(dup, source_uri='')}, {@code update(canonical,
     * source_uri=<uri>)}, {@code update(dup, alias_of=canonical)} — forced
     * apart by {@code ux_catalog_documents_live_source_uri} (catalog-016),
     * a partial unique index on {@code (tenant_id, source_uri)} among live
     * rows. Attempting step 2 before step 1 hits that index (measured: 18
     * of 19 pairs in the nexus-z0lu4 cleanup); a failure between any two
     * steps left either a document holding no identity at all, or two live
     * rows both claiming the same document with no alias between them.
     *
     * <p><b>Semantics:</b>
     * <ul>
     *   <li>{@code source_uri} moves from *duplicateTumbler* to
     *       *canonicalTumbler* only when the canonical currently lacks a
     *       durable one (blank/empty). Either way the duplicate's own
     *       {@code source_uri} is unconditionally cleared first — mirrors
     *       the manual recipe's step 1: an alias row must not keep
     *       occupying the partial unique index once this call returns,
     *       whether or not its value went anywhere.</li>
     *   <li>{@code alias_of} is set on the duplicate to *canonicalTumbler*
     *       unconditionally (once the refusal checks below pass).</li>
     *   <li>Every {@code catalog_links} row whose {@code from_tumbler} or
     *       {@code to_tumbler} is *duplicateTumbler* is rewritten to
     *       *canonicalTumbler* — see {@link #remapLinksForMerge} for the
     *       exact collapse/drop rules.</li>
     * </ul>
     *
     * <p><b>Refusals</b> (all {@link MergeRefused}, all checked against
     * THIS transaction's own snapshot before any write):
     * <ul>
     *   <li><b>Self-merge:</b> the two tumblers are identical.</li>
     *   <li><b>Not found:</b> either tumbler resolves to no LIVE row under
     *       this tenant — covers a genuinely absent document AND, because
     *       every read here is RLS-scoped to *tenant*, a cross-tenant
     *       tumbler the caller cannot see at all.</li>
     *   <li><b>Already-aliased elsewhere:</b> the duplicate's existing
     *       {@code alias_of} is non-blank and names a DIFFERENT tumbler
     *       than *canonicalTumbler*. A duplicate already aliased to
     *       exactly *canonicalTumbler* is the idempotent case and
     *       proceeds.</li>
     *   <li><b>Cycle:</b> walking {@code alias_of} from *canonicalTumbler*
     *       (bounded at {@link #MAX_ALIAS_HOPS}, same cap {@link
     *       #resolveAliasTarget} uses) reaches *duplicateTumbler* — i.e.
     *       the canonical is already (transitively) an alias OF the
     *       duplicate, so pointing the duplicate at it would close a
     *       loop.</li>
     * </ul>
     *
     * <p>Remaps every {@code catalog_links} row touching the duplicate onto
     * the canonical in the SAME transaction — a merge that moves identity
     * but strands the graph is only half a merge (see
     * {@link #remapLinksForMerge}).
     *
     * @return {@code {"duplicate", "canonical", "source_uri_moved",
     *         "links_remapped", "links_collapsed", "links_dropped"}}
     */
    public Map<String, Object> mergeDocuments(
        String tenant, String duplicateTumbler, String canonicalTumbler
    ) {
        if (duplicateTumbler == null || duplicateTumbler.isBlank()
            || canonicalTumbler == null || canonicalTumbler.isBlank()) {
            throw new IllegalArgumentException(
                "merge requires both a non-blank duplicate and canonical tumbler");
        }
        return tenantScope.withTenant(tenant, ctx -> {
            if (duplicateTumbler.equals(canonicalTumbler)) {
                throw new MergeRefused(
                    "cannot merge a document with itself: " + duplicateTumbler);
            }

            // nexus-z4rpi round 3 (concurrency, code review 2026-09-23): lock
            // BOTH document rows FOR UPDATE, in deterministic (tumbler-sorted)
            // order, BEFORE reading any state used for validation. Two
            // concurrent merges of the SAME duplicate into DIFFERENT
            // canonicals would otherwise both validate against a pre-merge
            // snapshot under READ COMMITTED and one's write would silently
            // lose the other's — the lock forces the second call to wait for
            // the first's commit (or rollback) and then read post-commit
            // state. Sorted order, never "duplicate first, canonical second",
            // is what lets a REVERSE-direction concurrent merge (this call's
            // canonical as ITS OWN duplicate) acquire the SAME two locks in
            // the SAME order, so the two calls serialize instead of
            // deadlocking. {@link #upsertLink} locks the SAME two rows (FOR
            // KEY SHARE, a weaker mode that still conflicts with FOR UPDATE)
            // in the SAME sorted order, so a link write racing this merge
            // serializes against it too — see that method's own comment.
            lockDocumentRowsSorted(ctx, tenant, true, duplicateTumbler, canonicalTumbler);

            var dup = ctx.select(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SENSITIVE)
                         .from(CATALOG_DOCUMENTS)
                         .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                .and(CATALOG_DOCUMENTS.TUMBLER.eq(duplicateTumbler))
                                .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                         .fetchOne();
            if (dup == null) {
                throw new MergeRefused(
                    "duplicate not found (absent, tombstoned, or not visible to this "
                    + "tenant): " + duplicateTumbler);
            }
            // nexus-rfvyy.6.4 (RDR-243): read the canonical's flag here, after the row locks, with the
            // existence check (null = no live canonical row).
            Boolean canonicalSensitive = ctx.select(CATALOG_DOCUMENTS.SENSITIVE).from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENTS.TUMBLER.eq(canonicalTumbler))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetchOne(CATALOG_DOCUMENTS.SENSITIVE);
            boolean canonicalExists = canonicalSensitive != null;
            if (!canonicalExists) {
                throw new MergeRefused(
                    "canonical not found (absent, tombstoned, or not visible to this "
                    + "tenant): " + canonicalTumbler);
            }
            String dupSourceUri = dup.value1();
            String existingAlias = dup.value2();
            if (existingAlias != null && !existingAlias.isBlank()
                && !existingAlias.equals(canonicalTumbler)) {
                throw new MergeRefused(
                    duplicateTumbler + " is already aliased to " + existingAlias
                    + "; refusing to re-point it to " + canonicalTumbler
                    + " (already-aliased duplicate pointing elsewhere — settle the "
                    + "existing alias first)");
            }

            // Cycle check: walk alias_of from the CANONICAL side. If that chain
            // reaches the duplicate, canonical is already (transitively) an alias
            // of duplicate, and setting duplicate.alias_of=canonical would close
            // a loop. Bounded and cycle-safe exactly like resolveAliasTarget.
            String cursor = canonicalTumbler;
            Set<String> seen = new LinkedHashSet<>();
            seen.add(cursor);
            for (int hop = 0; hop < MAX_ALIAS_HOPS; hop++) {
                String next = ctx.select(CATALOG_DOCUMENTS.ALIAS_OF).from(CATALOG_DOCUMENTS)
                    .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                           .and(CATALOG_DOCUMENTS.TUMBLER.eq(cursor))
                           .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                    .fetchOne(CATALOG_DOCUMENTS.ALIAS_OF);
                if (next == null || next.isBlank()) break;
                if (next.equals(duplicateTumbler)) {
                    throw new MergeRefused(
                        "merging " + duplicateTumbler + " -> " + canonicalTumbler
                        + " would create an alias cycle: " + canonicalTumbler
                        + " already resolves back to " + duplicateTumbler);
                }
                if (!seen.add(next)) break;  // a pre-existing cycle elsewhere; not this merge's problem
                cursor = next;
            }

            // deleted_at IS NULL guard is defense in depth, same as the SOURCE_URI
            // clear below: canonicalTumbler was already confirmed live (and is
            // locked FOR UPDATE) above, so this can never actually match a
            // tombstoned row, but the tombstone-filter gate (TombstoneFilterGateTest)
            // wants every CATALOG_DOCUMENTS read to carry the guard explicitly
            // rather than lean on a liveness check elsewhere in the method.
            String canonSourceUri = ctx.select(CATALOG_DOCUMENTS.SOURCE_URI).from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENTS.TUMBLER.eq(canonicalTumbler))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetchOne(CATALOG_DOCUMENTS.SOURCE_URI);
            boolean dupHasUri = dupSourceUri != null && !dupSourceUri.isBlank();
            boolean canonicalLacksUri = canonSourceUri == null || canonSourceUri.isBlank();
            boolean moveUri = dupHasUri && canonicalLacksUri;

            if (dupHasUri) {
                // Unconditional free of the duplicate's identity slot — mirrors the
                // manual recipe's step 1 — so the partial unique index never keeps
                // it pinned to a row that is about to become a pure alias pointer,
                // whether or not the value goes anywhere. deleted_at IS NULL guard
                // is defense in depth: both rows were already confirmed live above,
                // in this same transaction's snapshot.
                ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SOURCE_URI, "")
                   .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.TUMBLER.eq(duplicateTumbler))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                   .execute();
            }
            if (moveUri) {
                ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SOURCE_URI, dupSourceUri)
                   .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.TUMBLER.eq(canonicalTumbler))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                   .execute();
            }
            ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.ALIAS_OF, canonicalTumbler)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                      .and(CATALOG_DOCUMENTS.TUMBLER.eq(duplicateTumbler))
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .execute();

            // nexus-rfvyy.6.4 / .6.22 (RDR-243, Sam 2026-11-05): when either side was sensitive BOTH rows are
            // sensitive afterwards. The duplicate stays a live alias row whose own chunks the canonical does not
            // cover, so it adopts the canonical's flag; each row that actually changes gets its own audit row
            // (raiseSensitivity skips a row that already carries the flag). Both rows are locked FOR UPDATE above.
            if (Boolean.TRUE.equals(dup.value3()) || canonicalSensitive) {
                raiseSensitivity(ctx, tenant, List.of(canonicalTumbler), SENS_REASON_MERGE + " duplicate=" + duplicateTumbler, gate3);
                raiseSensitivity(ctx, tenant, List.of(duplicateTumbler), SENS_REASON_MERGE + " canonical=" + canonicalTumbler, gate3);
            }

            LinkRemapCounts linkCounts = remapLinksForMerge(ctx, tenant, duplicateTumbler, canonicalTumbler);

            Map<String, Object> result = new LinkedHashMap<>();
            result.put("duplicate", duplicateTumbler);
            result.put("canonical", canonicalTumbler);
            result.put("source_uri_moved", moveUri);
            result.put("links_remapped", linkCounts.remapped());
            result.put("links_collapsed", linkCounts.collapsed());
            result.put("links_dropped", linkCounts.dropped());
            return result;
        });
    }

    // ── RDR-231 follow-on (nexus-bivz3.24): repair of note URIs naming a collection the note left ──

    /**
     * Test-only: called with {@code "locked"} (the candidate rows are locked, before the holder re-check) and
     * {@code "checked"} (after it, before the UPDATE). Static, so a test that goes through the HTTP service, which owns
     * its own repository instance, reaches it too. Null (a no-op) in production.
     */
    private static volatile java.util.function.Consumer<String> noteUriRepairHookForTests;

    /** Test-only: runs once between the census and the registry lock of the apply, where no lock of the repair's is held yet; clear with null. */
    private static volatile Runnable noteUriCensusedHookForTests;

    public static void setNoteUriCensusedHookForTests(Runnable hook) {
        noteUriCensusedHookForTests = hook;
    }

    /** Test-only: install (or clear with {@code null}) the {@link #noteUriRepairHookForTests} hook. */
    public static void setNoteUriRepairHookForTests(java.util.function.Consumer<String> hook) {
        noteUriRepairHookForTests = hook;
    }

    /** One stale note row as the repair classifies it. {@code twin} and {@code reason} are set on merge candidates. */
    private record StaleNote(String tumbler, String uri, String collection, String newUri, String reason, String twin) {
        Map<String, Object> asMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("tumbler", tumbler);
            m.put("collection", collection);
            m.put("source_uri", uri);
            if (newUri != null) m.put("new_uri", newUri);
            if (twin != null) m.put("twin", twin);
            if (reason != null) m.put("reason", reason);
            return m;
        }
    }

    /**
     * RDR-231 follow-on (nexus-bivz3.24; the repair half of gate critique Issue 7). A note moved by re-home, a
     * collection update or a rename before RDR-231 step 4 keeps a URI naming the collection it left
     * ({@code nx-note://X/t} on a row living in Y). A re-put under Y misses it and mints a duplicate. This is the census
     * of those rows and, with {@code apply}, the repair of the ones that are safe to repair.
     *
     * <p><b>Classes</b> (live rows, one tenant). A NOTE row is one {@link NoteUri#isNote} calls a note, in either
     * spelling. It is <i>stale</i> when its URI's collection segment is not its {@code physical_collection}.
     * <ul>
     *   <li><b>rewrite</b> ({@code rewrite}): no other live row holds {@code nx-note://<physical>/<title>}, and no other
     *       stale row rewrites onto it. {@code apply} rewrites these.</li>
     *   <li><b>merge</b> ({@code merge}): a live row already holds the target URI in either spelling ({@code twin}), or
     *       two stale rows would rewrite onto one URI ({@code sibling}). Which row wins a merge is a design choice
     *       ({@code POST /v1/catalog/merge} moves neither chunks nor aspects nor highlights); the census lists them and
     *       nothing here merges. Each sampled entry carries what a choosing rule reads of the row and of its twin:
     *       {@code chunk_count}, {@code indexed_at}, {@code has_aspects}, {@code has_highlights} (the twin's under a
     *       {@code twin_} prefix).</li>
     *   <li><b>refused</b> ({@code refused}): a row not proven to be a note in a note collection, reported and never
     *       rewritten. The proof is the collection's {@code catalog_collections.content_type}, read from the table and never
     *       from the name: only {@code knowledge} qualifies. The reasons are {@code malformed} (a blank physical collection,
     *       or a URI with no title part), {@code unregistered_collection} (no row for the collection),
     *       {@code file_routed_collection} (content type docs, rdr or code, where a note URI would read as residue) and
     *       {@code unproven_content_type} (any other type, such as {@code unknown} or a quarantine type).</li>
     *   <li><b>tombstoned</b> ({@code tombstoned}): stale rows with {@code deleted_at} set. Counted, never rewritten:
     *       catalog-016 constrains only live rows, so a tombstone cannot cause a duplicate. A restore makes the row live
     *       again, so a restored stale tombstone appears in the next census as a rewrite or merge candidate.</li>
     *   <li><b>export copies</b> ({@code export_copies}): live {@code nxexp://<target>/<note uri>} rows. Their inner
     *       collection names the SOURCE of the export by design, so a difference from {@code physical_collection} is not
     *       staleness. {@code export_copies_target_moved} counts the ones whose <i>target</i> segment is no longer the
     *       collection they live in. NOT repaired here, by scope: {@link NoteUri#moveTo} skips {@code nxexp://} values, so
     *       every rename and re-home leaves its copies' target segment behind and this count grows with each. The risk is
     *       a re-import into the new collection, which looks the copy up by its old qualified identity, misses it and
     *       mints another. A repair needs its own rule (rewrite the target segment, with a collision check) and is a
     *       follow-on.</li>
     * </ul>
     *
     * <p><b>Apply</b> rewrites up to {@code limit} rewrite candidates, in tumbler order, in ONE transaction: the
     * document rows are locked (tumbler order, as {@link #mergeDocuments} does), re-read, and the target URIs re-checked
     * against the live holders (the {@code chroma://} spelling of a target counts as a holder); the catalog row, its
     * {@code document_aspects} and {@code document_highlights} rows (by {@code doc_id}: the column is NOT NULL under a
     * composite foreign key to the catalog row, so a satellite without a document cannot exist, hygiene-001-1 and
     * {@code DocumentMoveTest#noDocLessSatelliteRowCanExist_theRdrsPathArmMatchesNothing}) are then rewritten together, each by its own value (an aspect row's URI is derived from its
     * source path, not from the catalog row's). A holder found at the re-check, or one that commits before the UPDATE and
     * trips {@code ux_catalog_documents_live_source_uri}, throws {@link SourceUriCollision} (409) with nothing written.
     * A twin that appeared since an earlier census is simply a merge candidate now. A chain (stale A's target held by
     * stale B) takes a second call: B's move frees A's target, and the next census lists A as a rewrite candidate.
     * The response carries {@code ledger}: one entry per row changed, in all three tables ({@code table}, {@code key}
     * (the tumbler, or the satellite row's id), {@code doc_id} for satellites, {@code old_uri}, {@code new_uri}), bounded
     * by the batch. It is the only undo record: nothing else keeps the old value.
     *
     * @param sample how many example rows to list per class (the counts are never capped)
     * @return the counts and samples described above, plus {@code rewritten}, {@code remaining} and {@code ledger} when {@code apply}
     */
    public Map<String, Object> repairStaleNoteUris(String tenant, boolean apply, int limit, int sample) {
        return repairStaleNoteUris(tenant, apply, limit, sample, null);
    }

    /**
     * As {@link #repairStaleNoteUris(String, boolean, int, int)}, with {@code only}: when non-null, {@code apply}
     * rewrites just the rewrite candidates whose tumbler is in it ({@code remaining} is then relative to those). The
     * census counts and samples are the tenant's either way. An empty collection rewrites nothing; null rewrites every
     * candidate. A named tumbler that is not a rewrite candidate (a merge candidate, a tombstone, no row) is ignored,
     * never an error. The merge pass uses it to rewrite exactly the stale row that just won a merge, so the window in
     * which that row holds its stale URI with no twin stays short.
     */
    public Map<String, Object> repairStaleNoteUris(String tenant, boolean apply, int limit, int sample,
                                                   java.util.Collection<String> only) {
        if (limit < 1) throw new IllegalArgumentException("limit must be at least 1");
        if (sample < 0) throw new IllegalArgumentException("sample must not be negative");
        return tenantScope.withTenant(tenant, ctx -> {
            List<StaleNote> rewrite = new ArrayList<>();
            List<StaleNote> merge = new ArrayList<>();
            List<StaleNote> refused = new ArrayList<>();
            classifyStaleNotes(ctx, tenant, liveStaleNoteRows(ctx, tenant), rewrite, merge, refused);
            List<StaleNote> tombstoned = new ArrayList<>();
            for (var row : tombstonedStaleNoteRows(ctx, tenant)) {
                if (NoteUri.isNote(row.value2())) {
                    tombstoned.add(new StaleNote(row.value1(), row.value2(), row.value3(), null, null, null));
                }
            }
            int exportCopies = 0;
            List<StaleNote> exportMoved = new ArrayList<>();
            for (var row : liveExportRows(ctx, tenant)) {
                String uri = row.value2();
                int slash = uri.indexOf('/', "nxexp://".length());
                if (slash < 0 || !NoteUri.isNote(uri.substring(slash + 1))) continue;
                exportCopies++;
                String target = uri.substring("nxexp://".length(), slash);
                if (!target.equals(row.value3())) {
                    exportMoved.add(new StaleNote(row.value1(), uri, row.value3(), null, "target_moved", null));
                }
            }
            tombstoned.sort(Comparator.comparing(StaleNote::tumbler));
            exportMoved.sort(Comparator.comparing(StaleNote::tumbler));

            Map<String, Object> out = new LinkedHashMap<>();
            out.put("apply", apply);
            out.put("stale_live", rewrite.size() + merge.size() + refused.size());
            out.put("rewrite", rewrite.size());
            out.put("merge", merge.size());
            out.put("merge_twin", (int) merge.stream().filter(m -> "twin".equals(m.reason())).count());
            out.put("merge_sibling", (int) merge.stream().filter(m -> "sibling".equals(m.reason())).count());
            out.put("refused", refused.size());
            out.put("refused_file_routed_collection",
                (int) refused.stream().filter(m -> "file_routed_collection".equals(m.reason())).count());
            out.put("refused_malformed", (int) refused.stream().filter(m -> "malformed".equals(m.reason())).count());
            out.put("refused_unregistered_collection",
                (int) refused.stream().filter(m -> "unregistered_collection".equals(m.reason())).count());
            out.put("refused_unproven_content_type",
                (int) refused.stream().filter(m -> "unproven_content_type".equals(m.reason())).count());
            out.put("tombstoned", tombstoned.size());
            out.put("export_copies", exportCopies);
            out.put("export_copies_target_moved", exportMoved.size());
            Map<String, Object> samples = new LinkedHashMap<>();
            samples.put("rewrite", sampleOf(rewrite, sample));
            List<StaleNote> mergeShown = merge.stream().limit(sample).toList();
            Set<String> shownIds = new java.util.TreeSet<>();
            for (StaleNote m : mergeShown) {
                shownIds.add(m.tumbler());
                if (m.twin() != null) shownIds.add(m.twin());
            }
            Map<String, Map<String, Object>> details = docDetails(ctx, tenant, shownIds);
            samples.put("merge", mergeShown.stream().map(m -> mergeEntry(m, details)).toList());
            samples.put("refused", sampleOf(refused, sample));
            samples.put("tombstoned", sampleOf(tombstoned, sample));
            samples.put("export_target_moved", sampleOf(exportMoved, sample));
            out.put("sample", samples);

            if (apply) {
                java.util.Set<String> named = only == null ? null : new java.util.HashSet<>(only);
                List<StaleNote> selected = named == null ? rewrite
                    : rewrite.stream().filter(c -> named.contains(c.tumbler())).toList();
                Runnable censused = noteUriCensusedHookForTests;
                if (censused != null) censused.run();
                Rewritten done = rewriteStaleNotes(ctx, tenant, selected.subList(0, Math.min(limit, selected.size())));
                out.put("rewritten", done.rows());
                out.put("remaining", selected.size() - done.rows());
                out.put("ledger", done.ledger());
            }
            return out;
        });
    }

    /** The catalog rows rewritten by one batch and the ledger of every row changed, in all three tables. */
    private record Rewritten(int rows, List<Map<String, Object>> ledger) {}

    private static Map<String, Object> ledgerEntry(String table, String key, String docId, String oldUri, String newUri) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("table", table);
        m.put("key", key);
        if (docId != null) m.put("doc_id", docId);
        m.put("old_uri", oldUri);
        m.put("new_uri", newUri);
        return m;
    }

    /** A merge entry: the row, its twin, and what the pair-choosing rule reads of each (chunks, freshness, satellites). */
    private static Map<String, Object> mergeEntry(StaleNote n, Map<String, Map<String, Object>> details) {
        Map<String, Object> m = n.asMap();
        Map<String, Object> own = details.get(n.tumbler());
        if (own != null) m.putAll(own);
        Map<String, Object> other = n.twin() == null ? null : details.get(n.twin());
        if (other != null) other.forEach((k, v) -> m.put("twin_" + k, v));
        return m;
    }

    /** chunk_count, indexed_at, source_uri, has_aspects and has_highlights of live documents; one query each, over {@code tumblers}. */
    private static Map<String, Map<String, Object>> docDetails(DSLContext ctx, String tenant, java.util.Collection<String> tumblers) {
        Map<String, Map<String, Object>> out = new HashMap<>();
        if (tumblers.isEmpty()) return out;
        for (var d : ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.CHUNK_COUNT, CATALOG_DOCUMENTS.INDEXED_AT,
                    CATALOG_DOCUMENTS.SOURCE_URI)
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENTS.TUMBLER.in(tumblers))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetch()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("chunk_count", d.value2());
            m.put("indexed_at", d.value3() == null ? null : d.value3().toString());
            m.put("source_uri", d.value4());   // the twin's under twin_: its actual spelling, for the merge pass's ledger
            m.put("has_aspects", false);
            m.put("has_highlights", false);
            out.put(d.value1(), m);
        }
        for (String id : ctx.selectDistinct(DOCUMENT_ASPECTS.DOC_ID).from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(DOCUMENT_ASPECTS.DOC_ID.in(tumblers)))
                .fetch(DOCUMENT_ASPECTS.DOC_ID)) {
            if (out.containsKey(id)) out.get(id).put("has_aspects", true);
        }
        for (String id : ctx.selectDistinct(DOCUMENT_HIGHLIGHTS.DOC_ID).from(DOCUMENT_HIGHLIGHTS)
                .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(tenant).and(DOCUMENT_HIGHLIGHTS.DOC_ID.in(tumblers)))
                .fetch(DOCUMENT_HIGHLIGHTS.DOC_ID)) {
            if (out.containsKey(id)) out.get(id).put("has_highlights", true);
        }
        return out;
    }

    private static List<Map<String, Object>> sampleOf(List<StaleNote> rows, int sample) {
        return rows.stream().limit(sample).map(StaleNote::asMap).toList();
    }

    /**
     * Live rows in a note spelling whose URI does not open with their own collection (a superset of the stale notes): tumbler, URI,
     * the collection's label read by its id, and that id. The id tells a row whose registry row is gone (an id, no label) from one with
     * no collection at all (no id).
     */
    private List<org.jooq.Record4<String, String, String, Long>> liveStaleNoteRows(DSLContext ctx, String tenant) {
        return ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3),
                          CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID)
            .from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                   .and(NoteUri.notInOwnCollection(CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3))))
            .fetch();
    }

    /** The tombstoned counterpart of {@link #liveStaleNoteRows}; named in TombstoneFilterGateTest. */
    private List<org.jooq.Record3<String, String, String>> tombstonedStaleNoteRows(DSLContext ctx, String tenant) {
        // TOMBSTONE-EXEMPT (nexus-bivz3.24): counting the TOMBSTONED stale rows is the contract.
        return ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3))
            .from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull())
                   .and(NoteUri.notInOwnCollection(CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3))))
            .fetch();
    }

    private List<org.jooq.Record3<String, String, String>> liveExportRows(DSLContext ctx, String tenant) {
        return ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3))
            .from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                   .and(NoteUri.startsWith(CATALOG_DOCUMENTS.SOURCE_URI, DSL.val("nxexp://"))))
            .fetch();
    }

    /**
     * Live holders of {@code uris} (stored {@code nx-note://} spellings): URI -> (tumbler, collection). A row that still
     * holds the legacy {@code chroma://} spelling of a target is a holder too: the live-uri index sees two different
     * strings and would let the rewrite mint the duplicate, so it is looked up here and keyed by the stored spelling.
     * One query per 250 URIs.
     */
    private Map<String, String[]> liveUriHolders(DSLContext ctx, String tenant, java.util.Collection<String> uris) {
        Map<String, String[]> out = new HashMap<>();
        List<String> all = new ArrayList<>();
        for (String u : uris) {
            all.add(u);
            if (u.startsWith(NoteUri.NOTE)) all.add(NoteUri.LEGACY + u.substring(NoteUri.NOTE.length()));
        }
        for (int i = 0; i < all.size(); i += 500) {
            for (var h : ctx.select(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.TUMBLER, CollectionIdReads.docLabel(gate3))
                    .from(CATALOG_DOCUMENTS)
                    .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                           .and(CATALOG_DOCUMENTS.SOURCE_URI.in(all.subList(i, Math.min(i + 500, all.size()))))
                           .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                    .fetch()) {
                String key = NoteUri.canonical(h.value1());
                String[] holder = {h.value2(), h.value3()};
                // Both spellings held at once (a pair the backfill guard would have refused): report the lower tumbler.
                out.merge(key, holder, (x, y) -> x[0].compareTo(y[0]) <= 0 ? x : y);
            }
        }
        return out;
    }

    /** The content types a live collection routes by file path rather than by note title (RDR-229 item 12). */
    private static final java.util.Set<String> FILE_ROUTED_CONTENT_TYPES = java.util.Set.of("docs", "rdr", "code");

    /**
     * {@code content_type} of each named collection of {@code tenant}, read straight from {@code catalog_collections} in
     * the caller's transaction, one query per 500 names. A name with no row is absent from the result. Deliberately not
     * {@link CollectionRegistry#require}: it answers from a process-wide cache that is evicted only after a writer's
     * transaction commits (nexus-afkjy), so it cannot see a change made inside this transaction or one still in flight,
     * and this answer decides what {@code apply} rewrites.
     */
    static Map<String, String> contentTypesOf(DSLContext ctx, String tenant, java.util.Collection<String> names) {
        Map<String, String> out = new HashMap<>();
        List<String> all = new ArrayList<>(names);
        for (int i = 0; i < all.size(); i += 500) {
            // RDR-229 P4.1 A5: one row per label, the live holder's (else the newest tombstone's): a tombstone can share a label once step 5
            // swaps the key, and a map put of every row would keep whichever came last
            var order = new ArrayList<org.jooq.OrderField<?>>();
            order.add(CATALOG_COLLECTIONS.NAME.asc());
            order.addAll(CollectionIdReads.liveFirst());
            for (var r : ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE)
                    .distinctOn(CATALOG_COLLECTIONS.NAME)
                    .from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                           .and(CATALOG_COLLECTIONS.NAME.in(all.subList(i, Math.min(i + 500, all.size())))))
                    .orderBy(order)
                    .fetch()) {
                out.put(r.value1(), r.value2());
            }
        }
        return out;
    }

    /** Splits the live pre-filter rows into the rewrite, merge and refused classes (each sorted by tumbler). */
    private void classifyStaleNotes(DSLContext ctx, String tenant, List<org.jooq.Record4<String, String, String, Long>> rows,
                                           List<StaleNote> rewrite, List<StaleNote> merge, List<StaleNote> refused) {
        List<StaleNote> candidates = new ArrayList<>();
        java.util.Set<String> collections = new java.util.TreeSet<>();
        for (var r : rows) {
            if (NoteUri.isNote(r.value2()) && !r.value3().isBlank()) collections.add(r.value3());
        }
        Map<String, String> contentTypes = contentTypesOf(ctx, tenant, collections);
        for (var r : rows) {
            String tumbler = r.value1();
            String uri = r.value2();
            String coll = r.value3();
            Long collId = r.value4();
            if (!NoteUri.isNote(uri)) continue;           // file-routed residue: never a note
            String scheme = uri.startsWith(NoteUri.NOTE) ? NoteUri.NOTE : NoteUri.LEGACY;
            String x = NoteUri.collectionOf(uri);
            boolean hasTitleSlash = uri.indexOf('/', scheme.length()) >= 0;
            // The label is read by the id (RDR-229 P4.0 stage B), so a row whose registry row is gone reads a blank label with its id
            // still set: that is an unregistered collection, not a malformed row. Only a row with neither label nor id names no collection.
            if (x == null || x.isEmpty() || (coll.isBlank() && collId == null) || !hasTitleSlash) {
                refused.add(new StaleNote(tumbler, uri, coll, null, "malformed", null));
            } else if (coll.isBlank() || !contentTypes.containsKey(coll)) {
                // No registry row: the content type cannot be read, so the row is never proven a note.
                refused.add(new StaleNote(tumbler, uri, coll, null, "unregistered_collection", null));
            } else if (FILE_ROUTED_CONTENT_TYPES.contains(contentTypes.get(coll))) {
                refused.add(new StaleNote(tumbler, uri, coll, null, "file_routed_collection", null));
            } else if (!"knowledge".equals(contentTypes.get(coll))) {
                // unknown (the hygiene walks' untyped rows), quarantine-* and any other type: not proven a note.
                refused.add(new StaleNote(tumbler, uri, coll, null, "unproven_content_type", null));
            } else {
                candidates.add(new StaleNote(tumbler, uri, coll,
                    NoteUri.NOTE + coll + uri.substring(scheme.length() + x.length()), null, null));
            }
        }
        Map<String, String[]> holders = liveUriHolders(ctx, tenant,
            candidates.stream().map(StaleNote::newUri).collect(java.util.stream.Collectors.toSet()));
        Map<String, List<StaleNote>> byTarget = new HashMap<>();
        for (StaleNote c : candidates) {
            String[] holder = holders.get(c.newUri());
            if (holder != null && !holder[0].equals(c.tumbler())) {
                merge.add(new StaleNote(c.tumbler(), c.uri(), c.collection(), c.newUri(), "twin", holder[0]));
            } else {
                byTarget.computeIfAbsent(c.newUri(), k -> new ArrayList<>()).add(c);
            }
        }
        for (List<StaleNote> group : byTarget.values()) {
            if (group.size() == 1) {
                rewrite.add(group.get(0));
                continue;
            }
            group.sort(Comparator.comparing(StaleNote::tumbler));
            for (StaleNote c : group) {
                String other = group.stream().map(StaleNote::tumbler).filter(t -> !t.equals(c.tumbler())).findFirst().orElse(null);
                merge.add(new StaleNote(c.tumbler(), c.uri(), c.collection(), c.newUri(), "sibling", other));
            }
        }
        Comparator<StaleNote> byTumbler = Comparator.comparing(StaleNote::tumbler);
        rewrite.sort(byTumbler);
        merge.sort(byTumbler);
        refused.sort(byTumbler);
    }

    private static void noteUriRepairStage(String stage) {
        var hook = noteUriRepairHookForTests;
        if (hook != null) hook.accept(stage);
    }

    /**
     * The write half of {@link #repairStaleNoteUris}: lock, re-read, re-check, then rewrite the catalog, aspect and
     * highlight rows of {@code chosen} in the caller's transaction. Returns how many catalog rows were rewritten and the
     * ledger of every row changed (table, key, old and new URI), which is the caller's only undo record.
     */
    private Rewritten rewriteStaleNotes(DSLContext ctx, String tenant, List<StaleNote> chosen) {
        if (chosen.isEmpty()) return new Rewritten(0, List.of());
        // RDR-229 P3.5a lock order (RenameGuard#runRename): the collections' registry rows first (FOR SHARE, below), then the document
        // rows; this locked the documents FOR UPDATE first, the reverse of every writer and verb
        // RDR-229: a collection retyped since the census is no longer proven a note collection. Read the rows that still
        // are AND hold a share lock on them until this transaction ends, so a concurrent upsertCollection that would retype
        // one waits for the repair to commit instead of landing between this read and the UPDATE. Sorted by name, as
        // lockDocumentRowsSorted sorts by tumbler, so two repairs (or a repair and an upsert) take them in one order.
        // The read goes through CollectionRegistry (FOR SHARE, in collection_id order, recorded in the transaction's memo for the writer census).
        java.util.Set<String> stillKnowledge = new java.util.HashSet<>();
        for (CollectionRow r : CollectionRegistry.readSharedForWrite(ctx, tenant, chosen.stream().map(StaleNote::collection).distinct().toList())) {
            if ("knowledge".equals(r.contentType())) stillKnowledge.add(r.label());
        }
        lockDocumentRowsSorted(ctx, tenant, true, chosen.stream().map(StaleNote::tumbler).toArray(String[]::new));
        noteUriRepairStage("locked");
        // Re-read under the lock: a row that moved or died since the census is left to the next pass.
        record Fresh(String uri, String collection) {}
        Map<String, Fresh> fresh = new HashMap<>();
        for (var r : ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SOURCE_URI, CollectionIdReads.docLabel(gate3))
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENTS.TUMBLER.in(chosen.stream().map(StaleNote::tumbler).toList()))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetch()) {
            if (stillKnowledge.contains(r.value3())) fresh.put(r.value1(), new Fresh(r.value2(), r.value3()));
        }
        List<StaleNote> rows = new ArrayList<>();
        for (StaleNote c : chosen) {
            var f = fresh.get(c.tumbler());
            if (f != null && c.uri().equals(f.uri()) && c.collection().equals(f.collection())) rows.add(c);
        }
        if (rows.isEmpty()) return new Rewritten(0, List.of());
        Map<String, String[]> holders = liveUriHolders(ctx, tenant, rows.stream().map(StaleNote::newUri).toList());
        for (StaleNote c : rows) {
            String[] holder = holders.get(c.newUri());
            if (holder != null && !holder[0].equals(c.tumbler())) {
                throw new SourceUriCollision("repairing the stale note URI of " + c.tumbler(), c.newUri(), holder[0], holder[1]);
            }
        }
        noteUriRepairStage("checked");

        org.jooq.Row3<String, String, String>[] docRows = rows.stream()
            .map(c -> DSL.row(c.tumbler(), c.uri(), c.newUri())).toArray(org.jooq.Row3[]::new);
        var docVals = DSL.values(docRows).asTable("v", "tumbler", "old_uri", "new_uri");
        int updated;
        // A JDBC savepoint, so a refusal by the live-uri index leaves the transaction usable long enough to NAME the
        // row that took the URI: RLS hides the index's own detail line (the key value) from the service role.
        java.sql.Connection conn = ctx.configuration().connectionProvider().acquire();
        try {
            java.sql.Savepoint sp = conn.setSavepoint();
            try {
                updated = ctx.update(CATALOG_DOCUMENTS)
                    .set(CATALOG_DOCUMENTS.SOURCE_URI, docVals.field("new_uri", String.class))
                    .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                    .from(docVals)
                    .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                           .and(CATALOG_DOCUMENTS.TUMBLER.eq(docVals.field("tumbler", String.class)))
                           .and(CATALOG_DOCUMENTS.SOURCE_URI.eq(docVals.field("old_uri", String.class)))
                           .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                    .execute();
            } catch (org.jooq.exception.IntegrityConstraintViolationException e) {
                // A live row took a target URI between the check above and this UPDATE.
                if (!String.valueOf(e.getMessage()).contains(DOCUMENTS_LIVE_SOURCE_URI)) throw e;
                conn.rollback(sp);
                Map<String, String[]> late = liveUriHolders(ctx, tenant, rows.stream().map(StaleNote::newUri).toList());
                for (StaleNote c : rows) {
                    String[] holder = late.get(c.newUri());
                    if (holder != null && !holder[0].equals(c.tumbler())) {
                        throw new SourceUriCollision("repairing the stale note URI of " + c.tumbler(), c.newUri(),
                            holder[0], holder[1]);
                    }
                }
                throw e;     // the index refused and no holder is visible: not ours to explain
            }
        } catch (java.sql.SQLException se) {
            throw new IllegalStateException("stale note URI repair: savepoint failed", se);
        } finally {
            ctx.configuration().connectionProvider().release(conn);
        }
        if (updated != rows.size()) {
            throw new IllegalStateException("stale note URI repair rewrote " + updated + " of " + rows.size()
                + " locked catalog rows; rolled back");
        }
        noteUriRepairStage("catalog_updated");

        List<Map<String, Object>> ledger = new ArrayList<>();
        for (StaleNote c : rows) ledger.add(ledgerEntry("catalog_documents", c.tumbler(), null, c.uri(), c.newUri()));
        Map<String, StaleNote> byDoc = new HashMap<>();
        for (StaleNote c : rows) byDoc.put(c.tumbler(), c);
        List<String> docIds = new ArrayList<>(byDoc.keySet());
        // A satellite belongs to a document by doc_id alone (see the repairStaleNoteUris javadoc: no satellite can lack
        // one), and its URI is rewritten by its own value, which for a knowledge note is derived from its source path.
        List<org.jooq.Row2<Long, String>> aspectRows = new ArrayList<>();
        for (var a : ctx.select(DOCUMENT_ASPECTS.ID, DOCUMENT_ASPECTS.DOC_ID, DOCUMENT_ASPECTS.SOURCE_URI)
                .from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(DOCUMENT_ASPECTS.DOC_ID.in(docIds)))
                .fetch()) {
            retargetSatellite(byDoc.get(a.value2()), a.value3()).ifPresent(u -> {
                aspectRows.add(DSL.row(a.value1(), u));
                ledger.add(ledgerEntry("document_aspects", Long.toString(a.value1()), a.value2(), a.value3(), u));
            });
        }
        if (!aspectRows.isEmpty()) {
            var v = DSL.values(aspectRows.toArray(new org.jooq.Row2[0])).asTable("v", "id", "new_uri");
            ctx.update(DOCUMENT_ASPECTS)
                .set(DOCUMENT_ASPECTS.SOURCE_URI, v.field("new_uri", String.class))
                .set(DOCUMENT_ASPECTS.COLLECTION_ID, CatalogIdStamps.keepAspectId(gate3))
                .from(v)
                .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(DOCUMENT_ASPECTS.ID.eq(v.field("id", Long.class))))
                .execute();
        }
        List<org.jooq.Row2<Long, String>> highlightRows = new ArrayList<>();
        for (var h : ctx.select(DOCUMENT_HIGHLIGHTS.ID, DOCUMENT_HIGHLIGHTS.DOC_ID, DOCUMENT_HIGHLIGHTS.SOURCE_URI)
                .from(DOCUMENT_HIGHLIGHTS)
                .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(tenant).and(DOCUMENT_HIGHLIGHTS.DOC_ID.in(docIds)))
                .fetch()) {
            retargetSatellite(byDoc.get(h.value2()), h.value3()).ifPresent(u -> {
                highlightRows.add(DSL.row(h.value1(), u));
                ledger.add(ledgerEntry("document_highlights", Long.toString(h.value1()), h.value2(), h.value3(), u));
            });
        }
        if (!highlightRows.isEmpty()) {
            var v = DSL.values(highlightRows.toArray(new org.jooq.Row2[0])).asTable("v", "id", "new_uri");
            ctx.update(DOCUMENT_HIGHLIGHTS)
                .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, v.field("new_uri", String.class))
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, CatalogIdStamps.keepHighlightId(gate3))
                .from(v)
                .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(tenant).and(DOCUMENT_HIGHLIGHTS.ID.eq(v.field("id", Long.class))))
                .execute();
        }
        noteUriRepairStage("written");
        return new Rewritten(updated, ledger);
    }

    /** A satellite row's own new URI: its value with the collection the note left replaced by the one it lives in. */
    private static java.util.Optional<String> retargetSatellite(StaleNote doc, String satelliteUri) {
        if (doc == null || satelliteUri == null) return java.util.Optional.empty();
        String from = NoteUri.collectionOf(doc.uri());
        String moved = NoteUri.retarget(satelliteUri, from, doc.collection());
        return moved.equals(satelliteUri) ? java.util.Optional.empty() : java.util.Optional.of(moved);
    }

    /** Per-merge link-rewrite outcome: see {@link #remapLinksForMerge}. */
    public record LinkRemapCounts(int remapped, int collapsed, int dropped) {}

    /** One touching-row rewrite that collides with an existing canonical-side
     *  link — the info {@link #remapLinksForMerge}'s batched collapse INSERT
     *  needs, captured while the row is still readable (it is about to be
     *  deleted). */
    private record LinkCollapse(
        long doomedId, String newFrom, String newTo, String linkType,
        String fromSpan, String toSpan, String createdBy,
        java.time.OffsetDateTime createdAt, String metaJson
    ) {}

    /**
     * Rewrite every {@code catalog_links} row touching *duplicateTumbler*
     * onto *canonicalTumbler*, inside the CALLER's transaction (nexus-z4rpi
     * follow-up: a merge that moves identity but strands the graph is only
     * half a merge — the nexus-z0lu4 cleanup that motivated this bead had to
     * remap 47 edges by hand).
     *
     * <p>Set-based rather than per-row (nexus-z4rpi round 2, scale): reads
     * every touching row and every existing canonical-side edge in TWO
     * queries, classifies each touching row in Java (cheap — string-keyed
     * lookups against an in-memory set, no per-row DB round trip), then
     * applies the result in a HANDFUL of bulk statements regardless of how
     * many links are involved:
     * <ol>
     *   <li><b>Self-links</b> (see below) — ONE bulk DELETE.</li>
     *   <li><b>Plain renames</b> — up to two bulk UPDATEs (one for rows
     *       where the duplicate was {@code from_tumbler}, one for {@code
     *       to_tumbler}), each {@code WHERE id IN (...)} over every
     *       non-colliding row on that side.</li>
     *   <li><b>Collapses</b> — ONE multi-row {@code INSERT ... ON CONFLICT
     *       DO UPDATE} covering every colliding row, using the EXACT SAME
     *       {@link #LNK_META_FOLD} SQL fragment {@link #upsertLink} uses for
     *       its {@code created=False} merge (per-row semantics are
     *       unchanged by batching — Postgres resolves {@code EXCLUDED} per
     *       VALUES row, not once for the whole statement), followed by ONE
     *       bulk DELETE of the doomed source rows.</li>
     * </ol>
     *
     * <p><b>Why no touching row can collide with another touching row</b>
     * (the fact that makes batching safe without re-deriving collisions
     * after each write, the way the old per-row loop did): a collision
     * requires two rows sharing the SAME rewritten {@code (from_tumbler,
     * to_tumbler, link_type)} key. A touching row's rewrite changes only
     * the endpoint that WAS *duplicateTumbler*; the other endpoint is
     * untouched. Two touching rows can therefore only collide if they
     * already shared {@code (from_tumbler, to_tumbler, link_type)} before
     * the rewrite — impossible, {@code catalog_links}' own unique key
     * forbids two live rows at the same key. So every collision is between
     * a touching row and a PRE-EXISTING, non-touching canonical-side edge,
     * which is exactly what the {@code canonicalEdges} query below reads.
     *
     * <p>For every row where {@code from_tumbler} or {@code to_tumbler}
     * equals *duplicateTumbler* (both directions, and regardless of whether
     * the OTHER endpoint is duplicate, canonical, or a third document):
     * <ul>
     *   <li><b>Self-link:</b> if substituting *canonicalTumbler* for
     *       *duplicateTumbler* would make {@code from_tumbler ==
     *       to_tumbler}, the row is DELETED (dropped), never rewritten into
     *       a self-referencing edge — covers both a duplicate-to-canonical
     *       edge (the two documents being merged already linked to each
     *       other) and a pre-existing duplicate-to-duplicate self-link.
     *       Identified directly by a WHERE predicate, no read needed.</li>
     *   <li><b>Collision:</b> if a link already exists at the rewritten
     *       key on the canonical's OWN edges (read once, before any write),
     *       the two are collapsed: {@code from_span}/{@code to_span} take
     *       the rewritten row's values, {@code created_by} is NOT
     *       overwritten (the existing link's original creator is kept),
     *       and the rewritten row's {@code created_by}/metadata fold into
     *       the survivor's {@code metadata['co_discovered_by']}.</li>
     *   <li><b>Otherwise:</b> a plain in-place rename of the row's
     *       endpoint(s) — no collision, nothing to collapse.</li>
     * </ul>
     *
     * <p>Runs entirely on *ctx* — the SAME transaction {@link
     * #mergeDocuments} is already inside — so a failure in ANY of this
     * method's statements rolls back every link change together with the
     * document writes around it and with any of this method's OWN earlier
     * statements that already executed, not just the ones still pending.
     *
     * @return per-outcome counts: how many rows were plainly remapped,
     *         collapsed into an existing link, or dropped as a self-link
     */
    LinkRemapCounts remapLinksForMerge(
        DSLContext ctx, String tenant, String duplicateTumbler, String canonicalTumbler
    ) {
        // STEP 1: self-links -- identified purely by predicate (no read
        // needed) and dropped in ONE bulk DELETE. Covers the exact
        // duplicate<->canonical edge (either direction) and a pre-existing
        // duplicate<->duplicate self-link.
        Condition selfLinkAfterRewrite =
            CATALOG_LINKS.FROM_TUMBLER.eq(duplicateTumbler).and(CATALOG_LINKS.TO_TUMBLER.eq(canonicalTumbler))
            .or(CATALOG_LINKS.FROM_TUMBLER.eq(canonicalTumbler).and(CATALOG_LINKS.TO_TUMBLER.eq(duplicateTumbler)))
            .or(CATALOG_LINKS.FROM_TUMBLER.eq(duplicateTumbler).and(CATALOG_LINKS.TO_TUMBLER.eq(duplicateTumbler)));
        int dropped = ctx.deleteFrom(CATALOG_LINKS)
            .where(CATALOG_LINKS.TENANT_ID.eq(tenant).and(selfLinkAfterRewrite))
            .execute();

        // STEP 2: every remaining row touching the duplicate (self-links
        // already gone, so from==duplicate XOR to==duplicate here).
        var touching = ctx.select(CATALOG_LINKS.ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER,
                CATALOG_LINKS.LINK_TYPE, CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN,
                CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
            .from(CATALOG_LINKS)
            .where(CATALOG_LINKS.TENANT_ID.eq(tenant)
                   .and(CATALOG_LINKS.FROM_TUMBLER.eq(duplicateTumbler)
                        .or(CATALOG_LINKS.TO_TUMBLER.eq(duplicateTumbler))))
            .fetch();
        if (touching.isEmpty()) {
            return new LinkRemapCounts(0, 0, dropped);
        }

        // STEP 3: the canonical's OWN existing edges -- ONE query, used to
        // classify every touching row's collision status in Java instead of
        // one fetchExists() per row. Per the javadoc above, a touching row
        // can only ever collide with a row IN THIS SET, never with another
        // touching row.
        var canonicalEdges = ctx.select(CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE)
            .from(CATALOG_LINKS)
            .where(CATALOG_LINKS.TENANT_ID.eq(tenant)
                   .and(CATALOG_LINKS.FROM_TUMBLER.eq(canonicalTumbler)
                        .or(CATALOG_LINKS.TO_TUMBLER.eq(canonicalTumbler))))
            .fetch();
        Set<String> existingCanonicalKeys = new HashSet<>();
        for (var e : canonicalEdges) {
            existingCanonicalKeys.add(linkKey(
                e.get(CATALOG_LINKS.FROM_TUMBLER), e.get(CATALOG_LINKS.TO_TUMBLER), e.get(CATALOG_LINKS.LINK_TYPE)));
        }

        List<Long> fromRenameIds = new ArrayList<>();
        List<Long> toRenameIds = new ArrayList<>();
        List<LinkCollapse> collapses = new ArrayList<>();
        for (var row : touching) {
            long id = row.get(CATALOG_LINKS.ID);
            String fromT = row.get(CATALOG_LINKS.FROM_TUMBLER);
            String toT = row.get(CATALOG_LINKS.TO_TUMBLER);
            String linkType = row.get(CATALOG_LINKS.LINK_TYPE);
            boolean dupIsFrom = duplicateTumbler.equals(fromT);
            String newFrom = dupIsFrom ? canonicalTumbler : fromT;
            String newTo = dupIsFrom ? toT : canonicalTumbler;

            if (existingCanonicalKeys.contains(linkKey(newFrom, newTo, linkType))) {
                collapses.add(new LinkCollapse(id, newFrom, newTo, linkType,
                    row.get(CATALOG_LINKS.FROM_SPAN), row.get(CATALOG_LINKS.TO_SPAN),
                    row.get(CATALOG_LINKS.CREATED_BY), row.get(CATALOG_LINKS.CREATED_AT), row.get(F_LNK_META)));
            } else if (dupIsFrom) {
                fromRenameIds.add(id);
            } else {
                toRenameIds.add(id);
            }
        }

        // STEP 4: plain renames -- up to two bulk UPDATEs, one per side.
        int remapped = 0;
        if (!fromRenameIds.isEmpty()) {
            remapped += ctx.update(CATALOG_LINKS).set(CATALOG_LINKS.FROM_TUMBLER, canonicalTumbler)
                .where(CATALOG_LINKS.ID.in(fromRenameIds)).execute();
        }
        if (!toRenameIds.isEmpty()) {
            remapped += ctx.update(CATALOG_LINKS).set(CATALOG_LINKS.TO_TUMBLER, canonicalTumbler)
                .where(CATALOG_LINKS.ID.in(toRenameIds)).execute();
        }

        // STEP 5: collapses -- ONE multi-row INSERT ... ON CONFLICT DO
        // UPDATE (same fold upsertLink's created=False path uses, per row,
        // via EXCLUDED), then ONE bulk DELETE of the doomed source rows.
        int collapsed = 0;
        if (!collapses.isEmpty()) {
            var first = collapses.get(0);
            var step = ctx.insertInto(CATALOG_LINKS,
                    CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER,
                    CATALOG_LINKS.LINK_TYPE, CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN,
                    CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
                .values(DSL.val(tenant), DSL.val(first.newFrom()), DSL.val(first.newTo()), DSL.val(first.linkType()),
                        DSL.val(nne(first.fromSpan())), DSL.val(nne(first.toSpan())),
                        DSL.val(nne(first.createdBy())), DSL.val(first.createdAt()), jsonbVal(first.metaJson()));
            for (int i = 1; i < collapses.size(); i++) {
                var c = collapses.get(i);
                step = step.values(DSL.val(tenant), DSL.val(c.newFrom()), DSL.val(c.newTo()), DSL.val(c.linkType()),
                        DSL.val(nne(c.fromSpan())), DSL.val(nne(c.toSpan())),
                        DSL.val(nne(c.createdBy())), DSL.val(c.createdAt()), jsonbVal(c.metaJson()));
            }
            step.onConflict(CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER,
                             CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE)
                .doUpdate()
                .set(CATALOG_LINKS.FROM_SPAN, EX_LNK_FSPAN)
                .set(CATALOG_LINKS.TO_SPAN, EX_LNK_TSPAN)
                .set(F_LNK_META, LNK_META_FOLD)
                .execute();
            List<Long> doomedIds = collapses.stream().map(LinkCollapse::doomedId).toList();
            ctx.deleteFrom(CATALOG_LINKS).where(CATALOG_LINKS.ID.in(doomedIds)).execute();
            collapsed = collapses.size();
        }

        return new LinkRemapCounts(remapped, collapsed, dropped);
    }

    /** Delimited join key for a (from, to, type) link identity — {@code \0}
     *  cannot appear in a tumbler or link type, so this cannot false-match
     *  across a field boundary the way plain concatenation could. */
    private static String linkKey(String from, String to, String type) {
        return from + '\u0000' + to + '\u0000' + type;
    }

    /**
     * Look up tumbler by (physical_collection, file_path). Returns null if not found.
     *
     * <p>nexus-h77a2: restores the retired local arm's {@code (file_path = ? OR
     * title = ?)} probe — the engine had narrowed to {@code file_path} only, so
     * a doc registered with {@code title == abs_path} (the aspect worker's
     * {@code _canonicalize_source_path} live path) never resolved.
     *
     * <p><b>wji11 disposition (settled, do not re-litigate):</b> the retired
     * local arm ALSO preferred {@code metadata.doc_id} over the tumbler in its
     * return value. That preference is NOT restored here. nexus-wji11 (Hal,
     * 2026-07-26) settled the tumbler as the ONLY document identity, and this
     * method already returns {@code TUMBLER} alone — under that ruling, that is
     * correct, not a gap. Legacy 16-char {@code doc_id} callers migrate to the
     * tumbler; they do not get a doc_id back from this lookup.
     *
     * <p>Also restores the local arm's {@code LIMIT 1} semantics: {@code
     * fetchOne()} on a duplicate (collection, file_path) throws {@code
     * TooManyRowsException} where the local arm quietly returned one row.
     * {@code orderBy(TUMBLER)} makes the "one row" choice deterministic
     * (lowest tumbler wins) rather than an arbitrary row order.
     */
    public String lookupDocByCollectionAndPath(String tenant, String collection, String filePath) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
                       .where(CollectionIdReads.docIs(gate3, tenant, collection)
                           .and(CATALOG_DOCUMENTS.FILE_PATH.eq(filePath).or(CATALOG_DOCUMENTS.TITLE.eq(filePath)))
                           .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                       .orderBy(CATALOG_DOCUMENTS.TUMBLER)
                       .limit(1)
                       .fetchOne();
            return r != null ? r.value1() : null;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // LINKS
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Upsert a link. Returns {@code true} when the row was newly INSERTed (created),
     * {@code false} when the ON CONFLICT path merged into an existing link — the
     * created-vs-merged signal the local {@code Catalog.link} returns (RDR-168
     * nexus-njrcn.3). The {@code (xmax = 0)} RETURNING predicate is the standard Postgres
     * idiom: a freshly inserted row has {@code xmax = 0}; a row reached via DO UPDATE does not.
     *
     * <p><b>Alias resolution and the merge race (nexus-z4rpi rounds 3-4, code
     * review 2026-09-23).</b> {@code from_tumbler}/{@code to_tumbler} are
     * resolved AND locked together by {@link #resolveAndLockLinkEndpoints} —
     * a link addressed at an ALIAS lands on the CANONICAL target, the same
     * rule {@code aliasTarget()}/{@link #buildUpdateDocumentQuery} already
     * enforce for {@code /update} (nexus-ekaxn): the write is about the
     * document, not about the specific pointer that named it, so it follows
     * the chain. Round 3 locked the RAW endpoints before resolving; round 4
     * closed the gap that left open — a raw endpoint that is itself an
     * already-settled alias pointing at a document concurrently being
     * merged elsewhere was not serialized against that merge at all, since
     * the lock sat on the alias row, not the row the merge was about to
     * touch. {@link #resolveAndLockLinkEndpoints} locks the RESOLVED target
     * instead (with a bounded re-resolve-and-retry loop for the case where a
     * merge aliases the candidate between the unlocked resolve and the
     * lock), in the SAME sorted-tumbler order {@link #mergeDocuments} locks
     * FOR UPDATE — FOR KEY SHARE conflicts with FOR UPDATE, so a link write
     * racing a merge of one of its endpoints serializes against it either
     * way: this call's lock blocks until the merge commits (and then
     * resolves the POST-merge alias_of, landing on the canonical — the link
     * never survives unremapped), or the merge's lock blocks until this
     * call commits (and {@link #remapLinksForMerge}'s own read then sees
     * the freshly-written row and remaps it in the same pass).
     *
     * <p><b>Self-links (nexus-z4rpi round 4, batch-4 item 1).</b> Resolution
     * can make {@code from} and {@code to} equal even when the RAW request
     * named two different tumblers — a link between a duplicate and its own
     * canonical, or between two documents both aliased to the same
     * canonical. This is DELIBERATELY NOT refused: an explicit self-link on
     * UNRESOLVED input was never refused here either (no {@code from == to}
     * guard existed before this round, and {@code
     * ReadShapeViewsTest} seeds a raw self-link as a fixture, so the schema
     * already treats {@code from == to} as an accepted shape). Refusing it
     * only after alias resolution would make the SAME logical request
     * (link these two names) succeed or fail depending on which alias
     * state happened to be true when it ran — a worse inconsistency than
     * allowing a self-link. {@link #remapLinksForMerge} already drops
     * exactly this shape when a LATER merge creates it on an existing link
     * row; a self-link created directly here is symmetric with that.
     */
    public boolean upsertLink(String tenant, Map<String, Object> lnk) {
        String metaJson = jsonOrNull(lnk.get("metadata"));
        boolean allowDangling = Boolean.TRUE.equals(lnk.get("allow_dangling"))
            || "true".equalsIgnoreCase(String.valueOf(lnk.get("allow_dangling")));
        String rawFrom = s(lnk, "from_tumbler");
        String rawTo = s(lnk, "to_tumbler");
        return tenantScope.withTenant(tenant, ctx -> {
            ResolvedLinkEndpoints resolved = resolveAndLockLinkEndpoints(ctx, tenant, rawFrom, rawTo);
            String fromT = resolved.from();
            String toT = resolved.to();
            if (!allowDangling) {
                List<String> missing = new ArrayList<>(2);
                if (!resolved.fromLive()) missing.add("from_tumbler");
                if (!resolved.toLive()) missing.add("to_tumbler");
                if (!missing.isEmpty()) {
                    throw new DanglingEndpointException(missing,
                        "dangling link endpoint: " + String.join(", ", missing)
                        + " does not resolve to a live catalog document"
                        + " (from_tumbler=" + fromT + " to_tumbler=" + toT + ")."
                        + " Pass allow_dangling=true to write the edge anyway.");
                }
            }
            try {
                var rec = ctx.insertInto(CATALOG_LINKS,
                        CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                        CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
                   .values(DSL.val(tenant),
                           DSL.val(fromT), DSL.val(toT), DSL.val(s(lnk,"link_type")),
                           DSL.val(nne(s(lnk,"from_span"))), DSL.val(nne(s(lnk,"to_span"))),
                           DSL.val(nne(s(lnk,"created_by"))), DSL.val(createdAtOrNow(s(lnk,"created_at"))),
                           jsonbVal(metaJson))
                   .onConflict(CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE)
                   .doUpdate()
                   .set(CATALOG_LINKS.FROM_SPAN, EX_LNK_FSPAN)
                   .set(CATALOG_LINKS.TO_SPAN, EX_LNK_TSPAN)
                   // nexus-s4e1n: created_by is DELIBERATELY NOT SET on the merge
                   // path. A second creator of the same edge does not take over the
                   // attribution — it is folded into meta['co_discovered_by'] below.
                   .set(F_LNK_META,  LNK_META_FOLD)
                   // nexus-xtmtf: CATALOG_LINKS (generated) carries a real CatalogLinksRecord
                   // shape, unlike the old hand-built Table<?>. .returning(Field...) on a
                   // recognized table returns the table's OWN record shape with the extra
                   // expression appended, so position 0 is no longer our boolean expression
                   // (jOOQ logs "API misuse ... not present in table" and get(0,...) silently
                   // reads the wrong column). .returningResult(...) requests EXACTLY this
                   // field and nothing else, independent of the table's real column list.
                   // nexus-zrcj7: retired from a raw DSL.field("(xmax = 0)", ...)
                   // literal onto a safely-quoted dynamic identifier reference
                   // (DSL.field(DSL.name(...), type) -- this class's own
                   // established idiom for a column jOOQ codegen does not model,
                   // here Postgres's xmax system column) plus DSL.field(Condition)
                   // to convert the resulting Condition back to a Field<Boolean>
                   // (confirmed via Context7, jOOQ 3.21 manual's boolean-column
                   // page -- Condition and Field<Boolean> convert both directions).
                   .returningResult(DSL.field(
                       DSL.field(DSL.name("xmax"), SQLDataType.INTEGER).eq(0)))
                   .fetchOne();
                return rec != null && Boolean.TRUE.equals(rec.value1());
            } catch (org.jooq.exception.DataAccessException e) {
                // nexus-tk070.p1 (RDR-194 § D2): allow_dangling=true skips the
                // liveness check above, but the row still has to satisfy
                // fk_catalog_links_from_document / fk_catalog_links_to_document
                // (catalog-032-links-tumbler-fk.xml) — a link to a TOMBSTONED
                // document still writes (the row exists), a link to a tumbler
                // with NO row at all now raises SQLSTATE 23503 here. Map it to
                // the SAME DanglingEndpointException the liveness check above
                // throws, so CatalogHandler's existing catch
                // (400 {"code":"dangling_endpoint"}) covers both paths with no
                // handler change, and http_catalog_client.py's translation to
                // ValueError (:2044-2049) keeps working unchanged.
                if (SqlConstraints.violatesAnyFk(e,
                        "fk_catalog_links_from_document", "fk_catalog_links_to_document")) {
                    String constraint = SqlConstraints.violated(e);
                    List<String> missing = "fk_catalog_links_from_document".equals(constraint)
                        ? List.of("from_tumbler") : List.of("to_tumbler");
                    throw new DanglingEndpointException(missing,
                        "dangling link endpoint: " + String.join(", ", missing)
                        + " does not resolve to any catalog document"
                        + " (from_tumbler=" + fromT
                        + " to_tumbler=" + toT + ").");
                }
                throw e;
            }
        });
    }

    /**
     * nexus-9ssih — a link whose endpoint does not resolve to a LIVE document.
     * Two sources, same exception type (nexus-tk070.p1, RDR-194 § D2 added
     * the second): {@link #upsertLink}'s own inline liveness check (built
     * from {@link #resolveAndLockLinkEndpoints}'s result) throws it directly
     * when {@code allow_dangling} is unset; the SAME method's catch throws it
     * when {@code allow_dangling=true} bypassed that check but the write still
     * violated {@code fk_catalog_links_from_document}/{@code _to_document} —
     * a tumbler with NO {@code catalog_documents} row at all, as opposed to a
     * TOMBSTONED one (which satisfies the FK and writes).
     *
     * <p>Extends {@link IllegalArgumentException} so the handler's existing
     * ladder already maps it to 400; {@link #missing()} lets the wire response
     * name which side dangles, which is what the client needs to distinguish
     * this from any other 400 (the auto-linker counts
     * {@code skipped_missing_endpoint} off exactly this signal — the local
     * {@code link_if_absent} raised {@code ValueError} for it, and the service
     * path silently wrote the dangling edge instead).
     */
    public static final class DanglingEndpointException extends IllegalArgumentException {
        private static final long serialVersionUID = 1L;
        private final transient List<String> missing;

        DanglingEndpointException(List<String> missing, String message) {
            super(message);
            this.missing = List.copyOf(missing);
        }

        /** Which endpoint fields dangle: {@code from_tumbler}, {@code to_tumbler}, or both. */
        public List<String> missing() {
            return missing;
        }
    }

    /** Delete a link by (from, to, type). Returns deleted count. */
    public int deleteLink(String tenant, String fromT, String toT, String linkType) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.deleteFrom(CATALOG_LINKS)
               .where(CATALOG_LINKS.FROM_TUMBLER.eq(fromT).and(CATALOG_LINKS.TO_TUMBLER.eq(toT)).and(CATALOG_LINKS.LINK_TYPE.eq(linkType)))
               .execute()
        );
    }

    /** Links from a tumbler, optionally filtered by link_type. */
    /**
     * Links from a tumbler, optionally filtered by a SET of link types (server-side IN).
     * RDR-168 nexus-njrcn.5: lets multi-type callers filter in SQL instead of fetching
     * every edge and filtering client-side (the high-fan-out over-fetch). Pass {@code null}
     * (or empty) for no type filter, a singleton list for one type.
     */
    public List<Map<String, Object>> linksFrom(String tenant, String fromTumbler, List<String> linkTypes) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition where = CATALOG_LINKS.FROM_TUMBLER.eq(fromTumbler);
            if (linkTypes != null && !linkTypes.isEmpty()) where = where.and(CATALOG_LINKS.LINK_TYPE.in(linkTypes));
            return ctx.select(CATALOG_LINKS.ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                               CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
                      .from(CATALOG_LINKS).where(where).fetch()
                      .map(r -> linkRow(r.value1(), r.value2(), r.value3(), r.value4(),
                                        r.value5(), r.value6(), r.value7(), r.value8(), r.value9()));
        });
    }

    /** Links to a tumbler, optionally filtered by a SET of link types (RDR-168 njrcn.5). */
    public List<Map<String, Object>> linksTo(String tenant, String toTumbler, List<String> linkTypes) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition where = CATALOG_LINKS.TO_TUMBLER.eq(toTumbler);
            if (linkTypes != null && !linkTypes.isEmpty()) where = where.and(CATALOG_LINKS.LINK_TYPE.in(linkTypes));
            return ctx.select(CATALOG_LINKS.ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                               CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
                      .from(CATALOG_LINKS).where(where).fetch()
                      .map(r -> linkRow(r.value1(), r.value2(), r.value3(), r.value4(),
                                        r.value5(), r.value6(), r.value7(), r.value8(), r.value9()));
        });
    }

    /** Query links with optional filters. */
    public List<Map<String, Object>> queryLinks(String tenant, String fromT, String toT,
                                                 String linkType, String createdBy,
                                                 String createdAtBefore, int limit, int offset,
                                                 String direction, String tumbler) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition cond = DSL.trueCondition();
            if (fromT != null && !fromT.isBlank())         cond = cond.and(CATALOG_LINKS.FROM_TUMBLER.eq(fromT));
            if (toT != null && !toT.isBlank())             cond = cond.and(CATALOG_LINKS.TO_TUMBLER.eq(toT));
            if (linkType != null && !linkType.isBlank())   cond = cond.and(CATALOG_LINKS.LINK_TYPE.eq(linkType));
            if (createdBy != null && !createdBy.isBlank()) cond = cond.and(CATALOG_LINKS.CREATED_BY.eq(createdBy));
            if (createdAtBefore != null && !createdAtBefore.isBlank())
                // nexus-4j80w, updated by nexus-cefa1.2 (catalog-031-2-links-created-at):
                // created_at is timestamptz NULL now, not TEXT NOT NULL DEFAULT ''. A
                // NULL created_at (the former ''-sentinel — never-stamped pre-fix rows,
                // and any legitimately-unset row) is UNMATCHABLE by `< :before` for free
                // under standard SQL NULL comparison semantics — no explicit ne("")/
                // IS NOT NULL guard needed any more; PostgreSQL never lets `NULL < x`
                // evaluate TRUE. The removed guard's intent (never let an unstamped row
                // match every before-filter) is preserved automatically. createdAtBefore
                // itself is caller input — strict-parsed, garbage is a 400 (see
                // parseCreatedAtBeforeStrict), never a silently-dropped filter.
                cond = cond.and(CATALOG_LINKS.CREATED_AT.lessThan(parseCreatedAtBeforeStrict(createdAtBefore)));
            // direction + tumbler: filter by tumbler in the appropriate column(s)
            if (tumbler != null && !tumbler.isBlank()) {
                String dir = direction != null ? direction : "both";
                Condition tCond;
                if ("out".equals(dir)) {
                    tCond = CATALOG_LINKS.FROM_TUMBLER.eq(tumbler);
                } else if ("in".equals(dir)) {
                    tCond = CATALOG_LINKS.TO_TUMBLER.eq(tumbler);
                } else {
                    tCond = CATALOG_LINKS.FROM_TUMBLER.eq(tumbler).or(CATALOG_LINKS.TO_TUMBLER.eq(tumbler));
                }
                cond = cond.and(tCond);
            }
            return ctx.select(CATALOG_LINKS.ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                               CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
                      .from(CATALOG_LINKS).where(cond).orderBy(CATALOG_LINKS.ID)
                      .limit(limit <= 0 ? 200 : limit).offset(offset).fetch()
                      .map(r -> linkRow(r.value1(), r.value2(), r.value3(), r.value4(),
                                        r.value5(), r.value6(), r.value7(), r.value8(), r.value9()));
        });
    }

    /** Delete links matching filters. Returns deleted count. */
    public int bulkDeleteLinks(String tenant, String fromT, String toT,
                                String linkType, String createdBy, String createdAtBefore) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition cond = DSL.trueCondition();
            if (fromT != null && !fromT.isBlank())         cond = cond.and(CATALOG_LINKS.FROM_TUMBLER.eq(fromT));
            if (toT != null && !toT.isBlank())             cond = cond.and(CATALOG_LINKS.TO_TUMBLER.eq(toT));
            if (linkType != null && !linkType.isBlank())   cond = cond.and(CATALOG_LINKS.LINK_TYPE.eq(linkType));
            if (createdBy != null && !createdBy.isBlank()) cond = cond.and(CATALOG_LINKS.CREATED_BY.eq(createdBy));
            if (createdAtBefore != null && !createdAtBefore.isBlank())
                // nexus-4j80w / nexus-cefa1.2: same NULL-is-unmatchable guard as
                // queryLinks — see that call site for the full rationale. This is
                // the destructive twin (bulk_unlink); a NULL created_at (former
                // ''-sentinel) still cannot match `< :before`, so it still cannot
                // be swept by any --created-at-before call.
                cond = cond.and(CATALOG_LINKS.CREATED_AT.lessThan(parseCreatedAtBeforeStrict(createdAtBefore)));
            return ctx.deleteFrom(CATALOG_LINKS).where(cond).execute();
        });
    }

    /**
     * The default graph-traversal link-type allow-list (nexus-ybj1b).
     *
     * <p>A faithful port of {@code catalog_links._filter_link_types}'s default
     * branch — the SERVER is the owner now, because the Python local path it
     * mirrors is RDR-158 P4 retirement debt.
     *
     * <p>Note this is an ALLOW-list, not "everything except
     * implements-heuristic". That distinction is load-bearing and is the local
     * contract: a CUSTOM link type is also excluded from default traversal,
     * and callers who want it must name it in {@code link_types} (or pass
     * {@code include_heuristic}). Implementing this as a deny-list would look
     * equivalent on the heuristic repro and silently diverge on custom types.
     *
     * <p>Why any of it exists (nexus-6ppk): {@code implements-heuristic} is
     * auto-emitted whenever a code chunk's symbols match an RDR's terminology,
     * so high-traffic infrastructure RDRs accumulate 500-660 inbound heuristic
     * edges each. The 2026-05-08 production probe measured 15,490 of them —
     * 66% of all 23,582 links — which drowns the ~6% hand-curated edges and
     * makes the node cap return mostly noise.
     */
    private static final List<String> DEFAULT_GRAPH_LINK_TYPES = List.of(
        "cites", "implements", "relates", "contains",
        "supersedes", "describes", "quotes", "comments",
        "formalizes", "same-as");

    /**
     * Port-parity sweep D8 (nexus-t7m8e comment, 2026-08-01): the local arm's
     * {@code _MAX_GRAPH_NODES} cap (catalog_links.py, pre-RDR-158-P4-deletion),
     * ported verbatim. graphBFS had no node cap — an unbounded BFS on a large
     * graph. Depth cap (see {@code Math.min(maxDepth, 3)} in {@link #graphBFS})
     * is applied BEFORE this node limit so the lowest-depth nodes always
     * survive truncation; truncation itself is ordered by (min_depth, tumbler)
     * so the surviving set is deterministic across repeated calls.
     */
    private static final int MAX_GRAPH_NODES = 500;

    /**
     * BFS graph traversal from seed tumblers.
     * Mirrors Catalog.graph() / Catalog.graph_many(): breadth-first up to maxDepth hops.
     *
     * @param seeds      starting tumblers
     * @param linkTypes  empty = server default (see below); non-empty = only these types
     * @param direction  "out"=from only, "in"=to only, "both"=both
     * @param maxDepth   BFS depth cap (1-3)
     * @return map with "nodes" (list of tumblers) and "edges" (list of link maps)
     */
    public Map<String, Object> graphBFS(String tenant, List<String> seeds,
                                         List<String> linkTypes, String direction, int maxDepth) {
        return graphBFS(tenant, seeds, linkTypes, direction, maxDepth, false);
    }

    /**
     * BFS graph traversal, honouring {@code includeHeuristic} (nexus-ybj1b).
     *
     * <p>THE DEFECT THIS CLOSES. {@code Catalog.graph}/{@code graph_many}
     * exclude {@code implements-heuristic} by default and let callers opt back
     * in. The HTTP client sent the flag with the comment "forwarded to service
     * for future support; currently informational" — and the server read only
     * {@code link_types}, so {@code include_heuristic} appeared NOWHERE in
     * this module. Both directions were broken: the default did not exclude
     * (the 2:1 flood was silently reinstated for every service-mode user, on
     * the 6.0 default backend) and the opt-in was indistinguishable from it.
     *
     * <p>A flag the client sends and the server ignores is a silent contract
     * break, which is why this is fixed server-side where the traversal and
     * the semantics both live, rather than by having the client enumerate
     * types — that stopgap only works when the caller supplied none, and turns
     * "all types except one" into a list that goes stale as link types are
     * added.
     *
     * <p>Three cases, matching {@code _filter_link_types} exactly:
     * <ul>
     *   <li>caller named types — they win untouched, heuristic included if
     *       they asked for it. The caller knows what they want.</li>
     *   <li>no types, {@code includeHeuristic} — no filter at all, every type.</li>
     *   <li>no types, default — {@link #DEFAULT_GRAPH_LINK_TYPES}.</li>
     * </ul>
     */
    public Map<String, Object> graphBFS(String tenant, List<String> seeds,
                                         List<String> linkTypes, String direction, int maxDepth,
                                         boolean includeHeuristic) {
        return graphBFS(tenant, seeds, linkTypes, direction, maxDepth, includeHeuristic, null);
    }

    /**
     * The traversal role of a catalog link type (nexus-jypmj.18), the engine copy of the client's
     * {@code traversal_policy._ROLE_OF_LINK_TYPE}: {@code cites}, {@code quotes} and {@code supersedes} are
     * {@code citation}; {@code implements} and {@code implements-heuristic} are {@code implementation};
     * anything else, or null, is {@code related}. A client-side test pins the two tables to each other.
     */
    public static String linkRole(String linkType) {
        if (linkType == null) return "related";
        return switch (linkType) {
            case "cites", "quotes", "supersedes" -> "citation";
            case "implements", "implements-heuristic" -> "implementation";
            default -> "related";
        };
    }

    /** Rank among roles, lower is better: the client's {@code _ROLE_RANK}. */
    private static int roleRank(String role) {
        return switch (role) {
            case "citation" -> 0;
            case "implementation" -> 1;
            default -> 2;
        };
    }

    private static void mergeRole(Map<String, String> roleOf, String tumbler, String role) {
        String prev = roleOf.get(tumbler);
        if (prev == null || roleRank(role) < roleRank(prev)) roleOf.put(tumbler, role);
    }

    /**
     * BFS graph traversal with an optional scope predicate that runs BEFORE the node cut
     * (RDR-232 section 3, nexus-jypmj.1.13).
     *
     * <p>THE DEFECT THIS CLOSES. The cut keeps the 500 lowest {@code (min_depth, tumbler)} nodes of the whole
     * reachable set, so a scoped caller whose walk reaches hundreds of out-of-scope documents (code, mostly)
     * received a response those documents had already filled; the client dropped them afterwards and could
     * not give the slots back (measured: 243 of the 500 nodes of one live walk were out of scope).
     *
     * <p>WHAT {@code scope} DOES. When non-null, every NON-SEED node the predicate does not admit is removed
     * from the ordered set before the cut, so the 500 slots are spent on in-scope nodes only. It does not
     * stop the walk: an out-of-scope node still RELAYS (A -> R -> B reaches B), because the client has always
     * judged scope on the nodes it keeps, never on the path. The consequence is stated, not hidden: an edge
     * is returned only when both endpoints survive, so a node reached only through a removed relay arrives
     * without an edge, and the client ranks it by what is left (no link distance, role {@code related}).
     * Seeds are never removed: they are the documents the walk starts from, and the client applies the
     * scope to them itself.
     *
     * <p>THE WALK FIELDS (nexus-jypmj.18). Because a relay's edges vanish with it, the client cannot recompute
     * a survivor's link distance or role from the edges it receives, so a non-null {@code scope} also adds
     * {@code node_walk: {tumbler: {depth, role}}} for every returned node: {@code depth} is the BFS depth from
     * the nearest seed (seeds 0), {@code role} the best role ({@code citation}, then {@code implementation},
     * then {@code related}) among the links from the previous level into that node, absent for a seed. It is
     * what the client computes over a complete edge set, so a removed relay no longer changes it.
     *
     * <p>THE MARKER. A non-null {@code scope} adds {@code scope_filter:{applied:true, kind, ...,
     * dropped_out_of_scope:N}} to the result, where {@code kind} is {@code "collections"} with a
     * {@code collection_count}, or {@code "subtree"} with the {@code subtree} value; {@code N} counts the nodes
     * the predicate removed. A null
     * {@code scope} adds nothing, so a request without the predicate is byte-identical to before. An engine
     * that predates this method ignores the request key and returns no marker, which is how a client tells
     * "the predicate ran" from "the predicate was ignored" without trusting the HTTP status.
     */
    public Map<String, Object> graphBFS(String tenant, List<String> seeds,
                                         List<String> linkTypes, String direction, int maxDepth,
                                         boolean includeHeuristic, GraphScopeFilter scope) {
        if (seeds == null || seeds.isEmpty()) {
            return scope == null
                ? Map.of("nodes", List.of(), "edges", List.of())
                : Map.of("nodes", List.of(), "edges", List.of(), "scope_filter", scope.marker(0));
        }
        int depth = Math.min(Math.max(maxDepth, 1), 3);
        final List<String> effectiveTypes =
            (linkTypes != null && !linkTypes.isEmpty()) ? linkTypes
            : includeHeuristic                          ? List.of()
            :                                             DEFAULT_GRAPH_LINK_TYPES;

        return tenantScope.withTenant(tenant, ctx -> {
            // nexus-t7m8e leg (a)/(b): both endpoints of every traversed edge
            // must be a LIVE document. INNER-joining CATALOG_DOCUMENTS on both
            // from_tumbler and to_tumbler with deleted_at IS NULL closes two
            // defects at once: (i) an edge naming a tumbler absent from the
            // final node set (tombstoned OR never registered — a dangling
            // reference) is never emitted, and (ii) a tombstoned document can
            // no longer act as a live RELAY (A -> D(tombstoned) -> B is no
            // longer reachable at depth 2 just because D is invisible — the
            // join excludes the A->D and D->B edges alike, so D never enters
            // the frontier).
            var fromDocs = CATALOG_DOCUMENTS.as("cd_bfs_from");
            var toDocs   = CATALOG_DOCUMENTS.as("cd_bfs_to");

            Map<String, Integer> depthOf = new LinkedHashMap<>();
            for (String s : seeds) depthOf.put(s, 0);
            Set<String> visited = new LinkedHashSet<>(seeds);
            List<Map<String, Object>> edges = new ArrayList<>();
            Set<String> frontier = new LinkedHashSet<>(seeds);
            // RDR-229 P4.0 stage B: a collection set matches the document's collection id (a document keeps its old name after a
            // one-row rename, and P4.1 drops the name column): the ids of the set's labels, and each node's id (filled only when a
            // scope predicate is present; a seed need not appear on any edge and is never judged). null for a subtree scope.
            final java.util.Set<Long> scopeIds = scope != null ? scope.idsOf(ctx, tenant) : null;
            Map<String, Long> collectionIdOf = new java.util.HashMap<>();
            // nexus-jypmj.18: the best role among the links from the previous BFS level into each non-seed
            // node (see linkRole / mergeRole).
            Map<String, String> roleOf = new java.util.HashMap<>();

            for (int d = 0; d < depth && !frontier.isEmpty(); d++) {
                Set<String> next = new LinkedHashSet<>();
                List<String> fl = new ArrayList<>(frontier);

                Condition dirCond;
                if ("out".equals(direction)) {
                    dirCond = CATALOG_LINKS.FROM_TUMBLER.in(fl);
                } else if ("in".equals(direction)) {
                    dirCond = CATALOG_LINKS.TO_TUMBLER.in(fl);
                } else {
                    dirCond = CATALOG_LINKS.FROM_TUMBLER.in(fl).or(CATALOG_LINKS.TO_TUMBLER.in(fl));
                }
                if (!effectiveTypes.isEmpty()) {
                    dirCond = dirCond.and(CATALOG_LINKS.LINK_TYPE.in(effectiveTypes));
                }

                var rows = ctx.select(CATALOG_LINKS.ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                                       CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META,
                                       // nexus-jypmj.1.13: both endpoints' collection ids ride the join the
                                       // walk already makes, so the scope predicate costs no extra query.
                                       fromDocs.PHYSICAL_COLLECTION_ID, toDocs.PHYSICAL_COLLECTION_ID)
                              .from(CATALOG_LINKS)
                              .join(fromDocs).on(fromDocs.TUMBLER.eq(CATALOG_LINKS.FROM_TUMBLER))
                              .join(toDocs).on(toDocs.TUMBLER.eq(CATALOG_LINKS.TO_TUMBLER))
                              .where(dirCond
                                     .and(fromDocs.DELETED_AT.isNull())
                                     .and(toDocs.DELETED_AT.isNull()))
                              .fetch();
                for (var r : rows) {
                    Map<String, Object> lm = linkRow(r.value1(), r.value2(), r.value3(), r.value4(),
                                                      r.value5(), r.value6(), r.value7(), r.value8(), r.value9());
                    edges.add(lm);
                    String fromT = (String) lm.get("from_tumbler");
                    String toT   = (String) lm.get("to_tumbler");
                    if (scope != null) {
                        collectionIdOf.putIfAbsent(fromT, r.value10());
                        collectionIdOf.putIfAbsent(toT, r.value11());
                    }
                    if (!visited.contains(fromT)) { next.add(fromT); visited.add(fromT); depthOf.put(fromT, d + 1); }
                    if (!visited.contains(toT))   { next.add(toT);   visited.add(toT);   depthOf.put(toT, d + 1); }
                    // nexus-jypmj.18: a node first reached this round takes the best role among the links from
                    // the frontier into it. A link reaches a node only from a frontier endpoint, so the other
                    // endpoint being in the frontier is what makes this link one of those.
                    String role = linkRole((String) lm.get("link_type"));
                    if (frontier.contains(toT) && depthOf.get(fromT) == d + 1) mergeRole(roleOf, fromT, role);
                    if (frontier.contains(fromT) && depthOf.get(toT) == d + 1) mergeRole(roleOf, toT, role);
                }
                frontier = next;
            }

            // nexus-t7m8e leg (c): the 500-node cap, ported from the local arm
            // (_MAX_GRAPH_NODES). Depth cap already applied above (the BFS ran
            // at most `depth` rounds); ordering the FULL reachable set by
            // (min_depth, tumbler) before truncating means the lowest-depth
            // nodes always survive and the surviving 500 are deterministic
            // across repeated calls on the same graph.
            // nexus-jypmj.1.13: the scope predicate runs HERE, before the cut, so the 500 slots below are
            // spent on nodes the caller can use. Seeds (depth 0) are exempt.
            final Set<String> seedSet = new java.util.HashSet<>(seeds);
            int droppedOutOfScope = 0;
            List<String> candidates = new ArrayList<>(visited.size());
            for (String t : visited) {
                if (scope != null && !seedSet.contains(t) && !scope.admits(null, collectionIdOf.get(t), scopeIds, t)) {
                    droppedOutOfScope++;
                } else {
                    candidates.add(t);
                }
            }
            List<String> ordered = candidates.stream()
                .sorted(Comparator
                    .comparingInt((String t) -> depthOf.getOrDefault(t, Integer.MAX_VALUE))
                    .thenComparing(Comparator.naturalOrder()))
                .toList();
            boolean atOrOverCap = ordered.size() >= MAX_GRAPH_NODES;
            Set<String> surviving = new LinkedHashSet<>(
                atOrOverCap ? ordered.subList(0, MAX_GRAPH_NODES) : ordered);
            if (atOrOverCap) {
                log.warn("event=graph_node_limit tenant={} visited={} max_nodes={}",
                          tenant, ordered.size(), MAX_GRAPH_NODES);
            }

            List<Map<String, Object>> survivingEdges = edges.stream()
                .filter(e -> surviving.contains((String) e.get("from_tumbler"))
                          && surviving.contains((String) e.get("to_tumbler")))
                .toList();

            List<Map<String, Object>> nodes = new ArrayList<>();
            if (!surviving.isEmpty()) {
                nodes = ctx.select(documentFields(gate3)).from(CATALOG_DOCUMENTS)
                           .where(CATALOG_DOCUMENTS.TUMBLER.in(new ArrayList<>(surviving)).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                           .fetch().map(r -> docRowFromRecord(r.intoMap()));
            }
            if (scope == null) return Map.of("nodes", nodes, "edges", survivingEdges);
            // nexus-jypmj.18: with the predicate, a node reached only through a removed relay arrives
            // without an edge, so its depth and role ride beside the nodes: the BFS depth from the nearest
            // seed and the best role of the links that reached it at that depth. Computed over every live
            // edge the walk saw, not only the survivors.
            Map<String, Object> nodeWalk = new LinkedHashMap<>();
            for (String t : surviving) {
                Map<String, Object> w = new LinkedHashMap<>();
                w.put("depth", depthOf.get(t));
                String role = roleOf.get(t);
                if (role != null) w.put("role", role);
                nodeWalk.put(t, w);
            }
            return Map.of("nodes", nodes, "edges", survivingEdges,
                          "scope_filter", scope.marker(droppedOutOfScope),
                          "node_walk", nodeWalk);
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // DOCUMENT CHUNKS MANIFEST
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * RDR-191 (Hal ruling 2026-08-12): every manifest writer below requires
     * an explicit, caller-supplied {@code collection} — no default, no
     * inference, no silent omission. Shared guard so the refusal message is
     * identical across every entry point.
     */
    private static void requireNonBlank(String value, String fieldName) {
        if (value == null || value.isBlank()) {
            throw new IllegalArgumentException("'" + fieldName + "' is required and must be non-blank");
        }
    }

    /**
     * The ONE way a transaction that writes {@code catalog_document_chunks} rows is opened
     * (nexus-wbfpw.66): {@link TenantScope#withTenant} under {@link DeadlockRetry}, so a 40P01
     * against a concurrent chunk writer is retried instead of surfacing.
     *
     * <p><b>Why these writers can deadlock.</b> A statement that drops an owner row fires
     * vectors-021-3's statement triggers, which lock the dropped chunk rows
     * ({@code FOR NO KEY UPDATE}, in key order) AFTER the statement has locked the manifest rows. A
     * writer that already holds one of those chunk rows (the content upsert, a metadata refresh, the
     * sweep) and then asks for one of the manifest rows closes a cycle. Key-ordering cannot rule
     * that out, because the two locks sit on two tables taken in opposite order, so the whole
     * transaction is retried.
     *
     * <p><b>Contract for {@code work}</b>, which runs once per attempt and is re-run from scratch
     * after Postgres has already rolled the victim back:
     * <ul>
     *   <li>it must be only the database transaction; nothing it does outside the database may
     *       happen inside it, because a retry would repeat it. A process-wide counter, a log line
     *       that means "this happened", or a result handed to the caller are collected into
     *       per-attempt holders that are ZEROED AT THE TOP of {@code work}, and acted on only after
     *       this method returns (the same discipline as {@code PgVectorRepository}'s raced-embed
     *       tally);</li>
     *   <li>it must not itself be reached from inside another {@link DeadlockRetry}: a nested retry
     *       multiplies attempts ({@code MAX_ATTEMPTS} squared) and re-runs the outer attempt's
     *       earlier work. None of the callers of this repository is under one.</li>
     * </ul>
     * {@link DeadlockRetry} retries SQLSTATE 40P01 only. Any other error, 55P03 ({@code lock_timeout})
     * included, propagates on the first attempt, and so does a 40P01 that is still there after
     * {@code MAX_ATTEMPTS}. The post-commit sweep transaction ({@link #runSweepTransaction}) is NOT
     * routed through here: it deletes chunk rows rather than writing the manifest, and it already
     * fails open (a deadlock there is reported as {@code sweep_failed}, never an error).
     */
    private <T> T manifestWriteTxn(String tenant, String context, Function<DSLContext, T> work) {
        return DeadlockRetry.run(context, () -> tenantScope.withTenant(tenant, work));
    }

    /**
     * Per-attempt tally of the raced embeds {@link #upsertManifestChunkVectors} detects (RDR-222
     * Phase 0): a chash the caller found ABSENT and paid to embed, already committed by another
     * writer when this write's insert ran. The process-wide counter and the log line are acted on by
     * {@link #flush} only after the transaction has COMMITTED, so a deadlock-retried attempt cannot
     * count the same race twice.
     */
    private static final class RacedEmbeds {
        long raced;
        int embedded;
        final List<String> sample = new ArrayList<>();

        /** Zero at the top of every attempt. */
        void reset() {
            raced = 0;
            embedded = 0;
            sample.clear();
        }

        /** Call once, after the writing transaction has committed. */
        void flush(String collection) {
            if (raced > 0) {
                log.info("event=upsert_embed_raced collection={} raced={} embedded={} raced_chashes={}",
                        collection, raced, embedded, String.join(",", sample));
                RacedEmbedActivity.record(raced);
            }
        }
    }

    /**
     * Replace manifest for docId with the provided rows (atomic delete +
     * insert), stamping {@code collection} on every row.
     *
     * @param collection caller-supplied collection (RDR-191, Hal ruling
     *                   2026-08-12) — required, non-blank. The engine
     *                   stamps it verbatim; it never infers one.
     */
    public void writeManifest(String tenant, String docId, String collection, List<Map<String, Object>> rows) {
        requireNonBlank(collection, "collection");
        RenameFollow.run(collection, gate -> manifestWriteTxn(tenant, "catalog.writeManifest " + collection, ctx -> {
            writeManifestRows(ctx, tenant, docId, collection, gate, rows);
            return null;
        }));
    }

    /**
     * Shared REPLACE body (the document's rows become the provided rows, by diff:
     * see {@link ManifestReplace}) used by both {@link #writeManifest} (one doc per transaction) and
     * {@link #writeManifestMany} (N docs, one transaction each). Assumes
     * {@code ctx} is already scoped to {@code tenant}. Folds
     * {@code documents.chunk_count = rows.size()} in the SAME transaction
     * (nexus-b6enc F5 — previously only {@code writeManifestMany} folded the
     * count, so the single-doc REPLACE left a stale count behind).
     */
    /**
     * RDR-191 (Hal ruling 2026-08-12, nexus-zqlmo/nexus-71gw2 final form):
     * writers SEND the collection; the engine STAMPS it verbatim, NEVER
     * infers it. {@code catalog_document_chunks.collection} is NOT NULL
     * with no sentinel and no DEFAULT (catalog-025-collection-not-null.xml).
     * This closes the whole prior defect class in one stroke — nexus-s13u0
     * (a write against an unregistered {@code doc_id} silently succeeding),
     * nexus-9kj5j ({@code chunk_count} desync from a per-row SKIP), and
     * nexus-c30ew (a stamped-but-unverified collection quarantining a
     * still-referenced chunk) were all artifacts of the engine trying to
     * GUESS a collection it was never told. There is nothing left to guess:
     * every manifest writer below takes an explicit, required {@code
     * collection} parameter and stamps it on every row, uniformly.
     *
     * <p>The ONE per-document fact still worth checking before writing is
     * existence: a write against a {@code doc_id} with no {@code
     * catalog_documents} row at all must still fail loud, exactly as the
     * pre-catalog-025 {@code fk-001} FK violation did — propagated as
     * {@link DocumentNotFoundException}, caught by {@code writeManifestMany}'s
     * per-doc handler (nexus-fhhwf) and recorded in {@code failed_doc_ids}
     * for its callers, or thrown directly out of the single-doc writers. A
     * GHOST document (a real row with no {@code physical_collection}) is no
     * longer a special case at all — it is registered, so it exists, so its
     * rows are stamped with the caller-supplied collection exactly like any
     * other document's.
     *
     * <p>nexus-23wlw: DELIBERATELY NOT tombstone-filtered. Every other read
     * gained {@code deleted_at IS NULL} because a tombstone must be invisible
     * to readers; this is not a reader. Its only callers are the manifest
     * WRITE paths ({@code writeManifestRows}, {@code appendManifestChunks},
     * and the two import-chunk paths), which legitimately write manifests
     * for documents whose live state an ETL/import leg does not control. If
     * a future caller uses this as a read, filter it there rather than here.
     *
     * <p>nexus-eg5gx: this is NOT "the ONE unfiltered read in this class" —
     * that claim went stale the moment other deliberate exemptions were
     * documented ({@code highestChildSeq}, {@code upsertDocument}, {@code
     * manifestRowCount}, {@code renameCollectionTxn}). The authoritative,
     * exhaustive list is {@link TombstoneFilterGateTest#TOMBSTONE_EXEMPT} —
     * consult that table, not a count claimed in any one method's javadoc.
     *
     * @throws DocumentNotFoundException {@code docId} has no {@code
     *         catalog_documents} row.
     */
    // TOMBSTONE-EXEMPT (nexus-mqd6t): manifest WRITE-path helper, not a
    // reader -- see the javadoc above. NOT listed in
    // TombstoneFilterGateTest.TOMBSTONE_EXEMPT (nexus-j862l, RDR-191 GATE-2
    // follow-up): this EXISTS check reads via ctx.fetchExists(ctx.selectOne()
    // ...), which is structurally outside that gate's scan (keyed off
    // .select(/.selectFrom(/.selectCount(/.selectDistinct(, never
    // .selectOne() -- same category as strandedChunkCount/hasProtectingManifest
    // below and PgVectorRepository.liveChunksCondition). The exemption
    // rationale itself is unchanged and still applies; only the mechanism
    // that would need to record it does not reach this shape.
    private static void requireDocumentExists(DSLContext ctx, String tenant, String docId) {
        boolean exists = ctx.fetchExists(ctx.selectOne().from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
            .and(CATALOG_DOCUMENTS.TUMBLER.eq(docId)));
        if (!exists) {
            throw new DocumentNotFoundException(docId,
                "manifest write refused: document not registered: " + docId);
        }
    }

    /**
     * nexus-p5qk8 (GH #1397 field report): manifest writes must refresh the
     * parent document's indexed_at. Before this, a chunk backfill (nx index
     * --force repairing chunk_count=0 ghosts) left indexed_at frozen at the
     * original ghost registration date — misleading repair provenance.
     */
    private static void stampIndexedAt(DSLContext ctx, String tenant, String docId, Gate3 gate3) {
        // nexus-cefa1.2: indexed_at is timestamptz now (catalog-031-1-documents-temporal)
        // — bind OffsetDateTime.now(UTC) directly, no string formatting needed. MAX()'d
        // as a real timestamp by collection_health_meta, not lexicographically.
        //
        // nexus-eldyi: guarded with deleted_at IS NULL — the non-resurrection
        // rule buildUpdateDocumentQuery enforces was bypassed here, so a
        // manifest write against a tombstoned doc_id still stamped its
        // indexed_at. ADVISORY write (a provenance timestamp, not data the
        // manifest count depends on): a 0-row no-op is the correct outcome,
        // no typed refusal needed — unlike the manifest ROW writers below,
        // which fail loud (see writeManifestRows / appendManifestChunks /
        // purgeManifest).
        ctx.update(CATALOG_DOCUMENTS)
           .set(CATALOG_DOCUMENTS.INDEXED_AT,
                java.time.OffsetDateTime.now(java.time.ZoneOffset.UTC))
           .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
           .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
           .and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
           .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
           .execute();
    }

    /**
     * Refused write against a tombstoned document (nexus-eldyi). Thrown by the
     * manifest ROW writers ({@link #writeManifestRows}, {@link
     * #appendManifestChunks}, {@link #purgeManifest}) when their guarded
     * CATALOG_DOCUMENTS update affects 0 rows BECAUSE the target is
     * tombstoned — distinct from "tumbler unknown". These three are void or
     * return an UNRELATED count (deleted catalog_document_chunks rows, not
     * the guarded documents-row update), so a silent no-op here would
     * misreport success on a data-bearing write; a per-int-return-value
     * writer (setAlias) does not need this — the caller already sees the honest 0.
     *
     * <p>"Tumbler unknown" itself is no longer a single, universal contract
     * across these three (RDR-191 nexus-s13u0). {@link #purgeManifest} does
     * not take a collection at all and still stays a silent 0/no-op for a
     * doc_id that was never registered. {@link #writeManifestRows} and
     * {@link #appendManifestChunks} (and the two import-chunk paths) take
     * the caller-supplied {@code collection} directly — no resolution — but
     * still call {@link #requireDocumentExists}, which throws {@link
     * DocumentNotFoundException} — not this class — for that same case: the
     * NOT NULL {@code collection} column left no null value to silently
     * write, so a nonexistent doc_id must fail the same way it did before
     * catalog-025 (an fk-001 FK violation), not the tombstone shape.
     */
    public static final class TombstonedDocumentException extends IllegalStateException {
        private static final long serialVersionUID = 1L;

        TombstonedDocumentException(String docId, String message) {
            super(message);
        }
    }

    /**
     * Refused manifest write against a doc_id with no {@code
     * catalog_documents} row at all (RDR-191 nexus-s13u0). Thrown by {@link
     * #requireDocumentExists} — the manifest writers' shared existence
     * check, run after {@link #requireNonBlank} validates the caller-
     * supplied {@code collection} — distinct from a GHOST document (which
     * has a row, just no {@code physical_collection}; a ghost document's
     * manifest rows are stamped with whatever {@code collection} the
     * caller passes, unconditionally, exactly like any other document's).
     * Before catalog-025-collection-not-null.xml made {@code
     * catalog_document_chunks.collection} NOT NULL, this same case
     * was caught by PostgreSQL's own fk-001 FK on {@code (tenant_id,
     * doc_id)} when the INSERT ran with the caller-supplied {@code
     * collection}; {@code writeManifestMany}'s per-doc
     * {@code catch} (nexus-fhhwf) classified that SQLException and recorded
     * the doc_id in {@code failed_doc_ids}. Throwing this explicitly, before
     * the INSERT, preserves that same failure shape and the same per-doc
     * isolation — it is caught nowhere in this class and propagates to
     * every caller (the {@code writeManifestMany} loop, or directly out of
     * {@code writeManifest}/{@code appendManifestChunks}/{@code
     * importChunk}/{@code importChunksBatch} for their single-doc callers)
     * exactly as that FK violation used to.
     */
    public static final class DocumentNotFoundException extends IllegalStateException {
        private static final long serialVersionUID = 1L;

        DocumentNotFoundException(String docId, String message) {
            super(message);
        }
    }

    /** The closed {@code reason} a refused document move reports (RDR-210 Phase 6 Step 1). */
    public static final String MOVE_PRECONDITION_FAILED = "move_precondition_failed";

    /**
     * RDR-231 step 4: the stable prefix of the {@code reason} a re-embed move reports when the document's rewritten
     * {@code source_uri} is held by another live document ({@link SourceUriCollision}, passed through by {@link
     * #failureDetail}). The holder's tumbler follows the prefix; the re-embed runner maps the prefix to a per-document
     * skip that keeps the holder.
     */
    public static final String MOVE_SOURCE_URI_TAKEN = "move refused: source_uri taken by ";

    /**
     * RDR-210 Phase 6 Step 1: a document move was refused because the document is no longer what the
     * caller read: its manifest chashes changed, or its manifest no longer names the source collection
     * (a client re-indexed it, deleted it or wrote it elsewhere since). Typed, and listed in {@link
     * #failureDetail}'s pass-through, so the response says {@link #MOVE_PRECONDITION_FAILED} instead
     * of the generic "internal error"; the job counts that reason as a skip and any other as a failed
     * batch. The message IS the reason; {@link #changed()} (closed vocabulary {@code manifest_changed},
     * {@code collection_changed}) is for the server-side log only.
     */
    public static final class MovePreconditionFailedException extends IllegalStateException {
        private static final long serialVersionUID = 1L;
        private final String changed;

        MovePreconditionFailedException(String docId, String changed) {
            super(MOVE_PRECONDITION_FAILED);
            this.changed = changed;
        }

        /** Which half of the precondition failed. */
        public String changed() {
            return changed;
        }
    }

    /**
     * RDR-210 Phase 6 Step 1, the internal parameter of the combined write that makes it a MOVE: the
     * collection the documents leave, and per document the manifest chashes (in position order) the
     * caller read. Engine-internal: no HTTP route builds one.
     *
     * <p>{@code jobId} is the re-embed job the move belongs to, or null for a move that belongs to none. With a
     * job, each document's move transaction also records the move against the job
     * ({@link ReembedJobRepository#recordMoveInTxn}), so a document and its record commit or roll back together.
     */
    record DocumentMove(String sourceCollection, Map<String, List<String>> expectedChashes, java.util.UUID jobId) {
        /** A move that belongs to no job. */
        DocumentMove(String sourceCollection, Map<String, List<String>> expectedChashes) {
            this(sourceCollection, expectedChashes, null);
        }

        DocumentMove {
            requireNonBlank(sourceCollection, "sourceCollection");
            if (expectedChashes == null) {
                throw new IllegalArgumentException("'expectedChashes' is required for a document move");
            }
            Map<String, List<String>> copy = new LinkedHashMap<>();
            for (var e : expectedChashes.entrySet()) {
                List<String> hex = new ArrayList<>(e.getValue().size());
                for (String c : e.getValue()) hex.add(c.toLowerCase(java.util.Locale.ROOT));
                copy.put(e.getKey(), List.copyOf(hex));
            }
            expectedChashes = Map.copyOf(copy);
        }

        /**
         * A caller bug, not a client race: the rows the caller supplies for a document must be exactly
         * the chashes it says it read, in position order, since the move writes those rows and the
         * precondition then compares the CURRENT manifest to the same list. A document with no entry, or
         * rows that disagree with its entry, is refused before anything is embedded or written.
         */
        @SuppressWarnings("unchecked")
        void requireRowsMatchExpected(List<Map<String, Object>> docs) {
            if (docs == null) return;
            for (Map<String, Object> d : docs) {
                String docId = s(d, "doc_id");
                List<String> want = expectedChashes.get(docId);
                if (want == null) {
                    throw new IllegalArgumentException("move precondition missing for document: " + docId);
                }
                List<Map<String, Object>> rows = d.get("rows") instanceof List<?> l
                    ? (List<Map<String, Object>>) l : List.of();
                List<Map<String, Object>> byPosition = new ArrayList<>(rows);
                for (Map<String, Object> r : byPosition) {
                    if (i(r, "position") == null || s(r, "chash") == null) {
                        throw new IllegalArgumentException("move rows for " + docId
                            + " need a position and a chash on every row");
                    }
                }
                byPosition.sort(java.util.Comparator.comparingInt(r -> i(r, "position")));
                List<String> have = new ArrayList<>(byPosition.size());
                for (Map<String, Object> r : byPosition) have.add(s(r, "chash").toLowerCase(java.util.Locale.ROOT));
                if (!want.equals(have)) {
                    throw new IllegalArgumentException("move rows for " + docId
                        + " do not match the chashes the caller read (" + have.size() + " rows, "
                        + want.size() + " expected)");
                }
            }
        }
    }

    /**
     * Does *docId* exist AND carry a non-null deleted_at (nexus-eldyi)? Used
     * ONLY after a guarded UPDATE already returned 0 rows — an extra read on
     * the rare refusal path, never on the common live-doc path.
     */
    private static boolean isTombstonedDocument(DSLContext ctx, String tenant, String docId) {
        return ctx.fetchExists(ctx.selectOne().from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
            .and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
            .and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull()));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // nexus-11gh6 rev 2: per-(tenant, collection) manifest-insert-vs-sweep
    // advisory gate. T2 nexus/design-11gh6-sweep-write-skew-closure [21768]
    // (critic-approved, T2 nexus/critique-design-11gh6-sweep-gate-2026-08-08
    // [21774]). See {@link #runSweepTransaction} for what this closes and
    // what it does not.
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * SWEEPER-side acquisition-wait bound (nexus-11gh6 rev 2 §5.2): how long
     * a sweep transaction waits to ACQUIRE the EXCLUSIVE gate before giving
     * up with a catchable {@code 55P03} — fail-open (the chunk survives,
     * the doc is counted in {@code sweep_skipped}). Distinct from {@link
     * #SWEEP_STATEMENT_TIMEOUT_MS} below, which bounds how long the gate is
     * HELD once granted — rev 1 of the design conflated the two (critic
     * Significant finding, resolved in rev 2). An adjustable backstop, not
     * a load-bearing constant.
     */
    private static final String SWEEP_GATE_LOCK_TIMEOUT_MS = "2000";

    /**
     * SWEEPER-side per-DELETE-statement HOLD bound (nexus-11gh6 rev 2 §5.2,
     * corrected post-implementation-review 2026-08-08 — T2 nexus/review-
     * 11gh6-gate-2026-08-08 [21797] Significant finding, independently
     * confirmed empirically by the critic against live PostgreSQL 17: {@code
     * statement_timeout} resets its clock at the START of EACH statement,
     * not once per transaction).
     *
     * <p>PRE-RDR-191, {@link #runSweepTransaction} issued up to THREE
     * sequential DELETE statements (one per dim table) under ONE
     * {@code set_config} call, so this constant bounded each of the three
     * INDIVIDUALLY, not their sum: the worst-case EXCLUSIVE-hold duration for
     * one sweeping doc was up to {@code 3 * SWEEP_STATEMENT_TIMEOUT_MS}
     * (~15s at the default), not 1x — and the worst-case writer STALL was
     * therefore {@code (sweeps queued ahead, bounded by flush_concurrency) *
     * 3 * SWEEP_STATEMENT_TIMEOUT_MS}, not the {@code queued *
     * SWEEP_STATEMENT_TIMEOUT_MS} formula rev 2 §5.2 and the rev-2-delta
     * critique (T2 nexus/critique-design-11gh6-sweep-gate-2026-08-08 [21774]
     * §1(c)) both stated.
     *
     * <p>POST-RDR-191 (nexus-o8dil.48): {@code chunks_384/768/1024} unified
     * into one {@code nexus.chunks} table, so {@link #sweepChunks} issues a
     * SINGLE DELETE per sweeping doc, not three. The 3x worst-case bound
     * above is HISTORICAL — the true worst-case EXCLUSIVE-hold duration for
     * one sweeping doc is now exactly {@code 1 * SWEEP_STATEMENT_TIMEOUT_MS},
     * and the worst-case writer STALL is {@code queued *
     * SWEEP_STATEMENT_TIMEOUT_MS} — the simpler formula rev 2 §5.2 originally
     * assumed, now actually true rather than merely tempered-in-practice (the
     * RDR-103 one-dim-per-collection observation below is no longer needed to
     * explain why the realistic case is cheap: there is only one statement to
     * begin with). {@code SWEEP_GATE_LOCK_TIMEOUT_MS}'s own bound is
     * unaffected either way (it gates lock ACQUISITION, not DELETE count).
     * This does NOT change the SAFETY property (still finite, still
     * fail-open on {@code 57014}) — it corrects the documented MAGNITUDE.
     *
     * <p>Historical note (pre-unification, kept for the record): RDR-103
     * collection naming ties one collection to one embedding model/dim, so
     * for any given sweeping doc only ONE of the three dim tables ever held
     * real candidate rows — the other two DELETEs were near-instant indexed
     * no-ops against an empty candidate set. That is WHY collapsing to one
     * statement is safe and not merely convenient: the two dropped DELETEs
     * were never doing real work for a given collection.
     */
    private static final String SWEEP_STATEMENT_TIMEOUT_MS = "5000";

    /**
     * Test-only seam (RDR-223 fix round): invoked with the doc id and the transaction's context INSIDE
     * the savepoint-guarded previous-manifest read of {@link #writeManifestMany}, so a test can make that
     * read fail, by throwing or by running a statement Postgres refuses (which aborts the transaction until
     * the savepoint is rolled back), and pin the {@code dropped_unknown} contract. Null (a no-op) in production.
     */
    private volatile java.util.function.BiConsumer<String, DSLContext> beforeReadHookForTests;

    /**
     * Test-only seam (RDR-223 fix round): invoked with the append transaction's own context right
     * after the chunk upsert, inside the still-open transaction, so a test can prove the chunk row
     * EXISTED before a later statement failed and rolled it back. Null (a no-op) in production.
     */
    private volatile java.util.function.Consumer<DSLContext> afterChunkUpsertHookForTests;

    /** Test-only: install (or clear with {@code null}) the after-chunk-upsert hook. */
    public void setAfterChunkUpsertHookForTests(java.util.function.Consumer<DSLContext> hook) {
        this.afterChunkUpsertHookForTests = hook;
    }

    /** Test-only: install (or clear with {@code null}) the previous-manifest read hook. */
    public void setBeforeReadHookForTests(java.util.function.BiConsumer<String, DSLContext> hook) {
        this.beforeReadHookForTests = hook;
    }

    /**
     * Test-only seam (RDR-210 Phase 6 Step 1): invoked with the doc id of a document MOVE immediately
     * after {@link #requireMovePrecondition} returned, inside the still-open transaction. Placed at the
     * precondition itself (not at the later previous-manifest read) so a test can start a competing
     * writer at exactly the point the precondition was decided and see whether it is held out by the
     * document's write locks; moving the precondition above {@link #acquireIndexRunLock} puts this
     * call before the lock too. Null (a no-op) in production, and only ever called for a move.
     */
    private volatile java.util.function.Consumer<String> afterMovePreconditionHookForTests;

    /** Test-only: install (or clear with {@code null}) the after-move-precondition hook. */
    public void setAfterMovePreconditionHookForTests(java.util.function.Consumer<String> hook) {
        this.afterMovePreconditionHookForTests = hook;
    }

    /**
     * Test-only seam (RDR-210 Phase 6 Step 1): invoked with the doc id of a document MOVE after {@link
     * #completeMove} (which sets {@code physical_collection} first, then re-homes the satellites), still
     * inside the transaction, so a test can throw from it and assert the whole document rolled back.
     * Null (a no-op) in production.
     */
    private volatile java.util.function.Consumer<String> afterMoveCompletedHookForTests;

    /** Test-only: install (or clear with {@code null}) the after-move-completed hook. */
    public void setAfterMoveCompletedHookForTests(java.util.function.Consumer<String> hook) {
        this.afterMoveCompletedHookForTests = hook;
    }

    /**
     * SHARED half of the gate. Every transaction that inserts into, or
     * bulk-repoints the collection of, {@code catalog_document_chunks} takes
     * this before doing so — before {@link #acquireIndexRunLock} too, on the
     * sites that also take that lock (future-proofing ordering — see each
     * call site):
     *
     * <table>
     *   <caption>writer sites</caption>
     *   <tr><th>Site</th><th>Serves</th></tr>
     *   <tr><td>{@link #writeManifestRows}</td><td>{@link #writeManifest}, {@link #writeManifestMany}</td></tr>
     *   <tr><td>{@link #appendManifestChunks}</td><td>continuation-slice appends</td></tr>
     *   <tr><td>{@link #importChunksBatch}</td><td>RDR-176 ETL leg</td></tr>
     *   <tr><td>{@link #doImportChunk}</td><td>RDR-176 ETL leg</td></tr>
     *   <tr><td>{@link #renameCollectionTxn}</td><td>bulk re-homes existing rows into a new collection scope — nexus-11gh6 rev 2 §3.2</td></tr>
     *   <tr><td>{@code PgVectorRepository.resolveNeedEmbedIdx}</td><td>the DIRECT upsert path's
     *       have-vector metadata-only UPDATE on {@code nexus.chunks} (nexus-hxrcm residual). Not a
     *       manifest writer, but the sweep's DELETE and {@code gc_quarantine_orphans}'s moves both
     *       hold this key EXCLUSIVE while touching the same rows; ungated, the UPDATE raced them on
     *       a different lock order (one sweep deadlock and one sweep lock_timeout in the same cloud
     *       log window as the six write_many deadlocks, 2026-09-06). Taking SHARED here makes the
     *       refresh WAIT for a running sweep instead of colliding with it.</td></tr>
     *   <tr><td>{@code CombinedWriteService.writeManyCombined} phase 2a</td><td>the combined-write
     *       path's existence SELECT + metadata-only UPDATE transaction — the same surface as the row
     *       above, one path over (nexus-hxrcm residual).</td></tr>
     *   <tr><td>{@code ChashRepository.renameCollection}</td><td>a SECOND, independently-reachable
     *       (via {@code /v1/chash/*}) collection-rename implementation doing the SAME re-home
     *       mutation as {@link #renameCollectionTxn} — missed by the design's own coverage audit
     *       and by round 1 of this gate's implementation; added post-review (T2 nexus/review-
     *       11gh6-gate-2026-08-08 [21797] Important finding).</td></tr>
     *   <tr><td>{@code RekeyOps.rekey}</td><td>RDR-180 Item6's per-tenant full-digest rekey,
     *       raw SQL — added post-review (nexus-t76bp round 1; REWORKED per critic-p1 Critical, T2
     *       nexus/critique-t76bp-rekey-gate-2026-08-08 [21807]). Round 1 gated ONLY the step-5
     *       manifest cascade ({@code UPDATE catalog_document_chunks SET chash = a.new_chash ...},
     *       tenant-wide, no collection filter of its own); the critic found steps 3 (Item8
     *       disposition) and 4 (two-phase content rekey — the step that makes rekeyed content
     *       physically live under its new digest) ran entirely ungated for a span the class's own
     *       javadoc documents as potentially minutes at real scale, leaving a silent-dangling-
     *       reference window round 1 did not close. Investigated whether this method runs under a
     *       code-enforced exclusivity that would make the gate redundant: the only lock it takes
     *       ({@code staging:<tenant>}) was shared with the retired {@code StagingPromoteOps} ONLY — no
     *       serving-path manifest writer (`writeManifestRows`/`appendManifestChunks`/
     *       `importChunksBatch`/`doImportChunk`) ever acquires or checks it, so the javadoc's
     *       "freeze window" is an operational convention, not an engine-enforced guarantee. Gates
     *       per DISTINCT target collection, resolved BEFORE step 3 begins (not immediately before
     *       step 5), joining the alias map's {@code old_bytes} values — every mismatched row's
     *       CURRENT physical chash, since nothing has been rekeyed yet at that point — against
     *       {@code nexus.chunks} (RDR-191 unified; formerly {@code chunks_384/768/1024});
     *       coextensive with what steps 3-4 are about to touch since
     *       neither ever moves a physical row's {@code collection}, only its {@code chash}. Held
     *       continuously through step 5's commit. NAMED RESIDUAL: step 3's orphan-synthesize
     *       sub-branch mints alias rows with no prior {@code old_bytes} fact, so its collections
     *       are not resolved or gated by this query. That narrower window is not covered by THIS
     *       gate; what actually protects it is that the surrogate chash exists only on the
     *       physical row {@code rekey} itself UPDATEd, row-locked from that UPDATE through
     *       commit — a racing sweep's DELETE blocks on the row lock, then EvalPlanQual re-checks
     *       its predicate against the post-commit row and finds zero matches. {@code rekey}
     *       separately aborts loud (mirroring the retired {@code StagingPromoteOps.finalizeTenant}) if its
     *       in-transaction verify ever finds a nonzero {@code residual_mismatched} or {@code
     *       dangling_manifest} count — a backstop for pre-existing corruption and any OTHER gap,
     *       present or future, not a detector for races that commit after this transaction's own
     *       snapshot (which it structurally cannot see).</td></tr>
     * </table>
     *
     * <p>{@code public static} (was package-private until nexus-hxrcm): {@code ChashRepository}
     * is a sibling in this package, but {@code
     * PgVectorRepository.resolveNeedEmbedIdx} in {@code ..vectors} also mutates rows the sweep
     * deletes and needs the SAME gate, so the key stays single-homed here and is reached
     * cross-package rather than duplicated.
     *
     * <p>Shared locks never conflict with each other, so writers never
     * contend with writers — only with a concurrent EXCLUSIVE sweep
     * ({@link #acquireSweepGateExclusive}) for the SAME {@code (tenant,
     * collection)}. Deliberately NO {@code lock_timeout} here: a timeout on
     * the writer side would fail a load-bearing manifest write (fail-CLOSED)
     * purely because a sweep for the same collection happens to be running —
     * exactly the failure direction this gate exists to avoid. The wait is
     * bounded transitively: a pending EXCLUSIVE sweep is itself bounded by
     * {@link #SWEEP_GATE_LOCK_TIMEOUT_MS} / {@link #SWEEP_STATEMENT_TIMEOUT_MS}
     * on the sweeper side.
     *
     * <p>Historical note: a {@code null} collection (ghost/sourceless docs)
     * used to take NO gate, back when the manifest writers resolved a
     * collection themselves and could resolve to nothing. RDR-191 (Hal
     * ruling 2026-08-12) removed that resolution entirely — every public
     * writer now requires a caller-supplied, non-blank {@code collection}
     * ({@link #requireNonBlank}) before it ever reaches this gate, so a
     * {@code null} collection can no longer occur here in practice; the
     * gate itself does not special-case it.
     *
     * <p>Typed jOOQ {@code function(...)} composition (house rule —
     * {@code RawSqlGateTest}), mirroring {@code TaxonomyRepository.
     * lockTaxonomyCollection}'s idiom exactly: no {@code
     * RawSqlGateTest.SANCTIONED_METHODS} entry needed, unlike {@link
     * #acquireIndexRunLock}'s raw {@code ctx.execute}.
     */
    public static void acquireSweepGateShared(DSLContext ctx, String tenant, String collection) {
        WriteRegistryMemo.assertGateFirst(ctx, tenant, collection);
        ctx.select(DSL.function("pg_advisory_xact_lock_shared", Object.class,
                   DSL.function("hashtext", Integer.class, DSL.val("sweepgate:" + tenant + "/" + collection))))
           .fetch();
    }

    /**
     * The sweep gate EXCLUSIVE, with the 2 s lock bound ({@link #GC_GATE_LOCK_TIMEOUT_MS}) of the SQL function it stands in for, for a
     * {@code /v1/vectors/gc} write that takes in Java the gate its SQL function takes first (RDR-229 P3.5a, {@link GcCollectionReads}):
     * the lock order is the gate, then the registry row, then the function, so the gate has to be held before the row is read. This call
     * sets that lock bound itself (local to the transaction), replacing the route's; the route's statement bound, set before this call,
     * still applies. The function's own take of the same key is a no-op (advisory locks are re-entrant in a transaction).
     */
    public static void acquireSweepGateExclusiveHeldByGc(DSLContext ctx, String tenant, String collection) {
        WriteRegistryMemo.assertGateFirst(ctx, tenant, collection);
        // The function's own first statements, taken here: lock_timeout 2000 (local to the transaction), then the gate, and a wait that
        // runs out is the function's own answer: SQLSTATE 55P03 with its message (the routes map it to the typed busy answer, and the
        // wait cannot be unbounded: a route that sets no bound of its own, as the unbounded floored move does, would otherwise hang on a
        // gate a stuck session holds)
        ctx.select(DSL.function("set_config", String.class, DSL.val("lock_timeout"), DSL.val(Integer.toString(GC_GATE_LOCK_TIMEOUT_MS)),
                   DSL.val(true))).fetch();
        try {
            ctx.select(DSL.function("pg_advisory_xact_lock", Object.class,
                       DSL.function("hashtext", Integer.class, DSL.val("sweepgate:" + tenant + "/" + collection))))
               .fetch();
        } catch (org.jooq.exception.DataAccessException e) {
            if (SqlConstraints.isLockNotAvailable(e)) {
                // the function's own error is a SQLException of SQLSTATE 55P03 whose OWN message names the gate: the keyed routes'
                // matcher (KeyedSweep.isSweepGateBusy) reads exactly that, so the cause the wrapper carries is such a SQLException,
                // itself caused by the server's lock-timeout error
                String message = "timed out acquiring the RDR-191 sweep gate for tenant=" + tenant + ", collection=" + collection
                    + " -- a manifest writer is holding it; retry";
                java.sql.SQLException gate = new java.sql.SQLException(message, "55P03", e);
                throw new org.jooq.exception.DataAccessException(message, gate);
            }
            throw e;
        }
    }

    /** The lock bound the gc SQL functions set before their sweep gate (vectors-069); the Java take of the same gate waits no longer. */
    static final int GC_GATE_LOCK_TIMEOUT_MS = 2_000;

    /**
     * EXCLUSIVE half of the gate, taken ONLY by the sweep's own transaction
     * ({@link #runSweepTransaction}) — never inside a manifest-insert
     * transaction, which would deadlock a shared-to-exclusive upgrade
     * against a second, concurrent {@code sweep=true} writer doing the
     * same thing (see {@link #runSweepTransaction}'s javadoc). Sets a
     * {@code lock_timeout} (bounding the ACQUISITION wait) and a {@code
     * statement_timeout} (bounding the HOLD once granted, i.e. the
     * subsequent DELETE's own execution time) in two {@code set_config}
     * calls, then acquires the key EXCLUSIVE. Both timeouts raise a
     * catchable PostgreSQL error ({@code 55P03} / {@code 57014}
     * respectively) that {@link #runSweepTransaction} maps to a fail-open
     * skip — this method itself does not catch anything.
     */
    private static void acquireSweepGateExclusive(DSLContext ctx, String tenant, String collection) {
        WriteRegistryMemo.assertNoneHeld(ctx, "the exclusive sweep gate of " + collection);
        // nexus-u9zkn: statement_timeout goes through PgSession.setLocal so its network (read) bound is
        // set with it; lock_timeout is a lock-wait bound with no read-bound counterpart.
        ctx.select(DSL.function("set_config", String.class,
                                DSL.val("lock_timeout"), DSL.val(SWEEP_GATE_LOCK_TIMEOUT_MS), DSL.val(true)))
           .fetch();
        PgSession.setLocal(ctx, "statement_timeout", SWEEP_STATEMENT_TIMEOUT_MS);
        ctx.select(DSL.function("pg_advisory_xact_lock", Object.class,
                   DSL.function("hashtext", Integer.class, DSL.val("sweepgate:" + tenant + "/" + collection))))
           .fetch();
    }

    /**
     * nexus-mp8ys: the batch manifest writers ({@code write_many}, {@code append_many}) catch a per-document
     * failure into {@code failed_doc_ids} and answer 200, so the refusal that {@link #insertManifestChunkRows}
     * raises for a retired collection name would be reported as a per-document failure and never as the typed
     * 409. This runs once, before any document, and only when some document carries rows (a rows-less
     * document writes nothing under the name). An unregistered or otherwise unresolvable collection is left to
     * the per-document path, as before; only the superseded refusal propagates.
     */
    private void refuseRowsUnderSupersededCollection(String tenant, String collection,
                                                      List<Map<String, Object>> docs) {
        // no document: a by-id call still reads its row (a document with no rows opens a transaction of its own, which reads the id)
        if (docs == null || docs.isEmpty()) { CollectionRegistry.readRowForEmptyWrite(tenantScope, tenant, collection); return; }
        boolean anyRows = false;
        for (Map<String, Object> d : docs) {
            if (d != null && d.get("rows") instanceof List<?> l && !l.isEmpty()) {
                anyRows = true;
                break;
            }
        }
        if (!anyRows) return;   // no row is filed under the name, but each document's transaction still reads the id (registryFirst)
        try {
            CollectionRegistry.lookupWritable(tenantScope, tenant, collection);
        } catch (RuntimeException e) {
            CollectionIdRefusals.rethrowIfRefusal(e);   // a request by id answers its typed 409 or 404 (RDR-229 P3.5a), not a 200 with every document failed
            // Unregistered, or a row the registry cannot resolve: each document reports it as it always did.
        }
    }

    /**
     * RDR-229 P3.5a (linda's option (b)): the registry check of a manifest write, taken right after the advisory locks (sweep gate,
     * index-run lock) and before the first row lock of the transaction (the document's manifest rows, the chunk rows): the row of
     * {@code collection} {@code FOR KEY SHARE}, once per transaction ({@link CollectionRegistry#requireForWriteIfPresent}). It adds no
     * refusal of its own: a request by id whose id is gone or retired is refused here, and a label no row has or a retired label keeps
     * the answer of the writer that follows ({@code requireWritable} for rows, none for an empty manifest).
     */
    private static String registryFirst(DSLContext ctx, String tenant, String collection, String gate) {
        // the id is the identity (linda's ruling): the write goes under the row's CURRENT label, which the caller uses from here on.
        // The gate this attempt took is the one of the label it was GIVEN (RenameFollow); a row that now bears another label sends the
        // attempt round again, with that label's gate first, instead of taking the second gate after this read.
        java.util.Optional<CollectionRow> row = CollectionRegistry.requireForWriteIfPresent(ctx, tenant, collection);
        row.ifPresent(r -> RenameFollow.check(gate, r));
        return row.map(CollectionRow::label).orElse(collection);
    }

    /** Which {@code ON CONFLICT} shape {@link #insertManifestChunkRows} applies. */
    enum ManifestInsertMode {
        /** Bare insert, no conflict handling — the caller ({@link #writeManifestRows}) inserts only
         *  positions the document does not hold at that point (the rest deleted or updated in the SAME
         *  transaction), so no conflict is possible in practice. */
        PLAIN,
        /** Mirrors {@link #appendManifestChunks}' pre-existing minimal upsert: only
         *  {@code chash}/{@code collection} (and, nexus-tko2w, the section labels that describe the
         *  chunk at the position, with their {@code labels_written} marker) are updated on conflict
         *  (chunk_index is NOT touched — this method's long-standing contract, unchanged). The four span
         *  columns follow the chunk (nexus-mzpsh): when the chash or the collection at the position changes
         *  they take the incoming row's values, NULL included, because the old span described another chunk;
         *  when the same chunk is written again an incoming value replaces the stored one and an incoming
         *  NULL keeps it, so a known span is never erased by a row that states none. */
        UPSERT_APPEND,
        /** Mirrors the two RDR-176 ETL import paths' full-column upsert. */
        UPSERT_IMPORT
    }

    /**
     * nexus-11gh6 §7d: the ONLY method in this file that references {@code
     * insertInto(CATALOG_DOCUMENT_CHUNKS} — single-homed so a structural
     * test can assert that invariant directly (exactly one call site)
     * rather than scanning each of the four manifest-insert sites for an
     * inline gate call, which rev 1 of this design tried and the
     * substantive-critic correctly flagged as blind to a future
     * helper-indirection refactor.
     *
     * <p>Every caller MUST already have taken {@link #acquireSweepGateShared}
     * for {@code coll} BEFORE calling this — see the table
     * on that method's javadoc. Deliberately NOT taken here: the ordering
     * rule ("gate, then {@link #acquireIndexRunLock}") needs to stay visible
     * at each call site, not buried inside a helper that runs after both
     * locks already exist. {@link ManifestReplace#replace} calls it from outside this
     * file (package-private for that); its one caller, {@link #writeManifestRows}, has
     * taken the gate and the index-run lock before it runs.
     *
     * @param rows one or more manifest rows written as ONE multi-row
     *             {@code INSERT ... VALUES (...), (...), ...} statement.
     *             PostgreSQL conflict-checks each VALUES row of a
     *             multi-row INSERT independently, so passing more than one
     *             row only changes round-trip count, never ON CONFLICT
     *             semantics — but a caller whose rows can carry duplicate
     *             conflict keys within one call (e.g. {@link
     *             #appendManifestChunks}, which does not dedupe by
     *             position) MUST pass singleton lists to preserve its
     *             pre-existing per-row failure/round-trip shape: PostgreSQL
     *             refuses "ON CONFLICT DO UPDATE command cannot affect row
     *             a second time" for two VALUES rows sharing a conflict key
     *             in ONE statement. {@link #importChunksBatch} already
     *             dedupes by position before calling this, so its
     *             multi-row batches are safe as-is.
     */
    static void insertManifestChunkRows(DSLContext ctx, String tenant, String docId, String coll,
                                                 List<Map<String, Object>> rows, ManifestInsertMode mode) {
        if (rows == null || rows.isEmpty()) return;
        // RDR-191 (Hal ruling 2026-08-12): `coll` is the CALLER-SUPPLIED
        // collection -- validated non-blank at the HTTP boundary
        // (CatalogHandler) and re-checked by every public writer above this
        // method. Reaching here blank/null is a programming error in THIS
        // class, not a runtime condition to guess past or silently skip --
        // no more per-row SKIP (the class of defect nexus-s13u0/nexus-9kj5j/
        // nexus-c30ew all trace back to).
        if (coll == null || coll.isBlank()) {
            throw new IllegalArgumentException(
                "insertManifestChunkRows: 'coll' must be non-blank (tenant=" + tenant + " doc_id=" + docId + ")");
        }
        // RDR-225 (nexus-3wh8d.13): the manifest row carries its collection's model, the fourth column
        // of fk_catalog_chunks_chunk. It is read through the open ctx (require, not lookup: no second
        // pooled connection mid-transaction) and is the same value every chunk row of the collection was
        // written with. An unregistered collection answers 422 'register it first' here, as the chunk
        // writers do, instead of the opaque foreign-key violation it used to surface as.
        // nexus-mp8ys: a manifest row written under a retired (superseded) name strands exactly as a chunk
        // does, and the manifest-only routes (no 'chunks' key) never pass through the combined writers'
        // refusal. PLAIN and UPSERT_APPEND are the live writers (manifest/write, write_many, append,
        // append_many) and are refused. UPSERT_IMPORT is the fidelity-preserving collection import, which
        // legitimately carries tombstoned collections and keeps the plain registration check.
        final String embeddingModel = (mode == ManifestInsertMode.UPSERT_IMPORT
                ? CollectionRegistry.requireForWrite(ctx, tenant, coll)
                : CollectionRegistry.requireWritable(ctx, tenant, coll)).embeddingModel();
        // RDR-229 P3.1: the registry's id, read in this transaction (never cached), for every row of the call.
        final Long collectionId = CollectionIds.require(ctx, tenant, coll);
        // RDR-229 P4.1 A3b (nexus-p2m1x.35): the row is written by its collection id and never by the name. While the name column exists the W-B
        // trigger trg_catalog_document_chunks_name_from_id fills it (the stored name of the referenced chunk, else the registry's label of the id,
        // which is G17's rule: a one-row rename leaves the chunk's name, not the request's label); from P4.1 step 2 there is no such column to name.
        var insert = ctx.insertInto(CATALOG_DOCUMENT_CHUNKS,
                CATALOG_DOCUMENT_CHUNKS.TENANT_ID, CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION, CHK_CHASH_HEX, CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX,
                CATALOG_DOCUMENT_CHUNKS.LINE_START, CATALOG_DOCUMENT_CHUNKS.LINE_END, CATALOG_DOCUMENT_CHUNKS.CHAR_START, CATALOG_DOCUMENT_CHUNKS.CHAR_END,
                CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL,
                CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER,
                CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN);
        for (var row : rows) {
            // hygiene-001 (nexus-tk070.p6a follow-on): catalog_document_chunks.chunk_index
            // is NOT NULL now — a client that omits it (the wire field predates this
            // guarantee; 22,298 live rows were NULL before the backfill) falls back to
            // the row's own `position`, its documented duplicate, rather than binding
            // NULL and failing the constraint.
            insert = insert.values(tenant, docId, i(row,"position"), s(row,"chash"),
                    ni(i(row,"chunk_index"), i(row,"position")),
                    i(row,"line_start"), i(row,"line_end"), i(row,"char_start"), i(row,"char_end"),
                    collectionId,
                    embeddingModel,
                    // nexus-tko2w (RDR-108): the per-position section labels and whether they are this
                    // document's own answer (labels_written). A client that predates them sends no label
                    // key: the columns stay NULL and labels_written false ("legacy", exactly the state of
                    // every row written before catalog-046), and a reader then falls back to the chunk
                    // row's own label for the row.
                    s(row,"section_title"), s(row,"section_type"), i(row,"page_number"),
                    labelsWritten(row));
        }
        switch (mode) {
            case PLAIN -> insert.execute();
            case UPSERT_APPEND -> insert
                .onConflict(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION)
                .doUpdate()
                .set(CHK_CHASH_HEX, EX_CHK_CHASH)
                // RDR-191: `coll` is validated non-blank above for every row in every call, so the id below is never a NULL-overwrite
                // risk (the nexus-o8dil.4 hazard this used to guard against required a ghost-resolution path that no longer exists).
                // RDR-229 P4.1 A3b: the name is not set; a conflict that moves the id has the W-B trigger refill it.
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID))
                // RDR-225: the model follows the collection it names (fk_catalog_chunks_chunk is on
                // (tenant, collection, chash, model)); a conflict that re-points the row at another
                // collection re-points its model with it.
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL))
                // nexus-tko2w: the labels describe the chunk AT this position, so they follow its chash.
                .set(CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE))
                .set(CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE))
                .set(CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER))
                .set(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN))
                // nexus-mzpsh: the span describes the chunk at the position. A different chunk (or the same
                // chash under another collection) takes the incoming span, NULL too; the same chunk written
                // again takes an incoming value and keeps its stored one against an incoming NULL. Every
                // right-hand side reads the row as it was before this statement, so the chash comparison is
                // against the old chash though the chash is set above.
                .set(CATALOG_DOCUMENT_CHUNKS.LINE_START, spanOnConflict(CATALOG_DOCUMENT_CHUNKS.LINE_START))
                .set(CATALOG_DOCUMENT_CHUNKS.LINE_END, spanOnConflict(CATALOG_DOCUMENT_CHUNKS.LINE_END))
                .set(CATALOG_DOCUMENT_CHUNKS.CHAR_START, spanOnConflict(CATALOG_DOCUMENT_CHUNKS.CHAR_START))
                .set(CATALOG_DOCUMENT_CHUNKS.CHAR_END, spanOnConflict(CATALOG_DOCUMENT_CHUNKS.CHAR_END))
                .execute();
            case UPSERT_IMPORT -> insert
                .onConflict(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION)
                .doUpdate()
                .set(CHK_CHASH_HEX, EX_CHK_CHASH)
                .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, EX_CHK_IDX)
                .set(CATALOG_DOCUMENT_CHUNKS.LINE_START, EX_CHK_LST)
                .set(CATALOG_DOCUMENT_CHUNKS.LINE_END, EX_CHK_LEN)
                .set(CATALOG_DOCUMENT_CHUNKS.CHAR_START, EX_CHK_CST)
                .set(CATALOG_DOCUMENT_CHUNKS.CHAR_END, EX_CHK_CEN)
                // RDR-191 and RDR-229 P4.1 A3b: same reasoning as the UPSERT_APPEND arm above.
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID))
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL))
                .set(CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE))
                .set(CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE))
                .set(CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER))
                .set(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN, DSL.excluded(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN))
                .execute();
        }
    }

    /**
     * nexus-mzpsh: the {@code ON CONFLICT DO UPDATE} value of a manifest span column for {@link
     * ManifestInsertMode#UPSERT_APPEND}: the incoming value when the conflicting row holds another chunk (its
     * chash or collection differs), else the incoming value if it has one and the stored one if not.
     */
    private static Field<Integer> spanOnConflict(TableField<?, Integer> column) {
        // chash is NOT NULL (baseline; catalog-025), so a plain != would not misread a NULL here; isDistinctFrom on the
        // collection id costs nothing and keeps a NULL from reading as "same chunk". RDR-229 P4.0 stage B: the same collection
        // is the same id, whatever either row's name column says (P4.1 drops it).
        Condition otherChunk = CATALOG_DOCUMENT_CHUNKS.CHASH.ne(DSL.excluded(CATALOG_DOCUMENT_CHUNKS.CHASH))
            .or(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.isDistinctFrom(DSL.excluded(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID)));
        return DSL.when(otherChunk, DSL.excluded(column))
            .otherwise(DSL.coalesce(DSL.excluded(column), column));
    }

    /**
     * nexus-tko2w: whether an incoming manifest row's section labels are the document's own answer. An
     * explicit boolean {@code labels_written} wins (a row read back from this engine and written again, as the
     * re-embed move and a client's manifest rewrite do, says what it was: a legacy row stays legacy even
     * though the read always carries the three label keys); otherwise the row is written iff it carries any
     * of the three label keys (a client sends them all, "" for a chunk with no heading; a client that
     * predates catalog-046 sends none, and so does a backfill, which must not mint authoritative labels).
     */
    static boolean labelsWritten(Map<String, Object> row) {
        if (row.get("labels_written") instanceof Boolean explicit) {
            return explicit;
        }
        return row.containsKey("section_title") || row.containsKey("section_type") || row.containsKey("page_number");
    }

    private String writeManifestRows(DSLContext ctx, String tenant, String docId,
                                          String collection, String gate, List<Map<String, Object>> rows) {
        return writeManifestRows(ctx, tenant, docId, collection, gate, rows, null, null, null, null, null, null, null);
    }

    /**
     * Shared per-doc REPLACE body: leave the document's manifest holding exactly {@code
     * rows} (the difference is written, {@link ManifestReplace}; a bad row, or a rewrite of more
     * than its cap, deletes every existing row for {@code docId} and then inserts {@code rows}),
     * ALL stamped with the caller-supplied
     * {@code collection} (RDR-191, Hal ruling 2026-08-12 — writers send the
     * collection, the engine stamps it verbatim, never infers it). When
     * {@code resolvedChunks} is non-null (the combined-write path, {@link
     * #writeManifestMany(String, List, String, Map, boolean, Map)}), this
     * doc's chunk VECTOR rows are ALSO upserted into {@code chunks_<dim>}
     * INSIDE this SAME per-doc transaction, under the sweep gate SHARED
     * already held below, BEFORE the manifest rows are replaced (the diff, or the delete-and-insert fallback) — so a chunk row
     * from this path can never be observed committed without the manifest
     * row that references it (and vice versa).
     *
     * @param collection required, non-blank — the ONE collection every row
     *        of THIS call is stamped with. Also drives {@code chunks_<dim>}
     *        table dispatch when {@code resolvedChunks != null}.
     * @param resolvedChunks  pre-embedded, pre-sanitized (chash -> content)
     *        tuples from THIS call's {@code chunks} payload, resolved by
     *        {@code CombinedWriteService} entirely OUTSIDE any transaction
     *        before the first per-doc transaction opens (design memo §0). A
     *        manifest chash absent from this map is expected to already
     *        exist in the store (§1.2: "send the text for every chunk in
     *        the flush", not a delta) — verified in-transaction and, if
     *        missing there too, fails this doc loud (never a silent
     *        dangling reference). {@code null} means "no combined write" —
     *        byte-for-byte the pre-kl2z6 behaviour (§5.1).
     * @param chunksWrittenOut single-cell output: set to the count of chash
     *        rows actually written for this doc (the {@code chunks_written}
     *        response echo's per-doc contribution). Untouched when {@code
     *        resolvedChunks} is null.
     * @param writtenThisRequest RDR-222 Phase 0 fix round (bead nexus-ulrjq):
     *        chashes already WRITTEN by an EARLIER doc of this same {@code
     *        writeManifestMany} call — excluded from that doc's raced-embed
     *        count (a sibling doc's own recent write, not a race with another
     *        writer). {@code null} treated as empty. Ignored when {@code
     *        resolvedChunks} is null.
     * @param writtenChashesOut single-cell output: the chashes THIS doc's
     *        {@link #upsertManifestChunkVectors} call actually wrote — the
     *        caller ({@link #writeManifestMany}) merges this into the
     *        request-scoped set ONLY after this doc's transaction commits,
     *        never from inside it. Untouched when {@code resolvedChunks} is
     *        null.
     * @param racedOut per-attempt tally of the raced embeds this doc's chunk
     *        upsert detected (nexus-wbfpw.66): filled inside the transaction,
     *        flushed by the caller only after the transaction commits, so a
     *        deadlock-retried attempt cannot count a race twice. Ignored
     *        (may be {@code null}) when {@code resolvedChunks} is null.
     * @param priorRows nexus-pvkbv: the document's manifest rows (collection, chash and their own span) read
     *        BEFORE this call, under the caller's own fail-open savepoint ({@link #writeManifestMany}), or {@link
     *        #PRIOR_ROWS_UNREAD} when that read failed (the departed-chunk span clear is then skipped), or
     *        {@code null} when the caller has none: the delete below then returns the removed rows itself.
     * @return {@code collection}, unchanged — kept as the return type so the
     *         post-commit sweep step ({@link #runSweepTransaction},
     *         {@link #writeManifestMany}) has the collection to sweep
     *         dropped chashes from without threading a second parameter.
     */
    private String writeManifestRows(DSLContext ctx, String tenant, String docId,
                                          String collection, String gate, List<Map<String, Object>> rows,
                                          Map<String, ResolvedChunk> resolvedChunks,
                                          int[] chunksWrittenOut,
                                          Set<String> writtenThisRequest,
                                          List<String>[] writtenChashesOut,
                                          RacedEmbeds racedOut,
                                          List<DepartedWriterSpans.Gone> priorRows,
                                          Gate3 spans) {
        requireNonBlank(collection, "collection");
        // Case-1 duty only (RDR-191): does docId exist at all? A ghost
        // document (exists, no physical_collection) is no longer a special
        // case -- its rows are stamped with `collection` exactly like any
        // other document's.
        requireDocumentExists(ctx, tenant, docId);
        // nexus-11gh6 rev 2 §2.2: the sweep gate's SHARED half is taken
        // BEFORE acquireIndexRunLock (table in acquireSweepGateShared's
        // javadoc) — future-proofing ordering, not load-bearing under the
        // CURRENT lock set (writers only ever hold the gate SHARED, and the
        // sweep is a wait-sink, so no deadlock is possible either order).
        // ONE collection for the whole call now (RDR-191) -- ONE gate
        // acquisition, not a per-row resolved set.
        acquireSweepGateShared(ctx, tenant, gate);   // the label this attempt was given (RenameFollow); a re-entry when writeManifestMany took it
        // nexus-5xn3k.2 (stacked-review item 1): the WRITE side of the
        // completeIndexRun/writeManifestRows advisory-lock pair — see
        // acquireIndexRunLock's javadoc. Acquired BEFORE the manifest rows are replaced below
        // so a concurrent completeIndexRun for the same doc either runs entirely
        // before or entirely after this manifest mutation, never interleaved.
        acquireIndexRunLock(ctx, tenant, docId);
        collection = registryFirst(ctx, tenant, collection, gate);   // the row's current label, from the locked read (Moved when it is not the gate's)
        // nexus-kl2z6 increment 1 (design memo §0): the chunk-vector UPSERT
        // runs BEFORE the manifest rows are replaced below — a chash lands in
        // chunks_<dim> before (in this same, still-open transaction) the
        // manifest row that references it is even written, so a concurrent
        // reader can only ever observe both or neither, never one without
        // the other.
        if (resolvedChunks != null) {
            int written = upsertManifestChunkVectors(ctx, tenant, collection, rows, resolvedChunks,
                    writtenThisRequest == null ? Set.of() : writtenThisRequest, writtenChashesOut, racedOut);
            if (chunksWrittenOut != null) {
                chunksWrittenOut[0] = written;
            }
        }
        // nexus-pvkbv: the span clear below needs the rows this rewrite removes (collection, chash, and the
        // document's own span, which tells whether it could have written the chunk row's). The batch writer
        // already read them (priorRows, fail-open, one statement it paid for anyway); any other caller gets
        // them from the document's rows, which the replace reads (and locks) itself (the fallback's delete
        // RETURNs them, with no statement of its own).
        List<DepartedWriterSpans.Gone> removed;
        // nexus-z0o2p.29: a replace writes the difference (ManifestReplace) so a re-index that keeps a chunk's
        // row stops dropping and re-listing it; the delete-and-insert below remains for a bad row (it fails there
        // as it always did) and for a rewrite of more than ManifestReplace.MAX_CHANGED_ROWS rows.
        // the pass's one reading of the latch: the caller's when it read the prior rows itself (writeManifestMany's before-read), else taken here
        final Gate3 spansGate = spans != null ? spans : DepartedWriterSpans.pinned(gate3);
        List<DepartedWriterSpans.Gone> diffed = ManifestReplace.replace(ctx, tenant, docId, collection, rows, spansGate);
        if (diffed != null) {
            if (!rows.isEmpty()) stampIndexedAt(ctx, tenant, docId, spansGate);
            removed = priorRows == PRIOR_ROWS_UNREAD ? null : priorRows != null ? priorRows : diffed;
        } else {
            var removal = ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId));
            if (priorRows == null) {
                removed = DepartedWriterSpans.Gone.allOf(
                    removal.returningResult(DepartedWriterSpans.Gone.columns(spansGate)).fetch());
            } else {
                removal.execute();
                removed = priorRows == PRIOR_ROWS_UNREAD ? null : priorRows;
            }
            if (!rows.isEmpty()) {
                stampIndexedAt(ctx, tenant, docId, spansGate);
                // nexus-11gh6 §7d: routed through the single-homed insert helper.
                // ONE multi-row PLAIN insert (not a per-row loop): PLAIN mode has
                // no ON CONFLICT, so batching every row of ONE call into a single
                // multi-row INSERT ... VALUES statement changes only round-trip
                // count, never failure semantics (a genuine duplicate `position`
                // within `rows` still violates the PK exactly as it would across
                // separate per-row INSERTs). RDR-191: every row of `rows` is
                // stamped with the SAME `collection` -- there is no longer a
                // per-row resolution outcome to vary on, so there is nothing to
                // skip.
                insertManifestChunkRows(ctx, tenant, docId, collection, rows, ManifestInsertMode.PLAIN);
            }
        }
        // nexus-pvkbv: a chunk this document held and no longer does (edited so it dropped it, or now under
        // another collection) keeps the span this document wrote on the chunk row; the row records no writer, so
        // a sole remaining holder with no span of its own would show it. After the delete these chunk rows are
        // already locked in key order: by ManifestReplace's pre-lock, or on the delete-and-insert path by the
        // delete trigger, which since vectors-061 locks the chunk of every deleted row. A deadlock in the clear's
        // UPDATE still retries (see DepartedWriterSpans).
        if (removed != null && !removed.isEmpty()) {
            DepartedWriterSpans.clear(ctx, tenant,
                DepartedWriterSpans.departed(removed, collection, newChashes(rows)), spansGate);
        }
        // nexus-b6enc F5: the manifest IS the count's source of truth — fold
        // it in the same transaction so no REPLACE can leave a stale count.
        // nexus-9kj5j: re-derived via manifestRowCount() (an actual
        // post-delete-post-insert COUNT(*) of THIS doc's manifest rows),
        // NEVER the caller's `rows.size()` -- the same discipline
        // appendManifestChunks (below) already applies.
        // nexus-eldyi: guarded — a tombstoned doc_id must not have its
        // CATALOG_DOCUMENTS row mutated. FAIL LOUD (not the stampIndexedAt
        // silent-noop shape): this is a data-bearing manifest writer with a
        // VOID public signature (writeManifest/writeManifestMany), so a
        // silent 0-row update here would misreport success to the caller
        // while quietly discarding the just-written manifest rows above (this
        // throw rolls back the whole per-doc transaction, including the
        // replace above — TenantScope.withTenant wraps this in one txn).
        int updated = ctx.update(CATALOG_DOCUMENTS)
           .set(CATALOG_DOCUMENTS.CHUNK_COUNT, manifestRowCount(ctx, tenant, docId))
           .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
           .where(CATALOG_DOCUMENTS.TUMBLER.eq(docId)
                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
           .execute();
        if (updated == 0 && isTombstonedDocument(ctx, tenant, docId)) {
            throw new TombstonedDocumentException(docId,
                "writeManifest refused: document is tombstoned: " + docId);
        }
        return collection;
    }

    /**
     * nexus-pvkbv: {@code writeManifestRows}' {@code priorRows} when the batch writer's guarded before-read
     * failed. Compared by identity; the span clear is skipped, the manifest write goes on. A private instance
     * no other code can produce (a shared {@code List.of()} would be the JVM-wide empty list, equal by
     * identity to every caller's).
     */
    private static final List<DepartedWriterSpans.Gone> PRIOR_ROWS_UNREAD =
        Collections.unmodifiableList(new ArrayList<>());

    /**
     * nexus-z0o2p.29: refuse two rows at one position in one document's append. The append upserts by
     * position, so the second row would replace the first after the chunk upsert had already inserted
     * BOTH chashes, committing the first chunk with no row that lists it. {@code write_many} needs no
     * such check: its PLAIN insert violates the primary key on a duplicate position and fails the whole
     * document, chunks included, in its own transaction. Rows without an integer position are left to
     * the insert, as before.
     *
     * @throws IllegalArgumentException naming the position (a bad request, mapped to 400 on the
     *         single-document routes and to a per-document failure on {@code append_many})
     */
    static void requireDistinctPositions(List<Map<String, Object>> rows) {
        Set<Integer> seen = new HashSet<>();
        for (var row : rows) {
            Integer position = i(row, "position");
            if (position != null && !seen.add(position)) {
                throw new IllegalArgumentException(
                    "duplicate 'position' " + position + " in one document's rows: an append writes one row per position");
            }
        }
    }

    /** Position to the lower-case hex chash {@code rows} write there (the last row of a position wins), nexus-pvkbv. */
    private static Map<Integer, String> chashesByPosition(List<Map<String, Object>> rows) {
        Map<Integer, String> out = new LinkedHashMap<>();
        for (var row : rows) {
            Integer position = i(row, "position");
            String c = s(row, "chash");
            if (position != null && c != null && !c.isBlank()) out.put(position, c.toLowerCase(java.util.Locale.ROOT));
        }
        return out;
    }

    /** The lower-case hex chashes {@code rows} write, for the departed-chunk comparison (nexus-pvkbv). */
    private static Set<String> newChashes(List<Map<String, Object>> rows) {
        Set<String> out = new HashSet<>(Math.max(16, rows.size() * 2));
        for (var row : rows) {
            String c = s(row, "chash");
            if (c != null && !c.isBlank()) out.add(c.toLowerCase(java.util.Locale.ROOT));
        }
        return out;
    }

    /**
     * nexus-kl2z6 increment 1: one resolved (already embedded, already
     * NUL-sanitized) chunk from a combined write's top-level {@code chunks}
     * payload. Built by {@code CombinedWriteService} entirely OUTSIDE any
     * transaction (design memo §0 — embedding never happens inside a
     * {@code writeManifestMany} transaction) and handed in as a {@code
     * chash -> ResolvedChunk} map for {@link #writeManifestMany(String,
     * List, Map, boolean, String, Map)} to consume, one doc's transaction
     * at a time.
     *
     * @param metadataJson pre-serialized JSON (mirrors {@code
     *        PgVectorRepository}'s {@code toJson} convention — serialized
     *        once by the caller, not re-serialized per doc that references
     *        a shared chash).
     * @param originalAbsent RDR-222 Phase 0 (bead nexus-ulrjq): {@code true} iff
     *        {@code CombinedWriteService}'s existence-partition found this chash
     *        ABSENT (not merely content-divergent, and not the zero-row-UPDATE
     *        reroute) — the same original-absentee distinction {@code
     *        PgVectorRepository.NeedEmbedResolution} makes on the direct
     *        upsert-chunks path. Only {@code true} entries feed {@link
     *        #upsertManifestChunkVectors}'s raced-embed count.
     * @param keepStoredOnConflict RDR-223 P1.5 fix round: {@code true} for a chunk carrying a
     *        CLIENT-SUPPLIED vector written without {@code force_re_embed}. If the chash exists by the
     *        time the insert runs (a writer that committed it between the existence partition and
     *        here), the insert must NOT replace the stored text or vector; only the metadata is
     *        refreshed. A supplied vector never overwrites a stored one unless the client forced it.
     * @param mergeDeleteKeys RDR-223 (nexus-z0o2p.13): {@code null} REPLACES the stored metadata on
     *        conflict (the default). A list (possibly empty) MERGES in the same statement:
     *        {@code (stored - mergeDeleteKeys) || incoming}. The same list rides every chunk of a request.
     */
    public record ResolvedChunk(String text, float[] embedding, String metadataJson, boolean originalAbsent,
                                boolean keepStoredOnConflict, List<String> mergeDeleteKeys) {
        public ResolvedChunk(String text, float[] embedding, String metadataJson, boolean originalAbsent,
                             boolean keepStoredOnConflict) {
            this(text, embedding, metadataJson, originalAbsent, keepStoredOnConflict, null);
        }

        public ResolvedChunk(String text, float[] embedding, String metadataJson, boolean originalAbsent) {
            this(text, embedding, metadataJson, originalAbsent, false, null);
        }
    }

    /**
     * nexus-kl2z6 increment 1 (design memo §0/§1.4): upsert THIS doc's chunk
     * VECTOR rows into {@code chunks_<dim>}, sharing the CALLER's already-open
     * transaction — cannot call {@link PgVectorRepository#upsertChunksWithVectors},
     * which opens its OWN transaction, so this replicates ONLY the two
     * hard-required disciplines from that method (design memo §1.4) since
     * embedding itself already happened, outside every transaction, in the
     * caller's orchestration seam:
     * <ol>
     *   <li>Dedupe the doc's OWN chash set (first occurrence wins) before
     *       building the VALUES list — a doc referencing the same chash at
     *       two positions (repeated boilerplate, routine) would otherwise
     *       pass a duplicate ON CONFLICT key to ONE multi-row INSERT, which
     *       PostgreSQL rejects ({@code ERROR 21000}).</li>
     *   <li>Iterate in GLOBAL lexicographic chash order (nexus-ps9wb) — the
     *       same deadlock discipline {@code PgVectorRepository}'s upsert
     *       already applies at the top-level-batch grain, replicated here at
     *       the new per-doc-transaction grain (two concurrent per-doc
     *       transactions from different flush workers whose chash sets
     *       overlap could otherwise lock rows in opposite orders).</li>
     * </ol>
     *
     * <p>A manifest chash NOT present in {@code resolved} (this call's
     * {@code chunks} payload) is expected to ALREADY exist in {@code
     * chunks_<dim>} — the client resends full text for every chunk in a
     * flush rather than a content delta (design memo §1.2). Verified with
     * one existence SELECT inside THIS transaction; a chash missing from
     * BOTH {@code chunks} and the store fails this doc loud (propagates,
     * rolling back this doc's whole transaction via {@link
     * TenantScope#withTenant} — caught by {@link #writeManifestMany}'s
     * per-doc catch, landing in {@code failed}/{@code failed_doc_ids}) —
     * a manifest row must never reference a chunk that does not exist.
     *
     * @param writtenThisRequest chashes already written by an earlier doc of
     *        this same request (RDR-222 Phase 0 fix round, bead nexus-ulrjq)
     *        — excluded from the raced-embed count below; never mutated here.
     * @param writtenChashesOut single-cell output: set to the exact chashes
     *        this call wrote ({@code toWrite}), unconditionally, on every
     *        return path — {@code null} entries are never left unset so a
     *        caller reading it after a zero-row call sees an empty list, not
     *        a stale value from a previous call.
     * @param racedOut per-attempt raced-embed tally (nexus-wbfpw.66), reset
     *        here and filled when this insert hits a chash another writer
     *        already committed; the caller flushes it after the commit.
     * @return count of chash rows actually written (INSERT ... ON CONFLICT)
     *         — this doc's contribution to the {@code chunks_written}
     *         response echo.
     */
    private int upsertManifestChunkVectors(DSLContext ctx, String tenant, String collection,
                                                   List<Map<String, Object>> rows,
                                                   Map<String, ResolvedChunk> resolved,
                                                   Set<String> writtenThisRequest,
                                                   List<String>[] writtenChashesOut,
                                                   RacedEmbeds racedOut) {
        if (writtenChashesOut != null) {
            writtenChashesOut[0] = List.of();
        }
        // nexus-wbfpw.66: a retried attempt re-runs this from scratch, so the tally starts at zero here
        // too (the caller zeroes it at the top of its attempt; this keeps a zero-row call honest).
        racedOut.reset();
        if (rows == null || rows.isEmpty()) return 0;
        // (1.4.1) dedupe — first occurrence wins, matches
        // PgVectorRepository.upsertChunksInternal's `Set<String> seen` discipline.
        LinkedHashSet<String> chashes = new LinkedHashSet<>();
        for (var row : rows) {
            String c = s(row, "chash");
            if (c != null && !c.isBlank()) chashes.add(c);
        }
        if (chashes.isEmpty()) return 0;

        List<String> toWrite = new ArrayList<>();
        List<String> mustAlreadyExist = new ArrayList<>();
        for (String c : chashes) {
            if (resolved.containsKey(c)) toWrite.add(c); else mustAlreadyExist.add(c);
        }

        // RDR-204 Phase 2 (bead nexus-ft04v.16): the row's dimension, read through
        // the ALREADY-OPEN ctx (require, not lookup — a nested withTenant here
        // would borrow a second pooled connection mid-transaction for no reason).
        // nexus-i15oc: plain on purpose. Both callers write this doc's manifest rows in the same transaction,
        // through insertManifestChunkRows' requireWritable, so a retire that lands in the embed window rolls
        // the chunk rows back with the refusal; the up-front lookupWritable in CombinedWriteService is the
        // first line.
        CollectionRow collectionRow = CollectionRegistry.requireForWrite(ctx, tenant, collection);
        int dim = collectionRow.dimension();
        // RDR-225 (nexus-3wh8d.13): the chunk rows carry the collection's model; a model with no
        // partition is refused before the insert, naming the model.
        final String embeddingModel = collectionRow.embeddingModel();
        ModelPartitions.require(ctx, ModelPartitions.CHUNKS, embeddingModel);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);

        if (!mustAlreadyExist.isEmpty()) {
            Set<String> present = new HashSet<>();
            ctx.select(ch.chash()).from(ch.table())
               .where(ch.tenantId().eq(tenant)
                      .and(CollectionIdReads.chunksIs(gate3, tenant, collection))
                      .and(ch.chash().in(mustAlreadyExist)))
               .fetch()
               .forEach(r -> present.add(r.value1()));
            for (String c : mustAlreadyExist) {
                if (!present.contains(c)) {
                    throw new IllegalArgumentException(
                        "manifest references chash '" + c + "' absent from 'chunks' and not"
                        + " already present in collection '" + collection + "'");
                }
            }
        }
        if (toWrite.isEmpty()) return 0;

        // (1.4.2) nexus-ps9wb: GLOBAL lexicographic order — same lock-acquisition
        // discipline PgVectorRepository's chash sort already applies, at this new
        // per-doc transaction grain.
        Collections.sort(toWrite);

        // RDR-222 Phase 0 (bead nexus-ulrjq): the chashes CombinedWriteService's own
        // existence-partition found genuinely ABSENT (ResolvedChunk#originalAbsent) —
        // the subset that feeds the raced-embed count below. See
        // PgVectorRepository.NeedEmbedResolution's javadoc for why a content-divergent
        // or zero-row-reroute chash is excluded.
        //
        // RDR-222 Phase 0 fix round (bead nexus-ulrjq, code-review CRITICAL): ALSO
        // excludes writtenThisRequest — a chash a SIBLING doc of this SAME
        // writeManyCombined call already wrote (committed) moments earlier hits ON
        // CONFLICT here for an entirely mundane reason (this request's own RDR-108
        // shared-chash fan-out across two docs), not because a DIFFERENT writer
        // raced this call. Without this exclusion, one call writing the same shared
        // chash from two docs always reports raced=1 on the second doc, even with
        // zero concurrency anywhere.
        Set<String> originalAbsentChashes = new HashSet<>();
        for (String c : toWrite) {
            if (resolved.get(c).originalAbsent() && !writtenThisRequest.contains(c)) {
                originalAbsentChashes.add(c);
            }
        }

        // RDR-223 P1.5: ONE multi-row insert, rows in the one global chash order (nexus-ps9wb), so
        // no two writers can take row locks in opposite orders whatever mix of chunk kinds each
        // sends. Chunks carrying a client-supplied vector written WITHOUT force_re_embed
        // (ResolvedChunk#keepStoredOnConflict) must not replace what a racing writer stored between
        // the existence partition and here: for those chashes ON CONFLICT keeps the stored text and
        // vector (a CASE on the target row's own chash), while every row still refreshes metadata
        // and the reapable grace anchor.
        List<String> keepChashes = new ArrayList<>();
        for (String c : toWrite) {
            if (resolved.get(c).keepStoredOnConflict()) keepChashes.add(c);
        }
        // RDR-229 P3.1: the registry's id, read in this transaction, on every row of the insert.
        final Long collectionId = CollectionIds.require(ctx, tenant, collection);
        // RDR-229 P4.0 stage B (nexus-p2m1x.34): the row is written by its id; the name column, while it exists, is filled from the registry by the
        // W-B trigger (vectors-090-1), and from P4.1 step 2 there is no such column to name (A3b did the same to PgVectorRepository's upsert)
        var insert = ctx.insertInto(ch.table())
            .columns(ch.tenantId(), ch.chash(), ch.embeddingModel(), ch.chunkText(), ch.embedding(), ch.metadata(), CHUNKS.COLLECTION_ID);
        for (String c : toWrite) {
            ResolvedChunk rc = resolved.get(c);
            insert = insert.values(tenant, c, embeddingModel, rc.text(),
                    Vector.of(rc.embedding()), JSONB.jsonb(rc.metadataJson()), collectionId);
        }
        long raced = 0;
        // RDR-222 Phase 0 fix round (bead nexus-ulrjq, critic #1): a bounded sample
        // of the raced chashes themselves (already hex — ch.chash()'s Java binding),
        // capped at 8 per event. The direct upsert-chunks path carries no doc id at
        // all; this path's own event line carries no doc id either (per-doc calls
        // share one log statement shape with the direct path by design). The chash
        // is what lets an operator join afterward against catalog_document_chunks
        // and tell a genuine cross-writer retry race (one owner) apart from RDR-108
        // shared chunk text landing from two independent documents (multiple
        // owners) — a decomposition aid, not a new counter.
        List<String> racedChashSample = new ArrayList<>();
        // RDR-222 Phase 0 (bead nexus-ulrjq, M-a): same (xmax = 0) RETURNING idiom as
        // PgVectorRepository.upsertChunksInternal's final INSERT — see that call
        // site's comment for the RawSqlGateTest rationale.
        Field<String> textSet = keepChashes.isEmpty() ? DSL.excluded(ch.chunkText())
            : DSL.when(ch.chash().in(keepChashes), ch.chunkText()).else_(DSL.excluded(ch.chunkText()));
        Field<Vector> embeddingSet = keepChashes.isEmpty() ? DSL.excluded(ch.embedding())
            : DSL.when(ch.chash().in(keepChashes), ch.embedding()).else_(DSL.excluded(ch.embedding()));
        // RDR-223 (nexus-z0o2p.13): merge mode carries its delete keys on every chunk of the request
        // (null = replace). The merge runs in this statement, over the row's CURRENT value, so a
        // metadata write that committed after the caller's existence partition is not overwritten.
        List<String> mergeKeys = resolved.get(toWrite.get(0)).mergeDeleteKeys();
        Field<JSONB> metadataSet = mergeKeys == null ? DSL.excluded(ch.metadata())
            : dev.nexus.service.vectors.PgVectorRepository.mergeMetadata(
                ch.metadata(), DSL.excluded(ch.metadata()), mergeKeys);
        // RDR-229 #7: the name key arbitrates (a racing insert that trips the id index retries once, TwinKeyUpsert); P3.5c: the id key from gate 3.
        final var finalInsert = insert;
        final boolean byId = gate3.holds();
        var returned = TwinKeyUpsert.run(ctx, "chunks", byId ? TwinKeyUpsert.Arbiter.ID_KEY : TwinKeyUpsert.Arbiter.NAME_KEY, c -> {
            // the name arbiter is reachable only while gate 3 has not latched, and P4.1's drop of the column requires the latch
            var conflict = (byId ? finalInsert.onConflict(ch.tenantId(), ch.collectionId(), ch.chash(), ch.embeddingModel())
                                 : finalInsert.onConflict(ch.tenantId(), dev.nexus.service.vectors.PgVectorRepository.chunkNameKeyColumn(), ch.chash(), ch.embeddingModel()))
              .doUpdate()
              .set(ch.chunkText(), textSet)
              .set(ch.embedding(), embeddingSet)
              .set(ch.metadata(),  metadataSet)
              // A row an earlier writer left unstamped is stamped by the write that reaches it (the CHECK is
              // evaluated on every updated row version).
              .set(CHUNKS.COLLECTION_ID, DSL.excluded(CHUNKS.COLLECTION_ID))
              // nexus-wbfpw.43: the combined write's chunk upsert re-writes an existing
              // chunk (changed text, or a writer that raced this one), so it restarts
              // reapable(c)'s grace window; see PgVectorRepository's content upsert.
              // The identical-text branch never reaches this INSERT: it is refreshed by
              // PgVectorRepository#batchUpdateMetadata.
              .set(ch.lastWrittenAt(), DimTables.lastWrittenNow());
            // neither arm writes the name: a new row takes it from the W-B trigger, and a conflicting row keeps the name it has
            return conflict
              .returningResult(ch.chash(), DSL.field(DimTables.insertedByThisStatement(ch)))
              .fetch();
        });
        for (var r : returned) {
            if (!Boolean.TRUE.equals(r.value2()) && originalAbsentChashes.contains(r.value1())) {
                raced++;
                if (racedChashSample.size() < 8) {
                    racedChashSample.add(r.value1());
                }
            }
        }
        if (raced > 0) {
            // RDR-222 Phase 0: another writer committed one of this combined write's
            // originally-absent chashes between CombinedWriteService's existence
            // partition and this per-doc INSERT — this write paid a duplicate embed
            // for it. Tallied here, counted and logged by the caller after the commit
            // (nexus-wbfpw.66): this transaction can still be killed as a deadlock
            // victim and re-run, and a count taken now would repeat.
            racedOut.raced = raced;
            racedOut.embedded = toWrite.size();
            racedOut.sample.addAll(racedChashSample);
        }
        if (writtenChashesOut != null) {
            writtenChashesOut[0] = toWrite;
        }
        return toWrite.size();
    }

    /**
     * Batch REPLACE manifest for multiple docs (bead nexus-u2kwq). Each doc is
     * replaced in its OWN {@link TenantScope#withTenant} transaction that folds
     * together the {@link #writeManifest} REPLACE (the rows become the provided rows) AND
     * a {@code documents.chunk_count = rows.size()} UPDATE — collapsing the
     * client's separate {@code /manifest/write} + chunk_count {@code /update}
     * round-trips into one atomic per-doc write. A failure on one doc rolls back
     * only that doc and its doc_id is collected in {@code failed_doc_ids}; sibling
     * docs are unaffected (per-doc atomicity, cross-doc isolation). Empty list is
     * a no-op.
     *
     * @param docs each entry {@code {"doc_id": "...", "rows": [<manifest row>...]}}.
     * @param collection required, non-blank (RDR-191, Hal ruling 2026-08-12) —
     *        the ONE collection every doc's rows in THIS call are stamped
     *        with. The caller already batches per collection (WIRE
     *        CONTRACT: {@code /manifest/write_many}'s top-level {@code
     *        collection} applies to every doc in the call).
     * @return {@code {docs: <int ok>, rows: <int total written>, failed_doc_ids: [...]}}.
     */
    public Map<String, Object> writeManifestMany(String tenant, List<Map<String, Object>> docs, String collection) {
        return writeManifestMany(tenant, docs, collection, null);
    }

    /**
     * Overload adding the optional {@code complete} map (nexus-5xn3k.2, memo
     * §3.3): {@code {doc_id: content_hash}} for docs whose manifest write in
     * THIS call is also the run's completion — the flush-grain repo path
     * ({@code ChunkBatcher}, file-atomic, position 0 always present) so the
     * hot path stamps completion inside the transaction it already runs, no
     * extra round trip. Docs not present in {@code complete} (or when
     * {@code complete} is null) behave exactly as the three-arg overload.
     *
     * <p>A doc whose completion stamp is refused (fail-closed verify:
     * missing&gt;0 or referenced!=rows.size()) does NOT fail the doc's
     * manifest write — that write already succeeded and is correct
     * (over-work-never-under-work, memo §3.5). It is reported in the
     * response's {@code complete_refused} list instead of
     * {@code failed_doc_ids}.
     *
     * <p>{@code sweep} defaults to {@code false} — BACKWARD COMPATIBLE with
     * every existing caller of this overload (see the 5-arg overload below).
     *
     * @return {@code {docs, rows, failed_doc_ids, failed, complete_refused, complete_refused_count}}
     */
    public Map<String, Object> writeManifestMany(String tenant, List<Map<String, Object>> docs, String collection,
                                                  Map<String, String> complete) {
        return writeManifestMany(tenant, docs, collection, complete, false);
    }

    /**
     * Overload adding the optional {@code sweep} flag (nexus-eslkl / T2
     * nexus/design-eslkl-hook-lock-narrowing §8.1). Defaults to {@code false}
     * on every OTHER overload above — a caller that does not opt in gets
     * byte-for-byte the same behaviour as before this flag existed
     * (BACKWARD COMPATIBLE, deliberately, so an in-flight client build
     * against the 3-arg shape keeps working unchanged).
     *
     * <p>When {@code true}, nexus-39upx's superseded-vector sweep runs for
     * each doc that drops at least one chash — its DELETE firing in a
     * SEPARATE transaction immediately after the doc's own manifest
     * transaction commits (nexus-11gh6 rev 2 §2.3; see {@link
     * #runSweepTransaction} for why it cannot share that transaction). A
     * per-{@code (tenant, collection)} advisory gate ({@link
     * #acquireSweepGateShared} / {@link #acquireSweepGateExclusive}) makes
     * the sweep's {@code NOT EXISTS} guard authoritative for the duration
     * of its DELETE: every manifest writer for the same collection takes
     * the gate SHARED before inserting, and a pending or granted EXCLUSIVE
     * sweep blocks new SHARED grants, so the guard can never miss an
     * in-flight writer. This CLOSES the engine-side manifest-insert-vs-
     * sweep-delete write-skew nexus-11gh6 documents — see {@link
     * #runSweepTransaction}'s javadoc for the precise scope of what is (and
     * is not) closed.
     *
     * <p>What this does NOT close: the CLIENT-side upload-window race
     * (nexus-kl2z6), where a concurrent flush worker's T3 vector write for
     * a shared chash can land before its OWN manifest write reaches the
     * engine — no engine-side lock can gate an event the engine has not
     * yet been told about. That is a separate, bounded residual; the
     * client's own sweep ({@code _sweep_superseded_vectors_many}) remains
     * the required safety net for THAT axis until nexus-kl2z6 resolves
     * (nexus-wxjr6).
     *
     * <p>Response gains {@code swept} (total T3 rows deleted across every
     * doc in this call), {@code sweep_skipped} (docs where the sweep was
     * attempted but could not run to completion — before-read or delete
     * failure; fail-open, NEVER fails the doc's manifest write) and
     * {@code sweep_detail} (per-doc {@code {doc_id, dropped, swept, kept, errored, swept_chashes,
     * swept_chashes_truncated}}; {@code swept_chashes} is the chashes the sweep deleted, capped at
     * {@link #SWEPT_CHASHES_REPORT_CAP}, RDR-192 Step 13)
     * for every doc where at least one chash dropped out of the manifest).
     * All three are present and zero/empty when {@code sweep=false}.
     *
     * @return {@code {docs, rows, failed_doc_ids, failed, complete_refused,
     *         complete_refused_count, swept, sweep_skipped, sweep_detail}}
     */
    public Map<String, Object> writeManifestMany(String tenant, List<Map<String, Object>> docs, String collection,
                                                  Map<String, String> complete, boolean sweep) {
        return writeManifestMany(tenant, docs, collection, complete, sweep, null);
    }

    /**
     * nexus-kl2z6 increment 1 — the COMBINED WRITE: extends the {@code
     * sweep}-flagged overload with the design memo's §0 recommendation.
     * When {@code resolvedChunks} is non-null, each doc's chunk VECTOR rows
     * are upserted into {@code chunks_<dim>} INSIDE that doc's OWN per-doc
     * transaction (see {@link #writeManifestRows(DSLContext, String,
     * String, String, List, Map, int[])}), BEFORE the manifest rows are
     * replaced, under the SAME sweep gate SHARED that transaction
     * already takes. A chunk row from this path can therefore never be
     * observed committed without the manifest row that references it (and
     * vice versa) — there is no window to size, because there is no
     * interval (design memo §0).
     *
     * <p>{@code resolvedChunks} MUST already be fully resolved — embedded,
     * NUL-sanitized, existence-partitioned against RDR-181 (known chashes
     * never re-embedded) — by the caller ({@code CombinedWriteService})
     * entirely OUTSIDE any transaction, BEFORE this method's first per-doc
     * transaction opens. No embedding work ever runs inside a
     * {@code writeManifestMany} transaction.
     *
     * <p>RDR-191 (Hal ruling 2026-08-12): {@code collection} is REQUIRED,
     * unconditionally — every OTHER overload above delegates here with the
     * SAME caller-supplied value, non-combined-write callers included.
     * {@code resolvedChunks} alone toggles the combined-write behaviour;
     * {@code null} means "no combined write" (byte-for-byte the pre-kl2z6
     * manifest-only path), and the response omits {@code chunks_written}
     * entirely in that case (adding an always-present key, even
     * zero-valued, would NOT be byte-for-byte identical).
     *
     * @param collection      required, non-blank — the ONE collection every
     *        row of every doc in THIS call is stamped with. Also drives
     *        {@code chunks_<dim>} table dispatch when {@code resolvedChunks
     *        != null}.
     * @param resolvedChunks  pre-resolved {@code chash -> ResolvedChunk}
     *        map from this call's {@code chunks} payload, or {@code null}
     *        for no combined write.
     * @return {@code {docs, rows, failed_doc_ids, failed, complete_refused,
     *         complete_refused_count, swept, sweep_skipped, sweep_detail}}
     *         plus {@code chunks_written} when {@code resolvedChunks !=
     *         null}.
     */
    public Map<String, Object> writeManifestMany(String tenant, List<Map<String, Object>> docs, String collection,
                                                  Map<String, String> complete, boolean sweep,
                                                  Map<String, ResolvedChunk> resolvedChunks) {
        return writeManifestMany(tenant, docs, collection, complete, sweep, resolvedChunks, null);
    }

    /**
     * RDR-210 Phase 6 Step 1 — the combined write as a per-document MOVE into {@code collection}, the
     * source collection's model sibling. Package-private: the only caller is {@link
     * CombinedWriteService#moveDocsCombined}, and no public route reaches it. {@code move == null} is
     * exactly the six-argument overload.
     *
     * <p>With a move, each document's OWN transaction (the one above, same locks, same chunk-then-manifest
     * order) additionally (1) refuses the document unless its current manifest chashes and collection
     * equal what the caller read ({@link MovePreconditionFailedException}), a tombstoned document
     * ({@link TombstonedDocumentException}), (2) sets {@code catalog_documents.physical_collection} to
     * {@code collection}, and (3) re-homes the document's {@code document_aspects},
     * and {@code document_highlights} rows, and the document's unconsumed {@code aspects} task (see {@link #completeMove}).
     * The response gains {@code move} ({@code source}, {@code satellites}) for the documents that
     * committed. Sweep is not combined with a move: the source chunks are left for the job to delete.
     */
    Map<String, Object> writeManifestMany(String tenant, List<Map<String, Object>> docs, String collection,
                                           Map<String, String> complete, boolean sweep,
                                           Map<String, ResolvedChunk> resolvedChunks, DocumentMove move) {
        requireNonBlank(collection, "collection");
        if (move != null && move.sourceCollection().equals(collection)) {
            throw new IllegalArgumentException("a document move needs a target other than its source collection");
        }
        if (move != null) {
            move.requireRowsMatchExpected(docs);
        }
        refuseRowsUnderSupersededCollection(tenant, collection, docs);
        // nexus-h6d89: write_manifest_many_timing — the manifest-write twin
        // of register_many_timing (line ~1469). tMethodStart/tMethodEnd
        // bracket the WHOLE call (identical convention to that event's
        // total_ms); the three accumulators sum strict sub-intervals of
        // that span across every doc in the batch, so total_ms is always
        // >= before_read_ms + write_ms + sweep_ms by construction (floor
        // arithmetic only ever loses precision downward on the sum of
        // parts, never on the whole). Purely additive instrumentation —
        // no existing statement is reordered, no transaction shape, lock
        // order, timeout, or fail-open branch changes.
        long tMethodStart = System.nanoTime();
        int docsCount = docs == null ? 0 : docs.size();
        long[] beforeReadNanosTotal = {0};
        long[] writeNanosTotal = {0};
        long[] sweepNanosTotal = {0};
        int okDocs = 0;
        int totalRows = 0;
        int totalSwept = 0;
        int sweepSkipped = 0;
        int totalChunksWritten = 0;
        // RDR-210 Phase 6 Step 1: satellite rows re-homed by the documents of this call that committed.
        int[] moveSatelliteTotals = new int[MOVE_SATELLITE_KEYS.size()];
        List<String> failed = new ArrayList<>();
        List<Map<String, Object>> failedDetail = new ArrayList<>();
        List<Map<String, Object>> completeRefused = new ArrayList<>();
        List<Map<String, Object>> sweepDetail = new ArrayList<>();
        // RDR-223 P1.2 (bead nexus-z0o2p.3): per-document {doc_id -> chashes this write dropped
        // from that document's previous manifest}, filled for every document whose transaction
        // committed, whether or not `sweep` is on. Insertion-ordered so the response follows
        // request order. See the dropped_chashes note at the response build below.
        Map<String, List<String>> droppedByDoc = new LinkedHashMap<>();
        // RDR-223 fix round: committed documents whose previous-manifest read failed, so their drop
        // list is UNKNOWN (not empty). Reported explicitly as dropped_unknown, never as a missing key.
        List<String> droppedUnknown = new ArrayList<>();
        // RDR-222 Phase 0 fix round (bead nexus-ulrjq, code-review CRITICAL): chashes
        // already WRITTEN (committed) by an earlier doc of THIS SAME call. A doc's
        // own per-doc INSERT hitting ON CONFLICT against a chash a SIBLING doc of
        // this same writeManyCombined/writeManifestMany call already wrote moments
        // earlier is not a race with another WRITER — it is this request's own
        // RDR-108 shared-chash fan-out (CombinedWriteService's existence-partition
        // ran ONCE, before any per-doc write, so every doc referencing a shared
        // chash sees it as absent identically). Populated ONLY after a doc's
        // tenantScope.withTenant call returns (i.e. after that doc's transaction
        // COMMITS, see the writtenChashesHolder merge below) — a doc whose write
        // throws and lands in `failed` never contributes, and a DeadlockRetry-ed
        // attempt (the per-doc transaction is retried since nexus-wbfpw.66) cannot
        // double-contribute either, since only a call that actually returns normally
        // merges into this set.
        Set<String> requestWrittenChashes = new HashSet<>();
        if (docs != null) {
            for (Map<String, Object> d : docs) {
                String docId = s(d, "doc_id");
                Object rawRows = d.get("rows");
                @SuppressWarnings("unchecked")
                List<Map<String, Object>> rows = rawRows instanceof List<?> l
                    ? (List<Map<String, Object>>) l
                    : List.of();
                String completeHash = (complete != null && docId != null) ? complete.get(docId) : null;
                // Per-doc sweep outcome, populated either inside the txn lambda
                // below (the beforeReadFailed case) or AFTER it returns (the
                // normal case — nexus-11gh6 rev 2 §2.3 moved the sweep DELETE
                // to its own transaction, fired post-commit; see
                // runSweepTransaction). Effectively-final array cells — a
                // local var cannot be assigned from within the lambda.
                Map<String, Object>[] sweepOutcome = new Map[1];
                Set<String>[] beforeHolder = new Set[1];
                int[] chunksWrittenHolder = new int[1];
                List<String>[] newlyWrittenChashesHolder = new List[1];
                int[] moveSatelliteHolder = new int[MOVE_SATELLITE_KEYS.size()];
                // nexus-wbfpw.66: everything the per-doc transaction below produces for the
                // caller lives in these holders, ZEROED AT THE TOP of each attempt (the
                // transaction runs under DeadlockRetry and is re-run from scratch after a
                // 40P01), and is merged into the request-wide accumulators ONLY after the
                // commit. docRefused used to be the request-wide completeRefused list itself,
                // appended to from inside the transaction, so a retried attempt listed the same
                // refusal twice.
                List<Map<String, Object>> docRefused = new ArrayList<>();
                RacedEmbeds docRaced = new RacedEmbeds();
                final String[] docCollection = {collection};   // the registry row's current label, set by the write transaction's locked read
                try {
                    if (docId == null || docId.isBlank()) {
                        throw new IllegalArgumentException("'doc_id' required");
                    }
                    // (chunk_count folds inside writeManifestRows — nexus-b6enc
                    // F5 unified the fold for the single-doc and batch paths.)
                    docCollection[0] = collection;   // the row's current label once the write transaction has read it
                    RenameFollow.run(collection, gate -> manifestWriteTxn(tenant, "catalog.writeManifestMany " + collection, ctx -> {
                        sweepOutcome[0] = null;
                        beforeHolder[0] = null;
                        chunksWrittenHolder[0] = 0;
                        newlyWrittenChashesHolder[0] = null;
                        java.util.Arrays.fill(moveSatelliteHolder, 0);
                        docRefused.clear();
                        docRaced.reset();
                        // RDR-223 P2.2 fix round (nexus-z0o2p.12): take the document's write
                        // locks BEFORE reading its previous manifest, in writeManifestRows's own
                        // order (document exists, sweep gate SHARED, index-run lock). Both locks
                        // are transaction-scoped and re-entrant, so writeManifestRows taking them
                        // again below costs nothing. Before this the read ran first: two
                        // concurrent replacers of one document both read the same previous
                        // manifest M0, so neither one's dropped list named the other's chunks
                        // and the loser's chunks stayed in T3 with no owner. Now the second
                        // replacer waits here for the first to commit, then reads the
                        // first's manifest and drops (and, with sweep on, sweeps) its chunks.
                        requireNonBlank(collection, "collection");
                        requireDocumentExists(ctx, tenant, docId);
                        acquireSweepGateShared(ctx, tenant, gate);   // the label this attempt was given (RenameFollow)
                        acquireIndexRunLock(ctx, tenant, docId);
                        docCollection[0] = registryFirst(ctx, tenant, collection, gate);   // before requireMovePrecondition's document row locks
                        // RDR-210 Phase 6 Step 1: under the document's write locks, so a client write that
                        // committed before them is seen and one that comes after waits for this commit.
                        if (move != null) {
                            requireMovePrecondition(ctx, tenant, docId, move);
                            java.util.function.Consumer<String> afterPrecondition = afterMovePreconditionHookForTests;
                            if (afterPrecondition != null) afterPrecondition.accept(docId);
                        }
                        // nexus-eslkl: the sweep's "before" read MUST happen before
                        // writeManifestRows deletes doc_id's current rows below —
                        // it is the only way to learn which chashes THIS write drops.
                        // Savepoint-guarded (fail-open): a before-read failure must
                        // not abort the manifest write that follows it in the SAME
                        // transaction (TenantScope.withTenant rolls back the WHOLE
                        // transaction on any propagated exception).
                        //
                        // code-review-expert Important-2: the fallback sentinel is
                        // `null`, NOT Set.of() — a legitimately EMPTY manifest (a
                        // brand-new doc with nothing to drop) and a FAILED read must
                        // be distinguishable, because the accounting below routes a
                        // failed read into sweep_skipped/sweep_detail same as a
                        // failed delete. Collapsing both into Set.of() silently
                        // dropped a before-read failure on the floor — not counted
                        // anywhere, not in sweep_skipped, not in sweep_detail — the
                        // exact "swallowed failure" class nexus-fhhwf already fixed
                        // once for the doc-level catch a few lines up.
                        //
                        // RDR-223 P1.2 (bead nexus-z0o2p.3): the read now runs with `sweep`
                        // OFF too. A multi-batch writer writes its first batch with sweep off
                        // and needs the dropped list in the response to carry to the
                        // document's last append; before this, that list was computed only
                        // for a sweep. The read is the same savepoint-guarded, fail-open PK
                        // read; with sweep off a failed read costs only the list (the doc's
                        // entry is left out of dropped_chashes and the RDR-192 reaper covers
                        // the un-swept chunks), never the write.
                        long tBeforeReadStart = System.nanoTime();
                        // one reading of the latch for this attempt: the before-read below and the span clear of writeManifestRows see the same answer
                        final Gate3 attemptSpansGate = DepartedWriterSpans.pinned(gate3);
                        // nexus-pvkbv: the same read also yields the rows' collection and own span, which
                        // writeManifestRows hands to the departed-chunk span clear.
                        List<DepartedWriterSpans.Gone> beforeRows =
                            withSavepointFailOpen(ctx, "write_manifest_many_sweep_before_read_failed",
                                  tenant, docId, () -> {
                                      java.util.function.BiConsumer<String, DSLContext> hook = beforeReadHookForTests;
                                      if (hook != null) hook.accept(docId, ctx);
                                      return currentManifestRows(ctx, tenant, docId, attemptSpansGate);
                                  }, null);
                        Set<String> beforeRead = beforeRows == null ? null : chashesOf(beforeRows);
                        long tBeforeReadEnd = System.nanoTime();
                        // nexus-wbfpw.66: the two time accumulators (this one and writeNanosTotal) are NOT
                        // zeroed per attempt, on purpose. They measure time spent, so EVERY attempt adds
                        // to them, a deadlock-killed one included (the write phase adds in a finally
                        // below). Backoff sleeps and the rollback fall in neither, so
                        // write_manifest_many_timing still sums to <= total_ms.
                        beforeReadNanosTotal[0] += (tBeforeReadEnd - tBeforeReadStart);
                        boolean beforeReadFailed = sweep && beforeRead == null;
                        long tWriteStart = tBeforeReadEnd;
                        try {
                            writeManifestRows(ctx, tenant, docId, docCollection[0], docCollection[0], rows,
                                    resolvedChunks, chunksWrittenHolder,
                                    requestWrittenChashes, newlyWrittenChashesHolder, docRaced,
                                    beforeRows == null ? PRIOR_ROWS_UNREAD : beforeRows, attemptSpansGate);
                            if (move != null) {
                                completeMove(ctx, tenant, docId, docCollection[0], move.sourceCollection(), moveSatelliteHolder);
                                // The job's record of this move, in the same transaction. Lock order for a job's
                                // move: the sweep gate (shared) and the index-run lock above, then the job row.
                                if (move.jobId() != null) {
                                    ReembedJobRepository.recordMoveInTxn(ctx, tenant, move.jobId(), docId);
                                }
                                java.util.function.Consumer<String> afterCompleted = afterMoveCompletedHookForTests;
                                if (afterCompleted != null) afterCompleted.accept(docId);
                            }
                            if (beforeReadFailed) {
                                // Nothing to compute — the before-read itself is what
                                // failed, so `dropped` was never determined. Reported
                                // as an honest errored=true outcome, never silently
                                // absorbed into "nothing to sweep".
                                Map<String, Object> failedRead = new LinkedHashMap<>();
                                failedRead.put("doc_id", docId);
                                failedRead.put("dropped", 0);
                                failedRead.put("swept", 0);
                                failedRead.put("kept", 0);
                                failedRead.put("errored", true);
                                failedRead.put("reason", "before_read_failed");
                                putSweptChashes(failedRead, List.of());
                                sweepOutcome[0] = failedRead;
                                // shakedown-880-c: no sweep runs for this document, so what it dropped would wait out the
                                // reaper's 30 day grace; the triggers have stamped the dropped keys with this transaction's
                                // time, and those are recorded as pending the reaper's drain
                                withSavepointFailOpen(ctx, "write_manifest_many_pending_sweep_record_failed", tenant, docId,
                                    () -> PendingSweep.recordFromOrphanClock(ctx, tenant, docCollection[0], docId), 0);
                            } else if (beforeRead != null) {
                                // nexus-11gh6 rev 2 §2.3: capture `before` for the
                                // POST-COMMIT dropped-chash computation below — this
                                // lambda is the only place that has it. The actual
                                // sweep DELETE no longer runs in this transaction.
                                // RDR-223 P1.2: captured with sweep off too.
                                beforeHolder[0] = beforeRead;
                                // shakedown-880-c: the post-commit sweep below runs in its own transaction and fails open;
                                // the keys it is meant to drop are recorded HERE, in the manifest transaction, so a sweep
                                // that fails leaves a record the reaper drains without the 30 day grace
                                if (sweep) {
                                    List<String> droppedNow = computeDroppedChashes(beforeRead, rows);
                                    if (!droppedNow.isEmpty()) {
                                        withSavepointFailOpen(ctx, "write_manifest_many_pending_sweep_record_failed", tenant, docId,
                                            () -> PendingSweep.record(ctx, tenant, docCollection[0], docId, droppedNow), 0);
                                    }
                                }
                            }
                            if (completeHash != null) {
                                stampCompleteIfVerified(ctx, tenant, docId, completeHash, rows.size(), docRefused, attemptSpansGate);
                            }
                        } finally {
                            writeNanosTotal[0] += (System.nanoTime() - tWriteStart);
                        }
                        return null;
                    }));
                    // RDR-222 Phase 0 fix round (bead nexus-ulrjq): merge THIS doc's
                    // newly-written chashes into the request-scoped set only NOW that
                    // its transaction has committed (tenantScope.withTenant returned
                    // normally) — never inside the lambda above, which runs BEFORE
                    // commit.
                    if (newlyWrittenChashesHolder[0] != null) {
                        requestWrittenChashes.addAll(newlyWrittenChashesHolder[0]);
                    }
                    // nexus-wbfpw.66: the committed attempt's refusals and raced embeds, once.
                    completeRefused.addAll(docRefused);
                    docRaced.flush(collection);
                    for (int i = 0; i < moveSatelliteTotals.length; i++) moveSatelliteTotals[i] += moveSatelliteHolder[i];
                    okDocs++;
                    totalRows += rows.size();
                    totalChunksWritten += chunksWrittenHolder[0];
                    // nexus-11gh6 rev 2 §2.3: fired ONLY after the manifest
                    // transaction above has COMMITTED (this line is unreachable
                    // if that transaction threw or failed to commit — control
                    // would have jumped to the catch below instead). Runs in
                    // its OWN transaction: the one above already holds the
                    // sweep gate SHARED (via writeManifestRows), and a
                    // shared-to-exclusive upgrade on the SAME key within one
                    // transaction deadlocks deterministically against a
                    // second, concurrent sweep=true writer doing the same —
                    // routine, not hypothetical, under ChunkBatcher's
                    // flush_concurrency=3. This also closes nexus-3wtku by
                    // construction: a doc that lands in `failed` below never
                    // reaches this line, so a rolled-back manifest write can
                    // no longer contribute a "swept" count to the response.
                    if (beforeHolder[0] == null) {
                        droppedUnknown.add(docId);
                    }
                    if (beforeHolder[0] != null) {
                        List<String> dropped = computeDroppedChashes(beforeHolder[0], rows);
                        droppedByDoc.put(docId, dropped);
                        if (sweep && !dropped.isEmpty()) {
                            long tSweepStart = System.nanoTime();
                            sweepOutcome[0] = runSweepTransaction(tenant, docId, collection, dropped);   // the request's own name: the id it named, if any, decides the row
                            sweepNanosTotal[0] += (System.nanoTime() - tSweepStart);
                        }
                    }
                } catch (Exception e) {
                    // RDR-229 P3.5a (review F5): the registry's typed refusals are the answer of the request, not of this document: an
                    // id freed or retired after the pre-check answers 404/409, never a 200 with the document in failed_doc_ids
                    if (CollectionIdRefusals.isRefusal(e)) throw (RuntimeException) e;
                    // nexus-fhhwf: the per-doc swallow used to discard the
                    // CAUSE — a chash CHECK violation surfaced as a bare id
                    // in failed_doc_ids and took 3 deploy-gate iterations to
                    // diagnose. Classify and return a structured reason.
                    Map<String, Object> detail = failureDetail(docId, e);
                    log.debug("event=write_manifest_many_doc_failed tenant={} doc_id={} reason={} sqlstate={}",
                              tenant, docId, detail.get("reason"), detail.get("sqlstate"));
                    if (e instanceof MovePreconditionFailedException mp) {
                        log.info("event=document_move_precondition_failed tenant={} doc_id={} source={} target={} changed={}",
                                 tenant, docId, move == null ? "" : move.sourceCollection(), collection, mp.changed());
                    }
                    failed.add(docId);
                    failedDetail.add(detail);
                    // nexus-wbfpw.66: the attempt that finally failed may have stamped a before_read_failed
                    // outcome inside its rolled-back transaction; a failed doc reports no sweep outcome.
                    sweepOutcome[0] = null;
                }
                if (sweep) {
                    Map<String, Object> outcome = sweepOutcome[0];
                    if (outcome != null) {
                        sweepDetail.add(outcome);
                        totalSwept += (Integer) outcome.get("swept");
                        if (Boolean.TRUE.equals(outcome.get("errored"))) {
                            sweepSkipped++;
                        }
                    }
                }
            }
        }
        // nexus-h6d89: write_manifest_many_timing. sweep_reasons is a CLOSED-
        // vocabulary tally derived ONLY for this log line — never written
        // into `result` (sweep_detail, the wire-facing per-doc form, is
        // unchanged) — counting each errored sweepDetail entry's `reason`
        // (classifySweepFailureReason's gate_timeout/statement_timeout/
        // sweep_failed, plus the separate before_read_failed stamp site).
        // Key-sorted (TreeMap) for a deterministic line; empty when no
        // sweep failed open this call.
        java.util.Map<String, Integer> sweepReasonCounts = new java.util.TreeMap<>();
        for (Map<String, Object> d : sweepDetail) {
            if (Boolean.TRUE.equals(d.get("errored"))) {
                String reason = String.valueOf(d.get("reason"));
                sweepReasonCounts.merge(reason, 1, Integer::sum);
            }
        }
        StringBuilder sweepReasonsSb = new StringBuilder();
        for (var e : sweepReasonCounts.entrySet()) {
            if (sweepReasonsSb.length() > 0) sweepReasonsSb.append(',');
            sweepReasonsSb.append(e.getKey()).append('=').append(e.getValue());
        }
        long tMethodEnd = System.nanoTime();
        // caller: the two production entry points into this overload -- the
        // POST /v1/catalog/manifest/write_many route (resolvedChunks == null,
        // via the sweep-flagged overload) and CombinedWriteService's combined
        // write (resolvedChunks != null) -- share this one line, so a per-route
        // p99 needs the field to split them (substantive critique, 2026-09-09).
        String caller = resolvedChunks == null ? "write_many" : "combined_write";
        log.info("event=write_manifest_many_timing tenant={} caller={} docs={} rows={} "
                + "before_read_ms={} write_ms={} sweep_ms={} total_ms={} "
                + "swept={} sweep_failed={} sweep_reasons={}",
            tenant, caller, docsCount, totalRows,
            beforeReadNanosTotal[0] / 1_000_000,
            writeNanosTotal[0] / 1_000_000,
            sweepNanosTotal[0] / 1_000_000,
            (tMethodEnd - tMethodStart) / 1_000_000,
            totalSwept, sweepSkipped, sweepReasonsSb);
        if (!failedDetail.isEmpty()) {
            // One aggregate WARN per request (review: a systemic failure
            // across a 1000-doc batch must not emit 1000 WARN lines); the
            // full per-doc detail rides the RESPONSE + per-doc debug above.
            log.warn("event=write_manifest_many_failures tenant={} failed={} of={} sample={}",
                     tenant, failedDetail.size(), docs == null ? 0 : docs.size(),
                     failedDetail.subList(0, Math.min(3, failedDetail.size())));
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("docs", okDocs);
        result.put("rows", totalRows);
        result.put("failed_doc_ids", failed);   // back-compat
        result.put("failed", failedDetail);     // nexus-fhhwf: the diagnosable form
        result.put("complete_refused", completeRefused); // nexus-5xn3k.2: fail-closed stamp refusals
        // stacked-review item 2: a scalar sibling to the list — the ocf52-style
        // "ignorable list" problem (a caller that only checks docs/rows success
        // counts can silently never look at complete_refused; a non-zero scalar
        // is harder to miss in a log line or a quick response-shape glance).
        result.put("complete_refused_count", completeRefused.size());
        // nexus-eslkl: same "scalar sibling to a list" discipline — swept/
        // sweep_skipped are hard to miss even if a caller never inspects
        // sweep_detail (mirrors _record_superseded_swept /
        // _record_superseded_sweep_skip's CLI-summary contract client-side).
        result.put("swept", totalSwept);
        result.put("sweep_skipped", sweepSkipped);
        result.put("sweep_detail", sweepDetail);
        // RDR-223 P1.2 (bead nexus-z0o2p.3): {doc_id -> the chashes this write dropped from
        // that document's previous manifest}, one entry per document whose write committed
        // (an empty list for a new or unchanged document; a document that failed has none).
        // Present whether or not `sweep` is on; with sweep on it equals the list handed to
        // the sweep. Uncapped: it reports a write that already committed (Sam, 2026-09-29,
        // nexus-z0o2p.1). A multi-batch writer carries a document's list to that document's
        // last append as `sweep_chashes`.
        result.put("dropped_chashes", droppedByDoc);
        // The scalar twin of dropped_chashes: every list that gates a destructive decision carries
        // a count. Same key set as dropped_chashes.
        Map<String, Integer> droppedCount = new LinkedHashMap<>();
        for (var e : droppedByDoc.entrySet()) droppedCount.put(e.getKey(), e.getValue().size());
        result.put("dropped_count", droppedCount);
        // A committed document listed here has NO entry in dropped_chashes / dropped_count because
        // its previous-manifest read failed: its drop list is unknown, which is different from an
        // empty one. An absent doc_id is in neither map nor this array only if its write failed.
        result.put("dropped_unknown", droppedUnknown);
        // nexus-kl2z6 increment 1 (design memo §5.1/§5.2): ONLY present when
        // this call actually carried `chunks` — an absent field is what
        // makes the no-chunks path byte-for-byte identical to pre-kl2z6
        // behaviour, and its PRESENCE is the client's only runtime signal
        // that this engine understands the combined write (an old engine
        // silently drops the unknown `chunks` request field with no error,
        // so the client checks for this key's absence to fail loud instead
        // of silently losing content).
        if (resolvedChunks != null) {
            result.put("chunks_written", totalChunksWritten);
        }
        if (move != null) {
            // RDR-210 Phase 6 Step 1: present only on a move. satellites counts rows re-homed to the target
            // (*_moved) and source rows deleted because the target already held that unique key (*_replaced).
            Map<String, Integer> satellites = new LinkedHashMap<>();
            for (int i = 0; i < MOVE_SATELLITE_KEYS.size(); i++) satellites.put(MOVE_SATELLITE_KEYS.get(i), moveSatelliteTotals[i]);
            Map<String, Object> moveOut = new LinkedHashMap<>();
            moveOut.put("source", move.sourceCollection());
            moveOut.put("target", collection);
            moveOut.put("satellites", satellites);
            result.put("move", moveOut);
        }
        return result;
    }

    /** Keys of the satellite counters of a document move, in counter order. */
    private static final List<String> MOVE_SATELLITE_KEYS = List.of(
        "document_aspects_moved", "document_aspects_replaced",
        "document_highlights_moved");

    /**
     * The precondition of a document move, read in the document's transaction: the document is live, its
     * manifest rows are exactly the chashes the caller read (position order) and all name the source
     * collection. A document with no manifest rows is compared by its {@code physical_collection}.
     * Anything else is {@link MovePreconditionFailedException}: the next pass sees the document wherever
     * the client put it.
     */
    private void requireMovePrecondition(DSLContext ctx, String tenant, String docId, DocumentMove move) {
        if (isTombstonedDocument(ctx, tenant, docId)) {
            throw new TombstonedDocumentException(docId, "move refused: document is tombstoned: " + docId);
        }
        List<String> want = move.expectedChashes().get(docId);
        if (want == null) {
            throw new IllegalArgumentException("move precondition missing for document: " + docId);
        }
        var current = ctx.select(CHK_CHASH_HEX, CollectionIdReads.manifestLabel(gate3)).from(CATALOG_DOCUMENT_CHUNKS)
                         .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                                .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
                                .and(liveParentDoc(ctx, tenant)))
                         .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
                         .fetch();
        List<String> have = new ArrayList<>(current.size());
        boolean namesSource = true;
        for (var r : current) {
            have.add(r.value1() == null ? "" : r.value1().toLowerCase(java.util.Locale.ROOT));
            namesSource &= move.sourceCollection().equals(r.value2());
        }
        if (current.isEmpty()) {
            String physical = ctx.select(CollectionIdReads.docLabel(gate3)).from(CATALOG_DOCUMENTS)
                                 .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                                        .and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                                        .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                                 .fetchOne(CollectionIdReads.docLabel(gate3));
            namesSource = move.sourceCollection().equals(physical);
        }
        if (!namesSource) {
            throw new MovePreconditionFailedException(docId, "collection_changed");
        }
        if (!want.equals(have)) {
            throw new MovePreconditionFailedException(docId, "manifest_changed");
        }
    }

    /**
     * The rest of a document move, after {@link #writeManifestRows} replaced the manifest with rows
     * naming {@code target}: point the document at {@code target} and re-home its satellites, in the same
     * transaction (RDR-210 §"Every collection-scoped table's disposition": the REPOINT satellites).
     *
     * <p>A satellite belongs to the document by {@code doc_id} equal to its tumbler. The RDR also named a
     * second arm, an empty {@code doc_id} with a {@code source_path} equal to the document's path; it can
     * match nothing: {@code document_aspects.doc_id} is NOT
     * NULL with a composite foreign key to {@code catalog_documents} (fk-001, hygiene-001), so a row with
     * no document cannot exist. {@code DocumentMoveTest#noDocLessSatelliteRowCanExist} pins that premise.
     *
     * <p>Where {@code target} already holds a row with the same unique key ({@code (tenant, collection,
     * source_path)} for aspects), or a row of the same document under another path (the unique index of
     * aspects-006-2, nexus-8ps97), the row the keep rule favours (newer {@code extracted_at}, then smaller
     * {@code source_path}) stands and the other is deleted; a different document's row at the same path stands.
     * {@code document_highlights} is unique on {@code (tenant, doc_id)}, collection not included, so it
     * has no such case. {@code counts} receives the {@link #MOVE_SATELLITE_KEYS} counters.
     */
    private void completeMove(DSLContext ctx, String tenant, String docId, String target, String source,
                                     int[] counts) {
        // RDR-231 step 4: the pre-check in the re-embed runner keeps a taken URI from reaching here at all; this is
        // the backstop for a holder that appeared since. Before any UPDATE, so nothing has moved when it throws.
        requireMoveUriFree(ctx, tenant, docId, source, target);
        // RDR-235 (nexus-5r2sc.2.6): the document's unconsumed aspects tasks (available, claimed and dead) name
        // the source in their body, so they move with it, in this transaction. FIRST of the satellites: the tuple
        // row lock comes before any document_aspects statement (the claim-fenced aspect write's own order).
        // No collision step: a task's id comes from its doc_id, and one document has one tumbler.
        AspectTaskRefs.rewriteCollectionForDoc(ctx, tenant, source, target, docId);
        // RDR-229 P3.1: the satellites follow the document to the target. The id only (P4.0 stage B): the W-B name-from-id triggers
        // (vectors-090) set the name column of these three tables while it exists, because the update moves the id and leaves the name, so
        // this statement runs on both sides of the P4.1 drop, where the name columns are gone.
        final Long targetId = CollectionIds.require(ctx, tenant, target);
        int pointed = ctx.update(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, targetId)
            // deleted_at names the column the catalog-044-2 trigger definition lists next to physical_collection (UPDATE OF fires on the columns a statement
            // NAMES; the W-B trigger's rewrite of the name does not count). vectors-078-4 moves it to the id, and until it is recorded this keeps the owner
            // derivation running for a moved document. The WHERE says the value is null, so nothing changes (DocumentMoveOwnerTriggerWindowTest).
            .set(CATALOG_DOCUMENTS.DELETED_AT, CATALOG_DOCUMENTS.DELETED_AT)
            .set(CATALOG_DOCUMENTS.SOURCE_URI, NoteUri.moveTo(CATALOG_DOCUMENTS.SOURCE_URI, source, target))
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
            .execute();
        if (pointed == 0) {
            throw new TombstonedDocumentException(docId, "move refused: document is tombstoned: " + docId);
        }
        var targetAspects = DOCUMENT_ASPECTS.as("move_target_aspects");
        // nexus-8ps97, in this order, so a document is never left with no row:
        // (1) the path rule, as it always was: a source row whose path ANOTHER document holds on the target does not move, and goes;
        // (2) the keep rule over what is left: a target row of this document that a surviving source row beats (newer extracted_at, then
        //     smaller source_path) goes, and that source row then moves;
        // (3) what is left of the target's rows of this document beats or ties every source row, so the source's go.
        var otherDocsAtTarget = DOCUMENT_ASPECTS.as("move_other_doc_aspects");
        int pathBlocked = ctx.deleteFrom(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant)
                   .and(DOCUMENT_ASPECTS.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, source)))
                   .and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                   .and(DSL.exists(ctx.selectOne().from(otherDocsAtTarget)
                       .where(otherDocsAtTarget.TENANT_ID.eq(tenant)
                              .and(otherDocsAtTarget.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, target)))
                              .and(otherDocsAtTarget.SOURCE_PATH.eq(DOCUMENT_ASPECTS.SOURCE_PATH))
                              .and(otherDocsAtTarget.DOC_ID.ne(docId))))))
            .execute();
        var sourceAspects = DOCUMENT_ASPECTS.as("move_source_aspects");
        int beaten = ctx.deleteFrom(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant)
                   .and(DOCUMENT_ASPECTS.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, target)))
                   .and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                   .and(DSL.exists(ctx.selectOne().from(sourceAspects)
                       .where(sourceAspects.TENANT_ID.eq(tenant)
                              .and(sourceAspects.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, source)))
                              .and(sourceAspects.DOC_ID.eq(docId))
                              .and(AspectDocIdReplace.beats(sourceAspects.EXTRACTED_AT, sourceAspects.SOURCE_PATH,
                                  DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.SOURCE_PATH))))))
            .execute();
        counts[1] = pathBlocked + beaten + ctx.deleteFrom(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant)
                   .and(DOCUMENT_ASPECTS.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, source)))
                   .and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                   .and(DSL.exists(ctx.selectOne().from(targetAspects)
                       .where(targetAspects.TENANT_ID.eq(tenant)
                              .and(targetAspects.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, target)))
                              // one document, one row per collection (aspects-006-2's unique index): the target's row of this document
                              // stands, on any path (the path rule above already took the other documents' paths)
                              .and(targetAspects.DOC_ID.eq(docId))))))
            .execute();
        counts[0] = ctx.update(DOCUMENT_ASPECTS)
            .set(DOCUMENT_ASPECTS.COLLECTION_ID, targetId)
            .set(DOCUMENT_ASPECTS.SOURCE_URI, NoteUri.moveTo(DOCUMENT_ASPECTS.SOURCE_URI, source, target))
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant)
                   .and(DOCUMENT_ASPECTS.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, source)))
                   .and(DOCUMENT_ASPECTS.DOC_ID.eq(docId)))
            .execute();
        counts[2] = ctx.update(DOCUMENT_HIGHLIGHTS)
            .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, targetId)
            .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, NoteUri.moveTo(DOCUMENT_HIGHLIGHTS.SOURCE_URI, source, target))
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(tenant)
                   .and(DOCUMENT_HIGHLIGHTS.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, source)))
                   .and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)))
            .execute();
    }

    /**
     * RDR-231 step 4, the single-document check of a re-embed move: when the document's {@code source_uri} would
     * be rewritten onto one a LIVE document already holds, throw {@link SourceUriCollision} (holder = that
     * document's tumbler) before anything moves. Only live holders count, because catalog-016 constrains only live
     * rows; a tombstoned holder does not block. A tombstoned moving document is not checked here: the first
     * UPDATE refuses it with its own typed exception.
     */
    private void requireMoveUriFree(DSLContext ctx, String tenant, String docId, String source,
                                           String target) {
        var hit = moveUriCollisions(ctx, tenant, source, target, m -> m.TUMBLER.eq(docId))
            .stream().findFirst().orElse(null);
        if (hit != null) {
            throw new SourceUriCollision("re-embedding " + source + " into " + target, hit.value2(), hit.value3(),
                hit.value4());
        }
    }

    /**
     * The one pre-check of a move from {@code source} to {@code target} (the re-embed move and the collection rename
     * and re-home): the live documents selected by {@code movingRows} (a condition over the moving-row alias) whose
     * {@code source_uri} the move would rewrite onto a URI another live document holds, as (moving tumbler, the
     * URI, holder tumbler, holder's collection), in moving-tumbler order. The callers differ only in who moves: the
     * re-embed move names tumblers, a rename or re-home takes the source collection's own documents. A document whose
     * URI is not rewritten (not a note of {@code source}) never appears; only live rows count on both sides, because
     * catalog-016 constrains only live rows, and both sides carry an explicit tenant predicate beside RLS.
     */
    static org.jooq.Result<org.jooq.Record4<String, String, String, String>> moveUriCollisions(
            DSLContext ctx, String tenant, String source, String target,
            java.util.function.Function<dev.nexus.service.jooq.nexus.tables.CatalogDocuments, Condition> movingRows) {
        var moving = CATALOG_DOCUMENTS.as("moving");
        var holder = CATALOG_DOCUMENTS.as("holder");
        Field<String> rewritten = NoteUri.moveTo(moving.SOURCE_URI, source, target);
        // the holder's label (the 409 text only) is the registry's current name of its collection id; '' for no id (RDR-229 P4.0 stage B)
        var holderReg = CATALOG_COLLECTIONS.as("muc_reg");
        Field<String> holderLabel = DSL.coalesce(DSL.field(DSL.select(holderReg.NAME).from(holderReg)
            .where(holderReg.TENANT_ID.eq(holder.TENANT_ID).and(holderReg.COLLECTION_ID.eq(holder.PHYSICAL_COLLECTION_ID)))), DSL.inline(""));
        return ctx.select(moving.TUMBLER, holder.SOURCE_URI, holder.TUMBLER, holderLabel)
            .from(moving).join(holder).on(holder.TENANT_ID.eq(tenant).and(holder.SOURCE_URI.eq(rewritten)))
            .where(moving.TENANT_ID.eq(tenant))
            .and(movingRows.apply(moving))
            .and(moving.DELETED_AT.isNull())
            .and(rewritten.ne(moving.SOURCE_URI))
            .and(holder.DELETED_AT.isNull())
            .and(holder.TUMBLER.ne(moving.TUMBLER))
            .orderBy(moving.TUMBLER)
            .fetch();
    }

    /**
     * RDR-231 step 4, the re-embed runner's check before it embeds: for each of {@code docIds} whose rewritten
     * {@code source_uri} a live document holds, the holder's tumbler. One query for the batch. A document whose
     * URI is free, is not a note of {@code source}, or is tombstoned is absent. {@link #completeMove} repeats the
     * check per document as a backstop for a holder that appears after this read.
     */
    public Map<String, String> moveUriHolders(String tenant, String source, String target,
                                              java.util.Collection<String> docIds) {
        if (docIds.isEmpty()) {
            return Map.of();
        }
        return tenantScope.withTenant(tenant, ctx -> {
            Map<String, String> out = new LinkedHashMap<>();
            for (var r : moveUriCollisions(ctx, tenant, source, target, m -> m.TUMBLER.in(docIds))) {
                out.putIfAbsent(r.value1(), r.value3());
            }
            return out;
        });
    }

    /**
     * Fail-open wrapper for a sweep sub-step (nexus-eslkl). Runs {@code body}
     * under a JDBC SAVEPOINT taken on the transaction's own connection and
     * rolls back to it on ANY exception, so a sweep failure can never leave
     * the surrounding transaction in PostgreSQL's aborted state — which
     * would otherwise silently kill the manifest write, chunk_count update,
     * and completion stamp that run AFTER it in the same transaction
     * ({@link TenantScope#withTenant} rolls back the WHOLE transaction on
     * any exception that escapes the lambda it wraps; a plain Java
     * try/catch around the sweep call, with no savepoint, does NOT undo
     * Postgres's server-side "current transaction is aborted" state once a
     * statement inside it has errored).
     *
     * <p>Logs at WARNING and returns {@code fallback} on any failure — never
     * rethrows. This is the mechanism, not the policy: "sweep errors are
     * fail-open" is the memo's requirement (over-retention is recoverable,
     * over-deletion is not); this method is what makes that true even
     * though the sweep now shares a transaction with load-bearing writes.
     *
     * <p>code-review-expert Suggestion (round 2): no explicit
     * {@code RELEASE SAVEPOINT} on the success path. Deliberate, not an
     * oversight — PostgreSQL auto-discards a savepoint at its enclosing
     * transaction's COMMIT/ROLLBACK regardless, and every call site here
     * takes at most one savepoint per per-doc transaction (no nesting, no
     * savepoint-count buildup within a single {@code withTenant} call), so
     * an explicit release buys nothing beyond what the transaction's own
     * end already does.
     */
    private static <T> T withSavepointFailOpen(DSLContext ctx, String event, String tenant, String docId,
                                                java.util.concurrent.Callable<T> body, T fallback) {
        java.sql.Connection conn = ctx.configuration().connectionProvider().acquire();
        java.sql.Savepoint sp = null;
        try {
            sp = conn.setSavepoint();
            return body.call();
        } catch (Exception e) {
            log.warn("event={} tenant={} doc_id={} error={}", event, tenant, docId, e.toString());
            if (sp != null) {
                try {
                    conn.rollback(sp);
                } catch (java.sql.SQLException se) {
                    log.error("event=write_manifest_many_sweep_savepoint_rollback_failed tenant={} doc_id={}",
                              tenant, docId, se);
                }
            }
            return fallback;
        } finally {
            ctx.configuration().connectionProvider().release(conn);
        }
    }

    /**
     * Read doc_id's CURRENT manifest rows as {@code (collection, chash, span)} — the sweep's "before" set (its
     * chashes, {@link #chashesOf}), read BEFORE {@link #writeManifestRows} deletes them (nexus-eslkl), and the
     * departed-chunk span clear's input (nexus-pvkbv; {@code DepartedWriterSpans}).
     *
     * <p>{@link #liveParentDoc}-filtered (TombstoneFilterGateTest): a
     * tombstoned doc_id cannot reach the sweep in practice anyway —
     * {@code writeManifestRows} throws {@link TombstonedDocumentException}
     * for one, and the surrounding per-doc catch already routes that case
     * to {@code failed_doc_ids} with no sweep ever running — but the filter
     * costs nothing here and keeps this read honest with every other
     * manifest read in the file (getManifest/getManifestMany) rather than
     * relying on a downstream throw to make an unguarded read harmless.
     */
    private List<DepartedWriterSpans.Gone> currentManifestRows(DSLContext ctx, String tenant, String docId, Gate3 spansGate) {
        // RDR-223 P1.2: ORDER BY position so the dropped list a write_many response reports is
        // in the previous manifest's order, deterministically (the sweep itself never cared).
        return DepartedWriterSpans.Gone.allOf(ctx.select(DepartedWriterSpans.Gone.columns(spansGate))
                  .from(CATALOG_DOCUMENT_CHUNKS)
                  .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                         .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
                         .and(liveParentDoc(ctx, tenant)))
                  .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
                  .fetch());
    }

    /** The distinct hex chashes of {@code rows}, in their order (the sweep's "before" set). */
    private static Set<String> chashesOf(List<DepartedWriterSpans.Gone> rows) {
        Set<String> out = new LinkedHashSet<>();
        for (var r : rows) {
            if (r.chash() != null) out.add(r.hex());
        }
        return out;
    }

    /**
     * Pure (no DB access) computation of which chashes THIS write drops
     * from {@code docId}'s manifest — present in {@code before} (its
     * manifest chashes read before this write, inside the manifest
     * transaction) but absent from this write's own {@code rows}.
     *
     * <p>Split out of the pre-nexus-11gh6-rev-2 {@code sweepSupersededVectors}
     * so it can run AFTER the manifest transaction has committed, without
     * needing that transaction's {@link DSLContext} — {@link
     * #runSweepTransaction} is what now does the DB-touching half, in its
     * OWN, later transaction.
     */
    private static List<String> computeDroppedChashes(Set<String> before, List<Map<String, Object>> rows) {
        Set<String> after = new LinkedHashSet<>();
        for (var row : rows) {
            String c = s(row, "chash");
            if (c != null && !c.isBlank()) after.add(c);
        }
        List<String> dropped = new ArrayList<>();
        for (String c : before) {
            if (!after.contains(c)) dropped.add(c);
        }
        return dropped;
    }

    /**
     * nexus-39upx's superseded-vector sweep's DELETE half — nexus-11gh6
     * rev 2 §2.3: fired in its OWN, freshly opened transaction, called ONLY
     * after the doc's manifest transaction ({@link #writeManifestRows} via
     * {@link #writeManifestMany}) has ALREADY COMMITTED.
     *
     * <p>Cannot run inside that transaction: it already holds the sweep
     * gate SHARED (via {@link #acquireSweepGateShared}), and a
     * shared-to-exclusive upgrade on the SAME advisory-lock key within one
     * transaction deadlocks deterministically against a second, concurrent
     * {@code sweep=true} writer doing the same thing — routine, not
     * hypothetical, under {@code ChunkBatcher}'s {@code flush_concurrency=3}.
     *
     * <p><b>What this closes, precisely</b> (nexus-11gh6 rev 2 §0/§2.4): the
     * engine-side manifest-insert-vs-sweep-delete write-skew. At the
     * instant this method's two {@code NOT EXISTS} guards (unchanged, see
     * {@link #sweepChunks}) are evaluated, it holds the gate EXCLUSIVE
     * for {@code (tenant, collection)}, so every manifest INSERT for THAT
     * collection has either already committed (visible to this statement's
     * READ COMMITTED snapshot, so the guard sees it and skips) or has not
     * yet been admitted (a pending or granted EXCLUSIVE blocks new SHARED
     * grants — empirically verified against live PostgreSQL {@code
     * pg_locks} behaviour, T2 nexus/critique-design-11gh6-sweep-gate-
     * 2026-08-08). The window the original nexus-11gh6 finding described —
     * a concurrent writer's manifest INSERT committing strictly between
     * this guard's snapshot and its own commit — cannot exist under this
     * gate.
     *
     * <p><b>What this does NOT close</b> (nexus-11gh6 rev 2 §3.1): the
     * CLIENT-side upload-window race (nexus-kl2z6) — a concurrent flush
     * worker's T3 vector write for a shared chash can land before its OWN
     * manifest write reaches the engine, and no engine-side lock can gate
     * an event the engine has not yet been told about. Bounded residual;
     * the client's own sweep ({@code _sweep_superseded_vectors_many})
     * remains required for THAT axis until nexus-kl2z6 resolves
     * (nexus-wxjr6).
     *
     * <p>Two independent {@code NOT EXISTS} guards, both required, run
     * unchanged inside the exclusive-gated DELETE (see {@link
     * #sweepChunks} for the exact SQL): the shared-chash union guard
     * (a live manifest reference to the same chash in ANY collection
     * proves "someone references this") and the nl3fn notes guard (a live,
     * note-shaped {@code catalog_documents} row whose identity chash
     * matches the candidate — a manifest-less chunk that must never be
     * swept regardless of manifest state).
     *
     * <p>Fail-open on ANY failure to acquire the gate within {@link
     * #SWEEP_GATE_LOCK_TIMEOUT_MS} ({@code 55P03}) or to complete the
     * DELETE within {@link #SWEEP_STATEMENT_TIMEOUT_MS} ({@code 57014}):
     * the chunk row survives, this doc is counted in {@code sweep_skipped},
     * and nothing here can ever fail the doc's manifest write, which has
     * ALREADY COMMITTED by the time this method is even called. This also
     * closes nexus-3wtku BY CONSTRUCTION: a doc whose manifest transaction
     * rolled back never reaches this method at all (see the call site in
     * {@link #writeManifestMany}), so a rolled-back write can no longer
     * report a nonzero {@code swept} count.
     */
    private Map<String, Object> runSweepTransaction(String tenant, String docId, String collection,
                                                     List<String> dropped) {
        try {
            // RDR-229 P3.5a (row 14): the sweep deletes chunks of a collection, so it reads that collection's registry row FOR KEY SHARE after
            // its gate, like every writer, and sweeps under the row's CURRENT label: a request that named the collection by id reaches the
            // row of that id (a rename since, with the old label retaken, no longer points the sweep at the new holder); a row gone or
            // retired skips the sweep (the typed refusal is caught below, fail-open). The gate is the label's, so a row that now bears another
            // label sends the attempt round again under that label's gate (RenameFollow), as the manifest writers do.
            return RenameFollow.run(collection, gate -> tenantScope.withTenant(tenant, ctx -> {
                acquireSweepGateExclusive(ctx, tenant, gate);
                final String coll = sweepLabel(ctx, tenant, collection, gate);
                List<String> sweptChashes = sweepChunks(ctx, tenant, coll, dropped);
                PendingSweep.clear(ctx, tenant, coll, dropped);   // shakedown-880-c: the sweep completed, in this transaction, so its record goes with it
                int swept = sweptChashes.size();
                int kept = dropped.size() - swept;
                // nexus-wbfpw.13: unconditional — a run that keeps every
                // candidate (swept=0) used to log nothing at all, even though
                // the response map below always carries `kept`. One line per
                // sweep run, every run.
                log.info("event=write_manifest_many_swept tenant={} doc_id={} collection={} dropped={} swept={} kept={}",
                          tenant, docId, coll, dropped.size(), swept, kept);
                if (swept > 0) {
                    // nexus-sybbh: audit the reap IN THE SAME TRANSACTION as the sweep
                    // DELETE above (same ctx, not yet committed) — this is the exact
                    // codepath the 233 lost store_put chunks (nexus-3n7pr) went through
                    // with zero forensic trace. actor="engine" distinguishes this
                    // server-driven producer from the CLIENT-attributed rows
                    // recordGcAudit writes for `nx t3 gc`.
                    insertGcAuditRow(ctx, tenant, "sweep_superseded_chunks", coll, "engine", false,
                        sweptChashes, Map.of("doc_id", docId, "dropped", dropped.size()));
                }
                Map<String, Object> out = new LinkedHashMap<>();
                out.put("doc_id", docId);
                out.put("dropped", dropped.size());
                out.put("swept", swept);
                out.put("kept", kept);
                out.put("errored", false);
                putSweptChashes(out, sweptChashes);
                return out;
            }));
        } catch (Exception e) {
            String reason = classifySweepFailureReason(e);
            log.warn("event=write_manifest_many_sweep_gate_failed tenant={} doc_id={} collection={} dropped={} reason={} error={}",
                      tenant, docId, collection, dropped.size(), reason, e.toString());
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("doc_id", docId);
            out.put("dropped", dropped.size());
            out.put("swept", 0);
            out.put("kept", dropped.size());
            out.put("errored", true);
            out.put("reason", reason);
            putSweptChashes(out, List.of());
            return out;
        }
    }

    /** The label a sweep of {@code collection} runs under: the current label of the registry row it reads FOR KEY SHARE (by id when the request named one). */
    private static String sweepLabel(DSLContext ctx, String tenant, String collection, String gate) {
        java.util.OptionalLong named = ExpectedCollectionIds.of(collection);
        if (named.isPresent()) {
            CollectionRow row = CollectionRegistry.requireIdForWrite(ctx, tenant, named.getAsLong());
            RenameFollow.check(gate, row);
            return row.label();
        }
        return registryFirst(ctx, tenant, collection, gate);
    }

    /**
     * RDR-192 Step 13 (bead nexus-wbfpw.25): adds {@code swept_chashes} (the chashes the sweep
     * DELETE actually removed, hex, ascending, at most {@link #SWEPT_CHASHES_REPORT_CAP}) and
     * {@code swept_chashes_truncated} to a {@code sweep_detail} entry. This is NOT the document's
     * {@code dropped_chashes}: a dropped chash another document still owns, or that is a live
     * note's own identity, is dropped from the manifest and kept by the sweep, so it is in the
     * first list and not in this one. {@code swept} stays the exact count whatever the cap.
     */
    private static void putSweptChashes(Map<String, Object> entry, List<String> sweptChashes) {
        List<String> sorted = new ArrayList<>(sweptChashes);
        java.util.Collections.sort(sorted);
        boolean truncated = sorted.size() > SWEPT_CHASHES_REPORT_CAP;
        entry.put("swept_chashes", truncated ? new ArrayList<>(sorted.subList(0, SWEPT_CHASHES_REPORT_CAP)) : sorted);
        entry.put("swept_chashes_truncated", truncated);
    }

    /**
     * {@code sweep_detail.reason} closed vocabulary (design memo §3/§5.3,
     * nexus-kl2z6 increment 2): classifies {@link #runSweepTransaction}'s
     * catch-all failure by walking the cause chain for a {@link
     * java.sql.SQLException} SQLState, mirroring {@link #failureDetail}'s
     * walk. {@code gate_timeout} ({@code 55P03}) is {@link
     * #acquireSweepGateExclusive}'s {@code lock_timeout} expiring while
     * acquiring the EXCLUSIVE gate; {@code statement_timeout} ({@code
     * 57014}) is the DELETE itself exceeding {@link
     * #SWEEP_STATEMENT_TIMEOUT_MS}; anything else DB/runtime-shaped is
     * {@code sweep_failed}. {@code before_read_failed} is a SEPARATE case,
     * stamped directly at its own call site in {@link #writeManifestMany}
     * (the before-read runs BEFORE this method is ever invoked, so it is
     * never reached via this classifier).
     */
    private static String classifySweepFailureReason(Throwable e) {
        Throwable c = e;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof java.sql.SQLException se && se.getSQLState() != null) {
                return switch (se.getSQLState()) {
                    case "55P03" -> "gate_timeout";
                    case "57014" -> "statement_timeout";
                    default -> "sweep_failed";
                };
            }
        }
        return "sweep_failed";
    }

    /**
     * Sweep DELETE against the unified {@code nexus.chunks} table (RDR-191,
     * nexus-o8dil.48 — collapsed from three per-dim methods, {@code
     * sweepChunks384}/{@code sweepChunks768}/{@code sweepChunks1024}, now
     * that {@code chunks_384/768/1024} are one physical table). See {@link
     * #runSweepTransaction} for the full guard rationale (nl3fn: TWO
     * independent {@code NOT EXISTS} clauses, shared-chash union guard AND
     * notes guard — neither alone is sufficient). The nested selects
     * reference the OUTER delete target's own row ({@code CHUNKS.TENANT_ID}/
     * {@code CHUNKS.CHASH}) — a standard correlated-subquery DELETE, the
     * same shape {@code purge_trash}'s raw SQL uses with an explicit alias.
     *
     * <p>No embedding-column guard is needed here (unlike {@link
     * #strandedChunkCount}'s per-dim breakdown): {@code collection} is
     * already dim-homogeneous (RDR-103 — a collection name is bound to one
     * embedding model/dim), so scoping by {@code collection} alone already
     * confines the DELETE to the correct dim's rows without needing to name
     * the dim explicitly.
     *
     * <p>Builds (does NOT execute) the {@code nexus.chunks} sweep DELETE — extracted from
     * {@link #sweepChunks} (nexus-ajt86) so a test could render and EXPLAIN the EXACT
     * statement production issues rather than a hand-copied mirror. The only such test
     * (the staging-guard plan-shape pin) and its public render hook left with the
     * staging guard at nexus-z0o2p.27; the split stays because the DELETE's WHERE
     * clause is the part reviewers and the RDR-192 liveness tests read.
     */
    private DeleteConditionStep<?> sweepChunksQuery(
            DSLContext ctx, String tenant, String collection, List<String> dropped) {
        return ctx.deleteFrom(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(tenant))
            .and(CollectionIdReads.chunksIs(gate3, tenant, collection))
            .and(CHUNKS_CHASH_HEX.in(dropped))
            // SHARED-CHASH UNION GUARD. "Referenced" INCLUDES tombstoned owners
            // (nexus-0cwre, Tier 1 of the RDR-191 GATE-2 definition of record,
            // T2 [22364]): this sweep is an INDEPENDENT-DELETER surface, the same
            // class as PgVectorRepository#delete's anti-join (nexus-mmkqe) and
            // gc_expire_quarantine (nexus-wnpet), both made unconditional. A
            // soft-deleted document deliberately keeps its manifest rows so a
            // restore stays possible; those rows must go on protecting their
            // chunk until purge_trash reaps BOTH together. The DELETED_AT.isNull()
            // term this join used to carry let a tombstoned OTHER document's
            // reference count for nothing — exactly where the guard matters,
            // since on the primary path the caller's own rows are already gone.
            .and(DSL.notExists(ctx.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
                .join(CATALOG_DOCUMENTS)
                  .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                      .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID)))
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(CHUNKS.TENANT_ID))
                .and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(CHUNKS.CHASH))))
            // nl3fn NOTES GUARD: is this chash a live note's OWN identity
            // chash (is_note_shaped mirror)? Collection-scoped, matching
            // catalog_documents_for_collection's scope client-side. This guard
            // KEEPS its DELETED_AT.isNull() on purpose (nexus-0cwre scope): a
            // manifest-less note has no manifest row for purge_trash to reap
            // with, so once tombstoned its chunk would strand forever if this
            // sweep also refused it — that is the grace-window (Tier 2) side
            // the bead says not to reconcile.
            //
            // RETAINED BY DECISION (RDR-192 Step 11, Sam 2026-10-02): this arm is permanent,
            // not gated on the rdr192-manifest-backfill rung record. A legacy note's chash
            // CAN enter `dropped` (an unrelated document that shared its text, then dropped
            // it; CatalogManifestSweepRepositoryTest Order 12), the record is an attestation,
            // and this DELETE is hard with no re-census. The cost is bounded over-retention
            // (a dangling stamp keeps one chunk until the reaper collects it).
            .and(DSL.notExists(ctx.selectOne().from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
                .and(CollectionIdReads.docIs(gate3, tenant, collection))
                .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                .and(CATALOG_DOCUMENTS.FILE_PATH.isNull().or(CATALOG_DOCUMENTS.FILE_PATH.eq("")))
                // nexus-zrcj7: encode(chash,'hex') as a bound-value DSL.function call
                // (THE RULE's own "DSL.function with bound values only" sanction) --
                // no raw SQL text. See DOC_META_DOC_ID's own javadoc for why an
                // explicit TEXT cast is required here rather than reusing
                // CHUNKS_CHASH_HEX (a bytea-typed field at the SQL level).
                .and(DOC_META_DOC_ID.eq(
                    DSL.function("encode", String.class, CHUNKS.CHASH, DSL.inline("hex"))))));
    }

    /**
     * @return the hex chashes ACTUALLY deleted (not merely candidates in {@code dropped} —
     *         the guard conditions in {@link #sweepChunksQuery} may exclude some). RETURNING
     *         rather than a bare {@code .execute()} count so {@link #runSweepTransaction} can
     *         audit precisely what was reaped (nexus-sybbh), not just how many.
     *
     *         <p>Returns via the RAW generated {@link org.jooq.impl.TableImpl} field
     *         ({@code CHUNKS.CHASH}, {@code byte[]}) and hex-encodes in Java, NOT via the
     *         ad-hoc {@link ChashHex#hex} converted field ({@code CHUNKS_CHASH_HEX}) —
     *         found empirically (CatalogGcAuditProducersTest) that {@code
     *         .returning(CHUNKS_CHASH_HEX).fetch(CHUNKS_CHASH_HEX)} silently returns
     *         BASE64 of the hex string's UTF-8 bytes instead of the hex string itself:
     *         jOOQ's RETURNING-clause result mapping does not reliably re-apply an
     *         ad-hoc {@code DSL.field(name, convertedType)}'s converter the same way a
     *         plain WHERE/SELECT usage of that field does. The properly generated field
     *         carries no such ambiguity.
     */
    private List<String> sweepChunks(DSLContext ctx, String tenant, String collection, List<String> dropped) {
        List<byte[]> raw = sweepChunksQuery(ctx, tenant, collection, dropped)
            .returning(CHUNKS.CHASH)
            .fetch(CHUNKS.CHASH);
        List<String> hex = new ArrayList<>(raw.size());
        for (byte[] b : raw) {
            hex.add(java.util.HexFormat.of().formatHex(b));
        }
        return hex;
    }

    /**
     * Compact, client-safe failure classification for the write_many per-doc
     * catch (nexus-fhhwf). SQLState + PostgreSQL constraint NAME are schema
     * metadata (safe to return); the raw driver message stays server-side.
     * Non-DB failures (our own IllegalArgumentException validation) return
     * their message verbatim — those strings are ours.
     */
    private static Map<String, Object> failureDetail(String docId, Throwable e) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("doc_id", docId == null ? "" : docId);
        Throwable c = e;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof java.sql.SQLException se && se.getSQLState() != null) {
                String state = se.getSQLState();
                String constraint = null;
                if (c instanceof org.postgresql.util.PSQLException pse
                        && pse.getServerErrorMessage() != null) {
                    constraint = pse.getServerErrorMessage().getConstraint();
                }
                String base = switch (state) {
                    case "23503" -> "foreign key violation (doc_id not registered?)";
                    case "23514" -> "check constraint violation";
                    case "23505" -> "unique violation";
                    case "23502" -> "not-null violation";
                    default -> "database error";
                };
                out.put("reason", constraint != null ? base + " [" + constraint + "]" : base);
                out.put("sqlstate", state);
                return out;
            }
        }
        // Non-SQL failure. ALLOWLIST, not exclusion (review M-a): verbatim
        // messages only for our own validation exceptions — an arbitrary
        // runtime exception's message can carry internal state (e.g. the
        // TenantScope admission-queue message wraps a null-SQLState
        // SQLTransientConnectionException and would fall through here).
        // nexus-s13u0: DocumentNotFoundException joins this allowlist — it is
        // the explicit-throw replacement for the fk-001 FK violation this
        // same catch used to classify via the SQLException branch above
        // (case "23503" -> "foreign key violation (doc_id not registered?)")
        // before catalog_document_chunks.collection went NOT NULL; the
        // message here says the same thing in our own words instead.
        // RDR-231 step 4: a re-embed move whose rewritten source_uri a live document holds. The reason is a stable
        // prefix and the holder's tumbler (schema metadata, not the driver message), which the re-embed runner turns
        // into a per-document skip that names the holder.
        if (e instanceof SourceUriCollision collision && collision.holder() != null) {
            out.put("reason", MOVE_SOURCE_URI_TAKEN + collision.holder());
            return out;
        }
        if ((e instanceof IllegalArgumentException || e instanceof TombstonedDocumentException
                || e instanceof DocumentNotFoundException || e instanceof MovePreconditionFailedException)
                && e.getMessage() != null) {
            out.put("reason", e.getMessage());
        } else {
            out.put("reason", "internal error (" + e.getClass().getSimpleName() + ")");
        }
        return out;
    }

    /**
     * Append manifest rows (upsert by position), stamping {@code collection}
     * on every row.
     *
     * @param collection caller-supplied collection (RDR-191, Hal ruling
     *                   2026-08-12) — required, non-blank. The engine
     *                   stamps it verbatim; it never infers one.
     */
    public void appendManifestChunks(String tenant, String docId, String collection, List<Map<String, Object>> rows) {
        appendManifestChunks(tenant, docId, collection, rows, null, null);
    }

    /**
     * RDR-223 P1.1 (bead nexus-z0o2p.2) — append WITH chunks: the chunk VECTOR
     * rows the appended manifest rows reference land in {@code nexus.chunks} in
     * THIS SAME transaction, so an append can never leave a chunk without an
     * owner row. Same lock order as {@link #writeManifestRows} (document check,
     * sweep gate SHARED, index-run lock, THEN the chunk upsert, THEN the rows —
     * RDR-223 F-2/F-3): no new lock and no new ordering.
     *
     * <p>{@code resolvedChunks} MUST already be fully resolved (embedded,
     * NUL-sanitized, existence-partitioned per RDR-181) by {@code
     * CombinedWriteService}, entirely OUTSIDE any transaction, exactly as for
     * {@link #writeManifestMany(String, List, String, Map, boolean, Map)}. Only
     * chashes this request's own {@code rows} reference are inserted; a row
     * chash absent from {@code resolvedChunks} must already exist or the whole
     * append fails loud and rolls back. {@code null} means "no chunks" —
     * byte-for-byte the pre-RDR-223 behaviour.
     *
     * @param resolvedChunks pre-resolved {@code chash -> ResolvedChunk}, or {@code null}
     * @param writtenChashesOut optional single-cell output: the chashes this call
     *        wrote to {@code nexus.chunks}, set inside the transaction, so a caller
     *        reads it only after this method returns normally. Untouched when
     *        {@code resolvedChunks} is null.
     * @return the count of chunk rows actually written (0 when {@code resolvedChunks} is null)
     */
    public int appendManifestChunks(String tenant, String docId, String collection,
                                    List<Map<String, Object>> rows,
                                    Map<String, ResolvedChunk> resolvedChunks,
                                    List<String>[] writtenChashesOut) {
        return appendManifestChunks(tenant, docId, collection, rows, resolvedChunks,
                writtenChashesOut, null).chunksWritten();
    }

    /**
     * RDR-223 P1.3 (bead nexus-z0o2p.4): the most per-append {@code sweep_chashes} an append
     * accepts (Sam, 2026-09-29, nexus-z0o2p.1, option A). A longer list is refused before any
     * transaction; a sweep-only append (empty {@code rows}) carries the overflow. The bound is
     * the write cap ({@code QUOTAS.MAX_RECORDS_PER_WRITE}), not a new number: one sweep DELETE
     * binds one parameter per chash, and the sweep runs under a 5 s statement timeout.
     */
    public static final int MAX_SWEEP_CHASHES_PER_APPEND = 300;

    /**
     * RDR-192 Step 13 (bead nexus-wbfpw.25): the most chashes one {@code sweep_detail} entry names
     * as swept ({@code swept_chashes}). The sweep itself is not bounded by it (an index run can
     * sweep far more) and {@code swept} stays the exact count; only the list is capped, and
     * {@code swept_chashes_truncated} says when it was. Same number as the per-request write cap
     * ({@code QUOTAS.MAX_RECORDS_PER_WRITE}), so one entry never outweighs one request's worth of ids.
     */
    public static final int SWEPT_CHASHES_REPORT_CAP = 300;

    /**
     * Validates the size of a {@code sweep_chashes} list and returns it de-duplicated in order
     * (a duplicate would inflate the sweep's {@code dropped}/{@code kept} counts). Public so the
     * callers that embed BEFORE calling the repository ({@code CombinedWriteService}) refuse an
     * over-cap list before paying for the embed.
     *
     * @throws IllegalArgumentException naming the cap when the list is longer than {@link
     *         #MAX_SWEEP_CHASHES_PER_APPEND}
     */
    public static List<String> normalizeSweepChashes(List<String> sweepChashes) {
        if (sweepChashes == null || sweepChashes.isEmpty()) return List.of();
        if (sweepChashes.size() > MAX_SWEEP_CHASHES_PER_APPEND) {
            throw new IllegalArgumentException("'sweep_chashes' holds " + sweepChashes.size()
                + " chashes, over the per-append cap of " + MAX_SWEEP_CHASHES_PER_APPEND
                + "; send the rest in further sweep-only appends (empty 'rows')");
        }
        return new ArrayList<>(new LinkedHashSet<>(sweepChashes));
    }

    /**
     * What an append did: how many chunk rows it wrote, and, when it carried {@code
     * sweep_chashes}, the outcome of the post-commit sweep ({@code {doc_id, dropped, swept,
     * kept, errored[, reason], swept_chashes, swept_chashes_truncated}}, the element {@code write_many} puts in {@code sweep_detail}).
     */
    public record AppendOutcome(int chunksWritten, Map<String, Object> sweep) {
        /** Adds {@code swept}, {@code sweep_skipped} and {@code sweep_detail}, as {@code write_many} returns them. */
        public void addSweepFieldsTo(Map<String, Object> response) {
            if (sweep == null) return;
            response.put("swept", sweep.get("swept"));
            response.put("sweep_skipped", Boolean.TRUE.equals(sweep.get("errored")) ? 1 : 0);
            response.put("sweep_detail", List.of(sweep));
        }
    }

    /**
     * RDR-223 P1.3 (bead nexus-z0o2p.4): {@link #appendManifestChunks(String, String, String,
     * List, Map, List[])} plus the DEFERRED SWEEP of a multi-batch write. After the append's
     * transaction COMMITS, {@code sweepChashes} are swept in their own transaction by {@link
     * #runSweepTransaction} -- the sweep gate EXCLUSIVE, the shared-chash union guard and the
     * notes guard, fail-open -- exactly as {@code write_many}'s sweep does. A chash a later
     * batch of the same document re-added, or another document owns, survives. A failed append
     * throws before the sweep is reached, so it sweeps nothing. An append with empty {@code rows}
     * and a non-empty {@code sweepChashes} is a sweep-only append.
     *
     * @param sweepChashes chashes to sweep after the commit, at most {@link
     *        #MAX_SWEEP_CHASHES_PER_APPEND}; {@code null} or empty means no sweep
     */
    public AppendOutcome appendManifestChunks(String tenant, String docId, String collection,
                                              List<Map<String, Object>> rows,
                                              Map<String, ResolvedChunk> resolvedChunks,
                                              List<String>[] writtenChashesOut,
                                              List<String> sweepChashes) {
        List<String> toSweep = normalizeSweepChashes(sweepChashes);
        int chunksWritten = appendOneDocumentTx(tenant, docId, collection, rows, resolvedChunks,
                writtenChashesOut, Set.of(), null, null, null, toSweep);
        // The append has COMMITTED (the transaction above returned). Only now does the deferred
        // sweep run, in its own transaction: it cannot share the append's, which holds the sweep
        // gate SHARED (see runSweepTransaction), and a rolled-back append must sweep nothing.
        Map<String, Object> sweepOutcome = toSweep.isEmpty()
            ? null : runSweepTransaction(tenant, docId, collection, toSweep);
        return new AppendOutcome(chunksWritten, sweepOutcome);
    }

    /**
     * The one-document append TRANSACTION: document check, sweep gate SHARED, index-run lock,
     * chunk upsert, rows, chunk_count fold. It does not sweep; the callers do, after the commit.
     *
     * @param writtenThisRequest chashes an EARLIER document of the same {@code append_many}
     *        request already wrote and committed, excluded from this document's raced-embed
     *        count (the request's own shared-chash fan-out is not a race with another writer;
     *        see {@link #writeManifestMany}'s {@code requestWrittenChashes}). Empty for a
     *        single-document append.
     * @param complete {@code {content_hash, chunk_count}} to stamp the document complete in this
     *        same transaction, after its rows and the chunk_count fold, or {@code null} for none
     *        ({@code write_many}'s {@code complete} semantics: the fail-closed verify, and a refusal
     *        is reported through {@code completeRefusedOut}, never thrown)
     * @param completeRefusedOut where a refused stamp is reported; {@code null} when {@code complete} is
     * @param expectedRefusedOut where the rows refused by their {@code expected} guard are reported (nexus-tj0wu:
     *        {@code {doc_id, position, reason}}); {@code null} when the caller does not take the guard, in which
     *        case a row that carries {@code expected} is refused as a bad request instead of written unguarded
     * @param sweepToRecord the chashes the caller will sweep after this commit (empty for none): recorded in this
     *        transaction as pending the reaper's drain, so a post-commit sweep that fails leaves them recorded
     *        (shakedown-880-c); only the final append of a multi-batch re-index carries any
     * @return the count of chunk rows written
     */
    private int appendOneDocumentTx(String tenant, String docId, String collection,
                                    List<Map<String, Object>> rows,
                                    Map<String, ResolvedChunk> resolvedChunks,
                                    List<String>[] writtenChashesOut,
                                    Set<String> writtenThisRequest,
                                    Map<String, Object> complete,
                                    List<Map<String, Object>> completeRefusedOut,
                                    List<Map<String, Object>> expectedRefusedOut,
                                    List<String> sweepToRecord) {
        if (expectedRefusedOut == null && rows.stream().anyMatch(r -> r.get("expected") != null)) {
            throw new IllegalArgumentException(
                "'expected' is honoured by manifest/append_many only; this route would write the row unguarded");
        }
        // nexus-z0o2p.29: before the transaction, so no chunk is written for a refused document.
        requireDistinctPositions(rows);
        requireNonBlank(collection, "collection");
        int[] chunksWritten = new int[1];
        // nexus-wbfpw.66: this transaction runs under DeadlockRetry and is re-run from scratch
        // after a 40P01, so what it produces for the caller is held per attempt (zeroed at the
        // top of the lambda) and handed over only after the commit: the refusals collected by the
        // completion stamp and the raced-embed tally. `writtenChashesOut` is reassigned by
        // upsertManifestChunkVectors on every attempt that reaches it, which every successful
        // attempt does.
        List<Map<String, Object>> attemptRefused = new ArrayList<>();
        List<Map<String, Object>> attemptExpectedRefused = new ArrayList<>();
        RacedEmbeds raced = new RacedEmbeds();
        RenameFollow.run(collection, gate -> manifestWriteTxn(tenant, "catalog.appendManifestChunks " + collection, ctx -> {
            chunksWritten[0] = 0;
            attemptRefused.clear();
            attemptExpectedRefused.clear();
            raced.reset();
            // Case-1 duty only (RDR-191): does docId exist at all? A ghost
            // document is no longer a special case -- its rows are stamped
            // with `collection` exactly like any other document's.
            requireDocumentExists(ctx, tenant, docId);
            // nexus-11gh6 rev 2 §2.2: gate BEFORE acquireIndexRunLock — see
            // acquireSweepGateShared's javadoc (writer-site table) and
            // writeManifestRows for the identical ordering rationale. ONE
            // collection for the whole call now (RDR-191).
            acquireSweepGateShared(ctx, tenant, gate);   // the label this attempt was given (RenameFollow)
            // Same manifest-mutation class as writeManifestRows: serialize
            // against completeIndexRun's verify-then-stamp (see
            // acquireIndexRunLock's javadoc) — this was the one mutation path
            // left outside the lock when it landed.
            acquireIndexRunLock(ctx, tenant, docId);
            final String coll = registryFirst(ctx, tenant, collection, gate);   // the id is the identity: the row's CURRENT label, from the locked read
            // An append with rows learns of a tombstone at its chunk_count fold below; a sweep-only
            // append (empty rows) has no fold, so check here: it must be refused 409 like any
            // other append to a tombstoned document, not sweep on its behalf.
            if (rows.isEmpty() && isTombstonedDocument(ctx, tenant, docId)) {
                throw new TombstonedDocumentException(docId,
                    "appendManifestChunks refused: document is tombstoned: " + docId);
            }
            // nexus-tj0wu: a row that carries `expected` is written only while the stored row at its position
            // still holds the values the caller read. Checked under the index-run lock taken above and with the
            // rows locked FOR UPDATE, so a writer that commits first is seen (the row is refused) and one that
            // comes later waits for this transaction.
            final List<Map<String, Object>> toWrite = expectedRefusedOut == null
                ? rows : refuseStaleExpected(ctx, tenant, docId, rows, attemptExpectedRefused);
            // RDR-223 P1.1: the chunk-vector UPSERT runs AFTER the index-run
            // lock and BEFORE the manifest rows, in this same transaction --
            // writeManifestRows' order exactly (RDR-223 F-2). The raced-embed
            // counter (RDR-222) counts here too: upsertManifestChunkVectors
            // reads ResolvedChunk#originalAbsent. writtenThisRequest holds what an
            // earlier document of the same append_many request wrote, so a chash
            // shared between two documents of one request is not counted as a race.
            if (resolvedChunks != null) {
                chunksWritten[0] = upsertManifestChunkVectors(ctx, tenant, coll, toWrite,
                        resolvedChunks, writtenThisRequest, writtenChashesOut, raced);
                java.util.function.Consumer<DSLContext> hook = afterChunkUpsertHookForTests;
                if (hook != null) hook.accept(ctx);
            }
            if (!toWrite.isEmpty()) {
                stampIndexedAt(ctx, tenant, docId, gate3);
            }
            // nexus-11gh6 §7d: routed through the single-homed insert helper,
            // one row per call — this method does NOT dedupe by position
            // (unlike importChunksBatch), so a caller sending duplicate
            // positions in one call must keep failing exactly as before
            // (each row its own statement), not surface a NEW "ON CONFLICT
            // DO UPDATE command cannot affect row a second time" error from
            // a batched multi-row statement. RDR-191: every row is stamped
            // with the SAME `collection` -- there is no per-row resolution
            // outcome left to vary on.
            // nexus-pvkbv: an upsert that puts another chunk at a position this document holds displaces the
            // chunk that stood there; the rows at these positions are read first, the displaced ones cleared after.
            Map<Integer, String> writtenAt = chashesByPosition(toWrite);
            final Gate3 spansGate = DepartedWriterSpans.pinned(gate3);   // read once for the pass
            Map<Integer, DepartedWriterSpans.Gone> priorAt = DepartedWriterSpans.rowsAt(ctx, tenant, docId, writtenAt.keySet(), spansGate);
            for (var row : toWrite) {
                insertManifestChunkRows(ctx, tenant, docId, coll, List.of(row), ManifestInsertMode.UPSERT_APPEND);
            }
            DepartedWriterSpans.clearDisplaced(ctx, tenant, docId, coll, priorAt, writtenAt, spansGate);
            if (!sweepToRecord.isEmpty()) {   // shakedown-880-c: see sweepToRecord
                withSavepointFailOpen(ctx, "append_pending_sweep_record_failed", tenant, docId,
                    () -> PendingSweep.record(ctx, tenant, coll, docId, sweepToRecord), 0);
            }
            // nexus-e4gel: fold documents.chunk_count in the SAME transaction,
            // exactly as writeManifestRows does (nexus-b6enc F5). The REPLACE
            // path folded and the APPEND path did not, so an append-grown
            // manifest carried a stale count until someone ran /manifest/resync.
            // count(*) rather than += rows.size(): appends upsert BY POSITION,
            // so an append that overwrites existing positions adds no rows.
            if (!toWrite.isEmpty()) {
                // nexus-eldyi: guarded, fail loud — same reasoning as
                // writeManifestRows (data-bearing, VOID public signature; the
                // throw rolls back the append written above in this same txn).
                int updated = ctx.update(CATALOG_DOCUMENTS)
                   .set(CATALOG_DOCUMENTS.CHUNK_COUNT, manifestRowCount(ctx, tenant, docId))
                   .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                   .execute();
                if (updated == 0 && isTombstonedDocument(ctx, tenant, docId)) {
                    throw new TombstonedDocumentException(docId,
                        "appendManifestChunks refused: document is tombstoned: " + docId);
                }
            }
            // RDR-223 fix round (bead nexus-z0o2p.19): the optional completion stamp, in the same
            // transaction as the rows, exactly as writeManifestMany stamps. A refused verify is
            // collected, not thrown: the rows just written are correct.
            if (complete != null) {
                stampCompleteIfVerified(ctx, tenant, docId, (String) complete.get("content_hash"),
                        ((Number) complete.get("chunk_count")).intValue(), attemptRefused, spansGate);
            }
            return null;
        }));
        if (completeRefusedOut != null) {
            completeRefusedOut.addAll(attemptRefused);
        }
        if (expectedRefusedOut != null) {
            expectedRefusedOut.addAll(attemptExpectedRefused);
        }
        raced.flush(collection);
        return chunksWritten[0];
    }

    /**
     * nexus-tj0wu: the compare half of an append's compare-and-set. {@code UPSERT_APPEND} writes the chash, the
     * three labels and {@code labels_written} from the request, so a caller that re-read a row, decided from it and
     * wrote back would put its read values over a re-index or label write that committed in between. A row that
     * carries {@code expected} ({@code {chash, section_title?, section_type?, page_number?, labels_written?,
     * line_start?, line_end?, char_start?, char_end?}}, a key that is absent is not compared) is kept for the write only while the stored row at its position
     * holds exactly those values; the compared key set is the caller's, so a caller that rewrites nothing but a
     * span can name only the chash. A row whose position is gone is refused too. A refused row is dropped from the
     * write (no chunk it alone references is inserted, no span written) and reported, never thrown: the document
     * and its other rows go on. The stored rows are read {@code FOR UPDATE}, in position order, and only those of
     * a LIVE document: a tombstoned document's rows read as absent, so a guarded write to one is refused.
     *
     * @return the rows to write: every row without {@code expected}, then the ones whose guard held, in request order
     */
    private static List<Map<String, Object>> refuseStaleExpected(DSLContext ctx, String tenant, String docId,
                                                                   List<Map<String, Object>> rows,
                                                                   List<Map<String, Object>> refusedOut) {
        Set<Integer> guarded = new java.util.TreeSet<>();
        for (var row : rows) {
            if (row.get("expected") != null) {
                Integer position = i(row, "position");
                if (position == null) {
                    throw new IllegalArgumentException("a row with 'expected' needs a 'position'");
                }
                guarded.add(position);
            }
        }
        if (guarded.isEmpty()) return rows;
        Map<Integer, org.jooq.Record> stored = new HashMap<>();
        ctx.select(CATALOG_DOCUMENT_CHUNKS.POSITION, CHK_CHASH_HEX, CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE,
                CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER,
                CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN, CATALOG_DOCUMENT_CHUNKS.LINE_START,
                CATALOG_DOCUMENT_CHUNKS.LINE_END, CATALOG_DOCUMENT_CHUNKS.CHAR_START, CATALOG_DOCUMENT_CHUNKS.CHAR_END)
            .from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
                .and(CATALOG_DOCUMENT_CHUNKS.POSITION.in(guarded))
                .and(liveParentDoc(ctx, tenant)))
            .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
            .forUpdate()
            .fetch()
            .forEach(r -> stored.put(r.get(CATALOG_DOCUMENT_CHUNKS.POSITION), r));
        List<Map<String, Object>> keep = new ArrayList<>(rows.size());
        for (var row : rows) {
            if (!(row.get("expected") instanceof Map<?, ?> raw)) {
                keep.add(row);
                continue;
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> expected = (Map<String, Object>) raw;
            Integer position = i(row, "position");
            org.jooq.Record now = stored.get(position);
            String reason;
            if (now == null) {
                reason = "position_absent";
            } else if (!String.valueOf(expected.get("chash")).equalsIgnoreCase(now.get(CHK_CHASH_HEX))) {
                reason = "chash_changed";
            } else if (!labelsMatch(expected, now)) {
                reason = "labels_changed";
            } else if (!spansMatch(expected, now)) {
                reason = "span_changed";
            } else {
                keep.add(row);
                continue;
            }
            Map<String, Object> refused = new LinkedHashMap<>();
            refused.put("doc_id", docId);
            refused.put("position", position);
            refused.put("reason", reason);
            refusedOut.add(refused);
        }
        return keep;
    }

    /** Whether each span column {@code expected} names equals the stored row's (null equals null; an absent key is not compared). */
    private static boolean spansMatch(Map<String, Object> expected, org.jooq.Record now) {
        return intMatches(expected, "line_start", now.get(CATALOG_DOCUMENT_CHUNKS.LINE_START))
            && intMatches(expected, "line_end", now.get(CATALOG_DOCUMENT_CHUNKS.LINE_END))
            && intMatches(expected, "char_start", now.get(CATALOG_DOCUMENT_CHUNKS.CHAR_START))
            && intMatches(expected, "char_end", now.get(CATALOG_DOCUMENT_CHUNKS.CHAR_END));
    }

    private static boolean intMatches(Map<String, Object> expected, String key, Integer have) {
        if (!expected.containsKey(key)) return true;
        Object want = expected.get(key);
        return want == null ? have == null : want instanceof Number n && have != null && n.intValue() == have;
    }

    /** Whether each label key {@code expected} names equals the stored row's (null equals null; an absent key is not compared). */
    private static boolean labelsMatch(Map<String, Object> expected, org.jooq.Record now) {
        if (expected.containsKey("section_title")
                && !java.util.Objects.equals(expected.get("section_title"), now.get(CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE))) {
            return false;
        }
        if (expected.containsKey("section_type")
                && !java.util.Objects.equals(expected.get("section_type"), now.get(CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE))) {
            return false;
        }
        if (!intMatches(expected, "page_number", now.get(CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER))) {
            return false;
        }
        if (expected.containsKey("labels_written")
                && !java.util.Objects.equals(expected.get("labels_written"), now.get(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN))) {
            return false;
        }
        return true;
    }

    /**
     * RDR-223 P1.4 (bead nexus-z0o2p.5) -- the multi-document append behind {@code POST
     * /v1/catalog/manifest/append_many}. Each document is appended in its OWN transaction
     * (per-document atomicity, cross-document isolation, exactly {@link #writeManifestMany}'s
     * shape) via {@link #appendOneDocument}, with that document's deferred sweep fired after
     * ITS commit only. A document that fails rolls back alone: it gets a failure entry, no chunk
     * only it references is inserted (the chunk upsert is inside its rolled-back transaction),
     * and its {@code sweep_chashes} are not swept.
     *
     * <p>{@code resolvedChunks} is the request-level {@code chunks} array resolved once (deduped,
     * existence-partitioned, embedded) by {@code CombinedWriteService}; each document inserts
     * only the chashes its own rows reference.
     *
     * @param docs each {@code {doc_id, rows, sweep_chashes?}}, already shape-validated by the
     *        handler; {@code sweep_chashes} is a {@code List<String>} of at most {@link
     *        #MAX_SWEEP_CHASHES_PER_APPEND}
     * @return {@code {docs, rows, failed_doc_ids, failed, chunks_written, swept, sweep_skipped,
     *         sweep_detail, results}}; {@code results} has one entry per request document in
     *         request order: {@code {doc_id, ok:true, count, chunks_written[, swept,
     *         sweep_skipped, sweep_detail]}} or {@code {doc_id, ok:false, reason[, sqlstate]}}
     */
    public Map<String, Object> appendManifestMany(String tenant, String collection,
                                                  List<Map<String, Object>> docs,
                                                  Map<String, ResolvedChunk> resolvedChunks) {
        requireNonBlank(collection, "collection");
        refuseRowsUnderSupersededCollection(tenant, collection, docs);
        long tStart = System.nanoTime();
        List<Map<String, Object>> results = new ArrayList<>();
        List<String> failed = new ArrayList<>();
        List<Map<String, Object>> failedDetail = new ArrayList<>();
        List<Map<String, Object>> sweepDetail = new ArrayList<>();
        List<Map<String, Object>> completeRefused = new ArrayList<>();
        List<Map<String, Object>> expectedRefused = new ArrayList<>();
        Set<String> requestWrittenChashes = new HashSet<>();
        // The deferred sweeps of the documents that committed, run only after EVERY document has
        // been appended. A sweep fired straight after its own document's commit could delete a
        // chash a LATER document of this same request is about to reference (the chunk was
        // "already stored", so the request did not resend it): that document would then fail
        // loud. Deferred, the later document's row exists by the time the guard runs and the
        // chash survives. Each sweep is still one document's list, run after that document's
        // commit; a document that failed never contributes one.
        List<Object[]> pendingSweeps = new ArrayList<>();   // {results index, docId, List<String>}
        int okDocs = 0, totalRows = 0, totalChunksWritten = 0, totalSwept = 0, sweepSkipped = 0;
        for (Map<String, Object> d : docs == null ? List.<Map<String, Object>>of() : docs) {
            String docId = s(d, "doc_id");
            @SuppressWarnings("unchecked")
            List<Map<String, Object>> rows = d.get("rows") instanceof List<?> l
                ? (List<Map<String, Object>>) l : List.of();
            @SuppressWarnings("unchecked")
            List<String> sweepChashes = d.get("sweep_chashes") instanceof List<?> l
                ? (List<String>) l : List.of();
            @SuppressWarnings("unchecked")
            Map<String, Object> docComplete = d.get("complete") instanceof Map<?, ?> m
                ? (Map<String, Object>) m : null;
            List<String>[] written = new List[1];
            // A refusal is held per document and added to the response only once the document's
            // transaction has committed: a document that rolls back has no stamp to report.
            List<Map<String, Object>> docRefused = new ArrayList<>();
            List<Map<String, Object>> docExpectedRefused = new ArrayList<>();
            try {
                if (docId == null || docId.isBlank()) {
                    throw new IllegalArgumentException("'doc_id' required");
                }
                List<String> toSweep = normalizeSweepChashes(sweepChashes);
                int chunksWritten = appendOneDocumentTx(tenant, docId, collection, rows,
                        resolvedChunks, written, requestWrittenChashes, docComplete, docRefused, docExpectedRefused, toSweep);
                completeRefused.addAll(docRefused);
                expectedRefused.addAll(docExpectedRefused);
                int rowsWritten = rows.size() - docExpectedRefused.size();
                // Merged only now that this document's transaction has committed.
                if (written[0] != null) requestWrittenChashes.addAll(written[0]);
                okDocs++;
                totalRows += rowsWritten;
                totalChunksWritten += chunksWritten;
                Map<String, Object> r = new LinkedHashMap<>();
                r.put("doc_id", docId);
                r.put("ok", true);
                r.put("count", rowsWritten);
                if (!docExpectedRefused.isEmpty()) r.put("expected_refused", docExpectedRefused.size());
                r.put("chunks_written", chunksWritten);
                results.add(r);
                if (!toSweep.isEmpty()) {
                    pendingSweeps.add(new Object[] {r, docId, toSweep});
                }
            } catch (Exception e) {
                if (CollectionIdRefusals.isRefusal(e)) throw (RuntimeException) e;   // F5: the request's answer, not this document's
                Map<String, Object> detail = failureDetail(docId, e);
                log.debug("event=append_many_doc_failed tenant={} doc_id={} reason={} sqlstate={}",
                          tenant, docId, detail.get("reason"), detail.get("sqlstate"));
                failed.add(docId);
                failedDetail.add(detail);
                Map<String, Object> r = new LinkedHashMap<>();
                r.put("doc_id", docId == null ? "" : docId);
                r.put("ok", false);
                r.put("reason", detail.get("reason"));
                if (detail.containsKey("sqlstate")) r.put("sqlstate", detail.get("sqlstate"));
                results.add(r);
            }
        }
        for (Object[] p : pendingSweeps) {
            @SuppressWarnings("unchecked")
            Map<String, Object> r = (Map<String, Object>) p[0];
            @SuppressWarnings("unchecked")
            List<String> toSweep = (List<String>) p[2];
            Map<String, Object> sweep = runSweepTransaction(tenant, (String) p[1], collection, toSweep);
            new AppendOutcome(0, sweep).addSweepFieldsTo(r);
            sweepDetail.add(sweep);
            totalSwept += (Integer) sweep.get("swept");
            if (Boolean.TRUE.equals(sweep.get("errored"))) sweepSkipped++;
        }
        log.info("event=append_many_timing tenant={} docs={} ok={} rows={} chunks_written={} swept={} sweep_failed={} total_ms={}",
            tenant, docs == null ? 0 : docs.size(), okDocs, totalRows, totalChunksWritten, totalSwept,
            sweepSkipped, (System.nanoTime() - tStart) / 1_000_000);
        if (!failedDetail.isEmpty()) {
            log.warn("event=append_many_failures tenant={} failed={} of={} sample={}",
                     tenant, failedDetail.size(), docs == null ? 0 : docs.size(),
                     failedDetail.subList(0, Math.min(3, failedDetail.size())));
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("docs", okDocs);
        out.put("rows", totalRows);
        out.put("failed_doc_ids", failed);
        out.put("failed", failedDetail);
        out.put("chunks_written", totalChunksWritten);
        out.put("swept", totalSwept);
        out.put("sweep_skipped", sweepSkipped);
        out.put("sweep_detail", sweepDetail);
        // RDR-223 fix round (bead nexus-z0o2p.19): write_many's shape for the optional per-document
        // `complete`. Always present (empty / 0 when no document asked for a stamp), and the scalar is
        // the client's echo that this engine understood the field.
        out.put("complete_refused", completeRefused);
        out.put("complete_refused_count", completeRefused.size());
        // nexus-tj0wu: rows a per-row `expected` guard refused. Always present, and the scalar is the client's echo
        // that this engine understood the field (an engine without it ignores `expected` and writes unguarded).
        out.put("expected_refused", expectedRefused);
        out.put("expected_refused_count", expectedRefused.size());
        out.put("results", results);
        return out;
    }

    /**
     * RDR-223 fix round: which of {@code docIds} have a {@code catalog_documents} row (tombstoned
     * ones included, exactly like {@link #requireDocumentExists}), in ONE query. Lets {@code
     * append_many} skip embedding chunks that only unregistered documents reference.
     */
    public Set<String> registeredDocIds(String tenant, java.util.Collection<String> docIds) {
        if (docIds == null || docIds.isEmpty()) return Set.of();
        return tenantScope.withTenant(tenant, ctx -> {
            Set<String> out = new HashSet<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
               .and(CATALOG_DOCUMENTS.TUMBLER.in(docIds))
               .fetch().forEach(r -> out.add(r.value1()));
            return out;
        });
    }

    /**
     * RDR-223 P1.1 (bead nexus-z0o2p.2): fail with {@link DocumentNotFoundException}
     * when {@code docId} has no {@code catalog_documents} row, in its own short
     * transaction. A cheap PRE-check for a caller that would otherwise embed
     * before the authoritative in-transaction check inside {@link
     * #appendManifestChunks}; it spares the embed, it does not replace that check.
     */
    public void requireDocumentRegistered(String tenant, String docId) {
        tenantScope.withTenant(tenant, ctx -> {
            requireDocumentExists(ctx, tenant, docId);
            return null;
        });
    }

    /**
     * nexus-mqd6t: the manifest reads below are READS, so a tombstoned parent
     * document must be invisible through them — the same rule nexus-23wlw
     * applied to the {@code catalog_documents} reads. {@code catalog_document_chunks}
     * carries no {@code deleted_at} of its own (the soft delete is on the parent
     * and the fk-001 CASCADE deliberately does not fire, RDR-156 P1.2), so the
     * filter has to be an EXISTS against a live parent rather than a column
     * predicate. Without it a soft-deleted document's manifest stayed publicly
     * readable via {@code /manifest/get} while {@code /show} returned 404.
     *
     * <p>Deliberately an EXISTS and not a JOIN: {@code catalog_document_chunks}
     * has no FK-guaranteed 1:1 to {@code catalog_documents} (import legs write
     * manifest rows for documents they do not own), so a JOIN could both drop
     * rows and — with a duplicated tumbler — multiply them. EXISTS filters
     * without touching cardinality.
     */
    private static Condition liveParentDoc(DSLContext ctx, String tenant) {
        return DSL.exists(
            ctx.selectOne().from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                      .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID))
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())));
    }

    /**
     * nexus-tko2w: the per-position section labels of one manifest row, as the wire carries them: the keys
     * are always present. {@code labels_written} says whether the three are this document's own answer
     * (true: an empty title or type means "none here", and the chunk row's label never overrides it) or the
     * row predates catalog-046 / was written by a client that sends no labels (false: the labels are NULL
     * because nothing was ever recorded, and a reader may fall back to the chunk row's label).
     */
    private static void putSectionLabels(Map<String, Object> m, String title, String type, Integer page,
                                         boolean labelsWritten) {
        m.put("section_title", title);
        m.put("section_type",  type);
        m.put("page_number",   page);
        m.put("labels_written", labelsWritten);
    }

    /**
     * Get manifest rows for docId, ordered by position. Tombstoned docs read empty (nexus-mqd6t).
     *
     * <p>nexus-kzso5 (RDR-191 follow-up, ADDITIVE wire change): each row now
     * also carries the row's own {@code collection} — the caller-supplied,
     * NOT NULL truth RDR-191 stamps verbatim on write, independent of the
     * owning document's {@code physical_collection}. Old clients that don't
     * know the key simply ignore it; {@link #getManifestMany} carries the
     * identical field for the same reason.
     */
    public List<Map<String, Object>> getManifest(String tenant, String docId) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION, CHK_CHASH_HEX, CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX,
                       CATALOG_DOCUMENT_CHUNKS.LINE_START, CATALOG_DOCUMENT_CHUNKS.LINE_END, CATALOG_DOCUMENT_CHUNKS.CHAR_START, CATALOG_DOCUMENT_CHUNKS.CHAR_END,
                       CollectionIdReads.manifestLabel(gate3),
                       CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER,
                       CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN)
               .from(CATALOG_DOCUMENT_CHUNKS)
               .where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId).and(liveParentDoc(ctx, tenant)))
               .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
               .fetch().map(r -> {
                   Map<String, Object> m = new LinkedHashMap<>();
                   m.put("doc_id",      r.value1());
                   m.put("position",    r.value2());
                   m.put("chash",       r.value3());
                   m.put("chunk_index", r.value4());
                   m.put("line_start",  r.value5());
                   m.put("line_end",    r.value6());
                   m.put("char_start",  r.value7());
                   m.put("char_end",    r.value8());
                   m.put("collection",  r.value9());
                   putSectionLabels(m, r.value10(), r.value11(), r.value12(), Boolean.TRUE.equals(r.value13()));
                   return m;
               })
        );
    }

    /**
     * Purge all manifest rows for a document, zeroing the parent's
     * {@code chunk_count} in the SAME transaction (nexus-b6enc F5 — a purge
     * that leaves the count standing manufactures a ghost: a document
     * claiming chunks with no manifest rows behind it).
     *
     * <p>OUT OF {@code gc_audit}'s SCOPE (nexus-sybbh reap-path enumeration): this
     * deletes {@code catalog_document_chunks} MANIFEST (link) rows only — it never
     * touches {@code nexus.chunks} (the chunk CONTENT table {@code gc_audit} exists
     * to attribute reaps of). A chunk this unlinks becomes orphaned and is reaped
     * (and audited) later by whichever of {@link #sweepChunks} / {@code
     * nexus.purge_trash} / {@code nexus.gc_quarantine_orphans} next sees it —
     * auditing the unlink here as well would double-count the same eventual chunk
     * loss under two different {@code gc_audit} rows.
     */
    public int purgeManifest(String tenant, String docId) {
        return manifestWriteTxn(tenant, "catalog.purgeManifest", ctx -> {
            // RDR-210 Phase 6 Step 1: a manifest writer takes the document's index-run lock like the
            // others. Without it a purge that commits between a document MOVE's precondition and its
            // manifest INSERT is undone: the move deletes nothing, writes the target rows, and the
            // purged document is back. No sweep gate: a purge names no collection (it deletes the
            // document's rows whichever collection they name), and the gate is per collection.
            acquireIndexRunLock(ctx, tenant, docId);
            final Gate3 spansGate = DepartedWriterSpans.pinned(gate3);   // read once for the pass
            // RDR-229 P3.5a (row 14): the document's manifest rows are collection-scoped rows, so their collections' registry rows are read
            // FOR KEY SHARE, in id order, after the advisory lock and before the rows (the canonical order). Any state: a purge clears a retired
            // collection's rows too. By id for a stamped row, by label for one the stamp has not reached.
            var held = ctx.selectDistinct(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID)
                .from(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId).and(liveParentDoc(ctx, tenant))).fetch();   // a tombstoned document's purge is refused below, whatever it locked
            CollectionRegistry.lockForCleanup(ctx, tenant,
                held.stream().map(r -> r.value1()).filter(java.util.Objects::nonNull).toList(), List.of());
            var removed = DepartedWriterSpans.Gone.allOf(ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS)
                             .where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
                             .returningResult(DepartedWriterSpans.Gone.columns(spansGate))
                             .fetch());
            int deleted = removed.size();
            // nexus-pvkbv: every chunk the document held is departed; see DepartedWriterSpans. A tombstoned
            // document throws below and the whole transaction, this clear included, rolls back.
            if (deleted > 0) {
                DepartedWriterSpans.clear(ctx, tenant, DepartedWriterSpans.departed(removed, null, Set.of()), spansGate);
            }
            // nexus-eldyi: guarded, fail loud. *deleted* counts
            // catalog_document_chunks rows (a DIFFERENT table with no
            // deleted_at of its own), so it stays an honest count regardless
            // of tombstone status — but it does NOT reflect whether this
            // CATALOG_DOCUMENTS fold succeeded, so a caller reading
            // deleted > 0 could otherwise believe the parent row's
            // chunk_count was zeroed when the guard silently refused it.
            int updated = ctx.update(CATALOG_DOCUMENTS)
               .set(CATALOG_DOCUMENTS.CHUNK_COUNT, 0)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TUMBLER.eq(docId)
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .execute();
            if (updated == 0 && isTombstonedDocument(ctx, tenant, docId)) {
                throw new TombstonedDocumentException(docId,
                    "purgeManifest refused: document is tombstoned: " + docId);
            }
            return deleted;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // INDEX RUN FENCE (RUNFENCE, nexus-5xn3k.2) — engine half step 2 of 2.
    //
    // Design of record: T2 nexus memory "5xn3k-design-2026-08-02" §3.3 + §3.5,
    // schema/SQL primitive landed in step 1 (nexus-5xn3k.1, catalog-020). Core
    // finding: no comparison of two artifacts BOTH written by the same run can
    // detect that the run did not finish (manifest == T3, both truncated, is a
    // CONSISTENT truncation every derived diff reads clean on). The fence is a
    // record of intent (index_state='indexing', stamped BEFORE the first chunk
    // upsert) vs completion (index_state='complete', stamped AFTER the last
    // manifest write and ONLY once verified) that a derived comparison cannot
    // fake.
    //
    // FENCE IS NOT A LOCK (memo §5, nexus-lcmbp non-goal): 'indexing' always
    // means "re-index"; concurrency remains the pipeline row's job. Nothing
    // here refuses a /begin against an already-'indexing' doc.
    // ══════════════════════════════════════════════════════════════════════════

    /** {@code nexus.manifest_verify}/{@code manifest_verify_all} result — see catalog-020-3/-4. */
    public record ManifestVerifyCounts(long referenced, long present, long missing) {}

    /**
     * Refused completion (nexus-5xn3k.2, HARD spec amendment T2 21350 —
     * substantive-critic on .1): {@code completeIndexRun} refuses when EITHER
     * {@code missing > 0} OR {@code referenced != chunkCount} (the run's own
     * claimed count). {@code missing > 0} alone is fail-OPEN: a run whose
     * manifest writes ALL failed while chunks landed in T3 yields
     * referenced=0/missing=0 — the memo's own §1 empty-manifest case
     * recreated one layer up — and would stamp a zero-content document
     * 'complete' if only {@code missing} were checked.
     */
    public static final class IndexRunVerifyRefused extends IllegalStateException {
        private static final long serialVersionUID = 1L;
        public final String docId;
        public final long referenced;
        public final long present;
        public final long missing;
        public final int chunkCount;

        IndexRunVerifyRefused(String docId, long referenced, long present, long missing, int chunkCount) {
            super("completeIndexRun refused: doc_id=" + docId + " referenced=" + referenced
                  + " present=" + present + " missing=" + missing + " claimed_chunk_count=" + chunkCount);
            this.docId = docId;
            this.referenced = referenced;
            this.present = present;
            this.missing = missing;
            this.chunkCount = chunkCount;
        }
    }

    /** Ctx-level {@code nexus.manifest_verify(docId)} call — shared by {@link #manifestVerify},
     *  {@link #completeIndexRun}, and {@code writeManifestMany}'s complete-map stamp so all
     *  three read the SAME SQL primitive under the SAME transaction semantics. */
    private static ManifestVerifyCounts manifestVerifyCtx(DSLContext ctx, String docId) {
        var r = ctx.selectFrom(MANIFEST_VERIFY.call(docId)).fetchOne();
        return new ManifestVerifyCounts(
            r.get(MANIFEST_VERIFY.REFERENCED), r.get(MANIFEST_VERIFY.PRESENT), r.get(MANIFEST_VERIFY.MISSING));
    }

    /** nexus-c8hl7: cap on the missing-chash sample logged by {@link #completeIndexRun}'s refusal WARN. */
    private static final int MISSING_CHASH_SAMPLE_LIMIT = 5;

    /**
     * nexus-c8hl7: row-level counterpart to {@link #manifestVerifyCtx}'s
     * aggregate {@code missing} count — the SAME anti-join
     * ({@code nexus.manifest_verify}'s CTE, hand-expanded in jOOQ rather than
     * adding a second SQL function) but returning up to {@code limit} of the
     * actual missing chash values instead of a count, for the refusal WARN's
     * diagnostic sample. Only meaningful to call when
     * {@code counts.missing() > 0} — an empty manifest or a fully-present one
     * returns an empty list either way, so callers gate on the count first to
     * avoid a wasted query.
     */
    List<String> sampleMissingChashes(DSLContext ctx, String tenant, String docId, int limit) {
        return ctx.select(CHK_CHASH_HEX)
            .from(CATALOG_DOCUMENT_CHUNKS)
            .join(CATALOG_DOCUMENTS)
              .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                  .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID))
                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
                   .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.isNotNull())
                   // RDR-191 (nexus-o8dil.48): collapsed from a 3-arm NOT EXISTS
                   // (one per chunks_<dim> table) to one, now that chunks_384/
                   // 768/1024 are the unified nexus.chunks. This is the FOURTH
                   // NOT-EXISTS copy in the tree (D3's rekey/staging repoint,
                   // T2 nexus/rdr-191-batch-D3-2026-08-13) and the one that is
                   // NOT chash-only — keep BOTH the tenant AND collection scope
                   // below; do not fold this into a shared chash-only helper.
                   .and(DSL.notExists(ctx.selectOne().from(CHUNKS)
                           .where(CHUNKS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                                  .and(CHUNKS.COLLECTION_ID.eq(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID))
                                  .and(CHUNKS.CHASH.eq(CATALOG_DOCUMENT_CHUNKS.CHASH))))))
            .limit(limit)
            .fetch(CHK_CHASH_HEX);
    }

    /**
     * nexus-5xn3k.2 (stacked-review item 1): per-(tenant, doc_id) advisory xact
     * lock serializing the index-run fence's verify-then-stamp
     * ({@link #completeIndexRun}, {@link #stampCompleteIfVerified}) against a
     * CONCURRENT manifest write ({@link #writeManifestRows}, hence {@link
     * #writeManifest}/{@link #writeManifestMany}/{@link #appendManifestChunks})
     * for the SAME document. Follows the {@code pg_advisory_xact_lock(hashtext(...))}
     * idiom of {@link #acquireSweepGateShared}/{@link #acquireSweepGateExclusive}
     * (nexus-zrcj7: retired from a raw {@code ctx.execute("SELECT
     * pg_advisory_xact_lock(hashtext('...' || ? || ':' || ?))", ...)} onto the
     * same typed {@code DSL.function(...)} composition those two already use —
     * no {@code RawSqlGateTest.SANCTIONED_STATEMENTS} entry needed any more) —
     * xact-scoped (auto-released at commit/rollback, no explicit unlock needed)
     * and safely re-entrant: two acquisitions of the same key by the SAME
     * transaction never self-deadlock.
     *
     * <p><strong>What this protects against.</strong> {@code manifest_verify()}'s
     * SELECT and {@code completeIndexRun}'s final UPDATE run under READ COMMITTED,
     * so a concurrent manifest write that commits BETWEEN the verify read and the
     * stamp is invisible to the verify count that the stamp is conditioned on —
     * without this lock, {@code completeIndexRun} could stamp {@code 'complete'}
     * against a manifest state a concurrent write has already superseded.
     * Acquiring this lock BEFORE the verify read on BOTH sides forces total
     * ordering: whichever side gets there first runs its entire critical section
     * (read + write) to completion (transaction commit releases the lock) before
     * the other side's acquisition succeeds — so the loser's verify read always
     * reflects the winner's fully-committed effect. This is defense-in-depth: the
     * client's begin-before-first-upsert / complete-after-last-write ordering
     * (memo §3.5) already closes the window in the intended single-writer-per-doc
     * pipeline; this lock is the belt for a MIS-sequenced or out-of-band writer.
     */
    private static void acquireIndexRunLock(DSLContext ctx, String tenant, String docId) {
        WriteRegistryMemo.assertNoneHeld(ctx, "the index-run lock of " + docId);
        // nexus-zrcj7: typed jOOQ function(...) composition (house rule --
        // RawSqlGateTest), mirroring acquireSweepGateShared's idiom exactly.
        // The key text is built with plain Java string concatenation (a VALUE,
        // never SQL text) and bound whole via DSL.val -- identical resulting
        // hashtext() input to the former SQL-side 'indexrun:' || ? || ':' || ?.
        ctx.select(DSL.function("pg_advisory_xact_lock", Object.class,
                   DSL.function("hashtext", Integer.class, DSL.val("indexrun:" + tenant + ":" + docId))))
           .fetch();
    }

    // RDR-191 Phase 6 (nexus-o8dil.33): the PUBLIC manifestVerify(tenant, docId)
    // (backed the retired GET /manifest/verify route) and manifestVerifyAll
    // (backed the retired GET /manifest/verify_all route, and nexus.manifest_
    // verify_all() itself is DROPPED — catalog-030) are removed here. The
    // PRIVATE manifestVerifyCtx helper a few lines up, and the underlying
    // nexus.manifest_verify(text) SQL function it calls, are NOT removed:
    // completeIndexRun and stampCompleteIfVerified below still depend on both
    // for the write-path fail-closed verify-then-stamp — a different
    // completeness question (referenced == the caller's claimed chunk_count)
    // the manifest-chunk FK does not answer. See catalog-030-retire-manifest-
    // verify.xml's header for the full trace.

    /**
     * POST /v1/catalog/index-run/begin — idempotent. Stamps
     * {@code index_state='indexing'} BEFORE any chunk work (memo §3.5 T0):
     * the client calls this first, so the fence is committed before the
     * first byte of content and cleared only after the last (§3.5's
     * "no gap" argument). Calling it again (retry, or a second concurrent
     * run — the fence is NOT a lock) simply re-stamps the same shape; there
     * is no conflict/skip behaviour here by design (nexus-lcmbp non-goal).
     *
     * <p>{@code collection} is accepted for observability only — the fence
     * columns (catalog-020) carry no collection of their own (that lives on
     * {@code physical_collection}, set by the register/update path); it is
     * logged so a begin/complete/fail triple can be correlated in the logs
     * without a DB round-trip.
     */
    public void beginIndexRun(String tenant, String docId, String contentHash, String runId, String collection) {
        beginIndexRun(tenant, docId, contentHash, runId, collection, false);
    }

    /**
     * {@link #beginIndexRun(String, String, String, String, String)} that can also return the
     * document's PRE-RUN manifest (RDR-223, bead nexus-z0o2p.10).
     *
     * <p>With {@code snapshotManifest} true the result is {@code {prior_chashes, prior_count}}:
     * {@code prior_chashes} the DISTINCT chashes of the document's manifest in position order,
     * {@code prior_count} the manifest ROW count (a chash used at two positions counts twice),
     * both read in the SAME transaction as the {@code indexing} stamp and before any write of
     * the run. A multi-batch writer computes its deferred sweep from this snapshot instead of
     * from the first batch's {@code dropped_chashes}: a first-batch response that is lost and
     * resent reads the manifest the first attempt already replaced, and would report nothing
     * dropped. A begin is idempotent and precedes every write of the run, so a resent begin
     * still snapshots the pre-run manifest. Without the flag the result is {@code null} and no
     * manifest is read (every existing caller).
     *
     * <p>A document with no live row (unknown tumbler) snapshots empty, as the stamp itself is
     * a no-op for it; a tombstoned one is refused exactly as before.
     */
    public Map<String, Object> beginIndexRun(String tenant, String docId, String contentHash,
                                             String runId, String collection, boolean snapshotManifest) {
        log.debug("event=index_run_begin tenant={} doc_id={} run_id={} collection={} snapshot={}",
                   tenant, docId, runId, collection, snapshotManifest);
        return tenantScope.withTenant(tenant, ctx -> {
            int updated = ctx.update(CATALOG_DOCUMENTS)
               .set(CATALOG_DOCUMENTS.INDEX_STATE, "indexing")
               .set(CATALOG_DOCUMENTS.INDEX_CONTENT_HASH, nne(contentHash))
               .set(CATALOG_DOCUMENTS.INDEX_RUN_ID, nne(runId))
               .set(CATALOG_DOCUMENTS.INDEX_STARTED_AT,
                    java.time.OffsetDateTime.now(java.time.ZoneOffset.UTC))
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .execute();
            if (updated == 0) {
                if (isTombstonedDocument(ctx, tenant, docId)) {
                    throw new TombstonedDocumentException(docId,
                        "beginIndexRun refused: document is tombstoned: " + docId);
                }
                // nexus-5xn3k.2 (stacked-review item 3, the critic's identity-mismatch
                // class): a 0-row update that is NOT a tombstone refusal means doc_id
                // was never registered — a silent no-op here would hide a client/engine
                // doc_id mismatch. Signal it; still a no-op (the long-standing contract
                // for an unknown tumbler stays a no-op, not a thrown exception).
                log.warn("event=index_run_begin_unknown_doc tenant={} doc_id={}", tenant, docId);
            }
            if (!snapshotManifest) return null;
            // ONE fetch of every manifest row's chash in position order: the count is its size and
            // the distinct list its first-seen order, so the two fields cannot disagree.
            var rowChashes = ctx.select(CHK_CHASH_HEX).from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
                       .and(liveParentDoc(ctx, tenant)))
                .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
                .fetch();
            Set<String> distinct = new LinkedHashSet<>();
            for (var r : rowChashes) {
                String c = r.value1();
                if (c != null && !c.isBlank()) distinct.add(c);
            }
            Map<String, Object> snapshot = new LinkedHashMap<>();
            snapshot.put("prior_chashes", new ArrayList<>(distinct));
            snapshot.put("prior_count", rowChashes.size());
            return snapshot;
        });
    }

    /**
     * POST /v1/catalog/index-run/begin-many — batch {@code index_state='indexing'}
     * stamp for N documents in ONE HTTP round trip (nexus-vw594 F1). Same
     * idempotent, NOT-a-lock semantics as {@link #beginIndexRun} — each doc
     * gets its own {@link #beginIndexRun} call (its own transaction), so a
     * single bad {@code doc_id} in the batch does not abort the rest
     * (writeManifestMany's per-doc isolation pattern). The round trip this
     * closes is the HTTP one: the ChunkBatcher flush-grain repo path
     * (indexer.py) stages an entire upload batch's worth of files and would
     * otherwise pay one {@code /index-run/begin} round trip PER FILE instead
     * of once per FLUSH.
     *
     * <p>{@code collection} is batch-wide (one ChunkBatcher flush is always a
     * single collection) and, like {@link #beginIndexRun}'s parameter, is
     * accepted for log correlation only.
     *
     * @return {@code {docs: <succeeded count>, failed_doc_ids: [...]}}
     */
    public Map<String, Object> beginIndexRunMany(String tenant, List<Map<String, Object>> docs, String collection) {
        return beginIndexRunMany(tenant, docs, collection, false);
    }

    /**
     * {@link #beginIndexRunMany(String, List, String)} that can also return each document's PRE-RUN
     * manifest (RDR-223 fix round, bead nexus-z0o2p.19), as {@link #beginIndexRun(String, String,
     * String, String, String, boolean)} does for one: with {@code snapshotManifest} true the result
     * gains {@code snapshots: {doc_id: {prior_chashes, prior_count}}}, one entry per document whose
     * begin succeeded (a failed one is in {@code failed_doc_ids} and has none). Each snapshot is
     * read in the same transaction as that document's stamp. Without the flag no manifest is read
     * and the response is unchanged.
     */
    public Map<String, Object> beginIndexRunMany(String tenant, List<Map<String, Object>> docs, String collection,
                                                 boolean snapshotManifest) {
        int ok = 0;
        List<String> failed = new ArrayList<>();
        Map<String, Object> snapshots = new LinkedHashMap<>();
        if (docs != null) {
            for (Map<String, Object> d : docs) {
                String docId = s(d, "doc_id");
                String contentHash = s(d, "content_hash");
                String runId = s(d, "run_id");
                try {
                    if (docId == null || docId.isBlank()) {
                        throw new IllegalArgumentException("'doc_id' required");
                    }
                    Map<String, Object> snapshot =
                        beginIndexRun(tenant, docId, contentHash, runId, collection, snapshotManifest);
                    if (snapshotManifest && snapshot != null) snapshots.put(docId, snapshot);
                    ok++;
                } catch (Exception e) {
                    log.warn("event=index_run_begin_many_doc_failed tenant={} doc_id={} error={}",
                              tenant, docId, e.getMessage());
                    failed.add(docId == null ? "" : docId);
                }
            }
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("docs", ok);
        result.put("failed_doc_ids", failed);
        if (snapshotManifest) result.put("snapshots", snapshots);
        return result;
    }

    /**
     * POST /v1/catalog/index-run/complete — the load-bearing FAIL-CLOSED
     * verify-then-stamp (memo §3.3, amended by the .1 critique, T2 21350).
     * In ONE transaction: run {@code nexus.manifest_verify(docId)}; refuse
     * ({@link IndexRunVerifyRefused}, mapped to HTTP 409) leaving
     * {@code index_state} UNTOUCHED when {@code missing > 0} OR
     * {@code referenced != chunkCount} (the caller's claimed count). Only
     * when BOTH hold does the UPDATE stamp
     * {@code index_state='complete', index_content_hash, chunk_count}.
     *
     * <p>A {@code /complete} with no prior {@code /begin} is ACCEPTED but
     * FLAGGED (memo §3.3 / bead): legacy documents and out-of-band writers
     * must be able to converge. Flagged means the prior {@code index_state}
     * was not {@code 'indexing'} (NULL/unknown, 'complete', or 'failed') —
     * logged at WARNING and surfaced in the response as {@code "flagged"}.
     *
     * @return {@code {referenced, present, missing, flagged}} on success
     * @throws IndexRunVerifyRefused on the fail-closed refusal (409)
     */
    public Map<String, Object> completeIndexRun(String tenant, String docId, String contentHash, int chunkCount) {
        return tenantScope.withTenant(tenant, ctx -> {
            // nexus-5xn3k.2 (stacked-review item 1): serialize against a concurrent
            // manifest write for the SAME doc BEFORE the verify read — see
            // acquireIndexRunLock's javadoc for the exact race this closes.
            acquireIndexRunLock(ctx, tenant, docId);

            // nexus-mqd6t-class tombstone read guard (TombstoneFilterGateTest): a
            // tombstoned doc reads priorState=null here (same as "not found") — the
            // guarded UPDATE below still refuses the whole call for a tombstoned
            // target via TombstonedDocumentException, so this filter changes no
            // observable outcome, only satisfies the read-guard invariant.
            //
            // Also reads PHYSICAL_COLLECTION alongside INDEX_STATE (nexus-c8hl7):
            // the refusal log below names the collection manifest_verify actually
            // checked, folded into this same row read rather than a second query.
            Field<String> priorColl = CollectionIdReads.docLabel(gate3);
            var priorRow = ctx.select(CATALOG_DOCUMENTS.INDEX_STATE, priorColl)
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetchOne();
            String priorState = priorRow == null ? null : priorRow.get(CATALOG_DOCUMENTS.INDEX_STATE);
            String stampedCollection = priorRow == null ? null : priorRow.get(priorColl);
            ManifestVerifyCounts counts = manifestVerifyCtx(ctx, docId);
            if (counts.missing() > 0 || counts.referenced() != chunkCount) {
                // nexus-c8hl7: unlike stampCompleteIfVerified's write_manifest_many_
                // complete_refused WARN below, this refusal path logged NOTHING
                // engine-side — and CliRunner swallows client-side structlog for the
                // identical event, so an intermittent completion refusal left zero
                // evidence anywhere (the 2026-08-08 scenario-journey investigation,
                // T2 debug-scenario-journeys-parallel-red-2026-08-08). Mirror that
                // sibling's WARN shape, plus the collection manifest_verify actually
                // checked (the STAMPED physical_collection, not necessarily this
                // run's target — nexus-2t63u) and a capped sample of the missing
                // chashes so the next occurrence self-diagnoses from engine.log.
                // nexus review round (2026-08-08 Q5 nit): the sample query must never
                // itself turn this 409 refusal into a 500 — diagnostics are strictly
                // best-effort and must never mask the primary fail-closed outcome. A
                // sampling failure degrades to an empty sample (still logged, at WARN,
                // so the degradation itself is visible) rather than propagating.
                List<String> missingSample;
                if (counts.missing() > 0) {
                    try {
                        missingSample = sampleMissingChashes(ctx, tenant, docId, MISSING_CHASH_SAMPLE_LIMIT);
                    } catch (RuntimeException sampleEx) {
                        log.warn("event=complete_index_run_refused_sample_failed tenant={} doc_id={} error={}",
                                  tenant, docId, sampleEx.getMessage());
                        missingSample = List.of();
                    }
                } else {
                    missingSample = List.of();
                }
                log.warn("event=complete_index_run_refused tenant={} doc_id={} collection={} referenced={} "
                          + "present={} missing={} claimed_chunk_count={} missing_chash_sample={}",
                          tenant, docId, stampedCollection, counts.referenced(), counts.present(),
                          counts.missing(), chunkCount, missingSample);
                throw new IndexRunVerifyRefused(docId, counts.referenced(), counts.present(), counts.missing(), chunkCount);
            }
            boolean flagged = !"indexing".equals(priorState);
            if (flagged) {
                log.warn("event=index_run_complete_without_begin tenant={} doc_id={} prior_state={}",
                          tenant, docId, priorState);
            }
            int updated = ctx.update(CATALOG_DOCUMENTS)
               .set(CATALOG_DOCUMENTS.INDEX_STATE, "complete")
               .set(CATALOG_DOCUMENTS.INDEX_CONTENT_HASH, nne(contentHash))
               .set(CATALOG_DOCUMENTS.CHUNK_COUNT, chunkCount)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .execute();
            if (updated == 0) {
                if (isTombstonedDocument(ctx, tenant, docId)) {
                    throw new TombstonedDocumentException(docId,
                        "completeIndexRun refused: document is tombstoned: " + docId);
                }
                // nexus-5xn3k.2 (stacked-review item 3): doc_id was never registered
                // (priorState read above was also null for the same reason) — signal
                // the identity mismatch rather than silently reporting success.
                log.warn("event=index_run_complete_unknown_doc tenant={} doc_id={}", tenant, docId);
            }
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("referenced", counts.referenced());
            out.put("present",    counts.present());
            out.put("missing",    counts.missing());
            out.put("flagged",    flagged);
            return out;
        });
    }

    /**
     * POST /v1/catalog/index-run/fail — stamps {@code index_state='failed'}.
     * The error string is NOT persisted on the row (catalog-020 added no
     * error column — the fence's four columns are state/hash/run_id/started_at
     * only); house style for this is a structured log line, recorded
     * unconditionally (even if the DB stamp itself is refused below) so the
     * failure reason is never silently dropped.
     */
    public void failIndexRun(String tenant, String docId, String error) {
        log.warn("event=index_run_failed tenant={} doc_id={} error={}", tenant, docId, nne(error));
        tenantScope.withTenant(tenant, ctx -> {
            int updated = ctx.update(CATALOG_DOCUMENTS)
               .set(CATALOG_DOCUMENTS.INDEX_STATE, "failed")
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
               .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                      .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .execute();
            if (updated == 0) {
                if (isTombstonedDocument(ctx, tenant, docId)) {
                    throw new TombstonedDocumentException(docId,
                        "failIndexRun refused: document is tombstoned: " + docId);
                }
                // nexus-5xn3k.2 (stacked-review item 3): identity-mismatch signal,
                // same reasoning as beginIndexRun/completeIndexRun above.
                log.warn("event=index_run_fail_unknown_doc tenant={} doc_id={}", tenant, docId);
            }
            return null;
        });
    }

    /**
     * {@code writeManifestMany}'s optional per-doc completion stamp (memo
     * §3.3): the SAME fail-closed check {@link #completeIndexRun} runs
     * (missing==0 AND referenced==chunkCount), but run INSIDE the per-doc
     * transaction {@code writeManifestRows} already opened for the hot
     * flush-grain repo path — no extra round trip. Unlike
     * {@code completeIndexRun}, a failed verify here does NOT throw (which
     * would roll back the manifest rows just written, which ARE correct —
     * over-work-never-under-work, memo §3.5): it logs a WARNING, skips the
     * stamp (index_state is left whatever it was), and the caller collects
     * it into the response's {@code complete_refused} list.
     */
    private static void stampCompleteIfVerified(DSLContext ctx, String tenant, String docId,
                                                 String contentHash, int chunkCount,
                                                 List<Map<String, Object>> refusedOut, Gate3 gate3) {
        // nexus-5xn3k.2 (stacked-review item 1): same lock as completeIndexRun.
        // Redundant in the ONLY current call site (writeManifestMany calls this
        // in the SAME ctx/transaction as writeManifestRows, which acquires the
        // same key first — re-acquiring within one transaction is a safe no-op),
        // but self-contained here so this method stays correct if ever called
        // from a path that does not run writeManifestRows first.
        acquireIndexRunLock(ctx, tenant, docId);
        ManifestVerifyCounts counts = manifestVerifyCtx(ctx, docId);
        if (counts.missing() > 0 || counts.referenced() != chunkCount) {
            log.warn("event=write_manifest_many_complete_refused tenant={} doc_id={} referenced={} "
                      + "present={} missing={} chunk_count={}",
                      tenant, docId, counts.referenced(), counts.present(), counts.missing(), chunkCount);
            Map<String, Object> r = new LinkedHashMap<>();
            r.put("doc_id", docId);
            r.put("referenced", counts.referenced());
            r.put("missing", counts.missing());
            r.put("chunk_count", chunkCount);
            refusedOut.add(r);
            return;
        }
        int updated = ctx.update(CATALOG_DOCUMENTS)
           .set(CATALOG_DOCUMENTS.INDEX_STATE, "complete")
           .set(CATALOG_DOCUMENTS.INDEX_CONTENT_HASH, nne(contentHash))
           .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
           .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
           .execute();
        // DEFENSIVE / UNREACHABLE in practice (stacked-review item 7): the ONLY
        // caller (writeManifestMany) always runs writeManifestRows in this SAME
        // transaction FIRST, and writeManifestRows's own eldyi guard already
        // throws TombstonedDocumentException for a tombstoned docId before
        // control ever reaches here — so `updated == 0` from a tombstoned target
        // cannot actually occur at this call site. Kept for safety in case a
        // future caller invokes this method without writeManifestRows preceding
        // it in the same transaction.
        if (updated == 0 && isTombstonedDocument(ctx, tenant, docId)) {
            throw new TombstonedDocumentException(docId,
                "writeManifestMany complete-map refused: document is tombstoned: " + docId);
        }
    }

    /**
     * Get chashes for a physical_collection via manifest join.
     *
     * <p>This is the T3 GC ALIVE-SET for the {@code nx t3 gc} CLI verb
     * ({@code commands/t3.py}'s {@code gc_cmd}), which diffs T3 chunk chashes
     * against this exact returned set to decide which chunks are orphan. It
     * is NOT the indexer's own orphan-quarantine prune ({@code indexer.py}'s
     * {@code _prune_deleted_files}): that path's actual delete decision runs
     * through the server-side anti-join {@code nexus.gc_quarantine_orphans}
     * (catalog-023 / vectors-005), which checks {@code
     * catalog_document_chunks} row EXISTENCE only and never joins {@code
     * deleted_at} — the client-side fallback that used to consult this
     * method for orphan classification there was retired at RDR-191 Phase 6
     * (2026-08-15, nexus-o8dil.33); today {@code indexer.py} calls this
     * method only as an empty-manifest skip guard (nexus-oqku), never to
     * classify a single chunk. nexus-mqd6t BUG 1 originally found this
     * joined {@code catalog_documents} but filtered only on {@code
     * physical_collection}, so a tombstoned document's chunks stayed in the
     * returned set and {@code nx t3 gc} treated their vectors as still
     * referenced — a permanent, silent under-collection. The fix at the time
     * was a {@code DELETED_AT.isNull()} filter (Hal ruling, mqd6t).
     *
     * <p><b>Sam's 2026-09-07 ruling on nexus-dkymw supersedes that filter
     * for THIS ONE READ.</b> catalog-026 later made the tombstone-to-purge
     * window the recovery contract ({@code nx catalog restore}), and this
     * alive-set is a GC INPUT, not a read surface — excluding a tombstoned
     * document here let {@code nx t3 gc}'s own clock (chunk {@code
     * indexed_at} vs {@code --orphan-window}, independent of purge-trash's
     * {@code --older-than-days}) reap a just-tombstoned document's chunks
     * inside the recovery window, so a later {@code nx catalog restore}
     * resurrected an empty shell. The indexer's own prune was never at this
     * risk — see above, it already tolerates tombstones by construction
     * (a tombstoned document's manifest row still exists, deleted or not,
     * so the existence-only anti-join never orphaned its chunks either
     * way). The {@code DELETED_AT} filter is DROPPED here: a
     * tombstoned-but-not-yet-purged document's chashes stay in the
     * alive-set until {@code nexus.purge_trash} physically reclaims the
     * {@code catalog_documents} row (at which point the join itself yields
     * nothing for it — no explicit tombstone check is needed post-purge). A
     * chash orphaned from every LIVE document's manifest but still held by
     * a tombstone's manifest row is reclaimed by {@code purge_trash}'s own
     * chunk sweep once the tombstone ages past its window — never by
     * {@code nx t3 gc}, which this fix now keeps hands off it until then.
     * This does NOT reopen mqd6t's read-invisibility concern: tombstoned
     * content still does not surface in search results or {@code
     * getManifest} ({@code liveParentDoc}/{@code liveDocument} filters,
     * untouched) — only this GC-alive-set read changed. See
     * TombstoneFilterGateTest's {@code TOMBSTONE_EXEMPT} entry for this
     * method.
     */
    public Set<String> chashesForCollection(String tenant, String collection) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.selectDistinct(CHK_CHASH_HEX)
                          .from(CATALOG_DOCUMENT_CHUNKS)
                          .join(CATALOG_DOCUMENTS).on(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(CATALOG_DOCUMENTS.TENANT_ID)
                                           .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(CATALOG_DOCUMENTS.TUMBLER)))
                          .where(CollectionIdReads.docIs(gate3, tenant, collection))
                          .fetch();
            Set<String> result = new LinkedHashSet<>();
            for (var r : rows) result.add(r.value1());
            return result;
        });
    }

    /**
     * Get document tumblers that contain any of the given chashes.
     *
     * <p>nexus-mqd6t BUG 2 (the user-visible one): this backs search-hit
     * attribution (search_engine.py maps result chunks back to documents). It
     * did not reference {@code catalog_documents} at all, so a hit could be
     * attributed to a document the user had deleted.
     */
    public List<String> docsForChashes(String tenant, List<String> chashes) {
        if (chashes.isEmpty()) return List.of();
        return tenantScope.withTenant(tenant, ctx ->
            ctx.selectDistinct(CATALOG_DOCUMENT_CHUNKS.DOC_ID).from(CATALOG_DOCUMENT_CHUNKS)
               .where(CHK_CHASH_HEX.in(chashes).and(liveParentDoc(ctx, tenant)))
               .fetch().map(r -> r.value1())
        );
    }

    /**
     * {@code (chash, doc_id, position, chunk_count)} for every live manifest row
     * holding one of {@code chashes} (nexus-opxwd).
     *
     * <p>Search needed only these four facts per hit, and fetched them by pulling
     * every referencing document's FULL manifest through {@link #getManifestMany}:
     * a payload proportional to the documents' sizes rather than to the hits,
     * measured at about 3.4 s of a warm cloud search (nexus-w032x).
     * {@code chunk_count} counts ALL of the document's manifest rows, which is what
     * the client read as {@code len(manifest)}. Same tombstone filter as
     * {@link #getManifestMany}, so the two answer alike for a live document.
     *
     * @return rows ordered by doc_id, then position
     */
    public List<Map<String, Object>> chashPositions(String tenant, List<String> chashes) {
        if (chashes == null || chashes.isEmpty()) return List.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var all = CATALOG_DOCUMENT_CHUNKS.as("all_rows");
            // liveParentDoc correlates to the outer row's doc_id, which the outer
            // WHERE already requires live; it is repeated here so the count read
            // carries its own tombstone guard (TombstoneFilterGateTest).
            Field<Integer> chunkCount = DSL.field(
                ctx.selectCount().from(all)
                   .where(all.DOC_ID.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID).and(liveParentDoc(ctx, tenant))));
            // nexus-rfvyy.6.5 (RDR-243): the owning document's sensitivity flag, per (chash, doc_id) row. A
            // correlated scalar read of the row's own parent (unique on (tenant, tumbler)), live-guarded like
            // the count above; the outer WHERE already requires that parent live.
            Field<Boolean> docSensitive = DSL.field(
                ctx.select(CATALOG_DOCUMENTS.SENSITIVE).from(CATALOG_DOCUMENTS)
                   .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                          .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID))
                          .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())));
            var rows = ctx.select(CHK_CHASH_HEX, CATALOG_DOCUMENT_CHUNKS.DOC_ID,
                                  CATALOG_DOCUMENT_CHUNKS.POSITION, chunkCount,
                                  CollectionIdReads.manifestLabel(gate3),
                                  CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE,
                                  CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER, CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN,
                                  docSensitive)
                          .from(CATALOG_DOCUMENT_CHUNKS)
                          .where(CHK_CHASH_HEX.in(chashes).and(liveParentDoc(ctx, tenant)))
                          .orderBy(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION)
                          .fetch();
            List<Map<String, Object>> out = new ArrayList<>(rows.size());
            for (var r : rows) {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("chash",       r.value1());
                m.put("doc_id",      r.value2());
                m.put("position",    r.value3());
                m.put("chunk_count", r.value4());
                // nexus-tko2w (additive): the row's own collection and per-position section labels, so a
                // caller holding a chash resolves the label of THIS owner, not the shared chunk row's.
                m.put("collection",  r.value5());
                m.put("section_title", r.value6());
                m.put("section_type",  r.value7());
                m.put("page_number",   r.value8());
                m.put("labels_written", Boolean.TRUE.equals(r.value9()));
                // nexus-rfvyy.6.5 (RDR-243, additive): the owning document's flag. A client that predates the
                // key ignores it; an engine that predates it sends none, which a client reads as "cannot say".
                m.put("sensitive", Boolean.TRUE.equals(r.value10()));
                out.add(m);
            }
            return out;
        });
    }

    /**
     * {@code (chash, doc_id, position, collection)} for every manifest row holding one of {@code chashes} whose
     * document is TOMBSTONED (nexus-6pfgb.58).
     *
     * <p>{@link #chashPositions} and {@link #getManifestMany} show live documents only, so no client read could tell
     * that a chash it counts as held by one row is also held by a document the user deleted. The
     * manifest-section-labels rung needs exactly that: it copies a chunk row's label onto a legacy manifest row only
     * when the label is the one owner's, and a tombstoned co-owner may have written it last.
     *
     * <p>This read is tombstone-INCLUSIVE by design (its whole purpose is to name tombstoned holders), so it sits
     * on a named TombstoneFilterGateTest exemption. It reads the manifest row and the document's tombstone and
     * nothing else: no title, no path, no meta. A purged document (trash purge) has no rows left and does not
     * appear. Tenant-wide, like {@link #chashPositions}: the row's own collection is returned, not filtered on.
     *
     * @return rows ordered by doc_id, then position
     */
    // TOMBSTONE-EXEMPT (nexus-6pfgb.58): see the method comment; the join requires DELETED_AT.isNotNull().
    public List<Map<String, Object>> tombstonedChashHolders(String tenant, List<String> chashes) {
        if (chashes == null || chashes.isEmpty()) return List.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(CHK_CHASH_HEX, CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION,
                                  CollectionIdReads.manifestLabel(gate3))
                          .from(CATALOG_DOCUMENT_CHUNKS)
                          .join(CATALOG_DOCUMENTS)
                              .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                                  .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID))
                                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull()))
                          .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant).and(CHK_CHASH_HEX.in(chashes)))
                          .orderBy(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION)
                          .fetch();
            List<Map<String, Object>> out = new ArrayList<>(rows.size());
            for (var r : rows) {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("chash",      r.value1());
                m.put("doc_id",     r.value2());
                m.put("position",   r.value3());
                m.put("collection", r.value4());
                out.add(m);
            }
            return out;
        });
    }

    /** The most rows {@link #manifestSectionLabelFillable} counts in one call. */
    public static final int FILLABLE_COUNT_MAX_LIMIT = 10_000;

    /**
     * The statement bound of {@link #manifestSectionLabelFillable}, in milliseconds (nexus-l4hds): a count that
     * outlasts it is cancelled by PostgreSQL (SQLSTATE 57014) and the route answers 503. The client's own timeout is
     * longer, so it reads the engine's answer instead of timing out first.
     */
    public static final int FILLABLE_COUNT_TIMEOUT_MS = 10_000;

    /**
     * System property that replaces {@link #FILLABLE_COUNT_TIMEOUT_MS} (read on every call): the test hook that makes
     * the timeout path deterministic (a test holds a table lock and sets a short bound).
     */
    public static final String FILLABLE_COUNT_TIMEOUT_PROPERTY = "nexus.catalog.fillable_count_timeout_ms";

    /** SQLSTATE query_canceled: the statement bound fired. */
    public static final String QUERY_CANCELED = "57014";


    /**
     * How many manifest rows the manifest-section-labels rung could still fill, counted up to {@code limit}
     * (nexus-l4hds): one bounded, tenant-scoped, read-only query in place of the rung's client-side walk of
     * every document.
     *
     * <p>A row counts when ALL of these hold, each the engine form of a guard in
     * {@code nexus.upgrade_ladder.rungs.manifest_section_labels} (that module's docstring is the rule of record):
     * <ul>
     *   <li>the row is legacy: {@code labels_written} is false and it holds a chash;</li>
     *   <li>its document is live, not an alias, and not minted by the orphan backfill
     *       ({@code metadata.backfill_from = t3_orphan});</li>
     *   <li>its chash has no other live manifest row (another document's, or the same document's at another
     *       position) and no manifest row of a TOMBSTONED document, anywhere in the tenant;</li>
     *   <li>the chunk row at {@code (collection, chash)} carries at least one of {@code section_title},
     *       {@code section_type}, {@code page_number};</li>
     *   <li>the chunk row's {@code indexed_at} and the document's both exist and the chunk's is no more than five
     *       minutes after the document's ({@code note_ttl.PUT_SKEW});</li>
     *   <li>the chunk row's {@code title}, with any per-chunk suffix stripped, is absent or names the document
     *       (its title with or without its own per-chunk suffix, its file path, or the file name; nexus-l8o33).</li>
     * </ul>
     *
     * <p>Where SQL cannot say what Python's {@code datetime.fromisoformat} says, the answer errs toward COUNTING
     * the row: a chunk {@code indexed_at} that is not {@code YYYY-MM-DD[T ]HH:MM[:SS[.f]]} with an optional offset
     * is not judged by the date guard here, and neither is one of that shape that PostgreSQL cannot read as a
     * timestamp (month 13, hour 99: {@code pg_input_is_valid} says so without raising). A count above what the
     * rung's scan would fill makes the rung run its scan once and record the completion; a count below it would hide
     * a fill, so the error is never that way.
     *
     * <p>BOUNDS. The count runs under a {@code statement_timeout} of {@link #FILLABLE_COUNT_TIMEOUT_MS} set inside
     * its transaction; a count that outlasts it throws a {@code DataAccessException} whose cause chain holds
     * SQLSTATE {@link #QUERY_CANCELED}, which the route maps to 503. The chunk row is joined on the tenant and on the
     * manifest row's own {@code embedding_model} (the partition keys of {@code chunks}): the tenant equality prunes
     * at plan time, and the model, read from each row, prunes only at execution.
     *
     * <p>One arm names TOMBSTONED holders by design (the deleted-holder exclusion, a NOT EXISTS whose join
     * requires {@code DELETED_AT.isNotNull()}); the row's own document and every other-holder join are live only.
     *
     * @param limit stops the scan at this many matches (1 to {@link #FILLABLE_COUNT_MAX_LIMIT}); a result equal to
     *              {@code limit} means "at least that many"
     */
    public int manifestSectionLabelFillable(String tenant, int limit) {
        if (limit < 1 || limit > FILLABLE_COUNT_MAX_LIMIT) {
            throw new IllegalArgumentException("limit must be 1.." + FILLABLE_COUNT_MAX_LIMIT);
        }
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setLocal(ctx, "statement_timeout", Integer.toString(Integer.getInteger(
                FILLABLE_COUNT_TIMEOUT_PROPERTY, FILLABLE_COUNT_TIMEOUT_MS)));
            var row = CATALOG_DOCUMENT_CHUNKS;
            var doc = CATALOG_DOCUMENTS;
            // The guards are ManifestFillablePredicates', shared with the strict count (ManifestFillableCount); this
            // route keeps the lenient attribution form (a chunk stamp it cannot read is counted).
            var matching = ctx.selectOne()
                .from(row)
                .join(doc).on(doc.TENANT_ID.eq(row.TENANT_ID).and(doc.TUMBLER.eq(row.DOC_ID)))
                .join(CHUNKS).on(CHUNKS.TENANT_ID.eq(row.TENANT_ID)
                    .and(CHUNKS.EMBEDDING_MODEL.eq(row.EMBEDDING_MODEL))
                    .and(CHUNKS.COLLECTION_ID.eq(row.COLLECTION_ID))
                    .and(CHUNKS.CHASH.eq(row.CHASH)))
                .where(row.TENANT_ID.eq(tenant)
                    .and(CHUNKS.TENANT_ID.eq(tenant))
                    .and(row.LABELS_WRITTEN.isFalse())
                    .and(row.CHASH.isNotNull())
                    .and(ManifestFillablePredicates.liveOwnDocument(doc))
                    .and(ManifestFillablePredicates.hasLabelKey())
                    .and(ManifestFillablePredicates.attributableLenient(doc))
                    .and(ManifestFillablePredicates.namesDocument(doc))
                    .and(ManifestFillablePredicates.soleLiveOwner(ctx, tenant, row)))
                .limit(limit);
            return ctx.fetchCount(matching);
        });
    }

    /**
     * Batch-fetch manifest rows for multiple doc_ids (nexus-7lm3q).
     *
     * <p>Executes {@code SELECT ... FROM catalog_document_chunks WHERE doc_id IN (?)}
     * once for all requested doc_ids, returning a per-doc-id map of manifest rows.
     * Doc_ids with no rows are absent from the result map. Mirrors the shape of
     * {@link #getManifest} but for N docs in one DB round-trip instead of N round-trips.
     *
     * @return {@code {docId -> [manifest rows ordered by position]}}
     */
    public Map<String, List<Map<String, Object>>> getManifestMany(String tenant, List<String> docIds) {
        return getManifestMany(tenant, docIds, null, null);
    }

    /**
     * {@link #getManifestMany(String, List)} with an optional per-document row limit (nexus-jypmj.6): a
     * document longer than {@code maxRowsPerDoc} is returned as an even sample of that many rows
     * ({@link ManifestRowSample}), and every returned document's TRUE live row
     * count, so a caller can tell a sample from a whole manifest; it is filled into {@code rowCountsOut} when
     * that is non-null. {@code maxRowsPerDoc} {@code null} means no limit and no counts. The database read is the same as without a limit; the limit bounds what crosses the
     * wire, which is what the client's row budget meters.
     */
    public Map<String, List<Map<String, Object>>> getManifestMany(String tenant, List<String> docIds,
                                                                  Integer maxRowsPerDoc,
                                                                  Map<String, Integer> rowCountsOut) {
        var all = getManifestManyAll(tenant, docIds);
        if (maxRowsPerDoc == null) return all;
        Map<String, List<Map<String, Object>>> sampled = new LinkedHashMap<>();
        for (var e : all.entrySet()) {
            if (rowCountsOut != null) rowCountsOut.put(e.getKey(), e.getValue().size());
            sampled.put(e.getKey(), ManifestRowSample.of(e.getValue(), maxRowsPerDoc));
        }
        return sampled;
    }

    private Map<String, List<Map<String, Object>>> getManifestManyAll(String tenant, List<String> docIds) {
        if (docIds == null || docIds.isEmpty()) return Map.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION, CHK_CHASH_HEX, CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX,
                                  CATALOG_DOCUMENT_CHUNKS.LINE_START, CATALOG_DOCUMENT_CHUNKS.LINE_END, CATALOG_DOCUMENT_CHUNKS.CHAR_START, CATALOG_DOCUMENT_CHUNKS.CHAR_END,
                                  CollectionIdReads.manifestLabel(gate3),
                                  CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, CATALOG_DOCUMENT_CHUNKS.PAGE_NUMBER,
                                  CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN)
                          .from(CATALOG_DOCUMENT_CHUNKS)
                          // nexus-mqd6t: batch twin of getManifest's tombstone filter.
                          // Load-bearing beyond parity — HttpCatalogClient.docs_for_chashes
                          // reconstructs its chash -> doc_id map from THIS read.
                          .where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.in(docIds).and(liveParentDoc(ctx, tenant)))
                          .orderBy(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION)
                          .fetch();
            Map<String, List<Map<String, Object>>> result = new LinkedHashMap<>();
            for (var r : rows) {
                String docId = r.value1();
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("doc_id",      docId);
                m.put("position",    r.value2());
                m.put("chash",       r.value3());
                m.put("chunk_index", r.value4());
                m.put("line_start",  r.value5());
                m.put("line_end",    r.value6());
                m.put("char_start",  r.value7());
                m.put("char_end",    r.value8());
                // nexus-kzso5: row's own collection, same additive field as getManifest.
                m.put("collection",  r.value9());
                putSectionLabels(m, r.value10(), r.value11(), r.value12(), Boolean.TRUE.equals(r.value13()));
                result.computeIfAbsent(docId, k -> new ArrayList<>()).add(m);
            }
            return result;
        });
    }

    /**
     * Batch-fetch just the chash list for multiple doc_ids, ordered by position
     * (nexus-eslkl / T2 nexus/design-eslkl-hook-lock-narrowing §8.1). The
     * batched twin of the superseded-vector sweep's per-doc "before" read
     * ({@code reader.get_chunk_chashes(doc_id)}, {@code mcp_infra.py:1465}):
     * collapses the client's N before-reads (one per flushed doc) into ONE
     * round trip per flush, mirroring {@link #getManifestMany}'s shape but
     * chash-only — the sweep's before-read needs nothing else (no position,
     * no line/char offsets).
     *
     * @return {@code {docId -> [chash, ...]}} ordered by position; doc_ids with
     *         no manifest rows are absent from the result map.
     */
    public Map<String, List<String>> getChunkChashesMany(String tenant, List<String> docIds) {
        if (docIds == null || docIds.isEmpty()) return Map.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CHK_CHASH_HEX)
                          .from(CATALOG_DOCUMENT_CHUNKS)
                          // Same tombstone filter as getManifestMany/getManifest — a
                          // sweep's before-read must not see a tombstoned doc's rows
                          // as "still live" candidates.
                          .where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.in(docIds).and(liveParentDoc(ctx, tenant)))
                          .orderBy(CATALOG_DOCUMENT_CHUNKS.DOC_ID, CATALOG_DOCUMENT_CHUNKS.POSITION)
                          .fetch();
            Map<String, List<String>> result = new LinkedHashMap<>();
            for (var r : rows) {
                String docId = r.value1();
                String chash = r.value2();
                if (chash == null || chash.isBlank()) continue;
                result.computeIfAbsent(docId, k -> new ArrayList<>()).add(chash);
            }
            return result;
        });
    }

    /**
     * Batch-resolve multiple doc_ids to full document entries (nexus-7lm3q).
     *
     * <p>Executes {@code SELECT ... FROM catalog_documents WHERE tumbler IN (?)}
     * once for all requested doc_ids, returning a per-doc-id map of document rows
     * (same shape as {@link #getDocument}). Doc_ids with no matching document are
     * absent from the result map.
     *
     * @return {@code {docId -> document row dict}}
     */
    public Map<String, Map<String, Object>> resolveMany(String tenant, List<String> docIds) {
        if (docIds == null || docIds.isEmpty()) return Map.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(documentFields(gate3))
                          .from(CATALOG_DOCUMENTS)
                          .where(CATALOG_DOCUMENTS.TUMBLER.in(docIds).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                          .fetch();
            Map<String, Map<String, Object>> result = new LinkedHashMap<>();
            for (var r : rows) {
                Map<String, Object> doc = docRowFromRecord(r.intoMap());
                String tumbler = (String) doc.get("tumbler");
                if (tumbler != null) result.put(tumbler, doc);
            }
            return result;
        });
    }

    /**
     * Resync chunk_count on catalog_documents from manifest row count.
     *
     * <p>nexus-mqd6t (review M1 / critique C3): both halves are tombstone-scoped.
     * The COUNT carries {@code liveParentDoc} for consistency with every other
     * manifest-rooted read; the UPDATE carries {@code deleted_at IS NULL} so a
     * resync cannot write through to a tombstoned row — the same
     * non-resurrection rule {@code buildUpdateDocumentQuery} enforces. Without
     * the write guard this was the one remaining path that mutated a
     * soft-deleted document.
     */
    public int resyncChunkCount(String tenant, String docId) {
        return tenantScope.withTenant(tenant, ctx -> {
            int count = ctx.selectCount().from(CATALOG_DOCUMENT_CHUNKS)
                           .where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId).and(liveParentDoc(ctx, tenant)))
                           .fetchOne(0, Integer.class);
            return ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.CHUNK_COUNT, count)
                      .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                      .where(CATALOG_DOCUMENTS.TUMBLER.eq(docId)
                             .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())).execute();
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // SPAN / CHASH RESOLUTION  (nexus-njrcn.4)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Resolve a chash within a specific collection to chunk_text + metadata.
     *
     * <p>RDR-191 (nexus-o8dil.48): PRE-unification this queried {@code
     * nexus.chunks_768}, {@code nexus.chunks_384}, and {@code
     * nexus.chunks_1024} in sequence (first match wins). That ordering is
     * GONE — {@code chunks_384/768/1024} are now one physical {@code
     * nexus.chunks}, so a single SELECT replaces the three-way probe.
     *
     * <p><b>The "first match wins" ordering never actually resolved a real
     * ambiguity, and this collapse changes no observable behaviour.</b>
     * RDR-103 collection naming ties one collection to exactly one embedding
     * model/dim, so a given {@code (collection, chash)} pair could only ever
     * match ONE of the three dim tables pre-unification — the sequential
     * probe was picking among tables that could not simultaneously match,
     * not breaking a tie. Post-unification the natural key {@code
     * (tenant_id, collection, chash)} is the table's own primary key
     * (vectors-004-unify-chunks.xml), so this method returns at most one row
     * by construction, not by ordering.
     *
     * <p>The chash must be the full-digest natural ID (chunk_text_hash, RDR-180) —
     * the same convention used by the catalog_document_chunks manifest (RDR-108 D1).
     *
     * <p>RLS auto-scopes to the caller's tenant via {@code TenantScope.withTenant}.
     *
     * @param tenant     tenant identifier
     * @param collection physical collection name (e.g. {@code knowledge__o__bge-768__v1})
     * @param chash      64-hex chash (the full chunk_text_hash, RDR-180)
     * @return {@code {chunk_text, metadata, chunk_hash}} or {@code null} on miss
     */
    public Map<String, Object> resolveSpan(String tenant, String collection, String chash) {
        return resolveSpan(tenant, collection, chash, false);
    }

    /**
     * {@link #resolveSpan(String, String, String)} under RDR-243's {@code sensitivity} (nexus-rfvyy.7.4): the result
     * carries {@code sensitive}, true when any LIVE owner of the chunk is sensitive, and with {@code excludeSensitive}
     * such a chunk resolves to {@code null} (a miss), as does a chunk with no live owner at all, the way an excluded row is
     * simply absent from a search page (which requires a live owner).
     * The flag comes from one {@code chunk_sensitive_many} call in the same transaction as the read.
     */
    public Map<String, Object> resolveSpan(String tenant, String collection, String chash,
                                           boolean excludeSensitive) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CHUNKS.CHUNK_TEXT, CHUNKS.METADATA)
                       .from(CHUNKS)
                       .where(CollectionIdReads.chunksIs(gate3, tenant, collection).and(CHUNKS_CHASH_HEX.eq(chash))
                           .and(excludeSensitive
                               ? ChunkSensitivity.servableUnderExcludeById(CHUNKS.TENANT_ID, CHUNKS.COLLECTION_ID, CHUNKS.CHASH)
                               : DSL.trueCondition()))
                       .limit(1).fetchOne();
            if (r == null) return null;
            Map<String, Object> m = chunkRow(chash, r.value1(), r.value2());
            dev.nexus.service.vectors.PgVectorRepository.runBeforeSensitiveLookupHook();
            // chunk_sensitive_many reads both shapes since P3.5b: a stamped manifest row matches by the registry id of the name it is asked, so ask by
            // the label the caller named (the one that selected the chunk by its id from gate 3, and the stored name before it), never the chunk's own
            // stored name, which a one-row rename leaves stale: that name resolves to no id and the flag would read false (fail open).
            // DEPENDENCY: this holds only while no manifest row of the collection has a NULL collection_id beside a non-empty name (the function's
            // name arm matches the label a NULL-id row carries, and after a rename that label is the new one, not the row's stored old name). After a
            // one-row rename none does: gate 3 latches only with catalog_document_chunks_collection_id_check validated (vectors-068:
            // (NULLIF(collection,'') IS NULL) = (collection_id IS NULL); db/rdr229/p31-checks.tsv row 18), and P3.7's rename runs only latched. A later
            // writer that leaves a NULL id beside a non-empty name would reopen a sensitivity miss.
            boolean sensitive = !ChunkSensitivity.sensitiveChashes(ctx, tenant, collection, List.of(chash)).isEmpty();
            // The lookup is a second statement: an owner flagged after the read is seen here. Under exclude that
            // chunk is a miss too, so the text is never returned with sensitive=true (the F2 rule for search and get).
            if (excludeSensitive && sensitive) return null;
            m.put("sensitive", sensitive);
            return m;
        });
    }

    /**
     * Resolve a chash globally (across all collections), with optional tie-break.
     *
     * <p>RDR-191 (nexus-o8dil.48): PRE-unification this executed a {@code UNION
     * ALL} across the three dim tables, wrapped as a derived table so the outer
     * {@code ORDER BY} could reference expressions (PostgreSQL rejects
     * expressions in a bare UNION's {@code ORDER BY}). Now that {@code
     * chunks_384/768/1024} are one physical {@code nexus.chunks}
     * (vectors-004-unify-chunks.xml), the UNION and its derived-table wrapper
     * are both gone — a single SELECT with the same {@code ORDER BY} against
     * the real table replaces them, since a plain (non-UNION) SELECT has no
     * such restriction. The row set this returns is unchanged: a chash can
     * still legitimately match multiple rows (one per collection that shares
     * it, dim-homogeneous or not), so the same tie-break ordering (preferred
     * collection first, then newest {@code created_at}, then collection name
     * for determinism) still applies. Takes the winning row, then looks up
     * {@code doc_id} from {@code catalog_document_chunks}.
     *
     * <p>RLS auto-scopes to the caller's tenant via {@code TenantScope.withTenant}.
     *
     * @param tenant            tenant identifier
     * @param chash             64-hex chash (the full digest, RDR-180)
     * @param preferCollection  preferred collection name (may be null)
     * @return {@code {chash, chunk_hash, physical_collection, doc_id, chunk_text,
     *         metadata}} or {@code null} on miss
     */
    public Map<String, Object> resolveChash(String tenant, String chash, String preferCollection) {
        return resolveChash(tenant, chash, preferCollection, false);
    }

    /**
     * {@link #resolveChash(String, String, String)} under RDR-243's {@code sensitivity} (nexus-rfvyy.7.4): the result
     * carries {@code sensitive} (any LIVE owner of the winning chunk is sensitive), and with {@code excludeSensitive}
     * the candidate rows are those with a live owner and no live sensitive owner, so the tie-break picks among them and
     * a chash held only by sensitive or ownerless chunks is a miss ({@code null}).
     */
    public Map<String, Object> resolveChash(String tenant, String chash, String preferCollection,
                                            boolean excludeSensitive) {
        return tenantScope.withTenant(tenant, ctx -> {
            // prefer_collection is a bind parameter via the typed .eq(pref) predicate below.
            String pref = preferCollection != null ? preferCollection : "";

            Field<String> chunkColl = CollectionIdReads.chunksLabel(gate3);
            var row = ctx.select(chunkColl, CHUNKS.CHUNK_TEXT, CHUNKS.METADATA, CHUNKS.CREATED_AT)
                          .from(CHUNKS)
                          .where(CHUNKS_CHASH_HEX.eq(chash)
                              .and(excludeSensitive
                                  ? ChunkSensitivity.servableUnderExcludeById(CHUNKS.TENANT_ID, CHUNKS.COLLECTION_ID, CHUNKS.CHASH)
                                  : DSL.trueCondition()))
                          // Third key `collection ASC` matches the canonical _sort_key
                          // (preferred, newest created_at, deterministic name) so a chash in two
                          // collections with equal created_at resolves stably (njrcn.4 review).
                          .orderBy(CollectionIdReads.chunksIs(gate3, tenant, pref).desc(), CHUNKS.CREATED_AT.desc(), chunkColl.asc())
                          .limit(1)
                          .fetchOne();
            if (row == null) return null;

            String colVal      = row.value1();
            String textVal     = row.value2();
            org.jooq.JSONB metaVal = row.value3();

            // Lookup doc_id from catalog_document_chunks. ORDER BY doc_id for a
            // deterministic winner when a chash is referenced by multiple docs (dedup).
            //
            // nexus-mqd6t (review H1 / critique C3): the FIFTH sibling of the
            // docsForChashes class, and the same user-visible shape — without
            // liveParentDoc this attributes chunk content to a document the
            // user DELETED. Worse than the plain read case: a chash shared by a
            // live and a tombstoned doc has no live-preference in `ORDER BY
            // doc_id ASC`, so the dead doc could win the tie outright.
            String docId = "";
            var docRow = ctx.select(CATALOG_DOCUMENT_CHUNKS.DOC_ID).from(CATALOG_DOCUMENT_CHUNKS)
                            .where(CHK_CHASH_HEX.eq(chash).and(liveParentDoc(ctx, tenant)))
                            .orderBy(CATALOG_DOCUMENT_CHUNKS.DOC_ID.asc()).limit(1).fetchOne();
            if (docRow != null) docId = docRow.value1();

            Map<String, Object> m = new LinkedHashMap<>();
            m.put("chash",               chash);
            m.put("chunk_hash",          chash);
            m.put("physical_collection", colVal);
            m.put("doc_id",              docId);
            m.put("chunk_text",          textVal);
            m.put("metadata",            metaVal != null ? parseMetaJson(metaVal.data()) : Map.of());
            dev.nexus.service.vectors.PgVectorRepository.runBeforeSensitiveLookupHook();
            boolean sensitive = !ChunkSensitivity.sensitiveChashes(ctx, tenant, colVal, List.of(chash)).isEmpty();  // the label, as in resolveSpan
            // The lookup is a second statement: an owner flagged after the read is seen here. Under exclude that
            // chunk is a miss too, so the text is never returned with sensitive=true (the F2 rule for search and get).
            if (excludeSensitive && sensitive) return null;
            m.put("sensitive", sensitive);
            return m;
        });
    }

    /** Build a span-resolution result map from chunk row values. */
    private static Map<String, Object> chunkRow(String chash, String chunkText,
                                                  org.jooq.JSONB metadata) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("chunk_text",  chunkText);
        m.put("metadata",    metadata != null ? parseMetaJson(metadata.data()) : Map.of());
        m.put("chunk_hash",  chash);
        return m;
    }

    /** Parse a JSON metadata string into a Map. Returns empty map on null/error. */
    private static Map<String, Object> parseMetaJson(String json) {
        if (json == null || json.isBlank()) return Map.of();
        try {
            return MAPPER.readValue(json, MAP_TYPE);
        } catch (Exception e) {
            return Map.of();
        }
    }

    // ══════════════════════════════════════════════════════════════════════════
    // COLLECTIONS
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * A register call's {@code embedding_model} disagrees with the value the
     * profile (or, for an existing row, the row itself) says is authoritative
     * (RDR-204 Technical Design step 2, bead nexus-ft04v.8).
     *
     * <p>Mapped to HTTP 422 by {@code CatalogHandler}: the request is
     * well-formed, but this install's collection authority says otherwise.
     * The message names the authoritative value — asserted verbatim by
     * tests, not just the status code (bead ACCEPTANCE).
     */
    public static final class EmbeddingProfileConflictException extends RuntimeException {
        /** RDR-229 P3.1 (nexus-p2m1x.17): the typed wire {@code reason}, or null when the refusal has none yet. */
        private final String reason;
        public EmbeddingProfileConflictException(String message) { this(null, message); }
        public EmbeddingProfileConflictException(String reason, String message) { super(message); this.reason = reason; }
        public String reason() { return reason; }
    }

    /**
     * Upsert a collection.
     *
     * <p>RDR-204 Phase 1 (bead nexus-ft04v.8) — a NEW registration (no
     * existing row for {@code (tenant, name)}) takes its {@code
     * embedding_model} from the tenant's current {@code
     * nexus.embedding_profile} row for the request's {@code content_type}
     * (Technical Design step 2): a request naming no model gets the
     * profile's model; a request naming the SAME model is accepted; a
     * request naming a DIFFERENT model is refused with {@link
     * EmbeddingProfileConflictException} carrying the profile's value. When
     * no profile row exists for the request's content type (blank/absent
     * {@code content_type}, or a handler wired with no {@link
     * dev.nexus.service.vectors.EmbedderRouter} — see {@code
     * CatalogHandler}'s 1-arg constructor — so nothing ever seeded one),
     * the request's own {@code embedding_model} is used exactly as sent,
     * matching this method's pre-RDR-204 behaviour; its {@code dimension}
     * is looked up from {@code nexus.embedding_models} when that model is
     * known there, else left {@code NULL}.
     *
     * <p>An EXISTING row is never re-pointed by the profile (Technical
     * Design 1a): {@code embedding_model}, {@code dimension} and {@code
     * lifecycle_state} are omitted from the {@code ON CONFLICT DO UPDATE}
     * SET list entirely, so a re-registration of an existing name leaves
     * all three exactly as they were written the first time — the row
     * records the model its vectors were actually embedded with. A
     * register call naming a DIFFERENT model than the existing row's own is
     * refused the same way, naming the ROW's value as authoritative instead
     * of the profile's.
     *
     * <p>An existing row's {@code owner_id} is kept too (nexus-7tys2): the client
     * sends the owner segment of the collection's NAME on every first write in a
     * process, and letting that replace an owner somebody registered turned a
     * real owner into a slug. Only a row whose {@code owner_id} is its own tenant id
     * (the placeholder hygiene-002-1 branch D stamps) takes the incoming value.
     *
     * <p>That SET arm is not the last word for a {@code code}/{@code docs}/{@code rdr}
     * collection (nexus-6pbwx, {@code catalog-044-collection-owner-from-documents.xml}):
     * a BEFORE trigger on {@code catalog_collections} replaces an owner that is not
     * tumbler-shaped (since catalog-051 a curator owner stands) with the owner segment of the collection's
     * live documents, and an AFTER trigger on {@code catalog_documents} does the same when
     * a document lands. So the value this method returns for such a collection can differ
     * from the one written here; a knowledge collection is never touched.
     *
     * <p>A NEW row's {@code lifecycle_state} is the request's {@code lifecycle_state} when it carries one
     * ({@code live}, {@code quarantine}, {@code dormant} or {@code disputed}; anything else is refused with an
     * {@link IllegalArgumentException}, a 400), else {@code live} (RDR-229 P2.5, nexus-p2m1x.10). The name and
     * {@code content_type} are no longer read for it: a caller that registers a quarantine collection knows it is
     * quarantining and says so, and a {@code quarantine-} label is just a label. (Before, either one starting with
     * {@code quarantine-} made the row {@code quarantine}; the ETL import keeps that rule as its fallback, see
     * {@link CollectionRegistration#lifecycleStateForImport}.) An existing row's state is never re-pointed.
     *
     * <p>A NEW row with a blank or absent {@code model_version} is refused ({@link IllegalArgumentException},
     * a 400) and nothing is written (D1, Sam 2026-11-20). An existing row's version is never re-pointed, so a
     * re-registration or a revive that sends none still succeeds; a sent version round-trips exactly as sent.
     */
    public void upsertCollection(String tenant, Map<String, Object> coll) {
        upsertCollection(tenant, coll, false);
    }

    /**
     * {@link #upsertCollection(String, Map)} for the CLIENT route ({@code clientRoute} true, set only by
     * {@code CatalogHandler}): it registers {@code live} collections only, and a NEW row may not take a
     * {@code quarantine-} name (linda 2026-11-20). Engine-internal callers use the two-argument form.
     */
    public void upsertCollection(String tenant, Map<String, Object> coll, boolean clientRoute) {
        CollectionMint.refuseSuppliedId(coll);
        if (s(coll, "name") == null || s(coll, "name").isBlank()) {
            // RDR-229 P3.8: no name, the engine mints it (CollectionMint).
            mintCollection(tenant, coll, clientRoute);
            return;
        }
        String[] tuple = new String[5];
        try {
            upsertCollectionTxn(tenant, coll, clientRoute, tuple);
        } finally {
            // Post-commit (nexus-afkjy): the SET arm may have changed content_type, owner or tombstone, which a cached KNOWN entry
            // would hide until restart. In a finally (row 15 addendum): a COMMIT seen as an exception may have been applied.
            CollectionRegistry.evict(tenant, s(coll, "name"));
        }
    }

    /**
     * The registry row an upsert of {@code name} finds: the live row of the label, else the newest tombstone while the name key still stands (the revive
     * arm re-registers it), as (embedding model, owner id, model version, lifecycle state, superseded_by_id, content type); {@code null} for no row. A row is a tombstone when its
     * {@code superseded_by_id} is set (RDR-229 P4.0 stage B: the text column {@code superseded_by} is not read).
     */
    static org.jooq.Record6<String, String, String, String, Long, String> existingRegistration(DSLContext ctx, String tenant, String name) {
        var found = ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.OWNER_ID,
                        CATALOG_COLLECTIONS.MODEL_VERSION, CATALOG_COLLECTIONS.LIFECYCLE_STATE,
                        CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.CONTENT_TYPE)
                .from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
                .and(CATALOG_COLLECTIONS.NAME.eq(name))
                .orderBy(CollectionIdReads.liveFirst()).limit(1)   // the live row of the label, else the newest tombstone
                .fetchOne();
        // Once the name key is gone (RDR-229 P4.1 step 5) a label that only a tombstone holds is no row to re-register: the upsert writes a new live row of the
        // model and dimension the request asks for (resolveNewRowModel), not an insert that keeps the tombstone's model and a NULL dimension. Whether a tombstone
        // that still has content lets it is LabelReuseGuard's, asked by the caller (upsertCollectionTxn) with the request in hand.
        if (found != null && found.value5() != null && !CollectionMint.nameKeyExists(ctx)) {
            return null;
        }
        return found;
    }

    private void upsertCollectionTxn(String tenant, Map<String, Object> coll, boolean clientRoute, String[] tuple) {
        CollectionMint.refusingRace(tenantScope, tenant, () -> tenantScope.withTenant(tenant, ctx -> {
            String name           = s(coll, "name");
            // RDR-229 P3.6: the two clauses the database itself enforces (a NUL, a lone surrogate) stand BEFORE the
            // first read, because a NUL bound into the lookup below is a database error and not a 400. Every other
            // clause waits for the new-row branch, so an existing row that breaks the rule still re-registers.
            // Engine-internal callers (the minter, the movers) use the two-argument form and are not subject to it.
            if (clientRoute) {
                CollectionLabel.requireStorable(name);
            }
            // Raw, nullable/blank — used to key the profile lookup; nne() below still fills the written
            // CONTENT_TYPE column with "" as before when absent.
            String contentType    = s(coll, "content_type");
            String requestedModel = s(coll, "embedding_model");

            // RDR-204 Phase 1 (Sam's decision): the legacy no-content_type
            // registration contract is retired. hygiene-002-1's non-empty CHECK on
            // content_type means every registration must carry one explicitly now
            // (this method never silently defaults it) -- and the DO UPDATE arm
            // below writes CONTENT_TYPE from this exact value even on a conflict,
            // so an omitted one would 23514 there too, on an EXISTING row. Refuse
            // loud, naming the missing field, before either branch runs -- the
            // same 422 contract as the embedding_model conflict below, not a
            // 23514 surfacing as an opaque 409/500.
            if (contentType == null || contentType.isBlank()) {
                throw new EmbeddingProfileConflictException(
                    "registering collection '" + name + "' requires content_type; none was supplied");
            }

            // RDR-229 P2.5: an explicit lifecycle_state is honoured (validated even when the row exists, so a
            // bad value is a 400 whichever branch would have run); none means live.
            String requestedState = CollectionRegistration.explicitLifecycleState(coll);
            if (clientRoute) {
                CollectionRegistration.requireClientState(requestedState, name);
            }

            var existingRow = existingRegistration(ctx, tenant, name);

            String  effectiveModel;
            Integer effectiveDimension = null;
            String  lifecycleState     = null;
            // D1 (Sam 2026-11-20): only a NEW row binds its model_version (an existing row's is never re-pointed),
            // so only the new-row branch below refuses a blank one.
            String  modelVersion       = nne(s(coll, "model_version"));

            if (existingRow != null) {
                String existingModel = existingRow.value1();
                // nexus-7tys2: the SET arm below keeps this owner_id; say so when the
                // caller sent a different one (a name-derived segment, in practice).
                // nexus-6pbwx: for code/docs/rdr the catalog-044 triggers may then replace
                // the kept value with the documents' owner segment; this line reports the
                // SET arm's decision only.
                String existingOwner = existingRow.value2();
                String incomingOwner = s(coll, "owner_id");
                if (existingOwner != null && !existingOwner.isEmpty()
                        && !existingOwner.equals(tenant) && !existingOwner.equals(incomingOwner)) {
                    log.debug("event=collection_upsert_owner_kept tenant={} name={} kept={} ignored={}",
                              tenant, name, existingOwner, incomingOwner);
                }
                if (requestedModel != null && !requestedModel.isBlank()
                        && !requestedModel.equals(existingModel)) {
                    throw new EmbeddingProfileConflictException(
                        "collection '" + name + "' is already registered with embedding_model '"
                        + existingModel + "'; refusing to change it to '" + requestedModel + "'");
                }
                // Discarded on conflict (EMBEDDING_MODEL is not in the SET list below) —
                // bound only because the INSERT's VALUES list requires a value.
                effectiveModel = nne(existingModel);
                // The SET arm below revives a superseded row and may rewrite its content_type and a placeholder owner, so the
                // row ends up on the tuple computed here: a live one another collection holds is refused naming both, in both
                // index states, as it is for a new row. A no-op re-registration of a live row is not checked.
                String postOwner = existingOwner != null && existingOwner.equals(tenant) ? nne(incomingOwner) : nne(existingOwner);
                if (existingRow.value5() != null || !contentType.equals(existingRow.value6()) || !postOwner.equals(nne(existingOwner))) {
                    CollectionMint.remember(tuple, name, contentType, postOwner, effectiveModel, nne(existingRow.value3()));
                    CollectionMint.refuseHeldTuple(ctx, tenant, name, contentType, postOwner, effectiveModel,
                        nne(existingRow.value3()), nne(existingRow.value4()), "", gate3);
                }
                // RDR-204 nexus-ft04v.4/.5: lifecycle_state carries a NOT NULL constraint
                // (hygiene-002) that PostgreSQL enforces on the VALUES tuple of an
                // INSERT ... ON CONFLICT DO UPDATE BEFORE it resolves the conflict — a
                // NULL here 23502s even though this branch always takes the conflict
                // path and LIFECYCLE_STATE is (deliberately) absent from the SET list
                // below. Any valid enum value is correct: it is discarded on conflict
                // exactly like effectiveModel above.
                lifecycleState = "live";
            } else {
                var newRowModel = CollectionMint.requireReusableTupleFirst(ctx, tenant, coll, contentType, requestedModel, requestedState, gate3);   // ask p41-label-reuse-scope: the guard, tuple lock first, refused before the new row's own checks; a tombstone registration is exempt
                if (clientRoute) {
                    CollectionRegistration.requireClientNameNotQuarantine(name);
                    // RDR-229 P3.6: the label rule, on a NEW user-supplied label only (an existing row re-registers
                    // whatever its label, so a row the engine minted, or an old install's, keeps re-registering). An
                    // absent name is another refusal's.
                    if (name != null) {
                        CollectionLabel.validateUserLabel(name);
                    }
                }
                modelVersion = CollectionRegistration.requiredModelVersion(coll);
                CollectionRegistration.requireNameAgreesWithState(name, requestedState != null ? requestedState : "live");
                // The profile/model/dimension rule is shared with the minting registration (CollectionRegistration).
                var newModel = newRowModel.get();   // read once, before the guard when it could be locked on
                effectiveModel     = newModel.model();
                effectiveDimension = newModel.dimension();
                lifecycleState = requestedState != null ? requestedState : "live";
                CollectionMint.remember(tuple, name, contentType, nne(s(coll, "owner_id")), effectiveModel, modelVersion);
                CollectionMint.refuseHeldTuple(ctx, tenant, name, contentType, nne(s(coll, "owner_id")), effectiveModel, modelVersion, lifecycleState, nne(s(coll, "superseded_by")), gate3);
            }

            // nexus-xtmtf: superseded_at / created_at are timestamptz NULL columns after
            // catalog-002-1-temporal-typing (RDR-156 P0.2). Parse the ISO-8601-or-empty
            // strings to OffsetDateTime in Java (blank -> NULL) and bind the generated
            // typed fields — no ?::timestamptz cast, no raw SQL.
            // RDR-229 P4.1 A3a: once the registry is id-only (RegistryIdOnly) neither the INSERT nor the revive arm names superseded_by; before it
            // both write the text and the id, as ever. The ON CONFLICT arbiter below is not this switch's (CollectionIdReads.liveLabelConflict).
            final boolean idOnly = RegistryIdOnly.now(ctx);
            var vals = new java.util.ArrayList<Object>(java.util.Arrays.asList(tenant, name, nne(contentType),
                nne(s(coll, "owner_id")), effectiveModel, modelVersion, nne(s(coll, "display_name"))));
            // RDR-229 P3.1: inserted live; a tombstone is stamped below (name and successor id together).
            if (!idOnly) vals.add("");
            // hygiene-001 (nexus-tk070.p6a follow-on): created_at is NOT NULL now — the client never sends it (nexus-1wjmq class), so
            // stamp "now" on insert rather than binding NULL (mirrors createdAtOrNow's existing catalog_links fix, nexus-4j80w).
            vals.addAll(java.util.Arrays.asList(tsOrNull(s(coll, "superseded_at")), createdAtOrNow(s(coll, "created_at")),
                effectiveDimension, lifecycleState));
            // The column list is written in the statement, in the order of vals (the two lists differ by superseded_by alone), so that
            // CollectionLifecycleWritersPinTest sees LIFECYCLE_STATE in this statement.
            var revive = ctx.insertInto(CATALOG_COLLECTIONS, idOnly
                    ? List.<Field<?>>of(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                        CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                        CATALOG_COLLECTIONS.DISPLAY_NAME, CATALOG_COLLECTIONS.SUPERSEDED_AT, CATALOG_COLLECTIONS.CREATED_AT,
                        CATALOG_COLLECTIONS.DIMENSION, CATALOG_COLLECTIONS.LIFECYCLE_STATE)
                    : List.<Field<?>>of(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                        CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                        CATALOG_COLLECTIONS.DISPLAY_NAME, CATALOG_COLLECTIONS.SUPERSEDED_BY, CATALOG_COLLECTIONS.SUPERSEDED_AT,
                        CATALOG_COLLECTIONS.CREATED_AT, CATALOG_COLLECTIONS.DIMENSION, CATALOG_COLLECTIONS.LIFECYCLE_STATE))
               .values(vals)
               // RDR-229 G15: the live-label key; a label held only by a tombstone is no conflict once the name key is gone (new live row).
               .onConflict(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME).where(CollectionIdReads.liveLabelConflict())
               .doUpdate()
               .set(CATALOG_COLLECTIONS.CONTENT_TYPE,         DSL.excluded(CATALOG_COLLECTIONS.CONTENT_TYPE))
               // nexus-7tys2: a registered owner_id is never replaced by a later
               // registration. The client registers a collection before its first
               // chunk write in every process (ensure_collection_registered) and sends
               // the owner segment it parses out of the NAME -- a slug, not an owner.
               // The engine does not parse names (RDR-204), so it cannot tell that
               // value from a deliberate one; a value already on the row is the one
               // somebody registered, and it stands. The one exception is the
               // placeholder itself: hygiene-002-1 branch D stamps a row it cannot
               // classify with owner_id = the row's own tenant_id (the fingerprint
               // hygiene-004 keys on), and a re-registration still repairs that.
               // Keyed on the value, not on lifecycle_state: branches A and C mark
               // rows 'disputed' while they hold a real name segment, and 'disputed'
               // never clears, so keying on it left those rows last-writer-wins.
               // rename writes its own owner through its own upsert.
               .set(CATALOG_COLLECTIONS.OWNER_ID,
                    DSL.when(CATALOG_COLLECTIONS.OWNER_ID.eq(CATALOG_COLLECTIONS.TENANT_ID),
                             DSL.excluded(CATALOG_COLLECTIONS.OWNER_ID))
                       .otherwise(CATALOG_COLLECTIONS.OWNER_ID))
               // RDR-204 1a: embedding_model/model_version/dimension/lifecycle_state are
               // deliberately ABSENT from this SET list — an existing row is never
               // re-pointed by the profile (or by a same-name re-registration naming its
               // own model or version). The VALUES bound above for those four columns
               // are used only on a genuine INSERT; a conflict discards them entirely.
               // model_version joined the pinned set on 2026-09-09 (substantive critique
               // of the nexus-uxd2a landing): hygiene-005's GC functions copy a
               // quarantine sibling's model_version from the origin's row, and that copy
               // is only ever right if the origin's own value cannot move underneath it.
               // nexus-l52ms ship-blocker fixup: display_name is a durable marker
               // some callers stamp once (nexus.corpus.KNOWLEDGE_CORPUS_OPT_IN_MARKER,
               // the --corpus knowledge opt-in) but EVERY generic re-registration of
               // the same collection (a T3 chunk write's
               // ensure_collection_registered(kwargs=None), indexer.py's Phase-4
               // migration cascade's direct register_collection call, ...) sends NO
               // display_name at all -- "" on the wire, same as a genuine INSERT's
               // default. Unconditionally writing EXCLUDED.display_name here made the
               // very next ordinary write from ANY other code path silently wipe a
               // real marker back to "" (a fresh-process reindex with no in-process
               // registration cache reaches this path for real every time). A BLANK
               // incoming value now never clobbers an existing non-blank one; a
               // caller that DOES send a real value (the deliberate opt-in writer
               // re-asserting the marker on an already-registered row -- the
               // "re-run nx index repo --corpus knowledge once" backfill remedy for a
               // repo that opted in before this fix existed) still updates it. This is
               // NOT blanket exclusion like embedding_model/model_version/dimension/
               // lifecycle_state above -- there is no legitimate caller today that
               // needs to REVERT a display_name to blank, so "blank never wins" loses
               // nothing a real caller wants.
               .set(CATALOG_COLLECTIONS.DISPLAY_NAME,
                    DSL.when(DSL.excluded(CATALOG_COLLECTIONS.DISPLAY_NAME).ne(""),
                             DSL.excluded(CATALOG_COLLECTIONS.DISPLAY_NAME))
                       .otherwise(CATALOG_COLLECTIONS.DISPLAY_NAME))
               // nexus-cecqy: an explicit registration REVIVES a tombstone. Since a rename
               // now retires the old name instead of deleting it, re-creating a collection
               // under that name would otherwise land on a row still marked superseded —
               // and superseded rows are excluded from collectionForTuple, so the live
               // collection would be unreachable as a write target while `nx catalog
               // doctor --collections-drift` stayed quiet (it deliberately permits a
               // superseded row to be absent from T3). /collections/upsert is the caller
               // asserting "this collection exists and is current"; a caller that wants it
               // retired says so via /collections/supersede.
               .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, DSL.castNull(Long.class))
               .set(CATALOG_COLLECTIONS.SUPERSEDED_AT, (java.time.OffsetDateTime) null);
            if (!idOnly) {
                revive = revive.set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "");
            }
            var inserted = revive
               .returningResult(ROW_INSERTED)
               .fetch();
            // A fresh row that the request named as a tombstone (an ETL or migration registration); an existing row
            // was revived by the arm above, as before.
            String requestedSupersededBy = nne(s(coll, "superseded_by"));
            boolean fresh = Boolean.TRUE.equals(inserted.get(0).value1());
            // linda 2026-11-23, addendum 8, and folio's review (SB3): a label a collection was renamed away from is reserved until P4.1. Checked AFTER
            // the INSERT, in every branch (live, revived, new), on a new statement snapshot: a rename-away that landed between the read above and the
            // INSERT turns it into a fresh registration, and the row's own id is then visible to the check. The exception rolls the INSERT back.
            LabelReserved.requireFree(ctx, tenant, name);
            if (fresh && requestedSupersededBy.isEmpty()) {
                LabelReuseGuard.requireReusable(ctx, tenant, name, gate3);   // ask p41-label-reuse-scope: a live row retired with content since the read above is seen here
            }
            if (!requestedSupersededBy.isEmpty() && fresh) {
                CollectionTombstones.stampTombstone(ctx, tenant, name, requestedSupersededBy);
            }
            // RDR-229 P3.1: a new row is the successor the tombstones that name it were waiting for.
            if (fresh) {
                CollectionTombstones.repointTombstonesNaming(ctx, tenant, List.of(name));
            }
            return null;
        }), CollectionMint.recheckOf(tenant, tuple, gate3));
    }

    /**
     * RDR-229 P3.8 (nexus-p2m1x.28): register a collection by its attributes alone; the engine mints its
     * {@code collection_id} and its label {@code "c" + id}, or answers the live row the tuple already has. The rules
     * are {@link CollectionMint#mint}'s.
     */
    public Map<String, Object> mintCollection(String tenant, Map<String, Object> coll, boolean clientRoute) {
        return CollectionMint.refusingRace(tenantScope, tenant,
            () -> tenantScope.withTenant(tenant, ctx -> CollectionMint.mint(ctx, tenant, coll, clientRoute, gate3)), null);
    }

    /**
     * Get a collection by name. Returns null if not found.
     *
     * <p>Carries {@code aspects_enabled} (RDR bead nexus-l46pu, follow-up to
     * nexus-kk4ut) since this is exactly the caller-facing single-row read
     * the client's opt-in decision consults; see {@link #collRowWithAspects}.
     * {@link #collectionForTuple} is a routing lookup, not a caller-facing
     * row read: {@link #collRow}'s 9 keys plus {@code lifecycle_state} (10, RDR-229 P2.5).
     */
    public Map<String, Object> getCollection(String tenant, String name) {
        return collectionRow(tenant, CATALOG_COLLECTIONS.NAME.eq(name));
    }

    /**
     * {@link #getCollection} of the registry row {@code id}, retired or not (RDR-229 P4.1 A5): a caller that holds the id (a re-embed job's source) must
     * not resolve its label, which a new live row can bear once step 5 lets a registration reuse it. Null when no row has the id.
     */
    public Map<String, Object> getCollectionById(String tenant, long id) {
        return collectionRow(tenant, CATALOG_COLLECTIONS.COLLECTION_ID.eq(id));
    }

    private Map<String, Object> collectionRow(String tenant, Condition match) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                               CATALOG_COLLECTIONS.DISPLAY_NAME,
                               CollectionIdReads.successor(gate3), F_COL_SUPAT, F_COL_CRTAT,
                               CATALOG_COLLECTIONS.ASPECTS_ENABLED, CATALOG_COLLECTIONS.COLLECTION_ID,
                               CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                       .from(CATALOG_COLLECTIONS).where(match)
                       .orderBy(CollectionIdReads.liveFirst()).limit(1).fetchOne();
            return r != null ? collRowWithAspects(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(),
                                        r.value6(), r.value7(), r.value8(), r.value9(), r.value10(),
                                        r.value11(), r.value12()) : null;
        });
    }

    /**
     * RDR-204 Phase 2 (bead nexus-ft04v.33, engine half): the calling tenant's
     * {@code nexus.embedding_profile} rows — one per content type the engine
     * has profiled for it — as the read surface the Phase 3 client accessor
     * and the {@code nx doctor} profile row consume. READ-ONLY: the engine is
     * the only writer of the profile (Technical Design 1a); this method never
     * seeds, so an unprofiled tenant gets an EMPTY list, never a default —
     * a reader that invents a model reintroduces the GH #667 class.
     *
     * <p>RLS scopes the read to {@code tenant} through the {@code
     * nexus.tenant} GUC that {@link TenantScope#withTenant} stamps; the
     * explicit {@code TENANT_ID} predicate is belt-and-braces, not the
     * isolation mechanism. Ordered by content type so the wire shape is
     * deterministic.
     *
     * @return rows of {@code content_type}, {@code embedding_model},
     *         {@code dimension}; empty when the tenant has no profile yet
     */
    public List<Map<String, Object>> embeddingProfile(String tenant) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(EMBEDDING_PROFILE.CONTENT_TYPE, EMBEDDING_PROFILE.EMBEDDING_MODEL,
                       EMBEDDING_PROFILE.DIMENSION)
               .from(EMBEDDING_PROFILE)
               .where(EMBEDDING_PROFILE.TENANT_ID.eq(tenant))
               .orderBy(EMBEDDING_PROFILE.CONTENT_TYPE)
               .fetch()
               .map(r -> {
                   Map<String, Object> row = new LinkedHashMap<>();
                   row.put("content_type", r.value1());
                   row.put("embedding_model", r.value2());
                   row.put("dimension", r.value3());
                   return row;
               })
        );
    }

    /** The closed {@code catalog_collections.lifecycle_state} vocabulary (hygiene-002's CHECK). */
    public static final java.util.Set<String> LIFECYCLE_STATES =
        java.util.Set.of("live", "quarantine", "dormant", "disputed");

    /** The one non-state value a {@code lifecycle_state} list filter accepts: every row, no filter. */
    public static final String LIFECYCLE_FILTER_ALL = "all";

    /**
     * Normalise a raw {@code lifecycle_state} query value into a list filter (nexus-bc7ps).
     *
     * <p>{@code null}/blank and {@value #LIFECYCLE_FILTER_ALL} → {@code null}, meaning no
     * filter (every state, the inventory view and the default); a value in {@link
     * #LIFECYCLE_STATES} → itself, an exact match. Anything else is refused: an unknown state
     * would otherwise be an exact match against nothing and come back as a silently empty
     * list, which is how a typo reads as "no quarantine rows".
     *
     * <p>The default is deliberately the FULL inventory, not live-only (Sam, 2026-09-16,
     * after the client census): 35 client sites are inventory, doctor, gc, backfill or export
     * consumers that go silently blind under a hidden default, two of them into a wrong
     * delete; the 12 routing consumers that must never see a {@code quarantine-<name>} row
     * ask for {@code live} explicitly, and a missed one fails loud in a parser.
     *
     * @throws IllegalArgumentException naming the accepted set, for the handlers to map to 400
     */
    public static String normalizeLifecycleFilter(String raw) {
        if (raw == null || raw.isBlank() || LIFECYCLE_FILTER_ALL.equals(raw)) return null;
        if (LIFECYCLE_STATES.contains(raw)) return raw;
        throw new IllegalArgumentException(
            "lifecycle_state must be one of " + new java.util.TreeSet<>(LIFECYCLE_STATES)
            + " or '" + LIFECYCLE_FILTER_ALL + "', got '" + raw + "'");
    }

    /** List all collections. Delegates to {@link #listCollections(String, String, String)}
     *  with no filters — byte-for-byte the pre-P2.4 unfiltered result. */
    public List<Map<String, Object>> listCollections(String tenant) {
        return listCollections(tenant, null, null);
    }

    /**
     * List collections, optionally filtered by {@code content_type} and/or
     * {@code lifecycle_state} (RDR-204 Phase 2, bead nexus-ft04v.24).
     *
     * <p>A {@code null} or blank filter argument is a no-op; calling with both {@code null}
     * reproduces {@link #listCollections(String)}'s unfiltered result exactly — same rows,
     * same order, same shape. nexus-bc7ps: a quarantine collection is registered here as a
     * first-class row under a name ({@code quarantine-<name>}) that no client parser
     * accepts, so a ROUTING consumer (one that parses names) passes {@code live} and gets
     * an exact match; the default stays the full inventory for doctor, gc and backfill
     * callers. Handlers validate the raw query value through {@link
     * #normalizeLifecycleFilter} before reaching here; this method does not validate.
     *
     * <p>Each row also now carries {@code dimension} and {@code lifecycle_state} —
     * columns that did not exist when {@link #collRow} was first written — via
     * {@link #collRowWithLifecycle}, which also carries {@code aspects_enabled}
     * (RDR bead nexus-l46pu). {@link #collectionForTuple} is NOT touched by
     * either bead; it carries {@link #collRow}'s 9 keys plus {@code lifecycle_state}
     * (11, RDR-229 P2.5); {@link
     * #getCollection} carries {@code aspects_enabled} too (see its own javadoc)
     * but not {@code dimension}/{@code lifecycle_state}.
     *
     * @param contentType    exact-match filter on {@code catalog_collections.content_type},
     *                       or {@code null}/blank for no filter
     * @param lifecycleState exact-match filter on {@code catalog_collections.lifecycle_state}
     *                       (one of {@code live}/{@code quarantine}/{@code dormant}/
     *                       {@code disputed}), or {@code null}/blank for no filter
     */
    public List<Map<String, Object>> listCollections(String tenant, String contentType, String lifecycleState) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition cond = DSL.noCondition();
            if (contentType != null && !contentType.isBlank()) {
                cond = cond.and(CATALOG_COLLECTIONS.CONTENT_TYPE.eq(contentType));
            }
            if (lifecycleState != null && !lifecycleState.isBlank()) {
                cond = cond.and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq(lifecycleState));
            }
            // nexus-4w07i: 'live' is the routing view here as on /v1/vectors/stats,
            // so a rename tombstone (superseded_by set, lifecycle still 'live') is
            // left out of it on both routes. The unfiltered inventory keeps it.
            if ("live".equals(lifecycleState)) {
                cond = cond.and(CatalogIdOnly.live());
            }
            return ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                           CATALOG_COLLECTIONS.DISPLAY_NAME,
                           CollectionIdReads.successor(gate3), F_COL_SUPAT, F_COL_CRTAT,
                           CATALOG_COLLECTIONS.DIMENSION, CATALOG_COLLECTIONS.LIFECYCLE_STATE, CATALOG_COLLECTIONS.ASPECTS_ENABLED,
                           CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                       .from(CATALOG_COLLECTIONS).where(cond).orderBy(CATALOG_COLLECTIONS.NAME).fetch()
                       .map(r -> collRowWithLifecycle(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(),
                                                       r.value6(), r.value7(), r.value8(), r.value9(),
                                                       r.value10(), r.value11(), r.value12(), r.value13(), r.value14()));
        });
    }

    /**
     * Atomically delete a collection and ALL its derived in-Postgres state in ONE
     * tenant-scoped transaction (RDR-164 P2). Replaces the SQLite-era client-side
     * {@code purge_collection_cascade} fan-out for the service path: the explicit
     * ordered DELETE removes every lifecycle table's rows in dependency order, with
     * the {@code catalog_collections} registry row LAST so the {@code ON DELETE
     * RESTRICT} child FKs (fk-002 / fk-003) act as a safety net rather than a blocker.
     *
     * <p>Order (children → registry): chunks → chash_index → topic_assignments →
     * topics → taxonomy_centroids → document_aspects → document_highlights →
     * catalog_documents (fk-001 cascades any doc-rooted
     * aspect/highlight/manifest remainder) → catalog_collections. (RDR-191,
     * nexus-o8dil.48: {@code chunks_384/768/1024} and {@code
     * taxonomy_centroids_384/768/1024} are unified into single {@code nexus.chunks}
     * / {@code nexus.taxonomy_centroids} tables — one DELETE each, not three.)
     *
     * <p>This is where RDR-164 closes <strong>nexus-tquoj</strong> (the client cascade
     * never purged the aspect queue; the explicit DELETE here caught its doc-less {@code doc_id=''}
     * rows, which the fk-001 document cascade cannot reach; the queue table is retired, nexus-hbnml)
     * and the service-mode <strong>nexus-cugrk</strong> centroid leak ({@code
     * taxonomy_centroids} has no FK to {@code topics}, CA-6 — purged by explicit
     * {@code DELETE WHERE collection=?} in the same txn).
     *
     * <p>RLS scopes every DELETE to the caller's tenant via the {@code nexus.tenant}
     * GUC, so a same-named collection under another tenant is untouched. Returns a
     * per-table deleted-row count map (preserves the {@code CascadeCounts} / CLI-render
     * + telemetry contract); no {@code failures} list — the operation is all-or-nothing.
     *
     * <p><b>Retired predecessors (nexus-s80u9).</b> A rename leaves the old name as a tombstone naming its successor;
     * deleting the successor also removes the empty tombstones that name it ({@link #retiredPredecessorsOf}),
     * so {@code nx collection rename A B} then {@code nx collection delete B} leaves no row for A. The removal is not
     * in the returned counts, whose key set is a wire contract. It is skipped when {@code keepQuarantine} is set:
     * that caller ({@code nx collection reindex}) re-registers the same name at once, so the tombstones still
     * name a live successor.
     *
     * <p>Out of scope (stays client-side, RDR-164 CA-4/CA-5): the {@code pipeline.db}
     * streaming buffer and the entire local-mode (sqlite/Chroma) cascade.
     *
     * <p><b>gc_audit (nexus-wbfpw.68/.71, Sam 2026-10-03).</b> The delete of the collection's OWN rows is
     * still out of {@code gc_audit}'s scope (nexus-sybbh reap-path enumeration), deliberately: {@code gc_audit}
     * exists to attribute background reaps the caller does NOT directly observe, and this is a synchronous,
     * explicit, caller-named action whose full per-table counts are returned to the caller. What the counts do
     * not cover is the QUARANTINE copy of the data, and that is audited:
     * <ul>
     *   <li>deleting an ORIGIN {@code X} also deletes {@code X}'s rows from every registered quarantine
     *       collection (tagged {@code origin_collection = X}, or untagged and sitting in {@code quarantine-X} or
     *       in the sibling derived from {@code X}'s catalog row), one {@code collection_delete_quarantine}
     *       {@code gc_audit} row per sibling that lost rows, and unregisters a sibling that this leaves empty.
     *       The count is returned under {@code quarantine_chunks}. Before this the sibling was stranded with
     *       rows nothing could expire;</li>
     *   <li>deleting a {@code quarantine-*} collection is allowed (it is the audited manual route for rows whose
     *       origin is gone) and writes one {@code quarantine_collection_delete} row carrying the chashes,
     *       truncated at {@link #GC_AUDIT_MAX_CHASHES} with the count exact. The rows removed are reported under
     *       both {@code chunks} and {@code quarantine_chunks}.</li>
     * </ul>
     * Not closed here: update-metadata on a {@code quarantine-*} name is not guarded, and the
     * rename onto a live target is refused, so it never moves quarantine rows between models.
     */
    public Map<String, Integer> deleteCollection(String tenant, String name) {
        return deleteCollection(tenant, name, false, null, false);   // the re-embed runner's own delete of its source: not refused for the job it belongs to
    }

    /**
     * {@link #deleteCollection(String, String)} with an explicit choice about the origin's quarantine rows.
     *
     * @param keepQuarantine {@code true} leaves the origin's rows in its {@code quarantine-} siblings (no delete,
     *                       no audit row, no sibling unregistered), for a caller that re-registers the SAME name
     *                       straight away ({@code nx collection reindex}) and so keeps the rows restorable.
     *                       Ignored for a {@code quarantine-*} name: deleting that collection removes its own rows.
     *                       Also keeps the retired predecessors that name {@code name} as successor
     *                       ({@link #retiredPredecessorsOf}), for the same reason: the name comes back.
     */
    public Map<String, Integer> deleteCollection(String tenant, String name, boolean keepQuarantine) {
        return deleteCollection(tenant, name, keepQuarantine, null, true);
    }

    /**
     * {@link #deleteCollection(String, String, boolean)} for the collection the route named by {@code collectionId}
     * (RDR-229 P3.5a): the same purge of what names {@code name}, but the registry row it removes is the one with that id, so a
     * label held by more than one live row loses only the row the operator named. {@code name} is that row's label.
     * Its label-scoped purge and its two transactions are described in {@link CollectionDeletes}.
     */
    public Map<String, Integer> deleteCollectionById(String tenant, String name, long collectionId, boolean keepQuarantine) {
        return deleteCollection(tenant, name, keepQuarantine, collectionId, true);
    }

    /**
     * The re-embed runner's delete of its source, by the {@code source_collection_id} its job row carries (RDR-229 P4.1 A5). The source is superseded
     * by then, and from step 5 its label can be a new live collection's: the delete takes the row of that id, retired or not, and nothing the label's
     * holder owns. Not refused for the job it belongs to ({@code refuseWhenBusy} false), as {@link #deleteCollection(String, String)} was.
     */
    public Map<String, Integer> deleteJobSourceById(String tenant, String name, long sourceCollectionId) {
        return deleteCollection(tenant, name, false, sourceCollectionId, false);
    }

    /** What a delete of {@code label} (or of the id the route boundary resolved to it) would do: see {@link CollectionDeletes}. */
    public CollectionDeletes.Verdict deleteVerdict(String tenant, String label, Long resolvedId) {
        return CollectionDeletes.verdict(tenantScope, tenant, label, resolvedId);
    }

    private Map<String, Integer> deleteCollection(String tenant, String name, boolean keepQuarantine, Long onlyId, boolean refuseWhenBusy) {
        DeleteOutcome outcome = null;
        boolean refused = false;
        try {
            outcome = deleteCollectionTxn(tenant, name, keepQuarantine, onlyId, refuseWhenBusy);
        } catch (RuntimeException e) {
            refused = !CommitUncertainty.mayFollowACommit(e);   // a typed 404/409/503 refusal rolled back before any write
            throw e;
        } finally {
            // Post-commit (nexus-h8rf6): a stale cached row would let a writer skip re-registering a reused name (CollectionRegistry.evict).
            // In a finally (row 15 addendum): a COMMIT that reached the client as an exception may still have been applied. The siblings
            // and predecessors it removed are known only from an outcome that came back, so a delete that threw without a typed refusal
            // empties this tenant's cache (evicting is always safe); a typed refusal evicts nothing (a stale-id caller must not flush it).
            if (outcome == null) {
                if (!refused) {
                    CollectionRegistry.shared().evictTenant(tenant);
                }
            } else {
                // A quarantine sibling this delete emptied and unregistered: same post-commit eviction as the name itself.
                for (String sibling : outcome.unregisteredSiblings()) {
                    CollectionRegistry.evict(tenant, sibling);
                }
                // Retired predecessors of the deleted name (nexus-s80u9): their rows are gone too.
                for (String retired : outcome.retiredRemoved()) {
                    CollectionRegistry.evict(tenant, retired);
                }
                CollectionRegistry.evict(tenant, name);
            }
        }
        return outcome.counts();
    }

    /**
     * RDR-191 Phase 5 (nexus-o8dil.29, class-B site 2): fk_catalog_chunks_chunk
     * (catalog-029-0, DEFERRABLE INITIALLY IMMEDIATE) would otherwise raise on
     * {@link #deleteCollectionTxn}'s step 1 — it deletes FROM nexus.chunks while the
     * manifest rows that reference those chunks still exist (step 1b, immediately
     * after, then step 6's fk-001 CASCADE for anything step 1b missed). Deferring
     * pushes the check to the caller's transaction commit ({@code
     * tenantScope.withTenant}), by which point every referencing manifest row is
     * gone. Mirrors the Liquibase-side fix in {@code nexus.purge_trash}
     * (catalog-029-3) — same F8a/F10b class-B shape, Java call site instead of a
     * stored function. Hoisted into its own named method (RawSqlGateTest's
     * SANCTIONED_STATEMENTS is method-granular and cannot see into a lambda body).
     *
     * <p><b>PUBLIC (nexus-eanej review follow-up): the ONE sanctioned copy of this
     * statement, project-wide.</b> SET CONSTRAINTS has no jOOQ typed-DSL form at all
     * (verified via Context7 against jOOQ 3.21) — Sam's no-raw-SQL-strings directive
     * (RawSqlGateTest's sentinel list only shrinks) means a second, test-tree copy of
     * this exact string is not an option. Widened from {@code private} to {@code
     * public} (nexus-eanej) so a test could defer the SAME constraint over a raw,
     * uncommitted, test-owned {@link DSLContext}; the method's own behavior is
     * unchanged.
     */
    public static void deferManifestChunkFk(DSLContext ctx) {
        // nexus-cbo4a batch 9 item 1 (Sam's directive, nexus-zrcj7): the constraint
        // name here was UNQUALIFIED, so PostgreSQL resolved it via search_path --
        // exactly the reliance batch 9 item 0/1's role-level search_path deletion
        // was meant to surface. Schema-qualified now; there is no unqualified form
        // once nexus_svc's session carries no search_path at all.
        ctx.execute("SET CONSTRAINTS nexus.fk_catalog_chunks_chunk DEFERRED");
    }

    /** What {@link #deleteCollectionTxn} committed: the per-table counts, and the quarantine siblings it unregistered. */
    private record DeleteOutcome(Map<String, Integer> counts, List<String> unregisteredSiblings,
                                 List<String> retiredRemoved) {}

    /** The id of the live row that bears {@code name} when it is not {@code id}, else null: the label is then another collection's. */
    static Long otherLiveHolder(DSLContext ctx, String tenant, String name, Long id) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .and(RegistryLive.ofRegistry()).and(CATALOG_COLLECTIONS.COLLECTION_ID.ne(id))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private DeleteOutcome deleteCollectionTxn(String tenant, String name, boolean keepQuarantine, Long onlyId, boolean refuseWhenBusy) {
        // nexus-wbfpw.66: DELETEs catalog_document_chunks rows (step 1b, and the fk-001 cascade of
        // step 6), which fires vectors-021-3's chunk-locking trigger; whole transaction retried on 40P01.
        // `counts` is built inside the lambda, so each attempt starts from an empty map.
        return manifestWriteTxn(tenant, "catalog.deleteCollection " + name, ctx -> {
            CollectionRegistry.exemptFromWriterCensus(ctx, "the collection delete takes the registry rows it needs itself: by label, the children first and the registry row last"
                + " (linda Q2); by id, the re-embed start guard shared, then the origin row FOR UPDATE with its quarantine siblings' rows FOR UPDATE in collection_id order,"
                + " then the children (CollectionDeleteFence.lockByIdFirst)");
            // RDR-229 P3.5a, row 16 and row 14: a delete by id locks the registry rows first, in the canonical order (CollectionDeleteFence.lockByIdFirst:
            // the re-embed start guard shared, the origin's row FOR UPDATE with its siblings' rows FOR UPDATE in one id order, the 404 / 409 checks of
            // the row of that id, the collection_busy check), in this transaction, so a row that is gone, retired, or no longer bears `name` since the
            // verdict read is refused (404 / 409) before anything is purged. From gate 3 the purge below is of THAT row's id; before it the
            // purge is by name (CollectionPurgeScope), so the lock above is what keeps a label's new holder out of it.
            Long lockedId = onlyId == null ? null
                : CollectionDeleteFence.lockByIdFirst(ctx, tenant, name, onlyId, keepQuarantine, refuseWhenBusy, gate3).collectionId();
            deferManifestChunkFk(ctx);
            // RDR-229 P3.5a: before gate 3 the name columns scope the purge; from it the row's id does, and a label with no row purges nothing
            CollectionPurgeScope scope = CollectionPurgeScope.resolve(ctx, gate3.holds(), tenant, name, lockedId);

            // RDR-235 (nexus-5r2sc.2.6): the collection's unconsumed aspects tasks (available, claimed and dead)
            // go with it, in this transaction. FIRST statement of the purge: the tuple row locks come before the
            // document_aspects delete at step 5 (the claim-fenced aspect write's own order). Deliberately not in
            // `counts`: the response's key set is a wire contract and the purge reports what it always did.
            // RDR-229 P4.1 A5: a delete by id of a retired row whose label a new live row bears: the aspect tasks that name the label and the untagged rows of
            // quarantine-<label> are found by the label alone, so they are the holder's, not this row's. They are left, and counted (the retired row's leftovers
            // are orphaned and harmless).
            Long otherHolder = scope.matchesNothing() || onlyId == null ? null : otherLiveHolder(ctx, tenant, name, scope.id());
            if (otherHolder != null) {
                log.info("event=reembed_source_delete_label_reused tenant={} label={} deleted_id={} live_holder_id={} aspect_tasks_skipped={} untagged_quarantine_rows_skipped={}",
                    tenant, name, scope.id(), otherHolder, AspectTaskRefs.countNaming(ctx, tenant, name),
                    QuarantineOrigin.untaggedByLabelRows(ctx, tenant, name, gate3, scope.id()));
            }
            if (!scope.matchesNothing()) { if (otherHolder == null) { AspectTaskRefs.deleteNaming(ctx, tenant, name); } CollectionDeleteFence.lockForDelete(ctx, tenant, name, scope, keepQuarantine, onlyId, refuseWhenBusy, gate3); }

            Map<String, Integer> counts = new LinkedHashMap<>();
            List<String> unregisteredSiblings = new ArrayList<>();
            // 0. RDR-194 P3d (nexus-tk070.p3d): topic_assignments_chunk_fk
            //    (tenant_id, source_collection, doc_id) -> chunks(tenant_id,
            //    collection, chash), ON DELETE CASCADE, NOT deferrable -- deleting
            //    FROM nexus.chunks below (step 1) would otherwise CASCADE-delete
            //    any matching topic_assignments row immediately, silently, before
            //    step 3's own explicit DELETE ever runs. That explicit DELETE's
            //    own row count is this method's cross-language-contract "topic_
            //    assignments" key (collection_rename.py / collection_purge.py read
            //    it literally, same contract step 4's own comment documents for
            //    "taxonomy_centroids") -- if the cascade beats it to the rows, the
            //    count silently drops to 0 for a real deletion that did happen,
            //    just not through the counted statement. Deleting topic_
            //    assignments FIRST, before chunks, makes the explicit DELETE the
            //    one that actually removes the rows (the later chunks-triggered
            //    cascade then has nothing left to act on -- a harmless no-op), so
            //    the returned count stays accurate. Nothing else in this method
            //    depends on chunks preceding topic_assignments (unlike step 1b's
            //    catalog_document_chunks, which has its own documented ordering
            //    reason relative to step 1).
            counts.put("topic_assignments", ctx.deleteFrom(TOPIC_ASSIGNMENTS).where(scope.topicAssignments()).execute());
            // 1. T3 chunk vectors (registry children, fk-002 RESTRICT). RDR-191
            //    (nexus-o8dil.48): one DELETE against the unified nexus.chunks,
            //    not three against chunks_384/768/1024 -- the cascade-count key
            //    collapses from three to one along with the table (was
            //    "chunks_384"/"chunks_768"/"chunks_1024").
            // RDR-229 P2.5: the collection's own row says whether it is a quarantine collection (same ctx; the
            // row is still there, the registry delete is step 6). A name with no row falls back to its prefix.
            if (!scope.matchesNothing() && QuarantineOrigin.isQuarantine(ctx, tenant, name)) {
                // nexus-wbfpw.71: a deliberate delete of a quarantine collection is the audited manual route
                // for rows whose origin is gone; the audit row carries the chashes the delete removed.
                int removed = QuarantineOrigin.deleteQuarantineCollectionRows(ctx, tenant, name, gate3);
                counts.put("chunks", removed);
                // The rows removed ARE the quarantined chunks; the CLI reads this key to say how many went.
                counts.put("quarantine_chunks", removed);
            } else {
                counts.put("chunks", ctx.deleteFrom(CHUNKS).where(scope.chunks()).execute());
                // 1a. nexus-wbfpw.68/.71: the origin's rows in its quarantine siblings go with it, one audit row
                //     per sibling, and a sibling this empties is unregistered the way the ghost sweep would.
                //     Without this the sibling was stranded: nothing expires rows whose origin is gone.
                //     keepQuarantine: a caller that re-registers the same name at once (reindex) keeps them.
                Map<String, Integer> fromSiblings = keepQuarantine || scope.matchesNothing()
                    ? Map.of() : QuarantineOrigin.deleteRowsOf(ctx, tenant, name, gate3, scope.id(), otherHolder == null);
                counts.put("quarantine_chunks", fromSiblings.values().stream().mapToInt(Integer::intValue).sum());
                for (String sibling : fromSiblings.keySet()) {
                    if (!collectionHoldsContent(ctx, tenant, sibling)) {
                        CollectionTombstones.deleteRegistryRows(ctx, tenant, List.of(sibling), gate3);
                        unregisteredSiblings.add(sibling);
                    }
                }
            }
            // 1b. nexus-o8dil.40 (RDR-191 F8d fix): the manifest cascade below
            //     (step 6) reaches catalog_document_chunks ONLY via fk-001's
            //     CASCADE off catalog_documents, scoped by the OWNING
            //     DOCUMENT's physical_collection -- an asymmetry against step
            //     1 above, which scopes chunk deletion by the manifest's own
            //     denormalized `collection` column. A manifest row naming
            //     THIS collection but whose parent document is homed
            //     elsewhere sits outside both scopes: unreached by step 6
            //     (wrong doc), yet its chunk (scoped by chunks.collection,
            //     the manifest FK's actual join key) was just deleted above
            //     -- a dangling reference produced by this very method. The
            //     manifest's own `collection` column is the authoritative
            //     scope for ITS deletion (mirroring renameCollectionTxn's
            //     identical treatment of the column on the rename side,
            //     nexus-x6kdz), so delete it directly rather than relying
            //     solely on the document cascade. Deliberately run BEFORE
            //     step 6: harmless overlap for rows the document cascade
            //     would also reach (already-gone rows delete 0), and closes
            //     the gap for rows it would miss.
            counts.put("catalog_document_chunks",
                ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(scope.manifest()).execute());
            // 1c. shakedown-880-c: the reaper's pending-sweep hints of this collection (no foreign key, so nothing cascades to them); not in `counts`, a wire key set
            if (!scope.matchesNothing()) PendingSweep.removeForCollection(ctx, tenant, scope.id());
            // 2. (chash_index leg RETIRED — RDR-187/nexus-piwya.9: the router
            //    table is dropped; conexus's rdr164 cascade EXPLAIN probe
            //    retargets in lockstep with this removal.)
            // 3. taxonomy: topics (fk-003 RESTRICT) — topic_assignments by
            //    source_collection already deleted at step 0 above (RDR-194 P3d
            //    ordering fix); deleting topics here cascades any remaining
            //    assignments via topic_assignments.topic_id -> topics(id) ON
            //    DELETE CASCADE (a different axis than source_collection, so a
            //    topic_assignments row from ANOTHER collection but pointing at
            //    one of THIS collection's topics can still exist here).
            counts.put("topics", ctx.deleteFrom(TOPICS).where(scope.topics()).execute());
            // 3b. taxonomy_meta (fk-003-4 RESTRICT; PK (tenant_id, collection) — explicit DELETE).
            //     topic_links clears via topics(id) ON DELETE CASCADE in step 3, so it needs no row here.
            counts.put("taxonomy_meta", ctx.deleteFrom(TAXONOMY_META).where(scope.taxonomyMeta()).execute());
            // 4. centroids (CA-6: no FK to topics — explicit DELETE; the cugrk fix).
            //    RDR-191 (nexus-o8dil.48): one DELETE against the unified
            //    nexus.taxonomy_centroids, not three against
            //    taxonomy_centroids_384/768/1024. CROSS-LANGUAGE CONTRACT
            //    (T2 nexus/rdr-191-batch-E3-2026-08-13 [22462]): the Python
            //    collection_rename.py / collection_purge.py cascade-count
            //    readers now read this key as a LITERAL "taxonomy_centroids"
            //    (falling back to summing the three legacy per-dim keys only
            //    when this key is absent) -- the key below MUST stay exactly
            //    "taxonomy_centroids", pinned by
            //    CatalogDeleteCollectionCascadeTest.
            counts.put("taxonomy_centroids", ctx.deleteFrom(TAXONOMY_CENTROIDS).where(scope.centroids()).execute());
            // 5. aspect family (fk-003 RESTRICT). Explicit collection delete catches
            //    doc-less (doc_id='') rows fk-001's document cascade cannot reach — the tquoj fix.
            counts.put("document_aspects",        ctx.deleteFrom(DOCUMENT_ASPECTS).where(scope.aspects()).execute());
            counts.put("document_highlights",     ctx.deleteFrom(DOCUMENT_HIGHLIGHTS).where(scope.highlights()).execute());
            // 6. catalog documents for this physical collection; fk-001 cascades any
            //    doc-rooted aspect/highlight/manifest rows still present.
            // The ONLY production HARD delete of document rows. fk-001 cascades
            // the four FK children; topic_assignments (no doc-rooted FK) is
            // cleaned explicitly by this method's collection-scoped taxonomy
            // delete — a per-DOC hard path would have to do its own purge
            // (nexus-7n553 tripwire at deleteDocument). RDR-194 § D2
            // (nexus-tk070.p1): catalog_links also cascades off THIS delete now,
            // via fk_catalog_links_from_document / fk_catalog_links_to_document
            // (catalog-032-links-tumbler-fk.xml, ON DELETE CASCADE on both
            // from_tumbler and to_tumbler) — no explicit step needed here, unlike
            // topic_assignments above; the FK was chosen specifically because it
            // ALSO covers nexus.purge_trash's plpgsql hard-delete path, which no
            // Java step here could reach.
            counts.put("catalog_documents", ctx.deleteFrom(CATALOG_DOCUMENTS).where(scope.documents()).execute());
            // 8. nexus-s80u9 (7.77.0 shakeout N5): a rename retires the old name as a tombstone that names its
            //    successor (renameCollectionTxn step 3). With the successor deleted the tombstone names nothing
            //    and, having been emptied by the re-home, holds nothing: debris the ghost sweep and `nx doctor`
            //    then count. Remove it here, in the same transaction. Deliberately NOT in `counts`: the response's
            //    key set is a wire contract and this is cleanup of the rename's own residue, not data the caller
            //    asked to delete.
            //    Skipped under keepQuarantine: that flag means the caller re-registers the SAME name straight away
            //    (nx collection reindex), so the tombstones naming it still name a live successor and are the
            //    redirect that `nx collection info A` and the client's superseded-write refusal read.
            //    From P4.1 step 5 a tombstone and a live row can share a label, so the walk and the delete are by registry id, never by label
            //    (nexus-p2m1x.35, bob's C1; linda's A5 census items 19 and 20): the successor's id is the row this delete takes.
            Long rowId = scope.scopedById() ? scope.id() : lockedId;   // the one row to delete, when the delete knows it
            Long rootId = scope.matchesNothing() ? null : rowId != null ? rowId
                : ctx.select(CollectionIdReads.idOfLabel(tenant, name)).fetchOne(0, Long.class);
            List<RetiredRow> retiredRemoved = keepQuarantine || scope.matchesNothing() || rootId == null
                ? List.of() : retiredPredecessorsOf(ctx, tenant, rootId);
            // 7. registry row LAST (RESTRICT children are now gone), with the retired predecessors of step 8, in one
            //    delete. RDR-229 P3.1 (R7): a survivor that still names one of these rows (a predecessor that holds
            //    content, or one kept under keepQuarantine) is repaired first, in this transaction.
            //    catalog-051-2 (RDR-229): an unsuperseded, non-quarantine code/docs/rdr row holds a tuple that may have kept a slug
            //    collection's owner off it; read the row before it goes and re-derive those slug rows after.
            var freed = ctx.select(CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID,
                    CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION)
                .from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(name))
                .and(rowId == null ? DSL.trueCondition() : CATALOG_COLLECTIONS.COLLECTION_ID.eq(rowId))
                .and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.ne("quarantine"))
                .and(CatalogIdOnly.live())
                .fetchOne();
            counts.put("catalog_collections", rootId == null ? 0
                : CollectionTombstones.deleteRegistryRowById(ctx, tenant, name, rootId, retiredRemoved.stream().map(RetiredRow::id).toList(), gate3));
            if (freed != null) {
                rederiveOwnersHeldBack(ctx, tenant, freed.value1(), freed.value2(), freed.value3(), freed.value4());
            }
            return new DeleteOutcome(counts, unregisteredSiblings, retiredRemoved.stream().map(RetiredRow::name).toList());
        });
    }

    /**
     * Delete the retired registry rows that name {@code successor} as {@code superseded_by} and hold nothing,
     * then the ones that named those, until none is left (a chain of renames A to B to C is debris from the end
     * once C goes). The predicate is the ghost sweep's own, {@link #collectionHoldsContent} plus the quarantine
     * hold: a retired row that still holds content (a plain supersede moves nothing, so the old name keeps its
     * chunks) or whose rows sit in quarantine is the data's only home and stays, and so does everything that names
     * it. Each pass lists at least one new row or ends, so the loop terminates, a cycle included.
     */
    private List<RetiredRow> retiredPredecessorsOf(DSLContext ctx, String tenant, long successorId) {
        // RDR-229 P3.1: the rows only; the caller deletes them with the successor in one statement (a chain of
        // tombstones needs no leaf-first order, and survivors are repaired first, CollectionTombstones).
        // P4.1 step 5 (nexus-p2m1x.35): by id. A retired row names its successor by id, a tombstone's label can be a live row's too, and
        // the content check reads that tombstone's own rows, not those of the live row that took its label.
        List<RetiredRow> all = new ArrayList<>();
        java.util.Set<Long> seen = new java.util.HashSet<>();
        seen.add(successorId);
        List<Long> frontier = List.of(successorId);
        while (!frontier.isEmpty()) {
            List<Long> removed = new ArrayList<>();
            for (var retired : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
                    .and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.in(frontier))
                    .fetch()) {
                long id = retired.value1();
                // not yet deleted, so a cycle (A names B names A) must be cut here: a row seen once is not walked again
                if (!seen.add(id)) {
                    continue;
                }
                String label = retired.value2();
                boolean liveHoldsLabel = ctx.fetchExists(ctx.selectOne().from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(label)).and(CatalogIdOnly.live()));
                if (collectionHoldsContentById(ctx, tenant, id, label, !liveHoldsLabel)
                        || QuarantineOrigin.holdsRowsOf(ctx, tenant, label, gate3)) {
                    continue;
                }
                removed.add(id);
                all.add(new RetiredRow(id, label));
            }
            frontier = removed;
        }
        return all;
    }

    /** A retired registry row the delete of its successor takes with it: its id and the label the cache is evicted under. */
    private record RetiredRow(long id, String name) { }

    private static final String TUMBLER_SHAPED_OWNER = "^[0-9]+(-[0-9]+)*$";

    /**
     * catalog-051-2 (RDR-229): re-run catalog-044's owner derivation for one row with a no-op write. The write names
     * {@code owner_id}, so the BEFORE INSERT OR UPDATE OF owner_id trigger fires even though the value does not change;
     * it re-derives a replaceable owner from the row's documents, and catalog-051-2's guard now sees whatever tuple
     * has been freed since the documents arrived. A tumbler-shaped, curator or knowledge owner is left alone by the trigger.
     *
     * <p>RDR-229 P3.1 (code review F2): the write also keeps {@code superseded_by_id} ({@link CatalogIdStamps#keepSupersededId}),
     * as every UPDATE of a registry row does. The target can have been retired (and not yet stamped) between a handler's live check
     * and this write, and a NOT VALID {@code superseded_by_id} CHECK refuses an UPDATE of such a row that leaves the id NULL (23514),
     * which aborted the whole supersede.
     */
    private static void rederiveOwner(DSLContext ctx, String tenant, String name) {
        CollectionRegistry.forgetWriteMemo(ctx);   // a write of the registry row: a row this transaction read is not the row now
        ctx.update(CATALOG_COLLECTIONS)
           .set(CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.OWNER_ID)
           .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(RegistryIdOnly.now(ctx)))
           .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
           .and(CATALOG_COLLECTIONS.NAME.eq(name))
           // the one row the label resolves to: the live row, else the newest tombstone (a target retired between the caller's live check and this write
           // still takes the id keep, above). From step 5 a tombstone can bear the label of a live row, and it is not rewritten then
           // (nexus-p2m1x.35, linda's A5 census items 8 and 21).
           .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(CollectionIdReads.idOfLabel(tenant, name)))
           .execute();
    }

    /**
     * catalog-051-2 (RDR-229): a collection holding the tuple {@code (contentType, ownerId, model, version)} has just
     * gone (deleted). The rows its tuple may have held back are the unsuperseded, non-quarantine slug-owned ones of the same
     * content type, model and version that have a live document under {@code ownerId}'s tumbler prefix; re-derive each.
     * Bounded by the slug-owned rows of one (content type, model, version), which are the legacy rows only.
     */
    private void rederiveOwnersHeldBack(DSLContext ctx, String tenant, String contentType, String ownerId,
                                               String model, String version) {
        if (!java.util.List.of("code", "docs", "rdr").contains(contentType) || !ownerId.matches(TUMBLER_SHAPED_OWNER)) {
            return;
        }
        String prefix = ownerId.replace('-', '.') + ".";
        for (String held : ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
                .and(CATALOG_COLLECTIONS.CONTENT_TYPE.eq(contentType))
                .and(CATALOG_COLLECTIONS.EMBEDDING_MODEL.eq(model))
                .and(CATALOG_COLLECTIONS.MODEL_VERSION.eq(version))
                .and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.ne("quarantine"))
                .and(CatalogIdOnly.live())
                .and(CATALOG_COLLECTIONS.OWNER_ID.notLikeRegex(TUMBLER_SHAPED_OWNER))
                .and(org.jooq.impl.DSL.exists(org.jooq.impl.DSL.selectOne().from(CATALOG_DOCUMENTS)
                    .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
                    .and(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID.eq(CATALOG_COLLECTIONS.COLLECTION_ID))
                    .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                    .and(CATALOG_DOCUMENTS.TUMBLER.startsWith(prefix))))
                .fetch(CATALOG_COLLECTIONS.NAME)) {
            rederiveOwner(ctx, tenant, held);
        }
    }

    /**
     * Supersede a collection.
     *
     * <p>nz() for superseded_at: '' is invalid in the timestamptz column after
     * catalog-002-1-temporal-typing.
     *
     * <p><b>nexus-g8z8n guard 4 — the supersession is self-timestamping.</b> This used
     * to bind superseded_at ONLY from the request body, and no caller ever sent one, so
     * every supersession landed with superseded_at NULL: recorded but undatable, hence
     * unauditable. A blank/absent value now stamps {@code now()} server-side (the DB
     * clock, not the client's), matching the retired local implementation which stamped
     * {@code datetime.now(UTC)}. An explicit value still wins — backfills and migrations
     * must be able to assert a historical instant.
     *
     * <p>The three PRECONDITION guards (old registered; not already superseded to a
     * DIFFERENT target; new registered) live in {@code CatalogHandler
     * .handleCollectionSupersede}, alongside the identical handler-side guards its
     * sibling verb {@code handleCollectionRename} already carries (nexus-hz785 404,
     * nexus-gaou3 409). Inside, it takes the rename lock shared and both rows FOR UPDATE ({@link CollectionTombstones#supersede}).
     */
    public int supersedeCollection(String tenant, String name, String supersededBy, String supersededAt) {
        return supersedeCollection(tenant, name, null, supersededBy, null, supersededAt);
    }

    /**
     * {@link #supersedeCollection(String, String, String, String)} for a request that named its source by {@code collection_id}
     * ({@code requestedSourceId}; null for a request by label): inside the verb's own transaction the source is locked and read by
     * that id, and a row that is gone (404 {@code unknown_collection_id}), retired (409 {@code collection_superseded}) or no longer
     * bearing {@code name} (409 {@code collection_id_mismatch}) is refused before anything is written ({@link CollectionRefusals}).
     * The route boundary resolved the id to {@code name} in an earlier read, and the label can have been taken by another row since.
     * A successor named by id ({@code requestedSuccessorId}, else null) is locked and read by that id in the same ordered statement, with
     * the same three refusals ({@link CollectionTombstones#supersede}).
     */
    public int supersedeCollection(String tenant, String name, Long requestedSourceId, String supersededBy,
                                   Long requestedSuccessorId, String supersededAt) {
        // superseded_at is timestamptz NULL after catalog-002-1-temporal-typing;
        // nexus-xtmtf: typed OffsetDateTime bind (blank -> NULL), no cast.
        Field<java.time.OffsetDateTime> stampedAt = supersededAt == null || supersededAt.isBlank()
            ? DSL.currentOffsetDateTime()
            : DSL.val(tsOrNull(supersededAt));
        // RDR-229 P3.1 (R7): the statement, its CAS conjunct and the successor-id resolution live in
        // CollectionTombstones.supersede; an unregistered target is refused there with UnregisteredCollectionException.
        int updated = 0;
        try {
            updated = DeadlockRetry.run("catalog.supersedeCollection " + name, () -> tenantScope.withTenant(tenant, ctx -> {
                if (supersededBy != null && !supersededBy.isEmpty()) {
                    LabelReserved.requireFree(ctx, tenant, supersededBy);   // linda 2026-11-23, addendum 8: the successor's label becomes live
                }
                int n = CollectionTombstones.supersede(ctx, tenant, name, requestedSourceId, supersededBy, requestedSuccessorId, stampedAt, gate3);
                if (n == CollectionTombstones.ALREADY_SUPERSEDED) return 1;   // an idempotent retry by id: nothing written, nothing to re-derive
                // catalog-051-2 (RDR-229): the retired row no longer holds its tuple, so a slug-owned successor whose documents
                // name that owner (a re-home moves them while the source stays live) can take it now. The same no-op write
                // as renameCollectionTxn's: it fires catalog-044's BEFORE trigger on UPDATE OF owner_id.
                if (n > 0 && supersededBy != null && !supersededBy.isEmpty()) {
                    rederiveOwner(ctx, tenant, supersededBy);
                }
                return n;
            }));
        } finally {
            // nexus-mp8ys: post-commit, in a finally (row 15 addendum: a COMMIT seen as an exception may have been applied). A cached
            // row naming no successor would let an implicit chunk write to the retired name pass the registry check (the stranding).
            CollectionRegistry.evict(tenant, name);
            // nexus-afkjy: rederiveOwner above may have changed the successor's owner_id, which its cached row also holds.
            if (supersededBy != null && !supersededBy.isEmpty()) {
                CollectionRegistry.evict(tenant, supersededBy);
            }
        }
        return updated;
    }

    /**
     * Set {@code catalog_collections.aspects_enabled} for one row (RDR bead
     * nexus-l46pu, follow-up to nexus-kk4ut): the tenant-wide, engine-hosted
     * home for the docs__ aspect-extraction opt-in previously local-only per
     * machine (T2 critique nexus/critique-nexus-kk4ut-docs-opt-in-substantive
     * item 1). A pure UPDATE by {@code (tenant, name)} — same shape as {@link
     * #supersedeCollection}, minus that method's CAS conjunct (there is no
     * concurrent-writer race to guard here: two concurrent sets simply leave
     * the LAST writer's value, which is the correct outcome for a plain
     * boolean flag, unlike supersede's append-only chain). The handler's own
     * guard (row must exist) lives in {@code CatalogHandler
     * .handleCollectionSetAspectsEnabled}, matching the sibling verb {@code
     * handleCollectionSupersede}'s guard-in-the-handler placement.
     *
     * @return the number of rows updated (0 means no matching {@code (tenant, name)} row)
     */
    public int setCollectionAspectsEnabled(String tenant, String name, boolean enabled) {
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-229 P3.5a (nexus-p2m1x.23): the row this changes is read first, in this transaction, FOR KEY SHARE, and the UPDATE
            // is keyed by its id. A request by collection_id whose id was freed (its label taken again by another row) answers 404
            // here and changes nothing of the new holder; a request by label changes the one row the label resolves to.
            Long id;
            try {
                id = CollectionIds.require(ctx, tenant, name);
            } catch (UnregisteredCollectionException none) {
                return 0;   // no such label: nothing to change, as before
            }
            CollectionRegistry.forgetWriteMemo(ctx);   // a write of the registry row
            return ctx.update(CATALOG_COLLECTIONS)
               .set(CATALOG_COLLECTIONS.ASPECTS_ENABLED, enabled)
               .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(RegistryIdOnly.now(ctx)))
               .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                   .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)))
               .execute();
        });
    }

    /**
     * nexus-pzdol: {@code model_version} is stored as TEXT ({@code "v1"}..{@code "vN"}).
     * Ordering by {@code NAME} (or by {@code model_version} itself) lexically puts
     * {@code v10} above {@code v9} — a double-digit version silently regresses
     * max-version resolution. This strips the {@code v} prefix and casts the digits
     * to INTEGER so ordering is numeric, mirroring the retired local arm's
     * {@code MAX(CAST(SUBSTR(model_version,2) AS INTEGER))} (catalog_docs.py).
     * Malformed/legacy values (empty, no leading {@code v}) fall back to 0 rather
     * than failing the cast — a grandfathered or legacy-slug row is such a shape
     * (RDR-229 P2.8 dropped the grandfathered-row filter, so those rows
     * now reach this ORDER BY), and the fallback keeps it total rather than
     * erroring on an unexpected shape.
     */
    // nexus-zrcj7: retired from a raw DSL.field("CASE WHEN {0} ~ ... END", ...)
    // template onto jOOQ's typed CASE builder (DSL.when/.otherwise) plus
    // Field.likeRegex/.substring/.cast -- CASE guarantees short-circuit
    // evaluation (unlike AND/OR), so the substring/cast below still only ever
    // runs on rows the WHEN's likeRegex has already confirmed are "v<digits>".
    private static final Field<Integer> COL_VERSION_NUM = DSL.when(
            CATALOG_COLLECTIONS.MODEL_VERSION.likeRegex("^v[0-9]+$"),
            CATALOG_COLLECTIONS.MODEL_VERSION.substring(2).cast(Integer.class))
        .otherwise(0);

    /**
     * Find highest-versioned collection for (content_type, owner_id, embedding_model).
     *
     * <p>RDR-229 P2.8 (nexus-p2m1x.13, engine 0.1.200; lead ruling 2026-11-20): a
     * pre-RDR-103 slug is a candidate like any other (the {@code legacy_grandfathered} column and its
     * filter are gone, RDR-229 P4.2). The filter used to drop it, so a knowledge collection
     * registered under a label that is not of the conformant shape, or a legacy slug,
     * answered 404 and the client could not find it by its tuple. The supersession and
     * quarantine filters stay. Ordering: highest version, then the lowest {@code collection_id} (RDR-229 P3.8), then
     * {@code created_at}, then the name.
     */
    public Map<String, Object> collectionForTuple(String tenant, String contentType,
                                                    String ownerId, String embeddingModel) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                               CATALOG_COLLECTIONS.DISPLAY_NAME,
                               CollectionIdReads.successor(gate3), F_COL_SUPAT, F_COL_CRTAT,
                               CATALOG_COLLECTIONS.LIFECYCLE_STATE, CATALOG_COLLECTIONS.COLLECTION_ID,
                               CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                       .from(CATALOG_COLLECTIONS)
                       .where(CATALOG_COLLECTIONS.CONTENT_TYPE.eq(contentType)
                              .and(CATALOG_COLLECTIONS.OWNER_ID.eq(ownerId))
                              .and(CATALOG_COLLECTIONS.EMBEDDING_MODEL.eq(embeddingModel))
                              .and(CatalogIdOnly.live())
                              // nexus-bc7ps: a QUARANTINE sibling is not a candidate.
                              // Without this the tie below falls to NAME DESC and 'q'
                              // sorts above 'c'/'d'/'k', so every contested tuple
                              // resolved to its quarantine- sibling from the moment
                              // hygiene-002-1 populated their attributes (2026-09-08
                              // 20:25:14Z, 18 seconds after the last good write). The
                              // client then cannot parse 'quarantine-code' as a
                              // content_type, swallows the ValueError, and synthesises
                              // a path-derived name -- which is how 41,032 chunks were
                              // stranded (nexus-n9xjy).
                              //
                              // ne('quarantine'), NOT eq('live'), deliberately: dormant
                              // and disputed rows keep whatever resolution behaviour
                              // they have today. This fixes the defect and widens
                              // nothing. THE TEST MATTERS MORE THAN THIS LINE -- NAME
                              // DESC will re-create the same class for any future
                              // prefix that sorts high, so the guard is
                              // CatalogRepositoryTest's "a quarantine sibling never
                              // wins a tuple", not this predicate.
                              .and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.ne("quarantine")))
                       // Version dominates; at equal version the LOWEST collection_id wins (RDR-229 P3.8, lead
                       // ruling 2026-11-21; was created_at, nexus-p2m1x.4), then created_at, then the name, so the
                       // order is total. NULLS LAST keeps a row without an id in the old order. The id is the registry's own
                       // identity, so the winner does not depend on how a collection is named or stamped. Two live
                       // rows can share a tuple until the partial UNIQUE index exists (D4's accepted duplicate), so
                       // this holds with or without it. TargetSelection (reembed) orders the same way;
                       // CollectionForTupleTieBreakTest pins both. An ordering, not a parse of the name (RDR-204,
                       // CollectionParseGateTest). Consumers read the returned row's model_version
                       // (HttpCatalogClient.collection_for; an OLDER client parses the NAME's version instead) or only
                       // its existence; both rows of a tie carry the same version, and an empty one orders as 0.
                       .orderBy(COL_VERSION_NUM.desc(), CATALOG_COLLECTIONS.COLLECTION_ID.asc().nullsLast(), F_COL_CRTAT.asc(), CATALOG_COLLECTIONS.NAME.asc())
                       .limit(1).fetchOne();
            if (r == null) return null;
            Map<String, Object> row = collRow(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(),
                                              r.value6(), r.value7(), r.value8(), r.value9(), r.value12());
            // RDR-229 P2.5 (nexus-p2m1x.10): the row says its own state, so the client refuses
            // a quarantine row from the row (HttpCatalogClient.collection_for), not from a name
            // that fails to parse. The filter above still keeps quarantine out; this is the
            // client's second check, and an additive field on the wire.
            row.put("lifecycle_state", nne(r.value10()));
            // RDR-229 P3.5a (nexus-p2m1x.23): the row's surrogate id, read-only. Always a JSON number on
            // an engine that has the column (the identity is NOT NULL, vectors-068-1); a NULL would pass
            // through as an explicit null, defensively. An older engine sends no key, and the client
            // reads that as None. Not stable across a rename until P3.7's name-key drop and R6's
            // ids_stable signal.
            row.put("collection_id", r.value11());
            return row;
        });
    }

    /** True if a (tenant, name) collection registry row exists — INCLUDING a tombstone. RLS-scoped. */
    public boolean collectionExists(String tenant, String name) {
        return tenantScope.withTenant(tenant, ctx -> ctx.fetchExists(
            ctx.selectOne().from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.NAME.eq(name))));
    }

    // nexus-v6za0: liveCollectionExists(tenant, name) lived here between 1232585d and this
    // commit. It answered a BOOLEAN — live or not — and that turned out to be the wrong
    // shape: "not live" conflates an EMPTY rename tombstone (revivable) with a POPULATED
    // supersede tombstone (merging onto it destroys data). Its two callers now read the row
    // once via getCollection and branch on superseded_by itself, which is strictly more
    // information from strictly fewer round-trips. Do not reintroduce the boolean form.

    /**
     * Rename a collection X-&gt;Y, re-homing every in-Postgres denorm-collection table in
     * one RLS-scoped transaction (RDR-164 P3, bead nexus-77vve). Returns per-table re-home
     * counts.
     *
     * <p><b>Mechanism (canonical rename, target absent).</b> The fk-002/fk-003 collection
     * FKs are {@code ON UPDATE NO ACTION}, so a bare {@code UPDATE catalog_collections SET
     * name=Y} is BLOCKED by any child row (proven: CollectionRegistryFkTest group-12). The
     * coherent re-home therefore never touches {@code catalog_collections.name}; instead it:
     * <ol>
     *   <li>INSERTs a new registry row Y, copying X's metadata;</li>
     *   <li>UPDATEs every child denorm collection X-&gt;Y (Y now exists, FK satisfied);</li>
     *   <li>RETIRES the old registry row X as a superseded tombstone —
     *       {@code superseded_by = Y}, {@code superseded_at = now()} (nexus-cecqy; this
     *       step DELETEd X until 2026-07-31, which destroyed the rename's audit trail
     *       and made the CLI's follow-up supersede a zero-row no-op it nonetheless
     *       announced).</li>
     * </ol>
     * Telemetry tables (search_telemetry, hook_failures) have no FK but ARE re-homed — a
     * rename is not a delete, audit rows follow the new name.
     *
     * <p><b>A live target is refused</b> ({@link CollectionMergeRefused}): Y already registered
     * and not retired is an occupied name. The RDR-162 cross-model COPY branch that repointed
     * only {@code catalog_documents} onto a live target is gone (nexus-avjrb); no released client
     * reaches it on a production path.
     */
    public Map<String, Integer> renameCollection(String tenant, String oldName, String newName) {
        return renameCollection(tenant, oldName, newName, null);
    }

    /**
     * Same as {@link #renameCollection(String, String, String)}, plus an ADDITIVE identity
     * belt (nexus-2sovp) for callers that can supply what they observed the target's
     * {@code superseded_by} to be at their own read.
     *
     * <p>{@code expectedTargetSupersededBy} is the caller's OWN observation, not a value this
     * method derives — {@link dev.nexus.service.http.CatalogHandler#handleCollectionRename}
     * passes the value it just read (its {@code tgtSuperseded}) so the transaction verifies
     * the SAME fact the handler's identity gate already checked, in its own snapshot, rather
     * than trusting time to not have passed between the two. {@code null} means "no
     * expectation to verify" (the 3-arg overload's contract, unchanged) — existing callers
     * that never observed the target keep exactly their current behavior.
     */
    public Map<String, Integer> renameCollection(String tenant, String oldName, String newName,
                                                   String expectedTargetSupersededBy) {
        return renameCollection(tenant, oldName, newName, expectedTargetSupersededBy, null, null);
    }

    /**
     * Same as {@link #renameCollection(String, String, String, String)}, with the new row's
     * {@code content_type} and {@code owner_id} as the CLIENT derived them from the new name
     * (nexus-sis0m.3). The engine does not parse collection names (RDR-204, pinned by
     * {@code CollectionParseGateTest}); the client's {@code collection_registration_kwargs}
     * is the one derivation, the same values {@code /collections/upsert} already accepts from
     * it. {@code null} keeps the source's value, which is what a client predating the field
     * gets: before this, the new row always copied the old one's owner, so a renamed
     * knowledge collection kept the old subject.
     */
    public Map<String, Integer> renameCollection(String tenant, String oldName, String newName,
                                                   String expectedTargetSupersededBy,
                                                   String newContentType, String newOwnerId) {
        return renameCollection(tenant, oldName, newName, expectedTargetSupersededBy,
            newContentType, newOwnerId, null);
    }

    /**
     * Same as the six-argument form, plus the model token the CLIENT read off the new name
     * (nexus-ucagi). A rename keeps the source row's {@code embedding_model}, so a new name
     * carrying another token would claim a model the vectors are not in. When
     * {@code newNameEmbeddingModel} is non-null and the source row holds a model, a
     * difference is refused with {@link CollectionModelMismatchException} (a 409
     * {@code collection_model_mismatch}) before anything is written. The engine does not
     * parse names (RDR-204), so the token is the caller's, exactly as {@code newContentType}
     * and {@code newOwnerId} are; {@code null} (a client predating the field, or a legacy new
     * name that carries no token) skips the check.
     */
    public Map<String, Integer> renameCollection(String tenant, String oldName, String newName,
                                                   String expectedTargetSupersededBy,
                                                   String newContentType, String newOwnerId,
                                                   String newNameEmbeddingModel) {
        return renameCollectionOutcome(tenant, oldName, newName, expectedTargetSupersededBy, newContentType, newOwnerId,
            newNameEmbeddingModel).counts();
    }

    /**
     * {@link #renameCollection(String, String, String, String, String, String, String)}, answering the renamed row ({@link RenameOutcome}) too.
     * The one rename primitive: {@link RenameGuard#runRename} decides its path in its transaction ({@link RenameRefusedException} from gate 3 until the one-row rename can run).
     */
    public RenameOutcome renameCollectionOutcome(String tenant, String oldName, String newName,
                                                 String expectedTargetSupersededBy, String newContentType,
                                                 String newOwnerId, String newNameEmbeddingModel) {
        return renameCollectionOutcome(tenant, oldName, newName, null, expectedTargetSupersededBy, newContentType, newOwnerId,
            newNameEmbeddingModel);
    }

    /**
     * {@link #renameCollectionOutcome(String, String, String, String, String, String, String)} for a request that named its source by
     * {@code collection_id} ({@code requestedSourceId}; null for a request by label): inside the rename's own transaction the source
     * is locked and read by that id, and a row that is gone (404 {@code unknown_collection_id}), retired (409
     * {@code collection_superseded}) or no longer bearing {@code oldName} (409 {@code collection_id_mismatch}) is refused before
     * anything is written ({@link CollectionRefusals}); the route boundary resolved the id to {@code oldName} in an earlier read.
     */
    public RenameOutcome renameCollectionOutcome(String tenant, String oldName, String newName, Long requestedSourceId,
                                                 String expectedTargetSupersededBy, String newContentType,
                                                 String newOwnerId, String newNameEmbeddingModel) {
        // nexus-wbfpw.71: a rename re-homes chunks and registry rows with no audit row, so it is refused on a
        // quarantine collection, as source or as target (the sanctioned verbs are restore and expiry).
        // RDR-229 P2.5: each end is judged by its row (registry cache, else one single-column read); an end with
        // no row yet (a new target) keeps the prefix rule.
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "rename", oldName);
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "rename", newName);
        String[] tuple = new String[5];
        try {
            return CollectionMint.refusingRace(tenantScope, tenant,
                () -> renameOneRow(tenant, oldName, newName, requestedSourceId, expectedTargetSupersededBy, newContentType,
                    newOwnerId, newNameEmbeddingModel, tuple), CollectionMint.recheckOf(tenant, tuple, gate3));
        } finally {
            // Row 15 addendum: a COMMIT that reached the client as an exception may still have been applied (PostgreSQL applied it, the client saw an
            // error), so both labels leave the registry cache on a throw as they do after a return; evicting is always safe
            // (RenameGuard#evictOneRowLabels).
            renameGuard.evictOneRowLabels(tenant, oldName, newName);
        }
    }

    /**
     * The rename/rehome guard for the HTTP layer (RDR-229 P2.5), either end: refuses a collection whose
     * catalog row is {@code quarantine}, as {@link #renameCollection} and {@link #rehomeCollection} do themselves
     * (the route answers 400 ahead of the verb's own 409s). Reads the row through {@link CollectionRegistry}
     * (cache, else one short read); a name with no row is judged by its prefix.
     */
    public void requireNotQuarantine(String tenant, String verb, String name) {
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, verb, name);
    }

    /**
     * EVERY table that carries a denormalized collection name, as (count key, table, field).
     *
     * <p>THIS LIST IS THE SINGLE SOURCE OF TRUTH for two operations that must never disagree:
     * {@code renameCollectionTxn} step 2 re-homes each entry, and {@link #collectionIsEmpty}
     * asks whether any entry holds a row. They were separate literals for one commit and
     * immediately drifted — the re-home covered 17 tables while the emptiness check covered 5,
     * so a collection holding only taxonomy or aspect rows read as EMPTY and was merged
     * (nexus-v6za0 attempt 3). Adding a table to one and not the other is now unexpressible.
     *
     * <p>Adding a denorm-collection table? Add it HERE and both operations pick it up.
     *
     * <p><strong>Equality with the SCHEMA is gated, and not from Java.</strong> Sharing this
     * list makes the two consumers equal to EACH OTHER; it does nothing about a table that is
     * missing from the list entirely — un-re-homed and invisible to the emptiness check at the
     * same time, consistent and wrong. That is not theoretical: {@code gc_audit} landed
     * 2026-07-30 and this list, written the next day, omitted it. The gate is
     * {@code tests/catalog/test_collection_scoped_tables_schema_parity.py}, which asks
     * {@code information_schema} directly. It lives in pytest because, when it was written,
     * {@code service-ci} was NOT a required check on develop or main (nexus-hq9na) — a Java
     * test of this invariant would have been advisory at merge, which for this defect class is
     * no gate at all (nexus-20890). The Java job is a required check on both branches now
     * (verified 2026-09-30, nexus-rjk2a); the gate stays in pytest, which rides
     * {@code pytest-gate}, also required.
     *
     * <p>Tables deliberately NOT here, each documented with a reason in that gate's
     * {@code _DOCUMENTED_EXCLUSIONS}: {@code pdf_pipeline} (transient work queue) and
     * {@code chash_remap} (permanent RF-186 ledger whose collection is inside its PK —
     * nexus-4nll0). An exclusion that is not written down is indistinguishable from an
     * omission, so the gate fails on an undocumented one. ({@code migration_jobs} — JSONB
     * collection SETS a scalar UPDATE cannot rewrite, nexus-rvr1n — was a THIRD entry here
     * until the table itself was DROPPED, nexus-tk070.p5b, 2026-08-20: dead code, zero
     * producers/consumers.)
     *
     * <p>RDR-191 (nexus-o8dil.48): {@code chunks_384/768/1024} and {@code
     * taxonomy_centroids_384/768/1024} collapse to ONE entry each ({@code chunks},
     * {@code taxonomy_centroids}) now that they are single physical tables
     * (vectors-004-unify-chunks.xml / taxonomy-007-unify-centroids.xml) — the
     * schema-parity gate's {@code information_schema} query sees exactly one row
     * per table post-drop, so a 1:1 registration is what "correct" now means for
     * these two, not a stale 3-way split.
     */
    // Package-private (widened from private, RDR-204 bead nexus-ft04v.3): the
    // ghost-sweep parametrised test (GhostSweepDormantMarkingTest, same package)
    // needs to iterate this list DIRECTLY rather than duplicate it — a copy is
    // exactly the drift this list exists to prevent (nexus-v6za0). Deliberate,
    // not a reflection workaround; the list itself and its element type
    // (CollectionScopedTable, below) are both widened together.
    // nexus-wbfpw.43: the collection rename and move UPDATEs this list drives re-home
    // nexus.chunks rows and deliberately leave chunks.last_written_at alone: a
    // re-home is maintenance, not a client re-write, and would otherwise extend the
    // reapable(c) grace window of a chunk that has no live owner.
    static final List<CollectionScopedTable> COLLECTION_SCOPED_TABLES = List.of(
        new CollectionScopedTable("chunks",                  CHUNKS,                  CHUNKS.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("catalog_document_chunks", CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("topic_assignments",       TOPIC_ASSIGNMENTS,       TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, "source_collection", false),
        new CollectionScopedTable("topics",                  TOPICS,                  TOPICS.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("taxonomy_meta",           TAXONOMY_META,           TAXONOMY_META.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("taxonomy_centroids",      TAXONOMY_CENTROIDS,      TAXONOMY_CENTROIDS.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("document_aspects",        DOCUMENT_ASPECTS,        DOCUMENT_ASPECTS.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("document_highlights",     DOCUMENT_HIGHLIGHTS,     DOCUMENT_HIGHLIGHTS.COLLECTION_ID, "collection", false),
        new CollectionScopedTable("catalog_documents",       CATALOG_DOCUMENTS,       CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, "physical_collection", false),
        // the four history tables below keep their name column (p31-checks kind HISTORY): P4.1 does not drop it, and a re-home still writes it
        new CollectionScopedTable("relevance_log",           RELEVANCE_LOG,           RELEVANCE_LOG.COLLECTION_ID, "collection", true),
        new CollectionScopedTable("search_telemetry",        SEARCH_TELEMETRY,        SEARCH_TELEMETRY.COLLECTION_ID, "collection", true),
        new CollectionScopedTable("hook_failures",           HOOK_FAILURES,           HOOK_FAILURES.COLLECTION_ID, "collection", true),
        // nexus-jqvzk, added 2026-07-30 — and MISSED by the first version of this list,
        // written 2026-07-31. Both reviewers found it independently by reading the
        // changelogs; nothing mechanical did, which is what nexus-20890's gate now fixes.
        // Same audit family as the three above, and re-homed for the same RDR-164 reason:
        // "what happened to THIS collection" (idx_gc_audit_collection) must keep answering
        // after a rename, or incident triage silently loses the collection's GC history.
        new CollectionScopedTable("gc_audit",                GC_AUDIT,                GC_AUDIT.COLLECTION_ID, "collection", true),
        // nexus-4lnn1.1.2 (RDR-230 P1.2a, vectors-054): the recall canary's persisted query ring. A derived cache of
        // one collection, so it follows a rename and a re-home with the collection. Its key (tenant_id, collection,
        // vector_digest) holds the collection, so a re-home that finds the same digest on both sides leaves the
        // source's row where it is and counts it (CollectionRehomeScope.movable derives that from the key), and the target's ring
        // may then exceed its 32 rows until its next write trims it. The foreign key to catalog_collections
        // (tenant_id, name, embedding_model) is satisfied by a rename (the new registry row is written first and
        // copies the model) and by a same-model re-home; see rehomeCollection for the cross-model case.
        new CollectionScopedTable("canary_query_ring",       CANARY_QUERY_RING,       CANARY_QUERY_RING.COLLECTION_ID, "collection", false));

    /**
     * One denorm-collection table: its rename-count key, the table, its registry id column, and the name of its
     * (legacy) collection name column. Package-private (widened from private alongside {@link
     * #COLLECTION_SCOPED_TABLES}, RDR-204 bead nexus-ft04v.3) so the ghost-sweep
     * parametrised test can read {@code countKey()}/{@code table()}/{@code nameColumn()}
     * for each entry without a reflective or copied inventory.
     */
    record CollectionScopedTable(String countKey, Table<?> table, Field<Long> collectionId, String nameColumn, boolean nameSurvives) {
        /**
         * The rows of {@code label}: by its registry id, the one column every entry keeps (RDR-229 P4.0 stage B; the name columns of ten of
         * the fourteen go in P4.1, and a read that names one fails there).
         */
        Condition named(String tenant, String label) { return collectionId.eq(CollectionIdReads.idOfLabel(tenant, label)); }

        /**
         * The name column of a table that keeps it after P4.1 (the four history tables), else null. A writer that sets the name sets it here
         * only; the other ten tables' name is the registry's by id (the W-B trigger fills it while the column exists).
         */
        @SuppressWarnings("unchecked")
        Field<String> keptName() { return nameSurvives ? (Field<String>) table.field(nameColumn) : null; }
    }

    /**
     * What a cross-model re-embed does with a table's rows that name the SOURCE collection (RDR-210
     * §"Every collection-scoped table's disposition"): {@code REPOINT} rows move to the target inside
     * each document's move transaction, {@code REBUILD} rows are made again for the target after the job
     * (they are derived from the source model's vectors), {@code LEAVE} rows stay naming the source.
     */
    enum CrossModelDisposition { REPOINT, REBUILD, LEAVE }

    /**
     * RDR-210 Phase 6 Step 1: the disposition of every entry of {@link #COLLECTION_SCOPED_TABLES}, keyed by
     * its {@code countKey}. Adding a table to the registry without a line here fails {@code
     * CrossModelDispositionParityTest}, so a new collection-scoped table cannot reach a re-embed with the
     * question unanswered (a table left out is deleted with the source, or kept naming a retired name).
     *
     * <p>{@code chunks} is LEAVE for the SOURCE rows: the move writes the target's chunks itself, and the
     * source's stay until the job deletes the source, because the reaper's floor refuses a fully reapable
     * source (210-research-18). {@code catalog_document_chunks} is REPOINT because the combined write
     * replaces a document's manifest rows with rows naming the target.
     */
    static final Map<String, CrossModelDisposition> CROSS_MODEL_DISPOSITIONS = Map.ofEntries(
        Map.entry("chunks",                  CrossModelDisposition.LEAVE),
        Map.entry("catalog_document_chunks", CrossModelDisposition.REPOINT),
        Map.entry("topic_assignments",       CrossModelDisposition.REBUILD),
        Map.entry("topics",                  CrossModelDisposition.REBUILD),
        Map.entry("taxonomy_meta",           CrossModelDisposition.REBUILD),
        Map.entry("taxonomy_centroids",      CrossModelDisposition.REBUILD),
        Map.entry("document_aspects",        CrossModelDisposition.REPOINT),
        Map.entry("document_highlights",     CrossModelDisposition.REPOINT),
        Map.entry("catalog_documents",       CrossModelDisposition.REPOINT),
        Map.entry("relevance_log",           CrossModelDisposition.LEAVE),
        Map.entry("search_telemetry",        CrossModelDisposition.LEAVE),
        Map.entry("hook_failures",           CrossModelDisposition.LEAVE),
        Map.entry("gc_audit",                CrossModelDisposition.LEAVE),
        // RDR-230: the ring holds query vectors in the SOURCE model's space. It is not copied across a re-embed;
        // the source's rows go with the source's registry row (ON DELETE CASCADE) and the target's ring refills
        // from live queries.
        Map.entry("canary_query_ring",       CrossModelDisposition.LEAVE));

    /**
     * RDR-235 (bead nexus-5r2sc.2.6): the cross-model disposition of the unconsumed {@code aspects} tasks, which
     * name their collection in a body field and so cannot be a {@link #COLLECTION_SCOPED_TABLES} entry or a line
     * of {@link #CROSS_MODEL_DISPOSITIONS} ({@code CrossModelDispositionParityTest} pins that map to four REPOINT
     * tables, and {@code nexus.tuples} has no collection column). A re-embed move rewrites a document's task to
     * name the target inside its move transaction: {@link AspectTaskRefs#rewriteCollectionForDoc}. The
     * {@code aspect_extraction_queue} table, a fifth REPOINT table until nexus-hbnml retired it, is gone from the
     * registry and the map, and the tasks stand as the fifth REPOINT line.
     */
    static final CrossModelDisposition ASPECT_TASKS_DISPOSITION = CrossModelDisposition.REPOINT;

    /**
     * The key the unconsumed {@code aspects} tasks report under: {@link BlockingTable#table()} (so a rename's
     * merge refusal names it), the rename's counts map and a re-home's per-table maps. Wire-visible.
     */
    static final String ASPECT_TASKS_KEY = "aspects_tasks";

    /**
     * The collection-keyed tables that are deliberately NOT in {@link #COLLECTION_SCOPED_TABLES} (the
     * schema-parity gate's {@code _DOCUMENTED_EXCLUSIONS}), with their cross-model disposition: {@code
     * chunk_orphaned_at} goes with the source's chunks through the chunk foreign key's cascade,
     * {@code pdf_pipeline} is a transient queue, {@code chash_remap} a permanent ledger (nexus-4nll0), and
     * {@code reembed_jobs} (nexus-f98bg, Phase 6 Step 2) the job's own record of its source and target, kept
     * after the source is deleted. {@code reembed_job_moves}, the RDR's second job table, is not here: it
     * has no collection-named column, and {@code CrossModelDispositionParityTest} requires one.
     */
    static final Map<String, CrossModelDisposition> CROSS_MODEL_DISPOSITIONS_OUTSIDE_REGISTRY = Map.of(
        "chunk_orphaned_at", CrossModelDisposition.LEAVE,
        "pdf_pipeline",      CrossModelDisposition.LEAVE,
        "chash_remap",       CrossModelDisposition.LEAVE,
        "reembed_jobs",      CrossModelDisposition.LEAVE);

    /**
     * The rename transaction refused to merge a populated retired target.
     *
     * <p>TYPED so the handler can map it to a 409 with this message intact. It was an
     * {@code IllegalStateException} for one commit, which the handler's generic catch turned
     * into {@code 500 {"error":"internal server error"}} — discarding a message that names the
     * remedy. A refusal that reads as a server bug is only half of FAIL LOUD.
     */
    public static final class CollectionMergeRefused extends RuntimeException {
        public CollectionMergeRefused(String message) { super(message); }
    }

    /**
     * nexus-sis0m.3: the rename would rewrite a document's {@code nx-note://<old>/...}
     * source_uri onto one a LIVE document elsewhere already holds. The live-URI index
     * (catalog-016) would reject the UPDATE as a 500; this names the URI instead, and the
     * handler maps it to 409. Nothing has moved when it is thrown. RDR-231: every move (rename,
     * re-home, collection update, re-embed move) throws it; {@code holder} is the live holder's
     * tumbler and the message names the operation.
     */
    public static final class SourceUriCollision extends RuntimeException {
        private final String holder;

        public SourceUriCollision(String operation, String uri, String holder, String holderCollection) {
            super(operation + " would rewrite a document's source_uri to " + uri + ", which live document "
                + holder + " in " + holderCollection + " already holds. Delete or re-title that document, then "
                + "try again.");
            this.holder = holder;
        }

        public String holder() { return holder; }
    }

    /**
     * RDR-210 Phase 6 Step 2 (bead nexus-f98bg): a rename, rehome or other name-rewriting verb touches a
     * collection that a re-embed job holds as its source or its target. The message names the job, the collection and the way out. Mapped to 409 by the handler.
     * Nothing has moved when it is thrown.
     */
    public static final class CollectionHeldByReembedJob extends RuntimeException {
        private final java.util.UUID jobId;

        public CollectionHeldByReembedJob(String message, java.util.UUID jobId) {
            super(message);
            this.jobId = jobId;
        }

        public java.util.UUID jobId() {
            return jobId;
        }
    }

    /** The advisory-lock key a re-embed job's start (exclusive) and every name-rewriting verb's guard (shared) take. */
    static String reembedGuardKey(String tenant) {
        return "reembedguard:" + tenant;
    }

    /**
     * Refuse {@code verb} (a name-rewriting operation: {@code rename}, {@code rehome}, or a satellite table's
     * rename) when a re-embed job in a lock state holds {@code from} or {@code to} as its source or its target, matched by
     * the collection's id, else by the recorded label ({@link ReembedJobHold}).
     * Rewriting a name a job is moving documents out of or into desynchronises the job from the data it holds.
     *
     * <p>Call it inside the verb's own transaction, after the verb's other locks. It takes the per-tenant guard
     * lock SHARED, the lock {@link ReembedJobRepository#start} takes exclusive, so a job cannot be started between
     * this read and the verb's commit. Lock order: the verb's own locks (sweep gates), then this one; a job's start
     * takes only this one and holds no job-row lock while it waits, and the runner's transactions never take it,
     * so there is no cycle.
     *
     * @throws CollectionHeldByReembedJob naming the job, when one holds either name
     */
    public static void refuseUnderReembedJob(DSLContext ctx, String tenant, String verb, String from, String to) {
        ctx.select(DSL.function("pg_advisory_xact_lock_shared", Object.class,
                   DSL.function("hashtext", Integer.class, DSL.val(reembedGuardKey(tenant)))))
           .fetch();
        var held = ctx.select(REEMBED_JOBS.JOB_ID, REEMBED_JOBS.STATE, LedgerLabels.label(tenant, REEMBED_JOBS.SOURCE_COLLECTION_ID),
                LedgerLabels.label(tenant, REEMBED_JOBS.TARGET_COLLECTION_ID), REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID)
            .from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(tenant))
            .and(REEMBED_JOBS.STATE.in(ReembedJobRepository.LOCK_STATES))
            .and(ReembedJobHold.holding(ctx, tenant, from, to).or(ReembedJobHold.holdingUnstamped(ctx, from, to)))
            .orderBy(REEMBED_JOBS.STARTED_AT, REEMBED_JOBS.JOB_ID)
            .limit(1)
            .fetchOne();
        if (held != null) {
            throw new CollectionHeldByReembedJob("cannot " + verb + " " + from + " to " + to + ": re-embed job "
                + held.value1() + " (" + held.value2() + ") is moving documents from " + LedgerLabels.shown(held.value3(), held.value5())
                + " to " + LedgerLabels.shown(held.value4(), held.value6()) + ". Abort or finish the job first.", held.value1());
        }
    }

    /** RLS-scoped {@link #collectionIsEmpty(DSLContext, String, String)} for callers outside a txn. */
    public boolean collectionIsEmpty(String tenant, String name) {
        return tenantScope.withTenant(tenant, ctx -> collectionIsEmpty(ctx, tenant, name));
    }

    /**
     * nexus-34wrg option (c): the four audit tables in {@link #COLLECTION_SCOPED_TABLES}
     * ({@code relevance_log}, {@code search_telemetry}, {@code hook_failures},
     * {@code gc_audit}) hold no content — they are written as a SIDE EFFECT of ordinary
     * reads and maintenance, never by a caller depositing data on purpose. A rename's
     * empty-tombstone target can read as non-empty purely because a search happened to log
     * telemetry against it, a GC pass audited it, or a hook failed against it — the refusal
     * "it still holds data" is then misleading: there is no data and no merge hazard, only
     * an audit breadcrumb. {@link #blockingTable} names WHICH table blocked so a caller can
     * tell the two apart; this set is what turns that name into an actionable distinction.
     *
     * <p><strong>NOT the nexus_diag grant allowlist</strong> (corrected 2026-08-19,
     * nexus-kgft3): an earlier revision of this changeset widened this set to {@code public}
     * and reused it directly as the set of tables {@code grants-nexus-diag-4} grants
     * {@code nexus_diag} (BYPASSRLS, cross-tenant) SELECT on. That was a premise transplant —
     * "safe to excuse from a rename's emptiness check" (this set's actual question) is not
     * the same claim as "safe for a BYPASSRLS diagnostic role to read cross-tenant" (what the
     * grant needs). See {@link #NEXUS_DIAG_READABLE_TABLES} for the latter, deliberately kept
     * as a separate, independently-verified set rather than a filtered view of this one.
     */
    static final java.util.Set<String> AUDIT_ONLY_TABLES =
        // canary_query_ring (nexus-4lnn1.1.2, RDR-230) is not an audit table but is classified here for the same
        // reason: it holds no content a merge could lose (a ring of recent query vectors, derived and refilled
        // by live queries, and removed with its registry row), so rows in it alone must not make a collection
        // read as non-empty to a rename or keep a ghost registry row alive.
        java.util.Set.of("relevance_log", "search_telemetry", "hook_failures", "gc_audit", "canary_query_ring");

    /**
     * Tables {@code grants-nexus-diag-4} grants {@code nexus_diag} (BYPASSRLS, cross-tenant)
     * direct SELECT on — verified INDIVIDUALLY at the row/write-path level, not merely
     * classified by {@link #AUDIT_ONLY_TABLES}'s "no content" label (those are different
     * questions; see that field's own javadoc). {@code relevance_log} is not repeated here:
     * it is already granted by {@code grants-nexus-diag-3} as a CHASH_BEARING_TABLE
     * (src/nexus/db/chash_tables.py).
     *
     * <ul>
     *   <li>{@code search_telemetry.query_hash} is a genuine sha256 the caller pre-hashes,
     *       never raw query text (confirmed by reading {@code TelemetryHandler}).</li>
     *   <li>{@code gc_audit.chashes} was investigated after nexus-kgft3 claimed it embeds
     *       document titles: {@code gc_quarantine_orphans}'s in-memory sample DOES carry a
     *       {@code title} field, but the INSERT into {@code gc_audit} extracts only the chash
     *       ({@code jsonb_agg(elem->>'chash')}, catalog-033-gc-audit-producers.xml) — title
     *       never reaches the persisted row. Confirmed false positive, closed 2026-08-19.</li>
     *   <li>{@code gc_audit.details} DOES carry titles and source paths: the reaper's refusal
     *       sample (ChunkReaper.sampleRow, since nexus-2x9xa). So {@code grants-nexus-diag-4}
     *       grants every gc_audit column but {@code details} (nexus-edchb).</li>
     * </ul>
     *
     * <p><strong>{@code hook_failures} is deliberately EXCLUDED, not omitted by
     * oversight — do not re-add it for symmetry.</strong> {@code hook_registry.fire_single}
     * (src/nexus/hook_registry.py) passes full document content into every post-store hook;
     * on failure, {@code _record_hook_failure} persists {@code str(exc)[:2000]} verbatim.
     * A Postgres DETAIL clause or a parse error can echo document text into
     * {@code hook_failures.error}, and {@code nexus_diag} is BYPASSRLS — a leak there crosses
     * every tenant (code-review-expert finding, T2
     * {@code nexus/2026-08-19-code-review-gc-audit-diag-grant-fix} [22860]). Re-adding it
     * requires scrubbing that capture site first (or auditing the exception surface the hook
     * set can actually raise) — that precondition, not a tracking ticket, is what gates it.
     */
    public static final java.util.Set<String> NEXUS_DIAG_READABLE_TABLES =
        java.util.Set.of("search_telemetry", "gc_audit");

    /**
     * nexus-34wrg option (c): which table blocked an emptiness check, and whether it is one
     * of the audit-only tables (no content — see {@link #AUDIT_ONLY_TABLES}). Self-describing
     * so a caller (the rename handler, {@link #CollectionMergeRefused}) never has to know the
     * audit-table set itself to render an accurate message.
     */
    public record BlockingTable(String table, boolean auditOnly) {
        /** Human-readable clause for a refusal message: "real data in 'x'" or "an audit trail entry in 'x' (no content)". */
        public String describe() {
            return auditOnly
                ? "an audit trail entry in '" + table + "' (no content — it is written as a "
                  + "side effect of reads/maintenance, not a merge hazard)"
                : "real data in '" + table + "'";
        }
    }

    /**
     * RLS-scoped {@link #blockingTable(DSLContext, String, String)} for callers outside a txn
     * (nexus-34wrg option (c)).
     */
    public java.util.Optional<BlockingTable> blockingTable(String tenant, String name) {
        return tenantScope.withTenant(tenant, ctx -> blockingTable(ctx, tenant, name));
    }

    /**
     * The first table in {@link #COLLECTION_SCOPED_TABLES} (in list order) holding a row
     * for {@code name}, or empty if none does — the diagnostic form {@link
     * #collectionIsEmpty} collapses to a boolean. nexus-34wrg option (c): a bare "not empty"
     * refusal cannot tell an operator whether a real-data table is populated or only an
     * audit table logged against the name in passing; naming the table lets the caller
     * decide.
     */
    java.util.Optional<BlockingTable> blockingTable(DSLContext ctx, String tenant, String name) {
        BlockingTable auditHit = null;
        for (CollectionScopedTable t : COLLECTION_SCOPED_TABLES) {
            if (ctx.fetchExists(ctx.selectOne().from(t.table()).where(t.named(tenant, name)))) {
                BlockingTable hit = new BlockingTable(t.countKey(), AUDIT_ONLY_TABLES.contains(t.countKey()));
                if (!hit.auditOnly()) {
                    return java.util.Optional.of(hit);
                }
                // The audit tables trail the list, so a non-audit table (or the tasks below) still outranks one.
                if (auditHit == null) {
                    auditHit = hit;
                }
            }
        }
        // RDR-235 (nexus-5r2sc.2.6): an unconsumed aspects task naming the collection is content, under its own
        // key, and never audit-only. It is not a registry table (the collection is a field of the task body),
        // so it is asked here, after the registry's non-audit tables and before the audit breadcrumbs.
        if (AspectTaskRefs.countNaming(ctx, tenant, name) > 0) {
            return java.util.Optional.of(new BlockingTable(ASPECT_TASKS_KEY, false));
        }
        return java.util.Optional.ofNullable(auditHit);
    }

    /**
     * True if {@code name} holds no row in ANY table listed in {@link #COLLECTION_SCOPED_TABLES}
     * — which is, by construction, exactly the set {@code renameCollectionTxn} step 2 re-homes.
     *
     * <p>The scope is stated as "the re-home set", NOT as "no data of any kind". An earlier
     * javadoc made the universal claim while the body enumerated five of seventeen tables,
     * and a reader trusting the sentence would not have re-checked the list. Deliberate
     * exclusions are enumerated on {@link #COLLECTION_SCOPED_TABLES} and gated by
     * {@code test_collection_scoped_tables_schema_parity.py}.
     *
     * <p>RLS-scoped, and evaluated in the CALLER's {@code ctx} so it sees that transaction's
     * uncommitted writes. It does NOT freeze a snapshot: the engine runs READ COMMITTED
     * (no isolation override in {@code TenantScope}), where every statement takes a FRESH
     * snapshot. So a concurrent committed INSERT can land between this check and the step 2
     * UPDATEs that follow it. That window is narrow and intra-transaction, but it is real —
     * an earlier version of this javadoc claimed the check "shares the caller's snapshot",
     * which would have made it look airtight. Overstating a guarantee in a comment is the
     * documented tell of all three failed attempts at this guard; do not restore it.
     *
     * <p>nexus-v6za0: this is the real precondition for reviving a retired registry row.
     * Two earlier fixes tried to infer it from {@code superseded_by} — first via liveness,
     * then via identity — and both leaked, because {@code renameCollectionTxn} step 3 and
     * {@link #supersedeCollection} write that column identically. A rename tombstone is
     * empty because its children were re-homed first; a supersede tombstone keeps
     * everything, because supersede is a pure UPDATE. The column cannot tell them apart.
     * Ask the data instead.
     */
    private boolean collectionIsEmpty(DSLContext ctx, String tenant, String name) {
        return blockingTable(ctx, tenant, name).isEmpty();
    }

    /**
     * True when a NON-audit table in {@link #COLLECTION_SCOPED_TABLES} holds a row
     * for {@code name} — {@link #collectionIsEmpty} with the {@link #AUDIT_ONLY_TABLES}
     * left out of the question. The ghost sweep's predicate
     * ({@link #sweepGhostsAndMarkDormant}): a registry row nothing but an audit
     * breadcrumb names holds no content, so there is nothing to keep the row for,
     * and the breadcrumb itself carries no FK and outlives the row by design. The
     * rename and delete refusals keep the strict form on purpose — there the
     * caller is told WHICH table blocked and decides ({@link BlockingTable}).
     * Same RLS scope and same READ COMMITTED window as {@link #collectionIsEmpty}.
     */
    private boolean collectionHoldsContent(DSLContext ctx, String tenant, String name) {
        for (CollectionScopedTable t : COLLECTION_SCOPED_TABLES) {
            if (AUDIT_ONLY_TABLES.contains(t.countKey())) {
                continue;
            }
            if (ctx.fetchExists(ctx.selectOne().from(t.table()).where(t.named(tenant, name)))) {
                return true;
            }
        }
        // RDR-235 (nexus-5r2sc.2.6): an unconsumed aspects task naming the collection is content (not an audit
        // breadcrumb), so a registry row a queued task names is not swept as a ghost.
        return AspectTaskRefs.countNaming(ctx, tenant, name) > 0;
    }

    /**
     * {@link #collectionHoldsContent} for the registry row {@code id}: the rows of THAT row, not of whichever row its label resolves to. From
     * step 5 a tombstone and a live row share a label, and the label's content is the live row's. {@code labelResolvesHere} says whether
     * {@code label} resolves to this row (it is the live row, or no live row bears the label); only then does an aspects task naming the label count
     * as this row's content, for a task names a label.
     */
    private boolean collectionHoldsContentById(DSLContext ctx, String tenant, long id, String label, boolean labelResolvesHere) {
        for (CollectionScopedTable t : COLLECTION_SCOPED_TABLES) {
            if (AUDIT_ONLY_TABLES.contains(t.countKey())) {
                continue;
            }
            if (ctx.fetchExists(ctx.selectOne().from(t.table()).where(t.collectionId().eq(id)))) {
                return true;
            }
        }
        return labelResolvesHere && AspectTaskRefs.countNaming(ctx, tenant, label) > 0;
    }

    /** The source_uri column of a collection-scoped table that carries one, else null. */
    private static Field<String> noteUriColumn(CollectionScopedTable t) {
        if (t.table() == CATALOG_DOCUMENTS) return CATALOG_DOCUMENTS.SOURCE_URI;
        if (t.table() == DOCUMENT_ASPECTS) return DOCUMENT_ASPECTS.SOURCE_URI;
        if (t.table() == DOCUMENT_HIGHLIGHTS) return DOCUMENT_HIGHLIGHTS.SOURCE_URI;
        return null;
    }

    /**
     * The rename's one transaction: the shared refusals (sweep gates, re-embed job, model token, live or populated target), then P3.7's one-row
     * body, both inside {@link RenameGuard#runRename}, which refuses before either runs when gate 3 has not latched ({@code gate3_latch}).
     * The whole transaction is retried on 40P01 ({@code manifestWriteTxn}).
     */
    private RenameOutcome renameOneRow(String tenant, String oldName, String newName, Long requestedSourceId,
                                       String expectedTargetSupersededBy, String newContentTypeOrNull, String newOwnerIdOrNull,
                                       String newNameEmbeddingModelOrNull, String[] tupleOut) {
        RenameOutcome[] out = new RenameOutcome[1];
        return renameGuard.runRename(work -> manifestWriteTxn(tenant, "catalog.renameCollection " + oldName, work), ctx -> {
            CollectionRenameChecks.shared(this, ctx, tenant, oldName, newName, expectedTargetSupersededBy, newNameEmbeddingModelOrNull);
            renameGuard.oneRow(ctx, tenant, oldName, newName,
                new OneRowRename.Request(requestedSourceId, newContentTypeOrNull, newOwnerIdOrNull, tupleOut,
                    locked -> CollectionRenameChecks.target(this, locked, tenant, newName, expectedTargetSupersededBy)), out);
            return out[0];
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // COLLECTION RE-HOME (nexus-wsx4l)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * What a re-home left at the source — the pollable half of the operation.
     *
     * <p>THIS IS READ SEPARATELY FROM THE WRITE, and that is the whole point rather
     * than an ergonomic preference. A measured re-home of the real owner-1.1 source
     * takes 169 s (46,034 code chunks at 128 s, 6,309 docs chunks at 39 s; the cost
     * is the FK cascade firing for ~95k dependent rows) against an edge read deadline
     * of about 30 s, so the caller is ALWAYS cut long before the work ends and a
     * return value can never reach them. The engine finishes anyway — verified on
     * this handler by {@code CatalogHandlerRehomeTest#clientCutMidRequest_
     * transactionStillCommits} and independently observed in production on
     * VectorHandler (2026-09-16: 28 s of work after the edge logged 499, all 41,032
     * rows committed) — so the caller submits, gets cut, and reads this afterwards.
     *
     * @param remainingRows     rows still naming the source across every
     *                          {@link #COLLECTION_SCOPED_TABLES} entry; the one
     *                          quantity a caller polls to decide the move is finished
     * @param remainingByTable  the same broken out per table, so "not done" names
     *                          which table is not done
     */
    public record RehomeStatus(int remainingChunks, int remainingDocuments, int remainingRows,
                               int remainingMovableRows,
                               Map<String, Integer> remainingByTable) {

        /**
         * True when nothing this operation CAN STILL MOVE names the source.
         *
         * <p>Keyed on {@code remainingMovableRows}, not {@code remainingRows},
         * and the difference is a defect this shipped with (found in production
         * by conexus-2e on the owner-1.1 repair, 2026-09-16). Merge-and-report
         * leaves colliding rows at the source BY DESIGN, so on any estate where
         * anything collides {@code remainingRows} never reaches zero and a
         * caller looping on {@code done()} — which this contract names as its
         * terminator — spins forever against a finished move. The real repair
         * parked 31 {@code search_telemetry} rows and {@code done()} stayed
         * false indefinitely; the operator had to invent "remaining_rows
         * stopped decreasing" to stop cleanly. A terminator the operation
         * guarantees will never be reached is not a contract.
         */
        public boolean done() { return remainingMovableRows == 0; }
    }

    /**
     * What one re-home moved, and what it deliberately did not.
     *
     * @param leftBehindByTable rows this operation REFUSED TO MOVE because moving
     *                          them would have collided with a row already at the
     *                          target, per table. Empty when nothing collided. This is
     *                          reported rather than silently dropped: the colliding
     *                          tables are audit tables, and {@code ON CONFLICT DO
     *                          NOTHING} there is exactly the silent loss {@code
     *                          gc_audit} exists to prevent (Sam's ruling 2026-09-16,
     *                          "move and report").
     */
    public record RehomeResult(int movedChunks, int movedDocuments,
                               Map<String, Integer> movedByTable,
                               Map<String, Integer> leftBehindByTable,
                               RehomeStatus status) {}

    /** The re-home refused, with the reason in the message. Mapped to 409 by the handler. */
    public static final class RehomeRefused extends RuntimeException {
        public RehomeRefused(String message) { super(message); }
    }

    /**
     * The two tables whose collection name the FK cascade carries when the chunks move, so the
     * move loop skips them, named once so {@link #rehomeCollection} cannot drift from the
     * constraints it relies on. Both are ON UPDATE CASCADE with {@code nexus.chunks} as
     * parent: {@code fk_catalog_chunks_chunk} (catalog-029) and {@code topic_assignments_chunk_fk}
     * (taxonomy-012). Moving either in the loop would duplicate work the database already did
     * and can conflict with the cascade mid-statement. The cascade carries the name, not the id:
     * {@link #rehomeCollection} writes the target's id on the carried rows after the loop (the
     * manifest inline, with the label as well; the topic assignments and {@code chunk_orphaned_at}
     * through {@code CollectionRehomeScope#repairCascaded}, which from gate 3 writes the label too).
     */
    private static final java.util.Set<String> CASCADE_CARRIED_TABLES =
        java.util.Set.of("catalog_document_chunks", "topic_assignments");

    /**
     * Move collection {@code source} onto the LIVE collection {@code target}, whole,
     * in ONE transaction (nexus-wsx4l).
     *
     * <p>WHY THIS EXISTS, since {@link #renameCollection} already moves a collection:
     * neither of that method's branches can move a populated source onto a live,
     * chunk-empty target, which is the shape the owner-1.1 repair needs. The canonical
     * branch requires the target absent or retired, and retiring a live target runs
     * into {@link #blockingTable} — for the real targets that guard names {@code
     * topics}, which is NOT an audit table, so the refusal is not merely "you would
     * lose audit history". A live target is refused outright (nexus-avjrb; the RDR-162
     * cross-model COPY branch that once repointed {@code catalog_document_chunks} there,
     * and would have violated {@code fk_catalog_chunks_chunk} at COMMIT for a chunk-empty
     * target, is gone).
     *
     * <p>THE MECHANISM IS THAT SAME FK. An UPDATE of {@code chunks.collection} carries
     * the manifest's and the topic assignments' collection name atomically, with no
     * intermediate violating state, so the move loop skips those two (see {@link
     * #CASCADE_CARRIED_TABLES}) and this method gives the carried rows the target's id afterwards.
     * Everything else in {@link #COLLECTION_SCOPED_TABLES}
     * gets its own UPDATE in the same transaction — including {@code
     * catalog_documents.physical_collection}, which carries no FK at all.
     *
     * <p><b>THIS IS A MERGE, NOT A RENAME, AND THAT IS THE HARD PART.</b> The target is
     * live and already populated in its own audit tables, which is precisely the case
     * {@code renameCollectionTxn}'s emptiness precondition exists to refuse (see the
     * branch-selector comment there: "a populated non-live target ... the canonical
     * branch would merge them"). So a row moved here can COLLIDE with a row already at
     * the target. Measured on a PITR fork of production, 2026-09-16: the naive whole-set
     * UPDATE fails outright with {@code search_telemetry_pk}, because that table carries
     * {@code collection} IN ITS PRIMARY KEY and both sides hold rows. Every other
     * populated table keys on a surrogate id and merges cleanly.
     *
     * <p>MOVE AND REPORT is the ruling (Sam, 2026-09-16). A colliding row is left where
     * it is and COUNTED in {@link RehomeResult#leftBehindByTable}, never dropped. The
     * collision test is derived from each table's own unique keys rather than
     * hard-coded to {@code search_telemetry}, so a table that GAINS a {@code
     * collection}-bearing constraint later is handled without anyone remembering to
     * come back here — that drift is the failure mode {@link #COLLECTION_SCOPED_TABLES}
     * itself exists to prevent.
     *
     * <p>AFTERWARDS THE SOURCE PERSISTS. It is left registered and empty of content,
     * holding only whatever collided. Do not write that the ghost sweep will reclaim
     * it: {@code ensureGhostSweepRanOnce} is at-most-once per tenant for the life of
     * the estate (durable {@code rdr204_ghost_sweep_v1} marker in {@code
     * nexus.catalog_meta}), and production has already spent it — see nexus-29drn.
     *
     * <p><b>A CALLER LOOPING THIS MUST WAIT ON THE DATABASE, NEVER ON A CLOCK.</b>
     * The obvious loop — submit, sleep a few seconds, submit again — builds a
     * LOCK CONVOY, and the first operator to run this built one (conexus-2e, the
     * owner-1.1 repair, 2026-09-16): after a call was cut by the edge they waited
     * a fixed 5 s and submitted the next batch, but the cut call was still
     * COMMITTING server-side, so three {@code UPDATE nexus.chunks SET collection}
     * statements stacked — one working at 81 s and two blocked on
     * {@code Lock/transactionid} and {@code Lock/tuple}. Postgres serialized them
     * and they completed correctly, so it cost throughput rather than
     * correctness, but it would have piled up across sixty calls. Poll
     * {@code pg_stat_activity} for active re-home UPDATEs and submit only at
     * zero. The cut response says nothing about whether the work finished; that
     * is what {@link #rehomeStatus} is for.
     *
     * @throws RehomeRefused if source and target are the same, or either is not a
     *                       registered live collection
     */
    public RehomeResult rehomeCollection(String tenant, String source, String target) {
        // nexus-wbfpw.71: a re-home UPDATEs chunks.collection with no audit row; refused on a quarantine name.
        // RDR-229 P2.5: each end by its row, a row-less target by its prefix (see renameCollection).
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "rehome", source);
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "rehome", target);
        if (source.equals(target)) {
            throw new RehomeRefused("source and target are the same collection: " + source);
        }
        // nexus-wbfpw.66: the chunks UPDATE below carries catalog_document_chunks.collection through the
        // fk_catalog_chunks_chunk ON UPDATE CASCADE, so the move loop writes manifest rows (and fires
        // vectors-021-3's chunk-locking trigger) without naming the table, and the UPDATE after the loop that gives the carried
        // rows the target's id does name it; whole transaction retried on
        // 40P01. `moved` and `leftBehind` are built inside the lambda, so each attempt starts empty.
        // RDR-229 P3.5a (RenameFollow, for two collections): the gates are keyed by label and the rows are read by id, so a rename of either
        // end that the read finds sends the transaction round again with the CURRENT labels' gates first, never a gate after the rows
        final String[] gateLabels = {source, target};
        for (int follows = 0; ; follows++) {
          try {
        return manifestWriteTxn(tenant, "catalog.rehomeCollection " + source, ctx -> {
            // Same gate, same order, same reason as renameCollectionTxn: this
            // bulk-repoints the manifest's collection (via the cascade) and so shares
            // the manifest-INSERT hazard class against a concurrent sweep of either
            // endpoint. Sorted so two concurrent operations sharing an endpoint acquire
            // in one consistent global order.
            for (String c : java.util.stream.Stream.of(gateLabels[0], gateLabels[1]).sorted().distinct().toList()) {
                acquireSweepGateShared(ctx, tenant, c);
            }
            // RDR-210 Phase 6 Step 2 (bead nexus-f98bg): a re-home files the source's rows under the target, so it
            // moves a collection a re-embed job is draining or filling out from under the job. Refused, 409 naming
            // the job, whichever role the held name has (the source being moved out, the target being moved onto).
            refuseUnderReembedJob(ctx, tenant, "rehome", gateLabels[0], gateLabels[1]);
            // RDR-229 P3.5a (a re-home is a WRITER, not a retiring verb: it retires nothing): both registry rows FOR KEY SHARE in one
            // statement in id order (a retiring verb's order), AFTER the gates above and before any row work. The scope is built from
            // these locked rows, never from a name lookup, so a request by id whose id was freed and its label taken again in the gap
            // is the typed 404, a retired row the typed 409, and a concurrent supersede or rename of either end waits for this
            // transaction (it takes the row FOR UPDATE; the gates it shares with us do not exclude it).
            try {
                CollectionRegistry.requireAllForWrite(ctx, tenant, List.of(source, target));
            } catch (UnregisteredCollectionException none) {
                // a label with no row (the single-label path of requireAllForWrite refuses it): the helper below refuses that end as it always did.
                // It reads the other end one row after the first, not in id order; harmless, because this path always ends in that refusal
                // and the transaction takes no write before it.
            }
            final CollectionRow sourceRow = lockedLiveCollection(ctx, tenant, source, "source");
            final CollectionRow targetRow = lockedLiveCollection(ctx, tenant, target, "target");
            if (sourceRow.collectionId() == targetRow.collectionId()) {
                throw new RehomeRefused("source and target are the same collection: " + sourceRow.label());
            }
            // the id is the identity: the rows are read and written under the locked rows' CURRENT labels
            final String src = sourceRow.label();
            final String tgt = targetRow.label();
            if (!src.equals(gateLabels[0]) || !tgt.equals(gateLabels[1])) {
                // a rename landed since the gates were taken: the gates of the labels the rows bear now come first on the next attempt
                gateLabels[0] = src;
                gateLabels[1] = tgt;
                throw new RenameFollow.Moved(src);
            }
            // RDR-229 P3.5a (linda's ruling R-B): the ids of the locked rows scope every read and write of this re-home (a
            // one-row rename leaves the names stale; P4.0 stage B: and P4.1 drops the name columns).
            CollectionRehomeScope scope = CollectionRehomeScope.ofLocked(sourceRow, targetRow);
            // RDR-225 (nexus-3wh8d.13): the chunk UPDATE below files the source's chunk rows under the
            // target, and a chunk keeps its collection's embedding model (the composite foreign key to
            // catalog_collections, and the partition the row lives in). Across models that UPDATE cannot
            // succeed, so refuse it up front naming both models, rather than let PostgreSQL abort the
            // transaction on a constraint named for a partition. A source with no chunk rows moves
            // everything else whatever its model.
            String sourceModel = scope.sourceModel(ctx, tenant);
            String targetModel = scope.targetModel(ctx, tenant);
            if (!sourceModel.equals(targetModel)
                    && ctx.fetchExists(ctx.selectOne().from(CHUNKS).where(scope.sourceChunks()))) {
                // The typed exception, not RehomeRefused: HttpUtil.sendTypedDbError answers it as a 409
                // carrying reason=collection_model_mismatch, the contract the route documents.
                throw new CollectionModelMismatchException(src, sourceModel, tgt, targetModel);
            }
            // nexus-4lnn1.1.2 (RDR-230): the recall canary's query ring names its collection AND its model through a
            // foreign key to the registry, so its rows cannot move to a collection of another model, and they are
            // vectors of the wrong space for it. The chunks guard above does not reach a source that holds only a
            // ring (every other model-keyed table is reached through chunks), so drop the source's ring here rather
            // than fail the whole re-home on the foreign key. It is a derived cache that refills from live queries.
            if (!sourceModel.equals(targetModel)) {
                ctx.deleteFrom(CANARY_QUERY_RING).where(CANARY_QUERY_RING.TENANT_ID.eq(tenant))
                    .and(scope.atSource(CANARY_QUERY_RING.COLLECTION_ID))   // by the source's id (CollectionRehomeScope)
                    .execute();
            }
            // RDR-231: the move rewrites note URIs from source to target (moveScopedTable). If a live
            // document would land on a URI a live document already holds, nothing moves: chunks and
            // manifest rows move by table and are keyed by chash, so one document cannot be held back.
            scope.requireUrisFree(ctx, tenant, "re-homing " + src + " onto " + tgt);

            Map<String, Integer> moved = new LinkedHashMap<>();
            Map<String, Integer> leftBehind = new LinkedHashMap<>();
            // RDR-235 (nexus-5r2sc.2.6): the source's unconsumed aspects tasks (available, claimed and dead) are
            // re-homed with it, every one movable (a task's id comes from its doc_id, so none can collide). BEFORE
            // the loop, which writes document_aspects: the tuple row locks come first.
            moved.put(ASPECT_TASKS_KEY, scope.sourceMatchesNothing() ? 0 : AspectTaskRefs.rewriteCollection(ctx, tenant, src, tgt));
            // RDR-229 P3.1: the moved rows take the target's id with its name; the rows the chunk cascade carried
            // (the manifest, the topic assignments, chunk_orphaned_at) are given it afterwards.
            final Long targetId = scope.targetId();
            for (CollectionScopedTable t : COLLECTION_SCOPED_TABLES) {
                if (CASCADE_CARRIED_TABLES.contains(t.countKey())) {
                    continue;
                }
                moved.put(t.countKey(), moveScopedTable(ctx, t, scope, targetId, leftBehind));
            }
            // The manifest rows the chunk cascade carried to the target (ManifestInsertGateTest: pinned writer). Written by the target's id alone
            // (RDR-229 P4.1 A3b): while the name column exists the W-B trigger gives a row whose id moved the stored name of its chunk, which the chunk
            // update above has just moved to the target's label (the chunk's own trigger), so the mover depends on no foreign key's cascade and names no column P4.1 drops.
            ctx.update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, targetId)
                .where(scope.cascadedManifest(tenant, CATALOG_DOCUMENT_CHUNKS.TENANT_ID,
                    CATALOG_DOCUMENT_CHUNKS.CHASH, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, targetId)).execute();
            scope.repairCascaded(ctx, tenant, targetId);
            return new RehomeResult(
                moved.getOrDefault("chunks", 0),
                moved.getOrDefault("catalog_documents", 0),
                moved, leftBehind, rehomeStatus(ctx, tenant, scope));
        });
          } catch (RenameFollow.Moved moved) {
              if (follows >= 5) {
                  throw RenameBusyException.renamedRepeatedly(follows + 1);
              }
          }
        }
    }

    /**
     * What still names {@code source} — the cheap read a caller polls after its
     * connection is cut. RLS-scoped wrapper over {@link #rehomeStatus(DSLContext, String,
     * String, String)}; see {@link RehomeStatus} for why this is a separate call at all.
     */
    public RehomeStatus rehomeStatus(String tenant, String source) {
        return rehomeStatus(tenant, source, null);
    }

    /** {@link #rehomeStatus(String, String)} that can also say what is STUCK, given the target. */
    public RehomeStatus rehomeStatus(String tenant, String source, String target) {
        return tenantScope.withTenant(tenant, ctx ->
            rehomeStatus(ctx, tenant, CollectionRehomeScope.resolve(ctx, tenant, source, target)));
    }

    /**
     * @param target the collection a re-home would move {@code source} onto, or
     *        null when the caller has not named one. The movable count needs it:
     *        whether a row can move is a question about what is ALREADY AT THE
     *        TARGET, so "what is left" and "what is stuck" are different
     *        questions and only the second needs a target. With null, movable
     *        equals remaining — nothing is known to be stuck.
     */
    private RehomeStatus rehomeStatus(DSLContext ctx, String tenant, CollectionRehomeScope scope) {
        final String target = scope.target();
        Map<String, Integer> byTable = new LinkedHashMap<>();
        int total = 0;
        int movable = 0;
        // RDR-235 (nexus-5r2sc.2.6): the unconsumed aspects tasks naming the source count toward what still names
        // it, and every one of them is movable (no collision is possible).
        int tasks = scope.sourceMatchesNothing() ? 0 : AspectTaskRefs.countNaming(ctx, tenant, scope.source());
        if (tasks > 0) {
            byTable.put(ASPECT_TASKS_KEY, tasks);
        }
        total += tasks;
        movable += tasks;
        for (CollectionScopedTable t : COLLECTION_SCOPED_TABLES) {
            int n = ctx.fetchCount(t.table(), scope.atSource(t));
            if (n > 0) {
                byTable.put(t.countKey(), n);
            }
            total += n;
            movable += target == null
                ? n
                : ctx.fetchCount(t.table(), scope.movable(ctx, t));
        }
        // Spelled as selectCount().from(...) rather than fetchCount(TABLE, cond) so the
        // TombstoneFilterGateTest scan can SEE these two reads: it recognizes a literal
        // table identifier next to a jOOQ initiator, and the terser form is invisible to
        // it. Being policed (and carrying an exemption that states why tombstones are
        // deliberately counted) beats being unpoliced by accident.
        return new RehomeStatus(
            ctx.selectCount().from(CHUNKS)
               .where(scope.sourceChunks()).fetchOne(0, Integer.class),
            ctx.selectCount().from(CATALOG_DOCUMENTS)
               .where(scope.sourceDocuments()).fetchOne(0, Integer.class),
            total, movable, byTable);
    }

    /** Refuse unless {@code name} is a registered, live (non-superseded) collection. */
    /**
     * The registry row of {@code name} as the re-home's transaction holds it ({@code FOR KEY SHARE}, from
     * {@link CollectionRegistry#requireAllForWrite}), refused the way {@link #requireLiveCollection} refuses when there is none or it is
     * a tombstone. A request by id has already answered its typed 404 or 409 in the read.
     */
    private static CollectionRow lockedLiveCollection(DSLContext ctx, String tenant, String name, String role) {
        CollectionRow row;
        try {
            row = CollectionRegistry.requireForWrite(ctx, tenant, name);
        } catch (UnregisteredCollectionException none) {
            row = null;
        }
        if (row == null || row.isSuperseded()) {
            throw new RehomeRefused(role + " collection " + name
                + " is not a registered live collection; a re-home moves between two live "
                + "registry rows and never creates, revives or retires one.");
        }
        return row;
    }

    /**
     * Move one table's rows from {@code source} to {@code target}, skipping any row
     * whose move would collide with a row already at the target, and recording the
     * skipped count in {@code leftBehind}. Returns the number actually moved.
     *
     * <p>The collision predicate is DERIVED from the table's own unique keys: for each
     * key that contains the collection column, a row is excluded when the target
     * already holds a row agreeing on every OTHER column of that key. A table with no
     * collection-bearing key cannot collide and takes a plain UPDATE.
     *
     * <p>Deriving it beats listing the colliding tables. Today only {@code
     * search_telemetry} collides on this estate ({@code taxonomy_meta} and {@code
     * taxonomy_centroids} also carry {@code collection} in their keys but hold no
     * source rows, so they never fire), and a hard-coded list would be correct until
     * the day a changeset adds a constraint — which is the same drift
     * {@link #COLLECTION_SCOPED_TABLES} was introduced to stop after two literals
     * disagreed 17-vs-5.
     *
     * <p>TOMBSTONES MOVE TOO, deliberately, and nothing polices that here. This loop
     * addresses tables through {@code t.table()} rather than by literal identifier, so
     * {@code TombstoneFilterGateTest}'s scan — which keys on a literal table name next
     * to a jOOQ initiator — cannot see it and will never flag it. That is a blind spot
     * in the gate rather than a clean bill of health (nexus-571e6), so state the
     * intent here: a re-home must move ALL rows under the source name, tombstoned or
     * not, exactly as {@code renameCollectionTxn} does. {@code nexus.chunks} carries no
     * {@code deleted_at} to filter on in any case, so filtering the document side alone
     * would move a tombstoned document's chunks while its own row stayed behind.
     */
    private int moveScopedTable(DSLContext ctx, CollectionScopedTable t, CollectionRehomeScope scope,
                                Long targetId, Map<String, Integer> leftBehind) {
        final String source = scope.source();
        final String target = scope.target();
        int replacedAtTarget = scope.beforeMove(ctx, t);   // nexus-8ps97: the target's rows a movable source row of the same document beats go first (document_aspects only)
        if (replacedAtTarget > 0) {
            log.info("event=rehome_aspect_rows_replaced source={} target={} replaced_at_target={}", source, target, replacedAtTarget);
        }
        Condition where = scope.movable(ctx, t);
        // the id; the name too only where the table keeps one after P4.1 (the history tables), the other ten take the registry's name from the id
        var set = ctx.update(t.table()).set(t.collectionId(), targetId);
        Field<String> keptName = t.keptName();
        if (keptName != null) {
            set = set.set(keptName, target);
        }
        Field<String> uri = noteUriColumn(t);
        if (uri != null) {
            // RDR-231: a moved note's URI names its new collection, in the same UPDATE.
            set = set.set(uri, NoteUri.moveTo(uri, source, target));
        }
        int movedRows = set.where(where).execute();
        // Whatever still names the source in a table we just moved is, by construction,
        // a row the collision predicate excluded. Count it so "done" can never be read
        // as "nothing was left behind".
        int stillHere = ctx.fetchCount(t.table(), scope.atSource(t));
        if (stillHere > 0) {
            leftBehind.put(t.countKey(), stillHere);
        }
        return movedRows;
    }

    // ══════════════════════════════════════════════════════════════════════════
    // META
    // ══════════════════════════════════════════════════════════════════════════

    public void setMeta(String tenant, String key, String value) {
        tenantScope.withTenant(tenant, ctx -> {
            ctx.insertInto(CATALOG_META, CATALOG_META.TENANT_ID, CATALOG_META.KEY, CATALOG_META.VALUE)
               .values(tenant, key, value)
               .onConflict(CATALOG_META.TENANT_ID, CATALOG_META.KEY)
               .doUpdate()
               .set(CATALOG_META.VALUE, EX_META_VAL)
               .execute();
            return null;
        });
    }

    public String getMeta(String tenant, String key) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CATALOG_META.VALUE).from(CATALOG_META).where(CATALOG_META.KEY.eq(key)).fetchOne();
            return r != null ? r.value1() : null;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // RDR-204 PHASE 1 — GHOST SWEEP + DORMANT MARKING (bead nexus-ft04v.3)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Marker key in {@link #setMeta}/{@link #getMeta}'s {@code nexus.catalog_meta}
     * (per-tenant key/value table, catalog-001 baseline) guarding {@link
     * #ensureGhostSweepRanOnce}. Versioned deliberately (bead nexus-ft04v.3's own
     * DECISIONS): bumping the suffix is how a FUTURE job forces a deliberate re-run
     * across every tenant, without touching this one's logic.
     */
    private static final String GHOST_SWEEP_META_KEY = "rdr204_ghost_sweep_v1";

    /**
     * In-process fast path in front of {@link #GHOST_SWEEP_META_KEY}: once a tenant
     * has been checked THIS process (swept, or found already marked from a prior
     * boot), every later call for the same tenant costs nothing — no {@link
     * #getMeta} round trip at all. Instance-scoped, not static: this class has
     * exactly one live instance per process (see {@code NexusService.catalogRepo}),
     * so instance scope already gives "once per tenant per process" without the
     * cross-test-class JVM leakage a {@code static} set would risk (integration
     * tests construct a fresh {@code CatalogRepository} per test class, and a
     * static set would let one class's tenant id silently short-circuit another's).
     */
    private final Set<String> ghostSweepCheckedTenants = java.util.concurrent.ConcurrentHashMap.newKeySet();

    /**
     * The per-tenant, at-most-once-per-process trigger for {@link
     * #sweepGhostsAndMarkDormant} (RDR-204 Technical Design step 3, bead
     * nexus-ft04v.3). The intended caller is {@code AuthFilter.doFilter} — the
     * single per-request choke point where EVERY {@code /v1/*} route resolves its
     * tenant, which makes this run at that tenant's first authenticated request
     * after the process boots, whichever route that happens to be. This is
     * deliberately NOT "first catalog/vector request": the bead's own DECISIONS
     * (T2 {@code nexus_rdr/204-research-17}) retired tenant enumeration entirely —
     * {@code catalog_collections}/{@code catalog_meta} are FORCE RLS and {@code
     * nexus_svc} is NOBYPASSRLS, so there is no primitive that lists tenants; a
     * tenant that never sends a request is never swept because it never needs to
     * be.
     *
     * <p>Two gates, cheapest first: {@link #ghostSweepCheckedTenants} (in-process;
     * every request after the first for a tenant costs nothing), then the durable
     * {@link #GHOST_SWEEP_META_KEY} marker in {@code nexus.catalog_meta} (one
     * {@link #getMeta} read; makes a SECOND process boot a no-op for a tenant
     * already swept in a prior boot).
     *
     * <p>NEVER fails the calling request: every {@link RuntimeException} here is
     * caught and logged, and the in-process gate is released so the NEXT request
     * for the same tenant retries. A failure never reaches {@link #setMeta}, so a
     * retry always re-attempts the full sweep — nothing is marked done on a
     * partial or failed pass.
     */
    public void ensureGhostSweepRanOnce(String tenant) {
        if (!ghostSweepCheckedTenants.add(tenant)) {
            return; // already checked (in flight, or done) this process
        }
        try {
            if (getMeta(tenant, GHOST_SWEEP_META_KEY) != null) {
                return; // a prior boot already swept this tenant
            }
            GhostSweepResult result = sweepGhostsAndMarkDormant(tenant);
            setMeta(tenant, GHOST_SWEEP_META_KEY, "done");
            log.info("event=rdr204_ghost_sweep tenant={} scanned={} deleted={} dormant={} held={}",
                      tenant, result.scanned(), result.ghostsDeleted(), result.markedDormant(),
                      result.quarantineHeld());
        } catch (RuntimeException e) {
            ghostSweepCheckedTenants.remove(tenant);
            log.warn("event=rdr204_ghost_sweep_failed tenant={} error={}", tenant, e.toString(), e);
        }
    }

    /**
     * Forget that {@code tenant}'s ghost sweep ran in this process (bead nexus-0bl77, the test-only tenant reset
     * route). The durable {@code catalog_meta} marker is a row the reset deletes with the tenant's other rows, so
     * after this the tenant's next request re-sweeps exactly as a brand-new tenant's first request does.
     *
     * @return 1 when the tenant was marked checked, 0 otherwise
     */
    public int evictGhostSweepTenant(String tenant) {
        return ghostSweepCheckedTenants.remove(tenant) ? 1 : 0;
    }

    /** Whether {@code tenant}'s ghost sweep has been checked in this process: operational visibility, and the
     *  assertion point of the reset route's tests. */
    public boolean ghostSweepChecked(String tenant) {
        return ghostSweepCheckedTenants.contains(tenant);
    }

    /**
     * Per-tenant ghost-sweep + dormant-marking counts (RDR-204 bead
     * nexus-ft04v.3; {@code quarantineHeld} added by nexus-snm4y).
     *
     * <p>{@code ghostNames}/{@code dormantNames} (nexus-29drn) are the
     * collection names behind {@code ghostsDeleted}/{@code markedDormant} --
     * added for the operator-facing {@code nx catalog sweep-ghosts} verb's
     * report, which needs to name WHICH collections, not just how many. In
     * dry-run mode ({@link #sweepGhostsAndMarkDormant(String, boolean)}) the
     * counts and names describe what WOULD happen; in the mutating mode they
     * describe what DID.
     */
    public record GhostSweepResult(int scanned, int ghostsDeleted, int markedDormant, int quarantineHeld,
                                    List<String> ghostNames, List<String> dormantNames) {}

    /** Per-row disposition {@link #sweepGhostsAndMarkDormant} assigns during its walk. */
    private enum SweepDisposition { DELETED, MARKED_DORMANT, PROMOTED_LIVE, HELD_QUARANTINE, HELD_QUARANTINED_ORIGIN, UNCHANGED }

    private record SweptRow(String name, SweepDisposition disposition) {}

    /**
     * THE SWEEP ITSELF (RDR-204 Technical Design step 3, bead nexus-ft04v.3's
     * DECISIONS: "this job does two things only" — now four dispositions,
     * nexus-snm4y, refined by nexus-n060e). Walks every {@code
     * catalog_collections} row for {@code tenant} and, for each:
     * <ul>
     *   <li>HOLDS it, untouched (reported under {@code quarantine_held}), when {@link #collectionHoldsContent}
     *       is false but a registered quarantine collection still holds a row that is its own
     *       ({@link QuarantineOrigin#holdsRowsOf}; nexus-wbfpw.71): an origin whose chunks all sit in
     *       quarantine has no content of its own, and deleting its row would leave those rows with no live
     *       origin. Checked first. Once those rows expire or are restored, the next sweep treats it as the
     *       ghost it then is;</li>
     *   <li>leaves it UNCHANGED when {@link #collectionHoldsContent} is false but it is a retired row
     *       ({@code superseded_by} set) whose successor is registered in the same tenant (nexus-s80u9): a rename's
     *       tombstone is a live redirect, the source of {@code nx collection info}'s "renamed to" and of the
     *       client's superseded-write refusal. Checked after the quarantine hold and before the ghost delete;</li>
     *   <li>DELETEs it when {@link #collectionHoldsContent} is false — a ghost:
     *       no row in any NON-audit {@link #COLLECTION_SCOPED_TABLES} entry names
     *       it — REGARDLESS of {@code lifecycle_state}, quarantine included. A
     *       quarantine sibling that has fully drained (every chunk expired by
     *       {@code gc_expire_quarantine} or restored by {@code
     *       gc_restore_rereferenced}) is reclaimed exactly like any other ghost
     *       row (nexus-n060e). The four {@link #AUDIT_ONLY_TABLES} are excluded
     *       from that question on purpose: {@code gc_expire_quarantine} writes
     *       its {@code gc_audit} row against the sibling's own name (catalog-033;
     *       {@code gc_quarantine_orphans} keys its row to the origin), so under
     *       the plain {@link #collectionIsEmpty} a sibling that had ever been
     *       expired from stayed "non-empty" forever and never reached this branch
     *       (substantive critique of the n060e landing, 2026-09-09). An audit
     *       breadcrumb is history keyed by name, not content; it survives the
     *       delete (no FK) and keeps answering "what happened to this name". This
     *       is safe because none of the SQL GC functions delete a {@code
     *       catalog_collections} row themselves — {@code gc_quarantine_orphans}
     *       re-creates the sibling row from the origin's row ({@code ON CONFLICT
     *       DO UPDATE}, hygiene-005-1) the next time it needs one (RDR-191), so
     *       deleting a drained sibling here loses no data and costs nothing but
     *       a future re-registration;</li>
     *   <li>else HOLDS it, untouched, when {@code lifecycle_state} is already
     *       {@code 'quarantine'} — hygiene-002 Branch B
     *       ({@code hygiene-002-collection-attributes-walk.xml}) assigns that
     *       STATE UNCONDITIONALLY, regardless of chunk count or dimension
     *       agreement, but that is a statement about which state a
     *       quarantine-prefixed row gets, not a promise that the ROW itself is
     *       immortal. A quarantine row something still references is held
     *       (neither deleted nor marked dormant, never relitigated); a quarantine
     *       row nothing references any more was already caught by the DELETE
     *       branch above and never reaches this one. Fork rehearsal of
     *       engine-service-v0.1.109 on a PITR fork of production (nexus-snm4y)
     *       found an EARLIER version of this method re-marking one quarantine
     *       row dormant and deleting another as a ghost with no reclaim
     *       counterpart; the fix (nexus-snm4y) held every quarantine row
     *       unconditionally, which the substantive critique of that landing
     *       then found left a fully-drained quarantine row with no automated
     *       reclaim path at all (nexus-n060e) — this ordering (empty check
     *       first, quarantine-hold second) is the fix for that gap;</li>
     *   <li>else, when it is {@code 'live'} and has no row in {@code nexus.collection_vector_stats}
     *       (referenced elsewhere but holding no chunk at all, so nothing to embed
     *       or read), sets {@code lifecycle_state = 'dormant'}. That view is the
     *       collection INVENTORY since vectors-019-5 (RDR-192 Step 5 amendment, Sam
     *       2026-09-27): a row for every collection that PHYSICALLY holds chunks,
     *       live(c) or not. So a collection whose chunks are all hidden, unowned or
     *       owned only by tombstoned documents, is NOT dormant here; it keeps its
     *       state until {@code purge_trash} or the reaper removes the chunks. Before
     *       vectors-019-5 the view read the tombstone-filtered {@code live_chunks} and an
     *       all-tombstoned collection had no row and went dormant (nexus-wbfpw.35, pinned
     *       by {@code GhostSweepDormantMarkingTest#allUnownedCollection_*} and
     *       {@code #allTombstonedCollection_*});</li>
     *   <li>else, when it is {@code 'dormant'} and now HAS a row in that view (chunks arrived since it was
     *       marked; nothing else sets a dormant row back), sets {@code lifecycle_state = 'live'} and fills a
     *       NULL {@code dimension} from the stored one (nexus-b0y6w class d). Logged
     *       ({@code ghost_sweep_dormant_promoted_live}); the result has no field for it;</li>
     *   <li>else leaves it exactly as it was, a row already {@code 'dormant'} or a {@code 'disputed'} one
     *       included (a dormant row is reported once, by the sweep that marks it, never again; only a
     *       {@code 'live'} row is ever marked dormant).</li>
     * </ul>
     * The attribute walk (content_type/owner_id/embedding_model/dimension) is
     * deliberately NOT this method's job — that is bead nexus-ft04v.4's Liquibase
     * changeset, which also adds the constraints this method's writes must never
     * violate. Both run strictly AFTER that changeset (never-wedge-an-upgrade
     * ordering, RDR-204 Technical Design step 3): a DELETE cannot violate a
     * constraint, and a bare {@code lifecycle_state} UPDATE writes only the one
     * column the walk already filled and constrained.
     *
     * <p>One transaction per tenant ({@link TenantScope#withTenant}).  {@link
     * #collectionIsEmpty}'s own javadoc already documents the narrow,
     * intra-transaction TOCTOU window a concurrent write can open between that
     * read and an UPDATE/DELETE that follows it, and every existing caller
     * accepts it rather than serialising against it — {@link
     * #renameCollectionTxn} takes only the SHARED half of the sweep-gate advisory
     * lock around the identical check, never the EXCLUSIVE half {@code
     * runSweepTransaction} reserves for itself. This method follows that same
     * precedent instead of inventing a new one. Seven of the fourteen {@link
     * #COLLECTION_SCOPED_TABLES} entries carry a real {@code ON DELETE RESTRICT}
     * FK to {@code catalog_collections}, which backstops the worst case: a
     * concurrent write to one of those tables either commits first (this
     * method's read then correctly reports non-empty) or loses the race and has
     * its OWN insert rejected by the FK trigger against a registry row this
     * method already deleted — a real, catchable Postgres error surfaced to
     * {@link #ensureGhostSweepRanOnce}'s catch, never silent corruption. The
     * manifest and the four audit-only tables carry no such FK, the same
     * residual {@link #renameCollectionTxn} already accepts.
     *
     * <p>Post-commit (mirrors {@link #deleteCollection}'s discipline): every
     * ghost this method deletes OR marks dormant is evicted from {@link
     * CollectionRegistry} so a later read or write against the same name always
     * re-verifies against the database instead of trusting a stale cache entry
     * (RDR-204 Phase 2 fix round, nexus-ft04v.18 substantive-critique C2: the
     * DELETED branch always evicted; the MARKED_DORMANT branch wrote {@code
     * lifecycle_state} with no eviction, an asymmetry the RDR's own Critical
     * Assumption 5 and Risks section both omitted as an invalidation point).
     * A HELD_QUARANTINE row gets no eviction — nothing about it changed, so a
     * cached entry (if any) is still correct.
     */
    public GhostSweepResult sweepGhostsAndMarkDormant(String tenant) {
        return sweepGhostsAndMarkDormant(tenant, false);
    }

    /**
     * {@link #sweepGhostsAndMarkDormant(String)} plus a {@code dryRun} mode
     * (nexus-29drn, Sam's ruling: an operator CLI verb, {@code nx catalog
     * sweep-ghosts}, needs a preview). {@code dryRun=true} runs the EXACT
     * SAME per-row classification walk below — same {@link
     * #collectionHoldsContent} predicate, same quarantine hold, same
     * {@code COLLECTION_VECTOR_STATS} dormant check — and reports what it
     * WOULD do, but skips every {@code DELETE}/{@code UPDATE} and every
     * {@link CollectionRegistry#evict} call: nothing actually changed, so
     * there is nothing to invalidate. Deliberately NOT a separate
     * implementation — a second copy of the predicate is exactly the
     * "don't reimplement it" trap this bead's own instruction named.
     * {@code dryRun=false} is byte-for-byte the pre-existing behavior (the
     * 1-arg overload above delegates here with {@code false}), including
     * the automatic sweep's call path through {@link
     * #ensureGhostSweepRanOnce} — the durable one-shot marker there is
     * untouched by this change.
     */
    public GhostSweepResult sweepGhostsAndMarkDormant(String tenant, boolean dryRun) {
        List<SweptRow> rows = CollectionRegistry.evictingTenantIfItThrows(tenant, !dryRun, () -> tenantScope.withTenant(tenant, ctx -> {
            var nameAndState = ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.LIFECYCLE_STATE,
                    CollectionIdReads.successor(gate3), CATALOG_COLLECTIONS.COLLECTION_ID)
                .from(CATALOG_COLLECTIONS)
                .fetch();
            java.util.Set<String> registered = new java.util.HashSet<>();
            java.util.Set<String> liveLabels = new java.util.HashSet<>();   // labels a live row bears: a tombstone of one does not own the label
            for (var r : nameAndState) {
                registered.add(r.value1());
                if (r.value3() == null || r.value3().isEmpty()) {
                    liveLabels.add(r.value1());
                }
            }
            List<SweptRow> out = new ArrayList<>(nameAndState.size());
            for (var r : nameAndState) {
                String name = r.value1();
                String lifecycleState = r.value2();
                String supersededBy = r.value3();
                // by the row's own id (nexus-p2m1x.35, linda's A5 census items 16 to 18): from step 5 a tombstone and a live row share a label
                long rowId = r.value4();
                boolean holdsContent = collectionHoldsContentById(ctx, tenant, rowId, name,
                    supersededBy == null || supersededBy.isEmpty() || !liveLabels.contains(name));
                if (!holdsContent && QuarantineOrigin.holdsRowsOf(ctx, tenant, name, java.util.Optional.ofNullable(lifecycleState), gate3)) {
                    // nexus-wbfpw.71: an ORIGIN whose chunks all sit in quarantine holds no content of its own,
                    // so the ghost branch below would delete its registry row and leave those rows with no live
                    // origin: restore refuses a non-live origin, the engine's expiry skips it, nx t3 gc refuses
                    // its name. Held, neither deleted nor marked dormant, for as long as any registered
                    // quarantine collection still holds a row that is its own (tagged for it, or untagged and
                    // attributable to it alone). The sweep after those rows expire or are restored reclaims it.
                    out.add(new SweptRow(name, SweepDisposition.HELD_QUARANTINED_ORIGIN));
                } else if (!holdsContent && supersededBy != null && !supersededBy.isEmpty() && !supersededBy.equals(name)
                        && !CollectionIdReads.NO_SUCCESSOR_LABEL.equals(supersededBy) && registered.contains(supersededBy)) {
                    // nexus-s80u9: a retired row (a rename's tombstone) whose successor is registered in this
                    // tenant is a live redirect, not a ghost: `nx collection info A` reads "renamed to B" from it
                    // and the client refuses a write to A because of it. Reported as unchanged, so the response
                    // shape is the same. A tombstone whose successor is gone names nothing and stays a ghost;
                    // a chain A to B to C keeps both rows while C exists (each names a registered row).
                    out.add(new SweptRow(name, SweepDisposition.UNCHANGED));
                } else if (!holdsContent) {
                    // nexus-n060e: a true ghost is reclaimed regardless of lifecycle_state --
                    // a drained quarantine sibling included. Checked BEFORE the quarantine
                    // branch below so a quarantine row never reaches that branch once it has
                    // fully drained; see this method's javadoc for why the delete is safe.
                    // Audit-only rows do not hold the row (see collectionHoldsContent):
                    // gc_expire_quarantine writes its gc_audit row against the SIBLING's
                    // name (gc_quarantine_orphans keys its row to the origin), so a sibling
                    // ever expired from would otherwise never read as empty again.
                    if (!dryRun) {
                        CollectionTombstones.deleteRegistryRowsByIds(ctx, tenant, List.of(rowId), gate3);
                    }
                    out.add(new SweptRow(name, SweepDisposition.DELETED));
                } else if ("quarantine".equals(lifecycleState)) {
                    // nexus-n060e (refining nexus-snm4y): hygiene-002 Branch B's assignment
                    // is unconditional on STATE, not on the row's immortality -- a quarantine
                    // row still referenced somewhere (the collectionIsEmpty check above was
                    // false) is held here, never relitigated into 'dormant'.
                    out.add(new SweptRow(name, SweepDisposition.HELD_QUARANTINE));
                } else {
                    // The collection inventory (collection_vector_stats): one row per stored dimension. Chunk
                    // vectors are model-partitioned, so a collection has one.
                    List<Integer> storedDims = ctx.select(COLLECTION_VECTOR_STATS.DIM)
                        .from(COLLECTION_VECTOR_STATS)
                        // RDR-229 P3.5b (linda's (iii)): by the row's own id, before the latch too (the view gives an unstamped
                        // chunk its registry row's id), so the read reaches the manifest's id index, not a tenant scan by label
                        .where(COLLECTION_VECTOR_STATS.COLLECTION_ID.eq(r.value4()))
                        .fetch(COLLECTION_VECTOR_STATS.DIM);
                    if ("live".equals(lifecycleState) && storedDims.isEmpty()) {
                        // Only a LIVE row is marked dormant (nexus-b0y6w class d). A row already dormant is not
                        // marked again: that changed nothing yet was reported as "marked dormant" on every later
                        // sweep and "would mark dormant" on every dry run (shakedown 7.89.0, knowledge__deploy-probes).
                        // A disputed row keeps its flag: the remedy RDR-204 gives it is a re-index under the
                        // current profile, which "dormant" would hide.
                        if (!dryRun) {
                            CollectionRegistry.forgetWriteMemo(ctx);   // a write of the registry row
                            ctx.update(CATALOG_COLLECTIONS)
                               .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "dormant")
                               .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(RegistryIdOnly.now(ctx)))
                               .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(rowId))
                               .execute();
                        }
                        out.add(new SweptRow(name, SweepDisposition.MARKED_DORMANT));
                    } else if ("dormant".equals(lifecycleState) && !storedDims.isEmpty()) {
                        // Nothing else sets a dormant row back to live when chunks arrive (the collection upsert
                        // leaves lifecycle_state out of its SET list), so this sweep, which marked it, also
                        // clears it once the collection holds chunks again. A dormant row carries no dimension
                        // (RDR-204), so the stored one fills it when there is exactly one.
                        if (!dryRun) {
                            CollectionRegistry.forgetWriteMemo(ctx);   // a write of the registry row
                            var update = ctx.update(CATALOG_COLLECTIONS)
                                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
                                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(RegistryIdOnly.now(ctx)));
                            if (storedDims.size() == 1 && storedDims.get(0) != null) {
                                update.set(CATALOG_COLLECTIONS.DIMENSION,
                                    DSL.coalesce(CATALOG_COLLECTIONS.DIMENSION, storedDims.get(0)));
                            }
                            update.where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(rowId)).execute();
                        }
                        out.add(new SweptRow(name, SweepDisposition.PROMOTED_LIVE));
                    } else {
                        out.add(new SweptRow(name, SweepDisposition.UNCHANGED));
                    }
                }
            }
            return out;
        }));
        int deleted = 0;
        int dormant = 0;
        int held = 0;
        List<String> ghostNames = new ArrayList<>();
        List<String> dormantNames = new ArrayList<>();
        for (SweptRow r : rows) {
            switch (r.disposition()) {
                case DELETED -> {
                    deleted++;
                    ghostNames.add(r.name());
                    if (!dryRun) {
                        CollectionRegistry.evict(tenant, r.name());
                    }
                }
                case MARKED_DORMANT -> {
                    dormant++;
                    dormantNames.add(r.name());
                    // nexus-ft04v.18 C2: a cached row's lifecycleState is now stale the
                    // instant this UPDATE commits — evict so the next reader re-verifies.
                    // Skipped in dry-run: no UPDATE ran, so nothing to invalidate.
                    if (!dryRun) {
                        CollectionRegistry.evict(tenant, r.name());
                    }
                }
                case PROMOTED_LIVE -> {
                    // The result carries no field for it (the wire key set is pinned), so it is logged. The
                    // cached row's lifecycleState is stale the instant the UPDATE commits, as for a dormant mark.
                    log.info("event=ghost_sweep_dormant_promoted_live tenant={} collection={} dry_run={}",
                             tenant, r.name(), dryRun);
                    if (!dryRun) {
                        CollectionRegistry.evict(tenant, r.name());
                    }
                }
                // Both holds report under quarantine_held (the wire key set is pinned); nothing changed either way.
                case HELD_QUARANTINE -> held++;
                case HELD_QUARANTINED_ORIGIN -> {
                    held++;
                    // The response carries a count only, so the names go to the log: an operator asking why a
                    // ghost was not reclaimed finds the origin here (nexus-wbfpw.71).
                    log.info("event=ghost_sweep_held_quarantined_origin tenant={} origin={} dry_run={}",
                             tenant, r.name(), dryRun);
                }
                case UNCHANGED -> { }
            }
        }
        return new GhostSweepResult(rows.size(), deleted, dormant, held, ghostNames, dormantNames);
    }

    /** Return ACTIVE owners filtered by owner_type. Used by repos.py:list_repos_dual (nexus-qnp5s). */
    public List<Map<String, Object>> ownersByType(String tenant, String ownerType) {
        return ownersByType(tenant, ownerType, false);
    }

    /**
     * Return owners filtered by owner_type (nexus-cw262: {@code includeDeactivated}
     * audit option — same default-exclusion contract as {@link #listOwners(String,
     * boolean)}). This is the exact read path the 7kl32 census (`nx catalog owners
     * --census`, via {@code list_owners_by_type("repo")}) and doctor's git-hooks
     * dead-owner attribution both use — excluding deactivated owners by default is
     * the entire point of the deactivate route.
     */
    public List<Map<String, Object>> ownersByType(String tenant, String ownerType, boolean includeDeactivated) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition cond = CATALOG_OWNERS.OWNER_TYPE.eq(ownerType);
            if (!includeDeactivated) cond = cond.and(CATALOG_OWNERS.DEACTIVATED_AT.isNull());
            return ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                       CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH, CATALOG_OWNERS.DEACTIVATED_AT)
               .from(CATALOG_OWNERS)
               .where(cond)
               .fetch()
               .map(r -> ownerRow(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(), r.value6(), r.value7(),
                                  r.value8()));
        });
    }

    /**
     * Deactivate one owner (nexus-cw262: the 7kl32 dead-owner GC mutation arm's engine
     * half). Sets {@code deactivated_at = NOW()}, mirroring {@link #deleteDocument}'s
     * tombstone shape exactly (plain UPDATE, not the {@code nexus.document_trash}/
     * {@code purge_trash} SQL-function idiom — owners have no purge/GC counterpart,
     * so there is nothing for a stored function to add over a direct UPDATE).
     * {@code AND deactivated_at IS NULL}: idempotent, double-deactivate does not
     * reset the timestamp. Returns the row count actually updated (0 = already
     * deactivated or the prefix does not exist in this tenant).
     */
    public int deactivateOwner(String tenant, String tumblerPrefix) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.update(CATALOG_OWNERS)
               .set(CATALOG_OWNERS.DEACTIVATED_AT, DSL.currentOffsetDateTime())
               .where(CATALOG_OWNERS.TUMBLER_PREFIX.eq(tumblerPrefix).and(CATALOG_OWNERS.DEACTIVATED_AT.isNull()))
               .execute()
        );
    }

    /**
     * Reactivate one owner (nexus-cw262) — clears {@code deactivated_at}. The
     * explicit manual-correction path (Hal undoing a batch deactivation without
     * re-registering); {@link #upsertOwner} already clears the flag automatically
     * on any live re-registration, so this route exists for the no-write case.
     * Returns the row count actually updated (0 = already active or the prefix
     * does not exist in this tenant).
     */
    public int reactivateOwner(String tenant, String tumblerPrefix) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.update(CATALOG_OWNERS)
               .set(CATALOG_OWNERS.DEACTIVATED_AT, (OffsetDateTime) null)
               .where(CATALOG_OWNERS.TUMBLER_PREFIX.eq(tumblerPrefix).and(CATALOG_OWNERS.DEACTIVATED_AT.isNotNull()))
               .execute()
        );
    }

    /** Return a single owner by tumbler_prefix. Returns null if not found. */
    public Map<String, Object> ownerByPrefix(String tenant, String tumblerPrefix) {
        return tenantScope.withTenant(tenant, ctx -> {
            var r = ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                               CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH,
                               CATALOG_OWNERS.NEXT_SEQ)
                       .from(CATALOG_OWNERS)
                       .where(CATALOG_OWNERS.TUMBLER_PREFIX.eq(tumblerPrefix))
                       .fetchOne();
            return r != null
                ? ownerRow(r.value1(), r.value2(), r.value3(), r.value4(), r.value5(), r.value6(), r.value7(),
                           r.value8())
                : null;
        });
    }

    /**
     * Batch-fetch chunk_count for a set of document tumblers.
     * Returns map of {tumbler -> chunk_count}. Missing docs are absent from the map.
     * Used by scoring.py hot-path (nexus-qnp5s).
     */
    public Map<String, Integer> chunkCountsForDocs(String tenant, List<String> docIds) {
        if (docIds == null || docIds.isEmpty()) return Map.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.CHUNK_COUNT)
                          .from(CATALOG_DOCUMENTS)
                          .where(CATALOG_DOCUMENTS.TUMBLER.in(docIds).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                          .fetch();
            Map<String, Integer> result = new LinkedHashMap<>();
            for (var r : rows) {
                if (r.value2() != null) result.put(r.value1(), r.value2());
            }
            return result;
        });
    }

    /**
     * Batch-fetch outbound links for a set of tumblers.
     * Returns map of {from_tumbler -> list of {from_tumbler, link_type}}.
     * Used by scoring.py hot-path (nexus-qnp5s).
     */
    public Map<String, List<Map<String, Object>>> linksFromBatch(String tenant, List<String> tumblers) {
        if (tumblers == null || tumblers.isEmpty()) return Map.of();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.LINK_TYPE)
                          .from(CATALOG_LINKS)
                          .where(CATALOG_LINKS.FROM_TUMBLER.in(tumblers))
                          .fetch();
            Map<String, List<Map<String, Object>>> result = new LinkedHashMap<>();
            for (var r : rows) {
                String fromT    = r.value1();
                String linkType = r.value2();
                result.computeIfAbsent(fromT, k -> new ArrayList<>())
                      .add(Map.of("from_tumbler", fromT, "link_type", linkType));
            }
            return result;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // STATS
    // ══════════════════════════════════════════════════════════════════════════

    public Map<String, Object> stats(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-154 P1.2 (nexus-h9qyp): the five scalar counts come from the
            // catalog_stats security_invoker view (per-subquery RLS scopes each to
            // the GUC tenant), replacing five separate selectCount calls and the
            // Java-side hand-assembly that the Python path duplicated.
            var s = ctx.selectFrom(CATALOG_STATS).fetchOne();
            long docCount  = s.get(CATALOG_STATS.DOC_COUNT);
            long lnkCount  = s.get(CATALOG_STATS.LINK_COUNT);
            long ownCount  = s.get(CATALOG_STATS.OWNER_COUNT);
            long collCount = s.get(CATALOG_STATS.COLLECTION_COUNT);
            long chkCount  = s.get(CATALOG_STATS.CHUNK_COUNT);
            // RDR-154 P1.2: the two GROUP-BY breakdowns also read views (completing
            // the "5+2" collapse, Gap 3). links_by_type ← links_by_type_counts;
            // by_content_type reuses coverage_by_content_type.total (same per-type
            // document count — eliminates the duplicate aggregate the critic flagged).
            var ltypes = ctx.selectFrom(LINKS_BY_TYPE_COUNTS).fetch();
            Map<String, Long> byType = new LinkedHashMap<>();
            for (var r : ltypes) byType.put(r.get(LINKS_BY_TYPE_COUNTS.LINK_TYPE),
                                            r.get(LINKS_BY_TYPE_COUNTS.LINK_COUNT));
            // by_content_type: key is "" for null/empty content_type (the view already
            // COALESCEs to ''), matching SQLite Catalog.stats().
            var ctypes = ctx.select(COVERAGE_BY_CONTENT_TYPE.CONTENT_TYPE, COVERAGE_BY_CONTENT_TYPE.TOTAL)
                            .from(COVERAGE_BY_CONTENT_TYPE).fetch();
            Map<String, Long> byContentType = new LinkedHashMap<>();
            for (var r : ctypes) {
                byContentType.put(r.value1(), r.value2());
            }
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("doc_count", docCount);
            result.put("link_count", lnkCount);
            result.put("owner_count", ownCount);
            result.put("collection_count", collCount);
            result.put("chunk_count", chkCount);
            result.put("links_by_type", byType);
            result.put("by_content_type", byContentType);
            return result;
        });
    }

    /**
     * nexus-dsu5z: Return {last_indexed, orphan_count} for a physical_collection.
     *
     * <p>{@code last_indexed} — MAX(indexed_at) over documents in the collection
     * (null when no documents found).
     * {@code orphan_count} — count of documents in the collection that have no
     * incoming link (LEFT JOIN catalog_links ON to_tumbler; id IS NULL).
     *
     * <p>Tenant-scoped via TenantScope.withTenant (RLS).
     */
    public Map<String, Object> collectionHealthMeta(String tenant, String collection) {
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-154 P1.2 (nexus-h9qyp): read the collection_health_meta
            // security_invoker view, filtered by collection (predicate pushdown).
            // The view GROUP BYs collection, so it emits NO row for a collection
            // with zero documents — default to {last_indexed:null, orphan_count:0}
            // to preserve the prior contract.
            var r = ctx.select(COLLECTION_HEALTH_META.LAST_INDEXED,
                               COLLECTION_HEALTH_META.ORPHAN_COUNT,
                               COLLECTION_HEALTH_META.STALE_SOURCE_RATIO)
                       .from(COLLECTION_HEALTH_META)
                       .where(COLLECTION_HEALTH_META.COLLECTION.eq(collection))
                       .fetchOne();

            Map<String, Object> result = new LinkedHashMap<>();
            // nexus-cefa1.2: LAST_INDEXED is MAX(timestamptz) now (catalog-031-1-documents-
            // temporal simplified the view) — format for the wire; null (no dated doc,
            // or zero documents) stays null exactly as before.
            result.put("last_indexed", r == null ? null : utcIso(r.value1()));
            result.put("orphan_count", r == null ? 0L : r.value2());
            // nexus-agsq7: index-age staleness; null when no dated doc qualifies.
            result.put("stale_source_ratio", r == null ? null : r.value3());
            return result;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // ANALYTICS QUERIES (nexus-xnz0o CLI port helpers)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Return distinct non-empty physical_collection values across all documents.
     *
     * <p>Backs the Python {@code distinct_doc_collections()} HttpCatalogClient method.
     * Replaces direct SQLite:
     * {@code SELECT DISTINCT physical_collection FROM documents WHERE physical_collection != ''}
     */
    public List<String> distinctDocCollections(String tenant) {
        Field<String> coll = CatalogIdOnly.labelOf(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID);
        return tenantScope.withTenant(tenant, ctx ->
            ctx.selectDistinct(coll)
               .from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID.isNotNull().and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(DSL.inline(1))
               .fetch(coll)
        );
    }

    /**
     * Return owners whose repo_root is non-empty, as
     * {@code [{tumbler_prefix, name, owner_type, repo_hash, description, repo_root, head_hash}]}.
     *
     * <p>Backs the Python {@code owners_with_roots()} HttpCatalogClient method.
     * Replaces direct SQLite:
     * {@code SELECT tumbler_prefix, repo_root FROM owners WHERE repo_root != ''}
     *
     * <p>nexus-cw262 (code-review, catalog owner soft-delete): deliberately
     * NOT filtered on {@code deactivated_at IS NULL}, unlike {@link
     * #listOwners(String, boolean)} / {@link #ownersByType(String, String,
     * boolean)}'s default exclusion. Same rationale as {@link
     * #sweepNextSeqDrift}'s deliberate all-owners coverage: this method backs
     * {@code reconcile-stale}'s {@code owner_roots} lookup, which resolves
     * zero-count DOCUMENTS' on-disk provenance (the {@code owner_root_gone}
     * classification) — a document can still be live and registered under an
     * owner that was independently deactivated (e.g. Hal ran {@code --execute
     * deactivate} on a debris owner that, unknown to that pass, still had a
     * stray live document). Filtering this method would make that
     * document's path resolution silently vanish, regressing reconcile-stale's
     * ability to classify it at all — the same failure mode excluding
     * deactivated owners here would reintroduce.
     */
    public List<Map<String, Object>> ownersWithRoots(String tenant) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE, CATALOG_OWNERS.REPO_HASH,
                       CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH)
               .from(CATALOG_OWNERS)
               .where(CATALOG_OWNERS.REPO_ROOT.ne(""))
               .fetch()
               .map(r -> ownerRow(r.value1(), r.value2(), r.value3(), r.value4(),
                                  r.value5(), r.value6(), r.value7()))
        );
    }

    /**
     * Return documents with no incoming AND no outgoing links.
     *
     * <p>Backs the Python {@code orphaned_docs()} HttpCatalogClient method.
     * Replaces direct SQLite LEFT JOIN query in orphans_cmd.
     * Returns list of dicts with tumbler, title, content_type, file_path.
     */
    /**
     * Links whose {@code from_tumbler} or {@code to_tumbler} resolves to no live
     * document (nexus-ysrwi, GH #1419 issue 7).
     *
     * <p>Steve Harris's backup held 5 of 52 links pointing at tumblers with no
     * document anywhere in the same {@code pg_dump} — orphans left by document
     * deletion without link cleanup. {@code catalog_links} carries a PK and a
     * UNIQUE constraint but NO foreign key to {@code catalog_documents}
     * (catalog-001-baseline.xml), so nothing structurally prevents them.
     *
     * <p>This is the DETECTION half. Enforcement (an FK with ON DELETE, or
     * delete-time cleanup) is nexus-tk070's FK-census decision — a check the
     * client can render is useful either way, and remains useful after an FK
     * lands because an FK does not retroactively clean rows already orphaned.
     *
     * <p>The client cannot compute this itself: {@code HttpCatalogClient.link_audit}
     * is a service-mode stub, and the only batch existence primitive available
     * ({@code chunk_counts_for_docs}) omits documents that merely lack a
     * chunk_count, which would report live documents as dangling.
     *
     * <p>{@code side} names which endpoint dangles ({@code "from"}, {@code "to"},
     * or {@code "both"}) so an operator can tell a deleted target from a
     * deleted source without a second query.
     *
     * <p><strong>Post-nexus-tk070.p1 (RDR-194 § D2) semantics.</strong>
     * {@code fromMissing}/{@code toMissing} above are LIVE-document checks
     * ({@code DELETED_AT IS NULL}), not row-existence checks, and this method
     * therefore stays useful after {@code fk_catalog_links_from_document} /
     * {@code fk_catalog_links_to_document} land: a row with NO matching
     * {@code catalog_documents} row at all is now impossible (the FK prevents
     * it going forward and the P1 remediation deleted the pre-existing
     * population), so this method's remaining output is exactly the
     * TOMBSTONED-endpoint case, which the FK deliberately does not cover
     * (soft delete via {@code document_trash} does not fire ON DELETE
     * CASCADE). Enforcement therefore narrows this method's job rather than
     * retiring it — only the {@code nx doctor --check-dangling-links} CLI
     * detection retires (D0.10), not this repository method, its HTTP
     * endpoint, or the Python client method that calls it.
     */
    public List<Map<String, Object>> orphanedLinks(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            // NOT EXISTS rather than a LEFT JOIN: RLS-safe by construction (the
            // subquery is tenant-scoped by the same GUC) and it cannot multiply
            // rows when a tumbler somehow has duplicate document rows.
            var fromMissing = DSL.notExists(
                ctx.selectOne().from(CATALOG_DOCUMENTS)
                   .where(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_LINKS.FROM_TUMBLER).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
            );
            var toMissing = DSL.notExists(
                ctx.selectOne().from(CATALOG_DOCUMENTS)
                   .where(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_LINKS.TO_TUMBLER).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
            );
            return ctx.select(CATALOG_LINKS.ID, CATALOG_LINKS.FROM_TUMBLER,
                              CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                              CATALOG_LINKS.CREATED_BY)
                      .from(CATALOG_LINKS)
                      .where(fromMissing.or(toMissing))
                      .orderBy(CATALOG_LINKS.ID)
                      .fetch()
                      .map(r -> {
                          boolean fm = r.get(CATALOG_LINKS.FROM_TUMBLER) != null
                              && !documentExists(ctx, r.get(CATALOG_LINKS.FROM_TUMBLER));
                          boolean tm = r.get(CATALOG_LINKS.TO_TUMBLER) != null
                              && !documentExists(ctx, r.get(CATALOG_LINKS.TO_TUMBLER));
                          Map<String, Object> m = new LinkedHashMap<>();
                          m.put("id", r.get(CATALOG_LINKS.ID));
                          m.put("from_tumbler", r.get(CATALOG_LINKS.FROM_TUMBLER));
                          m.put("to_tumbler", r.get(CATALOG_LINKS.TO_TUMBLER));
                          m.put("link_type", r.get(CATALOG_LINKS.LINK_TYPE));
                          m.put("created_by", r.get(CATALOG_LINKS.CREATED_BY));
                          m.put("side", fm && tm ? "both" : (fm ? "from" : "to"));
                          return m;
                      });
        });
    }

    /**
     * nexus-23wlw: LIVE-only, and it MUST stay in lockstep with the
     * {@code fromMissing}/{@code toMissing} predicates in {@link #orphanedLinks}.
     * That method uses those predicates to select the dangling links and this
     * one to label WHICH side dangles; if the two disagree about tombstones, a
     * link is reported as orphaned with {@code side} naming neither endpoint.
     */
    private boolean documentExists(org.jooq.DSLContext ctx, String tumbler) {
        return ctx.fetchExists(
            ctx.selectOne().from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
        );
    }

    public List<Map<String, Object>> orphanedDocs(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            // Documents with no outgoing links (from_tumbler not in links)
            // AND no incoming links (to_tumbler not in links).
            // Use NOT EXISTS subqueries for cross-tenant RLS safety.
            var noOut = DSL.notExists(
                ctx.selectOne().from(CATALOG_LINKS).where(CATALOG_LINKS.FROM_TUMBLER.eq(CATALOG_DOCUMENTS.TUMBLER))
            );
            var noIn = DSL.notExists(
                ctx.selectOne().from(CATALOG_LINKS).where(CATALOG_LINKS.TO_TUMBLER.eq(CATALOG_DOCUMENTS.TUMBLER))
            );
            return ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH)
                      .from(CATALOG_DOCUMENTS)
                      .where(noOut.and(noIn).and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                      .orderBy(CATALOG_DOCUMENTS.TUMBLER)
                      .fetch()
                      .map(r -> {
                          Map<String, Object> m = new LinkedHashMap<>();
                          m.put("tumbler",      r.value1());
                          m.put("title",        r.value2());
                          m.put("content_type", r.value3());
                          m.put("file_path",    r.value4());
                          return m;
                      });
        });
    }

    /**
     * Return documents whose file_path begins with '/' (absolute path).
     *
     * <p>Backs the Python {@code docs_with_absolute_paths()} HttpCatalogClient method.
     * Replaces direct SQLite:
     * {@code SELECT tumbler, file_path, physical_collection FROM documents WHERE file_path LIKE '/%'}
     */
    public List<Map<String, Object>> docsWithAbsolutePaths(String tenant) {
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.FILE_PATH,
                CatalogIdOnly.labelOf(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID))
               .from(CATALOG_DOCUMENTS)
               .where(CATALOG_DOCUMENTS.FILE_PATH.startsWith("/").and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
               .orderBy(CATALOG_DOCUMENTS.TUMBLER)
               .fetch()
               .map(r -> {
                   Map<String, Object> m = new LinkedHashMap<>();
                   m.put("tumbler",             r.value1());
                   m.put("file_path",           r.value2());
                   m.put("physical_collection", r.value3());
                   return m;
               })
        );
    }

    /**
     * Return (owner_id, repo_root) for a collection by name.
     *
     * <p>Backs the Python {@code get_collection_owner_root()} HttpCatalogClient method.
     * Replaces the two-query pattern in commands/collection.py:
     * {@code SELECT owner_id FROM collections WHERE name=?} then
     * {@code SELECT repo_root FROM owners WHERE tumbler_prefix=?}.
     * Returns null when the collection does not exist.
     */
    public Map<String, Object> collectionOwnerRoot(String tenant, String name) {
        return tenantScope.withTenant(tenant, ctx -> {
            // nexus-sis0m.3: a code/docs/rdr collection's owner_id is the owner tumbler
            // with dots written as hyphens (the collection-name charset has no '.'), while
            // catalog_owners keys on the dotted tumbler. The join compared them verbatim,
            // so repo_root was always '' and reindex fell back to repos.json. An exact
            // match still wins over the hyphenated one.
            var exact = CATALOG_OWNERS.TUMBLER_PREFIX.eq(CATALOG_COLLECTIONS.OWNER_ID);
            var r = ctx.select(CATALOG_COLLECTIONS.OWNER_ID, CATALOG_OWNERS.REPO_ROOT)
                       .from(CATALOG_COLLECTIONS)
                       .leftJoin(CATALOG_OWNERS)
                       .on(exact.or(DSL.replace(CATALOG_OWNERS.TUMBLER_PREFIX, ".", "-")
                           .eq(CATALOG_COLLECTIONS.OWNER_ID)))
                       .where(CATALOG_COLLECTIONS.NAME.eq(name))
                       // a label may name a live row and tombstones: the live row first, then the owner expression
                       .orderBy(CollectionIdReads.liveFirst().get(0), DSL.when(exact, 0).otherwise(1), CATALOG_COLLECTIONS.COLLECTION_ID.desc())
                       .limit(1)
                       .fetchOne();
            if (r == null) return null;
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("owner_id",  r.value1());
            m.put("repo_root", r.value2() != null ? r.value2() : "");
            return m;
        });
    }

    /** Return {physical_collection -> doc_count} for all non-empty collections (nexus-xnz0o). */
    public Map<String, Long> collectionDocCounts(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-154 P1.2 (nexus-h9qyp): read the collection_doc_counts
            // security_invoker view (replaces the hand-written GROUP BY).
            var rows = ctx.select(COLLECTION_DOC_COUNTS.PHYSICAL_COLLECTION, COLLECTION_DOC_COUNTS.DOC_COUNT)
                          .from(COLLECTION_DOC_COUNTS)
                          .fetch();
            Map<String, Long> result = new LinkedHashMap<>();
            for (var r : rows) {
                result.put(r.value1(), r.value2());
            }
            return result;
        });
    }

    /**
     * Return {physical_collection -> doc_count} for all non-empty collections,
     * INCLUDING soft-tombstoned documents (nexus-8tnz2 fix-round CRITICAL 2).
     *
     * <p>{@link #collectionDocCounts} reads the tombstone-aware
     * {@code collection_doc_counts} security_invoker view (catalog-019-
     * tombstone-aware-read-views.xml: {@code deleted_at IS NULL}) — a T3
     * collection whose catalog documents are ALL soft-tombstoned (still
     * restorable until {@code purge_trash}, RDR-156 D6) is therefore
     * indistinguishable, via that view alone, from a collection that never
     * had any catalog document registered at all. This method reads
     * {@code catalog_documents} directly with NO {@code deleted_at} filter,
     * so a caller can compute the tombstoned-only count as
     * {@code collectionDocCountsIncludingDeleted(t) - collectionDocCounts(t)}
     * per collection and distinguish "orphan" (both zero) from
     * "tombstoned-only" (live zero, all-rows nonzero) before deciding
     * whether a collection is safe to hard-delete.
     */
    // TOMBSTONE-EXEMPT (nexus-8tnz2): counting tombstoned rows IS this method's
    // contract -- the drop-orphan-collections classifier subtracts the
    // tombstone-aware collectionDocCounts from this all-rows count to tell
    // "orphan" (safe to drop) from "tombstoned-only" (restorable; never drop).
    // Adding DELETED_AT.isNull() here would collapse the two classes and
    // resurrect the exact hard-delete-of-restorable-data hazard the method
    // exists to prevent (substantive-critic round 2, T1 1922bd4b).
    public Map<String, Long> collectionDocCountsIncludingDeleted(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(CatalogIdOnly.labelOf(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID), DSL.count().cast(Long.class))
                          .from(CATALOG_DOCUMENTS)
                          .where(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID.isNotNull())
                          .groupBy(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID)
                          .fetch();
            Map<String, Long> result = new LinkedHashMap<>();
            for (var r : rows) {
                result.merge(r.value1(), r.value2(), Long::sum);
            }
            return result;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // COVERAGE ANALYTICS (nexus-3cwnx)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Return per-content-type link coverage: for each distinct content_type in
     * catalog_documents, return {content_type, total, linked} where:
     * <ul>
     *   <li>{@code total}  — COUNT(*) documents of that type (in scope)</li>
     *   <li>{@code linked} — COUNT(DISTINCT tumbler) documents that have
     *       at least one link in either direction (from_tumbler OR to_tumbler)</li>
     * </ul>
     *
     * <p>When {@code ownerPrefix} is non-empty, scope is limited to documents
     * whose tumbler LIKE 'prefix.%' OR = 'prefix' (mirrors the SQLite semantics
     * in coverage_cmd exactly).
     *
     * <p>Tenant-scoped via TenantScope.withTenant (RLS).
     *
     * @param tenant      tenant identifier
     * @param ownerPrefix filter to this owner prefix; empty string = all documents
     * @return list of maps, each with keys {content_type, total, linked}
     */
    public List<Map<String, Object>> coverageByContentType(String tenant, String ownerPrefix) {
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-154 P1.2 (nexus-h9qyp): replaces the 1+2N N+1 (one selectDistinct
            // + two selectCount per content_type) with a single GROUP BY +
            // count(*) FILTER. The unscoped case reads the coverage_by_content_type
            // security_invoker view; the owner-prefix case runs the same aggregation
            // with the prefix applied BEFORE the GROUP BY (a view cannot be
            // parameterized, but the N+1 is eliminated either way).
            List<Map<String, Object>> result = new ArrayList<>();
            if (ownerPrefix == null || ownerPrefix.isBlank()) {
                var rows = ctx.select(COVERAGE_BY_CONTENT_TYPE.CONTENT_TYPE,
                                      COVERAGE_BY_CONTENT_TYPE.TOTAL,
                                      COVERAGE_BY_CONTENT_TYPE.LINKED)
                              .from(COVERAGE_BY_CONTENT_TYPE)
                              .fetch();
                for (var r : rows) {
                    Map<String, Object> row = new LinkedHashMap<>();
                    row.put("content_type", r.value1());
                    row.put("total",        r.value2());
                    row.put("linked",       r.value3());
                    result.add(row);
                }
            } else {
                String likePat = ownerPrefix.replaceAll("\\.$", "") + ".%";
                // DSL.inline("") (a constant, not a bind param) — reusing the SAME Field
                // object in both the SELECT list and GROUP BY only reads as the same
                // expression to Postgres's GROUP BY validity check when the fallback is an
                // inlined literal; a bound "?" parameter renders as a DIFFERENT placeholder
                // ($N vs $M) at each occurrence, so Postgres sees two distinct expressions
                // and rejects the query with "must appear in the GROUP BY clause" even
                // though both bind to "" at runtime (caught by CatalogRepositoryTest
                // coverageByContentType_ownerPrefixFilter).
                Field<String> contentType = DSL.coalesce(CATALOG_DOCUMENTS.CONTENT_TYPE, DSL.inline(""));
                Field<Long> linkedCount = DSL.count().filterWhere(
                    DSL.exists(DSL.selectOne().from(CATALOG_LINKS)
                        .where(CATALOG_LINKS.FROM_TUMBLER.eq(CATALOG_DOCUMENTS.TUMBLER)
                            .or(CATALOG_LINKS.TO_TUMBLER.eq(CATALOG_DOCUMENTS.TUMBLER)))))
                    .cast(Long.class);
                var rows = ctx.select(contentType, DSL.count().cast(Long.class), linkedCount)
                              .from(CATALOG_DOCUMENTS)
                              .where(CATALOG_DOCUMENTS.TUMBLER.like(likePat)
                                  .or(CATALOG_DOCUMENTS.TUMBLER.eq(ownerPrefix))
                                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                              .groupBy(contentType)
                              .fetch();
                for (var r : rows) {
                    Map<String, Object> row = new LinkedHashMap<>();
                    row.put("content_type", r.value1());
                    row.put("total",        r.value2());
                    row.put("linked",       r.value3());
                    result.add(row);
                }
            }
            return result;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // ETL / IMPORT (fidelity-preserving, idempotent)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Fidelity-preserving owner import. Unlike {@link #upsertOwner} (the live write path,
     * which never touches next_seq), the ETL path MUST carry next_seq from the SQLite source.
     * Otherwise every imported owner lands with next_seq=0 and the first post-cutover
     * registerDocument allocates tumbler {@code prefix.1}, colliding with the already-imported
     * document at that tumbler (unique violation on (tenant, tumbler), no ON CONFLICT clause).
     * GREATEST guards re-runs from downgrading a seq the live service has already advanced.
     */
    public void importOwner(String tenant, Map<String, Object> o) {
        if (TenantConstants.isWildcard(tenant)) {
            throw new IllegalArgumentException(
                "tenant '*' is a reserved sentinel and cannot own catalog entries");
        }
        requireOwnerIdentityFields(o);
        tenantScope.withTenant(tenant, ctx -> {
            doImportOwner(ctx, tenant, o);
            return null;
        });
    }

    /**
     * nexus-1usso: GUC-once bulk owner import — ONE multi-row
     * {@code INSERT ... ON CONFLICT} statement (chunked at {@link
     * #MAX_BATCH_PARAMS} bind params), mirroring {@code
     * ChashRepository.doImportBatch} (f0ab406f). The RDR-176 P3 endpoint
     * already existed but still looped the per-row {@link #doImportOwner}
     * (N round-trips) — the plan-audit finding on nexus-1usso ("has the
     * endpoint" != "batches at the DB") applies to every Catalog import
     * method. Rows are deduped on {@code tumbler_prefix} (the conflict key)
     * within a chunk, last occurrence wins.
     */
    public int importOwnersBatch(String tenant, List<Map<String, Object>> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        if (TenantConstants.isWildcard(tenant)) {
            throw new IllegalArgumentException(
                "tenant '*' is a reserved sentinel and cannot own catalog entries");
        }
        // All-or-nothing: every row is checked before the first chunk is written.
        for (var o : rows) requireOwnerIdentityFields(o);
        return tenantScope.withTenant(tenant, ctx -> {
            var unique = new java.util.LinkedHashMap<String, Map<String, Object>>(rows.size());
            for (var o : rows) unique.put(s(o, "tumbler_prefix"), o);
            List<Map<String, Object>> deduped = List.copyOf(unique.values());

            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / 9);
            for (int start = 0; start < deduped.size(); start += chunkSize) {
                var batch = deduped.subList(start, Math.min(start + chunkSize, deduped.size()));
                var insert = ctx.insertInto(CATALOG_OWNERS,
                        CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE,
                        CATALOG_OWNERS.REPO_HASH, CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH, CATALOG_OWNERS.NEXT_SEQ);
                for (var o : batch) {
                    // Same identity guard as doImportOwner (nexus-0ehwe arbiter class) —
                    // the batch form is not exempt from the keys its arbiter omits.
                    guardOwnerIdentity(ctx, tenant, s(o, "tumbler_prefix"),
                                       s(o, "name"), s(o, "owner_type"), s(o, "repo_hash"));
                    insert = insert.values(tenant,
                            s(o,"tumbler_prefix"), s(o,"name"), s(o,"owner_type"),
                            s(o,"repo_hash"), s(o,"description"), nne(s(o,"repo_root")),
                            s(o,"head_hash"), lng(o,"next_seq", 0L));
                }
                insert.onConflict(CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX)
                      .doUpdate()
                      .set(CATALOG_OWNERS.NAME, EX_OWN_NAME)
                      .set(CATALOG_OWNERS.OWNER_TYPE, EX_OWN_TYPE)
                      .set(CATALOG_OWNERS.REPO_HASH, EX_OWN_REPO)
                      .set(CATALOG_OWNERS.DESCRIPTION, EX_OWN_DESC)
                      .set(CATALOG_OWNERS.REPO_ROOT, EX_OWN_ROOT)
                      .set(CATALOG_OWNERS.HEAD_HASH, EX_OWN_HEAD)
                      .set(CATALOG_OWNERS.NEXT_SEQ,  EX_OWN_SEQ_GREATEST)
                      .execute();
            }
            return rows.size();
        });
    }

    /** PG Int16 bind-count limit is 32767; keep a safety margin (nexus-1usso). */
    private static final int MAX_BATCH_PARAMS = 30_000;

    private void doImportOwner(DSLContext ctx, String tenant, Map<String, Object> o) {
        // nexus-0ehwe arbiter class. The ETL replays an authoritative snapshot at an
        // EXPLICIT address, so the address wins — but the snapshot may still carry an
        // identity that now lives at a different prefix (SQLite permitted two owners to
        // share name+owner_type; PG's catalog_owners_unique_name_type forbids it, the
        // substrate disagreement nexus-aqbrk recorded). Converging would MERGE two
        // distinct owners, so this refuses by name instead of raising a raw 23505.
        guardOwnerIdentity(ctx, tenant, s(o, "tumbler_prefix"),
                           s(o, "name"), s(o, "owner_type"), s(o, "repo_hash"));
        ctx.insertInto(CATALOG_OWNERS,
                CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX, CATALOG_OWNERS.NAME, CATALOG_OWNERS.OWNER_TYPE,
                CATALOG_OWNERS.REPO_HASH, CATALOG_OWNERS.DESCRIPTION, CATALOG_OWNERS.REPO_ROOT, CATALOG_OWNERS.HEAD_HASH, CATALOG_OWNERS.NEXT_SEQ)
           .values(tenant,
                   s(o,"tumbler_prefix"), s(o,"name"), s(o,"owner_type"),
                   s(o,"repo_hash"), s(o,"description"), nne(s(o,"repo_root")),
                   s(o,"head_hash"), lng(o,"next_seq", 0L))
           .onConflict(CATALOG_OWNERS.TENANT_ID, CATALOG_OWNERS.TUMBLER_PREFIX)
           .doUpdate()
           .set(CATALOG_OWNERS.NAME, EX_OWN_NAME)
           .set(CATALOG_OWNERS.OWNER_TYPE, EX_OWN_TYPE)
           .set(CATALOG_OWNERS.REPO_HASH, EX_OWN_REPO)
           .set(CATALOG_OWNERS.DESCRIPTION, EX_OWN_DESC)
           .set(CATALOG_OWNERS.REPO_ROOT, EX_OWN_ROOT)
           .set(CATALOG_OWNERS.HEAD_HASH, EX_OWN_HEAD)
           .set(CATALOG_OWNERS.NEXT_SEQ,  EX_OWN_SEQ_GREATEST)
           .execute();
    }

    /** Fidelity-preserving document import. Uses GREATEST for source_mtime. */
    public void importDocument(String tenant, Map<String, Object> d) {
        tenantScope.withTenant(tenant, ctx -> {
            doImportDocument(ctx, tenant, d);
            return null;
        });
    }

    /**
     * nexus-1usso: GUC-once bulk document import — ONE multi-row
     * {@code INSERT ... ON CONFLICT} statement per chunk. Rows are deduped
     * on {@code tumbler} (the conflict key) within a chunk, last occurrence
     * wins.
     */
    public int importDocumentsBatch(String tenant, List<Map<String, Object>> requested) {
        if (requested == null || requested.isEmpty()) return 0;
        // nexus-rfvyy.6.6: strict, for EVERY row, before any write: a non-boolean flag refuses the whole batch.
        final boolean[] rowFlag = new boolean[requested.size()];
        for (int r = 0; r < requested.size(); r++) rowFlag[r] = sensitiveFlag(requested.get(r));
        return tenantScope.withTenant(tenant, ctx -> {
            final List<Map<String, Object>> rows = DocumentCollectionRef.normalizeAll(ctx, tenant, requested);   // RDR-229 P3.5a D1
            var unique = new java.util.LinkedHashMap<String, Map<String, Object>>(rows.size());
            // The dedupe keeps the LAST copy of a tumbler, so the flag is OR-ed over every copy first: a batch
            // carrying [sensitive:true, sensitive:false] for one tumbler must not insert (or leave) it plain.
            var flagged = new java.util.HashSet<String>();
            for (int r = 0; r < rows.size(); r++) {
                var d = rows.get(r);
                unique.put(s(d, "tumbler"), d);
                if (rowFlag[r]) flagged.add(s(d, "tumbler"));
            }
            List<Map<String, Object>> deduped = new ArrayList<>(unique.size());
            // The multi-row INSERT ... ON CONFLICT row-locks the conflicting rows in VALUES order, so two
            // batches over the same rows in different orders can each hold the row the other wants (40P01).
            // Every batch writes in tumbler order (String.compareTo; tumblers are ASCII digits and dots), across
            // chunks too, so overlapping batches queue behind one another instead of crossing.
            for (var d : unique.values().stream()
                    .sorted(java.util.Comparator.comparing(x -> s(x, "tumbler"))).toList()) {
                if (flagged.contains(s(d, "tumbler")) && !sensitiveFlag(d)) {
                    var raised = new java.util.LinkedHashMap<>(d);
                    raised.put("sensitive", Boolean.TRUE);
                    d = raised;
                }
                deduped.add(d);
            }

            final int cols = 25; // 24 columns plus the physical_collection_id bind (RDR-229 P3.1; physical_collection is no longer written, P4.1 step 4)
            // RDR-229 P3.1: every row's collection is resolved, and an unregistered one refused (typed, 422), before the
            // first INSERT of the batch.
            final Map<String, Long> collectionIds = new HashMap<>();
            for (var d : deduped) DocumentCollectionRef.idOf(ctx, tenant, d, collectionIds);
            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / cols);
            for (int start = 0; start < deduped.size(); start += chunkSize) {
                var batch = deduped.subList(start, Math.min(start + chunkSize, deduped.size()));
                var insert = ctx.insertInto(CATALOG_DOCUMENTS,
                        CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.AUTHOR, CATALOG_DOCUMENTS.YEAR,
                        CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.CORPUS, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.CHUNK_COUNT,
                        CATALOG_DOCUMENTS.HEAD_HASH, CATALOG_DOCUMENTS.INDEXED_AT, F_DOC_META, CATALOG_DOCUMENTS.SOURCE_MTIME, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SOURCE_URI,
                        CATALOG_DOCUMENTS.BIB_YEAR, CATALOG_DOCUMENTS.BIB_AUTHORS, CATALOG_DOCUMENTS.BIB_VENUE, CATALOG_DOCUMENTS.BIB_CITATION_COUNT,
                        CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID, CATALOG_DOCUMENTS.BIB_OPENALEX_ID, CATALOG_DOCUMENTS.BIB_DOI, CATALOG_DOCUMENTS.BIB_ENRICHED_AT, CATALOG_DOCUMENTS.SENSITIVE);
                for (var d : batch) {
                    String metaJson = jsonOrNull(d.get("metadata"));
                    // Same identity guard as doImportDocument (nexus-0ehwe arbiter class).
                    guardDocumentIdentity(ctx, tenant, s(d, "tumbler"), sourceUriOf(d));
                    insert = insert.values(tenant, s(d,"tumbler"), s(d,"title"), s(d,"author"), i(d,"year"),
                            nne(s(d,"content_type")), nne(s(d,"file_path")), nne(s(d,"corpus")),
                            DocumentCollectionRef.idOf(ctx, tenant, d, collectionIds), ni(i(d,"chunk_count"), 0),
                            nne(s(d,"head_hash")), tsOrNull(s(d,"indexed_at")),
                            jsonbVal(metaJson),
                            nd(dbl(d,"source_mtime")), nne(s(d,"alias_of")), sourceUriOf(d),
                            ni(i(d,"bib_year"), 0), nne(s(d,"bib_authors")),
                            nne(s(d,"bib_venue")), ni(i(d,"bib_citation_count"), 0),
                            nne(s(d,"bib_semantic_scholar_id")), nne(s(d,"bib_openalex_id")),
                            nne(s(d,"bib_doi")), tsOrNull(s(d,"bib_enriched_at")),
                            sensitiveFlag(d));
                }
                var written = insert.onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER)
                      .doUpdate()
                      .set(CATALOG_DOCUMENTS.TITLE,  EX_DOC_TITLE)
                      .set(CATALOG_DOCUMENTS.AUTHOR, EX_DOC_AUTHOR)
                      .set(CATALOG_DOCUMENTS.YEAR,   EX_DOC_YEAR)
                      .set(CATALOG_DOCUMENTS.CONTENT_TYPE,  EX_DOC_CTYPE)
                      .set(CATALOG_DOCUMENTS.FILE_PATH,  EX_DOC_FPATH)
                      .set(CATALOG_DOCUMENTS.CORPUS, EX_DOC_CORPUS)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, DSL.excluded(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID))
               .set(CATALOG_DOCUMENTS.DELETED_AT, CATALOG_DOCUMENTS.DELETED_AT)   // names deleted_at: the owner trigger of a store without vectors-078-4 is UPDATE OF physical_collection, deleted_at; unchanged value
                      .set(CATALOG_DOCUMENTS.CHUNK_COUNT, EX_DOC_CHUNKS)
                      .set(CATALOG_DOCUMENTS.HEAD_HASH,   EX_DOC_HEAD)
                      .set(CATALOG_DOCUMENTS.INDEXED_AT,  DSL.excluded(CATALOG_DOCUMENTS.INDEXED_AT))
                      .set(F_DOC_META,   EX_DOC_META)
                      // GREATEST: never downgrade source_mtime on re-import
                      .set(CATALOG_DOCUMENTS.SOURCE_MTIME, EX_DOC_SMTIME_GREATEST)
                      .set(CATALOG_DOCUMENTS.ALIAS_OF,  EX_DOC_ALIAS)
                      .set(CATALOG_DOCUMENTS.SOURCE_URI,    EX_DOC_URI)
                      .set(CATALOG_DOCUMENTS.BIB_YEAR,   EX_DOC_BIBY)
                      .set(CATALOG_DOCUMENTS.BIB_AUTHORS,   EX_DOC_BIAU)
                      .set(CATALOG_DOCUMENTS.BIB_VENUE,   EX_DOC_BIVE)
                      .set(CATALOG_DOCUMENTS.BIB_CITATION_COUNT,   EX_DOC_BICC)
                      .set(CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID,   EX_DOC_BIS2)
                      .set(CATALOG_DOCUMENTS.BIB_OPENALEX_ID,   EX_DOC_BIOA)
                      .set(CATALOG_DOCUMENTS.BIB_DOI,  EX_DOC_BIDOI)
                      .set(CATALOG_DOCUMENTS.BIB_ENRICHED_AT,   DSL.excluded(CATALOG_DOCUMENTS.BIB_ENRICHED_AT))
                      // nexus-rfvyy.6.4 (RDR-243): no SENSITIVE assignment, a re-import never lowers the flag;
                      // the raise follows as raiseWrittenRows.
                      .returningResult(CATALOG_DOCUMENTS.TUMBLER, ROW_INSERTED)
                      .fetch();
                raiseWrittenRows(ctx, tenant, batch.stream()
                    .filter(CatalogRepository::sensitiveFlag).map(d -> s(d, "tumbler")).toList(), SENS_REASON_IMPORT_RAISE, gate3);
                // nexus-rfvyy.6.24 / .6.23: the rows this statement inserted (not updated) inherit from a sensitive
                // tombstone of their source_uri, and one born flagged by its request gets its first audit row.
                var insertedTumblers = new java.util.HashSet<String>();
                for (var r : written) if (Boolean.TRUE.equals(r.value2())) insertedTumblers.add(r.value1());
                var freshUris = new java.util.LinkedHashMap<String, String>();
                var freshFlagged = new java.util.HashSet<String>();
                for (var d : batch) {
                    if (!insertedTumblers.contains(s(d, "tumbler"))) continue;
                    freshUris.put(s(d, "tumbler"), sourceUriOf(d));
                    if (sensitiveFlag(d)) freshFlagged.add(s(d, "tumbler"));
                }
                auditFreshRows(ctx, tenant, freshUris, freshFlagged, SENS_REASON_IMPORT_INHERIT, SENS_REASON_IMPORT_SET, gate3);
            }
            return rows.size();
        });
    }

    private void doImportDocument(DSLContext ctx, String tenant, Map<String, Object> request) {
        String metaJson = jsonOrNull(request.get("metadata"));
        final boolean incomingSensitive = sensitiveFlag(request);
        {   final Map<String, Object> d = DocumentCollectionRef.normalize(ctx, tenant, request);   // RDR-229 P3.5a D1
            // nexus-0ehwe arbiter class: address-arbitrated, and the DO UPDATE arm sets
            // source_uri — so both arms are exposed to ux_catalog_documents_live_source_uri.
            guardDocumentIdentity(ctx, tenant, s(d, "tumbler"), sourceUriOf(d));
            var written = ctx.insertInto(CATALOG_DOCUMENTS,
                    CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.AUTHOR, CATALOG_DOCUMENTS.YEAR,
                    CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.CORPUS, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CATALOG_DOCUMENTS.CHUNK_COUNT,
                    CATALOG_DOCUMENTS.HEAD_HASH, CATALOG_DOCUMENTS.INDEXED_AT, F_DOC_META, CATALOG_DOCUMENTS.SOURCE_MTIME, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SOURCE_URI,
                    CATALOG_DOCUMENTS.BIB_YEAR, CATALOG_DOCUMENTS.BIB_AUTHORS, CATALOG_DOCUMENTS.BIB_VENUE, CATALOG_DOCUMENTS.BIB_CITATION_COUNT,
                    CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID, CATALOG_DOCUMENTS.BIB_OPENALEX_ID, CATALOG_DOCUMENTS.BIB_DOI, CATALOG_DOCUMENTS.BIB_ENRICHED_AT, CATALOG_DOCUMENTS.SENSITIVE)
               .values(tenant, s(d,"tumbler"), s(d,"title"), s(d,"author"), i(d,"year"),
                       nne(s(d,"content_type")), nne(s(d,"file_path")), nne(s(d,"corpus")),
                       DocumentCollectionRef.idOf(ctx, tenant, d), ni(i(d,"chunk_count"), 0),
                       nne(s(d,"head_hash")), tsOrNull(s(d,"indexed_at")),
                       jsonbVal(metaJson),
                       nd(dbl(d,"source_mtime")), nne(s(d,"alias_of")), sourceUriOf(d),
                       ni(i(d,"bib_year"), 0), nne(s(d,"bib_authors")),
                       nne(s(d,"bib_venue")), ni(i(d,"bib_citation_count"), 0),
                       nne(s(d,"bib_semantic_scholar_id")), nne(s(d,"bib_openalex_id")),
                       nne(s(d,"bib_doi")), tsOrNull(s(d,"bib_enriched_at")),
                       incomingSensitive)
               .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER)
               .doUpdate()
               .set(CATALOG_DOCUMENTS.TITLE,  EX_DOC_TITLE)
               .set(CATALOG_DOCUMENTS.AUTHOR, EX_DOC_AUTHOR)
               .set(CATALOG_DOCUMENTS.YEAR,   EX_DOC_YEAR)
               .set(CATALOG_DOCUMENTS.CONTENT_TYPE,  EX_DOC_CTYPE)
               .set(CATALOG_DOCUMENTS.FILE_PATH,  EX_DOC_FPATH)
               .set(CATALOG_DOCUMENTS.CORPUS, EX_DOC_CORPUS)
               .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, DSL.excluded(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID))
               .set(CATALOG_DOCUMENTS.DELETED_AT, CATALOG_DOCUMENTS.DELETED_AT)   // names deleted_at: the owner trigger of a store without vectors-078-4 is UPDATE OF physical_collection, deleted_at; unchanged value
               .set(CATALOG_DOCUMENTS.CHUNK_COUNT, EX_DOC_CHUNKS)
               .set(CATALOG_DOCUMENTS.HEAD_HASH,   EX_DOC_HEAD)
               .set(CATALOG_DOCUMENTS.INDEXED_AT,  DSL.excluded(CATALOG_DOCUMENTS.INDEXED_AT))
               .set(F_DOC_META,   EX_DOC_META)
               // GREATEST: never downgrade source_mtime on re-import
               .set(CATALOG_DOCUMENTS.SOURCE_MTIME, EX_DOC_SMTIME_GREATEST)
               .set(CATALOG_DOCUMENTS.ALIAS_OF,  EX_DOC_ALIAS)
               .set(CATALOG_DOCUMENTS.SOURCE_URI,    EX_DOC_URI)
               .set(CATALOG_DOCUMENTS.BIB_YEAR,   EX_DOC_BIBY)
               .set(CATALOG_DOCUMENTS.BIB_AUTHORS,   EX_DOC_BIAU)
               .set(CATALOG_DOCUMENTS.BIB_VENUE,   EX_DOC_BIVE)
               .set(CATALOG_DOCUMENTS.BIB_CITATION_COUNT,   EX_DOC_BICC)
               .set(CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID,   EX_DOC_BIS2)
               .set(CATALOG_DOCUMENTS.BIB_OPENALEX_ID,   EX_DOC_BIOA)
               .set(CATALOG_DOCUMENTS.BIB_DOI,  EX_DOC_BIDOI)
               .set(CATALOG_DOCUMENTS.BIB_ENRICHED_AT,   DSL.excluded(CATALOG_DOCUMENTS.BIB_ENRICHED_AT))
               // nexus-rfvyy.6.4 (RDR-243): no SENSITIVE assignment, a re-import never lowers the flag; the
               // raise follows as raiseWrittenRows.
               .returningResult(CATALOG_DOCUMENTS.TUMBLER, ROW_INSERTED)
               .fetch();
            raiseWrittenRows(ctx, tenant, incomingSensitive ? List.of(s(d, "tumbler")) : List.of(), SENS_REASON_IMPORT_RAISE, gate3);
            // nexus-rfvyy.6.24: a row this statement inserted (not updated) inherits from a sensitive tombstone
            // of its source_uri.
            if (Boolean.TRUE.equals(written.get(0).value2())) {
                auditFreshRows(ctx, tenant, java.util.Map.of(s(d, "tumbler"), sourceUriOf(d)),
                    incomingSensitive ? java.util.Set.of(s(d, "tumbler")) : java.util.Set.of(),
                    SENS_REASON_IMPORT_INHERIT, SENS_REASON_IMPORT_SET, gate3);
            }
        }
    }

    /**
     * Fidelity-preserving link import. ON CONFLICT DO NOTHING.
     *
     * <p>Stale-snapshot class: link metadata (spans, created_by, created_at) does
     * not converge on re-import — a changed metadata value in the source is silently
     * dropped.  Identity fields (from_tumbler, to_tumbler, link_type) are immutable
     * once the link exists, so this is accepted for the initial migration.  Same
     * convergence gap as pre-nexus-9wz72 importChunk; revisit at final cutover if
     * stale link metadata surfaces in production.
     *
     * <p><b>Endpoint contract (nexus-tk070.p1 review fix 1, RDR-194 § D2):</b> a
     * TOMBSTONED endpoint (a {@code catalog_documents} row that exists but is
     * soft-deleted) still satisfies {@code fk_catalog_links_from_document} /
     * {@code fk_catalog_links_to_document} and writes — this path legitimately
     * writes edges for documents whose LIVE state it does not control. An
     * ABSENT endpoint (no {@code catalog_documents} row at all) is rejected by
     * the FK and surfaces as {@link DanglingEndpointException} (400 {@code
     * dangling_endpoint}, the same shape {@link #upsertLink} produces): ETL
     * callers must import documents before importing the links between them.
     */
    public void importLink(String tenant, Map<String, Object> lnk) {
        tenantScope.withTenant(tenant, ctx -> {
            doImportLink(ctx, tenant, lnk);
            return null;
        });
    }

    /**
     * nexus-1usso: GUC-once bulk link import — ONE multi-row {@code INSERT
     * ... ON CONFLICT DO NOTHING} statement per chunk. No dedup needed:
     * intra-statement conflicts against {@code DO NOTHING} are a documented
     * no-op (unlike {@code DO UPDATE}, which cannot affect the same row
     * twice).
     *
     * <p><b>Dangling endpoints (nexus-tk070.p1 review fix 1, RDR-194 § D2):</b>
     * a single Postgres statement is all-or-nothing — if ANY row in a chunk
     * violated {@code fk_catalog_links_from_document} /
     * {@code fk_catalog_links_to_document} (an endpoint with NO {@code
     * catalog_documents} row at all), the WHOLE chunk's INSERT would roll
     * back, including rows that would otherwise have succeeded — a raw
     * Postgres 23503 also poisons the surrounding transaction ("current
     * transaction is aborted") for any statement after it, which rules out
     * diagnosing the FAILED insert with a follow-up SELECT on the same
     * connection. So this validates every row's endpoints EXIST (live or
     * tombstoned — {@link #requireImportLinkEndpointsExist}) BEFORE issuing
     * the chunk's INSERT: no per-row skipping, no partial success (no
     * silent fallback — ETL must import documents before links), and the
     * {@link DanglingEndpointException} names the first offending {@code
     * (from_tumbler, to_tumbler, link_type)} row without ever touching the
     * DB with a doomed INSERT. The FK itself remains a backstop for the
     * (effectively unreachable within one request) race between the
     * precheck and the INSERT — if it fires anyway, the {@code catch} below
     * maps it to the same {@code DanglingEndpointException} type, without
     * per-row detail (a fresh SELECT is not safe once the transaction has
     * aborted).
     */
    public int importLinksBatch(String tenant, List<Map<String, Object>> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        return tenantScope.withTenant(tenant, ctx -> {
            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / 9);
            for (int start = 0; start < rows.size(); start += chunkSize) {
                var batch = rows.subList(start, Math.min(start + chunkSize, rows.size()));
                requireImportLinkEndpointsExist(ctx, tenant, batch);
                insertImportLinkChunkUnchecked(ctx, tenant, batch);
            }
            return rows.size();
        });
    }


    /**
     * The INSERT half of {@link #importLinksBatch}: one multi-row INSERT for
     * {@code batch}, with the raw SQLSTATE 23503 backstop that covers the
     * precheck-vs-insert TOCTOU window (a document hard-deleted between
     * {@link #requireImportLinkEndpointsExist}'s SELECT and this INSERT).
     *
     * <p><b>Unchecked</b>: it does NOT run the precheck. Public only so the
     * nexus-ndwzk test can drive the backstop directly — provoking the real
     * {@code fk_catalog_links_*_document} violation with the precheck bypassed
     * is the only deterministic way to prove the catch maps it to the same
     * {@link DanglingEndpointException} wire shape. Production callers go
     * through {@link #importLinksBatch}.
     */
    public void insertImportLinkChunkUnchecked(DSLContext ctx, String tenant, List<Map<String, Object>> batch) {
        var insert = ctx.insertInto(CATALOG_LINKS,
                CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META);
        for (var lnk : batch) {
            String metaJson = jsonOrNull(lnk.get("metadata"));
            insert = insert.values(DSL.val(tenant),
                    DSL.val(s(lnk,"from_tumbler")), DSL.val(s(lnk,"to_tumbler")), DSL.val(s(lnk,"link_type")),
                    DSL.val(nne(s(lnk,"from_span"))), DSL.val(nne(s(lnk,"to_span"))),
                    DSL.val(nne(s(lnk,"created_by"))),
                    // hygiene-001 (nexus-tk070.p6a follow-on): created_at is NOT
                    // NULL now; stamp "now" when the import row doesn't carry one
                    // (mirrors upsertCollection's identical fix).
                    DSL.val(createdAtOrNow(s(lnk,"created_at"))),
                    jsonbVal(metaJson));
        }
        try {
            insert.onConflict(CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE)
                  .doNothing()
                  .execute();
        } catch (org.jooq.exception.DataAccessException e) {
            if (!SqlConstraints.violatesAnyFk(e,
                    "fk_catalog_links_from_document", "fk_catalog_links_to_document")) {
                throw e;
            }
            String constraint = SqlConstraints.violated(e);
            List<String> missing = "fk_catalog_links_from_document".equals(constraint)
                ? List.of("from_tumbler") : List.of("to_tumbler");
            throw new DanglingEndpointException(missing,
                "dangling link endpoint in import batch (endpoint removed between "
                + "precheck and insert): " + String.join(", ", missing)
                + " does not resolve to any catalog document.");
        }
    }

    /**
     * Reject the WHOLE chunk if any row's {@code from_tumbler} or {@code
     * to_tumbler} resolves to NO {@code catalog_documents} row at all (live
     * or tombstoned) — the exact condition {@code
     * fk_catalog_links_from_document}/{@code fk_catalog_links_to_document}
     * enforces (nexus-tk070.p1 review fix 1). Runs BEFORE the chunk's
     * multi-row INSERT so a dangling row is named exactly, by its own
     * identity, without ever provoking the real constraint violation (see
     * {@link #importLinksBatch}'s javadoc for why a post-hoc diagnostic
     * query is not safe here).
     *
     * <p>nexus-ndwzk: parsing the PG 23503 DETAIL text to name the missing
     * endpoint from the backstop catch was considered and rejected — the DETAIL
     * wording is locale- and version-dependent, so the backstop names only the
     * SIDE (from/to) and this precheck stays the path that names the identity.
     */
    private static void requireImportLinkEndpointsExist(DSLContext ctx, String tenant, List<Map<String, Object>> batch) {
        var referenced = new LinkedHashSet<String>();
        for (var lnk : batch) {
            referenced.add(s(lnk, "from_tumbler"));
            referenced.add(s(lnk, "to_tumbler"));
        }
        var existing = new HashSet<>(ctx.select(CATALOG_DOCUMENTS.TUMBLER).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.in(referenced)))
            .fetch(CATALOG_DOCUMENTS.TUMBLER));
        for (var lnk : batch) {
            String fromT = s(lnk, "from_tumbler");
            String toT = s(lnk, "to_tumbler");
            List<String> missing = new ArrayList<>(2);
            if (!existing.contains(fromT)) missing.add("from_tumbler");
            if (!existing.contains(toT)) missing.add("to_tumbler");
            if (!missing.isEmpty()) {
                throw new DanglingEndpointException(missing,
                    "dangling link endpoint in import batch: " + String.join(", ", missing)
                    + " does not resolve to any catalog document"
                    + " (from_tumbler=" + fromT + " to_tumbler=" + toT
                    + " link_type=" + s(lnk, "link_type") + ").");
            }
        }
    }

    private void doImportLink(DSLContext ctx, String tenant, Map<String, Object> lnk) {
        String metaJson = jsonOrNull(lnk.get("metadata"));
        try {
            ctx.insertInto(CATALOG_LINKS,
                    CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE,
                    CATALOG_LINKS.FROM_SPAN, CATALOG_LINKS.TO_SPAN, CATALOG_LINKS.CREATED_BY, CATALOG_LINKS.CREATED_AT, F_LNK_META)
               .values(DSL.val(tenant),
                       DSL.val(s(lnk,"from_tumbler")), DSL.val(s(lnk,"to_tumbler")), DSL.val(s(lnk,"link_type")),
                       DSL.val(nne(s(lnk,"from_span"))), DSL.val(nne(s(lnk,"to_span"))),
                       DSL.val(nne(s(lnk,"created_by"))),
                       // hygiene-001: created_at is NOT NULL now (see
                       // insertImportLinkChunkUnchecked's identical fix).
                       DSL.val(createdAtOrNow(s(lnk,"created_at"))),
                       jsonbVal(metaJson))
               .onConflict(CATALOG_LINKS.TENANT_ID, CATALOG_LINKS.FROM_TUMBLER, CATALOG_LINKS.TO_TUMBLER, CATALOG_LINKS.LINK_TYPE)
               .doNothing()
               .execute();
        } catch (org.jooq.exception.DataAccessException e) {
            // nexus-tk070.p1 review fix 1 (RDR-194 § D2): map the FK
            // violation the SAME way upsertLink's catch does — an absent
            // endpoint (no catalog_documents row at all) is rejected; a
            // TOMBSTONED endpoint still satisfies the FK and writes.
            if (!SqlConstraints.violatesAnyFk(e,
                    "fk_catalog_links_from_document", "fk_catalog_links_to_document")) {
                throw e;
            }
            String constraint = SqlConstraints.violated(e);
            List<String> missing = "fk_catalog_links_from_document".equals(constraint)
                ? List.of("from_tumbler") : List.of("to_tumbler");
            throw new DanglingEndpointException(missing,
                "dangling link endpoint in import: " + String.join(", ", missing)
                + " does not resolve to any catalog document"
                + " (from_tumbler=" + s(lnk, "from_tumbler")
                + " to_tumbler=" + s(lnk, "to_tumbler")
                + " link_type=" + s(lnk, "link_type") + ").");
        }
    }

    /**
     * Convergent chunk manifest row import.
     *
     * <p>ON CONFLICT (tenant_id, doc_id, position) DO UPDATE SET — updates all
     * data columns so a re-index with changed chunk content converges to the new
     * state. Idempotency is preserved: when the incoming row is identical to the
     * stored row the SET is a no-op in effect (same values written). nexus-9wz72.
     *
     * @param collection caller-supplied collection (RDR-191, Hal ruling
     *                   2026-08-12) — required, non-blank. The engine
     *                   stamps it verbatim; it never infers one.
     */
    public void importChunk(String tenant, String docId, String collection, Map<String, Object> row) {
        requireNonBlank(collection, "collection");
        RenameFollow.run(collection, gate -> manifestWriteTxn(tenant, "catalog.importChunk " + collection, ctx -> {
            doImportChunk(ctx, tenant, docId, collection, gate, row);
            return null;
        }));
    }

    /**
     * RDR-176 P3 (Gap 1): GUC-once bulk chunk import for ONE document — all
     * *rows* land under one withTenant (one GUC set), matching the doc-scoped
     * {@code {doc_id, rows}} import envelope.
     *
     * @param collection caller-supplied collection (RDR-191, Hal ruling
     *                   2026-08-12) — required, non-blank, stamped on every
     *                   row.
     */
    public int importChunksBatch(String tenant, String docId, String collection, List<Map<String, Object>> rows) {
        requireNonBlank(collection, "collection");
        if (rows == null || rows.isEmpty()) { CollectionRegistry.readRowForEmptyWrite(tenantScope, tenant, collection); return 0; }
        return RenameFollow.run(collection, gate -> manifestWriteTxn(tenant, "catalog.importChunksBatch " + collection, ctx -> {
            // Conflict key: (tenant_id, doc_id, position). doc_id is constant for
            // this call (the {doc_id, rows} import envelope is per-document).
            var unique = new java.util.LinkedHashMap<Integer, Map<String, Object>>(rows.size());
            for (var row : rows) unique.put(i(row, "position"), row);
            List<Map<String, Object>> deduped = List.copyOf(unique.values());

            // Case-1 duty only (RDR-191): does docId exist at all?
            requireDocumentExists(ctx, tenant, docId);
            // nexus-11gh6 rev 2 §2.2: gate BEFORE the insert loop below —
            // one acquisition per transaction is enough (pg_advisory_xact_lock_shared
            // is re-entrant within a transaction; the index-run lock follows it
            // below, as in writeManifestRows). ONE collection for
            // the whole call now (RDR-191).
            acquireSweepGateShared(ctx, tenant, gate);   // the label this attempt was given (RenameFollow)
            // RDR-210 Phase 6 Step 1: this leg writes manifest rows (UPSERT_IMPORT), so it takes the
            // document's index-run lock after the gate, in writeManifestRows's order; a document move
            // for the same document then either precedes it or waits for it.
            acquireIndexRunLock(ctx, tenant, docId);
            final String coll = registryFirst(ctx, tenant, collection, gate);   // the id is the identity: the row's CURRENT label

            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / 10);
            for (int start = 0; start < deduped.size(); start += chunkSize) {
                // nexus-11gh6 §7d: routed through the single-homed insert
                // helper, one call per chunk — `deduped` above already
                // guarantees no two rows in `batch` share a conflict key, so
                // batching through ONE multi-row statement per chunk stays
                // safe.
                var batch = deduped.subList(start, Math.min(start + chunkSize, deduped.size()));
                // nexus-pvkbv: a changed-content import puts another chunk at a held position; see appendOneDocumentTx.
                Map<Integer, String> writtenAt = chashesByPosition(batch);
                final Gate3 spansGate = DepartedWriterSpans.pinned(gate3);   // read once for the pass
                Map<Integer, DepartedWriterSpans.Gone> priorAt =
                    DepartedWriterSpans.rowsAt(ctx, tenant, docId, writtenAt.keySet(), spansGate);
                insertManifestChunkRows(ctx, tenant, docId, coll, batch, ManifestInsertMode.UPSERT_IMPORT);
                DepartedWriterSpans.clearDisplaced(ctx, tenant, docId, coll, priorAt, writtenAt, spansGate);
            }
            return rows.size();
        }));
    }

    private void doImportChunk(DSLContext ctx, String tenant, String docId, String collection, String gate,
                                Map<String, Object> row) {
        requireDocumentExists(ctx, tenant, docId);
        acquireSweepGateShared(ctx, tenant, gate);   // the label this attempt was given (RenameFollow)
        acquireIndexRunLock(ctx, tenant, docId);
        collection = registryFirst(ctx, tenant, collection, gate);   // the id is the identity: the row's CURRENT label
        Map<Integer, String> writtenAt = chashesByPosition(List.of(row));
        final Gate3 spansGate = DepartedWriterSpans.pinned(gate3);   // read once for the pass
        Map<Integer, DepartedWriterSpans.Gone> priorAt = DepartedWriterSpans.rowsAt(ctx, tenant, docId, writtenAt.keySet(), spansGate);
        insertManifestChunkRows(ctx, tenant, docId, collection, List.of(row), ManifestInsertMode.UPSERT_IMPORT);
        DepartedWriterSpans.clearDisplaced(ctx, tenant, docId, collection, priorAt, writtenAt, spansGate);
    }

    /**
     * Fidelity-preserving collection import.
     *
     * <p>ON CONFLICT (tenant_id, name) DO NOTHING: an import NEVER overwrites an existing
     * row (recovery-bundle import must not clobber a registered collection) -- surviving
     * contract per {@code importCollection_doesNotOverwriteLiveRow}.
     *
     * <p>RDR-204 Phase 1 (Sam's decision): this used to be a conditional
     * {@code DO UPDATE ... WHERE (embedding_model = '' AND content_type = '' AND owner_id
     * = '')} -- upgrading a backfill/auto-registered STUB row (all three discriminators
     * blank) in place, created by fk-002-0-backfill-stubs or by PgVectorRepository
     * .upsertChunks' since-retired auto-registration. hygiene-002-1's three non-empty
     * CHECK constraints on those same three columns make that WHERE clause permanently
     * unsatisfiable now -- no row can exist with any of them blank -- so the stub-upgrade
     * arm was unreachable dead code. Replaced with a plain DO NOTHING: the surviving
     * behavior (never overwrite an existing row) is identical to what the WHERE clause
     * already produced for every row the table's own constraints allow, with no branch
     * that can never fire.
     *
     * <p>nz() for timestamptz columns: '' is invalid in timestamptz; NULL means "not set".
     * catalog-002-1-temporal-typing (RDR-156 P0.2) converted these columns to timestamptz NULL.
     */
    public void importCollection(String tenant, Map<String, Object> coll) {
        CollectionMint.refusingRace(tenantScope, tenant, () -> tenantScope.withTenant(tenant, ctx -> {
            doImportCollection(ctx, tenant, coll);
            return null;
        }), ctx -> CollectionMint.refuseLiveTupleConflicts(ctx, tenant, List.of(coll), gate3));
    }

    /**
     * nexus-1usso: GUC-once bulk collection import — ONE multi-row
     * {@code INSERT ... ON CONFLICT DO NOTHING} statement per chunk (see
     * {@link #doImportCollection}'s javadoc for why this is DO NOTHING, not a
     * conditional DO UPDATE, after RDR-204 Phase 1's stub-upgrade retirement).
     * nexus-xtmtf: jOOQ's chained {@code .values()} supports a dynamic row
     * count, and the nullable timestamptz columns bind as OffsetDateTime
     * (blank -> NULL) — zero raw SQL, one statement per chunk preserved. Rows
     * are deduped on {@code name} (the conflict key) within a chunk, last
     * occurrence wins (a name repeated within one batch still contributes
     * only one row to the INSERT's VALUES list; the dedupe is orthogonal to
     * the ON CONFLICT behavior, which never fires for an already-existing row
     * regardless of dedupe).
     */
    public int importCollectionsBatch(String tenant, List<Map<String, Object>> rows) {
        return importCollectionsBatchReport(tenant, rows).imported();
    }

    /**
     * The result of an ETL collection import: the rows sent, and the NEW rows whose {@code live} state was corrected
     * to {@code quarantine} because their name or content_type carries the prefix
     * ({@link CollectionRegistration#stateCorrectedOnImport}, RDR-229 P2.5). The route returns both; an existing row
     * is skipped and never named. {@code refused} names the rows whose label the P3.6 rule refuses (RDR-229 item 10):
     * only those rows are refused, the rest of the batch imports, and {@code imported} counts the rows sent that
     * were not refused.
     */
    public record ImportCollectionsResult(int imported, List<String> stateCorrected,
                                          List<ImportLabelRefusals.Refusal> refused) {}

    /** {@link #importCollectionsBatch}, also naming the rows whose state it corrected. */
    public ImportCollectionsResult importCollectionsBatchReport(String tenant, List<Map<String, Object>> rows) {
        if (rows == null || rows.isEmpty()) return new ImportCollectionsResult(0, List.of(), List.of());
        var freshRows = new java.util.concurrent.atomic.AtomicReference<List<Map<String, Object>>>(List.of());
        return CollectionMint.refusingRace(tenantScope, tenant, () -> tenantScope.withTenant(tenant, ctx -> {
            lockCollectionImport(ctx, tenant);
            var refusals = new ImportLabelRefusals();
            for (var coll : rows) CollectionMint.refuseSuppliedId(coll);
            // RDR-229 P4.1 step 5 (restore-ids, A5): once the registry is id-only a tombstone and a live row may share a label, so the collapse is by (label, state) and a label
            // sent twice in one state is refused by name (the wire carries no id to tell the two apart). Before step 5 a label is one row, and the last occurrence wins as before.
            final boolean idOnly = RegistryIdOnly.now(ctx);
            var unique = new java.util.LinkedHashMap<String, Map<String, Object>>(rows.size());
            var stateCount = new java.util.HashMap<String, Integer>();
            for (var coll : rows) {
                String key = idOnly ? s(coll, "name") + "\u0000" + (isTombstoneRow(coll) ? "t" : "l") : s(coll, "name");
                unique.put(key, coll);
                stateCount.merge(key, 1, Integer::sum);
            }
            if (idOnly) {
                for (var e : stateCount.entrySet()) {
                    if (e.getValue() > 1) {
                        String label = e.getKey().substring(0, e.getKey().indexOf('\u0000'));
                        refusals.refuseDuplicate(label, e.getKey().endsWith("\u0000t"), "the file sends " + e.getValue()
                            + " of this label and state; the import cannot tell them apart without an id");
                    }
                }
            }
            // a row is refused for its label (the rules below) or, after step 5, for its (label, state) alone: a duplicated state does not refuse the label's other state
            final java.util.function.Predicate<Map<String, Object>> refusedRow = c -> refusals.refuses(s(c, "name")) || (idOnly && refusals.refusesState(existenceKey(true, c)));
            // RDR-229 P3.6 and item 10: a NUL or a lone surrogate cannot be bound into the lookups below (a database
            // error, not a 400); the row is refused, the batch goes on.
            List<Map<String, Object>> deduped = List.copyOf(
                refusals.keepStorable(unique.values().stream().filter(c -> !refusedRow.test(c)).toList(), c -> s(c, "name")));

            // RDR-229 P2.5 (review S-import): the model_version and lifecycle_state checks judge a row that will be
            // INSERTed. A name already registered is a no-op (ON CONFLICT DO NOTHING), so it is left out here and
            // never reaches them: re-importing an existing legacy row with a blank version is not a 400. One SELECT
            // of the existing names for the whole batch.
            Set<String> existing = idOnly
                ? existingRowsByState(ctx, tenant, deduped, refusals)
                : existingCollectionNames(ctx, tenant, deduped.stream().map(c -> s(c, "name")).toList());
            // RDR-229 P3.6 and item 10: the label rule an import applies (the shape and not_reserved) to a NEW row, which
            // is refused alone, never the minted-form clause (an import carries another install's labels, engine-minted ones included) and never
            // an existing row (skipped here). A row refused for its label is judged by no later check.
            List<Map<String, Object>> shaped = refusals.keepImportable(
                deduped.stream().filter(c -> !refusedRow.test(c) && !existing.contains(existenceKey(idOnly, c))).toList(), c -> s(c, "name"));
            // nexus-3fsyx: validate the WHOLE deduped batch before any chunk's INSERT
            // executes, mirroring doImportCollection's single-row guard -- a row with no
            // content_type refuses the batch atomically (nothing lands) rather than
            // letting rows preceding it land in an earlier chunk before a later chunk's
            // CheckViolation aborts the call. A row refused for its label is not judged.
            for (var coll : deduped) {
                if (refusedRow.test(coll)) continue;  // refused (for its label, or as a duplicated state): judged by no other check
                String batchContentType = s(coll, "content_type");
                if (batchContentType == null || batchContentType.isBlank()) {
                    throw new EmbeddingProfileConflictException(
                        "importing collection '" + s(coll, "name") + "' requires content_type; none was supplied");
                }
            }

            // linda 2026-11-23, folio's review SB2: a label reserved until P4.1 is refused as a row of the report, the batch goes on
            List<Map<String, Object>> fresh = LabelReuseGuard.keepImportable(ctx, tenant,   // ask p41-label-reuse-scope: not onto a label a target-resident retired row bears with content
                refusals.keepUnreserved(shaped, c -> s(c, "name"), label -> LabelReserved.isReserved(ctx, tenant, label, null)), refusals, gate3);
            CollectionRegistration.requireStatesAgreeWithNames(fresh);
            freshRows.set(fresh);
            CollectionMint.refuseLiveTupleConflicts(ctx, tenant, fresh, gate3);
            List<String> corrected = fresh.stream().filter(CollectionRegistration::stateCorrectedOnImport)
                .map(c -> s(c, "name")).toList();

            final int cols = 11;
            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / cols);
            // a live row whose label the same batch sends a tombstone of goes in AFTER that tombstone is stamped, so the two never meet in the live-label index (the tombstone
            // is inserted live and stamped, as every tombstone is); RDR-229 P4.1 step 5, restore-ids, A5
            var tombstonedLabels = new java.util.HashSet<String>();
            if (idOnly) fresh.stream().filter(CatalogRepository::isTombstoneRow).forEach(c -> tombstonedLabels.add(s(c, "name")));
            List<Map<String, Object>> liveAfterTombstone = fresh.stream().filter(c -> !isTombstoneRow(c) && tombstonedLabels.contains(s(c, "name"))).toList();
            List<Map<String, Object>> firstPass = fresh.stream().filter(c -> !liveAfterTombstone.contains(c)).toList();
            var stampedTombstones = new ArrayList<Object[]>();
            for (List<Map<String, Object>> pass : List.of(firstPass, liveAfterTombstone))
            for (int start = 0; start < pass.size(); start += chunkSize) {
                var batch = pass.subList(start, Math.min(start + chunkSize, pass.size()));
                // RDR-229 P4.1 A3a: once the registry is id-only (RegistryIdOnly) the INSERT does not name superseded_by (the stamp below writes the id).
                // The column list is written in the statement, in the order of importInsertValues, so that CollectionLifecycleWritersPinTest sees LIFECYCLE_STATE.
                var insert = ctx.insertInto(CATALOG_COLLECTIONS, idOnly
                        ? List.<Field<?>>of(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                            CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                            CATALOG_COLLECTIONS.DISPLAY_NAME, CATALOG_COLLECTIONS.SUPERSEDED_AT, CATALOG_COLLECTIONS.CREATED_AT,
                            CATALOG_COLLECTIONS.LIFECYCLE_STATE, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                        : List.<Field<?>>of(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                            CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                            CATALOG_COLLECTIONS.DISPLAY_NAME, CATALOG_COLLECTIONS.SUPERSEDED_BY, CATALOG_COLLECTIONS.SUPERSEDED_AT,
                            CATALOG_COLLECTIONS.CREATED_AT, CATALOG_COLLECTIONS.LIFECYCLE_STATE));
                for (Map<String, Object> coll : batch) {
                    insert = insert.values(importInsertValues(tenant, coll, idOnly));
                }
                var landedRows = insert.onConflict(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME)
                      .where(CollectionIdReads.liveLabelConflict())  // RDR-229 G15 (see upsertCollection)
                      .doNothing()
                      .returning(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.COLLECTION_ID)
                      .fetch();
                List<String> landed = landedRows.map(r -> r.get(CATALOG_COLLECTIONS.NAME));
                // RDR-229 P3.1: rows inserted live above; the tombstones are stamped once the whole chunk is in, so a
                // successor in the same chunk (after its predecessor) resolves, and a missing one gives the row's own id.
                if (idOnly) {
                    // a label can be shared now: the row just written is found by the id the INSERT returned (one row per label and state in a pass), and stamped again after the
                    // last pass, so a successor inserted later in the batch (a live row of a label whose tombstone went in first) is the one it names
                    var idByName = new java.util.HashMap<String, Long>();   // a label lands once per pass: a pass holds one row of it
                    for (var r : landedRows) idByName.put(r.get(CATALOG_COLLECTIONS.NAME), r.get(CATALOG_COLLECTIONS.COLLECTION_ID));
                    for (Map<String, Object> coll : batch) {
                        Long id = isTombstoneRow(coll) ? idByName.get(s(coll, "name")) : null;
                        if (id == null) continue;
                        CollectionTombstones.stampTombstoneById(ctx, tenant, id, nne(s(coll, "superseded_by")));
                        stampedTombstones.add(new Object[] {id, nne(s(coll, "superseded_by"))});
                    }
                } else {
                    for (Map<String, Object> coll : batch) {
                        if (landed.contains(s(coll, "name"))) {
                            CollectionTombstones.stampTombstone(ctx, tenant, s(coll, "name"), nne(s(coll, "superseded_by")));
                        }
                    }
                }
                // and the tombstones of the tenant that already name one of the rows that landed point at them now
                CollectionTombstones.repointTombstonesNaming(ctx, tenant, landed);
            }
            for (Object[] t : stampedTombstones) CollectionTombstones.stampTombstoneById(ctx, tenant, (Long) t[0], (String) t[1]);
            corrected.forEach(name -> logStateCorrected(tenant, name));
            var refused = refusals.inSentOrder(rows.stream().map(c -> s(c, "name")).toList());
            refused.forEach(r -> log.warn("event=collection_import_label_refused tenant={} rule={} label_chars={}",
                tenant, r.rule(), r.name().length()));
            return new ImportCollectionsResult(
                (int) rows.stream().filter(c -> !refusedRow.test(c)).count(), corrected, refused);
        }), ctx -> CollectionMint.refuseLiveTupleConflicts(ctx, tenant, freshRows.get(), gate3));
    }

    private static void logStateCorrected(String tenant, String name) {
        log.warn("event=collection_import_state_corrected tenant={} name={} from=live to=quarantine "
                 + "reason=prefix-evidence", tenant, name);
    }

    /**
     * One collection import at a time per tenant (a transaction-scoped advisory lock keyed by a stable hash of the tenant): after step 5 no name key serialises two imports of one
     * file, and the existence read is READ COMMITTED, so two of them could both find a tombstone absent and both insert it (restore-ids, A5 review I1).
     */
    private static void lockCollectionImport(DSLContext ctx, String tenant) {
        ctx.select(DSL.function("pg_advisory_xact_lock", Object.class,
                DSL.function("hashtextextended", Long.class, DSL.val("nexus.collection_import:" + tenant), DSL.inline(0L))))
            .fetch();
    }

    /** True when a registry row sent on the label-only wire is a tombstone: it names a successor. */
    private static boolean isTombstoneRow(Map<String, Object> coll) {
        String successor = nne(s(coll, "superseded_by"));
        return successor != null && !successor.isEmpty();
    }

    /** What an import row's existence is judged by: the label before step 5 (one row per label), the label and the state after it. */
    private static String existenceKey(boolean idOnly, Map<String, Object> coll) {
        return idOnly ? s(coll, "name") + "\u0000" + (isTombstoneRow(coll) ? "t" : "l") : s(coll, "name");
    }

    /**
     * After step 5 (RDR-229 P4.1, restore-ids, A5): the (label, state) keys of {@code rows} that the tenant's registry already holds, so a live row skips a live row and a
     * tombstone skips a tombstone, and a label held only as a tombstone does not skip a live import. A (label, state) the registry holds more than once, that a row also sends,
     * is refused by name: the label-only wire cannot say which of them the row is.
     */
    private static Set<String> existingRowsByState(DSLContext ctx, String tenant, List<Map<String, Object>> rows, ImportLabelRefusals refusals) {
        Set<String> incoming = new java.util.HashSet<>();
        for (var r : rows) incoming.add(existenceKey(true, r));
        Set<String> out = new java.util.HashSet<>();
        List<String> names = rows.stream().map(c -> s(c, "name")).distinct().toList();
        final int chunk = Math.max(1, MAX_BATCH_PARAMS - 1);
        var tomb = CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull();
        for (int start = 0; start < names.size(); start += chunk) {
            var found = ctx.select(CATALOG_COLLECTIONS.NAME, tomb, DSL.count())
                .from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                    .and(CATALOG_COLLECTIONS.NAME.in(names.subList(start, Math.min(start + chunk, names.size())))))
                .groupBy(CATALOG_COLLECTIONS.NAME, tomb).fetch();
            for (var r : found) {
                String key = r.value1() + "\u0000" + (Boolean.TRUE.equals(r.value2()) ? "t" : "l");
                out.add(key);
                if (r.value3() > 1 && incoming.contains(key)) {
                    refusals.refuseDuplicate(r.value1(), Boolean.TRUE.equals(r.value2()), "the registry already holds " + r.value3()
                        + " of this label and state; the import cannot tell which one the row is without an id");
                }
            }
        }
        return out;
    }

    /** The names among {@code names} that already have a {@code catalog_collections} row for {@code tenant}. */
    private static Set<String> existingCollectionNames(DSLContext ctx, String tenant, List<String> names) {
        // One bind per name plus the tenant, so the IN list is chunked to the same bind budget as the INSERT
        // (PostgreSQL's protocol allows 32767 parameters).
        Set<String> out = new java.util.HashSet<>();
        final int chunk = Math.max(1, MAX_BATCH_PARAMS - 1);
        for (int start = 0; start < names.size(); start += chunk) {
            out.addAll(ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                    .and(CATALOG_COLLECTIONS.NAME.in(names.subList(start, Math.min(start + chunk, names.size())))))
                .fetch(CATALOG_COLLECTIONS.NAME));
        }
        return out;
    }

    /**
     * One row's values for an import's INSERT, in the order of the column list written in {@link #importCollectionsBatchReport} and {@link #doImportCollection}
     * ({@code superseded_by} is in both only while the registry still has it, not {@link RegistryIdOnly}: RDR-229 P4.1 A3a). The row is inserted live and
     * {@link CollectionTombstones#stampTombstone} writes the tombstone (the id, and the text before the switch). The ON CONFLICT arbiter is not this switch's
     * ({@link CollectionIdReads#liveLabelConflict}). The column lists stay in the statements, not here, because CollectionLifecycleWritersPinTest reads them there.
     */
    private static List<Object> importInsertValues(String tenant, Map<String, Object> coll, boolean idOnly) {
        var vals = new java.util.ArrayList<Object>(java.util.Arrays.asList(tenant,
            s(coll, "name"), nne(s(coll, "content_type")),
            nne(s(coll, "owner_id")), nne(s(coll, "embedding_model")),
            CollectionRegistration.importModelVersion(coll), nne(s(coll, "display_name"))));
        if (!idOnly) vals.add("");
        // hygiene-001: created_at is NOT NULL now; stamp "now" when the import row doesn't carry one (see upsertCollection).
        vals.add(tsOrNull(s(coll, "superseded_at")));
        vals.add(createdAtOrNow(s(coll, "created_at")));
        // RDR-204 nexus-ft04v.4/.5: lifecycle_state carries a NOT NULL + enum CHECK (hygiene-002) that a fresh INSERT here 23502'd on
        // before this fix -- same quarantine-prefix rule as upsertCollection's own new-row branch.
        vals.add(CollectionRegistration.lifecycleStateForImport(coll));
        // RDR-229 P4.1 step 5 (restore-ids, A5): a tombstone is inserted ALREADY a tombstone (superseded_by_id preset), so it never sits live and never meets the live-label or
        // live-tuple index beside a live row of its label; the import stamps it by the id the INSERT returned, in the same transaction. The registry has no CHECK or foreign key
        // on the column once step 5 has dropped superseded_by (the chosen preset 0 is any non-null id: the stamp replaces it before the statement returns).
        if (idOnly) vals.add(isTombstoneRow(coll) ? (Object) TOMBSTONE_PRESET_ID : null);
        return vals;
    }

    /** The placeholder successor id of a tombstone row at INSERT; {@link CollectionTombstones#stampTombstoneById} replaces it. */
    private static final long TOMBSTONE_PRESET_ID = 0L;

    private void doImportCollection(DSLContext ctx, String tenant, Map<String, Object> coll) {
        lockCollectionImport(ctx, tenant);
        CollectionMint.refuseSuppliedId(coll);
        // ON CONFLICT DO NOTHING: an import never overwrites an existing row (see this
        // method's caller's javadoc for why the old conditional stub-upgrade DO UPDATE
        // was retired). nexus-xtmtf: single-row delegate of the importCollectionsBatch
        // DSL shape.
        //
        // nexus-3fsyx: refuse loud, naming the missing field, before the INSERT runs --
        // mirrors upsertCollection's identical content_type guard. Without this, a
        // missing content_type reached hygiene-002-1's non-empty CHECK unguarded on a
        // fresh row, surfacing as an opaque CheckViolation (23514) that CatalogHandler's
        // generic catch turns into a 409 with no field named, instead of the uniform
        // EmbeddingProfileConflictException 422 the interactive registration path gives
        // for the identical input.
        String importContentType = s(coll, "content_type");
        if (importContentType == null || importContentType.isBlank()) {
            throw new EmbeddingProfileConflictException(
                "importing collection '" + s(coll, "name") + "' requires content_type; none was supplied");
        }
        CollectionLabel.requireStorable(s(coll, "name"));
        // An already registered name is a no-op: skip it before the version and state checks (see the batch).
        if (RegistryIdOnly.now(ctx)) {
            // RDR-229 P4.1 step 5 (restore-ids, A5): a label held only as a tombstone does not skip a live row; the state decides, as in the batch
            var duplicates = new ImportLabelRefusals();
            Set<String> held = existingRowsByState(ctx, tenant, List.of(coll), duplicates);
            if (duplicates.refusesState(existenceKey(true, coll))) {
                var refusal = duplicates.inSentOrder(List.of(s(coll, "name"))).get(0);
                throw new IllegalArgumentException("collection '" + s(coll, "name") + "' is refused (" + refusal.rule() + "): " + refusal.reason());
            }
            if (held.contains(existenceKey(true, coll))) {
                return;
            }
        } else if (!existingCollectionNames(ctx, tenant, List.of(s(coll, "name"))).isEmpty()) {
            return;
        }
        CollectionRegistration.requireStatesAgreeWithNames(List.of(coll));
        // RDR-229 P3.6: a new row's shape. One row is one collection, so refusing the call IS refusing that collection
        // (item 10); the batch report names a refused row instead because it has others to carry on with.
        CollectionLabel.validateImport(s(coll, "name"));   // the shape and not_reserved (nexus-qkj8a), never the minted form
        LabelReserved.requireFree(ctx, tenant, s(coll, "name"));   // linda 2026-11-23, folio's review SB2: 409 label_reserved
        CollectionMint.requireReusableImport(ctx, tenant, coll, gate3);   // ask p41-label-reuse-scope: 409 label_held_by_retired_content, tuple lock first (a fresh row, so no retired holder of a tombstone's state)
        CollectionMint.refuseLiveTupleConflicts(ctx, tenant, List.of(coll), gate3);
        final boolean idOnly = RegistryIdOnly.now(ctx);   // RDR-229 P4.1 A3a: id-only INSERT, as in the batch
        // Columns in the statement, in the order of importInsertValues (see the batch); CollectionLifecycleWritersPinTest sees LIFECYCLE_STATE here.
        var insert = ctx.insertInto(CATALOG_COLLECTIONS, idOnly
                ? List.<Field<?>>of(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                    CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                    CATALOG_COLLECTIONS.DISPLAY_NAME, CATALOG_COLLECTIONS.SUPERSEDED_AT, CATALOG_COLLECTIONS.CREATED_AT,
                    CATALOG_COLLECTIONS.LIFECYCLE_STATE, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                : List.<Field<?>>of(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                    CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                    CATALOG_COLLECTIONS.DISPLAY_NAME, CATALOG_COLLECTIONS.SUPERSEDED_BY, CATALOG_COLLECTIONS.SUPERSEDED_AT,
                    CATALOG_COLLECTIONS.CREATED_AT, CATALOG_COLLECTIONS.LIFECYCLE_STATE))
           .values(importInsertValues(tenant, coll, idOnly));
        var landedRows = insert.onConflict(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME)
              .where(CollectionIdReads.liveLabelConflict())  // RDR-229 G15 (see upsertCollection)
              .doNothing()
              .returning(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.COLLECTION_ID)
              .fetch();
        List<String> landed = landedRows.map(r -> r.get(CATALOG_COLLECTIONS.NAME));
        if (!landed.isEmpty()) {
            if (idOnly) {   // the row written is found by its id: a label can be shared, and a live row of it may sit beside this tombstone
                if (isTombstoneRow(coll)) {
                    CollectionTombstones.stampTombstoneById(ctx, tenant, landedRows.get(0).get(CATALOG_COLLECTIONS.COLLECTION_ID), nne(s(coll, "superseded_by")));
                }
            } else {
                CollectionTombstones.stampTombstone(ctx, tenant, s(coll, "name"), nne(s(coll, "superseded_by")));
            }
            CollectionTombstones.repointTombstonesNaming(ctx, tenant, landed);
        }
        // Logged once the row is stored, as the batch path does: importModelVersion above can still refuse.
        if (CollectionRegistration.stateCorrectedOnImport(coll)) {
            logStateCorrected(tenant, s(coll, "name"));
        }
    }

    // ══════════════════════════════════════════════════════════════════════════
    // DOCUMENT SENSITIVITY (nexus-rfvyy.6.4, RDR-243): the flag is one-way
    // ══════════════════════════════════════════════════════════════════════════

    /** Audit reasons of the engine's own write rules (the audited route carries the caller's reason). */
    static final String SENS_REASON_REGISTER_RAISE = "register_raise";
    static final String SENS_REASON_REGISTER_INHERIT = "register_inherit";
    /** nexus-rfvyy.6.23: a fresh registration carrying sensitive=true (the row was born flagged). */
    static final String SENS_REASON_REGISTER_SET = "register_set";
    /** nexus-rfvyy.6.24: a fresh upsert / import row took the flag from a sensitive tombstone of its source_uri. */
    static final String SENS_REASON_UPSERT_INHERIT = "upsert_inherit";
    static final String SENS_REASON_IMPORT_INHERIT = "import_inherit";
    /** nexus-rfvyy.6.23: a fresh upsert / import row born flagged by its own request (first audit row). */
    static final String SENS_REASON_UPSERT_SET = "upsert_set";
    static final String SENS_REASON_IMPORT_SET = "import_set";
    static final String SENS_REASON_MERGE = "merge";
    /** nexus-rfvyy.6.6: upsert (POST /register with a tumbler) raised a stored, plain row. */
    static final String SENS_REASON_UPSERT_RAISE = "upsert_raise";
    /** nexus-rfvyy.6.6: an import (single or batch) raised a stored, plain row. */
    static final String SENS_REASON_IMPORT_RAISE = "import_raise";

    /**
     * The audit actor of a change the engine makes by its own rule (register raise or inherit, merge). Those
     * paths run inside a repository call with no caller identity in scope (the db package does not see the
     * HTTP principal), and the rule, not a person, made the change; the reason names the rule and the row it
     * followed. The audited route records the real actor.
     */
    static final String SENS_ACTOR_ENGINE = "engine";

    /** The most recent TOMBSTONED row of a source URI: its tumbler and whether it was sensitive. */
    private record Predecessor(String tumbler, boolean sensitive) {}

    // TOMBSTONE-EXEMPT (nexus-rfvyy.6.4): the predecessor lookup reads ONLY tombstoned rows
    // (deleted_at IS NOT NULL) on purpose: a delete-then-re-index must see what the deleted row carried.
    private static Predecessor mostRecentTombstoned(DSLContext ctx, String tenant, String sourceUri) {
        var r = ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SENSITIVE).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.SOURCE_URI.eq(sourceUri))
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull()))
            .orderBy(CATALOG_DOCUMENTS.DELETED_AT.desc(), CATALOG_DOCUMENTS.TUMBLER.desc())
            .limit(1)
            .fetchOne();
        return r == null ? null : new Predecessor(r.value1(), Boolean.TRUE.equals(r.value2()));
    }

    /** {@link #mostRecentTombstoned} for many source URIs in ONE query (the batch register). */
    private static java.util.Map<String, Predecessor> mostRecentTombstonedMany(
            DSLContext ctx, String tenant, List<String> sourceUris) {
        java.util.Map<String, Predecessor> out = new java.util.HashMap<>();
        if (sourceUris.isEmpty()) return out;
        // TOMBSTONE-EXEMPT (nexus-rfvyy.6.4): tombstoned rows only, see mostRecentTombstoned.
        var rows = ctx.select(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.SENSITIVE)
            .from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.SOURCE_URI.in(sourceUris))
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNotNull()))
            .orderBy(CATALOG_DOCUMENTS.SOURCE_URI, CATALOG_DOCUMENTS.DELETED_AT.desc(), CATALOG_DOCUMENTS.TUMBLER.desc())
            .fetch();
        for (var r : rows) {
            out.putIfAbsent(r.value1(), new Predecessor(r.value2(), Boolean.TRUE.equals(r.value3())));
        }
        return out;
    }

    /**
     * Raise {@code sensitive} (false to true) on the rows an upsert or import has just written for a request that
     * asked for the flag, and audit exactly the rows that changed. Called AFTER the INSERT ... ON CONFLICT in the
     * same transaction, with the tumblers of the written rows whose request carried {@code sensitive = true}.
     *
     * <p><b>Method.</b> The audit set is the {@code RETURNING} of the raising statement itself:
     * {@code UPDATE ... SET sensitive = true WHERE tumbler IN (...) AND NOT sensitive RETURNING tumbler}. A row
     * the preceding INSERT inserted flagged does not match (it is already true), and a row it conflicted with is
     * row-locked by this transaction by then, so no other writer can flip it between the INSERT and this UPDATE.
     * Whatever happened to the row before our INSERT reached it is therefore irrelevant: an audited clear that
     * committed after we started, or a plain row another transaction inserted after we looked, is simply found
     * plain here and raised once, with one audit row. Two writers raising the same row serialize on the row
     * lock and the second finds it already true. No audit decision is made from a read taken earlier.
     *
     * <p>The ON CONFLICT arms assign no {@code sensitive} value, which is also what keeps the flag one-way on
     * every upsert and import. Tombstoned rows are included: an upsert un-tombstones its row and an import
     * raises the flag on a tombstoned row too, either way the flag changed and the audit row is owed.
     */
    // TOMBSTONE-EXEMPT (nexus-rfvyy.6.6): touches live AND tombstoned rows on purpose, see the javadoc above.
    private static void raiseWrittenRows(DSLContext ctx, String tenant, List<String> tumblers, String reason, Gate3 gate3) {
        if (tumblers.isEmpty()) return;
        var raised = ctx.update(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.SENSITIVE, true)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.TUMBLER.in(tumblers))
                   .and(CATALOG_DOCUMENTS.SENSITIVE.isFalse()))
            .returning(CATALOG_DOCUMENTS.TUMBLER)
            .fetch()
            .getValues(CATALOG_DOCUMENTS.TUMBLER);
        recordSensitivityChanges(ctx, tenant, raised, false, true, reason, SENS_ACTOR_ENGINE);
    }

    /**
     * True for a row the statement INSERTED, false for a row its {@code ON CONFLICT DO UPDATE} arm updated: a
     * freshly inserted row has {@code xmax = 0}, an updated one carries the updating transaction's id. Read from
     * the statement's own {@code RETURNING}, so there is no read-then-write window in which a concurrent writer
     * could change which of the two happened.
     */
    // The quoted-identifier idiom of upsertLink's insert-vs-update probe (nexus-zrcj7), not a raw SQL literal.
    private static final Field<Boolean> ROW_INSERTED = DSL.field(
        DSL.field(DSL.name("xmax"), SQLDataType.INTEGER).eq(0));

    /**
     * nexus-rfvyy.6.24 (RDR-243, Sam 2026-11-05): a row an upsert or import has just INSERTED (not updated)
     * takes the flag from the most recent TOMBSTONED row of its source URI when that one was sensitive, audited
     * like the registration inherit, the reason naming the predecessor. Same rule as {@code registerDocument}
     * and the same delete-then-re-index protection: without it a delete followed by an upsert or import of the
     * same URI would come back plain. Only inserted rows pass in; an updated row keeps its own flag. A row with
     * an empty source URI has no predecessor identity and inherits nothing.
     *
     * <p>nexus-rfvyy.6.23 (Sam 2026-11-05, "every flagged document gets a first audit row"): a fresh row that is
     * sensitive also gets its first audit row when its own request set the flag ({@code bornFlagged}), reason
     * {@code setReason}. One row per row, the flag changing once: when the row also has a sensitive predecessor
     * the inheritance names why (inheritance takes precedence). A request-flagged row is already true when
     * this runs, so its row is written directly (the row is this transaction's own uncommitted insert, so no
     * other writer can have moved the flag); a row that only inherits is raised through
     * {@link #raiseSensitivity}.
     *
     * @param freshSourceUriByTumbler the rows the statement inserted, tumbler to canonical source URI
     * @param bornFlagged             the tumblers among them whose request carried {@code sensitive = true}
     */
    private static void auditFreshRows(DSLContext ctx, String tenant,
                                       java.util.Map<String, String> freshSourceUriByTumbler,
                                       java.util.Set<String> bornFlagged, String inheritReason, String setReason, Gate3 gate3) {
        List<String> uris = freshSourceUriByTumbler.values().stream().filter(u -> !u.isEmpty()).distinct().toList();
        var predecessors = uris.isEmpty() ? java.util.Map.<String, Predecessor>of()
            : mostRecentTombstonedMany(ctx, tenant, uris);
        for (var e : freshSourceUriByTumbler.entrySet()) {
            Predecessor pred = e.getValue().isEmpty() ? null : predecessors.get(e.getValue());
            boolean flagged = bornFlagged.contains(e.getKey());
            if (pred != null && pred.sensitive()) {
                String why = inheritReason + " predecessor=" + pred.tumbler();
                if (flagged) recordSensitivityChange(ctx, tenant, e.getKey(), false, true, why);
                else raiseSensitivity(ctx, tenant, List.of(e.getKey()), why, gate3);
            } else if (flagged) {
                recordSensitivityChange(ctx, tenant, e.getKey(), false, true, setReason);
            }
        }
    }

    /**
     * RDR-229 P3.5a D1: the shape check of a document request's collection ({@code physical_collection} and
     * {@code physical_collection_id} together, or an id that is not a JSON integer, is an {@link IllegalArgumentException}), for a
     * route that writes another row before the document and must refuse first. The transaction repeats it.
     */
    public static void checkDocumentCollection(Map<String, Object> request) {
        DocumentCollectionRef.check(request);
    }

    /**
     * The request's {@code sensitive} flag, strictly: absent or JSON null is {@code false}, a JSON boolean is
     * itself, and anything else (a number, a string, a list) is an {@link IllegalArgumentException}, which the
     * handler ladder maps to a 400. {@link #bool} would read {@code 1} or {@code "yes"} as false, and for a
     * safety flag that fails open.
     */
    public static boolean sensitiveFlag(Map<String, Object> m) {
        Object v = m.get("sensitive");
        if (v == null) return false;
        if (v instanceof Boolean b) return b;
        throw new IllegalArgumentException("'sensitive' must be a boolean");
    }

    /**
     * Raise {@code sensitive} on the LIVE rows among {@code tumblers} that do not carry it yet, in the caller's
     * transaction, and write one audit row per row actually raised (an already-sensitive row is a no-op and
     * writes nothing). Never lowers a flag.
     */
    static void raiseSensitivity(DSLContext ctx, String tenant,
                                         java.util.Collection<String> tumblers, String reason, Gate3 gate3) {
        if (tumblers.isEmpty()) return;
        var raised = ctx.update(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.SENSITIVE, true)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                   .and(CATALOG_DOCUMENTS.TUMBLER.in(tumblers))
                   .and(CATALOG_DOCUMENTS.SENSITIVE.isFalse())
                   .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
            .returning(CATALOG_DOCUMENTS.TUMBLER)
            .fetch();
        recordSensitivityChanges(ctx, tenant, raised.getValues(CATALOG_DOCUMENTS.TUMBLER), false, true, reason, SENS_ACTOR_ENGINE);
    }

    /**
     * The audited route (nexus-rfvyy.6.5, RDR-243): set or clear {@code sensitive} on the LIVE documents named in
     * {@code tumblers}, in ONE transaction with one audit row per document whose flag actually changed.
     *
     * <p>Setting needs no reason (a blank one is stored as {@code "set"}); clearing refuses, with an
     * {@link IllegalArgumentException} (the handler's 400), unless {@code reason} is non-blank, and that check
     * runs before any write. A document already in the requested state is a no-op and writes no audit row. The
     * tumblers are addressed exactly as given (an alias row is not followed): an unknown, foreign-tenant or
     * tombstoned tumbler changes nothing and reports {@code 0}, the same answer {@code update_many} gives.
     *
     * @return per-index counts aligned 1:1 with {@code tumblers}: {@code 1} the flag changed, {@code 0} it did not
     *         (already in that state, unknown, tombstoned, or a repeat of an earlier entry in the same call)
     */
    public List<Integer> setSensitivity(String tenant, List<String> tumblers, boolean sensitive,
                                        String reason, String actor) {
        if (tumblers == null || tumblers.isEmpty()) {
            throw new IllegalArgumentException("'tumblers' must be a non-empty list");
        }
        if (!sensitive && (reason == null || reason.isBlank())) {
            throw new IllegalArgumentException("clearing sensitivity requires a non-blank 'reason'");
        }
        final String why = (reason == null || reason.isBlank()) ? "set" : reason;
        final String who = (actor == null || actor.isBlank()) ? "operator" : actor;
        return tenantScope.withTenant(tenant, ctx -> {
            var changed = ctx.update(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.SENSITIVE, sensitive)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3))
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant)
                       .and(CATALOG_DOCUMENTS.TUMBLER.in(tumblers))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                       .and(CATALOG_DOCUMENTS.SENSITIVE.isDistinctFrom(sensitive)))
                .returning(CATALOG_DOCUMENTS.TUMBLER)
                .fetch()
                .getValues(CATALOG_DOCUMENTS.TUMBLER);
            recordSensitivityChanges(ctx, tenant, changed, !sensitive, sensitive, why, who);
            var remaining = new java.util.HashSet<>(changed);
            var out = new ArrayList<Integer>(tumblers.size());
            for (String t : tumblers) out.add(remaining.remove(t) ? 1 : 0);
            return out;
        });
    }

    private static void recordSensitivityChange(DSLContext ctx, String tenant, String tumbler,
                                                boolean oldValue, boolean newValue, String reason) {
        recordSensitivityChanges(ctx, tenant, List.of(tumbler), oldValue, newValue, reason, SENS_ACTOR_ENGINE);
    }

    /**
     * Append audit rows to {@code catalog_sensitivity_changes}, one multi-row INSERT per chunk. The ONLY writer
     * of that table, so every change of the flag (engine rules here, the audited route) lands in one place.
     */
    static void recordSensitivityChanges(DSLContext ctx, String tenant, List<String> tumblers,
                                         boolean oldValue, boolean newValue, String reason, String actor) {
        if (tumblers.isEmpty()) return;
        final int chunk = 1000;
        for (int start = 0; start < tumblers.size(); start += chunk) {
            var insert = ctx.insertInto(CATALOG_SENSITIVITY_CHANGES,
                CATALOG_SENSITIVITY_CHANGES.TENANT_ID, CATALOG_SENSITIVITY_CHANGES.TUMBLER,
                CATALOG_SENSITIVITY_CHANGES.OLD, CATALOG_SENSITIVITY_CHANGES.NEW,
                CATALOG_SENSITIVITY_CHANGES.REASON, CATALOG_SENSITIVITY_CHANGES.ACTOR);
            for (String t : tumblers.subList(start, Math.min(start + chunk, tumblers.size()))) {
                insert = insert.values(tenant, t, oldValue, newValue, reason, actor);
            }
            insert.execute();
        }
    }

    // ══════════════════════════════════════════════════════════════════════════
    // RECONCILE (RDR-193 Part A1, nexus-u5m5g.3): stage landing rows, commit them in one transaction
    // ══════════════════════════════════════════════════════════════════════════

    /** A commit failure the function raised by name ({@code run_not_found}, {@code incomplete_stage}, a named row). */
    public static final class ReconcileCommitException extends RuntimeException {
        private static final long serialVersionUID = 1L;
        private final String code;

        public ReconcileCommitException(String code, String message) {
            super(message);
            this.code = code;
        }

        /** The code after {@code reconcile_commit } in the raised message. */
        public String code() {
            return code;
        }
    }

    /**
     * A stage page for a run whose commit holds the run header (it has started and is not finished): refused without
     * waiting, because the commit's closing DELETE would drop a row it never read. The handler's 409.
     */
    public static final class ReconcileRunBusyException extends RuntimeException {
        private static final long serialVersionUID = 1L;

        public ReconcileRunBusyException(String message) {
            super(message);
        }
    }

    /** The most landing rows one stage call takes (the 14 bind parameters a row binds keep a page far under the driver's limit). */
    static final int RECONCILE_STAGE_MAX_ROWS = 1000;
    /** The age past which a run is dropped by the reap every stage call starts with (design item 3: 24 hours). */
    static final java.time.Duration RECONCILE_RUN_TTL = java.time.Duration.ofHours(24);

    /**
     * Stage one page of a reconcile run's landing rows (RDR-193 Part A1). Reaps stale runs of the tenant first.
     * The first call of a run creates the header (owner, walk mode, the number of rows the client will send); a later
     * page must carry the same walk and expected_rows. A file_path staged twice in one run is refused, naming it, and
     * the page is rolled back whole. Every refusal is an {@link IllegalArgumentException} (the handler's 400).
     *
     * @return the number of rows staged by this call
     */
    public int reconcileStage(String tenant, String owner, String runId, String walk, int expectedRows,
                              List<Map<String, Object>> rows) {
        if (owner == null || owner.isBlank()) throw new IllegalArgumentException("'owner' must be non-blank");
        if (runId == null || runId.isBlank()) throw new IllegalArgumentException("'run_id' must be non-blank");
        if (!"complete".equals(walk) && !"partial".equals(walk)) {
            throw new IllegalArgumentException("'walk' must be 'complete' or 'partial', got '" + walk + "'");
        }
        if (expectedRows < 0) throw new IllegalArgumentException("'expected_rows' must not be negative");
        if (rows == null) throw new IllegalArgumentException("'rows' must be a list");
        if (rows.size() > RECONCILE_STAGE_MAX_ROWS) {
            throw new IllegalArgumentException("a stage call takes at most " + RECONCILE_STAGE_MAX_ROWS
                + " rows, got " + rows.size());
        }
        // validate and normalise before any statement: a refusal here touches nothing
        var seenPaths = new HashSet<String>();
        var staged = new ArrayList<Object[]>(rows.size());
        for (Map<String, Object> r : rows) {
            String kind = reconcileString(r, "kind", "?");
            if (!"present".equals(kind) && !"keep".equals(kind) && !"deleted".equals(kind)) {
                throw new IllegalArgumentException("row kind must be present, keep or deleted, got '" + kind + "'");
            }
            String filePath = reconcileString(r, "file_path", "?");
            if (filePath.isEmpty()) throw new IllegalArgumentException("a row needs a non-empty file_path");
            if (!seenPaths.add(filePath)) {
                throw new IllegalArgumentException("duplicate file_path in the run: " + filePath);
            }
            Object seqRaw = r.get("seq");
            if (!(seqRaw instanceof Integer seq) || seq < 0) {
                throw new IllegalArgumentException("a row needs a 'seq' that is a whole number of 0 or more in the range of a 32-bit integer (file_path " + filePath + ")");
            }
            Object mtimeRaw = r.get("source_mtime");
            if (mtimeRaw != null && !(mtimeRaw instanceof Number)) {
                throw new IllegalArgumentException("'source_mtime' must be a number (file_path " + filePath + ")");
            }
            staged.add(new Object[] {
                seq, kind, filePath, reconcileString(r, "content_type", filePath), reconcileString(r, "title", filePath),
                reconcileString(r, "physical_collection", filePath), reconcileString(r, "head_hash", filePath),
                mtimeRaw == null ? 0.0 : ((Number) mtimeRaw).doubleValue(), reconcileString(r, "content_hash", filePath),
                reconcileObject(r, "base_metadata", filePath), reconcileObject(r, "stamp", filePath), sensitiveFlag(r)});
        }
        return tenantScope.withTenant(tenant, ctx -> {
            dev.nexus.service.jooq.nexus.Routines.catalogReconcileReap(ctx.configuration(), reconcileInterval(RECONCILE_RUN_TTL));
            ctx.insertInto(CATALOG_RECONCILE_RUNS, CATALOG_RECONCILE_RUNS.TENANT_ID, CATALOG_RECONCILE_RUNS.RUN_ID,
                    CATALOG_RECONCILE_RUNS.OWNER_TUMBLER, CATALOG_RECONCILE_RUNS.WALK, CATALOG_RECONCILE_RUNS.EXPECTED_ROWS)
               .values(tenant, runId, owner, walk, expectedRows)
               .onConflict(CATALOG_RECONCILE_RUNS.TENANT_ID, CATALOG_RECONCILE_RUNS.RUN_ID).doNothing()
               .execute();
            // FOR SHARE NOWAIT on the header, held to the end of this page's transaction: the commit's first statement
            // takes the same row FOR UPDATE, so a page cannot land while a commit has the run (it would be deleted
            // by the commit's closing DELETE without having been read), and a commit waits for a page in flight
            var headerQuery = ctx.select(CATALOG_RECONCILE_RUNS.OWNER_TUMBLER, CATALOG_RECONCILE_RUNS.WALK,
                                         CATALOG_RECONCILE_RUNS.EXPECTED_ROWS, CATALOG_RECONCILE_RUNS.STATE)
                                 .from(CATALOG_RECONCILE_RUNS)
                                 .where(CATALOG_RECONCILE_RUNS.TENANT_ID.eq(tenant).and(CATALOG_RECONCILE_RUNS.RUN_ID.eq(runId)))
                                 .forShare().noWait();
            org.jooq.Record4<String, String, Integer, String> header;
            try {
                header = headerQuery.fetchOne();
            } catch (org.jooq.exception.DataAccessException e) {
                if ("55P03".equals(sqlStateOf(e))) {
                    throw new ReconcileRunBusyException("run " + runId + " has a commit in progress, so this page was not "
                        + "staged; wait for the commit's outcome, then stage a new run");
                }
                throw e;
            }
            if (!owner.equals(header.value1())) {
                throw new IllegalArgumentException("run " + runId + " was started for owner " + header.value1() + ", not " + owner);
            }
            if (!walk.equals(header.value2())) {
                throw new IllegalArgumentException("walk '" + walk + "' does not match the run header's '" + header.value2() + "'");
            }
            if (expectedRows != header.value3()) {
                throw new IllegalArgumentException("expected_rows " + expectedRows + " does not match the run header's " + header.value3());
            }
            if (!"staged".equals(header.value4())) {
                throw new IllegalArgumentException("run " + runId + " is already committed; stage a new run");
            }
            if (staged.isEmpty()) return 0;
            // a path staged on an earlier page of this run is a duplicate too
            var already = ctx.select(CATALOG_RECONCILE_ROWS.FILE_PATH).from(CATALOG_RECONCILE_ROWS)
                .where(CATALOG_RECONCILE_ROWS.TENANT_ID.eq(tenant).and(CATALOG_RECONCILE_ROWS.RUN_ID.eq(runId))
                       .and(CATALOG_RECONCILE_ROWS.FILE_PATH.in(seenPaths)))
                .limit(1).fetch(CATALOG_RECONCILE_ROWS.FILE_PATH);
            if (!already.isEmpty()) {
                throw new IllegalArgumentException("duplicate file_path in the run: " + already.get(0));
            }
            var insert = ctx.insertInto(CATALOG_RECONCILE_ROWS,
                CATALOG_RECONCILE_ROWS.TENANT_ID, CATALOG_RECONCILE_ROWS.RUN_ID, CATALOG_RECONCILE_ROWS.SEQ,
                CATALOG_RECONCILE_ROWS.KIND, CATALOG_RECONCILE_ROWS.FILE_PATH, CATALOG_RECONCILE_ROWS.CONTENT_TYPE,
                CATALOG_RECONCILE_ROWS.TITLE, CATALOG_RECONCILE_ROWS.PHYSICAL_COLLECTION, CATALOG_RECONCILE_ROWS.HEAD_HASH,
                CATALOG_RECONCILE_ROWS.SOURCE_MTIME, CATALOG_RECONCILE_ROWS.CONTENT_HASH,
                CATALOG_RECONCILE_ROWS.BASE_METADATA, CATALOG_RECONCILE_ROWS.STAMP, CATALOG_RECONCILE_ROWS.SENSITIVE);
            for (Object[] r : staged) {
                insert = insert.values(tenant, runId, (Integer) r[0], (String) r[1], (String) r[2], (String) r[3],
                    (String) r[4], (String) r[5], (String) r[6], (Double) r[7], (String) r[8],
                    JSONB.valueOf((String) r[9]), JSONB.valueOf((String) r[10]), (Boolean) r[11]);
            }
            try {
                return insert.execute();
            } catch (org.jooq.exception.DataAccessException e) {
                String state = sqlStateOf(e);
                if (SqlConstraints.UNIQUE_VIOLATION.equals(state)) {
                    throw new IllegalArgumentException("a row of this page repeats a seq or file_path already staged in run "
                        + runId + " (" + SqlConstraints.violated(e) + ")", e);
                }
                if ("23514".equals(state)) {
                    throw new IllegalArgumentException("a landing row was refused by its constraints ("
                        + SqlConstraints.violated(e) + ")", e);
                }
                throw e;
            }
        });
    }

    /**
     * A staged row's string field: absent or null is the empty string, a string is itself, anything else is refused
     * naming the field and the file ({@code s} would read a number as absent and stage an empty value silently).
     */
    private static String reconcileString(Map<String, Object> row, String key, String filePath) {
        Object v = row.get(key);
        if (v == null) return "";
        if (v instanceof String sv) return sv;
        throw new IllegalArgumentException("'" + key + "' must be a string (file_path " + filePath + ")");
    }

    /** A staged row's {@code base_metadata} or {@code stamp}: absent or null is the empty object; anything but an object is refused. */
    private static String reconcileObject(Map<String, Object> row, String key, String filePath) {
        Object v = row.get(key);
        if (v == null) return "{}";
        if (!(v instanceof Map<?, ?>)) {
            throw new IllegalArgumentException("'" + key + "' must be a JSON object (file_path " + filePath + ")");
        }
        return jsonOrNull(v);
    }

    private static org.jooq.types.YearToSecond reconcileInterval(java.time.Duration d) {
        return new org.jooq.types.YearToSecond(new org.jooq.types.YearToMonth(0, 0), org.jooq.types.DayToSecond.valueOf(d));
    }

    private static String sqlStateOf(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause()) {
            if (t instanceof java.sql.SQLException se && se.getSQLState() != null) return se.getSQLState();
        }
        return null;
    }

    /**
     * Commit a staged reconcile run in ONE transaction (RDR-193 Part A1): {@code nexus.catalog_reconcile_commit}. A
     * committed run returns its stored outcome and changes nothing. The call runs under {@code statement_timeout}: the
     * job's 15-minute cap is cooperative and interrupts nothing in the database, so this bound is what stops a stuck
     * statement. A failure the function names ({@code run_not_found}, {@code incomplete_stage}, a write that failed
     * on one row, which names its file_path) is a {@link ReconcileCommitException}; the transaction rolls back whole.
     *
     * @param statementTimeout the longest the commit may run; the job asks {@code stopReason()} before calling
     */
    public Map<String, Object> reconcileCommit(String tenant, String owner, String runId, java.time.Duration statementTimeout) {
        if (statementTimeout == null || statementTimeout.isZero() || statementTimeout.isNegative()
            || statementTimeout.toMillis() > Integer.MAX_VALUE) {
            // set_config takes statement_timeout as int milliseconds: a longer value would fail on every commit.
            throw new IllegalArgumentException("statementTimeout must be positive and at most " + Integer.MAX_VALUE + " ms");
        }
        return tenantScope.withTenant(tenant, ctx -> {
            PgSession.setLocal(ctx, "statement_timeout", String.valueOf(statementTimeout.toMillis()));
            ReconcileOwnerLock.acquire(ctx, tenant, owner);   // one owner's commits serialize across engines, the wait bounded by the timeout above
            JSONB out;
            try {
                out = ctx.select(dev.nexus.service.jooq.nexus.Routines.catalogReconcileCommit(owner, runId))
                         .fetchOne(0, JSONB.class);
            } catch (org.jooq.exception.DataAccessException e) {
                for (Throwable t = e; t != null; t = t.getCause()) {
                    String m = t instanceof java.sql.SQLException ? serverMessageOf(t) : null;
                    if (m != null && m.startsWith("reconcile_commit ")) {
                        int colon = m.indexOf(':');
                        String code = m.substring("reconcile_commit ".length(), colon > 0 ? colon : m.length()).trim();
                        throw new ReconcileCommitException(code, m);
                    }
                }
                throw e;
            }
            try {
                return MAPPER.readValue(out.data(), MAP_TYPE);
            } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
                throw new IllegalStateException("reconcile outcome is not JSON", e);
            }
        });
    }

    /** The server's own message text of a driver exception (no SQLSTATE prefix, no CONTEXT lines), else its message. */
    static String serverMessageOf(Throwable t) {
        try {
            Object sem = t.getClass().getMethod("getServerErrorMessage").invoke(t);
            if (sem != null) {
                Object m = sem.getClass().getMethod("getMessage").invoke(sem);
                if (m instanceof String str) return str;
            }
        } catch (ReflectiveOperationException | RuntimeException ignored) {
            // not a PSQLException: fall back to the plain message
        }
        String m = t.getMessage();
        return m != null && m.startsWith("ERROR: ") ? m.substring("ERROR: ".length()) : m;
    }

    /** Drop the tenant's reconcile runs created longer ago than {@code interval}, committed or not; returns the runs dropped. */
    public int reconcileReap(String tenant, java.time.Duration interval) {
        return tenantScope.withTenant(tenant, ctx -> {
            Integer n = dev.nexus.service.jooq.nexus.Routines.catalogReconcileReap(ctx.configuration(), reconcileInterval(interval));
            return n == null ? 0 : n;
        });
    }

    // ══════════════════════════════════════════════════════════════════════════
    // RESOLVE OR REGISTER (RDR-193 Part A1 route table, nexus-u5m5g.3)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * What {@link #resolveOrRegister} answers: the document's tumbler, whether this call minted it, and whether it
     * belongs to another owner (then it was neither adopted nor written, and {@code created} is false).
     */
    public record ResolveOutcome(String tumbler, boolean created, boolean foreignOwner) { }

    /**
     * Resolve a document by {@code (owner, source_uri)} or register it (RDR-193): the one call that replaces the
     * client's lookup-then-register of {@code _register_or_lookup_doc_id}, {@code _catalog_markdown_hook} and
     * {@code store_hook}. The owner is a curator, named, and created when absent.
     *
     * <ol>
     *   <li>A live document holding the source_uri (the file_path's derived one when none is sent) under another
     *       owner is returned as {@code foreignOwner} and left alone.</li>
     *   <li>One under this owner is returned, its empty title and its zero year filled from the request (never an
     *       existing value overwritten).</li>
     *   <li>With {@code title_fallback} and no source_uri match, a GHOST of this owner with exactly that title
     *       (live, no chunks) is the document: it takes the source_uri, so the next call matches in step 2.</li>
     *   <li>Otherwise the document is registered ({@link #registerDocumentWithOutcome}).</li>
     * </ol>
     *
     * <p>The ephemeral-worktree guard stays on the client. Request: {@code owner_name} or {@code curator},
     * {@code source_uri} or an absolute {@code file_path}, {@code title}, and optionally {@code year},
     * {@code title_fallback}, {@code source_mtime}, {@code content_type}, {@code physical_collection}, {@code sensitive}
     * (a boolean, applied only when this call registers a new row, which is then born flagged and audited
     * {@code register_set}; a row that is found keeps its sensitivity, whatever the request says). A value of the
     * wrong type is refused, never read as absent.
     */
    public ResolveOutcome resolveOrRegister(String tenant, Map<String, Object> req) {
        if (TenantConstants.isWildcard(tenant)) {
            throw new IllegalArgumentException("tenant '*' is a reserved sentinel and cannot own catalog entries");
        }
        String ownerName = optString(req, "owner_name");
        if (ownerName == null || ownerName.isBlank()) ownerName = optString(req, "curator");
        if (ownerName == null || ownerName.isBlank()) {
            throw new IllegalArgumentException("'owner_name' (or 'curator') required");
        }
        final String title = nne(optString(req, "title"));
        final Integer year = optInt(req, "year");
        final boolean titleFallback = Boolean.TRUE.equals(optBool(req, "title_fallback"));
        final Double sourceMtime = optDouble(req, "source_mtime");
        final String contentType = optString(req, "content_type");
        final String physicalCollection = optString(req, "physical_collection");
        final String filePath = nne(optString(req, "file_path"));
        // curator owners have no repo_root: a relative file_path has no identity of its own
        final String key = deriveSourceUri(nne(optString(req, "source_uri")), filePath, "");
        if (key.isEmpty()) {
            throw new IllegalArgumentException(
                "a 'source_uri', or an absolute 'file_path' to derive one from, is required: it is the document's identity");
        }
        final boolean sensitive = sensitiveFlag(req);   // a non-boolean is a 400 naming the field; it applies to a NEW row only
        final String ownerPrefix = curatorOwnerPrefix(tenant, ownerName);
        final String ownerDot = ownerPrefix + ".";

        ResolveOutcome found = UniqueRaceRetry.run("resolveOrRegister", DOCUMENT_NON_ARBITRATED, () ->
        tenantScope.withTenant(tenant, ctx -> {
            // RDR-229 P3.5a D1: a request that names its collection by id is checked (both fields, unknown, retired) whether or not
            // the document is found; the register below resolves the same id again, in its own transaction, and stamps that row.
            DocumentCollectionRef.normalize(ctx, tenant, req);
            var hit = ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.YEAR)
                         .from(CATALOG_DOCUMENTS)
                         .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.SOURCE_URI.eq(key))
                                .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                         .fetchOne();
            if (hit != null) {
                if (!hit.value1().startsWith(ownerDot)) return new ResolveOutcome(hit.value1(), false, true);
                backfillTitleAndYear(ctx, tenant, hit.value1(), hit.value2(), hit.value3(), title, year, null, gate3);
                return new ResolveOutcome(hit.value1(), false, false);
            }
            if (titleFallback && !title.isEmpty()) {
                // store_hook._find_ghost_by_title filters content_type="knowledge": the request's type, when it gives one
                var ghosts = documentsByTitleQuery(ctx, title, ownerPrefix, contentType, 0, gate3).fetch();
                if (!ghosts.isEmpty()) {
                    var ghost = ghosts.get(0);
                    backfillTitleAndYear(ctx, tenant, ghost.get(CATALOG_DOCUMENTS.TUMBLER), ghost.get(CATALOG_DOCUMENTS.TITLE),
                        ghost.get(CATALOG_DOCUMENTS.YEAR), title, year, key, gate3);
                    return new ResolveOutcome(ghost.get(CATALOG_DOCUMENTS.TUMBLER), false, false);
                }
            }
            return null;
        }));
        if (found != null) return found;

        Map<String, Object> fields = new LinkedHashMap<>();
        fields.put("title", title);
        if (year != null) fields.put("year", year);
        fields.put("source_uri", key);
        if (!filePath.isEmpty()) fields.put("file_path", filePath);
        fields.put("owner_type", "curator");
        fields.put("owner_name", ownerName);
        if (sourceMtime != null) fields.put("source_mtime", sourceMtime);
        if (contentType != null) fields.put("content_type", contentType);
        if (physicalCollection != null) fields.put("physical_collection", physicalCollection);
        if (req.containsKey(DocumentCollectionRef.ID)) fields.put(DocumentCollectionRef.ID, req.get(DocumentCollectionRef.ID));
        if (sensitive) fields.put("sensitive", true);   // born flagged and audited (register_set) by the register
        RegisterOutcome minted = registerDocumentWithOutcome(tenant, ownerPrefix, fields, sensitive);
        // a concurrent registration of the same source_uri under another owner wins the unique index: the answer is theirs
        return new ResolveOutcome(minted.tumbler(), minted.created(), !minted.tumbler().startsWith(ownerDot));
    }

    /** The tumbler prefix of the tenant's curator owner of this name; the owner is registered when none exists. */
    private String curatorOwnerPrefix(String tenant, String name) {
        for (int attempt = 0; attempt < 2; attempt++) {
            String prefix = tenantScope.withTenant(tenant, ctx -> ctx.select(CATALOG_OWNERS.TUMBLER_PREFIX)
                .from(CATALOG_OWNERS)
                .where(CATALOG_OWNERS.TENANT_ID.eq(tenant).and(CATALOG_OWNERS.NAME.eq(name))
                       .and(CATALOG_OWNERS.OWNER_TYPE.eq("curator")))
                .fetchOne(CATALOG_OWNERS.TUMBLER_PREFIX));
            if (prefix != null) return prefix;
            upsertOwner(tenant, Map.of("name", name, "owner_type", "curator"));
        }
        throw new IllegalStateException("curator owner '" + name + "' was registered but cannot be read back");
    }

    /**
     * Fill an empty title and a zero year of {@code tumbler} from the request (COALESCE on empty: a value already
     * there is kept), and stamp {@code sourceUri} on it when given (the ghost leg). One statement, and none when
     * there is nothing to write.
     */
    private static void backfillTitleAndYear(DSLContext ctx, String tenant, String tumbler, String storedTitle,
                                             Integer storedYear, String title, Integer year, String sourceUri, Gate3 gate3) {
        boolean fillTitle = !title.isEmpty() && (storedTitle == null || storedTitle.isEmpty());
        boolean fillYear = year != null && year > 0 && (storedYear == null || storedYear == 0);
        if (!fillTitle && !fillYear && sourceUri == null) return;
        Map<Field<?>, Object> sets = new LinkedHashMap<>();
        if (fillTitle) {
            sets.put(CATALOG_DOCUMENTS.TITLE, DSL.coalesce(DSL.nullif(CATALOG_DOCUMENTS.TITLE, ""), DSL.val(title)));
        }
        if (fillYear) {
            sets.put(CATALOG_DOCUMENTS.YEAR, DSL.coalesce(DSL.nullif(CATALOG_DOCUMENTS.YEAR, 0), DSL.val(year)));
        }
        if (sourceUri != null) sets.put(CATALOG_DOCUMENTS.SOURCE_URI, sourceUri);
        sets.put(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(gate3));
        ctx.update(CATALOG_DOCUMENTS).set(sets)
           .where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler))
                  .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())).execute();
    }

    // ══════════════════════════════════════════════════════════════════════════
    // HELPERS
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * The document fields; the collection is the registry's label of the row's id, still named {@code physical_collection} on the wire
     * (P4.0 stage B: read by id alone, the name column goes in P4.1). {@code gate3} is kept for the callers that pass it.
     */
    @SuppressWarnings("unchecked")
    static SelectField<?>[] documentFields(Gate3 gate3) {
        SelectField<?> collection = CatalogIdOnly.labelOf(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).as("physical_collection");
        return new SelectField<?>[]{
            CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.TITLE, CATALOG_DOCUMENTS.AUTHOR, CATALOG_DOCUMENTS.YEAR,
            CATALOG_DOCUMENTS.CONTENT_TYPE, CATALOG_DOCUMENTS.FILE_PATH, CATALOG_DOCUMENTS.CORPUS, collection, CATALOG_DOCUMENTS.CHUNK_COUNT,
            CATALOG_DOCUMENTS.HEAD_HASH, CATALOG_DOCUMENTS.INDEXED_AT, F_DOC_META, CATALOG_DOCUMENTS.SOURCE_MTIME, CATALOG_DOCUMENTS.ALIAS_OF, CATALOG_DOCUMENTS.SOURCE_URI,
            CATALOG_DOCUMENTS.BIB_YEAR, CATALOG_DOCUMENTS.BIB_AUTHORS, CATALOG_DOCUMENTS.BIB_VENUE, CATALOG_DOCUMENTS.BIB_CITATION_COUNT,
            CATALOG_DOCUMENTS.BIB_SEMANTIC_SCHOLAR_ID, CATALOG_DOCUMENTS.BIB_OPENALEX_ID, CATALOG_DOCUMENTS.BIB_DOI, CATALOG_DOCUMENTS.BIB_ENRICHED_AT,
            // nexus-5xn3k.2 (RUNFENCE): the fence fields, so /show, /list, /search,
            // /resolve, /resolve_many, /traverse (every documentFields() reader) all
            // surface index_state/index_content_hash/index_run_id/index_started_at —
            // the wire contract the client half (nexus-5xn3k.3) reads its 4 new
            // CatalogEntry fields from. No separate "get fence state" route needed.
            CATALOG_DOCUMENTS.INDEX_STATE, CATALOG_DOCUMENTS.INDEX_CONTENT_HASH,
            CATALOG_DOCUMENTS.INDEX_RUN_ID, CATALOG_DOCUMENTS.INDEX_STARTED_AT,
            // nexus-rfvyy.6.5 (RDR-243): the one-way sensitivity flag, on every documentFields() reader.
            CATALOG_DOCUMENTS.SENSITIVE
        };
    }

    /** Convert a jOOQ Record.intoMap() to a strongly-typed doc map ({@link CatalogDocRow#of}). */
    static Map<String, Object> docRowFromRecord(Map<String, Object> raw) {
        return CatalogDocRow.of(raw);
    }

    // ── Null-safe helper statics ───────────────────────────────────────────────

    static String s(Map<String, Object> m, String k) {
        Object v = m.get(k);
        return v instanceof String sv ? sv : null;
    }

    private static String s(Map<String, Object> m, String k, String def) {
        String v = s(m, k);
        return v != null ? v : def;
    }

    static Integer i(Map<String, Object> m, String k) {
        Object v = m.get(k);
        if (v instanceof Number n) return n.intValue();
        // nexus-cecqy: JSON booleans coerce to 0/1. An integer column that models a flag is sent
        // by Python clients as a real JSON boolean, and a null here would silently replace the
        // caller's value with the ni(..., 0) default.
        if (v instanceof Boolean b) return b ? 1 : 0;
        return null;
    }

    private static Double dbl(Map<String, Object> m, String k) {
        Object v = m.get(k);
        if (v instanceof Number n) return n.doubleValue();
        return null;
    }

    /** Boolean field extraction tolerant of a real JSON boolean or its string form. */
    private static boolean bool(Map<String, Object> m, String k, boolean def) {
        Object v = m.get(k);
        if (v == null) return def;
        if (v instanceof Boolean b) return b;
        return "true".equalsIgnoreCase(String.valueOf(v));
    }

    /** Non-null empty: returns "" if null. */
    static String nne(String v) { return v != null ? v : ""; }

    /** RDR-231: a caller's document source_uri in its stored spelling (a legacy note URI becomes nx-note://). */
    private static String sourceUriOf(Map<String, Object> d) { return NoteUri.canonical(nne(s(d, "source_uri"))); }

    /**
     * nexus-4j80w: {@code upsertLink}'s created_at default. The client never
     * sends {@code created_at}; leaving it unset used to default to {@code ""}
     * under {@code nne()}, and {@code "" < any-date} was TRUE under lexical TEXT
     * comparison, so every service-written link matched EVERY {@code
     * created_at_before} predicate — {@code bulk_unlink --created-at-before}
     * deleted the entire link graph, and the MCP confirmation preview computed
     * through the same predicate so it read as correct.
     *
     * <p>Stamp a REAL timestamp on insert instead of leaving it unset. Since
     * nexus-cefa1.2 (catalog-031-2-links-created-at) created_at is timestamptz,
     * so this binds an {@link java.time.OffsetDateTime} directly — no string
     * formatting round-trip needed any more. Only applies to the INSERT values
     * list; the {@code doUpdate()} merge path never touches {@code created_at},
     * so an existing row's timestamp is never overwritten.
     */
    private static java.time.OffsetDateTime createdAtOrNow(String createdAt) {
        java.time.OffsetDateTime parsed = tsOrNull(createdAt);
        return parsed != null ? parsed : java.time.OffsetDateTime.now(java.time.ZoneOffset.UTC);
    }

    /**
     * nexus-cefa1.2: strict parse for a CALLER-SUPPLIED {@code createdAtBefore}
     * filter (queryLinks / bulkDeleteLinks) — unlike {@link #tsOrNull}'s
     * leniency toward absent/blank internal fidelity-import values (where blank
     * legitimately means "not set"), a non-blank filter value that fails to
     * parse is a caller error and must 400, never silently produce an
     * always-false (or always-true) condition. {@link #tsOrNull} already throws
     * {@link java.time.format.DateTimeParseException} on genuinely unparseable
     * non-blank input; this wraps that as {@link IllegalArgumentException} so
     * CatalogHandler's generic ladder maps it to 400 (DateTimeParseException
     * alone is not an IllegalArgumentException and would fall through to 500).
     */
    private static java.time.OffsetDateTime parseCreatedAtBeforeStrict(String createdAtBefore) {
        try {
            return tsOrNull(createdAtBefore);
        } catch (java.time.format.DateTimeParseException e) {
            throw new IllegalArgumentException(
                "createdAtBefore: not a parseable timestamp: " + createdAtBefore, e);
        }
    }

    /**
     * nexus-cefa1.2: the catalog convention for a timestamptz-for-the-wire
     * render — microsecond precision, explicit {@code +00:00} offset. This IS
     * {@code INDEXED_AT_FMT} (the pre-migration TEXT-column "now" stamp
     * formatter), restored under its original name and widened from a
     * write-only helper to the read formatter too: {@link #utcIso} normalizes
     * to UTC via {@code withOffsetSameInstant} before formatting, so it
     * renders any stored instant in this shape regardless of the offset it
     * carries.
     */
    private static final java.time.format.DateTimeFormatter INDEXED_AT_FMT =
        java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSSxxx");

    /**
     * nexus-cefa1.2: render a timestamptz read (indexed_at / bib_enriched_at /
     * index_started_at / catalog_links.created_at, all newly timestamptz as of
     * catalog-031-type-hygiene.xml) for the wire in the catalog's established
     * micros+offset shape ({@link #INDEXED_AT_FMT}) — NOT {@code
     * OffsetDateTime.toString()} (nexus-onjvy class: elides zero seconds,
     * renders in whatever offset the value carries) and NOT the coarser
     * "...Z" second-precision shape {@code TelemetryRepository}/{@code
     * TaxonomyRepository} use for their own timestamptz columns. Null stays
     * null; callers that need the historical "always non-null, empty string
     * when unset" contract (bib_enriched_at, index_started_at) wrap this in
     * {@link #nne}.
     *
     * <p><b>Why micros+offset, not second-precision "...Z" (plan directive,
     * Hal 2026-08-15):</b> every Python writer stamps {@code
     * datetime.now(timezone.utc).isoformat()}, which is exactly this shape —
     * microseconds + {@code +00:00}. Keeping this formatter for reads too
     * means a stamp written by the PUBLISHED client (not ours to edit; a
     * network-visible contract) round-trips byte-identical through this
     * migration: precision-preserving, same-offset-notation rendering is the
     * MINIMAL externally-visible change, matching the plan's own naming of
     * {@code INDEXED_AT_FMT} as the formatter to preserve. A first pass of
     * this migration used the coarser "...Z" shape reasoning that the TEXT
     * column's lexicographic-sortability rationale for fixed-width micros is
     * retired by this same migration (true — {@code collection_health_meta}'s
     * {@code MAX(indexed_at)} and every {@code created_at < :before} filter
     * now run as real timestamp arithmetic against the FULL stored precision
     * regardless of how the wire value is rendered) — but that argument only
     * shows second-precision is SAFE, not that it is the right call once an
     * external, already-shipped consumer contract is in view: two exact-
     * equality Python tests (now reverted, see their own history) demonstrated
     * a real consumer that compares these wire strings for equality, which is
     * exactly the risk a lossy round-trip creates for a client already in the
     * wild.
     *
     * <p><b>One accepted, NOT engineered-around, residual shape difference:</b>
     * Python's {@code isoformat()} omits the fractional-seconds group entirely
     * when {@code microsecond == 0} (e.g. {@code "2026-01-01T00:00:00+00:00"},
     * no {@code .000000}), while this Java formatter's {@code SSSSSS} pattern
     * always emits exactly six digits. So a Python-written stamp that happens
     * to land on a whole second reads back WITH a {@code .000000} it was
     * written WITHOUT — the one class of caller-supplied string this
     * formatter does not echo byte-for-byte. Every other case (any non-zero
     * microsecond component, or any value formatted by THIS formatter in the
     * first place, e.g. Java's own {@code stampIndexedAt}/{@code
     * beginIndexRun}/{@code createdAtOrNow} "now" stamps) round-trips exactly,
     * since Postgres timestamptz stores full microsecond precision ({@code
     * TIMESTAMPWITHTIMEZONE(6)}).
     */
    static String utcIso(java.time.OffsetDateTime ts) {
        return ts == null ? null : INDEXED_AT_FMT.format(ts.withOffsetSameInstant(java.time.ZoneOffset.UTC));
    }

    /**
     * Null-or-empty normalizer: returns null for null or blank/empty strings, else returns v.
     * Use for timestamptz columns (catalog_collections.created_at / superseded_at) where the
     * SQLite heritage used '' as the empty sentinel.  Binding '' into a timestamptz column
     * fails at the JDBC driver layer; NULL is the correct representation of "not set".
     * catalog-002-1-temporal-typing (RDR-156 P0.2) converts these columns to timestamptz NULL.
     */
    private static String nz(String v) { return (v != null && !v.isEmpty()) ? v : null; }

    /**
     * ISO-8601-or-blank to a typed timestamptz bind (nexus-xtmtf): blank/null
     * -> NULL (the nullable temporal columns' "unset" state after
     * catalog-002-1-temporal-typing). Accepts the same lenient shapes the
     * retired {@code ?::timestamptz} cast did — space-separated
     * ("2026-05-01 12:00:00") and offsetless forms from legacy-SQLite
     * fidelity imports parse as UTC. Genuinely unparseable input fails loud
     * (as the cast did) — these are fidelity-preserving import/supersede
     * timestamps, not event stamps, so never substitute now().
     */
    // Package-private for direct unit testing (CatalogTsOrNullTest).
    static java.time.OffsetDateTime tsOrNull(String iso) {
        if (iso == null || iso.isBlank()) return null;
        String normalized = iso.trim().replace(' ', 'T');
        try {
            return java.time.OffsetDateTime.parse(normalized);
        } catch (java.time.format.DateTimeParseException e) {
            // Offsetless (legacy SQLite catalog rows) — timestamptz text input
            // without a zone resolves in the session TZ; the service runs UTC.
            try {
                return java.time.LocalDateTime.parse(normalized)
                           .atOffset(java.time.ZoneOffset.UTC);
            } catch (java.time.format.DateTimeParseException e2) {
                // Date-only ("2026-05-01") — the retired ?::timestamptz cast
                // accepted bare dates as midnight; preserve that (review
                // finding: this branch was missing and threw uncaught).
                return java.time.LocalDate.parse(normalized)
                           .atStartOfDay().atOffset(java.time.ZoneOffset.UTC);
            }
        }
    }

    /** Non-null integer: returns def if null. */
    static int ni(Integer v, int def) { return v != null ? v : def; }

    /** Non-null double: returns 0.0 if null. */
    private static double nd(Double v) { return v != null ? v : 0.0; }

    /** Long with default: returns def if absent or non-numeric. */
    private static long lng(Map<String, Object> m, String k, long def) {
        Object v = m.get(k);
        return v instanceof Number n ? n.longValue() : def;
    }

    private static String jsonOrNull(Object v) {
        if (v == null) return null;
        if (v instanceof String sv) return sv.isBlank() ? null : sv;
        try { return MAPPER.writeValueAsString(v); } catch (Exception e) { return null; }
    }

    // ══════════════════════════════════════════════════════════════════════════
    // GC AUDIT  (nexus-jqvzk — engine-side record for destructive T3 ops)
    // ══════════════════════════════════════════════════════════════════════════

    /** Hard cap on chashes persisted per audit row; the count is always exact. */
    public static final int GC_AUDIT_MAX_CHASHES = 5000;

    /**
     * Record ONE destructive (or dry-run) T3 operation (nexus-jqvzk).
     *
     * <p>Append-only: an audit row is never updated or deleted by this service.
     * The row is written on the CALLER's say-so — the engine does not perform
     * the T3 deletion itself (the gc verb does), so this records what the
     * caller reports, and the caller writes it in the same breath as the
     * delete. That is the honest boundary: it is an audit trail, not a
     * two-phase commit.
     *
     * <p>{@code chashes} is TRUNCATED at {@value #GC_AUDIT_MAX_CHASHES} entries
     * so one enormous collection-wide sweep cannot write an unbounded row;
     * {@code chash_count} always carries the FULL count, and
     * {@code details.chashes_truncated} records that the list is partial —
     * never a silently short list.
     *
     * @param audit {@code {operation, collection, actor, dry_run, chashes[], details{}}}
     * @return the new audit row's id
     */
    public long recordGcAudit(String tenant, Map<String, Object> audit) {
        String operation = s(audit, "operation", "");
        if (operation.isBlank()) {
            throw new IllegalArgumentException("gc_audit: 'operation' is required");
        }
        List<String> chashes = new ArrayList<>();
        if (audit.get("chashes") instanceof List<?> raw) {
            for (Object o : raw) {
                if (o != null) chashes.add(o.toString());
            }
        }

        Map<String, Object> details = new LinkedHashMap<>();
        if (audit.get("details") instanceof Map<?, ?> d) {
            for (var e : d.entrySet()) details.put(String.valueOf(e.getKey()), e.getValue());
        }

        boolean dryRun = Boolean.TRUE.equals(audit.get("dry_run"))
            || "true".equalsIgnoreCase(String.valueOf(audit.get("dry_run")));

        return tenantScope.withTenant(tenant, ctx ->
            insertGcAuditRow(ctx, tenant, operation, s(audit, "collection", ""), s(audit, "actor", ""),
                dryRun, chashes, details));
    }

    /**
     * Shared INSERT for a {@code gc_audit} row, taking an ALREADY-OPEN {@link DSLContext}
     * so an engine-side reaper can write its audit row in the SAME transaction as the
     * delete it is documenting (nexus-sybbh) — an audit that can be lost separately from
     * the delete it records is not an audit. {@link #recordGcAudit} (the CLIENT-facing
     * {@code POST /gc_audit/record} path) opens its own transaction via {@link
     * TenantScope#withTenant} and calls this with that transaction's {@code ctx}. Of the
     * engine-side producers, only {@link #runSweepTransaction}'s sweep path and {@link
     * QuarantineOrigin} (collection delete and rename's quarantine rows, nexus-wbfpw.68/.71;
     * package-private and static for that reason, so {@code ChashRepository} can write the same
     * rows) actually call this method — each wires an already-open {@code ctx} straight
     * through. {@link
     * #purgeTrash}'s {@code nexus.purge_trash} routine, {@code nexus.gc_quarantine_orphans},
     * and {@code nexus.gc_expire_quarantine} never cross the JVM boundary before writing
     * their own {@code gc_audit} row: each is audited SQL-side, INSERTing directly as the
     * last statement of the same plpgsql function body that ran its delete/move, mirroring
     * this method's contract (same truncation constant, same {@code actor='engine'}) —
     * see {@code catalog-033-gc-audit-producers.xml}'s changesets and header for the full
     * per-function trace.
     *
     * <p>{@code chashesHex} is TRUNCATED at {@link #GC_AUDIT_MAX_CHASHES} entries, same
     * contract as {@link #recordGcAudit}'s javadoc: {@code chash_count} always carries the
     * FULL count, {@code details.chashes_truncated} records a partial list explicitly.
     *
     * @return the new audit row's id
     */
    static long insertGcAuditRow(DSLContext ctx, String tenant, String operation, String collection,
                                  String actor, boolean dryRun, List<String> chashesHex,
                                  Map<String, Object> extraDetails) {
        int fullCount = chashesHex.size();
        boolean truncated = fullCount > GC_AUDIT_MAX_CHASHES;
        List<String> stored = truncated ? chashesHex.subList(0, GC_AUDIT_MAX_CHASHES) : chashesHex;

        Map<String, Object> details = new LinkedHashMap<>();
        if (extraDetails != null) details.putAll(extraDetails);
        if (truncated) {
            details.put("chashes_truncated", true);
            details.put("chashes_stored", GC_AUDIT_MAX_CHASHES);
        }

        // RDR-229 P3.5a (F1): a history row, filed under the label the collection bears NOW when the request named it by id, so the
        // row never carries the id of one collection beside the label another now has; the id is then the current holder's of that label
        final String auditLabel = collection == null ? "" : CollectionIds.historyLabel(ctx, tenant, collection);
        return ctx.insertInto(GC_AUDIT)
                   .set(GC_AUDIT.TENANT_ID,   tenant)
                   .set(GC_AUDIT.OPERATION,   operation)
                   .set(GC_AUDIT.COLLECTION,  auditLabel)
                   .set(GC_AUDIT.COLLECTION_ID, CollectionIds.idOf(tenant, auditLabel))
                   .set(GC_AUDIT.ACTOR,       actor == null ? "" : actor)
                   .set(GC_AUDIT.DRY_RUN,     dryRun)
                   .set(GC_AUDIT.CHASH_COUNT, fullCount)
                   .set(gcAuditChashes(),     jsonbVal(jsonOrNull(stored)))
                   .set(gcAuditDetails(),     jsonbVal(details.isEmpty() ? null : jsonOrNull(details)))
                   .returningResult(GC_AUDIT.ID)
                   .fetchOne()
                   .value1();
    }

    /**
     * Read the audit trail, newest first (nexus-jqvzk).
     *
     * @param collection optional exact {@code physical_collection} filter
     * @param operation  optional exact operation filter
     */
    public List<Map<String, Object>> listGcAudit(String tenant, String collection,
                                                  String operation, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition cond = GC_AUDIT.TENANT_ID.eq(tenant);
            // from gate 3: the collection's id-matched rows, and apart, marked, the NULL-id rows written under its label (pre-id history)
            if (collection != null && !collection.isBlank()) cond = cond.and(CollectionIdReads.historyIs(gate3, tenant, GC_AUDIT.COLLECTION, GC_AUDIT.COLLECTION_ID, collection)
                .or(CollectionIdReads.historyPreId(gate3, GC_AUDIT.COLLECTION, GC_AUDIT.COLLECTION_ID, collection)));
            if (operation != null && !operation.isBlank())   cond = cond.and(GC_AUDIT.OPERATION.eq(operation));
            return ctx.select(GC_AUDIT.ID, GC_AUDIT.OPERATION, CollectionIdReads.historyLabel(gate3, GC_AUDIT.TENANT_ID, GC_AUDIT.COLLECTION, GC_AUDIT.COLLECTION_ID), GC_AUDIT.ACTOR,
                              GC_AUDIT.DRY_RUN, GC_AUDIT.CHASH_COUNT, gcAuditChashes(), gcAuditDetails(),
                              GC_AUDIT.CREATED_AT, GC_AUDIT.COLLECTION_ID.isNull())
                      .from(GC_AUDIT)
                      .where(cond)
                      .orderBy(GC_AUDIT.ID.desc())
                      .limit(limit <= 0 ? 100 : limit)
                      .offset(Math.max(offset, 0))
                      .fetch()
                      .map(r -> {
                          Map<String, Object> m = new LinkedHashMap<>();
                          m.put("id",          r.value1());
                          m.put("operation",   r.value2());
                          m.put("collection",  r.value3());
                          m.put("actor",       r.value4());
                          m.put("dry_run",     r.value5());
                          m.put("chash_count", r.value6());
                          m.put("chashes",     parseJsonList(r.value7()));
                          m.put("details",     parseJsonMap(r.value8()));
                          m.put("created_at",  r.value9() != null ? r.value9().toString() : null);
                          if (gate3.holds() && Boolean.TRUE.equals(r.value10()) && collection != null && !collection.isBlank()) {
                              m.put("pre_id_label_history", "pre-id history, recorded under label " + collection + "; it may belong to a collection since renamed");
                          }
                          return m;
                      });
        });
    }

    /** jsonb columns read as String so the same MAPPER round-trip as F_DOC_META applies. */
    private static Field<String> gcAuditChashes() {
        return DSL.field(DSL.name("gc_audit", "chashes"), String.class);
    }

    private static Field<String> gcAuditDetails() {
        return DSL.field(DSL.name("gc_audit", "details"), String.class);
    }

    private static List<Object> parseJsonList(String json) {
        if (json == null || json.isBlank()) return List.of();
        try {
            return MAPPER.readValue(json, new TypeReference<List<Object>>() {});
        } catch (Exception e) {
            log.warn("event=gc_audit_chashes_unparseable error={}", e.getMessage());
            return List.of();
        }
    }

    private static Map<String, Object> parseJsonMap(String json) {
        if (json == null || json.isBlank()) return Map.of();
        try {
            return MAPPER.readValue(json, MAP_TYPE);
        } catch (Exception e) {
            log.warn("event=gc_audit_details_unparseable error={}", e.getMessage());
            return Map.of();
        }
    }

    /**
     * Wrap a JSON string as a jOOQ Field expression that casts to jsonb.
     * When metaJson is null, returns a typed null placeholder.
     * This avoids the set(Field<T>,T) vs set(Field<T>,Field<T>) overload ambiguity
     * that arises when T=Object.
     *
     * <p>nexus-zrcj7: retired from a raw {@code DSL.field("CAST(? AS jsonb)",
     * String.class, metaJson)} / {@code DSL.field("CAST(NULL AS jsonb)", ...)}
     * template onto typed {@code Field.cast(DataType)} / {@code DSL.castNull
     * (DataType)}, followed by {@code .coerce(String.class)} to bring the Java
     * type back to {@code Field<String>} without emitting a second SQL cast
     * (confirmed via Context7, jOOQ 3.21 manual's cast-expressions page: coerce
     * changes the Java type "without affecting the rendered SQL"). Renders the
     * identical {@code CAST(? AS jsonb)} / {@code CAST(NULL AS jsonb)} SQL.
     */
    private static Field<String> jsonbVal(String metaJson) {
        return metaJson != null
            ? DSL.val(metaJson).cast(SQLDataType.JSONB).coerce(String.class)
            : DSL.castNull(SQLDataType.JSONB).coerce(String.class);
    }

    /**
     * RDR-229 R7 (nexus-p2m1x.25): the CURRENT label of the live successor of the retired row {@code row} (as {@link #getCollection} returns
     * it), found through {@link CollectionSuccessor}, or empty when it names none. The text of a tombstone whose successor was deleted is its
     * own dead label, so a refusal that says what a row was superseded by asks this and never prints the stored text. A map with no
     * {@code collection_id} is judged by the text it carries.
     */
    public java.util.Optional<String> liveSuccessorLabel(String tenant, Map<String, Object> row) {
        if (row.get("collection_id") instanceof Number id) {
            return CollectionSuccessor.of(tenantScope, tenant, id.longValue()).map(CollectionSuccessor.Successor::label);
        }
        return row.get("superseded_by") instanceof String text && !text.isEmpty() ? java.util.Optional.of(text) : java.util.Optional.empty();
    }
}
