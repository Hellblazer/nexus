// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.PgCatalogProbes;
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
 * {@code pci_builders_terminated}, and the index ends VALID. {@code rdr229-stamp-chunks} keeps ending builders, which {@link ChunkFamilyEndsIndexBuildsTest} pins.
 */
class FkTableStampMovesKeepBuildsIntegrationTest extends DataMoveIntegrationBase {

    /** label to its driving table. */
    private static final Map<String, String> LABELS = new LinkedHashMap<>();
    static {
        LABELS.put("rdr229-stamp-catalog_document_chunks", "catalog_document_chunks");
        LABELS.put("rdr229-stamp-topic_assignments", "topic_assignments");
        LABELS.put("rdr229-stamp-chunk_orphaned_at", "chunk_orphaned_at");
        LABELS.put("rdr229-fkvalidate-topic_assignments", "topic_assignments");
    }

    private static final String BUILDER = "nexus-pci-builder-fkstamp";
    private static final String SESSION_TABLE = "tenant_plain";   // the finisher reads the move from the registry; the session's table is not touched
    private static final org.jooq.Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL_F = DSL.field(DSL.name("label"), String.class);

    /** What the migration registered, read before the first scenario empties the registry. */
    private static final Map<String, Record> shipped = new LinkedHashMap<>();

    @BeforeAll
    void readWhatTheMigrationRegistered() {
        for (String label : LABELS.keySet()) {
            shipped.put(label, ctx().select().from(MOVES).where(LABEL_F.eq(label)).fetchOne());
        }
    }

    /** The shipped row of {@code label} goes back into the (emptied) registry exactly as the changeset registered it. */
    private void register(String label) {
        Record r = shipped.get(label);
        assertThat(r).as("the migration registered " + label).isNotNull();
        ctx().deleteFrom(MOVES).where(LABEL_F.eq(label)).execute();
        ctx().insertInto(MOVES)
            .columns(LABEL_F, DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), Integer.class), DSL.field(DSL.name("sleep_ms"), Integer.class),
                DSL.field(DSL.name("statement_timeout_ms"), Integer.class),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(r.get("label", String.class), r.get("template", String.class), r.get("driving_schema", String.class),
                r.get("driving_table", String.class), r.get("chunk_size", Integer.class), r.get("sleep_ms", Integer.class),
                r.get("statement_timeout_ms", Integer.class), r.get("verification", String.class),
                r.get("on_complete", String.class), r.get("changeset_id", String.class))
            .execute();
    }

    @Test
    void completingAForeignKeyTablesStampMove_endsNoBuilderInFlight_andTheIndexEndsValid() throws Exception {
        int n = 0;
        for (var entry : LABELS.entrySet()) {
            String label = entry.getKey();
            String index = "fkstamp_idx_" + n;
            String builder = BUILDER + "-" + n;
            register(label);
            DataMove move = DataMoveRegistry.reload(ctx(), label).orElseThrow();
            assertThat(ChunkFamily.touches(move)).as("non-vacuity: %s is chunk-family by its driving table", label).isTrue();

            try (InFlightIndexBuild build = InFlightIndexBuild.start(this, "fkstamp-" + n, builder, index)) {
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
