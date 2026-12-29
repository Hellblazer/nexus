CREATE OR REPLACE FUNCTION dml_utils_lib.record_migration_worker_failure(
    i_run_id dml_utils_data.non_null_bigint,
    i_boundary_no dml_utils_data.non_negative_bigint,
    i_sqlstate text,
    i_error_message text
)
    RETURNS void
    LANGUAGE plpgsql
    VOLATILE
    SECURITY INVOKER
AS
$$
DECLARE
    l_handle public.pg_background_handle;
BEGIN
    -- Record the failure in its own worker/transaction, so the row commits
    -- autonomously and survives the coordinator's re-raise. Best effort: a
    -- recording failure must not mask the original worker error, but it must not
    -- be silent either. The worker's result is consumed for exactly that reason:
    -- it raises for a worker error and for a worker that ran nothing.
    BEGIN
        -- A NULL *or blank* value would be rejected by record_migration_error's
        -- non-null domain in the worker, losing the record; blank means the same
        -- ASCII whitespace set the domain trims.
        l_handle := public.pg_background_launch(pg_catalog.format(
                'SELECT dml_utils_lib.record_migration_error(%L, %L, %L, %L)::text',
                i_run_id,
                i_boundary_no,
                COALESCE(NULLIF(pg_catalog.btrim(i_sqlstate, E' \t\n\r\f\013'), ''), '55000'),
                COALESCE(
                        NULLIF(pg_catalog.btrim(i_error_message, E' \t\n\r\f\013'), ''),
                        'chunk failed without an error message')));
        -- Wait first: a cancel that interrupts pg_background_wait leaves the
        -- handle in the session, for the detach below, and the worker running.
        -- One that interrupts pg_background_result takes the handle with it.
        PERFORM public.pg_background_wait(l_handle.pid, l_handle.cookie);
        PERFORM worker.tag
        FROM public.pg_background_result(l_handle.pid, l_handle.cookie) AS worker(tag text);
    EXCEPTION
        -- A cancel of the caller is not a recording failure: it is raised, so
        -- that the coordinator stops here and releases its other workers. The
        -- recording worker is left to finish.
        WHEN QUERY_CANCELED THEN
            BEGIN
                PERFORM public.pg_background_detach(l_handle.pid, l_handle.cookie);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            RAISE;
        WHEN OTHERS THEN
            RAISE WARNING
                'recording the failure of run % boundary % failed: % (%)',
                i_run_id, i_boundary_no, SQLERRM, SQLSTATE;
            BEGIN
                PERFORM public.pg_background_detach(l_handle.pid, l_handle.cookie);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
    END;
END;
$$;

COMMENT ON FUNCTION dml_utils_lib.record_migration_worker_failure IS
    'Records a failed chunk in dml_utils_data.migration_error through an '
        'autonomous pg_background transaction. A NULL or blank (any ASCII '
        'whitespace) sqlstate or message is replaced with a generic value so the '
        'record is never lost. A recording '
        'failure is reported as a WARNING instead of being raised, so the caller '
        'can still re-raise the original worker error. A cancel that arrives while '
        'it records is raised.';
