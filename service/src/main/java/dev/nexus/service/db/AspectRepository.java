package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.jooq.Field;
import org.jooq.JSONB;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

import static dev.nexus.service.db.JsonbSupport.jsonbOrNull;
import static dev.nexus.service.jooq.nexus.Tables.*;
import static org.jooq.impl.DSL.*;

/**
 * RDR-152 bead nexus-gmiaf.15 — repository for aspects, highlights and promotion-log.
 *
 * <p>Mirrors three SQLite stores in the Postgres service tier:
 * <ul>
 *   <li>{@code document_aspects} — per-document structured aspect records (RDR-089)</li>
 *   <li>{@code document_highlights} — DEVONthink highlight/mention notes (RDR-139 Layer E)</li>
 *   <li>{@code aspect_promotion_log} — extras→column promotion audit log</li>
 * </ul>
 *
 * <p>All methods route through {@link TenantScope#withTenant} for RLS enforcement.
 *
 * <p>The durable extraction queue is not here: the table {@code aspect_extraction_queue} was retired
 * (nexus-hbnml, RDR-235 step B, changeset {@code aspects-005-2}); extraction work rides the engine's
 * {@code aspects} tuple subspace.
 */
public final class AspectRepository {

    private static final Logger log = LoggerFactory.getLogger(AspectRepository.class);

    static final DateTimeFormatter UTC_SECOND =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'")
                             .withZone(ZoneOffset.UTC);

    /** Fallback formatter for second-precision ISO strings without fractional seconds. */
    static final DateTimeFormatter UTC_SECOND_NO_FRAC =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'")
                             .withZone(ZoneOffset.UTC);

    /** Minimum confidence threshold (mirrors Python _MIN_CONFIDENCE = 0.3). */
    private static final double MIN_CONFIDENCE = 0.3;

    // EXCLUDED pseudo-table fields used in ON CONFLICT DO UPDATE SET, typed via
    // DSL.excluded(Field) (nexus-mzuj9: replaces the hand-built field("EXCLUDED.x", ...)
    // raw-string fragments — jOOQ codegen now type-checks every column reference here
    // against the generated DOCUMENT_ASPECTS / DOCUMENT_HIGHLIGHTS
    // tables, so a Liquibase column rename fails at COMPILE time instead of at runtime).
    private static final Field<String>          EX_PROBLEM_FORMULATION    = excluded(DOCUMENT_ASPECTS.PROBLEM_FORMULATION);
    private static final Field<String>          EX_PROPOSED_METHOD        = excluded(DOCUMENT_ASPECTS.PROPOSED_METHOD);
    private static final Field<String>          EX_EXPERIMENTAL_DATASETS  = excluded(DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS);
    private static final Field<String>          EX_EXPERIMENTAL_BASELINES = excluded(DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES);
    private static final Field<String>          EX_EXPERIMENTAL_RESULTS   = excluded(DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS);
    private static final Field<JSONB>           EX_EXTRAS                 = excluded(DOCUMENT_ASPECTS.EXTRAS);
    private static final Field<Double>          EX_CONFIDENCE             = excluded(DOCUMENT_ASPECTS.CONFIDENCE);
    private static final Field<OffsetDateTime>  EX_EXTRACTED_AT           = excluded(DOCUMENT_ASPECTS.EXTRACTED_AT);
    private static final Field<String>          EX_MODEL_VERSION          = excluded(DOCUMENT_ASPECTS.MODEL_VERSION);
    private static final Field<String>          EX_EXTRACTOR_NAME         = excluded(DOCUMENT_ASPECTS.EXTRACTOR_NAME);
    private static final Field<String>          EX_SOURCE_URI             = excluded(DOCUMENT_ASPECTS.SOURCE_URI);
    private static final Field<JSONB>           EX_SALIENT_SENTENCES      = excluded(DOCUMENT_ASPECTS.SALIENT_SENTENCES);
    private static final Field<String>          EX_DOC_ID                 = excluded(DOCUMENT_ASPECTS.DOC_ID);
    // RDR-229 P3.1 stage 2b: the dual write. EXCLUDED's id is the incoming row's, so the conflict branch re-stamps it;
    // OWN_ID is the id of the row's own name, for an UPDATE that does not name the collection (the NOT VALID CHECK
    // looks at every updated row, and a row not stamped yet has a name and no id).
    private static final Field<Long>            EX_COLLECTION_ID          = excluded(DOCUMENT_ASPECTS.COLLECTION_ID);
    // RDR-229 P4.1: the name column is named untyped, so no generated constant refers to a column the drop removes. The expression is
    // a SET value on the pre-latch arm only (ownId()); the latched arm names the id column alone.
    private static final Field<String>          ASPECT_NAME_COLUMN        = DSL.field(DSL.name("document_aspects", "collection"), String.class);
    /** Built per statement, never held in a static: the id of a label reads the registry's liveness in the form the latch picks ({@link RegistryLive}). */
    private static Field<Long> aspectOwnNameId() {
        return coalesce(DOCUMENT_ASPECTS.COLLECTION_ID, CollectionIds.idOf(DOCUMENT_ASPECTS.TENANT_ID, ASPECT_NAME_COLUMN));
    }

    // COALESCE(EXCLUDED.x, table.x) fields for importAspect path
    private static final Field<String>          EX_SOURCE_URI_COALESCE =
        coalesce(excluded(DOCUMENT_ASPECTS.SOURCE_URI), DOCUMENT_ASPECTS.SOURCE_URI);
    private static final Field<JSONB>           EX_SALIENT_COALESCE =
        coalesce(excluded(DOCUMENT_ASPECTS.SALIENT_SENTENCES), DOCUMENT_ASPECTS.SALIENT_SENTENCES);
    private static final Field<String>          EX_DOC_ID_COALESCE =
        coalesce(excluded(DOCUMENT_ASPECTS.DOC_ID), DOCUMENT_ASPECTS.DOC_ID);

    // document_highlights EXCLUDED fields
    private static final Field<String>          EX_HL_SOURCE_URI   = excluded(DOCUMENT_HIGHLIGHTS.SOURCE_URI);
    private static final Field<String>          HIGHLIGHT_NAME_COLUMN = DSL.field(DSL.name("document_highlights", "collection"), String.class);
    private static final Field<String>          EX_HL_COLLECTION   = excluded(HIGHLIGHT_NAME_COLUMN);
    private static final Field<Long>            EX_HL_COLLECTION_ID = excluded(DOCUMENT_HIGHLIGHTS.COLLECTION_ID);
    private static final Field<String>          EX_HL_HIGHLIGHTS   = excluded(DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD);
    private static final Field<String>          EX_HL_MENTIONS     = excluded(DOCUMENT_HIGHLIGHTS.MENTIONS_MD);
    private static final Field<OffsetDateTime>  EX_HL_INGESTED_AT  = excluded(DOCUMENT_HIGHLIGHTS.INGESTED_AT);

    // the conflict keys are ArbiterTwins' name and id columns for the table, not retyped here
    // RDR-229 P4.1: the name arm's key is resolved on first use, because a store whose name column is gone has no such field in the
    // generated table and a static initializer that resolved it would fail the class's load. Only the pre-latch write arm reads it.
    private static final class NameKey {
        static final Field<?>[] ASPECT =
            CollectionKey.fields(DOCUMENT_ASPECTS, TwinKeyUpsert.pair("document_aspects").orElseThrow().nameKey());
    }
    private static final Field<?>[] ASPECT_ID_KEY =
        CollectionKey.fields(DOCUMENT_ASPECTS, TwinKeyUpsert.pair("document_aspects").orElseThrow().idKey());

    private final TenantScope tenantScope;
    private final Gate3 gate3;
    /** RDR-229 P3.5a: the rename refusal this repository's rename consults first ({@link RenameGuard#open()} never refuses). */
    private final RenameGuard renameGuard;

    public AspectRepository(TenantScope tenantScope) {
        this(tenantScope, Gate3.never(), RenameGuard.open());
    }

    /** The rename guard alone: gate 3 never holds (P3.5a's callers and tests). */
    public AspectRepository(TenantScope tenantScope, RenameGuard renameGuard) {
        this(tenantScope, Gate3.never(), renameGuard);
    }

    /** RDR-229 P3.5c: from gate 3 on the install the readers name a collection by its id column ({@link CollectionKey}). */
    public AspectRepository(TenantScope tenantScope, Gate3 gate3) {
        this(tenantScope, gate3, RenameGuard.open());
    }

    /** The production constructor: the one gate-3 signal and the one rename guard ({@code NexusService} passes both). */
    public AspectRepository(TenantScope tenantScope, Gate3 gate3, RenameGuard renameGuard) {
        this.tenantScope = tenantScope;
        this.gate3 = java.util.Objects.requireNonNull(gate3, "gate3");
        this.renameGuard = java.util.Objects.requireNonNull(renameGuard, "renameGuard");
    }

    private CollectionKey ck() {
        return CollectionKey.of(gate3);
    }

    private Condition aspectsIn(String tenant, String c) {
        return IdOnlyReads.eq(tenant, DOCUMENT_ASPECTS.COLLECTION_ID, c);
    }

    /** The id an UPDATE that names no collection leaves on the row: its own id from gate 3 (the name may be stale), else the name's. */
    private Field<Long> ownId() {
        return ck().byId() ? DOCUMENT_ASPECTS.COLLECTION_ID : aspectOwnNameId();
    }

    // ── Timestamp helpers ──────────────────────────────────────────────────────

    static OffsetDateTime parseTs(String iso) {
        if (iso == null || iso.isBlank()) return OffsetDateTime.now(ZoneOffset.UTC);
        // Try fractional-seconds form first; fall back to second-precision.
        try {
            return OffsetDateTime.parse(iso, DateTimeFormatter.ISO_OFFSET_DATE_TIME);
        } catch (DateTimeParseException e1) {
            try {
                return OffsetDateTime.parse(iso,
                    DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'")
                                     .withZone(ZoneOffset.UTC));
            } catch (DateTimeParseException e2) {
                return OffsetDateTime.now(ZoneOffset.UTC);
            }
        }
    }

