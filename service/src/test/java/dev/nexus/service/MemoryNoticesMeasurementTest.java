// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.MemoryImports;
import dev.nexus.service.db.MemoryImports.ImportRow;
import dev.nexus.service.db.MemoryNotices;
import dev.nexus.service.db.MemoryRepository;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4), the measurement the RDR asks for (Critical Assumptions 4 and 5): the added time of a
 * threads put with notices against one without, the time of one put and of one 500-notice import, the per-notice cost,
 * and the tail bound of the late-commit premise: 1,002 notice inserts (two subspaces at the per-write limit) times the
 * per-notice cost, plus the 2 s reconcile lock wait. Over 35 s (about 33 ms a notice) the per-write limit goes down. A
 * hand-run measurement: {@code -Dtest.excluded.groups= -Dgroups=measurement -Dtest=MemoryNoticesMeasurementTest}. It
 * prints {@code notice_measure} lines and asserts only the 35 s bound.
 */
@Tag("measurement")
class MemoryNoticesMeasurementTest extends MemoryNoticeHarness {

    private static final OffsetDateTime OLD = OffsetDateTime.now(ZoneOffset.UTC).minusDays(1);
    private static final int PUTS = 300;

    private static List<ImportRow> rows(String stem, int n) {
        List<ImportRow> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            out.add(new ImportRow("threads", stem + "-" + i, "content " + i, "", null, null, null, OLD, 0, null));
        }
        return out;
    }

    private static double ms(long nanos) {
        return nanos / 1_000_000.0;
    }

    private static void line(String key, double value) {
        System.out.printf("notice_measure %s=%.3f%n", key, value);
    }

    @Test
    void perNoticeCostAndTheTailBound() {
        var bareRepo = new MemoryRepository(scope, MemoryNotices.none());
        var bareImports = new MemoryImports(scope, MemoryNotices.none());
        String warm = tenant();
        for (int i = 0; i < 100; i++) {
            repo.upsert(warm, "threads", "warm-" + i, "c", "", null, null, null);
            bareRepo.upsert(warm, "other", "warm-" + i, "c", "", null, null, null);
        }

        // A threads put with a notice against the same put with none (another project posts nothing), interleaved.
        String t = tenant();
        long with = 0;
        long without = 0;
        for (int i = 0; i < PUTS; i++) {
            long a = System.nanoTime();
            repo.upsert(t, "threads", "with-" + i, "content " + i, "", null, null, null);
            with += System.nanoTime() - a;
            long b = System.nanoTime();
            bareRepo.upsert(t, "threads", "without-" + i, "content " + i, "", null, null, null);
            without += System.nanoTime() - b;
        }
        double putWith = ms(with) / PUTS;
        double putWithout = ms(without) / PUTS;
        line("put_with_notice_ms", putWith);
        line("put_without_notice_ms", putWithout);
        line("put_added_ms", putWith - putWithout);

        // One 500-notice import against the same import with the poster off, three rounds, the median kept.
        double[] withImport = new double[3];
        double[] withoutImport = new double[3];
        for (int r = 0; r < 3; r++) {
            String ti = tenant();
            long a = System.nanoTime();
            imports.importBatch(ti, rows("w" + r, 500));
            withImport[r] = ms(System.nanoTime() - a);
            String tj = tenant();
            long b = System.nanoTime();
            bareImports.importBatch(tj, rows("n" + r, 500));
            withoutImport[r] = ms(System.nanoTime() - b);
            assertThat(notices(ti, "threads")).hasSize(500);
        }
        java.util.Arrays.sort(withImport);
        java.util.Arrays.sort(withoutImport);
        double perNotice = (withImport[1] - withoutImport[1]) / 500.0;
        double tail = 1002 * perNotice + 2000.0;
        line("import_500_with_notices_ms", withImport[1]);
        line("import_500_without_notices_ms", withoutImport[1]);
        line("per_notice_ms", perNotice);
        line("tail_bound_ms", tail);
        line("tail_bound_limit_ms", 35_000.0);
        assertThat(tail).as("1,002 x per-notice cost + 2 s must stay under 35 s, or the per-write limit goes down").isLessThan(35_000.0);
    }
}
