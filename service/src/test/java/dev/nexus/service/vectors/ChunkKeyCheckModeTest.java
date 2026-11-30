// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the runtime mode of the chunk-metadata allow-list, parsed exactly as
 * {@link OwnerlessWriteMode} is: unset or blank is log-only, only an explicit {@code enforce} enforces, and an
 * unrecognised value fails the boot instead of silently choosing a mode.
 */
class ChunkKeyCheckModeTest {

    @AfterEach
    void restoreEnv() {
        ChunkKeyCheckMode.setEnvReaderForTests(null);
    }

    @Test
    void theEnvironmentVariableIsNamedAsTheLauncherAndGatesSetIt() {
        assertThat(ChunkKeyCheckMode.ENV).isEqualTo("NX_CHUNK_KEY_CHECK_MODE");
        assertThat(ChunkKeyCheckMode.LOG_ONLY.wire()).isEqualTo("log-only");
        assertThat(ChunkKeyCheckMode.ENFORCE.wire()).isEqualTo("enforce");
    }

    @Test
    void unsetAndBlankAreLogOnly_onlyAnExplicitEnforceEnforces() {
        assertThat(ChunkKeyCheckMode.parse(null)).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(ChunkKeyCheckMode.parse("")).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(ChunkKeyCheckMode.parse("   ")).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(ChunkKeyCheckMode.parse("log-only")).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(ChunkKeyCheckMode.parse(" LOG_ONLY ")).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(ChunkKeyCheckMode.parse("enforce")).isEqualTo(ChunkKeyCheckMode.ENFORCE);
        assertThat(ChunkKeyCheckMode.parse(" Enforce ")).isEqualTo(ChunkKeyCheckMode.ENFORCE);
    }

    @Test
    void anUnrecognisedValueFailsNamingTheVariable() {
        for (String bad : new String[] {"off", "true", "enforced", "1"}) {
            assertThatThrownBy(() -> ChunkKeyCheckMode.parse(bad))
                .as(bad).isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("NX_CHUNK_KEY_CHECK_MODE").hasMessageContaining("'" + bad + "'");
        }
    }

    @Test
    void fromEnvReadsTheSeamAndAnInvalidValueFailsThePolicyToo() {
        ChunkKeyCheckMode.setEnvReaderForTests(name -> null);
        assertThat(ChunkKeyCheckMode.fromEnv()).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(ChunkKeyCheckPolicy.fromEnv().mode()).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);

        ChunkKeyCheckMode.setEnvReaderForTests(name -> ChunkKeyCheckMode.ENV.equals(name) ? "enforce" : null);
        assertThat(ChunkKeyCheckPolicy.fromEnv().mode()).isEqualTo(ChunkKeyCheckMode.ENFORCE);

        ChunkKeyCheckMode.setEnvReaderForTests(name -> ChunkKeyCheckMode.ENV.equals(name) ? "off" : null);
        assertThatThrownBy(ChunkKeyCheckPolicy::fromEnv).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(ChunkKeyAllowlistCheck::new).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void thePolicyHoldsTheModeAndATestCanFlipIt() {
        var policy = new ChunkKeyCheckPolicy(ChunkKeyCheckMode.LOG_ONLY);
        assertThat(policy.mode()).isEqualTo(ChunkKeyCheckMode.LOG_ONLY);
        policy.set(ChunkKeyCheckMode.ENFORCE);
        assertThat(policy.mode()).isEqualTo(ChunkKeyCheckMode.ENFORCE);
    }

