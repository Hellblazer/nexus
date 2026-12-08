// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.RenameRefusedException;
import dev.nexus.service.db.TenantScope;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The catalog rename at the repository, on a store at the gate 3 latch (RDR-229 P4.0 stage B, nexus-p2m1x.34). The tests moved here from
 * {@code CatalogRepositoryTest}, whose shared store is not latched: a rename there ran the name path, which stage B retired (a rename is the one-row
 * rename or it is refused), so these ran on a store the rename now needs latched ({@link LatchedRename}) and are written for what the one-row rename
 * does: the row's label changes, its {@code collection_id} stays, its documents follow it by id and no tombstone is left behind.
 *
 * <p>The owner cases are nexus-6pbwx's: the client derives a collection's owner from its new name, a knowledge collection's owner is its subject, and a
 * code collection whose documents settled on a tumbler segment keeps it (the one-row rename never lets a slug replace a settled owner).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CatalogRepositoryRenameTest {

    private static final String TENANT = "cat-rename-tenant";
    private static final String SVC_ROLE = "svc_cat_rename";
    private static final String SVC_PASS = "svc_cat_rename_pass";
    private static final String OWN_MODEL = "voyage-code-3";

    PostgreSQLContainer<?> pg;
    TenantScope tenantScope;
    CatalogRepository repo;
    com.zaxxer.hikari.HikariDataSource svcDs;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        try (Connection su = pg.createConnection("")) {
            LatchedRename.latch(DSL.using(su, SQLDialect.POSTGRES));
        }
        var config = new com.zaxxer.hikari.HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(config);
        tenantScope = new TenantScope(svcDs);
        repo = new CatalogRepository(tenantScope, () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    // ── helpers (the ones CatalogRepositoryTest's owner cases use) ───────────

    /** RDR-229 P3.1: a document names its collection by registry id, so the engine refuses one under an unregistered collection; a seed registers it first (idempotent). */
    private Map<String, Object> reg(String tenant, Map<String, Object> doc) {
        if (doc.get("physical_collection") instanceof String c && !c.isEmpty()) {
            tenantScope.withTenant(tenant, ctx -> { PgContainerHelper.insertCollection(ctx, tenant, c); return null; });
        }
        return doc;
    }

    private void registerColl(String tenant, String name, String contentType, String ownerId) {
        repo.upsertCollection(tenant, Map.of(
            "name", name, "content_type", contentType, "owner_id", ownerId,
            "embedding_model", contentType.equals("code") ? OWN_MODEL : "voyage-context-3",
            "model_version", "v1",
            "lifecycle_state", "live"));
    }

    private void putDoc(String tenant, String tumbler, String contentType, String collection) {
        repo.upsertDocument(tenant, reg(tenant, Map.of(
            "tumbler", tumbler, "title", "doc " + tumbler, "content_type", contentType,
            "physical_collection", collection,
            "source_uri", "file:///catrename/" + tenant + "/" + tumbler)));
    }

    private String ownerOf(String tenant, String name) {
        return (String) repo.getCollection(tenant, name).get("owner_id");
    }

    private Object idOf(String tenant, String name) {
        return repo.getCollection(tenant, name).get("collection_id");
    }

    // ── the owner cases ──────────────────────────────────────────────────────

    /**
     * nexus-6pbwx: a knowledge collection's owner is its subject, not its documents' tumbler. Knowledge documents live under 1.1, so deriving from them
     * would overwrite every subject with 1-1. A rename takes the owner the client derived from the new name.
     */
    @Test
    void collectionOwner_knowledgeOwnerStaysTheSubject() {
        String tenant = TENANT + "-knowledge";
        String name = "knowledge__distributed-systems__voyage-context-3__v1";
        registerColl(tenant, name, "knowledge", "distributed-systems");
        putDoc(tenant, "1.1.501", "knowledge", name);
        putDoc(tenant, "1.1.502", "knowledge", name);
        assertThat(ownerOf(tenant, name)).as("document registration").isEqualTo("distributed-systems");
        registerColl(tenant, name, "knowledge", "distributed-systems");
        assertThat(ownerOf(tenant, name)).as("re-registration").isEqualTo("distributed-systems");
        Object id = idOf(tenant, name);

        String renamed = "knowledge__consensus__voyage-context-3__v1";
        repo.renameCollection(tenant, name, renamed, null, "knowledge", "consensus");

        assertThat(ownerOf(tenant, renamed))
            .as("rename derives the owner from the new name, and the documents' tumbler does not override it")
            .isEqualTo("consensus");
        assertThat(idOf(tenant, renamed)).as("the same row").isEqualTo(id);
    }

    /**
     * nexus-6pbwx: a repo collection's documents settle its owner on their tumbler segment ({@code 1-21}). The one-row rename leaves the documents where
     * they are and keeps a settled owner against the slug the client derived from the new name.
     */
    @Test
    void collectionOwner_renamedRepoCollectionKeepsItsSettledDocumentOwner() {
        String tenant = TENANT + "-repo";
        String old = "code__rn-old-6pbwx__voyage-code-3__v1";
        String neu = "code__rn-new-6pbwx__voyage-code-3__v1";
        registerColl(tenant, old, "code", "rn-old-6pbwx");
        putDoc(tenant, "1.21.1", "code", old);
        assertThat(ownerOf(tenant, old)).as("guard").isEqualTo("1-21");
        Object id = idOf(tenant, old);

        repo.renameCollection(tenant, old, neu, null, "code", "rn-new-6pbwx");

        assertThat(ownerOf(tenant, neu)).as("the settled owner is kept against the new slug").isEqualTo("1-21");
        assertThat(idOf(tenant, neu)).as("the same row").isEqualTo(id);
    }

    // ── what the rename does and refuses ─────────────────────────────────────

    /**
     * The one-row rename changes the registry row's label and nothing else of the collection: the document follows it by id (it reads its collection
     * through the registry, so it names the new label), the row keeps its id, and no tombstone is left under the old label.
     */
    @Test
    void collection_rename_changesTheLabel_keepsTheId_andTheDocumentsFollowByIdWithNoTombstone() {
        String tenant = TENANT + "-one-row";
        repo.upsertCollection(tenant, Map.of(
            "name", "knowledge__old__v1",
            "content_type", "knowledge",
            "owner_id", "nexus-1-1",
            "embedding_model", "voyage-context-3",
            "model_version", "v1"
        ));
        repo.upsertDocument(tenant, Map.of("tumbler", "rn.1", "title", "Rename Test",
            "content_type", "paper", "corpus", "knowledge",
            "physical_collection", "knowledge__old__v1"));
        Object id = idOf(tenant, "knowledge__old__v1");

        var counts = repo.renameCollection(tenant, "knowledge__old__v1", "knowledge__new__v1");

        assertThat(counts.get("catalog_collections_renamed")).as("the registry row's label was updated").isEqualTo(1);
        assertThat(counts.get("catalog_documents")).as("no document row was rewritten: a one-row rename writes none of the child tables").isEqualTo(0);
        assertThat(idOf(tenant, "knowledge__new__v1")).as("the row keeps its id").isEqualTo(id);
        assertThat(repo.getCollection(tenant, "knowledge__old__v1")).as("nothing is left under the old label: no tombstone").isNull();
        assertThat(repo.getDocument(tenant, "rn.1").get("physical_collection"))
            .as("the document reads its collection through the id, so it names the new label").isEqualTo("knowledge__new__v1");
    }

    @Test
    void collection_rename_ontoALivePreRegisteredTarget_isRefused_andMovesNothing() {
        // nexus-avjrb: the RDR-162 cross-model COPY branch (repoint documents only onto a live,
        // pre-registered target) is gone. A live target is an occupied name, refused in the
        // transaction for any caller, not only by the handler's 409.
        String tenant = TENANT + "-live-target";
        String src = "knowledge__xmrn__minilm-l6-v2-384__v1";
        String tgt = "knowledge__xmrn__bge-base-en-v15-768__v1";
        repo.upsertDocument(tenant, reg(tenant, Map.of("tumbler", "xmrn.1", "title", "Cross-model Rename",
            "content_type", "knowledge", "corpus", "knowledge",
            "physical_collection", src)));
        repo.upsertCollection(tenant, Map.of(
            "name", tgt, "content_type", "knowledge", "owner_id", "nexus-1-1",
            "embedding_model", "bge-base-en-v15-768", "model_version", "v1"));
        Object srcId = idOf(tenant, src);

        assertThatThrownBy(() -> repo.renameCollection(tenant, src, tgt))
            .isInstanceOf(CatalogRepository.CollectionMergeRefused.class)
            .hasMessageContaining("target collection already exists");
        assertThat(repo.getDocument(tenant, "xmrn.1").get("physical_collection")).isEqualTo(src);
        assertThat(repo.getCollection(tenant, tgt)).isNotNull();
        assertThat(idOf(tenant, src)).as("the source row is where it was").isEqualTo(srcId);
    }

    /**
     * The name path this class's tests used to run is retired, not hidden behind the latch: a repository built without a rename guard refuses every
     * rename naming the latch, and its source's documents are as they were (the cascade of the name path has nothing to run).
     */
    @Test
    void aRepositoryWithoutTheGuard_refusesTheRenameNamingTheLatch_andTheDocumentsStay() {
        String tenant = TENANT + "-unguarded";
        var unguarded = new CatalogRepository(tenantScope);
        repo.upsertCollection(tenant, Map.of(
            "name", "knowledge__ug-old__v1", "content_type", "knowledge", "owner_id", "nexus-1-1",
            "embedding_model", "voyage-context-3", "model_version", "v1"));
        repo.upsertDocument(tenant, Map.of("tumbler", "ug.1", "title", "Unguarded", "content_type", "paper", "corpus", "knowledge",
            "physical_collection", "knowledge__ug-old__v1"));

        assertThatThrownBy(() -> unguarded.renameCollection(tenant, "knowledge__ug-old__v1", "knowledge__ug-new__v1"))
            .isInstanceOf(RenameRefusedException.class)
            .hasMessageContaining("a collection rename is refused until gate 3 has latched");
        assertThat(repo.getDocument(tenant, "ug.1").get("physical_collection")).isEqualTo("knowledge__ug-old__v1");
        assertThat(repo.getCollection(tenant, "knowledge__ug-new__v1")).isNull();
    }
}
