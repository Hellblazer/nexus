// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;

/** STUB, replaced by the implementation in the fix commit. */
final class StorageProof {

    private StorageProof() { /* static */ }

    /** What the storage of a table says about its rows. */
    enum Proof { EMPTY, HAS_PAGES, UNKNOWN }

    static Proof of(DSLContext ctx, String schema, String table) {
        return Proof.UNKNOWN;
    }
}
