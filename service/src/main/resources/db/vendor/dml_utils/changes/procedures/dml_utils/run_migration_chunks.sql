CREATE OR REPLACE PROCEDURE dml_utils.run_migration_chunks(
    i_sql_text dml_utils_data.non_null_text,
    i_driving_table_schema_name dml_utils_data.non_null_text,
    i_driving_table_name dml_utils_data.non_null_text,
    i_label dml_utils_data.non_null_text,
    i_chunk_size dml_utils_data.positive_integer DEFAULT 1000,
    i_threads dml_utils_data.positive_integer DEFAULT 1,
    i_driving_table_alias dml_utils_data.non_null_text DEFAULT 't',
    i_chunk_by dml_utils_data.chunking_strategy DEFAULT 'primary_key',
    -- How long pg_background_wait_any waits for a worker before returning so this
    -- coordinator can re-check. 1ms keeps per-chunk detection latency low; a
    -- caller whose chunks take non-trivial time can raise it to cut coordinator
    -- CPU, at the cost of up to ~50ms added detection latency. positive_integer,
    -- so 0 is rejected: pg_background_wait_any treats a non-positive timeout as
    -- "block forever", which would stop this coordinator re-checking its state.
    i_poll_timeout_ms dml_utils_data.positive_integer DEFAULT 1,
    -- Milliseconds to wait after each successfully completed chunk before
    -- launching another. This seeds a new run; a resumed run uses its stored
    -- value. 0 disables the delay.
    i_sleep_ms dml_utils_data.non_negative_integer DEFAULT 0,
    -- The unique index whose order an ordered_key run uses. Required for
    -- ordered_key; rejected for a new run of the other strategies and ignored
    -- with a notice when resuming an existing run.
    i_boundary_key_index name DEFAULT NULL,
    -- When true, the driving table is a declarative partitioned parent: the run
    -- and its leaf manifest are created first, each leaf's boundaries are
    -- calculated in its own worker/transaction, and every chunk is rendered
    -- against its leaf.
    i_partition_wise dml_utils_data.non_null_boolean DEFAULT FALSE,
    -- Retries after the first attempt for a transient chunk failure; 0 disables.
    i_max_retries dml_utils_data.non_negative_integer DEFAULT 3,
    -- Milliseconds between transient-retry attempts; 0 retries immediately.
    i_retry_backoff_ms dml_utils_data.non_negative_integer DEFAULT 1000
)
    LANGUAGE plpgsql
    SECURITY INVOKER
AS
$$
BEGIN
    -- A procedure that COMMITs cannot run in a transaction block or be called from
    -- a function; PostgreSQL then fails this statement with 2D000
    -- (invalid_transaction_termination). Take that failure here, before the run
    -- exists, so a misplaced CALL changes nothing. At top level this COMMIT ends
    -- an empty transaction and is harmless.
    COMMIT;

    CALL dml_utils_lib.coordinate_migration_chunks(
            i_sql_text => i_sql_text,
            i_driving_table_schema_name => i_driving_table_schema_name,
            i_driving_table_name => i_driving_table_name,
            i_label => i_label,
            i_chunk_size => i_chunk_size,
            i_threads => i_threads,
            i_driving_table_alias => i_driving_table_alias,
            i_chunk_by => i_chunk_by,
            i_poll_timeout_ms => i_poll_timeout_ms,
            i_sleep_ms => i_sleep_ms,
            i_boundary_key_index => i_boundary_key_index,
            i_partition_wise => i_partition_wise,
            i_max_retries => i_max_retries,
            i_retry_backoff_ms => i_retry_backoff_ms);
END;
$$;

COMMENT ON PROCEDURE dml_utils.run_migration_chunks IS
    'Runs the chunk SQL for every chunk of the driving table (primary_key: fixed '
        'rows in primary-key order; ordered_key: fixed rows in the order of '
        'i_boundary_key_index, a unique index on the driving table; blocks: '
        'half-open physical ctid ranges), up to i_threads pg_background workers at '
        'a time, resuming an active run for the label and recording its completion. '
        'A resumed run uses the stored sql_text, chunk size, strategy, key, threads, '
        'sleep_ms, driving table and alias. i_boundary_key_index is required for '
        'ordered_key and rejected for a new run of the other strategies; a resumed '
        'run keeps its stored key and ignores a differing index with a notice. '
        'After each successfully '
        'completed chunk it waits the run''s sleep_ms before launching another '
        '(except after the final chunk); the sleep is cancellation-aware. On a '
        'failed chunk it stops launching, lets the in-flight chunks commit, drains '
        'and detaches them, and re-raises the error; the failure is recorded (best '
        'effort) in dml_utils_data.migration_error first. A boundary already claimed '
        'by another coordinator (P0C01) is treated as benign. A run that is '
        'already cancelled when the call starts is rejected with '
        'object_not_in_prerequisite_state (55000): cancellation is terminal, so '
        'archive the run and create a new one instead of treating the call as a '
        'successful no-op. A run cancelled with dml_utils.cancel_migration_run '
        'while this call is running stops launching, cancels the in-flight '
        'workers, marks the run and its remaining boundaries cancelled and '
        'returns. Requires READ COMMITTED '
        '(assert_read_committed raises 0A000 otherwise), because the coordinator '
        'observes workers'' autonomous commits and polls the run row. A run paused with '
        'dml_utils.pause_migration_run stops launching, waits for the in-flight '
        'workers to commit their current chunk, leaves the remaining boundaries '
        'pending and returns; re-calling it while paused is a no-op until '
        'dml_utils.resume_migration_run clears the flag. Completion wins if every '
        'chunk already finished. A transient chunk failure with SQLSTATE 40001 '
        '(serialization), 40P01 (deadlock) or 55P03 (lock not available) is retried '
        'up to the run''s stored max_retries after a cancellation- and pause-aware '
        'retry_backoff_ms; the failure is recorded only after the budget is '
        'exhausted. With i_partition_wise the parent is '
        'declarative partitioned: prepare_partition_wise_execution first finishes '
        'one-leaf-per-transaction boundary calculation, finalizes, then processes '
        'each chunk against its boundary''s leaf via next_migration_chunk. The live '
        'tree is compared with the manifest before calculation and processing, and '
        'any change fails closed with object_not_in_prerequisite_state (55000). '
        'Unlike a function, this procedure COMMITs after every launch, wait and '
        'settle step, so the coordinator never holds one snapshot across chunks and '
        'VACUUM can reclaim the rows of every chunk already committed while the run '
        'goes on. Because it COMMITs it must be CALLed at top level: not inside an '
        'explicit transaction block (BEGIN ... COMMIT), not from a function, and not '
        'through a client that wraps the call in a transaction; otherwise the first '
        'COMMIT fails with invalid_transaction_termination (2D000) before the run is '
        'created. A session whose default isolation is not READ COMMITTED is '
        'rejected with 0A000 once that COMMIT has started its transaction.';
