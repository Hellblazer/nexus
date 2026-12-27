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

## Amendment 2026-12-25: a local install moves to 19 in one copy

Approved by Sam on 2026-12-25 (T2 `nexus/sam-ruling-pg19-decisions-2026-12-25` [66381], decisions D1 to D9). The design is T2 `nexus/pg17-to-19-migration-design-2026-12-25` [66371] and T2 `nexus/pg19-migration-plan-2026-12-25` [66449] maps the work to beads. Status stays accepted. On that date none of the migration described here was on develop.

**Change (D1).** A local install goes from PostgreSQL 17 with vector 0.8.7 to 19 with vector 1.0.0 in one `pg_upgrade --copy` into a separate target. No `ALTER EXTENSION` runs on 17. The update runs on the 19 target. This replaces the earlier local order, which updated the extension on 17, admitted writes, took a backup and then changed the major. The sections below are edited to match. The managed service keeps that order, and so does engine qualification across the three combinations.

**Evidence.** The spike on 2026-12-25 (T2 `nexus/pg19spike0-results-2026-12-25` [66481]) passed on linux-amd64 and mac-arm64, from a catalog at vector 0.8.2 and at 0.8.7, with synthetic data of 50,000 and 10,000 rows. Row digests, exact top-10 and HNSW top-10 matched across the copy, amcheck passed, and no REINDEX was needed. The spike did not execute linux-arm64 or windows-x64. The spike's 0.8.2 case loaded upstream 0.8.2 SQL under the 0.8.7 library. The crash harness added on 2026-12-26 (`tests/daemon/test_pg_major_real_bundles.py`) closes that gap: it creates the catalog with the 0.8.2 library of `engine-service-v0.1.156` on PostgreSQL 17.5, refreshes to 17.12 and upgrades it. An earlier provisional version of the harness, with 12 cells, passed on linux-amd64 and on mac-arm64 (T2 `nexus/pg19-migration-real-bundle-results` [66509]). The current harness has 14 cells. On 2026-12-26 all 14 passed on linux-amd64 on chas at develop commit `2bfaf57f2a` (T2 `nexus/pg19-chas-14cells-2026-12-26` [68033]), on linux-arm64 in GitHub run 51962941220 at commit `db8c5ae07f`, made from `9a676429ba` and differing from it by the workflow file (T2 `nexus/pg19-arm64-cells-2026-12-26` [67852]), and on mac-arm64 on hellmini at `9a676429ba` (T2 `nexus/pg19-mac14-cells-2026-12-26` [67874]). The spike ran neither `vacuumdb` nor a data set as large as the rehearsal seed. The two-hop route was held as a fallback for a failed spike and is not built.

**The accepted text is kept on three points** where the design of record asked for less (decided by halcyon on 2026-12-25, after D1 to D9).

- The fence starts at the drain. It is persisted before writers stop, and every PostgreSQL starter outside the job takes the spawn lock and honors the refusal from then until admission is durable. The job starts 17 for its source record before it persists the fence, and its own private 19 server, `pg_upgrade`'s servers and the private 17 starts that check a restored tree and cluster do not take the fence. The design began refusing at the swap. A crashed copy still leaves 17 startable, as the design has it: the next start finds no live job holding the lock, discards the target and lifts the fence.
- The service is checked before admission. After validation and before the swap, the pinned engine boots against the private 19 server and answers `/version`, a catalog list and a search of the vector collection groups. A failure means no swap. It boots with its migrations and with the reaper off (`NX_REAPER_ENABLED=false`), so anything it writes lands in the 19 copy that goes live and never in 17. The design ran the engine only after admission.
- `--finalize` needs an `nx backup` made on 19 that restores into a scratch cluster with its row counts checked. The design asked only for a successful backup.

**One point is narrowed** (written in on 2026-12-26, from the code). This amendment asked for a search of the vector collection groups. The engine can search only the groups whose model it can embed: a Voyage group on an install whose engine has no Voyage key, for example, cannot be searched. Such a group is omitted from the HTTP search only when the SQL validation compared exact and HNSW results for that model's collections and passed; the engine's catalog list is then read for a collection of that model that has documents and must return some, and a model with no documented collection passes with an empty list. A group with no SQL evidence refuses the swap. The omitted groups are recorded in the state file and printed.

**The other decisions.**

