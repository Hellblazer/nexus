CREATE OR REPLACE FUNCTION dml_utils_lib.calculate_next_leaf_in_worker(
    i_run_id dml_utils_data.non_null_bigint
)
    RETURNS integer
    LANGUAGE plpgsql
    SECURITY INVOKER
AS
$$
DECLARE
    l_handle         public.pg_background_handle;
    l_ordinal        integer;
    l_leaf_ordinal   integer;
    l_info           public.pg_background_result_info;
    l_error          public.pg_background_error;
    l_record_handle  public.pg_background_handle;
BEGIN
    -- One leaf per worker transaction: calculate_migration_leaf claims the first
    -- pending/failed leaf, appends its starts and marks it calculated. A NULL
    -- result means there is no leaf left to calculate. The launch itself is
    -- outside the handler: an infrastructure failure there did not attempt the
    -- leaf, so it must not mark that leaf failed.
    l_handle := public.pg_background_launch(pg_catalog.format(
            'SELECT dml_utils_lib.calculate_migration_leaf(%s) AS ordinal',
            i_run_id));

    BEGIN
        PERFORM public.pg_background_wait(l_handle.pid, l_handle.cookie);
    EXCEPTION
        -- QUERY_CANCELED (57014: statement_timeout or a cancel request) is not
        -- caught by WHEN OTHERS, so name it explicitly: a cancel during the wait
        -- must still cancel/detach the worker.
        WHEN QUERY_CANCELED OR OTHERS THEN
            -- The wait failed while the worker may still be running, so its leaf
            -- transaction has not necessarily rolled back. Do not attribute the
            -- failure to a leaf; cancel/detach best-effort so the handle is not
            -- leaked, then re-raise.
            BEGIN
                PERFORM public.pg_background_cancel(
                        l_handle.pid, l_handle.cookie, 1000);
            EXCEPTION
                -- A re-delivered cancel must not replace the cleanup.
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            BEGIN
                PERFORM public.pg_background_detach(
                        l_handle.pid, l_handle.cookie);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            RAISE;
    END;

    -- Inspect the worker's structured outcome before consuming the result. Only
    -- a worker-reported error is attributed to a leaf; a result-materialisation
    -- failure after a successful commit is not, and must not mark the next
    -- pending leaf failed.
    BEGIN
        l_info := public.pg_background_result_info(
                l_handle.pid, l_handle.cookie);
    EXCEPTION
        WHEN QUERY_CANCELED OR OTHERS THEN
            BEGIN
                PERFORM public.pg_background_detach(
                        l_handle.pid, l_handle.cookie);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            RAISE;
    END;

    IF COALESCE(l_info.has_error, false) THEN
        BEGIN
            l_error := public.pg_background_error_info(
                    l_handle.pid, l_handle.cookie);
        EXCEPTION
            -- A cancel here must not replace the worker's own error, which is
            -- re-raised below; the fallbacks in the recording call still work.
            WHEN QUERY_CANCELED OR OTHERS THEN
                l_error := NULL;
        END;

        -- The failed leaf transaction rolled back its claim, so the first
        -- non-calculated leaf is the one it claimed. Record the error on the
        -- manifest in its own worker transaction before re-raising.
        SELECT leaf.leaf_ordinal
        INTO l_leaf_ordinal
        FROM dml_utils_data.migration_run_leaf AS leaf
        WHERE leaf.run_id = i_run_id
          AND leaf.state <> 'calculated'
        ORDER BY leaf.leaf_ordinal
        LIMIT 1;
        IF FOUND THEN
            BEGIN
                l_record_handle := public.pg_background_launch(pg_catalog.format(
                        'SELECT dml_utils_lib.record_migration_leaf_error(%L, %L, %L, %L)::text',
                        i_run_id, l_leaf_ordinal,
                        COALESCE(l_error.sqlstate, 'XX000'),
                        COALESCE(l_error.message, 'worker failed')));
                -- The result raises for a worker error and for a worker that ran
                -- nothing, which pg_background_run reports as completed.
                PERFORM worker.tag
                FROM public.pg_background_result(
                             l_record_handle.pid, l_record_handle.cookie) AS worker(tag text);
            EXCEPTION
                -- Recording is best-effort; a cancel must not replace the
                -- original worker error re-raised below.
                WHEN QUERY_CANCELED OR OTHERS THEN
                    -- Do not raise: the original worker SQLSTATE is re-raised below.
                    RAISE WARNING
                        'could not record the failure of leaf % of run %: % (%)',
                        l_leaf_ordinal, i_run_id, SQLERRM, SQLSTATE;
                    BEGIN
                        PERFORM public.pg_background_detach(
                                l_record_handle.pid, l_record_handle.cookie);
                    EXCEPTION
                        WHEN QUERY_CANCELED OR OTHERS THEN
                            NULL;
                    END;
            END;
        END IF;
    END IF;

    -- Consume the result. On the error path this re-raises the worker's SQLSTATE;
    -- detach best-effort if it does.
    BEGIN
        SELECT ordinal
        INTO l_ordinal
        FROM public.pg_background_result(
                     l_handle.pid, l_handle.cookie) AS (ordinal integer);
    EXCEPTION
        -- A cancel during the result read is not caught by WHEN OTHERS; detach
        -- the finished worker's handle before re-raising the cancel.
        WHEN QUERY_CANCELED OR OTHERS THEN
            BEGIN
                PERFORM public.pg_background_detach(
                        l_handle.pid, l_handle.cookie);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    NULL;
            END;
            RAISE;
    END;

    RETURN l_ordinal;
END;
$$;

COMMENT ON FUNCTION dml_utils_lib.calculate_next_leaf_in_worker IS
    'Runs one calculate_migration_leaf step in its own pg_background '
        'transaction and returns the calculated ordinal (NULL when no leaf is '
        'left). A worker-reported failure is recorded on the manifest in its own '
        'worker transaction before the worker error is re-raised; a wait or '
        'result-materialisation failure cancels/detaches the handle without '
        'blaming an unattempted leaf. QUERY_CANCELED is caught explicitly (WHEN '
        'OTHERS does not catch it) in the wait, result-info and result handlers '
        'and their cleanups, so a cancel still detaches the handle and cannot mask '
        'the worker''s error.';
