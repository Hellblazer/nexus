// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * nexus-zzbtl: the four stamp and validation moves of the foreign-key tables ({@code rdr229-stamp-catalog_document_chunks},
 * {@code rdr229-stamp-topic_assignments}, {@code rdr229-stamp-chunk_orphaned_at}, {@code rdr229-fkvalidate-topic_assignments}) are chunk-family by their
 * driving table, but their {@code on_complete} only VALIDATEs a constraint of that one table: it takes SHARE UPDATE EXCLUSIVE on it, never a lock on a chunk
 * leaf. Ending the index builders for them threw away a {@code CREATE INDEX CONCURRENTLY} in flight for nothing, which failed the 8.10.4 rehearsal's PCI
 * restart check (T2 {@code nexus/pci-restart-early-build-adopt-2026-12-17}). The REAL shipped moves, run through the REAL {@link VerifyingFinisher}, with a
 * REAL index build held mid-flight on a chunk leaf ({@link InFlightIndexBuild}): the completion ends no builder, logs no
 * {@code pci_builders_terminated}, the index ends VALID, and the move's constraint IS validated (the on_complete ran; it is guarded by IF EXISTS, so a
 * silent no-op would otherwise pass). The shipped rows are unbounded (vectors-081), which is the {@code validateBeforeClaim} site; a copy given the
 * 60000 ms bound they were registered with is the bounded site ({@code VerifyingFinisher.complete}). {@code rdr229-stamp-chunks} keeps ending builders,
 * which {@link ChunkFamilyEndsIndexBuildsTest} pins.
 */
class FkTableStampMovesKeepBuildsIntegrationTest extends DataMoveIntegrationBase {

    /** label, driving table, the constraint its on_complete validates, and the changeset that adds that constraint NOT VALID. */
    private record Case(String label, String table, String constraint, String file, String changeset) { }

    private static final String EXPAND = "db/changelog/vectors-068-collection-id-expand.xml";
    private static final List<Case> CASES = List.of(
        new Case("rdr229-stamp-catalog_document_chunks", "catalog_document_chunks", "catalog_document_chunks_collection_id_check", EXPAND, "vectors-068-5"),
        new Case("rdr229-stamp-topic_assignments", "topic_assignments", "topic_assignments_source_collection_id_check", EXPAND, "vectors-068-7"),
        new Case("rdr229-stamp-chunk_orphaned_at", "chunk_orphaned_at", "chunk_orphaned_at_collection_id_check", EXPAND, "vectors-068-6"),
        new Case("rdr229-fkvalidate-topic_assignments", "topic_assignments", "topic_assignments_source_collection_id_fk",
            "db/changelog/vectors-072-collection-id-fk-twins.xml", "vectors-072-1"));

    private static final int BOUND_MS = 60_000;
    private static final String BUILDER = "nexus-pci-builder-fkstamp";
    private static final String SESSION_TABLE = "tenant_plain";   // the finisher reads the move from the registry; the session's table is not touched
    private static final org.jooq.Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL_F = DSL.field(DSL.name("label"), String.class);
    private static final Field<Integer> BOUND_F = DSL.field(DSL.name("statement_timeout_ms"), Integer.class);

    /** What the migration registered, read before the first scenario empties the registry. */
    private static final Map<String, Record> shipped = new LinkedHashMap<>();

    @BeforeAll
    void readWhatTheMigrationRegistered() {
        for (Case c : CASES) {
            shipped.put(c.label(), ctx().select().from(MOVES).where(LABEL_F.eq(c.label())).fetchOne());
        }
    }

