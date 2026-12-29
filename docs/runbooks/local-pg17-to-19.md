# Upgrade a local PostgreSQL 17 cluster to 19

Use this procedure for a Nexus-managed local cluster on Linux, macOS or Windows x64.
**Schedule downtime for the copy and validation.** The storage service is
down during the migration, so search, indexing, memory, scratch and tuples
all stop. You can postpone it and keep working on PostgreSQL 17.

On Windows, use the same Windows account that created the cluster. Close
Explorer windows and terminals inside the data and bundle directories.
If another process keeps a file open, the swap may stop after several
retries. Check `--status` before resuming. Keep both clusters in place.
For an older source, follow [A local cluster older than PostgreSQL 17](local-cluster-older-than-pg17.md).
Managed service operators use a separate deployment procedure.

## Plan the outage

Run as the account that owns the installation. Start with the local service
running and idle. Pause indexing jobs and other writers.

```bash
nx doctor
nx daemon service pg-upgrade
nx daemon service pg-upgrade --check-only
```

The command without flags shows the plan: sizes, free space, the prechecks
and an estimate of the copy time alone. The check runs `pg_upgrade --check` against a temporary
target without switching clusters. Leave out `--old-bin` for a 17 source.

* **Disk.** Both data directories and both binary trees stay on disk until
  you finalize. Budget roughly twice the current data size in total, plus
  the bundles. The free-space check on the data volume requires 1.1 times
  the current data size plus the extracted 19 bundle and 1 GiB. A 19 copy
  that an earlier rollback left counts as free for the new copy, though the
  bundle has to fit before that copy is removed. A run that fails or rolls
  back keeps the downloaded 19 archive in `service/pg19-pending`, and a
  rollback after the switch also keeps the unpacked 19 binaries at
  `pg-bundle.next`; both stay for the next attempt. Allow 256 MiB for
  working logs. Separately reserve room for a backup and a temporary
  restore of the Nexus database. Finalizing restores that backup into a
  scratch cluster under the config directory while both clusters are still
  there, so budget about three times the data size plus the archive by
  then. The plan names what the restore needs, and `--finalize` refuses,
  removing nothing, when less than 1.1 times the data directory plus 1 GiB
  is free under the config directory. Running out during the restore can
  stop the running PostgreSQL 19.
* **Time.** The plan's figure is a lab speed scaled by the size of your
  data, for the copy alone. A 918 MB lab cluster took about 3 to 4 seconds
  to copy. Reading the source, collecting
  statistics, checking indexes and comparing searches add downtime. A
  store with many indexes can spend longer checking them than copying data.
* **Refusals.** Resolve each reported issue before retrying. Use refreshed
  bundled 17 binaries and clear `NEXUS_PG_BIN` and `NEXUS_PG_BUNDLE` overrides.
  The data and bundle directories must be movable. Symlinks, mount points,
  external tablespaces, prepared transactions or replication slots need
  attention. Consult the database owner before changing transactions or replication.
* **Configuration.** Save any local tuning. The job reports custom lines
  from `postgresql.conf` and `postgresql.auto.conf` that it leaves behind.
  Review them for 19 before reapplying them. The managed setting for
  `max_locks_per_transaction` on 19 is 256.

You can run [`nx backup`](../operations/backup-restore.md) before starting.
The job never makes a backup for you. Finalization requires a separate
backup taken after the switch.

## Make the copy and verify it

On an attended `nx upgrade`, review the offer and answer **y** to proceed.
The default **N** postpones the move. Unattended runs, `--auto` and
`--dry-run` leave it pending. To run the job directly instead, use

```bash
nx daemon service pg-upgrade --apply
```

The job stops the engine, records the source data and search results, then
stops PostgreSQL. It checks compatibility again and runs `pg_upgrade --copy`
in one hop. It upgrades pgvector to 1.0.0 on the private 19 copy and refreshes
statistics. The original cluster keeps its extension version.

Before switching, the job compares row counts and searches and checks index
integrity. An index that fails an integrity check can be rebuilt with
`REINDEX` on the private copy and checked again. HNSW searches are compared
with exact results. There is no routine rebuild of all vector indexes.

The pinned engine then starts privately on 19. It checks readiness, version,
catalog access and searches by embedding model. A group omitted from HTTP
search needs a successful catalog read and a passing SQL vector comparison.
A failed check stops the switch.

The job moves the old data and binaries aside, promotes the new pair and
records **admission** before starting the public service on 19. Admission
is the point after which rollback can lose writes. The data path in
`pg_credentials` stays the same.

