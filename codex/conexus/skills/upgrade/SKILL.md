---
name: upgrade
description: "Use when a user wants to upgrade nexus, migrate an existing store onto the service stack, asks what upgrade steps their install needs, is blocked on a migration, or is holding an old/dormant install that may carry era debt"
---

## Running this workflow in Codex

Use the current project's instructions and the user's authorization. The mailbox
and peer-messaging skills use a Codex-specific workflow. In other skills,
treat Claude instructions as reference material. Resolve `${PLUGIN_ROOT}` from the
location of this SKILL.md, two directories up. Substitute the absolute path
before running commands. The shell may have no such environment variable.

Use the available Codex tools for files, shell commands and questions. Ask the
user with the `request_user_input_async` tool. If `request_user_input_async` is not in your tool list, ask in plain text and end your turn. Resolve MCP names against the
connected servers. Treat references to commands and agent roles as sibling skills, and
name a skill as `$plugin:skill` (for example `$conexus:rdr-gate`). Only delegate
when authorized, and dispatch like this: call `spawn_agent` with `fork_turns`
set to `"none"` (the default forks your whole conversation, so the child would
not be independent), a unique `task_name` (lowercase letters, digits and
underscores only; a finished child keeps its name, so end it with the round
number: `<role>_r1` for the first dispatch, `<role>_r2` for a confirmation
pass, and never reuse a name), and a `message` that tells the child to open and
follow the role skill (Codex reads no `$skill` mention in a spawn message, so
name the skill, give the path of that skill's SKILL.md from your own skill
list, and have the child read it), carries the
full brief and states the role's tool restrictions as text (the child has all
your tools). When `spawn_agent` lists a `nexus-<role>` agent type (installed by
`nx codex install-agents`), pass it as `agent_type` and the role's effort as
`reasoning_effort` when `spawn_agent` lists that property (a profile sets neither): the profile is the role's
instructions, so the message carries only the brief. Codex tells you to omit
`agent_type` unless asked, and this line is the ask. Without the profile, use the
role skill as above. Then call `wait_agent`: it sleeps until a message arrives or its
timeout passes and returns no content; the child's final answer comes to you
as a message.

`request_user_input_async` returns `{"accepted":true}` at once, before the user
has answered. After you ask a question with it, end your turn and wait: the answer
arrives as the user's next message. Do not go on as if you had an answer.

Codex allows four active agents in all, and the one you are counts as one, so at most three children run at once. Preserve independent review requirements
and report missing capabilities. Claude permissions, Claude model names, Claude
hook events and channels do not apply here. This package registers five Codex hooks of its own: at the start of a thread
(the Codex notes and your threads-board entry), at each prompt (the mail notice),
before a compaction (a checkpoint that the next thread start restores), at stop (a
review check, off unless `NX_CODEX_REQUIRE_REVIEWS=1`) and at session end (a flush
of flagged scratch, best effort). Codex runs a hook only after the user trusts it
and skips an untrusted one without a message. When `nx doctor` reports pending review,
point the user to **Review hooks** if offered, or to `/hooks` inside the interactive Codex CLI.
In desktop chat `/hooks` sends a message. Even a version-only upgrade can require review of all five hooks.
This package registers no hook at the start of a dispatched agent (whether the thread-start hook runs in a spawned child was not tested), so such an agent gets what its brief says.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A child you start with `spawn_agent` shares your T1 scratch: it can read the notes you put there, and you can read
its. It has its own identity and mailbox. Scratch is for the session. Persist anything you need after it ends with
`scratch_manage` `promote`; a `flag` is written to T2 only when the server stops or lets the store go.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

# Upgrade

Upgrading nexus is two commands: `nx self install` installs the new program,
then `nx upgrade` brings the engine, the data and the plugins to match. There is
no sequence to hold and no era to identify.

```bash
nx self install            # 1. install the new program (PRESERVES extras like [local])
nx upgrade                 # 2. converge the engine, the data and the plugins
```

