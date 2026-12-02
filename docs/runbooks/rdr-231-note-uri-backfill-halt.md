# If the RDR-231 note-URI backfill halts startup

**Upgrade the client first.** The `nx daemon service note-uri-pairs` verb that the
local steps below use shipped in client 7.98.0. Client releases
7.88.0 through 7.97.0 carry the backfill without it. A halted engine does not
block `nx self install`, so upgrade the client that way before step 1. If you
cannot, step 1 has a short POSIX fallback for an older client; there is none for
Windows.

**Symptom.** The new engine does not come up. `nx daemon service start` exits 2,
within a few seconds when it starts the supervisor directly and after 60 seconds
when it starts it through an autostart unit (launchd, systemd, Task Scheduler),
and the upgrade's own finish pass reports a service that did not start or is not
answering (see "How the halt first shows up" below for the exact text). The
engine's native log (`~/.config/nexus/logs/storage_service_native.log` on a local
install, the deployment's engine log in the cloud) contains the reason: the
message below appears in it several times, once for each link of the exception
chain, with stack frames between the copies.

```text
RDR-231 note-URI backfill halted and nothing was changed: N live chroma:// note row(s) have a live nx-note:// twin. ...
```

**What it means.** Changeset `note-uri-001-1` rewrites the stored `source_uri` of
every note from `chroma://<collection>/<title>` to `nx-note://<collection>/<title>`
(and, inside an export identity, `nxexp://<target>/chroma://...` to
`nxexp://<target>/nx-note://...`), in `catalog_documents`, `document_aspects`
and `document_highlights`. It stops when one note is stored under both spellings
as two live catalog documents (a pair): the rewrite would give both the same
`source_uri`, which `ux_catalog_documents_live_source_uri` forbids, and RDR-231
does not let a changeset merge documents on its own. `N` counts the
`chroma://` side of each pair.

**Nothing was changed.** The changeset runs in one transaction. The halt rolled
it back whole: no row changed, and row-level security is still forced on all
three tables. Because Liquibase runs before the HTTP server binds, the halted
engine serves nothing, so it cannot run the merge itself. The merge runs on the
previous engine, which still serves the unchanged database. Starting the
previous engine here is allowed: RDR-231 Decision 1 forbids running an engine
below the release over rows the backfill has rewritten, and an aborted backfill
rewrote none. (Changesets of the same engine tag that sit before
`note-uri-001-1` did commit. The previous engine starts over that schema and is
used only to merge, then stopped.)

**1. List the pairs.** The query runs as a role that bypasses row-level security: the
superuser of the nx-managed cluster locally, the operator's diagnostic role in the
cloud. It is the guard's own test, one row per pair.

Locally, run the verb. It works on Linux, macOS and Windows, and while the engine
is halted (the cluster keeps running when the service stops).

```bash
nx daemon service note-uri-pairs
```

It prints the number of pairs, one line per pair (`tenant_id`, `chroma_row`,
`nx_note_row`, `source_uri`), and whether changeset `note-uri-001-1` has run. It
finds the cluster's port, the bundled `psql` (nx never falls back to a host
`psql`), the superuser's name and its password itself. The name is the login name
(`$USER`) on Linux and macOS, or `postgres` for a cluster provisioned from a
process with neither `USER` nor `LOGNAME`; on Windows it is `nx_` plus the first
16 hex digits of the SHA-256 of the service account's SID (`windows_superuser_name`
in `src/nexus/db/pg_provision.py`). The password is `PG_SUPERUSER_PASS` in
`<config>/pg_credentials` (`~/.config/nexus` unless `NEXUS_CONFIG_DIR` says
otherwise). It goes to `psql` only in that child's environment, never on a command
line and never to the screen. On a managed or cloud install there is no local
cluster: the verb says so and exits 1, and the cloud steps below apply.

A cluster that predates `PG_SUPERUSER_PASS` was `trust` with no password. The
supervisor converts it to `scram-sha-256`, with a generated password written to
`pg_credentials` (`harden_cluster_auth`), the first time it provisions the cluster,
and it does that before it starts the engine, so by the time you see this halt the
key is there. If `pg_credentials` still has no `PG_SUPERUSER_PASS` line, nx refuses
to loosen `pg_hba.conf` (`PgAuthLockedError`), and the verb reports that the role
was refused. Restore the key from a backup of `pg_credentials`, or reset the role's
password in single-user mode and record it there (the exception's message has the
steps).

