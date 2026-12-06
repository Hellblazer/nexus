// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.datamove.P41DropPass.Cause;
import dev.nexus.service.datamove.P41DropPass.Refusal;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), Phase B: every condition {@link P41DropPass} reads before it registers the irreversible drop move, one method per
 * {@link Cause}, each a read of the catalogs, {@code databasechangelog} or {@code nexus.data_moves} on the context it is handed (the admin connection,
 * inside the registering transaction). All of them are evaluated, in {@link Cause} order, and every failure is one {@link Refusal} naming the thing at
 * fault, so an operator reads everything that stands in the way from one tick. Nothing here writes.
 *
 * <p>A read that cannot be answered is a refusal, never a pass: a table the condition needs is absent, or the list a check walks is empty. The only
 * conditions that skip are the ones the design names: a table that is absent on an install (the retired aspect queue) has nothing to be validated or
 * triggered, and the build facts and the arming setting come from the caller.
 */
final class P41DropConditions {

    private static final String SCHEMA = "nexus";
    /** The RDR-229 P4.3 move that stamps {@code reembed_jobs.source_embedding_model} from the name columns step 4 drops. */
    static final String REEMBED_MOVE = "rdr229-reembed-source-model";
    /** The twin of {@code idx_ta_tenant_by_source} (plan amendment 2026-12-05, Phase C round 3): the id form of {@code projection_counts}'s read. */
    static final String TOPIC_ASSIGNMENTS_SOURCE_TWIN = "idx_ta_tenant_by_source_id";

    /** {@code (collection = '<name>'::text)}, {@code ''} standing for a quote inside the name (the form {@code PciCatalog} writes and reads). */
    private static final Pattern NAME_PREDICATE = Pattern.compile("^\\(collection = '((?:[^']++|'')*+)'::text\\)$", Pattern.DOTALL);
    /** {@code (collection_id = '<id>'::bigint)}, or the unquoted form a literal integer deparses to. */
    private static final Pattern ID_PREDICATE = Pattern.compile("^\\(collection_id = (?:'([0-9]{1,19})'::bigint|([0-9]{1,19}))\\)$");
    /** The bare name column in a predicate (not {@code collection_id}). */
    private static final Pattern NAME_COLUMN = Pattern.compile("(?<![A-Za-z0-9_])collection(?![A-Za-z0-9_])");

    private static final org.jooq.Table<?> MOVES = DSL.table(DSL.name(SCHEMA, "data_moves"));
    private static final Field<String> MOVE_LABEL = DSL.field(DSL.name("label"), String.class);
    private static final Field<java.time.OffsetDateTime> MOVE_COMPLETED = DSL.field(DSL.name("completed_at"), java.time.OffsetDateTime.class);
    private static final org.jooq.Table<?> DCL = DSL.table(DSL.name("public", "databasechangelog"));
    private static final Field<String> DCL_ID = DSL.field(DSL.name("id"), String.class);
    private static final Field<String> DCL_EXECTYPE = DSL.field(DSL.name("exectype"), String.class);

    private P41DropConditions() { /* static */ }

    /**
     * All the conditions, in {@link Cause} order.
     *
     * @param armRequired      the deploy setting says an arm row is required ({@link MoveArming})
     * @param armSettingError  why the setting could not be read (a value that is neither on nor off), or null; the arm row is then not looked for
     */
    static List<Refusal> evaluate(DSLContext ctx, P41DropPass.Builds builds, boolean armRequired, String armSettingError) {
        List<Refusal> out = new ArrayList<>();
        gate3(ctx, out);
        nameKeyDropMove(ctx, out);
        p35bChangesets(ctx, out);
        if (!builds.namePathRetired()) {
            out.add(new Refusal(Cause.NAME_PATH_NOT_RETIRED, "this engine build does not carry P4.0 stage B (NamePathRetired.PRESENT is false): its readers still use the collection name"));
        }
        if (!builds.b3Present()) {
            out.add(new Refusal(Cause.B3_CONSTANT_ABSENT, "this engine build lacks the P4.0 B3 requirements (the completion check and the boot floor reading column-aware)"));
        }
        arming(ctx, armRequired, armSettingError, out);
        idUniqueIndexes(ctx, out);
        idKeyIndexes(ctx, out);
        nonUniqueTwins(ctx, out);
        topicAssignmentsSourceTwin(ctx, out);
        pciNameIndexes(ctx, out);
        p31Checks(ctx, out);
        idnnChecks(ctx, out);
        wbTriggers(ctx, out);
        reembedMove(ctx, out);
        return List.copyOf(out);
    }

