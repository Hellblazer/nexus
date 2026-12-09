// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.BoardTopicLock;
import dev.nexus.service.db.MemoryImports.ImportRow;
import dev.nexus.service.db.MemoryNotices;
import dev.nexus.service.db.MemoryNotices.Change;
import dev.nexus.service.db.MemoryNotices.Op;
import dev.nexus.service.tuples.NoticeCapRegistry;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4), the cap path, with {@code max_live_rows} lowered to 3 through a registry built
 * from the shipped template. On the first refusal of a subspace the write stops posting to it, logs {@code
 * memory_notice_cap reason=cap} once and posts one reconcile notice (title and ts null); the write commits. A later write
 * at the cap replaces the reconcile row, so one is live; the reconcile row is not counted toward the cap; two writers at
 * the cap at once leave one; a lock the reconcile cannot take in two seconds fails the reconcile and never the write; and
 * {@code lock_timeout} is what it was before the post. Phase 1 review (bead nexus-mm7xj.7): the 2 s bound covers the main
 * notice inserts too (an expiry is {@code memory_notice_failed} and the write commits) and stays through the reconcile
 * insert, and two stopped projects take their reconcile locks in one order, whichever order the changes came in. A caller
 * that set its own {@code lock_timeout} (7 s, above the 2 s the post runs at) gets 7 s back whichever way the post ends:
 * a notice that went in, a reconcile that went in, a failed notice insert and a failed reconcile.
 */
class MemoryNoticesCapTest extends MemoryNoticeHarness {

    @Override
    protected TemplateRegistry registry() throws Exception {
        return NoticeCapRegistry.withNoticeCap(3);
    }

    private static final OffsetDateTime OLD = OffsetDateTime.now(ZoneOffset.UTC).minusDays(1);

    private static ImportRow row(String project, String title) {
        return new ImportRow(project, title, "c", "", null, null, null, OLD, 0, null);
    }

    private void fillToCap(String t) {
        for (int i = 0; i < 3; i++) {
            repo.upsert(t, "threads", title("fill"), "c", "", null, null, null);
        }
        assertThat(notices(t, "threads")).hasSize(3);
    }

    private List<Notice> reconciles(String t, String project) {
        return notices(t, project).stream().filter(n -> n.op().equals("reconcile")).toList();
    }

    @Test
    void theShippedTemplateStillReportsFiveThousandAndTheTestRegistryThree() throws Exception {
        TemplateRegistry shipped = TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L);

