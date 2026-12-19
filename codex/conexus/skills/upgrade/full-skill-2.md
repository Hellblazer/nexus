Part 2 of 2 of upgrade
This part ends with the line `End of skill upgrade`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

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
- **Do not reach for the old migration primitives.** `guided-upgrade`,
  `migrate-to-service`, `migration-audit` and `migration` no longer exist.
  If one seems necessary, that is a finding worth reporting, not a step to
  take.
- **A new upgrade verb is never the answer.** New data axes become rungs.

## Notes

Record any upgrade outcome the next session should know via `nx scratch put`
(session-local) or `nx memory put` (cross-session): a blocked verdict, a
deferred decision awaiting the user, or a clean converge.


End of skill upgrade