    @Test
    void theRefusalNamesAtMost100KeysAndSaysHowManyOffended_andLogOnlyReturnsNone() {
        java.util.Map<String, Object> meta = new java.util.LinkedHashMap<>();
        for (int i = 0; i < 150; i++) {
            meta.put("zz_key_" + String.format("%03d", i), "v");
        }
        meta.put("chunk_text_hash", "h");
        var enforce = new ChunkKeyAllowlistCheck(new ChunkKeyCheckPolicy(ChunkKeyCheckMode.ENFORCE));
        var refusal = enforce.observe("t", "code__capped__minilm-l6-v2-384__v1", "upsert-chunks",
            java.util.List.of(meta, meta), 2, null, null);
        assertThat(refusal).isNotNull();
        assertThat(refusal.keys()).hasSize(ChunkKeyAllowlistCheck.REFUSED_KEYS_MAX);
        assertThat(refusal.keysTotal()).isEqualTo(150);
        assertThat(refusal.refusedChunks()).isEqualTo(2);
        assertThat(refusal.requested()).isEqualTo(2);
        assertThat(refusal.keys().get(0).key()).isEqualTo("zz_key_000");

        var logOnly = new ChunkKeyAllowlistCheck(new ChunkKeyCheckPolicy(ChunkKeyCheckMode.LOG_ONLY));
        assertThat(logOnly.observe("t", "code__capped__minilm-l6-v2-384__v1", "upsert-chunks",
            java.util.List.of(meta), 1, null, null)).isNull();
    }

    /** A metadata map whose key iteration throws: forces observe's outer catch. */
    private static final class ExplodingMeta extends java.util.LinkedHashMap<String, Object> {
        @Override
        public java.util.Set<String> keySet() {
            throw new IllegalStateException("forced key iteration failure");
        }
    }

    @Test
    void aFailureOfTheCheckIsCounted_andBehavesIdenticallyInBothModes() {
        // Today the check fails OPEN in both modes: the write proceeds (null), a warn in enforce, a debug in log-only.
        // The counter is what an operator reads to see that enforce let something through unchecked.
        for (ChunkKeyCheckMode mode : ChunkKeyCheckMode.values()) {
            ChunkKeyAllowlistActivity.resetForTests();
            var check = new ChunkKeyAllowlistCheck(new ChunkKeyCheckPolicy(mode));
            assertThat(check.observe("t", "code__failed__minilm-l6-v2-384__v1", "upsert-chunks",
                java.util.List.of(new ExplodingMeta(), new ExplodingMeta()), 2, null, null))
                .as(mode.wire()).isNull();
            assertThat(ChunkKeyAllowlistActivity.checkFailedTotal()).as(mode.wire()).isEqualTo(1);
            assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).as(mode.wire()).isZero();
            assertThat(ChunkKeyAllowlistActivity.refusedTotal()).as(mode.wire()).isZero();
        }
    }

    @Test
    void theCheckedCounterCountsRequestsTheCheckExamined_notBypassOrEmptyOnes() {
        ChunkKeyAllowlistActivity.resetForTests();
        var check = new ChunkKeyAllowlistCheck(new ChunkKeyCheckPolicy(ChunkKeyCheckMode.LOG_ONLY));
        java.util.Map<String, Object> clean = java.util.Map.of("chunk_text_hash", "h");
        java.util.Map<String, Object> bad = java.util.Map.of("title", "t");
        check.observe("t", "code__checked__minilm-l6-v2-384__v1", "upsert-chunks", java.util.List.of(clean), 1, null, null);
        check.observe("t", "code__checked__minilm-l6-v2-384__v1", "upsert-chunks", java.util.List.of(bad), 1, null, null);
        check.observe("t", "code__checked__minilm-l6-v2-384__v1", "upsert-chunks", java.util.List.of(), 0, null, null);
        check.observe("t", "code__checked__minilm-l6-v2-384__v1", "upsert-chunks", null, 0, null, null);
        for (String prefix : ChunkKeyPlan.BYPASS_PREFIXES) {
            check.observe("t", prefix + "code__checked__minilm-l6-v2-384__v1", "upsert-chunks", java.util.List.of(bad), 1,
                null, null);
        }
        assertThat(ChunkKeyAllowlistActivity.checkedTotal()).as("two examined requests: one clean, one offending").isEqualTo(2);
        assertThat(ChunkKeyAllowlistActivity.wouldRefuseTotal()).isEqualTo(1);
    }
}
