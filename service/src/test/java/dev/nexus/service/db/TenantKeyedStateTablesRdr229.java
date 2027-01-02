// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.Map;

import static dev.nexus.service.db.TenantKeyedStateTables.RESULT;

/**
 * The RDR-229 engine-wide entries of {@link TenantKeyedStateTables}: the boot-time completion check (P3.1), the per-leaf
 * unique-index pass (P3.3b), the id-keyed index pass (P3.4) and the per-transaction registry-row reads (P3.5a), each holding no per-tenant state. Split out so the table stays
 * under the test file-size cap.
 */
final class TenantKeyedStateTablesRdr229 {

    private TenantKeyedStateTablesRdr229() { }

    private static final String LEAF_INDEX_PASS_ENGINE_WIDE = "the RDR-229 P3.3b per-leaf unique-index pass is engine-wide, never a "
        + "tenant's: it reads pg_catalog (partition trees and index states of nexus.chunks and nexus.taxonomy_centroids) and "
        + "inserts two rows into nexus.data_moves (a global registry with no tenant column) on the engine's admin connection, "
        + "and holds relation and index names and counts, no tenant id and no row of any tenant; ";

    /** RDR-229 P3.3b: {@code LeafIndexPass}, {@code LeafIndexCatalog}: every collection they hold is per-pass bookkeeping or a catalog snapshot. */
    static void fillLeafIndexPass(Map<String, String> notKeyed) {
        notKeyed.put("TwinKeyUpsert.Pair.nameKey", "a table's name-key column names (constants of the checked pair list); no tenant or collection value");
        notKeyed.put("TwinKeyUpsert.Pair.idKey", "a table's id-key column names (constants of the checked pair list); no tenant or collection value");
        notKeyed.put("TwinKeyUpsert.PAIRS", "the checked name/id pair list, derived once from ArbiterTwins.ALL (constants); engine-wide, no tenant or collection value");
        notKeyed.put("LeafIndexPass.Result.registered", LEAF_INDEX_PASS_ENGINE_WIDE + "the labels of the swap moves one pass "
            + "inserted (rdr229-swap-<table>), returned to the caller and not kept");
        notKeyed.put("LeafIndexPass.Session.registered", LEAF_INDEX_PASS_ENGINE_WIDE + "the labels this pass has inserted so far; "
            + "the session lives for one pass and is closed with its connection");
        notKeyed.put("LeafIndexPass.backoffs", LEAF_INDEX_PASS_ENGINE_WIDE + "the leaves whose build failed, by leaf relation name, with a "
            + "failure count and the time the next attempt may start; bounded by the leaf count, in memory only, and read and "
            + "written on the pass's own thread under its pass lock");
        notKeyed.put("LeafIndexPass.beforeDdl", LEAF_INDEX_PASS_ENGINE_WIDE + "a test seam: a consumer that sees each DDL statement "
            + "(its kind, relation and text) before the pass sends it; null in production");
        notKeyed.put("Main.buildsSource", "the engine's one build declaration (NamePathRetired.builds(), constants of the build); a test replaces it to flip what the pass and the worker are given; "
            + "holds no tenant or collection value");
        notKeyed.put("ManifestReplace.idOrderChosenForTests", "a test seam: a Consumer the replace calls with the boolean chunk-lock order it chose (the P4.1 drop-transition test reads it); "
            + "null in production, holds no tenant or collection value");
        notKeyed.put("ManifestReplace.atEntryForTests", "a test seam: a Runnable the replace calls on entry, before it has read or locked anything (the P4.1 drop-transition test lets "
            + "the drop complete there); null in production, holds no tenant or collection value");
        notKeyed.put("ManifestReplace.afterManifestLockForTests", "a test seam: a Runnable the replace calls right after it locks the stored "
            + "manifest rows (the P4.1 drop-transition test parks the drop behind that lock); null in production, holds no tenant or collection value");
        notKeyed.put("LeafIndexCatalog.Tree.models", LEAF_INDEX_PASS_ENGINE_WIDE + "a snapshot of one table's model partitions, "
            + "read per step and dropped with it");
        notKeyed.put("LeafIndexCatalog.Tree.leaves", LEAF_INDEX_PASS_ENGINE_WIDE + "a snapshot of one table's leaf partitions "
            + "(relation names; a leaf's tenant is in its bound, which nothing here reads), read per step and dropped with it");
    }

