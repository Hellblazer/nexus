# Tuple space runbook

Operator's guide to `nx doctor`'s tuple-space rows, the sweep's
own log record, dead-letter triage, and what survives a restore. Background
and the full operational reference: [Tuple Space](../tuple-space.md);
scenario diagrams: [Tuple Space Walkthroughs](../tuple-space-walkthroughs.md).

The three RDR-205 doctor rows below (`oldest_unclaimed`, `dead_tuple_ratio`,
`sweep_freshness`) are gated the same way against the engine
floor that first serves `/v1/tuples` (`engine-service-v0.1.114`, the
pinned floor since conexus 7.41.0): an install pinned below that floor
(any release before 7.41.0) reports the row as informational, never a
defect; an install at or above the floor that still 404s or reports no
tables reports UNKNOWN and asks you to investigate the engine install.

## `tuples.oldest_unclaimed`

**Symptom**: `N subspace(s) with an unclaimed tuple older than 1h: <subspace> (<age> old, id=<prefix>)`.

**Cause**: a stuck or absent consumer. The row reads the oldest **claimable**
tuple per subspace — live, unclaimed, not dead-lettered — over the first
page (`QUOTAS.MAX_QUERY_RESULTS`, 300 rows) of each subspace; a subspace
whose oldest unclaimed tuple falls outside that first page is a known,
documented limitation of a census check, not a silent miss. The `aspects`
queue is aged from the census's `oldest_claimable_created_at` instead (the
oldest task a worker could claim now, so a task waiting out a retry is not
stuck): older than an hour with no live claim is red; the same backlog with
claims in flight (`claimed` minus `lapsed` above zero) is a warning, a slow
drain. An engine without that field (before `engine-service-v0.1.170`) keeps
the skip, and `tuples.queue_depth` is then the only aspects signal. Subspaces whose
template disables `take` (`board/<topic>`) are skipped outright —
"oldest unclaimed" carries no signal on a read-only template.

**Action**: `nx tuple rd <subspace>` to see what's sitting there, then check
whether the expected consumer is running. For `mailbox/<address>`, confirm
the addressed agent or session is still alive and draining with `tuple_in`.

## `tuples.lock_held`

**Symptom**: `N lock(s) held past the renewal bound: <subspace> by <claimant> (held <age>, over 60m)`.

**Cause**: a holder that keeps renewing a `lock/<resource>` claim without
releasing it. Every other taker blocks until it releases or stops renewing
and its lease lapses. The bound is four times the template's
`max_lease_seconds`. The hold's start is the row's `claimed_at` (set by the
claim, never moved by a renew; engine-service-v0.1.163 and later), which any
deployment can read. A claim with no `claimed_at` (an older engine, or a claim
made before the column) falls back to the claim's `claim` row in
`nexus.tuple_claim_log`, read through the local nexus_diag path. `no claim
row` means that row is gone: it was purged past the template's
`claim_log_ttl_seconds` (30 days for locks), or it was never written. A
managed deployment cannot run the diag path, so a held lock with no
`claimed_at` there is informational: it names the holder and says the duration
is not measurable. Unlike the three RDR-205 rows, this
row has no engine-floor gate: every engine at or above the pinned floor
serves the routes and tables it reads.

**Action**: ask the named claimant (usually a session id) whether it is
still working. A holder that is gone stops renewing, and the lease lapses
within `max_lease_seconds`.

## `tuples.dead_tuple_ratio`

**Symptom**: `<table> dead-tuple ratio <pct> exceeds 20%: ...`.

**Cause**: claim/ack/nack/expire churn on `nexus.tuples` or
`nexus.tuple_claim_log` outpacing autovacuum. Both tables carry
`autovacuum_vacuum_scale_factor = 0.01` (the first per-table storage
parameter in the changelog, ten times more aggressive than the 20%
default) specifically for this workload; a sustained red past that tuning
means autovacuum genuinely cannot keep up, not that the setting is
missing. A table's ratio is judged only once its dead rows pass twice its
autovacuum trigger, 2 x (50 + 0.01 x live rows): below that autovacuum is not
due yet or has not had its next pass, so a small table with a high ratio
reads green with `not judged: dead <= N` in the detail (nexus-j6un5).

