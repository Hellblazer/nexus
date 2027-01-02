// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Whether a move is over the chunk family (RDR-246, Finishing a move): {@code nexus.chunks}, its leaves
 * ({@code chunks_m...}), the partition helpers ({@code partition_...}), the index builder ({@code pci_...}) and every table
 * with a foreign key into {@code nexus.chunks}. A DROP or ALTER on one takes ACCESS EXCLUSIVE on every chunk leaf, where it
 * queues behind a {@code CREATE INDEX CONCURRENTLY}, so a move that finishes there ends the index builders first, unless its
 * completion only validates a constraint of one foreign-key table ({@link #validatesWithoutConflict}: that locks no leaf, so
 * it ends none). A move counts as chunk-family when its driving table is in the family (schema {@code nexus}) or {@code on_complete} names a
 * table or routine that is.
 *
 * <p>The family is the one {@code tests/test_changelog_continue_precondition_chunks_lint.py} keeps (its {@code _FK_TABLES}
 * and {@code _FORBIDDEN} patterns); {@code ChunkFamilyLintPinTest} reads that file and fails when this list or these patterns
 * differ from it. The names are matched in the {@code on_complete} text, normalised the way that lint does (quotes dropped,
 * whitespace around dots collapsed, lowercased), with or without a schema. A name in a comment or a literal counts too: the
 * cost of a false positive is one ended build, which the pass restarts; the cost of a miss is a queue behind it, which
 * {@code lock_timeout} turns into a retry.
 */
final class ChunkFamily {

    private ChunkFamily() { /* static */ }

    /** The tables with a foreign key into {@code nexus.chunks}. */
    static final List<String> FOREIGN_KEY_TABLES =
        List.of("catalog_document_chunks", "topic_assignments", "chunk_orphaned_at");

    /**
     * The lint's name patterns, as regular-expression source and in its order: {@code nexus.chunks}, a chunk leaf, a partition
     * helper, the index builder.
     */
    static final List<String> NAME_PATTERNS = List.of("\\bchunks\\b", "\\bchunks_m", "\\bpartition_", "\\bpci_");

    /** The lint's foreign-key entry: {@code \b(?:} the tables joined with {@code |} {@code )\b}. */
    static final String FOREIGN_KEY_PATTERN = "\\b(?:" + String.join("|", FOREIGN_KEY_TABLES) + ")\\b";

    private static final Pattern NAMES = Pattern.compile(String.join("|", NAME_PATTERNS) + "|" + FOREIGN_KEY_PATTERN);

    /** True when the move's driving table is in the family, or its {@code on_complete} names a table that is. */
    static boolean touches(DataMove move) {
        if ("nexus".equals(move.drivingSchema()) && NAMES.matcher(move.drivingTable().toLowerCase(Locale.ROOT)).find()) {
            return true;
        }
        String onComplete = move.onComplete();
        return onComplete != null && NAMES.matcher(normalise(onComplete)).find();
    }

    /**
     * True when a completion attempt of {@code move} waits for in-flight index builds instead of ending them: the name-key drop move
     * ({@link NameKeyDropMove#LABEL}) and P4.1's drop move ({@link P41DropMove#LABEL}). Their {@code on_complete} names {@code nexus.chunks}, so
     * {@link #touches} classes them as chunk-family, but their completion defers while any build runs (Sam 2026-11-23, T2
     * {@code nexus/sam-ruling-rdr229-drop-move-waits-for-id-builds-2026-11-24}: "Fix: wait, don't end"; the row 23 ruling extends it to P4.1's drop,
     * the move the RDR's own row 23 text names, nexus-p2m1x.35). The builds after gate 3 are id-index builds the reconciler keeps making, and ending
     * one on every attempt throws an HNSW build away. Named by label, one by one, never by prefix: a move registered later under a prefix would
     * wait without a decision that it should.
     */
    static boolean waitsForIndexBuilds(DataMove move) {
        return NameKeyDropMove.LABEL.equals(move.label()) || P41DropMove.LABEL.equals(move.label());
    }

    /**
     * True when a completion attempt of {@code move} waits for in-flight index builds because gate 2 stands on it: a label of the completion check's
     * gate 1 or gate 2 ({@link CompletionCheck.ReadSet#boot}: the stamps, the id-twin validations, both swaps, the child validations, the
     * quarantine-origin backfill) or the adoption move ({@link dev.nexus.service.vectors.Rdr229ChunksFk#ADOPT_LABEL}, which the chunks swap's label
     * stands on), when it is chunk-family. These complete before gate 2 holds, when every build in flight is a name-family build (or a leaf's unique
     * index), and the reconciler builds a name index again whenever a pass finds it missing with gate 2 still shut. Ending one made the Step 3h
     * leg B "built twice" (nexus-hnpy4): a completion ended a name build, and the next pass built the same collection's index again. Under the
     * wait-don't-end ruling (Sam 2026-11-23, T2 {@code nexus/sam-ruling-rdr229-drop-move-waits-for-id-builds-2026-11-24}) they defer instead, as the
     * drop moves do ({@link BuildWait}). By exact label: a re-run ({@code -rerun-N}) registers after gate 2, where a build is an id build, and is
     * not decided here. A move that {@link #validatesWithoutConflict} does not wait: its completion takes no lock a build holds, so it completes
     * beside the build and ends none (the foreign-key tables' stamps are on gate 1; waiting for them would only hold gate 2 and the name builds).
     */
    static boolean waitsForNameBuilds(DataMove move) {
        return waitsForNameBuildsLabel(move.label()) && touches(move) && !validatesWithoutConflict(move);
    }

    /** {@link #waitsForNameBuilds} by label alone (the reconciler's hold reads deferrals by label). */
    static boolean waitsForNameBuildsLabel(String label) {
        return label != null && GATE_PATH_LABELS.contains(label);
    }

    /** The labels gate 2 stands on: both read sets of the running engine's check, and the adoption move. */
    static final java.util.Set<String> GATE_PATH_LABELS = gatePathLabels();

    private static java.util.Set<String> gatePathLabels() {
        java.util.Set<String> labels = new java.util.HashSet<>(CompletionCheck.ReadSet.boot().gate1Labels());
        labels.addAll(CompletionCheck.ReadSet.boot().gate2Labels());
        labels.add(dev.nexus.service.vectors.Rdr229ChunksFk.ADOPT_LABEL);
        return java.util.Set.copyOf(labels);
    }

    /** True when a completion attempt of {@code move} defers while a build is in flight: {@link #waitsForIndexBuilds} or {@link #waitsForNameBuilds}. */
    static boolean waitsForBuilds(DataMove move) {
        return waitsForIndexBuilds(move) || waitsForNameBuilds(move);
    }

    /**
     * The labels of RDR-229 P4.1's id NOT NULL validation moves (vectors-088-11, -12 and -23), named one by one: a prefix would exempt a move
     * registered under it later without a decision that its completion conflicts with no build.
     */
    static final java.util.Set<String> ID_NOT_NULL_LABELS = java.util.Set.of(
        "rdr229-p41-idnn-chunk_orphaned_at", "rdr229-p41-idnn-catalog_document_chunks", "rdr229-p41-idnn-topic_assignments");

    /**
     * True for the P4.1 id NOT NULL moves and for the first runs of the foreign-key tables' stamp and validation moves ({@link #FK_TABLE_NO_CONFLICT_LABELS}):
     * chunk-family by their driving table ({@code catalog_document_chunks}, {@code chunk_orphaned_at}, {@code topic_assignments}), but their completion
     * is the validation of a constraint of that one table. The validating statement takes SHARE UPDATE EXCLUSIVE on it, the mode
     * {@code CREATE INDEX CONCURRENTLY} takes on the table it indexes, and that mode conflicts with itself. So the validation conflicts with no build on
     * a chunk leaf ({@code pci_...} indexes a leaf, a different relation) and has nothing to end there or wait for (A1 fix round, review S5; Sam
     * 2026-11-23: do not end a build that is not in the way).
     *
     * <p>A build on the move's own table is a different matter: an {@link IdUniqueIndexPass} build indexes {@code topic_assignments},
     * {@code catalog_document_chunks} and {@code chunk_orphaned_at} themselves, so the validation's SHARE UPDATE EXCLUSIVE conflicts with it, and with the
     * build's old-snapshot wait that can be a lock cycle (40P01) or three 55P03 strikes. The first runs of the four stamp moves cannot meet it: gate 2 holds that
     * pass until the stamps have completed. A re-run ({@code <label>-rerun-N}, {@code nexus.rdr229_restamp}) registers after gate 2, when the pass can be
     * building on its table, so that build IS in the way and a re-run ends builders like any other chunk-family move: the exemption is by exact label.
     * (The P4.1 id NOT NULL moves are the A1 precedent's and are not re-argued here.)
     */
    static boolean validatesWithoutConflict(DataMove move) {
        return ID_NOT_NULL_LABELS.contains(move.label()) || FK_TABLE_NO_CONFLICT_LABELS.contains(move.label());
    }

    /**
     * The labels of the stamp and validation moves of the foreign-key tables, named one by one for the same reason: {@code rdr229-stamp-catalog_document_chunks},
     * {@code rdr229-stamp-topic_assignments}, {@code rdr229-stamp-chunk_orphaned_at} (vectors-070) and {@code rdr229-fkvalidate-topic_assignments}
     * (vectors-072). Their {@code on_complete} only VALIDATEs a constraint of the move's own table (a CHECK, or the id foreign key to
     * {@code catalog_collections}): SHARE UPDATE EXCLUSIVE on that table, never a lock on a chunk leaf, so it conflicts with no {@code pci_...} build and ending
     * the builders for it threw a build in flight away for nothing (nexus-zzbtl: the 8.10.4 rehearsal's PCI restart check). {@code rdr229-stamp-chunks} is
     * not here: it validates on {@code nexus.chunks}, which reaches every leaf, so it waits for a build in flight ({@link #waitsForNameBuilds}). A {@code -rerun-N} of one of these is not here
     * either (see {@link #validatesWithoutConflict}).
     */
    static final java.util.Set<String> FK_TABLE_NO_CONFLICT_LABELS = java.util.Set.of(
        "rdr229-stamp-catalog_document_chunks", "rdr229-stamp-topic_assignments", "rdr229-stamp-chunk_orphaned_at",
        "rdr229-fkvalidate-topic_assignments");

    /** The label prefixes of the stamp moves ({@code rdr229-stamp-<table>}) and the id-twin validation moves ({@code rdr229-fkvalidate-<...>}); a re-run adds {@code -rerun-N}. */
    static final List<String> STAMP_AND_VALIDATION_LABEL_PREFIXES = List.of("rdr229-stamp-", "rdr229-fkvalidate-");

    /**
     * True for a stamp or id-twin validation move, a re-run ({@code nexus.rdr229_restamp}'s {@code <label>-rerun-N}) included. Their {@code on_complete} validates a
     * constraint, which takes SHARE UPDATE EXCLUSIVE and blocks no writer. Sam's ruling (T2
     * {@code nexus/sam-ruling-validate-bounds-lock-wait-only-2026-11-23}) gives the unbounded ones a 5 s wait. A base row that completed before vectors-081 keeps
     * its 60000 ms bound and a re-run copies it, so that re-run keeps the min(5 s, half its bound) it had before this cap. {@link VerifyingFinisher#lockTimeoutMs(DataMove)} leaves them out of the cap. Named by prefix because a re-run's label is not known in advance.
     */
    static boolean isStampOrValidation(DataMove move) {
        String label = move.label();
        return label != null && STAMP_AND_VALIDATION_LABEL_PREFIXES.stream().anyMatch(label::startsWith);
    }

    /**
     * True when a completion attempt of {@code move} ends the in-flight index builds: chunk-family, and not a move that waits for them
     * ({@link #waitsForBuilds}) or one whose completion conflicts with no build ({@link #validatesWithoutConflict}).
     */
    static boolean endsIndexBuilds(DataMove move) {
        return touches(move) && !waitsForBuilds(move) && !validatesWithoutConflict(move);
    }

    static String normalise(String text) {
        return text.replace("\"", "").toLowerCase(Locale.ROOT).replaceAll("\\s*\\.\\s*", ".");
    }
}
