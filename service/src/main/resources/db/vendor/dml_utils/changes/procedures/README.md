# Stored procedures

One procedure per `.sql` file, grouped by the schema that owns it, loaded by
`changes/procedures.xml` (one `createProcedure` per `runOnChange` changeset; the
matching drop lives in `changes/procedures-rollback/`).

A routine is a procedure only when it has to `COMMIT`: a function cannot commit,
so it can never leak transaction control into code that must run inside the
caller's transaction. Everything else in dml_utils is a function (see
[`../functions/README.md`](../functions/README.md)). The procedures here are
`SECURITY INVOKER`, like the functions they replace.

## Committing entry points

`dml_utils.run_migration_chunks` and `dml_utils.run_function_over_table` are
procedures. Each `COMMIT`s after every launch, wait and settle step, so the
coordinator never holds one snapshot across chunks: its `backend_xmin` is renewed
at every step instead of staying at the value from the start of the call. This is
what lets `VACUUM` reclaim the rows of every chunk already committed while the run
is still going; the chunk workers still commit autonomously in `pg_background`,
but the calling session no longer holds the vacuum horizon until the statement
returns.

A procedure that `COMMIT`s must be `CALL`ed at top level: not inside an explicit
transaction block (`BEGIN ... COMMIT`), not from a function, and not through a
client that wraps the call in a transaction. PostgreSQL then fails the first
`COMMIT` with `2D000` (`invalid_transaction_termination`). Both entry points
`COMMIT` as their first statement, so a misplaced call fails before any run
exists and changes nothing. The coordinator's `READ COMMITTED` check runs in the
transaction that `COMMIT` starts, so a session whose default isolation is
`REPEATABLE READ` or `SERIALIZABLE` is rejected with `0A000`, also before the run
exists. A partition-wise run's boundary calculation happens before the first pass,
in the one transaction the entry `COMMIT` opened.

```sql
CALL dml_utils.run_migration_chunks(
    i_sql_text => 'UPDATE <driving_table> SET payload = ''done'' WHERE <chunking_clause>',
    i_driving_table_schema_name => 'app',
    i_driving_table_name => 'big_table',
    i_label => 'backfill-payload');
```

## `dml_utils`

### `dml_utils.run_migration_chunks(...)`

`dml_utils.run_migration_chunks(i_sql_text, i_driving_table_schema_name, i_driving_table_name, i_label, i_chunk_size [, i_threads, i_driving_table_alias, i_chunk_by, i_poll_timeout_ms, i_sleep_ms, i_boundary_key_index, i_partition_wise, i_max_retries, i_retry_backoff_ms])`

```sql
i_sql_text                  dml_utils_data.non_null_text
i_driving_table_schema_name dml_utils_data.non_null_text
i_driving_table_name        dml_utils_data.non_null_text
i_label                     dml_utils_data.non_null_text
i_chunk_size                dml_utils_data.positive_integer DEFAULT 1000
i_threads                   dml_utils_data.positive_integer DEFAULT 1
i_driving_table_alias       dml_utils_data.non_null_text DEFAULT 't'
i_chunk_by                  dml_utils_data.chunking_strategy DEFAULT 'primary_key'
i_poll_timeout_ms           dml_utils_data.positive_integer DEFAULT 1
i_sleep_ms                  dml_utils_data.non_negative_integer DEFAULT 0
i_boundary_key_index        name DEFAULT NULL
i_partition_wise            dml_utils_data.non_null_boolean DEFAULT FALSE
i_max_retries               dml_utils_data.non_negative_integer DEFAULT 3
i_retry_backoff_ms          dml_utils_data.non_negative_integer DEFAULT 1000
```

