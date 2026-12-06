// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.MemoryNotices;
import dev.nexus.service.db.MemoryNotices.Change;
import dev.nexus.service.db.MemoryNotices.Op;
import dev.nexus.service.db.MemoryRepository;
import dev.nexus.service.db.SchemaViolationException;
import dev.nexus.service.db.TooLargeException;
import dev.nexus.service.db.UnknownSubspaceException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4), the poster: a write to {@code threads} or {@code asks} posts its notice in its
 * own transaction, the notice carries the title, the op and the stored row timestamp, a write to another project
 * posts nothing, a rolled-back write leaves no notice, and a notice that cannot be posted never refuses the write.
 * The write path exercised here is {@code upsert}; the other paths are {@code MemoryNoticesWritePathTest}'s.
 */
class MemoryNoticesPostTest extends MemoryNoticeHarness {

    @Test
    void anUpsertToThreadsPostsOneUpsertNoticeWithTheTitleAndTheStoredTimestamp() {
        String t = tenant();
        String title = title("put");

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        var notices = notices(t, "threads");
        assertThat(notices).hasSize(1);
        var n = notices.get(0);
        assertThat(n.project()).isEqualTo("threads");
        assertThat(n.op()).isEqualTo("upsert");
        assertThat(n.title()).isEqualTo(title);
        assertThat(n.ts()).as("ts is the stored column at full precision").isEqualTo(rowTs(t, "threads", title));
        assertThat(n.ts()).matches("\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\d\\.\\d{6}Z");
        assertThat(n.body().has("title_omitted")).isFalse();
        assertThat(notices(t, "asks")).as("the other subspace is untouched").isEmpty();
    }

    @Test
    void anUpsertToAsksPostsToTheAsksSubspace() {
        String t = tenant();
        String title = title("ask");

        repo.upsert(t, "asks", title, "body", "", null, null, null);

        assertThat(noticesOf(t, "asks", title)).hasSize(1);
        assertThat(notices(t, "threads")).isEmpty();
    }

    @Test
    void aWriteToAnotherProjectPostsNothingAndRunsNoTupleStatement() {
        String t = tenant();

        repo.upsert(t, "rdr-264", title("other"), "body", "", null, null, null);

        assertThat(notices(t, "threads")).isEmpty();
        assertThat(notices(t, "asks")).isEmpty();
        assertThat(probe.attempts).as("no notice insert was attempted").isEmpty();
        assertThat(probe.signals).as("nothing was signalled").isEmpty();
    }

    @Test
    void aWriteRolledBackAfterItsNoticeLeavesNoNotice() {
        String t = tenant();
        String title = title("rolled");

        assertThatThrownBy(() -> scope.withTenant(t, ctx -> {
            Set<String> posted = notices.post(ctx, t, List.of(
                new Change("threads", title, Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC))));
            assertThat(posted).containsExactly("notice/memory/threads");
            throw new IllegalStateException("the write fails after its notice");
        })).isInstanceOf(IllegalStateException.class);

