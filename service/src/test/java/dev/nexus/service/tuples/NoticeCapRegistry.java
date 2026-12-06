// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.tuples;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-264 Step 4 test seam: a {@link TemplateRegistry} of the shipped templates in which the notice template's
 * {@code max_live_rows} is {@code cap}. {@code TemplateRegistry.load} and its source records are package-private, so
 * the helper sits in their package; the registry is built from the shipped YAML text with one value replaced, so every
 * other rule of the template is the production one.
 */
public final class NoticeCapRegistry {

    private NoticeCapRegistry() {
    }

    public static TemplateRegistry withNoticeCap(long cap) throws IOException {
        List<TemplateRegistry.TemplateSource> files = new ArrayList<>();
        for (String path : TemplateRegistry.RESOURCE_TEMPLATE_PATHS) {
            try (InputStream in = TemplateRegistry.class.getResourceAsStream(path)) {
                String text = new String(in.readAllBytes(), StandardCharsets.UTF_8);
                if (path.endsWith("memory-notice.yaml")) {
                    if (!text.contains("max_live_rows: 5000")) {
                        throw new IllegalStateException("the shipped notice template no longer says max_live_rows: 5000");
                    }
                    text = text.replace("max_live_rows: 5000", "max_live_rows: " + cap);
                }
                files.add(new TemplateRegistry.TemplateSource(path, text));
            }
        }
        return TemplateRegistry.load(List.of(new TemplateRegistry.SourceGroup(TemplateRegistry.SOURCE_RESOURCES, files)),
            TemplateRegistry.DEFAULT_CLAIM_LOG_TTL_DAYS * 86400L, 6 * 3600L);
    }

    /** The {@code max_live_rows} a registry declares for the notice template. */
    public static long noticeCapOf(TemplateRegistry registry) {
        return registry.templates().stream().filter(t -> t.name().equals("notice/memory/<project>"))
            .findFirst().orElseThrow().maxLiveRows();
    }
}