This is a `PROCEDURE` (`CALL`, not `SELECT`), `VOLATILE`, `SECURITY INVOKER`. It `COMMIT`s after every launch, wait and
settle step, so the calling session never holds one snapshot across chunks. Processes every chunk of the driving table,
up to
`i_threads` `pg_background` workers at a time (default 1). `i_chunk_by` selects
the strategy: `primary_key` (the default) chunks fixed rows in primary-key order;
`ordered_key` chunks fixed rows in the order of `i_boundary_key_index`, a unique
btree index on the driving table; `blocks` chunks physical heap block ranges and
requires a quiescent, read-only plain table (see "Chunking strategies" above).
`i_boundary_key_index` is required for `ordered_key` and rejected for a new run of
the other strategies (`22023`); when resuming an existing run the stored strategy
and index win, and a differing index is ignored with a notice. With
`i_partition_wise` the driving table is a declarative partitioned parent: the run
and its deterministic leaf manifest are created first, each leaf's boundary
starts are calculated in a separate committed worker transaction, the single
terminal boundary is written at finalization, and every chunk is rendered and
executed against its boundary's leaf. A chunk whose next boundary belongs to a
different leaf ends at that leaf's calculation-time high-water snapshot, so
deletes after calculation cannot regress the bound. A run whose
`boundaries_calculated_at` is still NULL resumes calculation at its first
pending/failed leaf instead of processing; the live leaf set/identity/bounds (and
per-leaf block filepaths) are compared with the manifest before calculation and
processing and any change raises `55000`. Calculation is serialized by a
run-keyed advisory lock, so a concurrent resume fails closed rather than
duplicating boundaries. Each
worker runs one chunk in its own transaction; the coordinator only schedules
and holds no locks on the driving table. On a failed chunk the coordinator
records it after any configured transient retries are exhausted, stops launching
new chunks, lets the workers already in flight
commit their current chunk, and then re-raises the error, leaving the run
incomplete so it can be resumed. `i_threads` must not exceed
`max_worker_processes` (`22023` otherwise), and parallel execution is not
always faster: the chunks never overlap, but they still contend for the same
table's locks and pages. `i_sleep_ms` adds a delay after each successfully
completed chunk (except the final one), which throttles WAL generation and
therefore helps when replication lag is the constraint. A NULL or negative
value is rejected by the `non_negative_integer` domain with a domain
violation (`23514`); there is no arbitrary upper bound, so an operator can intentionally choose a very long
delay (cancellation remains responsive). It is stored on the run
like `i_threads`; a resumed run uses the stored value, and
`set_migration_run_sleep_ms` adjusts it between calls. With several threads, up
to that many chunks can still be in flight, so use a small thread count and/or
smaller chunks for strict pacing. `i_sql_text` is a template with
`<driving_table>` and `<chunking_clause>` (see `render_chunk_sql`). Reuses the
current run for the label, or creates it by running
`dml_utils_lib.populate_migration_boundaries` in a worker so its boundaries
commit before the chunks run (run resolution is delegated to
`dml_utils_lib.resolve_migration_run`). A resumed run uses the recorded SQL
text, chunk size, strategy, key, threads, sleep and driving table; a differing
input is ignored with a notice, so the boundaries and the rendered chunk SQL
always refer to the same table. Use `set_migration_run_sql_text`,
`set_migration_run_threads` or `set_migration_run_sleep_ms` to change the
recorded SQL text, thread count or per-chunk delay of an unfinished run. Each chunk
worker claims its boundary and commits autonomously, so a re-run resumes at the
first unclaimed boundary. The run records three actual-server-time (`clock_timestamp()`) milestones: `started_at` when
the run begins (the boundary
calculation starts) and `boundaries_calculated_at` when the range calculation
finishes, both written by `populate_migration_boundaries` in its worker's
transaction so they commit with the run and persist across a failed processing
attempt; and `completed_at` when the chunks finish, written in the caller's
transaction so a failed attempt rolls it back. Raises `unique_violation` (`23505`)
when another active run already exists for the label, and re-raises a chunk
worker's failure
with its original SQLSTATE. `RAISE NOTICE` and returns when the run is already
complete. A run that is already cancelled when the call starts raises
`object_not_in_prerequisite_state` (`55000`): cancellation is terminal, so
archive it and create a new run instead of treating the call as a successful
no-op. A run cancelled with `cancel_migration_run` while this call is running
stops launching, cancels the in-flight workers, marks the run and its remaining
boundaries cancelled and returns; a cancellation mark that fails raises its
error. A chunk worker that leaves its boundary pending without reporting an
error is read for its result: one that exited `FATAL` (`transaction_timeout`,
say) fails the chunk with its own SQLSTATE, and one that sent no result (it
could not load `pg_background`, for example) is a `08006` failure, retried
within `i_max_retries`, then raised, with no `migration_error` row. A worker
that could not load can also stop before the launch has checked its start, and
then the launch itself raises `53000` `could not start background process`, on
this and every other worker launch. A cancel of the coordinator (`57014`)
releases the handles of the chunk workers in flight and leaves them running: a
chunk that is working commits, and a resume continues from the boundary table.
It is forwarded to the bookkeeping workers (finalize and the cancellation marks).
Requires `READ COMMITTED` (`assert_read_committed`
raises `0A000` otherwise), because the coordinator observes workers' autonomous
commits and polls the run row; do not hold locks on the driving table across the
call. `i_poll_timeout_ms` defaults to 1. Each sweep checks every handle with
a 1 ms `pg_background_wait`. If none finished, a larger setting adds a delay
of up to 50 ms (the setting minus 1 ms, capped at 50). A stale cookie or a
detached handle raises the worker error and enters cleanup. A timeout alone
does not fail a slow worker. A chunk that fails with `40001`, `40P01` or `55P03` is retried
up to `i_max_retries` times after the first attempt, waiting
`i_retry_backoff_ms` between attempts; any other SQLSTATE is recorded
immediately. A successful retry leaves no error row. When `pause_migration_run`
is observed, the coordinator stops launching new chunks, waits for the in-flight
workers to commit their current chunk, leaves the run unfinished and resumable,
and returns with a notice; calling again while paused is a no-op. Cancellation
wins over pause. Each completed boundary records the statement's `ROW_COUNT` in
`migration_boundary.rows_affected` and advances `migration_run.total_rows_affected`
in the same transaction.

### `dml_utils.run_function_over_table(...)`