- D2: the migration runs on request only, through `nx daemon service pg-upgrade` or a y at the prompt an attended `nx upgrade` shows while the engine is idle. It never runs at service start or unattended.
- D3: the 17 copy stays until `--finalize`. An index is rebuilt only when amcheck reports it, on the private target.
- D4: Linux and macOS ship first. Windows follows in a later release, and 17 stays live there meanwhile; D7's later steps count from that release for Windows.
- D5: a PostgreSQL 19 cluster, migrated or fresh, gets `max_locks_per_transaction` 256, and 17 keeps 128. At 128, 19 stopped at 5,501 relation locks against a preflight estimate of 5,376 (T2 [63900]). The engine's walk preflight counts this from `engine-service-v1.0.4`.
- D6: a migrated cluster takes the source's checksum setting, because `pg_upgrade` requires the two to match, so a cluster with checksums off keeps them off.
- D7: the 17 bundle retires over three releases. The first ships the migration with D2's prompt: an attended `nx upgrade` asks y/N while 17 remains and no upgrade is recorded, or the last one was rolled back, when the engine is idle, the platform is not Windows, none of `--yes`, `--skip-t3` or `--dry-run` was given and the prechecks pass. The second stops downloading new 17 bundles. The third removes the 17 bundle paths, except as a migration source for a lost tree. The second and third steps apply to a platform only after that platform's 17 to 19 migration has shipped in an earlier release (Sam, 2026-12-26, T2 `nexus/sam-ruling-pg19-d7-platform-hold-2026-12-26` [68031]), so Windows follows the same three releases counted from its own migration release. The hold is by platform and says nothing about an individual install. The engine floor stays 17 while the managed service runs 17.
- D8: the upgrade rehearsal gains a start from 8.11.0 on 17 and a rollback leg.
- D9: after the admission mark, rollback needs `--discard-writes-since-upgrade` and loses every write made on 19.

**The 19 copy a rollback leaves** (added with the copy job, 2026-12-25). A rollback of a run that had recorded `swapping` keeps `postgres.next` and `pg-bundle.next`, even when no rename had happened. The one exception is the failing run itself: when it fails after recording `swapping` and before it logs a rename, nothing has moved, and it removes what it made, unless the reversal itself fails. The record then stays at `rolling_back`, or at `swapping` when the reversal failed before it could record itself (a server still running, for one), and a later `--rollback` keeps the copy. The next `--apply` removes the data copy only after the service and PostgreSQL 17 are stopped, just before it initializes the new target, so a run that is refused at any earlier point, and `--check-only`, leave it in place. A run that fails removes only what it made itself. What a rollback removes from a run that had not recorded `swapping` depends on its phase: from `staged` on, `postgres.next` and `pg-bundle.next`; at `fenced`, `pg-bundle.next`, leaving a `postgres.next` that an earlier rollback kept; at `planned`, nothing. The cost of the kept copy is one extra cluster's worth of disk until that next run. The unpacked binaries at `pg-bundle.next` are kept with that copy, the downloaded archive in `service/pg19-pending` is always kept, and the next run uses what is there again when it is of the pinned release. The disk precheck counts the kept copy as free space for the new copy. It does not count it for unpacking a 19 bundle, which happens before the copy is removed. A bundle staged there from another release is counted the same way. The dry run and `--status` report the kept data copy as reclaimable space.

**Phase 1B beads.** The numbers are the numbered items of each bead's description. "Decided" means this route answers the item and a bead of that plan builds it. On 2026-12-25 nothing in the table was done.

| Bead | Decided by this route | Replaced or dropped | Still open |
|---|---|---|---|
| nexus-qouqu.2.1 | 3 (the swap guard stays), 4 for this migration (the state file, under the spawn lock), 7 (the retained 17 roots), 9 from the drain to admission, 10, 11 | 2: the 19 tree is staged as `pg-bundle.next` and the 17 tree is kept as `pg-bundle.pg17`, with no digest-keyed directories | 1, 5, 6, and the rest of 4, 8 and 9: one durable selection for install, refresh and startup, in digest-keyed directories |
| nexus-qouqu.2.2 | 2, 5 (no backup space, since no backup precedes the copy), 7, 8, the layout recheck in 9, 10 | 6: no restore drill before mutation. The backup-coverage half of 9 | 1, 3, 4 (the planned prechecks do not inventory locale, encoding or each database) |
| nexus-qouqu.2.4 | 2, 3, 4, 5, 6, 8, 9, 10, 11 (scram from `initdb`) | 12: the preserved source is 17 with 0.8.7. 13: the admission mark is the cutover, with no second prompt. 14: D9 | 1, 7 |
| nexus-qouqu.2.5 | 1 (D4 sets the order), 5 (one switch), 9 (the `--finalize` rule) | 8: the nexus-go6es cases belong to the switch on 17, which this route does not have | 2, 3 (including what `--remove-data` does to the retained copy), 4, 6, 7 |

nexus-qouqu.2.3 and nexus-go6es cover the switch on 17, so a local install gives them nothing to build.

Notes and an engine check added to the beads of the plan (T2 [66449]) on 2026-12-25 carry these three points, the tablespace recheck after the drain and the check of the 17 cluster before it takes writes again.

## Problem Statement

#### Gap 1: An existing PostgreSQL 17 cluster has no explicit path to 19

Nexus must preserve user data, tenant boundaries and search behavior when users upgrade their local database.

#### Gap 2: Two upgrades can change search results

We need to distinguish changes in pgvector from changes in PostgreSQL itself. Bob owns the separate cloud deployment decision in conexus.

## Relationship to Prior RDRs

[RDR-157](rdr-157-end-user-distribution-and-installation.md) puts a database in the distribution. [RDR-226](rdr-226-one-statement-per-leaf-search.md) was abandoned. [RDR-270](rdr-270-engine-side-partitioned-search.md) covers partition search. Compare the single-statement route (`NX_SEARCH_PARTITION=off`, the serving route of this RDR) and partition search (on by default from 2026-12-22) separately. Keep S3 Vectors evaluation separate. A change of storage service would confound the upgrade measurements.

## Context

### Background

