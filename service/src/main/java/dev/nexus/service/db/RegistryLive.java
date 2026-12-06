// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.jooq.nexus.tables.CatalogCollections;
import org.jooq.Condition;

import java.util.Objects;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2): the one definition of a live registry row, in the form this engine can run.
 *
 * <p>A registry row is live when it names no successor. Before gate 3 has latched, the registry CHECK that makes {@code superseded_by_id IS NULL}
 * exactly {@code superseded_by = ''} may be absent or {@code NOT VALID}, so a tombstone whose id the stamp has not reached (superseded_by set,
 * superseded_by_id NULL) reads live by the id alone; the workers that run whatever the boot floor says (the re-embed runner, the ghost sweep, the
 * registry's cache-miss reads) must keep the two-column form there. From the latch the CHECK holds (the completion check refuses to latch while it
 * is missing or not valid), and P4.1 drops {@code superseded_by} after the latch (design draft R-1), so the id form is the only one that can run
 * once the column is gone. That is the rule of the completion package's {@code registryIdOnly}, reduced by the latch: id-only exactly when gate 3 has
 * latched.
 *
 * <p>The condition is built in jOOQ statements with no connection in hand, in a dozen static readers, so the signal is the process's own, bound once
 * by {@code NexusService} to the {@link Gate3} it gives every repository and read as a volatile on each call: no query per row, and a latch that
 * lands while the engine runs takes effect on the next statement (it is monotone). Unbound it is a signal that never latches, the two-column form every
 * pre-P4.0 test store has. A test that needs the id form on a store that has not latched binds {@code () -> true} and unbinds after.
 */
public final class RegistryLive {

    /** The signal while none is bound: gate 3 has not latched, as far as this process knows. */
    private static final Gate3 UNBOUND = () -> false;

    private static volatile Gate3 gate3 = UNBOUND;

    private RegistryLive() {
    }

    /** Binds the process's gate 3 signal; the service does this once, before it serves or runs a worker. */
    public static void bind(Gate3 signal) {
        gate3 = Objects.requireNonNull(signal, "signal");
    }

    /** Unbinds {@code signal} if it is still the bound one (a service that stops leaves another service's binding alone). */
    public static void unbind(Gate3 signal) {
        if (gate3 == signal) {
            gate3 = UNBOUND;
        }
    }

    /** Whether registry liveness is read by {@code superseded_by_id} alone now. */
    public static boolean idOnly() {
        return gate3.holds();
    }

    /** {@code c} names no successor: the id alone from the latch, else the two columns. */
    public static Condition of(CatalogCollections c) {
        return idOnly() ? c.SUPERSEDED_BY_ID.isNull() : c.SUPERSEDED_BY.eq("").and(c.SUPERSEDED_BY_ID.isNull());
    }

    /** {@link #of(CatalogCollections)} over the registry table itself. */
    public static Condition ofRegistry() {
        return of(CATALOG_COLLECTIONS);
    }
}
