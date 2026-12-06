// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;

import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * RDR-229 P3.5c, G17 (linda 2026-11-22/23), retired by P4.0 stage B (nexus-p2m1x.34): a manifest row used to take the name column from the
 * chunk row it references, which a one-row rename leaves under the old label. That read named {@code chunks.collection}, which P4.1 step 2
 * drops, so it is gone: {@link #of} reads nothing and {@link #nameFor} answers the caller's label. The name a manifest row ends up with is the
 * database's: the name-fill triggers (vectors-079 from the chunk, vectors-090 from the registry by id) fill an absent name, and P4.1 A3b's
 * writers stop supplying one at all. The caller's two uses of this class go with them.
 */
final class ManifestChunkNames {

    private ManifestChunkNames() {
    }

    /** Lower-case chash hex to the stored name of its chunk row: always empty, the chunk's name column is no longer read. */
    static Map<String, String> of(DSLContext ctx, String tenant, Long collectionId, List<String> chashHexes) {
        return new HashMap<>();
    }

    /** The name column of the manifest row for {@code chashHex}: the chunk's stored name when {@code names} has it, else {@code label}. */
    static String nameFor(Map<String, String> names, String chashHex, String label) {
        String stored = chashHex == null ? null : names.get(chashHex.toLowerCase(Locale.ROOT));
        return stored != null ? stored : label;
    }
}
