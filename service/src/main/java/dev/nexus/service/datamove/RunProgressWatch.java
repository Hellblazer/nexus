// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;

/** One independent deadline per CALL. The coordinator's own polling cannot detect a hung worker. */
final class RunProgressWatch implements AutoCloseable {
    private static final Logger log = LoggerFactory.getLogger(RunProgressWatch.class);
    private final Thread thread;
    private boolean closed;
    private boolean aborting;

    RunProgressWatch(AdminConnection admin, CallConnection call, String label, DataMoveRuns.ActiveRun initial,
                     Duration interval, java.util.function.Consumer<CallConnection> cancel) {
        thread = Thread.ofVirtual().name("data-move-progress").start(() -> {
            var last = initial;
            try {
                while (true) {
                    Thread.sleep(interval);
                    try (var session = DataMoveOrphans.openSession(admin, "progress", 5, 2_000, 3_000)) {
                        var current = DataMoveRuns.activeRun(session.ctx(), label);
                        if (current == null || (last != null && (current.runId() != last.runId()
                                || (current.done() <= last.done() && current.total() <= last.total())))) {
                            break;
                        }
                        last = current;
                    }
                }
            } catch (InterruptedException done) {
                return;
            } catch (RuntimeException unreadable) {
                log.warn("event=data_move_progress_unreadable run={} cause={}", label,
                    FailureHandler.oneLine(unreadable.toString()));
            }
            synchronized (this) {
                if (closed) return;
                call.retire();
                log.warn("event=data_move_progress_cancel run={} interval={}", label, interval);
                Thread.startVirtualThread(() -> cancel.accept(call));
            }
            try {
                Thread.sleep(Duration.ofSeconds(3));
            } catch (InterruptedException done) {
                return;
            }
            synchronized (this) {
                if (closed) return;
                aborting = true;
            }
            call.abortStalled(admin);
        });
    }

    /** A late read must never cancel the next run on the same connection. */
    @Override
    public synchronized void close() {
        closed = true;
        if (!aborting) thread.interrupt();
    }
}
