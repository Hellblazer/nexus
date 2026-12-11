// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.util.Optional;

/**
 * nexus-azcro: which dml_utils entry point the worker CALLs is read from what is installed, not assumed. dml_utils v1.26.0
 * makes {@code run_migration_chunks} a procedure (it COMMITs between chunks) and drops {@code run_migration_chunks_committing};
 * an install that still has only the committing procedure keeps working through it. The selection is checked on throwaway
 * schemas that hold stub routines of each kind, and the fresh install's real run is checked through the worker.
 */
class EntryPointIntegrationTest extends DataMoveIntegrationBase {

    @Test
    void aFreshInstallHasTheProcedure_andSelectsIt() {
        assertThat(EntryPoint.installed(ctx(), "dml_utils")).contains(EntryPoint.RUN_MIGRATION_CHUNKS);
        assertThat(ctx().fetchValue("select p.prokind::text from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
            + "where n.nspname = 'dml_utils' and p.proname = 'run_migration_chunks'"))
            .as("the entry point is a procedure, so it may COMMIT between chunks").isEqualTo("p");
        assertThat(ctx().fetchCount(DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p")
                .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n"))
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace")))),
            DSL.field(DSL.name("n", "nspname"), String.class).eq("dml_utils")
                .and(DSL.field(DSL.name("p", "proname"), String.class).eq("run_migration_chunks_committing"))))
            .as("v1.26.0 does not carry the committing variant").isZero();
    }

    @Test
    void selectionFollowsWhatIsInstalled_procedureFirst_thenTheCommittingProcedure_thenNothing() throws Exception {
        String s = "ep_probe";
        su.createStatement().execute("drop schema if exists " + s + " cascade");
        su.createStatement().execute("create schema " + s);
        try {
            assertThat(EntryPoint.installed(ctx(), s)).as("nothing installed").isEmpty();

            su.createStatement().execute("create function " + s + ".run_migration_chunks() returns void language sql as 'select'");
            assertThat(EntryPoint.installed(ctx(), s)).as("the old function (prokind f) is not an entry point that commits").isEmpty();

            su.createStatement().execute("create procedure " + s + ".run_migration_chunks_committing() language sql as 'select 1'");
            assertThat(EntryPoint.installed(ctx(), s)).as("old function plus the committing procedure").contains(EntryPoint.RUN_MIGRATION_CHUNKS_COMMITTING);

            su.createStatement().execute("drop function " + s + ".run_migration_chunks()");
            su.createStatement().execute("create procedure " + s + ".run_migration_chunks() language sql as 'select 1'");
            assertThat(EntryPoint.installed(ctx(), s)).as("both procedures: the newer wins").contains(EntryPoint.RUN_MIGRATION_CHUNKS);

            su.createStatement().execute("drop procedure " + s + ".run_migration_chunks()");
            assertThat(EntryPoint.installed(ctx(), s)).contains(EntryPoint.RUN_MIGRATION_CHUNKS_COMMITTING);
        } finally {
            su.createStatement().execute("drop schema if exists " + s + " cascade");
        }
    }

    @Test
    void theRunTheWorkerSeedsCarriesNoRetries_soTheEnginesOwnRetryPolicyClassifiesEveryFailure() throws Exception {
        register("m-ep", "plain_rows", 500, 0);
        assertThat(worker(installed(), null).runCycle()).isEqualTo(1);
        var end = progress("m-ep");
        assertThat(end.total()).isPositive();
        assertThat(end.done()).isEqualTo(end.total());
        assertThat(ctx().fetchValue("select max_retries from dml_utils_data.migration_run where label = 'm-ep'"))
            .as("i_max_retries => 0: the library does not retry a chunk behind MoveRetryPolicy's back").isEqualTo(0);
        assertEveryRowMovedOnce("plain_rows", 100_000);
    }

    @Test
    void thePreflightNamesTheEntryPointWhenNoneIsInstalled() {
        Optional<EntryPoint> none = Optional.empty();
        assertThat(MovePreflight.missingEntryPointReason(none)).isEqualTo("dml_utils.run_migration_chunks is not installed");
        assertThat(MovePreflight.missingEntryPointReason(Optional.of(EntryPoint.RUN_MIGRATION_CHUNKS))).isNull();
    }
}
