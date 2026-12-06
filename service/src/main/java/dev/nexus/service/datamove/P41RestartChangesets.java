// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import java.io.IOException;
import java.io.InputStream;
import java.util.Set;
import java.util.function.Supplier;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, Phase D, design step 3): the changesets that apply only at a boot after the drop move ({@link P41DropMove#LABEL}) has
 * completed, the list {@link CompletionBootWork} reads to ask for the one restart that applies them. The list is the resource {@value #RESOURCE}, one
 * changeset id per line, {@code #} comments and blank lines skipped ({@link P35bChangesets#parse}); step 4's and step 5's authors write it.
 *
 * <p>Unlike {@link P35bChangesets}, <b>a missing or empty list asks for nothing</b>: P3.5b's list gates a rename, so an absent one must refuse; this one
 * only prompts an operator, a store with no such changeset has nothing pending, and an unreadable resource is read as empty (the restart still happens at
 * the next deploy, which is the boot that applies the changesets).
 */
public final class P41RestartChangesets {

    /** The classpath resource. */
    public static final String RESOURCE = "db/rdr229/p41-restart-changesets.txt";

    private P41RestartChangesets() { /* static */ }

    /** The ids in {@link #RESOURCE}, or the empty set when the resource is absent or lists nothing. */
    public static Set<String> fromResource() {
        try (InputStream in = P41RestartChangesets.class.getClassLoader().getResourceAsStream(RESOURCE)) {
            return in == null ? Set.of() : P35bChangesets.parse(in);
        } catch (IOException e) {
            return Set.of();
        }
    }

    /** {@link #fromResource} as the seam type {@link CompletionCheck} takes. */
    public static Supplier<Set<String>> resource() {
        return P41RestartChangesets::fromResource;
    }
}
