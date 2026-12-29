CREATE OR REPLACE FUNCTION dml_utils_lib.prepare_partition_wise_execution(
    i_run_id dml_utils_data.non_null_bigint,
    i_label dml_utils_data.non_null_text
)
    RETURNS boolean
    LANGUAGE plpgsql
    VOLATILE
    SECURITY INVOKER
AS
$$
DECLARE
    l_boundaries_calculated_at timestamptz;
    l_cancelled_at             timestamptz;
    l_paused_at                timestamptz;
    l_mark_handle              public.pg_background_handle;
BEGIN
    SELECT run.boundaries_calculated_at, run.paused_at
    INTO l_boundaries_calculated_at, l_paused_at
    FROM dml_utils_data.migration_run AS run
    WHERE run.run_id = i_run_id;

    IF l_boundaries_calculated_at IS NULL THEN
        PERFORM dml_utils_lib.calculate_migration_run_boundaries(i_run_id => i_run_id);

        SELECT run.cancelled_at, run.paused_at, run.boundaries_calculated_at
        INTO l_cancelled_at, l_paused_at, l_boundaries_calculated_at
        FROM dml_utils_data.migration_run AS run
        WHERE run.run_id = i_run_id;

        -- A pause can clear between the calculation returning and this read: the
        -- calculation saw a pause and returned without finalizing, then a resume
        -- cleared it. The run is now neither paused nor cancelled, so retry once
        -- before treating a NULL milestone as a calculation failure.
        IF l_cancelled_at IS NULL
            AND l_paused_at IS NULL
            AND l_boundaries_calculated_at IS NULL
        THEN
            PERFORM dml_utils_lib.calculate_migration_run_boundaries(i_run_id => i_run_id);

            SELECT run.cancelled_at, run.paused_at, run.boundaries_calculated_at
            INTO l_cancelled_at, l_paused_at, l_boundaries_calculated_at
            FROM dml_utils_data.migration_run AS run
            WHERE run.run_id = i_run_id;
        END IF;

        IF l_cancelled_at IS NOT NULL THEN
            -- A leaf worker that committed after the canceller ran leaves its
            -- boundaries pending; mark them cancelled in an autonomous worker,
            -- exactly as the processing-phase cancellation handler does.
            -- A mark that did not happen is an error: the result raises for a
            -- worker error and for a worker that ran nothing (or the launch
            -- does, when that worker stopped before its start was checked). The
            -- wait comes first so that a cancel arriving during it still finds
            -- the handle to forward itself to.
            BEGIN
                l_mark_handle := public.pg_background_launch(pg_catalog.format(
                        'SELECT dml_utils_lib.mark_migration_run_cancelled(%L)::text',
                        i_run_id));
                PERFORM public.pg_background_wait(
                        l_mark_handle.pid, l_mark_handle.cookie);
                PERFORM worker.tag
                FROM public.pg_background_result(
                             l_mark_handle.pid, l_mark_handle.cookie) AS worker(tag text);
            EXCEPTION
                WHEN QUERY_CANCELED OR OTHERS THEN
                    BEGIN
                        PERFORM public.pg_background_cancel(
                                l_mark_handle.pid, l_mark_handle.cookie, 1000);
                    EXCEPTION
                        WHEN QUERY_CANCELED OR OTHERS THEN
                            NULL;
                    END;
                    BEGIN
                        PERFORM public.pg_background_detach(
                                l_mark_handle.pid, l_mark_handle.cookie);
                    EXCEPTION
                        WHEN QUERY_CANCELED OR OTHERS THEN
                            NULL;
                    END;
                    IF SQLSTATE = '57014' THEN
                        RAISE;
                    END IF;
                    RAISE EXCEPTION 'could not mark the boundaries of cancelled run % cancelled: %',
                        i_run_id, SQLERRM
                        USING ERRCODE = SQLSTATE;
            END;
            RAISE NOTICE 'run for label % was cancelled during boundary calculation', i_label;
            RETURN false;
        END IF;

        IF l_paused_at IS NOT NULL THEN
            RAISE NOTICE 'run for label % was paused during boundary calculation; resume it with dml_utils.resume_migration_run', i_label;
            RETURN false;
        END IF;

        IF l_boundaries_calculated_at IS NULL THEN
            RAISE EXCEPTION 'run % boundary calculation did not finish', i_run_id
                USING ERRCODE = '55000';
        END IF;
    ELSIF l_paused_at IS NOT NULL THEN
        RAISE NOTICE 'run for label % is paused; resume it with dml_utils.resume_migration_run', i_label;
        RETURN false;
    END IF;

    -- The live tree is compared with the manifest before processing, so a
    -- detach, attach, rename or heap rewrite fails closed instead of
    -- misdirecting chunks.
    PERFORM dml_utils_lib.assert_migration_tree_unchanged(i_run_id => i_run_id);
    RETURN true;
END;
$$;

COMMENT ON FUNCTION dml_utils_lib.prepare_partition_wise_execution IS
    'Prepares a partition-wise run for processing: finishes any pending one-leaf-'
        'per-transaction boundary calculation, returns false after marking a run '
        'that was cancelled during calculation (a mark that fails raises), returns false without processing '
        'while the run is paused, and compares the live tree with the manifest. A '
        'calculation that neither finishes nor cancels raises 55000. Returns true '
        'when the run is ready to process.';
