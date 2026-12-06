// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ChashRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * Section E of the quarantine lifecycle: the ghost sweep holds an origin whose rows all sit in quarantine, and says so in its log (nexus-wbfpw.71, nexus-rf87b).
 * Split out of {@code QuarantineCollectionLifecycleTest} to keep it under the test file cap; the fixtures are {@link QuarantineLifecycleFixture}'s.
 */
class QuarantineGhostSweepLifecycleTest extends QuarantineLifecycleFixture {

    // ── E: the ghost sweep holds an origin whose rows all sit in quarantine ──

    @Test
    void theGhostSweepHoldsAnOriginWhoseChunksAllSitInQuarantine_andReclaimsItOnceTheyAreGone() throws Exception {
        String t = newTenant();
        String x = col("e1x");
        String plain = col("e1plain");
        register(t, x);
        register(t, plain);
        String sibling = reaperSibling(x);
        qrow(t, sibling, "tagged", x);
        qrow(t, sibling, "untagged", null);

        var held = repo.sweepGhostsAndMarkDormant(t);

        assertThat(registered(t, x)).as("an origin with quarantine rows is held, not deleted").isTrue();
        assertThat(held.ghostNames()).doesNotContain(x);
        assertThat(held.dormantNames()).as("and not marked dormant").doesNotContain(x);
        assertThat(registered(t, plain)).as("an empty collection with no quarantine rows is still a ghost").isFalse();
        assertThat(held.ghostNames()).contains(plain);
        assertThat(held.quarantineHeld()).as("the origin hold and the sibling hold both report").isEqualTo(2);
        assertThat(vectors.resolveQuarantineSiblings(t, x)).as("so a restore still has a live origin")
            .containsExactly(sibling);

        repo.deleteCollection(t, sibling);
        var after = repo.sweepGhostsAndMarkDormant(t);

        assertThat(registered(t, x)).as("with the rows gone the origin is a ghost again").isFalse();
        assertThat(after.ghostNames()).contains(x);
    }

    @Test
    void theGhostSweepDryRunReportsTheHoldAndChangesNothing() throws Exception {
        String t = newTenant();
        String x = col("e2x");
        register(t, x);
        qrow(t, reaperSibling(x), "tagged", x);

        var dry = repo.sweepGhostsAndMarkDormant(t, true);

        assertThat(dry.ghostNames()).doesNotContain(x);
        assertThat(dry.quarantineHeld()).isEqualTo(2);
        assertThat(registered(t, x)).isTrue();
    }

    /** "LEVEL message" for every line logged by anything while {@code body} runs. */
    private static List<String> captureLogs(Runnable body) {
        ch.qos.logback.classic.Logger root =
            (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent> logs =
            new ch.qos.logback.core.read.ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.run();
            return logs.list.stream().map(e -> e.getLevel() + " " + e.getFormattedMessage()).toList();
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    // nexus-rf87b: the response carries a count only, so the held origin's name is in the log line.
    @Test
    void theGhostSweepLogsTheOriginItHolds_atInfo_withTenantOriginAndDryRun() throws Exception {
        String t = newTenant();
        String x = col("e4x");
        String plain = col("e4plain");
        register(t, x);
        register(t, plain);
        qrow(t, reaperSibling(x), "tagged", x);

        var result = new Object() { Object value; };
        List<String> logs = captureLogs(() -> result.value = repo.sweepGhostsAndMarkDormant(t));

        assertThat(result.value).isNotNull();
        assertThat(logs.stream().filter(l -> l.contains("event=ghost_sweep_held_quarantined_origin")
                && l.contains("tenant=" + t + " ")).toList())
            .as("one line, for the held origin only: the plain ghost is deleted, not held")
            .singleElement()
            .satisfies(l -> assertThat(l)
                .startsWith("INFO ")
                .contains("tenant=" + t + " ")
                .contains("origin=" + x)
                .contains("dry_run=false"));
    }

    @Test
    void theGhostSweepDryRunLogsTheHeldOriginWithDryRunTrue_andACleanSweepLogsNoSuchLine() throws Exception {
        String t = newTenant();
        String x = col("e5x");
        register(t, x);
        qrow(t, reaperSibling(x), "tagged", x);
        String quiet = newTenant();
        register(quiet, col("e5plain"));

        List<String> dry = captureLogs(() -> repo.sweepGhostsAndMarkDormant(t, true));
        List<String> clean = captureLogs(() -> repo.sweepGhostsAndMarkDormant(quiet));

        assertThat(dry).anyMatch(l -> l.startsWith("INFO ") && l.contains("event=ghost_sweep_held_quarantined_origin")
            && l.contains("tenant=" + t + " ") && l.contains("origin=" + x) && l.contains("dry_run=true"));
        assertThat(clean).as("a sweep that holds nothing logs no hold line")
            .noneMatch(l -> l.contains("event=ghost_sweep_held_quarantined_origin")
                && l.contains("tenant=" + quiet + " "));
    }

    @Test
    void theGhostSweepDoesNotHoldAnOriginForAnotherOriginsRows() throws Exception {
        String t = newTenant();
        String x = col("e3x");
        String other = col("e3other");
        register(t, x);
        register(t, other);
        qrow(t, reaperSibling(other), "others", other);

        var result = repo.sweepGhostsAndMarkDormant(t);

        assertThat(registered(t, x)).as("x has nothing in quarantine: a ghost").isFalse();
        assertThat(result.ghostNames()).contains(x).doesNotContain(other);
        assertThat(registered(t, other)).isTrue();
    }

    @Test
    void aRenameWithNoQuarantineRowsWritesNoRetagAudit() throws Exception {
        String t = newTenant();
        String x = col("c5x");
        register(t, x);

        repo.renameCollection(t, x, col("c5y"));

        assertThat(audit(t, RETAG_OP)).isEmpty();
    }

    @Test
    void aRenameIsTenantScoped() throws Exception {
        String t = newTenant();
        String u = newTenant();
        String x = col("c6x");
        String y = col("c6y");
        register(t, x);
        register(u, x);
        String sibling = reaperSibling(x);
        qrow(t, sibling, "t-row", x);
        String uRow = qrow(u, sibling, "u-row", x);

        repo.renameCollection(t, x, y);

        assertThat(tag(u, sibling, uRow)).as("the other tenant's tag is not this rename's").isEqualTo(x);
        assertThat(audit(u, RETAG_OP)).isEmpty();
    }

}
