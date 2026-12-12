// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * nexus-azcro: the re-pins of a vendored library that cannot be walked forward from, as {@code scripts/vendor_dml_utils.py
 * --baseline-break} records them in {@code db/vendor/baseline-breaks.properties}, one line each:
 * {@code <library>.<old pin>=<new pin> changesets=<key>|<key>... <reason>}. An install made at the old pin has changesets the new tree no longer
 * carries under their id, author and file, so Liquibase cannot reconcile the two; {@link LibraryRetirement} reads this to
 * know that such an install is of a known old baseline, and which one (its retired schemas carry the old pin's first seven
 * characters). The line format is the script's {@code _BREAK_LINE}. Lines accumulate; with several for one library the
 * newest names the retired schemas (an install's own pin is not recorded in it, so an install older than the newest break is
 * named by that break's old pin, and the name says only that it is a retired install of this library).
 */
final class BaselineBreaks {

    private BaselineBreaks() { /* static */ }

    static final String BREAKS_RESOURCE = "db/vendor/baseline-breaks.properties";

    private static final Pattern LINE = Pattern.compile("^([a-z_]+)\\.([0-9a-f]{40})=([0-9a-f]{40}) changesets=(\\S+) (\\S.*)$");

    /**
     * One re-pin of {@code library} from {@code oldPin} to {@code newPin} that dropped or edited changesets the old pin applied.
     * {@code changesets} are those changesets as the tracking table keys them ({@code file::id::author}, file as Liquibase
     * stores it): what an install of {@code oldPin} can hold that the new tree lacks.
     */
    record Break(String library, String oldPin, String newPin, String reason, Set<String> changesets) {
        /** The old pin's first seven characters: what a retired name carries. */
        String oldShort() {
            return oldPin.substring(0, 7);
        }
    }

    /**
     * The breaks in {@code text}, in file order; comments and blank lines are skipped.
     *
     * @throws IllegalArgumentException on a line that is none of those, naming its number
     */
    static List<Break> parse(String text) {
        List<Break> out = new ArrayList<>();
        int n = 0;
        for (String line : text.split("\\R", -1)) {
            n++;
            if (line.isBlank() || line.startsWith("#")) {
                continue;
            }
            Matcher m = LINE.matcher(line);
            if (!m.matches()) {
                throw new IllegalArgumentException(BREAKS_RESOURCE + " line " + n
                    + " is not a baseline break (<library>.<old pin>=<new pin> changesets=<key>|<key> <reason>): " + line);
            }
            out.add(new Break(m.group(1), m.group(2), m.group(3), m.group(5).strip(),
                Set.copyOf(new LinkedHashSet<>(List.of(m.group(4).split("\\|"))))));
        }
        return out;
    }

    /** The bundled file's breaks. */
    static List<Break> bundled() {
        return parse(read(BREAKS_RESOURCE));
    }

    /**
     * Every break on record for {@code library}, oldest first (file order: a new break is appended). All of them, not only
     * the one that ends at the current pin: a break is recorded when a re-pin edits changesets, and a later clean re-pin
     * records nothing, so an install at a pin before the current one is still of a baseline the tree cannot walk from.
     */
    static List<Break> forLibrary(List<Break> breaks, String library) {
        return breaks.stream().filter(b -> b.library().equals(library)).toList();
    }

    private static String read(String resource) {
        try (InputStream in = BaselineBreaks.class.getClassLoader().getResourceAsStream(resource)) {
            if (in == null) {
                throw new IllegalStateException("no resource " + resource);
            }
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }
}
