// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.MemoryImports.ImportRow;
import dev.nexus.service.db.MemoryNotices;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4), the per-write limit: a write posts at most 500 upsert or delete notices to one
 * subspace, and the 501st becomes one reconcile notice with one {@code memory_notice_cap reason=write_limit} line. The
 * bound is per subspace, and a write can reach both: an import batch carries a project per row, and an expire has no
 * project filter. So a batch of 501 threads rows and 501 asks rows posts 500 and a reconcile to each, with two lines; a
 * batch of exactly 500 posts all 500 and no reconcile.
 */
class MemoryNoticesWriteLimitTest extends MemoryNoticeHarness {

    private static final OffsetDateTime OLD = OffsetDateTime.now(ZoneOffset.UTC).minusDays(1);

    private static List<ImportRow> rows(String project, int n) {
        List<ImportRow> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            out.add(new ImportRow(project, project + "-" + i, "c", "", null, null, null, OLD, 0, null));
        }
        return out;
    }

    private long count(String t, String project, String op) {
        return notices(t, project).stream().filter(n -> n.op().equals(op)).count();
    }

    @Test
    void theWriteLimitIsFiveHundred() {
        assertThat(MemoryNotices.WRITE_LIMIT).isEqualTo(500);
    }

    @Test
    void anImportBatchOf501ThreadsRowsAnd501AsksRowsPostsFiveHundredAndOneReconcileToEachSubspace() {
        String t = tenant();
        List<ImportRow> batch = new ArrayList<>(rows("threads", 501));
        batch.addAll(rows("asks", 501));

        int imported = imports.importBatch(t, batch);

        assertThat(imported).as("the write commits whole").isEqualTo(1002);
        assertThat(repo.getAll(t, "threads")).hasSize(501);
        assertThat(repo.getAll(t, "asks")).hasSize(501);
        for (String project : List.of("threads", "asks")) {
            assertThat(count(t, project, "upsert")).as(project + " upserts").isEqualTo(500);
            assertThat(count(t, project, "reconcile")).as(project + " reconcile").isEqualTo(1);
        }
        var lines = logLines("memory_notice_cap");
        assertThat(lines).as("one line for each subspace").hasSize(2);
        assertThat(lines).allSatisfy(l -> assertThat(l).contains("reason=write_limit").contains("tenant=" + t));
        assertThat(lines).anySatisfy(l -> assertThat(l).contains("project=threads"));
        assertThat(lines).anySatisfy(l -> assertThat(l).contains("project=asks"));
        assertThat(probe.signals).containsExactlyInAnyOrder(t + "|notice/memory/threads", t + "|notice/memory/asks");
        assertThat(logLines("memory_notice_failed")).isEmpty();
    }

    @Test
    void anImportBatchOfExactlyFiveHundredPostsAllOfThemAndNoReconcile() {
        String t = tenant();

        imports.importBatch(t, rows("threads", 500));

        assertThat(count(t, "threads", "upsert")).isEqualTo(500);
        assertThat(count(t, "threads", "reconcile")).isZero();
        assertThat(logLines("memory_notice_cap")).isEmpty();
    }

    @Test
    void anExpireThatHidesAThreadsRowAndAnAsksRowPostsADeleteToBothSubspaces() {
        String t = tenant();
        imports.importRow(t, "threads", "exp-threads", "c", "", null, null, 1, OLD.minusDays(30), 0, null);
        imports.importRow(t, "asks", "exp-asks", "c", "", null, null, 1, OLD.minusDays(30), 0, null);

        var result = repo.expire(t);

        assertThat(result.quarantinedIds()).hasSize(2);
        assertThat(count(t, "threads", "delete")).isEqualTo(1);
        assertThat(count(t, "asks", "delete")).isEqualTo(1);
        assertThat(notices(t, "threads").stream().filter(n -> n.op().equals("delete")).map(Notice::title)).containsExactly("exp-threads");
        assertThat(notices(t, "asks").stream().filter(n -> n.op().equals("delete")).map(Notice::title)).containsExactly("exp-asks");
    }
}
