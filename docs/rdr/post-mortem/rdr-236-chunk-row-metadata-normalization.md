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
`nexus/sam-ruling-bead-grooming-2026-12-02`, item 4). The epic nexus-6pfgb
and beads .43, .44 and nexus-xinil were closed unbuilt.

Shipped, by what the sources show:

- Phases 0 to 3 are most of the epic's closed children. Not re-audited
  here.
- Step 1, clients send chunk keys only (nexus-6pfgb.65, client commit
  48847ec23e). The tag that carried it was not traced.
- Step 2a, the allow-list check in log mode. The first engine tag that
  contains it is engine-service-v0.1.186 (merge-base check, commit
  af4fe4bc3e). The bead records it live in cloud through engine-service-v0.1.191
  on 2026-11-14.
- Step 2b, the would-refuse read. It ran from 2026-11-14 15:34Z to
  2026-11-28. The bead records Sam's acceptance of the logs.
- Step 3, partly. The client ladder rung `retire-keys-sweep` and the
  `nx t3 retire-keys` verb shipped for local installs in client v8.4.0
  (commit 4bbd400221). The engine has background sweep jobs (engine-service-v0.1.191
  changelog). Whether any tenant has been swept, the cloud
  tenant included, was not verified.
- .42, the chunk_index equals position check, shipped as operator routes. The
  frecency table was retired in engine-service-v0.1.192.

Not shipped:

- 2c enforcement. The enforce code is in engine-service-v0.1.205 (commit
  abdbfc579a). The default is log-only, and enforce is opt-in. The enforce
  flip was not done in production.
- .43's table-wide routes: the allow-list CHECK NOT VALID on `nexus.chunks`,
  the other chunk CHECKs, and VALIDATE. They wait on 2c.
- .44, the `catalog_documents` CHECK that `ttl_days` implies `put_at`. It
  waited on 2c.
- nexus-xinil, a column-predicate form of manifest search. It was blocked on .43.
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
nexus, because the import refuses a non-empty tenant. Bob's read recommended
2c as GO.

Two limits remain on the record. Counters on the fourteen engine processes
that restarted before the last one were not read, so their zero is an
inference from zero log lines. The inference holds only if no log line was
lost between engine and CloudWatch. The record calls this a gap for Sam to
accept or to restart the window. Sam's 2026-11-30 ruling says only "lets keep
it logging only". The ruling gives no reason, and this post-mortem does not
supply one.

Production is log-only. The default became log-only in engine-service-v0.1.205,
and the v0.1.206 changelog says "Step 2c ships log-only everywhere". Conexus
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

Not a drift class, a record discrepancy. Bead .43 says "closed unbuilt", but
client v8.4.0 ships the sweep rung and the sweep verb. The table-wide routes
were not found in the sources. The bead text should be reconciled
by whoever owns it.

## What a successor enforcement RDR would need

- A current inventory. Start from which sweep rung and verb shipped, and
  whether any tenant has been swept, including the cloud tenant. Those facts
  were not verified here.
- A count of chunk writes that reach the check, per tenant. An engine counter
  of observe calls with chunk counts is the candidate. The 2b record recommends
  it; whether it was built was not verified.
- Client releases that stop sending retired keys before the engine enforces.
  Enforce must be a paired, not-additive cut with the conexus pin.
- The test-seeding exemption, in place before the flip.
- The order from RDR Phase 4 Step 3: sweep every tenant, add the NOT VALID
  CHECKs, then VALIDATE, gated on zero counts. Then the manifest and catalog
  CHECKs, and the stale-guard deletion once every install is swept.
- An explicit decision on the STEP-6 `chunk_key_mode_check`, which reads the
  SSM parameter `/conexus/dev/engine/chunk-key-check-mode`. It must change in the
  same step as any flip.
