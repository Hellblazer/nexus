// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.junit.jupiter.api.Test;

import java.util.List;

/**
 * nexus-azcro: no database. {@code baseline-breaks.properties} (written by {@code scripts/vendor_dml_utils.py --baseline-break})
 * is what tells the installer that an install it finds is of a baseline the vendored tree cannot walk forward from, and
 * which pin that baseline was: the retired schemas carry its first seven characters.
 */
class BaselineBreaksTest {

    private static final String OLD = "9196f4b1c28c326cf81626da182661cb9b364d55";
    private static final String NEW = "f0798cc957efa8082b2fe2afb5b27db39c4b3e70";
    private static final String OTHER = "5f088e27be178ada39c5f304cb7fe1235adcafc8";

    @Test
    void aLine_parsesAsTheVendorScriptWritesIt_commentsAndBlankLinesSkipped() {
        var breaks = BaselineBreaks.parse("# a header\n\n# another\ndml_utils." + OLD + "=" + NEW + " changesets=f.xml::004::a|f.xml::005::a renumbers the baseline: 004 is gone\n");
        assertThat(breaks).containsExactly(new BaselineBreaks.Break("dml_utils", OLD, NEW, "renumbers the baseline: 004 is gone",
            java.util.Set.of("f.xml::004::a", "f.xml::005::a")));
        assertThat(breaks.getFirst().oldShort()).isEqualTo("9196f4b");
    }

    @Test
    void aLineThatIsNotABreak_isRefused_withItsNumber() {
        for (String bad : List.of("dml_utils." + OLD + "=" + NEW, "dml_utils." + OLD + "=" + NEW + "  ", "dml_utils." + OLD + "=" + NEW + " a reason with no changesets", "dml_utils.abc=" + NEW + " r",
            "dml_utils." + OLD + "=short r", "no equals sign")) {
            assertThatThrownBy(() -> BaselineBreaks.parse("# h\n" + bad + "\n")).as(bad)
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("line 2");
        }
    }

    /**
     * Every break of the library, whatever pin it ends at: a later clean re-pin records nothing, so the current pin is not
     * the one a break names and an install at the older baseline must still be recognised.
     */
    @Test
    void forALibrary_returnsEveryBreakOfIt_inFileOrder_whateverPinItEndsAt() {
        var all = BaselineBreaks.parse("dml_utils." + OLD + "=" + NEW + " changesets=a::1::x r1\nddl_utils." + OTHER + "=" + NEW + " changesets=a::1::x r2\n"
            + "dml_utils." + OTHER + "=" + OLD + " changesets=a::1::x r3\n");
        assertThat(BaselineBreaks.forLibrary(all, "dml_utils")).extracting(BaselineBreaks.Break::reason).containsExactly("r1", "r3");
        assertThat(BaselineBreaks.forLibrary(all, "ddl_utils")).extracting(BaselineBreaks.Break::reason).containsExactly("r2");
        assertThat(BaselineBreaks.forLibrary(all, "other")).isEmpty();
    }

    /** The one break on record is the one this change makes: the pin dml_utils had before v1.26.0. */
    @Test
    void theBundledFile_recordsTheRetirementOf9196f4b() {
        var breaks = BaselineBreaks.forLibrary(BaselineBreaks.bundled(), "dml_utils");
        assertThat(breaks).as("non-vacuity: a break is on record for dml_utils").hasSize(1);
        assertThat(breaks.getFirst().oldPin()).isEqualTo(OLD);
        assertThat(breaks.getFirst().changesets()).as("the changesets a real 9196f4b install holds that the tree lacks")
            .contains("db/vendor/dml_utils/changes/changes.xml::004-create-domains::lee.horner",
                "db/vendor/dml_utils/changes/changes.xml::012-validate-four-column-ordered-key-check::hellblazer");
        assertThat(BaselineBreaks.forLibrary(BaselineBreaks.bundled(), "ddl_utils")).isEmpty();
    }

    @Test
    void aRetiredName_isTheNameThenTheOldPinsFirstSevenCharacters() {
        var brk = new BaselineBreaks.Break("dml_utils", OLD, NEW, "r", java.util.Set.of());
        assertThat(LibraryRetirement.retiredName("dml_utils_data", brk)).isEqualTo("dml_utils_data_retired_9196f4b");
        assertThat(LibraryRetirement.retiredName("dml_utils_databasechangeloglock", brk))
            .isEqualTo("dml_utils_databasechangeloglock_retired_9196f4b").hasSizeLessThan(64);
    }
}
