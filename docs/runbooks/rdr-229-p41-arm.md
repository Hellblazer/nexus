# RDR-229 P4.1: arming the irreversible name-column drop (operator runbook)

This is the operator's half of the arming Sam ruled on 2026-12-05 (ask `rdr229-p41-arming`, option 2). The P4.1 drop move,
`rdr229-p41-drop`, removes the collection-name columns of the four chunk-family tables (`chunks`, `catalog_document_chunks`,
`chunk_orphaned_at`, and `topic_assignments.source_collection`). The other tables that carry a name column follow in P4.1's later
phases (E and F), so "every table" is true only once those have run. Once it completes, the way back is a
point-in-time restore and nothing else (`docs/runbooks/rdr-229-p31-rollback.md` ends at its registration). On an install whose deploy
sets `NX_IRREVERSIBLE_MOVE_ARM_REQUIRED`, the engine registers that move only after a row for it exists in
`nexus.irreversible_move_arms`. Writing the row is the arm. The setting reads as **on** for `1`, `true`, `on` or `yes`, and as **off** for unset, blank, `0`, `false`, `off` or `no`
(case does not matter, surrounding spaces are stripped, `MoveArming.armRequired`). Any other value is neither: the engine still boots, the registration pass refuses with
`ARM_SETTING_INVALID`, and `/v1/status` leaves the key out (step 0).

In this release no engine registers the move at all: the registration pass refuses until the engine's build declares P4.0 stage B (`NamePathRetired.PRESENT`, false in this tree)
and the B3 requirements (`NamePathRetired.B3_PRESENT`, true in this tree), so nothing below is live yet. Engine 0.1.208 ships the arming changeset `vectors-093-1` inert, so that changeset is no longer held; the release hold is the constant hold on `NamePathRetired.PRESENT=true` in `scripts/release-holds.txt`, which Sam lifts once step 0 shows the setting ON on the running engine. The refusals `NAME_PATH_NOT_RETIRED` and `B3_CONSTANT_ABSENT` have no
operator remedy: they name a build constant, and only a release that sets it clears them. Once a release declares both, an install that does not set `NX_IRREVERSIBLE_MOVE_ARM_REQUIRED`
(a local one, CI) registers the move by itself when every other condition holds, and this runbook does not apply to it.

There is no `nx` verb and no HTTP route that writes the row. It is SQL, run as `nexus_admin`.

**The arm is a cloud data write.** It is Sam's, inside an announced window, with his go for this move. Nothing below is run on a
shared engine without it.

## Step 0: check the setting on the running engine

The setting is a deploy value. Read it from the engine that is running, not from the deploy config you intend:

```
curl -s https://<engine host>/v1/status | jq .irreversible_move_arm_required
```

