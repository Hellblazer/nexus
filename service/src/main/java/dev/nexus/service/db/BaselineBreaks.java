// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * nexus-azcro: the re-pins of a vendored library that cannot be walked forward from, as {@code scripts/vendor_dml_utils.py
 * --baseline-break} records them in {@code db/vendor/baseline-breaks.properties}, one line each:
 * {@code <library>.<old pin>=<new pin> <reason>}. An install made at the old pin has changesets the new tree no longer
 * carries under their id, author and file, so Liquibase cannot reconcile the two; {@link LibraryRetirement} reads this to
 * know that such an install is of a known old baseline, and which one (its retired schemas carry the old pin's first seven
 * characters). The line format is the script's {@code _BREAK_LINE}.
 */
final class BaselineBreaks {

    private BaselineBreaks() { /* static */ }

    static final String BREAKS_RESOURCE = "db/vendor/baseline-breaks.properties";
    static final String PINS_RESOURCE = "db/vendor/pins.properties";

    private static final Pattern LINE = Pattern.compile("^([a-z_]+)\\.([0-9a-f]{40})=([0-9a-f]{40}) (\\S.*)$");

    /** One re-pin of {@code library} from {@code oldPin} to {@code newPin} that dropped or edited changesets the old pin applied. */
    record Break(String library, String oldPin, String newPin, String reason) {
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
                    + " is not a baseline break (<library>.<old pin>=<new pin> <reason>): " + line);
            }
            out.add(new Break(m.group(1), m.group(2), m.group(3), m.group(4).strip()));
        }
        return out;
    }

    /** The bundled file's breaks. */
    static List<Break> bundled() {
        return parse(read(BREAKS_RESOURCE));
    }

    /** The breaks of {@code library} whose new pin is {@code pin}: the re-pins the pinned tree is the result of. */
    static List<Break> endingAt(List<Break> breaks, String library, String pin) {
        return breaks.stream().filter(b -> b.library().equals(library) && b.newPin().equals(pin)).toList();
    }

    /** The pinned revision of {@code library} ({@code db/vendor/pins.properties}). */
    static String pin(String library) {
        Properties pins = new Properties();
        try (InputStream in = BaselineBreaks.class.getClassLoader().getResourceAsStream(PINS_RESOURCE)) {
            if (in == null) {
                throw new IllegalStateException("no resource " + PINS_RESOURCE);
            }
            pins.load(in);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        String pin = pins.getProperty(library);
        if (pin == null) {
            throw new IllegalStateException(PINS_RESOURCE + " pins no revision of " + library);
        }
        return pin.strip();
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
