// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.tuples;

import dev.nexus.service.NexusService;
import org.junit.jupiter.api.Test;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * RDR-265 Phase 1 Step 1 (bead nexus-9hs8z.1): the {@code session/state} template and its
 * {@code replace_restarts_clock} field. The field is carried and validated here; the replace branch
 * that acts on it is Step 2 (nexus-9hs8z.2). Kept out of {@code TemplateRegistryTest}, which is over
 * the test size cap.
 */
class SessionStateTemplateTest {

    private static final long SWEEP_INTERVAL_SECONDS = NexusService.SWEEP_INTERVAL_HOURS * 3600L;
    private static final long CLAIM_LOG_TTL_SECONDS = 180L * 86_400L;

    private static TemplateRegistry boot() {
        return TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
    }

    /** A document that satisfies every condition of the flag: keys+nonce, not lock, take disabled. */
    private static Map<String, Object> flaggedDoc() {
        Map<String, Object> doc = new LinkedHashMap<>();
        doc.put("name", "probe/state");
        doc.put("keys", List.of("session"));
        doc.put("id_from", "keys+nonce");
        doc.put("take", new LinkedHashMap<>(Map.of("enabled", false)));
        doc.put("retention_seconds", 172_800L);
        doc.put("replace_restarts_clock", true);
        return doc;
    }

    private static String flaggedYaml(boolean flag) {
        return "name: probe/state\n"
                + "keys:\n  - session\n"
                + "id_from: keys+nonce\n"
                + "take:\n  enabled: false\n"
                + "retention_seconds: 172800\n"
                + (flag ? "replace_restarts_clock: true\n" : "");
    }