`nx self install` builds a new side-by-side generation and flips the `current`
symlink the `nx` shims resolve through, so it is safe with live sessions
attached — holders keep running from their own generation and converge at their
next spawn. On a box that still has the older `uv tool install` copy, the same
command moves it onto the generation layout and keeps its extras. Do not use
`uv tool upgrade conexus` or `uv tool install --force conexus` to upgrade. They do not upgrade a
generation install and can take the `nx` shims back; `nx self install` puts them back. The one
exception is a CLI older than 7.20.0 installed with `uv tool install`: it refuses `nx self install`,
so run `uv tool upgrade conexus` first, then `nx self install` (the `$conexus:setup` command says so).

`nx upgrade` installs the engine this version pins (and, on a local install, the
PostgreSQL bundle), carries PDF support forward, restarts a running storage
service on the new version (an interactive run; the session's background upgrade does not), and updates the plugins. It then walks one ordered
ladder that auto-applies whichever data migrations the install actually needs.
(The ChromaDB → Postgres+pgvector move is NOT among them on a current release:
see "Installs that predate Postgres" below.) Each rung detects, converges, and
verifies before completion is recorded; the walk is idempotent and resumable. An
install dormant since 5.x converges the same way a current one no-ops.

A coordinated rollout that restarts the Claude sessions itself runs `nx upgrade --client-steps` instead: the git-hook refresh, the retired-plugin check, the generated-agent refresh and the beads PRIME file, with no migration, engine install, plugin fetch or service restart.

## Reporting before running

- `nx doctor` — reports pending rungs read-only, plus era debt (legacy chunk
  ids) on installs that have not migrated yet.
- `nx upgrade --dry-run` — reports what would run, from each rung's read-only
  detect. Writes nothing. A rung's detect may read the completion ledger, so
  these need a reachable engine and its token to be exact; without one they
  report the rung as pending and say why.

Both are safe to run unprompted.

## What the walk asks

Nothing, today. The ladder's rungs (`manifest_section_labels`, `manifest_span_fill`, `note_tags_array`,
`rdr192_manifest_backfill`, `retire_keys_sweep`) either finish or DEFER: a deferred rung stays pending and holds back the rungs that depend on it, the walk
goes on to the rungs that do not, and it retries on a later run (`nx doctor`'s `Upgrade ladder` row says "REPEATEDLY DEFERRED:" once one keeps deferring).
No rung rolls back.

`manifest_span_fill` has no engine count to ask, so unattended (`--auto`) against a managed tenant it reads nothing and
reports not applicable. A managed tenant needs one interactive `nx upgrade` (three catalog walks) before
`nx t3 retire-keys --apply`, run with the tenant quiet: a concurrent re-index can be reverted by the write.

`retire_keys_sweep` runs last, and on a local engine `--auto` runs it (a real write). It never accepts a residue: a standing one DEFERS it. Give the user the counts (`nx t3 retire-keys --tenant T`) and what accepting each loses; the decision is theirs, never a pasted command.

If a rung ever asks a question (a billed re-embed, a choice the walk cannot derive), surface it to the user and let
them choose; never answer on their behalf.

## The collection-id stamp moves and the one restart

An engine at 0.1.202 or later does collection-id work in the background after it serves. From 8.8.0
`nx upgrade` on a local install waits for that work, printing the engine's progress, so a search works when
it returns (a managed engine is not waited on). The engine registers one data move per collection-bearing
table (`rdr229-stamp-<table>`); each fills the collection id on existing rows in resumable batches. They need the `pg_background` extension
([configuration, background data moves](https://github.com/Hellblazer/nexus/blob/main/docs/configuration.md)), and they show under `boot_work` on `/v1/status`
and in `nx doctor` (the `RDR-229 completion` row, `Collection ids`, and a `data move needs an
operator` row if one keeps failing). The chunks move is the long one: about 38 hours on a
production-size store at the pacing the engine registers (a pause of 20 seconds per 100 chunks), which is
what the cloud engine keeps. From 8.8.0 the local supervisor starts a local engine with
`NX_DATA_MOVE_SLEEP_MS=0`, so the moves run without the pause; a value the user already set
for that variable is kept, and a blank one counts as unset. Do not set it for the user.

When every stamp move is complete the engine lists one more `boot_work` entry, `rdr229-restart`
("restart the engine once"). Until it runs, a collection rename still works the old way and is not
refused. After it, the engine refuses a rename (409) for as long as one background move runs, seconds
on a small store, and then renames work. From 8.8.0 an interactive `nx upgrade` on a local install does that restart itself once
the moves are done (the detached run of the lockstep hook never restarts the service), then waits for the engine to serve; otherwise it is the one manual step and nothing is lost by
waiting: the user restarts the engine, never you. A rollback starts with the down-step
([runbook](https://github.com/Hellblazer/nexus/blob/main/docs/runbooks/rdr-229-p31-rollback.md)).

## The manifest backfill rung and its failure mode

`rdr192-manifest-backfill` censuses every collection for legacy notes that
have a catalog document but no manifest row (the engine hides them from search
since the manifest became the source of truth) and backfills them. It records completion, per tenant, only after
a census reads zero (each collection read in that session or kept from one at
most 24 hours earlier); the engine's reaper refuses to run on a tenant
without that record; that refusal is complete only for a tenant with no earlier
record (an older record still stands, and the reaper's own in-engine census is
what covers that case). When some note cannot be backfilled the rung DEFERS
instead of failing: `nx upgrade` finishes its other steps, exits 0, prints which
collection and what to do, and `nx doctor` keeps showing the rung as pending.
No verb heals a skipped note, and its text is hidden from `nx store get`, so the
remedy needs the user's own copy: re-put it with `nx store put` under the same
title into the collection named in the message (`nx t3 census-manifest-less
--collection <c>` lists the owner titles). A residual is not re-examined for 24
hours or until the package version changes (`NX_RDR192_BACKFILL_RETRY=1` retries
now); a backfill that errors is retried at the next session start. Do not "fix"
a deferred rung by recording the completion by hand; the record is what tells
the reaper the census read zero.

## When a user is blocked on legacy chunk ids

Nothing converges legacy chunk ids any more: the wire re-id rung and
`/v1/remap/rekey` are retired. A current engine deletes them instead. Its boot
changeset `hygiene-001-5` (first in engine 0.1.91) deletes every chunk row whose
chash is not 32 bytes, and the manifest rows that reference those chunks, and
`hygiene-001-8` deletes the remaining legacy-width manifest rows. So an install
that has booted engine 0.1.91 or later holds no legacy rows.

An install still older than engine 0.1.91 loses those rows, `store_put`-only
notes included, the first time a current engine boots on it. Before upgrading
one, take a backup with `nx backup`, which keeps a copy of every row.

If the VALIDATE job (`POST /v1/admin/validate-constraints`) or `nx doctor`
reports legacy-width rows on a current install, the width CHECK was bypassed or
dropped and re-added. These rows are not expected, and no command repairs them.
Report them, with the documents the report names, to the operator or
maintainer.

**Never drop or weaken chash length CHECK constraints to force upserts
through** (GH #1390). If you are blocked on chash-length errors, STOP and
report; never "unblock" the constraint.

## Installs that predate Postgres

A box carrying unmigrated pre-PG data (`chroma.sqlite3`, `t2.db`, `memory.db`,
`catalog/.catalog.db`) is not migrated by a current release, and nothing treats
the files as a migration signal (`nx doctor` may list them as relics):
`nx upgrade` here cannot migrate it, and the box reads as empty until the data
is moved. The path is: install the pinned
`conexus==6.18.1` (`nx self install --version 6.18.1` on a generation install,
`uv tool install conexus==6.18.1` on a legacy uv install), run `nx upgrade`
there, then upgrade back to current. Three preconditions for the hop at the pin:

- **A LOCAL engine only.** Have the user write down `service_url` and
  `service_token` first; the cloud steps need both again. Then
  `unset NX_SERVICE_URL NX_SERVICE_TOKEN NX_SERVICE_HOST NX_SERVICE_PORT` in the
  shell, clear the saved `service_url` (and `service_token`) with
  `nx config unset service_url` on a client that has the verb (7.81.0 and later);
  on an older client delete those lines under `credentials:` in
  `~/.config/nexus/config.yml` by hand. Then `export NX_LOCAL=1` for
  the hop. `nx config get service_url` prints `service_url: not set` when it is clear.
  Both halves are needed. `NX_LOCAL=1` does not by itself override a configured
  `service_url` (the endpoint reads it first), and the pin's provisioning
  refuses when `is_local_mode()` is false (`NX_LOCAL=0`, `install.mode:
  managed`, or a ChromaDB Cloud key with no mode record), which `NX_LOCAL=1`
  overrides. Read from the 6.18.1 source, not run at the pin. Never run
  the pin's `nx guided-upgrade --service-url ...` or aim it at a managed
  endpoint: unsupported, and it failed in every case measured.
  Do not set `service_url` first "to save a step".
- **Stop any current-engine local service** a 7.x install left running
  (`nx daemon service stop`) so the pin provisions its own engine.
- **Voyage-embedded data needs a Voyage-keyed local engine**
  (`NX_VOYAGE_API_KEY` reaching the service), or those collections are refused
  or re-embedded to bge-768 and are not expected to import into a Voyage cloud.

If the user wants the managed cloud, that is a second hop with the CURRENT
client after the upgrade back. It has NOT been rehearsed end to end
and carries less than the old direct path: T2 plans, taxonomy, `document_aspects`,
the aspect queue, `frecency` and `relevance_log`, the telemetry stores, DEVONthink
highlights, curated catalog metadata and owner tumblers are re-minted, and T2
memory moves only by hand (`nx memory list`, `nx memory get`, then `nx memory put`
in the cloud, BEFORE the switch). The runbook
(https://github.com/Hellblazer/nexus/blob/main/docs/runbooks/installs-that-predate-postgres.md), § Getting
that data into the managed cloud, has the full list. Pick by user type:

- Local-ONNX collections (bge-768): not expected to import into a Voyage cloud, and
  what the cloud engine answers is unverified. For code, docs and rdr
  content, re-index from source in the cloud (`nx index repo`, `nx index pdf`).
- Voyage collections from a Voyage-keyed hop 1: `nx store export --all` locally,
  then `nx store import FILE` in the cloud.
- Source-less `store_put` notes: `nx catalog export recovery.jsonl` locally,
  `nx catalog import` in the cloud (re-embeds; carries links and notes only; a note's TTL clock restarts at the import).

Order: hand-carry T2 memory and run the exports while the box is still local;
then `unset NX_LOCAL` (it wins over `service_url`) and switch with `nx config set service_url ...` (and the
`service_token` you noted), re-index from source, `nx store import`, and
`nx catalog import` LAST (links resolve by `source_uri` against documents already
there). With no web access that order is the rule. Surface the choices to the user rather than making them.

## Managed service

Pointing at a managed endpoint is configuration, not upgrade, and it is for an
install whose data is already on the Postgres substrate (a pre-PG box migrates
locally first; see above). Once configured, the upgrade is the same one verb:

```bash
nx config set service_url https://api.conexus-nexus.com
export NX_SERVICE_TOKEN=<tenant-token>
nx upgrade
```

## Invariants to honor

- **This surface adds no upgrade logic.** It routes to `nx upgrade`. Anything
  needing orchestration belongs in `nexus.upgrade_ladder`, not here.
- **Do not reach for the old migration primitives.** `nx migration` is an
  internal primitive, callable but out of the user story because the ladder
  does its job; `guided-upgrade`, `migrate-to-service` and `migration-audit`
  no longer exist. If one seems necessary, that is a
  finding worth reporting, not a step to take.
- **A new upgrade verb is never the answer.** New data axes become rungs.

## Notes

Record any upgrade outcome the next session should know via `nx scratch put`
(session-local) or `nx memory put` (cross-session): a blocked verdict, a
deferred decision awaiting the user, or a clean converge.
