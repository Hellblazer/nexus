// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.sql.Connection;

/**
 * RDR-229 P4.1 A3b: the taxonomy writers arbitrate on the id keys alone (a write names only the id column), and those keys' unique indexes are
 * the ones the gate-2 pass and P3.3c's parent unique build after boot, not changesets. A test that applies the product schema and writes
 * taxonomy_meta or taxonomy_centroids through the repositories builds them here, as production has them when the writers are reachable.
 */
public final class TaxonomyIdArbiterFixture {

    private TaxonomyIdArbiterFixture() {}

    public static void ensure(Connection su) {
        ensure(DSL.using(su, SQLDialect.POSTGRES));
    }

    /** The same, on a superuser context (CollectionRouteFixture's, which also builds them again when it latches gate 3: the names agree). */
    public static void ensure(DSLContext ctx) {
        ctx.createUniqueIndexIfNotExists("idx_taxonomy_meta_id_uq")
            .on(DSL.table(DSL.name("nexus", "taxonomy_meta")), DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection_id"))).execute();
        ctx.createUniqueIndexIfNotExists("idx_fixture_centroids_id_uq")
            .on(DSL.table(DSL.name("nexus", "taxonomy_centroids")), DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection_id")),
                DSL.field(DSL.name("topic_id")), DSL.field(DSL.name("embedding_model"))).execute();
    }
}