    private static TemplateRegistry loadOne(String yaml) {
        return TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("probe.yaml", yaml)))),
                CLAIM_LOG_TTL_SECONDS, SWEEP_INTERVAL_SECONDS);
    }

    // ── 1: loads from the list with the flag; the queue templates load without it ──

    @Test
    void sessionStateLoadsFromTheListWithTheFlagAndTheQueueTemplatesWithout() {
        TemplateRegistry registry = boot();
        TemplateSchema state = registry.byName("session/state");
        assertNotNull(state, "session/state is not on RESOURCE_TEMPLATE_PATHS");
        assertTrue(TemplateRegistry.RESOURCE_TEMPLATE_PATHS.contains("/tuples/templates/session-state.yaml"));
        assertTrue(state.replaceRestartsClock());
        assertEquals(List.of("session"), state.keys());
        assertEquals(TemplateSchema.IdFrom.KEYS_NONCE, state.idFrom());
        assertFalse(state.take().enabled());
        assertFalse(state.lock());
        assertEquals(172_800L, state.retentionSeconds());
        assertEquals(1024L, state.maxBodyBytes());
        assertEquals(300L, state.maxLiveRows());
        assertTrue(state.dimensions().values().stream().noneMatch(TemplateSchema.Dimension::required),
                "no dimension is required");

        int unflagged = 0;
        for (TemplateSchema t : registry.templates()) {
            if (!t.name().equals("session/state")) {
                assertFalse(t.replaceRestartsClock(), t.name() + " must default the flag to false");
                unflagged++;
            }
        }
        assertFalse(registry.byName("queue/<name>").replaceRestartsClock());
        assertFalse(registry.byName("aspects").replaceRestartsClock());
        assertTrue(unflagged >= 6, "non-vacuity: only " + unflagged + " unflagged templates examined");
    }

    // ── 2: resolves as a literal, never to board/<topic> or mailbox/<address> ─────

    @Test
    void sessionStateResolvesAsALiteral() {
        TemplateRegistry registry = boot();
        assertTrue(registry.byName("session/state").isLiteral());
        assertEquals("session/state", registry.resolve("session/state").name());
        assertFalse(registry.resolve("session/state").name().startsWith("board/"));
        assertFalse(registry.resolve("session/state").name().startsWith("mailbox/"));
        assertEquals("board/<topic>", registry.resolve("board/state").name());
        assertEquals("mailbox/<address>", registry.resolve("mailbox/state").name());
        assertNull(registry.resolve("session/other"), "the literal matches one subspace only");
    }

    // ── literal-before-parameterised resolution (resolveIn) ──────────────────────

    /** The parameterised template is listed FIRST, so a registry that resolved in file order would
     *  hand {@code a/b} to {@code a/<x>}; only literal precedence returns the literal. */
    @Test
    void aLiteralNameResolvesBeforeAParameterisedOneThatAlsoMatches() {
        String parameterised = "name: a/<x>\nkeys:\n  - x\nid_from: keys+nonce\n"
                + "take:\n  enabled: false\nretention_seconds: 3600\n";
        String literal = "name: a/b\nkeys:\n  - x\nid_from: keys+nonce\n"
                + "take:\n  enabled: false\nretention_seconds: 3600\n";
        TemplateRegistry registry = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test", List.of(
                        new TemplateRegistry.TemplateSource("param.yaml", parameterised),
                        new TemplateRegistry.TemplateSource("literal.yaml", literal)))),
                CLAIM_LOG_TTL_SECONDS, SWEEP_INTERVAL_SECONDS);
        assertEquals("a/b", registry.resolve("a/b").name());
        assertTrue(registry.resolve("a/b").isLiteral());
        assertEquals("a/<x>", registry.resolve("a/c").name());
        assertFalse(registry.resolve("a/c").isLiteral());
    }

    // ── 3: the parser refuses the flag at load in three cases ─────────────────────

    @Test
    void theParserAcceptsTheFlagOnAKeysNonceNonLockNonTakeTemplate() {
        TemplateSchema t = TemplateSchemaParser.parse("probe.yaml", flaggedDoc());
        assertTrue(t.replaceRestartsClock());
    }

    @Test
    void theFlagDefaultsToFalse() {
        Map<String, Object> doc = flaggedDoc();
        doc.remove("replace_restarts_clock");
        assertFalse(TemplateSchemaParser.parse("probe.yaml", doc).replaceRestartsClock());
        doc.put("replace_restarts_clock", false);
        assertFalse(TemplateSchemaParser.parse("probe.yaml", doc).replaceRestartsClock());
    }

    /** The refusal fires only on a true flag: an explicit false is accepted wherever the field is. */
    @Test
    void anExplicitFalseFlagIsAcceptedOnTemplatesThatRefuseTrue() {
        Map<String, Object> lock = flaggedDoc();
        lock.put("id_from", "keys");
        lock.put("lock", true);
        lock.put("take", new LinkedHashMap<>(Map.of("enabled", true, "max_lease_seconds", 900L)));
        lock.put("replace_restarts_clock", false);
        assertFalse(TemplateSchemaParser.parse("probe.yaml", lock).replaceRestartsClock());

        Map<String, Object> takeEnabled = flaggedDoc();
        takeEnabled.put("take", new LinkedHashMap<>(Map.of("enabled", true, "max_lease_seconds", 900L)));
        takeEnabled.put("replace_restarts_clock", false);
        assertFalse(TemplateSchemaParser.parse("probe.yaml", takeEnabled).replaceRestartsClock());

        Map<String, Object> keysOnly = flaggedDoc();
        keysOnly.put("id_from", "keys");
        keysOnly.put("replace_restarts_clock", false);
        assertFalse(TemplateSchemaParser.parse("probe.yaml", keysOnly).replaceRestartsClock());
    }

    @Test
    void theParserRefusesTheFlagWhenIdFromIsNotKeysPlusNonce() {
        for (String idFrom : List.of("keys", "keys+body")) {
            Map<String, Object> doc = flaggedDoc();
            doc.put("id_from", idFrom);
            var ex = assertThrows(TemplateRegistryException.class,
                    () -> TemplateSchemaParser.parse("probe.yaml", doc), idFrom);
            assertTrue(ex.getMessage().contains("probe.yaml"), ex.getMessage());
            assertTrue(ex.getMessage().contains("replace_restarts_clock"), ex.getMessage());
            assertTrue(ex.getMessage().contains("keys+nonce"), ex.getMessage());
        }
    }

    @Test
    void theParserRefusesTheFlagOnALockTemplate() {
        Map<String, Object> doc = flaggedDoc();
        doc.put("lock", true);
        var ex = assertThrows(TemplateRegistryException.class, () -> TemplateSchemaParser.parse("probe.yaml", doc));
        assertTrue(ex.getMessage().contains("replace_restarts_clock"), ex.getMessage());
        assertTrue(ex.getMessage().contains("lock: true"), ex.getMessage());
    }

    @Test
    void theParserRefusesTheFlagWhenTakeIsEnabled() {
        Map<String, Object> doc = flaggedDoc();
        doc.put("take", new LinkedHashMap<>(Map.of("enabled", true)));
        var ex = assertThrows(TemplateRegistryException.class, () -> TemplateSchemaParser.parse("probe.yaml", doc));
        assertTrue(ex.getMessage().contains("replace_restarts_clock"), ex.getMessage());
        assertTrue(ex.getMessage().contains("take.enabled: true"), ex.getMessage());
    }

    @Test
    void theParserRefusesANonBooleanFlag() {
        Map<String, Object> doc = flaggedDoc();
        doc.put("replace_restarts_clock", "yes");
        var ex = assertThrows(TemplateRegistryException.class, () -> TemplateSchemaParser.parse("probe.yaml", doc));
        assertTrue(ex.getMessage().contains("replace_restarts_clock"), ex.getMessage());
        assertTrue(ex.getMessage().contains("boolean"), ex.getMessage());
    }

    @Test
    void theRefusalSurfacesThroughTheRegistryLoad() {
        String yaml = flaggedYaml(true).replace("id_from: keys+nonce", "id_from: keys");
        assertThrows(TemplateRegistryException.class, () -> loadOne(yaml));
    }

    // ── 4: the boot check passes ─────────────────────────────────────────────────

    @Test
    void theBootCheckPassesWithTheNewTemplate() {
        TemplateRegistry registry = boot();
        // The claim log is 180 days by default: far above this template's 48 h plus one sweep interval.
        assertEquals(CLAIM_LOG_TTL_SECONDS, registry.effectiveClaimLogTtlSeconds("session/state"));
        assertTrue(registry.effectiveClaimLogTtlSeconds("session/state")
                > registry.byName("session/state").retentionSeconds() + SWEEP_INTERVAL_SECONDS);
    }

    // ── 6: registry() and the digest show the flag ───────────────────────────────

    @Test
    void theRegistrySnapshotShowsTheFlagForSessionStateOnly() {
        TemplateRegistry.Snapshot snap = boot().registry();
        TemplateSchema state = snap.templates().stream()
                .filter(t -> t.name().equals("session/state")).findFirst().orElseThrow();
        assertTrue(state.replaceRestartsClock());
        assertEquals(1, snap.templates().stream().filter(TemplateSchema::replaceRestartsClock).count());
    }

    @Test
    void theCanonicalMapCarriesTheFlagOnlyWhenTrue() {
        TemplateRegistry on = loadOne(flaggedYaml(true));
        TemplateRegistry off = loadOne(flaggedYaml(false));
        assertEquals(Boolean.TRUE, TemplateRegistry.toCanonicalMap(on.byName("probe/state")).get("replace_restarts_clock"));
        for (String existing : List.of("queue/<name>", "aspects", "board/<topic>", "mailbox/<address>", "lock/<resource>",
                "board/ci/<topic>")) {
            assertFalse(TemplateRegistry.toCanonicalMap(boot().byName(existing)).containsKey("replace_restarts_clock"),
                    existing + " keeps its canonical shape and so its digest contribution");
        }
        assertFalse(TemplateRegistry.toCanonicalMap(off.byName("probe/state")).containsKey("replace_restarts_clock"),
                "a template without the flag keeps the canonical shape it had before");
    }

    @Test
    void theDigestChangesWhenOnlyTheFlagChanges() {
        assertNotEquals(loadOne(flaggedYaml(true)).digest(), loadOne(flaggedYaml(false)).digest());
    }
}