```bash
nx daemon service pg-upgrade --status
nx doctor
```

Look for `retained`, confirm the service is healthy and try a familiar
search. Keep the old copy until you are satisfied with the result.

## When a check fails

A failed check rolls the run back, and PostgreSQL 17 stays in use. The recall
check bounds what the move can lose on the queries it runs, 20 stored vectors
per index: each HNSW index must reach 0.95 recall, or its own recall on 17
less 0.02 where that is lower. It does not look for damage as such. Damage that
17 already had passes where 17 was measured, because the copy is held to 17's
own figure. An index with no figure from 17 must reach 0.95, so damage passes
there when the queries still reach it. Damage that no query reaches is not
seen. The job names each index that 17 answered under 0.95;
`REINDEX INDEX CONCURRENTLY` rebuilds it, before or after the upgrade.

The message says which of two ways applies, and `nx upgrade` prints the
failure again above its offers until a later attempt gets past the prechecks.

**Every failure is a measured low recall.** Each reads
`hnsw_recall <database> <index>: recall@10 ...`. Rebuild each index the
message names on PostgreSQL 17 and run `--apply` again. PostgreSQL 17 has to be
running: if it is not, run `nx daemon service start` first. Run the command
once for each index, with its database and name from the message.

```bash
CFG="${NEXUS_CONFIG_DIR:-$HOME/.config/nexus}"
PORT="$(sed -n 's/^PG_PORT=//p' "$CFG/pg_credentials")"
PGPASSWORD="$(sed -n 's/^PG_SUPERUSER_PASS=//p' "$CFG/pg_credentials")" \
  "$CFG/pg-bundle/bundle/bin/psql" -h 127.0.0.1 -p "$PORT" -U "$USER" \
  -d '<database from the message>' \
  -c 'REINDEX INDEX CONCURRENTLY <index from the message>'
```

If the check fails again, or the message names no index, stay on 17, answer n
when `nx upgrade` offers the upgrade, and report the failure with the logs.

**Any other check**, a recall that could not be measured included: stay on 17,
answer n when `nx upgrade` offers the upgrade, and report the failure with the
logs. There is no dump-and-restore route to 19. An engine check that could not
start, for want of an embedder or an engine, names its own fix instead.

## Recover after an interruption

Run `nx daemon service pg-upgrade --status` first. Read `job.phase`, the
recorded phase, in the JSON output. The top-level `phase` is the step the
last command was on. A heartbeat alone cannot tell you which cluster is safe
to start. Wait for a running job to finish before issuing another command.