    // ── the moves, the latch and the changelog ───────────────────────────────────────────────────────────

    private static void gate3(DSLContext ctx, List<Refusal> out) {
        var latch = DSL.table(DSL.name(SCHEMA, "rdr229_gate_latch"));
        boolean latched = tableExists(ctx, "rdr229_gate_latch")
            && ctx.fetchExists(latch, DSL.field(DSL.name("gate"), String.class).eq(CompletionCheck.GATE3));
        if (!latched) {
            out.add(new Refusal(Cause.GATE3_NOT_LATCHED, "nexus.rdr229_gate_latch has no " + CompletionCheck.GATE3 + " row: gate 3 has not held on this install"));
        }
    }

    /** {@code 0} no row of the label, {@code 1} a row not complete, {@code 2} complete. */
    static int moveState(DSLContext ctx, String label) {
        var row = ctx.select(MOVE_COMPLETED).from(MOVES).where(MOVE_LABEL.eq(label)).fetchOne();
        return row == null ? 0 : row.value1() == null ? 1 : 2;
    }

    private static void nameKeyDropMove(DSLContext ctx, List<Refusal> out) {
        int state = moveState(ctx, NameKeyDropMove.LABEL);
        if (state != 2) {
            out.add(new Refusal(Cause.NAME_KEY_DROP_INCOMPLETE, NameKeyDropMove.LABEL + (state == 0 ? " has no row in nexus.data_moves" : " has not completed")
                + ": the name keys are still in place"));
        }
    }

    private static void p35bChangesets(DSLContext ctx, List<Refusal> out) {
        Set<String> listed = P35bChangesets.fromResource();
        if (listed.isEmpty()) {
            out.add(new Refusal(Cause.P35B_CHANGESET_UNRECORDED, P35bChangesets.RESOURCE + " is missing or lists no changeset: nothing to read the P3.5b changesets from"));
            return;
        }
        List<String> missing = unrecorded(ctx, listed);
        if (!missing.isEmpty()) {
            out.add(new Refusal(Cause.P35B_CHANGESET_UNRECORDED, "not recorded in databasechangelog: " + String.join(", ", missing)));
        }
    }

    /**
     * The ids of {@code ids} that {@code databasechangelog} does not record as applied, sorted. Applied is what {@code CompletionCheck.unapplied} counts:
     * EXECUTED, RERAN or MARK_RAN (a precondition that skipped the changeset and recorded the skip, as Phase E's table-absent guard does). A row of any
     * other exectype (FAILED, SKIPPED) is a changeset that did not apply.
     */
    static List<String> unrecorded(DSLContext ctx, Set<String> ids) {
        Set<String> recorded = ctx.selectDistinct(DCL_ID).from(DCL).where(DCL_ID.in(ids)).and(DCL_EXECTYPE.in("EXECUTED", "RERAN", "MARK_RAN")).fetchSet(DCL_ID);
        return ids.stream().filter(id -> !recorded.contains(id)).sorted().toList();
    }

    // ── arming ───────────────────────────────────────────────────────────────────────────────────────────

    /** Whether the arming changeset ({@link MoveArming#CHANGESET_ID}) is applied: the same rule as {@link #unrecorded} (EXECUTED, RERAN or MARK_RAN), not any row of that id. */
    static boolean armingChangesetRecorded(DSLContext ctx) {
        return unrecorded(ctx, Set.of(MoveArming.CHANGESET_ID)).isEmpty();
    }