The local bundle supplies PostgreSQL and its extensions. The managed service installs them on the database host. Both need a working PostgreSQL 17 service while operators qualify 19.

### Technical Environment

The candidate sequence is PostgreSQL 17 with pgvector 0.8.7, then 17 with 1.0.0, then 19 with 1.0.0. Qualify one engine artifact per platform across all three combinations. Retain support for 17 through the managed observation period. A new install can use 19 once its platform qualifies. Existing data moves only by explicit request. A local install goes from 17 with 0.8.7 to 19 with 1.0.0 in one copy (Amendment 2026-12-25); 17 with 1.0.0 remains a qualification and managed combination.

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
| A 0.8.x extension catalog survives the copy into the 1.0.0 library and updates on the target. | Verified on linux-amd64 and mac-arm64 with synthetic data. On linux-amd64, linux-arm64 and mac-arm64 the crash harness also upgrades a catalog that a real 0.8.2 library created, and its 14 cells passed on all three (2026-12-26, under Evidence above). Not executed on windows-x64. |
| Raising the support floor will enable an optional migration. | False. The planner refuses a supported source. Raising the floor would strand running 17 clients. |
| Identical initialization arguments preserve checksums. | False. Inspect each cluster and pass explicit matching flags. Both settings passed on macOS. |
| Existing SQL error handling is unchanged. | False for parent deletes. Verify the service contract before releasing the engine. |
| Schema success proves tenant isolation and search performance. | Unverified. Require service role and workload tests below. |
| An extension update can be reversed by selecting the old version. | False for the tested packages. Keep a verified 0.8.7 recovery copy and binaries through the extension rollback window. In a local one-hop migration the retained 17 directory and tree are that copy. |
| Updating pg_background alone prevents an indefinite coordinator wait. | False for an invalid handle. Require an independent deadline and a fresh check of run completion and totals after workers exit. |
| All supported artifacts and restore procedures work. | Unverified. Require native evidence before platform shipment and Bob’s restore drill before managed activation. |

## Proposed Solution

### Approach

A local install moves in one copy, and the extension update runs on the 19 target. Admit writes only after the data and search comparisons on a private 19 server pass and the pinned engine, booted against it, has answered. The managed service upgrades the extension on 17 first, admits writes after the service and search comparisons pass, and takes a fresh backup before the separate major upgrade. Keep each source recoverable until its rollback window closes.

### Existing Infrastructure Audit

The [Unix builder](../../scripts/build_pg_bundle.sh) and the [Windows builder](../../scripts/build_pg_bundle_windows.py) default to 19.0, pgvector v1.0.0 and pg_background v2.0.5, with separate version and digest checks. A held release also builds 17.12 with pgvector 0.8.7 and with 1.0.0 ([variants](../../scripts/pg_candidate_manifest.py)); later ordinary tags publish only the PostgreSQL 19 default. That release is `engine-service-v1.0.2`, published on 2026-12-24. `engine-service-v1.0.0` failed qualification, and neither it nor `engine-service-v1.0.1` was published. Change the versions, reviewed source checksums, cache keys, manifests and tests together. Audit all nine workflow pairs in ci, engine-service-release, local-service-gate-nightly, pg-bundle-cache-seed and windows-pg-bundle-rehearsal. Pin each test image by digest, as [PgContainerRecipe](../../service/src/build/java/dev/nexus/build/PgContainerRecipe.java) does.

Keep the [health floor](../../src/nexus/health.py) at 17. [The planner](../../src/nexus/db/pg_cluster_upgrade.py) currently refuses every source at or above that floor. [Provisioning](../../src/nexus/db/pg_provision.py) also relies on it. Add a distinct requested target and validate source data, source tools and target tools independently. Preserve the legacy below-floor repair path. Never open a 17 data directory with a 19 server.

[Bundle refresh](../../src/nexus/db/pg_bundle.py) refuses a cross-major swap. On 17 it takes the same pgvector or a newer patch of its release line, never drops pg_background, and keeps the displaced tree and recovery pair until PostgreSQL has started on the new bundle. When the refresh itself stopped PostgreSQL, that start is the restart it owes. When PostgreSQL was not running, the new binaries are started on a throwaway cluster instead, and the data directory is neither started nor written. A new bundle that does not start is replaced by the previous one ([refresh](../../src/nexus/daemon/pg_bundle_refresh.py)); the displaced tree is removed only after the new one has started, or after its trial start. The swapped-in tree is marked unproven until then, so a run that ends in between (an interrupt, or a previous tree that could not be put back) is proven or undone by the next one. The recovery pair a swap replaces is kept in `service/pg-previous/` until the next swap, for a restore by hand. [Cold startup](../../src/nexus/daemon/storage_service_daemon.py) reads the data path and discovers binaries separately. Preserve the swap guard. The local migration stages the verified 19 bundle as `pg-bundle.next` beside the live `pg-bundle`, trial-starts it on a throwaway cluster, and renames the two trees at cutover. Immutable directories keyed by digest are later work and are not built.

### Technical Design for local installations