`dml_utils.run_function_over_table(i_driving_table_schema_name, i_driving_table_name, i_function_schema_name, i_function_name [, i_chunk_size, i_threads, i_label, i_filter, i_chunk_by, i_poll_timeout_ms, i_sleep_ms, i_boundary_key_index, i_partition_wise, i_max_retries, i_retry_backoff_ms])`

```sql
i_driving_table_schema_name dml_utils_data.non_null_text
i_driving_table_name        dml_utils_data.non_null_text
i_function_schema_name      dml_utils_data.non_null_text
i_function_name             dml_utils_data.non_null_text
i_chunk_size                dml_utils_data.positive_integer DEFAULT 1000
i_threads                   dml_utils_data.positive_integer DEFAULT 1
i_label                     text DEFAULT NULL
i_filter                    text DEFAULT NULL
i_chunk_by                  dml_utils_data.chunking_strategy DEFAULT 'primary_key'
i_poll_timeout_ms           dml_utils_data.positive_integer DEFAULT 1
i_sleep_ms                  dml_utils_data.non_negative_integer DEFAULT 0
i_boundary_key_index        name DEFAULT NULL
i_partition_wise            dml_utils_data.non_null_boolean DEFAULT FALSE
i_max_retries               dml_utils_data.non_negative_integer DEFAULT 3
i_retry_backoff_ms          dml_utils_data.non_negative_integer DEFAULT 1000
```

This is a `PROCEDURE` (`CALL`, not `SELECT`), `VOLATILE`, `SECURITY INVOKER`. It delegates to `run_migration_chunks`, so
it `COMMIT`s after every chunk and must be called at top level too. A wrapper for `run_migration_chunks` that calls
a user-supplied function once per row of the driving table, chunk by chunk.
Instead of a hand-written template, the caller supplies a function whose
arguments are the driving table's primary-key columns, in key order, and which
returns `void`. The wrapper builds the per-row template
(`SELECT <fn>(t.<pk1>, ...) FROM <driving_table> WHERE <chunking_clause>`) and
delegates to `run_migration_chunks`, so it resumes by label exactly like a base
run and requires `READ COMMITTED` for the same reason. The function's argument types must equal the primary-key column
types in key
order and it must return `void`; a missing function, a non-`void` return, or
mismatched argument types raise `invalid_parameter_value` (`22023`) before any
run is created. When `i_label` is NULL a deterministic label is derived from the
driving table, function, filter, chunking strategy, ordered-key index and
partition flag, so re-running the same call resumes the same run and calls that
differ only in those derive different runs. The strategy is rendered as its bare
text label (not the enum value), so the derived label is identical from any
session; `search_path` is not pinned here because the routine forwards the
caller's session to `run_migration_chunks`, whose `pg_background` calls rely on
their own unqualified type names. A non-NULL `i_filter` is ANDed onto every chunk's range predicate (referencing the
driving table through the fixed
alias `t`), so only the rows it
matches are passed to the function; a filter that contains `<driving_table>` or
`<chunking_clause>` is rejected when the template is validated. `i_chunk_by`
selects the strategy; `blocks` requires a quiescent, read-only driving table and
is unsafe when the function updates the driving table in place. Because a resumed
run uses the recorded SQL text and strategy, use `set_migration_run_function` to
point an unfinished run at a different function or filter. `i_poll_timeout_ms` and
`i_sleep_ms` are passed through to `run_migration_chunks` (see there for their
meaning); `i_sleep_ms` seeds a new run and a resumed run uses the stored value.
A differing `i_chunk_by`, `i_boundary_key_index` or `i_partition_wise` is ignored
on resume with a notice (the stored values win).
`i_boundary_key_index` and `i_partition_wise` are forwarded to the base engine,
so an ordered-key or partition-wise function run works like a template run; the
function still receives the primary-key columns in key order. `i_max_retries` and
`i_retry_backoff_ms` seed a new run's transient-retry policy; a resumed run uses
the stored values.

## `dml_utils_lib`

### `dml_utils_lib.coordinate_migration_chunks(...)`

`dml_utils_lib.coordinate_migration_chunks(i_sql_text, i_driving_table_schema_name, i_driving_table_name, i_label, i_chunk_size, i_threads, i_driving_table_alias, i_chunk_by, i_poll_timeout_ms, i_sleep_ms, i_boundary_key_index, i_partition_wise, i_max_retries, i_retry_backoff_ms)`

A `PROCEDURE`, `SECURITY INVOKER`. The one coordinator behind
`dml_utils.run_migration_chunks` and `dml_utils.run_function_over_table`: it
resolves or resumes the run, then launches, waits for and settles the chunk
workers, and records completion. It `COMMIT`s after every pass of its loop, so it
must itself be `CALL`ed at top level.

The loop is a state machine (phases `launch`, `wait`, `settle`, `sleep`,
`cancel`, `fail`, `pause`, `finish`, one per pass) because PostgreSQL does not
allow `COMMIT` inside a block that has an `EXCEPTION` clause: the clause drains
the in-flight workers on an unexpected error, so it wraps a single step and the
`COMMIT` follows the block. The per-chunk delay and a retry backoff are slept in
100ms slices, one per pass, so a `COMMIT` falls between slices.