**An older client (Linux and macOS only).** Open a session as the superuser and paste
the query below at the psql prompt. The role is `$USER`, or `postgres` (see the
verb's account above); the password and port are in `pg_credentials`, and the
password is set for that one command without printing it.

```bash
CFG="${NEXUS_CONFIG_DIR:-$HOME/.config/nexus}"
PGPASSWORD="$(sed -n 's/^PG_SUPERUSER_PASS=//p' "$CFG/pg_credentials")" \
  "$CFG/pg-bundle/bundle/bin/psql" -h 127.0.0.1 \
  -p "$(sed -n 's/^PG_PORT=//p' "$CFG/pg_credentials")" -U "$USER" -d nexus
```

In the cloud, run the query below as the operator's diagnostic role, or paste it
into any session that bypasses row-level security. It is the query the verb runs.

```sql
WITH o AS (
  SELECT tenant_id, tumbler, source_uri,
         CASE WHEN starts_with(source_uri, 'chroma://')
              THEN 'nx-note://' || substr(source_uri, 10)
              ELSE regexp_replace(source_uri, '^(nxexp://[^/]*)/chroma://', '\1/nx-note://') END AS new_uri,
         CASE WHEN starts_with(source_uri, 'chroma://')
              THEN split_part(substr(source_uri, 10), '/', 1)
              ELSE substring(source_uri from '^nxexp://[^/]*/chroma://([^/]*)') END AS coll
    FROM nexus.catalog_documents
   WHERE deleted_at IS NULL
     AND (starts_with(source_uri, 'chroma://') OR source_uri ~ '^nxexp://[^/]*/chroma://'))
SELECT o.tenant_id, o.tumbler AS chroma_row, t.tumbler AS nx_note_row, o.source_uri
  FROM o
  JOIN nexus.catalog_documents t
    ON t.tenant_id = o.tenant_id AND t.deleted_at IS NULL AND t.source_uri = o.new_uri
 WHERE NOT (starts_with(o.coll, 'rdr__') OR starts_with(o.coll, 'docs__') OR starts_with(o.coll, 'code__'))
 ORDER BY o.tenant_id, o.tumbler;
```

**2. Merge each pair on the previous engine.** The merge moves identity, not
content. In one transaction it clears the duplicate's `source_uri`, gives that
`source_uri` to the canonical only if the canonical has none (a canonical that
already has one keeps its own), sets the duplicate's `alias_of` to the canonical,
and re-points the duplicate's links at the canonical (`CatalogRepository.mergeDocuments`).
It touches only `catalog_documents` and `catalog_links`: it does not move the
duplicate's chunks and does not change either row's collection.

Compare the two rows of a pair before you merge, because you cannot after.
`nx catalog show <tumbler>` follows `alias_of`, so once the merge has run, showing
the duplicate prints the canonical's card. Before the merge, run it on both rows
and compare `Chunks`, `Collection` and `Indexed`, and read the text each row holds
(`nx store list` lists the notes with their IDs; `nx store get <id>` prints one).
Keep, as the canonical, the row whose text you want. That is usually the
`nx_note_row` (the newer write), but a note stored by `nx store put` before the
upgrade has its chunks on the `chroma_row`, and a `nx_note_row` registered without
content shows `Chunks: 0` and an empty `Collection`. Merging the chunk-holding row
into such an empty one leaves the note's lookups resolving to a row with no chunks.

Then merge the other row (the duplicate) into the one you keep, in the tenant that
owns both. The CLI call is `nx catalog merge <duplicate> <canonical>` and the
engine route is `POST /v1/catalog/merge` with
`{"duplicate": "<tumbler>", "canonical": "<tumbler>"}`. Run
`nx daemon service note-uri-pairs --check` again: it must exit 0, meaning no pair is
left (exit 3 lists the pairs that remain). In the cloud, run the step 1 query again:
it must return no rows.

If both rows have chunks, the merge does not combine them. The duplicate stays a
live catalog row, and a chunk is live while any live document owns it (a manifest
row in the chunk's own collection; `nexus.chunk_live_owners`, which does not look
at `alias_of`). So the duplicate's chunks still come back from `nx search` and
`nx store get`, and still appear in `nx store list`, next to the canonical's. If
you would rather keep both versions, do nothing: the other version stays
searchable under its own tumbler.

To drop the other version's chunks from reads, delete the duplicate after the
merge with `nx catalog delete <duplicate>`. It tombstones only that row (the
engine does not follow the alias for a delete). Chunks that no other live document
owns then stop appearing in search and `store get`; a chunk with identical text in
the same collection that the canonical also owns stays. The chunks remain stored:
`nx catalog restore <duplicate>` brings them back until `nx catalog purge-trash`
reclaims them after its grace window. The confirmation prompt prints the
canonical's title next to the duplicate's tumbler, because the prompt resolves
through the alias; the tumbler is what is deleted.

**3. Restart on the new engine.** The backfill then passes. Three checks that it
did:

- `nx daemon service status` lists `service_release_version` as the new engine's
  version (the `REQUIRED_ENGINE_VERSION` in `src/nexus/engine_version.py`).
- `nx daemon service note-uri-pairs --check` exits 0 (no pair) and its last line is
  `Changeset note-uri-001-1: EXECUTED`. That line reads `not run` while the backfill
  has not run. (It reads `public.databasechangelog`: Liquibase's own tables are in the
  `public` schema, not `nexus`. In the cloud, `SELECT id, exectype FROM
  public.databasechangelog WHERE id = 'note-uri-001-1'` returns the same row.)
- `nx catalog show <the canonical>` prints `URI:` with an `nx-note://` spelling.

## Cloud

1. Keep, or put back, the previous engine release (`engine-service-vX.Y.Z`, the
   tag the cloud ran before this deploy) serving the tenants. A deploy that
   halted at the changeset never replaced it if the old instance was kept until
   the new one reported healthy; otherwise redeploy the previous tag.
2. Run the query from step 1, then step 2 per tenant with that tenant's token
   from a cloud-mode box. The pre-tag census counts these pairs ahead of the
   deploy, so a halt in production means the census was skipped or the data
   changed since.
3. Deploy the new engine tag again and run the cloud gate.

## Local install

A local install has no operator and no census; the client's pinned engine
(`REQUIRED_ENGINE_VERSION` in `src/nexus/engine_version.py`) is the new one, so
the previous engine is the tag your install ran before the upgrade. Its tag is
in the previous client release's changelog entry (`engine-service-v0.1.165` for
the client release before RDR-231).

