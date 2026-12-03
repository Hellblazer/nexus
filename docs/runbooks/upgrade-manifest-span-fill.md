# The `manifest-span-fill` rung

The retire-keys sweep deletes the four span keys from the chunk rows (`line_start`, `line_end`,
`chunk_start_char`, `chunk_end_char`); the manifest's span columns (`line_start`, `line_end`, `char_start`,
`char_end`) are then the only copy. A manifest row written without a span (the orphan backfill writes NULL on
purpose) has NULL columns where its chunk row still holds one, and the engine counts it in `null_span_rows`.
This rung copies the chunk row's span onto those rows where it is exact (nexus-l8o33), before the sweep. It is
independent of `manifest-section-labels` (that rung is recorded once and reads converged after that, so it cannot
run a span pass), and shares its rule and guards, the title-rule record mark included:

- **The rule.** The chash has exactly one live manifest row in the tenant, that row is this one, and no tombstoned
  document holds it. A span is a property of one position in one file: a chunk shared by two rows holds the span of
  whichever wrote last, so every shared row stays NULL. Orphan-minted documents (`meta.backfill_from` is
  `t3_orphan`) are skipped. The chunk row's `indexed_at` and `title` must be attributable to the document, as for
  labels.
- **Column by column, fill-only, and only when the chunk row agrees.** Only a column that is NULL on the manifest row
  is written. A column the manifest already holds is never sent. A row whose stored column DIFFERS from a value the
  chunk row records is not filled at all and counted ("whose chunk row differs from a column the manifest already
  holds"): the disagreement is the one piece of evidence that the chunk row describes another position, and filling
  the row's other columns from it would join the lines of one writer to the characters of another. A partial row
  whose stored columns agree with the chunk row, or that the chunk row does not record, is filled on its NULL
  columns. A chunk value of 0 is "not recorded" (`make_chunk_metadata` writes 0 for it) and is not copied.
- **The engine counts by recorded value, so the count can reach zero.** The engine's `null_span_rows` counts a row with
  a NULL manifest column whose chunk key RECORDS a value, by the same rule as the rung (a positive line, a positive
  end, a start that is positive or beside a recorded end, integers only; nexus-qmrfi). A chunk written without lines
  (the writer puts 0) is not counted: there is nothing recorded to lose. Only a recorded span the rung leaves
  unused (shared chunk, deleted co-owner, unattributable chunk, contradicted column) stays in the count, and it
  reaches 0 when none remains. An engine older than the change counts every present key, so there the count does not
  reach zero for lineless chunks and the residue is accepted by name.
  **The sweep may drop values the count ignores.** A key that is present but is not a recorded span (a string
  such as `"7"`, a float such as `9.0`, a boolean, a null, a 0 or negative line, or a 0 start beside an
  unrecorded end) is not counted and does not hold the sweep back, and `nx t3 retire-keys --apply` deletes it
  with the other keys. `manifest_span` declines to write every one of those (the manifest columns hold recorded
  integer spans only), so no value the rung could have copied is lost. A string or float span that older indexing
  left on a chunk row is lost, though, and the dry run's `null_span_rows` cannot tell you it was there. The one
  table both halves are held to is `service/src/test/resources/manifest-span-cases.json`.
- **Labels are untouched.** The only write route (`append_manifest_many`) rewrites a row's labels from the request,
  so the rung sends the labels and `labels_written` it read just before the write, unchanged. A label written in
  the window between the scan and the write is carried, not reverted. A span column another writer filled in that
  window is kept when it equals the chunk row's value; when it differs, the row is not written at all (counted as
  changed before the write), by the same rule as a stored column that disagrees. The document's `indexed_at` is
  written back after each batch, as for labels, also when a request fails partway (including a request the engine
  committed before the client lost the answer).
- **Detect.** Converged from the recorded completion. Otherwise the dry run (a scan with no write). Unattended
  (`--auto`) against a managed service it reads nothing and is not applicable; the interactive `nx upgrade` scans,
  fills, verifies and records. Run it before `nx t3 retire-keys --apply`, then take the dry run's `null_span_rows`
  and accept only what the summary accounts for.
- **A write racing the rung is refused, not reverted** (nexus-tj0wu). The append puts a row's chash and labels
  from the request, so each row the rung sends carries `expected`: the chash, labels, `labels_written` and span
  columns it just read. The engine writes the row only while the stored row still holds them; a re-index, a label
  write or a span write that landed after the re-read makes it refuse that one row, and the rung counts it as
  "changed before the write" and goes on (the next `nx upgrade` takes it up again). The same guard protects
  `manifest-section-labels`. Not guarded: a row that gains a co-owner in that window (the engine does not see
  it), so still prefer a quiet tenant. **New client, engine without the guard:** such an engine ignores
  `expected`, writes the first request's rows unguarded (the rung's own fill of what it had just re-read, the
  behaviour before the guard) and restamps the documents' `indexed_at`; the client sees no
  `expected_refused_count` in the answer and raises `EngineOlderThanClientError`, so nothing is counted as
  guarded and the walk stops. Both rungs write the stamps of that request's documents back before the error
  leaves them (the labels rung as well as this one). Deploy the engine that carries the guard before running
  `nx upgrade` with this client; until then these two rungs end on that error, one request in.
- **The managed path is interactive, and slow.** Against a managed service `--auto` reads nothing; the interactive
  `nx upgrade` makes three walks of the whole catalog (the detect dry run, the fill, the verify dry run). Completion
  is recorded once: a manifest row that gains a NULL span later (an orphan backfill, say) is not refilled, and shows
  only in the retire-keys count.
- **Reading the result.** "Engine-comparable" is the count of rows with a NULL column and a chunk key that records a
  value (by value, not by presence), the same predicate `null_span_rows` uses, over the documents this scan walks.
  Against an engine older than nexus-qmrfi the engine's count is by key presence, so it is higher than this one
  and the rung's "engine count once written" line is a floor that engine will not reach. The scan skips `alias_of` documents and the
  engine does not, so compare the number with the retire-keys dry run's `null_span_rows` yourself: a difference is
  rows on alias documents, which the rung does not touch. The rung itself checks only its own bookkeeping, that the
  count equals the fillable rows plus the left
  rows, each left bucket named (shared with another document, repeated inside the document, also held by a deleted
  document, orphan-minted, ownership listing named another row, chunk row newer than the document or without
  `indexed_at` or titled for another document, chunk row differs from a stored column). Every counted row has a
  recorded span on the chunk row, so every left row is a recorded span that stays unused. It also prints the engine
  count to expect after the pass (the counted rows minus the fillable ones), and, apart, the rows the engine never
  counts because nothing is recorded (chunk missing, chunk with no key for the NULL columns, chunk whose keys are 0
  or not a number). A 409 from the engine for a request (a superseded collection, which the client raises as
  `SupersededCollectionWriteError`, or any other 409) defers those rows
  (`write_refused_409`) and the run goes on; the rung ends deferred and retries on the next `nx upgrade`.