For local installations, initialization, refresh, migration, rollback and service startup must share one durable selection. Under the same exclusive lock, record the data path, cluster ID, server major, bundle digest and migration state atomically. Adopt a legacy installation after verifying the existing pair. Refuse a missing or inconsistent pair, including a conflicting binary override. A fresh install records its verified pair before service startup. Refresh may stage a new bundle but must preserve the active and rollback roots and respect the migration fence. The 17 to 19 migration has its own durable record, `service/pg-major-migration.json`, written atomically and separate from the offline status file, which never selects a cluster. It holds the cluster system identifier, the source tree and target archive digests, the data and tree paths, the checksum mode, the progress of each rename, the admission time and the phase. Resume and the start refusal read it. Binary and data discovery keep using the `postgres/` and `pg-bundle/` paths, which the cutover renames. The general selection described above is not built. Until it is, a refresh on 17 swaps the single extracted tree: `nx upgrade` does so only attended and while the engine is idle, and `nx daemon service install-binary` is the operator's override, which checks neither. The record is the tree's extraction marker, which names its archive; a separate flag file marks the tree unproven until a server has started on it; and the recovery pair moves to the new bundle only then.

The local migration has one switch. Persist the fence before stopping writers and drain them before the source changes. From the drain until admission is durable, and during any reversal, the job holds the storage service's spawn lock, and every PostgreSQL starter outside the job takes that lock and checks the persisted refusal: service startup, provisioning, a PostgreSQL-only start and a bundle swap refuse, also when PostgreSQL is already running. Stop the engine and PostgreSQL before the copy. The job's private servers are outside the refusal: its private 19 server, `pg_upgrade`'s servers and the private 17 starts that check a restored tree and cluster (`source_check`) do not go through the fence. The job starts 17 for its source record before the fence is persisted, and its restart of the service afterwards goes through the fence like any start. The fence also lets the job, as holder of the spawn lock, start the source before the swap (`job_hold`); no production caller uses that. Under the fence after draining, recheck tablespaces. Stop if the layout changed, includes external tablespaces or cannot be verified. No snapshot or backup precedes the copy, because `--copy` leaves the source untouched. Record the target in the state file before its private startup, and verify cluster identity, bundle digest and a fresh connection while client writes remain blocked. Write the `swapping` phase durably before the first rename. A crash before that write leaves the 17 data untouched. The next start, by the supervisor or an `nx` command, that finds a phase from `fenced` up to but not including `swapping`, and no live job holding the lock, stops anything the job left running, checks the 17 cluster, discards `pg-bundle.next`, whoever wrote it, and the `postgres.next` of a run that got past `fenced` (one that an earlier rollback kept stays when the run ended at `fenced`), records the run as abandoned, which lifts the fence, starts 17 and logs why. If the 17 cluster does not verify, the fence stays. A run that ends at `planned`, or before its record exists, is not abandoned: nothing refuses a start then. The migration runs again only on request. Before the service starts on 19, write the admission mark durably. Automatic rollback is refused after the mark, even if the process crashed before the first write. Keep the 17 directory, tree and recovery pair until `--finalize`, which refuses until the service has run on 19 and an `nx backup` made after admission has restored into a scratch cluster with its row counts checked. `nx backup` dumps one database, and that is what the restore covers.

1. Run every precheck (`prechecks.CHECK_NAMES`) and report every refusal together, before the fence: the platform and user, a binary override, the pinned engine, the cluster's version, a movable data directory and bundle root, the 17 tree, no 17 copy already set aside, the recorded superuser password, external tablespaces (the tested layouts have none), prepared transactions, replication slots, re-embed jobs, an idle engine, the 19 tree, the recovery pair, free disk space (1.1 times the data directory, plus the extracted 19 tree, plus 1 GiB) and room for `pg_upgrade`'s logs. No restore drill precedes the copy. The prechecks do not inventory each database, its extensions, checksums, locale or encoding, or refuse unknown settings (the open item in the Phase 1B table, `nexus-qouqu.2.2`). After the fence a run can still be refused by the tablespace recheck, by `pg_upgrade --check`, as `busy` when the storage service cannot be stopped, and by a vector group that the engine cannot search and that has no SQL evidence.
2. Require a 17 tree at 17.12 with vector 0.8.7; an older tree gets the ordinary refresh first. That refresh runs no `ALTER EXTENSION`: the pgvector 0.8.x upgrade scripts add only comments, so `pg_extension` can still read 0.8.2 under the 0.8.7 library. Record the catalog version found and leave it. Take the spawn lock and, while 17 still serves, stage the 19 bundle beside the live tree and run the prechecks; a refusal here has stopped nothing. Then persist the fence, stop the engine and drain sessions. Record row counts and exact results for fixed queries while PostgreSQL is up, then stop PostgreSQL.
3. Keep every writer fenced, including automatic service restart. Initialize `postgres.next` beside `postgres/` with a fixed locale and encoding (`--no-locale -E UTF8`; neither is read from the source) and the source's checksum setting, read with the 17 tree's own `pg_controldata`. Initialize it with scram authentication, so no trust window opens, and write the managed configuration before the copy. The staged bundle carries the extension files for 19; create no extension objects. Run the target's [pg_upgrade](https://www.postgresql.org/docs/19/pgupgrade.html) check and then `--copy`, with local restricted access. Keep the original data and binaries intact. Do not use `--link` or `--swap`.
4. Start only a private 19 server. Run the generated update script and `ALTER EXTENSION vector UPDATE` in every database that has vector, and require each extension version to equal its control default. Restore statistics with `vacuumdb`. Check every B-tree and GIN index with amcheck, rebuild on this private target any that it reports, and check it again. Compare row counts and exact results with the 17 record, check that each HNSW index reaches the lower of recall 0.95 at 10 and its own recall on 17 less 0.02, and check the plans. That recall check bounds what the move can lose on the queries it runs, 20 stored vectors per index: an index measured on 17 may fall to 0.95, or to 0.02 under its 17 figure where that is lower, and an index with no 17 figure must reach 0.95. It does not look for damage as such. Damage that 17 already had passes where 17 was measured, because the copy is held to 17's own figure. Where 17 gave no figure, it passes when the queries still reach 0.95. Damage that no query reaches is not seen. So the job names each index that 17 answered under 0.95: in its log, on screen when the verdict passes, inside the failure when it does not, and again when the upgrade succeeds. Report `postgresql.conf` and `postgresql.auto.conf` lines outside the managed block; do not copy them. After validation, boot the pinned engine, with its reaper off, against the private server, on its own port, which no client is given. Require `/version`, a catalog list and one search for each vector collection group the engine can embed. A group it cannot embed is omitted and accepted on a catalog read and the SQL vector comparison, as the 2026-12-25 amendment says under "One point is narrowed". Then stop it. A failure means no swap. Its migrations run at boot, so its writes land in the 19 copy and never in 17. When both pass, rename `postgres` to `postgres.pg17`, `postgres.next` to `postgres`, `pg-bundle` to `pg-bundle.pg17` and `pg-bundle.next` to `pg-bundle`, recording each rename before it runs. Then write the admission mark, which is the cutover checkpoint. Consent is `--apply` or the y at `nx upgrade`, with no second prompt. Move the 17 recovery pair to `service/pg17-retained/`, release the spawn lock, start the service and verify it.

