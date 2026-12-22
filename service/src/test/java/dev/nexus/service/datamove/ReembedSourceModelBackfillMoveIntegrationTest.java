// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.PgContainerHelper;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * RDR-229 P4.3 (nexus-p2m1x.37, Sam's ruling 2026-12-05): the move {@code rdr229-reembed-source-model} that vectors-091-2 registers backfills
 * {@code reembed_jobs.source_embedding_model} once, on the rows that predate the column: from the registry row of the job's source, else, for a
 * job whose source row is already gone, from the model token of the source's conformant name, read here at migration time and nowhere else in
 * the engine. A row whose model cannot be told stays NULL and the move still completes. A row that already has a model is not written, and neither is an unstamped row whose source or target name no registry row backs (the table's NOT VALID id checks would refuse the write; such a job stays unrecorded and reads as an unknown model).
 * The move also fills the id twins of a row the stamp move has not reached, by the stamp's rule, because the table's NOT VALID id checks judge
 * every updated row.
 */
class ReembedSourceModelBackfillMoveIntegrationTest extends DataMoveIntegrationBase {

    private static final String LABEL_TEXT = "rdr229-reembed-source-model";
    private static final String T1 = "rsm-a";
    private static final String T2 = "rsm-b";
    private static final String BGE = StampMoveSeeds.BGE;
    private static final String VC3 = "voyage-context-3";
    private static final String MINI = "minilm-l6-v2-384";
    private static final OffsetDateTime TS = OffsetDateTime.parse("2026-12-05T10:15:30Z");

    private static final Field<String> SOURCE_MODEL = DSL.field(DSL.name("source_embedding_model"), String.class);
    private static final Field<Long> SOURCE_ID = DSL.field(DSL.name("source_collection_id"), Long.class);
    private static final Field<Long> TARGET_ID = DSL.field(DSL.name("target_collection_id"), Long.class);

    private static Map<String, Object> registered;

    @BeforeAll
    void captureRegistration() {
        Record row = ctx().selectFrom(table("nexus", "data_moves")).where(LABEL.eq(LABEL_TEXT)).fetchOne();
        registered = row == null ? null : new LinkedHashMap<>(row.intoMap());
    }

    @AfterEach
    void removeSeeds() {
        for (String t : List.of(T1, T2)) {
            StampMoveSeeds.clean(ctx(), t);
        }
        for (String run : new ArrayList<>(activeRuns(LABEL_TEXT))) {
            ctx().select(DSL.function(DSL.name("dml_utils", "archive_migration_run"), org.jooq.impl.SQLDataType.BIGINT, DSL.val(run))).fetch();
        }
    }

    // ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────

    private void registerMove() {
        assertThat(registered).as("the walk registers the move " + LABEL_TEXT).isNotNull();
        Map<String, Object> row = new LinkedHashMap<>(registered);
        List<Field<?>> columns = new ArrayList<>();
        List<Object> values = new ArrayList<>();
        row.forEach((k, v) -> {
            columns.add(DSL.field(DSL.name(k)));
            values.add(v);
        });
        ctx().insertInto(table("nexus", "data_moves")).columns(columns).values(values).execute();
    }

    private DataMoveWorker productionWorker() {
        return worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, Clock.systemUTC()), new VerifyingFinisher());
    }

    private static String conformant(String tenant, String what, String model) {
        return "knowledge__" + tenant.replace("-", "") + "x" + what + "__" + model + "__v1";
    }

    private void collection(String tenant, String name, String model) {
        PgContainerHelper.insertCollection(ctx(), tenant, name, model);
    }

    private void dropCollection(String tenant, String name) {
        ctx().deleteFrom(table("nexus", "catalog_collections"))
            .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).and(DSL.field(DSL.name("name"), String.class).eq(name)).execute();
    }

    /**
     * A job of {@code source} into {@code target}. {@code sourceModel} is the column's value (null: a row that predates it); {@code stamped} sets
     * both id twins from the registry as they are NOW (so call it before a source row is dropped), else leaves them NULL (the stamp has not reached the row).
     */
    private UUID job(String tenant, String source, String target, String sourceModel, boolean stamped) {
        UUID id = UUID.nameUUIDFromBytes(("rsm-" + tenant + source).getBytes(StandardCharsets.UTF_8));
        Map<Field<?>, Object> row = new LinkedHashMap<>();
        row.put(DSL.field(DSL.name("tenant_id"), String.class), tenant);
        row.put(DSL.field(DSL.name("job_id"), UUID.class), id);
        row.put(DSL.field(DSL.name("source_collection"), String.class), source);
        row.put(DSL.field(DSL.name("target_collection"), String.class), target);
        row.put(SOURCE_ID, stamped ? StampMoveSeeds.id(ctx(), tenant, source) : null);
        row.put(TARGET_ID, stamped ? StampMoveSeeds.id(ctx(), tenant, target) : null);
        row.put(DSL.field(DSL.name("state"), String.class), "done");
        row.put(SOURCE_MODEL, sourceModel);
        row.put(DSL.field(DSL.name("started_at"), OffsetDateTime.class), TS);
        row.put(DSL.field(DSL.name("updated_at"), OffsetDateTime.class), TS);
        ctx().insertInto(table("nexus", "reembed_jobs")).set(row).execute();
        return id;
    }

    /** An unstamped row: the name set and the id NULL, as an upgrade leaves a row the stamp move has not reached (the check is lifted to write it). */
    private UUID unstampedJob(String tenant, String source, String target, String sourceModel) {
        P31CheckReplay.lift(ctx(), StampMoveSeeds.CHECK_CHANGESET.get("reembed_jobs"));
        try {
            return job(tenant, source, target, sourceModel, false);
        } finally {
            P31CheckReplay.restore(ctx(), StampMoveSeeds.CHECK_CHANGESET.get("reembed_jobs"));
        }
    }

    private record Row(String model, Long sourceId, Long targetId, String xmin) {
    }

    private Row row(String tenant, UUID job) {
        Field<String> xmin = DSL.field(DSL.name("xmin")).cast(org.jooq.impl.SQLDataType.VARCHAR);
        var r = ctx().select(SOURCE_MODEL, SOURCE_ID, TARGET_ID, xmin).from(table("nexus", "reembed_jobs"))
            .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).and(DSL.field(DSL.name("job_id"), UUID.class).eq(job)).fetchOne();
        assertThat(r).as("job %s", job).isNotNull();
        return new Row(r.value1(), r.value2(), r.value3(), r.value4());
    }

    private long verificationRows(String tenant) {
        String verification = registered.get("verification").toString();
        long[] n = new long[1];
        ctx().connection(c -> n[0] = MoveSql.countRows(c, verification, tenant, VerifyingFinisher.COUNT_CAP));
        return n[0];
    }

    // ── the rule ────────────────────────────────────────────────────────────────────────────────────────────

    /**
     * Every branch of the backfill in one run. The registry row wins over the name (the row says voyage, the name says bge); a source whose row
     * is gone is read by its conformant name; a gone source with no conformant name is unknown and stays NULL, and its row is not pending, so the
     * move completes; a row that already has a model keeps it whatever the registry says; a row the stamp has not reached is stamped by the
     * stamp's rule and filled.
     */
    @Test
    void eachJobGetsItsSourcesModel_fromTheRowThenFromTheName_andAnUnknownOneStaysNull_andTheMoveCompletes() throws Exception {
        String target = conformant(T1, "tgt", BGE);
        collection(T1, target, BGE);

        String present = conformant(T1, "present", BGE);             // the name says bge, the registry row says voyage
        collection(T1, present, VC3);
        UUID presentJob = job(T1, present, target, null, true);

        String gone = conformant(T1, "gone", MINI);                   // the row is deleted after the job was stamped: the name is all that is left
        collection(T1, gone, MINI);
        UUID goneJob = job(T1, gone, target, null, true);
        dropCollection(T1, gone);

        String legacy = "legacy_source_" + T1;                         // no row, and a name with no model in it
        collection(T1, legacy, BGE);
        UUID legacyJob = job(T1, legacy, target, null, true);
        dropCollection(T1, legacy);

        String filled = conformant(T1, "filled", BGE);                // already recorded by the engine at job start
        collection(T1, filled, VC3);
        UUID filledJob = job(T1, filled, target, "recorded-at-start", true);

        String unstamped = conformant(T1, "unstamped", BGE);          // the stamp move has not reached the row
        collection(T1, unstamped, VC3);
        UUID unstampedJob = unstampedJob(T1, unstamped, target, null);

        // Two unstamped rows the move must leave whole, because the table's NOT VALID id checks would refuse an UPDATE of either: the stamp's rule
        // cannot fill an id for a name no registry row has. The source name is conformant, so only the guard keeps the name-token fallback off it.
        String orphanSource = conformant(T1, "orphan-src", MINI);     // name set, id NULL, no registry row
        UUID orphanSourceJob = unstampedJob(T1, orphanSource, target, null);
        String presentForTarget = conformant(T1, "src-ok", BGE);      // the source resolves, but the target name resolves to nothing
        collection(T1, presentForTarget, VC3);
        UUID orphanTargetJob = unstampedJob(T1, presentForTarget, conformant(T1, "orphan-tgt", BGE), null);

        assertThat(row(T1, unstampedJob).sourceId()).as("non-vacuity: the unstamped row has no id").isNull();
        assertThat(row(T1, orphanSourceJob).sourceId()).as("non-vacuity: the orphan has no id and no registry row").isNull();
        assertThat(verificationRows(T1)).as("present, gone and unstamped are pending; the legacy name, the filled row and the two orphans are not").isEqualTo(3);
        Row filledBefore = row(T1, filledJob);
        Row legacyBefore = row(T1, legacyJob);
        Row orphanSourceBefore = row(T1, orphanSourceJob);
        Row orphanTargetBefore = row(T1, orphanTargetJob);
        registerMove();

        assertThat(productionWorker().runCycle()).isEqualTo(1);

        assertThat(completedAt(LABEL_TEXT)).as("the move completes, with the legacy row still unfilled").isNotNull();
        assertThat(row(T1, presentJob).model()).as("the registry row wins over the name").isEqualTo(VC3);
        assertThat(row(T1, goneJob).model()).as("a gone row: the conformant name's model token").isEqualTo(MINI);
        assertThat(row(T1, legacyJob)).as("no row and no conformant name: unknown, left whole").isEqualTo(legacyBefore);
        assertThat(row(T1, legacyJob).model()).isNull();
        assertThat(row(T1, filledJob)).as("a recorded model is never rewritten").isEqualTo(filledBefore);
        assertThat(row(T1, orphanSourceJob)).as("name set, id NULL, no registry row: the id check would refuse the write, so the row is left whole")
            .isEqualTo(orphanSourceBefore);
        assertThat(row(T1, orphanTargetJob)).as("a target name that resolves to nothing leaves the whole row alone").isEqualTo(orphanTargetBefore);
        Row stamped = row(T1, unstampedJob);
        assertThat(stamped.model()).as("the unstamped row is filled").isEqualTo(VC3);
        assertThat(stamped.sourceId()).as("and stamped by the stamp's rule").isEqualTo(StampMoveSeeds.id(ctx(), T1, unstamped));
        assertThat(stamped.targetId()).isEqualTo(StampMoveSeeds.id(ctx(), T1, target));
        assertThat(verificationRows(T1)).as("nothing is pending, so a re-run writes nothing").isZero();
    }
}
