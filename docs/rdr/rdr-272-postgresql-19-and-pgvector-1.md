---
title: "Upgrade Nexus to PostgreSQL 19 and pgvector 1.0.0"
id: RDR-272
type: Architecture
status: accepted
accepted_date: 2026-12-22
reviewed-by: self
priority: high
created: 2026-12-19
related_issues: [RDR-157, RDR-226, RDR-270]
---

# RDR-272: Upgrade Nexus to PostgreSQL 19 and pgvector 1.0.0

## Problem Statement

#### Gap 1: An existing PostgreSQL 17 cluster has no explicit path to 19

Nexus must preserve user data, tenant boundaries and search behavior when users upgrade their local database.

#### Gap 2: Two upgrades can change search results

We need to distinguish changes in pgvector from changes in PostgreSQL itself. Bob owns the separate cloud deployment decision in conexus.

## Relationship to Prior RDRs

[RDR-157](rdr-157-end-user-distribution-and-installation.md) puts a database in the distribution. [RDR-226](rdr-226-one-statement-per-leaf-search.md) was abandoned. [RDR-270](rdr-270-engine-side-partitioned-search.md) covers partition search. Compare the serving and opt-in routes separately. Keep S3 Vectors evaluation separate. A change of storage service would confound the upgrade measurements.

## Context

### Background

The local bundle supplies PostgreSQL and its extensions. The managed service installs them on the database host. Both need a working PostgreSQL 17 service while operators qualify 19.

### Technical Environment

The candidate sequence is PostgreSQL 17 with pgvector 0.8.7, then 17 with 1.0.0, then 19 with 1.0.0. Qualify one engine artifact per platform across all three combinations. Retain support for 17 through the managed observation period. A new install can use 19 once its platform qualifies. Existing data moves only by explicit request.

