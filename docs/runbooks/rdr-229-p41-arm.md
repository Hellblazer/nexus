# RDR-229 P4.1: arming the irreversible name-column drop (operator runbook)

This is the operator's half of the arming Sam ruled on 2026-12-05 (ask `rdr229-p41-arming`, option 2). The P4.1 drop move,
`rdr229-p41-drop`, removes the collection-name columns of the four chunk-family tables (`chunks`, `catalog_document_chunks`,
`chunk_orphaned_at`, and `topic_assignments.source_collection`). The other tables that carry a name column follow in P4.1's later
phases (E and F), so "every table" is true only once those have run. Once it completes, the way back is a
point-in-time restore and nothing else (`docs/runbooks/rdr-229-p31-rollback.md` ends at its registration). On an install whose deploy
sets `NX_IRREVERSIBLE_MOVE_ARM_REQUIRED`, the engine registers that move only after a row for it exists in
`nexus.irreversible_move_arms`. Writing the row is the arm. In this release no engine registers the move at all: the registration pass
refuses until the engine's build declares P4.0 stage B (`NamePathRetired.PRESENT`, false in this tree), so nothing below is live yet. Once a
release declares it, an install that does not set `NX_IRREVERSIBLE_MOVE_ARM_REQUIRED` (a local one, CI) registers the move by itself when every other
condition holds, and this runbook does not apply to it.

There is no `nx` verb and no HTTP route that writes the row. It is SQL, run as `nexus_admin`.

**The arm is a cloud data write.** It is Sam's, inside an announced window, with his go for this move. Nothing below is run on a
shared engine without it.

## Step 0: check the setting on the running engine

The setting is a deploy value. Read it from the engine that is running, not from the deploy config you intend:

```
curl -s https://<engine host>/v1/status | jq .irreversible_move_arm_required
```

- `true`: the engine waits for an arm row. Go on.
- `false`: the engine would register the drop by itself. **Stop.** The held changeset (`vectors-093-1`) must not ship, or the drop
  registers at the engine's first boot that meets the other conditions, with no restore point taken.
- key absent: the engine predates the field. Treat as `false`.

## Step 1: check the drop is not already registered

```sql
SELECT label, registered_at, completed_at FROM nexus.data_moves WHERE label = 'rdr229-p41-drop';
```

Zero rows: go on. One row: the move is registered and the rollback window is closed; arming has no further effect.

## Step 2: take the restore point

Take a pgBackRest backup (or name a restore target) of the cloud database now, and note it: its backup label or the timestamp to
restore to. This is the point the whole drop is undone to, so take it after the last change you want kept and before step 3. The
table refuses a blank `restore_point`, so the row cannot be written without one.

## Step 3: write the arm row

Arming states that every engine serving this store runs P4.0 stage B and the B3 requirements. Check that first (§ Every engine serving this store, below);
neither the registration nor the drop checks it for an engine other than the one running them.

As `nexus_admin`, replacing the two values:

```sql
INSERT INTO nexus.irreversible_move_arms (move_label, armed_by, restore_point)
VALUES ('rdr229-p41-drop', '<who is arming>', '<pgBackRest backup label or restore timestamp from step 2>');
```

The move label is exact. A row for any other label arms nothing.

## Step 4: verify the registration

The registering pass reads the table on its next turn (within about a minute of an engine that is up). Then:

```sql
SELECT label, registered_at, completed_at FROM nexus.data_moves WHERE label = 'rdr229-p41-drop';
```

One row means the drop has registered and runs from here under the move worker. If after several minutes there is none, the pass is
refusing for another reason: the engine logs one line per refusal naming the cause (a gate not latched, an index not valid, a
predecessor move not complete). Fix that cause; the arm row stays valid.

## Taking it back

Before step 4's row appears, delete the arm row to stop the registration:

```sql
DELETE FROM nexus.irreversible_move_arms WHERE move_label = 'rdr229-p41-drop';
```

After the move is registered, until it completes, **pausing it stops it**: the move worker skips a paused move, and the completion transaction only writes
`completed_at` on a row that is not paused, so a pause committed at any point before the completion keeps the drop from running. As `nexus_admin`:

```sql
UPDATE nexus.data_moves SET paused_at = now(), paused_by = '<who is pausing>'
 WHERE label = 'rdr229-p41-drop' AND completed_at IS NULL AND paused_at IS NULL;
```

`SET paused_at = NULL` (and `paused_by = NULL`) resumes it. A pause is a hold, not an undo: it does not remove the row, so the rollback guards keep refusing (§ Older binaries
and rolling back). Once the move has completed there is no taking it back except by the restore point of step 2.