    static String formatTs(OffsetDateTime dt) {
        if (dt == null) return null;
        return dt.atZoneSameInstant(ZoneOffset.UTC).format(
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'"));
    }

    // ── document_aspects ───────────────────────────────────────────────────────

    /**
     * Upsert an aspect record.
     *
     * <p>Confidence gate: records with confidence &lt; MIN_CONFIDENCE are rejected
     * (mirrors Python _MIN_CONFIDENCE = 0.3 gate in DocumentAspects.upsert).
     *
     * <p>Conflict key: (tenant_id, collection, source_path). Returns the
     * surrogate id of the inserted/updated row, or -1 if rejected.
     */
    /**
     * RDR-204 Phase 1 (bead nexus-ft04v.7): require catalog_collections to already
     * carry a row for {@code collection} before any document_aspects /
     * document_highlights write; fails loud
     * ({@link UnregisteredCollectionException}, mapped to 422) instead of the
     * RDR-164-era stub INSERT ... ON CONFLICT DO NOTHING that used to paper over a
     * missing row with blank content_type/owner_id/embedding_model. A no-op for a
     * null collection (document_highlights.collection is NOT NULL and FK'd to
     * catalog_collections — document_highlights_collection_fk — but the aspect
     * callers already reject a blank collection before reaching here, so they never
     * pass null in practice). A caller that nne()-defaults a blank collection to ""
     * now needs that EXACT row registered, or the write fails loud — the
     * document_highlights default no longer registers itself (RDR-204 §Technical
     * Design step 4).
     */
    private static String ensureCollectionRegistered(DSLContext ctx, String tenant, String collection) {
        if (collection == null) return null;
        // nexus-i15oc: an aspect or highlight row filed under a retired (superseded) name strands
        // exactly as a chunk does (nexus-mp8ys), so every live writer refuses it 409 naming the successor.
        return CollectionRegistry.requireWritable(ctx, tenant, collection).label();   // the row's CURRENT label: the id is the identity
    }

    /**
     * {@link #ensureCollectionRegistered} for the writers that legitimately file rows under a tombstone
     * (nexus-i15oc): the fidelity-preserving {@code import*} verbs (as the manifest {@code UPSERT_IMPORT}
     * carries tombstoned collections as they were) and the renames' re-home onto their target. The target
     * stays plain because a rename onto an EMPTY tombstone revives it: renaming B back onto A (the round
     * trip that undoes a rename) lands on the tombstone the first rename left at A. The SOURCE needs no
     * check, it is only read. Pinned by {@code AspectSupersededWriteTest}.
     */
    private static void ensureCollectionRegisteredAllowingSuperseded(DSLContext ctx, String tenant,
                                                                     String collection) {
        if (collection == null) return;
        CollectionRegistry.requireForWrite(ctx, tenant, collection);   // RDR-229 P3.5a: a write's check takes the key share, a tombstone allowed
    }

    /**
     * The aspect upsert, optionally fenced by a tuple claim (nexus-5r2sc.2.5, RDR-235 E5).
     *
     * <p>{@code claim_id} and {@code claimant} come together or not at all: one without the other is an
     * {@link IllegalArgumentException} (400) naming both fields, thrown before a transaction opens. Both
     * absent is today's write, unchanged. Both present, the transaction reads the collection's registry row
     * {@code FOR KEY SHARE} (see the lock order below), then {@link TupleRepository#lockLiveClaimRow} locks the claim's
     * tuples row, and the write follows in the same transaction. The order is fixed: the claim lookup, then {@link #ensureCollectionRegistered}
     * (a retired name answers 409), then the {@code document_aspects} insert. So a 409 means the claim was
     * live at that instant, and a lapsed claim on a retired name answers 404.
     *
     * <p><b>The fence runs before the payload gates (nexus-eyynd M1).</b> A fenced write is judged in this
     * order: (1) the pair itself, one field without the other or a blank one, 400 before any transaction;
     * (2) the claim lookup, 404 {@code ClaimNotFound} or 403 {@code ClaimOwnership}; (3) for a claim that is
     * not an {@code aspects} task, 403 {@code ClaimTaskMismatch}, and for one that is, the same refusal when
     * its body names another document than the {@code doc_id} written (checked here only when the write
     * carries a non-blank {@code doc_id}); (4) the confidence gate, which drops a confidence below
     * 0.3 (or a null or absent one) as {@code -1}, 200 {@code written:false};
     * (5) the required-field and blank-{@code doc_id} gates, 400. So a lapsed, foreign or mismatched claim is
     * refused 404 or 403 whatever the payload would have answered, where before a low-confidence or malformed
     * payload got 200 or 400 and never reached the fence. A claim on the right task keeps the payload
     * answers: low confidence is 200 {@code written:false}, a malformed payload 400. The payload gates run
     * inside the transaction, after the lock, so the claim is locked for the (short) time they take; a
     * claim-less write has no lock and runs the gates first, as ever. Nothing is written on any refusal.
     *
     * <p>Lock order (RDR-229 P3.5a, linda's ruling; {@link RenameGuard#runRename}): the registry row of the collection
     * {@code FOR KEY SHARE} FIRST (a fenced write names no advisory lock), so a verb that retires the collection waits for
     * this write; then the tuples row of the claim, so a rename of the claim's task bodies (tuple row locks, before its
     * document_aspects update, bead nexus-5r2sc.2.6) cannot deadlock against a fenced persist of the same document; then the
     * catalog row of {@code doc_id} ({@code FOR SHARE}, RDR-254) and {@code document_aspects}. The registry read refuses nothing
     * of its own on a label (a retired or unregistered name is answered after the claim, as ever); a request by id whose id is
     * gone or retired answers its typed 404 or 409 there. The catalog-first order is the reverse of the rename's and the
     * collection delete's, so an UNFENCED upsert during a rename or delete of its collection can deadlock and PostgreSQL aborts
     * one (see {@link AspectDocIdAttribution}). Each side's whole transaction runs under {@link DeadlockRetry}: this one here,
     * the rename and the delete through {@code manifestWriteTxn}. The retried body is only the database transaction (nothing
     * leaves it; the handler answers after it returns), so a rerun repeats no side effect. {@link DeadlockRetry} makes at most
     * four attempts; after them the 40P01 propagates and the handler answers 500. A retried upsert reads the registry row
     * again, in its new transaction, so a retry after a rename or delete commit sees the retired row (409) and not a cached
     * live one.
     */
    public long upsertAspect(String tenant, Map<String, Object> body) {
        // Before everything else: a malformed pair is a caller bug whatever the payload or the claim is.
        Object rawClaimId = body.get("claim_id");
        Object rawClaimant = body.get("claimant");
        if ((rawClaimId == null) != (rawClaimant == null)) {
            throw new IllegalArgumentException("aspect upsert: claim_id and claimant must be given together");
        }
        if (rawClaimId != null && !(rawClaimId instanceof String id && !id.isBlank()
                && rawClaimant instanceof String who && !who.isBlank())) {
            throw new IllegalArgumentException("aspect upsert: claim_id and claimant must be non-blank strings");
        }
        String claimId = (String) rawClaimId;
        String claimant = (String) rawClaimant;
        if (claimId == null) {
            // No fence: the payload gates run before a transaction opens, as ever.
            ValidUpsert valid = validateUpsert(body);
            if (valid == null) {
                if (body.get("collection") instanceof String c && !c.isEmpty()) {
                    CollectionRegistry.readRowForEmptyWrite(tenantScope, tenant, c);   // nothing to write: a by-id call still reads its row
                }
                return -1L;
            }
            return DeadlockRetry.run("aspect.upsert " + valid.collection(), () -> AspectDocIdReplace.retryOnRace("aspect.upsert",
                () -> tenantScope.withTenant(tenant, ctx -> writeAspect(ctx, tenant, body, valid))));
        }
        // Fenced: the claim is looked up and locked FIRST, so a lapsed or foreign claim answers 404 or 403
        // whatever the payload is (nexus-eyynd M1); the payload gates run after it, in the same transaction.
        return DeadlockRetry.run("aspect.upsert fenced", () -> AspectDocIdReplace.retryOnRace("aspect.upsert fenced", () -> tenantScope.withTenant(tenant, ctx -> {
            // Lock order (the javadoc above): the registry row FOR KEY SHARE first, then the tuples row (shared with the
            // rename helper, nexus-5r2sc.2.6: it rewrites task bodies before its document_aspects update), then the catalog
            // row (RDR-254) and document_aspects; the DeadlockRetry around this transaction covers the rest.
            if (body.get("collection") instanceof String c && !c.isEmpty()) RequestedCollectionRead.require(ctx, tenant, c);
            var claimRow = TupleRepository.lockLiveClaimRow(ctx, tenant, claimId, claimant);
            requireClaimOnTaskFor(claimRow, claimId, body.get("doc_id") instanceof String d ? d : null);
            ValidUpsert valid = validateUpsert(body);
            if (valid == null) {
                return -1L;   // nothing to write; the registry read at the head of this transaction already consumed a named id
            }
            return writeAspect(ctx, tenant, body, valid);
        })));
    }

    /** An upsert body that passed the confidence, required-field and doc_id gates. */
    private record ValidUpsert(double confidence, String collection, String sourcePath, String docId,
                               String modelVersion, String extractorName, OffsetDateTime extractedAt) { }

    /**
     * The payload gates of {@link #upsertAspect}, in their fixed order: a confidence below the threshold
     * (null and absent count as below) returns {@code null}, a missing required field or a blank
     * {@code doc_id} is an {@link IllegalArgumentException}.
     */
    private static ValidUpsert validateUpsert(Map<String, Object> body) {
        // nexus-j0nec: an explicit JSON "confidence": null must be DROPPED like
        // absent/low confidence (Python _MIN_CONFIDENCE gate semantics), never
        // NPE via ((Number) null).doubleValue() -> HTTP 500.
        double confidence = body.get("confidence") instanceof Number n
            ? n.doubleValue()
            : -1.0;
        if (confidence < MIN_CONFIDENCE) {
            log.warn("event=aspect_upsert_rejected_low_confidence collection={} source_path={} confidence={}",
                body.get("collection"), body.get("source_path"), body.get("confidence"));
            return null;
        }

        String collection    = (String) body.get("collection");
        String sourcePath    = (String) body.get("source_path");
        String extractedAt   = (String) body.get("extracted_at");
        String modelVersion  = (String) body.get("model_version");
        String extractorName = (String) body.get("extractor_name");
        if (collection == null || sourcePath == null || extractedAt == null
                || modelVersion == null || extractorName == null) {
            throw new IllegalArgumentException("aspect upsert: required fields missing");
        }
        // hygiene-001 (nexus-tk070.p6a follow-on, Sam decision): document_aspects
        // .doc_id is NOT NULL now (reverses fk-001-2's nullable conversion) — an
        // aspect row with no attributable document is not representable going
        // forward. Refuse at the boundary with the exact message the route
        // javadoc documents, rather than letting a blank doc_id reach the DB and
        // fail an opaque NOT NULL violation.
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            throw new IllegalArgumentException("doc_id required");
        }
        return new ValidUpsert(confidence, collection, sourcePath, docId, modelVersion, extractorName,
                parseTs(extractedAt));
    }

