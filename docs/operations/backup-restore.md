# Backup and restore

This page has two parts. [Local mode](#taking-a-backup) backs up the local engine's whole database with `pg_dump` and restores it by hand into a fresh database. [Cloud mode](#cloud-tenant-backups-managed-mode) backs up your own tenant of the managed service into one `.nxtenant` file and checks it offline.

`nx backup` in local mode writes one file holding the local engine's whole database. It is a verb you run. Nothing runs it for you: `nx upgrade`, `nx doctor`, `nx init`, `nx self`, the hooks and the daemons never call it, and a test fails on a Python import, a subprocess command line or a hook or script line under the repository's code directories that would (it cannot see a command assembled at run time). Bead nexus-f3yqd.4.

There is no automatic backup; this file is the only copy besides the live database. Copy it to another disk or machine.

The rest of this part is local mode. In managed (cloud) mode `nx backup` takes the cloud arm, described [below](#cloud-tenant-backups-managed-mode).

## Taking a backup

```
nx backup                      # ~/nexus-backups/nexus-<UTC yyyymmddThhmmssZ>.dump
nx backup --to /Volumes/Big/nexus-before-upgrade.dump
```

- The engine's Postgres must be running (`nx daemon service start`). The engine itself keeps serving while the dump runs.
- The dump is `pg_dump -Fc` from the Postgres bundle the engine runs, as one repeatable-read snapshot: consistent, every tenant included. The bundle is built without zlib, so the dump is **not compressed**: expect a file about the size of the database.
- It prints the database's size on disk first (tables, indexes and bloat; indexes are not dumped, so the file can be smaller or larger), then the bytes written and the rate while it runs. If the destination disk has less free space than the database occupies it warns and carries on.
- `pg_dump` waits at most 60 s for a table lock. When it gives up (its own error reads `canceling statement due to statement timeout` on a `LOCK TABLE`), `nx backup` fails with a message saying something holds locks on the database, most likely a schema migration the engine is running (`nx doctor` says so); run `nx backup` again once it is done.
- The finished file is checked with the bundled `pg_restore -l` before it is kept. A file that does not verify is removed and the verb fails.
- An existing destination is refused and never overwritten. The dump goes to a `.partial` file next to the destination and is moved into place only when it succeeded and verified; a failure, Ctrl-C, a kill (SIGTERM) or a closed terminal (SIGHUP) removes it. An unwritable or too-long destination is a one-line refusal.
- The default directory is outside the engine's data directory on purpose: a backup inside `~/.config/nexus` goes with the install when it is removed. The file is created readable by you only (on Windows through the same owner-only ACL helper the credentials files use, applied before the first byte is written); a directory it creates is owner-only on macOS and Linux, and on Windows has whatever the parent folder's ACL gives, so choose the folder with that in mind. The file holds all your data; treat it that way.
- At the end it prints the path, the size, the exact restore commands with this machine's bundle path filled in, and where the full runbook is.
- Beside the dump it writes a **manifest**, `<file>.manifest.json`, readable by you only: the dump's SHA-256 and size, the time, the cluster's system identifier and PostgreSQL major, the engine version (when one can be read), the role names, and the row count of every table. The counts are taken in the same snapshot `pg_dump` dumps (`pg_dump --snapshot`), so writes made while the dump runs are in neither. Keep the two files together. A backup whose manifest cannot be made fails, and neither file is left.

`nexus.backup.verify.verify_backup(Path)` is the check a later operation (such as removing an old PostgreSQL copy after a major upgrade) runs on such a pair: it restores the dump into a throwaway cluster of its own and compares the SHA-256, the major and every table's row count with the manifest. It is a Python call, not a command.

## Restoring

There is no `nx restore`: a restore over a live database is destructive, so it is a runbook you follow by hand. The safe way restores into a **fresh database next to the live one** and only then swaps names. Nothing is overwritten until the swap, and the swap moves the live database aside instead of deleting it.

What each step touches:

| Step | Touches |
|---|---|
| 0. Back up the live database | Writes a new file. |
| 1. Stop the engine, make sure Postgres is up | Nothing on disk. |
| 2. Create `nexus_restored` and `pg_restore` into it | Only the new database `nexus_restored`. Fails if one by that name exists. |
| 3. Check for connections, swap names | Renames `nexus` to `nexus_before_restore` and `nexus_restored` to `nexus`, in one transaction. No data is deleted. |
| 4. Start the engine and check | Nothing. |
| 5. Undo (only if you want the old database back) | Renames them back, in one transaction. |
| 6. Drop the database you replaced | **Deletes it for good.** Only once you are satisfied. |

### Before you start

You need five values. `nx backup` prints the first four in its restore commands; they are also on disk:

- `<pg_bin>`: the bundled Postgres `bin` directory, the same one the engine runs: `<config dir>/pg-bundle/bundle/bin`, or the directory `NEXUS_PG_BIN` names. Never a Postgres you installed yourself: the dump's version and extensions (pgvector) belong to the bundle.
- `<port>`: `PG_PORT` in `<config dir>/pg_credentials`.
- `<user>`: the cluster's superuser. On macOS and Linux that is your login name; on Windows it is a role named `nx_` plus 16 hex digits, so take it from the commands `nx backup` printed.
- `<dump>`: the file `nx backup` wrote.
- `<pgdata>`: `PG_DATA` in `pg_credentials`; only the "start Postgres" command in step 1 needs it.

The config dir is `~/.config/nexus` (`%USERPROFILE%\.config\nexus` on Windows), or `NEXUS_CONFIG_DIR` when set. The superuser's password is `PG_SUPERUSER_PASS` in `pg_credentials`; put it in the environment, never on the command line:

```
export PGPASSWORD='<PG_SUPERUSER_PASS>'        # macOS / Linux
$env:PGPASSWORD = '<PG_SUPERUSER_PASS>'        # Windows PowerShell
```

To restore on a machine with no nexus database (a new box, a reinstall), run `nx init` first: it creates the cluster and the roles the dump's grants refer to. Then follow the same steps; the `nexus` database `nx init` made is the one that is moved aside.

### 0. If the live database still reads, back it up first

Run `nx backup` now, to a different file. Step 6 deletes the database you replace, and anything written after the backup you are restoring exists only in that database.

### 1. Stop the engine and make sure Postgres is up

```
nx daemon service stop
```

This stops the supervisor and the engine. In the code, `stop` leaves Postgres running (it says so: "by design"), and Postgres is needed for the steps below. On Linux an autostart unit managed by systemd may end processes the supervisor started when the supervisor exits; that has not been verified here, so check that Postgres is answering:

macOS and Linux:

<!-- nx-restore-commands: posix pg_up -->
```
"<pg_bin>/psql" -h 127.0.0.1 -p <port> -U <user> -d postgres -t -A -c "SELECT 1"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 pg_up -->
```
& "<pg_bin>\psql.exe" -h 127.0.0.1 -p <port> -U <user> -d postgres -t -A -c "SELECT 1"
```

It prints `1`. If it cannot connect, start Postgres alone, with the same arguments the engine's supervisor uses (on Windows, run it from a console you keep open until step 4 is finished):

macOS and Linux:

<!-- nx-restore-commands: posix pg_start -->
```
"<pg_bin>/pg_ctl" -D "<pgdata>" -l "<pgdata>/pg.log" -o "-p <port>" start -w
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 pg_start -->
```
& "<pg_bin>\pg_ctl.exe" -D "<pgdata>" -l "<pgdata>\pg.log" -o "-p <port>" start -w
```

### 2. Restore into a fresh database

macOS and Linux:

<!-- nx-restore-commands: posix restore -->
```
"<pg_bin>/createdb" -h 127.0.0.1 -p <port> -U <user> nexus_restored
"<pg_bin>/pg_restore" -h 127.0.0.1 -p <port> -U <user> -d nexus_restored --exit-on-error "<dump>"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 restore -->
```
& "<pg_bin>\createdb.exe" -h 127.0.0.1 -p <port> -U <user> nexus_restored
& "<pg_bin>\pg_restore.exe" -h 127.0.0.1 -p <port> -U <user> -d nexus_restored --exit-on-error "<dump>"
```

`--exit-on-error` stops at the first problem instead of leaving a half-restored database. If it stops, or you interrupt it, drop `nexus_restored` (the `drop_restored` command in step 6) and read the message before trying again; the live `nexus` database has not been touched.

**This step rebuilds every index, the HNSW vector indexes included, and prints no progress.** On a large database it takes as long as the first index build did (minutes to hours). Do not interrupt it.

### 3. Check for connections, then swap the databases

The rename fails ("database is being accessed by other users") while anything is connected to `nexus`. This prints the number of connections to it; it must be `0`:

macOS and Linux:

<!-- nx-restore-commands: posix check -->
```
"<pg_bin>/psql" -h 127.0.0.1 -p <port> -U <user> -d postgres -t -A -c "SELECT count(*) FROM pg_stat_activity WHERE datname = 'nexus'"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 check -->
```
& "<pg_bin>\psql.exe" -h 127.0.0.1 -p <port> -U <user> -d postgres -t -A -c "SELECT count(*) FROM pg_stat_activity WHERE datname = 'nexus'"
```

The swap is one `psql` command holding both renames, which Postgres runs as one transaction: either both happen or neither does.

macOS and Linux:

<!-- nx-restore-commands: posix swap -->
```
"<pg_bin>/psql" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "ALTER DATABASE nexus RENAME TO nexus_before_restore; ALTER DATABASE nexus_restored RENAME TO nexus"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 swap -->
```
& "<pg_bin>\psql.exe" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "ALTER DATABASE nexus RENAME TO nexus_before_restore; ALTER DATABASE nexus_restored RENAME TO nexus"
```

### 4. Start the engine and check

```
nx daemon service start
nx doctor
```

**The first boot after restoring a backup from an older version runs that version's schema migrations**, as any database of that age would. It can take a long time on a large store and prints "The engine is migrating its database schema" while it does. Do not stop it; stopping restarts the step.

### 5. Undo the swap

To get the database you replaced back, stop the engine again (`nx daemon service stop`), check that `nexus` has no connections (the step 3 check), then run this. It moves the restored database back to `nexus_restored` and the old one back to `nexus`, in one transaction. It only works while the names are as the swap left them.

macOS and Linux:

<!-- nx-restore-commands: posix undo -->
```
"<pg_bin>/psql" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "ALTER DATABASE nexus RENAME TO nexus_restored; ALTER DATABASE nexus_before_restore RENAME TO nexus"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 undo -->
```
& "<pg_bin>\psql.exe" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "ALTER DATABASE nexus RENAME TO nexus_restored; ALTER DATABASE nexus_before_restore RENAME TO nexus"
```

### 6. Drop what you no longer need

Only when the data in `nexus` is what you wanted. This deletes `nexus_before_restore` for good:

macOS and Linux:

<!-- nx-restore-commands: posix drop -->
```
"<pg_bin>/psql" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "DROP DATABASE nexus_before_restore"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 drop -->
```
& "<pg_bin>\psql.exe" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "DROP DATABASE nexus_before_restore"
```

And to throw away a restore you abandoned (a failed or interrupted step 2, or after an undo), delete `nexus_restored`:

macOS and Linux:

<!-- nx-restore-commands: posix drop_restored -->
```
"<pg_bin>/psql" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "DROP DATABASE nexus_restored"
```

Windows (PowerShell):

<!-- nx-restore-commands: win32 drop_restored -->
```
& "<pg_bin>\psql.exe" -h 127.0.0.1 -p <port> -U <user> -d postgres -c "DROP DATABASE nexus_restored"
```

## Why these commands are trustworthy

The commands above are not hand-typed twice. `nexus.backup.pg_backup.restore_sections` renders them, `nx backup` prints the restore commands with the real bundle path, and `tests/test_nx_backup.py` reads the fenced blocks on this page, puts in scratch database names, fills in the placeholders and runs them (the restore, the connection check, the swap, the undo, both drops) against a real dump on a real test cluster, with nothing on PATH. A drift between this page and the code turns that test red. The start-Postgres command is compared with the argv the engine's own start code builds. The Windows blocks are compared with the renderer's output on every platform, but the test executes only the macOS and Linux blocks; the Windows ones have not been run against a real dump.

## Cloud tenant backups (managed mode)

RDR-248, beads nexus-csayy.2 (the engine's routes) and nexus-csayy.3 (the client). A cloud user holds a token, not the database, so the engine writes the backup: it reads ONE consistent snapshot of your tenant and serves it in pages, and `nx backup` joins the pages into one file. It is still a verb you run; nothing runs it for you, and the only-copy sentence above applies to this file too.

```
nx backup                                   # ~/nexus-backups/nexus-<tenant>-<UTC yyyymmddThhmmssZ>.nxtenant
nx backup --to /Volumes/Big/before-move.nxtenant
nx backup --check ~/nexus-backups/nexus-acme-20261112T190000Z.nxtenant
```

### What you need

- A managed install (`nx config` shows a `service_url`) and a **tenant or data token** for your tenant. The engine's operator (root) token is refused by the export routes with `export_scope_forbidden`; the verb says so and names what to use instead (`nx config set service_token <token>`). A data token from `mint_token` is re-minted on its own.
- An engine that has the export routes: engine 0.1.191 or later. The verb reads `tenant_export_supported` from the engine's `/version` first. An engine without it is refused before any session opens, naming 0.1.191. A current engine behind a public edge that does not yet relay that field reads the same way; the refusal says so, and the fix is the edge's allowlist, not the client. The export format is read from the session's own header (`format_version`): an unknown one is refused and the session closed. Who upgrades the managed engine is the operator's decision, not the client's.

### What the file holds

Every `data` and `derived` table of your tenant from one snapshot: the catalog (documents, links, chunk manifests, collections), T3 chunks with their embeddings, T2 notes, plans, document aspects and highlights, taxonomy, the rebuildable telemetry tables, and the `embedding_models` rows the chunks refer to. A sensitive document (RDR-243) is in the file like everything else, and the verb says how many the file holds; the file is created readable by you only (mode 0600; the directory it creates 0700), so keep it that way.

It leaves out operational state: tuples and their claims and deliveries (their ids hash the tenant, so they cannot move), in-flight PDF and re-embed jobs, session scratch (T1), and the request ledger, tier writes, routing events and the other logs. The verb prints this after every run; a CI test checks that the table names behind the list it prints are the engine's own excluded tables (it cannot check the wording of the phrases, so a reclassified table makes CI fail until someone updates the list). No credential is in the file: tokens live in global tables the export cannot read.

### How a run goes

1. `GET /version`: the export flag only (the public edge relays capability fields as booleans; the export format comes from the session header in the next step, and an unknown one is refused). A token with a control character in it is refused before this, without printing it. Then `POST /v1/tenant/export` opens your session (one per tenant). Run one `nx backup` per tenant at a time: a second run replaces the first's session, the two keep replacing each other, and both end saying the engine forgot the export session. The engine holds a read-only snapshot for it and reads no table, so other tenants and tenant creation are not held up.
2. Every table, from its first page, page by page (each page about 16 MB, cut by bytes), each checked on arrival: its SHA-256 and its row count against the engine's headers. A failed page is asked for again from the same key, up to five tries with waits of 1, 2, 4 and 8 seconds. An engine that answers busy (a tenant create holding a lock, or a page still in flight) is waited on for the `Retry-After` it gives, up to about two minutes per request (one last wait can overshoot by one `Retry-After`), without using the tries; a full engine (no free export slot) is waited on for up to five minutes, saying so. When the tries or the wait run out the session is closed, the partial file removed and the verb says to run it again.
3. A token that expires mid-run is replaced (re-minted, or re-read from config) and the SAME page is asked for again: the session belongs to your tenant, not to the token.
4. If the engine forgets the session (it restarted, or the request reached another instance), the verb starts over with a new one, at most twice. A session is also ended by the engine 10 minutes after its last page and 60 minutes after it opened. If that happens, the verb names the 60-minute limit; a tenant whose export needs longer than that fails loudly instead of holding the database's snapshot open (RDR-248 A5).
5. The session is closed (DELETE), the file is checked again from disk, and only then moved into its name. An existing destination is refused, never overwritten, at the start and again at the move.

Ctrl-C, SIGTERM and SIGHUP stop the run, remove the partial file (`.<name>.partial-<pid>` beside the destination) first, and then send a best-effort DELETE so the engine drops the snapshot at once instead of after its idle bound; a second signal during the DELETE cannot leave the file behind. A killed process (SIGKILL) cannot clean up: remove a leftover partial by hand; the engine closes the abandoned session itself, and the next run deletes it first if it is still listed.

How long it takes is the connection's rate: the database reads a large tenant in about a minute and a half; the rest is the transfer (about 6 minutes for 3.8 GB at 10 MB/s). The first cloud run (2026-11-15, a 633 MB tenant of 116,492 chunks) took 59.8 s at 10.6 MB/s; its restore took 555.5 s (RDR-248 Activation Step 2).

### Checking a file

`nx backup --check FILE` reads the file and contacts nothing (no engine, no token, either mode). It checks the frame structure, each page's SHA-256 and row count, each table's count and SHA-256 against the file's trailer, and one SHA-256 over the whole file, then prints the header: tenant, engine version, export format, schema changeset count, snapshot time, and every table with its class, rows and pages. A file that does not verify is refused naming the table at fault, and nothing is printed as OK. A truncated copy (an interrupted download of the file, a full disk) reads "the file is truncated in ..."; a flipped byte in a page, "table X page N: its hash is ...".

The `.nxtenant` layout is described in `src/nexus/backup/tenant_file.py` (a magic, then header, table, page and trailer frames; each page is the engine's own binary COPY stream, kept byte for byte).

### Restoring

`nx backup restore FILE` (RDR-248, nexus-csayy.6) loads a `.nxtenant` file into your own, EMPTY tenant through an engine import session; it can never overwrite data. The local `pg_restore` runbook above is for the local engine's whole database and does not apply to a `.nxtenant` file.

The order, so nothing is lost (RDR-248, nexus-csayy.6 and nexus-csayy.7). The verb refuses a tenant that holds anything but the rows the engine writes itself, and it never creates a tenant (on a local install it mints a short-lived token for the `default` tenant itself, step 5):

1. **The operator runs the current engine** (0.1.192 or later, the first with the import routes). Nobody pins an engine version: a file from an older engine loads when its columns still exist in the engine that receives it with the same types, and the verb prints the schema changeset difference. The engine reports `tenant_import_supported` on `/version`; without it the verb refuses. **A cloud file restores into a local engine when the local engine has every embedding model the file names**: a file with Voyage collections (every cloud tenant's are) needs a local engine that holds a Voyage key (`NX_VOYAGE_API_KEY` on the engine, which makes it serve `voyage-context-3` and `voyage-code-3`). Otherwise the open is refused, before any part is uploaded, naming the model (`embedding_model_not_served` for a Voyage model the engine has no key for, `missing_embedding_model` for a model it has no row for). The check gates Voyage models only: it does not ask whether an engine can serve a local-model (bge) collection. **A cloud file also needs the local engine's embedding profile to be `voyage`** (`NX_EMBED_PROFILE` unset on an engine that holds the key, or `voyage`): the file's `embedding_profile` rows are data, not header, so the open cannot see them, and a keyed engine whose profile is `bge` opens the file, takes the whole upload, and fails the load with `failed: the file's embedding_profile row [...] differs from the engine's own ... (a different profile means the restored vectors do not match this engine's embedder)`. Nothing is written. Set the profile to `voyage` (or restore into an engine that has it), restart the engine, and run the restore again.
2. **The operator sizes the load bound before a large restore.** The engine cancels a load that runs past `NX_IMPORT_LOAD_MAX` (seconds, 3960 unless set) and rolls the whole load back with its staging. Link speed does not matter to this bound, and a rerun fails the same way until the operator raises it on the engine. Measured on a fast test database with fsync off, the load took about 4 ms per chunk (500,000 chunks, a 2.4 GB file: 1,973 s, 69% of it the vector index, 13% verification). The default, 3,960 s, is twice that measured load and is a floor: set the bound to at least twice the expected load, and more on a durable, busy database, so a tenant larger than 500,000 chunks (tenant `nexus` is about 540,000) needs it raised BEFORE the restore. The same run needed about three times the file's size in database disk: step 3 is the operator's check for it.
3. **The operator checks the database has room, BEFORE issuing the restore token.** The database must have at least 3 times the file's size free, on the volume that holds it and its write-ahead log. A load stages the file's rows in temporary tables, writes them again into the tenant with WAL and vector-index maintenance, and the 500,000-chunk run (step 2) needed about three times its 2.4 GB file, a figure that includes the source tenant still in the database: restoring where the source is not, the floor is nearer 2 times the file plus WAL. Keep 3 times as the instruction, because the WAL and index growth are not measured on a durable, busy database. **The engine checks no disk space** (RDR-248 ask `rdr248-import-capacity`, decided 2026-11-14: a byte cap plus this step). What bounds a restore without it: `NX_IMPORT_MAX_BYTES` (8 GiB unless set) refuses a file that declares more at the open, and the same cap is enforced on the bytes staged part by part (not on what the file declares), and one load runs at a time per database. None of these frees disk, so a database short of 3 times the file's size is not restored into: free space or move the database first. A load that does run out of disk fails with the database's own error and rolls back whole (`failed: part ...`, `part_failed`).
4. **The operator creates the empty tenant and issues its token.** Managed service: `nx tenant create NAME` with the operator's token prints the tenant's first token once (`POST /v1/tenants/create` is the route under it). Local engine: the restore loads into the install's own `default` tenant, which must be empty, and needs no token from you (step 5); to restore into another tenant, create it with `nx service token issue --tenant <tenant>`, which prints its first token. The load lands in the tenant of the token, whatever tenant the file came from. Give a managed token only to the person who restores: a restore refuses the operator's root token (`import_scope_forbidden`).
5. **The user restores.** Managed: `nx config set service_token <token>`. Local: nothing to set. The install's own token is the supervisor's root token, which the import refuses, so the verb asks the engine's token route (the one `nx service token issue` uses) for a four-hour `default`-tenant token and sends that; the root token goes to the token route and never to an import route, and the minted token is replaced before it expires and, if the engine rejects it, up to twice more (three mints in all). The token is revoked through the token route (`nx service token revoke`'s route) when the verb ends or aborts, best effort: a failed revoke is logged and changes nothing about the restore, and a verb that is killed cannot revoke, so its token lives until its four-hour expiry (revoke it by hand with `nx service token revoke`, naming its hash from `nx service token list`). A token you export as `NX_SERVICE_TOKEN` that is not the supervisor's is used as it is (for a restore into another tenant). If the mint fails, the verb refuses before it sends anything and says to do it by hand: `nx service token issue --tenant default`, `export NX_SERVICE_TOKEN=<token>` (a local install reads its token from that variable), then run it again. Then `nx backup restore FILE`. Nothing else uses the tenant until the verb reports the outcome: a write made during the upload fails the load at its last check (`failed: tenant not empty: <table>`), nothing is written, and the tenant is then no longer empty, so it needs a fresh one.
6. **The verb** verifies the whole file first, uploads it in parts of at most 8 MiB, commits, and follows the load. The load is one transaction, so it lands whole or not at all. When it ends the verb prints the rows loaded by class, the tables and columns it skipped, and how many soft-reference values were negated or dropped (rows that named a memory, plan or topic that was already gone when the backup was taken keep a negative id, so a second backup and restore keeps them negative).
7. **The operator leaves the engine running.** One load runs at a time on a database. A second restore (any tenant) is told `restore_busy` and keeps its upload staged; creating a new tenant while a load runs is told `tenant_creation_busy` with `Retry-After: 30` and succeeds once the load ends. A token for a tenant that already exists is not delayed.

If your connection drops during the load the engine carries on; the verb reads the status again, and after an engine restart it reads the tenant's restore marker and says the load committed only when the marker names your file. If it prints that the outcome is unknown, the load may still be running or may have committed: it does not cancel it. Do not restore again at once; run `nx backup restore FILE` once more later. A tenant that holds the file's marker answers "this file was already restored", and an import that is still loading is left alone. A tenant that is not empty is refused, naming the table, before anything is uploaded. Another restore loading on the same database makes the commit wait: the verb tries again every 60 seconds, and gives up when the engine closes the session at its bound.

#### An engine restart, or a lost connection, during a restore

The load is one transaction on one connection the engine holds. The engine keeps the outcome in memory for 24 hours, and the tenant's restore marker (`catalog_meta` key `rdr248_restore`) is written as the transaction's last statement, so it is the one record that survives a restart.

- **The client loses its connection.** The load carries on. The verb reads the status route again until it reads `committed` or `failed`; if it cannot, it says the outcome is unknown, exits 1 and leaves the load alone. Run `nx backup restore FILE` again later.
- **The engine restarts before or during the load.** The transaction ends with the connection and rolls back, and the session is gone. The verb reads `no such session`, then the marker. A marker that does not name this file means nothing was loaded, the tenant is as it was, and the verb says to run the restore again.
- **The engine restarts after the commit.** The marker names the file (`header_sha256` is the SHA-256 of the file's header frame), and the verb reports the restore committed, printing the marker's session, time and row counts in place of the engine's report.
- **Running the verb on the same file again is always safe.** A tenant that holds this file's marker answers "this file was already restored into this tenant"; a tenant with a load still running is left alone and the verb says to wait; a tenant that is empty gets a fresh restore. Do not delete the session of a load that may be running: `DELETE /v1/tenant/import/<id>` cancels it.
- **Reading the marker by hand:** `GET /v1/tenant/import-marker` with the tenant token answers `{"present": true, "marker": {"header_sha256", "session_id", "committed_at", "row_counts"}}` when a load committed, and `{"present": false}` otherwise. `nx backup --check` does not print `header_sha256`; to learn whether a given file committed, run the verb on it.

#### What each refusal means

The verb prints the engine's own words; this is what they mean and what to do. Unless the line says otherwise, nothing was written.

| The verb or engine says | Meaning | What to do |
| --- | --- | --- |
| `... does not verify` | The file is damaged or truncated (the same check as `nx backup --check`). Nothing was sent. | Take the backup again, or use another copy. |
| no `tenant_import_supported`, "has no tenant import routes" | The engine is older than the import routes (0.1.192), or the public edge does not relay the field. | The operator upgrades the engine or the edge. |
| `import_scope_forbidden`, "rejected the token (401)" | The token is the operator's root token, or is not current. | Use the tenant's own token (steps 4 and 5 above; a local install mints its own). |
| `tenant_not_empty`, naming a table | The tenant holds rows other than the ones the engine writes itself. When the marker names this file, the verb says "already restored" instead. | Restore into a new, empty tenant. |
| `session_exists` | The tenant has an import or export session on the engine. The verb deletes one that is staging or finished and leaves one that is loading. | Wait: the engine closes an idle session after 10 minutes. |
| `import_capacity_full` | The engine's session slots (shared by export and import) are all used. The verb waits and retries for a few minutes. | Try again later. |
| `singleton_lock_not_held` | The engine cannot show it is the only engine on the database, so it will not hold sessions in memory. | The operator's: one engine per database, and the lock not switched off. |
| `unsupported_format_version` | The file's export format is not one this engine reads. | Restore with an engine and `nx` that read it. |
| `file_not_loadable`, naming a table or column | The file has a column this engine lacks (and has not retired), a column of another type, a table it cannot place, or lacks a NOT NULL column that has no default; or a child table came without its parent; or (since RDR-229 P4.1) a table whose collection id the target requires carries neither the collection name nor the id (`<table>.<id column> ... collection required`). | The file is older or newer than this engine's schema by more than the compatibility rule covers. Tell whoever runs the engine; the message names what differs. |
| `missing_embedding_model` | The file's chunks use an embedding model the engine has no row for. | The operator adds the model, or restores into an engine that has it. |
| `embedding_model_not_served`, naming a Voyage model | The file's collections use a Voyage model and the engine holds no Voyage key (a local engine without `NX_VOYAGE_API_KEY`), so it could not embed a query or a write for them. Refused at the open, before any part is uploaded. | Give the engine a Voyage key and restart it, or restore into an engine that has one (step 1). |
| `import_too_large` | The file's declared bytes, or the staged bytes so far, pass `NX_IMPORT_MAX_BYTES` (8 GiB by default). | The operator raises the cap, if the database has room. |
| `restore_busy` (a commit) | Another restore holds the database's one load slot. The upload stays staged. | Nothing: the verb retries every 60 seconds until the engine's load bound (`NX_IMPORT_LOAD_MAX`, 3960 seconds unless set) passes, then the session closes; run the verb again. |
| `failed: part T/k: ...`, `part_failed` | A part could not be staged (a full disk, a malformed part). The session is closed. | Run the verb again; if it repeats, tell the operator (disk space on the database). |
| `failed: tenant not empty: <table>` | Something wrote to the tenant between the open and the load. | Use a fresh tenant; keep it unused until the verb reports. |
| `failed: the file's embedding_profile row ... differs from the engine's own ... on column embedding_model` | The file's embedding profile is not this engine's (a cloud file's Voyage profile into a local engine whose `NX_EMBED_PROFILE` is `bge`, or the reverse). It shows only at the load, after the upload, because the profile rows are data the open cannot read. Rolled back; nothing is written. | Give the engine the file's profile (step 1), restart it, run the verb again. |
| `failed: restore_orphan_collection: <table>.<column>: N rows name a collection with no registry row in the backup (for example '<name>')` | Since RDR-229 P3.1 a restored row must name a collection the backup's own registry holds: the engine fills a row's id by name only when the backup carries no id for it, and its CHECKs refuse a row with a name and no id. One orphan row in any CHECK-guarded table (the line names each table and column, the count, and one example name) refuses the whole file, where an older engine restored it. Nothing is written; the load rolled back. | Find every orphan name on the tenant the file came from: for each table and column the line names, as the engine's database owner, `SELECT DISTINCT <column> FROM nexus.<table> t WHERE tenant_id = '<tenant>' AND NULLIF(<column>, '') IS NOT NULL AND NOT EXISTS (SELECT 1 FROM nexus.catalog_collections c WHERE c.tenant_id = t.tenant_id AND c.name = t.<column>)`. Resolve them on that tenant (register the collection, or remove the rows; the orphan steps are in `docs/runbooks/rdr-229-p31-rollback.md`, section "Orphan rows"), take a new backup with `nx backup`, and restore that file. The refused file cannot be edited or forced through. When the source tenant is gone, keep the file and the message and tell whoever runs the engine. |
| `failed: restore_blank_collection_name: <table>.<column>: N rows have no collection name (empty or NULL) and no collection id; collection required: ...` | Since RDR-229 P4.1 the engine requires a collection id on every row of the chunk family and the other id-guarded tables (`chunks`, `taxonomy_centroids`, `chunk_orphaned_at`, `catalog_document_chunks`, `topic_assignments`, `document_aspects`, `topics`, `taxonomy_meta`, `canary_query_ring`, `chash_remap`, `pdf_pipeline`, `reembed_jobs`). A row whose collection name is empty or NULL and that carries no id has nothing to take an id from, and the insert would fail half way. The line names each table and column and the count. The rows are only read at the load, so the open accepted the file. Nothing is written; the load rolled back. | The file cannot be edited or forced through. On the tenant the file came from, find the rows: for each table and column the line names, as the engine's database owner, `SELECT count(*) FROM nexus.<table> WHERE tenant_id = '<tenant>' AND NULLIF(<column>, '') IS NULL` (on a table that has dropped the name column, `<id column> IS NULL`). Give the rows their collection or remove them, take a new backup with `nx backup`, and restore that file. When the source tenant is gone, keep the file and the message and tell whoever runs the engine. |
| `failed: restore_orphan_collection_id: <table>.<id column>: N rows carry a collection id that the backup's registry does not hold exactly once (for example <id>)` | Since RDR-229 P3.11 a row's collection id is mapped through the ids of the backup's own registry (a rename is one registry row from P3.7, so a name may be a stale label and is not trusted). A row's id that no registry row of the backup holds, or that two hold, cannot be mapped, so the backup is inconsistent. Nothing is written; the load rolled back. | The file cannot be edited or forced through. Re-export from the source tenant, after finding the damage there: for each table the line names, with its id column (`collection_id`, `source_collection_id` or `physical_collection_id`), as the engine's database owner, `SELECT DISTINCT <id column> FROM nexus.<table> t WHERE tenant_id = '<tenant>' AND <id column> IS NOT NULL AND NOT EXISTS (SELECT 1 FROM nexus.catalog_collections c WHERE c.tenant_id = t.tenant_id AND c.collection_id = t.<id column>)` lists the ids with no registry row. Resolve them on that tenant, take a new backup with `nx backup`, and restore that file. When the source tenant is gone, keep the file and the message and tell whoever runs the engine. |
| `failed: restore_ambiguous_collection_name: <table>.<column>: N rows name '<name>' with no collection id, while other rows of the table carry that name with the id of another collection` | The backup contradicts itself: a row with a name and no id beside rows that carry the same name with a different collection's id, as a rename after P3.7 followed by a new collection on the old label would make of a row that was never stamped. The engine will not guess which collection the name means. Nothing is written. | Re-export from the source tenant after finding the rows there: `SELECT DISTINCT <column> FROM nexus.<table> t WHERE tenant_id = '<tenant>' AND NULLIF(<column>, '') IS NOT NULL AND <id column> IS NULL AND EXISTS (SELECT 1 FROM nexus.<table> o WHERE o.tenant_id = t.tenant_id AND o.<column> = t.<column> AND o.<id column> IS NOT NULL)`. Stamp or remove them on that tenant, take a new backup with `nx backup`, and restore that file. |
| `failed: verification: ...` | The load's own count or reference check failed, for instance a row that names a parent the file does not hold. The transaction rolled back. | Keep the message and the file and tell whoever runs the engine; do not retry blindly. |
| `failed: idle bound`, `failed: total bound`, `failed: restore-wait bound` | An upload bound closed the session: 10 minutes without a part, 60 minutes in all, or `NX_IMPORT_LOAD_MAX` spent waiting on another restore's load. The transaction rolled back. | Run the verb again, on a faster link for the first two. |
| `failed: the load passed NX_IMPORT_LOAD_MAX` | The load itself ran past the engine's bound and was cancelled; everything staged and loaded rolled back. Link speed does not matter, and a rerun fails the same way unless the operator raises `NX_IMPORT_LOAD_MAX` on the engine first (step 2 sizes it). | Before retrying, read `/v1/tenant/import-marker` (or run the verb again, which reads it): the cut and the commit can race, and a marker that names the file means the load committed. Otherwise raise the bound, then run the verb again. |
| `failed: aborted`, `failed: evicted`, `failed: engine stop` | The session was deleted, the tenant was reset, or the engine shut down. Rolled back. | Run the verb again. |
| "the outcome is unknown" (exit 1) | The verb lost the engine during the load and could not read the status or the marker. | Do not restore again at once. Run the verb on the same file later: it says whether the load committed. |
