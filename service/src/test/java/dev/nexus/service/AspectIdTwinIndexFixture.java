// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.sql.Connection;

/**
 * RDR-229 P4.1 A3b: the aspect writers arbitrate on the id key alone (a write names only the id column), and that key's twin unique index is
 * the one {@code IdUniqueIndexPass} builds after boot (gate 2), not a changeset. A test that applies the product schema and writes
 * document_aspects through {@code AspectRepository} builds the index here, as the pass would have.
 */
public final class AspectIdTwinIndexFixture {

    private AspectIdTwinIndexFixture() {}

    public static void ensure(Connection su) {
        DSL.using(su, SQLDialect.POSTGRES).createUniqueIndexIfNotExists("idx_doc_aspects_id_source_path_uq")
            .on(DSL.table(DSL.name("nexus", "document_aspects")),
                DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection_id")), DSL.field(DSL.name("source_path")))
            .execute();
    }
}