    private long writeAspect(DSLContext ctx, String tenant, Map<String, Object> body, ValidUpsert v) {
        // the id is the identity (linda's ruling): the row is written under the registry row's CURRENT label, from the locked read
        // (a name the request carried that a one-row rename has since changed is the same collection)
        String collection = CollectionRegistry.requireWritable(ctx, tenant, v.collection()).label();
        String sourcePath = v.sourcePath();
        String modelVersion = v.modelVersion();
        String extractorName = v.extractorName();
        String docId = v.docId();
        double confidence = v.confidence();
        OffsetDateTime extractedAtTs = v.extractedAt();
        // RDR-254: a doc_id naming a trashed or alias document never replaces the row's doc_id (AspectDocIdAttribution).
        boolean namesNonLive = AspectDocIdAttribution.namesNonLiveDocument(ctx, tenant, docId);
        Field<String> docIdOnConflict = namesNonLive ? DOCUMENT_ASPECTS.DOC_ID : EX_DOC_ID_COALESCE;
        Long collectionId = CollectionIds.require(ctx, tenant, collection);   // RDR-229 P3.1: read after the registration above
        // nexus-8ps97: the document's other rows go BEFORE this write, so the unique index on (tenant, collection_id, doc_id) never
        // refuses it; the doc_id compared is the one the row will END with (AspectDocIdReplace).
        String intendedDocId = AspectDocIdReplace.intendedDocId(ctx, tenant, collection, collectionId, sourcePath, docId, namesNonLive);
        AspectDocIdReplace.lockDocument(ctx, tenant, collectionId, intendedDocId);   // a second writer of the document waits here
        int droppedBefore = AspectDocIdReplace.dropSiblings(ctx, tenant, collection, collectionId, intendedDocId, sourcePath);
        var insert = ctx.insertInto(DOCUMENT_ASPECTS,
                DOCUMENT_ASPECTS.TENANT_ID,
                DOCUMENT_ASPECTS.COLLECTION,
                DOCUMENT_ASPECTS.SOURCE_PATH,
                DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                DOCUMENT_ASPECTS.PROPOSED_METHOD,
                DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                DOCUMENT_ASPECTS.EXTRAS,
                DOCUMENT_ASPECTS.CONFIDENCE,
                DOCUMENT_ASPECTS.EXTRACTED_AT,
                DOCUMENT_ASPECTS.MODEL_VERSION,
                DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                DOCUMENT_ASPECTS.SOURCE_URI,
                DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                DOCUMENT_ASPECTS.DOC_ID,
                DOCUMENT_ASPECTS.COLLECTION_ID)
            .values(
                tenant,
                collection,
                sourcePath,
                (String) body.get("problem_formulation"),
                (String) body.get("proposed_method"),
                (String) body.get("experimental_datasets"),
                (String) body.get("experimental_baselines"),
                (String) body.get("experimental_results"),
                jsonbOrNull((String) body.get("extras")),
                confidence,
                extractedAtTs,
                modelVersion,
                extractorName,
                // hygiene-001: source_uri is NOT NULL now too; nne() guards
                // against a caller that omits it (was a silent NULL write
                // before this migration, matching CatalogRepository's own
                // nne()-guarded NOT NULL text columns).
                NoteUri.canonical(nne((String) body.get("source_uri"))),
                jsonbOrNull((String) body.get("salient_sentences")),
                docId,
                collectionId);
        final boolean byId1 = ck().byId();
        var result = TwinKeyUpsert.run(ctx, "document_aspects", byId1 ? TwinKeyUpsert.Arbiter.ID_KEY : TwinKeyUpsert.Arbiter.NAME_KEY,
            c -> { Field<?>[] key = byId1 ? ASPECT_ID_KEY : NameKey.ASPECT; return insert
            .onConflict(key)
            .doUpdate()
            .set(DOCUMENT_ASPECTS.PROBLEM_FORMULATION,    EX_PROBLEM_FORMULATION)
            .set(DOCUMENT_ASPECTS.PROPOSED_METHOD,        EX_PROPOSED_METHOD)
            .set(DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,  EX_EXPERIMENTAL_DATASETS)
            .set(DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES, EX_EXPERIMENTAL_BASELINES)
            .set(DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,   EX_EXPERIMENTAL_RESULTS)
            .set(DOCUMENT_ASPECTS.EXTRAS,                 EX_EXTRAS)
            .set(DOCUMENT_ASPECTS.CONFIDENCE,             EX_CONFIDENCE)
            .set(DOCUMENT_ASPECTS.EXTRACTED_AT,           EX_EXTRACTED_AT)
            .set(DOCUMENT_ASPECTS.MODEL_VERSION,          EX_MODEL_VERSION)
            .set(DOCUMENT_ASPECTS.EXTRACTOR_NAME,         EX_EXTRACTOR_NAME)
            .set(DOCUMENT_ASPECTS.SOURCE_URI,             EX_SOURCE_URI)
            .set(DOCUMENT_ASPECTS.SALIENT_SENTENCES,      EX_SALIENT_SENTENCES)
            // nexus-x1de2 (52): an id-less re-upsert must never strip an
            // attribution a previous write established — same COALESCE the
            // other two writers already use.
            .set(DOCUMENT_ASPECTS.DOC_ID,                 docIdOnConflict)
            .set(DOCUMENT_ASPECTS.COLLECTION_ID,          EX_COLLECTION_ID)
            .returning(DOCUMENT_ASPECTS.ID, DOCUMENT_ASPECTS.DOC_ID)
            .fetch(); });
        if (result.isEmpty()) return -1L;
        long id = result.get(0).get(DOCUMENT_ASPECTS.ID);
        // nexus-bocft: doc_id is the identity of an aspect row, source_path only its upsert key, and writers choose different
        // source_paths for one document (chunk hash, title, a new path after a re-index). The row just written REPLACES the
        // document's other rows in this collection, in this transaction: the live write only, never the import verbs' fidelity
        // copy of a row. The doc_id compared is the WRITTEN row's, so an upsert whose doc_id named a trashed or alias document
        // (AspectDocIdAttribution kept the row's own doc_id) never deletes the other document's rows. nexus-8ps97: the same step
        // ran above, before the insert, so the unique index (aspects-006-2) never refuses this write; this one is the backstop
        // for an install that has no index yet, and for a sibling that landed between the two. Same shape as CatalogMoves.moveAspects.
        // The match is by id, or by label while the sibling's collection_id is NULL (AspectDocIdReplace.inCollection).
        String writtenDocId = result.get(0).get(DOCUMENT_ASPECTS.DOC_ID);
        int dropped = droppedBefore + AspectDocIdReplace.dropSiblings(ctx, tenant, collection, collectionId, writtenDocId, sourcePath);
        if (dropped > 0) {
            // inside the transaction: DeadlockRetry reruns it, so on a retry this line repeats for one commit
            log.info("event=aspect_upsert_replaced_siblings in_transaction_attempt=true collection={} doc_id={} kept_source_path={} dropped={}",
                collection, writtenDocId, sourcePath, dropped);
        }
        return id;
    }

    /** The aspect-extraction queue's subspace (the literal {@code aspects} template, RDR-235 E3). */
    private static final String TASK_SUBSPACE = "aspects";

    private static final com.fasterxml.jackson.databind.ObjectMapper CLAIM_BODY_MAPPER =
            new com.fasterxml.jackson.databind.ObjectMapper();

    /**
     * A claim id is a credential for one task: the locked claim row must be an {@code aspects} task whose
     * body names the {@code doc_id} being written. Anything else, a body that is not a JSON object or has no
     * string {@code doc_id} included, is refused {@link ClaimTaskMismatchException} (403). A write whose own
     * {@code doc_id} is absent or blank is checked for the subspace only; the doc_id gate that follows refuses
     * it 400.
     */
    private static void requireClaimOnTaskFor(dev.nexus.service.jooq.nexus.tables.records.TuplesRecord claimRow,
                                              String claimId, String docId) {
        String subspace = claimRow.getSubspace();
        if (!TASK_SUBSPACE.equals(subspace)) {
            throw new ClaimTaskMismatchException(claimId, "an aspects task (it is a claim in '" + subspace + "')");
        }
        if (docId == null || docId.isBlank()) {
            // No document to compare: the payload gate answers 400 doc_id required, after this fence.
            return;
        }
        String taskDocId = null;
        try {
            var node = CLAIM_BODY_MAPPER.readTree(claimRow.getBody());
            if (node != null && node.isObject() && node.path("doc_id").isTextual()) {
                taskDocId = node.get("doc_id").asText();
            }
        } catch (com.fasterxml.jackson.core.JsonProcessingException | IllegalArgumentException e) {
            // taskDocId stays null: a body that does not parse names no document.
        }
        if (taskDocId == null) {
            throw new ClaimTaskMismatchException(claimId,
                    "the task for document '" + docId + "' (the task body names no doc_id)");
        }
        if (!taskDocId.equals(docId)) {
            throw new ClaimTaskMismatchException(claimId,
                    "the task for document '" + docId + "' (it is the task for '" + taskDocId + "')");
        }
    }

