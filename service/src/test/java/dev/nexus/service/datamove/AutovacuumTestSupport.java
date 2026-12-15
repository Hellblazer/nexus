// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.PgContainerHelper;

import java.sql.Connection;

/** The server setting the swap-autovacuum tests change: {@code ALTER SYSTEM}, behind {@link PgContainerHelper}'s validating helpers. */
final class AutovacuumTestSupport {

    private AutovacuumTestSupport() { /* static */ }

    static void alterSystemSet(Connection su, String setting, int value) throws Exception {
        PgContainerHelper.alterSystemSet(su, setting, value);
    }

    static void alterSystemReset(Connection su, String setting) throws Exception {
        PgContainerHelper.alterSystemReset(su, setting);
    }
}
