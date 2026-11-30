// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;

/**
 * nexus-8ps97: the operator-visible half of {@code aspects-006-2}, the unique index
 * {@value #INDEX} on {@code nexus.document_aspects (tenant_id, collection_id, doc_id)}.
 *
 * <p>That changeset waits (a CONTINUE precondition) while any document holds more than one aspect row, and Liquibase
 * drops notices, so a local install holding duplicates from before engine-service-v0.1.205 would otherwise learn
 * nothing. After the migration this reads the counter {@code aspects-006-1} created and logs, at most once per boot:
 * <ul>
 * <li>INFO {@code event=document_aspects_doc_id_index_present} when the index exists and is valid;</li>
 * <li>WARN {@code event=document_aspects_doc_id_index_waiting duplicate_groups=N}, naming
 *     {@code nx enrich aspects-duplicates --apply}, when it is absent and N is above 0;</li>
 * <li>WARN {@code event=document_aspects_doc_id_index_absent duplicate_groups=0} when it is absent and no duplicate is
 *     visible to the migration role (the stamp move {@code rdr229-stamp-document_aspects} has not completed, a lock wait
 *     that timed out, or a role that cannot read every tenant's rows); the next boot retries, as it does for a duplicate.</li>
 * </ul>
 * Read-only: it deletes nothing and changes nothing, so no boot ever rewrites data (Sam 2026-11-10). Never throws.
 */
public final class AspectDocIdIndexCheck {

    private static final Logger log = LoggerFactory.getLogger(AspectDocIdIndexCheck.class);

    /** The index {@code aspects-006-2} builds. */
    public static final String INDEX = "idx_doc_aspects_id_doc_id_uq";

    /** The command that clears the duplicates; named in the warning. */
    public static final String REMEDY = "nx enrich aspects-duplicates --apply";

    private AspectDocIdIndexCheck() { }

    /**
     * @param indexPresent    the index exists and is valid
     * @param duplicateGroups documents (per tenant and collection) holding more than one row, as the migration role reads them;
     *                        {@code -1} when it could not be counted
     */
    public record Report(boolean indexPresent, long duplicateGroups) { }

    /** The state read through {@code ctx}; {@code duplicateGroups} is only counted while the index is absent. */
    public static Report inspect(DSLContext ctx) {
        boolean present = ctx.fetchExists(DSL.select().from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
            .where(DSL.field(DSL.name("i", "indexrelid")).eq(DSL.function("to_regclass", Object.class, DSL.val("nexus." + INDEX))))
            .and(DSL.field(DSL.name("i", "indisvalid"), Boolean.class).isTrue()));
        if (present) {
            return new Report(true, 0L);
        }
        Long groups = ctx.select(DSL.function(DSL.name("nexus", "document_aspects_doc_id_duplicates_unscoped"), Long.class))
            .fetchOne(0, Long.class);
        return new Report(false, groups == null ? -1L : groups);
    }

    static void log(Report r) {
        if (r.indexPresent()) {
            log.info("event=document_aspects_doc_id_index_present index={}", INDEX);
        } else if (r.duplicateGroups() > 0) {
            log.warn("event=document_aspects_doc_id_index_waiting index={} duplicate_groups={} "
                + "action=\"run `{}` (without --apply it only reports); the next boot builds the index once no document "
                + "holds more than one aspect row. Nothing was deleted by this boot.\"",
                INDEX, r.duplicateGroups(), REMEDY);
        } else {
            log.warn("event=document_aspects_doc_id_index_absent index={} duplicate_groups={} "
                + "action=\"the index was not built and no duplicate is visible to the migration role (the stamp move "
                + "rdr229-stamp-document_aspects has not completed, a lock wait timed out, or the role cannot read every tenant's "
                + "rows); the next boot retries. If a document may hold two aspect rows, run `{}` (report only without --apply).\"",
                INDEX, r.duplicateGroups(), REMEDY);
        }
    }

    /** Post-migrate step: inspect on the migration connection and log. Never throws. */
    public static void checkAndLog(Connection conn) {
        try {
            log(inspect(DSL.using(conn, SQLDialect.POSTGRES)));
        } catch (RuntimeException e) {
            log.warn("event=document_aspects_doc_id_index_check_failed error={}", e.toString());
            try {
                if (!conn.getAutoCommit()) {
                    conn.rollback();   // a failed read must not leave the migration connection's transaction aborted
                }
            } catch (java.sql.SQLException ignored) {
                // best effort; the caller's later reads report their own failure
            }
        }
    }
}
