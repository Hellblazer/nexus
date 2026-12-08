// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.DSLContext;

import java.sql.SQLException;

/**
 * RDR-229 P3.1 (nexus-p2m1x.17): lifts and restores a vectors-068 NOT VALID CHECK on a test's connection, the way an
 * upgraded install has rows the stamp has not reached (name set, id NULL).
 *
 * <p>The statements are the changeset's own text, replayed through {@link PgContainerHelper#replayChangesetRollback}
 * and {@link PgContainerHelper#replayChangeset}, so a test names a changeset id and carries no DDL string. The rollback
 * drops the changeset's constraints; the forward text adds the column back if absent and the constraints again NOT VALID.
 * The changeset ids are in {@code db/changelog/vectors-068-collection-id-expand.xml} (table to id: {@code
 * service/src/main/resources/db/rdr229/p31-checks.tsv} lists the tables in the changesets' order).
 */
public final class P31CheckReplay {

    public static final String CHANGELOG = "db/changelog/vectors-068-collection-id-expand.xml";

    /** {@code catalog_collections.superseded_by_id}'s CHECK (its own changeset, which waits on the 068-2 data precondition; vectors-068-2 is the column). */
    public static final String COLLECTIONS_SUPERSEDED = "vectors-068-19";
    /** {@code catalog_document_chunks.collection_id}'s CHECK (the manifest). */
    public static final String MANIFEST = "vectors-068-5";
    /** {@code document_aspects.collection_id}'s CHECK. */
    public static final String DOCUMENT_ASPECTS = "vectors-068-8";
    /** {@code document_highlights.collection_id}'s CHECK. */
    public static final String DOCUMENT_HIGHLIGHTS = "vectors-068-11";
    /** {@code catalog_documents.physical_collection_id}'s CHECK. */
    public static final String CATALOG_DOCUMENTS = "vectors-068-13";

    /** vectors-088 (RDR-229 P4.1 step 0, A1): the id NOT NULL CHECKs, one changeset per table. */
    public static final String CHANGELOG_P41 = "db/changelog/vectors-088-rdr229-p41-id-not-null.xml";

    /**
     * The vectors-088 changeset whose {@code <id> IS NOT NULL} CHECK refuses the same unstamped row as a vectors-068 changeset's name/id CHECK
     * (chunk_orphaned_at -6, the manifest -5, document_aspects -8, topics -9, taxonomy_meta -10, canary_query_ring -12, chash_remap -14,
     * pdf_pipeline -15, reembed_jobs -16, topic_assignments -7 with vectors-088-22). {@link #lift} and {@link #restore} carry it along, so a fixture that writes a NULL id lifts both with the
     * one call it has always made. Tables with a nullable name (document_highlights, catalog_documents) and chunks and
     * taxonomy_centroids (vectors-068 carries theirs) have none.
     */
    private static final java.util.Map<String, String> P41_COMPANION = java.util.Map.of(
        "vectors-068-6", "vectors-088-1", "vectors-068-5", "vectors-088-2", "vectors-068-8", "vectors-088-3",
        "vectors-068-9", "vectors-088-4", "vectors-068-10", "vectors-088-5", "vectors-068-12", "vectors-088-6",
        "vectors-068-14", "vectors-088-7", "vectors-068-15", "vectors-088-8", "vectors-068-16", "vectors-088-9",
        "vectors-068-7", "vectors-088-22");

    private P31CheckReplay() {}

    /** Drops the changeset's CHECK constraints (and its vectors-088 companion's) on {@code ctx}'s connection (the connection must be autocommit). */
    public static void lift(DSLContext ctx, String changesetId) {
        ctx.connection(c -> {
            try {
                PgContainerHelper.replayChangesetRollback(c, CHANGELOG, changesetId);
                String companion = P41_COMPANION.get(changesetId);
                if (companion != null) PgContainerHelper.replayChangesetRollback(c, CHANGELOG_P41, companion);
            } catch (SQLException | RuntimeException e) {
                throw e;
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        });
    }

    /**
     * Runs {@code work} on {@code ctx}'s connection with the W-B trigger of {@code table} (vectors-090, {@code trg_<table>_name_from_id}) disabled:
     * the trigger moves a row's name with its id by design, and a fixture that plants a name on another collection's id (the state a one-row
     * rename leaves) must not have it follow. The trigger is enabled again afterwards.
     */
    public static void withNameFromIdTriggerOff(DSLContext ctx, String table, Runnable work) {
        ctx.connection(c -> {
            try {
                PgContainerHelper.disableTrigger(c, table, "trg_" + table + "_name_from_id");
                try {
                    work.run();
                } finally {
                    PgContainerHelper.enableTrigger(c, table, "trg_" + table + "_name_from_id");
                }
            } catch (SQLException | RuntimeException e) {
                throw e;
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        });
    }

    /** Adds the changeset's CHECK constraints again NOT VALID, so rows written while lifted stay as they are. */
    public static void restore(DSLContext ctx, String changesetId) {
        ctx.connection(c -> {
            try {
                PgContainerHelper.replayChangeset(c, CHANGELOG, changesetId);
                String companion = P41_COMPANION.get(changesetId);
                if (companion != null) PgContainerHelper.replayChangeset(c, CHANGELOG_P41, companion);
            } catch (SQLException | RuntimeException e) {
                throw e;
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        });
    }
}