**Action**: the fix suggestion is literal — `VACUUM ANALYZE nexus.<table>;`.
This check reads `pg_stat_user_tables` directly (local-only admin-psql
path, the same one `nx doctor`'s migration-state and RLS checks use); it
does not run on a managed deployment: the row reads not applicable there (`[ ]`, not checked from this client), and nothing in this client checks it.

## `tuples.sweep_freshness`

**Symptom**: an unexpectedly old `last_swept_at`, or `pg_credentials
missing PG_PORT` / `psql binary not found` (local setup, not a sweep
problem).

**Cause**: this row reads `nexus.tuple_tenants.last_swept_at` alone. A tenant
is in that table once it has written a tuple or created an identity (RDR-253).
The sweep itself, which has a fourth arm for identity retention, runs every `SWEEP_INTERVAL_HOURS` (six hours), with its first
pass 60 seconds after engine boot (nexus-d94qm), as a second task
on the same scheduler as the T1 crash-safety sweep, and this row's
threshold (18 hours, three times the interval) is `NexusService.java`'s own
slack budget before a single transient miss is worth reporting.

**Reading the sweep's own counted record.** The row above can tell you the
sweep is stale; it cannot tell you *why*, because the sweep's own per-run
cause is a structured log line, never a persisted row:

```
event=tuple_sweep_run tenants_visited=<n> oldest_last_swept_at=<ts>
  scanned=<n> released=<n> dead_lettered=<n> purged=<n> purge_examined=<n>
  log_rows_purged=<n> log_purge_examined=<n> incomplete_cause=<NONE|TENANT_CAP|TENANT_ERROR|WALL_CLOCK>
```

Grep the engine's log for `event=tuple_sweep_run` around the stale window.
`incomplete_cause` is the worst cause seen across every tenant that visit
touched (severity order `NONE < TENANT_CAP < TENANT_ERROR < WALL_CLOCK`):
`TENANT_CAP` means one or more tenants hit their own per-arm share of
`NX_TUPLE_SWEEP_MAX_BATCHES_PER_TENANT` and will be revisited first next
run (order lives in the table via `last_swept_at`, not a cursor in the
JVM); `TENANT_ERROR` means a tenant's arms threw; `WALL_CLOCK` means
`NX_TUPLE_SWEEP_WALL_CLOCK_BUDGET_SECONDS` ran out at a tenant boundary. A
run with `scanned=0` and `incomplete_cause=NONE` is the healthy steady
state (nothing was expired or lapsed) — it is a run that never logs at all,
or a run whose `oldest_last_swept_at` keeps growing across several checks,
that is the actual failure.

## `tuples.park_slots`, `tuples.queue_depth`, `tuples.channel_delivery`

The three RDR-211 rows. Each has its own gate and threshold, described in
[Tuple Space § Client surface](../tuple-space.md#client-surface). In short:
`tuples.park_slots` warns at 75% of the engine's global park cap, and the
remedy is to find the callers holding parks open (`nx tuple stats`);
`tuples.queue_depth` warns above 1,000 available tasks on a `queue/<name>`
subspace, above 2,400 on the `aspects` queue (RDR-235; twice its routine bulk
backlog of 1,200), or at any dead-lettered task, so triage as under "Dead-letter triage"
below; `tuples.channel_delivery` warns when this session's push waiter is not
alive or last woke more than 75 s ago, and the fix is `/mcp` to restart the
server (the drain hook still delivers at the next prompt).

## Dead-letter triage

A row reaches `claim_state='dead'` at the template's `max_attempts` (3 for
`mailbox/<address>`), whether the cap was reached by `nack`s, lapsed
leases, or a mix. It leaves every claimant's view but stays readable:

1. `nx tuple rd <subspace> --pattern <KEY>=<VALUE>...` (or an empty pattern
   to read the whole subspace) — dead-lettered rows come back with their
   state, never with a `claim_id` (that field is rendered only by
   `in`/`inp`'s own response, so reading a dead row never leaks a means to
   ack or nack it).
2. `nx tuple stats <subspace>` to see the `dead` count against `total`.
3. Decide: a dead-lettered message usually means the intended recipient
   never processed it (crashed, was never dispatched, or the address was
   wrong). There is no client verb to revive or delete a dead-lettered row
   — `HttpTupleStore` exposes no delete operation, by design (the row is
   evidence).
4. If the row must be purged before its retention window (`out`'s
   `ttl_seconds`, default the template's `retention_seconds`; 7 days for
   `mailbox/<address>`), that is an admin SQL operation against the
   engine's Postgres, the same local-only admin path the doctor rows use:

   ```sql
   DELETE FROM nexus.tuples WHERE id = '<tuple id, lowercase hex>';
   ```

   `nexus.tuple_claim_log.tuple_id` is a nullable FK `ON DELETE SET NULL` —
   deleting the tuple row does not delete its claim-log history; the log
   rows survive with `tuple_id` nulled and `subspace`/`template`
   denormalized onto each row so they still read standalone. There is no
   other cleanup step.

## The claim log as the only history after a restore

`nexus.tuple_claim_log` is the append-only `claim`/`ack`/`nack`/`expire`/`dead`
audit trail — one row per transition, surviving the tuple row's own purge
(the FK above). After a point-in-time restore, `nexus.tuples` reflects
whatever state existed at the restore point, but leases and claims do not
resume where they left off: a restored row's `lease_until` is whatever it
was at the restore point, so it is claimable again the moment that time
passes (the availability predicate has no special case for "restored" —
see [Tuple Space § A row's life](../tuple-space.md#a-rows-life)). The claim
log is the only record of what happened to a tuple **between** the restore
point and the live cutover; there is no other audit trail to reconstruct
it from. Query it directly for forensics:

```sql
SELECT * FROM nexus.tuple_claim_log
WHERE tuple_id = '<tuple id>' OR (tuple_id IS NULL AND subspace = '<subspace>')
ORDER BY created_at;
```

## Templates change with an engine release, not with a data changeset

The eight templates (`mailbox/<address>`,
since RDR-211 `board/<topic>`, `queue/<name>`,
`lock/<resource>`, since RDR-220 `board/ci/<topic>`, since RDR-235 the
literal `aspects`, since bead nexus-mm7xj the engine-only `notice/memory/<project>`, and since RDR-265 the literal `session/state`) ship as YAML in engine resources
(`service/src/main/resources/tuples/templates/`), loaded and validated at
boot; a breach fails boot with the file and field
named. Changing a template's shape is an engine-release event — the same
cadence as any other engine change (see `docs/agents/engine-service-release.md`) — never a Liquibase data changeset. Removing a template whose rows
lapse by retention (`directory/<name>` left this way, nexus-hczdo.2.1) needs no data
changeset: the sweep purges a row on `expires_at` alone, and the engine rewrites no
data at boot. Removing one whose rows would outlive their retention needs an explicit data
changeset with a migration note (`ledger/<session_id>`, `tuples-012-1`); adding or widening
one does not.

Each template also carries a doc block: what it is for, who writes and reads it, what its fields and values mean, and a worked example. `nx tuple dictionary [NAME]` prints it next to the live census of that template's subspaces, and the `tuple_registry` MCP tool returns it with `doc=True`. That block is where a template's meaning is written down, mailbox `kind` values included; the skills still restate call shapes beside it.

## Board write notices: `memory_notice_failed` and `memory_notice_cap`

The engine posts one notice to `notice/memory/<project>` for each committed write to a `threads` or `asks` memory note (RDR-264). A notice never fails the write it follows, so the two things that go wrong show only in the engine log, as WARN lines:

- **Diagnosing `event=memory_notice_failed`** (fields `tenant`, `project`, `op`, `reason`). A notice insert, or the reconcile notice (`op=reconcile`), failed or waited out its 2 s `lock_timeout`. The write committed; every notice of that one call was rolled back together, and a reconcile that was due for it is not posted. A reader sees the change at its next reconcile (a reader reconciles when it starts, and on any reconcile notice). `reason` names the exception class and message: a lock-timeout reason is contention on the tenant's `tuple_tenants` row or the subspace's reconcile lock, so look for a burst of writers in one tenant; anything else is a real fault, so read the message.
- **Diagnosing `event=memory_notice_cap`** (fields `tenant`, `project`, `subspace`, `reason`). The write stopped posting upsert and delete notices to that subspace and posted one `reconcile` notice in their place, which tells the reader to re-list the project. `reason=cap`: the subspace holds `max_live_rows` (5,000) live notices, so readers are not draining them within the ten-minute retention, or a burst outran them; check that the board reader is running. `reason=write_limit`: one write changed more than 500 titles in the project (a large import or merge); the 501st and later titles got no notice of their own. Neither is a fault by itself; a steady stream of `cap` lines is the one to chase.

## `NX_TUPLE_TEMPLATE_DIR` must be unset in production

One test-only path exists beside the resource files: the engine also loads
templates from the directory named by `NX_TUPLE_TEMPLATE_DIR` when it is
set, logs that it did at boot, and lists both sources in `registry()`. A
directory set in production is a second, undeclared registry a client has
no way to distinguish from the real one — the `registry()` route's
`sources` field is how a caller (or a gate) can tell. `tests/e2e/cloud-
client-path-gate.sh` (RDR-205 Phase 3 Step 2) asserts this directly:
`registry()` against the deployed engine must report the resources source
only, so a stray `NX_TUPLE_TEMPLATE_DIR` in the production environment is a
red gate rather than a silent second registry. If that gate reds on this
assertion, the fix is environment hygiene on the engine deployment, never a
client-side workaround.
