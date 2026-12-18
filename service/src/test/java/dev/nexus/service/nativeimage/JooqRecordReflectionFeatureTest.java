// owner: engine
// guards: nexus-i9o37.3; service/src/main/java/dev/nexus/service/nativeimage
// class: U
package dev.nexus.service.nativeimage;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * Structural guard for {@link JooqRecordReflectionFeature}.
 *
 * <p>This is a GUARD, not proof of the fix. The bug it defends against —
 * jOOQ {@code INSERT … RETURNING} hitting {@code MissingReflectionRegistrationError}
 * on an unregistered generated record constructor — manifests ONLY in the GraalVM
 * native image; on the JVM reflection always succeeds, so no JVM test can reproduce
 * it or prove the native fix. The real gate is the {@code -Pnative} build plus the
 * {@code tests/e2e/migration-rehearsal/run.sh --fullstack} run reaching
 * {@code document_aspects > 0} (nexus-i9o37.3).
 *
 * <p>What this test DOES catch cheaply: a Feature that silently enumerates nothing
 * (vacuous registration) or schema-model drift where {@code Nexus.NEXUS.getTables()}
 * stops returning some generated tables. It exercises the Feature's OWN discovery
 * path ({@link JooqRecordReflectionFeature#recordTypes()}) rather than a parallel
 * re-derivation, so passing means the exact set the Feature registers is the full set.
 */
class JooqRecordReflectionFeatureTest {

    /**
     * Generated record count across BOTH generated schemas: dev.nexus.service.jooq.nexus
     * (nexus schema, T2 stores) and dev.nexus.service.jooq.t1 (t1 schema, T1 scratch).
     *
     * <p>50 -&gt; 51 (bead nexus-melvx, RDR-178 Gap 5): added {@code MigrationJobsRecord}
     * for the new {@code nexus.migration_jobs} table (async ingest-cloud job tracking).
     *
     * <p>51 -&gt; 52 (bead nexus-opr9m): the Feature only ever enumerated
     * {@code Nexus.NEXUS.getTables()} — the {@code t1} schema (a SEPARATE generated
     * schema, nexus-gmiaf.13) was never registered, so {@code ScratchRecord}'s
     * constructor was unreachable via reflection in the native image. Every
     * {@code selectFrom(SCRATCH)} read (get/search/list) hit
     * {@code MissingReflectionRegistrationError} -&gt; HTTP 500 in the deployed cloud
     * native-image binary; writes (plain {@code INSERT...execute()}, no
     * record-materialization) were unaffected, matching the observed 100%
     * get/search failure vs 0% put failure.
     */
    // 52 -> 53: RDR-182 nexus-ng2sy added nexus.claude_assisted_remediation_consents
    // 53 -> 54: nexus-24p05 added nexus.retention_markers (verify-fill watermark
    // rollback detector)
    // (the service-mode consent-audit table), so jOOQ codegen emits one more record
    // type. The feature enumerates via the schema model, so the new record is already
    // registered for native-image reflection; this guard is the deliberate count bump.
    // 54 -> 56: RDR-186 nexus-146xx.3/.10 added nexus.chash_remap (wire re-id map,
    // raw-fact substrate) and nexus.ladder_completions (upgrade-ladder bookkeeping).
    // 56 -> 57: nexus-146xx.5 added nexus.remap_membership(text,text) — jOOQ
    // generates a record type for the table-valued function's RETURNS TABLE shape.
    // 57 -> 60: nexus-146xx.16 added the engine-hosted streaming-PDF buffer
    // (nexus.pdf_pipeline, nexus.pdf_pages, nexus.pdf_chunks).
    // 60 -> 61: RDR-180 (nexus-jxizy.2) added nexus.chash_alias (the legacy-id
    // resolution map for the bytea-chash rekey).
    // 61 -> 60: RDR-187 (nexus-piwya.9) DROPPED nexus.chash_index — the router
    // remnant of the split-store architecture; its generated record left with
    // the table (codegen derives from the changelog-booted schema).
    // 60 -> 61: nexus-jqvzk added nexus.gc_audit (the engine-side audit record
    // for destructive T3 operations, catalog-018-gc-audit.xml). The Feature
    // enumerates via the schema model, so GcAuditRecord is registered for
    // native-image reflection by construction — this is the deliberate bump.
    // It matters: recordGcAudit uses INSERT ... RETURNING, which is exactly the
    // shape that hit MissingReflectionRegistrationError in the native image.
    // 61 -> 63: nexus-5xn3k.1 added nexus.manifest_verify(text) and
    // nexus.manifest_verify_all() (catalog-020-index-run-fence.xml) — both
    // RETURNS TABLE, and jOOQ generates a Record type per table-returning
    // function. The fence COLUMNS on catalog_documents change no record
    // count; the two function-return records are the whole delta. This is
    // the deliberate bump the assertion message demands.
    // 63 -> 64: RDR-180 (nexus-du2dw) added nexus.chash_conformance_report(int)
    // (rdr180-021-chash-conformance-report.xml) — RETURNS TABLE, so jOOQ
    // generates one more Record type (ChashConformanceReportRecord). The
    // Feature enumerates via the schema model, so it is already registered
    // for native-image reflection by construction — this is the deliberate
    // bump the assertion message demands.
    // 64 -> 67: nexus-lns3o (engine half, taxonomy-006-assign-from-chashes.xml)
    // added nexus.assign_from_chashes_384/768/1024(text, text[], boolean) —
    // three per-dim RETURNS TABLE functions (server-side compute-and-persist
    // taxonomy assignment from just-upserted chashes), one generated Record
    // type each. This is the deliberate bump the assertion message demands.
    // 67 -> 69: RDR-191 Phase 1 (catalog-023-quarantine-functions.xml) added
    // nexus.gc_quarantine_orphans(...) and nexus.gc_expire_quarantine(...) —
    // both RETURNS TABLE, one generated Record type each
    // (GcQuarantineOrphansRecord, GcExpireQuarantineRecord). The third new
    // function, nexus.gc_restore_rereferenced(...), RETURNS bigint (a
    // scalar routine, not a table function) and generates NO Record type —
    // it is the reason this bump is +2, not +3. This is the deliberate
    // bump the assertion message demands.
    // 69 -> 65: RDR-191 repoint batch (nexus-o8dil.18/.48, the
    // vectors-004-unify-chunks.xml + taxonomy-007-unify-centroids.xml
    // changeset pair) collapsed SIX per-dim tables — chunks_384/768/1024
    // and taxonomy_centroids_384/768/1024 — into TWO unified tables,
    // nexus.chunks and nexus.taxonomy_centroids. jOOQ generates one Record
    // type per table, so this is -6 record types for the retired shards
    // +2 for their unified replacements = a net -4. This is the
    // deliberate bump (downward, for once) the assertion message demands.
    // 65 -> 63: RDR-191 Phase 6 (nexus-o8dil.33, catalog-030-retire-manifest-
    // verify.xml) DROPPED nexus.manifest_orphans(int) and
    // nexus.manifest_verify_all() — both RETURNS TABLE, one generated Record
    // type each (-2). nexus.manifest_backfill(), also dropped by the same
    // changeset, RETURNS bigint (a scalar routine, no Record type, same
    // shape as gc_restore_rereferenced above) — no further delta.
    // nexus.manifest_verify(text) is DELIBERATELY KEPT (completeIndexRun
    // depends on it), so its Record type is unaffected.
    // 63 -> 62: nexus-lgdel.l1 (legacy-001-drop-chash-alias.xml) DROPPED
    // nexus.chash_alias — a plain table, one generated Record type (-1).
    // nexus.chash_old_bytes(text), also dropped by the same changelog,
    // RETURNS bytea (a scalar routine, no Record type, same shape as
    // gc_restore_rereferenced above) — no further delta. The layered
    // CREATE OR REPLACE on nexus.remap_membership(text,text) (that
    // changelog's own changeset 4) changed its body only, not its
    // RETURNS TABLE signature — its Record type was unaffected THEN.
    // 62 -> 61: nexus-lgdel.l2 (legacy-002-drop-remap-membership.xml)
    // DROPPED nexus.remap_membership(text,text) outright — the orphaned
    // GET /v1/remap/membership read surface had zero production callers.
    // RETURNS TABLE, one generated Record type (-1).
    // 61 -> 62: RDR-194 critical fix round (2026-08-17, critic Sig-2 /
    // bead nexus-i3k3e's Sig-2 finding, taxonomy-011-8) — nexus.diag_
    // chash_conformance becomes a Liquibase-OWNED CREATE OR REPLACE VIEW
    // for the first time (previously created only out-of-band by the
    // superuser pg_provision path, never visible to a jOOQ codegen run
    // that boots the schema purely from the changelog). jOOQ generates
    // one Record type per VIEW just as it does per TABLE, so this
    // changeset existing at all is +1 (DiagChashConformanceRecord),
    // regardless of the view's own column set never having changed.
    // This is the deliberate bump the assertion message demands.
    // 62 -> 65: RDR-156 P5.2 (bead nexus-70r3c.18,
    // vectors-007-hybrid-search-functions.xml) added
    // nexus.hybrid_search_384/768/1024 — three new RETURNS TABLE
    // functions (server-side RRF-fusion search), one generated Record
    // type each (HybridSearch_384Record/HybridSearch_768Record/
    // HybridSearch_1024Record), +3.
    // 65 -> 64: nexus-tk070.p5b (RDR-194 D4, reworked 2026-08-20,
    // migration-002-tenant-pk.xml) DROPPED nexus.migration_jobs — dead
    // table (MigrationHandler.java / MigrationJobRepository.java deleted
    // at 7bcf29c67, zero producers/consumers, Sam disposition
    // 2026-08-20). Plain table, one generated Record type (-1) —
    // MigrationJobsRecord (added at the 50 -> 51 bump above) leaves with
    // it. Same shape as nexus-lgdel.l1's chash_alias drop (63 -> 62,
    // above).
    // 64 -> 65: nexus-nyry9.9 (RDR-196 .p1c, telemetry-007-nx-answer-steps.xml)
    // added nexus.nx_answer_steps — a plain table (per-step cost/quality
    // telemetry, child of nx_answer_runs), one generated Record type (+1),
    // NxAnswerStepsRecord. This is the deliberate bump the assertion message
    // demands.
    // 65 -> 68: RDR-156 Decision 5 (bead nexus-ubnwk,
    // vectors-008-aspect-scoped.xml) added nexus.search_aspect_scoped_
    // 384/768/1024 — three new RETURNS TABLE functions (the fourth
    // combined-query shape: vector rank + document_aspects predicate),
    // one generated Record type each (SearchAspectScoped_384Record/
    // SearchAspectScoped_768Record/SearchAspectScoped_1024Record), +3.
    // aspects-004-doc-id-backfill.xml (same bead) is DATA-only DML, no
    // new relation, no further delta.
    // 68 -> 81: nexus-zrcj7 (no SQL strings in Java) retired the search
    // paths and BackendReaper onto schema functions: vectors-009
    // nexus.plain_search_384/768/1024 (+3), vectors-011
    // nexus.text_gate_probe_384/768/1024 (SETOF bytea, +3),
    // nexus.text_gated_search_hnsw_first_384/768/1024 (+3),
    // nexus.text_gated_search_by_chash_384/768/1024 (+3), and
    // backend-reaper-001 nexus.terminate_own_backends (RETURNS TABLE, +1).
    // catalog-035 nexus.catalog_fts_match is a scalar boolean function:
    // no Record type, no delta.
    // 81 -> 84: nexus-zrcj7 step 4 added vectors-013-taxonomy-ann-query.xml,
    // nexus.taxonomy_ann_query_384/768/1024, three RETURNS TABLE functions
    // retiring TaxonomyCentroidRepository#annQuery's raw SQL (same shape as
    // plain_search_<dim>), one generated Record type each, +3.
    // 84 -> 87: three telemetry tables landed 2026-09-05, one generated Record
    // type each: nexus.index_failures (telemetry-009, nexus-nukn3),
    // nexus.capability_census (telemetry-010) and nexus.routing_events
    // (telemetry-011, both nexus-gjv9b). telemetry-012 only added a column.
    // 87 -> 88: nexus.install_pings (telemetry-014, nexus-h5olw), the
    // anonymous install-ping table, one generated Record type.
    // 88 -> 90: RDR-204 Phase 1 item 1 (bead nexus-ft04v.2,
    // catalog-036-embedding-profile.xml) added nexus.embedding_models and
    // nexus.embedding_profile — both plain tables, one generated Record
    // type each (EmbeddingModelsRecord, EmbeddingProfileRecord). The new
    // dimension/lifecycle_state columns on the pre-existing
    // nexus.catalog_collections table are a column-count change only, no
    // new Record type (same shape as telemetry-012's column-only bump
    // above). This is the deliberate bump the assertion message demands.
    // 90 -> 92: nexus-c0g6e fix round (GH #1529), taxonomy-016-doc-count-
    // drift-functions.xml added two RETURNS TABLE functions —
    // nexus.topics_doc_count_drift (the batched doc_count-vs-real-count
    // read) and nexus.topics_recount_doc_count (its apply/dry-run twin) —
    // each a generated Record type (TopicsDocCountDriftRecord,
    // TopicsRecountDocCountRecord), same shape as the taxonomy_ann_query
    // / plain_search RETURNS TABLE functions above, +2.
    // 92 -> 95: RDR-205 Phase 1 (nexus-em75s.2), tuples-001-baseline.xml
    // added three tables — nexus.tuples, nexus.tuple_claim_log,
    // nexus.tuple_tenants — each a generated Record type, +3.
    // 95 -> 96: RDR-207 Phase 1 (nexus-l3yuc.1), memory-004-quarantine-and-
    // rollup.xml added nexus.memory_summaries, one generated Record type
    // (MemorySummariesRecord). The two stamp columns on the pre-existing
    // nexus.memory table are a column-count change only, no new Record type.
    // 96 -> 97: nexus-a6mon, catalog-037-gc-quarantine-orphans-bounded.xml
    // added ONE RETURNS TABLE function, nexus.gc_quarantine_orphans_bounded
    // (the bounded quarantine sweep beside the unbounded one), one generated
    // Record type (GcQuarantineOrphansBoundedRecord) -- same shape as the
    // taxonomy-016 RETURNS TABLE functions above, +1. The pre-existing
    // gc_quarantine_orphans is untouched, so this is the whole delta.
    // 97 -> 98: nexus-q82tk (RDR-213 boards half), tuples-007-deliveries.xml
    // added ONE table, nexus.tuple_deliveries (the per-subscriber board
    // announce stamp), one generated Record type (TupleDeliveriesRecord).
    // No function, no column change elsewhere, so this is the whole delta.
    // 98 -> 101: nexus-iygza (indexing-brittleness P0.1),
    // taxonomy-019-unassigned-chashes.xml added THREE RETURNS TABLE
    // functions, nexus.taxonomy_unassigned_chashes_384/768/1024, three
    // generated Record types (TaxonomyUnassignedChashes_384/768/1024Record)
    // -- same shape as the taxonomy_ann_query_<dim> RETURNS TABLE functions
    // above, +3. nexus-f3yxx's sibling taxonomy-018-assign-cross-lateral-
    // hnsw.xml is CREATE OR REPLACE on the pre-existing
    // assign_from_chashes_<dim> functions (same signature, same Record
    // types), contributing zero to this delta.
    // 101 -> 104: nexus-v4pj4 (round-2 review decision), taxonomy-021-
    // cross-preview.xml added THREE RETURNS TABLE functions, nexus.
    // cross_preview_384/768/1024, three generated Record types
    // (CrossPreview_384/768/1024Record) -- same shape as the
    // taxonomy_unassigned_chashes_<dim> RETURNS TABLE functions above, +3.
    // taxonomy-020-pin-cross-lateral-hnsw-plan.xml (cherry-picked from
    // feature/nexus-swam7-pin-cross-hnsw ahead of this bead) is likewise
    // CREATE OR REPLACE on the pre-existing assign_from_chashes_<dim>
    // functions, contributing zero.
    // 104 -> 105: nexus-wbfpw.9, vectors-018-chunk-live-owners-function.xml
    // added nexus.chunk_live_owners, a RETURNS TABLE(doc_id text) function,
    // one generated Record type (ChunkLiveOwnersRecord), +1.
    // 105 -> 106: nexus-e8h5x, catalog-042-gc-restore-rereferenced-bounded.xml
    // added nexus.gc_restore_rereferenced_bounded, a RETURNS TABLE(restored,
    // remaining) function, one generated Record type
    // (GcRestoreRereferencedBoundedRecord), +1.
    // 106 -> 106: nexus-l46pu (follow-up to nexus-kk4ut), catalog-040-
    // collection-aspects-enabled.xml added the aspects_enabled column to
    // the pre-existing nexus.catalog_collections table -- a column-count
    // change only, no new Record type (same shape as telemetry-012's and
    // memory-004's column-only bumps above). No delta.
    // 106 -> 107: nexus-wbfpw.15, vectors-021-chunk-is-reapable-function.xml
    // added nexus.chunk_is_reapable, a RETURNS TABLE(reapable boolean)
    // function, one generated Record type (ChunkIsReapableRecord), +1.
    // 107 -> 108: nexus-wbfpw.15 (Sam's option b, 2026-10-01), the same file
    // also added nexus.chunk_orphaned_at, the side table the orphaning
    // triggers write, one generated Record type (ChunkOrphanedAtRecord), +1.
    // 108 -> 109: nexus-2x9xa, vectors-024-reaper-quarantine-chunks.xml
    // added nexus.reaper_quarantine_chunks, a RETURNS TABLE(moved,
    // reapable_count, total_count, refused, remaining) function, one
    // generated Record type (ReaperQuarantineChunksRecord), +1.
    // 109 -> 110: nexus-2x9xa (round 3), vectors-024-reaper-quarantine-chunks.xml
    // (vectors-024-2) added nexus.reaper_expire_quarantine, a RETURNS TABLE(
    // expired, refused, protected_count) function, one generated Record type
    // (ReaperExpireQuarantineRecord), +1.
    // 110 -> 111: nexus-2x9xa, vectors-025-quarantine-restore-chunks.xml
    // added nexus.quarantine_restore_chunks, a RETURNS TABLE(r_chash,
    // r_outcome, r_audit_id, r_no_manifest, r_reapable_after, r_reattach,
    // r_attached, r_owner, r_owner_title, r_position, r_chunk_title,
    // r_reason, r_owner_rows, r_owner_chunks) function, one generated Record
    // type (QuarantineRestoreChunksRecord), +1. Rounds 2 and 3
    // (nexus-wbfpw.49) widened that record's columns and added
    // nexus.quarantine_reattach_plan, which RETURNS jsonb (a scalar, no
    // Record type): no further delta from it.
    // 111 -> 112: nexus-wbfpw.52, vectors-027-gc-quarantine-orphans-floored.xml
    // added nexus.gc_quarantine_orphans_floored, a RETURNS TABLE(moved,
    // sample, remaining, refused, reapable_count, total_count) function, one
    // generated Record type (GcQuarantineOrphansFlooredRecord), +1.
    // 112 -> 113: nexus-wbfpw.75, vectors-028-reaper-expire-client-quarantine.xml
    // added nexus.reaper_expire_client_quarantine, a RETURNS TABLE(expired,
    // protected_count) function, one generated Record type
    // (ReaperExpireClientQuarantineRecord), +1.
    // 113 -> 114: nexus-yye8l.1 (RDR-222 Phase 1), vectors-033-request-ledger.xml
    // added the table nexus.request_ledger, one generated Record type
    // (RequestLedgerRecord), +1.
    // 114 -> 115: nexus-1579m (RDR-222 Amendment A1), vectors-035-gc-expire-quarantine-bounded.xml
    // added nexus.gc_expire_quarantine_bounded, a RETURNS TABLE(expired, refused,
    // more, floor_refused) function, one generated Record type
    // (GcExpireQuarantineBoundedRecord), +1.
    // 115 -> 117: nexus-f98bg (RDR-210 P6.2), vectors-037-reembed-jobs.xml added the tables
    // nexus.reembed_jobs and nexus.reembed_job_moves, two generated Record types
    // (ReembedJobsRecord, ReembedJobMovesRecord), +2.
    // 117 -> 120: nexus-p89h4 and nexus-6pfgb.25 (RDR-236 Phase 3), vectors-041-manifest-search.xml added
    // nexus.manifest_search_384/768/1024, three RETURNS TABLE functions (the plain, text-gated and chash-set
    // rankings with an EXISTS on the catalog manifest), one generated Record type each
    // (ManifestSearch_384Record/ManifestSearch_768Record/ManifestSearch_1024Record), +3.
    // 120 -> 123: nexus-jypmj (RDR-232 chash_allow), vectors-042-text-gated-search-allowed.xml added
    // nexus.text_gated_search_allowed_384/768/1024, three RETURNS TABLE functions, three generated
    // Record types (TextGatedSearchAllowed384Record, ...768Record, ...1024Record), +3.
    // 123 -> 124: nexus-yye8l.21 (RDR-222 ledger retention), vectors-046-request-ledger-tenants.xml added the
    // table nexus.request_ledger_tenants, one generated Record type (RequestLedgerTenantsRecord), +1.
    // 124 -> 125: nexus-mtheb.4, telemetry-018-agent-dispatches.xml added the table nexus.agent_dispatches (one row
    // per agent dispatch with its T1 put count), one generated Record type (AgentDispatchesRecord), +1.
    // 125 -> 126: nexus-8ptg4, vectors-047-manifest-qualifying-hits.xml added nexus.manifest_qualifying_hits, a RETURNS
    // TABLE function, one generated Record type (ManifestQualifyingHitsRecord), +1.
    // 126 -> 127: nexus-u9dc5, vectors-051-route-c-manifest-keys.xml added nexus.manifest_admits_chunk, a RETURNS TABLE
    // function (a one-row SQL function, so that it inlines), one generated Record type (ManifestAdmitsChunkRecord), +1.
    // 127 -> 129: nexus-rfvyy.6.3 (RDR-243), catalog-047-document-sensitivity.xml added the table
    // nexus.catalog_sensitivity_changes (CatalogSensitivityChangesRecord) and nexus.chunk_sensitive_many, a RETURNS TABLE
    // function (ChunkSensitiveManyRecord); the scalar nexus.chunk_sensitive returns boolean and generates no Record, +2.
    // 129 -> 128: nexus-hbnml, aspects-005-2 dropped nexus.aspect_extraction_queue, so AspectExtractionQueueRecord is no longer generated, -1.
    // (aspects-005-1's counting helper returns a scalar and is dropped by 005-2 on a fresh walk, so it adds no Record type.)
    // 128 -> 129: nexus-4lnn1.1.2 (RDR-230 P1.2a), vectors-054-canary-query-ring.xml added the table
    // nexus.canary_query_ring (CanaryQueryRingRecord) and nexus.canary_query_ring_upsert, which RETURNS integer
    // (a scalar, no Record type), +1.
    // 129 -> 131: nexus-u5m5g.3 (RDR-193 Part A1), catalog-048-reconcile.xml added the tables nexus.catalog_reconcile_runs
    // (CatalogReconcileRunsRecord) and nexus.catalog_reconcile_rows (CatalogReconcileRowsRecord); the commit function
    // returns jsonb and the reap returns integer (scalars, no Record type), +2.
    // 131 -> 132: nexus-u5m5g.4 (RDR-193 Step 3), catalog-048-5 added nexus.catalog_links_upsert_many, a RETURNS TABLE
    // function (CatalogLinksUpsertManyRecord); catalog_link_endpoint returns text and catalog_link_same_content jsonb
    // (scalars, no Record type), +1.
    // 132 -> 131: nexus-6pfgb.42, telemetry-019-1 dropped nexus.frecency, so FrecencyRecord is no longer generated, -1.
    // 131 -> 134: nexus-bbtc2, vectors-060-text-gate-probe-by-collection.xml added nexus.text_gate_probe_by_collection_384/768/1024,
    // three RETURNS TABLE functions, three generated Record types (TextGateProbeByCollection384Record, ...768Record,
    // ...1024Record), +3.
    // 134 -> 135: nexus-f3yqd.2.12 (RDR-246 Step 4), datamoves-001-registry.xml added the table nexus.data_moves, one generated
    // Record type (DataMovesRecord), +1.
    // 135 -> 138: nexus-7fku2.1.1 (RDR-134 Step 1), vectors-062-topic-set-search.xml added nexus.search_topic_set_384/768/1024,
    // three RETURNS TABLE functions, three generated Record types (SearchTopicSet384Record, ...768Record, ...1024Record), +3.
    // 138 -> 141: nexus-7fku2.1.2 (RDR-134 Step 2), taxonomy-022-coverage-counts.xml added nexus.taxonomy_coverage_counts_384/768/1024,
    // three RETURNS TABLE functions, three generated Record types (TaxonomyCoverageCounts384Record, ...768Record, ...1024Record), +3.
    // 141 -> 148: nexus-hczdo.1.1 (RDR-253 Step 1), identity-001-records.xml added the tables nexus.identity_counters, identity_records,
    // identity_aliases, identity_bindings, identity_sessions, identity_memberships and identity_work, one generated record type each.
    // 148 -> 149: nexus-hczdo.1.2 (RDR-253 Step 2), service-tokens-007-identity-tokens.xml added the table nexus.identity_tokens,
    // one generated record type (IdentityTokensRecord), +1. memory-006-identity-stamp.xml added a column, no record type.
    // 149 -> 150: nexus-igea9.5 (RDR-252 Step 1), group-001-records.xml added the table nexus.group_records, one generated
    // record type (GroupRecordsRecord), +1.
    // 150 -> 151: nexus-p2m1x.22 (RDR-229 P3.4), vectors-080-rdr229-gate-latch.xml added the table nexus.rdr229_gate_latch, one generated
    // record type (Rdr229GateLatchRecord), +1.
    // 151 -> 189: nexus-p2m1x.24 (RDR-229 P3.5b), vectors-077 adds 38 id twins (<name>_by_id: 37 search functions, no hybrid_search
    // twin as it has no engine caller, and chunk_live_owners_by_id), each RETURNS TABLE or SETOF bytea, one generated record type each, +38.
    // 189 -> 190: nexus-p2m1x.35 (RDR-229 P4.1 Phase B), vectors-093-rdr229-p41-arming.xml added the table nexus.irreversible_move_arms, one generated
    // record type (IrreversibleMoveArmsRecord), +1.
    // 190 -> 191: shakedown-880-c, vectors-097-chunk-pending-sweep.xml added the table nexus.chunk_pending_sweep, one generated record type
    // (ChunkPendingSweepRecord), +1.
    // 191 -> 192: nexus-w47y6.14, vectors-098-rdr270-pci-leaf-required-set.xml added the table nexus.pci_leaf_required_set, one generated record type
    private static final int EXPECTED_RECORD_TYPES = 192;

    @Test
    void enumeratesEveryGeneratedRecordTypeViaTheSchemaModel() {
        List<Class<?>> records = JooqRecordReflectionFeature.recordTypes();

        assertEquals(
                EXPECTED_RECORD_TYPES,
                records.size(),
                "Feature must enumerate every jOOQ generated record type via the schema "
                        + "model (both the nexus and t1 schemas); a different count means a "
                        + "schema grew/shrank (update this guard deliberately) or the discovery "
                        + "path went vacuous");

        assertTrue(
                records.stream()
                        .allMatch(c -> c.getName()
                                .startsWith("dev.nexus.service.jooq.nexus.tables.records.")
                                || c.getName()
                                        .startsWith("dev.nexus.service.jooq.t1.tables.records.")),
                "every enumerated type must be a generated record class from the nexus or t1 schema");

        assertTrue(
                records.stream()
                        .anyMatch(c -> c.getName().equals(
                                "dev.nexus.service.jooq.t1.tables.records.ScratchRecord")),
                "the t1 schema's ScratchRecord must be registered — this is the nexus-opr9m regression guard");
    }
}
