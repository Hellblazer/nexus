# The retired `aspect-queue-tuples` rung and the aspect queue table

RDR-235 moved aspect extraction from the `aspect_extraction_queue` table to the
engine's `aspects` tuple queue. The `aspect-queue-tuples` rung that moved the
table's waiting rows is retired (nexus-hbnml): the rung, the table's
`/v1/aspects/queue/*` routes and the worker's table drain are gone, and the
engine drops the table with Liquibase changeset `aspects-005-2`.

**The drop is guarded and never halts a boot.** The changeset's precondition
counts the table's rows across ALL tenants (through a helper that lifts the
table's row-level security for that one count, because the migrating role sees no
row under it otherwise) and drops the table only when the count is zero; the drop
itself counts again inside its own transaction and refuses at the first row, so a
row that lands between the two counts is kept. With the count above zero the
changeset is skipped, NOT recorded as run, the boot goes on, and the next boot
evaluates it again.

**An engine drains a kept table once, at start.** An install an older client left
rows in keeps the table. Shortly after boot the engine moves its rows onto the
`aspects` queue, each in the transaction that deletes it: `pending` and
`in_progress` rows become tasks (a retrying row keeps its wait; the task names the
document's current collection; a document that already has a live task keeps that
task and the older row is deleted), `failed` rows become dead tasks that
`nx aspects requeue-failed` revives (unless the document is flagged sensitive:
that task stays dead). The log says `event=aspect_queue_rows_drained`
per tenant. The NEXT engine start finds the table empty and drops it, so the
retirement finishes with two starts. Run `nx daemon service stop`, then
`nx daemon service start` once after the first start has logged the drain.

**Rows that stay.** A row the drain cannot move is logged
(`event=aspect_queue_rows_retained rows=N reasons=...`) and counted on
`GET /v1/status` (`aspect_queue_table_present`, `aspect_queue_rows_retained`,
`aspect_queue_rows_retained_reasons`; `-1` means the table is present and its rows
could not be counted). `nx doctor --check-aspect-queue` fails with the count, the
reasons and a remedy, and the console Aspect Queue card shows the same. The reasons:
`body_over_cap` (a source path that makes the task body exceed 4,096 bytes),
`unknown_status`, `tuple_space_full` (the tenant is at the `aspects` queue's
10,000-task cap; the drain finishes after the backlog does), `no_aspects_template`
(an engine without the `aspects` template), `schema_violation` and `error`.
Documents whose rows stayed can be re-extracted with `nx enrich aspects <collection>`.

**Last resort, as the table owner.** If the rows are not worth moving, delete them
and restart the engine; the next start drops the table. The table is FORCE row-level
security, so the delete must run as its owner with that switched off for the
statement (the owner is the migration role, `nexus_admin` on a provisioned install,
`NX_DB_ADMIN_USER` where set, the engine's own database user on a single-role
install):

```sql
BEGIN;
ALTER TABLE nexus.aspect_extraction_queue NO FORCE ROW LEVEL SECURITY;
SELECT tenant_id, status, count(*) FROM nexus.aspect_extraction_queue GROUP BY 1, 2;
DELETE FROM nexus.aspect_extraction_queue;   -- or add a WHERE clause to keep some rows
ALTER TABLE nexus.aspect_extraction_queue FORCE ROW LEVEL SECURITY;
COMMIT;
```

The managed service held 0 rows in all five tenants when this shipped
(nexus-bpikw census, 2026-11-03).

**Producers.** `NX_ASPECT_QUEUE=table` is retired (nexus-bpikw): the indexer, the
MCP store path and the single-document hook log one warning per process
(`aspect_queue_table_mode_retired_using_tuples`, saying to unset the variable)
and queue the document on the tuple queue. `nx aspects requeue-failed` refuses
the value (exit 1, before it reads or writes). A producer host whose only worker
host is older than the release that introduced the tuple worker must upgrade
that host in the same step.

**Workers and producers older than this release.** A client from 7.90 through 7.94
still calls the table's routes, which now answer 404: its worker logs
`aspect_worker_claim_failed` about once per poll interval and its daemon logs a
failed reclaim sweep, and both go on draining the tuple queue. Upgrading the
client ends the noise. A client older than 7.90 (or any client with
`NX_ASPECT_QUEUE=table` before 7.95) produces to the TABLE by default and drains
only the table: against this engine its enqueue is a 404 and its documents get no
aspects until it is upgraded. Upgrade every host before the engine that drops the
table is deployed.
