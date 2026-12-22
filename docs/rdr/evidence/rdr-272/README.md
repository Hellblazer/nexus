# RDR-272 local rehearsal, 2026-12-19

[Accepted decision](../../rdr-272-postgresql-19-and-pgvector-1.md) at Nexus source a5e737e5e6. These observations used newly initialized synthetic clusters. Never run the example DDL on an existing database.

## Native macOS

Use a private temporary root. The source binaries were the cached engine-service-v0.1.214 bundle. Build two other roots with the repository script, setting BUNDLE_PREFIX to a distinct absolute temporary path for each, PGVECTOR_VERSION=v1.0.0 and PG_VERSION first to 17.5 then 19.0. Both passed the builder's relocated psql smoke. The builder used [pg_background v2.0.4](https://github.com/vibhorkum/pg_background/tree/c1db2540408ce4626ea21bc97572ff43b1a19ff3) and [pgvector 1.0.0](https://github.com/pgvector/pgvector/tree/5ffa949c3f286ec8fe3b37ec4c17dd24d2522afc).

Run the following sequence twice in separate directories. Use private Unix sockets with TCP disabled, C locale and UTF8. Initialize 17.5 with default checksums on the first run and explicit --data-checksums on the second. Check pg_controldata. Create extensions vector, pg_trgm and pg_background, then populate the fixture.

```sql
CREATE TABLE probe(i int PRIMARY KEY, v vector(3));
INSERT INTO probe SELECT i, ('['||i||',2,3]')::vector FROM generate_series(1,1000) i;
CREATE INDEX probe_i ON probe USING hnsw (v vector_cosine_ops);
```

Stop 17.5 and start the same data under the second 17.5 build. Run `ALTER EXTENSION vector UPDATE TO '1.0.0'`. Stop it, initialize 19 with matching --no-data-checksums or --data-checksums, and use 19's pg_upgrade with both binary and data paths, first --check then --copy. Start 19, test, stop and restart the intermediate 17 source. At each of the four starts run this in a fresh psql session with ON_ERROR_STOP enabled.

```sql
SELECT current_setting('server_version'), current_setting('data_checksums');
SELECT extname, extversion FROM pg_extension ORDER BY 1;
SELECT (h).pid, (h).cookie FROM pg_background_launch('SELECT 42') h \gset
SELECT * FROM pg_background_result(:pid,:cookie) AS (val int);
SET enable_seqscan=off;
EXPLAIN (COSTS OFF) SELECT i FROM probe ORDER BY v <=> '[1,2,3]' LIMIT 1;
SELECT i FROM probe ORDER BY v <=> '[1,2,3]' LIMIT 1;
```

| Stage | First run | Second run | Worker | Cosine top ID |
|---|---|---|---|---|
| 17.5 + 0.8.7 | off | on | 42 | 1 |
| 17.5 + 1.0.0 | off | on | 42 | 1 |
| 19.0 + 1.0.0 | off | on | 42 | 1 |
| 17.5 + 1.0.0 restarted | off | on | 42 | 1 |

All eight plans used probe_i. Extension catalog versions were pg_background 2.0 and pg_trgm 1.6. Running one successful worker cannot exclude a race when a worker exits early.

## Linux arm64

The Docker rehearsal used the following pgvector/pgvector images. Bring the 17 binaries, libraries and extension files into the 19 image, starting with the 0.8.7 control and shared library. Replace those files with their 1.0.0 equivalents while stopped. Keep the upgrade SQL available. Use disposable directories inside the container, a random SCRAM password and a loopback-only ephemeral host port.

| Tag | SHA-256 |
|---|---|
| 0.8.7-pg17 | b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd |
| 1.0.0-pg17 | 5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061 |
| 1.0.0-pg19 | 982950097fbc56a7e66f3e2a064d767c7421bd58cf879d9ea1e4be403e2bb837 |

Use the native sequence with 17.12, checksums off, no pg_background and the following fixtures in place of the cosine example. First attempt --check against an independently initialized default 19 target. It failed with `old cluster does not use data checksums but the new one does`. A separate 19 target with checksums off passed check and copy.