| Recorded phase | What to do once the job has stopped |
|---|---|
| `planned` | Nothing is fenced yet, so a service start leaves the record as it is. Correct the cause and rerun `--apply`. |
| `fenced`, `staged`, `copied`, `validated` | Keep the logs and correct the cause. Run `nx daemon service start`: it abandons the dead run and brings 17 back. Then rerun `--apply` when you are ready; `--apply` alone also discards the incomplete copy and starts again from 17. |
| `swapping`, `swapped` | Normal startup is blocked. Use `--apply` to finish the switch or `--rollback` to return to 17. |
| `admitted` | Use `--apply` to finish starting and checking 19. Assume writes are possible even if the previous start reported an error. |
| `retained` | Keep running 19 while you verify it. If finalization already started, resume with `--finalize`. If part of the kept 17 copy is missing, rollback and finalization both refuse it; `nx upgrade` names the paths it belongs at. |
| `rolling_back` | Resume with `--rollback`. |
| `rolled_back` | Verify 17 with `nx doctor` before trying again or [reclaiming space on 17](#reclaim-space-on-postgresql-17). |
| `finalized` | The migration is complete. The retained 17 copy is gone. |

If the record is unreadable or conflicts with the directories, stop.
Preserve `service/pg-major-migration.json`, the logs and all copies for
diagnosis. Do not rename directories by hand or bypass the startup guard.
For manual recovery from a dump, follow [Restore into a scratch cluster](pg-dump-restore.md)
and verify the restored data before replacing anything.

## Return to 17

Before admission, run `nx daemon service pg-upgrade --rollback` to reverse
the switch. The job checks the restored binaries, cluster identity and
authentication before reopening 17.

**After admission, returning to 17 loses every write made on 19.** Prefer
repairing 19. Stop writers and preserve any data you need first. Only if
you accept that loss and finalization has not started, run

```bash
nx daemon service pg-upgrade --rollback --discard-writes-since-upgrade
```

Verify the service with `nx doctor` and a search.

### The PostgreSQL 19 copy a rollback leaves

A rollback after the switch keeps the 19 cluster at `postgres.next` and its
binaries at `pg-bundle.next`. The plan and `--status` report the size of the
kept data copy as reclaimable space (`job.reclaimable_bytes`), and
`nx doctor` mentions it. It costs about one extra cluster of disk until the
next `--apply`, which removes it after the service and PostgreSQL 17 are
stopped, just before it makes a new copy. `--check-only` keeps it, and so
does a run that refuses before that point. The unpacked binaries at
`pg-bundle.next` and the downloaded archive in `service/pg19-pending` take
disk as well, and the next run uses them again when they are of the pinned
release. Do not rely on the kept copy as a backup.

## Reclaim space on PostgreSQL 17

If you decide to stay on 17, first check that `nx daemon service pg-upgrade
--status` shows `job.phase` as `rolled_back`. Verify the restored service
with `nx doctor` and a search. **Discarding the 19 copy permanently deletes
any writes stored only there.** Preserve any data you still need first.
If you kept 19 and want to remove the 17 recovery copy, use
[`--finalize`](#verify-a-backup-and-reclaim-space) instead.

Schedule downtime and pause writers. Run these commands in an interactive
terminal. The stop disconnects PostgreSQL clients. The discard command
stops nothing and requires the service, PostgreSQL 17 and the staged 19
cluster all to be stopped.

```bash
nx daemon service stop --with-pg
nx daemon service pg-upgrade --discard-kept
```

Review each path and byte count. The list can include `postgres.next`,
`pg-bundle.next` and `service/pg19-pending`. Press Enter to cancel or
answer **y** to remove the listed files. If interrupted, rerun
`--discard-kept` and check the remaining paths before confirming again.
The command reads the files to verify their contents, so allow time for
large clusters. Keep writers paused throughout cleanup. While cleanup is
incomplete, both `--check-only` and `--apply` refuse to restage the files.
The command refuses cleanup if a path changes or the PostgreSQL 17 data
directory contains links, junctions or external tablespaces. Preserve the files and the cleanup receipt for diagnosis.

After cancellation or successful cleanup, restart the service on 17 and
verify it.

```bash
nx daemon service start
nx doctor
```

## Verify a backup and reclaim space

From the switch to 19 until `--finalize`, the PostgreSQL bundle is frozen, so
an install that does not finalize takes no PostgreSQL 19 patch.
`nx upgrade` and the bundle refresh do not replace the 19 binaries or the
recovery archive, because `--rollback` and `--finalize` work from them.
Once the record reaches `retained`, `nx upgrade` stops calling the migration
pending: it says the upgrade is done and names `--finalize`, also after an
interrupted finalization. While the record is at `swapping`, `swapped` or
`admitted`, it still says pending and names `--status`.

**Starting finalization ends the rollback window.** First run the service
successfully on 19. Make a fresh backup outside the migration directories
and keep its `.manifest.json` file with it.

```bash
nx backup
nx daemon service pg-upgrade --finalize
nx daemon service pg-upgrade --status
```

By default, the job selects the newest backup whose manifest identifies
the live 19 cluster and dates from after admission. If there is no match,
run `nx backup` first. To select a specific archive, use
`nx daemon service pg-upgrade --finalize --backup PATH`, replacing
`PATH` with the dump file. The same identity and time checks apply.

The verifier checks the archive digest, restores the Nexus database into
a temporary cluster and compares per-table row counts with the manifest.
If verification fails, keep the retained copy, fix the reported problem and
retry. Once verification passes, finalization removes `postgres.pg17`,
`pg-bundle.pg17` and `service/pg17-retained/`. Check for `finalized`.

## Checksums and future releases

The target matches the source checksum setting. If checksums were off,
they stay off. Enabling them later with PostgreSQL 19's
`pg_checksums --enable` is a separate offline operation. Plan another
outage, take a backup and confirm a clean shutdown before doing it.

* **Release N** ships the migration. An attended `nx upgrade` asks while
  17 remains.
* **N+1**, after field testing, is planned to stop routine downloads of new
  17 bundles.
* **N+2** is planned to retire routine 17 bundle support and route older
  clusters directly to 19. Published recovery assets remain available for
  an installation that lost its 17 binaries.

N+1 and N+2 apply to a platform only after that platform's migration has
shipped in an earlier release, so Windows counts them from the release that
brings its migration.

The engine's minimum PostgreSQL version stays at 17 while the managed
service runs 17. The local retirement schedule does not change that floor.

See [RDR-272](../rdr/rdr-272-postgresql-19-and-pgvector-1.md) for the design.
