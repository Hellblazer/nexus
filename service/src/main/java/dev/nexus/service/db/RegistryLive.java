// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.jooq.nexus.tables.CatalogCollections;
import org.jooq.Condition;
import org.jooq.Configuration;
import org.jooq.ConnectionProvider;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.RenderContext;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.CustomCondition;
import org.jooq.impl.DSL;
import org.jooq.impl.DataSourceConnectionProvider;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.Collections;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.BooleanSupplier;
import java.util.function.Supplier;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2): the one definition of a live registry row, in the form the database the statement runs against can run.
 *
 * <p>A registry row is live when it names no successor. Before gate 3 has latched, the registry CHECK that makes {@code superseded_by_id IS NULL}
 * exactly {@code superseded_by = ''} may be absent or {@code NOT VALID}, so a tombstone whose id the stamp has not reached (superseded_by set,
 * superseded_by_id NULL) reads live by the id alone; the workers that run whatever the boot floor says (the re-embed runner, the ghost sweep, the
 * registry's cache-miss reads) keep the two-column form there. P4.1 drops {@code superseded_by} after the latch (design draft R-1), so once the column
 * is gone the id form is the only one that can run.
 *
 * <p>The id-only form applies when {@code superseded_by} is absent, OR when the gate 3 latch row is present AND the CHECK
 * {@value #SUPERSEDED_BY_CHECK} is VALID (the completion check's own rule, linda 2026-12-06: it refuses to latch while the CHECK is missing or not
 * valid, and a validated CHECK makes the one column exact). The signal is read from the database, never bound by the process: a dozen static
 * readers build jOOQ statements with no connection in hand, so the conditions here ({@link #of}) are rendered lazily and pick their form when the
 * statement renders, from the {@link Configuration} it renders against.
 *
 * <p>This replaces the design draft's {@code RegistryShape}, a value read once at boot. The column drop itself IS a boot event (step 5 is a Liquibase changeset, which
 * runs before the server binds and behind the singleton lock), so a {@code NO_COLUMN} answer is never invalidated. What changes while the engine serves is the gate 3
 * latch ({@code CompletionBootWork.onMoveCompleted}), which {@code readIdOnly} needs, so the cache re-reads until it has seen the latch and one class decides both
 * questions. The writers' per-call re-read of a "not yet" answer buys nothing in production; it is kept for the tests that drop the column under a live engine and as
 * defence against a manual drop.
 *
 * <p>The answer is cached per database, and monotone for that database: the latch never unsets and the dropped column never returns. It is read again
 * at most once a second, and every read also says which database it was (the server's start time and the database's OID); a later read that finds
 * another database under the same key (a container that took the port of one that is gone) discards the old answer, so nothing is inherited. A
 * connection from a backend not met before at its URL reads at once, without waiting out the second. A writer's question ({@link #writeIdOnly}) is read
 * again whatever its age while the answer is "not yet", and answered from the cache once the column is gone. The cache key is the {@link DataSource} when the
 * configuration is over one (no connection is taken to find it), and the JDBC URL of the connection the configuration holds otherwise (a transaction's
 * own connection, which the read then shares). One thread reads at a time; the others take the last answer rather than wait for a second pooled
 * connection while holding their own (the first read of a database waits up to {@value #COLD_WAIT_MS} ms for it). A configuration with no
 * connection (a statement rendered for its text) gets the two-column form.
 *
 * <p>Both forms carry no bind value ({@code ''} is inlined), so a statement that renders under one form and binds under the other (a latch that lands
 * between the two passes) still binds correctly.
 *
 * <p>One definition (stage B merge): the completion check's own evaluation, which holds a table census, decides through {@link #rule}; no other
 * class decides it. {@code RegistryLiveSingleDefinitionScanTest} fails on a hand-written live predicate elsewhere.
 */
public final class RegistryLive {

    private static final Logger log = LoggerFactory.getLogger(RegistryLive.class);

    /** The CHECK that makes {@code superseded_by_id IS NULL} exactly {@code superseded_by = ''}. */
    public static final String SUPERSEDED_BY_CHECK = CompletionCheck.SUPERSEDED_BY_CHECK;

    static final long COLD_WAIT_MS = 5_000L;
    private static final long RECHECK_NANOS = TimeUnit.SECONDS.toNanos(1);

    /** What a database can run, weakest first; each step is permanent. */
    enum Form {
        /** {@code superseded_by} is read beside the id. */
        TWO_COLUMN,
        /** The latch row is there and the CHECK is valid: the id alone is exact, the column is still there (P4.1 has not run). */
        ID_ONLY,
        /** {@code superseded_by} is gone. */
        NO_COLUMN
    }

    /** One database's answer. */
    private static final class State {
        final ReentrantLock lock = new ReentrantLock();
        volatile Form form = Form.TWO_COLUMN;
        /** Which database the answer is about ({@link #IDENTITY}); a different one on a later read discards the answer. */
        volatile String identity;
        /** A read has completed (true or false). */
        volatile boolean read;
        volatile long checkedAt;
        /** Backend processes seen on this URL: a connection from one not seen is a fresh session, possibly of a database that replaced the old one. */
        final Set<Integer> backends = ConcurrentHashMap.newKeySet();
    }

    /** What one read of a database found: who it is and what it can run. */
    private record Reading(String identity, Form form) { }

    private static final Map<DataSource, State> BY_DATA_SOURCE = Collections.synchronizedMap(new WeakHashMap<>());
    private static final Map<String, State> BY_URL = new ConcurrentHashMap<>();

    private static final Table<?> PG_CLASS = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
    private static final Table<?> PG_NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
    private static final Table<?> PG_ATTRIBUTE = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
    private static final Table<?> PG_CONSTRAINT = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("k");

    private RegistryLive() {
    }

    /** Whether registry liveness is read by {@code superseded_by_id} alone on the database {@code ctx} runs against (cached; see the class comment). */
    public static boolean readIdOnly(DSLContext ctx) {
        return readIdOnly(ctx.configuration());
    }

    /** As {@link #readIdOnly(DSLContext)}, over a configuration. */
    public static boolean readIdOnly(Configuration configuration) {
        return form(configuration, false) != Form.TWO_COLUMN;
    }

    /**
     * Whether a registry writer may write {@code superseded_by_id} alone: the {@code superseded_by} column is gone, and nothing else. Not
     * {@link #readIdOnly(DSLContext)}: with the latch row and a VALID CHECK reads go by the id alone, but the column is still there and the CHECK
     * {@value #SUPERSEDED_BY_CHECK} ties it to the id both ways, so writers keep writing both columns until the column drops. A writer that stopped
     * earlier would leave a new tombstone with its name set and its id NULL, read as live by the id; and with the CHECK gone by hand the same
     * writer would leave readers on a name nobody maintains. The same cached read answers both, but a writer asks again whatever the age of a cached "not yet", so a write
     * after the drop does not set a column that is not there. It is asked, not guaranteed: while another thread holds the read (or after a failed read) the writer gets
     * the last answer, for up to one read. That can only be the older form, which fails loud (42703, the transaction aborts) and never writes a wrong shape, because
     * the answer is monotone and the CHECK ties the two columns until the drop.
     */
    public static boolean writeIdOnly(DSLContext ctx) {
        return form(ctx.configuration(), true) == Form.NO_COLUMN;
    }

    private static Form form(Configuration configuration, boolean fresh) {
        ConnectionProvider provider = configuration.connectionProvider();
        if (provider instanceof DataSourceConnectionProvider dataSourceProvider && dataSourceProvider.dataSource() != null) {
            State state = BY_DATA_SOURCE.computeIfAbsent(dataSourceProvider.dataSource(), k -> new State());
            return refresh(state, () -> {
                Connection own = provider.acquire();
                try {
                    return reading(DSL.using(own, SQLDialect.POSTGRES));
                } finally {
                    provider.release(own);
                }
            }, fresh, false);
        }
        Connection held;
        try {
            held = provider.acquire();
        } catch (RuntimeException e) {   // no connection (a statement rendered for its text)
            return Form.TWO_COLUMN;
        }
        try {
            State state = BY_URL.computeIfAbsent(held.getMetaData().getURL(), k -> new State());
            return refresh(state, () -> reading(DSL.using(held, SQLDialect.POSTGRES)), fresh, unseenBackend(state, held));
        } catch (SQLException | RuntimeException e) {
            return Form.TWO_COLUMN;
        } finally {
            try {
                provider.release(held);
            } catch (RuntimeException ignored) {
                // the provider owns the connection's life
            }
        }
    }

    /**
     * Whether {@code held} is a session on a backend this URL's answer has not met: a database dropped and re-created at the same URL (a container
     * that took the port of one that is gone) answers its first connection from a new backend, and that read must not wait out the second the last answer
     * lives for. The backend id is the driver's own, no statement. A connection that does not say (a wrapper) never triggers it.
     */
    private static boolean unseenBackend(State state, Connection held) {
        try {
            int pid = held.unwrap(org.postgresql.PGConnection.class).getBackendPID();
            if (state.backends.size() > 256) {
                state.backends.clear();   // bounded: a pool's backends are far fewer, and a clear costs one re-read
            }
            return state.backends.add(pid);
        } catch (SQLException | RuntimeException | LinkageError e) {
            return false;
        }
    }

    private static Form refresh(State state, Supplier<Reading> reader, boolean fresh, boolean newBackend) {
        boolean recent = state.read && System.nanoTime() - state.checkedAt < RECHECK_NANOS;
        if (recent && !fresh && !newBackend) {
            return state.form;
        }
        if (recent && fresh && state.form == Form.NO_COLUMN && !newBackend) {
            return state.form;
        }
        boolean locked;
        try {
            locked = state.read ? state.lock.tryLock() : state.lock.tryLock(COLD_WAIT_MS, TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return state.form;
        }
        if (!locked) {
            return state.form;
        }
        try {
            try {
                Reading value = reader.get();
                state.read = true;
                state.checkedAt = System.nanoTime();
                if (state.identity != null && !state.identity.equals(value.identity())) {
                    // another database under this key: nothing of the old answer applies (a monotone answer is monotone per database)
                    log.info("event=registry_live_database_replaced old={} new={}", state.identity, value.identity());
                    state.form = value.form();
                } else if (value.form().compareTo(state.form) > 0) {   // monotone: neither the latch nor the dropped column comes back
                    state.form = value.form();
                }
                state.identity = value.identity();
                return state.form;
            } catch (RuntimeException e) {
                state.checkedAt = System.nanoTime();
                log.warn("event=registry_live_read_failed cause=\"{}\"", e.toString());
                return state.form;
            }
        } finally {
            state.lock.unlock();
        }
    }

    /** The database's identity: the server's start time and this database's OID (readable by every role; {@code pg_control_system()} is not), one statement. */
    private static String identity(DSLContext ctx) {
        Field<String> databaseOid = DSL.field(DSL.select(DSL.field(DSL.name("oid")).cast(String.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_database")))
            .where(DSL.field(DSL.name("datname"), String.class).eq(DSL.function("current_database", String.class))));
        // A role whose EXECUTE on pg_postmaster_start_time() is revoked (a hardened cluster) must not fail this statement: it runs inside the
        // caller's own transaction on a held connection, and a failed statement aborts it. The ACL is checked when the statement starts, whatever
        // branch of an expression is taken, so the privilege is asked first, by a statement that cannot fail, and the start time left out when
        // the role cannot run the function (the database's OID still tells a database dropped and re-created at the same URL from the old one).
        boolean mayReadStart = Boolean.TRUE.equals(ctx.select(DSL.function("has_function_privilege", Boolean.class, DSL.inline("pg_catalog.pg_postmaster_start_time()"),
            DSL.inline("EXECUTE"))).fetchOne(0, Boolean.class));
        if (!mayReadStart) {
            return ctx.select(DSL.concat(databaseOid, DSL.inline(":"))).fetchOne(0, String.class);
        }
        Field<String> serverStart = DSL.function(DSL.name("pg_catalog", "pg_postmaster_start_time"), java.time.OffsetDateTime.class).cast(String.class);
        return ctx.select(DSL.concat(databaseOid, DSL.inline(":"), serverStart)).fetchOne(0, String.class);
    }

    /**
     * What the database is and what it can run now: the registry table's {@code superseded_by} column is gone, or the gate 3 latch row exists and
     * {@value #SUPERSEDED_BY_CHECK} is VALID. No registry table at all is the two-column form. Never fails the transaction it runs inside: the
     * catalog reads cannot, and the latch table is read only when it exists and the session may read it.
     */
    private static Reading reading(DSLContext ctx) {
        return new Reading(identity(ctx), read(ctx));
    }

    /** {@link #reading} without the identity (the form alone), for a caller that asks the rule only. */
    static Form read(DSLContext ctx) {
        Field<Object> classOid = DSL.field(DSL.name("c", "oid"));
        Field<Object> namespaceOid = DSL.field(DSL.name("n", "oid"));
        Field<Object> relnamespace = DSL.field(DSL.name("c", "relnamespace"));
        Condition inRegistry = DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus")
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq("catalog_collections"));
        var registryPresent = DSL.selectOne().from(PG_CLASS).join(PG_NAMESPACE).on(namespaceOid.eq(relnamespace)).where(inRegistry);
        var columnPresent = DSL.selectOne().from(PG_ATTRIBUTE).join(PG_CLASS).on(classOid.eq(DSL.field(DSL.name("a", "attrelid"))))
            .join(PG_NAMESPACE).on(namespaceOid.eq(relnamespace)).where(inRegistry)
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq("superseded_by"))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse());
        var checkValid = DSL.selectOne().from(PG_CONSTRAINT).join(PG_CLASS).on(classOid.eq(DSL.field(DSL.name("k", "conrelid"))))
            .join(PG_NAMESPACE).on(namespaceOid.eq(relnamespace)).where(inRegistry)
            .and(DSL.field(DSL.name("k", "conname"), String.class).eq(SUPERSEDED_BY_CHECK))
            .and(DSL.field(DSL.name("k", "convalidated"), Boolean.class).isTrue());
        var row = ctx.select(DSL.field(DSL.exists(registryPresent)), DSL.field(DSL.exists(columnPresent)), DSL.field(DSL.exists(checkValid)))
            .fetchOne();
        return rule(Boolean.TRUE.equals(row.value1()), Boolean.TRUE.equals(row.value2()), Boolean.TRUE.equals(row.value3()), () -> latchRowPresent(ctx));
    }

    /**
     * The rule itself, the one place it is written: no registry table is the two-column form; no {@code superseded_by} column is the id alone
     * ({@link Form#NO_COLUMN}); otherwise the id alone only when {@code checkValid} and the latch row is there. {@code latchRowPresent} is asked last.
     * The completion check, which holds its own table census for one evaluation, decides through this too ({@link #readIdOnly(boolean, boolean, boolean, BooleanSupplier)}).
     */
    static Form rule(boolean registryPresent, boolean columnPresent, boolean checkValid, BooleanSupplier latchRowPresent) {
        if (!registryPresent) {
            return Form.TWO_COLUMN;
        }
        if (!columnPresent) {
            return Form.NO_COLUMN;
        }
        return checkValid && latchRowPresent.getAsBoolean() ? Form.ID_ONLY : Form.TWO_COLUMN;
    }

    /** {@link #rule} as a boolean, for a reader that has already read the registry's state (the completion check's census): not an independent definition. */
    public static boolean readIdOnly(boolean registryPresent, boolean columnPresent, boolean checkValid, BooleanSupplier latchRowPresent) {
        return rule(registryPresent, columnPresent, checkValid, latchRowPresent) != Form.TWO_COLUMN;
    }

    /** The gate 3 latch row exists ({@link dev.nexus.service.datamove.Gate3Latch#rowPresent}). */
    private static boolean latchRowPresent(DSLContext ctx) {
        return dev.nexus.service.datamove.Gate3Latch.rowPresent(ctx);
    }

    /** Forgets every database's answer. For tests that rebuild a database under the same URL; production never calls it (the answer is monotone). */
    public static void resetForTest() {
        BY_DATA_SOURCE.clear();
        BY_URL.clear();
    }

    /**
     * {@code c} names no successor, in the form its database can run, chosen when the statement renders: the id alone from the latch (or once the
     * column is gone), {@code superseded_by = '' AND superseded_by_id IS NULL} before it.
     */
    public static Condition of(CatalogCollections c) {
        return CustomCondition.of(ctx -> {
            if (!(ctx instanceof RenderContext)) {
                return;   // the bind pass: neither form carries a bind value
            }
            ctx.visit(readIdOnly(ctx.configuration())
                ? c.SUPERSEDED_BY_ID.isNull()
                : c.SUPERSEDED_BY.eq(DSL.inline("")).and(c.SUPERSEDED_BY_ID.isNull()));
        });
    }

    /**
     * The inference predicate of the registry's {@code ON CONFLICT} upserts (the live-label and live-tuple partial unique indexes), in the form the
     * database can run. It is not {@link #of}: an inference predicate must imply the predicate of an index that exists, and that index changes only
     * with the column. Before the drop it is {@code superseded_by = '' AND superseded_by_id IS NULL}, which implies the index over {@code superseded_by = ''}
     * (catalog-053-1) and the one over the id; once {@code superseded_by} is gone (P4.1 re-creates the indexes over {@code superseded_by_id IS NULL} in the
     * same changeset) it is {@code superseded_by_id IS NULL}, the column's name being an error ({@code 42703}) in the statement otherwise. The
     * writer's signal ({@link #writeIdOnly}), not the reader's: a latched database with the column still there still has the old index. Inlined,
     * no bind value, as an inference predicate must be provable at parse time.
     */
    public static Condition liveArbiter() {
        return CustomCondition.of(ctx -> {
            if (!(ctx instanceof RenderContext)) {
                return;
            }
            ctx.visit(form(ctx.configuration(), true) == Form.NO_COLUMN
                ? CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()
                : CATALOG_COLLECTIONS.SUPERSEDED_BY.eq(DSL.inline("")).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()));
        });
    }

    /** {@link #of(CatalogCollections)} over the registry table itself. */
    public static Condition ofRegistry() {
        return of(CATALOG_COLLECTIONS);
    }
}