- `true`: the engine waits for an arm row. Go on.
- `false`: the engine would register the drop by itself. **Stop.** The release hold on `NamePathRetired.PRESENT=true` (`scripts/release-holds.txt`, checked by
  `scripts/check_release_holds.py` before an engine tag) must stay: the arming changeset `vectors-093-1` ships inert, because with `PRESENT` false the registration pass refuses every
  tick, and a tag that flips `PRESENT` to true while this setting is off would register the drop at the engine's first boot that meets the other conditions, with no restore point
  taken. Sam lifts the hold (deletes the line) once this step shows `true` on the running engine (Sam's ruling, T2 `nexus/sam-ruling-p41-hold-093-for-0208-2026-12-06`).
- key absent: the engine predates the field, **or** its setting is neither on nor off (`ARM_SETTING_INVALID`: the route leaves the key out rather than guess). Treat as `false`, and
  read the engine's deploy value before going on: a value from the list above makes the key appear.

## Step 1: check the drop is not already registered

```sql
SELECT label, registered_at, completed_at FROM nexus.data_moves WHERE label = 'rdr229-p41-drop';
```

Zero rows: go on. One row: the move is registered and the rollback window is closed; arming has no further effect.

## Step 2: take the restore point

Take a pgBackRest backup (or name a restore target) of the cloud database now, and note it: its backup label or the timestamp to
restore to. This is the point the whole drop is undone to, so take it after the last change you want kept and before step 3. The
table refuses a blank `restore_point`, so the row cannot be written without one.

## Step 2b: check the arm table exists

```sql
SELECT 1 FROM public.databasechangelog WHERE id = 'vectors-093-1' AND exectype IN ('EXECUTED', 'RERAN', 'MARK_RAN');
```

One row: go on. Zero rows: `nexus.irreversible_move_arms` was never created on this store (the engine has not run changeset `vectors-093-1`), so the step 3 INSERT fails
with 42P01, and the registering pass reports `ARMING_CHANGESET_UNRECORDED` (the same query, `armingChangesetRecorded`). Start an engine of this build so it runs its
migrations, then check again.

## Step 2c: check the client floor (the L4 ack of step 5)

The drop move's completion lets the next engine boot apply step 5 (changeset `vectors-095`, `rdr229-p41-step5-catalog_collections`, which requires `rdr229-p41-step5-name-lookup-functions` recorded first: that changeset rewrites 22 registry-by-label SQL functions to take the live row; the four A5 D2 functions, `reaper_expire_quarantine`, `reaper_expire_client_quarantine`, `gc_expire_quarantine` and `gc_expire_quarantine_bounded`, are not in it: A5 D2 rewrote them (149f413c71, in the drop move's on_complete), so lift condition 7 is met), after which a retired collection and a live
one can share a label and a model, and the collection and stats listings carry both rows. A client that builds a name-to-row map from those listings and was not rekeyed by
`collection_id` merges them into one. **The engine enforces no client floor**, so this is a check by hand, and it is the ack condition of the wire-contract entry for step 5
(`docs/wire-contract-pending.md`): the client release carrying the `collection_id` rekey (client half `879dcd58b0`) is published and is the floor of every client that reaches the
engine. Do not write the arm row (step 3) until that release is out and its floor is in place on every client of this store. Step 5 is held by its own line in
`scripts/release-holds.txt`, with eight conditions for lifting it (§ Step 5, below); this is the third of them.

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
refusing for another reason (`P41DropPass.Cause` has 18; the ones an operator meets first: `ARMING_CHANGESET_UNRECORDED` (step 2b), `ARM_SETTING_INVALID` (the deploy value is
neither on nor off), `ARM_ROW_ABSENT` (the setting requires a row and step 3 wrote none for this label), `GATE3_NOT_LATCHED`, `ID_UNIQUE_INDEX_NOT_VALID`, `REEMBED_MOVE_INCOMPLETE`;
`NAME_PATH_NOT_RETIRED` and `B3_CONSTANT_ABSENT` have no remedy short of a release). The pass logs one WARN `event=p41_drop_refused cause=<cause> detail="..."` per distinct (cause, detail) per engine boot, and nothing on
the later ticks that find the same thing, so search the engine log from the last boot, not the last few minutes. The cause names what is wrong (a gate not latched, an index not
valid, a predecessor move not complete). Fix that cause; the arm row stays valid.

## Taking it back

