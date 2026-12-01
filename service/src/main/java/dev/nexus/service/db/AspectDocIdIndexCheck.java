// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;

/**
 * nexus-8ps97: the operator-visible half of {@code aspects-006-2}, the unique index
 * {@value #INDEX} on {@code nexus.document_aspects (tenant_id, collection_id, doc_id)}.
 *
 * <p>That changeset waits (a CONTINUE precondition) while a document holds more than one aspect row and until the stamp move
 * {@code rdr229-stamp-document_aspects} has completed, and Liquibase drops notices, so after the migration this reads the counter
 * {@code aspects-006-1} created and logs, once per boot, exactly one of:
 * <ul>
 * <li>INFO {@code event=document_aspects_doc_id_index_present} when the index exists and is valid;</li>
 * <li>WARN {@code event=document_aspects_doc_id_index_missing_after_build} when the index is absent although {@code aspects-006-2} is
 *     recorded in {@code DATABASECHANGELOG}: Liquibase never runs a recorded changeset again, so a manual {@code DROP INDEX} (the downgrade
 *     step) is not undone by a boot. It names the step: delete that changelog row and restart;</li>
 * <li>WARN {@code event=document_aspects_doc_id_index_waiting} when the index is absent and {@code duplicate_groups} is above 0. It
 *     names the first {@value #LISTED_GROUPS} groups (tenant, collection id, document), {@code nx enrich aspects-duplicates --apply},
 *     and says the index builds at the next engine start after it;</li>
 * <li>INFO {@code event=document_aspects_doc_id_index_absent} when the index is absent and no duplicate is visible to the migration role:
 *     the stamp move has not completed, a lock wait timed out, or the role cannot read every tenant's rows. Nothing is wrong that an
 *     operator can fix, and the next boot retries, so it is not a warning.</li>
 * </ul>
 * Read-only: it deletes nothing and changes nothing, so no boot ever rewrites data (Sam 2026-11-10). Never throws.
 */
public final class AspectDocIdIndexCheck {

    private static final Logger log = LoggerFactory.getLogger(AspectDocIdIndexCheck.class);

    /** The index {@code aspects-006-2} builds. */
    public static final String INDEX = "idx_doc_aspects_id_doc_id_uq";

    /** The changeset that builds it. */
    public static final String CHANGESET = "aspects-006-2";

    /** The command that clears the duplicates; named in the warning. */
    public static final String REMEDY = "nx enrich aspects-duplicates --apply";

    /** How many duplicate groups the warning names. */
    static final int LISTED_GROUPS = 5;

    private AspectDocIdIndexCheck() { }

    /**
     * @param indexPresent    the index exists and is valid
     * @param duplicateGroups documents (per tenant and collection id) holding more than one row, as the migration role reads them;
     *                        {@code -1} when it could not be counted
     * @param firstGroups     up to {@value #LISTED_GROUPS} of them, as {@code tenant=.. collection_id=.. doc_id=..}
     * @param recorded        {@code aspects-006-2} is recorded in {@code DATABASECHANGELOG}
     */
    public record Report(boolean indexPresent, long duplicateGroups, List<String> firstGroups, boolean recorded) { }

    /** The state read through {@code ctx}; the counter and the list are read only while the index is absent. */
    public static Report inspect(DSLContext ctx) {
        boolean present = ctx.fetchExists(DSL.select().from(DSL.table(DSL.name("pg_catalog", "pg_index")).as("i"))
            .where(DSL.field(DSL.name("i", "indexrelid")).eq(DSL.function("to_regclass", Object.class, DSL.val("nexus." + INDEX))))
            .and(DSL.field(DSL.name("i", "indisvalid"), Boolean.class).isTrue()));
        if (present) {
            return new Report(true, 0L, List.of(), true);
        }
        boolean recorded = ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("public", "databasechangelog")))
            .where(DSL.field(DSL.name("id"), String.class).eq(CHANGESET)));
        Long groups = ctx.select(DSL.function(DSL.name("nexus", "document_aspects_doc_id_duplicates_unscoped"), Long.class))
            .fetchOne(0, Long.class);
        long n = groups == null ? -1L : groups;
        List<String> first = n <= 0 ? List.of() : ctx.select(DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION_ID, DOCUMENT_ASPECTS.DOC_ID)
            .from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.COLLECTION_ID.isNotNull())
            .groupBy(DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION_ID, DOCUMENT_ASPECTS.DOC_ID)
            .having(DSL.count().gt(1))
            .orderBy(DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION_ID, DOCUMENT_ASPECTS.DOC_ID)
            .limit(LISTED_GROUPS)
            .fetch(r -> "tenant=" + r.value1() + " collection_id=" + r.value2() + " doc_id=" + r.value3());
        return new Report(false, n, first, recorded);
    }

    static void log(Report r) {
        if (r.indexPresent()) {
            log.info("event=document_aspects_doc_id_index_present index={}", INDEX);
        } else if (r.recorded()) {
            log.warn("event=document_aspects_doc_id_index_missing_after_build index={} changeset={} duplicate_groups={} "
                + "action=\"{} is recorded as applied in public.databasechangelog but the index is absent (dropped by hand, "
                + "for instance to go back to an older engine): Liquibase does not run a recorded changeset again, so no boot "
                + "rebuilds it. If documents may hold two aspect rows, run `{}` first; then delete the row with "
                + "DELETE FROM public.databasechangelog WHERE id = '{}' and restart the engine, which builds the index.\"",
                INDEX, CHANGESET, r.duplicateGroups(), CHANGESET, REMEDY, CHANGESET);
        } else if (r.duplicateGroups() > 0) {
            log.warn("event=document_aspects_doc_id_index_waiting index={} duplicate_groups={} first_groups=[{}] "
                + "action=\"run `{}` (without --apply it only reports); the index builds at the next engine start after it. "
                + "Nothing was deleted by this boot.\"",
                INDEX, r.duplicateGroups(), String.join("; ", r.firstGroups()), REMEDY);
        } else {
            log.info("event=document_aspects_doc_id_index_absent index={} duplicate_groups={} "
                + "reason=\"no duplicate is visible to the migration role: the stamp move rdr229-stamp-document_aspects has not "
                + "completed, a lock wait timed out, or the role cannot read every tenant's rows; the next boot retries\"",
                INDEX, r.duplicateGroups());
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