    /** The shipped row of {@code label} goes back into the (emptied) registry as the changeset registered it, with the 60000 ms bound when {@code bounded}. */
    private void register(String label, boolean bounded) {
        Record r = shipped.get(label);
        assertThat(r).as("the migration registered " + label).isNotNull();
        ctx().deleteFrom(MOVES).where(LABEL_F.eq(label)).execute();
        ctx().insertInto(MOVES)
            .columns(LABEL_F, DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), Integer.class), DSL.field(DSL.name("sleep_ms"), Integer.class),
                BOUND_F, DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(r.get("label", String.class), r.get("template", String.class), r.get("driving_schema", String.class),
                r.get("driving_table", String.class), r.get("chunk_size", Integer.class), r.get("sleep_ms", Integer.class),
                bounded ? Integer.valueOf(BOUND_MS) : r.get("statement_timeout_ms", Integer.class), r.get("verification", String.class),
                r.get("on_complete", String.class), r.get("changeset_id", String.class))
            .execute();
    }

    /** The constraint is back to NOT VALID, as the expand changeset adds it: an earlier scenario's completion validated it. */
    private void putTheConstraintBackNotValid(Case c) throws Exception {
        ctx().alterTable(table("nexus", c.table())).dropConstraintIfExists(c.constraint()).execute();
        PgContainerHelper.replayChangeset(su, c.file(), c.changeset());
        assertThat(PgCatalogProbes.constraintValidated(ctx(), c.constraint())).as("premise: %s starts NOT VALID", c.constraint()).isFalse();
    }

    @Test
    void completingAForeignKeyTablesStampMove_unbounded_endsNoBuilderInFlight_validatesItsConstraint_andTheIndexEndsValid() throws Exception {
        runAll(false);
    }

    @Test
    void completingAForeignKeyTablesStampMove_bounded_endsNoBuilderInFlight_validatesItsConstraint_andTheIndexEndsValid() throws Exception {
        runAll(true);
    }

    private void runAll(boolean bounded) throws Exception {
        String mode = bounded ? "b" : "u";
        int n = 0;
        for (Case c : CASES) {
            String label = c.label();
            String index = "fkstamp_idx_" + mode + n;
            String builder = BUILDER + "-" + mode + n;
            putTheConstraintBackNotValid(c);
            register(label, bounded);
            DataMove move = DataMoveRegistry.reload(ctx(), label).orElseThrow();
            assertThat(ChunkFamily.touches(move)).as("non-vacuity: %s is chunk-family by its driving table", label).isTrue();
            assertThat(move.unbounded()).as("non-vacuity: %s runs the %s completion path", label, bounded ? "bounded" : "unbounded").isEqualTo(!bounded);

            try (InFlightIndexBuild build = InFlightIndexBuild.start(this, "fkstamp-" + mode + n, builder, index)) {
                assertThat(sessionsNamed(builder)).as("non-vacuity: the build is running before %s completes", label).isEqualTo(1);

                Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
                ListAppender<ILoggingEvent> logs = new ListAppender<>();
                logs.start();
                root.addAppender(logs);
                MoveFinisher.Result result;
                try {
                    result = finish(label, SESSION_TABLE, List.of());
                } finally {
                    root.detachAppender(logs);
                    logs.stop();
                }

                assertThat(result.outcome()).as("%s completed: %s", label, result.reason()).isEqualTo(MoveFinisher.Outcome.COMPLETED);
                assertThat(completedAt(label)).as("%s is complete", label).isNotNull();
                assertThat(PgCatalogProbes.constraintValidated(ctx(), c.constraint())).as("%s: its on_complete validated %s", label, c.constraint()).isTrue();
                assertThat(logs.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=pci_builders_terminated")).toList())
                    .as("%s ends no builder: no pci_builders_terminated line at all", label).isEmpty();
                assertThat(sessionsNamed(builder)).as("%s: the builder backend is still alive", label).isEqualTo(1);
            }   // close: the blocker lets go and the build finishes; a build that had been ended would throw here
            awaitNoSessions(builder);
            assertThat(PgCatalogProbes.indexIsValid(ctx(), index)).as("%s: the index the build was making ends VALID", label).isTrue();
            n++;
        }
        assertThat(n).as("non-vacuity: all four moves ran").isEqualTo(4);
    }
}