## Alternatives Considered

- Stay on a patched 17 if any platform or service gate fails. A local install then keeps 17 with vector 0.8.7, and D7's later retirement steps do not reach a platform whose migration has not shipped. The managed service can take vector 1.0.0 on 17 by itself and postpone the major upgrade.
- Use logical dump and restore if a physical copy fails compatibility checks. It rebuilds indexes but needs a separate timed rehearsal, including roles, grants, sequences, ownership and all databases. This is not built: no command or runbook step does it for a move to 19.
- Two hops for a local install, the extension on 17 first. This RDR first chose it so that a failed search comparison would have one plausible cause. Rejected on 2026-12-25 (D1): the update changes the source catalog and cannot be downgraded, so it needs a stopped copy first, which means three times the data on disk during the move against two, two fences and two validations. The cost of one hop is that a failed comparison on a user's machine has two possible causes. In both cases the target is discarded and the install stays on 17, and qualification still runs all three combinations.
- Reject link mode and swap mode. Use of the target can invalidate the source.

## Trade-offs

### Consequences

Maintaining two 17 builds and one 19 build costs disk and testing time. The 17 build with vector 1.0.0 keeps the extension change measurable in qualification and is the managed service's working pre-cutover environment. A migrated local install holds two copies of its data until `--finalize`, and one rolled back after a rename was logged, by `--rollback` once `swapping` was recorded, or by a resumed run whose swap failed before its first rename was logged, holds two until the next `--apply`. `--finalize` restores the backup into a scratch cluster under the config directory, which needs about the live database's size again and some write-ahead log, so an install finalizing holds about three times its data plus the archive. The plan names that need while a restore is still ahead, and `--finalize` refuses before it creates the scratch cluster when less than 1.1 times the data directory's size and 1 GiB more is free under the config directory. From admission until `--finalize` the 19 binaries and the recovery pair do not change, so an install that does not finalize takes no PostgreSQL 19 patch. No speed improvement is assumed.

### Local risks and failure modes

Use the admission mark. Once it is set, no recovery is automatic: repair forward on 19, or return to 17 only with the explicit discard flag. If the state file cannot be read, keep writers fenced and reconcile before choosing a recovery path. This rule takes precedence over the pre-admission cases below.

