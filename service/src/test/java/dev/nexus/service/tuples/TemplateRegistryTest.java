// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.tuples;

import dev.nexus.service.NexusService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * nexus-em75s.3 — the RDR-205 tuple template registry: boot loader, boot-time
 * validator (including the claim-log-TTL boot check), and {@code registry()}.
 *
 * <p>The sweep interval used throughout is {@link NexusService#SWEEP_INTERVAL_HOURS}
 * (widened to public for exactly this test/loader, rather than mirrored — see the
 * javadoc on that field), converted to seconds, matching how {@code loadAtBoot}
 * will actually be called in production.
 */
class TemplateRegistryTest {

    private static final long SWEEP_INTERVAL_SECONDS = NexusService.SWEEP_INTERVAL_HOURS * 3600L;

    // ── real v1 resource templates ──────────────────────────────────────

    @Test
    void allV1ResourceTemplatesLoadAtBoot() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        assertEquals(List.of(TemplateRegistry.SOURCE_RESOURCES), registry.sources());
        List<String> names = registry.templates().stream().map(TemplateSchema::name).toList();
        // Sorted by name (load() sorts the final list): board,
        // lock, mailbox, queue -- RDR-211 Phase 1 Step 2 (bead nexus-rplay.8) added
        // board/<topic>, lock/<resource>, queue/<name> beside the RDR-205/208
        // templates.
        // RDR-220 added board/ci/<topic> (sorts after board/<topic>).
        // RDR-235 E3 added the literal aspects (sorts first).
        // nexus-onjvw retired ledger/<session_id>: it is not here, and not a resolvable subspace.
        // nexus-hczdo.2.1 (RDR-253 Phase 2 step 7) retired directory/<name> the same way.
        // RDR-265 (nexus-9hs8z.1) added the literal session/state (sorts after queue/<name>).
        assertEquals(List.of("aspects", "board/<topic>", "board/ci/<topic>", "lock/<resource>",
                "mailbox/<address>", "notice/memory/<project>", "queue/<name>", "session/state"), names);
        assertNull(TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS).resolve("ledger/some-session"),
                "the retired ledger subspace resolves to no template");
        assertNull(TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS).resolve("directory/some-name"),
                "the retired directory subspace resolves to no template");
    }

    @Test
    void resourceTemplatesMatchTheirRdrSpecifiedShape() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        // The pinned-key value set (nexus-em75s.36) and the optional/allow-listed dimensions
        // (nexus-d9k5h) the retired ledger/<session_id> carried are exercised, behaviourally, by
        // TupleRepositoryTest's probe-ro template; the bundled template that pins a key value
        // today is the literal aspects.
        TemplateSchema aspects = registry.templates().stream()
                .filter(t -> t.name().equals("aspects")).findFirst().orElseThrow();
        assertEquals(Set.of("queue"), Set.copyOf(aspects.keys()));
        assertEquals(List.of("aspects"), aspects.keyValues().get("queue"));
        assertTrue(aspects.take().enabled());
        assertEquals(TemplateSchema.IdFrom.KEYS_NONCE, aspects.idFrom());
        assertEquals(7_776_000L, aspects.retentionSeconds());

        TemplateSchema mailbox = registry.templates().stream()
                .filter(t -> t.name().equals("mailbox/<address>")).findFirst().orElseThrow();
        assertEquals(Set.of("to"), Set.copyOf(mailbox.keys()));
        assertTrue(mailbox.keyValues().isEmpty());
        assertTrue(mailbox.take().enabled());
        assertEquals(3L, mailbox.take().maxAttempts());
        assertEquals(900L, mailbox.take().maxLeaseSeconds());
        assertEquals(604_800L, mailbox.retentionSeconds());
        assertEquals(TemplateSchema.IdFrom.KEYS_NONCE, mailbox.idFrom());
        assertEquals(List.of("from"), mailbox.idDims());
        assertTrue(mailbox.dimensions().get("from").required());
        assertEquals(List.of("agent", "identity"), mailbox.dimensions().get("address_kind").values());
    }

    /**
     * nexus-mdbds.2.11 (RDR-239 Phase 2): every shipped template carries a doc block, and its
     * example went through the same checks out() applies (a classpath template whose doc or
     * example fails refuses to boot, so loading at all is the proof of validation). The
     * non-vacuity assert is the count: seven templates examined, none skipped.
     */
    @Test
    void everyShippedTemplateCarriesAValidatedDocBlock() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        List<TemplateSchema> templates = registry.templates();
        assertEquals(7, templates.size());
        int examined = 0;
        for (TemplateSchema t : templates) {
            TemplateDoc doc = t.doc();
            assertNotNull(doc, t.name() + " carries no doc block");
            assertFalse(doc.summary().isBlank(), t.name() + " has a blank doc summary");
            assertFalse(doc.writers() == null, t.name() + " has no writers key");
            assertFalse(doc.readers().isEmpty(), t.name() + " has no readers");
            TemplateDoc.Example ex = doc.example();
            assertNotNull(ex, t.name() + " carries no doc example");
            assertEquals(t.name(), registry.resolve(ex.subspace()).name(),
                    t.name() + "'s example subspace resolves to another template");
            examined++;
        }
        assertEquals(7, examined);
    }

    // ── registry() digest ───────────────────────────────────────────────

    @Test
    void registryDigestIsStableAcrossTwoLoads() {
        String d1 = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS).digest();
        String d2 = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS).digest();
        assertEquals(d1, d2);
        assertNotNull(d1);
    }

    @Test
    void registryDigestChangesWhenATemplateChanges() {
        String base = minimalTemplateYaml("session-log/<session_id>", 7_776_000L);
        String changed = minimalTemplateYaml("session-log/<session_id>", 7_000_000L);

        TemplateRegistry r1 = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("a.yaml", base)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);
        TemplateRegistry r2 = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("a.yaml", changed)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);

        assertNotEquals(r1.digest(), r2.digest());
    }

    @Test
    void registryDigestChangesWhenAKeyGainsAPinnedValueSet() {
        String unconstrained = minimalTemplateYaml("session-log/<session_id>", 100L);
        String constrained = """
                name: session-log/<session_id>
                keys:
                  agent_id:
                    values: [start, report]
                id_from: keys
                take:
                  enabled: false
                retention_seconds: 100
                """;

        TemplateRegistry r1 = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("a.yaml", unconstrained)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);
        TemplateRegistry r2 = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("a.yaml", constrained)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);

        assertNotEquals(r1.digest(), r2.digest());
    }

    /**
     * nexus-rplay.17 (code-review-expert finding 2): {@code toCanonicalMap} omitted
     * {@code lock} entirely, so two registries differing ONLY in one template's
     * {@code lock} value produced the SAME digest -- a client could never detect
     * that a template flipped from an ordinary out()/claim lifecycle to the
     * lock-flagged one (reset-on-expiry, ack refused) by comparing digests, the
     * whole point of the digest existing.
     */
    @Test
    void registryDigestChangesWhenLockFlagChanges() {
        String unlocked = minimalTemplateYaml("session-log/<session_id>", 100L);
        String locked = unlocked + "lock: true\n";

        TemplateRegistry r1 = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("a.yaml", unlocked)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);
        TemplateRegistry r2 = TemplateRegistry.load(
                List.of(new TemplateRegistry.SourceGroup("test",
                        List.of(new TemplateRegistry.TemplateSource("a.yaml", locked)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);

        assertNotEquals(r1.digest(), r2.digest());
    }

    @Test
    void registrySnapshotCarriesDigestSourcesAndTemplates() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        TemplateRegistry.Snapshot snap = registry.registry();
        assertEquals(registry.digest(), snap.digest());
        assertEquals(registry.sources(), snap.sources());
        assertEquals(registry.templates(), snap.templates());
    }

    // ── duplicate name ──────────────────────────────────────────────────

    @Test
    void duplicateTemplateNameFailsLoad() {
        String yaml = minimalTemplateYaml("session-log/<session_id>", 100L);
        var groups = List.of(new TemplateRegistry.SourceGroup("test", List.of(
                new TemplateRegistry.TemplateSource("first.yaml", yaml),
                new TemplateRegistry.TemplateSource("second.yaml", yaml))));
        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("second.yaml"), ex.getMessage());
        assertTrue(ex.getMessage().contains("duplicate"), ex.getMessage());
        assertTrue(ex.getMessage().contains("session-log/<session_id>"), ex.getMessage());
    }

    // ── empty parameter segment (load rule, verbatim from May) ─────────

    @Test
    void emptyParameterSegmentFailsLoad() {
        String yaml = minimalTemplateYaml("session-log/<>", 100L);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("bad.yaml", yaml))));
        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("bad.yaml"), ex.getMessage());
        assertTrue(ex.getMessage().contains("name"), ex.getMessage());
    }

    // ── a breaching template file names the file and field ─────────────

    @Test
    void breachingTemplateFileNamesFileAndField() {
        String yaml = """
                name: session-log/<session_id>
                keys:
                  - agent_id
                id_from: keys
                take:
                  enabled: false
                """; // retention_seconds missing
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("broken.yaml", yaml))));
        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("broken.yaml"), ex.getMessage());
        assertTrue(ex.getMessage().contains("retention_seconds"), ex.getMessage());
    }

    // ── boot-time claim-log-TTL check ───────────────────────────────────

    @Test
    void bootCheckPassesWhenLogTtlStrictlyExceedsRetentionPlusOneSweepInterval() {
        long retentionSeconds = 100L;
        long logTtlSeconds = retentionSeconds + SWEEP_INTERVAL_SECONDS + 1; // strictly greater
        String yaml = minimalTemplateYaml("session-log/<session_id>", retentionSeconds);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));
        TemplateRegistry registry = TemplateRegistry.load(groups, logTtlSeconds, SWEEP_INTERVAL_SECONDS);
        assertEquals(1, registry.templates().size());
    }

    @Test
    void bootCheckRefusesOnEquality() {
        long retentionSeconds = 100L;
        long logTtlSeconds = retentionSeconds + SWEEP_INTERVAL_SECONDS; // equality — must refuse
        String yaml = minimalTemplateYaml("session-log/<session_id>", retentionSeconds);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));
        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, logTtlSeconds, SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("session-log/<session_id>"), ex.getMessage());
        assertTrue(ex.getMessage().contains("refuses to boot"), ex.getMessage());
    }

    @Test
    void aSuffixRetentionAtOrAboveTheClaimLogTtlRefusesAtBootAndTheMessageNamesTheMax() {
        String yaml = minimalTemplateYaml("session-log/<session_id>", 100L) + "retention_by_suffix:\n  --owner: 5000\n";
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));
        // 100 s retention and a log TTL of 100 s + one sweep would pass without the suffix; with it the bar is 5000 s.
        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, 5000L + SWEEP_INTERVAL_SECONDS, SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("refuses to boot"), ex.getMessage());
        assertTrue(ex.getMessage().contains("5000"), "the message prints the longest retention, 5000: " + ex.getMessage());
        assertEquals(1, TemplateRegistry.load(groups, 5000L + SWEEP_INTERVAL_SECONDS + 1, SWEEP_INTERVAL_SECONDS).templates().size());
    }

    @Test
    void registryDigestChangesWhenATemplateGainsRetentionBySuffix() {
        String base = minimalTemplateYaml("session-log/<session_id>", 100L);
        TemplateRegistry r1 = TemplateRegistry.load(List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("a.yaml", base)))), DAYS(180), SWEEP_INTERVAL_SECONDS);
        TemplateRegistry r2 = TemplateRegistry.load(List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("a.yaml", base + "retention_by_suffix:\n  --owner: 200\n")))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);
        assertNotEquals(r1.digest(), r2.digest());
    }

    @Test
    void bootCheckRefusesWhenLogTtlIsShorter() {
        long retentionSeconds = 100L;
        long logTtlSeconds = retentionSeconds; // far short
        String yaml = minimalTemplateYaml("session-log/<session_id>", retentionSeconds);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));
        assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, logTtlSeconds, SWEEP_INTERVAL_SECONDS));
    }

    @Test
    void defaultClaimLogTtlPassesBootCheckForAllV1Templates() {
        // Exercised implicitly by allV1ResourceTemplatesLoadAtBoot (default TTL, no
        // NX_TUPLE_CLAIM_LOG_TTL_DAYS override), stated explicitly here for the record.
        // 6, not 3, since RDR-211 Phase 1 Step 2 (bead nexus-rplay.8) added
        // board/<topic>, lock/<resource>, queue/<name>; queue and lock declare their
        // own (shorter) claim_log_ttl_seconds, board declares none, and every one of
        // the six passes this same boot check.
        // 7 since RDR-220 added board/ci/<topic>, which declares no claim-log
        // override either.
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        // 8 since RDR-235 E3 added the literal aspects (its own 100-day claim-log TTL);
        // 7 again since nexus-onjvw retired ledger/<session_id>; 6 since nexus-hczdo.2.1 retired directory/<name>; 7 since RDR-264 added notice/memory/<project>;
        // 8 since nexus-9hs8z.1 added session/state (RDR-265).
        assertEquals(8, registry.templates().size());
    }

    @Test
    void ciBoardResolvesApartFromTheGeneralBoard() {
        // RDR-220: the three-segment CI board and the two-segment board never
        // collide, and the CI board carries its own cap and retention.
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        assertEquals("board/ci/<topic>", registry.resolve("board/ci/nexus-develop").name());
        assertEquals("board/<topic>", registry.resolve("board/ci-develop").name());
        assertEquals("board/<topic>", registry.resolve("board/ci").name());
        assertNull(registry.resolve("board/ci/bad topic"));
        TemplateSchema ci = registry.byName("board/ci/<topic>");
        assertEquals(Long.valueOf(5000), ci.maxLiveRows());
        assertEquals(259200L, ci.retentionSeconds());
        assertEquals(Long.valueOf(1024), ci.maxBodyBytes());
        assertFalse(ci.take().enabled());
    }

    @Test
    void claimLogTtlDaysEnvNonIntegerIsRejected() {
        assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.loadAtBoot(null, "not-a-number", SWEEP_INTERVAL_SECONDS));
    }

    @Test
    void claimLogTtlDaysEnvNonPositiveIsRejected() {
        assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.loadAtBoot(null, "0", SWEEP_INTERVAL_SECONDS));
    }

    // ── per-template claim_log_ttl_seconds boot check (RDR-211 Phase 1 Step 1,
    //    bead nexus-rplay.6) ──────────────────────────────────────────────

    @Test
    void templateOwnClaimLogTtl_shorterThanEngineDefault_butAboveOwnRetentionPlusSweep_boots() {
        long retentionSeconds = 100L;
        long registryDefault = DAYS(180);
        long ownTtl = retentionSeconds + SWEEP_INTERVAL_SECONDS + 1; // strictly greater than the ceiling
        String yaml = minimalTemplateYamlWithClaimLogTtl("queue/<name>", retentionSeconds, ownTtl);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));

        TemplateRegistry registry = TemplateRegistry.load(groups, registryDefault, SWEEP_INTERVAL_SECONDS);

        assertEquals(1, registry.templates().size());
        assertEquals(ownTtl, registry.effectiveClaimLogTtlSeconds("queue/<name>"));
    }

    @Test
    void templateWithNoClaimLogTtlOverride_usesTheEngineDefaultForBootCheckAndAtRuntime() {
        long retentionSeconds = 100L;
        long registryDefault = retentionSeconds + SWEEP_INTERVAL_SECONDS + 1;
        String yaml = minimalTemplateYaml("session-log/<session_id>", retentionSeconds);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));

        TemplateRegistry registry = TemplateRegistry.load(groups, registryDefault, SWEEP_INTERVAL_SECONDS);

        assertEquals(registryDefault, registry.effectiveClaimLogTtlSeconds("session-log/<session_id>"));
    }

    @Test
    void templateOwnClaimLogTtl_equalToOwnRetentionPlusSweep_refusesOnEquality_namesTemplate() {
        long retentionSeconds = 100L;
        long ownTtl = retentionSeconds + SWEEP_INTERVAL_SECONDS; // equality -- must refuse
        String yaml = minimalTemplateYamlWithClaimLogTtl("queue/<name>", retentionSeconds, ownTtl);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));

        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("queue/<name>"), ex.getMessage());
        assertTrue(ex.getMessage().contains("refuses to boot"), ex.getMessage());
    }

    @Test
    void templateOwnClaimLogTtl_belowOwnRetentionPlusSweep_refusesNamingTemplate() {
        long retentionSeconds = 100L;
        long ownTtl = retentionSeconds; // far short of retention + sweep
        String yaml = minimalTemplateYamlWithClaimLogTtl("queue/<name>", retentionSeconds, ownTtl);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));

        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("queue/<name>"), ex.getMessage());
    }

    /**
     * A template may only SHORTEN the engine's claim-log TTL, never lengthen it
     * (RDR-211 Scale and Limits item 6's own wording, and the Test Plan's "must
     * not exceed the engine default"). Refused even though this template's own
     * value would otherwise pass the retention-vs-TTL relation easily.
     */
    @Test
    void templateOwnClaimLogTtl_aboveEngineDefault_refused_mayOnlyShorten() {
        long retentionSeconds = 100L;
        long registryDefault = DAYS(1);
        long ownTtl = registryDefault + 1; // one second longer than the engine default
        String yaml = minimalTemplateYamlWithClaimLogTtl("queue/<name>", retentionSeconds, ownTtl);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));

        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, registryDefault, SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("queue/<name>"), ex.getMessage());
        assertTrue(ex.getMessage().contains("claim_log_ttl_seconds"), ex.getMessage());
    }

    @Test
    void templateOwnClaimLogTtl_equalToEngineDefault_boots_shorteningIsNotRequiredToBeStrict() {
        long retentionSeconds = 100L;
        long registryDefault = DAYS(1);
        String yaml = minimalTemplateYamlWithClaimLogTtl("queue/<name>", retentionSeconds, registryDefault);
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("t.yaml", yaml))));

        TemplateRegistry registry = TemplateRegistry.load(groups, registryDefault, SWEEP_INTERVAL_SECONDS);

        assertEquals(registryDefault, registry.effectiveClaimLogTtlSeconds("queue/<name>"));
    }

    // ── lock + max_attempts is a boot-time refusal (RDR-211 Approach item 5: a
    //    lock must never dead-letter) ────────────────────────────────────────

    /**
     * nexus-rplay.17 (code-review-expert finding 3): nothing refused a template
     * declaring BOTH {@code lock: true} and {@code take.max_attempts} -- a
     * combination that is a contradiction by the RDR's own words (lock.yaml's own
     * comment: "max_attempts intentionally OMITTED ... the engine treats an absent
     * max_attempts as unbounded, so a lock never dead-letters on a crashed
     * holder's repeated lease lapses"). A template shipping both would dead-letter
     * a lock holder's crashed lease after N lapses, then refuse {@code ack} on it
     * forever (the lock flag's own {@code ack}-refusal invariant), stranding the
     * resource with no way back to available until the sweep purges it.
     */
    @Test
    void lockTemplateWithMaxAttemptsRefusesBootNamingTemplateAndBothFields() {
        String yaml = """
                name: lock/<resource>
                keys:
                  - resource
                id_from: keys
                take:
                  enabled: true
                  max_attempts: 3
                  max_lease_seconds: 900
                retention_seconds: 604800
                lock: true
                """;
        var groups = List.of(new TemplateRegistry.SourceGroup("test",
                List.of(new TemplateRegistry.TemplateSource("bad-lock.yaml", yaml))));

        var ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains("lock/<resource>"), ex.getMessage());
        assertTrue(ex.getMessage().contains("lock"), ex.getMessage());
        assertTrue(ex.getMessage().contains("max_attempts"), ex.getMessage());
    }

    /** The shipped {@code lock.yaml} declares {@code lock: true} and no {@code
     *  max_attempts} at all -- must boot cleanly under the new cross-field check. */
    @Test
    void shippedLockTemplateDeclaresNoMaxAttemptsAndBoots() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        TemplateSchema lock = registry.byName("lock/<resource>");
        assertNotNull(lock);
        assertTrue(lock.lock());
        assertNull(lock.take().maxAttempts());
    }

    @Test
    void byName_unknownTemplate_returnsNull() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        assertNull(registry.byName("bogus/<name>"));
    }

    // ── literal-before-template resolution (May load rule) ─────────────

    @Test
    void literalNameIsLookedUpBeforeTemplates() {
        String literal = minimalTemplateYaml("session-log/fixed", 100L);
        String templated = minimalTemplateYaml("session-log/<session_id>", 100L);
        var groups = List.of(new TemplateRegistry.SourceGroup("test", List.of(
                new TemplateRegistry.TemplateSource("literal.yaml", literal),
                new TemplateRegistry.TemplateSource("templated.yaml", templated))));
        TemplateRegistry registry = TemplateRegistry.load(groups, DAYS(180), SWEEP_INTERVAL_SECONDS);

        TemplateSchema resolved = registry.resolve("session-log/fixed");
        assertNotNull(resolved);
        assertEquals("session-log/fixed", resolved.name());
        assertTrue(resolved.isLiteral());

        TemplateSchema resolvedOther = registry.resolve("session-log/some-session-id");
        assertNotNull(resolvedOther);
        assertEquals("session-log/<session_id>", resolvedOther.name());

        assertNull(registry.resolve("mailbox/x"));
    }

    // ── RDR-235 E3 (bead nexus-5r2sc.2.4): the literal aspects template ──

    /** The first one-segment literal name ever resolved: no "/" in the name, so
     *  {@code resolve} must find it by the literal lookup, not a segment match. */
    @Test
    void aspectsOneSegmentLiteralNameResolves() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        TemplateSchema resolved = registry.resolve("aspects");
        assertNotNull(resolved, "a one-segment literal name must resolve");
        assertEquals("aspects", resolved.name());
        assertTrue(resolved.isLiteral());
        assertNull(registry.resolve("aspects/x"), "the literal is not a prefix of other names");
        assertNull(registry.resolve("aspectsx"));
    }

    @Test
    void aspectsTemplateMatchesItsRdrSpecifiedShape() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        TemplateSchema aspects = registry.byName("aspects");
        assertNotNull(aspects);
        assertEquals(List.of("queue"), aspects.keys());
        assertEquals(List.of("aspects"), aspects.keyValues().get("queue"));
        assertEquals(TemplateSchema.IdFrom.KEYS_NONCE, aspects.idFrom());
        assertTrue(aspects.dimensions().isEmpty());
        assertTrue(aspects.idDims().isEmpty());
        assertTrue(aspects.take().enabled());
        assertEquals(6L, aspects.take().maxAttempts());
        assertEquals(900L, aspects.take().maxLeaseSeconds());
        // Added to the RDR's literal block by this bead (fix-check item 3): the
        // worker's inp claims and renews send no lease_s.
        assertEquals(600L, aspects.take().defaultLeaseSeconds());
        assertEquals(7_776_000L, aspects.retentionSeconds());
        assertEquals(Long.valueOf(10_000L), aspects.maxLiveRows());
        assertEquals(Long.valueOf(8_640_000L), aspects.claimLogTtlSeconds());
        assertFalse(aspects.lock());
    }

    /** Scenario 20: the engine boots with aspects.yaml at 100 days and refuses at 99. */
    @Test
    void aspectsClaimLogTtlBootCheck_bootsAt100Days_refusesAt99NamingTheVariable() {
        TemplateRegistry at100 = TemplateRegistry.loadAtBoot(null, "100", SWEEP_INTERVAL_SECONDS);
        // The resolved value, not the env var alone: the template's own TTL is in force.
        assertEquals(8_640_000L, at100.effectiveClaimLogTtlSeconds("aspects"));
        assertTrue(at100.effectiveClaimLogTtlSeconds("aspects") > 7_776_000L + SWEEP_INTERVAL_SECONDS,
                "must exceed retention plus one sweep interval (7,797,600 s)");

        TemplateRegistryException ex = assertThrows(TemplateRegistryException.class,
                () -> TemplateRegistry.loadAtBoot(null, "99", SWEEP_INTERVAL_SECONDS));
        assertTrue(ex.getMessage().contains(TemplateRegistry.CLAIM_LOG_TTL_DAYS_ENV), ex.getMessage());
        assertTrue(ex.getMessage().contains("NX_TUPLE_CLAIM_LOG_TTL_DAYS"), ex.getMessage());
        assertTrue(ex.getMessage().contains("aspects"), ex.getMessage());
    }

    @Test
    void aspectsClaimLogTtlUnsetEngineDefaultPasses() {
        // Unset is 180 days, above the template's 100: boots, and the template's own value wins.
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        assertEquals(8_640_000L, registry.effectiveClaimLogTtlSeconds("aspects"));
    }

    // ── address grammar (RDR-205 follow-on, nexus-mvfm9) ───────────────

    /**
     * Before this fix, {@code resolve} accepted ANY non-empty segment count
     * match for a {@code <param>} segment regardless of its content -- an
     * empty address ({@code "mailbox/"} splits to {@code ["mailbox", ""]},
     * still two segments) or one carrying bytes outside the address grammar
     * ({@code "mailbox/bad name!"} -- space and {@code !} unescaped) both
     * matched {@code mailbox/<address>} and resolved to a live template.
     */
    @Test
    void malformedAddressSegmentDoesNotResolve() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        assertNull(registry.resolve("mailbox/"), "empty address segment must not resolve");
        assertNull(registry.resolve("mailbox/bad name!"), "space/! outside the address grammar must not resolve");
        assertNull(registry.resolve("mailbox/has/extra/slash"), "wrong segment count must not resolve");
    }

    @Test
    void wellFormedAddressSegmentsResolve() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
        for (String address : List.of("a", "agent-7", "agent_7", "a7078835292d7bf5e",
                "01B4US6j2L9sUipcMuYYJoDr", "instance.name")) {
            TemplateSchema resolved = registry.resolve("mailbox/" + address);
            assertNotNull(resolved, "address '" + address + "' should resolve");
            assertEquals("mailbox/<address>", resolved.name());
        }
    }

    // ── NX_TUPLE_TEMPLATE_DIR second source ─────────────────────────────

    @Test
    void templateDirAddsASecondSourceListedByRegistry(@TempDir Path dir) throws IOException {
        Path extra = dir.resolve("extra.yaml");
        Files.writeString(extra, minimalTemplateYaml("test/<id>", 100L), StandardCharsets.UTF_8);

        TemplateRegistry registry = TemplateRegistry.loadAtBoot(dir.toString(), null, SWEEP_INTERVAL_SECONDS);

        assertEquals(2, registry.sources().size());
        assertEquals(TemplateRegistry.SOURCE_RESOURCES, registry.sources().get(0));
        assertTrue(registry.sources().get(1).startsWith("directory:"), registry.sources().get(1));
        // 7, not 4: RDR-211 Phase 1 Step 2 (bead nexus-rplay.8) added board/<topic>,
        // lock/<resource>, queue/<name> beside the three bundled resource templates;
        // 8 since RDR-220 added board/ci/<topic>; 9 since RDR-235 E3 added aspects;
        // 8 again since nexus-onjvw retired ledger/<session_id>; 7 since nexus-hczdo.2.1 retired directory/<name>; 8 since RDR-264 added notice/memory/<project>;
        // 9 since nexus-9hs8z.1 added session/state (RDR-265).
        assertEquals(9, registry.templates().size());
        assertTrue(registry.templates().stream().anyMatch(t -> t.name().equals("test/<id>")));
    }

    @Test
    void unsetTemplateDirReportsResourcesSourceOnly() {
        TemplateRegistry registry = TemplateRegistry.loadAtBoot("", null, SWEEP_INTERVAL_SECONDS);
        assertEquals(List.of(TemplateRegistry.SOURCE_RESOURCES), registry.sources());
    }

    @Test
    void templateDirPointingAtANonDirectoryIsABreach() throws IOException {
        Path notADir = Files.createTempFile("nexus-em75s3-", ".txt");
        try {
            assertThrows(TemplateRegistryException.class,
                    () -> TemplateRegistry.loadAtBoot(notADir.toString(), null, SWEEP_INTERVAL_SECONDS));
        } finally {
            Files.deleteIfExists(notADir);
        }
    }

    // ── doc block (bead nexus-mdbds.2.10, RDR-239) ──────────────────────────────

    /** A take-less template with keys+nonce ids, one key, one enumerated dimension, and a doc
     *  block whose example is valid. Pieces vary per test through the placeholders. */
    private static String docTemplateYaml(String name, String exampleSubspace, String exampleBody) {
        return "name: " + name + "\n"
                + "keys:\n"
                + "  - k\n"
                + "dimensions:\n"
                + "  d:\n"
                + "    type: string\n"
                + "    values: [one, two]\n"
                + "id_from: keys+nonce\n"
                + "take:\n"
                + "  enabled: false\n"
                + "retention_seconds: 100\n"
                + "doc:\n"
                + "  summary: A probe template.\n"
                + "  writers: []\n"
                + "  readers:\n"
                + "    - Unverified: nobody reads it\n"
                + "  fields:\n"
                + "    k: the key\n"
                + "    d:\n"
                + "      one: first\n"
                + "      two: second\n"
                + "  body: free text\n"
                + "  example:\n"
                + "    subspace: " + exampleSubspace + "\n"
                + "    nonce: n1\n"
                + "    keys:\n"
                + "      k: 3889972\n"
                + "    dims:\n"
                + "      d: one\n"
                + "    body: " + exampleBody + "\n"
                + "  see_also:\n"
                + "    - RDR-239\n";
    }

    private static final String GOOD_DOC_TEMPLATE = docTemplateYaml("alpha/<x>", "alpha/thing", "hello");

    private static TemplateRegistry loadGroup(String label, String... yamls) {
        List<TemplateRegistry.TemplateSource> files = new java.util.ArrayList<>();
        for (int i = 0; i < yamls.length; i++) {
            files.add(new TemplateRegistry.TemplateSource("f" + i + ".yaml", yamls[i]));
        }
        return TemplateRegistry.load(List.of(new TemplateRegistry.SourceGroup(label, files)),
                DAYS(180), SWEEP_INTERVAL_SECONDS);
    }

    private static TemplateRegistryException refusedAtBoot(String... yamls) {
        return assertThrows(TemplateRegistryException.class,
                () -> loadGroup(TemplateRegistry.SOURCE_RESOURCES, yamls));
    }

    @Test
    void validDocWithAnExampleLoadsKeepsTheDocAndReadsExampleScalarsAsStrings() {
        TemplateRegistry r = loadGroup(TemplateRegistry.SOURCE_RESOURCES, GOOD_DOC_TEMPLATE);
        TemplateDoc d = r.byName("alpha/<x>").doc();
        assertNotNull(d);
        assertEquals(List.of(), d.writers());
        assertEquals("3889972", d.example().keys().get("k"), "a digit-only YAML scalar is a string here");
        assertEquals(Map.of("one", "first", "two", "second"), d.fields().get("d"));
    }

    @Test
    void exampleSubspaceResolvingToAnotherTemplateIsRefusedNamingBothTemplates() {
        String other = minimalTemplateYaml("beta/<y>", 100L);
        TemplateRegistryException ex = refusedAtBoot(docTemplateYaml("alpha/<x>", "beta/thing", "hello"), other);
        assertTrue(ex.getMessage().contains("alpha/<x>"), ex.getMessage());
        assertTrue(ex.getMessage().contains("beta/<y>"), ex.getMessage());
        assertEquals("doc.example.subspace", ex.field());
    }

    @Test
    void exampleSubspaceResolvingToNoTemplateIsRefused() {
        TemplateRegistryException ex = refusedAtBoot(docTemplateYaml("alpha/<x>", "gamma/thing", "hello"));
        assertEquals("doc.example.subspace", ex.field());
        assertTrue(ex.getMessage().contains("alpha/<x>"), ex.getMessage());
    }

    @Test
    void exampleSubspaceOverTheSubspaceLimitIsRefusedNamingTheField() {
        TemplateRegistryException ex = refusedAtBoot(
                docTemplateYaml("alpha/<x>", "alpha/" + "y".repeat(257), "hello"));
        assertEquals("doc.example.subspace", ex.field());
    }

    @Test
    void exampleWithoutANonceOnAKeysPlusNonceTemplateIsRefusedNamingNonce() {
        TemplateRegistryException ex = refusedAtBoot(GOOD_DOC_TEMPLATE.replace("    nonce: n1\n", ""));
        assertEquals("doc.example.nonce", ex.field());
        assertTrue(ex.getMessage().contains("alpha/<x>"), ex.getMessage());
    }

    /**
     * Runs {@link TupleShapeValidator#validateOut} on the very input {@code yaml}'s example
     * carries, and asserts the boot refusal names {@code expectedField} and quotes that
     * exception's message verbatim. A copy of the checks inside TemplateRegistry that kept the
     * same field and the same words would still fail this if its text ever diverged. This is
     * not a mutation test: it pins the boot check to the validator's own wording, not to the
     * fact that it calls the validator.
     */
    private static void assertRefusalQuotesTheSharedValidator(String yaml, Map<String, String> keys,
                                                              Map<String, String> dims, String body, String nonce,
                                                              String expectedField) {
        TemplateSchema t = loadGroup("directory:/probe", yaml).byName("alpha/<x>");
        RuntimeException fromValidator = assertThrows(RuntimeException.class,
                () -> TupleShapeValidator.validateOut(t, keys, dims, body, nonce, false), expectedField);
        TemplateRegistryException ex = refusedAtBoot(yaml);
        assertEquals(expectedField, ex.field());
        assertTrue(ex.getMessage().contains("alpha/<x>"), ex.getMessage());
        assertTrue(ex.getMessage().contains(fromValidator.getMessage()),
                "boot refusal '" + ex.getMessage() + "' must contain the validator's '"
                        + fromValidator.getMessage() + "'");
    }

    @Test
    void exampleShapeFailureIsRefusedNamingTheFieldThroughTheSharedValidator() {
        assertRefusalQuotesTheSharedValidator(GOOD_DOC_TEMPLATE.replace("      d: one\n", "      d: three\n"),
                Map.of("k", "3889972"), Map.of("d", "three"), "hello", "n1", "doc.example.dims.d");
        assertRefusalQuotesTheSharedValidator(
                GOOD_DOC_TEMPLATE.replace("      k: 3889972\n", "      k: \" \"\n"),
                Map.of("k", " "), Map.of("d", "one"), "hello", "n1", "doc.example.keys.k");
        assertRefusalQuotesTheSharedValidator(
                GOOD_DOC_TEMPLATE.replace("      k: 3889972\n", "      k: v\n      extra: v\n"),
                Map.of("k", "v", "extra", "v"), Map.of("d", "one"), "hello", "n1", "doc.example.keys.extra");
        assertRefusalQuotesTheSharedValidator(
                GOOD_DOC_TEMPLATE.replace("      d: one\n", "      d: one\n      zed: v\n"),
                Map.of("k", "3889972"), Map.of("d", "one", "zed", "v"), "hello", "n1", "doc.example.dims.zed");
        assertRefusalQuotesTheSharedValidator(GOOD_DOC_TEMPLATE.replace("    nonce: n1\n", ""),
                Map.of("k", "3889972"), Map.of("d", "one"), "hello", null, "doc.example.nonce");
    }

    /**
     * A stray example dimension that shares a declared key's name is labelled by where the
     * value sits in the example, not by the template's declarations: {@code dims.k}, not
     * {@code keys.k}. When the key itself is the faulty one, the key half of the validator
     * fires first and the label stays {@code keys.k}.
     */
    @Test
    void aStrayExampleDimensionSharingAKeyNameIsLabelledDimsNotKeys() {
        assertRefusalQuotesTheSharedValidator(
                GOOD_DOC_TEMPLATE.replace("      d: one\n", "      d: one\n      k: v\n"),
                Map.of("k", "3889972"), Map.of("d", "one", "k", "v"), "hello", "n1", "doc.example.dims.k");
        assertRefusalQuotesTheSharedValidator(
                GOOD_DOC_TEMPLATE.replace("      d: one\n", "      d: one\n      k: v\n")
                        .replace("      k: 3889972\n", "      k: \" \"\n"),
                Map.of("k", " "), Map.of("d", "one", "k", "v"), "hello", "n1", "doc.example.keys.k");
    }

    @Test
    void exampleSizeFailureIsRefusedNamingTheFieldThroughTheSharedValidator() {
        String longKey = "v".repeat(257);
        assertRefusalQuotesTheSharedValidator(
                GOOD_DOC_TEMPLATE.replace("      k: 3889972\n", "      k: " + longKey + "\n"),
                Map.of("k", longKey), Map.of("d", "one"), "hello", "n1", "doc.example.keys.k");
        String longBody = "b".repeat(280);
        assertRefusalQuotesTheSharedValidator(
                docTemplateYaml("alpha/<x>", "alpha/thing", longBody)
                        .replace("retention_seconds: 100\n", "retention_seconds: 100\nmax_body_bytes: 5\n"),
                Map.of("k", "3889972"), Map.of("d", "one"), longBody, "n1", "doc.example.body");
    }

    /**
     * One edit per doc part (and per example field), each a valid document that differs from
     * {@link #GOOD_DOC_TEMPLATE} in exactly that part. RDR-239 S4 Q2: a doc-only edit changes the
     * registry digest, for every part, so "the digest changes whenever a template file changes"
     * holds. The seven parts are summary, writers, readers, fields, body, example, see_also.
     */
    static java.util.stream.Stream<org.junit.jupiter.params.provider.Arguments> docPartEdits() {
        String g = GOOD_DOC_TEMPLATE;
        return java.util.stream.Stream.of(
                org.junit.jupiter.params.provider.Arguments.of("summary",
                        g.replace("A probe template.", "A probe templatf.")),
                org.junit.jupiter.params.provider.Arguments.of("writers",
                        g.replace("  writers: []\n", "  writers:\n    - someone\n")),
                org.junit.jupiter.params.provider.Arguments.of("readers",
                        g.replace("nobody reads it", "nobody reads it!")),
                org.junit.jupiter.params.provider.Arguments.of("fields (description)",
                        g.replace("    k: the key\n", "    k: the keyy\n")),
                org.junit.jupiter.params.provider.Arguments.of("fields (value map meaning)",
                        g.replace("      one: first\n", "      one: firsT\n")),
                org.junit.jupiter.params.provider.Arguments.of("body",
                        g.replace("body: free text", "body: free texT")),
                org.junit.jupiter.params.provider.Arguments.of("example.subspace",
                        g.replace("subspace: alpha/thing", "subspace: alpha/thing2")),
                org.junit.jupiter.params.provider.Arguments.of("example.nonce",
                        g.replace("nonce: n1", "nonce: n2")),
                org.junit.jupiter.params.provider.Arguments.of("example.keys",
                        g.replace("k: 3889972", "k: 3889973")),
                org.junit.jupiter.params.provider.Arguments.of("example.dims",
                        g.replace("      d: one\n    body", "      d: two\n    body")),
                org.junit.jupiter.params.provider.Arguments.of("example.body",
                        g.replace("body: hello", "body: hellp")),
                org.junit.jupiter.params.provider.Arguments.of("see_also",
                        g.replace("- RDR-239", "- RDR-240")));
    }

    @org.junit.jupiter.params.ParameterizedTest(name = "a doc-only edit to {0} changes the digest")
    @org.junit.jupiter.params.provider.MethodSource("docPartEdits")
    void docBlockEntersTheDigestSoADocOnlyChangeChangesIt(String part, String edited) {
        String base = loadGroup("test", GOOD_DOC_TEMPLATE).digest();
        assertNotEquals(GOOD_DOC_TEMPLATE, edited, "the edit for " + part + " must change the file");
        assertNotEquals(base, loadGroup("test", edited).digest(), "digest unmoved by an edit to " + part);
    }

    @Test
    void theDigestIsStableForOneDocAndDropsWithoutIt() {
        String withDoc = GOOD_DOC_TEMPLATE;
        String withoutDoc = withDoc.substring(0, withDoc.indexOf("doc:\n"));
        String base = loadGroup("test", withDoc).digest();
        assertNotEquals(base, loadGroup("test", withoutDoc).digest());
        assertEquals(base, loadGroup("test", withDoc).digest());
    }

    /**
     * Behaviour, not case names: the doc block's canonical form (what the digest hashes) carries
     * all seven parts, and the edits in {@link #docPartEdits} between them move every one of
     * those seven entries and move the digest each time. A part the canonical form drops (a
     * {@code m.put} removed from {@code docCanonicalMap}) leaves the form short of seven; a part
     * with no edit leaves one entry that nothing moves.
     */
    @SuppressWarnings("unchecked")
    @Test
    void theDocPartsListCoversEverySevenParts() {
        java.util.Set<String> sevenParts = new java.util.TreeSet<>(
                List.of("summary", "writers", "readers", "fields", "body", "example", "see_also"));
        TemplateRegistry base = loadGroup("test", GOOD_DOC_TEMPLATE);
        Map<String, Object> baseDoc = (Map<String, Object>)
                TemplateRegistry.toCanonicalMap(base.byName("alpha/<x>")).get("doc");
        // A registry whose canonical doc form has dropped a part fails here, before any edit runs.
        assertEquals(sevenParts, baseDoc.keySet(), "the canonical doc form must carry all seven parts");
        java.util.Set<String> moved = new java.util.TreeSet<>();
        docPartEdits().forEach(a -> {
            String part = (String) a.get()[0];
            TemplateRegistry edited = loadGroup("test", (String) a.get()[1]);
            Map<String, Object> editedDoc = (Map<String, Object>)
                    TemplateRegistry.toCanonicalMap(edited.byName("alpha/<x>")).get("doc");
            assertNotEquals(base.digest(), edited.digest(), "digest unmoved by an edit to " + part);
            for (String key : sevenParts) {
                if (!java.util.Objects.equals(baseDoc.get(key), editedDoc.get(key))) {
                    moved.add(key);
                }
            }
        });
        assertEquals(sevenParts, moved, "no edit in docPartEdits moves these doc parts");
    }

    /** Pins the canonical form's key: a template without doc has no {@code doc} entry, one with
     *  doc has it. This is not a golden digest; it does not pin any digest value. */
    @Test
    void aTemplateWithoutDocHasNoDocKeyInItsCanonicalForm() {
        TemplateRegistry plain = loadGroup("test", minimalTemplateYaml("session-log/<session_id>", 100L));
        assertFalse(TemplateRegistry.toCanonicalMap(plain.byName("session-log/<session_id>")).containsKey("doc"));
        TemplateRegistry documented = loadGroup("test", GOOD_DOC_TEMPLATE);
        assertTrue(TemplateRegistry.toCanonicalMap(documented.byName("alpha/<x>")).containsKey("doc"));
    }

    // S3: classpath templates are fatal, NX_TUPLE_TEMPLATE_DIR templates drop the doc and warn

    private static List<String> docDroppedWarnings(Runnable body) {
        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(TemplateRegistry.class);
        var appender = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        appender.start();
        logger.addAppender(appender);
        try {
            body.run();
        } finally {
            logger.detachAppender(appender);
        }
        return appender.list.stream()
                .filter(e -> e.getLevel() == ch.qos.logback.classic.Level.WARN)
                .map(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage)
                .filter(m -> m.contains("tuple_template_doc_dropped"))
                .toList();
    }

    private static final String BAD_FIELD_DOC = GOOD_DOC_TEMPLATE.replace("  summary: A probe template.\n",
            "  summary: A probe template.\n  bogus: x\n");
    private static final String BAD_EXAMPLE_DOC = GOOD_DOC_TEMPLATE.replace("      d: one\n", "      d: three\n");

    @Test
    void badDocInAClasspathTemplateMakesTheBootThrowNamingTemplateAndField() {
        TemplateRegistryException parse = refusedAtBoot(BAD_FIELD_DOC);
        assertEquals("doc.bogus", parse.field());
        TemplateRegistryException example = refusedAtBoot(BAD_EXAMPLE_DOC);
        assertEquals("doc.example.dims.d", example.field());
        assertTrue(example.getMessage().contains("alpha/<x>"), example.getMessage());
    }

    @Test
    void badDocInADirectoryTemplateLoadsTheTemplateWithoutDocAndWarnsNamingTemplateAndField() {
        for (var c : List.of(
                Map.entry(BAD_FIELD_DOC, "doc.bogus"),
                Map.entry(BAD_EXAMPLE_DOC, "doc.example.dims.d"))) {
            TemplateRegistry[] box = new TemplateRegistry[1];
            List<String> warnings = docDroppedWarnings(() -> box[0] = loadGroup("directory:/probe", c.getKey()));
            TemplateSchema t = box[0].byName("alpha/<x>");
            assertNotNull(t, "the template still loads");
            assertNull(t.doc(), "its doc is dropped");
            assertEquals(1, warnings.size(), warnings.toString());
            assertTrue(warnings.get(0).contains("alpha/<x>"), warnings.get(0));
            assertTrue(warnings.get(0).contains(c.getValue()), warnings.get(0));
        }
    }

    @Test
    void aDirectoryTemplateWithBadDocDoesNotDisturbItsGoodNeighbours() {
        String neighbour = docTemplateYaml("beta/<y>", "beta/thing", "hi");
        TemplateRegistry[] box = new TemplateRegistry[1];
        docDroppedWarnings(() -> box[0] = loadGroup("directory:/probe", BAD_EXAMPLE_DOC, neighbour));
        assertNull(box[0].byName("alpha/<x>").doc());
        assertNotNull(box[0].byName("beta/<y>").doc());
    }

    @Test
    void aStructuralBreachInADirectoryTemplateStillThrows() {
        String broken = GOOD_DOC_TEMPLATE.replace("retention_seconds: 100\n", "");
        assertThrows(TemplateRegistryException.class, () -> loadGroup("directory:/probe", broken));
    }

    @Test
    void loadAtBootWithABadDocInTheTemplateDirLoadsAndTheShippedTemplatesAreUntouched(@TempDir Path dir)
            throws IOException {
        Files.writeString(dir.resolve("probe.yaml"), BAD_FIELD_DOC, StandardCharsets.UTF_8);
        TemplateRegistry[] box = new TemplateRegistry[1];
        List<String> warnings = docDroppedWarnings(() ->
                box[0] = TemplateRegistry.loadAtBoot(dir.toString(), null, SWEEP_INTERVAL_SECONDS));
        assertEquals(1, warnings.size(), warnings.toString());
        assertNull(box[0].byName("alpha/<x>").doc());
        assertEquals(9, box[0].templates().size()); // 8 since RDR-264 added notice/memory/<project>; 9 since nexus-9hs8z.1 added session/state
    }

    // M1: a directory template that shadows a classpath template's example owner

    private static final String SHADOWING_DIR_TEMPLATE = minimalTemplateYaml("alpha/<a>", 100L);

    private static TemplateRegistry loadClasspathAndDirectory(String classpathYaml, String dirYaml) {
        return TemplateRegistry.load(List.of(
                new TemplateRegistry.SourceGroup(TemplateRegistry.SOURCE_RESOURCES,
                        List.of(new TemplateRegistry.TemplateSource("classpath/alpha.yaml", classpathYaml))),
                new TemplateRegistry.SourceGroup("directory:/probe",
                        List.of(new TemplateRegistry.TemplateSource("/probe/shadow.yaml", dirYaml)))),
                DAYS(180), SWEEP_INTERVAL_SECONDS);
    }

    @Test
    void aDirectoryTemplateShadowingAClasspathExampleDropsTheClasspathDocAndBootsWithAWarning() {
        // alpha/<a> sorts before alpha/<x>, so alpha/thing resolves to the directory template.
        TemplateRegistry[] box = new TemplateRegistry[1];
        List<String> warnings = docDroppedWarnings(() ->
                box[0] = loadClasspathAndDirectory(GOOD_DOC_TEMPLATE, SHADOWING_DIR_TEMPLATE));
        assertNotNull(box[0].byName("alpha/<x>"), "the shipped template still loads");
        assertNull(box[0].byName("alpha/<x>").doc(), "its doc is dropped");
        assertNotNull(box[0].byName("alpha/<a>"));
        assertEquals(1, warnings.size(), warnings.toString());
        assertTrue(warnings.get(0).contains("template=alpha/<x>"), warnings.get(0));
        assertTrue(warnings.get(0).contains("alpha/<a>"), "names the shadowing template: " + warnings.get(0));
        assertTrue(warnings.get(0).contains("/probe/shadow.yaml"), "names its source: " + warnings.get(0));
        assertTrue(warnings.get(0).contains("field=doc.example.subspace"), warnings.get(0));
    }

    @Test
    void aClasspathTemplateShadowingAClasspathExampleStaysFatalAndNamesTheOwnersSource() {
        TemplateRegistryException ex = refusedAtBoot(GOOD_DOC_TEMPLATE, SHADOWING_DIR_TEMPLATE);
        assertEquals("doc.example.subspace", ex.field());
        assertTrue(ex.getMessage().contains("alpha/<a>"), ex.getMessage());
        assertTrue(ex.getMessage().contains("f1.yaml"), "names the owner's source: " + ex.getMessage());
    }

    // ── helpers ──────────────────────────────────────────────────────────

    private static long DAYS(long days) {
        return days * 86_400L;
    }

    private static String minimalTemplateYaml(String name, long retentionSeconds) {
        return "name: " + name + "\n"
                + "keys:\n"
                + "  - agent_id\n"
                + "id_from: keys\n"
                + "take:\n"
                + "  enabled: false\n"
                + "retention_seconds: " + retentionSeconds + "\n";
    }

    /** RDR-211 Phase 1 Step 1 (bead nexus-rplay.6): {@link #minimalTemplateYaml} plus a
     *  {@code claim_log_ttl_seconds} override. */
    private static String minimalTemplateYamlWithClaimLogTtl(String name, long retentionSeconds,
                                                               long claimLogTtlSeconds) {
        return minimalTemplateYaml(name, retentionSeconds) + "claim_log_ttl_seconds: " + claimLogTtlSeconds + "\n";
    }
}
