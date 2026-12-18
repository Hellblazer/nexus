# Upgrading nexus

Upgrading takes two commands. `nx self install` installs the new `nx` program. `nx upgrade` then brings everything that program manages up to date: the engine, the local PostgreSQL bundle, your stored data, the plugins, and a service that still runs the old version. You need no maintenance window, though `nx upgrade` briefly restarts a local service that still runs the old version.

One upgrade asks for a patient wait: from 8.5.5 or earlier to 8.5.6 or later (many hours on a large store, with search and indexing working throughout). The engine fills a new collection-id column in the background, and on a managed or self-run engine it needs one restart. See [Upgrading from 8.5.5 to 8.5.6](runbooks/upgrade-8-5-5-to-8-5-6.md).

## The normal path

```bash
nx self install   # the new program
nx upgrade        # the engine, the data, the plugins
```

`nx self install` installs the newest release as a new generation beside the old one and switches `nx` to it. It keeps the extras you installed. A box that still has a `uv tool install conexus` install is converted to the generation layout. Do not update a generation install with uv. When uv still has its own `conexus` tool, `uv tool upgrade conexus` (once a newer release exists) and `uv tool install --force conexus` rebuild it and replace the `nx` shims with uv's. A plain `uv tool install conexus` leaves the shims alone. `nx upgrade` finds this and repairs the shims, and `nx self install` rewrites them.

`nx upgrade` does not move you to a newer release; `nx self install` does that. `nx upgrade` runs these steps, each safe to run again. If a step fails, run `nx upgrade` again. A run that reports nothing to do has nothing to do.

| Step | What `nx upgrade` does |
|---|---|
| uv takeover | Repairs the `nx` shims when a stray `uv tool install --force conexus` took them over |
| VC++ runtime | On Windows, places the Microsoft C++ runtime DLLs the client needs when they are missing |
| PDF support | Builds a new generation that adds PDF support (the `pdf` extra) when the current one lacks it, so an existing install keeps it |
| Installer rebuild | Rebuilds the current generation, at the same version, when an older installer built it |
| `engine` | Installs the engine binary this release pins |
| `pg-bundle` | On a local install, replaces an extracted PostgreSQL bundle that lacks `pg_background`, so data moves are not blocked |
| `process` | Restarts a running service that still runs the old version |
| `plan-library` | Reconciles the built-in plan templates against disk |
| Data ladder | Walks the five upgrade rungs, one runbook each, below |
| Plugins | Updates the conexus and sn plugins in Claude Code (not under `--auto`) |
| Repos and agents | Refreshes the nexus git hooks in registered repos and the generated agents (not under `--auto`) |

Three more checks only report. `package` shows the installed `conexus` version, and `nx self install` is what installs one. `provisioning` shows whether the service is set up, and `nx init` is what sets it up. `plugin-lockstep` shows a plugin and CLI version skew, and the plugin update step above fixes it.

The Claude Code plugin's session-start hook runs `nx upgrade --auto`. That run installs no engine, restarts no service and updates no plugin. On a local engine it still walks the data rungs for a limited time, and on a managed service it skips the large ones ([`nx upgrade --auto`](runbooks/upgrade-auto.md)). When `nx doctor` says the engine or the service is behind, run `nx upgrade` yourself.

The data ladder has five rungs: [`rdr192-manifest-backfill`](runbooks/upgrade-rdr192-manifest-backfill.md), [`note-tags-array`](runbooks/upgrade-note-tags-array.md), [`manifest-section-labels`](runbooks/upgrade-manifest-section-labels.md), [`manifest-span-fill`](runbooks/upgrade-manifest-span-fill.md) and [`retire-keys-sweep`](runbooks/upgrade-retire-keys-sweep.md). `nx upgrade --dry-run` lists the pending ones and writes nothing.

## Verifying

```bash
nx doctor
```

Zero `✗` is the bar. Warnings are worth reading rather than clearing
reflexively — each one names its own remedy.

## Installs that predate Postgres

A current release does not migrate an install from before the move to Postgres, because the machinery that migrated that data no longer ships, and nothing treats leftover files as a migration signal: a box with the old files and no Postgres data reads as empty (`nx doctor` may list them as relics). The data moves in two hops through the last release that can do it, `conexus==6.18.1`. Two conditions come first:

- The pinned release must talk to a local engine only. Write down your `service_url` and `service_token` if you have them, because the cloud hop needs them again. Then run `nx config unset service_url` and `nx config unset service_token` with the current client (the pinned release has no `nx config unset`), unset `NX_SERVICE_URL`, `NX_SERVICE_TOKEN`, `NX_SERVICE_HOST` and `NX_SERVICE_PORT`, export `NX_LOCAL=1`, and stop any current local service.
- If an engine of release 7.x or later has already run on this box, do not point the pinned release at that PostgreSQL data directory. Read the data-directory condition in the [runbook](runbooks/installs-that-predate-postgres.md) before step 2.

