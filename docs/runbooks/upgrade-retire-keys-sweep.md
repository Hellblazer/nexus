# The `retire-keys-sweep` rung

RDR-236 Phase 4 Step 3 (nexus-6pfgb.43). The two cloud tenants were swept by an operator on 2026-11-08 with
`nx t3 retire-keys`; this rung runs the same engine sweep on every install that runs the ladder with a credential the
route accepts (below), local mode chiefly. It is a data move at `nx upgrade`, through an engine job, never at engine boot
(RDR-246). It runs last: hard edges from the RDR-192 backfill, `note-tags-array`, `manifest-section-labels` and
`manifest-span-fill`, which clear the sweep's preconditions. **On a local engine `nx upgrade --auto` runs it too, at
every session start until the install is swept: that is a real unattended write**, which is why a standing precondition
defers it instead of letting it write a residue nobody judged.

- **Credential.** The route takes a tenant or root credential and refuses any other with 403. A local install presents
  the supervisor's persistent root bearer (root scope, its own tenant, audited in `gc_audit`). A managed install that
  `nx init` set up usually holds a mint or data credential, which the route refuses: the rung then reads as not
  applicable (detect) or deferred (converge), never failed, and the sweep stays the operator's verb. The same holds for a
  409 `sweep_job_running` (a job another request started: the operator verb, a dry run) and a 503 `sweep_jobs_busy`:
  converge defers naming the verb and the job id. A 5xx otherwise, an engine answer the rung does not recognise (such as a 400 or
  422), or an answer it cannot read, still fails the rung.
- **Detect.** Converged from the completion record (as `manifest-span-fill` does), so a steady-state `nx upgrade` makes
  no dry run. `nx doctor`'s `Retired chunk keys` row says a record is not a live count: an older client can write a retired
  key back before the Step 2c engine check. With no record: an interactive `nx upgrade` asks no dry run in detect and
  makes the one in converge; otherwise the dry run (a count job in the engine; nothing is written or locked), converged
  when no chunk row holds a retired key. A running job, or a count still running, is pending, not an error.
- **Converge.** The dry run, then, when `blocking` is empty, the apply job (`chunk_keys_apply`) with nothing accepted, so
  the engine itself refuses a residue that grew since the dry run. When a precondition stands in the way the rung DEFERS
  and writes nothing. The deferral names each count and what accepting it destroys (the sweep keeps no copy of a removed
  key): `generated_nulls` stops `tags=` and `category=` filters finding those documents; `keyless_notes` makes those notes
  follow the catalog TTL, and one with no manifest row reads as permanent; `legacy_label_rows`, `null_span_rows`,
  `keyless_ttl_rows` and `homeless_documents` lose the label, span, TTL or document keys the row alone held. It offers
  `--accept NAME=N` only for a name the engine lists in `acceptable_residues`; any other count is fix-required. The rung
  never accepts a residue: that is the operator's per-residue judgment, with the counts in front of them. The full text
  prints the first time, and as one line while the counts are unchanged; the full text is on the `Retired chunk keys`
  doctor row. A call waits at most 10 minutes (less under the `--auto` time limit) for the job and returns RESUMABLE; the
  job keeps sweeping in the engine and the next call joins it. A sweep that leaves a collection alone (a manifest-less
  census above zero) or takes no row at all DEFERS, naming it.
- **Verify.** A dry run that succeeded and counts no retired-key row. An error or an unknown answer is not zero. Rows the
  sweep cannot take (a wrong-width chash, a blocked collection) and a count that did not finish defer the verify, naming
  them; sweepable rows still standing fail it.
- **The RDR-192 backfill** refuses to run once this rung is recorded: it attributes a chunk by the `doc_id` and
  `catalog_doc_id` the sweep removes.
- **A managed service.** The sweep is an operator verb there. `--auto` runs no dry run and no sweep (not applicable
  without a record, converged from one); an interactive `nx upgrade` does the dry run and applies only when nothing
  stands in the way.
- **Not here.** The allow-list CHECK (add-constraint and validate) waits for the Step 2c engine cut (nexus-6pfgb.66,
  after 2026-11-28) and stays operator-only (`nx t3 retire-keys --add-check`, `--validate`).

## The retire-keys sweep as an engine job

`nx t3 retire-keys` counts and sweeps through the engine as a background job (`docs/cli-reference.md` § `nx t3
retire-keys` has the verb). Four things an operator running it should know:

- **A job keeps sweeping until something stops it.** Closing the terminal, a lost network or a `--wait-seconds`
  that ran out does not stop an apply; the same command joins it. What stops it: the tenant is done, a cancel
  (Ctrl-C and yes, or `POST .../jobs/{job_id}/cancel` by the credential that started it), the 4-hour wall-clock
  cap, a tenant reset, or its starter's credential no longer resolving. The engine looks the credential up again
  at each stage of the first count and before each batch, so a revoked or expired token stops the job at the next
  boundary with `stopped: credential_revoked` (the batches that ran are kept).
- **Cancel and the cap are honoured during the first count too.** A stop asked while the apply is still counting
  ends it there with nothing swept and no rows counted (`remaining_rows` null).
- **Two jobs run at a time, engine-wide.** A long apply holds one of the two workers for as long as it sweeps, so
  with two long applies running (any two tenants) a third job waits in the queue, and a dry run's client waits only
  `--wait-seconds` (default 1800) before giving up on it. The 4-hour cap starts when a job starts RUNNING, not
  when it was queued: time in the queue does not count against it.
- **A root cancel is audited.** A cancel by a root credential writes a `gc_audit` row (`phase:
  cancel_requested`, the job id, an actor naming the credential by a hash prefix) in the target tenant, next to
  the job's own intent and outcome rows.

## Restoring chunks the reaper quarantined

`nx t3 quarantine restore` brings back chunks the engine reaper moved to a `quarantine-` collection, by chash, `gc_audit` id or date window, and with `--reattach` (the default) makes them visible again when their own metadata names a live document.
The whole procedure, including what to do about a chunk that comes back hidden (a file collection's chunks need the file re-indexed, not a re-put), is [Getting a chunk back](../operations/engine-reaper.md#getting-a-chunk-back) in the reaper runbook.
The flags and exit codes are in the [CLI reference](../cli-reference.md#nx-t3-quarantine-restore).
