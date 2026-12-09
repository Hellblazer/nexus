// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.AdminDdlSession;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.Objects;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34): the rename readiness as the engine reads it AT BOOT, beside {@link Gate3Latch#readAtBoot}, before the listener
 * binds. After a restart of a latched install the boot floor stayed closed ({@code readiness_unreadable}) until the completion check's first full
 * sample finished, 36 s on a restored copy of a real catalog and bounded only by that sample's coverage scan, because the readiness is the last thing
 * the sample reads and the floor answers closed while there is no sample. The readiness itself is two small reads (the {@code nexus.data_moves} rows,
 * and which P3.5b changesets {@code databasechangelog} records), so this reads just those, once, and hands the answer to
 * {@link CompletionBootWork#atBoot}, which seeds its monotone "readiness was NONE" flag from it when gate 3 has latched.
 *
 * <p><b>One attempt, never a retry and never an exit</b> (unlike the latch read, which must answer or fail the boot): a read that fails, times out
 * ({@value #BOUND_MS} ms for each statement, and a socket bound of its own) or finds anything missing answers {@link #UNKNOWN}, and the floor then
 * behaves as it did before this class: closed until the first sample reads the readiness. It reads only, so it adds no WAL and takes no lock a
 * migration holds.
 *
 * @param missing what the one-row rename still waits for on the boot read; {@link RenameReadiness.Missing#NONE} is the only answer that seeds anything
 */
public record BootReadiness(RenameReadiness.Missing missing) {

    private static final Logger log = LoggerFactory.getLogger(BootReadiness.class);

    /** Each statement's {@code lock_timeout} and {@code statement_timeout}, in milliseconds as the GUC text. */
    static final String BOUND_MS = "2000";

    /** The connection's socket bound, in seconds: far over {@link #BOUND_MS}, so only a dead server reaches it. */
    static final int SOCKET_TIMEOUT_SECONDS = 10;

    /** Nothing was read, or the read failed: the floor waits for the first sample. */
    public static final BootReadiness UNKNOWN = new BootReadiness(RenameReadiness.Missing.READINESS_UNREADABLE);

    public BootReadiness {
        Objects.requireNonNull(missing, "missing");
    }

    /** The one-row rename and the floor's readiness conditions all hold (the id readers included, as the read was given them). */
    public boolean ready() {
        return missing == RenameReadiness.Missing.NONE;
    }

    /** A boot read that answered {@code missing}: a test, or a caller that read it another way. */
    public static BootReadiness of(RenameReadiness.Missing missing) {
        return new BootReadiness(missing);
    }

    /** One read of the readiness, thrown from when it cannot be read. */
    @FunctionalInterface
    public interface Source {
        RenameReadiness.Missing read();
    }

    /**
     * The production read: only on a latched install ({@code latch} says), which is the only one the answer can seed, and then one attempt on a short
     * read-only admin session. Never throws.
     */
    public static BootReadiness readAtBoot(AdminConnection admin, Gate3Latch latch) {
        return readAtBoot(admin, latch, P35bChangesets.resource(), P41RestartChangesets.resource());
    }

    /** {@link #readAtBoot(AdminConnection, Gate3Latch)} with the changeset lists supplied (a test passes ids its database records as applied). */
    static BootReadiness readAtBoot(AdminConnection admin, Gate3Latch latch, java.util.function.Supplier<java.util.Set<String>> p35b,
                                    java.util.function.Supplier<java.util.Set<String>> p41) {
        Objects.requireNonNull(admin, "admin");
        if (!Objects.requireNonNull(latch, "latch").latched()) {
            return UNKNOWN;
        }
        return readOnce(() -> {
            try (AdminDdlSession s = openSession(admin)) {
                return CompletionCheck.readReadiness(s.ctx(), p35b, p41, dev.nexus.service.vectors.IdReaders.present());
            }
        });
    }

    /** Test seam: called with every session {@link #openSession} returns, so a test can prove the production read opens its session through it. Null in production. */
    static volatile java.util.function.Consumer<AdminDdlSession> openedForTests;

    /** The boot read's session: read-only at the server, with every statement bound by {@link #BOUND_MS}. Package-private so a test can try to write on it. */
    static AdminDdlSession openSession(AdminConnection admin) {
        AdminDdlSession s = AdminDdlSession.open(admin, new AdminDdlSession.Settings("nexus-rdr229-readiness-boot", 0L,
            "rdr229 readiness boot read", "nexus", "data_moves", "none"), false, SOCKET_TIMEOUT_SECONDS);
        try {
            s.setSession("default_transaction_read_only", "on");
            s.setSession("lock_timeout", BOUND_MS);
            s.setSession("statement_timeout", BOUND_MS);
            var hook = openedForTests;
            if (hook != null) {
                hook.accept(s);
            }
            return s;
        } catch (RuntimeException e) {
            s.close();
            throw e;
        }
    }

    /** {@link #readAtBoot} over a given source: the one attempt and the log, so a test drives both without a database. */
    static BootReadiness readOnce(Source source) {
        long started = System.nanoTime();
        try {
            BootReadiness r = new BootReadiness(source.read());
            log.info("event=rdr229_boot_readiness_read missing={} elapsed_ms={}", r.missing(), (System.nanoTime() - started) / 1_000_000L);
            return r;
        } catch (VirtualMachineError e) {
            throw e;
        } catch (Throwable t) {   // never an exit: the floor waits for the first sample as it did before
            log.warn("event=rdr229_boot_readiness_read_failed cause=\"{}\"", FailureHandler.oneLine(t.toString()));
            return UNKNOWN;
        }
    }
}
