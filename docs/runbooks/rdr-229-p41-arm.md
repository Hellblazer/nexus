# RDR-229 P4.1: arming the irreversible name-column drop (operator runbook)

This is the operator's half of the arming Sam ruled on 2026-12-05 (ask `rdr229-p41-arming`, option 2). The P4.1 drop move,
`rdr229-p41-drop`, removes the collection-name columns of the four chunk-family tables (`chunks`, `catalog_document_chunks`,
`chunk_orphaned_at`, and `topic_assignments.source_collection`). The other tables that carry a name column follow in P4.1's later
phases (E and F), so "every table" is true only once those have run. Once it completes, the way back is a
point-in-time restore and nothing else (`docs/runbooks/rdr-229-p31-rollback.md` ends at its registration). On an install whose deploy
sets `NX_IRREVERSIBLE_MOVE_ARM_REQUIRED`, the engine registers that move only after a row for it exists in
`nexus.irreversible_move_arms`. Writing the row is the arm. On any other install (a local one, CI) the engine registers the move by
itself once every other condition holds and this runbook does not apply.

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

After the move is registered there is no taking it back except by the restore point of step 2.

## Older binaries and rolling back

Once the move row exists (step 4, or earlier when the engine registered it by itself), **no engine from before P4.1's stage B may
start against the store.** Such an engine still reads and writes the collection name, and its first boot finds the drop either
registered (it knows no move of that label, and its worker is not built to carry it) or complete (the columns it queries are gone).
Do not flip the engine tag back, and do not run the P3.1 down-step: every rollback guard (the P3.1 down-step and re-add, and the
`<rollback>` blocks of vectors-068, vectors-088 and vectors-090) refuses with SQLSTATE 55000 as soon as a row labelled
`rdr229-p41-drop` exists, in any state, completed or failed or open. That refusal is the point of the guards, not a fault.

The way back is the point-in-time restore of step 2, and only that. Restore the database to the backup label or timestamp you noted
there, then start the engine you want (the older one included). Everything written after that point is lost, so the decision to
restore is Sam's and is made in an announced window, like the arm.

## The move is paged or failed

The move's `on_complete` runs in one transaction and rolls back whole on any error, so a refusal changes nothing. The page
(`/v1/status` `boot_work`, `nx doctor`) names the cause. Read the SQLSTATE in the recorded error:

- **55P03, a precondition is not met.** The message names it: an id unique index absent or INVALID, a stamp or id `NOT NULL` CHECK
  missing or not validated (it lists each by name), a name-key index with no id twin. Nothing is lost by waiting; the move retries at
  its backoff (30 s, doubling to 15 min) and is flagged "needs an operator" from the third failure. Clear the named precondition: the
  engine's own index pass builds the id indexes (restart the engine, or wait for its next pass), and the stamp moves or the CHECK
  validation clear the others. The next retry completes the move; no reset is needed.
- **2BP01, an object depends on a name column.** An operator's view, rule or index sits over `chunks.collection`,
  `catalog_document_chunks.collection`, `chunk_orphaned_at.collection` or `topic_assignments.source_collection`. The error names the
  object, and the move is flagged "needs an operator" on the first failure, because it will not go away by itself. A probe reads
  the dependencies before any table lock is taken, so waiting here does not stall writers. Drop the object (`DROP VIEW ...`); the
  next tick completes the move. Re-create the object over the id column afterwards if you still need it.
- **57014, the statement timed out.** The attempt ran past the move's `statement_timeout_ms` (1400 ms, registered with the move;
  its `on_complete` lock wait is half of it, clamped under the deadlock timeout). Each attempt holds the move's table locks until it
  times out or finishes, so repeated attempts cost chunk writers a stall of up to that wait each time, at the retry backoff. The P3.2
  rule is to raise `statement_timeout_ms` alone to 4000 after two timeouts and record why. It is a registered parameter, which
  RDR-246 says is not edited by hand: raise it in the engine's registration, not in the row.
- **P0001, the move failed.** A check the move cannot wait out (a key with no supporting index, a name-key index over a predicate
  with no id twin) raises a plain exception, and the worker writes `failed_at`. A failed move stays failed across restarts and is not
  retried. Its row still exists, so **it blocks every rollback guard** as above. The fix is the one RDR-246 gives for any failed move
  ("Changing a move"): a new changeset whose one INSERT registers a replacement move and names the failed label in `supersedes`.
  Do not edit the failed row. Until the replacement is registered, the point-in-time restore is the only way back.