## Older binaries and rolling back

Once the move row exists (step 4, or earlier when the engine registered it by itself), **no engine from before P4.1's stage B may
start against the store.** Such an engine still reads and writes the collection name. What it does with the row depends on the row's state:

- **The row is registered and open.** What this tree's code does, and what it cannot say. The row carries its own `on_complete`, and a worker works every open row of
  `nexus.data_moves` with no filter on the label. The text opens with a stage-B gate: it refuses with 55P03 ("the engine running this move does not carry P4.0
  stage B ...") unless the transaction carries `nexus.p41_drop_builds = 'on'`, which only a worker built with stage B sets, and only for a move whose text reads
  it. In this tree a worker that declares no builds (the five-argument create), an engine built with neither stage-B fact, a row an administrator inserted by hand
  and a worker of a mixed fleet that lacks the code all end at that text: it refuses, changes nothing, writes no `failed_at`, and retries at the backoff, and this
  tree's failure handler flags the move "needs an operator" at the third attempt. The binaries from before this change are not in this tree. Whether one of them
  reaches the third attempt, and whether it ends in-flight index builds before each attempt (this tree's worker does not for this move: it waits for them,
  `ChunkFamily.waitsForIndexBuilds`), is unknown here. Treat an older engine serving this store as a risk of both. A stage-B engine's worker completes the move when
  it reaches the row. Do not leave an older engine serving.
- **A row registered before the gate.** The row's text is stored at registration and `registerIfAbsent` does nothing once the row exists, so a row a build without
  the gate registered keeps a text that nothing checks. The registration pass does not call such a row armed: while the row is open and its `on_complete` does not read
  `nexus.p41_drop_builds` it reports `ROW_TEXT_LACKS_BUILDS_GATE` (log event `p41_drop_refused`) at every boot. No such row can exist outside a development database
  while `NamePathRetired.PRESENT` is false. The way out is the replacement path below (a new move that supersedes it).
- **The row is complete.** The columns the older engine queries are gone (42703). The gate does not help here; only the restore point does.

Do not flip the engine tag back, and do not run the P3.1 down-step: every rollback guard (the P3.1 down-step and re-add, and the
`<rollback>` blocks of vectors-068, vectors-088, vectors-090, vectors-091, vectors-092 and vectors-093) refuses with SQLSTATE 55000 as soon as a row labelled
`rdr229-p41-drop` exists, in any state, completed or failed or open. That refusal is the point of the guards, not a fault. (vectors-091, 092 and 093 matter because a
rollback runs the newest changesets first: without their guards a rollback would delete the reembed move's row and the jobs' source models before vectors-090 refused.)

The way back is the point-in-time restore of step 2, and only that. Restore the database to the backup label or timestamp you noted
there, then start the engine you want (the older one included). Everything written after that point is lost, so the decision to
restore is Sam's and is made in an announced window, like the arm.

## Every engine serving this store

Arming states that every engine serving this store runs P4.0 stage B and the B3 requirements. Two things check an engine, and each checks only the engine that runs it: the
registration pass reads that engine's build constants, and the drop's gate (above) reads the setting the completing engine's worker set. Neither looks at another engine that is
connected and serving. After the drop that engine gets 42703 on every query that names a dropped column.

Check before step 3, as `nexus_admin`, by listing the connected engines and their versions:

```sql
SELECT application_name, count(*) AS backends, min(backend_start) AS since
  FROM pg_stat_activity
 WHERE datname = current_database() AND application_name LIKE 'nexus-service/%'
 GROUP BY application_name ORDER BY application_name;
```

The engine sets this itself: it names every connection of its pool `nexus-service/<release>/<nonce>` (`BackendReaper.newApplicationName`, set on the pool in `Main`).
`<release>` is the engine's stamped release (`dev` when it carries none) and `<nonce>` is eight hex digits per boot, so one row is one boot of one engine. The engine's singleton-lock
session carries the same name with `/singleton-lock`. Every release in the list must be one that ships stage B (the release notes name it). A session that is not yours (a `psql`, a
backup) and whose name does not begin `nexus-service/` may be an engine from before the engine named its connections: find its host before arming.

A local install runs one engine: the engine singleton lock (`EngineSingletonLock`, nexus-5tykh) refuses a second engine on the same database, unless the operator opted out of the lock
or a pooler is configured. The check there is the one row of the engine you started.

## The move is paged or failed

The move's `on_complete` runs in one transaction and rolls back whole on any error, so a refusal changes nothing. The page
(`/v1/status` `boot_work`, `nx doctor`) names the cause. Read the SQLSTATE in the recorded error:

- **55P03, a precondition is not met.** The message names it: the engine running the move does not carry stage B (the gate above: its worker did not set
  `nexus.p41_drop_builds`; an engine of the stage-B build completes the move, and an older engine must not be serving), an id unique index absent or INVALID, a
  supporting index missing for an id key (the message lists the key), a stamp or id `NOT NULL` CHECK missing or not validated (it lists each by name), a name-key index
  with no id twin (a VALID `pci_` index over a name predicate with no VALID id twin; an INVALID one is not counted, as the registration pass does not count it).
  Nothing is lost by waiting; the move retries at its backoff (30 s, doubling to 15 min) and is flagged "needs an operator" from the third failure. Clear the named
  precondition: the engine's own index pass builds the id indexes (restart the engine, or wait for its next pass), and the stamp moves or the CHECK validation clear the
  others. The next retry completes the move; no reset is needed.
  A refusal the move's own text raises (the gate, the recheck) waited on no lock, so the page and the `data_move_needs_operator` event name no bound (`bound_ms` is `-`);
  a bound is named only when the server's own lock timeout or statement timeout fired.
- **2BP01, an object depends on a name column.** An operator's view, rule or policy, a trigger whose column list or `WHEN` names the column, or a foreign key of another table that
  references it sits over `chunks.collection`, `catalog_document_chunks.collection`, `chunk_orphaned_at.collection` or `topic_assignments.source_collection`. The error names the
  object, and the move is flagged "needs an operator" on the first failure, because it will not go away by itself. A probe reads
  the dependencies before any table lock is taken, so waiting here does not stall writers. Drop the object (`DROP VIEW ...`); the
  next tick completes the move. Re-create the object over the id column afterwards if you still need it. An index is not a cause: an index, CHECK or key over a dropped column
  depends on it automatically and is dropped with it, silently. `DROP COLUMN ... RESTRICT` refuses only an object that depends on the column by a normal dependency, and the
  probe reads `pg_depend` for exactly those.
- **57014, the statement timed out.** The attempt ran past the move's `statement_timeout_ms` (1400 ms, registered with the move;
  its `on_complete` lock wait is half of it, clamped under the deadlock timeout). Each attempt holds the move's table locks until it
  times out or finishes, so repeated attempts cost chunk writers a stall of up to that wait each time, at the retry backoff. The P3.2
  rule is to raise `statement_timeout_ms` alone to 4000 after two timeouts and record why. The registered row cannot be edited: RDR-246 does not edit a registered parameter, and
  the engine's registration (`registerIfAbsent`, `ON CONFLICT (label) DO NOTHING`) does nothing once the row exists, so a new engine release does not change it either. The path is a
  superseding move (below), with `statement_timeout_ms` set to 4000.
