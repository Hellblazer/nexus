---
title: "RDR-236 post-mortem: chunk row metadata normalization"
id: RDR-236
type: Architecture
status: closed
priority: high
author: Sam
reviewed-by: self
created: 2026-10-26
accepted_date: 2026-10-27
closed_date: 2026-12-02
close_reason: partial
related_issues: [nexus-6pfgb, nexus-x54wv, nexus-tko2w, nexus-u9dc5, nexus-3ajpd, nexus-j67ix, nexus-p89h4]
related_rdrs: [RDR-108, RDR-180, RDR-192, RDR-222, RDR-223, RDR-231, RDR-232]
related_tests: []
---

# RDR-236 post-mortem: chunk row metadata normalization

## What the RDR set out to do

A chunk is one row of embedded text in the T3 table `nexus.chunks`. Its
identity is its chash, the SHA-256 of its text. Two documents in one
collection that contain the same passage share one row. The row also
carried document-level fields (title, tags, bibliographic data, extraction
provenance, TTL, indexing time) and the section label and line span of one
position in one file. Under sharing, each of those fields held whichever
document wrote last. The RDR moved document fields to the catalog and
position fields to the manifest, and had the engine refuse chunk writes that
carry any key a chunk row does not keep. Phase 4 Step 2 was the refusal. It
had three parts: 2a, the check in log mode; 2b, a two-week read of what the
log would have refused; 2c, enforcement in a paired client and engine cut.
Phase 4 Step 3 then swept existing rows and added database CHECK constraints
behind the allow-list.

## Implementation status

Partial. Sam closed the RDR partial on 2026-12-02 (T2
`nexus/sam-ruling-bead-grooming-2026-12-02`, item 4). Beads nexus-6pfgb.43,
.44 and nexus-xinil were closed by that ruling. For .43 and .44 the close
reason "closed unbuilt" holds only for the live constraint steps; their code
shipped.

Shipped, by what the sources show:

- Phases 0 to 3 are most of the epic's closed children. Not re-audited
  here.
- Step 1, clients send chunk keys only (nexus-6pfgb.65). The code is in
  commits b191044799 and 33177227bc, first in client v8.0.0. The docs commit
  48847ec23e records the wording.
- Step 2a, the allow-list check in log mode (nexus-6pfgb.66, commit
  cde9158288). The first engine tag that contains it is engine-service-v0.1.186,
  and the first client tag is v8.1.0. The bead records it live in cloud through
  engine-service-v0.1.191 on 2026-11-14.
- Step 2b, the would-refuse read. It ran from 2026-11-14 15:34Z to
  2026-11-28. The bead records Sam's acceptance of the logs (T2
  `nexus/sam-ruling-rdr236-2b-gap-2026-11-28`).
- Step 3, the sweep. Commit 47f507f4e4 (nexus-6pfgb.43, slices A and B) added
  the per-tenant retire-keys sweep route, the table-wide add-constraint and
  validate-constraint routes (POST /v1/admin/chunk-keys/add-constraints and
  validate-constraints), and `nx t3 retire-keys`. First engine tag:
  engine-service-v0.1.178. The client upgrade-ladder rung `retire-keys-sweep` and
  the `nx t3 retire-keys` verb shipped in client v8.4.0 (commit 4bbd400221).
  The sweep ran on both live tenants on 2026-11-08, after dry runs and Sam's
  per-tenant accepts. Tenant nexus: job 5df301cb-319b-4ec6-80ff-fefbdf4e8f6a,
  520,222 of 520,222 rows. Tenant gate-xr789: job
  6b4576d3-b63d-4766-8d25-9e55420fb223, 116,490 of 116,490 rows. The sweep's
  background job mode is recorded in the CHANGELOG entry for nexus-v75nw.
- .42, the chunk_index equals position check, shipped as operator routes. The
  frecency table was retired in engine-service-v0.1.192.
- .44, the catalog_documents TTL CHECK, shipped as engine operator routes
  (census, add, validate) in commits b2192da414, 4777e7d874 and 6f793bad09,
  first in engine-service-v0.1.182. The runbook is
  `docs/operations/catalog-ttl-check.md`.

Not run:

- The 2c enforcement flip. The enforce mode is in engine-service-v0.1.205
  (commit abdbfc579a, first client tag v8.5.10). The default is log-only, and
  enforce is opt-in. The flip was not done in production.
- The live constraint steps of .43: the NOT VALID add of the chunk CHECKs
  (allow-list, chunk_text_hash, the two uncensused equalities, quarantine) and
  their VALIDATE on the live tenants. They waited on 2c. Sam parked .43 on
  2026-11-30.
- The live steps of .44: the NOT VALID add of the catalog_documents CHECK and
  its VALIDATE. They waited on 2c, and Sam parked .44 on 2026-11-30.
- nexus-xinil, a column-predicate form of manifest search. It has no commits.
  It was blocked on .43 and was not started.
- The deletion of `catalog_ttl_stale`. Grant 3 (2026-11-28) moved it to Step 3,
  after the sweep.

## Why 2c stopped at log-only

Enforcement would have made an old client's chunk write fail with HTTP 422
for any retired key. That is a not-additive change, so the client release and
engine release had to ship together. Before the flip, the question was whether
any client still sent retired keys in production.

