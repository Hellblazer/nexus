// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.db.PciBuilders;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), Sam 2026-12-05, ask rdr229-p41-row23-wait, choice 1 ("wait; add P4.1's label to that predicate, with tests"):
 * the drop move labelled {@link P41DropMove#LABEL} through the REAL {@link VerifyingFinisher} on the product schema, as
 * {@link NameKeyDropMoveWaitsForBuildsIntegrationTest} does for P3.7's. A completion attempt that finds an index build in flight defers: it reports a
 * not-now, writes no failure and no retry count, leaves the move open and ends nothing, so the build runs to completion. With no build in flight the
 * move completes.
 *
 * <p>The row is registered here with the name-key drop move's own template, verification and {@code on_complete} under the P4.1 label: the subject
 * is the finisher's treatment of a move of that label whose {@code on_complete} names {@code nexus.chunks}, not Phase C's real {@code on_complete}
 * (which lands with {@link P41DropPass}; its drop of the name columns is not run here). The name keys it drops stand in as the observable that the
 * completion did or did not run.
 *
 * <p><b>Written red</b>: until {@code ChunkFamily.waitsForIndexBuilds} names {@link P41DropMove#LABEL}, the finisher ENDS the in-flight build before
 * it completes, so the deferral test fails on the reason it returns and on the build being gone.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class P41DropMoveWaitsForBuildsIntegrationTest extends DataMoveIntegrationBase {

    private static final String BUILDER = "nexus-pci-builder-p41";
    private static final String WAITING = "waiting for in-flight index builds";
    private static final String BEFORE_LOCKS = "seen before the drop asked for its locks";
    private static final org.slf4j.Logger LOG = org.slf4j.LoggerFactory.getLogger("p41-row23-test");
    private static final String SESSION_TABLE = "tenant_plain";   // the finisher reads the move from the registry; the session's table is not touched
    private static final Field<OffsetDateTime> FAILED_AT = DSL.field(DSL.name("failed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE);
    private static final Field<String> FAILURE = DSL.field(DSL.name("failure"), String.class);

    private void registerTheP41Move() {
        ctx().insertInto(DSL.table(DSL.name("nexus", "data_moves")),
                DSL.field(DSL.name("label"), String.class), DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), SQLDataType.INTEGER), DSL.field(DSL.name("sleep_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("statement_timeout_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(P41DropMove.LABEL, NameKeyDropMove.TEMPLATE, NameKeyDropMove.DRIVING_SCHEMA, NameKeyDropMove.DRIVING_TABLE, 10_000, 8_000, 1_400,
                NameKeyDropMove.VERIFICATION, NameKeyDropMove.onComplete(), P41DropMove.changesetId("9.9.9-p41-row23"))
            .execute();
    }

    private long keysPresent() {
        List<NameKeyDropMove.NameKey> all = new ArrayList<>(NameKeyDropMove.NAME_KEYS);
        all.add(NameKeyDropMove.QUEUE_KEY);
        return all.stream().filter(k -> PgCatalogProbes.constraintExists(ctx(), k.constraint())).count();
    }

    private void assertNothingWasWritten() {
        var row = ctx().select(FAILED_AT, FAILURE, COMPLETED_AT).from(table("nexus", "data_moves")).where(LABEL.eq(P41DropMove.LABEL)).fetchOne();
        assertThat(row.get(FAILED_AT)).as("not failed").isNull();
        assertThat(row.get(FAILURE)).as("no failure text").isNull();
        assertThat(row.get(COMPLETED_AT)).as("the move is still incomplete").isNull();
        assertThat(DataMoveRegistry.reload(ctx(), P41DropMove.LABEL).orElseThrow().transientRetries()).as("no failure count").isZero();
    }

    @Test
    @Order(1)
    void aBuildInFlight_defersTheP41Completion_noFailureNoCount_theMoveStaysOpen_andTheBuildIsNotEnded() throws Exception {
        registerTheP41Move();
        assertThat(ChunkFamily.touches(DataMoveRegistry.reload(ctx(), P41DropMove.LABEL).orElseThrow()))
            .as("non-vacuity: the move is chunk-family by its on_complete, so without the ruling its completion would end the build").isTrue();
        long keysBefore = keysPresent();
        assertThat(keysBefore).as("non-vacuity: the keys the on_complete drops are there").isPositive();
        try (InFlightIndexBuild build = InFlightIndexBuild.start(this, "p41-pre", BUILDER, "p41_pre_idx")) {
            assertThat(sessionsNamed(BUILDER)).as("the build is running").isEqualTo(1);
            assertThat(PciBuilders.countBuilding(ctx(), LOG)).as("non-vacuity: the detector sees one CREATE INDEX").isEqualTo(1);

            var result = finish(P41DropMove.LABEL, SESSION_TABLE, List.of());

            assertThat(result.outcome()).as("a deferral, not a completion and not a failure").isEqualTo(MoveFinisher.Outcome.BLOCKED);
            assertThat(result.failure()).as("nothing for the failure handler: no count, no page").isNull();
            assertThat(result.reason()).startsWith(WAITING).contains("running=1").contains(BEFORE_LOCKS);
            assertNothingWasWritten();
            assertThat(keysPresent()).as("on_complete did not run: no key was dropped").isEqualTo(keysBefore);
            assertThat(sessionsNamed(BUILDER)).as("the build was not ended").isEqualTo(1);
        }
        awaitNoSessions(BUILDER);
    }

    @Test
    @Order(2)
    void noBuildInFlight_theP41MoveCompletes_andLeavesNoDeferralRunOpen() throws Exception {
        registerTheP41Move();
        try (Connection idle = idleBuilderSession(BUILDER + "-idle")) {
            assertThat(PciBuilders.count(ctx(), LOG)).as("non-vacuity: a builder-named session exists").isEqualTo(1);
            assertThat(PciBuilders.countBuilding(ctx(), LOG)).as("it is building nothing").isZero();

            var finisher = new VerifyingFinisher();
            var result = finish(finisher, P41DropMove.LABEL, SESSION_TABLE, List.of());

            assertThat(result.outcome()).isEqualTo(MoveFinisher.Outcome.COMPLETED);
            assertThat(completedAt(P41DropMove.LABEL)).isNotNull();
            assertThat(keysPresent()).as("the on_complete ran").isZero();
            assertThat(finisher.buildWait.age(P41DropMove.LABEL)).as("no deferral run is left open").isNull();
        }
        awaitNoSessions(BUILDER + "-idle");
    }

    private Connection idleBuilderSession(String applicationName) throws Exception {
        var props = new Properties();
        props.setProperty("user", ADMIN);
        props.setProperty("password", ADMIN_PASSWORD);
        props.setProperty("ApplicationName", applicationName);
        Connection c = DriverManager.getConnection(pg.getJdbcUrl(), props);
        org.jooq.impl.DSL.using(c, org.jooq.SQLDialect.POSTGRES).select(DSL.one()).fetch();
        return c;
    }
}