    private static void arming(DSLContext ctx, boolean armRequired, String armSettingError, List<Refusal> out) {
        boolean changesetRecorded = armingChangesetRecorded(ctx);
        if (!changesetRecorded) {
            out.add(new Refusal(Cause.ARMING_CHANGESET_UNRECORDED, MoveArming.CHANGESET_ID + " (nexus." + MoveArming.TABLE + ") is not recorded in databasechangelog"));
        }
        if (armSettingError != null) {
            out.add(new Refusal(Cause.ARM_SETTING_INVALID, armSettingError));
            return;
        }
        if (armRequired && changesetRecorded && !MoveArming.armed(ctx, P41DropMove.LABEL)) {
            out.add(new Refusal(Cause.ARM_ROW_ABSENT, MoveArming.ENV + " requires an arm row and nexus." + MoveArming.TABLE + " has none for " + P41DropMove.LABEL
                + " (docs/runbooks/rdr-229-p41-arm.md)"));
        }
    }

    // ── the indexes ──────────────────────────────────────────────────────────────────────────────────────

    private static void idUniqueIndexes(DSLContext ctx, List<Refusal> out) {
        List<String> bad = new ArrayList<>();
        for (IdUniqueIndexPass.Spec spec : IdUniqueIndexPass.SPECS) {
            if (!IdUniqueIndexPass.valid(ctx, spec)) {
                bad.add(spec.table() + "." + spec.index());
            }
        }
        List<String> changesets = IdUniqueIndexPass.unrecordedGate3Changesets(ctx);
        if (!bad.isEmpty() || !changesets.isEmpty()) {
            out.add(new Refusal(Cause.ID_UNIQUE_INDEX_NOT_VALID, (bad.isEmpty() ? "" : "absent, INVALID or not the expected definition: " + String.join(", ", bad))
                + (bad.isEmpty() || changesets.isEmpty() ? "" : "; ") + (changesets.isEmpty() ? "" : "changesets not recorded: " + String.join(", ", changesets))));
        } else if (!IdUniqueIndexPass.allValid(ctx)) {
            out.add(new Refusal(Cause.ID_UNIQUE_INDEX_NOT_VALID, "IdUniqueIndexPass.allValid is false and the read named no index (a failed read)"));
        }
    }

    private static void idKeyIndexes(DSLContext ctx, List<Refusal> out) {
        List<String> keys = IdKeyIndexCensus.unsupported(ctx).stream().map(k -> k.table() + "." + k.constraint()).toList();
        if (!keys.isEmpty()) {
            out.add(new Refusal(Cause.ID_KEY_INDEX_UNSUPPORTED, "no index supports the id key(s): " + String.join(", ", keys)));
        }
    }

    private static void nonUniqueTwins(DSLContext ctx, List<Refusal> out) {
        var findings = NonUniqueTwinCensus.unsupported(ctx, NonUniqueTwinCensus.P41_FULL);
        if (!findings.isEmpty()) {
            out.add(new Refusal(Cause.NON_UNIQUE_TWIN_MISSING, String.join("; ",
                findings.stream().map(f -> f.table() + "." + f.index() + ": " + f.problem()).toList())));
        } else if (NonUniqueTwinCensus.nameHolding(ctx, NonUniqueTwinCensus.P41_FULL).isEmpty()) {
            // a census that looked at no index proves nothing (the vacuous-gate rule): this store has name-holding indexes, so none read is a defect of the read
            out.add(new Refusal(Cause.NON_UNIQUE_TWIN_MISSING, "NonUniqueTwinCensus examined no name-holding index on the drop list's tables: a census that found nothing to check is not a pass"));
        }
    }

    private static void topicAssignmentsSourceTwin(DSLContext ctx, List<Refusal> out) {
        Boolean valid = indexValid(ctx, TOPIC_ASSIGNMENTS_SOURCE_TWIN);
        if (valid == null || !valid) {
            out.add(new Refusal(Cause.TOPIC_ASSIGNMENTS_SOURCE_TWIN_NOT_VALID, TOPIC_ASSIGNMENTS_SOURCE_TWIN + (valid == null ? " is absent" : " is not VALID")
                + ": topic_assignments' (tenant_id, assigned_by, source_collection_id) read has no index once idx_ta_tenant_by_source goes with its column"));
        }
    }

    /** One VALID {@code pci_} index. */
    private record Pci(String name, long relation, String predicate) { }

