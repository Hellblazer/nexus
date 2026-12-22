// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.Optional;

/**
 * RDR-270 (nexus-w47y6.19), the build gate of a partitioned search: a per-collection index (PCI) is an arm only when the anchor on it
 * records a build at {@code m = 16} and {@code ef_construction >= 200}. The D4 benchmark that turned the partition on ran on fresh 16/200
 * builds only, so an index built otherwise (32/200 of an engine up to 0.1.212, 16/128 of the unreleased first nexus-w47y6.1 build, 16/64 of
 * the legacy build) has no measurement behind it. Sam's ruling (2026-12-22, T2 {@code nexus/sam-rdr270-old-indexes-2026-12-22}): such an index
 * is not an arm, and the collection takes the route it takes with no PCI.
 *
 * <p>An anchor with no {@code build} field reads as unrecorded and fails: it is a legacy build, or an index adopted at the legacy pair
 * ({@link PciRedRemedy#recordable} writes nothing for it), and an index with no anchor at all (just built, the next pass writes it) fails
 * too. Nothing here reads the index's reloptions: the anchor is the record the engine holds, which a build, an adoption and a REINDEX write.
 */
final class PciBuildGate {

    private PciBuildGate() { }

    /** The {@code m} a partitioned search takes an index at. */
    static final int M = 16;

    /** The least {@code ef_construction} a partitioned search takes an index at (a 16/400 index of the red-canary remedy passes). */
    static final int MIN_EF_CONSTRUCTION = 200;

    /** Whether {@code build} is a recorded pair the gate takes. */
    static boolean passes(PciCatalog.BuildParams build) {
        return build != null && build.m() == M && build.efConstruction() >= MIN_EF_CONSTRUCTION;
    }

    /** Whether the index with this anchor is taken as an arm; no anchor fails. */
    static boolean passes(Optional<PciCatalog.Anchor> anchor) {
        return anchor.isPresent() && passes(anchor.get().buildParams());
    }

    /** What the gate read of the anchor, for a log line (no spaces): {@code 32/200} ({@code m/ef_construction}), {@code unrecorded} or {@code no_anchor}. */
    static String describe(Optional<PciCatalog.Anchor> anchor) {
        if (anchor.isEmpty()) {
            return "no_anchor";
        }
        PciCatalog.BuildParams b = anchor.get().buildParams();
        return b == null ? "unrecorded" : b.m() + "/" + b.efConstruction();
    }
}
