-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- nexus_seed.sql -- the one head-schema seeding file for TEST SUBSTRATES (nexus-clfse.2).
--
-- TEST SUBSTRATE ONLY. This file is never loaded against production, a managed tenant's database, or any database whose
-- rows a person depends on. It exists so that a gate, a probe or an engine test that needs a fixed state (a chunk with no
-- owner, an orphan past its grace, a quarantine sibling, a deliberately contradictory registry row) builds it in ONE place,
-- which breaks in the commit that changes the schema, instead of in a hand-kept INSERT that stays green until a release.
--
-- RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): rdr229-p41-step5-name-lookup-functions (vectors-095, before the registry changeset below) rewrites 22 registry-by-label functions live-first, behind a CONTINUE precondition on the drop move, so on the head
-- schema this file is loaded against it is skipped as well and the functions keep the bodies the drop move left; a label here is held by one row, which both bodies resolve to the same row.
-- Follows the schema through changeset memory-007-1 (the last changeset before the grants blocks of db.changelog-master.xml; it adds chosen_count and chosen_at to nexus.memory,
-- RDR-271 nexus-1gdv0.4.1, a table this file does not name); before it, rdr229-p4g-quarantine-mover-refuse-non-quarantine (it is a post-drop
-- CONTINUE changeset that redefines gc_quarantine_orphans, gc_quarantine_orphans_bounded and reaper_quarantine_chunks, and on the head schema this file is loaded against, where the drop move has not
-- run, it is skipped, so the three keep the pre-drop bodies of vectors-099-1, -2 and -3 (RDR-229 P4.G, nexus-p2m1x.39): the same bodies as vectors-085's but for the refresh of a row that bears the sibling's name,
-- which only a quarantine row receives, and a refusal (22023) of a sibling name held by a non-quarantine row or by chunks of another collection; this file seeds a sibling that is not held by either, so the
-- one function it calls, gc_quarantine_orphans_bounded, moves as before; before it, vectors-098-2 redefines the function
-- nexus.drop_tenant_partitions with one more DELETE, RDR-270 nexus-w47y6.14, a function this file does not call; before it, vectors-098-1 adds the table
-- nexus.pci_leaf_required_set, which nothing here names: a global table of the index builder's per-leaf required set, no foreign key
-- to a table this file writes; before it, vectors-097-3, which with vectors-097-1 adds the
-- table nexus.chunk_pending_sweep, shakedown 880-c, which nothing here names: it has no foreign key to a table this file writes, and a chunk, a manifest row or an
-- orphaning record seeded here is neither recorded in it nor read from it; before them, vectors-096-1 adds
-- nexus.reembed_jobs.source_label, a nullable display column of a table this file names no column of, nexus-p2m1x.35; before it, changeset
-- rdr229-p41-step5-catalog_collections, vectors-095's one
-- step-5 changeset, RDR-229 P4.1 Phase F, nexus-p2m1x.35: it re-creates the registry's live-label and live-tuple indexes over superseded_by_id IS NULL, drops superseded_by, the
-- name-model UNIQUE and 44 name-path functions and moves the primary key to (tenant_id, collection_id), behind a CONTINUE precondition that waits for the drop move and for
-- the eleven step-4 changesets, so on the head schema this file is loaded against it is skipped and the registry is as it was: this file writes superseded_by beside superseded_by_id;
-- before it, rdr229-p41-step4-reembed_jobs is the last of
-- vectors-094's eleven step-4 changesets, RDR-229 P4.1 Phase E, nexus-p2m1x.35: each drops a table's collection name column(s) and its W-B trigger, behind a
-- CONTINUE precondition that waits for the drop move rdr229-p41-drop, so on the head schema this file is loaded against they are skipped and every column
-- below that they would drop is still there; the file keeps writing the names beside the ids, and a store those changesets have shaped needs the file's name
-- columns dropped first, which is the drop's own follow-up, not this file's today). Before them,
-- vectors-092-1 redefines the function nexus.rdr229_restamp, which nothing here calls, RDR-229 P4.1 phase C, nexus-p2m1x.35; before it, vectors-091
-- adds reembed_jobs.source_embedding_model and its backfill move, a table nothing here names, RDR-229 P4.3; before it, service-tokens-008-1
-- widens the service_tokens scope CHECK by one value, a table nothing here names, nexus-kp0xx; before it, RDR-229 P4.1 step 0, nexus-p2m1x.35:
-- vectors-088's id NOT NULL CHECKs are met, every INSERT below supplies its collection_id; vectors-089 redefines the leaf
-- helper, which nothing here calls; vectors-090's name-from-id triggers leave a row written with its name and id as it is. Before them,
-- catalog-054-1 drops catalog_collections.legacy_grandfathered, which nothing here names, RDR-229 P4.2; the
-- last definer of the quarantine function called below (gc_quarantine_orphans_bounded) is vectors-099-2 on this head schema, of the reaper expiry vectors-086-2; aspects-006-1/-2 add a
-- read-only duplicate counter and a unique index on document_aspects (tenant_id, collection_id, doc_id), which nx_seed_aspects meets as
-- the engine's own unique violation). A changeset after that one which touches a table or function used here changes this file in the
-- same commit.
--
-- ENFORCED, AND NOT ENFORCED.
--   Enforced, by NexusSeedHelperTest on the migrated schema: each function's rows, ids and refusals; that the file defines only
--   CREATE OR REPLACE FUNCTION pg_temp.nx_seed_*, each SECURITY INVOKER; that loading and calling it creates no persistent object
--   (the tenant leaves of nx_seed_tenant excepted); the client-owned quarantine; the timeout restore, also on the exception path;
--   the refusal of a seed into another tenant as nexus_svc. As nexus_svc only that refusal and nx_seed_collection are exercised;
--   the other functions are exercised as the schema owner.
--   Enforced, by SeedSchemaGuardTest on the migrated schema: every table the file inserts into has each NOT NULL-without-default column,
--   each CHECK (col IS NOT NULL) column and each name/id CHECK pair (vectors-068) supplied by the INSERT's column list, derived from
--   pg_attribute and pg_constraint, not from a list; and the pin above is the last changeset before the grants blocks, so a changeset
--   added after it turns that test red until someone has read it against this file and moved the pin.
--   NOT ENFORCED: what the pin check cannot see. A change the schema accepts silently (a new nullable column this file leaves unset, a
--   changed function body, a changed CHECK that is not one of the two shapes above) is caught by neither test.
--
-- HOW IT IS USED. The file defines only pg_temp.nx_seed_* functions, every one SECURITY INVOKER, and nothing else: no table, no
-- type, no grant, no row. A session loads the file (psql -f, or one JDBC Statement.execute) and then calls the functions
-- by their qualified names, pg_temp.nx_seed_...(). The functions live and die with that session. They need TEMP on the
-- database (the owner has it; nexus_svc has it from PUBLIC). The caller must be the schema owner or nexus_svc with the tenant GUC
-- (nexus.tenant) set, because the functions run as the caller and Row Level Security applies.
--
-- THE ONE DDL. nx_seed_tenant calls the engine's own nexus.create_tenant_partitions (the leaves a tenant's first token creates),
-- because a chunk of a tenant that has no leaf is refused by tuple routing. nx_seed_collection calls it. This is persistent DDL, in test
-- substrates only, the same as minting a tenant (accepted by halcyon, T2 nexus/clfse2-seed-helper-rulings-2026-11-27, amended); it runs
-- in the caller's transaction, so a refused seed rolls the leaves back. No other function here does any DDL; NexusSeedHelperTest diffs
-- pg_proc and pg_class around every other call.
--
-- CONTRACT OF EVERY FUNCTION.
--   * It returns the number of rows it wrote (nx_seed_collection and nx_seed_invalid_collection return the collection_id), and
--     RAISEs when that number is not the number asked for. There is no ON CONFLICT DO NOTHING: a duplicate or a mismatch raises,
--     except where the conflict clause is the engine's own (nx_seed_chunks, see there).
--   * A row that names a collection carries the registry's id beside the name (chunks_collection_id_check and its siblings,
--     vectors-068), taken from the registry row in the same statement. The collection must be registered first.
--   * Back-dating is a named, counted UPDATE (nx_seed_age_*), never a column of an insert. A NULL age raises (it would write NULL).
--   * A quarantine is the engine's own work. nx_seed_quarantine ages the orphans if they are young, then calls
--     nexus.gc_quarantine_orphans_bounded with the caller's back-dated stamp and asserts the moved count. It writes no quarantine
--     metadata itself, so the rows read as client-owned (nexus.reaper_owns_quarantined_row is false). The engine function sets
--     lock_timeout and statement_timeout with set_config(..., is_local => true), which would outlive the call inside the caller's
--     transaction; nx_seed_quarantine puts both back to what they were.
--   * A lifecycle that contradicts the name and a chroma:// source_uri are written only by the nx_seed_invalid_* functions; the plain
--     functions refuse them. nx_seed_invalid_collection_owner sets an owner the name does not carry; the plain functions do not
--     check owners at all.
--   * A quarantine row exists only through nx_seed_quarantine: nx_seed_chunks refuses a collection whose lifecycle is quarantine and
--     metadata carrying a key only the quarantine functions write.
--   * A count asked for is required: the three counted functions (nx_seed_age_chunks, nx_seed_age_orphans, nx_seed_quarantine) take
--     the expected count with no default, and a NULL one raises.
--
-- NOT HERE (deferred, no caller yet): topic_assignments, topic_links, taxonomy_meta, document_highlights, chunk_orphaned_at inserts
-- (a row appears when a manifest row is deleted; nx_seed_age_orphans moves it), and the data_moves re-open of the mvv check (a ledger
-- write, done on a stopped substrate by the check's own seed step).

-- nx_seed_tenant(tenant) -> leaves created. Idempotent: a tenant whose leaves exist returns 0.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_tenant(p_tenant text)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_made  integer;
    v_again integer;
BEGIN
    IF p_tenant IS NULL THEN
        RAISE EXCEPTION 'nx_seed_tenant: a tenant is required';
    END IF;
    v_made := nexus.create_tenant_partitions('nexus.chunks'::regclass, p_tenant, true, true)
            + nexus.create_tenant_partitions('nexus.taxonomy_centroids'::regclass, p_tenant, true, true);
    v_again := nexus.create_tenant_partitions('nexus.chunks'::regclass, p_tenant, true, true)
             + nexus.create_tenant_partitions('nexus.taxonomy_centroids'::regclass, p_tenant, true, true);
    IF v_again <> 0 THEN
        RAISE EXCEPTION 'nx_seed_tenant: tenant % still lacked % leaf(s) after they were created', p_tenant, v_again;
    END IF;
    RETURN v_made;
END
$nx$;

-- nx_seed__collection: the shared body of nx_seed_collection and nx_seed_invalid_collection. Not for callers.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed__collection(
    p_tenant text, p_name text, p_content_type text, p_owner_id text, p_model text, p_model_version text,
    p_dimension integer, p_lifecycle_state text, p_coherent boolean)
RETURNS bigint
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_model_dim integer;
    v_dim       integer;
    v_row       nexus.catalog_collections%ROWTYPE;
    v_id        bigint;
    v_n         integer;
BEGIN
    IF p_tenant IS NULL OR p_name IS NULL OR (p_coherent AND (p_tenant = '' OR p_name = '')) THEN
        RAISE EXCEPTION 'nx_seed_collection: a tenant and a name are required (an empty one is written only by nx_seed_invalid_collection)';
    END IF;
    SELECT m.dimension INTO v_model_dim FROM nexus.embedding_models m WHERE m.embedding_model = p_model;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_collection: model % is not in nexus.embedding_models', p_model;
    END IF;
    v_dim := COALESCE(p_dimension, v_model_dim);
    IF v_dim <> v_model_dim THEN
        RAISE EXCEPTION 'nx_seed_collection: dimension % given, but model % is % wide', v_dim, p_model, v_model_dim;
    END IF;
    IF p_lifecycle_state IS NULL OR p_lifecycle_state NOT IN ('live', 'quarantine', 'dormant', 'disputed') THEN
        RAISE EXCEPTION 'nx_seed_collection: lifecycle_state % is not one of live, quarantine, dormant, disputed', p_lifecycle_state;
    END IF;
    IF p_coherent AND ((p_name LIKE 'quarantine-%') <> (p_lifecycle_state = 'quarantine')) THEN
        RAISE EXCEPTION 'nx_seed_collection: lifecycle % contradicts the name % (a quarantine row is named quarantine-...; nx_seed_invalid_collection writes a contradiction on purpose)',
            p_lifecycle_state, p_name;
    END IF;

    SELECT * INTO v_row FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_name;
    IF FOUND THEN
        IF (v_row.content_type, v_row.owner_id, v_row.embedding_model, v_row.model_version, v_row.dimension, v_row.lifecycle_state)
               IS DISTINCT FROM (p_content_type, p_owner_id, p_model, p_model_version, v_dim, p_lifecycle_state) THEN
            RAISE EXCEPTION 'nx_seed_collection: (%, %) exists and differs: row has (%, %, %, %, %, %), asked for (%, %, %, %, %, %)',
                p_tenant, p_name,
                v_row.content_type, v_row.owner_id, v_row.embedding_model, v_row.model_version, v_row.dimension, v_row.lifecycle_state,
                p_content_type, p_owner_id, p_model, p_model_version, v_dim, p_lifecycle_state;
        END IF;
        RETURN v_row.collection_id;
    END IF;

    PERFORM pg_temp.nx_seed_tenant(p_tenant);
    INSERT INTO nexus.catalog_collections
        (tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    VALUES (p_tenant, p_name, p_content_type, p_owner_id, p_model, p_model_version, v_dim, p_lifecycle_state)
    RETURNING collection_id INTO v_id;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 OR v_id IS NULL THEN
        RAISE EXCEPTION 'nx_seed_collection: wrote % row(s) for (%, %), wanted 1', v_n, p_tenant, p_name;
    END IF;
    RETURN v_id;
END
$nx$;

-- nx_seed_collection(tenant, name, content_type, owner_id, model, model_version, dimension, lifecycle_state) -> collection_id.
-- A repeat with the same attributes returns the existing id and writes nothing; a repeat with any other attribute raises.
-- The lifecycle must agree with the name (quarantine-... <=> quarantine). dimension NULL means the model's.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_collection(
    p_tenant text, p_name text, p_content_type text, p_owner_id text, p_model text,
    p_model_version text DEFAULT 'v1', p_dimension integer DEFAULT NULL, p_lifecycle_state text DEFAULT 'live')
RETURNS bigint
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
BEGIN
    RETURN pg_temp.nx_seed__collection(p_tenant, p_name, p_content_type, p_owner_id, p_model, p_model_version,
                                       p_dimension, p_lifecycle_state, true);
END
$nx$;

-- nx_seed_document(tenant, tumbler, collection, title, deleted_at, source_uri) -> 1. Stamps physical_collection and
-- physical_collection_id from the registry. A NULL collection writes a document that names none (physical_collection '', no id). A chroma:// source_uri is refused (nx_seed_invalid_source_uri writes one).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_document(
    p_tenant text, p_tumbler text, p_collection text, p_title text,
    p_deleted_at timestamptz DEFAULT NULL, p_source_uri text DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_cid bigint;
    v_n   integer;
BEGIN
    IF p_collection IS NOT NULL THEN
        SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'nx_seed_document: collection % is not registered for tenant %', p_collection, p_tenant;
        END IF;
    END IF;
    IF p_source_uri LIKE 'chroma://%' THEN
        RAISE EXCEPTION 'nx_seed_document: source_uri % is a chroma:// value; use nx_seed_invalid_source_uri to write one on purpose', p_source_uri;
    END IF;
    IF EXISTS (SELECT 1 FROM nexus.catalog_documents d WHERE d.tenant_id = p_tenant AND d.tumbler = p_tumbler) THEN
        RAISE EXCEPTION 'nx_seed_document: document % already exists for tenant %', p_tumbler, p_tenant;
    END IF;
    INSERT INTO nexus.catalog_documents
        (tenant_id, tumbler, title, physical_collection, physical_collection_id, deleted_at, source_uri)
    VALUES (p_tenant, p_tumbler, p_title, COALESCE(p_collection, ''), v_cid, p_deleted_at, COALESCE(p_source_uri, ''));
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 THEN
        RAISE EXCEPTION 'nx_seed_document: wrote % row(s) for (%, %), wanted 1', v_n, p_tenant, p_tumbler;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_chunks(tenant, collection, chashes, texts, vectors, metadata) -> distinct chunks written.
--   chashes   text[]   64 lowercase hex characters each (the chunk's natural id)
--   texts     text[]   one per chash
--   vectors   text[]   pgvector literals such as '[0.1,0.2,...]', one per chash, of the registered model's width; NULL means the
--                      zero vector of that width. The width picks the column (384, 768 or 1024), the registered model and
--                      collection_id come from the registry row.
--   metadata  jsonb[]  one per chash; NULL means '{}'
-- The conflict behaviour is the engine's store route (PgVectorRepository.upsertChunksInternal, ~1352-1390), on the head schema:
-- duplicate chashes in one call collapse first-wins; the conflict target is the NAME key (tenant_id, collection, chash,
-- embedding_model) until gate 3 holds on the install (a nexus.rdr229_gate_latch row 'gate3', read per call as the route does) and the
-- ID key (tenant_id, collection_id, chash, embedding_model) from then on; a chash that exists has its text and vector replaced,
-- collection_id set (and, on the id key, collection), its metadata merged (stored || incoming), retention reset to 'full' and
-- last_written_at restamped. NOT modelled: the route's delete_keys (it strips named metadata keys before the merge), and the
-- twin-key retry (a single session has no racing writer). The route's behaviour is pinned for THIS file by NexusSeedHelperTest
-- (aRepeatWriteFollowsTheStoreRoute..., theConflictArmFollowsTheRoute...) and, through its Python caller tests/_chunk_seed.py
-- (a thin caller since nexus-clfse.2 step 5), by the parity tests of tests/test_chunk_seed.py.
-- It writes no manifest row (the chunk has no owner) and refuses a quarantine: a collection whose lifecycle is quarantine, and
-- metadata with a key only the quarantine functions write (quarantined_at, quarantined_by, reaper_quarantined_at, origin_collection,
-- origin_collection_id).
-- nx_seed__chunks: the shared body of nx_seed_chunks and nx_seed_invalid_chunks. Not for callers. With p_forge false it refuses a quarantine
-- (see nx_seed_chunks); with p_forge true it writes into a quarantine collection and with quarantine metadata keys.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed__chunks(
    p_tenant text, p_collection text, p_chashes text[], p_texts text[],
    p_vectors text[], p_metadata jsonb[], p_forge boolean)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_model text;
    v_cid   bigint;
    v_life  text;
    v_dim   integer;
    v_zero  text;
    v_bad   integer;
    v_want  integer;
    v_n     integer;
    v_byid  boolean;
BEGIN
    SELECT cc.embedding_model, cc.collection_id, cc.lifecycle_state INTO v_model, v_cid, v_life
      FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_chunks: collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    IF NOT p_forge AND v_life = 'quarantine' THEN
        RAISE EXCEPTION 'nx_seed_chunks: collection % has lifecycle quarantine; a quarantine is seeded only by nx_seed_quarantine', p_collection;
    END IF;
    SELECT m.dimension INTO v_dim FROM nexus.embedding_models m WHERE m.embedding_model = v_model;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_chunks: model % of collection % is not in nexus.embedding_models', v_model, p_collection;
    END IF;
    IF p_chashes IS NULL OR cardinality(p_chashes) = 0 THEN
        RAISE EXCEPTION 'nx_seed_chunks: no chashes given';
    END IF;
    IF p_texts IS NULL OR cardinality(p_texts) <> cardinality(p_chashes)
       OR (p_vectors IS NOT NULL AND cardinality(p_vectors) <> cardinality(p_chashes))
       OR (p_metadata IS NOT NULL AND cardinality(p_metadata) <> cardinality(p_chashes)) THEN
        RAISE EXCEPTION 'nx_seed_chunks: the arrays differ in length (chashes %, texts %, vectors %, metadata %)',
            cardinality(p_chashes), cardinality(p_texts), cardinality(p_vectors), cardinality(p_metadata);
    END IF;
    SELECT count(*) INTO v_bad FROM unnest(p_chashes) h WHERE h IS NULL OR h !~ '^[0-9a-f]{64}$';
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'nx_seed_chunks: % chash value(s) are not 64 lowercase hex characters', v_bad;
    END IF;
    IF NOT p_forge AND p_metadata IS NOT NULL AND EXISTS (
           SELECT 1 FROM unnest(p_metadata) m
            WHERE jsonb_exists_any(m, ARRAY['quarantined_at', 'quarantined_by', 'reaper_quarantined_at', 'origin_collection', 'origin_collection_id'])) THEN
        RAISE EXCEPTION 'nx_seed_chunks: metadata carries a key reserved for quarantine (quarantined_at, quarantined_by, reaper_quarantined_at, origin_collection, origin_collection_id); only nx_seed_quarantine writes them';
    END IF;
    SELECT count(DISTINCT h) INTO v_want FROM unnest(p_chashes) h;
    v_zero := '[' || repeat('0,', v_dim - 1) || '0]';
    v_byid := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch l WHERE l.gate = 'gate3');

    -- One statement text, two conflict targets: ON CONFLICT cannot take its arbiter from a variable. $1.. are the USING values below.
    EXECUTE format($q$
        WITH src AS (
            SELECT DISTINCT ON (h.chash) h.chash, h.ord
              FROM unnest($3) WITH ORDINALITY AS h(chash, ord)
             ORDER BY h.chash, h.ord
        )
        INSERT INTO nexus.chunks
            (tenant_id, collection, chash, chunk_text, embedding_384, embedding_768, embedding_1024, metadata, embedding_model, collection_id)
        SELECT $1, $2, decode(s.chash, 'hex'), $4[s.ord],
               CASE WHEN $9 = 384  THEN COALESCE($5[s.ord], $10)::nexus.vector(384)  END,
               CASE WHEN $9 = 768  THEN COALESCE($5[s.ord], $10)::nexus.vector(768)  END,
               CASE WHEN $9 = 1024 THEN COALESCE($5[s.ord], $10)::nexus.vector(1024) END,
               COALESCE($6[s.ord], '{}'::jsonb), $7, $8
          FROM src s
        ON CONFLICT %s DO UPDATE SET
            %s
            chunk_text      = EXCLUDED.chunk_text,
            embedding_384   = EXCLUDED.embedding_384,
            embedding_768   = EXCLUDED.embedding_768,
            embedding_1024  = EXCLUDED.embedding_1024,
            collection_id   = EXCLUDED.collection_id,
            metadata        = COALESCE(nexus.chunks.metadata, '{}'::jsonb) || EXCLUDED.metadata,
            retention       = 'full',
            last_written_at = now()$q$,
        CASE WHEN v_byid THEN '(tenant_id, collection_id, chash, embedding_model)' ELSE '(tenant_id, collection, chash, embedding_model)' END,
        CASE WHEN v_byid THEN 'collection = EXCLUDED.collection,' ELSE '' END)
      USING p_tenant, p_collection, p_chashes, p_texts, p_vectors, p_metadata, v_model, v_cid, v_dim, v_zero;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> v_want THEN
        RAISE EXCEPTION 'nx_seed_chunks: wrote % row(s) under (%, %), wanted %', v_n, p_tenant, p_collection, v_want;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_chunks(tenant, collection, chashes, texts, vectors, metadata): see the contract above.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_chunks(
    p_tenant text, p_collection text, p_chashes text[], p_texts text[],
    p_vectors text[] DEFAULT NULL, p_metadata jsonb[] DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
BEGIN
    RETURN pg_temp.nx_seed__chunks(p_tenant, p_collection, p_chashes, p_texts, p_vectors, p_metadata, false);
END
$nx$;

-- nx_seed_invalid_chunks(tenant, collection, chashes, texts, vectors, metadata) -> distinct chunks written. A chunk the plain function
-- refuses: into a collection whose lifecycle is quarantine, or carrying a key only the quarantine functions write (quarantined_at,
-- quarantined_by, reaper_quarantined_at, origin_collection, origin_collection_id). For the checks that forge a quarantine row to see how
-- the engine reads a state its own client never produces (an untagged row in a shared sibling, a marker row); a real quarantine is
-- nx_seed_quarantine. Same conflict behaviour, counts and refusals as nx_seed_chunks otherwise.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_invalid_chunks(
    p_tenant text, p_collection text, p_chashes text[], p_texts text[],
    p_vectors text[] DEFAULT NULL, p_metadata jsonb[] DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
BEGIN
    RETURN pg_temp.nx_seed__chunks(p_tenant, p_collection, p_chashes, p_texts, p_vectors, p_metadata, true);
END
$nx$;

-- nx_seed_reference_chunks(tenant, collection, chashes, vectors, metadata) -> distinct chunks written.
-- A REFERENCE-ONLY chunk (RDR-169 G4): chunk_text NULL, retention 'reference-only', no manifest row. The engine's writer for it is gone
-- (RDR-223 Phase 3), so this is the only writer in the tree. vectors and metadata are as in nx_seed_chunks (vectors NULL means the zero
-- vector of the model's width; metadata NULL means '{}'); the same refusals apply (an unregistered or quarantine collection, a chash that is
-- not 64 lowercase hex characters, quarantine metadata keys, arrays of different lengths). The conflict arbiter is the one nx_seed_chunks
-- uses. A chash that exists has its embedding refreshed and its metadata REPLACED, and nothing else touched (chunk_text, retention,
-- last_written_at, created_at stay): the shape the fixture it replaces wrote.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_reference_chunks(
    p_tenant text, p_collection text, p_chashes text[],
    p_vectors text[] DEFAULT NULL, p_metadata jsonb[] DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_model text;
    v_cid   bigint;
    v_life  text;
    v_dim   integer;
    v_zero  text;
    v_bad   integer;
    v_want  integer;
    v_n     integer;
    v_byid  boolean;
BEGIN
    SELECT cc.embedding_model, cc.collection_id, cc.lifecycle_state INTO v_model, v_cid, v_life
      FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    IF v_life = 'quarantine' THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: collection % has lifecycle quarantine; a quarantine is seeded only by nx_seed_quarantine', p_collection;
    END IF;
    SELECT m.dimension INTO v_dim FROM nexus.embedding_models m WHERE m.embedding_model = v_model;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: model % of collection % is not in nexus.embedding_models', v_model, p_collection;
    END IF;
    IF p_chashes IS NULL OR cardinality(p_chashes) = 0 THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: no chashes given';
    END IF;
    IF (p_vectors IS NOT NULL AND cardinality(p_vectors) <> cardinality(p_chashes))
       OR (p_metadata IS NOT NULL AND cardinality(p_metadata) <> cardinality(p_chashes)) THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: the arrays differ in length (chashes %, vectors %, metadata %)',
            cardinality(p_chashes), cardinality(p_vectors), cardinality(p_metadata);
    END IF;
    SELECT count(*) INTO v_bad FROM unnest(p_chashes) h WHERE h IS NULL OR h !~ '^[0-9a-f]{64}$';
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: % chash value(s) are not 64 lowercase hex characters', v_bad;
    END IF;
    IF p_metadata IS NOT NULL AND EXISTS (
           SELECT 1 FROM unnest(p_metadata) m
            WHERE jsonb_exists_any(m, ARRAY['quarantined_at', 'quarantined_by', 'reaper_quarantined_at', 'origin_collection', 'origin_collection_id'])) THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: metadata carries a key reserved for quarantine; only nx_seed_quarantine writes them';
    END IF;
    SELECT count(DISTINCT h) INTO v_want FROM unnest(p_chashes) h;
    v_zero := '[' || repeat('0,', v_dim - 1) || '0]';
    v_byid := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch l WHERE l.gate = 'gate3');

    EXECUTE format($q$
        WITH src AS (
            SELECT DISTINCT ON (h.chash) h.chash, h.ord
              FROM unnest($3) WITH ORDINALITY AS h(chash, ord)
             ORDER BY h.chash, h.ord
        )
        INSERT INTO nexus.chunks
            (tenant_id, collection, chash, chunk_text, embedding_384, embedding_768, embedding_1024, metadata, embedding_model, collection_id, retention)
        SELECT $1, $2, decode(s.chash, 'hex'), NULL,
               CASE WHEN $7 = 384  THEN COALESCE($4[s.ord], $8)::nexus.vector(384)  END,
               CASE WHEN $7 = 768  THEN COALESCE($4[s.ord], $8)::nexus.vector(768)  END,
               CASE WHEN $7 = 1024 THEN COALESCE($4[s.ord], $8)::nexus.vector(1024) END,
               COALESCE($5[s.ord], '{}'::jsonb), $6, $9, 'reference-only'
          FROM src s
        ON CONFLICT %s DO UPDATE SET
            embedding_384   = EXCLUDED.embedding_384,
            embedding_768   = EXCLUDED.embedding_768,
            embedding_1024  = EXCLUDED.embedding_1024,
            metadata        = EXCLUDED.metadata$q$,
        CASE WHEN v_byid THEN '(tenant_id, collection_id, chash, embedding_model)' ELSE '(tenant_id, collection, chash, embedding_model)' END)
      USING p_tenant, p_collection, p_chashes, p_vectors, p_metadata, v_model, v_dim, v_zero, v_cid;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> v_want THEN
        RAISE EXCEPTION 'nx_seed_reference_chunks: wrote % row(s) under (%, %), wanted %', v_n, p_tenant, p_collection, v_want;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_chunk_metadata(tenant, collection, chashes, metadata) -> rows updated: merges metadata[i] into the stored metadata of the
-- chunk chashes[i] (stored || incoming, the route's update-metadata) and touches nothing else (text, vector, retention, last_written_at).
-- For a row shaped the way an older client left it (keys outside the engine's chunk-key set), which the route refuses to write. Every
-- chash (distinct, first wins) must name an existing row of (tenant, collection), or it raises: a stale id cannot pass as a no-op. The
-- same quarantine-key refusal as nx_seed_chunks.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_chunk_metadata(
    p_tenant text, p_collection text, p_chashes text[], p_metadata jsonb[])
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_bad  integer;
    v_want integer;
    v_n    integer;
BEGIN
    IF p_chashes IS NULL OR cardinality(p_chashes) = 0 OR p_metadata IS NULL OR cardinality(p_metadata) <> cardinality(p_chashes) THEN
        RAISE EXCEPTION 'nx_seed_chunk_metadata: chashes are required and metadata matches them one to one';
    END IF;
    SELECT count(*) INTO v_bad FROM unnest(p_chashes) h WHERE h IS NULL OR h !~ '^[0-9a-f]{64}$';
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'nx_seed_chunk_metadata: % chash value(s) are not 64 lowercase hex characters', v_bad;
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(p_metadata) m
                WHERE m IS NULL OR jsonb_exists_any(m, ARRAY['quarantined_at', 'quarantined_by', 'reaper_quarantined_at', 'origin_collection', 'origin_collection_id'])) THEN
        RAISE EXCEPTION 'nx_seed_chunk_metadata: metadata is null or carries a key reserved for quarantine; only nx_seed_quarantine writes them';
    END IF;
    SELECT count(DISTINCT h) INTO v_want FROM unnest(p_chashes) h;
    UPDATE nexus.chunks c SET metadata = COALESCE(c.metadata, '{}'::jsonb) || v.m
      FROM (SELECT DISTINCT ON (h.chash) decode(h.chash, 'hex') AS chash, p_metadata[h.ord] AS m
              FROM unnest(p_chashes) WITH ORDINALITY AS h(chash, ord) ORDER BY h.chash, h.ord) v
     WHERE c.tenant_id = p_tenant AND c.collection = p_collection AND c.chash = v.chash;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> v_want THEN
        RAISE EXCEPTION 'nx_seed_chunk_metadata: updated % row(s) in (%, %), wanted % (a row is missing)', v_n, p_tenant, p_collection, v_want;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_manifest(tenant, doc, collection, chashes, first_position) -> manifest rows written. The chunks must exist
-- (fk_catalog_chunks_chunk) and the document must exist; chunk_index is the position. A position already taken raises.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_manifest(
    p_tenant text, p_doc text, p_collection text, p_chashes text[], p_first_position integer DEFAULT 0)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_model text;
    v_cid   bigint;
    v_n     integer;
    v_want  integer;
    v_miss  integer;
    v_taken integer[];
BEGIN
    SELECT cc.embedding_model, cc.collection_id INTO v_model, v_cid
      FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_manifest: collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM nexus.catalog_documents d WHERE d.tenant_id = p_tenant AND d.tumbler = p_doc) THEN
        RAISE EXCEPTION 'nx_seed_manifest: document % does not exist for tenant %', p_doc, p_tenant;
    END IF;
    IF p_chashes IS NULL OR cardinality(p_chashes) = 0 OR p_first_position IS NULL OR p_first_position < 0 THEN
        RAISE EXCEPTION 'nx_seed_manifest: chashes and a non-negative first position are required';
    END IF;
    v_want := cardinality(p_chashes);
    SELECT count(*) INTO v_miss FROM unnest(p_chashes) h
     WHERE h IS NULL OR h !~ '^[0-9a-f]{64}$'
        OR NOT EXISTS (SELECT 1 FROM nexus.chunks c
                        WHERE c.tenant_id = p_tenant AND c.collection = p_collection
                          AND c.chash = decode(h, 'hex') AND c.embedding_model = v_model);
    IF v_miss <> 0 THEN
        RAISE EXCEPTION 'nx_seed_manifest: % chunk(s) of the list have no nexus.chunks row in (%, %)', v_miss, p_tenant, p_collection;
    END IF;
    SELECT array_agg(m.position ORDER BY m.position) INTO v_taken FROM nexus.catalog_document_chunks m
     WHERE m.tenant_id = p_tenant AND m.doc_id = p_doc
       AND m.position BETWEEN p_first_position AND p_first_position + v_want - 1;
    IF v_taken IS NOT NULL THEN
        RAISE EXCEPTION 'nx_seed_manifest: document % already has manifest position(s) %', p_doc, v_taken;
    END IF;

    INSERT INTO nexus.catalog_document_chunks
        (tenant_id, doc_id, position, chash, chunk_index, collection, embedding_model, collection_id)
    SELECT p_tenant, p_doc, p_first_position + (h.ord - 1)::integer, decode(h.chash, 'hex'),
           p_first_position + (h.ord - 1)::integer, p_collection, v_model, v_cid
      FROM unnest(p_chashes) WITH ORDINALITY AS h(chash, ord);
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> v_want THEN
        RAISE EXCEPTION 'nx_seed_manifest: wrote % row(s) for document %, wanted %', v_n, p_doc, v_want;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_topics(tenant, collection, labels) -> topics written. A label that already names a topic of the collection raises
-- (nx_seed_centroids finds a topic by its label, so a label names one).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_topics(p_tenant text, p_collection text, p_labels text[])
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_cid   bigint;
    v_n     integer;
    v_dup   text[];
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_topics: collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    IF p_labels IS NULL OR cardinality(p_labels) = 0 THEN
        RAISE EXCEPTION 'nx_seed_topics: no labels given';
    END IF;
    SELECT array_agg(DISTINCT l) INTO v_dup FROM unnest(p_labels) l
     WHERE l IS NULL OR EXISTS (SELECT 1 FROM nexus.topics t WHERE t.tenant_id = p_tenant AND t.collection = p_collection AND t.label = l)
        OR (SELECT count(*) FROM unnest(p_labels) x WHERE x = l) > 1;
    IF v_dup IS NOT NULL THEN
        RAISE EXCEPTION 'nx_seed_topics: label(s) % are null, repeated, or already name a topic of (%, %)', v_dup, p_tenant, p_collection;
    END IF;
    INSERT INTO nexus.topics (tenant_id, label, collection, created_at, collection_id)
    SELECT p_tenant, l, p_collection, now(), v_cid FROM unnest(p_labels) l;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> cardinality(p_labels) THEN
        RAISE EXCEPTION 'nx_seed_topics: wrote % row(s) for (%, %), wanted %', v_n, p_tenant, p_collection, cardinality(p_labels);
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_centroids(tenant, collection, labels, vectors) -> centroids written, one per label, for the topic of that label.
-- vectors are pgvector literals of the registered model's width (NULL: the zero vector). A label that names no topic, or two, or
-- a topic that already has a centroid under the model, raises.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_centroids(
    p_tenant text, p_collection text, p_labels text[], p_vectors text[] DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_model text;
    v_cid   bigint;
    v_dim   integer;
    v_zero  text;
    v_n     integer;
    v_bad   text[];
BEGIN
    SELECT cc.embedding_model, cc.collection_id INTO v_model, v_cid
      FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_centroids: collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    SELECT m.dimension INTO v_dim FROM nexus.embedding_models m WHERE m.embedding_model = v_model;
    IF p_labels IS NULL OR cardinality(p_labels) = 0
       OR (p_vectors IS NOT NULL AND cardinality(p_vectors) <> cardinality(p_labels)) THEN
        RAISE EXCEPTION 'nx_seed_centroids: labels are required and vectors, when given, match them one to one';
    END IF;
    SELECT array_agg(l) INTO v_bad FROM unnest(p_labels) l
     WHERE (SELECT count(*) FROM nexus.topics t WHERE t.tenant_id = p_tenant AND t.collection = p_collection AND t.label = l) <> 1;
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'nx_seed_centroids: label(s) % do not each name exactly one topic of (%, %)', v_bad, p_tenant, p_collection;
    END IF;
    SELECT array_agg(l) INTO v_bad FROM unnest(p_labels) l
     WHERE EXISTS (SELECT 1 FROM nexus.taxonomy_centroids c JOIN nexus.topics t ON t.tenant_id = c.tenant_id AND t.id = c.topic_id
                    WHERE t.tenant_id = p_tenant AND t.collection = p_collection AND t.label = l
                      AND c.collection = p_collection AND c.embedding_model = v_model);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'nx_seed_centroids: topic(s) % already have a centroid under model %', v_bad, v_model;
    END IF;
    v_zero := '[' || repeat('0,', v_dim - 1) || '0]';

    INSERT INTO nexus.taxonomy_centroids
        (tenant_id, collection, topic_id, label, embedding_384, embedding_768, embedding_1024, embedding_model, collection_id)
    SELECT p_tenant, p_collection, t.id, l.label,
           CASE WHEN v_dim = 384  THEN COALESCE(p_vectors[l.ord], v_zero)::nexus.vector(384)  END,
           CASE WHEN v_dim = 768  THEN COALESCE(p_vectors[l.ord], v_zero)::nexus.vector(768)  END,
           CASE WHEN v_dim = 1024 THEN COALESCE(p_vectors[l.ord], v_zero)::nexus.vector(1024) END,
           v_model, v_cid
      FROM unnest(p_labels) WITH ORDINALITY AS l(label, ord)
      JOIN nexus.topics t ON t.tenant_id = p_tenant AND t.collection = p_collection AND t.label = l.label;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> cardinality(p_labels) THEN
        RAISE EXCEPTION 'nx_seed_centroids: wrote % row(s) for (%, %), wanted %', v_n, p_tenant, p_collection, cardinality(p_labels);
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_aspects(tenant, collection, doc, source_path, source_uri, model_version, extractor_name) -> 1: one document_aspects
-- row for an existing document. source_path is unique per collection; a repeat raises.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_aspects(
    p_tenant text, p_collection text, p_doc_id text, p_source_path text, p_source_uri text,
    p_model_version text DEFAULT 'm', p_extractor_name text DEFAULT 'e')
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_cid bigint;
    v_n   integer;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_aspects: collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM nexus.catalog_documents d WHERE d.tenant_id = p_tenant AND d.tumbler = p_doc_id) THEN
        RAISE EXCEPTION 'nx_seed_aspects: document % does not exist for tenant %', p_doc_id, p_tenant;
    END IF;
    IF EXISTS (SELECT 1 FROM nexus.document_aspects a WHERE a.tenant_id = p_tenant AND a.collection = p_collection AND a.source_path = p_source_path) THEN
        RAISE EXCEPTION 'nx_seed_aspects: (%, %) already has an aspects row for source_path %', p_tenant, p_collection, p_source_path;
    END IF;
    INSERT INTO nexus.document_aspects
        (tenant_id, collection, source_path, extracted_at, model_version, extractor_name, source_uri, doc_id, collection_id)
    VALUES (p_tenant, p_collection, p_source_path, now(), p_model_version, p_extractor_name, p_source_uri, p_doc_id, v_cid);
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 THEN
        RAISE EXCEPTION 'nx_seed_aspects: wrote % row(s) for (%, %), wanted 1', v_n, p_tenant, p_doc_id;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_age_chunks(tenant, collection, age, expected) -> chunks aged: sets last_written_at to now() - age on every chunk of the
-- collection. expected is the row count asked for and is required (no default; NULL raises), as is the age. Zero rows always raises (an
-- aging that moved nothing is vacuous). reapable(c) counts its grace from the later of last_written_at and chunk_orphaned_at, so an orphan with an
-- orphaned_at record needs nx_seed_age_orphans too (nx_seed_quarantine does both).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_age_chunks(
    p_tenant text, p_collection text, p_age interval, p_expected integer)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_n integer;
BEGIN
    IF p_age IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_chunks: an age is required';
    END IF;
    IF p_expected IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_chunks: the expected row count is required';
    END IF;
    UPDATE nexus.chunks c SET last_written_at = now() - p_age WHERE c.tenant_id = p_tenant AND c.collection = p_collection;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n = 0 THEN
        RAISE EXCEPTION 'nx_seed_age_chunks: no rows in (%, %)', p_tenant, p_collection;
    END IF;
    IF v_n <> p_expected THEN
        RAISE EXCEPTION 'nx_seed_age_chunks: expected % row(s) in (%, %), updated %', p_expected, p_tenant, p_collection, v_n;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_age_orphans(tenant, collection, age, expected) -> orphan records aged: sets chunk_orphaned_at.orphaned_at to now() - age.
-- Same count and age rules as nx_seed_age_chunks (the expected count is required).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_age_orphans(
    p_tenant text, p_collection text, p_age interval, p_expected integer)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_n integer;
BEGIN
    IF p_age IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_orphans: an age is required';
    END IF;
    IF p_expected IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_orphans: the expected row count is required';
    END IF;
    UPDATE nexus.chunk_orphaned_at o SET orphaned_at = now() - p_age WHERE o.tenant_id = p_tenant AND o.collection = p_collection;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n = 0 THEN
        RAISE EXCEPTION 'nx_seed_age_orphans: no rows in (%, %)', p_tenant, p_collection;
    END IF;
    IF v_n <> p_expected THEN
        RAISE EXCEPTION 'nx_seed_age_orphans: expected % row(s) in (%, %), updated %', p_expected, p_tenant, p_collection, v_n;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_age_document_deleted(tenant, tumbler, age) -> 1: moves a soft-deleted document's deleted_at back to now() - age. A document
-- that is not deleted raises (seed it deleted with nx_seed_document(..., deleted_at)), and so does a NULL age (it would write a NULL
-- deleted_at, which un-deletes the document).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_age_document_deleted(p_tenant text, p_tumbler text, p_age interval)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_deleted timestamptz;
    v_n       integer;
BEGIN
    IF p_age IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_document_deleted: an age is required';
    END IF;
    SELECT d.deleted_at INTO v_deleted FROM nexus.catalog_documents d WHERE d.tenant_id = p_tenant AND d.tumbler = p_tumbler;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_age_document_deleted: document % does not exist for tenant %', p_tumbler, p_tenant;
    END IF;
    IF v_deleted IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_document_deleted: document % of tenant % is not deleted (deleted_at is NULL)', p_tumbler, p_tenant;
    END IF;
    UPDATE nexus.catalog_documents d SET deleted_at = now() - p_age
     WHERE d.tenant_id = p_tenant AND d.tumbler = p_tumbler AND d.deleted_at IS NOT NULL;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 THEN
        RAISE EXCEPTION 'nx_seed_age_document_deleted: updated % row(s) for (%, %), wanted 1', v_n, p_tenant, p_tumbler;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_age_quarantine(tenant, quarantine_collection, age, expected) -> rows aged: moves the quarantined_at stamp in the metadata of
-- every chunk of the collection that carries one back to now() - age, in the UTC ISO form to the second the engine writes. For the
-- client expiry's cutoff (gc_expire_quarantine reads that stamp). A chunk with no stamp is not given one (that would fake a quarantine);
-- the count must equal expected (required, no default; NULL raises), so a collection whose rows are not all stamped raises. Zero raises.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_age_quarantine(
    p_tenant text, p_collection text, p_age interval, p_expected integer)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_n integer;
BEGIN
    IF p_age IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_quarantine: an age is required';
    END IF;
    IF p_expected IS NULL THEN
        RAISE EXCEPTION 'nx_seed_age_quarantine: the expected row count is required';
    END IF;
    UPDATE nexus.chunks c
       SET metadata = jsonb_set(c.metadata, '{quarantined_at}',
                                to_jsonb(to_char((now() AT TIME ZONE 'UTC') - p_age, 'YYYY-MM-DD"T"HH24:MI:SS"Z"')))
     WHERE c.tenant_id = p_tenant AND c.collection = p_collection AND c.metadata ? 'quarantined_at';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n = 0 THEN
        RAISE EXCEPTION 'nx_seed_age_quarantine: no stamped row in (%, %)', p_tenant, p_collection;
    END IF;
    IF v_n <> p_expected THEN
        RAISE EXCEPTION 'nx_seed_age_quarantine: expected % stamped row(s) in (%, %), updated %', p_expected, p_tenant, p_collection, v_n;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_quarantine(tenant, collection, quarantine_collection, quarantined_at, expected) -> chunks moved.
-- The engine's own quarantine, with the caller's back-dated stamp:
--   1. the orphans of the collection (no manifest row) that are younger than the 30 day grace are aged to 40 days (last_written_at
--      and chunk_orphaned_at), so reapable(c) holds; chunks with a manifest row are not touched and are not moved;
--   2. nexus.gc_quarantine_orphans_bounded(dim, tenant, collection, quarantine_collection, <stamp>, 20, 100000) moves them,
--      registers the sibling from the origin's attributes with lifecycle_state 'quarantine', and writes quarantined_at,
--      origin_collection and origin_collection_id into the moved rows' metadata (and nothing else: no quarantined_by);
--   3. the moved count must equal expected (required, no default; NULL raises) and nothing may remain reapable.
-- The sibling's name must start with quarantine-. The stamp is the UTC ISO text the engine writes, to the second. The engine function
-- sets lock_timeout and statement_timeout for its transaction; both are put back to what the session had.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_quarantine(
    p_tenant text, p_collection text, p_quarantine_collection text, p_quarantined_at timestamptz, p_expected bigint)
RETURNS bigint
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_model     text;
    v_dim       integer;
    v_lock_to   text;
    v_stmt_to   text;
    v_moved     bigint;
    v_remaining bigint;
BEGIN
    IF p_quarantine_collection IS NULL OR p_quarantine_collection NOT LIKE 'quarantine-%' THEN
        RAISE EXCEPTION 'nx_seed_quarantine: the sibling name % must start with quarantine-', p_quarantine_collection;
    END IF;
    IF p_quarantined_at IS NULL THEN
        RAISE EXCEPTION 'nx_seed_quarantine: a quarantined_at is required';
    END IF;
    IF p_expected IS NULL THEN
        RAISE EXCEPTION 'nx_seed_quarantine: the expected moved count is required';
    END IF;
    SELECT cc.embedding_model INTO v_model FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'nx_seed_quarantine: origin collection % is not registered for tenant %', p_collection, p_tenant;
    END IF;
    SELECT m.dimension INTO v_dim FROM nexus.embedding_models m WHERE m.embedding_model = v_model;

    UPDATE nexus.chunks c SET last_written_at = now() - interval '40 days'
     WHERE c.tenant_id = p_tenant AND c.collection = p_collection AND c.last_written_at > now() - interval '31 days'
       AND NOT EXISTS (SELECT 1 FROM nexus.catalog_document_chunks m
                        WHERE m.tenant_id = c.tenant_id AND m.collection = c.collection AND m.chash = c.chash);
    UPDATE nexus.chunk_orphaned_at o SET orphaned_at = now() - interval '40 days'
     WHERE o.tenant_id = p_tenant AND o.collection = p_collection AND o.orphaned_at > now() - interval '31 days';

    v_lock_to := current_setting('lock_timeout');
    v_stmt_to := current_setting('statement_timeout');
    SELECT g.moved, g.remaining INTO v_moved, v_remaining
      FROM nexus.gc_quarantine_orphans_bounded(
               v_dim, p_tenant, p_collection, p_quarantine_collection,
               to_char(p_quarantined_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'), 20, 100000) g;
    PERFORM set_config('lock_timeout', v_lock_to, true);
    PERFORM set_config('statement_timeout', v_stmt_to, true);

    IF v_moved IS NULL OR v_moved = 0 THEN
        RAISE EXCEPTION 'nx_seed_quarantine: the engine moved no chunk of (%, %): none is an orphan past its grace', p_tenant, p_collection;
    END IF;
    IF v_moved <> p_expected THEN
        RAISE EXCEPTION 'nx_seed_quarantine: expected % chunk(s) moved from (%, %), the engine moved %', p_expected, p_tenant, p_collection, v_moved;
    END IF;
    IF v_remaining <> 0 THEN
        RAISE EXCEPTION 'nx_seed_quarantine: % reapable chunk(s) remain in (%, %) after the sweep', v_remaining, p_tenant, p_collection;
    END IF;
    RETURN v_moved;
END
$nx$;

-- nx_seed_invalid_collection(tenant, name, content_type, owner_id, model, model_version, lifecycle_state) -> collection_id.
-- A registry row whose lifecycle_state may contradict its name (a quarantine-named row that says live, a plain name that says
-- quarantine), for the checks that assert the engine reads the column, not the name. Same repeat/mismatch rules as nx_seed_collection.
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_invalid_collection(
    p_tenant text, p_name text, p_content_type text, p_owner_id text, p_model text, p_model_version text, p_lifecycle_state text)
RETURNS bigint
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
BEGIN
    RETURN pg_temp.nx_seed__collection(p_tenant, p_name, p_content_type, p_owner_id, p_model, p_model_version,
                                       NULL, p_lifecycle_state, false);
END
$nx$;

-- nx_seed_invalid_collection_owner(tenant, name, owner_id) -> 1: sets a registry row's owner_id to one its name does not carry
-- (the shape catalog-044 left on production rows).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_invalid_collection_owner(p_tenant text, p_name text, p_owner_id text)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_n integer;
BEGIN
    IF p_owner_id IS NULL OR p_owner_id = '' THEN
        RAISE EXCEPTION 'nx_seed_invalid_collection_owner: an owner_id is required (the column is NOT NULL and non-empty)';
    END IF;
    UPDATE nexus.catalog_collections cc SET owner_id = p_owner_id WHERE cc.tenant_id = p_tenant AND cc.name = p_name;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 THEN
        RAISE EXCEPTION 'nx_seed_invalid_collection_owner: no registry row (%, %): updated % row(s), wanted 1', p_tenant, p_name, v_n;
    END IF;
    RETURN v_n;
END
$nx$;

-- nx_seed_invalid_source_uri(tenant, tumbler, source_uri) -> 1: sets a document's source_uri to exactly the given value, which may
-- be a chroma:// one that no client call writes (the residue shape of a file-routed collection).
CREATE OR REPLACE FUNCTION pg_temp.nx_seed_invalid_source_uri(p_tenant text, p_tumbler text, p_source_uri text)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
AS $nx$
DECLARE
    v_n integer;
BEGIN
    IF p_source_uri IS NULL THEN
        RAISE EXCEPTION 'nx_seed_invalid_source_uri: a source_uri is required';
    END IF;
    UPDATE nexus.catalog_documents d SET source_uri = p_source_uri WHERE d.tenant_id = p_tenant AND d.tumbler = p_tumbler;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 THEN
        RAISE EXCEPTION 'nx_seed_invalid_source_uri: no document (%, %): updated % row(s), wanted 1', p_tenant, p_tumbler, v_n;
    END IF;
    RETURN v_n;
END
$nx$;