        assertThat(notices(t, "threads")).isEmpty();
    }

    @Test
    void aTitleTooLongForTheNoticeBodyPostsNullTitleAndTitleOmitted() {
        String t = tenant();
        String title = "x".repeat(4200);

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        var notices = notices(t, "threads");
        assertThat(notices).hasSize(1);
        assertThat(notices.get(0).title()).isNull();
        assertThat(notices.get(0).titleOmitted()).isTrue();
        assertThat(notices.get(0).op()).isEqualTo("upsert");
    }

    @Test
    void aTitleWithQuotesAndNonAsciiRoundTripsThroughTheBody() {
        String t = tenant();
        String title = "say \"hi\" \\ caf\u00e9 \u4e16\u754c";

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        assertThat(noticesOf(t, "threads", title)).hasSize(1);
    }

    // ── a notice that cannot be posted never refuses the write ────────────────

    private void assertWriteCommittedWithNoNotice(String t, String title, String reasonFragment) {
        assertThat(repo.findByTitle(t, "threads", title)).as("the write committed").isPresent();
        assertThat(notices(t, "threads")).as("no notice").isEmpty();
        List<String> lines = logLines("memory_notice_failed");
        assertThat(lines).as("exactly one memory_notice_failed line").hasSize(1);
        assertThat(lines.get(0)).contains("tenant=" + t).contains("project=threads").contains("op=upsert")
            .contains("reason=").contains(reasonFragment);
    }

    @Test
    void aTooLargeNoticeLeavesTheWriteCommittedAndLogsOnce() {
        String t = tenant();
        String title = title("toolarge");
        probe.before = (ctx, c) -> { throw new TooLargeException("body", 5000, 4096); };

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        assertWriteCommittedWithNoNotice(t, title, "TooLarge");
    }

    @Test
    void aSchemaViolationLeavesTheWriteCommittedAndLogsOnce() {
        String t = tenant();
        String title = title("schema");
        probe.before = (ctx, c) -> { throw new SchemaViolationException("op", "not allowed"); };

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        assertWriteCommittedWithNoNotice(t, title, "SchemaViolation");
    }

    @Test
    void anUnknownSubspaceLeavesTheWriteCommittedAndLogsOnce() {
        String t = tenant();
        String title = title("unknown");
        probe.before = (ctx, c) -> { throw new UnknownSubspaceException("notice/memory/threads"); };

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        assertWriteCommittedWithNoNotice(t, title, "UnknownSubspace");
    }

    @Test
    void aDatabaseErrorInsideTheSavepointLeavesTheWriteCommittedAndLogsOnce() {
        String t = tenant();
        String title = title("dberror");
        // A statement the server refuses aborts the transaction unless the savepoint is rolled back first.
        probe.before = (ctx, c) -> ctx.select(DSL.val(1).div(DSL.val(0))).fetch();

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        assertWriteCommittedWithNoNotice(t, title, "division by zero");
    }

    @Test
    void aProgrammingErrorInTheProbeIsNotCaughtAndRollsTheWriteBack() {
        String t = tenant();
        String title = title("npe");
        probe.before = (ctx, c) -> { throw new NullPointerException("bug"); };

        assertThatThrownBy(() -> repo.upsert(t, "threads", title, "body", "", null, null, null))
            .isInstanceOf(NullPointerException.class);

        assertThat(repo.findByTitle(t, "threads", title)).as("the write rolled back with it").isEmpty();
        assertThat(logLines("memory_notice_failed")).isEmpty();
    }

    // ── no tuple engine, and the signal ───────────────────────────────────────

    @Test
    void withNoTupleEngineTheWriteCommitsAndNothingIsPosted() {
        String t = tenant();
        String title = title("noengine");
        var bare = new MemoryRepository(scope, MemoryNotices.none());

        bare.upsert(t, "threads", title, "body", "", null, null, null);

        assertThat(bare.findByTitle(t, "threads", title)).isPresent();
        assertThat(notices(t, "threads")).isEmpty();
    }

    @Test
    void theSubspaceIsSignalledOnceAfterTheCommit() {
        String t = tenant();
        String title = title("signal");
        int[] seenAtSignal = {-1};
        probe.onSignal = (tenant, subspace) -> seenAtSignal[0] = notices(t, "threads").size();

        repo.upsert(t, "threads", title, "body", "", null, null, null);

        assertThat(probe.signals).containsExactly(t + "|notice/memory/threads");
        assertThat(seenAtSignal[0]).as("the notice was committed (visible to another connection) when the wake went out")
            .isEqualTo(1);
    }

    @Test
    void aFailedNoticeIsNotSignalled() {
        String t = tenant();
        probe.before = (ctx, c) -> { throw new TooLargeException("body", 5000, 4096); };

        repo.upsert(t, "threads", title("nosignal"), "body", "", null, null, null);

        assertThat(probe.signals).isEmpty();
    }
}