        assertThat(NoticeCapRegistry.noticeCapOf(shipped)).isEqualTo(5000L);
        assertThat(NoticeCapRegistry.noticeCapOf(registry)).isEqualTo(3L);
    }

    @Test
    void theNoticesBeforeTheFirstRefusalPostNoneAfterAndOneReconcileFollowsWithOneLogLine() {
        String t = tenant();
        List<ImportRow> rows = new ArrayList<>();
        for (int i = 0; i < 6; i++) {
            rows.add(row("threads", "cap-" + i));
        }

        int imported = imports.importBatch(t, rows);

        assertThat(imported).as("the write commits whole").isEqualTo(6);
        assertThat(repo.getAll(t, "threads")).hasSize(6);
        var n = notices(t, "threads");
        assertThat(n.stream().filter(x -> x.op().equals("upsert")).map(Notice::title))
            .as("the notices before the first refusal post, none after").containsExactlyInAnyOrder("cap-0", "cap-1", "cap-2");
        var reconcile = reconciles(t, "threads");
        assertThat(reconcile).hasSize(1);
        assertThat(reconcile.get(0).title()).isNull();
        assertThat(reconcile.get(0).ts()).isNull();
        var cap = logLines("memory_notice_cap");
        assertThat(cap).hasSize(1);
        assertThat(cap.get(0)).contains("tenant=" + t).contains("project=threads").contains("subspace=notice/memory/threads")
            .contains("reason=cap");
        assertThat(probe.signals).containsExactly(t + "|notice/memory/threads");
    }

    @Test
    void aSingleNoticeWriteAtTheCapCommitsWithAReconcileAndNoUpsert() {
        String t = tenant();
        fillToCap(t);
        String late = title("late");

        repo.upsert(t, "threads", late, "c", "", null, null, null);

        assertThat(repo.findByTitle(t, "threads", late)).isPresent();
        assertThat(noticesOf(t, "threads", late)).isEmpty();
        assertThat(reconciles(t, "threads")).hasSize(1);
        assertThat(logLines("memory_notice_cap")).hasSize(1);
        assertThat(logLines("memory_notice_failed")).isEmpty();
    }

    @Test
    void aLaterWriteAtTheCapReplacesTheReconcileRowSoOneIsLive() {
        String t = tenant();
        fillToCap(t);
        repo.upsert(t, "threads", title("first"), "c", "", null, null, null);
        var first = reconciles(t, "threads").get(0);

        repo.upsert(t, "threads", title("second"), "c", "", null, null, null);

        var live = reconciles(t, "threads");
        assertThat(live).as("exactly one reconcile row is live").hasSize(1);
        assertThat(live.get(0).id()).as("a new nonce, so a new id").isNotEqualTo(first.id());
        assertThat(live.get(0).createdAt()).isAfter(first.createdAt());
    }

    @Test
    void theLiveReconcileRowIsNotCountedTowardTheCap() {
        String t = tenant();
        fillToCap(t);
        repo.upsert(t, "threads", title("over"), "c", "", null, null, null);   // at the cap: a reconcile row now exists
        assertThat(reconciles(t, "threads")).hasSize(1);
        // one of the three real notices expires; two real notices and the reconcile row are live
        scope.withTenant(t, ctx -> ctx.update(TUPLES).set(TUPLES.EXPIRES_AT, OffsetDateTime.now(ZoneOffset.UTC).minusSeconds(1))
            .where(TUPLES.ID.eq(ctx.select(TUPLES.ID).from(TUPLES).where(TUPLES.TENANT_ID.eq(t))
                .and(TUPLES.SUBSPACE.eq("notice/memory/threads")).orderBy(TUPLES.CREATED_AT).limit(1).fetchOne(TUPLES.ID)))
            .execute());
        String fits = title("fits");

        repo.upsert(t, "threads", fits, "c", "", null, null, null);

        assertThat(noticesOf(t, "threads", fits)).as("two live notices plus the reconcile row is under a cap of 3").hasSize(1);
    }

    @Test
    void twoWritersAtTheCapAtOnceLeaveExactlyOneLiveReconcileRow() throws Exception {
        String t = tenant();
        fillToCap(t);
        CyclicBarrier both = new CyclicBarrier(2);
        probe.afterCap = subspace -> {
            try {
                both.await(30, TimeUnit.SECONDS);
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        };
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<Long> a = pool.submit(() -> repo.upsert(t, "threads", title("wa"), "c", "", null, null, null));
            Future<Long> b = pool.submit(() -> repo.upsert(t, "threads", title("wb"), "c", "", null, null, null));
            a.get(60, TimeUnit.SECONDS);
            b.get(60, TimeUnit.SECONDS);
        } finally {
            pool.shutdownNow();
        }

        assertThat(reconciles(t, "threads")).as("exactly one live reconcile row after two concurrent writers").hasSize(1);
        assertThat(logLines("memory_notice_failed")).isEmpty();
    }

    @Test
    void aReconcileLockHeldPastTwoSecondsFailsTheReconcileAndNotTheWrite() throws Exception {
        String t = tenant();
        fillToCap(t);
        CountDownLatch held = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        Thread holder = new Thread(() -> scope.withTenant(t, ctx -> {
            BoardTopicLock.lock(ctx, t, MemoryNotices.reconcileLockKey("notice/memory/threads"));
            held.countDown();
            try {
                release.await(60, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            return null;
        }));
        holder.start();
        assertThat(held.await(30, TimeUnit.SECONDS)).isTrue();
        String late = title("blocked");
        long started = System.nanoTime();
        try {
            repo.upsert(t, "threads", late, "c", "", null, null, null);
        } finally {
            release.countDown();
            holder.join(30_000);
        }

        long waitedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        assertThat(waitedMs).as("it waited out the 2 s lock_timeout").isBetween(1_500L, 20_000L);
        assertThat(repo.findByTitle(t, "threads", late)).as("the write committed").isPresent();
        assertThat(reconciles(t, "threads")).as("no reconcile was posted").isEmpty();
        var failed = logLines("memory_notice_failed");
        assertThat(failed).hasSize(1);
        assertThat(failed.get(0)).contains("op=reconcile").contains("project=threads");
    }

    @Test
    void lockTimeoutAfterPostIsWhatItWasBeforeIt() {
        String t = tenant();
        fillToCap(t);

        scope.withTenant(t, ctx -> {
            String before = lockTimeout(ctx);
            Set<String> posted = notices.post(ctx, t, List.of(
                new Change("threads", title("lt"), Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC))));
            assertThat(posted).as("the reconcile notice went in").containsExactly("notice/memory/threads");
            assertThat(lockTimeout(ctx)).as("SET LOCAL does not outlive the post, though RELEASE SAVEPOINT keeps it")
                .isEqualTo(before);
            return null;
        });
    }

    @Test
    void aMainNoticeInsertThatCannotGetItsLockInTwoSecondsFailsTheNoticeAndNotTheWrite() throws Exception {
        String t = tenant();
        String key = "main-insert-block-" + t;
        CountDownLatch held = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        Thread holder = new Thread(() -> scope.withTenant(t, ctx -> {
            BoardTopicLock.lock(ctx, t, key);
            held.countDown();
            try {
                release.await(8, TimeUnit.SECONDS);   // a bounded insert gives up at 2 s; an unbounded one waits for this
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            return null;
        }));
        holder.start();
        assertThat(held.await(30, TimeUnit.SECONDS)).isTrue();
        probe.before = (ctx, change) -> BoardTopicLock.lock(ctx, t, key);   // the insert's own wait, standing in for a lock it meets
        String late = title("main-blocked");
        long started = System.nanoTime();
        try {
            repo.upsert(t, "threads", late, "c", "", null, null, null);
        } finally {
            release.countDown();
            holder.join(30_000);
        }

        long waitedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        assertThat(waitedMs).as("it gave up at the 2 s lock_timeout, not when the holder let go").isBetween(1_500L, 5_000L);
        assertThat(repo.findByTitle(t, "threads", late)).as("the write committed").isPresent();
        assertThat(noticesOf(t, "threads", late)).as("its notice did not").isEmpty();
        var failed = logLines("memory_notice_failed");
        assertThat(failed).hasSize(1);
        assertThat(failed.get(0)).contains("op=upsert").contains("project=threads");
    }

    @Test
    void theTwoSecondBoundHoldsThroughTheMainAndTheReconcileInsertAndIsRestoredAfter() {
        String t = tenant();
        fillToCap(t);
        List<String> seen = new ArrayList<>();
        probe.before = (ctx, change) -> seen.add(change.op() + "=" + lockTimeout(ctx));

        scope.withTenant(t, ctx -> {
            String before = lockTimeout(ctx);
            Set<String> posted = notices.post(ctx, t, List.of(
                new Change("threads", title("bound"), Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC))));
            assertThat(posted).containsExactly("notice/memory/threads");
            assertThat(lockTimeout(ctx)).as("what it was before the post").isEqualTo(before);
            return null;
        });

        assertThat(seen).as("the upsert insert (refused at the cap) and the reconcile insert both ran under 2 s")
            .containsExactly("UPSERT=2s", "RECONCILE=2s");
    }

    @Test
    void twoStoppedProjectsTakeTheirReconcileLocksInOneOrderWhateverOrderTheChangesCameIn() {
        String t = tenant();
        fillToCap(t);
        for (int i = 0; i < 3; i++) {
            repo.upsert(t, "asks", title("fill-asks"), "c", "", null, null, null);
        }
        probe.reset();

        scope.withTenant(t, ctx -> {
            notices.post(ctx, t, List.of(
                new Change("threads", title("o1"), Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC)),
                new Change("asks", title("o2"), Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC))));
            return null;
        });

        assertThat(probe.attempts.stream().filter(c -> c.op() == Op.RECONCILE).map(Change::project).toList())
            .as("sorted by project, so two writers lock in one order").containsExactly("asks", "threads");
    }

    /** The caller's own {@code lock_timeout} (7 s), set before the post, and what is left of it after the post returns. */
    private String lockTimeoutAfterPostUnderACallersSevenSeconds(String t, Set<String> expectedPosted) {
        return scope.withTenant(t, ctx -> {
            ctx.select(DSL.function("set_config", String.class, DSL.inline("lock_timeout"), DSL.inline("7s"), DSL.inline(true))).fetch();   // SET LOCAL, typed
            assertThat(lockTimeout(ctx)).as("the caller's own setting, before the post").isEqualTo("7s");
            Set<String> posted = notices.post(ctx, t, List.of(
                new Change("threads", title("own"), Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC))));
            assertThat(posted).isEqualTo(expectedPosted);
            return lockTimeout(ctx);
        });
    }

    @Test
    void aCallersOwnLockTimeoutIsBackAfterAPostThatPostedItsNotice() {
        String t = tenant();

        String after = lockTimeoutAfterPostUnderACallersSevenSeconds(t, Set.of("notice/memory/threads"));

        assertThat(after).as("7 s, not the 2 s the post ran at and not the server default").isEqualTo("7s");
        assertThat(logLines("memory_notice_failed")).isEmpty();
    }

    @Test
    void aCallersOwnLockTimeoutIsBackAfterAPostThatReachedTheCapAndPostedAReconcile() {
        String t = tenant();
        fillToCap(t);

        String after = lockTimeoutAfterPostUnderACallersSevenSeconds(t, Set.of("notice/memory/threads"));

        assertThat(after).isEqualTo("7s");
        assertThat(logLines("memory_notice_cap")).as("the post did reach the cap").hasSize(1);
        assertThat(reconciles(t, "threads")).as("and posted the reconcile").hasSize(1);
    }

    @Test
    void aCallersOwnLockTimeoutIsBackAfterAPostWhoseNoticeInsertFailed() {
        String t = tenant();
        probe.before = (ctx, change) -> ctx.select(DSL.val(1).div(DSL.val(0))).fetch();   // a database error inside the savepoint

        String after = lockTimeoutAfterPostUnderACallersSevenSeconds(t, Set.of());

        assertThat(after).isEqualTo("7s");
        assertThat(logLines("memory_notice_failed")).as("the notice failed, the post returned").hasSize(1);
    }

    @Test
    void aCallersOwnLockTimeoutIsBackAfterAPostWhoseReconcileInsertFailed() {
        String t = tenant();
        fillToCap(t);
        probe.before = (ctx, change) -> {
            if (change.op() == Op.RECONCILE) {
                ctx.select(DSL.val(1).div(DSL.val(0))).fetch();
            }
        };

        String after = lockTimeoutAfterPostUnderACallersSevenSeconds(t, Set.of());

        assertThat(after).as("the failed reconcile rolled back its own savepoint, not the setting").isEqualTo("7s");
        assertThat(logLines("memory_notice_cap")).hasSize(1);
        var failed = logLines("memory_notice_failed");
        assertThat(failed).hasSize(1);
        assertThat(failed.get(0)).contains("op=reconcile");
    }
}