| Failure | Required response |
|---|---|
| A precheck, the staging of the 19 bundle or the target's upgrade check fails | The source has not been written. Report the refusal, discard what the job created, release the fence and leave 17 startable. |
| Copy, private maintenance, validation or the engine check fails before the first rename | Do not swap. Stop only the private engine and server. Keep their logs, discard the target, and verify source identity, authentication and old binary match before releasing the fence. A later run copies again, because `pg_upgrade` cannot resume a partial copy. Validation and the engine check read the data, so a failure of either says what to do. When every validation failure is a measured low HNSW recall: `REINDEX` each index it names on 17 and run again, and if it fails again, stay on 17 and report it. Otherwise, a recall that could not be measured included: stay on 17 and report it. An engine check that could not start the engine at all (no embedder, no engine binary or Java to run it, or a launch setting it cannot use, such as a malformed `NX_SERVICE_MAX_HEAP`) names its own fix instead; an engine that starts and then fails is a failed check. The record keeps the failure until the next attempt to upgrade, and an offer before then prints it. A failed `pg_upgrade --check`, copy or `vacuumdb` adds no such line; its message names the program and the logs. A failed `ALTER EXTENSION` gives the server's error and the logs, and names no step. |
| The process ends at `planned`, or before the record exists | Nothing is fenced, so no start refuses and nothing is abandoned. The next `--apply` starts over. |
| The process ends at `fenced` or later and before `swapping` is recorded | The next start that finds no live job holding the lock stops anything the run left running, verifies the 17 cluster, discards `pg-bundle.next`, whoever wrote it, and the `postgres.next` of a run that got past `fenced`, records the run as abandoned, which lifts the fence, and starts 17. If the 17 cluster does not verify, the fence stays. |
| A rename fails before the admission mark | The same run reverses the renames and verifies 17. It records the reversal before the first reverse rename. |
| The process ends after `swapping` is recorded, even before the first rename, and before the admission mark, or a reversal fails | Starts refuse. The next run reads the directories and the recorded phase. It finishes the swap forward, or `--rollback` reverses it; once a reversal is recorded it only reverses. |
| The cutover is reversed before the admission mark | Restore the 17 recovery pair. Validate the preserved 17 cluster with vector 0.8.7 (cluster ID, authentication, binaries and the extension version as recorded) before admitting writes. The indexed search runs after the service starts, except when a fresh run fails before it logs a rename, which moved nothing. |
| Admission marked | No automatic rollback. Repair forward. `--rollback` refuses unless `--discard-writes-since-upgrade` is given. It then reverses the renames and restores the 17 pair, and every write made on 19 is lost. |
| `--rollback` after `swapping`, a reversal with a rename logged, or a resumed run's swap that failed before a rename was logged, has put 17 back | Keep the 19 copy beside it until a later run has stopped the service and 17 and is about to copy again. |
| Existing index damage survives the copy | Rebuild an index that amcheck reports from validated heap data on the private target, then check it again and compare exact results before admission. HNSW has no amcheck check. The recall check bounds the loss on 20 queries per index (step 4): a floor of 0.95, or 0.02 under the 17 figure where that is lower. Damage that 17 already had passes where 17 was measured, and where it was not, when the queries still reach 0.95; damage that no query reaches is not seen. The job names each index 17 answered under 0.95, and `REINDEX` rebuilds it. A recall below the bar, or any other failed comparison, discards the target. |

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

Add target selection and recovery checkpoints with failure tests first. Exercise new and upgraded installs on Linux and macOS. Windows follows in a later release with the same proof on native Windows. Verify the relocated server and libraries, clean uninstall boundaries, interrupted upgrade recovery and retained 17 repair behavior. Test ordinary CLI installation, refresh and cold restart on 17. Every 17 install on an older patch of the 0.8 line moves to the 17.12, pgvector 0.8.7, pg_background 2.0.5 variant of `engine-service-v1.0.2`, with or without pg_background, unless an operator's override holds it. Test that the previous tree and recovery pair stay until the new server starts, come back when it does not, and that the 0.8.7 recovery pair is held afterwards. Test refusal of conflicting overrides and a tablespace added between inventory and drain. Interrupt the copy, each rename in both directions and the point between the last rename and admission, then run again. While the job lives, every other start must be refused from the drain until admission is durable, and during a reversal. After a crash before `swapping` is recorded, the next start must discard the target and start 17 with identical row digests. From `swapping` to admission, an interrupted run must leave starts refused until the job resumes or rolls back. A forced validation or engine check failure must leave no swap and 17 starting with identical row digests. `--finalize` must refuse when the backup does not restore or its row counts differ. After the admission mark, a plain rollback must refuse and a write made on 19 must survive. Exercise service restart with PostgreSQL already running behind the fence. Verify normal restart and CLI rollback respect the recorded phase and the admission mark. Rehearse from an 8.11.0 install on 17, including the rollback leg.

### Phase 2: Operational activation

#### Step 4: Managed activation, owned by Bob

After design acceptance and release of the qualified linux-arm64 build, hand Bob its digest, extension manifest, search results and worker recovery evidence. Require separate approval for rehearsal and for activation. Verify the qualified digest on the intermediate 17 service and the 19 target.

Follow the accepted Conexus RDR-009 switching and return procedures. Verify the target identity and search results on the host before starting the engine. Check engine and audit behavior before repointing. Keep `live-db.conf` pinned to 17 until after the edge moves. A return to 17 after `stanza-upgrade` requires the tested fallback repository and a full backup there before clients return.

#### Step 5: Day two

Monitor startup, authentication, task workers, audit events, recall, latency, failed searches, index growth and restore freshness. Keep rollback artifacts until the owner signs off on the restore and retention policy.

## Test Plan

### SQL and access control