```bash
nx daemon service stop                                   # normally prints "already stopped": the supervisor exited with the halted engine. Harmless, and it makes sure nothing is retrying
nx daemon service install-binary engine-service-v0.1.165 --no-pg-bundle   # the PREVIOUS engine tag, binary only
nx daemon service start                                  # previous engine, same database
nx daemon service note-uri-pairs                         # step 1: list the pairs
nx catalog merge <duplicate> <canonical>                 # step 2, once per pair
nx daemon service stop
nx daemon service install-binary <the new engine tag>    # the tag in the new client release's changelog entry
nx daemon service start                                  # the backfill passes; check logs/storage_service_native.log
```

**How the halt first shows up.** On a local install you usually meet it in the
output of the upgrade itself. The first `nx` command after `nx self install` runs
the upgrade-finish pass, which installs the pinned engine and starts it; a halted
engine never answers. What `nx daemon service start` prints in that case
(the lines are a rehearsal's; the first is stderr noise from a box with no
`systemctl`):

```text
Not starting through the autostart unit /home/nexus/.config/systemd/user/nexus-service.service (no_manager: systemctl not found on PATH or at /usr/bin/systemctl, /bin/systemctl); starting the supervisor directly.
Error: Storage service supervisor exited with code 2 before the service became ready.
Schema migration failed on port 47055: 2026-10-29 13:56:09,901 ERROR [main] dev.nexus.service.Main - event=schema_migration_failed error="Liquibase migration failed". Engine log: /home/nexus/.config/nexus/logs/storage_service_native.log
The engine reported: RDR-231 note-URI backfill halted and nothing was changed: 1 live chroma:// note row(s) have a live nx-note:// twin. Start the previous engine binary, merge each pair with POST /v1/catalog/merge, then restart on the new engine. Steps for cloud and local installs: https://github.com/Hellblazer/nexus/blob/main/docs/migration-runbook.md#if-the-rdr-231-note-uri-backfill-halts-startup
Supervisor log: /home/nexus/.config/nexus/logs/storage_service.log
Supervisor stderr: /home/nexus/.config/nexus/logs/storage_service.crash.log
```

