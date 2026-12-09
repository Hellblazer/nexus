// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.PostDropWriterEnv;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5, ask {@code p41-label-reuse-scope} (Sam ruled option 3, T2 {@code nexus/sam-ruling-p41-label-reuse-scope-2026-12-06}; nexus-p2m1x.35): once a label is reused, what keeps the retired row empty is not a foreign
 * key ({@code catalog_documents} has none to the registry) but the writers' own registry read: every document write resolves its collection through
 * {@link DocumentCollectionRef#normalize} or the label lookup first, and a retired row's id is refused there (the typed 409 {@code collection_superseded}) while its
 * label resolves to the live row. This pins that resolution after a reuse, through {@code CatalogRepository#upsertDocument} itself (it runs on the post-drop schema).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5LabelReuseDocumentWritesTest {

    private static final String TENANT = "step5-reuse-docs";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostDropWriterEnv env;
    private CatalogRepository repo;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(env.scope, () -> true, dev.nexus.service.LatchedRename.guard());
        env.su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            return null;
        });
    }

    @AfterAll
    void stop() {
        if (env != null) env.close();
    }

    private Long documentCollectionId(String tumbler) {
        return env.su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID));
    }

    @Test
    void afterTheLabelIsReused_aDocumentRequestNamingTheRetiredIdIsRefused_andTheLabelResolvesToTheLiveRow() {
        String label = "knowledge__docs0__" + MODEL + "__v1";
        long retiredId = 750_001L;
        env.su(ctx -> ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, retiredId).set(CATALOG_COLLECTIONS.NAME, label)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "old")
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, retiredId).execute());
        Map<String, Object> reuse = new HashMap<>();
        reuse.put("name", label);
        reuse.put("content_type", "knowledge");
        reuse.put("owner_id", "new");
        reuse.put("embedding_model", MODEL);
        reuse.put("model_version", "v1");
        repo.upsertCollection(TENANT, reuse, true);

        Map<String, Object> byRetiredId = new HashMap<>();
        byRetiredId.put("tumbler", "9.1.1");
        byRetiredId.put("title", "by the retired id");
        byRetiredId.put("physical_collection_id", retiredId);
        assertThatThrownBy(() -> repo.upsertDocument(TENANT, byRetiredId))
            .as("a write addressed by the retired id never reaches an INSERT")
            .isInstanceOf(CollectionRetiredIdException.class);
        assertThat(documentCollectionId("9.1.1")).as("and nothing was written").isNull();

        long resolved = env.scope.withTenant(TENANT, ctx -> CollectionIds.require(ctx, TENANT, label));
        long liveId = env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(label)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull())
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        assertThat(resolved).as("the label resolves to the live row, never the retired one").isEqualTo(liveId).isNotEqualTo(retiredId);

        Map<String, Object> byLabel = new HashMap<>();
        byLabel.put("tumbler", "9.1.2");
        byLabel.put("title", "by the label");
        byLabel.put("physical_collection", label);
        repo.upsertDocument(TENANT, byLabel);
        assertThat(documentCollectionId("9.1.2")).as("a write by the reused label lands on the live row").isEqualTo(liveId);
    }
}