- [PostgreSQL 18](https://www.postgresql.org/docs/18/release-18.html) changes the error code for restricted deletes. On a populated registry key exercise a parent delete and a dangling insert separately. Require rollback, stable HTTP responses and no cross-tenant data disclosure. `SqlConstraints.java` recognizes 23503 while `HttpUtil.java` handles class 23. Do not map every 23001 to a missing parent.
- Run manifest updates and deletes as the non-owner service role with row-level security forced. Give two documents in tenant A the same chunk and give tenant B the same hash. Move one A reference to a different chunk. The statement-level AFTER trigger must record the dropped key in A even while the other A document still references it. Start from a key with no record: the trigger records a dropped key whatever the age of the chunk's last write, but leaves a record that is under an hour old as it is. B's manifest and timestamps must remain unchanged.
- Check cleanup eligibility in a fresh transaction after each change. With zero grace on an active collection, `nexus.chunk_is_reapable` must return no row while either A reference remains. After deleting the last A reference, it must return true for the same chunk in that control. In normal operation the grace period and quarantine exclusions still apply. A timestamp alone never authorizes cleanup. See the [shared-chunk evidence](evidence/rdr-272/README.md#service-and-ownership-probes-on-the-same-digest).
- Verify role and tenant scope after a denied cross-tenant write, after rollback and on reuse of the connection. PostgreSQL 18 uses the role active when the trigger event was queued.
- [PostgreSQL 19](https://www.postgresql.org/docs/19/release-19.html) changes empty JSON arrays. Exercise empty responses and confirm schema and serialization. Check authentication settings, removed options, memory and worker budgets, locale-sensitive text, COPY paths and generated SQL against both release notes. Test pooled reconnects, concurrent background work, failed worker startup and audit logging. Evaluate the [pg_background 2.0.5 worker PID fix](https://github.com/vibhorkum/pg_background/releases/tag/v2.0.5) separately.

### Physical integrity and retrieval

- Review all skipped minor releases, including [17.6](https://www.postgresql.org/docs/17/release-17-6.html), [17.11](https://www.postgresql.org/docs/17/release-17-11.html) and [17.12](https://www.postgresql.org/docs/17/release-17-12.html). Inventory physical indexes by database, leaf, access method and operator class. Resolve historical GIN page-split and vacuum exposure even on a now-patched server. Check GiST trigrams, unconstrained bpchar, affected BRIN and TOAST indexes and locale changes. Recompute affected stored text vectors and rebuild affected indexes. Require disposition for every suspect index and, for the managed service, a fresh full backup (the local one-hop migration takes none before the copy).
- The local 17 patch refresh is not that migration, and its index disposition is REINDEX only on evidence. The fixes in the skipped releases (pgvector 0.8.3 HNSW vacuum corruption, PostgreSQL 17 GIN vacuum and posting-tree fixes) stop new damage and do not repair old damage, and the Linux and macOS 17 bundles carry no amcheck to look for it in advance. The Windows 17 bundle carries amcheck 1.4, which the refresh does not run. A user sees evidence as an error that names an index, or reports index corruption or an unreadable block, in `postgres/pg.log` under the config directory or in the engine log on a search, a write or a vacuum, or as a search that misses a document known to be stored. Then run `nx backup` and `REINDEX INDEX CONCURRENTLY` on the named index, with the bundle's `psql` as the admin user recorded in `pg_credentials`. The refresh itself runs no REINDEX and takes no backup.
- Hold corpus, embeddings, filters, SQL shape, concurrency and engine settings fixed within each cohort. Record the actual plans on each pair. Compare exact results with deterministic tie handling. Measure recall@k against exact search, returned counts, distance thresholds, p50/p95/p99 latency, timeouts and memory by cohort. Test filtered, sparse, empty, multi-collection and per-leaf paths, insert/delete/vacuum and rebuild. Require identical exact results and no isolation failures. The serving budgets bind the single-statement route, run with `NX_SEARCH_PARTITION=off`; set recall, latency, timeout and memory budgets for it before measurement. Missing or missed serving budgets block release. Evaluate partition search, on by default from 2026-12-22, separately. The plan was that a missing or failed D4 blocks its enablement while the serving route can still qualify, and that a passing D4 at the settings specified in RDR-270 comes first. `engine-service-v1.0.2` shipped with partition search on and without a D4 run on that candidate, and with the serving p50 budget missed on the 0.1% filter and on a filter that matches nothing. Both are recorded as known findings (F11 and F12 in the 8.11.0 entry of CHANGELOG.md). Sam accepted F12 for 1.0.2, which waived the missed-budget block for that release (T2 `nexus/sam-ruling-findings-102-corrected-2026-12-24` [65749], and the F12 entry of the 1.0.2 known-findings manifest).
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
- [x] Copy 17 with vector 0.8.x directly to 19 with 1.0.0 and update the extension on the target, on linux-amd64, linux-arm64 and mac-arm64 (Amendment 2026-12-25: the spike on linux-amd64 and mac-arm64, the 14-cell harness on all three).

### Engine release requirements

- [ ] On the same release candidate in Step 2, test wrong-cookie and detached-PID failures with a blocked sibling. Verify error propagation, cancellation, same-run resume and replay without duplicate writes.
- [ ] On that candidate, inject an overlapping SQL retry before worker exit and verify that its success cannot advance the migration. Require the normal caller to wait for worker exit before retrying. Verify finalization with zero pending chunks, reconciled totals and a repeat without additional writes.
- [ ] Match the linux-arm64 digest across the 17/0.8.7, 17/1.0.0 and 19/1.0.0 runs in Step 2. Hold release and managed deployment on any missing, failed or mismatched result.
- [ ] Pass the real service matrix including tenant access, trigger effects, HTTP errors, code generation and operational roles.
- [ ] Pass the serving route’s (`NX_SEARCH_PARTITION=off`) retrieval budgets and complete the index and backup inventory.

### Local shipment requirements

- [ ] Prove native installation, bundle retention, restart, failure recovery and explicit migration on Linux and macOS. Windows migration ships in a later release after the same proof there.

### Managed activation requirements

- [ ] After the qualified release, complete the separately approved Conexus RDR-009 rehearsal with the same digest. Prove restore, fencing and rollback before requesting activation.

## Revision History

- 2026-12-21. Separated the engine qualification from the database rehearsal and recorded the outstanding release evidence.
- 2026-12-21: Gate round 1 — BLOCKED (2 Critical, 4 Significant, 2 ship-blocker(s)); critique `nexus_rdr/272-gate-critique-2026-12-21-r1`.
- 2026-12-22: Gate round 2 — PASSED (0 Critical, 1 Significant, 0 ship-blocker(s)); critique `nexus_rdr/272-gate-critique-2026-12-22-r2`.
- 2026-12-22. Accepted. [ARM64 startup baseline](evidence/rdr-272/README.md#linux-arm64-engine-startup-on-december-22-2026) recorded in `nexus_rdr/272-research-21`. Release qualification remains open.
- 2026-12-22. Aligned the shared-chunk test with the observed distinction between a dropped reference and eligibility for cleanup. See `nexus_rdr/272-research-23` and `nexus-qouqu.1.5`. The release gates remain in force.
- 2026-12-23. Recorded the local 17 refresh as built (nexus-lyfv5). Sam ruled that every 17 install takes the latest 17 bundle (T2 `nexus/sam-ruling-pg17-latest-bundle-2026-12-23`, [64624]) and that the accepted plan to keep 17 stands (T2 `nexus/sam-ruling-engine-1.0.0-keep-pg17-retention-2026-12-23`, [64627]). `engine-service-v1.0.0` failed qualification and is not published; the PostgreSQL 17 variant comes from `engine-service-v1.0.1`. Added the start-before-discard rule for a swapped bundle and the local index disposition. The catalog keeps extension version 0.8.2 under the 0.8.7 library.
- 2026-12-25. Amendment: a local install moves to 19 in one copy, with the Step 3 layout, retention, fence and decisions D2 to D9. Sam's ruling, T2 `nexus/sam-ruling-pg19-decisions-2026-12-25` [66381]. The accepted text is kept on the fence from the drain, the service check before admission and a restored backup before the source is dropped. The PostgreSQL 17 variant now comes from `engine-service-v1.0.2`. See "Amendment 2026-12-25".
- 2026-12-26. The text brought to the reviewed code before merge: groups the engine cannot search are omitted from the pre-swap search and accepted on a catalog read and SQL vector evidence, the 19 bundle is staged before the fence, a catalog from a real 0.8.2 library is tested, and a rollback's disk cost names the staged tree and archive.
- 2026-12-26. Wording brought to the code after the second confirmation reviews: the dead-run order, the failure table, the prechecks, the fixed locale, the omitted-group and reaper wording, D7 as the release ships it, and the route the serving budgets bind, with what `engine-service-v1.0.2` shipped without.
- 2026-12-26. Wording brought to the code after the third review round: the fence's starters and the job's own, the `swapping` boundary for abandonment and for the kept 19 copy, the refusals after the fence, the first release's prompt as D2, the 14-cell harness record, and the F12 acceptance. A swap reversed in a fresh run is now followed by the search check on 17.
- 2026-12-26: Gate round 3: PASSED (0 Critical, 4 Significant, 0 ship-blocker(s)); blob `697b5167b583` (gate record nexus_rdr/272-gate-latest; the critique read `21095fbdb7d2`); critique `nexus_rdr/272-gate-critique-2026-12-26-r3`.
- 2026-12-26. After the gate: what a rollback and a failed run keep, the 14-cell runs on three platforms, and residuals S1, S3 and S4 (the recall check's limit, what finalizing costs, and the way on after a failed check).
- 2026-12-26. D7 amended by Sam (T2 `nexus/sam-ruling-pg19-d7-platform-hold-2026-12-26` [68031]): the second and third retirement steps apply to a platform only after that platform's migration has shipped in an earlier release. The text brought to the code on failed checks (a rebuild is advised only for a measured low recall), on what the recall check bounds, and on which runs keep the 19 copy.
- 2026-12-27. `--finalize` refuses, removing nothing, when less than 1.1 times the data directory and 1 GiB more is free under the config directory, after it removes what a killed restore check left there; the scratch cluster sets `max_wal_size` to 128MB. What the recall check does and does not catch, restated.

## References

Nexus T2 records the original gate blobs, acceptance commit and local backport in `nexus_rdr/272-publication-provenance`. It holds the handoff at `nexus/pg19-pgvector-s3vectors-handoff-2026-12-19`, the agreed gates at `conexus/pg19-cloud-rdr-contract-and-gates-2026-12-19`, cloud inventory at `conexus/pg19-cloud-facts-for-astra-2026-12-19` and research at `nexus_rdr/272-research-1` through `272-research-23`.
