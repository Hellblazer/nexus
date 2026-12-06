// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.tuples;

import dev.nexus.service.NexusService;
import dev.nexus.service.db.SchemaViolationException;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * nexus-mm7xj.2 (RDR-264 Phase 1 Step 2): the engine-only {@code notice/memory/<project>}
 * template. A fresh class, not growth of {@code TemplateRegistryTest}, which is over the test
 * file-size cap. The client-write refusal (403 reserved_template) is Step 3; this class pins only
 * what the YAML declares.
 */
class MemoryNoticeTemplateTest {

    private static final long SWEEP_INTERVAL_SECONDS = NexusService.SWEEP_INTERVAL_HOURS * 3600L;
    private static final String NAME = "notice/memory/<project>";

    private static TemplateRegistry registry() {
        return TemplateRegistry.loadAtBoot(null, null, SWEEP_INTERVAL_SECONDS);
    }

    @Test
    void templateLoadsWithTheDeclaredShape() {
        TemplateSchema t = registry().byName(NAME);
        assertNotNull(t, "notice/memory/<project> must load from the classpath list");
        assertEquals(List.of("project"), t.keys());
        assertEquals(List.of("threads", "asks"), t.keyValues().get("project"));
        assertEquals(TemplateSchema.IdFrom.KEYS_NONCE, t.idFrom());
        assertFalse(t.take().enabled(), "nobody claims a notice");
        assertEquals(600L, t.retentionSeconds());
        assertEquals(Long.valueOf(5_000L), t.maxLiveRows());
        TemplateSchema.Dimension op = t.dimensions().get("op");
        assertNotNull(op, "op dimension");
        assertTrue(op.required());
        assertEquals(List.of("upsert", "delete", "reconcile"), op.values());
        assertEquals(1, t.dimensions().size(), "op is the only dimension");
    }

    @Test
    void bothSubspacesResolveToIt() {
        TemplateRegistry registry = registry();
        assertEquals(NAME, registry.resolve("notice/memory/threads").name());
        assertEquals(NAME, registry.resolve("notice/memory/asks").name());
    }

    @Test
    void aThirdProjectValueIsRefused() {
        TemplateSchema t = registry().resolve("notice/memory/threads");
        TupleShapeValidator.checkShape(t, Map.of("project", "threads"), Map.of("op", "upsert"));
        TupleShapeValidator.checkShape(t, Map.of("project", "asks"), Map.of("op", "reconcile"));
        SchemaViolationException e = assertThrows(SchemaViolationException.class,
                () -> TupleShapeValidator.checkShape(t, Map.of("project", "other"), Map.of("op", "upsert")));
        assertTrue(e.getMessage().contains("project"), e.getMessage());
    }

    @Test
    void anUnknownOpIsRefusedAndOpIsRequired() {
        TemplateSchema t = registry().resolve("notice/memory/threads");
        assertThrows(SchemaViolationException.class,
                () -> TupleShapeValidator.checkShape(t, Map.of("project", "threads"), Map.of("op", "purge")));
        assertThrows(SchemaViolationException.class,
                () -> TupleShapeValidator.checkShape(t, Map.of("project", "threads"), Map.of()));
    }

    @Test
    void doesNotShadowTheBoardOrTheCiBoard() {
        TemplateRegistry registry = registry();
        assertEquals("board/<topic>", registry.resolve("board/notice").name());
        assertEquals("board/ci/<topic>", registry.resolve("board/ci/nexus-develop").name());
        assertEquals(null, registry.resolve("notice/memory"), "two segments match nothing");
        assertEquals(null, registry.resolve("notice/other/threads"));
    }

    @Test
    void docNamesTheEngineAsTheOnlyWriter() {
        TemplateDoc doc = registry().byName(NAME).doc();
        assertNotNull(doc, "a shipped template carries a doc block");
        assertFalse(doc.summary().isBlank());
        assertEquals(1, doc.writers().size(), "the engine alone writes");
        assertTrue(doc.writers().get(0).toLowerCase().contains("engine"), doc.writers().toString());
    }
}
