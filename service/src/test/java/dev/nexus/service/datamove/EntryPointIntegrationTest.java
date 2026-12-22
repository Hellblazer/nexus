// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.util.Map;
import java.util.Optional;

/**
 * nexus-azcro: which dml_utils entry point the worker CALLs is read from what is installed, not assumed. dml_utils v1.26.0
 * makes {@code run_migration_chunks} a procedure (it COMMITs between chunks) and drops {@code run_migration_chunks_committing};
 * an install that still has only the committing procedure keeps working through it. The selection is checked on a scratch
 * schema that holds stub routines of each kind, and the fresh install's real run is checked through the worker.
 */
class EntryPointIntegrationTest extends DataMoveIntegrationBase {

    private static final String PROBE = "ep_probe";

    private void probe(String state) throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su,
            "db/changelog-test/db.changelog-test-datamove-entry-probe-" + state + ".xml",
            "databasechangelog_test_datamove_entry_probe_" + state.replace('-', '_'), Map.of());
    }

    private static final org.jooq.Table<?> PROC = DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p");
    private static final org.jooq.Table<?> NS = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");

    private org.jooq.Condition routine(String schema, String name) {
        return DSL.field(DSL.name("n", "nspname"), String.class).eq(schema)
            .and(DSL.field(DSL.name("p", "proname"), String.class).eq(name));
    }

    @Test
    void aFreshInstallHasTheProcedure_andSelectsIt() {
        assertThat(EntryPoint.installed(ctx(), "dml_utils")).contains(EntryPoint.RUN_MIGRATION_CHUNKS);
        String kind = ctx().select(DSL.field(DSL.name("p", "prokind")).cast(String.class)).from(PROC)
            .join(NS).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
            .where(routine("dml_utils", "run_migration_chunks")).fetchOne(0, String.class);
        assertThat(kind).as("the entry point is a procedure, so it may COMMIT between chunks").isEqualTo("p");
        assertThat(ctx().fetchCount(PROC.join(NS).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace")))),
            routine("dml_utils", "run_migration_chunks_committing")))
            .as("v1.26.0 does not carry the committing variant").isZero();
    }

    @Test
    void selectionFollowsWhatIsInstalled_procedureFirst_thenTheCommittingProcedure_thenNothing() throws Exception {
        try {
            probe("empty");
            assertThat(EntryPoint.installed(ctx(), PROBE)).as("nothing installed").isEmpty();

            probe("old-function");
            assertThat(EntryPoint.installed(ctx(), PROBE)).as("the old function (prokind f) does not commit").isEmpty();

            probe("committing");
            assertThat(EntryPoint.installed(ctx(), PROBE)).as("old function plus the committing procedure")
                .contains(EntryPoint.RUN_MIGRATION_CHUNKS_COMMITTING);

            probe("procedure");
            assertThat(EntryPoint.installed(ctx(), PROBE)).as("both procedures: the newer wins")
                .contains(EntryPoint.RUN_MIGRATION_CHUNKS);

            probe("drop-procedure");
            assertThat(EntryPoint.installed(ctx(), PROBE)).contains(EntryPoint.RUN_MIGRATION_CHUNKS_COMMITTING);
        } finally {
            probe("empty");
        }
    }

    @Test
    void theRunTheWorkerSeedsCarriesNoRetries_soTheEnginesOwnRetryPolicyClassifiesEveryFailure() {
        register("m-ep", "plain_rows", 500, 0);
        assertThat(worker(resetInstaller(), null).runCycle()).isEqualTo(1);
        var end = progress("m-ep");
        assertThat(end.total()).isPositive();
        assertThat(end.done()).isEqualTo(end.total());
        Integer maxRetries = ctx().select(DSL.field(DSL.name("max_retries"), Integer.class))
            .from(table("dml_utils_data", "migration_run"))
            .where(DSL.field(DSL.name("label"), String.class).eq("m-ep")).fetchOne(0, Integer.class);
        assertThat(maxRetries).as("i_max_retries => 0: the library does not retry a chunk behind MoveRetryPolicy's back")
            .isEqualTo(0);
        assertEveryRowMovedOnce("plain_rows", 100_000);
    }

    @Test
    void thePreflightNamesTheEntryPointWhenNoneIsInstalled() {
        Optional<EntryPoint> none = Optional.empty();
        assertThat(MovePreflight.missingEntryPointReason(none)).isEqualTo("dml_utils.run_migration_chunks is not installed");
        assertThat(MovePreflight.missingEntryPointReason(Optional.of(EntryPoint.RUN_MIGRATION_CHUNKS))).isNull();
    }
}