Bob owns managed deployment in [conexus RDR-009](https://github.com/Hellblazer/conexus/blob/c2d3581f23defe5b712afc6a299a7ab532638ccd/docs/rdr/rdr-009-postgresql-19-and-pgvector-1-cloud.md) under conexus RDR-007. Bob’s team accepted RDR-009 on December 21 (T2 `conexus_rdr/009`). It covers host preparation, outage, backups and routing. Nexus owns the engine, local migration and bounded handling of worker failures. We agreed that the exact linux-arm64 release artifact identified by SHA must already serve 17 with vector 1.0.0 before changing database major. Test the host's audit and background extensions too. This decision authorizes no deployment.

## Research Findings

### Investigation

See the [rehearsal record](evidence/rdr-272/README.md) for inputs, checks and limits. Source paths refer to Nexus `a5e737e5e6`. The numbered findings are permanent Nexus notes in project `nexus_rdr`.

### Key Discoveries

- **✅ Verified** (spike, 272-research-1 and -2). The shipped 17.5 initializer produced checksum version 0. The [18 default](https://www.postgresql.org/docs/18/release-18.html) persists in 19. A new 19 target using defaults failed the upgrade check against an unchecked 17.12 source. Matching the source succeeded.
- **✅ Verified** (spike, 272-research-3). The product Liquibase master ran on all three pairs and fresh 19. Existing HNSW (approximate vector) and GIN (text) indexes returned the tested answers across the copy. The copy preserved an independently startable source.
- **✅ Verified** (source search and spike, 272-research-4). [pgvector 1.0](https://github.com/pgvector/pgvector/blob/v1.0.0/CHANGELOG.md) changes scan defaults. HNSW changed from off to strict ordering in the probe. IVFFlat probes now depend on list count. The [extension upgrade script](https://github.com/pgvector/pgvector/blob/v1.0.0/sql/vector--0.8.7--1.0.0.sql) worked on 17.
- **❓ Assumed** (docs only, 272-research-5). One release engine can serve all three pairs with host extensions. Bob's subsequent inventory establishes the starting versions, while qualification still needs the exact release build. Sam acknowledged the uncertainty for design review. Deployment remains blocked until the matrix passes.
- **✅ Verified** (spike, 272-research-6 and -7). Native macOS builds passed with pg_background 2.0.4 on 19.0. Both checksum modes survived direct upgrade and source restart. The Linux repeat exercised populated trigram search.
- **✅ Verified** (spike and source search, 272-research-8). On 17.5 with pg_background 2.0.4 a stale worker handle can look perpetually unfinished. Both local builders default to that version. The original launch race remains unconfirmed in Nexus.
- **✅ Verified** (spike, 272-research-9). Both 17.5 and 17.12 rejected a vector downgrade with SQLSTATE 22023. Restoring the stopped snapshot recovered the original vectors and lost a later test write.
- **✅ Verified** (spike, 272-research-10). On 17.12, pg_background 2.0.5 passed both forced startup races and the general regression suite. A deliberately stale handle still looked unfinished to wait_any.
- **⚠️ Documented** (source search, 272-research-11). Bob's authorized read on 2026-12-20, recorded in `conexus/pg19-prod-read-2026-12-20` [61683], found PostgreSQL 17.12 with vector 0.8.7, pg_background 2.0.4, pgAudit 17.1 and pgBackRest 2.59.3. Checksums were on, encoding UTF8 and locale C with libc. Nexus occupied 18.9 GB with 59.9 GB free on the volume. No prepared transactions, replication slots or reg* columns surfaced. The production upgrade check is still outstanding. Logs contained no cookie mismatch, but a swallowed error can leave no trace.
- **✅ Verified** (spike, 272-research-12). On a copied synthetic index, PostgreSQL 19's gin_index_check succeeded and indexed trigram results matched the sequential scan. Bob counted 52 GIN indexes (1.31 GB), 152 HNSW indexes (9.8 GB), no GiST indexes and no bpchar B-trees. RDR-009 records the rebuild on 17 as complete on December 20. Check every affected physical index again on the restored 19 target.

- **✅ Verified** (spike, 272-research-13). The local nexus-bba1d backport detected both invalid handle types with a blocked sibling on 17.12 and 19.0. [Upstream PR 315](https://github.com/eyupmiduck/dml_utils/pull/315) targets the newer worker pool. A direct v1.27.0 re-pin failed eight existing changeset checks. Track that baseline migration separately in nexus-1reql.

- **✅ Verified** (spike, 272-research-14). On PostgreSQL 17.12 and 19.0 a worker could commit after the coordinator returned an error. A concurrent retry skipped the locked row and returned success with a notice. Even after the last row committed, the run remained incomplete until another call finalized it. The [four trials](evidence/rdr-272/README.md#late-worker-commits) used a candidate build.

- **⚠️ Documented** (source search, 272-research-15 through -17). Conexus RDR-009 requires an accepted design and a qualified engine release for rehearsal. Local bundle refresh can remove the previous binaries. RDR-270 recorded partition search as off by default on 2026-12-21 (it is on by default again from 2026-12-22).

### Critical Assumptions

| Claim | Evidence and decision |
|---|---|
| We can skip an intermediate 18 cluster. | Verified on the tested clusters by direct copy. Review both majors' behavior changes. |
| Raising the support floor will enable an optional migration. | False. The planner refuses a supported source. Raising the floor would strand running 17 clients. |
| Identical initialization arguments preserve checksums. | False. Inspect each cluster and pass explicit matching flags. Both settings passed on macOS. |
| Existing SQL error handling is unchanged. | False for parent deletes. Verify the service contract before releasing the engine. |
| Schema success proves tenant isolation and search performance. | Unverified. Require service role and workload tests below. |
| An extension update can be reversed by selecting the old version. | False for the tested packages. Keep a verified 0.8.7 recovery copy and binaries through the extension rollback window. |
| Updating pg_background alone prevents an indefinite coordinator wait. | False for an invalid handle. Require an independent deadline and a fresh check of run completion and totals after workers exit. |
| All supported artifacts and restore procedures work. | Unverified. Require native evidence before platform shipment and Bob’s restore drill before managed activation. |

## Proposed Solution

### Approach

Upgrade the extension on 17 first. Admit writes only after the service and search comparisons pass. Take a fresh backup before the separate major upgrade. Keep each source recoverable until its rollback window closes.

### Existing Infrastructure Audit

The [Unix builder](../../scripts/build_pg_bundle.sh) and the [Windows builder](../../scripts/build_pg_bundle_windows.py) default to 19.0, pgvector v1.0.0 and pg_background v2.0.5, with separate version and digest checks. A held release also builds 17.12 with pgvector 0.8.7 and with 1.0.0 ([variants](../../scripts/pg_candidate_manifest.py)); later ordinary tags publish only the PostgreSQL 19 default. The held tag intended to publish is `engine-service-v1.0.1`: `engine-service-v1.0.0` failed qualification and will not be published. Change the versions, reviewed source checksums, cache keys, manifests and tests together. Audit all nine workflow pairs in ci, engine-service-release, local-service-gate-nightly, pg-bundle-cache-seed and windows-pg-bundle-rehearsal. Pin each test image by digest, as [PgContainerRecipe](../../service/src/build/java/dev/nexus/build/PgContainerRecipe.java) does.

Keep the [health floor](../../src/nexus/health.py) at 17. [The planner](../../src/nexus/db/pg_cluster_upgrade.py) currently refuses every source at or above that floor. [Provisioning](../../src/nexus/db/pg_provision.py) also relies on it. Add a distinct requested target and validate source data, source tools and target tools independently. Preserve the legacy below-floor repair path. Never open a 17 data directory with a 19 server.

[Bundle refresh](../../src/nexus/db/pg_bundle.py) refuses a cross-major swap. On 17 it takes the same pgvector or a newer patch of its release line, never drops pg_background, and keeps the displaced tree and recovery pair until PostgreSQL has started on the new bundle. When the refresh itself stopped PostgreSQL, that start is the restart it owes. When PostgreSQL was not running, the new binaries are started on a throwaway cluster instead, and the data directory is neither started nor written. A new bundle that does not start is replaced by the previous one ([refresh](../../src/nexus/daemon/pg_bundle_refresh.py)); the displaced tree is removed only after the new one has started, or after its trial start. The swapped-in tree is marked unproven until then, so a run that ends in between (an interrupt, or a previous tree that could not be put back) is proven or undone by the next one. The recovery pair a swap replaces is kept in `service/pg-previous/` until the next swap, for a restore by hand. [Cold startup](../../src/nexus/daemon/storage_service_daemon.py) reads the data path and discovers binaries separately. Preserve the swap guard. For the local migration, stage verified bundles side by side in immutable directories keyed by digest; that layout is Step 3 work and is not built.

### Technical Design for local installations

For local installations, initialization, refresh, migration, rollback and service startup must share one durable selection. Under the same exclusive lock, record the data path, cluster ID, server major, bundle digest and migration state atomically. Adopt a legacy installation after verifying the existing pair. Refuse a missing or inconsistent pair, including a conflicting binary override. A fresh install records its verified pair before service startup. Refresh may stage a new bundle but must preserve the active and rollback roots and respect the migration fence. The durable selection is not built yet. Until it is, a refresh on 17 swaps the single extracted tree: `nx upgrade` does so only attended and while the engine is idle, and `nx daemon service install-binary` is the operator's override, which checks neither. The record is the tree's extraction marker, which names its archive and is marked unproven until a server has started on it, and the recovery pair, which moves to the new bundle only then.

At each local switch, persist the fence before stopping writers and drain them before mutation. Under the fence after draining, recheck tablespaces and backup coverage before taking the snapshot or changing data. Stop if the layout changed, includes external tablespaces or cannot be verified. Persist the candidate pair in maintenance mode before private startup. Verify cluster identity, digest and reconnect while client writes remain blocked. Before admitting writers, durably mark the selected pair as potentially written. Even when PostgreSQL is already running, check the fence and pair before provisioning writes or service startup. Restart must honor the fence and must refuse automatic rollback after this mark, even if the process crashed before the first write. Retain the source until a new full backup restores and the rollback window closes.

1. Inventory every database, its extensions and versions, actual binaries, cluster ID, checksums, encoding, locale provider and version, tablespaces, replication slots, pending prepared transactions and active writers. Reject missing old binaries, unsupported pairs, unknown settings and insufficient space for a full copy, index rebuilds, WAL and backup. Prove restore on an isolated host before mutating the source. Refuse local migration before changing data if an external tablespace exists. The stopped-directory snapshot covers the tested layout without external tablespaces.
2. On a supported patched 17, fence all writers, drain sessions and take a stopped snapshot or an equivalent verified backup. Preserve the matching 0.8.7 package. The ordinary refresh brings a 17 install to that package first and runs no `ALTER EXTENSION`: the pgvector 0.8.x upgrade scripts add only comments, so `pg_extension` can still read 0.8.2 under the 0.8.7 library. Record the catalog version found, then select the staged 17 build with vector 1.0.0 in maintenance mode and restart into clean backends. Update the extension explicitly in each database where installed. Verify catalog version and a fresh session's actual behavior. Compare the data and search results before admitting writes. After extension mutation, reverting to 0.8.7 requires the verified pre-update recovery copy. Once admission is marked, any such restore requires reconciliation. Take a separate full backup of this working 17 and vector 1.0.0 state for the major upgrade.
3. Fence every writer, including automatic service restart. Initialize a separate target with matching settings, including explicit checksum choice. Install matching major-specific extension files without creating extension objects. Run the target's [pg_upgrade](https://www.postgresql.org/docs/19/pgupgrade.html) check and copy with local restricted access. Keep the original data and binaries intact. Do not use hard links.
4. Start only a private database for maintenance. Inspect generated scripts and warnings, apply required extension updates and index repairs, refresh statistics and compare manifests. Restore the intended authentication configuration on every exit. The existing follow-up starts the service early. Move writer admission behind validation and an explicit cutover checkpoint.

## Alternatives Considered

- Stay on a patched 17 with vector 1.0.0 if any platform or service gate fails. This retains the first upgrade independently and postpones the major upgrade.
- Use logical dump and restore if a physical copy fails compatibility checks. It rebuilds indexes but needs a separate timed rehearsal, including roles, grants, sequences, ownership and all databases.
- Reject a simultaneous extension and major change. A failed search comparison would have two plausible causes. Reject link mode because use of the target can invalidate the source.

## Trade-offs

### Consequences

Maintaining two 17 builds and one 19 build costs disk and testing time. It keeps the extension change measurable and provides a working pre-cutover environment. No speed improvement is assumed.

### Local risks and failure modes

Use the admission mark for the switch in progress. If the mark is set or the write state is uncertain, keep writers fenced and reconcile before choosing a recovery path. This rule takes precedence over the pre-admission cases below.

| Failure | Required response |
|---|---|
| The selected 17/1.0.0 bundle fails to start before extension mutation and admission, and the source is verified unchanged | Stop the failed candidate if running. Reselect the original 17/0.8.7 pair in maintenance mode and validate it before admitting writes. |
| The pgvector switch on PostgreSQL 17 fails before admission and extension mutation has started or cannot be excluded, including a partial update or failed validation | Stop the updated cluster. Restore the verified pre-update copy and select its PostgreSQL 17 and pgvector 0.8.7 binaries in maintenance mode. Check the recorded cluster ID, extension, row digests and indexed search before opening writes. |
| Major upgrade check, copy or separate-target maintenance fails before the durable admission mark | Stop only the owned target. Preserve logs and both directories. Verify source identity, authentication and old binary match before resuming. |
| The PostgreSQL 17 to 19 cutover fails before the PostgreSQL 19 admission mark | Fence the separate 19 target. Reselect the preserved PostgreSQL 17 cluster with pgvector 1.0.0 in maintenance mode and validate it before admitting writes. |
| Admission marked on the upgraded pair or write state uncertain | Fence both sides and reconcile. Prefer repair forward. A return to the stale copy risks data loss and requires an explicit recovery decision. |
| Existing index damage survives the copy | Quarantine affected queries. Rebuild from validated heap data, refresh statistics and compare exact results before admission. |

## Implementation Plan

### Phase 1: Qualify the engine and local migration

#### Step 1: Worker safety on 17

Qualify the reviewed pg_background 2.0.5 binary separately. Verify its hash and test fresh sessions because both builds report SQL version 2.0. Apply the forced startup tests to the release platform. In coordinate_migration_chunks.sql distinguish stale handles from slow workers and stop admitting work on loss of progress. Require bounded detection of stale handles, a drain that accounts for late commits and safe resume.

Nexus owns run reconciliation. After a timeout, stop if worker state is unknown. Once the old workers exit, read the run in a fresh transaction. If `completed_at IS NULL`, repeat the call with the same label and parameters even when zero chunks remain pending. Read again in a fresh transaction. Require a completion timestamp and reconcile completed chunks and affected rows with the boundary records. Stop for investigation if either check fails.

#### Step 2: Compatibility first

Build a release candidate with the existing JDBC 42.7.4, Liquibase 4.29.0 and jOOQ 3.20.11 pins. Compare generated schema and run the service matrix below. Change dependencies only against a reproduced failure. Keep a manifest of exact engine, database and extension hashes. Run the release tests below against the candidate before promotion.

For linux-arm64, run the same release binary on each pair with pgAudit loaded and pg_background 2.0.5 built for the server major. For each run, record the engine digest, extension versions, test results and recovery evidence. Verify the loaded pg_background module against the intended digest, accounting for preloading and retained backends. Include that proof in the manifest and reject an unknown or mismatched module. A missing or failed result stops qualification. A different engine digest requires a fresh comparison across the three pairs. Release the tested bytes unchanged.

Bob’s restored-copy trial (T2 `conexus/pg19-upgrade-trial-2026-12-20`) exercised PostgreSQL 19 and its extensions. The engine and filtered search still need testing. As of December 21, the release qualification in conexus-o726.1 and the managed rehearsal in conexus-o726.2 remain open (T2 `nexus/astra-pg19-matrix-20261221`).

#### Step 3: Local migration

Add target selection and recovery checkpoints with failure tests first. Exercise new and upgraded installs on every shipped platform including native Windows. Verify the relocated server and libraries, clean uninstall boundaries, interrupted upgrade recovery and retained 17 repair behavior. Test ordinary CLI installation, refresh and cold restart on 17. Every 17 install on an older patch of the 0.8 line moves to the 17.12, pgvector 0.8.7, pg_background 2.0.5 variant of `engine-service-v1.0.1`, with or without pg_background. Test that the previous tree and recovery pair stay until the new server starts, come back when it does not, and that the 0.8.7 recovery pair is held afterwards. Test refusal of conflicting overrides and a tablespace added between inventory and drain. Fail private startup before extension mutation and verify the unchanged original pair is reselected. Interrupt the extension update after one database commits and verify restoration of 17 with 0.8.7. Fail the major cutover before admission and verify return to 17 with 1.0.0. Verify that uncertain write state prevents automatic rollback at either switch. Exercise service restart with PostgreSQL already running behind the fence. Interrupt each switch before and after recording the pair and the admission mark. Verify normal restart and CLI rollback respect those states.

### Phase 2: Operational activation

#### Step 4: Managed activation, owned by Bob

After design acceptance and release of the qualified linux-arm64 build, hand Bob its digest, extension manifest, search results and worker recovery evidence. Require separate approval for rehearsal and for activation. Verify the qualified digest on the intermediate 17 service and the 19 target.

Follow the accepted Conexus RDR-009 switching and return procedures. Verify the target identity and search results on the host before starting the engine. Check engine and audit behavior before repointing. Keep `live-db.conf` pinned to 17 until after the edge moves. A return to 17 after `stanza-upgrade` requires the tested fallback repository and a full backup there before clients return.

#### Step 5: Day two

Monitor startup, authentication, task workers, audit events, recall, latency, failed searches, index growth and restore freshness. Keep rollback artifacts until the owner signs off on the restore and retention policy.

## Test Plan

### SQL and access control

- [PostgreSQL 18](https://www.postgresql.org/docs/18/release-18.html) changes the error code for restricted deletes. On a populated registry key exercise a parent delete and a dangling insert separately. Require rollback, stable HTTP responses and no cross-tenant data disclosure. `SqlConstraints.java` recognizes 23503 while `HttpUtil.java` handles class 23. Do not map every 23001 to a missing parent.
- Run manifest updates and deletes as the non-owner service role with row-level security forced. Give two documents in tenant A the same chunk and give tenant B the same hash. Move one A reference to a different chunk. The statement-level AFTER trigger must record the dropped key in A even while the other A document still references it. B's manifest and timestamps must remain unchanged.
- Check cleanup eligibility in a fresh transaction after each change. With zero grace on an active collection, `nexus.chunk_is_reapable` must return no row while either A reference remains. After deleting the last A reference, it must return true for the same chunk in that control. In normal operation the grace period and quarantine exclusions still apply. A timestamp alone never authorizes cleanup. See the [shared-chunk evidence](evidence/rdr-272/README.md#service-and-ownership-probes-on-the-same-digest).
- Verify role and tenant scope after a denied cross-tenant write, after rollback and on reuse of the connection. PostgreSQL 18 uses the role active when the trigger event was queued.
- [PostgreSQL 19](https://www.postgresql.org/docs/19/release-19.html) changes empty JSON arrays. Exercise empty responses and confirm schema and serialization. Check authentication settings, removed options, memory and worker budgets, locale-sensitive text, COPY paths and generated SQL against both release notes. Test pooled reconnects, concurrent background work, failed worker startup and audit logging. Evaluate the [pg_background 2.0.5 worker PID fix](https://github.com/vibhorkum/pg_background/releases/tag/v2.0.5) separately.

### Physical integrity and retrieval

- Review all skipped minor releases, including [17.6](https://www.postgresql.org/docs/17/release-17-6.html), [17.11](https://www.postgresql.org/docs/17/release-17-11.html) and [17.12](https://www.postgresql.org/docs/17/release-17-12.html). Inventory physical indexes by database, leaf, access method and operator class. Resolve historical GIN page-split and vacuum exposure even on a now-patched server. Check GiST trigrams, unconstrained bpchar, affected BRIN and TOAST indexes and locale changes. Recompute affected stored text vectors and rebuild affected indexes. Require disposition for every suspect index and a fresh full backup.
- The local 17 patch refresh is not that migration, and its index disposition is REINDEX only on evidence. The fixes in the skipped releases (pgvector 0.8.3 HNSW vacuum corruption, PostgreSQL 17 GIN vacuum and posting-tree fixes) stop new damage and do not repair old damage, and the 17 bundle carries no amcheck to look for it in advance. A user sees evidence as an error that names an index, or reports index corruption or an unreadable block, in `postgres/pg.log` under the config directory or in the engine log on a search, a write or a vacuum, or as a search that misses a document known to be stored. Then run `nx backup` and `REINDEX INDEX CONCURRENTLY` on the named index, with the bundle's `psql` as the admin user recorded in `pg_credentials`. The refresh itself runs no REINDEX and takes no backup.
- Hold corpus, embeddings, filters, SQL shape, concurrency and engine settings fixed within each cohort. Record the actual plans on each pair. Compare exact results with deterministic tie handling. Measure recall@k against exact search, returned counts, distance thresholds, p50/p95/p99 latency, timeouts and memory by cohort. Test filtered, sparse, empty, multi-collection and per-leaf paths, insert/delete/vacuum and rebuild. Require identical exact results and no isolation failures. For the serving route with `NX_SEARCH_PARTITION=off`, set recall, latency, timeout and memory budgets before measurement. Missing or missed serving budgets block release. Evaluate partition search separately. A missing or failed D4 blocks enablement while the serving route can still qualify. Require a passing D4 at the settings specified in RDR-270 before enabling partition search.
- Exercise `PgVectorRepository.java` explicit relaxed ordering, vectors-095 strict ordering and paths inheriting defaults separately. Compare the old settings with the new defaults. For regressions test the [maintainer's distance-filter guidance](https://github.com/pgvector/pgvector#upgrading) before changing production SQL.

## Validation

The [local results](evidence/rdr-272/README.md) establish mechanical feasibility with synthetic data. The master ran as a privileged user. Neither the packaged service nor production workloads were exercised. A successful copy cannot detect every historical corruption or establish a downtime budget.

## Finalization Gate

Design acceptance is a separate decision by Sam. It authorizes neither release nor deployment. The evidence below distinguishes completed research from the checks that follow acceptance.

### Research evidence

- [x] Reproduce the checksum failure and pass matching on and off copies.
- [x] Test extension update, schema replay, representative index use, native background query and source restart.
- [x] Verify the 17 snapshot rollback, pg_background startup fixes and one synthetic post-copy GIN check.
- [x] Propagate stale-handle errors, cancel a blocked sibling and verify same-run resume and repeat on 17 and 19 in the local backport.
- [x] Test a late worker commit with retries before and after it on the candidate coordinator.

### Engine release requirements

- [ ] On the same release candidate in Step 2, test wrong-cookie and detached-PID failures with a blocked sibling. Verify error propagation, cancellation, same-run resume and replay without duplicate writes.
- [ ] On that candidate, inject an overlapping SQL retry before worker exit and verify that its success cannot advance the migration. Require the normal caller to wait for worker exit before retrying. Verify finalization with zero pending chunks, reconciled totals and a repeat without additional writes.
- [ ] Match the linux-arm64 digest across the 17/0.8.7, 17/1.0.0 and 19/1.0.0 runs in Step 2. Hold release and managed deployment on any missing, failed or mismatched result.
- [ ] Pass the real service matrix including tenant access, trigger effects, HTTP errors, code generation and operational roles.
- [ ] Pass the serving route’s retrieval budgets and complete the index and backup inventory.

### Local shipment requirements

- [ ] Prove native installation, bundle retention, restart, failure recovery and explicit migration on supported platforms including Windows.

### Managed activation requirements

- [ ] After the qualified release, complete the separately approved Conexus RDR-009 rehearsal with the same digest. Prove restore, fencing and rollback before requesting activation.

## Revision History

- 2026-12-21. Separated the engine qualification from the database rehearsal and recorded the outstanding release evidence.
- 2026-12-21: Gate round 1 — BLOCKED (2 Critical, 4 Significant, 2 ship-blocker(s)); critique `nexus_rdr/272-gate-critique-2026-12-21-r1`.
- 2026-12-22: Gate round 2 — PASSED (0 Critical, 1 Significant, 0 ship-blocker(s)); critique `nexus_rdr/272-gate-critique-2026-12-22-r2`.
- 2026-12-22. Accepted. [ARM64 startup baseline](evidence/rdr-272/README.md#linux-arm64-engine-startup-on-december-22-2026) recorded in `nexus_rdr/272-research-21`. Release qualification remains open.
- 2026-12-22. Aligned the shared-chunk test with the observed distinction between a dropped reference and eligibility for cleanup. See `nexus_rdr/272-research-23` and `nexus-qouqu.1.5`. The release gates remain in force.
- 2026-12-23. Recorded the local 17 refresh as built (nexus-lyfv5). Sam ruled that every 17 install takes the latest 17 bundle (T2 `nexus/sam-ruling-pg17-latest-bundle-2026-12-23`, [64624]) and that the accepted plan to keep 17 stands (T2 `nexus/sam-ruling-engine-1.0.0-keep-pg17-retention-2026-12-23`, [64627]). `engine-service-v1.0.0` failed qualification and is not published; the PostgreSQL 17 variant comes from `engine-service-v1.0.1`. Added the start-before-discard rule for a swapped bundle and the local index disposition. The catalog keeps extension version 0.8.2 under the 0.8.7 library.

## References

Nexus T2 records the original gate blobs, acceptance commit and local backport in `nexus_rdr/272-publication-provenance`. It holds the handoff at `nexus/pg19-pgvector-s3vectors-handoff-2026-12-19`, the agreed gates at `conexus/pg19-cloud-rdr-contract-and-gates-2026-12-19`, cloud inventory at `conexus/pg19-cloud-facts-for-astra-2026-12-19` and research at `nexus_rdr/272-research-1` through `272-research-23`.