The 2b read found none in the cloud. The log search of 2026-11-14 to
2026-11-28 matched zero `chunk_metadata_key_would_refuse` lines (T2
`nexus/rdr236-2b-would-refuse-read`). The read could not show that the check
had seen writes. The access log could not count chunks, and it showed about
6,500 manifest writes with no way to tell how many carried chunks. Wren's
database count (2026-11-28, read-only, tenant nexus only) gave a lower bound:
55,098 new chunk rows since 2026-11-14, outside the bypass collections. That
count is the non-vacuity evidence. A cloud import could not have loaded into
nexus, because the import refuses a non-empty tenant. Wren's verdict on the
read recommended 2c as GO (same T2 record, 2026-11-28 16:45Z section).

Two limits remain on the record. Counters on the fourteen engine processes
that restarted before the last one were not read, so their zero is an
inference from zero log lines. The inference holds only if no log line was
lost between engine and CloudWatch. The record calls this a gap for Sam to
accept or to restart the window. Sam's 2026-11-30 ruling says only "lets keep
it logging only". The ruling gives no reason, and this post-mortem does not
supply one.

Production is log-only. The default became log-only in engine-service-v0.1.205,
with the enforce mode of commit abdbfc579a. The client CHANGELOG entry for
8.5.10 (2026-11-29) says "Step 2c ships log-only everywhere." Conexus
commit 2d8821a (2026-11-30) makes the STEP-6 gate assert log-only through
`chunk_key_mode_check`. Production runs engine-service-v0.1.207 since
2026-12-01, and that deploy's STEP-6 run read `want=log-only got=log-only`
(T2 `conexus/engine-0.1.207-step6-2026-12-01`).

## What diverged

**The engine had no write-path check to put in log mode.** The 2026-11-08
finding, recorded on .66, was that `ChunkMetadataKeys` was read only by
`ChunkKeyPlan`. The plan treated 2a as an addition to an existing check.
Drift: under-specified architecture.

**The two-week read was not designed to show it had looked.** Zero lines
proves nothing if the counters were lost on restart or a limiter dropped
writers. The log limiter could miss writers past 10,000 keys, so an overflow
counter was added (`chunk_metadata_key_log_overflow_total`). A harvest and
coverage procedure was written into T2 after the 2a critique. Drift: missing
failure mode, and missing Day 2 operation.

**The read could not measure what it was meant to measure.** The access log
could not count chunk writes, so 2b could not show that writers existed. The
database count was added on 2026-11-28, after the read window had closed.
Drift: unvalidated assumption.

**`/v1/status` is not tenant-scoped.** The first design put per-key and
per-client strings from one tenant into a response every caller sees. Those
views were removed (commit c51d56fd60), and only totals and counts by route
and key class remain. Drift: missing cross-cutting concern.

**Test fixtures seed legacy-keyed rows on purpose.** Enforce would refuse
them. The 2026-11-09 note on .66 lists the test files that needed exemption,
and commit 41f575f8ab moved their seeding. Drift: scope underestimation.

**Everything after 2c waited on the mode switch.** The table CHECKs, the
`ttl_days` CHECK, the stale-guard deletion and the manifest search form all
depended on 2c. Once 2c stopped at log-only, nothing in the plan added a
database guard. Drift: deferred critical constraint.

**The sweep ran before Steps 1 and 2.** Phase 4 orders Step 3 after Step 1
(clients stop sending retired keys) and Step 2 (the allow-list check). The
sweep ran on 2026-11-08 with neither landed, on the accepted counts of the
dry runs. Two consequences followed. First, the accepted `generated_nulls`
residue removed the chunk-row fallback that the engine's `tags` and
`category` filters read. On engine v0.1.183, STEP-6 found 3 of 12 filtered
parity queries on gate-xr789 empty (bead .43, comment 2026-11-08 22:11). The
accept asks named `generated_nulls` as a count and did not say that the
filters would stop matching those documents. Second, the `catalog_ttl_stale`
list that Step 1 requires Sam to read before it ships could no longer be
produced, because the sweep removed `ttl_days`, `put_at`, `indexed_at`,
`title` and `catalog_doc_id` from the rows. The nearest bound is
`keyless_ttl_rows` = 0 on both tenants (bead .43, comment 2026-11-09 01:53).
Drift: internal contradiction. The Phase 4 order and the per-tenant sweep
route were both on record, and the route carried no check for Steps 1 and 2.
The residue accept was the only gate, and it covered counts, not filter
behaviour.

## What a successor enforcement RDR would need

- The enforce flip plan: the paired client and engine cut (not-additive, with
  the conexus pin), the test-seeding exemption in place before the flip, and
  an explicit decision on the STEP-6 `chunk_key_mode_check`. That check reads
  the SSM parameter `/conexus/dev/engine/chunk-key-check-mode`, and it must
  change in the same step as any flip.
- A count of chunk writes that reach the check, per tenant. The 2b record
  names an engine counter of `observe()` calls with chunk counts. The access
  log gives only an upper bound.
- The live constraint steps: the NOT VALID add and VALIDATE of the .43 chunk
  CHECKs and of .44's catalog CHECK, through the routes that shipped, gated on
  zero counts across all tenants. The sweep ran before Step 1 reached clients,
  and a client older than Step 1 can still write retired keys into swept
  rows, so the sweep must run again before the live add.
- Residue handling. The sweep removed the chunk-row fallback for `tags` and
  `category`. The tags array backfill ran on nexus (2,721 documents written,
  2026-11-10); the record does not show it on gate-xr789. Filter behaviour
  needs a decision on both tenants before a successor relies on it.
- The manifest legacy-label rows. nexus-xinil's column-predicate form is exact
  only when no legacy-label manifest row remains. The accepted residue leaves
  49,378 such rows on nexus and 115,111 on gate-xr789.