The finish pass carries that text, up to its first 1,000 characters, in a `NEEDS
HUMAN` line (wrapped here for the page; the line is one):

```text
NEEDS HUMAN: the storage service did not start (`nx daemon service start` exited 2); the engine
is NOT converged to v0.1.167. Its reason: Storage service supervisor exited with code 2 before
the service became ready. Schema migration failed on port 47055: 2026-10-29 13:56:09,901 ERROR
[main] dev.nexus.service.Main - event=schema_migration_failed error="Liquibase migration
failed". Engine log: /home/nexus/.config/nexus/logs/storage_service_native.log The engine
reported: RDR-231 note-URI backfill halted and nothing was changed: 1 live chroma:// note row(s)
have a live nx-note:// twin. Start the previous engine binary, merge each pair with POST
/v1/catalog/merge, then restart on the new engine. Steps for cloud and local installs:
https://github.com/Hellblazer/nexus/blob/main/docs/migration-runbook.md#if-the-rdr-231-note-uri-backfill-halts-startup
Supervisor log: /home/nexus/.config/nexus/logs/storage_service.log Supervisor stderr:
/home/nexus/.config/nexus/logs/storage_service.crash.log Run `nx daemon service start` to see it
again, read the engine log, and check `nx doctor`. [cycle] stop rc=0: Storage service stopped
(pid(s)=352). | start rc=2: Not starting through the autostart unit
/home/nexus/.config/systemd/user/nexus-service.service (no_manager: systemctl not found on PATH
or at /usr/bin/systemctl, /bin/systemctl); starting the supervisor directly. Error: Storage
service supervisor exited with code 2 before the service became ready. S
```

On a box whose service runs under an autostart unit (launchd on macOS, systemd
on Linux, Task Scheduler on Windows), `start` goes through the unit and waits 60
seconds for the service, so its first line is instead `The autostart unit
<unit> was started but the storage service did not become ready within 60s;
the service manager keeps restarting the unit.` (on Windows: `Task Scheduler
restarts the task when it fails.`), followed by `The supervisor reported:
Schema migration failed ...` and the same `The engine reported: RDR-231
note-URI backfill halted ...` line, then the log paths. Because that start only
timed out waiting, the finish pass cannot tell a halt from a slow migration and
says so: its line reads `NEEDS HUMAN: ... nothing answers yet; the service may
still be migrating ... UNVERIFIED`, with the same reason text. The `The engine
reported:` line is the one that decides it: if it names the RDR-231 halt, the
engine is not migrating, it has stopped, and the steps below apply.

A later `nx daemon restart-stale` installs and starts nothing: the pinned engine
is already on disk, and a stopped service is an ordinary state that command does
not restart on its own. Its engine line is neutral:

```text
engine: installed engine is v0.1.167 (the release dependency); the service is not running (no
discoverable storage-service lease). Start it with `nx daemon service start` (its output names
the reason if the engine halts at startup).
```

It says only that the service is not running. `nx daemon service start` is what
prints the halt, so run it, or read the engine log.

Client 7.88.0 printed `engine: converged` on that line, from the installed binary
alone, and its finish line said the service "restarted but its version could not
be confirmed" with the start output cut at 300 characters, so neither named the
halt. The fix is first in the next client release after 7.88.0. On 7.88.0,
`nx daemon service start` still prints the supervisor's `Schema migration failed
... Liquibase migration failed. Engine log: <path>`; read the RAISE in the log it
names, then follow the steps above.

`install-binary` also swaps the PostgreSQL bundle by default (`--pg-bundle`), and
the previous tag ships the bundle it was built with, which can be an older
PostgreSQL than the one that last opened this data directory. The first call
therefore passes `--no-pg-bundle`: it installs the previous engine binary and
leaves the PostgreSQL you have in place. The second call, for the new tag, takes
the default.

Do not run `nx daemon restart-stale` or any upgrade step between the two
`install-binary` calls: they would put the pinned engine back before the merge. A plain
`nx upgrade` also replaces the extracted PostgreSQL bundle when it lacks pg_background,
but never across a PostgreSQL major version: that swap is refused before anything stops,
so the first call's `--no-pg-bundle` is still what keeps the PostgreSQL in place.