Before step 4's row appears, delete the arm row to stop the registration. This is a race, not a guarantee: the pass reads the arm row without a lock, and while it is refused it ticks
once a minute (`REFUSED_POLL`), so the window is about one minute at best, and a delete that commits after the pass has read the row and before it inserts the move does not stop
that tick. Check step 4's query after the delete; if the row is there, the registration won, and the only ways back are the pause and the restore point below.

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
  stage B ...") unless the transaction carries `nexus.p41_drop_builds = 'on:<pid>'` (the backend pid of the session that runs the text; the worker sets it with a transaction-local
  `set_config`), which only a worker built with stage B sets, and only for a move whose text mentions the setting (`P41DropBuilds.grant` keys on that; only the registration pass's row-text check needs the exact gate block). The gate compares the whole value, so a role or database default of
  the setting (`ALTER ROLE ... SET`, `ALTER DATABASE ... SET`) does not open it: `current_setting` does read such a default, but no default can name the pid of a session that
  has not connected yet; an operator who set such a default sees the ordinary gate refusal (55P03), as if nothing was set. (`pg_settings.source` cannot tell a default from a transaction-local value, since a custom setting has no `pg_settings` row; the pid is why the gate does not need it.) In this tree a worker that declares no builds (the five-argument create), an engine built missing either stage-B fact (`NamePathRetired.PRESENT` or `B3_PRESENT`), a row an administrator inserted by hand
  and a worker of a mixed fleet that lacks the code all end at that text: it refuses, changes nothing, writes no `failed_at`, and retries at the backoff, and this
  tree's failure handler flags the move "needs an operator" at the third attempt. The binaries from before this change are not in this tree. Whether one of them
  reaches the third attempt, and whether it ends in-flight index builds before each attempt (this tree's worker does not for this move: it waits for them,
  `ChunkFamily.waitsForIndexBuilds`), is unknown here. Treat an older engine serving this store as a risk of both. A stage-B engine's worker completes the move when
  it reaches the row. Do not leave an older engine serving.
- **A row registered before the gate.** The row's text is stored at registration and `registerIfAbsent` does nothing once the row exists, so a row a build without
  the gate registered keeps a text that nothing checks. The registration pass does not call such a row armed: while a worker can still run the row (not complete, not failed, and no other row's `supersedes` names it; a **paused** row counts, since
  a pause is a hold) and its `on_complete` does not carry the gate block of `p41-drop-on-complete.sql` exactly (a comment that names `nexus.p41_drop_builds` does not count) it reports
  `ROW_TEXT_LACKS_BUILDS_GATE` (log event `p41_drop_refused`) at every boot. No such row should exist outside a development database while `NamePathRetired.PRESENT` is false (a row an administrator inserted by hand is the one way one could; § Accepted limits of the gate). The way out is the
  replacement path below: a new move whose `supersedes` names `rdr229-p41-drop` takes the row out of the worker's open set, and the pass then finds the row and reports nothing. A failed row is
  out of it as well. Un-pausing does not clear the refusal.
- **The row is complete.** The columns the older engine queries are gone (42703). The gate does not help here; only the restore point does.

Do not flip the engine tag back, and do not run the P3.1 down-step: every rollback guard (the P3.1 down-step and re-add, and the
`<rollback>` blocks of vectors-068, vectors-088, vectors-090, vectors-091, vectors-092 and vectors-093) refuses with SQLSTATE 55000 as soon as a row labelled
`rdr229-p41-drop` exists, in any state, completed or failed or open. The rollbacks of vectors-094 (step 4's eleven changesets) and vectors-095 (step 5) are not that guard: step 4 and
step 5 run only after the drop move has completed, so a blanket refusal on the drop move's row would refuse every time. The rollback of vectors-095 refuses with 55000 once a label
is shared by more than one registry row, and restores the old registry keys while it is not (§ Step 5). That refusal is the point of the guards, not a fault. The guards stop a rollback or a down-step. Nothing stops an older engine from
starting against the store; that is held by what you deploy. (vectors-091, 092 and 093 matter because a
rollback runs the newest changesets first: without their guards a rollback would delete the reembed move's row and the jobs' source models before vectors-090 refused.)

The way back is the point-in-time restore of step 2, and only that. Restore the database to the backup label or timestamp you noted
there, then start the engine you want (the older one included). Everything written after that point is lost, so the decision to
restore is Sam's and is made in an announced window, like the arm.

## Accepted limits of the gate (admin-only)

The item 0 gate and the registration pass's row-text check stop an engine that never declared stage B. They do not stop an administrator of the engine's database, and Sam
has ruled that they need not (ask `linda/p41-gate-admin-paths`, 2026-12-06, "accept on the admin paths"; T2 `nexus/sam-ruling-p41-gate-admin-paths-2026-12-06`). Two paths remain, both accepted:

1. **A hand-inserted drop row without the gate block.** An administrator `INSERT`s an `rdr229-p41-drop` row whose `on_complete` lacks the item 0 block. A stage-B engine refuses it
   (the pass reports `ROW_TEXT_LACKS_BUILDS_GATE`), but an older engine's worker would run that text. No `BEFORE INSERT` trigger on `nexus.data_moves` guards the label.
2. **A hand-set token.** An administrator's own session sets `nexus.p41_drop_builds` to `'on:' || pg_backend_pid()` by hand before the text runs there. Role and database defaults are
   closed in code (the token carries the session's pid), so this takes a session the administrator controls.

Why they are accepted: each needs administrator rights over the engine's database, and an administrator with those rights can already drop the name columns directly. The gate is a
guard against an engine of the wrong build, not against the database's owner.

## Step 5: label reuse (`vectors-095`)

Step 5 applies on a boot after the drop move and step 4's eleven changesets (`vectors-094`) have completed. It drops `catalog_collections.superseded_by`, the name-model UNIQUE, the name
primary key and 44 name-path functions, and keys the registry by `(tenant_id, collection_id)`. From then a retired collection and a live one can share a label and a model. Its changeset
waits (CONTINUE, retried each boot, nothing recorded) until a precondition holds; the wait is visible on `/v1/status` `rdr229_completion.p41` (`missing` lists the ids not yet applied) and in
`nx doctor`'s RDR-229 P4.1 row.

Its own line in `scripts/release-holds.txt` was lifted for engine 0.1.209 on Sam's ruling of 2026-12-08 (T2 nexus/sam-ruling-p41-step5-holds-0209-2026-12-08), ahead of the eight conditions below: the changeset waits (CONTINUE, unrecorded) on the drop move, which cannot complete while `NamePathRetired.PRESENT` is false. The eight were the lift conditions:

1. **restore-ids is merged.** The registry export pages on `collection_id` once step 5 applies.
2. **A5 is done.** linda's 19 label-keyed sites that still need an id are fixed, her 44 unsure sites are triaged, and phase F's census diffs clean against T2
   `nexus/rdr229-p41-a5-label-census-2026-12-06`.
3. **The L4 client floor is in place** (step 2c): the client release carrying the `collection_id` rekey is the floor of every client that reaches the engine. The engine does not enforce it.
4. **The registry import is id-aware** (restore-ids, not Phase F). After step 5 the by-label registry import collapses a tombstone and a live row that share a label into one, and skips a
   live import onto a label that only a tombstone holds.
5. **A5 fix round 1 has landed:** the re-embed cutover reads and writes by `source_collection_id`.
6. **The A5 census addendum is triaged:** its aliased reads, its label helpers and the views that group by `cc.name`.
7. **The registry-by-label SQL functions are rewritten** (phase F rewrites 22; A5 D2 rewrote the other four, `reaper_expire_quarantine`, `reaper_expire_client_quarantine`, `gc_expire_quarantine` and `gc_expire_quarantine_bounded` (149f413c71, met); the list is T2 `nexus/rdr229-p41-step5-name-lookup-functions-2026-12-06`). Live functions that look the registry up by label with no live predicate pick an arbitrary row, or raise 21000, once a label is shared.
8. **Label reuse is guarded** (ask `p41-label-reuse-scope`, option A). A label a retired collection bears is not given to a live collection while that retired collection still has content: a chunk (in any embedding model's partition), a manifest row (`catalog_document_chunks`), a catalog document or a topic under its id, a queued aspect task whose body names the label, or a quarantined row of the retired collection (a row of a quarantine collection tagged with its id, or untagged in `quarantine-<label>`). A retired holder that has been emptied releases the label. Twelve client sites send a retired row's label back (T2 `nexus/rdr229-p41-a8-label-roundtrip-2026-12-06`); this keeps them from reaching the new holder. Each path answers its own way, and nothing is written:
   - **An upsert and a mint** are checked after the INSERT that would make the label live, on a new statement snapshot, so a retired holder that appeared after the upsert's read or the mint's draw is seen. The answer is a 409 `label_held_by_retired_content`. An upsert also asks before its INSERT when it is about to register a new row. An upsert that registers a tombstone (it names a successor) is not judged. A mint draws only labels that no row bears, so it refuses only when a retired row appears after the draw.
   - **A collection import** (restore-ids) judges a live row against retired rows already in the target store. The batch refuses it as a report row with rule `label_held_by_retired_content`; the single import answers the 409. A file that carries a tombstone and a live row of one label imports whole, and a row already in the store is skipped, not refused.
   - **A rename** keeps its own, wider refusal: a retired target with a row in any collection-scoped table (audit trails included) or a queued aspect task is refused with the rename's merge refusal (a 409 without a `reason`).
   - **A re-embed back to a retired source** (A to B, then B to A) starts with the upsert of A, which carries A's recorded model and version. With `keep_source` (A retired and still holding its chunks) it answers 409 `label_held_by_retired_content`. With an emptied A the upsert registers a new live row of A beside the emptied tombstone (after step 5 a tombstone cannot be re-registered), and the earlier job is marked `revived` as before.

**What the rollback restores.** The `<rollback>` of `vectors-095` is a 55000 refusal, not the drop-move guard of the older changesets, and it depends on label reuse. If any
`(tenant_id, name)` is borne by more than one registry row it raises (`rollback refused`) and changes nothing; from then the point-in-time restore of step 2 is the only way back. Otherwise it
re-adds `superseded_by` (a tombstone's successor name, filled from `superseded_by_id`; a row that names no successor keeps its own name; a live row `''`), restores the name primary key
and the name-model UNIQUE, and puts the CHECK that ties the two columns together back. It does **not** restore the 44 functions or the index predicates that read the old key; those come
back with the older engine's own changesets or the restore point.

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
`<release>` is the engine's stamped release (`dev` when it carries none) and `<nonce>` is eight hex digits per boot, so one boot of one engine is **two** rows: the pool's, and the
singleton-lock session's, which carries the same name with `/singleton-lock`. Every release in the list must be one that ships stage B (the release notes name it). A session that is not yours (a `psql`, a
backup) and whose name does not begin `nexus-service/` may be an engine from before the engine named its connections: find its host before arming.

The engine singleton lock (`EngineSingletonLock`, nexus-5tykh) is on by default on every install, cloud included: it refuses a second engine on the same database unless the operator set
`NX_ENGINE_SINGLETON_LOCK=off` or a pooler is configured (`NX_PGBOUNCER_ADMIN_URL`, where the lock is skipped with a WARN). Where it is on, the check is the two rows of the one engine; a
third row of another release is a second engine that opted out.

## While the step-4 changesets apply

The step-4 changesets wait for `completed_at` on the `rdr229-p41-drop` row. Never set it by hand: only the drop move's own completion sets it, and a hand-set
value lets the next boot drop the name columns with none of the drop move's checks run.

The boot that applies vectors-094 drops the collection-name columns of the eleven step-4 tables one changeset at a time. Three statements probe `pg_attribute` for a name column
and then name it, so a `DROP COLUMN` that lands between the probe and the statement gives that one statement a single 42703 (for example `column "collection" of relation
"document_highlights" does not exist`):

- the highlight insert that carries no collection (`HighlightNameFallback`, from the A3b branch; without it the highlight writers would fail every time on a dropped
  column);
- `ReembedJobHold`, which reads the name columns of the re-embed job table it holds;
- `CollectionDeleteFence`, which probes the label columns of the re-embed job table before it reads them.

Each is expected and harmless: the client's retry finds the column gone and uses the id alone, so it needs no action and no retry in the engine. Any other 42703 on a step-4 table
during or after that boot is a writer that still names a dropped column: stop and report it.

### Waiting residue moves

The step-4 changesets of `catalog_documents`, `document_aspects` and `document_highlights` do not run while a `rdr229-p31-residue-*` data move is incomplete (catalog-052's templates name
`physical_collection` and `collection`, which those changesets drop). The three tables keep their name columns, and the boot skips the changesets without recording them, until every
residue move is complete (it has `completed_at`, or the move that supersedes it is complete) and the engine restarts: the next boot applies them. The head, `rdr229-p31-residue-catalog-documents`,
registers the aspects and highlights moves when it completes, so an open head holds all three; a residue move that failed and that nothing supersedes holds them until an operator resumes or supersedes it.
To see what holds them, as `nexus_admin`: `SELECT label, completed_at, failed_at FROM nexus.data_moves WHERE label LIKE 'rdr229-p31-residue-%' AND completed_at IS NULL;`

## The move is paged or failed

The move's `on_complete` runs in one transaction and rolls back whole on any error, so a refusal changes nothing. The page
`/v1/status` `boot_work` carries the SQLSTATE, the step, `bound_ms` and the retries, and not the message; `nx doctor` renders the step and the SQLSTATE, the retry count, and the bound only for a timeout state (57014, 55P03 with a bound), and not the message either: the route is unauthenticated, so the message
(which can name an object or a key) is kept off it (`MoveReasons`, `StatusHandler`). The full text is in the engine log: `event=data_move_blocked` and
`event=data_move_needs_operator` carry it as `reason=`, `event=data_move_failed` as `error=` (`MoveEvents`). It is also in the table, read as `nexus_admin`:
`nexus.data_moves.last_transient` while the move is retrying, `nexus.data_moves.failure` once it has failed. Read the SQLSTATE from the page, then the message from there:

- **55P03, a precondition is not met.** The message (in the log or the table, not on the page) names it: the engine running the move does not carry stage B (the gate above: its worker did not set
  `nexus.p41_drop_builds` to `on:<its pid>`; an engine of the stage-B build completes the move, and an older engine must not be serving), an id unique index absent or INVALID, a
  supporting index missing for an id key (the message lists the key), a stamp or id `NOT NULL` CHECK missing or not validated (it lists each by name), a name-key index
  with no id twin (a VALID `pci_` index over a name predicate with no VALID id twin; an INVALID one is not counted, as the registration pass does not count it).
  Nothing is lost by waiting; the move retries at its backoff (30 s, doubling to 15 min) and is flagged "needs an operator" from the third failure. The rechecks of the text (item 1) that raise it are, in order:
  an id key with no supporting index; a chunk leaf with no valid unique id key; `idx_chunk_orphaned_at_id_chash_uq` missing or invalid; one of the four id foreign keys missing or not
  validated (`fk_catalog_chunks_chunk_id`, `chunk_orphaned_at_chunk_id_fk`, `topic_assignments_chunk_id_fk`, `chunks_collection_id_fk`); one of the five id indexes of `IdUniqueIndexPass`
  missing, not valid or not ready; a stamp or id `NOT NULL` CHECK missing or not validated.
  Clear the named one. The engine's own index pass builds the id **indexes** (restart the engine, or wait for its next pass), and the stamp moves or a CHECK validation clear the CHECKs.
  The four id foreign keys are not the index pass's, and no changeset creates them. The chunks swap data move adds the three child keys (`fk_catalog_chunks_chunk_id`,
  `chunk_orphaned_at_chunk_id_fk`, `topic_assignments_chunk_id_fk`) NOT VALID, and the moves `rdr229-fkvalidate-<table>-chunk-fk` validate them (`Rdr229SwapMove`, `FkTwins`).
  `chunks_collection_id_fk` comes from the per-leaf route and adoption, and the moves `rdr229-fkvalidate-chunks-leaf-*` validate it (`Rdr229ChunksFk`). So read their rows and state,
  not `databasechangelog`: `SELECT label, completed_at, failed_at, transient_retries, last_transient FROM nexus.data_moves WHERE label LIKE 'rdr229-fkvalidate-%' OR label LIKE 'rdr229-swap%'`.
  Wait for the validation moves to complete, or find out why they are not (the log and `last_transient` of the move that is not). Do not validate or create a key by hand. The next retry completes the move; no reset is needed.
  The P3.2 raise rule applies here as well as to 57014: after two timeouts of either kind (57014, or a 55P03 that carries `bound_ms`) raise `statement_timeout_ms` alone to 4000 by a superseding move (below).
  Two kinds of 55P03 look alike. A refusal the move's own text raises (the gate, the recheck) has " refused: " in its message and waited on no lock, so the page and the
  `data_move_needs_operator` event name no bound (`bound_ms` is `-` in the log and null on `/v1/status`). A real lock timeout, a wait of 700 ms behind a lock holder that ran out,
  carries `bound_ms` 700 and no " refused: ". Read the message in the log or the table first: a timeout needs no precondition fixed, only the holder gone (a long transaction, a
  DDL), and it retries by itself.
  A holder that is an autovacuum worker is the exception to the third-failure rule (swap-autovacuum). For the chunks swap, the adoption, the per-leaf validations, the name-key drop
  and P4.1's drop, a lock timeout whose only holders are ordinary autovacuum workers does not count. For the first three the holders read are those on `nexus.chunks` or a leaf. The
  two drops take ACCESS EXCLUSIVE, so theirs are read on every relation they lock that way (the chunk tree and, for the name-key drop, the tables whose keys it drops and
  `catalog_collections`; for P4.1's drop, `catalog_document_chunks`, `chunk_orphaned_at`, `topic_assignments`, `live_chunks` and `collection_vector_stats`). A reader or writer
  there is a holder too, so the failure counts, if its transaction was already older than the 700 ms lock bound when the attempt failed; a younger one queued behind the drop
  and is ignored. A SHARE UPDATE EXCLUSIVE holder (a manual `VACUUM`, a `CREATE INDEX CONCURRENTLY`) counts whatever the age of its transaction. When it does not count: the log has `event=data_move_blocked_by_autovacuum` (label, step, the worker pids, the
  relations), the public text says "blocked by autovacuum", the retry comes every 60 s instead of on the ladder, an in-flight index build is ended per move kind: the swap ends builds on its first attempt and on a retry after a real strike but not on a retry after an autovacuum-only failure; the adoption ends builders only when its own lock times out with every blocker a builder, so with an autovacuum holder it ends none; a per-leaf validation ends none; the name-key drop and P4.1's drop end none, since each waits for builds. The move completes within
  about a minute of the autovacuum ending. After 30 minutes of it the move is flagged "needs an operator" with the reason `blocked_by_autovacuum` and keeps retrying; that is a long
  vacuum, not a stuck move: look at the worker in `pg_stat_activity` (the HNSW vacuums measured on file took 367.6 s, 145.0 s on a PITR fork with autovacuum's throttle, and 61.4 s, RDR-230; 30 minutes is our judgement and no measurement approaches it) and wait, or end it yourself if you must. Resetting the retry count in that state lets the next attempt end in-flight builds, as a first attempt does. The 20-retries rule and the ladder count the failures that were not autovacuum's only. A vacuum that prevents wraparound,
  a holder that is anything but an autovacuum worker, and a read that found nobody count as any other lock timeout. The ceiling's clock is in memory, so an engine restart starts the
  30 minutes again, and so does a deferral behind an index build or a pause.
- **2BP01, an object depends on a name column.** An operator's view, rule or policy, a trigger whose column list or `WHEN` names the column, or a foreign key of another table that
  references it sits over `chunks.collection`, `catalog_document_chunks.collection`, `chunk_orphaned_at.collection` or `topic_assignments.source_collection`. The error names the
  object, and the move is flagged "needs an operator" on the first failure, because it will not go away by itself. A probe reads
  the dependencies before any table lock is taken, so waiting here does not stall writers. Drop the object (`DROP VIEW ...`); the
  first retry after it is the move's 30 s backoff (not the next tick), and that attempt completes the move. Re-create the object over the id column afterwards if you still need it. An index is not a cause: an index, CHECK or key over a dropped column
  depends on it automatically and is dropped with it, silently. `DROP COLUMN ... RESTRICT` refuses only an object that depends on the column by a normal dependency, and the
  probe reads `pg_depend` for exactly those.
- **57014, the statement timed out.** The attempt ran past the move's `statement_timeout_ms` (1400 ms, registered with the move;
  its `on_complete` lock wait is half of it, clamped under the deadlock timeout). Each attempt holds the move's table locks until it
  times out or finishes, so repeated attempts cost chunk writers a stall of up to that wait each time, at the retry backoff. The P3.2
  rule is to raise `statement_timeout_ms` alone to 4000 after two timeouts and record why. The registered row cannot be edited: RDR-246 does not edit a registered parameter, and
  the engine's registration (`registerIfAbsent`, `ON CONFLICT (label) DO NOTHING`) does nothing once the row exists, so a new engine release does not change it either. The path is a
  superseding move (below), with `statement_timeout_ms` set to 4000.
- **Any other SQLSTATE, the move failed.** In `on_complete` only 55P03, 57014 (and the other timeout and shutdown states 57P01 to 57P03), 40P01, 40001, a connection error (class 08)
  or a resource error (class 53) are retried, and 2BP01 for this move as above; every other state is permanent (`DataMoveFailureClassifier`). The usual one is **P0001**: a post-condition
  at the end of the move (item 10 of its text) raises a plain exception. The worker writes `failed_at`. (A missing supporting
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

The engine release that registers the replacement must add its label to those three; a replacement registered by SQL alone runs without them. One consequence for a SQL-only replacement at `statement_timeout_ms` 4000: a move outside `ChunkFamily.waitsForIndexBuilds` ends in-flight index builds at each attempt, where the label-keyed
move waits for them and defers. Its completion lock wait is held under PostgreSQL's 1 s `deadlock_timeout` all the same: a bounded chunk-family move with an `on_complete` gets 900 ms
(`VerifyingFinisher.WAITING_LOCK_TIMEOUT_CEILING_MS`, `lockTimeoutMs(DataMove)`), so the move gives up (55P03) before the deadlock check could end a `CREATE INDEX CONCURRENTLY` that starts inside the wait.
A 55P03 at 900 ms is a lock timeout like any other: it counts toward `MoveRetryPolicy` and, three in a row at `on_complete`, puts the move in needs-an-operator, as a 2000 ms one did.
Not capped: an unbounded move (5000 ms), a stamp or id-twin validation move (label `rdr229-stamp-` or `rdr229-fkvalidate-`, re-runs included, whose `VALIDATE` blocks no writer), and a chunk-family move with no
`on_complete`; each keeps min(5000 ms, half its bound). The engine-release route above still gives the replacement the wait for builds, which a
SQL-only replacement does not get, so prefer it. The stage-B gate is the exception:
it is keyed on the move's text, so a replacement that carries this engine's `on_complete` is still gated, and a replacement whose text lacks the gate is not this move's text and is
not covered by this runbook.