- **P0001, the move failed.** A post-condition at the end of the move (item 10 of its text) raises a plain exception, and the worker writes `failed_at`. (A missing supporting
  index and a name-key index with no id twin are not this: both are 55P03 above.) A failed move stays failed across restarts and is not
  retried. Its row still exists, so **it blocks every rollback guard** as above. The fix is the one RDR-246 gives for any failed move
  ("Changing a move"): a new changeset whose one INSERT registers a replacement move and names the failed label in `supersedes`.
  Do not edit the failed row. Until the replacement is registered, the point-in-time restore is the only way back.

### A superseding move

A replacement move (a new label, for example `rdr229-p41-drop-2`, with the `on_complete` text of this engine's resource and the parameters you need, named `rdr229-p41-drop` in
`supersedes`) is the way to change a registered row's parameters or to replace a failed one. The original row stays, so the rollback guards, which match its exact label, keep
refusing, and the completion check reads the superseded move as complete once the replacement is.

What a superseding move under another label does **not** inherit. Three behaviours of the engine are keyed on the exact label `rdr229-p41-drop`, deliberately, by name
and never by prefix:

- the wait for in-flight index builds (`ChunkFamily.waitsForIndexBuilds`): without it each attempt ends the builds;
- the retry of 2BP01 as "needs an operator" (`DataMoveFailureClassifier.operatorObject`): without it 2BP01 is a permanent failure and the move needs another superseding move;
- finishing on an empty store with no worker libraries (`DataMoveWorker.EMPTY_STORE_FINISHABLE`).

The engine release that registers the replacement must add its label to those three; a replacement registered by SQL alone runs without them. The stage-B gate is the exception:
it is keyed on the move's text, so a replacement that carries this engine's `on_complete` is still gated, and a replacement whose text lacks the gate is not this move's text and is
not covered by this runbook.
