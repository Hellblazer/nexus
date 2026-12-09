// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.ExecuteListenerSeam;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4, the premise of Critical Assumption 4): the notices of a write are the last
 * statements of its transaction, and each is stamped after the write's last memory statement. A jOOQ listener on the
 * transaction numbers the statements and reads the server clock at the end of each memory statement; a notice's
 * {@code created_at} is not earlier than the last of those, and no memory statement follows the first tuple statement.
 * A write to another project runs no tuple statement at all.
 */
class MemoryNoticesStampOrderTest extends MemoryNoticeHarness {

    @AfterEach
    void clear() {
        ExecuteListenerSeam.set(null);
    }

    /** Runs {@code write} under a listener and checks the order; {@code expectNotices} is how many notices it leaves. */
    private void checkOrder(String label, String tenant, String project, int expectNotices, Runnable write) {
        NoticeStampOrderListener listener = new NoticeStampOrderListener();
        ExecuteListenerSeam.set(() -> listener);
        try {
            write.run();
        } finally {
            ExecuteListenerSeam.set(null);
        }
        assertThat(listener.sawBoth()).as(label + ": the listener saw a memory statement and a tuple statement: " + listener.statements()).isTrue();
        assertThat(listener.memoryBeforeTuples()).as(label + ": no memory statement after the first tuple statement: "
            + listener.statements()).isTrue();
        var notices = notices(tenant, project);
        assertThat(notices).as(label).hasSize(expectNotices);
        for (var n : notices) {
            assertThat(n.createdAt()).as(label + ": a notice is stamped no earlier than the write's last statement")
                .isAfterOrEqualTo(listener.lastMemoryEnd());
        }
    }

    @Test
    void anUpsertStampsItsNoticeAfterItsLastMemoryStatement() {
        String t = tenant();
        checkOrder("upsert", t, "threads", 1, () -> repo.upsert(t, "threads", title("o"), "c", "", null, null, null));
    }

    @Test
    void aReplaceStampsBothNoticesAfterItsLastMemoryStatement() {
        String t = tenant();
        String old = title("old");
        repo.upsert(t, "threads", old, "c", "", null, null, null);
        // the first put left its own notice; the replace adds two
        checkOrderAfter("replace", t, "threads", 3, 1,
            () -> repo.replaceMemory(t, "threads", title("new"), "c2", "", null, null, null, old));
    }

    @Test
    void aMergeStampsItsNoticesAfterItsLastMemoryStatement() {
        String t = tenant();
        long keep = repo.upsert(t, "threads", title("keep"), "c", "", null, null, null);
        long gone = repo.upsert(t, "threads", title("gone"), "c", "", null, null, null);
        checkOrderAfter("merge", t, "threads", 4, 2, () -> repo.mergeMemories(t, keep, List.of(gone), "merged"));
    }

    @Test
    void anImportBatchStampsItsNoticesAfterItsStatement() {
        String t = tenant();
        var ts = OffsetDateTime.now(ZoneOffset.UTC).minusDays(1);
        checkOrder("import batch", t, "threads", 2, () -> imports.importBatch(t, List.of(
            new dev.nexus.service.db.MemoryImports.ImportRow("threads", title("a"), "c", "", null, null, null, ts, 0, null),
            new dev.nexus.service.db.MemoryImports.ImportRow("threads", title("b"), "c", "", null, null, null, ts, 0, null))));
    }

    @Test
    void anExpireStampsItsDeleteNoticesAfterItsStatements() {
        String t = tenant();
        var old = OffsetDateTime.now(ZoneOffset.UTC).minusDays(30);
        imports.importRow(t, "threads", title("e"), "c", "", null, null, 1, old, 0, null);
        checkOrderAfter("expire", t, "threads", 2, 1, () -> repo.expire(t));
    }

    /** As {@link #checkOrder} for a write that follows {@code before} notices already posted: only the new ones are timed. */
    private void checkOrderAfter(String label, String tenant, String project, int total, int before, Runnable write) {
        NoticeStampOrderListener listener = new NoticeStampOrderListener();
        ExecuteListenerSeam.set(() -> listener);
        try {
            write.run();
        } finally {
            ExecuteListenerSeam.set(null);
        }
        assertThat(listener.sawBoth()).as(label + ": " + listener.statements()).isTrue();
        assertThat(listener.memoryBeforeTuples()).as(label + ": " + listener.statements()).isTrue();
        var notices = notices(tenant, project);
        assertThat(notices).as(label).hasSize(total);
        assertThat(notices.subList(before, total)).allSatisfy(n -> assertThat(n.createdAt())
            .as(label + ": stamped no earlier than the write's last statement").isAfterOrEqualTo(listener.lastMemoryEnd()));
    }

    @Test
    void aWriteToAnotherProjectRunsNoTupleStatement() {
        String t = tenant();
        NoticeStampOrderListener listener = new NoticeStampOrderListener();
        ExecuteListenerSeam.set(() -> listener);
        try {
            repo.upsert(t, "rdr-264", title("other"), "c", "", null, null, null);
        } finally {
            ExecuteListenerSeam.set(null);
        }

        assertThat(listener.memoryStatements()).as("the listener saw the write: " + listener.statements()).isGreaterThan(0);
        assertThat(listener.tupleStatements()).as(listener.statements().toString()).isZero();
    }
}