1. Install that release. Use `nx self install --version 6.18.1` on a generation install, `uv tool install conexus==6.18.1` on a legacy uv install. The version must be in the command, because a bare `nx self install` installs the newest release.
2. Run `nx upgrade` there. It copies the data into a local PostgreSQL service and leaves the old directory untouched.
3. Run `nx self install`, then `nx upgrade`, to reach the current release.

The old Chroma directories are not a way back. Nothing in the current release reads them. The runbook has the full conditions for step 2 (including Voyage-embedded data) and the path to the managed cloud: [Installs that predate Postgres](runbooks/installs-that-predate-postgres.md).

### Getting that data into the managed cloud

Moving a migrated store to the managed cloud is a second hop with the current client. See [Installs that predate Postgres](runbooks/installs-that-predate-postgres.md#getting-that-data-into-the-managed-cloud).

## A stranded migration banner

`~/.config/nexus/migration.state` is a sentinel that long-lived readers poll,
banner-wrapping every read surface while a migration is in flight. Nothing in
this release writes it — its writers were deleted — so a sentinel you find
today is stranded from an older install and will otherwise banner forever.

```bash
nx migration                  # print the sentinel, read-only
nx migration --clear-state    # clear it
```

Clearing a `migrated-failed` sentinel is unambiguous: its writer is dead.
Clearing a `migrating` sentinel needs `--force`, since it may belong to a live
process; only do that once you know the process actually crashed.

## If the service will not start

The stack never dies silently. The evidence is in the persistent logs
documented in
[cli-reference § nx daemon service, "Observability"](cli-reference.md#nx-daemon-service-start--stop--status),
under `~/.config/nexus/` unless noted:

- `logs/storage_service.log` — supervisor lifecycle: start/exit breadcrumbs,
  service exit codes, restart attempts, PG recoveries
- `logs/storage_service_native.log` — the native service's stdout/stderr
  (banners, fatal errors)
- `logs/storage_service.crash.log` — pre-startup failures of the detached
  supervisor
- `<pg_data>/pg.log` — the nx-managed Postgres cluster

**The absence convention**: a supervisor death WITHOUT a
`storage_service_supervisor_exit` breadcrumb in `storage_service.log` means it
was killed, not that it chose to exit. Check the service log tail and `pg.log`
next. Once `nx daemon service status` is green, re-run whatever was
interrupted — the ETL paths are idempotent and re-converge on
`(tenant, collection, chash)`.

Two causes have their own runbooks, listed below: a local cluster older than PostgreSQL 17, and the RDR-231 note-URI backfill halt.

## Runbooks for one release or one incident

Each of these is a runbook of its own under [`runbooks/`](runbooks/). The headings keep their old names so existing links still land here. Shipped clients, the engine's error text and tests cite these headings and their anchors, so do not rename or delete a stub.

### The `rdr192-manifest-backfill` rung

[Runbook](runbooks/upgrade-rdr192-manifest-backfill.md): the census and backfill that make legacy notes visible to search again.

### The retired `aspect-queue-tuples` rung and the aspect queue table

[Runbook](runbooks/upgrade-aspect-queue-tuples.md): the retired aspect-queue rung, the guarded table drop, and rows the drop keeps.

### The `note-tags-array` rung

[Runbook](runbooks/upgrade-note-tags-array.md): the one-time conversion of comma-string note tags to arrays.

### `nx upgrade --auto`: one at a time, and what it does on a managed service

[Runbook](runbooks/upgrade-auto.md): the upgrade lock, and which rungs an unattended run skips on a managed service.

### The `manifest-section-labels` rung

[Runbook](runbooks/upgrade-manifest-section-labels.md): giving each manifest row its own section label.

### The `manifest-span-fill` rung

[Runbook](runbooks/upgrade-manifest-span-fill.md): copying line and character spans onto manifest rows.

### The `retire-keys-sweep` rung

[Runbook](runbooks/upgrade-retire-keys-sweep.md): the sweep that retires legacy keys from chunk rows, the engine job that runs it, and restoring chunks the reaper quarantined.

### Upgrading from 8.5.5 to 8.5.6: RDR-229 collection ids

[Runbook](runbooks/upgrade-8-5-5-to-8-5-6.md): the background stamp moves, the one engine restart, and collection renames.

### A local cluster older than PostgreSQL 17

[Runbook](runbooks/local-cluster-older-than-pg17.md): `nx daemon service pg-upgrade`, and the manual `pg_upgrade` steps.

### If the RDR-231 note-URI backfill halts startup

[Runbook](runbooks/rdr-231-note-uri-backfill-halt.md): an engine that stops at the note-URI backfill. Start the previous engine binary, merge the twin note rows, then restart on the new engine.

### Restoring a `pg_dump` into a scratch cluster

[Runbook](runbooks/pg-dump-restore.md): a forensic restore from a `pg_dump` into a scratch cluster. For a routine reinstall, use `nx catalog export` and `nx catalog import` instead.