    /**
     * A VALID per-collection index whose predicate names the collection by its name is dropped silently by DROP COLUMN, and that collection's search would
     * lose its ANN index. Each needs a VALID id-predicate {@code pci_} index on the same relation for a collection of that name, or the move waits for the
     * reconciler to build it. A name predicate this class cannot parse is refused too: it cannot be shown to have a twin.
     */
    private static void pciNameIndexes(DSLContext ctx, List<Refusal> out) {
        var index = DSL.table(DSL.name("pg_catalog", "pg_index")).as("i");
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var ns = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        Field<String> relname = DSL.field(DSL.name("c", "relname"), String.class);
        Field<Long> indrelid = DSL.field(DSL.name("i", "indrelid"), Long.class);
        Field<String> predicate = DSL.function(DSL.name("pg_catalog", "pg_get_expr"), String.class,
            DSL.field(DSL.name("i", "indpred")), DSL.field(DSL.name("i", "indrelid")));
        List<Pci> all = new ArrayList<>();
        for (var r : ctx.select(relname, indrelid, predicate).from(index)
                .join(cls).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
                .join(ns).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA))
                .and(relname.startsWith("pci_"))
                .and(DSL.field(DSL.name("i", "indisvalid"), Boolean.class).isTrue())
                .and(DSL.field(DSL.name("i", "indpred")).isNotNull())
                .orderBy(relname).fetch()) {
            all.add(new Pci(r.value1(), r.value2(), r.value3()));
        }
        for (Pci p : all) {
            if (!NAME_COLUMN.matcher(p.predicate()).find()) {
                continue;
            }
            Matcher m = NAME_PREDICATE.matcher(p.predicate());
            if (!m.matches()) {
                out.add(new Refusal(Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN, p.name() + ": its predicate names the collection by name in a form the pass cannot read (" + p.predicate() + ")"));
                continue;
            }
            String name = m.group(1).replace("''", "'");
            Set<Long> ids = ctx.select(DSL.field(DSL.name("collection_id"), Long.class)).from(DSL.table(DSL.name(SCHEMA, "catalog_collections")))
                .where(DSL.field(DSL.name("name"), String.class).eq(name)).fetchSet(DSL.field(DSL.name("collection_id"), Long.class));
            boolean twinned = all.stream().anyMatch(q -> q.relation() == p.relation() && idOf(q.predicate()) != null && ids.contains(idOf(q.predicate())));
            if (!twinned) {
                out.add(new Refusal(Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN, p.name() + ": a VALID index of collection '" + name + "' by name, and no VALID id-predicate index of it on the same relation"));
            }
        }
    }

    private static Long idOf(String predicate) {
        Matcher m = ID_PREDICATE.matcher(predicate);
        if (!m.matches()) {
            return null;
        }
        return Long.valueOf(m.group(1) != null ? m.group(1) : m.group(2));
    }

    // ── the CHECKs ───────────────────────────────────────────────────────────────────────────────────────

    /** The one table whose absence is an install state and not a fault (retired). Every other missing table is a refusal. */
    static final String RETIRED_TABLE = "aspect_extraction_queue";

    static void p31Checks(DSLContext ctx, List<Refusal> out) {
        Set<String> bad = new LinkedHashSet<>();
        for (P31Checks.Row row : P31Checks.load()) {
            if (!row.hasCheck()) {
                continue;
            }
            if (!tableExists(ctx, row.table())) {
                if (!RETIRED_TABLE.equals(row.table())) {
                    bad.add(row.table() + "." + row.constraint() + " (table absent)");
                }
                continue;
            }
            Boolean validated = constraintValidated(ctx, row.table(), row.constraint());
            if (validated == null || !validated) {
                bad.add(row.table() + "." + row.constraint() + (validated == null ? " (absent)" : " (NOT VALID)"));
            }
        }
        if (!bad.isEmpty()) {
            out.add(new Refusal(Cause.P31_CHECK_NOT_VALIDATED, "not validated: " + String.join(", ", bad)));
        }
    }

    static void idnnChecks(DSLContext ctx, List<Refusal> out) {
        Set<String> bad = new LinkedHashSet<>();
        for (IdNotNullSignal.Check check : IdNotNullSignal.checks()) {
            if (!tableExists(ctx, check.table())) {
                if (!RETIRED_TABLE.equals(check.table())) {
                    bad.add(check.label() + " (table absent)");
                }
                continue;   // the retired queue is absent on most installs; any other missing table is a refusal
            }
            Boolean validated = constraintValidated(ctx, check.table(), check.constraint());
            if (validated == null || !validated) {
                bad.add(check.label() + (validated == null ? " (absent)" : " (NOT VALID)"));
            }
        }
        if (!bad.isEmpty()) {
            out.add(new Refusal(Cause.IDNN_CHECK_ABSENT_OR_NOT_VALID, "absent or not validated: " + String.join(", ", bad)));
        }
    }

    // ── the triggers and the re-embed move ───────────────────────────────────────────────────────────────

    /** The name of the W-B trigger of {@code table} (vectors-090). */
    static String wbTriggerName(String table) {
        return "trg_" + table + "_name_from_id";
    }

    private static void wbTriggers(DSLContext ctx, List<Refusal> out) {
        Set<String> tables = new LinkedHashSet<>();
        for (P31Checks.Row row : P31Checks.load()) {
            if (row.kind().equals("NAME_ID")) {
                tables.add(row.table());
            }
        }
        List<String> missing = new ArrayList<>();
        for (String table : tables) {
            if (tableExists(ctx, table) && !triggerExists(ctx, table, wbTriggerName(table))) {
                missing.add(wbTriggerName(table) + " on " + table);
            }
        }
        if (!missing.isEmpty()) {
            out.add(new Refusal(Cause.W_B_TRIGGER_MISSING, String.join(", ", missing)));
        }
    }

    private static void reembedMove(DSLContext ctx, List<Refusal> out) {
        int state = moveState(ctx, REEMBED_MOVE);
        if (state != 2) {
            out.add(new Refusal(Cause.REEMBED_MOVE_INCOMPLETE, REEMBED_MOVE + (state == 0 ? " has no row in nexus.data_moves" : " has not completed")
                + ": it reads reembed_jobs' name columns, which step 4 drops"));
        }
    }

    // ── catalog reads ────────────────────────────────────────────────────────────────────────────────────

    /** Whether {@code nexus.<table>} exists as a table (plain or partitioned). */
    static boolean tableExists(DSLContext ctx, String table) {
        return ctx.fetchExists(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace")))),
            DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA), DSL.field(DSL.name("c", "relname"), String.class).eq(table),
            DSL.field(DSL.name("c", "relkind"), String.class).in("r", "p"));
    }

    /** {@code convalidated} of the constraint {@code name} on {@code nexus.<table>} (the parent's own, not a partition's copy), or null when there is none. */
    static Boolean constraintValidated(DSLContext ctx, String table, String name) {
        var con = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("con");
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var ns = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx.select(DSL.field(DSL.name("con", "convalidated"), Boolean.class)).from(con)
            .join(cls).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("con", "conrelid"))))
            .join(ns).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq(table))
            .and(DSL.field(DSL.name("con", "conname"), String.class).eq(name))
            .and(DSL.field(DSL.name("con", "conparentid"), Long.class).eq(0L))
            .fetchOptional(0, Boolean.class).orElse(null);
    }

    /** {@code indisvalid} of {@code nexus.<index>}, or null when it does not exist. */
    static Boolean indexValid(DSLContext ctx, String index) {
        return ctx.select(DSL.field(DSL.name("i", "indisvalid"), Boolean.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(index)).and(DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA))
            .fetchOptional(0, Boolean.class).orElse(null);
    }

    private static boolean triggerExists(DSLContext ctx, String table, String trigger) {
        return ctx.fetchExists(DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("t")
            .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c")).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tgrelid"))))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace")))),
            DSL.field(DSL.name("n", "nspname"), String.class).eq(SCHEMA), DSL.field(DSL.name("c", "relname"), String.class).eq(table),
            DSL.field(DSL.name("t", "tgname"), String.class).eq(trigger), DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse());
    }
}
