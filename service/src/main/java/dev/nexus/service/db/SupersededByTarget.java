// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.Map;
import java.util.function.Function;

/**
 * Whether a registry row, as {@code CatalogRepository#getCollection} returns it, is superseded BY a named collection (the re-embed
 * re-entry and cutover rules: a {@code kept_tombstoned} source is re-entered only while it is superseded by its job's target).
 *
 * <p>Those rules compared the row's {@code superseded_by} text with the target's label. From gate 3 that text is the wire's: for a tombstone
 * with no live successor it is {@link CollectionIdReads#NO_SUCCESSOR_LABEL} (RDR-229 P4.1 A8, Q4), where it used to be the label of the
 * successor that died, which for a job whose target was deleted is the target's own label. The marker names nothing, so it is read as
 * "superseded by a successor that is gone": a source whose target has no live row is still superseded by that target, as it was when the
 * text carried the target's label, and the callers then refuse the re-entry for the target as they did. A target that is live and is not the
 * row's successor is not it, whatever the text. The identity of the successor is the id walk's ({@link CollectionSuccessor}); this keeps
 * the old comparison working until the readers move to it (P4.0 stage B).
 */
public final class SupersededByTarget {

    private SupersededByTarget() {
    }

    /**
     * @param row            the source's registry row (may be null: not superseded)
     * @param target         the job's target label
     * @param registryRowOf  the registry row of a label (null when none), as {@code CatalogRepository#getCollection}
     */
    public static boolean is(Map<String, Object> row, String target, Function<String, Map<String, Object>> registryRowOf) {
        return is(row, target, null, registryRowOf);
    }

    /**
     * As {@link #is(Map, String, Function)}, for a job that recorded its target's collection id ({@code targetId}, null when it recorded
     * none). After label reuse (P4.1 step 5) the target's label can be taken by another collection; the row that label names then is not the
     * job's target, whose id has no live row, so a source marked as having no successor is still superseded by that dead target and the
     * re-entry is refused as before ("no longer registered") instead of failing as an unrelated retired collection.
     */
    public static boolean is(Map<String, Object> row, String target, Long targetId, Function<String, Map<String, Object>> registryRowOf) {
        if (row == null) {
            return false;
        }
        String text = String.valueOf(row.get("superseded_by"));
        if (text.equals(target)) {
            return true;
        }
        if (!CollectionIdReads.NO_SUCCESSOR_LABEL.equals(text)) {
            return false;
        }
        Map<String, Object> targetRow = jobsTargetRow(registryRowOf.apply(target), targetId);
        return targetRow == null || !String.valueOf(targetRow.get("superseded_by")).isEmpty();
    }

    /**
     * The registry row the job's target is: {@code labelRow} (the row its label names), or null when the job recorded the target's id and the
     * label's row has another one. A job with no recorded id reads the label's row, as before.
     */
    public static Map<String, Object> jobsTargetRow(Map<String, Object> labelRow, Long targetId) {
        if (labelRow == null || targetId == null) {
            return labelRow;
        }
        Object id = labelRow.get("collection_id");
        return id instanceof Number n && n.longValue() == targetId ? labelRow : null;
    }
}