    private static final String ID_UNIQUE_INDEX_PASS_ENGINE_WIDE = "the RDR-229 P3.4 id-keyed index pass is engine-wide, never a "
        + "tenant's: it reads pg_catalog (index states of the nexus tables it indexes) and builds indexes with CREATE INDEX CONCURRENTLY "
        + "on the engine's admin connection, and holds table and index names and counts, no tenant id and no row of any tenant "
        + "(a duplicate's key values go to the engine log, never into these fields); ";

    /** RDR-229 P3.4: {@code IdUniqueIndexPass}: every collection it holds is per-engine bookkeeping or a test seam. */
    static void fillIdUniqueIndexPass(Map<String, String> notKeyed) {
        notKeyed.put("IdUniqueIndexPass.Result.corrupt", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the tables whose index build hit a "
            + "duplicate so far, by table name, returned to the caller and not kept");
        notKeyed.put("IdUniqueIndexPass.corrupt", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the indexes whose build hit a duplicate, by "
            + "index name, with the status text (which names the table, never a tenant or a key); bounded by the number of indexes the "
            + "pass builds, in memory only (the next engine tries again), read and written under the pass lock");
        notKeyed.put("IdUniqueIndexPass.heldReasons", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the words of the standing conditions the pass holds "
            + "(a corrupt table, a mismatched index), table and index names only, never a tenant or a key value; read by gate3_why");
        notKeyed.put("IdUniqueIndexPass.SPECS", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the pass's fixed list of indexes (table, index "
            + "name, key columns, predicate), built from ArbiterTwins and constants; the same for every tenant and never changed");
        notKeyed.put("IdUniqueIndexPass.beforeStatement", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "a test seam: a consumer that sees "
            + "each DDL statement's text before the pass sends it; null in production");
        notKeyed.put("IdUniqueIndexPass.mismatched", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the pass's own indexes found standing with another "
            + "definition, by index name, with the status text; constants of SPECS, no tenant or collection value");
        notKeyed.put("IdUniqueIndexPass.waitLogged", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the twin index names whose changeset wait has been logged "
            + "once; constants of SPECS");
        notKeyed.put("IdUniqueIndexPass.backoffs", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the indexes whose build timed out, by index name, with a "
            + "failure count and the next attempt's time; constants of SPECS");
        notKeyed.put("IdUniqueIndexPass.buildTimeout", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the build statement's bound, a test seam; a duration");
        notKeyed.put("IdUniqueIndexPass.recheck", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "how long a finished pass waits before it looks again, a test "
            + "seam; a duration");
    }

    static final String COMPLETION_ENGINE_WIDE = "the RDR-229 boot-time completion check is engine-wide, never a "
        + "tenant's: it reads nexus.data_moves (a global registry with no tenant column), pg_catalog and the registry's "
        + "row counts on the engine's admin connection, and a Result holds labels, table and constraint names and counts "
        + "summed over every tenant, no tenant id on the wire (its one slot that can name a collection, gate3Uncovered, "
        + "holds P3.4's id keys, model and tenant and collection id, when the PCI reconciler has planned; it is held in "
        + "memory only, never rendered on /v1/status, and replaced whole by every sample); ";

    /** RDR-229 P3.1 (nexus-p2m1x.17): the completion check, its reporter and the two callbacks that wake it. */
    static void fillCompletionCheck(Map<String, String> notKeyed) {
        String bookkeeping = COMPLETION_ENGINE_WIDE + "this is the reporter's own bookkeeping, nothing a tenant's reset has to clear";
        notKeyed.put("CompletionBootWork.eventExecutor", "the executor an event's read runs on (the reporter's own "
            + "single thread, or a test's direct executor); holds no data");
        notKeyed.put("CompletionBootWork.readOwed", bookkeeping + " (a flag: an event asked for a read)");
        notKeyed.put("CompletionBootWork.signalWaitLogged", bookkeeping + " (a flag: the rename_waits_gate3_signal warning was logged once; RDR-229 P3.7)");
        notKeyed.put("CompletionBootWork.floorLiftedLogged", bookkeeping + " (a flag: the boot_floor_lifted line was logged once; nexus-p2m1x.34)");
        notKeyed.put("CompletionBootWork.firstSampleLogged", bookkeeping + " (a flag: the rdr229_completion_first_sample line was logged once; nexus-p2m1x.34)");
        notKeyed.put("CompletionBootWork.lastSampleAt", bookkeeping + " (when the last read began)");
        notKeyed.put("CompletionBootWork.safetyPoll", "the interval of the slow poll behind the two events; "
            + "configuration, not keyed by tenant");
        notKeyed.put("CompletionBootWork.latest", COMPLETION_ENGINE_WIDE + "it is the last read, replaced whole by every "
            + "sample (at most one safety poll apart) and re-derived from the database, so a tenant a reset removed drops "
            + "out of the counts at the next sample");
        notKeyed.put("CompletionBootWork.DbReader.readSet", "the labels the check reads, fixed at construction "
            + "(CompletionCheck.ReadSet.p33c()); configuration, not keyed by tenant");
        notKeyed.put("CompletionBootWork.DbReader.session", DATA_MOVE_REPORT_SESSION_COMPLETION);
        notKeyed.put("CompletionBootWork.CachedCounter.kept", COMPLETION_ENGINE_WIDE + "this cache holds one violating-row "
            + "count per CHECK constraint name for ten minutes; the counts are summed over every tenant and carry no "
            + "tenant identity, and a reset only makes a count stale until it expires");
        notKeyed.put("CompletionCheck.RenameState.missing", RESULT + "; the P3.5b changeset ids (db/rdr229/p35b-continue-changesets.txt) that "
            + "databasechangelog does not yet record, schema identifiers fixed by the build, no tenant's");
        notKeyed.put("CompletionBootWork.latchRetry", "how long after a deferred latch the next read is scheduled (RDR-229 P3.7); "
            + "process-wide configuration, not keyed by tenant");
        notKeyed.put("CompletionBootWork.DbReader.onLatchDeferred", "the hook that asks the completion check to read again soon after the latch "
            + "write gave up (RDR-229 P3.7); a callback, holds no data and no tenant state");
        notKeyed.put("CompletionBootWork.idReadersPresent", "whether this engine's readers select by id (IdReaders::present in production, a test seam otherwise "
            + "(RDR-229 P3.7)); a process-wide signal, no tenant state");
        notKeyed.put("CollectionOneRowRename.Outcome.counts", "the per-table counts one rename answers, a value returned to the caller and never held; "
            + "no tenant state");
        notKeyed.put("CompletionBootWork.DbReader.p35b", "the supplier of the P3.5b changeset ids the one-row rename waits for "
            + "(P35bChangesets.resource() in production); fixed at construction, schema identifiers, not keyed by tenant");
        notKeyed.put("FkTwins.Holder.ROWS", "the RDR-229 P3.3a id-twin list (db/rdr229/p33a-fk-twins.tsv), parsed once from the classpath; "
            + "table, constraint and label names, no tenant state");
        notKeyed.put("CompletionCheck.P33C_CONSTRAINTS", "the RDR-229 P3.3c labels that stand on a constraint, to the table and name of that "
            + "constraint (Rdr229SwapMove's names), built once at class load; label, table and constraint names, no tenant state");
        notKeyed.put("Rdr229SwapMove.CHILD_TABLES", "the three child tables of nexus.chunks whose id keys the chunks swap adds "
            + "(RDR-229 P3.3c), fixed at class load; table names, no tenant state");
        notKeyed.put("CompletionCheck.ReadSet.gate1Labels", "the move labels gate 1 reads, fixed at construction; "
            + "global registry labels, not keyed by tenant");
        notKeyed.put("CompletionCheck.ReadSet.gate2Labels", "the move labels gate 2 reads, fixed at construction; "
            + "global registry labels, not keyed by tenant");
        notKeyed.put("CompletionCheck.IdIndexCoverage.planned", RESULT + "; P3.4's PciGate3Coverage supplies it as id keys "
            + "(model, tenant, collection id) read from the catalog and registry by the check, and it is dropped with the read");
        notKeyed.put("CompletionCheck.IdIndexCoverage.validIdIndexed", RESULT + "; as planned");
        notKeyed.put("CompletionCheck.IdIndexCoverage.invalidIdIndexed", RESULT + "; as planned");
        notKeyed.put("CompletionCheck.Result.labels", RESULT + "; it holds registry labels and their state, no tenant's");
        notKeyed.put("CompletionCheck.Result.checks", RESULT + "; it holds constraint names and whether each is validated");
        notKeyed.put("CompletionCheck.Result.violators", RESULT + "; it holds table and constraint names and counts");
        notKeyed.put("CompletionCheck.Result.gate3Uncovered", RESULT + "; the planned id keys with no VALID id index, "
            + "replaced whole by the next sample, in memory only and never rendered on /v1/status");
        notKeyed.put("CompletionCheck.Dangling.byContentType", RESULT + "; R7's dangling-tombstone count by content type "
            + "(a few fixed labels such as code or knowledge), summed over every tenant's registry rows by one GROUP BY on "
            + "content_type: no tenant id or collection name is kept, and the next sample re-derives it");
        notKeyed.put("CompletionCheck.Dangling.selfIdByContentType", RESULT + "; the count of tombstones the stamp resolved "
            + "to their own id, by content type, summed over every tenant as byContentType is; no tenant id or name");
        notKeyed.put("CompletionBootWork.TableWait.constraints", RESULT + "; the CHECK constraint names (fixed by the "
            + "changesets) of one table whose VALIDATE waits, merged across its name columns by byTable; no tenant's");
        notKeyed.put("CompletionTenantCounts.Counts.tables", "a component of one tenant's counts record, built by one "
            + "GET /v1/catalog/rdr229_completion_counts request inside that tenant's own scoped transaction, returned and "
            + "dropped with the response; never held across requests, so a tenant's reset has nothing to clear");
        notKeyed.put("BootWorkRegistry.rdr229Completion", "the supplier of /v1/status's rdr229_completion, bound once at "
            + "boot: it renders the completion check's last read from memory, which is engine-wide counts and labels summed "
            + "over every tenant (CompletionBootWork.latest), and holds no tenant data itself");
        notKeyed.put("StatusHandler.rdr229Completion", "the same supplier, bound once at boot by the status route; a "
            + "callback over the engine-wide completion state, not keyed by tenant");
        notKeyed.put("BootWorkRegistry.dataMovesNeedOperator", "the data moves in the needs-an-operator state, replaced whole by "
            + "each sample of the move reporter: registry labels, counts, two times, an SQLSTATE and the move's own bound, "
            + "no tenant data, and emptied when the reporter closes");
        notKeyed.put("StatusHandler.dataMovesNeedOperator", "the supplier of /v1/status's data_moves_need_operator, bound once "
            + "at boot; it reads the registry list above and holds no tenant data itself");
        notKeyed.put("BootWorkRegistry.reownMoveCompletedAt", "the supplier of /v1/status's reown_move_completed_at (nexus-p2m1x.35), "
            + "bound once at boot: it reads the install's one re-own move row (a bounded admin read, kept for good once the move has "
            + "completed) and returns one timestamp or null; the move is engine-wide, and the supplier holds no tenant data itself");
        notKeyed.put("StatusHandler.reownMoveCompletedAt", "the same supplier, bound once at boot by the status route; a callback "
            + "over the engine-wide move row, not keyed by tenant");
        notKeyed.put("MoveRetryPolicy.OnCompleteRuns.byLabel", "per move label, the length of the run of on_complete lock or "
            + "statement timeouts this process has seen and whether it latched the needs-an-operator state: a registry label, "
            + "two counts and a flag, no tenant data; dropped when the move completes or leaves the open set, and a restart "
            + "starts it again");
        notKeyed.put("MoveStates.announced", "the registry labels of the moves whose needs-an-operator page this process has "
            + "logged, so the worker and the status sampler log one page between them; labels only, no tenant data, dropped "
            + "when the move leaves the state or is forgotten");
        notKeyed.put("DataMoveWorker.onMoveCompleted", "the listener the engine hands the worker at boot "
            + "(CompletionBootWork::onMoveCompleted), run when a move records completed_at; a callback, no data");
        notKeyed.put("PciReconciler.passEnded", "the listener the engine hands the reconciler at boot "
            + "(CompletionBootWork::onReconcilerPassEnded), run when a pass ends; a callback, no data");
    }

    /** RDR-229 P3.5c: one statement's selector and two process-wide counters of the id-keyed readers. */
    static void fillP35c(Map<String, String> notKeyed) {
        notKeyed.put("CollectionSelector.names", RESULT);   // the labels one statement's selector was built from, dropped with the call
        notKeyed.put("CollectionSelector.ids", RESULT);   // their resolved ids, dropped with the call
        notKeyed.put("DepartedWriterSpans.UNRESOLVED", "a process-wide count of manifest spans whose collection id could not be "
            + "resolved from gate 3 (a number, no tenant, collection or row); read by tests and the status surface, never reset for a tenant");
        notKeyed.put("AspectQueueDrain.SKIPPED_NO_LIVE_COLLECTION", "a process-wide count of retired-queue rows skipped because their "
            + "stored name resolves to no live registry row, or whose collection id names none (a number, no tenant or row); read by tests, never reset for a tenant");
        notKeyed.put("QuarantineOrigin.NO_ORIGIN_ID_SKIPPED", "a process-wide count of sibling reads that skipped quarantine rows with a "
            + "label tag and no origin id (a number, no tenant, collection or row); read by tests, never reset for a tenant");
    }

    private static final String REGISTRY_READ_PER_TRANSACTION = "the RDR-229 P3.5a registry-row read of one write: a record built inside "
        + "one request's own scoped transaction to say which collections that transaction locks, bound to typed locals there and dropped "
        + "when the transaction ends; never a field of a long-lived object, never held across requests, so a tenant's reset has "
        + "nothing to clear; ";

    /** RDR-229 P3.5a row 14 (nexus-p2m1x.23): the per-transaction sets of collection ids and labels a topic or aspect write locks. */
    static void fillRegistryRowReads(Map<String, String> notKeyed) {
        notKeyed.put("TaxonomyRegistryReads.Names.ids", REGISTRY_READ_PER_TRANSACTION + "the stored collection ids a topic write reads");
        notKeyed.put("TaxonomyRegistryReads.Names.labels", REGISTRY_READ_PER_TRANSACTION + "the labels of rows no id has reached yet, "
            + "which the same write reads by label");
        notKeyed.put("AspectDocCollectionLocks.Held.ids", REGISTRY_READ_PER_TRANSACTION + "the stored collection ids an aspect or "
            + "highlight write holds");
        notKeyed.put("TaxonomyRegistryReads.afterFirstReadHookForTests", "a test-only hook, null in production");
        notKeyed.put("PciReconciler.countHookForTests", "a test-only hook, null in production");
    }

    /** RDR-229 P3.7 row 23 (nexus-p2m1x.27): the name-key drop move's wait for in-flight index builds. */
    static void fillBuildWait(Map<String, String> notKeyed) {
        notKeyed.put("BuildWait.since", "the start of a data move's unbroken run of deferrals, by move label (an Instant): nexus.data_moves is "
            + "a global registry with no tenant column, so the label names an install-wide move and no tenant; kept in memory only, dropped "
            + "when the move completes, fails, pauses or is forgotten (VerifyingFinisher.forget), and a restart starts it again");
        notKeyed.put("PciBuilders.Building.pids", "the process ids of the index-builder backends one read of pg_stat_progress_create_index "
            + "found: a per-call snapshot of the engine's own sessions, carried in a record that lives for one deferral, no tenant, "
            + "collection or row");
        notKeyed.put("BuildWait.latest", "the latest deferral of each data move in an unbroken run, by move label (an Instant): the label "
            + "names an install-wide move of the global nexus.data_moves registry, no tenant; in memory only, removed with BuildWait.since "
            + "when the run ends, and a restart starts empty");
        notKeyed.put("ChunkFamily.GATE_PATH_LABELS", "the fixed set of gate-path data-move labels, computed once from constants at class "
            + "load; engine-wide move names, no tenant, collection or row");
        notKeyed.put("NameBuildHold.hold", "the reconciler's hold on new name builds, bound once at boot to \"a gate-path completion "
            + "is waiting for a build\" (BuildWait.deferredRecently over global move labels); a supplier, no tenant state");
        notKeyed.put("LeafIndexPass.buildsInFlight", LEAF_INDEX_PASS_ENGINE_WIDE + "a test seam over PciBuilders.building, the read "
            + "of the engine's own index-builder backends in pg_stat_progress_create_index; production keeps the default");
        notKeyed.put("LeafIndexPass.routeBlockedByAutovacuum", LEAF_INDEX_PASS_ENGINE_WIDE + "the parent tables (chunks, "
            + "taxonomy_centroids) whose last route attempt timed out behind autovacuum alone, by table name; in memory only, "
            + "guarded by the pass lock");
    }

    private static final String BOOT_FLOOR_ENGINE_WIDE = "RDR-229 P4.0's boot floor is engine-wide, never a tenant's: it is read from the "
        + "global registry and the migration state (nexus.data_moves, databasechangelog) and holds labels and condition names, no tenant "
        + "id and no row of any tenant; ";

    /** RDR-229 P4.0 (nexus-p2m1x.34): the boot floor, the worker's empty-store finish and the callbacks that wire them. */
    static void fillBootFloor(Map<String, String> notKeyed) {
        notKeyed.put("BootFloor.BeforeCheck.announced", BOOT_FLOOR_ENGINE_WIDE + "a flag: the boot_floor_lifted line was logged once at boot (nexus-p2m1x.34)");
        notKeyed.put("BootReadiness.openedForTests", BOOT_FLOOR_ENGINE_WIDE + "a test seam, null in production: a test sees the session the boot read opened (nexus-p2m1x.34)");
        notKeyed.put("BootFloor.State.missing", BOOT_FLOOR_ENGINE_WIDE + "the conditions a closed floor waits for (gate3_latch, "
            + "name_key_drop_move, pg_background, ...), a component of the state record, replaced whole by each read");
        notKeyed.put("NexusService.bootFloor", BOOT_FLOOR_ENGINE_WIDE + "the one floor object the engine binds at boot for the "
            + "request filter and the status route; set once, it holds no per-tenant state");
        notKeyed.put("StatusHandler.bootFloor", "the supplier of /v1/status's boot_floor, bound once at boot; it renders the floor "
            + "above from memory and holds no tenant data itself");
        notKeyed.put("DataMoveWorker.hurry", "whether the worker should look again each second, bound once at boot to \"the boot floor is "
            + "closed\"; a callback over the engine-wide floor, no data");
        notKeyed.put("DataMoveWorker.EMPTY_STORE_FINISHABLE", "the closed allow-list of registry move labels the worker may finish over an "
            + "empty table with no libraries, built once from the completion check's read set and two constants; immutable, labels only, "
            + "no tenant, collection or row");
        notKeyed.put("DataMoveWorker.pendingSwapRepairs", "the two global swap table names still awaiting registry repair"
            + " since worker startup. Entries can only be removed and never include tenant identifiers or data.");
        notKeyed.put("DataMoveWorker.libraryBlocked", "the labels of allow-listed moves whose last pass found a table that is not empty "
            + "and no worker libraries: registry move labels only, added and removed by the worker's own thread as each pass finds them, "
            + "emptied as moves finish or leave the open set; engine-wide, no tenant, collection or row, and a restart starts it again");
        notKeyed.put("CompletionBootWork.workerCause", "the supplier of the worker's library cause (DataMoveWorker#libraryCause), bound "
            + "once at boot: it returns a condition name (pg_background or data_move_libraries) and holds no tenant data");
        notKeyed.put("IdUniqueIndexPass.onBuilt", ID_UNIQUE_INDEX_PASS_ENGINE_WIDE + "the callback the engine hands the pass at boot, "
            + "run when an index has been built so the completion check reads again; a callback, no data");
    }

    private static final String DATA_MOVE_REPORT_SESSION_COMPLETION = "the completion check's own read-only admin "
        + "connection (default_transaction_read_only on), kept between samples and replaced after a failure; it reads the "
        + "global registry and the catalog and carries no tenant setting";
}