```sql
CREATE TABLE probe(i int PRIMARY KEY,v vector(3));
INSERT INTO probe SELECT i, ('['||i||',0,1]')::vector FROM generate_series(1,1000) i;
CREATE INDEX probe_i ON probe USING hnsw (v vector_l2_ops);
CREATE TABLE words AS SELECT i, md5(i::text) AS label FROM generate_series(1,10000) i;
CREATE INDEX words_gin ON words USING gin(label gin_trgm_ops);
ANALYZE words;
CREATE TABLE p(i int PRIMARY KEY);
CREATE TABLE c(i int REFERENCES p ON DELETE RESTRICT);
INSERT INTO p VALUES(1);
INSERT INTO c VALUES(1);
```

Run the master from the gate jar (SHA-256 f6f704d4deca2e6bfc06be7d45baa785f1bbf6d5785a14af078a57f4feddb551) over JDBC 42.7.4 with Liquibase 4.29.0 as postgres. Use db/changelog/db.changelog-master.xml and empty Contexts. The repeat run required success on all five starts including a fresh 19 control and the restarted source.

| Observation | 17.12 + 0.8.7 | 17.12 + 1.0.0 | 19.0 + 1.0.0 | Restarted 17.12 + 1.0.0 |
|---|---|---|---|---|
| HNSW iterative scan after LOAD vector | off | strict_order | strict_order | strict_order |
| Delete referenced p row | 23503 | 23503 | 23001 | 23503 |
| Insert c with missing parent | 23503 | 23503 | 23503 | 23503 |
| JSON_ARRAY(SELECT 1 WHERE false) IS NULL | true | true | false | true |
| GIN and sequential count / ID sum | 62 / 339927 | 62 / 339927 | 62 / 339927 | 62 / 339927 |

At each stage the fixture had 1,000 vectors, ID sum 500500 and md5 of comma-separated vector text ordered by ID 964587e75cd730811e8897a593425dc1. With sequential scans disabled, the L2 index returned 123 first for [123,0,1] followed by 122 and 124 in either order. EXPLAIN showed a bitmap index scan on words_gin for `label LIKE '%abc%'`. Compare with index and bitmap scans disabled. Aggregate agreement alone cannot prove set equality.

Upgraded and fresh 19 each had 876 databasechangelog rows. Inventory excluding fixtures found 9 gin_trgm_ops, 13 tsvector_ops and 54 vector_cosine_ops catalog entries, potentially including partition parents. There were 19 restricted deletes, zero restricted updates and seven non-internal AFTER triggers, none deferrable or security-definer. Counts cannot prove schema equality or correct tenant access.

## Worker failure control on macOS 17.5

In a disposable cluster using pg_background 2.0.4, launch SELECT 42 and wait for its valid handle. Construct a test handle with the same PID and cookie incremented by one. Bound the statement to four seconds. Direct pg_background_wait with that handle raised SQLSTATE 55000. Three pg_background_wait_any calls with only the invalid handle and 1 ms timeout each returned NULL. Passing both handles returned the valid one. Detach the valid handle.