    /**
     * Get an aspect record by (collection, source_path).
     */
    public Optional<Map<String, Object>> getAspect(String tenant, String collection, String sourcePath) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(
                    IdOnlyReads.label(tenant, DOCUMENT_ASPECTS.COLLECTION_ID).as("collection"),
                    DOCUMENT_ASPECTS.SOURCE_PATH,
                    DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                    DOCUMENT_ASPECTS.PROPOSED_METHOD,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                    DOCUMENT_ASPECTS.EXTRAS,
                    DOCUMENT_ASPECTS.CONFIDENCE,
                    DOCUMENT_ASPECTS.EXTRACTED_AT,
                    DOCUMENT_ASPECTS.MODEL_VERSION,
                    DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                    DOCUMENT_ASPECTS.SOURCE_URI,
                    DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                    DOCUMENT_ASPECTS.DOC_ID)
                .from(DOCUMENT_ASPECTS)
                .where(aspectsIn(tenant, collection)
                    .and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(sourcePath)))
                .fetch();
            if (rows.isEmpty()) return Optional.empty();
            return Optional.of(recordToMap(rows.get(0)));
        });
    }

    /**
     * Get an aspect record by doc_id (catalog tumbler).
     *
     * <p>The upsert key is (tenant, collection, source_path); a document holds one row per collection
     * from the engine release that carries aspects-006-2 (nexus-8ps97), but a store that still holds
     * duplicates from before it can have several. nexus-bocft: the answer is
     * deterministic, the newest {@code extracted_at} first, then {@code source_path}, then the
     * collection id as the last tiebreak. {@code nx enrich aspects-duplicates} keeps the same row.
     */
    public Optional<Map<String, Object>> getAspectByDocId(String tenant, String docId) {
        if (docId == null || docId.isBlank()) return Optional.empty();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(
                    IdOnlyReads.label(tenant, DOCUMENT_ASPECTS.COLLECTION_ID).as("collection"),
                    DOCUMENT_ASPECTS.SOURCE_PATH,
                    DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                    DOCUMENT_ASPECTS.PROPOSED_METHOD,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                    DOCUMENT_ASPECTS.EXTRAS,
                    DOCUMENT_ASPECTS.CONFIDENCE,
                    DOCUMENT_ASPECTS.EXTRACTED_AT,
                    DOCUMENT_ASPECTS.MODEL_VERSION,
                    DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                    DOCUMENT_ASPECTS.SOURCE_URI,
                    DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                    DOCUMENT_ASPECTS.DOC_ID)
                .from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                .orderBy(DOCUMENT_ASPECTS.EXTRACTED_AT.desc(),
                         DOCUMENT_ASPECTS.SOURCE_PATH.asc(),
                         DOCUMENT_ASPECTS.COLLECTION_ID.asc())
                .limit(1)
                .fetch();
            if (rows.isEmpty()) return Optional.empty();
            return Optional.of(recordToMap(rows.get(0)));
        });
    }

    /**
     * List aspect records for a collection, paginated.
     */
    public List<Map<String, Object>> listByCollection(String tenant, String collection, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx -> {
            var q = ctx.select(
                    IdOnlyReads.label(tenant, DOCUMENT_ASPECTS.COLLECTION_ID).as("collection"),
                    DOCUMENT_ASPECTS.SOURCE_PATH,
                    DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                    DOCUMENT_ASPECTS.PROPOSED_METHOD,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                    DOCUMENT_ASPECTS.EXTRAS,
                    DOCUMENT_ASPECTS.CONFIDENCE,
                    DOCUMENT_ASPECTS.EXTRACTED_AT,
                    DOCUMENT_ASPECTS.MODEL_VERSION,
                    DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                    DOCUMENT_ASPECTS.SOURCE_URI,
                    DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                    DOCUMENT_ASPECTS.DOC_ID)
                .from(DOCUMENT_ASPECTS)
                .where(aspectsIn(tenant, collection))
                .orderBy(DOCUMENT_ASPECTS.SOURCE_PATH.asc());
            var rows = (limit > 0 ? q.limit(limit).offset(offset) : q).fetch();
            List<Map<String, Object>> out = new ArrayList<>();
            for (var r : rows) out.add(recordToMap(r));
            return out;
        });
    }

    /**
     * List records by extractor/version for re-extraction triage.
     */
    public List<Map<String, Object>> listByExtractorVersion(String tenant, String extractorName, String maxVersion) {
        return tenantScope.withTenant(tenant, ctx -> {
            var lbl = IdOnlyReads.label(tenant, DOCUMENT_ASPECTS.COLLECTION_ID).as("collection");
            var rows = ctx.select(
                    lbl,
                    DOCUMENT_ASPECTS.SOURCE_PATH,
                    DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                    DOCUMENT_ASPECTS.PROPOSED_METHOD,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                    DOCUMENT_ASPECTS.EXTRAS,
                    DOCUMENT_ASPECTS.CONFIDENCE,
                    DOCUMENT_ASPECTS.EXTRACTED_AT,
                    DOCUMENT_ASPECTS.MODEL_VERSION,
                    DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                    DOCUMENT_ASPECTS.SOURCE_URI,
                    DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                    DOCUMENT_ASPECTS.DOC_ID)
                .from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.EXTRACTOR_NAME.eq(extractorName)
                    .and(DOCUMENT_ASPECTS.MODEL_VERSION.lt(maxVersion)))
                .orderBy(lbl.asc(), DOCUMENT_ASPECTS.SOURCE_PATH.asc())
                .fetch();
            List<Map<String, Object>> out = new ArrayList<>();
            for (var r : rows) out.add(recordToMap(r));
            return out;
        });
    }

    /**
     * Delete an aspect by (collection, source_path). Returns deleted count.
     */
    public int deleteAspect(String tenant, String collection, String sourcePath) {
        return tenantScope.withTenant(tenant, ctx -> {
            var row = RequestedCollectionRead.require(ctx, tenant, collection);   // P3.5a: a request by id reads that id first
            return ctx.deleteFrom(DOCUMENT_ASPECTS)
               .where(IdOnlyReads.owned(row, DOCUMENT_ASPECTS.COLLECTION_ID)
                   .and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(sourcePath)))
               .execute();
        });
    }

    /**
     * Rename collection denorm cache (mirrors DocumentAspects.rename_collection). The unconsumed {@code aspects}
     * tasks that name the collection follow it (nexus-hbnml: this route took over from the retired
     * {@code /queue/rename_collection}, which was the standalone caller's way of re-homing them).
     */
    public int renameAspectCollection(String tenant, String oldColl, String newColl) {
        boolean[] noop = new boolean[1];   // set by the committed attempt when the one-row regime made this a no-op
        int answer = renameGuard.runRename(tenantScope, tenant, ctx -> {
            noop[0] = false;
            // RDR-210 Phase 6 Step 2 (bead nexus-f98bg): refused while a re-embed job holds either name.
            CatalogRepository.refuseUnderReembedJob(ctx, tenant, "rename", oldColl, newColl);
            // RDR-164 P1a: register the new collection before re-pointing the denorm column
            ensureCollectionRegisteredAllowingSuperseded(ctx, tenant, newColl);
            // RDR-235 (nexus-5r2sc.2.6): the tuple row locks come before any document_aspects statement, the order
            // a claim-fenced aspect write takes them in.
            AspectTaskRefs.rewriteCollection(ctx, tenant, oldColl, newColl);
            // Collision defense (nexus-v7mn): delete every new-side row whose source_path an old-side row holds, whatever the document
            // and whichever is newer: the source side wins a same-path collision. It runs BEFORE the keep rule below, so a document is
            // never left with no row by the keep rule deleting one of its rows and this rule the other (nexus-8ps97).
            var oldSide = DOCUMENT_ASPECTS.as("rename_path_old");
            ctx.deleteFrom(DOCUMENT_ASPECTS)
               .where(ASPECT_NAME_COLUMN.eq(newColl)
                   .and(org.jooq.impl.DSL.exists(
                       select(oldSide.ID).from(oldSide)
                           .where(DSL.field(DSL.name("rename_path_old", "collection"), String.class).eq(oldColl)
                               .and(oldSide.SOURCE_PATH.eq(DOCUMENT_ASPECTS.SOURCE_PATH))))))
               .execute();
            // nexus-8ps97: a document still held on both sides, at different paths, keeps the row that wins the keep rule (newer
            // extracted_at, then smaller source_path), so the UPDATE below never meets the unique index.
            int replacedByKeepRule = AspectDocIdReplace.resolveRenameCollisions(ctx, tenant, oldColl, newColl);
            if (replacedByKeepRule > 0) {
                log.info("event=aspect_rename_replaced old={} new={} rows={}", oldColl, newColl, replacedByKeepRule);
            }
            return ctx.update(DOCUMENT_ASPECTS)
                .set(ASPECT_NAME_COLUMN, newColl)
                .set(DOCUMENT_ASPECTS.COLLECTION_ID, CollectionIds.idOf(tenant, newColl))
                .where(ASPECT_NAME_COLUMN.eq(oldColl))
                .execute();
        }, ctx -> {
            RenameGuard.requireRegistryRenamed(ctx, tenant, oldColl, newColl);   // the registry rename moved the label: nothing to rewrite
            noop[0] = true;
            return 0;
        });
        if (noop[0]) RenameNoOpActivity.record("aspects", oldColl, newColl);   // counted once committed
        return answer;
    }

    /**
     * Set salient_sentences for a doc_id. Returns rows updated.
     */
    public int setSalientSentences(String tenant, String docId, String sentencesJson) {
        if (docId == null || docId.isBlank()) return 0;
        return tenantScope.withTenant(tenant, ctx -> {
            var held = AspectDocCollectionLocks.requireForWriteDocAspects(ctx, tenant, docId);   // RDR-229 P3.5a: the doc's collections FOR KEY SHARE first
            if (held.isEmpty()) return 0;
            return ctx.update(DOCUMENT_ASPECTS)
               .set(DOCUMENT_ASPECTS.SALIENT_SENTENCES, jsonbOrNull(sentencesJson))
               .set(DOCUMENT_ASPECTS.COLLECTION_ID, ownId())   // each row keeps its own id and label
               .where(DOCUMENT_ASPECTS.DOC_ID.eq(docId)
                   .and(held.owns(DOCUMENT_ASPECTS.COLLECTION_ID)))
               .execute();
        });
    }

    /**
     * Set salient_sentences by (collection, source_path) — pre-migration fallback.
     */
    public int setSalientSentencesByKey(String tenant, String collection, String sourcePath, String sentencesJson) {
        return tenantScope.withTenant(tenant, ctx -> {
            var row = RequestedCollectionRead.require(ctx, tenant, collection);   // P3.5a: a request by id reads that id first
            return ctx.update(DOCUMENT_ASPECTS)
               .set(DOCUMENT_ASPECTS.SALIENT_SENTENCES, jsonbOrNull(sentencesJson))
               .set(DOCUMENT_ASPECTS.COLLECTION_ID, ownId())
               .where(IdOnlyReads.owned(row, DOCUMENT_ASPECTS.COLLECTION_ID)
                   .and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(sourcePath)))
               .execute();
        });
    }

    /**
     * Get salient_sentences for a doc_id. Returns null when not found.
     */
    public String getSalientSentences(String tenant, String docId) {
        if (docId == null || docId.isBlank()) return null;
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(DOCUMENT_ASPECTS.SALIENT_SENTENCES)
                .from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                .fetch();
            if (rows.isEmpty()) return null;
            JSONB val = rows.get(0).get(DOCUMENT_ASPECTS.SALIENT_SENTENCES);
            return val == null ? null : val.data();
        });
    }

    /**
     * ETL import — idempotent, complete-overwrite on (tenant_id, collection, source_path).
     * Confidence gate: rows with confidence &lt; MIN_CONFIDENCE are skipped.
     * extracted_at is preserved verbatim (EXCLUDED.*). nexus-8ps97: a collection holds one row per document
     * (the unique index of aspects-006-2), so a row of the same document already stored under another
     * source_path is kept or replaced by {@link AspectDocIdReplace#beats} (newer extracted_at, then smaller
     * source_path); an incoming row that loses is not written and the call returns 0. Returns count imported.
     */
    public int importAspect(String tenant, Map<String, Object> body) {
        return AspectDocIdReplace.retryOnRace("aspect.import", () -> tenantScope.withTenant(tenant, ctx -> doImportAspect(ctx, tenant, body)));
    }

    /** PG Int16 bind-count limit is 32767; keep a safety margin (nexus-1usso). */
    private static final int MAX_BATCH_PARAMS = 30_000;

    /**
     * nexus-1usso: GUC-once bulk aspect import — ONE multi-row {@code INSERT
     * ... ON CONFLICT} statement per chunk, mirroring {@code
     * ChashRepository.doImportBatch} (f0ab406f). The RDR-176 P3 endpoint
     * already existed but still looped the per-row {@link #doImportAspect}
     * (N round-trips) — the plan-audit finding on nexus-1usso ("has the
     * endpoint" != "batches at the DB") applies to every Aspect import
     * method. The confidence gate is applied BEFORE the multi-row insert
     * (sub-confidence rows never reach it, matching the single-row path's
     * skip semantics); kept rows are then deduped on {@code (collection,
     * source_path)} — the conflict key — within a chunk, last occurrence
     * wins. Returns the number of rows actually written (sub-confidence
     * rows count 0, matching the single-row path) — NOT the post-dedup
     * landed count, since each surviving row independently satisfied the
     * confidence gate.
     */
    public int importAspectsBatch(String tenant, List<Map<String, Object>> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        return DeadlockRetry.run("aspects.importAspectsBatch", () -> AspectDocIdReplace.retryOnRace("aspects.importAspectsBatch", () -> tenantScope.withTenant(tenant, ctx -> {
            List<Map<String, Object>> kept = new ArrayList<>();
            for (var body : rows) {
                double confidence = body.containsKey("confidence") && body.get("confidence") != null
                    ? ((Number) body.get("confidence")).doubleValue()
                    : -1.0;
                if (confidence >= MIN_CONFIDENCE) kept.add(body);
            }
            if (kept.isEmpty()) return 0;

            var collections = new java.util.LinkedHashSet<String>();
            for (var body : kept) {
                String c = (String) body.get("collection");
                if (c != null) collections.add(c);
            }
            CollectionRegistry.lockAllInIdOrder(ctx, tenant, collections);
            var collectionIds = new java.util.HashMap<String, Long>();
            for (String c : collections) {
                ensureCollectionRegisteredAllowingSuperseded(ctx, tenant, c);
                collectionIds.put(c, CollectionIds.require(ctx, tenant, c));   // RDR-229 P3.1: one read a name, not a subselect a row
            }

            // Conflict key: (tenant_id, collection, source_path). tenant constant.
            var unique = new java.util.LinkedHashMap<String, Map<String, Object>>(kept.size());
            for (var body : kept) {
                unique.put(body.get("collection") + "\u0000" + body.get("source_path"), body);
            }
            // nexus-8ps97: one row per document per collection (the unique index of aspects-006-2), by the keep rule (newer extracted_at,
            // then smaller source_path) within the batch and against the rows already stored under another source_path: the loser is
            // dropped (a stored loser is deleted, an incoming loser is not written) and the counts are logged.
            var newest = AspectDocIdReplace.newestPerDocument(List.copyOf(unique.values()));
            var reconciled = AspectDocIdReplace.reconcileImport(ctx, tenant, collectionIds, newest.rows());
            List<Map<String, Object>> deduped = newest.rows().stream().filter(r -> !reconciled.losers().contains(r)).toList();
            if (newest.dropped() > 0) {
                log.info("event=aspect_import_batch_deduped dropped_in_batch={}", newest.dropped());
            }
            final int notWritten = newest.dropped() + reconciled.losers().size();   // a row the keep rule dropped is not written, as importAspect says

            final int cols = 17;
            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / cols);
            for (int start = 0; start < deduped.size(); start += chunkSize) {
                var batch = deduped.subList(start, Math.min(start + chunkSize, deduped.size()));
                var insert = ctx.insertInto(DOCUMENT_ASPECTS,
                        DOCUMENT_ASPECTS.TENANT_ID,
                        DOCUMENT_ASPECTS.COLLECTION,
                        DOCUMENT_ASPECTS.SOURCE_PATH,
                        DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                        DOCUMENT_ASPECTS.PROPOSED_METHOD,
                        DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                        DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                        DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                        DOCUMENT_ASPECTS.EXTRAS,
                        DOCUMENT_ASPECTS.CONFIDENCE,
                        DOCUMENT_ASPECTS.EXTRACTED_AT,
                        DOCUMENT_ASPECTS.MODEL_VERSION,
                        DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                        DOCUMENT_ASPECTS.SOURCE_URI,
                        DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                        DOCUMENT_ASPECTS.DOC_ID,
                        DOCUMENT_ASPECTS.COLLECTION_ID);
                for (var body : batch) {
                    double confidence = ((Number) body.get("confidence")).doubleValue();
                    OffsetDateTime extractedAtTs = parseTs((String) body.get("extracted_at"));
                    insert = insert.values(
                            tenant,
                            (String) body.get("collection"),
                            (String) body.get("source_path"),
                            (String) body.get("problem_formulation"),
                            (String) body.get("proposed_method"),
                            (String) body.get("experimental_datasets"),
                            (String) body.get("experimental_baselines"),
                            (String) body.get("experimental_results"),
                            jsonbOrNull((String) body.get("extras")),
                            confidence,
                            extractedAtTs,
                            (String) body.get("model_version"),
                            (String) body.get("extractor_name"),
                            // hygiene-001 (nexus-tk070.p6a follow-on): source_uri is
                            // NOT NULL now. doc_id stays nullIfBlank (NOT nne()) --
                            // "" would satisfy NOT NULL but violate the FK to
                            // catalog_documents(tumbler); a blank doc_id here is a
                            // genuine caller error, same as the live upsert path.
                            NoteUri.canonical(nne((String) body.get("source_uri"))),
                            jsonbOrNull((String) body.get("salient_sentences")),
                            nullIfBlank((String) body.get("doc_id")),
                            collectionIds.get((String) body.get("collection")));
                }
                final var rowsInsert = insert;
                final boolean byId2 = ck().byId();
                TwinKeyUpsert.run(ctx, "document_aspects", byId2 ? TwinKeyUpsert.Arbiter.ID_KEY : TwinKeyUpsert.Arbiter.NAME_KEY,
                    c -> { Field<?>[] key = byId2 ? ASPECT_ID_KEY : NameKey.ASPECT; return rowsInsert.onConflict(key)
                      .doUpdate()
                      .set(DOCUMENT_ASPECTS.PROBLEM_FORMULATION,    EX_PROBLEM_FORMULATION)
                      .set(DOCUMENT_ASPECTS.PROPOSED_METHOD,        EX_PROPOSED_METHOD)
                      .set(DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,  EX_EXPERIMENTAL_DATASETS)
                      .set(DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES, EX_EXPERIMENTAL_BASELINES)
                      .set(DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,   EX_EXPERIMENTAL_RESULTS)
                      .set(DOCUMENT_ASPECTS.EXTRAS,                 EX_EXTRAS)
                      .set(DOCUMENT_ASPECTS.CONFIDENCE,             EX_CONFIDENCE)
                      .set(DOCUMENT_ASPECTS.EXTRACTED_AT,           EX_EXTRACTED_AT)
                      .set(DOCUMENT_ASPECTS.MODEL_VERSION,          EX_MODEL_VERSION)
                      .set(DOCUMENT_ASPECTS.EXTRACTOR_NAME,         EX_EXTRACTOR_NAME)
                      .set(DOCUMENT_ASPECTS.SOURCE_URI,             EX_SOURCE_URI_COALESCE)
                      .set(DOCUMENT_ASPECTS.SALIENT_SENTENCES,      EX_SALIENT_COALESCE)
                      .set(DOCUMENT_ASPECTS.DOC_ID,                 EX_DOC_ID_COALESCE)
                      .set(DOCUMENT_ASPECTS.COLLECTION_ID,          EX_COLLECTION_ID)
                      .execute(); });
            }
            return kept.size() - notWritten;
        })));
    }

    private int doImportAspect(DSLContext ctx, String tenant, Map<String, Object> body) {
        double confidence = body.containsKey("confidence") && body.get("confidence") != null
            ? ((Number) body.get("confidence")).doubleValue()
            : -1.0;
        if (confidence < MIN_CONFIDENCE) return 0;

        String extractedAt = (String) body.get("extracted_at");
        OffsetDateTime extractedAtTs = parseTs(extractedAt);

        {
            ensureCollectionRegisteredAllowingSuperseded(ctx, tenant, (String) body.get("collection"));
            final Long importCollectionId = CollectionIds.require(ctx, tenant, (String) body.get("collection"));   // RDR-229 P3.1
            // nexus-8ps97: one row per document per collection (aspects-006-2's unique index), by the keep rule: a stored row of the document
            // under another source_path that beats this one keeps its place and this row is not written; otherwise it is deleted.
            var reconciled = AspectDocIdReplace.reconcileImport(ctx, tenant,
                Map.of((String) body.get("collection"), importCollectionId), List.of(body));
            if (reconciled.losers().contains(body)) {
                return 0;
            }
            var insert = ctx.insertInto(DOCUMENT_ASPECTS,
                    DOCUMENT_ASPECTS.TENANT_ID,
                    DOCUMENT_ASPECTS.COLLECTION,
                    DOCUMENT_ASPECTS.SOURCE_PATH,
                    DOCUMENT_ASPECTS.PROBLEM_FORMULATION,
                    DOCUMENT_ASPECTS.PROPOSED_METHOD,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES,
                    DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,
                    DOCUMENT_ASPECTS.EXTRAS,
                    DOCUMENT_ASPECTS.CONFIDENCE,
                    DOCUMENT_ASPECTS.EXTRACTED_AT,
                    DOCUMENT_ASPECTS.MODEL_VERSION,
                    DOCUMENT_ASPECTS.EXTRACTOR_NAME,
                    DOCUMENT_ASPECTS.SOURCE_URI,
                    DOCUMENT_ASPECTS.SALIENT_SENTENCES,
                    DOCUMENT_ASPECTS.DOC_ID,
                    DOCUMENT_ASPECTS.COLLECTION_ID)
                .values(
                    tenant,
                    (String) body.get("collection"),
                    (String) body.get("source_path"),
                    (String) body.get("problem_formulation"),
                    (String) body.get("proposed_method"),
                    (String) body.get("experimental_datasets"),
                    (String) body.get("experimental_baselines"),
                    (String) body.get("experimental_results"),
                    jsonbOrNull((String) body.get("extras")),
                    confidence,
                    extractedAtTs,
                    (String) body.get("model_version"),
                    (String) body.get("extractor_name"),
                    // hygiene-001: source_uri is NOT NULL now (see importAspectsBatch's
                    // identical comment for why doc_id stays nullIfBlank).
                    NoteUri.canonical(nne((String) body.get("source_uri"))),
                    jsonbOrNull((String) body.get("salient_sentences")),
                    nullIfBlank((String) body.get("doc_id")),
                    importCollectionId);
            final boolean byId3 = ck().byId();
            return TwinKeyUpsert.run(ctx, "document_aspects", byId3 ? TwinKeyUpsert.Arbiter.ID_KEY : TwinKeyUpsert.Arbiter.NAME_KEY,
                c -> { Field<?>[] key = byId3 ? ASPECT_ID_KEY : NameKey.ASPECT; return insert
                .onConflict(key)
                .doUpdate()
                .set(DOCUMENT_ASPECTS.PROBLEM_FORMULATION,    EX_PROBLEM_FORMULATION)
                .set(DOCUMENT_ASPECTS.PROPOSED_METHOD,        EX_PROPOSED_METHOD)
                .set(DOCUMENT_ASPECTS.EXPERIMENTAL_DATASETS,  EX_EXPERIMENTAL_DATASETS)
                .set(DOCUMENT_ASPECTS.EXPERIMENTAL_BASELINES, EX_EXPERIMENTAL_BASELINES)
                .set(DOCUMENT_ASPECTS.EXPERIMENTAL_RESULTS,   EX_EXPERIMENTAL_RESULTS)
                .set(DOCUMENT_ASPECTS.EXTRAS,                 EX_EXTRAS)
                .set(DOCUMENT_ASPECTS.CONFIDENCE,             EX_CONFIDENCE)
                .set(DOCUMENT_ASPECTS.EXTRACTED_AT,           EX_EXTRACTED_AT)
                .set(DOCUMENT_ASPECTS.MODEL_VERSION,          EX_MODEL_VERSION)
                .set(DOCUMENT_ASPECTS.EXTRACTOR_NAME,         EX_EXTRACTOR_NAME)
                .set(DOCUMENT_ASPECTS.SOURCE_URI,             EX_SOURCE_URI_COALESCE)
                .set(DOCUMENT_ASPECTS.SALIENT_SENTENCES,      EX_SALIENT_COALESCE)
                .set(DOCUMENT_ASPECTS.DOC_ID,                 EX_DOC_ID_COALESCE)
                .set(DOCUMENT_ASPECTS.COLLECTION_ID,          EX_COLLECTION_ID)
                .execute(); });
        }
    }

    // ── document_highlights ────────────────────────────────────────────────────

    /**
     * Upsert a highlight record. Returns true on write, false when no content.
     */
    public boolean upsertHighlight(String tenant, Map<String, Object> body) {
        String docId  = (String) body.get("doc_id");
        String ingestedAt = (String) body.get("ingested_at");
        if (docId == null || docId.isBlank()) throw new IllegalArgumentException("doc_id must not be empty");
        if (ingestedAt == null || ingestedAt.isBlank()) throw new IllegalArgumentException("ingested_at must not be empty");
        String highlightsMd = (String) body.getOrDefault("highlights_md", "");
        String mentionsMd   = (String) body.getOrDefault("mentions_md", "");
        if ((highlightsMd == null || highlightsMd.isBlank())
                && (mentionsMd == null || mentionsMd.isBlank())) {
            return false;
        }

        OffsetDateTime ingestedAtTs = parseTs(ingestedAt);
        tenantScope.withTenant(tenant, ctx -> {
            // hygiene-001: register the SAME nne()-defaulted collection value
            // the INSERT below binds, or a blank collection 404s the FK.
            final String coll = ensureCollectionRegistered(ctx, tenant, nne((String) body.get("collection")));
            ctx.insertInto(DOCUMENT_HIGHLIGHTS,
                    DOCUMENT_HIGHLIGHTS.TENANT_ID,
                    DOCUMENT_HIGHLIGHTS.DOC_ID,
                    DOCUMENT_HIGHLIGHTS.SOURCE_URI,
                    DOCUMENT_HIGHLIGHTS.COLLECTION,
                    DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                    DOCUMENT_HIGHLIGHTS.MENTIONS_MD,
                    DOCUMENT_HIGHLIGHTS.INGESTED_AT,
                    DOCUMENT_HIGHLIGHTS.COLLECTION_ID)
                .values(
                    tenant,
                    docId,
                    // hygiene-001 (nexus-tk070.p6a follow-on): source_uri/collection
                    // are NOT NULL now.
                    NoteUri.canonical(nne((String) body.get("source_uri"))),
                    coll,
                    highlightsMd,
                    mentionsMd,
                    ingestedAtTs,
                    CollectionIds.require(ctx, tenant, coll))   // RDR-229 P3.1; '' gives NULL
                .onConflict(DOCUMENT_HIGHLIGHTS.TENANT_ID, DOCUMENT_HIGHLIGHTS.DOC_ID)
                .doUpdate()
                .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI,    EX_HL_SOURCE_URI)
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION,    EX_HL_COLLECTION)
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, EX_HL_COLLECTION_ID)
                .set(DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD, EX_HL_HIGHLIGHTS)
                .set(DOCUMENT_HIGHLIGHTS.MENTIONS_MD,   EX_HL_MENTIONS)
                .set(DOCUMENT_HIGHLIGHTS.INGESTED_AT,   EX_HL_INGESTED_AT)
                .execute();
            return null;
        });
        return true;
    }

    /**
     * Get a highlight record by doc_id.
     */
    public Optional<Map<String, Object>> getHighlight(String tenant, String docId) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(
                    DOCUMENT_HIGHLIGHTS.DOC_ID,
                    DOCUMENT_HIGHLIGHTS.SOURCE_URI,
                    IdOnlyReads.label(tenant, DOCUMENT_HIGHLIGHTS.COLLECTION_ID).as("collection"),
                    DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                    DOCUMENT_HIGHLIGHTS.MENTIONS_MD,
                    DOCUMENT_HIGHLIGHTS.INGESTED_AT)
                .from(DOCUMENT_HIGHLIGHTS)
                .where(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId))
                .fetch();
            if (rows.isEmpty()) return Optional.empty();
            return Optional.of(highlightToMap(rows.get(0)));
        });
    }

    /**
     * Get a highlight record by source_uri (DEVONthink UUID URI).
     */
    public Optional<Map<String, Object>> getHighlightBySourceUri(String tenant, String sourceUri) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(
                    DOCUMENT_HIGHLIGHTS.DOC_ID,
                    DOCUMENT_HIGHLIGHTS.SOURCE_URI,
                    IdOnlyReads.label(tenant, DOCUMENT_HIGHLIGHTS.COLLECTION_ID).as("collection"),
                    DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                    DOCUMENT_HIGHLIGHTS.MENTIONS_MD,
                    DOCUMENT_HIGHLIGHTS.INGESTED_AT)
                .from(DOCUMENT_HIGHLIGHTS)
                .where(DOCUMENT_HIGHLIGHTS.SOURCE_URI.eq(NoteUri.canonical(sourceUri)))  // RDR-231
                .limit(1)
                .fetch();
            if (rows.isEmpty()) return Optional.empty();
            return Optional.of(highlightToMap(rows.get(0)));
        });
    }

    /**
     * List highlight records, most recent first.
     */
    public List<Map<String, Object>> listHighlights(String tenant, int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(
                    DOCUMENT_HIGHLIGHTS.DOC_ID,
                    DOCUMENT_HIGHLIGHTS.SOURCE_URI,
                    IdOnlyReads.label(tenant, DOCUMENT_HIGHLIGHTS.COLLECTION_ID).as("collection"),
                    DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                    DOCUMENT_HIGHLIGHTS.MENTIONS_MD,
                    DOCUMENT_HIGHLIGHTS.INGESTED_AT)
                .from(DOCUMENT_HIGHLIGHTS)
                .orderBy(DOCUMENT_HIGHLIGHTS.INGESTED_AT.desc())
                .limit(limit)
                .offset(offset)
                .fetch();
            List<Map<String, Object>> out = new ArrayList<>();
            for (var r : rows) out.add(highlightToMap(r));
            return out;
        });
    }

    /**
     * Delete a highlight by doc_id. Returns true if deleted.
     */
    public boolean deleteHighlight(String tenant, String docId) {
        return tenantScope.withTenant(tenant, ctx -> {
            var held = AspectDocCollectionLocks.requireForWriteDocHighlight(ctx, tenant, docId);   // RDR-229 P3.5a: the row's collection FOR KEY SHARE first
            if (held.isEmpty()) return false;
            return ctx.deleteFrom(DOCUMENT_HIGHLIGHTS)
               .where(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)
                   .and(held.owns(DOCUMENT_HIGHLIGHTS.COLLECTION_ID)))
               .execute() > 0;
        });
    }

    /**
     * ETL import — fidelity-preserving highlight upsert.
     */
    public int importHighlight(String tenant, Map<String, Object> body) {
        return tenantScope.withTenant(tenant, ctx -> doImportHighlight(ctx, tenant, body));
    }

    /**
     * nexus-1usso: GUC-once bulk highlight import — ONE multi-row {@code
     * INSERT ... ON CONFLICT} statement per chunk. Rows with a blank
     * {@code doc_id} are skipped BEFORE the insert (matching the single-row
     * path's skip semantics); kept rows are deduped on {@code doc_id} — the
     * conflict key — within a chunk, last occurrence wins. Returns the
     * number of rows actually written (blank-doc_id rows count 0).
     */
    public int importHighlightsBatch(String tenant, List<Map<String, Object>> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        return DeadlockRetry.run("aspects.importHighlightsBatch", () -> tenantScope.withTenant(tenant, ctx -> {
            List<Map<String, Object>> kept = new ArrayList<>();
            for (var body : rows) {
                String docId = (String) body.get("doc_id");
                if (docId != null && !docId.isBlank()) kept.add(body);
            }
            if (kept.isEmpty()) return 0;

            // hygiene-001: register the nne()-defaulted value (never raw
            // null/blank) -- a row whose collection lands as "" still needs
            // that row registered, or the batch INSERT below 404s the FK.
            var collections = new java.util.LinkedHashSet<String>();
            for (var body : kept) {
                collections.add(nne((String) body.get("collection")));
            }
            CollectionRegistry.lockAllInIdOrder(ctx, tenant, collections);
            var collectionIds = new java.util.HashMap<String, Long>();
            for (String c : collections) {
                ensureCollectionRegisteredAllowingSuperseded(ctx, tenant, c);
                collectionIds.put(c, CollectionIds.require(ctx, tenant, c));   // RDR-229 P3.1; '' gives null
            }

            var unique = new java.util.LinkedHashMap<String, Map<String, Object>>(kept.size());
            for (var body : kept) unique.put((String) body.get("doc_id"), body);
            List<Map<String, Object>> deduped = List.copyOf(unique.values());

            final int cols = 8;
            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / cols);
            for (int start = 0; start < deduped.size(); start += chunkSize) {
                var batch = deduped.subList(start, Math.min(start + chunkSize, deduped.size()));
                var insert = ctx.insertInto(DOCUMENT_HIGHLIGHTS,
                        DOCUMENT_HIGHLIGHTS.TENANT_ID,
                        DOCUMENT_HIGHLIGHTS.DOC_ID,
                        DOCUMENT_HIGHLIGHTS.SOURCE_URI,
                        DOCUMENT_HIGHLIGHTS.COLLECTION,
                        DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                        DOCUMENT_HIGHLIGHTS.MENTIONS_MD,
                        DOCUMENT_HIGHLIGHTS.INGESTED_AT,
                        DOCUMENT_HIGHLIGHTS.COLLECTION_ID);
                for (var body : batch) {
                    String ingestedAt = (String) body.get("ingested_at");
                    OffsetDateTime ingestedAtTs = parseTs(ingestedAt);
                    insert = insert.values(
                            tenant,
                            (String) body.get("doc_id"),
                            NoteUri.canonical(nne((String) body.get("source_uri"))),
                            nne((String) body.get("collection")),
                            (String) body.getOrDefault("highlights_md", ""),
                            (String) body.getOrDefault("mentions_md", ""),
                            ingestedAtTs,
                            collectionIds.get(nne((String) body.get("collection"))));
                }
                insert.onConflict(DOCUMENT_HIGHLIGHTS.TENANT_ID, DOCUMENT_HIGHLIGHTS.DOC_ID)
                      .doUpdate()
                      .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI,    EX_HL_SOURCE_URI)
                      .set(DOCUMENT_HIGHLIGHTS.COLLECTION,    EX_HL_COLLECTION)
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, EX_HL_COLLECTION_ID)
                      .set(DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD, EX_HL_HIGHLIGHTS)
                      .set(DOCUMENT_HIGHLIGHTS.MENTIONS_MD,   EX_HL_MENTIONS)
                      .set(DOCUMENT_HIGHLIGHTS.INGESTED_AT,   EX_HL_INGESTED_AT)
                      .execute();
            }
            return kept.size();
        }));
    }

    private int doImportHighlight(DSLContext ctx, String tenant, Map<String, Object> body) {
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) return 0;
        String ingestedAt = (String) body.get("ingested_at");
        OffsetDateTime ingestedAtTs = parseTs(ingestedAt);

        {
            // hygiene-001: register the SAME nne()-defaulted collection value
            // the INSERT below binds, or a blank collection 404s the FK.
            ensureCollectionRegisteredAllowingSuperseded(ctx, tenant, nne((String) body.get("collection")));
            return ctx.insertInto(DOCUMENT_HIGHLIGHTS,
                    DOCUMENT_HIGHLIGHTS.TENANT_ID,
                    DOCUMENT_HIGHLIGHTS.DOC_ID,
                    DOCUMENT_HIGHLIGHTS.SOURCE_URI,
                    DOCUMENT_HIGHLIGHTS.COLLECTION,
                    DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                    DOCUMENT_HIGHLIGHTS.MENTIONS_MD,
                    DOCUMENT_HIGHLIGHTS.INGESTED_AT,
                    DOCUMENT_HIGHLIGHTS.COLLECTION_ID)
                .values(
                    tenant,
                    docId,
                    NoteUri.canonical(nne((String) body.get("source_uri"))),
                    nne((String) body.get("collection")),
                    (String) body.getOrDefault("highlights_md", ""),
                    (String) body.getOrDefault("mentions_md", ""),
                    ingestedAtTs,
                    CollectionIds.require(ctx, tenant, nne((String) body.get("collection"))))   // RDR-229 P3.1; '' gives NULL
                .onConflict(DOCUMENT_HIGHLIGHTS.TENANT_ID, DOCUMENT_HIGHLIGHTS.DOC_ID)
                .doUpdate()
                .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI,    EX_HL_SOURCE_URI)
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION,    EX_HL_COLLECTION)
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, EX_HL_COLLECTION_ID)
                .set(DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD, EX_HL_HIGHLIGHTS)
                .set(DOCUMENT_HIGHLIGHTS.MENTIONS_MD,   EX_HL_MENTIONS)
                .set(DOCUMENT_HIGHLIGHTS.INGESTED_AT,   EX_HL_INGESTED_AT)
                .execute();
        }
    }

    /**
     * Rename collection denorm in document_highlights (mirrors DocumentHighlights rename_collection).
     *
     * <p>PK is doc_id (tumbler), so the collection column has no uniqueness constraint
     * and no collision-defense DELETE is needed — a plain UPDATE suffices.
     */
    public int renameHighlightsCollection(String tenant, String oldColl, String newColl) {
        boolean[] noop = new boolean[1];   // set by the committed attempt when the one-row regime made this a no-op
        int answer = renameGuard.runRename(tenantScope, tenant, ctx -> {
            noop[0] = false;
            CatalogRepository.refuseUnderReembedJob(ctx, tenant, "rename", oldColl, newColl);
            ensureCollectionRegisteredAllowingSuperseded(ctx, tenant, newColl);
            return ctx.update(DOCUMENT_HIGHLIGHTS)
                .set(HIGHLIGHT_NAME_COLUMN, newColl)
                .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, CollectionIds.idOf(tenant, newColl))
                .where(HIGHLIGHT_NAME_COLUMN.eq(oldColl))
                .execute();
        }, ctx -> {
            RenameGuard.requireRegistryRenamed(ctx, tenant, oldColl, newColl);   // the registry rename moved the label: nothing to rewrite
            noop[0] = true;
            return 0;
        });
        if (noop[0]) RenameNoOpActivity.record("highlights", oldColl, newColl);   // counted once committed
        return answer;
    }

    // ── aspect_promotion_log ───────────────────────────────────────────────────

    /**
     * Record a promotion event in the audit log.
     */
    public void recordPromotion(String tenant, Map<String, Object> body) {
        String fieldName = (String) body.get("field_name");
        String sqlType   = (String) body.get("sql_type");
        String promotedAt = (String) body.get("promoted_at");
        if (fieldName == null || sqlType == null) throw new IllegalArgumentException("field_name and sql_type required");
        OffsetDateTime promotedAtTs = parseTs(promotedAt);

        boolean columnAdded = Boolean.TRUE.equals(body.get("column_added"));
        int rowsBackfilled = body.containsKey("rows_backfilled") ? ((Number) body.get("rows_backfilled")).intValue() : 0;
        int rowsPruned     = body.containsKey("rows_pruned") ? ((Number) body.get("rows_pruned")).intValue() : 0;
        boolean pruned      = Boolean.TRUE.equals(body.get("pruned"));

        tenantScope.withTenant(tenant, ctx -> {
            ctx.insertInto(ASPECT_PROMOTION_LOG,
                    ASPECT_PROMOTION_LOG.TENANT_ID,
                    ASPECT_PROMOTION_LOG.FIELD_NAME,
                    ASPECT_PROMOTION_LOG.SQL_TYPE,
                    ASPECT_PROMOTION_LOG.COLUMN_ADDED,
                    ASPECT_PROMOTION_LOG.ROWS_BACKFILLED,
                    ASPECT_PROMOTION_LOG.ROWS_PRUNED,
                    ASPECT_PROMOTION_LOG.PRUNED,
                    ASPECT_PROMOTION_LOG.PROMOTED_AT)
                .values(tenant, fieldName, sqlType, columnAdded, rowsBackfilled, rowsPruned, pruned, promotedAtTs)
                .execute();
            return null;
        });
    }

    /**
     * List promotion history, oldest first.
     */
    public List<Map<String, Object>> listPromotions(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = ctx.select(
                    ASPECT_PROMOTION_LOG.FIELD_NAME,
                    ASPECT_PROMOTION_LOG.SQL_TYPE,
                    ASPECT_PROMOTION_LOG.COLUMN_ADDED,
                    ASPECT_PROMOTION_LOG.ROWS_BACKFILLED,
                    ASPECT_PROMOTION_LOG.ROWS_PRUNED,
                    ASPECT_PROMOTION_LOG.PRUNED,
                    ASPECT_PROMOTION_LOG.PROMOTED_AT)
                .from(ASPECT_PROMOTION_LOG)
                .orderBy(ASPECT_PROMOTION_LOG.PROMOTED_AT.asc(), ASPECT_PROMOTION_LOG.ID.asc())
                .fetch();
            List<Map<String, Object>> out = new ArrayList<>();
            for (var r : rows) {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("field_name",       r.get(ASPECT_PROMOTION_LOG.FIELD_NAME));
                m.put("sql_type",         r.get(ASPECT_PROMOTION_LOG.SQL_TYPE));
                // nexus-cefa1.4: column_added/pruned are boolean now (the wire was
                // already boolean; this retires the `!= 0` integer shim). Defensive null-guard.
                Boolean columnAdded = r.get(ASPECT_PROMOTION_LOG.COLUMN_ADDED);
                m.put("column_added",     columnAdded != null ? columnAdded : Boolean.FALSE);
                m.put("rows_backfilled",  r.get(ASPECT_PROMOTION_LOG.ROWS_BACKFILLED));
                m.put("rows_pruned",      r.get(ASPECT_PROMOTION_LOG.ROWS_PRUNED));
                Boolean pruned = r.get(ASPECT_PROMOTION_LOG.PRUNED);
                m.put("pruned",           pruned != null ? pruned : Boolean.FALSE);
                OffsetDateTime ts = r.get(ASPECT_PROMOTION_LOG.PROMOTED_AT);
                m.put("promoted_at", ts == null ? null : formatTs(ts));
                out.add(m);
            }
            return out;
        });
    }

    /**
     * ETL import of a promotion log row (event log — DO NOTHING on conflict).
     */
    public int importPromotionRow(String tenant, Map<String, Object> body) {
        return tenantScope.withTenant(tenant, ctx -> doImportPromotionRow(ctx, tenant, body));
    }

    /**
     * nexus-1usso: GUC-once bulk aspect-promotion import — ONE multi-row
     * {@code INSERT ... ON CONFLICT DO NOTHING} statement per chunk. No
     * dedup needed: intra-statement conflicts against {@code DO NOTHING}
     * are a documented no-op (unlike {@code DO UPDATE}, which cannot affect
     * the same row twice), and {@code .execute()} on a {@code DO NOTHING}
     * statement returns exactly the count of NEWLY inserted rows — so
     * summing it across chunks reproduces the per-row loop's "count of
     * rows actually written" contract exactly, without a synthetic dedup
     * count. Rows missing {@code field_name}/{@code promoted_at} are
     * skipped BEFORE the insert (matching the single-row path).
     */
    public int importPromotionBatch(String tenant, List<Map<String, Object>> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        return tenantScope.withTenant(tenant, ctx -> {
            List<Map<String, Object>> valid = new ArrayList<>();
            for (var body : rows) {
                String fieldName  = (String) body.get("field_name");
                String promotedAt = (String) body.get("promoted_at");
                if (fieldName != null && promotedAt != null) valid.add(body);
            }
            if (valid.isEmpty()) return 0;

            int written = 0;
            final int cols = 8;
            final int chunkSize = Math.max(1, MAX_BATCH_PARAMS / cols);
            for (int start = 0; start < valid.size(); start += chunkSize) {
                var batch = valid.subList(start, Math.min(start + chunkSize, valid.size()));
                var insert = ctx.insertInto(ASPECT_PROMOTION_LOG,
                        ASPECT_PROMOTION_LOG.TENANT_ID,
                        ASPECT_PROMOTION_LOG.FIELD_NAME,
                        ASPECT_PROMOTION_LOG.SQL_TYPE,
                        ASPECT_PROMOTION_LOG.COLUMN_ADDED,
                        ASPECT_PROMOTION_LOG.ROWS_BACKFILLED,
                        ASPECT_PROMOTION_LOG.ROWS_PRUNED,
                        ASPECT_PROMOTION_LOG.PRUNED,
                        ASPECT_PROMOTION_LOG.PROMOTED_AT);
                for (var body : batch) {
                    String fieldName = (String) body.get("field_name");
                    OffsetDateTime promotedAtTs = parseTs((String) body.get("promoted_at"));
                    boolean columnAdded = Boolean.TRUE.equals(body.get("column_added"));
                    int rowsBackfilled = body.containsKey("rows_backfilled") ? ((Number) body.get("rows_backfilled")).intValue() : 0;
                    int rowsPruned     = body.containsKey("rows_pruned") ? ((Number) body.get("rows_pruned")).intValue() : 0;
                    boolean pruned      = Boolean.TRUE.equals(body.get("pruned"));
                    insert = insert.values(tenant, fieldName, (String) body.getOrDefault("sql_type", "TEXT"),
                            columnAdded, rowsBackfilled, rowsPruned, pruned, promotedAtTs);
                }
                written += insert.onConflict(
                        ASPECT_PROMOTION_LOG.TENANT_ID,
                        ASPECT_PROMOTION_LOG.FIELD_NAME,
                        ASPECT_PROMOTION_LOG.PROMOTED_AT)
                    .doNothing()
                    .execute();
            }
            return written;
        });
    }

    private int doImportPromotionRow(DSLContext ctx, String tenant, Map<String, Object> body) {
        String fieldName  = (String) body.get("field_name");
        String promotedAt = (String) body.get("promoted_at");
        if (fieldName == null || promotedAt == null) return 0;
        OffsetDateTime promotedAtTs = parseTs(promotedAt);
        boolean columnAdded = Boolean.TRUE.equals(body.get("column_added"));
        int rowsBackfilled = body.containsKey("rows_backfilled") ? ((Number) body.get("rows_backfilled")).intValue() : 0;
        int rowsPruned     = body.containsKey("rows_pruned") ? ((Number) body.get("rows_pruned")).intValue() : 0;
        boolean pruned      = Boolean.TRUE.equals(body.get("pruned"));

        return
            ctx.insertInto(ASPECT_PROMOTION_LOG,
                    ASPECT_PROMOTION_LOG.TENANT_ID,
                    ASPECT_PROMOTION_LOG.FIELD_NAME,
                    ASPECT_PROMOTION_LOG.SQL_TYPE,
                    ASPECT_PROMOTION_LOG.COLUMN_ADDED,
                    ASPECT_PROMOTION_LOG.ROWS_BACKFILLED,
                    ASPECT_PROMOTION_LOG.ROWS_PRUNED,
                    ASPECT_PROMOTION_LOG.PRUNED,
                    ASPECT_PROMOTION_LOG.PROMOTED_AT)
                .values(
                    tenant, fieldName,
                    (String) body.getOrDefault("sql_type", "TEXT"),
                    columnAdded, rowsBackfilled, rowsPruned, pruned, promotedAtTs)
                .onConflict(
                    ASPECT_PROMOTION_LOG.TENANT_ID,
                    ASPECT_PROMOTION_LOG.FIELD_NAME,
                    ASPECT_PROMOTION_LOG.PROMOTED_AT)
                .doNothing()
                .execute();
    }

    // ── Operator fast-path queries (RDR-152 bead nexus-l9hd8) ──────────────────

    /**
     * Filter: return source_uris from {@code document_aspects} whose
     * {@code field} column (or {@code extras.key} sub-field) matches
     * {@code predicate} (a SQL LIKE pattern such as {@code "%paxos%"}).
     *
     * <p>Mirrors Python {@code aspect_sql._query_filter} (RDR-089). Uses
     * {@code ILIKE} (case-insensitive LIKE) to match SQLite's default case-insensitive
     * LIKE behaviour for ASCII data. Per-batch IN-list pagination (300 per batch)
     * matches the SQLite fast path for exact result-set parity.
     *
     * <p>For {@code extras.key} fields ({@code field.startsWith("extras.")}):
     * Postgres {@code COALESCE(extras, '{}')::json->>'key' LIKE ?}.
     * For all other fields: {@code field LIKE ?}.
     *
     * <p>RLS enforcement: tenant isolation via {@link TenantScope#withTenant}.
     *
     * @param tenant      tenant scope
     * @param sourceUris  candidate source URIs to evaluate
     * @param field       aspect column or extras.key (e.g. {@code "proposed_method"},
     *                    {@code "experimental_datasets"}, {@code "extras.venue"})
     * @param predicate   SQL LIKE pattern (e.g. {@code "%paxos%"}, {@code "%\"TPC-C\"%"})
     * @return list of source_uris that match the predicate (subset of input)
     */
    public List<String> filterBySourceUris(
            String tenant, List<String> sourceUris, String field, String predicate) {
        if (sourceUris == null || sourceUris.isEmpty()) return List.of();
        List<String> uris = sourceUris.stream().map(NoteUri::canonical).distinct().toList();  // RDR-231
        validateField(field);
        String fieldExpr = fieldExpression(field);

        List<String> result = new ArrayList<>();
        for (int start = 0; start < uris.size(); start += 300) {
            List<String> batch = uris.subList(start, Math.min(start + 300, uris.size()));
            // fieldExpr is validated by fieldExpression() which only emits:
            //   - a bare column name (from ALLOWED_ASPECT_COLUMNS, no injection risk)
            //   - COALESCE(extras,'{}')::json#>>'{...}' (keys validated to [A-Za-z0-9_.]+)
            // ILIKE (case-insensitive) mirrors SQLite's default LIKE behaviour for ASCII.
            Field<String> fExpr = field(fieldExpr, String.class);
            List<String> matched = tenantScope.withTenant(tenant, ctx -> {
                var rows = ctx.select(DOCUMENT_ASPECTS.SOURCE_URI)
                    .from(DOCUMENT_ASPECTS)
                    .where(DOCUMENT_ASPECTS.SOURCE_URI.in(batch)
                        .and(condition("{0} ILIKE {1}", fExpr, inline(predicate))))
                    .fetch();
                List<String> out = new ArrayList<>();
                for (var r : rows) {
                    String v = r.get(DOCUMENT_ASPECTS.SOURCE_URI);
                    if (v != null) out.add(v);
                }
                return out;
            });
            result.addAll(matched);
        }
        return result;
    }

    /**
     * GroupBy: return a map of {@code source_uri → key_value} for each URI
     * whose aspect row exists and has a non-null value for {@code field}.
     *
     * <p>Mirrors Python {@code aspect_sql._query_groupby} (RDR-089). URIs
     * without a matching aspect row are absent from the result map; the
     * Python caller maps absent entries to {@code "unassigned"}.
     *
     * <p>For {@code extras.key}: Postgres {@code COALESCE(extras,'{}')::json->>'key'}.
     *
     * @param tenant      tenant scope
     * @param sourceUris  candidate source URIs
     * @param field       aspect column or extras.key
     * @return map of uri → value string (null values omitted from map)
     */
    public Map<String, String> groupByField(String tenant, List<String> sourceUris, String field) {
        if (sourceUris == null || sourceUris.isEmpty()) return Map.of();
        List<String> uris = sourceUris.stream().map(NoteUri::canonical).distinct().toList();  // RDR-231
        validateField(field);
        String fieldExpr = fieldExpression(field);

        Map<String, String> result = new java.util.LinkedHashMap<>();
        for (int start = 0; start < uris.size(); start += 300) {
            List<String> batch = uris.subList(start, Math.min(start + 300, uris.size()));
            // fieldExpr validated by fieldExpression() — safe to embed in DSL.field()
            Field<String> fExpr = field(fieldExpr, String.class);

            tenantScope.withTenant(tenant, ctx -> {
                var rows = ctx.select(DOCUMENT_ASPECTS.SOURCE_URI, fExpr)
                    .from(DOCUMENT_ASPECTS)
                    .where(DOCUMENT_ASPECTS.SOURCE_URI.in(batch))
                    .fetch();
                for (var r : rows) {
                    String uri = r.get(DOCUMENT_ASPECTS.SOURCE_URI);
                    Object val = r.get(fExpr);
                    if (uri != null && val != null) {
                        result.put(uri, val.toString());
                    }
                }
                return null;
            });
        }
        return result;
    }

    /**
     * ConfidenceAggregate: compute AVG / MIN / MAX confidence across the
     * provided source URIs.
     *
     * <p>Mirrors Python {@code aspect_sql._query_confidence_aggregate} (RDR-089).
     * Uses a single SQL aggregate per batch (more efficient than fetching all
     * confidence values and folding in Java/Python).
     *
     * <p>Supported {@code reducerKind} values: {@code "avg_confidence"},
     * {@code "min_confidence"}, {@code "max_confidence"}. Any other value
     * returns {@code null}.
     *
     * @param tenant      tenant scope
     * @param sourceUris  candidate source URIs
     * @param reducerKind one of avg_confidence / min_confidence / max_confidence
     * @return the aggregate value, or null when no aspect rows exist or
     *         reducerKind is unrecognised
     */
    public Double confidenceAggregate(String tenant, List<String> sourceUris, String reducerKind) {
        return AspectConfidence.aggregate(tenantScope, tenant, sourceUris, reducerKind);
    }

    /**
     * Bare column names allowed as operator query fields.
     *
     * <p>Mirrors Python {@code _ASPECT_COLUMN_TYPES} keys. The {@code "extras"} key itself
     * is excluded because it is only valid as the {@code extras.<key>} form; direct use of
     * the JSON object column is not meaningful as a filter/groupby field.
     *
     * <p>Server-side allowlist: even though Python callers validate field names before
     * posting, the service endpoint is externally reachable (any curl). Without a server-
     * side guard, a POST with {@code "field": "x; DROP TABLE nexus.document_aspects; --"}
     * would be injected directly into the SQL string via {@link #fieldExpression}.
     */
    public static final Set<String> ALLOWED_ASPECT_COLUMNS = Set.of(
        "problem_formulation",
        "proposed_method",
        "experimental_datasets",
        "experimental_baselines",
        "experimental_results",
        "confidence"
    );

    /**
     * Validate that {@code field} is either a known scalar column or an {@code extras.<key>}
     * reference. Throws {@link IllegalArgumentException} (→ HTTP 400) for anything else.
     *
     * <p>This is the server-side allowlist guard (C1 injection fix). Python callers
     * pre-validate via {@code _ASPECT_COLUMN_TYPES}, but the service is a public HTTP
     * endpoint — this guard prevents direct-POST injection.
     */
    public static void validateField(String field) {
        if (field == null || field.isBlank()) {
            throw new IllegalArgumentException("field must not be blank");
        }
        if (field.startsWith("extras.")) {
            String key = field.substring("extras.".length());
            if (key.isBlank()) {
                throw new IllegalArgumentException("extras. field requires a non-empty key");
            }
            // Key may contain dots (nested path) — dots and alphanumerics are allowed.
            // Reject anything that would escape the JSON path (single-quote, semicolon, etc.)
            if (!key.matches("[A-Za-z0-9_.]+")) {
                throw new IllegalArgumentException(
                    "extras key must match [A-Za-z0-9_.]+; got: " + key);
            }
            return;
        }
        if (!ALLOWED_ASPECT_COLUMNS.contains(field)) {
            throw new IllegalArgumentException(
                "field " + field + " is not a known aspect column; "
                + "allowed: " + ALLOWED_ASPECT_COLUMNS + " or extras.<key>");
        }
    }

    /**
     * Build the SQL field expression for a column name or extras.key.
     *
     * <p>For {@code extras.key}: uses Postgres {@code #>>} (path operator) for
     * true JSONPath-equivalent traversal, so {@code extras.a.b} correctly resolves
     * {@code extras → a → b} (mirrors SQLite's {@code json_extract(extras, '$.a.b')}).
     * Single-level keys (e.g. {@code extras.venue}) still work correctly via the
     * path form {@code extras #>> '{venue}'}.
     *
     * <p>COALESCE: when {@code extras} IS NULL the cast to {@code json} would fail;
     * {@code COALESCE(extras,'{}')::json} substitutes an empty object, so the path
     * extraction returns null instead of throwing.
     *
     * <p>For bare column names: returned verbatim after allowlist validation in
     * {@link #validateField}. The allowlist is the injection guard; this method
     * is only called after validateField passes.
     */
    private static String fieldExpression(String field) {
        if (field.startsWith("extras.")) {
            // Split on '.' to build the Postgres array literal {a,b,...}
            // e.g. "extras.venue"   → "{venue}"
            //      "extras.a.b"     → "{a,b}"
            String keyPart = field.substring("extras.".length());
            String[] segments = keyPart.split("\\.");
            StringBuilder sb = new StringBuilder("COALESCE(extras,'{}')::json#>>'{");
            for (int i = 0; i < segments.length; i++) {
                if (i > 0) sb.append(',');
                // Segments were validated by validateField to match [A-Za-z0-9_.]+ so
                // no quoting is needed inside the Postgres array literal.
                sb.append(segments[i]);
            }
            sb.append("}'");
            return sb.toString();
        }
        // Bare column name — allowlist validated by validateField before this call.
        return field;
    }

    // ── Private helpers ────────────────────────────────────────────────────────

    private static Map<String, Object> recordToMap(org.jooq.Record r) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("collection",              r.get(0));
        m.put("source_path",             r.get(1));
        m.put("problem_formulation",     r.get(2));
        m.put("proposed_method",         r.get(3));
        m.put("experimental_datasets",   r.get(4));
        m.put("experimental_baselines",  r.get(5));
        m.put("experimental_results",    r.get(6));
        // nexus-cefa1.4: extras is jsonb now — JSONB.data() renders the raw JSON
        // text on the wire, unchanged shape (a caller-supplied JSON object string,
        // or null when the column is NULL — matching the prior TEXT column's null
        // passthrough exactly).
        Object extrasRaw = r.get(7);
        m.put("extras", extrasRaw instanceof JSONB extrasJ ? extrasJ.data() : extrasRaw);
        m.put("confidence",              r.get(8));
        Object eatRaw = r.get(9);
        m.put("extracted_at", eatRaw instanceof OffsetDateTime
            ? formatTs((OffsetDateTime) eatRaw) : (eatRaw == null ? null : eatRaw.toString()));
        m.put("model_version",           r.get(10));
        m.put("extractor_name",          r.get(11));
        m.put("source_uri",              r.get(12));
        // nexus-cefa1.4: salient_sentences is jsonb now — same JSONB.data() unwrap.
        Object salientRaw = r.get(13);
        m.put("salient_sentences", salientRaw instanceof JSONB salientJ ? salientJ.data() : salientRaw);
        m.put("doc_id",                  r.get(14) == null ? "" : r.get(14).toString());
        return m;
    }

    /**
     * Converts a doc_id string to null when blank or empty.
     * Required after nexus-b7v6i: the document_aspects doc_id column is nullable
     * with a real FK to catalog_documents.
     * An empty string '' would fail the FK (no catalog doc with tumbler='').
     */
    private static String nullIfBlank(String s) {
        return (s == null || s.isBlank()) ? null : s;
    }

    /**
     * Non-null empty: returns "" if null. hygiene-001 (nexus-tk070.p6a
     * follow-on) — mirrors CatalogRepository's identical helper, used to
     * guard NOT NULL text columns (document_aspects.source_uri) against a
     * caller that omits the field.
     */
    private static String nne(String v) {
        return v != null ? v : "";
    }

    private static Map<String, Object> highlightToMap(org.jooq.Record r) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("doc_id",       r.get(0));
        m.put("source_uri",   r.get(1) == null ? "" : r.get(1).toString());
        m.put("collection",   r.get(2) == null ? "" : r.get(2).toString());
        m.put("highlights_md",r.get(3) == null ? "" : r.get(3).toString());
        m.put("mentions_md",  r.get(4) == null ? "" : r.get(4).toString());
        Object iRaw = r.get(5);
        m.put("ingested_at", iRaw instanceof OffsetDateTime
            ? formatTs((OffsetDateTime) iRaw) : (iRaw == null ? "" : iRaw.toString()));
        return m;
    }
}
