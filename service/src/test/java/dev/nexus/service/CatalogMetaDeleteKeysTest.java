// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.TenantScope;
import org.junit.jupiter.api.*;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-zir6y: {@code meta_delete_keys} on the catalog document update. A document's meta write is a merge that never retracts a
 * key (and a JSON null stores a null), so a key a wrong enrichment left behind could not be removed. The field names the keys to
 * take out of the stored value before the incoming meta is merged in; this suite drives it against a real Postgres through
 * {@link CatalogRepository#updateDocument} and {@link CatalogRepository#updateDocumentsMany}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CatalogMetaDeleteKeysTest {

    private static final String TENANT = "zir6y-tenant";
    private static final String SVC_ROLE = "svc_zir6y_test";
    private static final String SVC_PASS = "svc_zir6y_test_pass";

    private PostgreSQLContainer<?> pg;
    private com.zaxxer.hikari.HikariDataSource svcDs;
    private CatalogRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var config = new com.zaxxer.hikari.HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(config);
        repo = new CatalogRepository(new TenantScope(svcDs));
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> meta(String tumbler) {
        return (Map<String, Object>) repo.getDocument(TENANT, tumbler).get("metadata");
    }

    private void seed(String tumbler, Map<String, Object> meta) {
        repo.upsertDocument(TENANT, Map.of(
            "tumbler", tumbler, "title", "T " + tumbler, "content_type", "paper", "metadata", meta));
    }

    @Test
    void deleteKeysRemovesTheNamedKeysAndKeepsTheRest() {
        seed("7.1", Map.of("keep", "me", "bib_doi", "wrong", "bib_year", 2001));

        int n = repo.updateDocument(TENANT, "7.1", Map.of("meta_delete_keys", List.of("bib_doi", "bib_year")));

        assertThat(n).isEqualTo(1);
        assertThat(meta("7.1")).containsEntry("keep", "me").doesNotContainKeys("bib_doi", "bib_year");
    }

    @Test
    void deleteKeysRemovesAKeyThatHoldsAJsonNull() {
        // The state a failed --meta '{"bib_doi": null}' workaround leaves behind: the key is present with a null value.
        Map<String, Object> withNull = new LinkedHashMap<>();
        withNull.put("keep", "me");
        withNull.put("bib_doi", null);
        seed("7.2", withNull);
        assertThat(meta("7.2")).containsKey("bib_doi");

        repo.updateDocument(TENANT, "7.2", Map.of("meta_delete_keys", List.of("bib_doi")));

        assertThat(meta("7.2")).containsEntry("keep", "me").doesNotContainKey("bib_doi");
    }

    @Test
    void deleteKeysAndMetaTogetherRemoveFirstThenMerge() {
        seed("7.3", Map.of("old", 1, "both", "stale", "keep", "me"));

        repo.updateDocument(TENANT, "7.3", Map.of(
            "meta", Map.of("new", 2, "both", "fresh"),
            "meta_delete_keys", List.of("old", "both")));

        assertThat(meta("7.3"))
            .containsEntry("keep", "me").containsEntry("new", 2).containsEntry("both", "fresh")
            .doesNotContainKey("old");
    }

    @Test
    void deleteKeysTogetherWithBibColumnsInOneUpdate() {
        seed("7.4", Map.of("bib_openalex_id", "W1"));
        repo.updateDocument(TENANT, "7.4", Map.of("bib_openalex_id", "W9", "bib_year", 1999));

        repo.updateDocument(TENANT, "7.4", Map.of("bib_year", 0, "meta_delete_keys", List.of("bib_openalex_id")));

        var doc = repo.getDocument(TENANT, "7.4");
        assertThat(doc.get("bib_year")).isEqualTo(0);
        assertThat(meta("7.4")).doesNotContainKey("bib_openalex_id");
    }

    @Test
    void aMetaOnlyDeleteDoesNotRederiveTheChunkCount() {
        // The meta-only rule (nexus-8o06q): a stamp that names only meta leaves chunk_count alone.
        repo.upsertDocument(TENANT, Map.of(
            "tumbler", "7.5", "title", "T", "content_type", "paper", "chunk_count", 9, "metadata", Map.of("a", 1)));

        repo.updateDocument(TENANT, "7.5", Map.of("meta_delete_keys", List.of("a")));

        assertThat(repo.getDocument(TENANT, "7.5").get("chunk_count")).isEqualTo(9);
    }

    @Test
    void updateManyHonoursDeleteKeys() {
        seed("7.6", Map.of("drop", 1, "keep", 2));
        seed("7.7", Map.of("drop", 1, "keep", 2));
        List<Map<String, Object>> updates = new ArrayList<>();
        updates.add(new LinkedHashMap<>(Map.of("tumbler", "7.6", "meta_delete_keys", List.of("drop"))));
        updates.add(new LinkedHashMap<>(Map.of("tumbler", "7.7", "meta_delete_keys", List.of("drop"))));

        var counts = repo.updateDocumentsMany(TENANT, updates);

        assertThat(counts).containsExactly(1, 1);
        assertThat(meta("7.6")).containsEntry("keep", 2).doesNotContainKey("drop");
        assertThat(meta("7.7")).containsEntry("keep", 2).doesNotContainKey("drop");
    }

    @Test
    void aMalformedDeleteKeysIsACallerError() {
        seed("7.8", Map.of("a", 1));
        for (Object bad : new Object[] {"a", List.of(""), List.of(1), List.of("  ")}) {
            assertThatThrownBy(() -> repo.updateDocument(TENANT, "7.8", Map.of("meta_delete_keys", bad)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("meta_delete_keys");
        }
        List<String> tooMany = new ArrayList<>();
        for (int i = 0; i < 65; i++) tooMany.add("k" + i);
        assertThatThrownBy(() -> repo.updateDocument(TENANT, "7.8", Map.of("meta_delete_keys", tooMany)))
            .isInstanceOf(IllegalArgumentException.class);
        assertThat(meta("7.8")).containsEntry("a", 1);
    }

    @Test
    void anUnknownTumblerUpdatesNothing() {
        assertThat(repo.updateDocument(TENANT, "7.99", Map.of("meta_delete_keys", List.of("a")))).isEqualTo(0);
    }
}