The [extension wait loop](https://github.com/vibhorkum/pg_background/blob/v2.0.4/extension/pg_background--2.0.sql) catches per-handle errors. The [coordinator](../../../../service/src/main/resources/db/vendor/dml_utils/changes/procedures/dml_utils_lib/coordinate_migration_chunks.sql) at lines 349–376 polls again on NULL unless cancelled. It has no overall deadline there. An error escaping outcome or detach instead reaches lines 617–639, which attempt a non-cancelling drain for up to 30 seconds per worker and rethrow. Workers can still commit later.

A [chunk](../../../../service/src/main/resources/db/vendor/dml_utils/changes/functions/dml_utils_lib/process_migration_chunk.sql) may fail early when claiming a missing, cancelled or completed boundary. The experiment injected a stale handle. It did not reproduce a natural startup race, run a complete migration or demonstrate an incident in production.

## PostgreSQL 17 rollback and worker qualification, 2026-12-20 UTC

These were disposable macOS arm64 clusters with checksums on, private sockets and no TCP listener. Bob's cloud inventory comes from his read-only check. No managed database was used in these experiments.

### Vector rollback on 17.5 and 17.12

Use separate binary roots for [0.8.7](https://github.com/pgvector/pgvector/tree/f37c13f68b57d2c3472b2214fbcff699d6d34876) and [1.0.0](https://github.com/pgvector/pgvector/tree/5ffa949c3f286ec8fe3b37ec4c17dd24d2522afc) on the same server patch. The 17.5 run used the cached and intermediate bundles above. The 17.12 run used the PostgreSQL source archive with SHA-256 9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55, checked against the published checksum.

1. Under 0.8.7 create the 1,000-row cosine fixture above and a separate witness table with a single row named before. Record the extension version, row count, ordered digest, plan, nearest ID and presence of vector_dims(sparsevec). Stop the server and copy the whole directory, with no external tablespaces.
2. Start the original data under the 1.0.0 build. Run the following commands separately in autocommit mode. Insert a second witness named late after updating and before attempting the reverse. This intentionally simulates reopening writes too soon.

```sql
SELECT source, target, path FROM pg_extension_update_paths('vector')
WHERE (source, target) IN (('0.8.7','1.0.0'), ('1.0.0','0.8.7'));
ALTER EXTENSION vector UPDATE TO '1.0.0';
SELECT vector_dims('{1:1}/3'::sparsevec);
-- Insert the late witness here in the throwaway database.
ALTER EXTENSION vector UPDATE TO '0.8.7';
```

3. Both runs reported the forward path and a NULL reverse path. The new function returned 3. The reverse command failed with SQLSTATE 22023 and left 1.0.0 installed. Both witnesses remained on the updated cluster.
4. Stop the server. Restore the untouched copy to a new directory. Run pg_checksums --check while stopped, then start with the old binaries. Compare the complete sample with the original and issue a new test write.

| Restored observation | 17.5 | 17.12 |
|---|---|---|
| Bad checksums | 0 | 0 |
| Extension and rows | 0.8.7, 1000 | 0.8.7, 1000 |
| Ordered digest of comma-separated i:v pairs | 2b3b81c2404e31064d5706e877a9d052 | 2b3b81c2404e31064d5706e877a9d052 |
| HNSW top ID | 1 | 1 |
| Sparse overload present | no | no |
| Witness after restore | before only | before only |
| New write succeeds | yes | yes |

The restore lost the late witness. The independent return from 19 to 17 above preserves vector 1.0.0. Neither experiment establishes recovery of later writes.

### pg_background 2.0.5 on 17.12

Build PostgreSQL with --enable-injection-points and install src/test/modules/injection_points. Build [pg_background 2.0.5](https://github.com/vibhorkum/pg_background/tree/989b0b453a7c8d98ed07f6bc7baf95bc96bbee93) against its pg_config. In a dedicated cluster only, run `make installcheck PGBG_GLOBAL_INJECTION_TESTS=1` with PG_CONFIG, PGHOST and PGPORT pointing to that test installation. The early-exit fault affects all new workers in that cluster.

All three tests passed. Both fault tests emitted the worker-stopped notice, confirming they exercised the intended branch.

- [Stopped after execution](https://github.com/vibhorkum/pg_background/blob/v2.0.5/sql/pg_background_launch_stopped.sql) held the launcher until the worker finished. The returned PID matched the inserted PID, the helper handle was distinct and both results were consumed.
- [Exited before publishing a PID](https://github.com/vibhorkum/pg_background/blob/v2.0.5/sql/pg_background_launch_early_exit.sql) raised the expected startup error. The helper remained usable and no tracking entry leaked.

Separately create the extension under 2.0.4, stop 17.12 and start the same directory with 2.0.5. The local library hashes differed. The catalog OID stayed 16384 and the SQL version stayed 2.0. In each of two runs, launch 25 batches of four workers returning pg_backend_pid(). Consume by wait_any and compare each result to its handle. All 100 matched per run and zero handles remained after cleanup.

Repeat the stale-cookie control above. Direct wait still raised 55000, wait_any returned NULL three times and a mixed array selected the valid handle. The startup race is covered. The coordinator still needs a bounded response to stale handles.

### Copied GIN index

With 2.0.5 built for both majors and vector 1.0.0, copy 17.12 to 19.0 using the procedure above. Create the 10,000-label GIN fixture on 17 before copying. Install amcheck on 19 and run `SELECT gin_index_check('words_gin'::regclass)`. It completed without error. Materialize indexed and sequential results for the same substring predicate. EXPLAIN showed words_gin. Each path returned 62 IDs. EXCEPT ALL in both directions returned zero differences. This checks one synthetic index and cannot clear historical production damage.

### Coordinator recovery on PostgreSQL 17.12 and 19.0

The local nexus-bba1d backport used the dml_utils v1.26.0 baseline. Nexus T2 records the exact local revisions of both repositories in `nexus_rdr/272-publication-provenance`. A temporary JDBC harness ran the actual DmlUtilsInstaller on each private cluster with pg_background 2.0.5. The initial jar applied 147 dml_utils changesets. The rebuilt jar applied two runOnChange procedures to that installation. No baseline retirement was needed.

Run the public procedure as the migration role with four keyed rows, one row per chunk and two workers. Append a character per update so replay is visible. In the private fixture only, wrap the labelled launch to wait for the first real worker to finish and then either alter its returned cookie or detach its handle. In the recovery test a separate transaction locks row two until the supervisor returns. Release that lock, resume with the same label and repeat the completed call.

| Server | Before, both faults | After, wrong cookie | After, detached PID | Committed before resume → after repeat |
|---|---|---|---|---|
| 17.12 | 57014 at 4 s | 55000 | 42704 | 1 → 4 exactly once |
| 19.0 | 57014 at 4 s | 55000 | 42704 | 1 → 4 exactly once |

The backport regression also reproduced the intermediate failure where a 30-second non-cancelling drain masked the handle error. The fix cancels siblings on failed handle checks. The upstream test uses the newer long-lived worker design and verifies two completed boundaries before resume and all four after. See [upstream PR 315](https://github.com/eyupmiduck/dml_utils/pull/315) and T2 nexus_rdr/272-research-13. A worker that commits after the cleanup deadline remains a separate release rehearsal.

## Late worker commits

On December 21 we tested PostgreSQL 17.12 and 19.0 with the v1.27.0 fixture plus the two SQL changes from upstream PR 315 (T2 `nexus/astra-1reql-combined-20261220`). The tag alone lacks those changes. Wrappers supplied a stale sibling handle and made cancellation fail before signaling the original worker. The worker, five-second wait, detach, writes and retry ran against PostgreSQL. We held row 1 behind an advisory lock and compared the worker's transaction commit timestamp with the time the caller observed the return.

| Server | Retry after worker exit | Retry while row 1 was locked (PST) | Row 1 committed (PST) |
|---|---|---|---|
| 17.12 | Finalized four rows | Returned at 10:42:54.521528 | 10:42:54.574881 |
| 19.0 | Finalized four rows | Returned at 10:43:02.988310 | 10:43:03.047722 |

The original call returned SQLSTATE 55000 and released the processing lock. The overlapping retry committed rows 2 through 4 and returned 00000 with a pending-boundaries notice. Once row 1 committed, all four boundaries were complete but the run still had a null `completed_at` and zero totals. A further call with the same label and parameters finalized four chunks and four rows. The audit showed one write per row after replay. Four cases ran and none skipped. See T2 `nexus_rdr/272-research-14`. The release build still needs both tests.

## Linux ARM64 engine startup on December 22, 2026

The same 0.1.216 executable started on all three fresh databases. Each
run used a private loopback network with no external interface. The image
digest was `sha256:f650fb09687bebe5e1ce78a5926746c21bbe1a06bcb00aacbb0b97e5403276a2`.
The SHA-256 of `/app/nexus-service` was
`58d628fbab804b9cb8dab51d04645e2de00e0accdaa284de7e2cf6408c7938df`.

| PostgreSQL | pgvector | pgAudit | pg_background package | Engine, ddl_utils, dml_utils changesets |
| --- | --- | --- | --- | --- |
| 17.12 | 0.8.7 | 17.1 | 2.0.5 | 877, 77, 147 |
| 17.12 | 1.0.0 | 17.1 | 2.0.5 | 877, 77, 147 |
| 19.0 | 1.0.0 | 19.0 | 2.0.5 | 877, 77, 147 |

For a fresh database, install vector and pg_trgm in public and use the
relocation functions from `db.changelog-test-nonsuper-owner.xml` during
migration. Starting with both extensions in nexus failed on the first
unqualified vector type. Supply both JDBC URLs and the library grants
from `db.changelog-test-dml-utils-roles.xml`. Omitting the grants allowed
health to pass while the engine skipped the libraries.

Each final run checked health, authenticated version and status, both
library installation events, separate non-superuser roles and the
postmaster mappings against the extension file inodes. The SQL version
of pg_background reads 2.0. Record the package and module digest too.
T2 `nexus/astra-272-arm64-baseline-20261222` holds all three manifests.

This measures startup. The release candidate still needs the full Step 2
matrix, including recovery, tenant isolation and retrieval. No managed
trial ran.

### Service and ownership probes on the same digest

All three pairs reached the collection routes after the engine completed
its migration work. Wait for `boot_floor.held` in `/v1/status`. A healthy
engine returned 503 on collection registration before that point.

| Check | 17.12 with 0.8.7 | 17.12 with 1.0.0 | 19.0 with 1.0.0 |
| --- | --- | --- | --- |
| Restricted registry delete, HTTP and SQLSTATE | 409, 23503 | 409, 23503 | 409, 23001 |
| Dangling insert in the SQL fixture | 23503 | 23503 | 23503 |
| HNSW nearest ID before and after reindex | 42, 42 | 42, 42 | 42, 42 |
| Shared chunk stamped after one reference moved | Yes | Yes | Yes |
| Shared chunk eligible for cleanup with a remaining owner | No | No | No |
| Eligible after the last owner left, with zero grace | Yes | Yes | Yes |

The HTTP fixture registered the same collection under two tenants. A
temporary child table referenced only tenant A's catalog row with
`ON DELETE RESTRICT`. The failed request preserved both parents and
returned only an error and SQLSTATE. Deleting tenant B's row then left
A's intact. The memory API returned empty lists and isolated same-title
writes. The admin endpoint refused anonymous access. pgAudit recorded
a fixture insert. The 1,000-row index probe checks one query and cannot
establish retrieval budgets.

**Dropped references and cleanup eligibility.** The vectors-061 change
records each dropped key. The vectors-069 triggers preserve this behavior.
On all three pairs, moving one of two references recorded the dropped
key in that tenant. The vectors-077 function `nexus.chunk_is_reapable`
returned no row while the second reference remained. After the last
reference was deleted, the same function returned true in a fresh
transaction with zero grace on an active collection. The identical hash
in the second tenant remained owned and unstamped. This control isolates
the ownership check. It does not waive the normal grace period or the
quarantine exclusion.

The database session used `nexus_svc`. All three chunk and manifest
tables had forced row security. A cross-tenant insert failed with
insufficient privilege. The session retained its role and original tenant
inside the transaction, cleared its local tenant on rollback and read the
other tenant correctly in a new transaction.

Evidence in T2 includes `nexus/astra-272-arm64-http-20261222`,
`nexus/astra-272-arm64-registry-20261222`,
`nexus/astra-272-arm64-manifest-triggers-20261222` and
`nexus_rdr/272-research-22` through `272-research-23`.
