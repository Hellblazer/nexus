/* SPDX-License-Identifier: AGPL-3.0-or-later */
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-tu8wp.6 -- the boot-time parse of {@code NX_SEARCH_EXACT_MAX_ROWS}, the cardinality router's
 * threshold: default when unset, 0 disables the router, an in-range value is taken, and garbage or an
 * out-of-range value is refused loudly (the {@code NX_HNSW_MAX_SCAN_TUPLES} precedent).
 */
class PgSessionSearchExactMaxRowsTest {

    @Test
    void defaultsToTheMeasuredConstant_whenUnsetOrBlank() {
        assertThat(PgSession.searchExactMaxRows(null)).isEqualTo(PgSession.DEFAULT_SEARCH_EXACT_MAX_ROWS);
        assertThat(PgSession.searchExactMaxRows("   ")).isEqualTo(PgSession.DEFAULT_SEARCH_EXACT_MAX_ROWS);
        // RDR-227 (nexus-43ulx.35): 20000, the per-collection index build threshold, so a collection
        // leaves the exact scan at the row count where it gets its own index. It was 30000 (nexus-nqsa7).
        assertThat(PgSession.DEFAULT_SEARCH_EXACT_MAX_ROWS).isEqualTo(20_000);
        assertThat(PgSession.DEFAULT_SEARCH_EXACT_MAX_ROWS)
            .as("the router default equals the build default: no collection sits between them unindexed")
            .isEqualTo(PgSession.DEFAULT_SEARCH_PCI_BUILD_MIN_ROWS);
    }

    @Test
    void zeroDisablesTheRouter_andInRangeValuesAreTaken() {
        assertThat(PgSession.searchExactMaxRows("0")).isZero();
        assertThat(PgSession.searchExactMaxRows(" 2500 ")).isEqualTo(2_500);
        assertThat(PgSession.searchExactMaxRows("1")).isEqualTo(1);
        assertThat(PgSession.searchExactMaxRows(Integer.toString(PgSession.SEARCH_EXACT_MAX_ROWS_MAX)))
            .isEqualTo(PgSession.SEARCH_EXACT_MAX_ROWS_MAX);
    }

    @Test
    void garbageAndOutOfRangeValuesAreRefusedLoudly_namingTheVariable() {
        for (String bad : new String[] {"lots", "10k", "1.5", "-1", "-5",
                                        Integer.toString(PgSession.SEARCH_EXACT_MAX_ROWS_MAX + 1),
                                        "99999999999"}) {
            assertThatThrownBy(() -> PgSession.searchExactMaxRows(bad))
                .as("value %s", bad)
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("NX_SEARCH_EXACT_MAX_ROWS");
        }
    }

    @Test
    void theTestPinOverridesTheEnvValue_andResetRestoresIt() {
        int env = PgSession.searchExactMaxRows();
        try {
            PgSession.overrideSearchExactMaxRowsForTests(7);
            assertThat(PgSession.searchExactMaxRows()).isEqualTo(7);
            PgSession.overrideSearchExactMaxRowsForTests(0);
            assertThat(PgSession.searchExactMaxRows()).isZero();
        } finally {
            PgSession.resetSearchExactMaxRowsForTests();
        }
        assertThat(PgSession.searchExactMaxRows()).isEqualTo(env);
        assertThat(PgSession.startupSearchExactMaxRows()).isEqualTo(env);
    }

    /** nexus-qouqu.1.30: the partition bound of the filtered exact route, parsed the same way. */
    @Test
    void theFilteredExactBoundDefaultsParsesAndRefusesLoudly() {
        assertThat(PgSession.searchFilteredExactMaxRows(null)).isEqualTo(50_000);
        assertThat(PgSession.searchFilteredExactMaxRows("  ")).isEqualTo(50_000);
        assertThat(PgSession.searchFilteredExactMaxRows("0")).isZero();
        assertThat(PgSession.searchFilteredExactMaxRows(" 2500 ")).isEqualTo(2_500);
        for (String bad : new String[] {"lots", "-1", Integer.toString(PgSession.SEARCH_EXACT_MAX_ROWS_MAX + 1)}) {
            assertThatThrownBy(() -> PgSession.searchFilteredExactMaxRows(bad))
                .as("value %s", bad)
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("NX_SEARCH_FILTERED_EXACT_MAX_ROWS");
        }
    }
}
