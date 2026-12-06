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
