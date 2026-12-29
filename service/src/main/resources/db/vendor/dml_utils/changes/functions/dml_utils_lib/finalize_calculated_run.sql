CREATE OR REPLACE FUNCTION dml_utils_lib.finalize_calculated_run(
    i_run_id dml_utils_data.non_null_bigint
)
    RETURNS void
    LANGUAGE plpgsql
    SECURITY INVOKER
AS
$$
DECLARE
    l_cancelled_at  timestamptz;
    l_calculated_at timestamptz;
    l_handle        public.pg_background_handle;
BEGIN
    SELECT run.cancelled_at, run.boundaries_calculated_at
    INTO l_cancelled_at, l_calculated_at
    FROM dml_utils_data.migration_run AS run
    WHERE run.run_id = i_run_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'migration run % does not exist', i_run_id
            USING ERRCODE = 'P0002';
    END IF;

    -- Cancellation stops finalization: the run is terminal and keeps the pending
    -- leaves for an operator to archive. A finalized run (for example by another
    -- coordinator) is done.
    IF l_cancelled_at IS NOT NULL OR l_calculated_at IS NOT NULL THEN
        RETURN;
    END IF;

    IF EXISTS (SELECT 1
               FROM dml_utils_data.migration_run_leaf AS leaf
               WHERE leaf.run_id = i_run_id
                 AND leaf.state <> 'calculated')
    THEN
        RAISE EXCEPTION 'run % still has uncalculated leaves', i_run_id
            USING ERRCODE = '55000';
    END IF;

    -- Every leaf is calculated. Re-check the tree and write the single terminal
    -- boundary plus the run totals in the *same* worker transaction. That removes
    -- the cross-transaction commit gap, but each PL/pgSQL statement still takes
    -- its own snapshot under READ COMMITTED, so a tree change committed between
    -- the assertion and the write remains possible; the write re-validates the
    -- cancelled state and leaf states under the run lock, and a stale range is
    -- rejected on the next calculation attempt. The worker's result must be
    -- consumed: pg_background_run and pg_background_outcome report a worker that
    -- ran nothing (it could not load the library) as completed without error,
    -- while pg_background_result re-raises the worker's own error and raises
    -- 08006 for a worker that sent no result. Such a worker can also stop before
    -- the launch has checked its start, and then pg_background_launch itself
    -- raises 53000 'could not start background process'. The wait comes first
    -- because a cancel that interrupts pg_background_result releases the handle
    -- with the block's subtransaction, leaving nothing to forward the cancel to.
    BEGIN
        l_handle := public.pg_background_launch(pg_catalog.format(
                'DO $finalizer$ BEGIN '
                    'PERFORM dml_utils_lib.assert_migration_tree_unchanged(%L); '
                    'PERFORM dml_utils_lib.finalize_migration_boundaries(%L); '
                    'END $finalizer$',
                i_run_id, i_run_id));
        PERFORM public.pg_background_wait(l_handle.pid, l_handle.cookie);
        PERFORM worker.tag
        FROM public.pg_background_result(l_handle.pid, l_handle.cookie) AS worker(tag text);
    EXCEPTION
        -- QUERY_CANCELED is not caught by WHEN OTHERS; either way the worker is
        -- cancelled and the handle detached before the error leaves.
        WHEN QUERY_CANCELED OR OTHERS THEN
            BEGIN
                PERFORM public.pg_background_cancel(l_handle.pid, l_handle.cookie, 1000);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            BEGIN
                PERFORM public.pg_background_detach(l_handle.pid, l_handle.cookie);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            IF SQLSTATE = '57014' THEN
                RAISE;
            END IF;
            RAISE EXCEPTION 'finalizing run % failed: %', i_run_id, SQLERRM
                USING ERRCODE = SQLSTATE;
    END;
END;
$$;

COMMENT ON FUNCTION dml_utils_lib.finalize_calculated_run IS
    'Finalizes a partition-wise run after every leaf is calculated: re-checks '
        'the live tree against the manifest and writes the terminal boundary and '
        'totals in an autonomous worker transaction. A cancelled or already '
        'finalized run is left untouched.';
