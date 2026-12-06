// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.ExecuteListener;
import org.jooq.impl.DefaultExecuteListenerProvider;

import java.util.function.Supplier;

/**
 * A test seam: a listener every {@link TenantScope} transaction's statements report to, so a test can see the statements of
 * a write in order (RDR-264 Step 4 checks that a notice is stamped after the write's last statement). Empty in
 * production, where {@link #apply} is one volatile read; {@code TenantScope} calls it for every transaction it opens.
 */
public final class ExecuteListenerSeam {

    private static volatile Supplier<ExecuteListener> factory;

    private ExecuteListenerSeam() {
    }

    /** Test seam: every transaction opened from now on reports to a listener from {@code f}; null clears it. */
    public static void set(Supplier<ExecuteListener> f) {
        factory = f;
    }

    static void apply(DSLContext ctx) {
        Supplier<ExecuteListener> f = factory;
        if (f != null) {
            ctx.configuration().set(new DefaultExecuteListenerProvider(f.get()));
        }
    }
}
