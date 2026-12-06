-- RDR-229 P4.1 step 2 (nexus-p2m1x.35, P41-C): the on_complete of the drop move "rdr229-p41-drop" (P41DropMove). One transaction, run by
-- MoveSql.runOnComplete; ACCESS EXCLUSIVE on the chunks tree and the three children from the first ALTER TABLE to commit. Design: T2
-- nexus/rdr229-p41-design-draft-2026-12-05 section 6, "Step 2", items 1 to 10. No SQL text in Java (nexus-zrcj7): this file is the text.
--
-- Order matters. The survivor bodies and the views are replaced first (they name only id columns and the registry label, so they are valid
-- before and after the drop); the three name foreign keys go next so that DROP COLUMN RESTRICT has nothing to cascade into; the name-fill
-- triggers and their functions go before the columns (left behind, they would name a dropped column); the keys are last.
-- Every DROP COLUMN is RESTRICT. It refuses (2BP01, and the transaction rolls back) an object of someone else that depends on a dropped column by a normal
-- dependency: a view or rule, a policy, a trigger whose column list or WHEN names it, a foreign key of another table that references it. It does not refuse
-- an index, a CHECK or a key of the column's own table: those depend on the column automatically and are dropped with it, silently, so the recheck below
-- (items 1 and 1b) is what stands between the drop and an index the engine needs.
--
-- The 44 survivor bodies below are each redefined exactly once and in final form (no name column of the four chunk-family tables, no
-- superseded_by, no name read of the eleven step-4 tables; a body writes ids only, and the W-B name-from-id triggers fill the names that still
-- exist until step 4). P41DropMoveBodiesTest holds the list to the two censuses.

-- ===== item 0: the engine that runs this text carries stage B (fix round 2, confirm 54310 S1) =====
-- After the drop an engine without P4.0 stage B and the .34 B3 requirements reads columns that are gone. The row is run by whichever engine's worker reaches it
-- (a rollback after the registration, an older engine of a mixed fleet, a row an administrator inserted), and the only text every one of them runs is this one.
-- A worker built with both facts (P41DropPass.Builds) sets the transaction-local setting below to 'on:' and its backend pid, for this move only (P41DropBuilds); an older worker has no code that
-- sets it, so it refuses here. The pid is what tells a set_config of this session from a default: current_setting also reads ALTER ROLE / ALTER DATABASE defaults, and a default cannot name the pid of a session that has not connected yet. 55P03, like every other prerequisite of this move: the row stays open, is retried at the backoff and flagged needs-an-operator at the
-- third try, never failed (P0001 would be a permanent failure, and a stage-B engine's worker would then have to clear it by hand before completing the move).
DO $p41builds$
BEGIN
    IF pg_catalog.current_setting('nexus.p41_drop_builds', true) IS DISTINCT FROM 'on:' || pg_catalog.pg_backend_pid()::pg_catalog.text THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: the engine running this move does not carry P4.0 stage B and the B3 requirements (its worker did not set nexus.p41_drop_builds); an engine of that build completes the move, and no engine of an older build may be serving this store when it does'
            USING ERRCODE = 'lock_not_available';
    END IF;
END
$p41builds$;

-- ===== item 1: re-check, raising 55P03 (lock_not_available, the class the swap moves use for a missing prerequisite) naming what failed =====
-- The registration refused unless these held; an index can go between the registration and this transaction (an operator, a reconciler pass), and
-- the drop would then take a key or an index with the column.
DO $p41recheck$
DECLARE
    v_bad text;
BEGIN
    -- (a) the census: every id key (a top-level FK on collection_id or source_collection_id) has a supporting index (IdKeyIndexCensus's rule)
    SELECT string_agg(r.relname || '.' || c.conname, ', ' ORDER BY r.relname, c.conname) INTO v_bad
      FROM pg_catalog.pg_constraint c
      JOIN pg_catalog.pg_class r ON r.oid = c.conrelid
      JOIN pg_catalog.pg_namespace n ON n.oid = r.relnamespace
     WHERE n.nspname = 'nexus' AND c.contype = 'f' AND c.conparentid = 0
       AND EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                    WHERE a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey) AND a.attname IN ('collection_id', 'source_collection_id'))
       AND NOT EXISTS (SELECT 1
                         FROM pg_catalog.pg_index i
                         JOIN pg_catalog.pg_attribute t ON t.attrelid = c.conrelid AND t.attname = 'tenant_id' AND NOT t.attisdropped
                        WHERE i.indrelid = c.conrelid AND i.indisvalid AND i.indpred IS NULL AND i.indnkeyatts >= 2
                          AND i.indkey[0] = ANY (c.conkey) AND i.indkey[1] = ANY (c.conkey)
                          AND (i.indkey[0] = t.attnum OR i.indkey[1] = t.attnum));
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: id key(s) % have no supporting index', v_bad
            USING ERRCODE = 'lock_not_available';
    END IF;

    -- (b) the twins: the id key of every chunk leaf, the id twin of chunk_orphaned_at, the three child id keys VALID, the id NOT NULL guard of chunks, the five id indexes IdUniqueIndexPass builds
    SELECT string_agg(pt.relid::pg_catalog.regclass::text, ', ' ORDER BY pt.relid::pg_catalog.regclass::text) INTO v_bad
      FROM pg_catalog.pg_partition_tree('nexus.chunks'::pg_catalog.regclass) pt
     WHERE pt.isleaf
       AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_index i
                        WHERE i.indrelid = pt.relid AND i.indisunique AND i.indisvalid AND i.indpred IS NULL AND i.indnatts = 4
                          AND (SELECT pg_catalog.array_agg(a.attname::pg_catalog.text ORDER BY a.attname)
                                 FROM pg_catalog.pg_attribute a WHERE a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey))
                              = ARRAY['chash', 'collection_id', 'embedding_model', 'tenant_id']);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: chunk leaf(s) % have no valid unique key on (tenant_id, collection_id, chash, embedding_model)', v_bad
            USING ERRCODE = 'lock_not_available';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
                    WHERE c.relname = 'idx_chunk_orphaned_at_id_chash_uq' AND c.relnamespace = 'nexus'::pg_catalog.regnamespace
                      AND i.indrelid = 'nexus.chunk_orphaned_at'::pg_catalog.regclass AND i.indisunique AND i.indisvalid AND i.indpred IS NULL
                      AND (SELECT pg_catalog.array_agg(a.attname::pg_catalog.text ORDER BY a.attname)
                             FROM pg_catalog.pg_attribute a WHERE a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey))
                          = ARRAY['chash', 'collection_id', 'tenant_id']) THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: idx_chunk_orphaned_at_id_chash_uq is missing or not valid'
            USING ERRCODE = 'lock_not_available';
    END IF;
    SELECT string_agg(k.name, ', ' ORDER BY k.name) INTO v_bad
      FROM (VALUES ('catalog_document_chunks', 'fk_catalog_chunks_chunk_id'),
                   ('chunk_orphaned_at', 'chunk_orphaned_at_chunk_id_fk'),
                   ('topic_assignments', 'topic_assignments_chunk_id_fk'),
                   ('chunks', 'chunks_collection_id_fk')) AS k(tbl, name)
     WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                        WHERE c.conname = k.name AND c.contype = 'f' AND c.convalidated
                          AND c.conrelid = pg_catalog.format('nexus.%I', k.tbl)::pg_catalog.regclass);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: id key(s) % are missing or not validated', v_bad USING ERRCODE = 'lock_not_available';
    END IF;
    -- the id indexes IdUniqueIndexPass builds (RDR-229 P4.1 step 0, A1), each the twin of a name index that goes with its column: idx_ta_tenant_by_source's,
    -- catalog_documents' three (collection_live, sensitive_live and the full one) and idx_catalog_chunks_collection. The pass builds them by CREATE INDEX
    -- CONCURRENTLY after boot (a Liquibase changeset does not), so a fresh install has them only once the pass has run; without one, a read that used the name
    -- index (GET /v1/taxonomy/projection_counts, the live-document, sensitivity and per-collection reads, the hard delete of a collection's documents) scans
    -- the tenant's rows. Each row repeats the pass's spec (IdUniqueIndexPass.SPECS: table, index, key columns in order, uniqueness, and the predicate as
    -- pg_get_expr deparses it, in parentheses, or NULL for none) and the index is judged as IdUniqueIndexPass.valid judges it, and READY as well as VALID,
    -- which a build in progress is not. P41DropMoveRecheckPinsSpecsTest reads these rows against the specs, so a changed spec fails it.
    SELECT string_agg(s.idx, ', ' ORDER BY s.idx) INTO v_bad
      FROM (VALUES ('topic_assignments', 'idx_ta_tenant_by_source_id', ARRAY['tenant_id', 'assigned_by', 'source_collection_id'], false, NULL::pg_catalog.text),
                   ('catalog_documents', 'idx_catalog_documents_collection_id_live', ARRAY['tenant_id', 'physical_collection_id'], false, '(deleted_at IS NULL)'),
                   ('catalog_documents', 'idx_catalog_documents_collection_id_sensitive_live', ARRAY['tenant_id', 'physical_collection_id'], false, '(sensitive AND (deleted_at IS NULL))'),
                   ('catalog_documents', 'idx_catalog_documents_collection_id', ARRAY['tenant_id', 'physical_collection_id'], false, NULL),
                   ('catalog_document_chunks', 'idx_catalog_chunks_collection_id', ARRAY['tenant_id', 'collection_id'], false, NULL))
             AS s(tbl, idx, cols, uq, pred)
     WHERE NOT EXISTS (SELECT 1
                         FROM pg_catalog.pg_index i
                         JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
                        WHERE c.relname = s.idx AND c.relnamespace = 'nexus'::pg_catalog.regnamespace
                          AND i.indrelid = pg_catalog.format('nexus.%I', s.tbl)::pg_catalog.regclass
                          AND i.indisunique = s.uq AND i.indisvalid AND i.indisready
                          AND i.indnkeyatts = pg_catalog.cardinality(s.cols)
                          AND pg_catalog.pg_get_expr(i.indpred, i.indrelid) IS NOT DISTINCT FROM s.pred
                          AND (SELECT pg_catalog.array_agg(a.attname::pg_catalog.text ORDER BY k.pos)
                                 FROM pg_catalog.unnest(i.indkey::pg_catalog.int2[]) WITH ORDINALITY AS k(attnum, pos)
                                 JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
                                WHERE k.pos <= pg_catalog.cardinality(s.cols)) = s.cols);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: id index(es) % are missing, not valid or ready, or not as IdUniqueIndexPass defines them (the pass has not built them)', v_bad
            USING ERRCODE = 'lock_not_available';
    END IF;
    -- every validated CHECK the stamp left on the four dropped chunk-family tables (fix round 1, critique S2): p31-checks.tsv's NAME_ID rows (the name and the id agree, row by row)
    -- and its chunks NOT_NULL row, and p41-idnn-checks.tsv's rows (vectors-088: CHECK (<id> IS NOT NULL)). The drop takes a table's NAME_ID CHECK with its name column, so the
    -- invariant it proves is gone after the move: it must be proven (VALIDATED) before the locks are taken, not assumed from the stamp moves' completion. And item 8's PRIMARY KEY USING
    -- INDEX and item 9's SET NOT NULL skip their table scan only because a VALIDATED CHECK (collection_id IS NOT NULL) proves the column; a missing or NOT VALID one would make them
    -- scan the table under the move's ACCESS EXCLUSIVE lock. P41DropMoveRecheckPinsChecksTest holds this list to the two tsv files.
    SELECT string_agg(k.name, ', ' ORDER BY k.name) INTO v_bad
      FROM (VALUES ('chunks', 'chunks_collection_id_check'),
                   ('chunks', 'chunks_collection_id_not_null'),
                   ('catalog_document_chunks', 'catalog_document_chunks_collection_id_check'),
                   ('catalog_document_chunks', 'catalog_document_chunks_collection_id_not_null'),
                   ('chunk_orphaned_at', 'chunk_orphaned_at_collection_id_check'),
                   ('chunk_orphaned_at', 'chunk_orphaned_at_collection_id_not_null'),
                   ('topic_assignments', 'topic_assignments_source_collection_id_check'),
                   ('topic_assignments', 'topic_assignments_source_collection_id_not_null')) AS k(tbl, name)
     WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                        WHERE c.conname = k.name AND c.contype = 'c' AND c.convalidated
                          AND c.conrelid = pg_catalog.format('nexus.%I', k.tbl)::pg_catalog.regclass);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: stamp and id NOT NULL check(s) % are missing or not validated', v_bad USING ERRCODE = 'lock_not_available';
    END IF;

    -- (c) the pci_ condition: DROP COLUMN takes a per-collection index whose predicate names the column, so each pci_ index over a name
    -- predicate needs the id twin (the same leaf, a valid pci_ index over the id of that name in that leaf's tenant) before the column goes
    SELECT string_agg(ic.relname, ', ' ORDER BY ic.relname) INTO v_bad
      FROM pg_catalog.pg_index x
      JOIN pg_catalog.pg_class ic ON ic.oid = x.indexrelid
      JOIN pg_catalog.pg_class tc ON tc.oid = x.indrelid
     WHERE ic.relnamespace = 'nexus'::pg_catalog.regnamespace AND ic.relname LIKE 'pci\_%'
       AND x.indisvalid   -- the pass counts VALID indexes only: an INVALID one (a failed CREATE INDEX CONCURRENTLY) serves no query and goes with its column; judging it here would stall a move the pass registered
       AND pg_catalog.pg_get_expr(x.indpred, x.indrelid) ~ '\mcollection = '
       AND NOT EXISTS (
           SELECT 1
             FROM nexus.catalog_collections cc
            WHERE cc.name = pg_catalog.replace((pg_catalog.regexp_match(pg_catalog.pg_get_expr(x.indpred, x.indrelid),
                                                                        '^\(collection = ''((?:[^'']|'''')*)''::text\)$'))[1], '''''', '''')
              AND pg_catalog.format('FOR VALUES IN (%L)', cc.tenant_id) = pg_catalog.pg_get_expr(tc.relpartbound, tc.oid)
              AND EXISTS (SELECT 1
                            FROM pg_catalog.pg_index x2
                            JOIN pg_catalog.pg_class ic2 ON ic2.oid = x2.indexrelid
                           WHERE x2.indrelid = x.indrelid AND x2.indisvalid AND ic2.relname LIKE 'pci\_%'
                             AND pg_catalog.pg_get_expr(x2.indpred, x2.indrelid) = pg_catalog.format('(collection_id = ''%s''::bigint)', cc.collection_id)));
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: per-collection index(es) % are over a name predicate with no id twin', v_bad
            USING ERRCODE = 'lock_not_available';
    END IF;
END
$p41recheck$;

-- ===== item 1b: the dependents probe (fix round 1, review 7f85e7be7f; the operator's object that DROP COLUMN ... RESTRICT would refuse) =====
-- An object of someone else that depends on a name column this move drops (an operator's view, a policy) stops item 7 with 2BP01, and the transaction rolls back
-- whole. By then items 4 to 6 have taken ACCESS EXCLUSIVE locks on the chunks tree and the three children (held to the end of the transaction, so a refused
-- attempt stalls every chunk writer for its lock wait, on every retry, for as long as the object stays). This probe reads pg_depend before any lock is taken and
-- raises the SQLSTATE RESTRICT would (dependent_objects_still_exist, 2BP01: the move's retry rule flags it needs-an-operator at once), naming the object. It judges the
-- dependency kind RESTRICT refuses (normal), on the four name columns and on every leaf of chunks, and leaves out what the move itself replaces or drops first:
-- the two views (item 3), the three name foreign keys and the copies of them on each partition of chunks (item 4), and what DROP COLUMN drops silently. The RESTRICT drops stay as the backstop for anything this misses.
DO $p41deps$
DECLARE
    v_bad text;
BEGIN
    SELECT string_agg(o.descr, '; ' ORDER BY o.descr) INTO v_bad
      FROM (SELECT DISTINCT pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) AS descr
              FROM pg_catalog.pg_depend d
              JOIN pg_catalog.pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid AND NOT a.attisdropped
             WHERE d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass AND d.deptype = 'n'
               AND ((a.attname = 'collection'
                     AND d.refobjid IN (SELECT pt.relid FROM pg_catalog.pg_partition_tree('nexus.chunks'::pg_catalog.regclass) pt
                                        UNION ALL SELECT 'nexus.catalog_document_chunks'::pg_catalog.regclass
                                        UNION ALL SELECT 'nexus.chunk_orphaned_at'::pg_catalog.regclass))
                    OR (a.attname = 'source_collection' AND d.refobjid = 'nexus.topic_assignments'::pg_catalog.regclass))
               AND NOT (d.classid = 'pg_catalog.pg_rewrite'::pg_catalog.regclass
                        AND EXISTS (SELECT 1 FROM pg_catalog.pg_rewrite r JOIN pg_catalog.pg_class v ON v.oid = r.ev_class
                                     WHERE r.oid = d.objid AND v.relnamespace = 'nexus'::pg_catalog.regnamespace
                                       AND v.relname IN ('live_chunks', 'collection_vector_stats')))
               AND NOT (d.classid = 'pg_catalog.pg_constraint'::pg_catalog.regclass
                        AND EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                                     WHERE c.oid = d.objid AND c.connamespace = 'nexus'::pg_catalog.regnamespace
                                       AND (c.conname IN ('fk_catalog_chunks_chunk', 'chunk_orphaned_at_chunk_fk', 'topic_assignments_chunk_fk')
                                            OR c.conparentid <> 0)))
               -- DROP COLUMN drops silently what also depends on the column automatically or internally (a CHECK, a key or an index over it:
               -- the expression gives them a normal dependency as well, and the automatic one wins). Only an object with no such dependency blocks it.
               AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d2
                                WHERE d2.classid = d.classid AND d2.objid = d.objid AND d2.objsubid = d.objsubid
                                  AND d2.refclassid = d.refclassid AND d2.refobjid = d.refobjid AND d2.refobjsubid = d.refobjsubid
                                  AND d2.deptype IN ('a', 'i'))) o;
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop refused: object(s) % depend on a name column this move drops; drop them and the move completes on its next retry', v_bad
            USING ERRCODE = 'dependent_objects_still_exist';
    END IF;
END
$p41deps$;

-- ===== item 2: the survivors, each CREATE OR REPLACE once, in final form (44: see P41DropMoveBodiesTest) =====

CREATE OR REPLACE FUNCTION nexus.assign_from_chashes_1024(p_collection text, p_chashes text[], p_cross_collection boolean, p_embedding_model text, p_tenant text)
 RETURNS TABLE(chash text, topic_id bigint, similarity double precision)
 LANGUAGE plpgsql
 SET plan_cache_mode TO 'force_custom_plan'
AS $function$
#variable_conflict use_column
DECLARE
    v_cid bigint;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF p_cross_collection THEN
        IF NOT EXISTS (
            SELECT 1 FROM nexus.catalog_collections
             WHERE tenant_id = current_setting('nexus.tenant', true)
               AND name = p_collection
               AND embedding_model = p_embedding_model
        ) THEN
            RAISE EXCEPTION
                'assign_from_chashes_1024: collection % is not registered for tenant % -- register it first via POST /v1/catalog/collections/upsert',
                p_collection, current_setting('nexus.tenant', true)
                USING ERRCODE = 'foreign_key_violation';
        END IF;

        -- nexus-f3yxx: the LATERAL's recall settings, transaction-local.
        -- NOT a function-level SET clause: CREATE FUNCTION ... SET hnsw.*
        -- fails with 'permission denied to set parameter' for a
        -- non-superuser migration role when pgvector's library is not yet
        -- loaded in that session (hnsw.* is then an unknown placeholder),
        -- which is every production boot (candidate-migration leg,
        -- 2026-09-25). set_config is allowed to any role. is_local=true
        -- scopes it to this transaction, which since the rework is the
        -- cross pass alone.
        PERFORM set_config('hnsw.iterative_scan', 'strict_order', true);
        PERFORM set_config('hnsw.ef_search', '400', true);

        -- nexus-swam7: pin the ACCESS PATH itself, not just the ANN recall
        -- settings. At ef_search=400 the planner's own cost model prefers a
        -- per-chunk Seq Scan + top-N Sort over taxonomy_centroids until
        -- ~8,000 centroids/dim (T2 nexus/p02-hnsw-incremental-recall-
        -- 2026-09-25); below that, this pin is what makes the "measured
        -- equal to exact at ef400" claim (taxonomy-018's header) actually
        -- true, by forcing the HNSW index scan the recall claim assumes.
        -- Legal as a function-level SET (these are core GUCs, unlike
        -- hnsw.*), but kept as set_config for consistency with the two
        -- calls above -- see this changeset's own header for the full
        -- reasoning and the measurement that verified each pin's effect.
        PERFORM set_config('enable_seqscan', 'off', true);
        PERFORM set_config('enable_sort', 'off', true);

        RETURN QUERY
        WITH batch AS (
            SELECT c.chash AS b_chash, c.embedding_1024 AS b_emb, c.embedding_model AS b_model
              FROM nexus.chunks c
             WHERE c.embedding_model = p_embedding_model
               AND c.tenant_id = p_tenant
               AND (c.collection_id = v_cid)
               AND c.embedding_1024 IS NOT NULL
               AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
        ),
        nearest AS (
            SELECT encode(b.b_chash, 'hex')                     AS m_chash,
                   b.b_chash                                    AS m_chash_bytes,
                   b.b_model                                    AS m_model,
                   n.n_topic_id                                 AS m_topic_id,
                   (1 - n.n_dist)::double precision              AS m_sim
              FROM batch b
              CROSS JOIN LATERAL (
                  SELECT ct.topic_id AS n_topic_id,
                         (ct.embedding_1024 OPERATOR(nexus.<=>) b.b_emb) AS n_dist
                    FROM nexus.taxonomy_centroids ct
                   WHERE ct.embedding_model = p_embedding_model
                     AND ct.tenant_id = p_tenant
                     AND ct.collection_id <> v_cid
                     AND ct.collection_id <> ALL (ARRAY(
                         SELECT cc.collection_id FROM nexus.catalog_collections cc
                          WHERE cc.tenant_id = p_tenant
                            AND cc.embedding_model = p_embedding_model
                            AND cc.superseded_by_id IS NOT NULL))
                     AND ct.embedding_1024 IS NOT NULL
                   ORDER BY ct.embedding_1024 OPERATOR(nexus.<=>) b.b_emb, ct.topic_id ASC
                   LIMIT 1
              ) n
        ),
        persisted AS (
            -- RDR-225: embedding_model is the chunk's own (it is part of the four-column chunk foreign key).
            INSERT INTO nexus.topic_assignments AS ta
                (tenant_id, doc_id, topic_id, assigned_by, similarity, assigned_at,
                 embedding_model, source_collection_id)
            SELECT current_setting('nexus.tenant', true), n.m_chash_bytes, n.m_topic_id,
                   'projection', n.m_sim, now(), n.m_model,
                   (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection)
              FROM nearest n
            ON CONFLICT (tenant_id, doc_id, topic_id) DO UPDATE SET
                similarity = GREATEST(COALESCE(ta.similarity, -1.0), EXCLUDED.similarity),
                assigned_at = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.assigned_at ELSE ta.assigned_at END,
                -- the model moves with the source collection: the pair is one chunk reference.
                embedding_model = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.embedding_model ELSE ta.embedding_model END,
                -- the id moves with the model: the pair is one chunk reference; a row not moved keeps its id
                source_collection_id = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.source_collection_id
                                    ELSE ta.source_collection_id END,
                assigned_by = 'projection'
            RETURNING 1
        )
        SELECT n.m_chash, n.m_topic_id, n.m_sim FROM nearest n;
    ELSE
        RETURN QUERY
        WITH nearest AS (
            SELECT DISTINCT ON (c.chash)
                   encode(c.chash, 'hex')                                            AS m_chash,
                   c.chash                                                           AS m_chash_bytes,
                   c.embedding_model AS m_model,
                   ct.topic_id                                                       AS m_topic_id,
                   (1 - (c.embedding_1024 OPERATOR(nexus.<=>) ct.embedding_1024))::double precision AS m_sim
              FROM nexus.chunks c
              JOIN nexus.taxonomy_centroids ct
                ON ct.embedding_model = p_embedding_model
               AND ct.tenant_id = p_tenant
               AND (ct.collection_id = v_cid)
               AND ct.embedding_1024 IS NOT NULL
             WHERE c.embedding_model = p_embedding_model
               AND c.tenant_id = p_tenant
               AND (c.collection_id = v_cid)
               AND c.embedding_1024 IS NOT NULL
               AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
             ORDER BY c.chash, (c.embedding_1024 OPERATOR(nexus.<=>) ct.embedding_1024) ASC, ct.topic_id ASC
        ),
        persisted AS (
            INSERT INTO nexus.topic_assignments
                (tenant_id, doc_id, topic_id, assigned_by, embedding_model, source_collection_id)
            SELECT current_setting('nexus.tenant', true), n.m_chash_bytes, n.m_topic_id, 'centroid',
                   n.m_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection)
              FROM nearest n
            ON CONFLICT (tenant_id, doc_id, topic_id) DO NOTHING
            RETURNING 1
        )
        SELECT n.m_chash, n.m_topic_id, NULL::double precision FROM nearest n;
    END IF;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.assign_from_chashes_384(p_collection text, p_chashes text[], p_cross_collection boolean, p_embedding_model text, p_tenant text)
 RETURNS TABLE(chash text, topic_id bigint, similarity double precision)
 LANGUAGE plpgsql
 SET plan_cache_mode TO 'force_custom_plan'
AS $function$
#variable_conflict use_column
DECLARE
    v_cid bigint;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF p_cross_collection THEN
        -- Sam's standing rule for this RDR: one fail-loud path for every
        -- stub-insert, nothing mints a catalog_collections row from a name
        -- any more. Post-nexus-ft04v.7, chunks_collection_fk already requires
        -- p_collection to be registered before any chunk can exist under it,
        -- so if the batch below finds rows at all, the row is guaranteed
        -- present -- this guard only ever fires on a genuinely absent
        -- registration (a caller naming a collection with zero chunks), and
        -- names the remedy instead of silently minting the row this branch
        -- used to stub-insert here.
        IF NOT EXISTS (
            SELECT 1 FROM nexus.catalog_collections
             WHERE tenant_id = current_setting('nexus.tenant', true)
               AND name = p_collection
               AND embedding_model = p_embedding_model
        ) THEN
            RAISE EXCEPTION
                'assign_from_chashes_384: collection % is not registered for tenant % -- register it first via POST /v1/catalog/collections/upsert',
                p_collection, current_setting('nexus.tenant', true)
                USING ERRCODE = 'foreign_key_violation';
        END IF;

        -- nexus-f3yxx: the LATERAL's recall settings, transaction-local.
        -- NOT a function-level SET clause: CREATE FUNCTION ... SET hnsw.*
        -- fails with 'permission denied to set parameter' for a
        -- non-superuser migration role when pgvector's library is not yet
        -- loaded in that session (hnsw.* is then an unknown placeholder),
        -- which is every production boot (candidate-migration leg,
        -- 2026-09-25). set_config is allowed to any role. is_local=true
        -- scopes it to this transaction, which since the rework is the
        -- cross pass alone.
        PERFORM set_config('hnsw.iterative_scan', 'strict_order', true);
        PERFORM set_config('hnsw.ef_search', '400', true);

        -- nexus-swam7: pin the ACCESS PATH itself, not just the ANN recall
        -- settings. At ef_search=400 the planner's own cost model prefers a
        -- per-chunk Seq Scan + top-N Sort over taxonomy_centroids until
        -- ~8,000 centroids/dim (T2 nexus/p02-hnsw-incremental-recall-
        -- 2026-09-25); below that, this pin is what makes the "measured
        -- equal to exact at ef400" claim (taxonomy-018's header) actually
        -- true, by forcing the HNSW index scan the recall claim assumes.
        -- Legal as a function-level SET (these are core GUCs, unlike
        -- hnsw.*), but kept as set_config for consistency with the two
        -- calls above -- see this changeset's own header for the full
        -- reasoning and the measurement that verified each pin's effect.
        PERFORM set_config('enable_seqscan', 'off', true);
        PERFORM set_config('enable_sort', 'off', true);

        RETURN QUERY
        WITH batch AS (
            SELECT c.chash AS b_chash, c.embedding_384 AS b_emb, c.embedding_model AS b_model
              FROM nexus.chunks c
             WHERE c.embedding_model = p_embedding_model
               AND c.tenant_id = p_tenant
               AND (c.collection_id = v_cid)
               AND c.embedding_384 IS NOT NULL
               AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
        ),
        nearest AS (
            SELECT encode(b.b_chash, 'hex')                     AS m_chash,
                   b.b_chash                                    AS m_chash_bytes,
                   b.b_model                                    AS m_model,
                   n.n_topic_id                                 AS m_topic_id,
                   (1 - n.n_dist)::double precision              AS m_sim
              FROM batch b
              CROSS JOIN LATERAL (
                  SELECT ct.topic_id AS n_topic_id,
                         (ct.embedding_384 OPERATOR(nexus.<=>) b.b_emb) AS n_dist
                    FROM nexus.taxonomy_centroids ct
                   WHERE ct.embedding_model = p_embedding_model
                     AND ct.tenant_id = p_tenant
                     AND ct.collection_id <> v_cid
                     AND ct.collection_id <> ALL (ARRAY(
                         SELECT cc.collection_id FROM nexus.catalog_collections cc
                          WHERE cc.tenant_id = p_tenant
                            AND cc.embedding_model = p_embedding_model
                            AND cc.superseded_by_id IS NOT NULL))
                     AND ct.embedding_384 IS NOT NULL
                   ORDER BY ct.embedding_384 OPERATOR(nexus.<=>) b.b_emb, ct.topic_id ASC
                   LIMIT 1
              ) n
        ),
        persisted AS (
            -- RDR-225: embedding_model is the chunk's own (it is part of the four-column chunk foreign key).
            INSERT INTO nexus.topic_assignments AS ta
                (tenant_id, doc_id, topic_id, assigned_by, similarity, assigned_at,
                 embedding_model, source_collection_id)
            SELECT current_setting('nexus.tenant', true), n.m_chash_bytes, n.m_topic_id,
                   'projection', n.m_sim, now(), n.m_model,
                   (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection)
              FROM nearest n
            ON CONFLICT (tenant_id, doc_id, topic_id) DO UPDATE SET
                similarity = GREATEST(COALESCE(ta.similarity, -1.0), EXCLUDED.similarity),
                assigned_at = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.assigned_at ELSE ta.assigned_at END,
                -- the model moves with the source collection: the pair is one chunk reference.
                embedding_model = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.embedding_model ELSE ta.embedding_model END,
                -- the id moves with the model: the pair is one chunk reference; a row not moved keeps its id
                source_collection_id = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.source_collection_id
                                    ELSE ta.source_collection_id END,
                assigned_by = 'projection'
            RETURNING 1
        )
        SELECT n.m_chash, n.m_topic_id, n.m_sim FROM nearest n;
    ELSE
        RETURN QUERY
        WITH nearest AS (
            SELECT DISTINCT ON (c.chash)
                   encode(c.chash, 'hex')                                          AS m_chash,
                   c.chash                                                         AS m_chash_bytes,
                   c.embedding_model AS m_model,
                   ct.topic_id                                                     AS m_topic_id,
                   (1 - (c.embedding_384 OPERATOR(nexus.<=>) ct.embedding_384))::double precision AS m_sim
              FROM nexus.chunks c
              JOIN nexus.taxonomy_centroids ct
                ON ct.embedding_model = p_embedding_model
               AND ct.tenant_id = p_tenant
               AND (ct.collection_id = v_cid)
               AND ct.embedding_384 IS NOT NULL
             WHERE c.embedding_model = p_embedding_model
               AND c.tenant_id = p_tenant
               AND (c.collection_id = v_cid)
               AND c.embedding_384 IS NOT NULL
               AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
             ORDER BY c.chash, (c.embedding_384 OPERATOR(nexus.<=>) ct.embedding_384) ASC, ct.topic_id ASC
        ),
        persisted AS (
            INSERT INTO nexus.topic_assignments
                (tenant_id, doc_id, topic_id, assigned_by, embedding_model, source_collection_id)
            SELECT current_setting('nexus.tenant', true), n.m_chash_bytes, n.m_topic_id, 'centroid',
                   n.m_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection)
              FROM nearest n
            ON CONFLICT (tenant_id, doc_id, topic_id) DO NOTHING
            RETURNING 1
        )
        SELECT n.m_chash, n.m_topic_id, NULL::double precision FROM nearest n;
    END IF;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.assign_from_chashes_768(p_collection text, p_chashes text[], p_cross_collection boolean, p_embedding_model text, p_tenant text)
 RETURNS TABLE(chash text, topic_id bigint, similarity double precision)
 LANGUAGE plpgsql
 SET plan_cache_mode TO 'force_custom_plan'
AS $function$
#variable_conflict use_column
DECLARE
    v_cid bigint;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    IF p_cross_collection THEN
        IF NOT EXISTS (
            SELECT 1 FROM nexus.catalog_collections
             WHERE tenant_id = current_setting('nexus.tenant', true)
               AND name = p_collection
               AND embedding_model = p_embedding_model
        ) THEN
            RAISE EXCEPTION
                'assign_from_chashes_768: collection % is not registered for tenant % -- register it first via POST /v1/catalog/collections/upsert',
                p_collection, current_setting('nexus.tenant', true)
                USING ERRCODE = 'foreign_key_violation';
        END IF;

        -- nexus-f3yxx: the LATERAL's recall settings, transaction-local.
        -- NOT a function-level SET clause: CREATE FUNCTION ... SET hnsw.*
        -- fails with 'permission denied to set parameter' for a
        -- non-superuser migration role when pgvector's library is not yet
        -- loaded in that session (hnsw.* is then an unknown placeholder),
        -- which is every production boot (candidate-migration leg,
        -- 2026-09-25). set_config is allowed to any role. is_local=true
        -- scopes it to this transaction, which since the rework is the
        -- cross pass alone.
        PERFORM set_config('hnsw.iterative_scan', 'strict_order', true);
        PERFORM set_config('hnsw.ef_search', '400', true);

        -- nexus-swam7: pin the ACCESS PATH itself, not just the ANN recall
        -- settings. At ef_search=400 the planner's own cost model prefers a
        -- per-chunk Seq Scan + top-N Sort over taxonomy_centroids until
        -- ~8,000 centroids/dim (T2 nexus/p02-hnsw-incremental-recall-
        -- 2026-09-25); below that, this pin is what makes the "measured
        -- equal to exact at ef400" claim (taxonomy-018's header) actually
        -- true, by forcing the HNSW index scan the recall claim assumes.
        -- Legal as a function-level SET (these are core GUCs, unlike
        -- hnsw.*), but kept as set_config for consistency with the two
        -- calls above -- see this changeset's own header for the full
        -- reasoning and the measurement that verified each pin's effect.
        PERFORM set_config('enable_seqscan', 'off', true);
        PERFORM set_config('enable_sort', 'off', true);

        RETURN QUERY
        WITH batch AS (
            SELECT c.chash AS b_chash, c.embedding_768 AS b_emb, c.embedding_model AS b_model
              FROM nexus.chunks c
             WHERE c.embedding_model = p_embedding_model
               AND c.tenant_id = p_tenant
               AND (c.collection_id = v_cid)
               AND c.embedding_768 IS NOT NULL
               AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
        ),
        nearest AS (
            SELECT encode(b.b_chash, 'hex')                     AS m_chash,
                   b.b_chash                                    AS m_chash_bytes,
                   b.b_model                                    AS m_model,
                   n.n_topic_id                                 AS m_topic_id,
                   (1 - n.n_dist)::double precision              AS m_sim
              FROM batch b
              CROSS JOIN LATERAL (
                  SELECT ct.topic_id AS n_topic_id,
                         (ct.embedding_768 OPERATOR(nexus.<=>) b.b_emb) AS n_dist
                    FROM nexus.taxonomy_centroids ct
                   WHERE ct.embedding_model = p_embedding_model
                     AND ct.tenant_id = p_tenant
                     AND ct.collection_id <> v_cid
                     AND ct.collection_id <> ALL (ARRAY(
                         SELECT cc.collection_id FROM nexus.catalog_collections cc
                          WHERE cc.tenant_id = p_tenant
                            AND cc.embedding_model = p_embedding_model
                            AND cc.superseded_by_id IS NOT NULL))
                     AND ct.embedding_768 IS NOT NULL
                   ORDER BY ct.embedding_768 OPERATOR(nexus.<=>) b.b_emb, ct.topic_id ASC
                   LIMIT 1
              ) n
        ),
        persisted AS (
            -- RDR-225: embedding_model is the chunk's own (it is part of the four-column chunk foreign key).
            INSERT INTO nexus.topic_assignments AS ta
                (tenant_id, doc_id, topic_id, assigned_by, similarity, assigned_at,
                 embedding_model, source_collection_id)
            SELECT current_setting('nexus.tenant', true), n.m_chash_bytes, n.m_topic_id,
                   'projection', n.m_sim, now(), n.m_model,
                   (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection)
              FROM nearest n
            ON CONFLICT (tenant_id, doc_id, topic_id) DO UPDATE SET
                similarity = GREATEST(COALESCE(ta.similarity, -1.0), EXCLUDED.similarity),
                assigned_at = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.assigned_at ELSE ta.assigned_at END,
                -- the model moves with the source collection: the pair is one chunk reference.
                embedding_model = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.embedding_model ELSE ta.embedding_model END,
                -- the id moves with the model: the pair is one chunk reference; a row not moved keeps its id
                source_collection_id = CASE WHEN EXCLUDED.similarity > COALESCE(ta.similarity, -1.0)
                                    THEN EXCLUDED.source_collection_id
                                    ELSE ta.source_collection_id END,
                assigned_by = 'projection'
            RETURNING 1
        )
        SELECT n.m_chash, n.m_topic_id, n.m_sim FROM nearest n;
    ELSE
        RETURN QUERY
        WITH nearest AS (
            SELECT DISTINCT ON (c.chash)
                   encode(c.chash, 'hex')                                          AS m_chash,
                   c.chash                                                         AS m_chash_bytes,
                   c.embedding_model AS m_model,
                   ct.topic_id                                                     AS m_topic_id,
                   (1 - (c.embedding_768 OPERATOR(nexus.<=>) ct.embedding_768))::double precision AS m_sim
              FROM nexus.chunks c
              JOIN nexus.taxonomy_centroids ct
                ON ct.embedding_model = p_embedding_model
               AND ct.tenant_id = p_tenant
               AND (ct.collection_id = v_cid)
               AND ct.embedding_768 IS NOT NULL
             WHERE c.embedding_model = p_embedding_model
               AND c.tenant_id = p_tenant
               AND (c.collection_id = v_cid)
               AND c.embedding_768 IS NOT NULL
               AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
             ORDER BY c.chash, (c.embedding_768 OPERATOR(nexus.<=>) ct.embedding_768) ASC, ct.topic_id ASC
        ),
        persisted AS (
            INSERT INTO nexus.topic_assignments
                (tenant_id, doc_id, topic_id, assigned_by, embedding_model, source_collection_id)
            SELECT current_setting('nexus.tenant', true), n.m_chash_bytes, n.m_topic_id, 'centroid',
                   n.m_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection)
              FROM nearest n
            ON CONFLICT (tenant_id, doc_id, topic_id) DO NOTHING
            RETURNING 1
        )
        SELECT n.m_chash, n.m_topic_id, NULL::double precision FROM nearest n;
    END IF;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.canary_query_ring_upsert(p_tenant text, p_collections text[], p_models text[], p_vectors text[], p_digests bytea[])
 RETURNS integer
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_n       integer := coalesce(cardinality(p_digests), 0);
    v_written integer := 0;
    v_vec     nexus.vector;
    v_dims    integer;
    v_cid     bigint;
    v_name    text;
    v_cids    bigint[]  := ARRAY[]::bigint[];
    v_ring    bigint;
    v_state   integer;
    v_try     integer;
    i         integer;
BEGIN
    IF coalesce(cardinality(p_collections), 0) <> v_n
       OR coalesce(cardinality(p_models), 0)  <> v_n
       OR coalesce(cardinality(p_vectors), 0) <> v_n THEN
        RAISE EXCEPTION 'canary_query_ring_upsert: the four arrays must have the same length'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    FOR i IN 1 .. v_n LOOP
        CONTINUE WHEN p_collections[i] IS NULL OR p_models[i] IS NULL
                      OR p_digests[i] IS NULL OR p_vectors[i] IS NULL;
        v_vec  := p_vectors[i]::nexus.vector;
        v_dims := nexus.vector_dims(v_vec);
        CONTINUE WHEN v_dims NOT IN (384, 768, 1024);
        -- the entry's collection id and its registry label, from the registry in this statement's transaction. A name that does not
        -- resolve under the caller's row-level security (a cross-tenant name, or one with no registry row, including a collection
        -- deleted since the entry was enqueued) raises SQLSTATE 23503, the code assign_from_chashes uses for the same refusal; the id
        -- CHECK would refuse a NULL id anyway, and a silent skip hid the defect (RDR-229 P3.1, linda's ruling). PciQueryRing's writer
        -- retries a failed batch entry by entry, so one such entry does not drop the others. RDR-229 P3.5b: the ring is read and
        -- trimmed by collection_id; the name column is written from the registry's label of that id, never read.
        SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc
         WHERE cc.tenant_id = p_tenant AND cc.name = p_collections[i]
         ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id
         LIMIT 1;
        IF v_cid IS NULL THEN
            RAISE EXCEPTION 'canary_query_ring_upsert: collection % is not registered for tenant % -- register it first via POST /v1/catalog/collections/upsert',
                p_collections[i], p_tenant
                USING ERRCODE = 'foreign_key_violation';
        END IF;
        -- v_state: 0 pending, 1 written, 2 skipped. Two tries: a unique_violation sends the entry round again, so a row a concurrent call
        -- committed between the UPDATE and the INSERT is found by the id on the second try and refreshed.
        v_state := 0;
        FOR v_try IN 1 .. 2 LOOP
            BEGIN
                -- refresh added_at when the digest is already in this collection's ring (by id), else insert
                UPDATE nexus.canary_query_ring r
                   SET added_at = clock_timestamp()
                 WHERE r.tenant_id = p_tenant
                   AND r.collection_id = v_cid
                   AND r.vector_digest = p_digests[i];
                IF NOT FOUND THEN
                    IF v_dims = 384 THEN
                        INSERT INTO nexus.canary_query_ring
                            (tenant_id, collection_id, embedding_model, embedding_384, vector_digest, added_at)
                        VALUES (p_tenant, v_cid, p_models[i], v_vec, p_digests[i], clock_timestamp());
                    ELSIF v_dims = 768 THEN
                        INSERT INTO nexus.canary_query_ring
                            (tenant_id, collection_id, embedding_model, embedding_768, vector_digest, added_at)
                        VALUES (p_tenant, v_cid, p_models[i], v_vec, p_digests[i], clock_timestamp());
                    ELSE
                        INSERT INTO nexus.canary_query_ring
                            (tenant_id, collection_id, embedding_model, embedding_1024, vector_digest, added_at)
                        VALUES (p_tenant, v_cid, p_models[i], v_vec, p_digests[i], clock_timestamp());
                    END IF;
                END IF;
                v_state := 1;
            EXCEPTION
                WHEN foreign_key_violation THEN
                    -- S6: the collection (or its model) is gone since the entry was enqueued. Skip this entry only.
                    v_state := 2;
                WHEN unique_violation THEN
                    -- The name primary key (it stays until P4.1) already holds this digest and no row of this collection id does: a
                    -- concurrent call just committed it (the next try finds it by the id), or the row of that name key carries another
                    -- or no collection id. That row is not restamped here: finding it means reading the name column, which a form A
                    -- reader no longer does, and once P3.7 renames a collection the name key's row may belong to the collection that
                    -- label was renamed away from. It is not counted either.
                    NULL;
            END;
            EXIT WHEN v_state != 0;
        END LOOP;
        IF v_state = 1 THEN
            v_written := v_written + 1;
            v_cids    := v_cids || v_cid;
        ELSIF v_state = 0 THEN
            RAISE WARNING 'canary_query_ring_upsert: a ring entry for collection id % was not written: its name key already holds the digest under another or no collection id',
                v_cid;
        END IF;
    END LOOP;

    -- Trim each ring this call wrote to, in a fixed order (two concurrent calls take the same row locks in the
    -- same order): keep the 32 newest by added_at (ties on the digest), and nothing older than 30 days.
    FOR v_ring IN SELECT u.r FROM unnest(v_cids) AS u(r) GROUP BY u.r ORDER BY u.r LOOP
        DELETE FROM nexus.canary_query_ring d
         WHERE d.tenant_id = p_tenant
           AND d.collection_id = v_ring
           AND (d.added_at < clock_timestamp() - interval '30 days'
                OR d.vector_digest NOT IN (
                       SELECT k.vector_digest
                         FROM nexus.canary_query_ring k
                        WHERE k.tenant_id = p_tenant
                          AND k.collection_id = v_ring
                        ORDER BY k.added_at DESC, k.vector_digest
                        LIMIT 32));
    END LOOP;

    RETURN v_written;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.catalog_documents_owner_to_collection()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_seg    text;
    v_name   text;
    v_cur    text;
    v_ct     text;
    v_em     text;
    v_mv     text;
    v_ls     text;
    v_sup    boolean;
    v_new    text;
    v_holder text;
BEGIN
    IF NEW.deleted_at IS NULL
       AND NEW.physical_collection_id IS NOT NULL
       AND NEW.tumbler ~ '^[0-9]+\.[0-9]+\.[0-9]+' THEN
        v_seg := split_part(NEW.tumbler, '.', 1) || '-' || split_part(NEW.tumbler, '.', 2);
        -- RDR-229 P3.5b: the registry row of the document's collection id, whatever name the document still carries.
        SELECT c.name, c.owner_id, c.content_type, c.embedding_model, c.model_version, c.lifecycle_state,
               (c.superseded_by_id IS NOT NULL)
          INTO v_name, v_cur, v_ct, v_em, v_mv, v_ls, v_sup
          FROM nexus.catalog_collections c
         WHERE c.tenant_id = NEW.tenant_id
           AND c.collection_id = NEW.physical_collection_id
           AND c.content_type IN ('code', 'docs', 'rdr');
        -- Cheap probes first: a settled repo collection (a tumbler-shaped owner) or one already
        -- owned by this very document's owner costs a primary-key read, never the aggregate over
        -- the collection's documents.
        IF FOUND
           AND v_cur IS DISTINCT FROM v_seg
           AND nexus.catalog_collection_owner_replaceable(NEW.tenant_id, v_cur) THEN
            v_new := nexus.catalog_collection_doc_owner(NEW.tenant_id, v_name);
            IF v_new IS NOT NULL AND v_new IS DISTINCT FROM v_cur THEN
                -- catalog-051-2: an unsuperseded, non-quarantine row must not land on a tuple another such row holds; the
                -- advisory lock serialises two writers onto one free tuple (see the BEFORE function above).
                IF v_ls <> 'quarantine' AND NOT v_sup THEN
                    PERFORM pg_advisory_xact_lock(nexus.collection_tuple_lock_key(
                        NEW.tenant_id, v_ct, v_new, v_em, v_mv));
                END IF;
                SELECT h.name INTO v_holder
                  FROM nexus.catalog_collections h
                 WHERE v_ls <> 'quarantine' AND NOT v_sup
                   AND h.tenant_id = NEW.tenant_id
                   AND h.content_type = v_ct
                   AND h.owner_id = v_new
                   AND h.embedding_model = v_em
                   AND h.model_version = v_mv
                   AND h.lifecycle_state <> 'quarantine' AND h.superseded_by_id IS NULL
                   AND h.collection_id <> NEW.physical_collection_id
                 ORDER BY h.name
                 LIMIT 1;
                IF FOUND THEN
                    RAISE NOTICE 'catalog-051: collection % keeps owner_id % (its documents name %, which collection % already holds for this content type, model and version)',
                        v_name, v_cur, v_new, v_holder;
                ELSE
                    RAISE NOTICE 'catalog-044: collection % owner_id % -> % (from its documents)',
                        v_name, v_cur, v_new;
                    UPDATE nexus.catalog_collections c
                       SET owner_id = v_new
                     WHERE c.tenant_id = NEW.tenant_id
                       AND c.collection_id = NEW.physical_collection_id
                       AND c.content_type IN ('code', 'docs', 'rdr')
                       AND c.owner_id IS DISTINCT FROM v_new
                       -- Re-checked on the row being updated: under READ COMMITTED a concurrent
                       -- transaction may have committed a repo owner since the SELECT above, and
                       -- this predicate is re-evaluated against that new row version, so a curator
                       -- (or slug) derivation cannot overwrite it.
                       AND nexus.catalog_collection_owner_replaceable(c.tenant_id, c.owner_id);
                END IF;
            END IF;
        END IF;
    END IF;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.catalog_reconcile_commit(p_owner text, p_run_id text)
 RETURNS jsonb
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_tenant     text := current_setting('nexus.tenant', true);
    v_now        timestamptz := now();
    v_run        nexus.catalog_reconcile_runs%ROWTYPE;
    v_staged     integer;
    v_complete   boolean;
    v_root       text;
    v_otype      text;
    v_root_norm  text := '';
    v_next       bigint;
    v_high       bigint;
    v_cursor     bigint := 0;
    v_inserters  integer := 0;
    v_cur        text;        -- the file_path of the staged row being written, named in a failure
    v_sqls       text[];
    v_probes     text[];
    v_phase      integer;
    v_msg        text;
    v_state      text;
    v_pmsg       text;
    v_pstate     text;
    v_n          integer;
    v_b          boolean;
    v_segs       text[];
    v_seg        text;
    v_name       text;
    v_nc         text := '';  -- prefixed to every dynamic statement: text that is not a constant keeps plpgsql_check off it
    v_raw        text;
    v_probe      text;
    v_coll_path  text;
    v_coll_uri   text;
    v_rows       jsonb;
    v_outcome    jsonb;
    v_src       text;        -- the columns of one row of the link move loop (plpgsql_check cannot follow a record over dynamic SQL)
    v_dst        text;
    v_ltype      text;
    v_fspan      text;
    v_tspan      text;
    v_by         text;
    v_trash      text;        -- the tumbler of one row of a trash loop
BEGIN
    -- Every statement over the working set is dynamic: the temp tables do not exist until this call creates them,
    -- so a static statement is a plpgsql_check error (the precedent is vectors-056). Parameters of every EXECUTE:
    -- $1 tenant, $2 owner, $3 run id, $4 now, $5 normalised repo_root, $6 repo_root, $7 owner type, $8 cursor,
    -- $9 number of inserted rows.
    IF v_tenant IS NULL OR v_tenant = '' THEN
        RAISE EXCEPTION 'reconcile_commit no_tenant: nexus.tenant is not set';
    END IF;

    -- ── guards ──────────────────────────────────────────────────────────
    SELECT * INTO v_run
      FROM nexus.catalog_reconcile_runs h
     WHERE h.tenant_id = v_tenant AND h.run_id = p_run_id AND h.owner_tumbler = p_owner
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reconcile_commit run_not_found: no staged run % for owner % (reaped or never staged)',
            p_run_id, p_owner;
    END IF;
    IF v_run.state = 'committed' THEN
        RETURN v_run.outcome;
    END IF;
    SELECT count(*) INTO v_staged
      FROM nexus.catalog_reconcile_rows r WHERE r.tenant_id = v_tenant AND r.run_id = p_run_id;
    IF v_staged <> v_run.expected_rows THEN
        RAISE EXCEPTION 'reconcile_commit incomplete_stage: run % holds % staged rows but expected %; a stage page was lost, so nothing was written',
            p_run_id, v_staged, v_run.expected_rows;
    END IF;
    v_complete := (v_run.walk = 'complete');

    -- ── the working set (dropped at commit; refreshed if the function runs twice in one transaction) ──
    FOREACH v_name IN ARRAY ARRAY['_rc_w', '_rc_a', '_rc_e', '_rc_g', '_rc_mv', '_rc_o', '_rc_h', '_rc_m', '_rc_t'] LOOP
        IF to_regclass('pg_temp.' || v_name) IS NOT NULL THEN
            EXECUTE 'DROP TABLE pg_temp.' || quote_ident(v_name);
        END IF;
    END LOOP;

    EXECUTE v_nc || $s$
    CREATE TEMP TABLE _rc_w ON COMMIT DROP AS
    SELECT r.seq, r.kind, r.file_path, r.content_type, r.title, r.physical_collection,
           (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = $1 AND cc.name = r.physical_collection) AS physical_collection_id,
           r.head_hash,
           r.source_mtime, r.content_hash, r.base_metadata, r.stamp, r.sensitive,
           ''::text    AS raw_path,
           ''::text    AS derived_uri,
           NULL::text  AS refused,
           NULL::text  AS a_tumbler,
           NULL::text  AS b_tumbler,
           NULL::text  AS b_owner,
           NULL::text  AS target,
           NULL::text  AS canon,
           NULL::text[] AS seen,
           NULL::text  AS idx_state,
           ''::text    AS idx_hash,
           false       AS content_changed,
           false       AS selected,
           false       AS repoint,
           '{}'::jsonb AS delta,
           false       AS is_new,
           false       AS ins,
           NULL::text  AS group_first,
           false       AS group_sens,
           NULL::text  AS new_tumbler,
           false       AS created,
           NULL::text  AS pred_tumbler,
           false       AS inherited,
           false       AS row_sens,
           NULL::text  AS foreign_t,
           NULL::text  AS out_tumbler,
           NULL::text  AS out_action
      FROM nexus.catalog_reconcile_rows r
     WHERE r.tenant_id = $1 AND r.run_id = $3
    $s$ USING v_tenant, p_owner, p_run_id;
    EXECUTE v_nc || 'CREATE UNIQUE INDEX _rc_w_path ON _rc_w (file_path)';
    EXECUTE v_nc || 'ANALYZE _rc_w';   -- a temp table has no statistics until told; the joins below are chosen from them
    EXECUTE v_nc || 'CREATE TEMP TABLE _rc_t (tumbler text, kind text, file_path text) ON COMMIT DROP';
    EXECUTE v_nc || 'CREATE TEMP TABLE _rc_m (tumbler text, file_path text, miss integer, meta jsonb, renamed_to text, fate text) ON COMMIT DROP';

    -- ── the owner row (ensureOwnerRow) ──────────────────────────────────
    SELECT o.repo_root, o.owner_type INTO v_root, v_otype
      FROM nexus.catalog_owners o WHERE o.tenant_id = v_tenant AND o.tumbler_prefix = p_owner;
    IF NOT FOUND THEN
        -- register would create it as (name = the prefix, type repo) behind the identity guard
        IF EXISTS (SELECT 1 FROM nexus.catalog_owners o
                    WHERE o.tenant_id = v_tenant AND o.name = p_owner AND o.owner_type = 'repo'
                      AND o.tumbler_prefix <> p_owner) THEN
            RAISE EXCEPTION 'reconcile_commit owner_identity_conflict: owner name % (type repo) already belongs to another address; register the owner first', p_owner;
        END IF;
        INSERT INTO nexus.catalog_owners (tenant_id, tumbler_prefix, name, owner_type, repo_hash, description,
                                          repo_root, head_hash, next_seq)
        VALUES (v_tenant, p_owner, p_owner, 'repo', NULL, NULL, '', NULL, 0)
        ON CONFLICT (tenant_id, tumbler_prefix) DO NOTHING;
        v_root := '';
        v_otype := 'repo';
    END IF;

    -- ── the derived source_uri (deriveSourceUri, lexical) and the containment guard ──
    IF left(coalesce(v_root, ''), 1) = '/' THEN
        v_segs := '{}';
        FOREACH v_seg IN ARRAY string_to_array(v_root, '/') LOOP
            IF v_seg = '' OR v_seg = '.' THEN CONTINUE;
            ELSIF v_seg = '..' THEN
                IF cardinality(v_segs) > 0 THEN v_segs := v_segs[1:cardinality(v_segs) - 1]; END IF;
            ELSE v_segs := v_segs || v_seg;
            END IF;
        END LOOP;
        v_root_norm := '/' || array_to_string(v_segs, '/');
    END IF;

    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET raw_path = CASE WHEN left(w.file_path, 1) = '/' THEN w.file_path
                           WHEN $5 <> '' THEN rtrim($5, '/') || '/' || w.file_path
                           ELSE '' END
     WHERE w.kind IN ('present', 'keep') AND w.file_path <> ''$s$
        USING v_tenant, p_owner, p_run_id, v_now, v_root_norm;
    EXECUTE v_nc || 'UPDATE _rc_w w SET derived_uri = ''file://'' || w.raw_path WHERE w.raw_path <> ''''';
    -- a path with a dot segment, a doubled or a trailing slash is normalised (Path.normalize)
    FOR v_cur, v_raw IN EXECUTE v_nc || $s$SELECT w.file_path, w.raw_path FROM _rc_w w
                WHERE w.raw_path <> '' AND (w.raw_path ~ '(^|/)\.{1,2}(/|$)' OR w.raw_path ~ '//' OR w.raw_path ~ '.+/$')$s$
    LOOP
        v_segs := '{}';
        FOREACH v_seg IN ARRAY string_to_array(v_raw, '/') LOOP
            IF v_seg = '' OR v_seg = '.' THEN CONTINUE;
            ELSIF v_seg = '..' THEN
                IF cardinality(v_segs) > 0 THEN v_segs := v_segs[1:cardinality(v_segs) - 1]; END IF;
            ELSE v_segs := v_segs || v_seg;
            END IF;
        END LOOP;
        EXECUTE v_nc || 'UPDATE _rc_w w SET derived_uri = $1 WHERE w.file_path = $2'
            USING 'file:///' || array_to_string(v_segs, '/'), v_cur;
    END LOOP;
    v_cur := NULL;

    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET refused = 'derived source_uri ' || w.derived_uri || ' lies outside the owner repo_root ' || $6
     WHERE w.kind = 'present' AND $7 = 'repo' AND $5 <> '' AND w.derived_uri <> ''
       AND NOT (substr(w.derived_uri, 8) = $5
                OR starts_with(substr(w.derived_uri, 8), CASE WHEN $5 = '/' THEN '/' ELSE $5 || '/' END))$s$
        USING v_tenant, p_owner, p_run_id, v_now, v_root_norm, v_root, v_otype;

    -- ── a present row whose collection has no registry row (RDR-229 P3.1, nexus-p2m1x.17) ──
    -- The id written beside physical_collection is the registry's; a name with no registry row has none, and the
    -- catalog_documents_physical_collection_id_check (name set, id NULL) would fail the whole commit with write_failed.
    -- The row is refused with a reason, as a path outside the owner root is; the other rows commit. The predicate is
    -- the one the id lookups below use (cc.tenant_id = tenant AND cc.name = the staged name, no other filter), and an
    -- empty name is left alone, as the CHECK does ('' means unset).
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET refused = 'unregistered_collection: physical_collection ' || w.physical_collection || ' has no registry row'
     WHERE w.kind = 'present' AND w.refused IS NULL AND NULLIF(w.physical_collection, '') IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM nexus.catalog_collections cc
                        WHERE cc.tenant_id = $1 AND cc.name = w.physical_collection)$s$ USING v_tenant;

    -- ── match arm (a): the live row under the owner with the same file_path ──
    -- rn = 1 is the row the client path writes to. For a present row that is update_many's: the one documentsByOwner
    -- lists last (the greatest tumbler in the database's text order). For a deleted row it is by_file_path's: match[0]
    -- of documentsByOwnerAndFilePath, ORDER BY tumbler, the FIRST in that order. The others are reported as duplicate_path.
    EXECUTE v_nc || $s$
    CREATE TEMP TABLE _rc_a ON COMMIT DROP AS
    SELECT d.file_path, d.tumbler,
           CASE WHEN x.kind = 'deleted'
                THEN row_number() OVER (PARTITION BY d.file_path ORDER BY d.tumbler ASC)
                ELSE row_number() OVER (PARTITION BY d.file_path ORDER BY d.tumbler DESC) END AS rn
      FROM nexus.catalog_documents d
      JOIN _rc_w x ON x.file_path = d.file_path
     WHERE d.tenant_id = $1 AND d.deleted_at IS NULL
       AND starts_with(d.tumbler, $2 || '.')$s$ USING v_tenant, p_owner;
    EXECUTE v_nc || $s$
    UPDATE _rc_w w SET a_tumbler = a.tumbler
      FROM _rc_a a
     WHERE a.file_path = w.file_path AND a.rn = 1 AND w.refused IS NULL$s$;

    -- ── match arm (b): the live row (any owner) whose source_uri is the derived one ──
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET b_tumbler = d.tumbler,
           b_owner = regexp_replace(d.tumbler, '\.[^.]+$', '')
      FROM nexus.catalog_documents d
     WHERE w.kind IN ('present', 'keep') AND w.refused IS NULL AND w.a_tumbler IS NULL AND w.derived_uri <> ''
       AND d.tenant_id = $1 AND d.deleted_at IS NULL AND d.source_uri = w.derived_uri$s$ USING v_tenant;

    -- ── what the matched row holds before any write (index_state and hash are read before the update) ──
    EXECUTE v_nc || 'UPDATE _rc_w w SET target = coalesce(w.a_tumbler, w.b_tumbler)';
    EXECUTE v_nc || 'ANALYZE _rc_w';
    EXECUTE v_nc || $s$
    UPDATE _rc_w w SET idx_state = t.index_state, idx_hash = t.index_content_hash
      FROM nexus.catalog_documents t
     WHERE w.kind IN ('present', 'keep') AND w.target IS NOT NULL AND t.tenant_id = $1
       AND t.tumbler = w.target$s$ USING v_tenant;

    -- ── the write target: an update addressed at an alias lands on its canonical row ──
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET canon = coalesce(w.a_tumbler, CASE WHEN w.b_owner = $2 THEN w.b_tumbler END)
     WHERE w.kind = 'present' AND w.refused IS NULL$s$ USING v_tenant, p_owner;
    EXECUTE v_nc || 'UPDATE _rc_w w SET seen = ARRAY[w.canon] WHERE w.canon IS NOT NULL';
    EXECUTE v_nc || $s$SELECT EXISTS (SELECT 1 FROM _rc_w w JOIN nexus.catalog_documents d
                 ON d.tenant_id = $1 AND d.tumbler = w.canon AND d.alias_of <> '')$s$ INTO v_b USING v_tenant;
    IF v_b THEN
        FOR i IN 1..16 LOOP
            EXECUTE v_nc || $s$
            UPDATE _rc_w w SET canon = d.alias_of, seen = w.seen || d.alias_of
              FROM nexus.catalog_documents d, nexus.catalog_documents t
             WHERE w.canon IS NOT NULL
               AND d.tenant_id = $1 AND d.tumbler = w.canon AND d.deleted_at IS NULL AND d.alias_of <> ''
               AND NOT (d.alias_of = ANY (w.seen))
               AND t.tenant_id = $1 AND t.tumbler = d.alias_of AND t.deleted_at IS NULL$s$ USING v_tenant;
            GET DIAGNOSTICS v_n = ROW_COUNT;
            EXIT WHEN v_n = 0;
        END LOOP;
    END IF;

    -- ── the five-arm update predicate on each arm-(a) row of a present kind ──
    EXECUTE v_nc || $s$
    CREATE TEMP TABLE _rc_e ON COMMIT DROP AS
    SELECT w.file_path,
           (SELECT coalesce(jsonb_object_agg(e.key, e.value), '{}'::jsonb)
              FROM jsonb_each(w.stamp) e
             WHERE e.key NOT IN ('tags', 'category')
                OR (d.metadata -> e.key) IS NULL
                OR (d.metadata -> e.key) IN ('null'::jsonb, '""'::jsonb, '[]'::jsonb, '{}'::jsonb)) AS eff
      FROM _rc_w w
      JOIN nexus.catalog_documents d ON d.tenant_id = $1 AND d.tumbler = w.a_tumbler
     WHERE w.kind = 'present' AND w.a_tumbler IS NOT NULL$s$ USING v_tenant;
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET content_changed = (w.content_hash <> '' AND coalesce(d.metadata ->> 'content_hash', '') <> w.content_hash),
           delta = w.base_metadata || (es.eff - ARRAY(SELECT jsonb_object_keys(w.base_metadata))),
           selected = (coalesce(d.head_hash, '') <> w.head_hash
                    OR (d.physical_collection_id IS NOT NULL AND w.physical_collection_id IS NOT NULL AND d.physical_collection_id <> w.physical_collection_id)
                    OR d.source_mtime <> w.source_mtime
                    OR (w.content_hash <> '' AND coalesce(d.metadata ->> 'content_hash', '') <> w.content_hash)
                    OR EXISTS (SELECT 1 FROM jsonb_each(es.eff) e
                                WHERE NOT (coalesce(d.metadata, '{}'::jsonb) ? e.key)
                                   OR (coalesce(d.metadata, '{}'::jsonb) -> e.key) IS DISTINCT FROM e.value))
      FROM _rc_e es, nexus.catalog_documents d
     WHERE es.file_path = w.file_path AND d.tenant_id = $1 AND d.tumbler = w.a_tumbler$s$ USING v_tenant;

    -- ── a same_owner_by_uri row with a stale physical_collection is repointed, and nothing else is written ──
    EXECUTE v_nc || $s$
    UPDATE _rc_w w SET repoint = true
      FROM nexus.catalog_documents d
     WHERE w.kind = 'present' AND w.refused IS NULL AND w.a_tumbler IS NULL AND w.b_owner = $2
       AND d.tenant_id = $1 AND d.tumbler = w.b_tumbler
       AND (d.physical_collection_id IS NOT NULL AND w.physical_collection_id IS NOT NULL AND d.physical_collection_id <> w.physical_collection_id)$s$
        USING v_tenant, p_owner;
    EXECUTE v_nc || 'ANALYZE _rc_w';   -- selected and repoint are set now; the next statements join on them

    -- ── the RDR-231 collection-move rewrite of a note URI: refuse a collision before any write ──
    -- RDR-229 P2.10: the rule is NoteUri.moveTo's. A moved document's URI is rewritten only when it is an nx-note://
    -- URI of a note, that is, when the document's own (old) collection carries no rdr__, docs__ or code__ prefix.
    -- chroma:// residue, the legacy spelling and an nx-note:// value with a file-routed segment keep their segment:
    -- moving one onto a prefix-free label would turn residue into a note (NoteUri.isNote reads only the segment).
    -- The same test sits in both UPDATEs below. The prefix list is NoteUri.FILE_ROUTED_PREFIXES, and starts_with is
    -- used, never LIKE, because _ is a LIKE wildcard.
    EXECUTE v_nc || $s$
    CREATE TEMP TABLE _rc_mv ON COMMIT DROP AS
    SELECT x.file_path, x.canon, x.rewritten
      FROM (SELECT w.file_path, w.canon,
                   CASE WHEN starts_with(d.source_uri, 'nx-note://' || (SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id) || '/')
                             AND NOT (starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'rdr__') OR starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'docs__')
                                 OR starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'code__'))
                        THEN 'nx-note://' || w.physical_collection || '/'
                             || substr(d.source_uri, length('nx-note://' || (SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id) || '/') + 1)
                        ELSE d.source_uri END AS rewritten,
                   d.source_uri AS current_uri
              FROM _rc_w w
              JOIN nexus.catalog_documents d ON d.tenant_id = $1 AND d.tumbler = w.canon AND d.deleted_at IS NULL
             WHERE (w.selected OR w.repoint)
               AND (w.physical_collection_id IS NOT NULL AND d.physical_collection_id IS NOT NULL AND w.physical_collection_id <> d.physical_collection_id)) x
     WHERE x.rewritten <> x.current_uri$s$ USING v_tenant;
    EXECUTE v_nc || $s$
    SELECT mv.file_path, mv.rewritten
      FROM _rc_mv mv
     WHERE EXISTS (SELECT 1 FROM _rc_mv o WHERE o.rewritten = mv.rewritten AND o.canon <> mv.canon)
        OR EXISTS (SELECT 1 FROM nexus.catalog_documents h
                    WHERE h.tenant_id = $1 AND h.deleted_at IS NULL AND h.source_uri = mv.rewritten
                      AND h.tumbler <> mv.canon)
     ORDER BY mv.file_path LIMIT 1$s$ INTO v_coll_path, v_coll_uri USING v_tenant;
    IF v_coll_path IS NOT NULL THEN
        RAISE EXCEPTION 'reconcile_commit source_uri_collision: moving % to its new collection would give it source_uri %, which another live document holds or another row of the run also takes; nothing was written',
            v_coll_path, v_coll_uri;
    END IF;

    -- ── new rows: two rows deriving one source_uri share one tumbler ──
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET is_new = true
     WHERE w.kind = 'present' AND w.refused IS NULL AND w.a_tumbler IS NULL AND w.b_tumbler IS NULL$s$;
    EXECUTE v_nc || $s$
    CREATE TEMP TABLE _rc_g ON COMMIT DROP AS
    SELECT w.file_path,
           row_number() OVER (PARTITION BY CASE WHEN w.derived_uri = '' THEN w.file_path ELSE w.derived_uri END
                              ORDER BY w.seq) AS rn,
           first_value(w.file_path) OVER (PARTITION BY CASE WHEN w.derived_uri = '' THEN w.file_path ELSE w.derived_uri END
                                          ORDER BY w.seq) AS first_path,
           bool_or(w.sensitive) OVER (PARTITION BY CASE WHEN w.derived_uri = '' THEN w.file_path ELSE w.derived_uri END) AS grp_sens
      FROM _rc_w w WHERE w.is_new$s$;
    EXECUTE v_nc || $s$
    UPDATE _rc_w w SET ins = (g.rn = 1), group_first = g.first_path, group_sens = g.grp_sens
      FROM _rc_g g WHERE g.file_path = w.file_path$s$;
    EXECUTE v_nc || 'SELECT count(*) FROM _rc_w w WHERE w.ins' INTO v_inserters;

    IF v_inserters > 0 THEN
        -- the claimNextSeq contract: owner row FOR UPDATE, the cursor at the greater of next_seq and the highest
        -- child sequence (tombstones included), one increment per inserted row, one next_seq write
        SELECT o.next_seq INTO v_next
          FROM nexus.catalog_owners o WHERE o.tenant_id = v_tenant AND o.tumbler_prefix = p_owner FOR UPDATE;
        SELECT coalesce(max(CASE WHEN substr(d.tumbler, length(p_owner) + 2) ~ '^[0-9]+$'
                                 THEN substr(d.tumbler, length(p_owner) + 2)::bigint END), 0)
          INTO v_high
          FROM nexus.catalog_documents d
         WHERE d.tenant_id = v_tenant AND starts_with(d.tumbler, p_owner || '.');
        v_cursor := greatest(v_next, v_high);
        EXECUTE v_nc || $s$
        UPDATE _rc_w w SET new_tumbler = $2 || '.' || ($8 + x.n)
          FROM (SELECT i.file_path, row_number() OVER (ORDER BY i.seq) AS n FROM _rc_w i WHERE i.ins) x
         WHERE x.file_path = w.file_path$s$
            USING v_tenant, p_owner, p_run_id, v_now, v_root_norm, v_root, v_otype, v_cursor;
        EXECUTE v_nc || $s$
        UPDATE _rc_w a SET new_tumbler = f.new_tumbler
          FROM _rc_w f WHERE a.is_new AND NOT a.ins AND f.file_path = a.group_first$s$;
        UPDATE nexus.catalog_owners o SET next_seq = v_cursor + v_inserters
         WHERE o.tenant_id = v_tenant AND o.tumbler_prefix = p_owner;

        -- delete-then-re-index keeps the protection: a sensitive tombstoned predecessor of the URI is inherited
        EXECUTE v_nc || $s$
        UPDATE _rc_w w SET pred_tumbler = p.tumbler, inherited = p.sensitive
          FROM (SELECT DISTINCT ON (d.source_uri) d.source_uri, d.tumbler, d.sensitive
                  FROM nexus.catalog_documents d
                 WHERE d.tenant_id = $1 AND d.deleted_at IS NOT NULL
                   AND d.source_uri IN (SELECT i.derived_uri FROM _rc_w i WHERE i.ins AND i.derived_uri <> '')
                 ORDER BY d.source_uri, d.deleted_at DESC, d.tumbler DESC) p
         WHERE w.ins AND w.derived_uri <> '' AND w.derived_uri = p.source_uri$s$ USING v_tenant;
        EXECUTE v_nc || 'UPDATE _rc_w w SET row_sens = (w.group_sens OR w.inherited) WHERE w.ins';
    END IF;
    EXECUTE v_nc || 'ANALYZE _rc_w';   -- the write statements join this table on columns set since the last analyze

    -- ── the writes: update, repoint, insert. Each is one set-based statement; on a failure it is retried one row
    --    at a time in a rolled-back subtransaction so that the failed commit can name the row (residual 4). ──
    v_sqls := ARRAY[
        $q$UPDATE nexus.catalog_documents d
              SET head_hash = u.head_hash,
                  physical_collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = d.tenant_id AND cc.name = u.physical_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1),
                  source_mtime = u.source_mtime,
                  metadata = CASE WHEN u.delta = '{}'::jsonb THEN d.metadata
                                  ELSE coalesce(d.metadata, '{}'::jsonb) || u.delta END,
                  chunk_count = CASE WHEN mc.n = 0 AND d.chunk_count > 0 THEN d.chunk_count ELSE mc.n END,
                  indexed_at = CASE WHEN d.head_hash IS DISTINCT FROM u.head_hash THEN $3 ELSE d.indexed_at END,
                  source_uri = CASE
                      WHEN (u.physical_collection_id IS NOT NULL AND d.physical_collection_id IS NOT NULL AND u.physical_collection_id <> d.physical_collection_id)
                           AND starts_with(d.source_uri, 'nx-note://' || (SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id) || '/')
                           AND NOT (starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'rdr__') OR starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'docs__')
                                OR starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'code__'))
                          THEN 'nx-note://' || u.physical_collection || '/'
                               || substr(d.source_uri, length('nx-note://' || (SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id) || '/') + 1)
                      ELSE d.source_uri END
             FROM (SELECT DISTINCT ON (w.canon) w.canon, w.head_hash, w.physical_collection, w.physical_collection_id, w.source_mtime, w.delta
                     FROM _rc_w w WHERE w.selected AND %s ORDER BY w.canon, w.seq DESC) u
             CROSS JOIN LATERAL (SELECT count(*)::integer AS n FROM nexus.catalog_document_chunks c
                                  WHERE c.tenant_id = $1 AND c.doc_id = u.canon) mc
            WHERE d.tenant_id = $1 AND d.tumbler = u.canon AND d.deleted_at IS NULL$q$,
        $q$UPDATE nexus.catalog_documents d
              SET physical_collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = d.tenant_id AND cc.name = u.physical_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1),
                  chunk_count = CASE WHEN mc.n = 0 AND d.chunk_count > 0 THEN d.chunk_count ELSE mc.n END,
                  source_uri = CASE
                      WHEN starts_with(d.source_uri, 'nx-note://' || (SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id) || '/')
                           AND NOT (starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'rdr__') OR starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'docs__')
                                OR starts_with((SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id), 'code__'))
                          THEN 'nx-note://' || u.physical_collection || '/'
                               || substr(d.source_uri, length('nx-note://' || (SELECT dc.name FROM nexus.catalog_collections dc WHERE dc.tenant_id = d.tenant_id AND dc.collection_id = d.physical_collection_id) || '/') + 1)
                      ELSE d.source_uri END
             FROM (SELECT DISTINCT ON (w.canon) w.canon, w.physical_collection
                     FROM _rc_w w WHERE w.repoint AND %s ORDER BY w.canon, w.seq DESC) u
             CROSS JOIN LATERAL (SELECT count(*)::integer AS n FROM nexus.catalog_document_chunks c
                                  WHERE c.tenant_id = $1 AND c.doc_id = u.canon) mc
            WHERE d.tenant_id = $1 AND d.tumbler = u.canon AND d.deleted_at IS NULL$q$,
        $q$WITH ins AS (
              INSERT INTO nexus.catalog_documents
                     (tenant_id, tumbler, title, author, year, content_type, file_path, corpus,
                      physical_collection_id, chunk_count, head_hash, indexed_at, metadata, source_mtime, alias_of, source_uri,
                      bib_year, bib_authors, bib_venue, bib_citation_count, bib_semantic_scholar_id,
                      bib_openalex_id, bib_doi, bib_enriched_at, sensitive)
              SELECT $1, w.new_tumbler, w.title, '', 0, w.content_type, w.file_path, '',
                     (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = $1 AND cc.name = w.physical_collection),
                     0, w.head_hash, NULL::timestamptz,
                     NULLIF(w.base_metadata || (w.stamp - ARRAY(SELECT jsonb_object_keys(w.base_metadata))), '{}'::jsonb),
                     w.source_mtime, '', w.derived_uri,
                     0, '', '', 0, '', '', '', NULL::timestamptz, w.row_sens
                FROM _rc_w w WHERE w.ins AND %s ORDER BY w.seq
              ON CONFLICT (tenant_id, source_uri) WHERE deleted_at IS NULL AND source_uri <> '' DO NOTHING
              RETURNING tumbler)
           UPDATE _rc_w w SET created = true FROM ins WHERE w.ins AND w.new_tumbler = ins.tumbler$q$];
    v_probes := ARRAY[
        'SELECT file_path FROM _rc_w WHERE selected ORDER BY seq',
        'SELECT file_path FROM _rc_w WHERE repoint ORDER BY seq',
        'SELECT file_path FROM _rc_w WHERE ins ORDER BY seq'];
    FOR v_phase IN 1..3 LOOP
        BEGIN
            EXECUTE format(v_sqls[v_phase], 'true') USING v_tenant, p_owner, v_now, NULL::text;
        EXCEPTION WHEN OTHERS THEN
            GET STACKED DIAGNOSTICS v_msg = MESSAGE_TEXT, v_state = RETURNED_SQLSTATE;
            IF v_state IN ('57014', '40P01', '40001', '55P03') OR v_msg LIKE 'reconcile_commit %' THEN
                RAISE;
            END IF;
            v_cur := NULL;
            FOR v_probe IN EXECUTE v_probes[v_phase] LOOP
                BEGIN
                    EXECUTE format(v_sqls[v_phase], 'w.file_path = $4') USING v_tenant, p_owner, v_now, v_probe;
                    RAISE EXCEPTION 'reconcile_probe' USING ERRCODE = 'RC999';
                EXCEPTION WHEN OTHERS THEN
                    GET STACKED DIAGNOSTICS v_pmsg = MESSAGE_TEXT, v_pstate = RETURNED_SQLSTATE;
                    IF v_pstate <> 'RC999' THEN
                        v_cur := v_probe;
                        v_msg := v_pmsg;
                        EXIT;
                    END IF;
                END;
            END LOOP;
            IF v_cur IS NULL THEN
                RAISE EXCEPTION 'reconcile_commit write_failed: % (no single staged row reproduces it); nothing was written', v_msg;
            END IF;
            RAISE EXCEPTION 'reconcile_commit write_failed: file_path %: SQLSTATE %: %. Nothing was written. Operator action: fix or remove that file, then re-run nx index repo.',
                v_cur, v_pstate, v_msg;
        END;
    END LOOP;

    -- a lost insert race: the row that won holds the URI (the seq numbers claimed are burned)
    EXECUTE v_nc || 'SELECT EXISTS (SELECT 1 FROM _rc_w w WHERE w.ins AND NOT w.created)' INTO v_b;
    IF v_b THEN
        EXECUTE v_nc || $s$SELECT EXISTS (SELECT 1 FROM _rc_w w WHERE w.ins AND NOT w.created
                      AND NOT EXISTS (SELECT 1 FROM nexus.catalog_documents d
                                       WHERE d.tenant_id = $1 AND d.deleted_at IS NULL
                                         AND d.source_uri = w.derived_uri AND w.derived_uri <> ''))$s$ INTO v_b USING v_tenant;
        IF v_b THEN
            RAISE EXCEPTION 'reconcile_commit insert_race_lost: a row lost its insert race but no live winner holds its source_uri (a concurrent tombstone); retry';
        END IF;
        EXECUTE v_nc || $s$
        UPDATE _rc_w w
           SET b_tumbler = d.tumbler, b_owner = regexp_replace(d.tumbler, '\.[^.]+$', ''), is_new = false
          FROM nexus.catalog_documents d
         WHERE w.is_new AND d.tenant_id = $1 AND d.deleted_at IS NULL AND d.source_uri = w.derived_uri
           AND w.derived_uri IN (SELECT l.derived_uri FROM _rc_w l WHERE l.ins AND NOT l.created)$s$ USING v_tenant;
    END IF;

    -- one audit row per created row born flagged (register_inherit names the predecessor, else register_set)
    EXECUTE v_nc || $s$
    INSERT INTO nexus.catalog_sensitivity_changes (tenant_id, tumbler, old, new, reason, actor)
    SELECT $1, w.new_tumbler, false, true,
           CASE WHEN w.inherited THEN 'register_inherit predecessor=' || w.pred_tumbler ELSE 'register_set' END,
           'engine'
      FROM _rc_w w WHERE w.ins AND w.created AND w.row_sens
     ORDER BY w.seq$s$ USING v_tenant;

    -- ── housekeeping, only on a complete walk ──
    IF v_complete THEN
        EXECUTE v_nc || $s$
        CREATE TEMP TABLE _rc_o ON COMMIT DROP AS
        SELECT d.tumbler, d.file_path,
               coalesce(d.metadata ->> 'content_hash', '') AS ch,
               CASE WHEN d.metadata ->> 'miss_count' ~ '^[0-9]+$' THEN (d.metadata ->> 'miss_count')::integer ELSE 0 END AS miss,
               d.metadata AS meta,
               EXISTS (SELECT 1 FROM _rc_w x WHERE x.file_path = d.file_path AND x.kind IN ('present', 'keep')) AS in_p
          FROM nexus.catalog_documents d
         WHERE d.tenant_id = $1 AND d.deleted_at IS NULL AND starts_with(d.tumbler, $2 || '.')$s$ USING v_tenant, p_owner;
        EXECUTE v_nc || $s$
        CREATE TEMP TABLE _rc_h ON COMMIT DROP AS
        SELECT DISTINCT ON (o.ch) o.ch, o.tumbler AS target
          FROM _rc_o o WHERE o.in_p AND o.ch <> '' ORDER BY o.ch, o.tumbler DESC$s$;
        EXECUTE v_nc || 'ANALYZE _rc_o';
        EXECUTE v_nc || 'ANALYZE _rc_h';
        EXECUTE v_nc || $s$
        INSERT INTO _rc_m
        SELECT o.tumbler, o.file_path, o.miss, o.meta, h.target,
               CASE WHEN h.target IS NOT NULL THEN 'rename'
                    WHEN o.miss + 1 >= 2 THEN 'sweep'
                    ELSE 'miss' END
          FROM _rc_o o LEFT JOIN _rc_h h ON o.ch <> '' AND h.ch = o.ch
         WHERE NOT o.in_p$s$;
        EXECUTE v_nc || 'ANALYZE _rc_m';

        -- a rename carries non_evidentiary to the target when the old row has it and the target lacks it
        EXECUTE v_nc || $s$
        UPDATE nexus.catalog_documents t
           SET metadata = coalesce(t.metadata, '{}'::jsonb) || '{"non_evidentiary": true}'::jsonb
         WHERE t.tenant_id = $1 AND t.deleted_at IS NULL
           AND t.tumbler IN (SELECT m.renamed_to FROM _rc_m m
                              WHERE m.fate = 'rename' AND (m.meta -> 'non_evidentiary') IS NOT NULL
                                AND (m.meta -> 'non_evidentiary') NOT IN
                                    ('null'::jsonb, 'false'::jsonb, '0'::jsonb, '""'::jsonb, '[]'::jsonb, '{}'::jsonb))
           AND ((t.metadata -> 'non_evidentiary') IS NULL
                OR (t.metadata -> 'non_evidentiary') IN
                   ('null'::jsonb, 'false'::jsonb, '0'::jsonb, '""'::jsonb, '[]'::jsonb, '{}'::jsonb))$s$ USING v_tenant;

        -- links move from or to the old row, both endpoints mapped through this run's rename map; a link that
        -- becomes a self-link or touches a swept row is skipped here, and nexus.catalog_link_write (catalog-048-4,
        -- the one link write: today's POST /link) resolves alias_of on both endpoints, skips a dangling one and
        -- inserts only when the (from, to, link_type) the client names is absent, copying created_by and the spans
        -- but not the link's metadata. One call per link, in the client path's order; v_cur names the old row's
        -- file_path if a call fails.
        FOR v_cur, v_src, v_dst, v_ltype, v_fspan, v_tspan, v_by IN EXECUTE v_nc || $s$
        WITH ren AS (SELECT m.tumbler AS old_t, m.renamed_to AS new_t, m.file_path AS old_path FROM _rc_m m WHERE m.fate = 'rename'),
             cand AS (
                SELECT r.old_t, r.new_t, r.old_path, 0 AS dir, l.id, l.from_tumbler, l.to_tumbler, l.link_type,
                       l.from_span, l.to_span, l.created_by
                  FROM ren r JOIN nexus.catalog_links l ON l.tenant_id = $1 AND l.from_tumbler = r.old_t
                UNION ALL
                SELECT r.old_t, r.new_t, r.old_path, 1, l.id, l.from_tumbler, l.to_tumbler, l.link_type,
                       l.from_span, l.to_span, l.created_by
                  FROM ren r JOIN nexus.catalog_links l ON l.tenant_id = $1 AND l.to_tumbler = r.old_t),
             mapped AS (
                SELECT c.*, coalesce(f.new_t, c.from_tumbler) AS src, coalesce(t.new_t, c.to_tumbler) AS dst
                  FROM cand c
                  LEFT JOIN ren f ON f.old_t = c.from_tumbler
                  LEFT JOIN ren t ON t.old_t = c.to_tumbler)
        SELECT m.old_path, m.src, m.dst, m.link_type, coalesce(m.from_span, '') AS from_span,
               coalesce(m.to_span, '') AS to_span, m.created_by
          FROM mapped m
         WHERE m.src <> m.dst
           AND m.src NOT IN (SELECT s.tumbler FROM _rc_m s WHERE s.fate = 'sweep')
           AND m.dst NOT IN (SELECT s.tumbler FROM _rc_m s WHERE s.fate = 'sweep')
         ORDER BY m.old_t, m.dir, m.id$s$ USING v_tenant
        LOOP
            -- v_cur is the loop's first column, the old row's file_path
            EXECUTE v_nc || 'SELECT nexus.catalog_link_write($1, $2, $3, $4, $5, $6, true)'
                USING v_src, v_dst, v_ltype, v_fspan, v_tspan, v_by;
        END LOOP;
        v_cur := NULL;

        -- links move before the trash, so the catalog-032 cascade, which fires only at purge, never sees them
        EXECUTE v_nc || 'INSERT INTO _rc_t SELECT m.tumbler, m.fate, m.file_path FROM _rc_m m WHERE m.fate IN (''rename'', ''sweep'')';
        FOR v_trash, v_cur IN EXECUTE v_nc || 'SELECT m.tumbler, m.file_path FROM _rc_m m WHERE m.fate IN (''rename'', ''sweep'') ORDER BY m.tumbler'
        LOOP
            PERFORM nexus.document_trash(v_trash);
        END LOOP;
        v_cur := NULL;

        -- every other missing row counts a miss; a present row with a miss count is reset (metadata-only merges)
        EXECUTE v_nc || $s$
        UPDATE nexus.catalog_documents d
           SET metadata = coalesce(d.metadata, '{}'::jsonb) || jsonb_build_object('miss_count', m.miss + 1)
          FROM _rc_m m
         WHERE m.fate = 'miss' AND d.tenant_id = $1 AND d.tumbler = m.tumbler$s$ USING v_tenant;
        EXECUTE v_nc || $s$
        UPDATE nexus.catalog_documents d
           SET metadata = coalesce(d.metadata, '{}'::jsonb) || '{"miss_count": 0}'::jsonb
          FROM _rc_o o
         WHERE o.in_p AND o.miss > 0 AND d.tenant_id = $1 AND d.tumbler = o.tumbler$s$ USING v_tenant;
    END IF;

    -- ── explicit deletions: by (owner, file_path) only ──
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET foreign_t = (SELECT d.tumbler FROM nexus.catalog_documents d
                         WHERE d.tenant_id = $1 AND d.deleted_at IS NULL AND d.file_path = w.file_path
                           AND NOT starts_with(d.tumbler, $2 || '.')
                         ORDER BY d.tumbler LIMIT 1)
     WHERE w.kind = 'deleted' AND w.a_tumbler IS NULL$s$ USING v_tenant, p_owner;
    EXECUTE v_nc || $s$
    INSERT INTO _rc_t
    SELECT w.a_tumbler, 'delete', w.file_path
      FROM _rc_w w JOIN nexus.catalog_documents d ON d.tenant_id = $1 AND d.tumbler = w.a_tumbler
     WHERE w.kind = 'deleted' AND w.a_tumbler IS NOT NULL AND d.deleted_at IS NULL$s$ USING v_tenant;
    FOR v_trash, v_cur IN EXECUTE v_nc || 'SELECT t.tumbler, t.file_path FROM _rc_t t WHERE t.kind = ''delete'' ORDER BY t.tumbler'
    LOOP
        PERFORM nexus.document_trash(v_trash);
    END LOOP;
    v_cur := NULL;

    -- ── the outcome ──
    EXECUTE v_nc || 'UPDATE _rc_w w SET target = coalesce(w.a_tumbler, w.b_tumbler)';
    EXECUTE v_nc || 'ANALYZE _rc_w';
    EXECUTE v_nc || $s$
    UPDATE _rc_w w
       SET out_action = CASE WHEN w.kind = 'deleted' THEN 'deleted'
                             WHEN w.refused IS NOT NULL THEN 'refused'
                             WHEN w.kind = 'keep' THEN 'keep'
                             WHEN w.a_tumbler IS NOT NULL THEN CASE WHEN w.selected THEN 'updated' ELSE 'unchanged' END
                             WHEN w.b_tumbler IS NOT NULL THEN CASE WHEN w.b_owner = $2 THEN 'same_owner_by_uri'
                                                                    ELSE 'foreign_owner' END
                             ELSE 'created' END,
           out_tumbler = CASE WHEN w.refused IS NOT NULL THEN NULL
                              WHEN w.kind IN ('deleted', 'keep') THEN coalesce(w.a_tumbler, CASE WHEN w.kind = 'keep' THEN w.b_tumbler END)
                              ELSE coalesce(w.a_tumbler, w.b_tumbler, w.new_tumbler) END$s$ USING v_tenant, p_owner;

    EXECUTE v_nc || $s$
    SELECT coalesce(jsonb_agg(
               jsonb_build_object('file_path', w.file_path, 'tumbler', w.out_tumbler, 'action', w.out_action,
                                  'content_hash_changed', (w.kind = 'present' AND w.a_tumbler IS NOT NULL AND w.content_changed),
                                  'sensitive', coalesce(s.sensitive, false),
                                  'index_state', w.idx_state, 'index_content_hash', w.idx_hash)
               || CASE WHEN w.out_action = 'foreign_owner' THEN jsonb_build_object('owner', $2, 'other_owner', w.b_owner) ELSE '{}'::jsonb END
               || CASE WHEN w.out_action = 'refused' THEN jsonb_build_object('reason', w.refused) ELSE '{}'::jsonb END
               ORDER BY w.seq), '[]'::jsonb)
      FROM _rc_w w
      LEFT JOIN nexus.catalog_documents s ON s.tenant_id = $1 AND s.tumbler = w.out_tumbler$s$
        INTO v_rows USING v_tenant, p_owner;

    EXECUTE v_nc || $s$
    SELECT jsonb_build_object(
        'rows', $1::jsonb,
        'trashed', (SELECT coalesce(jsonb_agg(x.tumbler ORDER BY x.tumbler), '[]'::jsonb)
                      FROM (SELECT DISTINCT t.tumbler FROM _rc_t t) x),
        'renamed', (SELECT coalesce(jsonb_agg(jsonb_build_object('old', m.tumbler, 'new', m.renamed_to) ORDER BY m.tumbler), '[]'::jsonb)
                      FROM _rc_m m WHERE m.fate = 'rename'),
        'swept', (SELECT coalesce(jsonb_agg(m.tumbler ORDER BY m.tumbler), '[]'::jsonb)
                    FROM _rc_m m WHERE m.fate = 'sweep'),
        'duplicate_path', (SELECT coalesce(jsonb_agg(jsonb_build_object('file_path', a.file_path, 'tumbler', a.tumbler)
                                                      ORDER BY a.file_path, a.tumbler), '[]'::jsonb)
                             FROM _rc_a a WHERE a.rn > 1),
        'deleted_skipped_foreign_owner',
            (SELECT coalesce(jsonb_agg(jsonb_build_object('file_path', w.file_path, 'tumbler', w.foreign_t) ORDER BY w.seq), '[]'::jsonb)
               FROM _rc_w w WHERE w.kind = 'deleted' AND w.foreign_t IS NOT NULL),
        -- the upsert never flags an existing document: the client raises these through the audited route
        'sensitivity_pending',
            (SELECT coalesce(jsonb_agg(x.t ORDER BY x.first_seq), '[]'::jsonb)
               FROM (SELECT w.target AS t, min(w.seq) AS first_seq
                       FROM _rc_w w
                      WHERE w.sensitive AND w.kind IN ('present', 'keep') AND w.target IS NOT NULL
                        AND EXISTS (SELECT 1 FROM nexus.catalog_documents d
                                     WHERE d.tenant_id = $2 AND d.tumbler = w.target
                                       AND d.deleted_at IS NULL AND NOT d.sensitive)
                      GROUP BY w.target) x))$s$
        INTO v_outcome USING v_rows, v_tenant;

    -- ── finish: the landing rows go, the header keeps the outcome ──
    DELETE FROM nexus.catalog_reconcile_rows r WHERE r.tenant_id = v_tenant AND r.run_id = p_run_id;
    UPDATE nexus.catalog_reconcile_runs h SET state = 'committed', outcome = v_outcome
     WHERE h.tenant_id = v_tenant AND h.run_id = p_run_id;
    RETURN v_outcome;
EXCEPTION WHEN OTHERS THEN
    -- Every failure but the statement timeout (the caller maps 57014 to commit_timeout) and the ones this function
    -- named itself ends the job with its SQLSTATE and message; when the failing statement was a write on one row
    -- (an upsert row, a link move, a trash) v_cur names that row's file_path. A set-based write (the miss-count
    -- merges, the audit insert) carries the SQLSTATE and message only: the server withholds the failing row from a
    -- role that row-level security applies to.
    GET STACKED DIAGNOSTICS v_msg = MESSAGE_TEXT, v_state = RETURNED_SQLSTATE;
    IF v_state = '57014' OR v_msg LIKE 'reconcile_commit %' THEN
        RAISE;
    END IF;
    -- A deadlock, a serialization failure or a lock not available says nothing about any file: it is transient,
    -- so it names no file_path and tells the caller to submit the commit again (the run stays staged).
    IF v_state IN ('40P01', '40001', '55P03') THEN
        RAISE EXCEPTION '%',
            'reconcile_commit transient_db_error: SQLSTATE ' || v_state || ': ' || v_msg
            || '. Nothing was written; the run is still staged, so submit the commit again.';
    END IF;
    RAISE EXCEPTION '%',
        'reconcile_commit write_failed: '
        || CASE WHEN v_cur IS NOT NULL THEN 'file_path ' || v_cur || ': ' ELSE '' END
        || 'SQLSTATE ' || v_state || ': ' || v_msg || '. Nothing was written.'
        || CASE WHEN v_cur IS NOT NULL THEN ' Operator action: fix or remove that file, then re-run nx index repo.' ELSE '' END;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.chash_conformance_report(dim integer)
 RETURNS TABLE(table_name text, total bigint, non_conformant bigint, sample_chashes text[])
 LANGUAGE plpgsql
AS $function$
BEGIN
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'chash_conformance_report: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    -- Line 1: the chunk table's rows at this width (embedding_<dim> IS NOT NULL). Reads no name. The label stays
    -- 'nexus.chunks_<dim>' for report consumers although it no longer names a real relation.
    IF dim = 384 THEN
        RETURN QUERY
            SELECT 'nexus.chunks_384'::text,
                   (SELECT count(*) FROM nexus.chunks WHERE embedding_384 IS NOT NULL)::bigint,
                   (SELECT count(*) FROM nexus.chunks
                     WHERE embedding_384 IS NOT NULL AND octet_length(chash) <> 32)::bigint,
                   COALESCE(
                       (SELECT array_agg(encode(chash, 'hex') ORDER BY chash)
                          FROM (SELECT chash FROM nexus.chunks
                                 WHERE embedding_384 IS NOT NULL AND octet_length(chash) <> 32
                                 ORDER BY chash LIMIT 20) s),
                       '{}'::text[]);
    ELSIF dim = 768 THEN
        RETURN QUERY
            SELECT 'nexus.chunks_768'::text,
                   (SELECT count(*) FROM nexus.chunks WHERE embedding_768 IS NOT NULL)::bigint,
                   (SELECT count(*) FROM nexus.chunks
                     WHERE embedding_768 IS NOT NULL AND octet_length(chash) <> 32)::bigint,
                   COALESCE(
                       (SELECT array_agg(encode(chash, 'hex') ORDER BY chash)
                          FROM (SELECT chash FROM nexus.chunks
                                 WHERE embedding_768 IS NOT NULL AND octet_length(chash) <> 32
                                 ORDER BY chash LIMIT 20) s),
                       '{}'::text[]);
    ELSE
        RETURN QUERY
            SELECT 'nexus.chunks_1024'::text,
                   (SELECT count(*) FROM nexus.chunks WHERE embedding_1024 IS NOT NULL)::bigint,
                   (SELECT count(*) FROM nexus.chunks
                     WHERE embedding_1024 IS NOT NULL AND octet_length(chash) <> 32)::bigint,
                   COALESCE(
                       (SELECT array_agg(encode(chash, 'hex') ORDER BY chash)
                          FROM (SELECT chash FROM nexus.chunks
                                 WHERE embedding_1024 IS NOT NULL AND octet_length(chash) <> 32
                                 ORDER BY chash LIMIT 20) s),
                       '{}'::text[]);
    END IF;

    -- Line 2: the manifest rows whose collection's catalog row registers a model of this dimension. The model is
    -- the ROW's (catalog_collections.embedding_model, joined to embedding_models for its dimension), never a token
    -- parsed out of the collection name: a collection under any label is counted at the width its row says.
    RETURN QUERY
        WITH m AS (
            SELECT c.chash
              FROM nexus.catalog_document_chunks c
              JOIN nexus.catalog_collections cc
                ON cc.tenant_id = c.tenant_id AND (c.collection_id = cc.collection_id)
              JOIN nexus.embedding_models em
                ON em.embedding_model = cc.embedding_model
               AND em.dimension = chash_conformance_report.dim
             WHERE c.collection_id IS NOT NULL
        )
        SELECT 'nexus.catalog_document_chunks'::text,
               (SELECT count(*) FROM m)::bigint,
               (SELECT count(*) FROM m WHERE octet_length(m.chash) <> 32)::bigint,
               COALESCE(
                   (SELECT array_agg(encode(s.chash, 'hex') ORDER BY s.chash)
                      FROM (SELECT m.chash FROM m WHERE octet_length(m.chash) <> 32
                             ORDER BY m.chash LIMIT 20) s),
                   '{}'::text[]);

    -- Line 3, only when it has rows: the manifest rows whose collection has NO catalog row (a legacy name nothing
    -- registered). With no row there is no registered model, and the name is not read, so these rows get their own
    -- line instead of a guess; the line carries the rows whose own embedding_model column is a model of this
    -- dimension, so the per-line totals sum to what the name-parsing report counted. A collection with a row is
    -- never on this line; a store with no such rows has no such line.
    RETURN QUERY
        WITH r AS (
            SELECT c.chash
              FROM nexus.catalog_document_chunks c
              JOIN nexus.embedding_models em
                ON em.embedding_model = c.embedding_model
               AND em.dimension = chash_conformance_report.dim
             WHERE c.collection_id IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM nexus.catalog_collections cc
                                WHERE cc.tenant_id = c.tenant_id AND (c.collection_id = cc.collection_id))
        )
        SELECT 'nexus.catalog_document_chunks (no catalog row)'::text,
               (SELECT count(*) FROM r)::bigint,
               (SELECT count(*) FROM r WHERE octet_length(r.chash) <> 32)::bigint,
               COALESCE(
                   (SELECT array_agg(encode(s.chash, 'hex') ORDER BY s.chash)
                      FROM (SELECT r.chash FROM r WHERE octet_length(r.chash) <> 32
                             ORDER BY r.chash LIMIT 20) s),
                   '{}'::text[])
         WHERE EXISTS (SELECT 1 FROM r);
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.chunk_is_reapable(p_tenant text, p_collection text, p_chash bytea, p_last_written_at timestamp with time zone, p_grace interval DEFAULT NULL::interval)
 RETURNS TABLE(reapable boolean)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT true
     WHERE GREATEST(
               p_last_written_at,
               -- A scalar subquery on an index probe ((tenant_id, chash), P3.3c's child index, or the primary key): the
               -- id-or-name match can name two records of one chunk during the stamp, so the latest is taken by
               -- ORDER BY ... LIMIT 1: one row, as an aggregate would give, read straight from the record.
               (SELECT o.orphaned_at
                  FROM nexus.chunk_orphaned_at o
                 WHERE o.tenant_id  = p_tenant
                   AND (o.collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1))
                   AND o.chash      = p_chash
                 ORDER BY o.orphaned_at DESC NULLS LAST
                 LIMIT 1)
           ) < now() - COALESCE(p_grace, interval '30 days')
       AND NOT EXISTS (
             SELECT 1
               FROM nexus.catalog_document_chunks m
              WHERE m.tenant_id  = p_tenant
                AND (m.collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1))
                AND m.chash      = p_chash
           )
       AND NOT EXISTS (
             SELECT 1
               FROM nexus.catalog_collections cc
              WHERE cc.tenant_id = p_tenant
                AND cc.name      = p_collection
                AND cc.lifecycle_state = 'quarantine'
           )
$function$;

CREATE OR REPLACE FUNCTION nexus.chunk_sensitive(p_tenant text, p_collection text, p_chash bytea)
 RETURNS boolean
 LANGUAGE sql
 STABLE
AS $function$
    SELECT EXISTS (
        SELECT 1
          FROM nexus.catalog_document_chunks m
          JOIN nexus.catalog_documents d
            ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
         WHERE m.tenant_id  = p_tenant
           AND (m.collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1))
           AND m.chash      = p_chash
           AND d.deleted_at IS NULL
           AND d.sensitive
    )
$function$;

CREATE OR REPLACE FUNCTION nexus.chunk_sensitive_many(p_tenant text, p_collection text, p_chashes bytea[])
 RETURNS TABLE(chash bytea, sensitive boolean)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT u.h,
           EXISTS (
               SELECT 1
                 FROM nexus.catalog_document_chunks m
                 JOIN nexus.catalog_documents d
                   ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
                WHERE m.tenant_id  = p_tenant
                  AND (m.collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1))
                  AND m.chash      = u.h
                  AND d.deleted_at IS NULL
                  AND d.sensitive
           )
      FROM unnest(p_chashes) WITH ORDINALITY AS u(h, ord)
     ORDER BY u.ord
$function$;

CREATE OR REPLACE FUNCTION nexus.clear_orphaned_on_manifest_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    -- A chunk key this statement inserted has an owner: its orphaning record, if any, is no longer true. The
    -- record rows are locked in key order first (the order the stamp upserts take them in), then deleted. A
    -- record another transaction wrote and has not committed is invisible here and may commit on an owned
    -- chunk: harmless (an owned chunk is not reapable) and refreshed by the next drop. Tenant equality in the
    -- join: the only barrier for a role that bypasses RLS. Never touches nexus.chunks.
    PERFORM 1
       FROM nexus.chunk_orphaned_at q
       JOIN (SELECT DISTINCT tenant_id, collection_id, chash FROM new_rows) n
         ON n.tenant_id = q.tenant_id AND (n.collection_id = q.collection_id) AND n.chash = q.chash
      ORDER BY q.tenant_id, q.collection_id, q.chash
        FOR UPDATE OF q;
    DELETE FROM nexus.chunk_orphaned_at q
     USING (SELECT DISTINCT tenant_id, collection_id, chash FROM new_rows) n
     WHERE n.tenant_id = q.tenant_id AND (n.collection_id = q.collection_id) AND n.chash = q.chash;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.cross_preview_1024(p_collection text, p_chashes text[], p_embedding_model text, p_tenant text)
 RETURNS TABLE(chash text, topic_id bigint, similarity double precision)
 LANGUAGE plpgsql
 SET plan_cache_mode TO 'force_custom_plan'
AS $function$
#variable_conflict use_column
DECLARE
    v_cid bigint;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    PERFORM set_config('hnsw.iterative_scan', 'strict_order', true);
    PERFORM set_config('hnsw.ef_search', '400', true);
    PERFORM set_config('enable_seqscan', 'off', true);
    PERFORM set_config('enable_sort', 'off', true);

    RETURN QUERY
    WITH batch AS (
        SELECT c.chash AS b_chash, c.embedding_1024 AS b_emb, c.embedding_model AS b_model
          FROM nexus.chunks c
         WHERE c.embedding_model = p_embedding_model
           AND c.tenant_id = p_tenant
           AND (c.collection_id = v_cid)
           AND c.embedding_1024 IS NOT NULL
           AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
    ),
    nearest AS (
        SELECT encode(b.b_chash, 'hex')                     AS m_chash,
               b.b_chash                                    AS m_chash_bytes,
               b.b_model                                    AS m_model,
               n.n_topic_id                                 AS m_topic_id,
               (1 - n.n_dist)::double precision              AS m_sim
          FROM batch b
          CROSS JOIN LATERAL (
              SELECT ct.topic_id AS n_topic_id,
                     (ct.embedding_1024 OPERATOR(nexus.<=>) b.b_emb) AS n_dist
                FROM nexus.taxonomy_centroids ct
               WHERE ct.embedding_model = p_embedding_model
                 AND ct.tenant_id = p_tenant
                 AND ct.collection_id <> v_cid
                 AND ct.collection_id <> ALL (ARRAY(
                     SELECT cc.collection_id FROM nexus.catalog_collections cc
                      WHERE cc.tenant_id = p_tenant
                        AND cc.embedding_model = p_embedding_model
                        AND cc.superseded_by_id IS NOT NULL))
                 AND ct.embedding_1024 IS NOT NULL
               ORDER BY ct.embedding_1024 OPERATOR(nexus.<=>) b.b_emb, ct.topic_id ASC
               LIMIT 1
          ) n
    )
    SELECT n.m_chash, n.m_topic_id, n.m_sim FROM nearest n;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.cross_preview_384(p_collection text, p_chashes text[], p_embedding_model text, p_tenant text)
 RETURNS TABLE(chash text, topic_id bigint, similarity double precision)
 LANGUAGE plpgsql
 SET plan_cache_mode TO 'force_custom_plan'
AS $function$
#variable_conflict use_column
DECLARE
    v_cid bigint;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    -- nexus-v4pj4: read-only twin of assign_from_chashes_384's cross
    -- branch (taxonomy-020-1). Same four transaction-local settings;
    -- see that changeset's header for the full reasoning. NEVER writes
    -- to topic_assignments.
    -- RDR-225: the batch/nearest CTE is byte-identical to assign_from_chashes_<dim>'s cross branch (CrossPreviewDriftTest),
    -- which now carries the chunk's embedding_model for the persist; the preview selects it and does not persist it. Both match centroids of the chunk's own model only.
    PERFORM set_config('hnsw.iterative_scan', 'strict_order', true);
    PERFORM set_config('hnsw.ef_search', '400', true);
    PERFORM set_config('enable_seqscan', 'off', true);
    PERFORM set_config('enable_sort', 'off', true);

    RETURN QUERY
    WITH batch AS (
        SELECT c.chash AS b_chash, c.embedding_384 AS b_emb, c.embedding_model AS b_model
          FROM nexus.chunks c
         WHERE c.embedding_model = p_embedding_model
           AND c.tenant_id = p_tenant
           AND (c.collection_id = v_cid)
           AND c.embedding_384 IS NOT NULL
           AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
    ),
    nearest AS (
        SELECT encode(b.b_chash, 'hex')                     AS m_chash,
               b.b_chash                                    AS m_chash_bytes,
               b.b_model                                    AS m_model,
               n.n_topic_id                                 AS m_topic_id,
               (1 - n.n_dist)::double precision              AS m_sim
          FROM batch b
          CROSS JOIN LATERAL (
              SELECT ct.topic_id AS n_topic_id,
                     (ct.embedding_384 OPERATOR(nexus.<=>) b.b_emb) AS n_dist
                FROM nexus.taxonomy_centroids ct
               WHERE ct.embedding_model = p_embedding_model
                 AND ct.tenant_id = p_tenant
                 AND ct.collection_id <> v_cid
                 AND ct.collection_id <> ALL (ARRAY(
                     SELECT cc.collection_id FROM nexus.catalog_collections cc
                      WHERE cc.tenant_id = p_tenant
                        AND cc.embedding_model = p_embedding_model
                        AND cc.superseded_by_id IS NOT NULL))
                 AND ct.embedding_384 IS NOT NULL
               ORDER BY ct.embedding_384 OPERATOR(nexus.<=>) b.b_emb, ct.topic_id ASC
               LIMIT 1
          ) n
    )
    SELECT n.m_chash, n.m_topic_id, n.m_sim FROM nearest n;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.cross_preview_768(p_collection text, p_chashes text[], p_embedding_model text, p_tenant text)
 RETURNS TABLE(chash text, topic_id bigint, similarity double precision)
 LANGUAGE plpgsql
 SET plan_cache_mode TO 'force_custom_plan'
AS $function$
#variable_conflict use_column
DECLARE
    v_cid bigint;
BEGIN
    SELECT cc.collection_id INTO v_cid FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection;
    PERFORM set_config('hnsw.iterative_scan', 'strict_order', true);
    PERFORM set_config('hnsw.ef_search', '400', true);
    PERFORM set_config('enable_seqscan', 'off', true);
    PERFORM set_config('enable_sort', 'off', true);

    RETURN QUERY
    WITH batch AS (
        SELECT c.chash AS b_chash, c.embedding_768 AS b_emb, c.embedding_model AS b_model
          FROM nexus.chunks c
         WHERE c.embedding_model = p_embedding_model
           AND c.tenant_id = p_tenant
           AND (c.collection_id = v_cid)
           AND c.embedding_768 IS NOT NULL
           AND c.chash = ANY(ARRAY(SELECT decode(x, 'hex') FROM unnest(p_chashes) x))
    ),
    nearest AS (
        SELECT encode(b.b_chash, 'hex')                     AS m_chash,
               b.b_chash                                    AS m_chash_bytes,
               b.b_model                                    AS m_model,
               n.n_topic_id                                 AS m_topic_id,
               (1 - n.n_dist)::double precision              AS m_sim
          FROM batch b
          CROSS JOIN LATERAL (
              SELECT ct.topic_id AS n_topic_id,
                     (ct.embedding_768 OPERATOR(nexus.<=>) b.b_emb) AS n_dist
                FROM nexus.taxonomy_centroids ct
               WHERE ct.embedding_model = p_embedding_model
                 AND ct.tenant_id = p_tenant
                 AND ct.collection_id <> v_cid
                 AND ct.collection_id <> ALL (ARRAY(
                     SELECT cc.collection_id FROM nexus.catalog_collections cc
                      WHERE cc.tenant_id = p_tenant
                        AND cc.embedding_model = p_embedding_model
                        AND cc.superseded_by_id IS NOT NULL))
                 AND ct.embedding_768 IS NOT NULL
               ORDER BY ct.embedding_768 OPERATOR(nexus.<=>) b.b_emb, ct.topic_id ASC
               LIMIT 1
          ) n
    )
    SELECT n.m_chash, n.m_topic_id, n.m_sim FROM nearest n;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.document_restore(tumbler text)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE nexus.catalog_documents
       SET deleted_at = NULL
     WHERE tenant_id = current_setting('nexus.tenant', true)
       AND nexus.catalog_documents.tumbler = $1;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.document_text(doc_id text)
 RETURNS TABLE("position" integer, chunk_text text)
 LANGUAGE sql
AS $function$
    SELECT m.position::int, k.chunk_text::text
      FROM nexus.catalog_document_chunks m
      JOIN nexus.catalog_documents d
        ON d.tenant_id = m.tenant_id
       AND d.tumbler   = m.doc_id
       AND d.deleted_at IS NULL
      JOIN nexus.chunks k
        ON k.tenant_id  = m.tenant_id
       AND (k.collection_id = m.collection_id)
       AND k.chash      = m.chash
     WHERE m.tenant_id = current_setting('nexus.tenant', true)
       AND m.doc_id    = $1
     ORDER BY m.position
$function$;

CREATE OR REPLACE FUNCTION nexus.document_trash(tumbler text)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE nexus.catalog_documents
       SET deleted_at = NOW()
     WHERE tenant_id  = current_setting('nexus.tenant', true)
       AND nexus.catalog_documents.tumbler = $1
       AND deleted_at IS NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_expire_quarantine(dim integer, p_tenant_id text, p_quarantine_collection text, p_origin_collection text, p_cutoff text, p_floor_fraction double precision, p_floor_min_chunks integer, p_force boolean)
 RETURNS TABLE(expired bigint, refused bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-083): read once, at the top of the call; from gate 3 a quarantined row is the origin's by the origin's id
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    v_mine      bigint;
    v_chashes   bytea[];
    v_protected bytea[];
    v_expired   bigint;
    v_refused   bigint;
    v_frac      float8;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'gc_expire_quarantine: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    SELECT count(*),
           array_agg(c.chash) FILTER (
               WHERE COALESCE(c.metadata->>'quarantined_at', '9999-12-31T23:59:59Z') <= p_cutoff
                 AND NOT EXISTS (
                       SELECT 1 FROM nexus.catalog_document_chunks m
                        WHERE m.tenant_id  = c.tenant_id
                          AND (m.collection_id = v_origin_id)
                          AND m.chash      = c.chash
                     )),
           array_agg(c.chash) FILTER (
               WHERE COALESCE(c.metadata->>'quarantined_at', '9999-12-31T23:59:59Z') <= p_cutoff
                 AND EXISTS (
                       SELECT 1 FROM nexus.catalog_document_chunks m
                        WHERE m.tenant_id  = c.tenant_id
                          AND (m.collection_id = v_origin_id)
                          AND m.chash      = c.chash
                     ))
      INTO v_mine, v_chashes, v_protected
      FROM nexus.chunks c
     WHERE c.tenant_id  = p_tenant_id
       AND (c.collection_id = v_quar_id)
       AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
       -- Skip the rows tagged quarantined_by = 'engine-reaper' (nexus.reaper_owns_quarantined_row, vectors-024-2):
       -- the engine's own rows are expired by nexus.reaper_expire_quarantine, never here. This comment keeps the
       -- literal in the function's stored body (prosrc) as a TRANSITION SHIM for conexus's existing deploy census,
       -- which matches on it; the census should read pg_proc for nexus.reaper_owns_quarantined_row instead, and the
       -- comment can go once it does. It is not the contract: the contract is the call below.
       AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE;

    v_expired := COALESCE(array_length(v_chashes, 1), 0);
    v_refused := COALESCE(array_length(v_protected, 1), 0);

    IF v_expired = 0 THEN
        RETURN QUERY SELECT 0::bigint, v_refused;
        RETURN;
    END IF;

    v_frac := v_expired::float8 / v_mine::float8;
    IF v_expired >= p_floor_min_chunks AND v_frac > p_floor_fraction AND NOT p_force THEN
        RETURN QUERY SELECT 0::bigint, v_expired + v_refused;
        RETURN;
    END IF;

    -- The ownership exclusion is repeated here: a row the reaper re-moved (a fresh tag) between the read above
    -- and this delete is the engine's now, and is not taken.
    -- What is reported and audited is what this DELETE really removed (RETURNING), not what the read above chose:
    -- a row the reaper re-moved in between is not counted.
    WITH del AS (
        DELETE FROM nexus.chunks c
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
           AND c.chash = ANY(v_chashes)
           AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
        RETURNING c.chash
    )
    SELECT COALESCE(array_agg(d.chash ORDER BY d.chash), '{}'::bytea[]) INTO v_chashes FROM del d;
    v_expired := COALESCE(array_length(v_chashes, 1), 0);

    -- nexus-sybbh: the audit row in the SAME transaction as the delete (catalog-033-3); truncated at 5000 chashes.
    IF v_expired > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
        VALUES (
            p_tenant_id, 'gc_expire_quarantine', p_quarantine_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false, v_expired,
            COALESCE(
                (SELECT jsonb_agg(encode(x, 'hex'))
                   FROM unnest(v_chashes[1:LEAST(v_expired, 5000)]) x),
                '[]'::jsonb),
            jsonb_build_object('origin_collection', p_origin_collection, 'refused', v_refused, 'cutoff', p_cutoff)
                || CASE WHEN v_expired > 5000
                        THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                        ELSE '{}'::jsonb END
        );
    END IF;

    RETURN QUERY SELECT v_expired, v_refused;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_expire_quarantine_bounded(dim integer, p_tenant_id text, p_quarantine_collection text, p_origin_collection text, p_cutoff text, p_floor_fraction double precision, p_floor_min_chunks integer, p_force boolean, p_row_limit integer, p_count_refused boolean)
 RETURNS TABLE(expired bigint, refused bigint, more boolean, floor_refused boolean)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-083): read once, at the top of the call; from gate 3 a quarantined row is the origin's by the origin's id
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    v_row_limit  int;
    v_mine       bigint;
    v_eligible   bigint;
    v_protected  bigint;
    v_refused    bigint;
    v_probe      bytea[];
    v_victims    bytea[];
    v_deleted    bytea[];
    v_rows       bigint := 0::bigint;
    v_more       boolean := false;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'gc_expire_quarantine_bounded: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    -- A non-positive bound is a caller error, not "unbounded": the point of this function is the bound.
    IF COALESCE(p_row_limit, 0) <= 0 THEN
        RAISE EXCEPTION
            'gc_expire_quarantine_bounded: p_row_limit must be positive, got %. Use nexus.gc_expire_quarantine for the unbounded expiry.',
            p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- 5,000 is gc_audit's chash ceiling (CatalogRepository.GC_AUDIT_MAX_CHASHES): a page never deletes more
    -- distinct chashes than its audit row can list.
    v_row_limit := LEAST(p_row_limit, 5000);

    PERFORM set_config('lock_timeout', '2000', true);
    PERFORM set_config('statement_timeout', '25000', true);
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('sweepgate:' || p_tenant_id || '/' || p_quarantine_collection));
    EXCEPTION
        WHEN lock_not_available THEN
            RAISE EXCEPTION
                'gc_expire_quarantine_bounded: timed out acquiring the RDR-191 sweep gate for tenant=%, collection=% -- another expiry page holds it, OR your own previous bounded call is still committing after the edge cut you. Poll pg_stat_activity for an active expiry on this collection before retrying; a fixed sleep builds a lock convoy.',
                p_tenant_id, p_quarantine_collection
                USING ERRCODE = 'lock_not_available';
    END;

    IF p_floor_fraction < 1 AND NOT COALESCE(p_force, false) THEN
        SELECT count(*),
               count(*) FILTER (WHERE s.past AND NOT s.referenced),
               count(*) FILTER (WHERE s.past AND s.referenced)
          INTO v_mine, v_eligible, v_protected
          FROM (
            SELECT COALESCE(c.metadata->>'quarantined_at', '9999-12-31T23:59:59Z') <= p_cutoff AS past,
                   EXISTS (
                     SELECT 1 FROM nexus.catalog_document_chunks m
                      WHERE m.tenant_id  = c.tenant_id
                        AND (m.collection_id = v_origin_id)
                        AND m.chash      = c.chash
                   ) AS referenced
              FROM nexus.chunks c
             WHERE c.tenant_id  = p_tenant_id
               AND (c.collection_id = v_quar_id)
               AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
               AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
          ) s;

        IF v_eligible > 0 AND v_eligible >= p_floor_min_chunks
           AND v_eligible::float8 / v_mine::float8 > p_floor_fraction THEN
            -- Whole refusal: nothing deleted, no audit row; refused keeps the unbounded form's meaning.
            RETURN QUERY SELECT 0::bigint, v_eligible + v_protected, true, true;
            RETURN;
        END IF;
        v_refused := v_protected;
    ELSIF p_count_refused THEN
        SELECT count(*) INTO v_refused
          FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
           AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
           AND COALESCE(c.metadata->>'quarantined_at', '9999-12-31T23:59:59Z') <= p_cutoff
           AND EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash
               );
    END IF;

    -- THE VICTIMS, selected from live state in chash order. The probe takes one past the page to answer `more`.
    -- The eligibility predicate is in the WHERE, ahead of the LIMIT.
    SELECT array_agg(x.chash ORDER BY x.chash) INTO v_probe
      FROM (
        SELECT DISTINCT c.chash
          FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
           AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
           AND COALESCE(c.metadata->>'quarantined_at', '9999-12-31T23:59:59Z') <= p_cutoff
           AND NOT EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash
               )
         ORDER BY c.chash
         LIMIT v_row_limit + 1
      ) x;

    IF v_probe IS NULL THEN
        RETURN QUERY SELECT 0::bigint, v_refused, false, false;
        RETURN;
    END IF;

    v_more := array_length(v_probe, 1) > v_row_limit;
    v_victims := CASE WHEN v_more THEN v_probe[1:v_row_limit] ELSE v_probe END;

    -- Every eligibility predicate is restated: a row that changed and committed while this DELETE waited on its
    -- row lock is re-checked against its new version (READ COMMITTED), so it is not deleted if it no longer
    -- qualifies. What is reported and audited is what this DELETE really removed.
    WITH del AS (
        DELETE FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND c.chash = ANY(v_victims)
           AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
           AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
           AND COALESCE(c.metadata->>'quarantined_at', '9999-12-31T23:59:59Z') <= p_cutoff
           AND NOT EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash
               )
        RETURNING c.chash
    )
    SELECT count(*), array_agg(DISTINCT d.chash ORDER BY d.chash)
      INTO v_rows, v_deleted
      FROM del d;

    -- One audit row per page that deleted anything, in the same transaction as the delete. At most 5,000 distinct
    -- chashes by the clamp, so the list is never truncated.
    IF v_rows > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
        VALUES (
            p_tenant_id, 'gc_expire_quarantine_bounded', p_quarantine_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false,
            array_length(v_deleted, 1),
            COALESCE(
                (SELECT jsonb_agg(encode(x, 'hex') ORDER BY x) FROM unnest(v_deleted) x),
                '[]'::jsonb),
            jsonb_build_object(
                'origin_collection', p_origin_collection,
                'cutoff', p_cutoff,
                'row_limit', v_row_limit,
                'rows', v_rows,
                'more_after', v_more)
                || CASE WHEN v_refused IS NOT NULL
                        THEN jsonb_build_object('refused', v_refused)
                        ELSE '{}'::jsonb END
        );
    END IF;

    RETURN QUERY SELECT v_rows, v_refused, v_more, false;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_quarantine_orphans(dim integer, p_tenant_id text, p_collection text, p_quarantine_collection text, p_quarantined_at text, p_sample_limit integer)
 RETURNS TABLE(moved bigint, sample jsonb)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p35b_con text;  -- the constraint of a unique_violation, for the retry on the id twin
    v_moved                   bigint;
    v_sample                  jsonb;
    v_collision_count         bigint;
    v_collision_sample        text[];
    v_sample_limit            int;
    v_origin_content_type     text;
    v_origin_owner_id         text;
    v_origin_embedding_model  text;
    v_origin_model_version    text;
    v_origin_dimension        int;
    v_origin_id               bigint;
    v_quarantine_id           bigint;
BEGIN
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    -- nexus-0uuit/sybbh crit-fix critique 2026-08-19 (code-review-expert):
    -- p_sample_limit is caller-supplied over HTTP (VectorHandler's
    -- handleGcQuarantineOrphans, optInt default 20) and unlike purge_trash /
    -- gc_expire_quarantine (both hard-capped in-function), this function
    -- previously trusted it unbounded -- a caller passing a large
    -- sample_limit could insert a gc_audit row with an unbounded chashes
    -- array. VectorHandler now clamps server-side too, but this is defense
    -- in depth: the SAME GC_AUDIT_MAX_CHASHES cap (5000, CatalogRepository.
    -- java) enforced here independently of the HTTP layer. Carried forward
    -- from catalog-033-2 into this changeset's body (nexus-uxd2a; see this
    -- changeset's own comment above).
    v_sample_limit := LEAST(GREATEST(COALESCE(p_sample_limit, 20), 0), 5000);

    -- nexus-sa731: EXCLUSIVE half of the RDR-191 sweep gate (unchanged from
    -- catalog-028-1 — see that changeset's comment for the full derivation).
    PERFORM set_config('lock_timeout', '2000', true);
    PERFORM set_config('statement_timeout', '5000', true);
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('sweepgate:' || p_tenant_id || '/' || p_collection));
    EXCEPTION
        WHEN lock_not_available THEN
            RAISE EXCEPTION
                'gc_quarantine_orphans: timed out acquiring the RDR-191 sweep gate for tenant=%, collection=% -- a manifest writer is holding it; retry',
                p_tenant_id, p_collection
                USING ERRCODE = 'lock_not_available';
    END;

    -- RDR-192 Step 8 (nexus-wbfpw.16): the candidate set is reapable(c), nexus.chunk_is_reapable
    -- (vectors-021): no own-collection manifest row in any owner state, last_written_at past the
    -- grace (default 30 days), not a quarantine sibling. It is chosen ONCE here and every later
    -- statement reads this one set, so a condition that lapses between the copy INSERT and the
    -- DELETE cannot delete a chunk that was not copied. The DELETE re-checks the predicate on its
    -- target row, so a client write that refreshes last_written_at after this point wins at the
    -- READ COMMITTED recheck and the chunk stays.
    -- RDR-229 P3.5b: the origin's registry id, resolved once from the label the caller passes (label-kept registry read).
    -- A chunk row is the origin's when it carries that id, or carries none and names the label.
    SELECT cc.collection_id INTO v_origin_id
      FROM nexus.catalog_collections cc
     WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection;

    CREATE TEMP TABLE IF NOT EXISTS _wbfpw16_victim(chash bytea PRIMARY KEY) ON COMMIT DROP;
    DELETE FROM _wbfpw16_victim;
    INSERT INTO _wbfpw16_victim(chash)
    SELECT c.chash
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
       AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, NULL));

    IF NOT EXISTS (SELECT 1 FROM _wbfpw16_victim) THEN
        RETURN QUERY SELECT 0::bigint, NULL::jsonb;
        RETURN;
    END IF;

    -- N7-STYLE cross-dim collision guard (Critical-1 fix, T2 [22454]): the
    -- unified PK (tenant_id, collection, chash) cannot hold two different-
    -- dim rows. Detect, BEFORE any row moves, any orphan whose chash
    -- already exists at p_quarantine_collection under a DIFFERENT
    -- populated embedding_<dim> column than the orphan's own -- the blind
    -- ON CONFLICT ... DO UPDATE ... EXCLUDED below would otherwise
    -- silently overwrite (destroy) one of the two chunks' text/embedding.
    -- RAISE aborts only THIS (tenant, collection) sweep call -- an ongoing
    -- GC cycle, not vectors-004's one-time migration, so the bounded
    -- blast radius is one collection's pass, retried next cycle, not the
    -- whole batch.
    SELECT cc.collection_id INTO v_quarantine_id
      FROM nexus.catalog_collections cc
     WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;

    WITH orphan AS (
        SELECT c.chash,
               CASE WHEN c.embedding_384  IS NOT NULL THEN 384
                    WHEN c.embedding_768  IS NOT NULL THEN 768
                    WHEN c.embedding_1024 IS NOT NULL THEN 1024 END AS src_dim
          FROM nexus.chunks c
          JOIN _wbfpw16_victim v ON v.chash = c.chash
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
    ),
    collision AS (
        SELECT o.chash, o.src_dim,
               CASE WHEN e.embedding_384  IS NOT NULL THEN 384
                    WHEN e.embedding_768  IS NOT NULL THEN 768
                    WHEN e.embedding_1024 IS NOT NULL THEN 1024 END AS existing_dim
          FROM orphan o
          JOIN nexus.chunks e
            ON e.tenant_id  = p_tenant_id
           AND (e.collection_id = v_quarantine_id)
           AND e.chash      = o.chash
    )
    SELECT count(*),
           COALESCE(array_agg(encode(chash, 'hex') ORDER BY chash), '{}'::text[])
      INTO v_collision_count, v_collision_sample
      FROM collision
     WHERE src_dim IS DISTINCT FROM existing_dim;

    IF v_collision_count > 0 THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans: % cross-dim (tenant_id, collection, chash) collision(s) at quarantine target % for tenant=%, origin collection=% -- the unified PK cannot hold two different-dim rows for the same chash (mirrors vectors-004''s N7 guard, T2 22454). Sample chashes: %. Refusing to overwrite; verify the quarantine-collection naming keeps distinct dims/collections separated before retrying.',
            v_collision_count, p_quarantine_collection, p_tenant_id, p_collection, v_collision_sample
            USING ERRCODE = 'unique_violation';
    END IF;

    -- Registration MUST precede the copy INSERT below (FK on collection).
    -- RDR-204 nexus-uxd2a (hygiene-005-1): NO ENGINE PATH DERIVES A
    -- COLLECTION'S ATTRIBUTES FROM ITS NAME (coordinator nexus-71
    -- decision -- see this changelog file's own header). The PRIOR body
    -- (hygiene-002-2) parsed p_quarantine_collection's OWN name via
    -- string_to_array(name, '__') -- for the real production shape
    -- "quarantine-<ct>__owner__model__vN" that split v_seg[1] to the
    -- LITERAL FIRST SEGMENT, "quarantine-<ct>" WITH THE PREFIX STILL
    -- ATTACHED (the migration-time walk's regex-based branch B, by
    -- contrast, has always captured the base type via a capture group that
    -- excludes the prefix) -- shipped as a live defect (nexus-uxd2a: a real
    -- row landed with content_type = 'quarantine-code', outside the CCE
    -- profile vocabulary). p_collection (the ORIGIN) is ALWAYS already
    -- registered by this point -- every caller resolves dim from it before
    -- ever reaching this function (PgVectorRepository.quarantineOrphans) --
    -- so its own row is the one true source for the quarantine sibling's
    -- attributes. An unregistered origin is now a fail-loud precondition,
    -- never a silent 'unknown' stub.
    SELECT content_type, owner_id, embedding_model, model_version, dimension
      INTO v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
           v_origin_model_version, v_origin_dimension
      FROM nexus.catalog_collections
     WHERE tenant_id = p_tenant_id AND name = p_collection;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans: origin collection % is not registered for tenant % -- attributes for the quarantine sibling are copied from the origin row, never parsed from the quarantine sibling name (RDR-204 nexus-uxd2a); register the origin before quarantining orphans',
            p_collection, p_tenant_id;
    END IF;

    INSERT INTO nexus.catalog_collections AS cc0
        (tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    VALUES (
        p_tenant_id, p_quarantine_collection,
        v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
        v_origin_model_version, v_origin_dimension, 'quarantine'
    )
    ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS NULL DO UPDATE
      SET content_type    = EXCLUDED.content_type,
          owner_id        = EXCLUDED.owner_id,
          embedding_model = EXCLUDED.embedding_model,
          model_version   = EXCLUDED.model_version,
          dimension       = EXCLUDED.dimension
      WHERE cc0.lifecycle_state = 'quarantine'
         OR to_regclass('nexus.catalog_collections_live_tuple_uq') IS NULL
         OR NOT EXISTS (SELECT 1 FROM nexus.catalog_collections h
                         WHERE h.tenant_id       = cc0.tenant_id
                           AND h.collection_id  <> cc0.collection_id
                           AND h.superseded_by_id IS NULL
                           AND h.lifecycle_state <> 'quarantine'
                           AND h.content_type    = EXCLUDED.content_type
                           AND h.owner_id        = EXCLUDED.owner_id
                           AND h.embedding_model = EXCLUDED.embedding_model
                           AND h.model_version   = EXCLUDED.model_version);

    -- nexus-p2m1x.28 (linda 2026-11-25): the refresh above copies the ORIGIN's tuple onto a row that bears the sibling's name. For a quarantine row
    -- that is the designed heal and the row is outside catalog_collections_live_tuple_uq. A row of any other lifecycle that bears the name
    -- is inside the index, so, where the index is in force, the copy is skipped by the WHERE when another live row (the origin, as a rule) already holds that
    -- tuple, and the call refuses here by name: nothing moved, no second live holder, never a bare 23505. A non-quarantine row with no live twin of the tuple,
    -- and every row where the index does not exist yet (it waits for the re-own move), is refreshed as before.
    IF NOT FOUND THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans: the row named % is not a quarantine collection and another live collection already holds the tuple of origin % that the quarantine sibling would copy onto it; nothing moved (the live tuple index allows one live holder of a tuple)',
            p_quarantine_collection, p_collection
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- two unique keys on nexus.chunks until P4.1 (the name primary key and P3.3b's id twin on (tenant_id, collection_id, chash, embedding_model)): the ON CONFLICT
    -- arbiter absorbs a race on itself only, so a racing writer's row trips the twin as a plain 23505. Retry once when the
    -- 23505 is that twin (a unique index whose partition root is nexus.chunks, on the id key's columns); the retry sees the committed row on the arbiter. Any other 23505, or a second one, is raised (linda 2026-11-22).
    FOR v_p35b_try IN 1 .. 2 LOOP
        BEGIN
            -- RDR-225: the row carries its own embedding_model (the quarantine sibling is registered under the
        -- origin's model just above, so the model is the same and the composite collection foreign key holds),
        -- and the arbiter is the four-column primary key of the partitioned table.
        INSERT INTO nexus.chunks (tenant_id, chash, chunk_text,
                                   embedding_384, embedding_768, embedding_1024, metadata,
                                   embedding_model, collection_id)
        SELECT p_tenant_id, c.chash, c.chunk_text,
               c.embedding_384, c.embedding_768, c.embedding_1024,
               COALESCE(c.metadata, '{}'::jsonb)
                 || jsonb_build_object('quarantined_at', p_quarantined_at,
                                        'origin_collection', p_collection)
                 || jsonb_strip_nulls(jsonb_build_object('origin_collection_id',
                     (SELECT oc.collection_id FROM nexus.catalog_collections oc
                       WHERE oc.tenant_id = p_tenant_id AND oc.name = p_collection))),
               c.embedding_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)
          FROM nexus.chunks c
          JOIN _wbfpw16_victim v ON v.chash = c.chash
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
        ON CONFLICT (tenant_id, collection_id, chash, embedding_model) DO UPDATE
          SET chunk_text     = EXCLUDED.chunk_text,
              embedding_384  = EXCLUDED.embedding_384,
              embedding_768  = EXCLUDED.embedding_768,
              embedding_1024 = EXCLUDED.embedding_1024,
              metadata       = EXCLUDED.metadata,
              collection_id  = EXCLUDED.collection_id;
            EXIT;
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS v_p35b_con = CONSTRAINT_NAME;
            IF v_p35b_try = 2 OR NOT EXISTS (
                    SELECT 1
                      FROM pg_catalog.pg_class ic
                      JOIN pg_catalog.pg_namespace ns ON ns.oid = ic.relnamespace
                      JOIN pg_catalog.pg_index ix ON ix.indexrelid = ic.oid
                     WHERE ns.nspname = 'nexus' AND ic.relname = v_p35b_con AND ix.indisunique
                       AND coalesce(pg_catalog.pg_partition_root(ix.indrelid), ix.indrelid) = 'nexus.chunks'::regclass
                       AND (SELECT pg_catalog.array_agg(a.attname::text ORDER BY a.attname)
                              FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = ix.indrelid AND a.attnum = ANY (ix.indkey))
                           = ARRAY['chash', 'collection_id', 'embedding_model', 'tenant_id']) THEN
                RAISE;
            END IF;
        END;
    END LOOP;

    WITH del AS (
        DELETE FROM nexus.chunks c
         USING _wbfpw16_victim v
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
           AND c.chash = v.chash
           AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, NULL))
        RETURNING c.tenant_id, c.collection_id, c.chash, c.embedding_model,
                  left(c.chunk_text, 80) AS text_prefix
    ),
    counted AS (SELECT count(*) AS n FROM del),
    sampled AS (
        SELECT jsonb_agg(jsonb_build_object('chash', encode(lim.chash, 'hex'), 'title', lim.title,
                                            'text_prefix', lim.text_prefix)) AS s
          FROM (SELECT d.chash, d.text_prefix,
                       (SELECT od.title
                          FROM nexus.catalog_document_chunks oc
                          JOIN nexus.catalog_documents od
                            ON od.tenant_id = oc.tenant_id AND od.tumbler = oc.doc_id
                         WHERE oc.tenant_id = d.tenant_id
                           AND oc.chash = d.chash
                           AND oc.embedding_model = d.embedding_model
                           AND od.deleted_at IS NULL
                         ORDER BY COALESCE((oc.collection_id = d.collection_id), false) DESC, oc.doc_id
                         LIMIT 1) AS title
                  FROM del d
                 LIMIT v_sample_limit) lim
    )
    SELECT counted.n, sampled.s INTO v_moved, v_sample FROM counted, sampled;

    -- nexus-sybbh: audit the move IN THE SAME TRANSACTION as the DELETE
    -- above. `chashes` here is deliberately the v_sample_limit-capped
    -- sample the function already computes (extracting just the chash
    -- field) -- chash_count still carries the exact full v_moved count
    -- regardless of sample size. `chashes_truncated`/`chashes_stored` are
    -- set (same convention as purge_trash / gc_expire_quarantine) only
    -- when the CALLER's requested p_sample_limit itself exceeded
    -- GC_AUDIT_MAX_CHASHES and had to be clamped -- distinct from
    -- `chashes_is_sample`, which is always true here by design (the sample
    -- is intentionally partial even when p_sample_limit is well within
    -- bounds). Carried forward from catalog-033-2 into this changeset's
    -- body (nexus-uxd2a; catalog-033-2's original comment, adapted).
    INSERT INTO nexus.gc_audit
        (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
    VALUES (
        p_tenant_id, 'gc_quarantine_orphans', p_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false, v_moved,
        COALESCE(
            (SELECT jsonb_agg(elem->>'chash') FROM jsonb_array_elements(COALESCE(v_sample, '[]'::jsonb)) elem),
            '[]'::jsonb),
        jsonb_build_object(
            'quarantine_collection', p_quarantine_collection,
            'sample_limit', v_sample_limit,
            'chashes_is_sample', true)
            || CASE WHEN COALESCE(p_sample_limit, 20) > 5000
                    THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                    ELSE '{}'::jsonb END
    );

    RETURN QUERY SELECT v_moved, v_sample;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_quarantine_orphans_bounded(dim integer, p_tenant_id text, p_collection text, p_quarantine_collection text, p_quarantined_at text, p_sample_limit integer, p_row_limit integer)
 RETURNS TABLE(moved bigint, sample jsonb, remaining bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p35b_con text;  -- the constraint of a unique_violation, for the retry on the id twin
    v_origin_id bigint;
    v_quar_id bigint;
    v_moved            bigint;
    v_sample           jsonb;
    v_remaining        bigint;
    v_origin_content_type     text;
    v_origin_owner_id         text;
    v_origin_embedding_model  text;
    v_origin_model_version    text;
    v_origin_dimension        int;
    v_collision_count  bigint;
    v_collision_sample text[];
    v_sample_limit     int;
    v_row_limit        int;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_bounded: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    -- A non-positive bound is a caller error, not "unbounded". The whole point
    -- of this function is the bound; silently removing it would hand back the
    -- 58-second transaction this exists to prevent.
    IF COALESCE(p_row_limit, 0) <= 0 THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_bounded: p_row_limit must be positive, got %. Use nexus.gc_quarantine_orphans for the unbounded sweep.',
            p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    v_sample_limit := LEAST(GREATEST(COALESCE(p_sample_limit, 20), 0), 5000);
    v_row_limit    := LEAST(p_row_limit, 100000);

    PERFORM set_config('lock_timeout', '2000', true);
    PERFORM set_config('statement_timeout', '25000', true);
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('sweepgate:' || p_tenant_id || '/' || p_collection));
    EXCEPTION
        WHEN lock_not_available THEN
            -- nexus-a6mon requirement 4: name the caller's OWN in-flight call as
            -- a possibility. The unbounded form advised "retry", which cannot
            -- succeed while the holder IS the caller's previous, still-committing
            -- call -- the exact state a cut-then-resubmit loop produces.
            RAISE EXCEPTION
                'gc_quarantine_orphans_bounded: timed out acquiring the RDR-191 sweep gate for tenant=%, collection=% -- a manifest writer holds it, OR your own previous bounded call is still committing after the edge cut you. Poll pg_stat_activity for an active sweep on this collection before retrying; a fixed sleep builds a lock convoy.',
                p_tenant_id, p_collection
                USING ERRCODE = 'lock_not_available';
    END;

    -- THE VICTIM SET, chosen ONCE and ordered for deterministic progress.
    -- RDR-192 Step 8 (nexus-wbfpw.16): a candidate is reapable(c), nexus.chunk_is_reapable
    -- (vectors-021): no own-collection manifest row in any owner state, last_written_at past
    -- the grace (default 30 days), not a quarantine sibling. The DELETE below re-checks it on
    -- the target row, so a refresh that lands after the victim set was chosen wins at the
    -- READ COMMITTED recheck and the chunk stays.
    CREATE TEMP TABLE IF NOT EXISTS _a6mon_victim(chash bytea PRIMARY KEY) ON COMMIT DROP;
    DELETE FROM _a6mon_victim;
    INSERT INTO _a6mon_victim(chash)
    SELECT c.chash
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
       AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, NULL))
     ORDER BY c.chash
     LIMIT v_row_limit;

    IF NOT EXISTS (SELECT 1 FROM _a6mon_victim) THEN
        RETURN QUERY SELECT 0::bigint, NULL::jsonb, 0::bigint;
        RETURN;
    END IF;

    -- Cross-dim collision guard, same contract as the unbounded form
    -- (vectors-004's N7 guard, T2 22454) but scoped to this batch.
    SELECT count(*),
           COALESCE(array_agg(encode(x.chash, 'hex') ORDER BY x.chash), '{}'::text[])
      INTO v_collision_count, v_collision_sample
      FROM (
        SELECT c.chash,
               CASE WHEN c.embedding_384  IS NOT NULL THEN 384
                    WHEN c.embedding_768  IS NOT NULL THEN 768
                    WHEN c.embedding_1024 IS NOT NULL THEN 1024 END AS src_dim,
               CASE WHEN e.embedding_384  IS NOT NULL THEN 384
                    WHEN e.embedding_768  IS NOT NULL THEN 768
                    WHEN e.embedding_1024 IS NOT NULL THEN 1024 END AS existing_dim
          FROM nexus.chunks c
          JOIN _a6mon_victim v ON v.chash = c.chash
          JOIN nexus.chunks e
            ON e.tenant_id  = p_tenant_id
           AND (e.collection_id = v_quar_id)
           AND e.chash      = c.chash
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
      ) x
     WHERE x.src_dim IS DISTINCT FROM x.existing_dim;

    IF v_collision_count > 0 THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_bounded: % cross-dim (tenant_id, collection, chash) collision(s) at quarantine target % for tenant=%, origin collection=%. Sample chashes: %. Refusing to overwrite.',
            v_collision_count, p_quarantine_collection, p_tenant_id, p_collection, v_collision_sample
            USING ERRCODE = 'unique_violation';
    END IF;

    -- nexus-0rxvg: the quarantine sibling's attributes are copied from the
    -- ORIGIN's registered row, never parsed from the sibling's own name. The
    -- catalog-037-1 body split p_quarantine_collection on '__', so for the
    -- production shape quarantine-<ct>__owner__model__vN the first segment
    -- carried the prefix and the sibling registered with content_type
    -- 'quarantine-<ct>' and no dimension -- the defect hygiene-005-1 retired
    -- in the unbounded twin. PgVectorRepository.quarantineOrphansBounded
    -- resolves dim from the origin before reaching this function, so an
    -- unregistered origin is a fail-loud precondition here, as there.
    SELECT content_type, owner_id, embedding_model, model_version, dimension
      INTO v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
           v_origin_model_version, v_origin_dimension
      FROM nexus.catalog_collections
     WHERE tenant_id = p_tenant_id AND name = p_collection;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_bounded: origin collection % is not registered for tenant % -- attributes for the quarantine sibling are copied from the origin row, never parsed from the quarantine sibling name (nexus-0rxvg, as hygiene-005-1); register the origin before quarantining orphans',
            p_collection, p_tenant_id;
    END IF;

    INSERT INTO nexus.catalog_collections AS cc0
        (tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    VALUES (
        p_tenant_id, p_quarantine_collection,
        v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
        v_origin_model_version, v_origin_dimension, 'quarantine'
    )
    ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS NULL DO UPDATE
      SET content_type    = EXCLUDED.content_type,
          owner_id        = EXCLUDED.owner_id,
          embedding_model = EXCLUDED.embedding_model,
          model_version   = EXCLUDED.model_version,
          dimension       = EXCLUDED.dimension
      WHERE cc0.lifecycle_state = 'quarantine'
         OR to_regclass('nexus.catalog_collections_live_tuple_uq') IS NULL
         OR NOT EXISTS (SELECT 1 FROM nexus.catalog_collections h
                         WHERE h.tenant_id       = cc0.tenant_id
                           AND h.collection_id  <> cc0.collection_id
                           AND h.superseded_by_id IS NULL
                           AND h.lifecycle_state <> 'quarantine'
                           AND h.content_type    = EXCLUDED.content_type
                           AND h.owner_id        = EXCLUDED.owner_id
                           AND h.embedding_model = EXCLUDED.embedding_model
                           AND h.model_version   = EXCLUDED.model_version);

    -- nexus-p2m1x.28 (linda 2026-11-25): the refresh above copies the ORIGIN's tuple onto a row that bears the sibling's name. For a quarantine row
    -- that is the designed heal and the row is outside catalog_collections_live_tuple_uq. A row of any other lifecycle that bears the name
    -- is inside the index, so, where the index is in force, the copy is skipped by the WHERE when another live row (the origin, as a rule) already holds that
    -- tuple, and the call refuses here by name: nothing moved, no second live holder, never a bare 23505. A non-quarantine row with no live twin of the tuple,
    -- and every row where the index does not exist yet (it waits for the re-own move), is refreshed as before.
    IF NOT FOUND THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_bounded: the row named % is not a quarantine collection and another live collection already holds the tuple of origin % that the quarantine sibling would copy onto it; nothing moved (the live tuple index allows one live holder of a tuple)',
            p_quarantine_collection, p_collection
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- two unique keys on nexus.chunks until P4.1 (the name primary key and P3.3b's id twin on (tenant_id, collection_id, chash, embedding_model)): the ON CONFLICT
    -- arbiter absorbs a race on itself only, so a racing writer's row trips the twin as a plain 23505. Retry once when the
    -- 23505 is that twin (a unique index whose partition root is nexus.chunks, on the id key's columns); the retry sees the committed row on the arbiter. Any other 23505, or a second one, is raised (linda 2026-11-22).
    FOR v_p35b_try IN 1 .. 2 LOOP
        BEGIN
            -- created_at CARRIED THROUGH (nexus-a6mon's second finding): the unbounded
        -- form omits it, so the default restamps every moved row to quarantine time
        -- and the collection's generation history is destroyed.
        -- RDR-225: embedding_model rides with the row; the arbiter is the four-column primary key.
        INSERT INTO nexus.chunks (tenant_id, chash, chunk_text,
                                   embedding_384, embedding_768, embedding_1024,
                                   metadata, created_at, embedding_model, collection_id)
        SELECT p_tenant_id, c.chash, c.chunk_text,
               c.embedding_384, c.embedding_768, c.embedding_1024,
               COALESCE(c.metadata, '{}'::jsonb)
                 || jsonb_build_object('quarantined_at', p_quarantined_at,
                                        'origin_collection', p_collection)
                 || jsonb_strip_nulls(jsonb_build_object('origin_collection_id',
                     (SELECT oc.collection_id FROM nexus.catalog_collections oc
                       WHERE oc.tenant_id = p_tenant_id AND oc.name = p_collection))),
               c.created_at, c.embedding_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)
          FROM nexus.chunks c
          JOIN _a6mon_victim v ON v.chash = c.chash
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
        ON CONFLICT (tenant_id, collection_id, chash, embedding_model) DO UPDATE
          SET chunk_text     = EXCLUDED.chunk_text,
              embedding_384  = EXCLUDED.embedding_384,
              embedding_768  = EXCLUDED.embedding_768,
              embedding_1024 = EXCLUDED.embedding_1024,
              metadata       = EXCLUDED.metadata,
              created_at     = EXCLUDED.created_at,
              collection_id  = EXCLUDED.collection_id;
            EXIT;
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS v_p35b_con = CONSTRAINT_NAME;
            IF v_p35b_try = 2 OR NOT EXISTS (
                    SELECT 1
                      FROM pg_catalog.pg_class ic
                      JOIN pg_catalog.pg_namespace ns ON ns.oid = ic.relnamespace
                      JOIN pg_catalog.pg_index ix ON ix.indexrelid = ic.oid
                     WHERE ns.nspname = 'nexus' AND ic.relname = v_p35b_con AND ix.indisunique
                       AND coalesce(pg_catalog.pg_partition_root(ix.indrelid), ix.indrelid) = 'nexus.chunks'::regclass
                       AND (SELECT pg_catalog.array_agg(a.attname::text ORDER BY a.attname)
                              FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = ix.indrelid AND a.attnum = ANY (ix.indkey))
                           = ARRAY['chash', 'collection_id', 'embedding_model', 'tenant_id']) THEN
                RAISE;
            END IF;
        END;
    END LOOP;

    WITH del AS (
        DELETE FROM nexus.chunks c
         USING _a6mon_victim v
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
           AND c.chash = v.chash
           AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, NULL))
        RETURNING c.tenant_id, c.collection_id, c.chash, c.embedding_model,
                  left(c.chunk_text, 80) AS text_prefix
    ),
    counted AS (SELECT count(*) AS n FROM del),
    sampled AS (
        SELECT jsonb_agg(jsonb_build_object('chash', encode(lim.chash, 'hex'), 'title', lim.title,
                                            'text_prefix', lim.text_prefix)) AS s
          FROM (SELECT d.chash, d.text_prefix,
                       (SELECT od.title
                          FROM nexus.catalog_document_chunks oc
                          JOIN nexus.catalog_documents od
                            ON od.tenant_id = oc.tenant_id AND od.tumbler = oc.doc_id
                         WHERE oc.tenant_id = d.tenant_id
                           AND oc.chash = d.chash
                           AND oc.embedding_model = d.embedding_model
                           AND od.deleted_at IS NULL
                         ORDER BY COALESCE((oc.collection_id = v_origin_id), false) DESC, oc.doc_id
                         LIMIT 1) AS title
                  FROM del d
                 LIMIT v_sample_limit) lim
    )
    SELECT counted.n, sampled.s INTO v_moved, v_sample FROM counted, sampled;

    -- What is LEFT after this commit, so the caller has a terminator it does not
    -- have to invent from a stalling count.
    SELECT count(*) INTO v_remaining
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
       AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, NULL));

    -- nexus-a6mon requirement 5: instrument it. The unbounded form logged only
    -- the edge's 499 -- no completion line, no timing, nothing between the cut
    -- and the eventual commit.
    INSERT INTO nexus.gc_audit
        (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
    VALUES (
        p_tenant_id, 'gc_quarantine_orphans_bounded', p_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false, v_moved,
        COALESCE(
            (SELECT jsonb_agg(elem->>'chash') FROM jsonb_array_elements(COALESCE(v_sample, '[]'::jsonb)) elem),
            '[]'::jsonb),
        jsonb_build_object(
            'quarantine_collection', p_quarantine_collection,
            'sample_limit', v_sample_limit,
            'row_limit', v_row_limit,
            'remaining_after', v_remaining,
            'chashes_is_sample', true));

    RETURN QUERY SELECT v_moved, v_sample, v_remaining;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_quarantine_orphans_floored(dim integer, p_tenant_id text, p_collection text, p_quarantine_collection text, p_quarantined_at text, p_sample_limit integer, p_row_limit integer, p_floor_fraction double precision, p_floor_min_chunks integer, p_force boolean, p_quarantine_expires_at text DEFAULT NULL::text)
 RETURNS TABLE(moved bigint, sample jsonb, remaining bigint, refused boolean, reapable_count bigint, total_count bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_origin_id bigint;
    v_quar_id bigint;
    v_reapable   bigint;
    v_total      bigint;
    v_moved      bigint;
    v_sample     jsonb;
    v_remaining  bigint;
    v_repeat     boolean;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection;
    IF p_row_limit IS NOT NULL AND p_row_limit <= 0 THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_floored: p_row_limit must be positive when given (NULL selects the unbounded sweep), got %',
            p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    IF p_floor_fraction IS NOT NULL AND (
           p_floor_fraction < 0 OR p_floor_fraction > 1
           OR p_floor_min_chunks IS NULL OR p_floor_min_chunks < 0) THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_floored: the floor must be a fraction in [0, 1] and a non-negative minimum, got % / %',
            p_floor_fraction, p_floor_min_chunks
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- The stamp is compared as text with other fixed-width stamps (reaper_expire_client_quarantine), so it must be
    -- that shape: any other shape could sort before now() by accident and expire a row early.
    IF p_quarantine_expires_at IS NOT NULL
       AND p_quarantine_expires_at !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$' THEN
        RAISE EXCEPTION
            'gc_quarantine_orphans_floored: p_quarantine_expires_at must be yyyy-MM-ddTHH:mm:ssZ, got %',
            p_quarantine_expires_at
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- The judgement. Only when a floor was given and the caller did not override it.
    IF p_floor_fraction IS NOT NULL AND NOT COALESCE(p_force, false) THEN
        PERFORM set_config('lock_timeout', '2000', true);
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext('sweepgate:' || p_tenant_id || '/' || p_collection));
        EXCEPTION
            WHEN lock_not_available THEN
                RAISE EXCEPTION
                    'gc_quarantine_orphans_floored: timed out acquiring the RDR-191 sweep gate for tenant=%, collection=% -- a manifest writer is holding it; retry',
                    p_tenant_id, p_collection
                    USING ERRCODE = 'lock_not_available';
        END;

        -- Counted UNDER the gate, on the whole collection: the reapable set is the numerator, every
        -- stored chunk the denominator (the reaper's reading, vectors-024-1).
        SELECT count(*),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                     p_tenant_id, p_collection, c.chash, c.last_written_at, NULL)))
          INTO v_total, v_reapable
          FROM nexus.chunks c
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id);

        IF v_reapable >= p_floor_min_chunks AND v_total > 0
           AND v_reapable::float8 / v_total::float8 > p_floor_fraction THEN
            -- One row per STATE, not per call: skip the INSERT when the newest refusal row of this
            -- (tenant, collection) carries identical counts and floor values and is under an hour old.
            -- Every `nx index repo` walk repeats the same refusal for a collection that stays over the
            -- floor, and gc_audit has no retention. The refusal is still returned either way.
            SELECT EXISTS (
                SELECT 1 FROM (
                    SELECT a.details, a.created_at
                      FROM nexus.gc_audit a
                     WHERE a.tenant_id = p_tenant_id AND (a.collection_id = v_origin_id)
                       AND a.operation = 'gc_quarantine_orphans_refused'
                     ORDER BY a.id DESC
                     LIMIT 1) last
                 WHERE last.created_at > now() - interval '1 hour'
                   AND (last.details->>'reapable_count')::bigint = v_reapable
                   AND (last.details->>'total_count')::bigint = v_total
                   AND (last.details->>'floor_fraction')::float8 = p_floor_fraction
                   AND (last.details->>'floor_min_chunks')::int = p_floor_min_chunks)
              INTO v_repeat;
            IF NOT v_repeat THEN
                INSERT INTO nexus.gc_audit
                    (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
                VALUES (
                    p_tenant_id, 'gc_quarantine_orphans_refused', p_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false, 0, '[]'::jsonb,
                    jsonb_build_object(
                        'reason', 'FLOOR',
                        'form', CASE WHEN p_row_limit IS NULL THEN 'unbounded' ELSE 'bounded' END,
                        'quarantine_collection', p_quarantine_collection,
                        'reapable_count', v_reapable,
                        'total_count', v_total,
                        'floor_fraction', p_floor_fraction,
                        'floor_min_chunks', p_floor_min_chunks));
            END IF;
            RETURN QUERY SELECT 0::bigint, NULL::jsonb, v_reapable, true, v_reapable, v_total;
            RETURN;
        END IF;
    END IF;

    -- The move. The existing functions take the same gate (already ours on the judged path), choose their
    -- victim set once, and write their own audit row.
    IF p_row_limit IS NULL THEN
        SELECT g.moved, g.sample INTO v_moved, v_sample
          FROM nexus.gc_quarantine_orphans(
                   dim, p_tenant_id, p_collection, p_quarantine_collection, p_quarantined_at, p_sample_limit) g;
        v_remaining := NULL;
    ELSE
        SELECT g.moved, g.sample, g.remaining INTO v_moved, v_sample, v_remaining
          FROM nexus.gc_quarantine_orphans_bounded(
                   dim, p_tenant_id, p_collection, p_quarantine_collection, p_quarantined_at,
                   p_sample_limit, p_row_limit) g;
    END IF;

    -- nexus-alsq3: the client's retention, written on the rows THIS call moved. The base functions are not
    -- touched, but each leaves the victim set it chose in a temp table that lives to the end of the transaction
    -- (_wbfpw16_victim in the unbounded form, _a6mon_victim in the bounded one; both ON COMMIT DROP, both refilled
    -- by every call, so what the wrapper reads is this call's set). The UPDATE joins those chashes, so it is a
    -- primary-key probe per moved row and never a scan of the quarantine sibling by metadata: a drain of N batches
    -- over a sibling of M rows costs N x batch, not N x M. A re-moved chash was rewritten by the base function's
    -- ON CONFLICT DO UPDATE, which carries no stamp, so a stale one cannot survive; a row already in the sibling
    -- from another call or another batch is not in this call's set and is not touched. Same transaction as the
    -- move, under the same sweep gate. A victim whose DELETE lost the last-write recheck stays live but its copy is
    -- already in the sibling carrying this call's quarantined_at, so it is stamped like the rest.
    -- The statement is dynamic because the temp table does not exist until the base function runs: a static
    -- reference is an error to plpgsql_check (PlpgsqlCheckGateTest holds every routine outside vectors-030 to no
    -- errors). The table name is one of two constants, never caller text; the values go through USING.
    IF p_quarantine_expires_at IS NOT NULL AND COALESCE(v_moved, 0) > 0 THEN
        -- The sibling's id is read here, after the move: a first move registers the sibling inside the base
        -- function, so an id read before it is NULL and the moved rows (which carry the new id) would not match.
        SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;
        EXECUTE format(
            'UPDATE nexus.chunks c
                SET metadata = COALESCE(c.metadata, ''{}''::jsonb)
                               || jsonb_build_object(''quarantine_expires_at'', $1)
               FROM %I v
              WHERE c.tenant_id  = $2
                AND (c.collection_id = $4)
                AND c.chash      = v.chash',
            CASE WHEN p_row_limit IS NULL THEN '_wbfpw16_victim' ELSE '_a6mon_victim' END)
        USING p_quarantine_expires_at, p_tenant_id, p_quarantine_collection, v_quar_id;
    END IF;

    RETURN QUERY SELECT v_moved, v_sample, v_remaining, false, v_reapable, v_total;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_restore_rereferenced(dim integer, p_tenant_id text, p_quarantine_collection text, p_origin_collection text)
 RETURNS bigint
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p28_holder text;  -- nexus-p2m1x.28: the live holder of the tuple a first-ever origin would take
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-083): read once, at the top of the call; from gate 3 a quarantined chunk is the origin's by the origin's id
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    v_chashes                 bytea[];
    v_restored                bigint := 0;
    v_row_count               bigint := 0;
    v_collision_count         bigint;
    v_collision_sample        text[];
    v_origin_content_type     text;
    v_origin_owner_id         text;
    v_origin_embedding_model  text;
    v_origin_model_version    text;
    v_origin_dimension        int;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    SELECT array_agg(c.chash) INTO v_chashes
      FROM nexus.chunks c
     WHERE c.tenant_id  = p_tenant_id
       AND (c.collection_id = v_quar_id)
       AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
       AND EXISTS (
             SELECT 1 FROM nexus.catalog_document_chunks m
              WHERE m.tenant_id  = c.tenant_id
                AND (m.collection_id = v_origin_id)
                AND m.chash      = c.chash
           );

    IF v_chashes IS NULL THEN
        RETURN 0;
    END IF;

    -- N7-STYLE cross-dim collision guard (Critical-1 fix, T2 [22454]):
    -- same reasoning as gc_quarantine_orphans's guard -- detect, BEFORE
    -- any row moves, any restore candidate whose chash already exists at
    -- p_origin_collection under a DIFFERENT populated embedding_<dim>
    -- column than the candidate's own.
    WITH candidate AS (
        SELECT c.chash,
               CASE WHEN c.embedding_384  IS NOT NULL THEN 384
                    WHEN c.embedding_768  IS NOT NULL THEN 768
                    WHEN c.embedding_1024 IS NOT NULL THEN 1024 END AS src_dim
          FROM nexus.chunks c
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
           AND c.chash = ANY(v_chashes)
    ),
    collision AS (
        SELECT cand.chash, cand.src_dim,
               CASE WHEN e.embedding_384  IS NOT NULL THEN 384
                    WHEN e.embedding_768  IS NOT NULL THEN 768
                    WHEN e.embedding_1024 IS NOT NULL THEN 1024 END AS existing_dim
          FROM candidate cand
          JOIN nexus.chunks e
            ON e.tenant_id  = p_tenant_id
           AND (e.collection_id = v_origin_id)
           AND e.chash      = cand.chash
    )
    SELECT count(*),
           COALESCE(array_agg(encode(chash, 'hex') ORDER BY chash), '{}'::text[])
      INTO v_collision_count, v_collision_sample
      FROM collision
     WHERE src_dim IS DISTINCT FROM existing_dim;

    IF v_collision_count > 0 THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced: % cross-dim (tenant_id, collection, chash) collision(s) at restore target % for tenant=%, quarantine collection=% -- the unified PK cannot hold two different-dim rows for the same chash (mirrors vectors-004''s N7 guard, T2 22454). Sample chashes: %. Refusing to overwrite; verify the origin-collection naming keeps distinct dims/collections separated before retrying.',
            v_collision_count, p_origin_collection, p_tenant_id, p_quarantine_collection, v_collision_sample
            USING ERRCODE = 'unique_violation';
    END IF;

    -- RDR-204 nexus-uxd2a (hygiene-005-2): NO ENGINE PATH DERIVES A
    -- COLLECTION'S ATTRIBUTES FROM ITS NAME (coordinator nexus-71 decision,
    -- same as gc_quarantine_orphans above). p_origin_collection's own name
    -- usually parsed correctly here (it never carries the quarantine-
    -- prefix), but deriving from a name is still fragile by construction --
    -- an origin name outside the four name-shape branches (hygiene-004's
    -- underscored-owner class, a two-segment grandfathered name, or
    -- anything unparseable) silently fell to the 'unknown' stub with no
    -- dimension ever recorded. This self-registration is a DELIBERATE
    -- CARVE-OUT (PgVectorRepository.restoreRereferenced's own javadoc,
    -- RDR-204 Phase 2 nexus-ft04v.16): a genuinely first-ever origin
    -- collection is still minted here, from real, known attributes -- now
    -- copied from the QUARANTINE collection's own row rather than parsed
    -- from either name, since p_quarantine_collection is REQUIRED to
    -- already be registered (PgVectorRepository.restoreRereferenced
    -- resolves dim from it before ever reaching this function) and both
    -- collections share the same embedding space by construction (restore
    -- only ever moves a chunk between the two). An existing origin row is
    -- left exactly as it is (ON CONFLICT DO NOTHING) -- only a genuinely
    -- first-ever origin is minted from the quarantine row's attributes.
    SELECT content_type, owner_id, embedding_model, model_version, dimension
      INTO v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
           v_origin_model_version, v_origin_dimension
      FROM nexus.catalog_collections
     WHERE tenant_id = p_tenant_id AND name = p_quarantine_collection;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced: quarantine collection % is not registered for tenant % -- attributes for a first-ever origin registration are copied from the quarantine row, never parsed from either name (RDR-204 nexus-uxd2a)',
            p_quarantine_collection, p_tenant_id;
    END IF;

    -- nexus-p2m1x.28 (linda 2026-11-25): a first-ever origin is minted LIVE with the sibling's tuple, and catalog_collections_live_tuple_uq allows one
    -- live holder of a tuple. Where no live row bears the origin's label (it was retired, or purged) and another live collection already holds the
    -- tuple, the INSERT below raised a bare 23505 from the tuple index (the name arbiter does not cover it). The origin is NOT minted then: the call
    -- refuses by name, before anything moves, and the quarantined chunks stay where they are (a restore into the collection that holds the tuple is
    -- the operator's to name: it is a different label). A live row that bears the label is still left exactly as it is (DO NOTHING). Where the index does
    -- not exist yet (it waits for the re-own move) nothing raised and the registration is as before.
    IF to_regclass('nexus.catalog_collections_live_tuple_uq') IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM nexus.catalog_collections o
                    WHERE o.tenant_id = p_tenant_id AND o.name = p_origin_collection AND o.superseded_by_id IS NULL) THEN
        SELECT h.name INTO v_p28_holder
          FROM nexus.catalog_collections h
         WHERE h.tenant_id       = p_tenant_id
           AND h.superseded_by_id IS NULL
           AND h.lifecycle_state <> 'quarantine'
           AND h.content_type    = v_origin_content_type
           AND h.owner_id        = v_origin_owner_id
           AND h.embedding_model = v_origin_embedding_model
           AND h.model_version   = v_origin_model_version
         ORDER BY h.collection_id
         LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION
                'gc_restore_rereferenced: origin collection % has no live row, and the live collection % already holds the tuple its first-ever registration would take; nothing was restored (restore into %, or register the origin under a tuple of its own first)',
                p_origin_collection, v_p28_holder, v_p28_holder
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
    END IF;

    INSERT INTO nexus.catalog_collections
        (tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    VALUES (
        p_tenant_id, p_origin_collection,
        v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
        v_origin_model_version, v_origin_dimension, 'live'
    )
    ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS NULL DO NOTHING;

    -- The origin's id is read again now that it is registered: a first-ever origin had none when the body began, and a
    -- racing registration (the DO NOTHING above) may have committed one since.
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection;

    -- created_at CARRIED THROUGH (nexus-e8h5x review round 2, mirroring
    -- catalog-037's fix for the opposite direction): the pre-fix INSERT
    -- omitted it, so the default restamped every restored row to restore
    -- time and destroyed the chunk's generation history across the
    -- quarantine round trip.
    -- RDR-225: embedding_model rides with the row (the chunk's own model, never the origin collection's: an
    -- origin registered under another model refuses the row at the composite foreign key instead of filing a
    -- vector under a model that did not embed it); the arbiter is the four-column primary key.
    INSERT INTO nexus.chunks (tenant_id, chash, chunk_text,
                               embedding_384, embedding_768, embedding_1024,
                               metadata, created_at, embedding_model, collection_id)
    SELECT p_tenant_id, c.chash, c.chunk_text,
           c.embedding_384, c.embedding_768, c.embedding_1024,
           -- RDR-236 (nexus-6pfgb.40): the restored row holds only the CHUNK keys of the key table. The four quarantine keys
           -- (quarantined_at, origin_collection, quarantined_by, reaper_quarantined_at) are the physical row's, written by the
           -- engine's two quarantine moves, and every other key is a document or position key whose home is the catalog.
           -- Both are derived from the columns, so the Phase 4 equalities hold by construction.
           jsonb_build_object('chunk_text_hash', encode(c.chash, 'hex'), 'embedding_model', c.embedding_model),
           c.created_at, c.embedding_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
       AND c.chash = ANY(v_chashes)
    -- target-less: absorbs the name key and the id twin alike (RDR-229 P3.5b, two unique keys until P4.1)
    ON CONFLICT DO NOTHING;

    -- nexus-brxnp fix round: rows genuinely inserted vs. rows skipped
    -- because the origin already had a live row for that chash (the DO
    -- NOTHING conflict) -- recorded below as `already_live` so a
    -- production investigation can tell the two apart without re-deriving
    -- it from chunk timestamps by hand (T2 nexus/debug-u6d93-brxnp).
    GET DIAGNOSTICS v_row_count = ROW_COUNT;

    DELETE FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
       AND c.chash = ANY(v_chashes);

    v_restored := array_length(v_chashes, 1);

    -- nexus-gt03d: audit the restore IN THE SAME TRANSACTION as the DELETE
    -- above -- this is the exact gap conexus-86/nexus-9la1f found: rows
    -- leaving quarantine by restore had no forensic trail, unlike
    -- gc_quarantine_orphans/sweep_superseded_chunks (catalog-033).
    -- `chashes` here is v_chashes itself (no caller-supplied sample_limit
    -- on this function, unlike gc_quarantine_orphans -- same shape as
    -- gc_expire_quarantine's own audit above), truncated at
    -- GC_AUDIT_MAX_CHASHES (5000, CatalogRepository.java) with
    -- chash_count still carrying the exact full v_restored count
    -- regardless of truncation. nexus-brxnp fix round: also
    -- already_live = candidates that hit the DO NOTHING conflict.
    INSERT INTO nexus.gc_audit
        (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
    VALUES (
        p_tenant_id, 'gc_restore_rereferenced', p_quarantine_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false, v_restored,
        COALESCE(
            (SELECT jsonb_agg(encode(x, 'hex'))
               FROM unnest(v_chashes[1:LEAST(COALESCE(array_length(v_chashes, 1), 0), 5000)]) x),
            '[]'::jsonb),
        jsonb_build_object('origin_collection', p_origin_collection, 'already_live', v_restored - v_row_count)
            || CASE WHEN COALESCE(array_length(v_chashes, 1), 0) > 5000
                    THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                    ELSE '{}'::jsonb END
    );

    RETURN v_restored;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.gc_restore_rereferenced_bounded(dim integer, p_tenant_id text, p_quarantine_collection text, p_origin_collection text, p_row_limit integer)
 RETURNS TABLE(restored bigint, remaining bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p28_holder text;  -- nexus-p2m1x.28: the live holder of the tuple a first-ever origin would take
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-083): read once, at the top of the call; from gate 3 a quarantined chunk is the origin's by the origin's id
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    v_chashes                 bytea[];
    v_restored                bigint := 0;
    v_remaining               bigint := 0;
    v_row_limit               int;
    v_row_count               bigint := 0;
    v_collision_count         bigint;
    v_collision_sample        text[];
    v_origin_content_type     text;
    v_origin_owner_id         text;
    v_origin_embedding_model  text;
    v_origin_model_version    text;
    v_origin_dimension        int;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;
    IF dim NOT IN (384, 768, 1024) THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced_bounded: unsupported dim %. Supported values: 384, 768, 1024',
            dim;
    END IF;

    -- A non-positive bound is a caller error, not "unbounded". The whole
    -- point of this function is the bound; silently removing it would hand
    -- back the exact unbounded transaction this exists to prevent (mirrors
    -- catalog-037's identical guard).
    IF COALESCE(p_row_limit, 0) <= 0 THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced_bounded: p_row_limit must be positive, got %. Use nexus.gc_restore_rereferenced for the unbounded restore.',
            p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    v_row_limit := LEAST(p_row_limit, 100000);

    -- THE VICTIM SET, chosen ONCE and ordered for deterministic progress
    -- across calls (nexus-a6mon's requirement, mirrored here). Unlike
    -- gc_quarantine_orphans's unbounded form, gc_restore_rereferenced
    -- ALREADY keys its copy-INSERT and DELETE off one array selected once
    -- (catalog-039-1's own shape) -- the only change needed to bound it is
    -- this ORDER BY chash LIMIT on the initial selection.
    SELECT array_agg(x.chash ORDER BY x.chash) INTO v_chashes
      FROM (
        SELECT c.chash
          FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
           AND EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash
               )
         ORDER BY c.chash
         LIMIT v_row_limit
      ) x;

    IF v_chashes IS NULL THEN
        RETURN QUERY SELECT 0::bigint, 0::bigint;
        RETURN;
    END IF;

    -- N7-STYLE cross-dim collision guard (identical to catalog-039-1's,
    -- scoped to this batch's v_chashes): detect, BEFORE any row moves, any
    -- restore candidate whose chash already exists at p_origin_collection
    -- under a DIFFERENT populated embedding_<dim> column than the
    -- candidate's own.
    WITH candidate AS (
        SELECT c.chash,
               CASE WHEN c.embedding_384  IS NOT NULL THEN 384
                    WHEN c.embedding_768  IS NOT NULL THEN 768
                    WHEN c.embedding_1024 IS NOT NULL THEN 1024 END AS src_dim
          FROM nexus.chunks c
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
           AND c.chash = ANY(v_chashes)
    ),
    collision AS (
        SELECT cand.chash, cand.src_dim,
               CASE WHEN e.embedding_384  IS NOT NULL THEN 384
                    WHEN e.embedding_768  IS NOT NULL THEN 768
                    WHEN e.embedding_1024 IS NOT NULL THEN 1024 END AS existing_dim
          FROM candidate cand
          JOIN nexus.chunks e
            ON e.tenant_id  = p_tenant_id
           AND (e.collection_id = v_origin_id)
           AND e.chash      = cand.chash
    )
    SELECT count(*),
           COALESCE(array_agg(encode(chash, 'hex') ORDER BY chash), '{}'::text[])
      INTO v_collision_count, v_collision_sample
      FROM collision
     WHERE src_dim IS DISTINCT FROM existing_dim;

    IF v_collision_count > 0 THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced_bounded: % cross-dim (tenant_id, collection, chash) collision(s) at restore target % for tenant=%, quarantine collection=% -- the unified PK cannot hold two different-dim rows for the same chash (mirrors vectors-004''s N7 guard, T2 22454). Sample chashes: %. Refusing to overwrite; verify the origin-collection naming keeps distinct dims/collections separated before retrying.',
            v_collision_count, p_origin_collection, p_tenant_id, p_quarantine_collection, v_collision_sample
            USING ERRCODE = 'unique_violation';
    END IF;

    -- RDR-204 nexus-uxd2a self-registration (identical to catalog-039-1's):
    -- a genuinely first-ever origin is minted from the quarantine row's own
    -- attributes, never parsed from either name. An existing origin row is
    -- left exactly as it is (ON CONFLICT DO NOTHING).
    SELECT content_type, owner_id, embedding_model, model_version, dimension
      INTO v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
           v_origin_model_version, v_origin_dimension
      FROM nexus.catalog_collections
     WHERE tenant_id = p_tenant_id AND name = p_quarantine_collection;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'gc_restore_rereferenced_bounded: quarantine collection % is not registered for tenant % -- attributes for a first-ever origin registration are copied from the quarantine row, never parsed from either name (RDR-204 nexus-uxd2a)',
            p_quarantine_collection, p_tenant_id;
    END IF;

    -- nexus-p2m1x.28 (linda 2026-11-25): a first-ever origin is minted LIVE with the sibling's tuple, and catalog_collections_live_tuple_uq allows one
    -- live holder of a tuple. Where no live row bears the origin's label (it was retired, or purged) and another live collection already holds the
    -- tuple, the INSERT below raised a bare 23505 from the tuple index (the name arbiter does not cover it). The origin is NOT minted then: the call
    -- refuses by name, before anything moves, and the quarantined chunks stay where they are (a restore into the collection that holds the tuple is
    -- the operator's to name: it is a different label). A live row that bears the label is still left exactly as it is (DO NOTHING). Where the index does
    -- not exist yet (it waits for the re-own move) nothing raised and the registration is as before.
    IF to_regclass('nexus.catalog_collections_live_tuple_uq') IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM nexus.catalog_collections o
                    WHERE o.tenant_id = p_tenant_id AND o.name = p_origin_collection AND o.superseded_by_id IS NULL) THEN
        SELECT h.name INTO v_p28_holder
          FROM nexus.catalog_collections h
         WHERE h.tenant_id       = p_tenant_id
           AND h.superseded_by_id IS NULL
           AND h.lifecycle_state <> 'quarantine'
           AND h.content_type    = v_origin_content_type
           AND h.owner_id        = v_origin_owner_id
           AND h.embedding_model = v_origin_embedding_model
           AND h.model_version   = v_origin_model_version
         ORDER BY h.collection_id
         LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION
                'gc_restore_rereferenced_bounded: origin collection % has no live row, and the live collection % already holds the tuple its first-ever registration would take; nothing was restored (restore into %, or register the origin under a tuple of its own first)',
                p_origin_collection, v_p28_holder, v_p28_holder
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
    END IF;

    INSERT INTO nexus.catalog_collections
        (tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    VALUES (
        p_tenant_id, p_origin_collection,
        v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
        v_origin_model_version, v_origin_dimension, 'live'
    )
    ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS NULL DO NOTHING;

    -- The origin's id is read again now that it is registered: a first-ever origin had none when the body began, and a
    -- racing registration (the DO NOTHING above) may have committed one since.
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection;

    -- created_at CARRIED THROUGH (nexus-e8h5x, mirroring catalog-037's fix
    -- for the opposite direction): the unbounded gc_restore_rereferenced's
    -- INSERT omits it, so the default restamps every restored row to
    -- restore time and the chunk's generation history through the
    -- quarantine round trip is lost.
    -- RDR-225: embedding_model rides with the row (the chunk's own model, never the origin collection's: an
    -- origin registered under another model refuses the row at the composite foreign key instead of filing a
    -- vector under a model that did not embed it); the arbiter is the four-column primary key.
    INSERT INTO nexus.chunks (tenant_id, chash, chunk_text,
                               embedding_384, embedding_768, embedding_1024,
                               metadata, created_at, embedding_model, collection_id)
    SELECT p_tenant_id, c.chash, c.chunk_text,
           c.embedding_384, c.embedding_768, c.embedding_1024,
           -- RDR-236 (nexus-6pfgb.40): the restored row holds only the CHUNK keys of the key table. The four quarantine keys
           -- (quarantined_at, origin_collection, quarantined_by, reaper_quarantined_at) are the physical row's, written by the
           -- engine's two quarantine moves, and every other key is a document or position key whose home is the catalog.
           -- Both are derived from the columns, so the Phase 4 equalities hold by construction.
           jsonb_build_object('chunk_text_hash', encode(c.chash, 'hex'), 'embedding_model', c.embedding_model),
           c.created_at, c.embedding_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
       AND c.chash = ANY(v_chashes)
    -- target-less: absorbs the name key and the id twin alike (RDR-229 P3.5b, two unique keys until P4.1)
    ON CONFLICT DO NOTHING;

    -- nexus-brxnp fix round: rows genuinely inserted vs. rows skipped
    -- because the origin already had a live row for that chash (the DO
    -- NOTHING conflict) -- recorded below as `already_live` so a
    -- production investigation can tell the two apart without re-deriving
    -- it from chunk timestamps by hand (T2 nexus/debug-u6d93-brxnp).
    GET DIAGNOSTICS v_row_count = ROW_COUNT;

    DELETE FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_quar_id)
       AND c.chash = ANY(v_chashes);

    v_restored := array_length(v_chashes, 1);

    -- What is LEFT after this commit, so the caller has a terminator it does
    -- not have to invent from a stalling count (mirrors catalog-037).
    SELECT count(*) INTO v_remaining
      FROM nexus.chunks c
     WHERE c.tenant_id  = p_tenant_id
       AND (c.collection_id = v_quar_id)
       AND CASE WHEN v_latched THEN c.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(c.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
       AND EXISTS (
             SELECT 1 FROM nexus.catalog_document_chunks m
              WHERE m.tenant_id  = c.tenant_id
                AND (m.collection_id = v_origin_id)
                AND m.chash      = c.chash
           );

    -- One gc_audit row per batch, catalog-039-1's audit shape (chashes
    -- truncated at GC_AUDIT_MAX_CHASHES = 5000, CatalogRepository.java),
    -- plus row_limit/remaining_after in details, matching catalog-037's
    -- bounded audit convention. nexus-brxnp fix round: also
    -- already_live = candidates that hit the DO NOTHING conflict.
    INSERT INTO nexus.gc_audit
        (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
    VALUES (
        p_tenant_id, 'gc_restore_rereferenced_bounded', p_quarantine_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine', false, v_restored,
        COALESCE(
            (SELECT jsonb_agg(encode(x, 'hex'))
               FROM unnest(v_chashes[1:LEAST(COALESCE(array_length(v_chashes, 1), 0), 5000)]) x),
            '[]'::jsonb),
        jsonb_build_object(
            'origin_collection', p_origin_collection,
            'row_limit', v_row_limit,
            'remaining_after', v_remaining,
            'already_live', v_restored - v_row_count)
            || CASE WHEN COALESCE(array_length(v_chashes, 1), 0) > 5000
                    THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                    ELSE '{}'::jsonb END
    );

    RETURN QUERY SELECT v_restored, v_remaining;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.manifest_admits_chunk(p_tenant text, p_collection text, p_chash bytea, p_metadata jsonb, p_manifest_where jsonb, p_manifest_path text)
 RETURNS TABLE(admitted boolean)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT CASE
        WHEN p_manifest_where IS NULL AND p_manifest_path IS NULL THEN true
        WHEN EXISTS (
                SELECT 1
                  FROM nexus.catalog_document_chunks lm
                  JOIN nexus.catalog_documents ld
                    ON ld.tenant_id = lm.tenant_id AND ld.tumbler = lm.doc_id
                 WHERE lm.tenant_id  = p_tenant
                   AND (lm.collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1))
                   AND lm.chash      = p_chash
                   AND ld.deleted_at IS NULL)
        THEN EXISTS (
            SELECT 1
              FROM (SELECT p_metadata AS metadata) c
              JOIN nexus.catalog_document_chunks m
                ON m.tenant_id = p_tenant AND (m.collection_id = (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)) AND m.chash = p_chash
              JOIN nexus.catalog_documents d
                ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
     CROSS JOIN LATERAL (
           SELECT nexus.catalog_source_format(d.content_type, d.file_path) AS fmt
         ) f
     CROSS JOIN LATERAL (
           SELECT (jsonb_build_object(
               'section_title', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'section_title')
                    THEN CASE WHEN m.labels_written
                   THEN to_jsonb(COALESCE(m.section_title, ''))
                   ELSE COALESCE(NULLIF(c.metadata -> 'section_title', 'null'::jsonb), '""'::jsonb) END END,
               'section_type', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'section_type')
                    THEN CASE WHEN m.labels_written
                   THEN to_jsonb(COALESCE(m.section_type, ''))
                   ELSE COALESCE(NULLIF(c.metadata -> 'section_type', 'null'::jsonb), '""'::jsonb) END END,
               'page_number', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'page_number')
                    THEN CASE WHEN m.labels_written
                   THEN COALESCE(to_jsonb(m.page_number), '""'::jsonb)
                   ELSE COALESCE(NULLIF(c.metadata -> 'page_number', 'null'::jsonb), '""'::jsonb) END END,
               'title', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'title')
                    THEN CASE WHEN d.title ~ '\S'
                   THEN to_jsonb(d.title)
                   ELSE COALESCE(NULLIF(c.metadata -> 'title', 'null'::jsonb), '""'::jsonb) END END,
               'source_author', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'source_author')
                    THEN CASE WHEN COALESCE(d.author, '') ~ '\S'
                   THEN to_jsonb(d.author)
                   ELSE COALESCE(NULLIF(c.metadata -> 'source_author', 'null'::jsonb), '""'::jsonb) END END,
               'bib_doi', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_doi')
                    THEN to_jsonb(d.bib_doi) END,
               'bib_openalex_id', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_openalex_id')
                    THEN to_jsonb(d.bib_openalex_id) END,
               'bib_semantic_scholar_id', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_semantic_scholar_id')
                    THEN to_jsonb(d.bib_semantic_scholar_id) END,
               'content_type', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'content_type')
                    THEN to_jsonb(array_remove(ARRAY[
                   CASE WHEN f.fmt IS NOT NULL
                        THEN CASE WHEN f.fmt IN ('pdf', 'markdown') THEN f.fmt END
                        ELSE CASE WHEN c.metadata ->> 'content_type' IN ('pdf', 'markdown') THEN c.metadata ->> 'content_type' END END,
                   CASE WHEN d.content_type ~ '\S'
                        THEN CASE WHEN d.content_type NOT IN ('pdf', 'markdown') THEN d.content_type END
                        ELSE CASE WHEN COALESCE(c.metadata ->> 'content_type', CASE WHEN f.fmt IS NULL THEN '' END) NOT IN ('pdf', 'markdown')
                             THEN COALESCE(c.metadata ->> 'content_type', CASE WHEN f.fmt IS NULL THEN '' END) END END
               ], NULL)) END,
               'tags', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'tags')
                    THEN CASE WHEN p_manifest_path IS NOT NULL AND position('"tags"' in p_manifest_path) > 0
                   THEN nexus.catalog_tag_set(CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'tags'), 'null') <> 'null'
                                                   THEN d.metadata -> 'tags' ELSE c.metadata -> 'tags' END)
                   ELSE '[""]'::jsonb END END,
               'category', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'category')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'category'), 'null') <> 'null' THEN d.metadata -> 'category'
                   ELSE COALESCE(NULLIF(c.metadata -> 'category', 'null'::jsonb), '""'::jsonb) END END,
               'ttl_days', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'ttl_days')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'ttl_days'), 'null') <> 'null' THEN d.metadata -> 'ttl_days'
                   ELSE COALESCE(NULLIF(c.metadata -> 'ttl_days', 'null'::jsonb), '""'::jsonb) END END,
               'source_agent', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'source_agent')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'source_agent'), 'null') <> 'null' THEN d.metadata -> 'source_agent'
                   ELSE COALESCE(NULLIF(c.metadata -> 'source_agent', 'null'::jsonb), '""'::jsonb) END END,
               'extraction_method', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'extraction_method')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'extraction_method'), 'null') <> 'null' THEN d.metadata -> 'extraction_method'
                   ELSE COALESCE(NULLIF(c.metadata -> 'extraction_method', 'null'::jsonb), '""'::jsonb) END END,
               'quality_gate_overridden', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'quality_gate_overridden')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'quality_gate_overridden'), 'null') <> 'null' THEN d.metadata -> 'quality_gate_overridden'
                   ELSE COALESCE(NULLIF(c.metadata -> 'quality_gate_overridden', 'null'::jsonb), '""'::jsonb) END END,
               'extraction_source', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'extraction_source')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'extraction_source'), 'null') <> 'null' THEN d.metadata -> 'extraction_source'
                   ELSE COALESCE(NULLIF(c.metadata -> 'extraction_source', 'null'::jsonb), '""'::jsonb) END END,
               'frecency_score', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'frecency_score')
                    THEN CASE WHEN COALESCE(jsonb_typeof(d.metadata -> 'frecency_score'), 'null') <> 'null' THEN d.metadata -> 'frecency_score'
                   ELSE COALESCE(NULLIF(c.metadata -> 'frecency_score', 'null'::jsonb), '""'::jsonb) END END
           )
               || CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_year')
                   OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_authors')
                   OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_venue')
                   OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_citation_count')
                   OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'indexed_at')
                   OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'content_type_shown')
                   THEN jsonb_build_object(
                   'bib_year', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_year')
                       THEN CASE WHEN COALESCE(d.bib_year, 0) <> 0 THEN to_jsonb(d.bib_year) ELSE '""'::jsonb END END,
                   'bib_authors', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_authors')
                       THEN to_jsonb(COALESCE(d.bib_authors, '')) END,
                   'bib_venue', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_venue')
                       THEN to_jsonb(COALESCE(d.bib_venue, '')) END,
                   'bib_citation_count', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_citation_count')
                       THEN CASE WHEN (d.bib_enriched_at IS NOT NULL OR COALESCE(d.bib_year, 0) <> 0 OR COALESCE(d.bib_citation_count, 0) <> 0
                           OR COALESCE(d.bib_authors, '') <> '' OR COALESCE(d.bib_venue, '') <> '' OR COALESCE(d.bib_semantic_scholar_id, '') <> ''
                           OR COALESCE(d.bib_openalex_id, '') <> '' OR COALESCE(d.bib_doi, '') <> '')
                           THEN to_jsonb(COALESCE(d.bib_citation_count, 0)) ELSE '""'::jsonb END END,
                   'indexed_at', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'indexed_at')
                       THEN CASE WHEN d.indexed_at IS NOT NULL
                           THEN to_jsonb(to_char(d.indexed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'))
                           ELSE COALESCE(NULLIF(c.metadata -> 'indexed_at', 'null'::jsonb), '""'::jsonb) END END,
                   'content_type_shown', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'content_type_shown')
                       THEN to_jsonb(CASE WHEN f.fmt IS NOT NULL THEN f.fmt WHEN d.content_type ~ '\S' THEN d.content_type
                           ELSE COALESCE(c.metadata ->> 'content_type', '') END) END
                   )
                   ELSE '{}'::jsonb END) AS eff
         ) e
             WHERE d.deleted_at IS NULL
               AND (p_manifest_where IS NULL OR e.eff @> p_manifest_where)
               AND (p_manifest_path IS NULL OR e.eff @@ p_manifest_path::jsonpath))
        ELSE COALESCE((
            SELECT (p_manifest_where IS NULL OR o.eff @> p_manifest_where)
               AND (p_manifest_path IS NULL OR o.eff @@ p_manifest_path::jsonpath)
              FROM (SELECT (jsonb_build_object(
                       'section_title', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'section_title')
                            THEN COALESCE(NULLIF(p_metadata -> 'section_title', 'null'::jsonb), '""'::jsonb) END,
                       'section_type', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'section_type')
                            THEN COALESCE(NULLIF(p_metadata -> 'section_type', 'null'::jsonb), '""'::jsonb) END,
                       'page_number', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'page_number')
                            THEN COALESCE(NULLIF(p_metadata -> 'page_number', 'null'::jsonb), '""'::jsonb) END,
                       'title', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'title')
                            THEN COALESCE(NULLIF(p_metadata -> 'title', 'null'::jsonb), '""'::jsonb) END,
                       'source_author', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'source_author')
                            THEN COALESCE(NULLIF(p_metadata -> 'source_author', 'null'::jsonb), '""'::jsonb) END,
                       'bib_doi', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_doi')
                            THEN COALESCE(NULLIF(p_metadata -> 'bib_doi', 'null'::jsonb), '""'::jsonb) END,
                       'bib_openalex_id', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_openalex_id')
                            THEN COALESCE(NULLIF(p_metadata -> 'bib_openalex_id', 'null'::jsonb), '""'::jsonb) END,
                       'bib_semantic_scholar_id', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_semantic_scholar_id')
                            THEN COALESCE(NULLIF(p_metadata -> 'bib_semantic_scholar_id', 'null'::jsonb), '""'::jsonb) END,
                       'category', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'category')
                            THEN COALESCE(NULLIF(p_metadata -> 'category', 'null'::jsonb), '""'::jsonb) END,
                       'ttl_days', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'ttl_days')
                            THEN COALESCE(NULLIF(p_metadata -> 'ttl_days', 'null'::jsonb), '""'::jsonb) END,
                       'source_agent', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'source_agent')
                            THEN COALESCE(NULLIF(p_metadata -> 'source_agent', 'null'::jsonb), '""'::jsonb) END,
                       'extraction_method', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'extraction_method')
                            THEN COALESCE(NULLIF(p_metadata -> 'extraction_method', 'null'::jsonb), '""'::jsonb) END,
                       'quality_gate_overridden', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'quality_gate_overridden')
                            THEN COALESCE(NULLIF(p_metadata -> 'quality_gate_overridden', 'null'::jsonb), '""'::jsonb) END,
                       'extraction_source', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'extraction_source')
                            THEN COALESCE(NULLIF(p_metadata -> 'extraction_source', 'null'::jsonb), '""'::jsonb) END,
                       'frecency_score', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'frecency_score')
                            THEN COALESCE(NULLIF(p_metadata -> 'frecency_score', 'null'::jsonb), '""'::jsonb) END,
                       'tags', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'tags')
                            THEN nexus.catalog_tag_set(p_metadata -> 'tags') END,
                       'content_type', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'content_type')
                            THEN to_jsonb(ARRAY[COALESCE(p_metadata ->> 'content_type', '')]) END
                   )
                   || CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_year') OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_authors') OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_venue') OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_citation_count') OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'indexed_at') OR nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'content_type_shown')
                   THEN jsonb_build_object(
                       'bib_year', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_year')
                           THEN COALESCE(NULLIF(p_metadata -> 'bib_year', 'null'::jsonb), '""'::jsonb) END,
                       'bib_authors', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_authors')
                           THEN COALESCE(NULLIF(p_metadata -> 'bib_authors', 'null'::jsonb), '""'::jsonb) END,
                       'bib_venue', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_venue')
                           THEN COALESCE(NULLIF(p_metadata -> 'bib_venue', 'null'::jsonb), '""'::jsonb) END,
                       'bib_citation_count', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'bib_citation_count')
                           THEN COALESCE(NULLIF(p_metadata -> 'bib_citation_count', 'null'::jsonb), '""'::jsonb) END,
                       'indexed_at', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'indexed_at')
                           THEN COALESCE(NULLIF(p_metadata -> 'indexed_at', 'null'::jsonb), '""'::jsonb) END,
                       'content_type_shown', CASE WHEN nexus.manifest_names_key(p_manifest_where, p_manifest_path, 'content_type_shown')
                           THEN to_jsonb(COALESCE(p_metadata ->> 'content_type', '')) END
                   )
                   ELSE '{}'::jsonb END
                   ) AS eff) o), false)
    END AS admitted
$function$;

CREATE OR REPLACE FUNCTION nexus.manifest_verify(p_doc_id text)
 RETURNS TABLE(referenced bigint, present bigint, missing bigint)
 LANGUAGE sql
 STABLE
AS $function$
    WITH manifest AS (
        SELECT c.chash, c.collection_id
          FROM nexus.catalog_document_chunks c
          JOIN nexus.catalog_documents d
            ON d.tenant_id = c.tenant_id
           AND d.tumbler   = c.doc_id
           AND d.deleted_at IS NULL
         WHERE c.tenant_id  = current_setting('nexus.tenant', true)
           AND c.doc_id     = p_doc_id
    ),
    checked AS (
        SELECT
            EXISTS (
                 SELECT 1 FROM nexus.chunks k
                  WHERE k.tenant_id  = current_setting('nexus.tenant', true)
                    AND (k.collection_id = m.collection_id)
                    AND k.chash      = m.chash
             ) AS is_present
          FROM manifest m
    )
    SELECT
        count(*)::bigint                                AS referenced,
        count(*) FILTER (WHERE is_present)::bigint       AS present,
        count(*) FILTER (WHERE NOT is_present)::bigint   AS missing
      FROM checked
$function$;

CREATE OR REPLACE FUNCTION nexus.purge_trash(older_than interval)
 RETURNS bigint
 LANGUAGE plpgsql
 SET search_path TO 'nexus', 'public'
AS $function$
DECLARE
    v_tenant       TEXT;
    v_count        BIGINT;
    v_chunk_count  BIGINT;
    v_chunk_sample jsonb;
BEGIN
    -- GUC guard: must have a non-empty tenant scope
    v_tenant := current_setting('nexus.tenant', true);
    IF v_tenant IS NULL OR v_tenant = '' THEN
        RAISE EXCEPTION
            'purge_trash: nexus.tenant GUC must be set to a non-empty tenant scope. '
            'Cross-tenant purge is not permitted. Set the nexus.tenant configuration '
            'parameter before calling purge_trash.';
    END IF;

    -- RDR-191 Phase 5 (nexus-o8dil.29, class-B site 1): fk_catalog_chunks_chunk is
    -- DEFERRABLE INITIALLY IMMEDIATE (catalog-029-0). Step 1 below deletes FROM
    -- nexus.chunks while its referencing catalog_document_chunks rows still exist
    -- (removed only in Step 4, later in this same transaction) -- defer the check
    -- to this call's COMMIT, by which point Step 4 has cascaded them away.
    -- RDR-225: schema-qualified. A bare constraint name resolves through the search_path, and the walk
    -- connection's search_path is public, so the qualified name is the one that always resolves.
    SET CONSTRAINTS nexus.fk_catalog_chunks_chunk DEFERRED;

    -- Step 1-3 (collapsed): sweep orphaned chunk rows from the unified
    -- nexus.chunks. Safety contract unchanged from catalog-026-1: a chunk
    -- is sweepable ONLY IF it has at least one manifest row in ITS OWN
    -- collection AND none of ITS OWN collection's manifest rows PROTECT it
    -- -- a row protects when its owning document is LIVE, or TOMBSTONED but
    -- still inside the older_than grace window. GH #1546 (nexus-ky9ps): both
    -- manifest matches below are now scoped to `m.collection = c.collection`
    -- -- an identical chash under a live document in a DIFFERENT collection
    -- must never protect a row whose OWN collection's only manifest row
    -- points at an agable tombstone. Manifest-less chunks are never swept
    -- (RDR-145 deferred scope).
    -- nexus-sybbh: wrapped in a data-modifying CTE (RETURNING chash) so the
    -- gc_audit row below can name exactly what this call swept, not merely
    -- how many -- unchanged predicate, byte-identical sweep semantics.
    WITH del AS (
        DELETE FROM nexus.chunks c
        WHERE c.tenant_id = v_tenant
          AND EXISTS (
              SELECT 1
                FROM nexus.catalog_document_chunks m
               WHERE m.tenant_id  = c.tenant_id
                 AND (c.collection_id = m.collection_id)
                 AND m.chash      = c.chash
          )
          AND NOT EXISTS (
              SELECT 1
                FROM nexus.catalog_document_chunks m
                JOIN nexus.catalog_documents d
                  ON d.tenant_id = m.tenant_id
                 AND d.tumbler   = m.doc_id
               WHERE m.tenant_id  = c.tenant_id
                 AND (c.collection_id = m.collection_id)
                 AND m.chash       = c.chash
                 AND (d.deleted_at IS NULL OR d.deleted_at > NOW() - older_than)
          )
        RETURNING c.chash
    ),
    counted AS (SELECT count(*) AS n FROM del),
    sampled AS (
        -- GC_AUDIT_MAX_CHASHES (CatalogRepository.java) = 5000; kept in
        -- lockstep here since this function writes its own audit row and
        -- never crosses the JVM boundary to reuse the Java constant.
        SELECT jsonb_agg(encode(chash, 'hex')) AS s
          FROM (SELECT chash FROM del LIMIT 5000) lim
    )
    SELECT counted.n, sampled.s INTO v_chunk_count, v_chunk_sample FROM counted, sampled;

    -- Step 4: physically delete tombstoned documents older than the threshold.
    -- fk-001 ON DELETE CASCADE removes catalog_document_chunks, document_aspects,
    -- document_highlights, and aspect_extraction_queue rows for each deleted doc.
    -- Unchanged from catalog-026-1 / vectors-005-15. Never joined on collection --
    -- catalog_documents carries no collection column (only physical_collection,
    -- one value per document, not a manifest-row-scoped join key).
    DELETE FROM nexus.catalog_documents
     WHERE tenant_id  = v_tenant
       AND deleted_at IS NOT NULL
       AND deleted_at <= NOW() - older_than;

    GET DIAGNOSTICS v_count = ROW_COUNT;

    -- nexus-sybbh: audit the reap IN THE SAME TRANSACTION as the deletes
    -- above (this is still the same implicit function-body transaction;
    -- nothing has committed yet). Skipped entirely on a genuinely no-op
    -- call (nothing swept, nothing purged) -- the audit trail records what
    -- was ACTUALLY reaped, not every invocation.
    IF v_chunk_count > 0 OR v_count > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, actor, dry_run, chash_count, chashes, details)
        VALUES (
            v_tenant, 'purge_trash', '', 'engine', false, COALESCE(v_chunk_count, 0),
            COALESCE(v_chunk_sample, '[]'::jsonb),
            jsonb_build_object(
                'documents_purged', v_count,
                'chunks_swept', COALESCE(v_chunk_count, 0),
                'older_than', older_than::text
            ) || CASE WHEN COALESCE(v_chunk_count, 0) > 5000
                      THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                      ELSE '{}'::jsonb END
        );
    END IF;

    RETURN v_count;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.quarantine_reattach_plan(p_tenant_id text, p_origin_collection text, p_quarantine_collection text, p_chashes text[], p_from_quarantine boolean)
 RETURNS jsonb
 LANGUAGE sql
 STABLE
AS $function$
WITH reg AS (
    -- RDR-229 P3.5b: the registry ids of the two labels the caller passes, read once (label-kept registry reads).
    SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1) AS o_id,
           (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1) AS q_id,
           -- RDR-229 P3.7 (vectors-083): from gate 3 a quarantined chunk is the origin's by the origin's id, not by the label tag
           EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3') AS latched
),
cand AS (
    -- One row per named chash that exists in the origin or (p_from_quarantine, the dry run) in this origin's
    -- quarantine sibling. The origin row's metadata wins: a present chunk is judged by what the origin holds.
    SELECT r.h AS chash,
           decode(r.h, 'hex') AS chash_b,
           COALESCE(o.metadata, q.metadata, '{}'::jsonb) AS meta
      FROM unnest(p_chashes) AS r(h)
      LEFT JOIN nexus.chunks o
        ON o.tenant_id = p_tenant_id AND (o.collection_id = (SELECT reg.o_id FROM reg)) AND o.chash = decode(r.h, 'hex')
      LEFT JOIN nexus.chunks q
        ON p_from_quarantine
       AND q.tenant_id = p_tenant_id AND (q.collection_id = (SELECT reg.q_id FROM reg)) AND q.chash = decode(r.h, 'hex')
       AND CASE WHEN (SELECT reg.latched FROM reg) THEN q.metadata->'origin_collection_id' = to_jsonb((SELECT reg.o_id FROM reg))
            ELSE COALESCE(q.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
     WHERE o.chash IS NOT NULL OR q.chash IS NOT NULL
),
keyed AS (
    SELECT c.*,
           NULLIF(COALESCE(NULLIF(c.meta->>'catalog_doc_id', ''), NULLIF(c.meta->>'doc_id', '')), '') AS fwd_key,
           EXISTS (SELECT 1 FROM nexus.catalog_document_chunks m
                    WHERE m.tenant_id = p_tenant_id AND (m.collection_id = (SELECT reg.o_id FROM reg))
                      AND m.chash = c.chash_b) AS owned
      FROM cand c
),
fwd AS (
    -- The forward owner: a LIVE document anywhere in the tenant (the census's precedence: a live forward owner
    -- wins even when it is registered under another collection, in which case the chunk is not ours to attach).
    SELECT k.chash, d.tumbler, d.title, d.physical_collection_id, d.chunk_count, d.index_state,
           d.index_content_hash AS doc_hash
      FROM keyed k
      JOIN nexus.catalog_documents d
        ON d.tenant_id = p_tenant_id AND d.tumbler = k.fwd_key AND d.deleted_at IS NULL
),
rev_all AS (
    SELECT k.chash, d.tumbler, d.title, d.chunk_count, d.index_state, d.index_content_hash AS doc_hash
      FROM keyed k
      JOIN nexus.catalog_documents d
        ON d.tenant_id = p_tenant_id AND (d.physical_collection_id = (SELECT reg.o_id FROM reg))
       AND d.deleted_at IS NULL AND COALESCE(d.file_path, '') = ''
       AND d.metadata->>'doc_id' = k.chash
     WHERE NOT EXISTS (SELECT 1 FROM fwd f WHERE f.chash = k.chash)
),
rev AS (
    SELECT DISTINCT ON (a.chash) a.chash, a.tumbler, a.title, a.chunk_count, a.index_state, a.doc_hash,
           count(*) OVER (PARTITION BY a.chash) AS n
      FROM rev_all a
     ORDER BY a.chash, a.tumbler
),
own AS (
    SELECT f.chash, f.tumbler, f.title, f.chunk_count, f.index_state, f.doc_hash, 'forward'::text AS path,
           COALESCE(f.physical_collection_id = (SELECT reg.o_id FROM reg)) AS in_origin, 1::bigint AS n
      FROM fwd f
    UNION ALL
    SELECT v.chash, v.tumbler, v.title, v.chunk_count, v.index_state, v.doc_hash, 'reverse'::text, true, v.n
      FROM rev v
),
placed AS (
    SELECT k.chash, k.chash_b, k.meta, k.owned,
           o.tumbler, o.title, o.chunk_count, o.index_state, o.doc_hash, o.path, o.in_origin, o.n,
           CASE
               WHEN o.tumbler IS NULL THEN NULL
               WHEN o.path = 'forward' AND k.meta->>'chunk_index' ~ '^[0-9]{1,9}$' THEN (k.meta->>'chunk_index')::integer
               WHEN COALESCE(o.chunk_count, 0) <= 1 THEN 0
               ELSE NULL
           END AS pos
      FROM keyed k
      LEFT JOIN own o ON o.chash = k.chash
),
rival_rows AS MATERIALIZED (
    -- Every OTHER chunk, in the origin or in ANY quarantine collection that holds chunks tagged for this origin,
    -- whose forward key names one of the documents being judged, whichever path (forward or reverse) placed the
    -- chunk on it: the stored versions of the document, not only the chashes this call names. Two chunks that claim
    -- one (document, position) are two versions of it, and a call that took only one of them (a 1000-row page
    -- boundary, a second call, the other sibling) must still see the other. A single-chunk legacy note (reverse
    -- path, position 0) is judged the same way: a keyed chunk that names the note at position 0 (or, the note
    -- registering at most one chunk, at no position) is its rival. The origin and p_quarantine_collection are
    -- scanned as before (an untagged chunk there is taken for this origin's); any OTHER quarantine collection of
    -- the tenant counts only for a chunk whose origin_collection tag names this origin, so a chunk of another
    -- origin in a shared sibling is no rival. One scan of the origin and the siblings.
    SELECT x.chash AS x_chash,
           COALESCE(NULLIF(x.metadata->>'catalog_doc_id', ''), NULLIF(x.metadata->>'doc_id', '')) AS x_key,
           x.metadata->>'chunk_index' AS x_ci
      FROM nexus.chunks x
     WHERE x.tenant_id = p_tenant_id
       AND x.collection_id IN ((SELECT reg.o_id FROM reg), (SELECT reg.q_id FROM reg))
       AND CASE WHEN (SELECT reg.latched FROM reg)
            THEN (x.collection_id = (SELECT reg.o_id FROM reg) OR x.metadata->'origin_collection_id' = to_jsonb((SELECT reg.o_id FROM reg)))
            ELSE COALESCE(x.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
       AND COALESCE(NULLIF(x.metadata->>'catalog_doc_id', ''), NULLIF(x.metadata->>'doc_id', ''))
           IN (SELECT pp.tumbler FROM placed pp WHERE pp.tumbler IS NOT NULL)
    UNION ALL
    -- The other quarantine collections, one indexed probe per collection (a join, not an OR, so the collection
    -- index is used); a chunk counts only when its own tag names this origin.
    SELECT x.chash,
           COALESCE(NULLIF(x.metadata->>'catalog_doc_id', ''), NULLIF(x.metadata->>'doc_id', '')),
           x.metadata->>'chunk_index'
      FROM nexus.catalog_collections cc
      JOIN nexus.chunks x
        ON x.tenant_id = cc.tenant_id AND (x.collection_id = cc.collection_id)
     WHERE cc.tenant_id = p_tenant_id AND cc.lifecycle_state = 'quarantine'
       AND cc.name <> p_quarantine_collection
       AND CASE WHEN (SELECT reg.latched FROM reg) THEN x.metadata->'origin_collection_id' = to_jsonb((SELECT reg.o_id FROM reg))
            ELSE x.metadata->>'origin_collection' = p_origin_collection END
       AND COALESCE(NULLIF(x.metadata->>'catalog_doc_id', ''), NULLIF(x.metadata->>'doc_id', ''))
           IN (SELECT pp.tumbler FROM placed pp WHERE pp.tumbler IS NOT NULL)
),
judged AS (
    SELECT p.*,
           CASE
               WHEN p.owned THEN 'owned'
               WHEN p.tumbler IS NULL OR p.n <> 1 OR NOT p.in_origin THEN 'no_live_owner'
               -- The document's own state decides before its position does: a document that is mid index run, or
               -- stamped complete, has a manifest that is authoritative for its text (a complete stamp is verified
               -- against the manifest, so a manifest-less chunk of it is stale by definition, and a document
               -- emptied on purpose reads chunk_count 0 and complete). Legacy documents are unstamped.
               WHEN p.index_state = 'indexing' THEN 'superseded:indexing'
               WHEN p.index_state = 'complete' THEN 'superseded:complete'
               -- An index run that FAILED (CatalogRepository.failIndexRun) leaves whatever manifest it had written:
               -- partial, and unknown to this function. Refuse rather than guess, as for a mid-run document.
               WHEN p.index_state = 'failed' THEN 'superseded:failed'
               WHEN p.pos IS NULL THEN 'no_position'
               -- The chunk records the content hash of the file version it was cut from; a document that has
               -- since been indexed from other content records a different one.
               WHEN NULLIF(p.meta->>'content_hash', '') IS NOT NULL AND NULLIF(p.doc_hash, '') IS NOT NULL
                    AND p.meta->>'content_hash' <> p.doc_hash THEN 'superseded:version'
               WHEN EXISTS (SELECT 1 FROM nexus.catalog_document_chunks m
                             WHERE m.tenant_id = p_tenant_id AND m.doc_id = p.tumbler AND m.position = p.pos)
                    THEN 'superseded:position_taken'
               WHEN EXISTS (
                        SELECT 1 FROM rival_rows r
                         WHERE r.x_key = p.tumbler AND r.x_chash <> p.chash_b
                           AND (CASE WHEN r.x_ci ~ '^[0-9]{1,9}$' THEN r.x_ci::integer
                                     WHEN COALESCE(p.chunk_count, 0) <= 1 THEN 0 END) = p.pos)
                    THEN 'superseded:rival'
               WHEN EXISTS (SELECT 1 FROM nexus.catalog_document_chunks m
                             WHERE m.tenant_id = p_tenant_id AND m.doc_id = p.tumbler
                               AND NOT COALESCE(m.collection_id = (SELECT reg.o_id FROM reg)))
                    THEN 'superseded:other_collection'
               WHEN p.path = 'reverse'
                    AND EXISTS (SELECT 1 FROM nexus.catalog_document_chunks m
                                 WHERE m.tenant_id = p_tenant_id AND m.doc_id = p.tumbler)
                    THEN 'superseded:has_rows'
               WHEN COALESCE(p.chunk_count, 0) > 0 AND p.pos >= p.chunk_count THEN 'superseded:past_end'
               ELSE 'attach'
           END AS v
      FROM placed p
)
SELECT COALESCE(jsonb_agg(jsonb_build_object(
           'chash', j.chash,
           'verdict', split_part(j.v, ':', 1),
           'why', NULLIF(split_part(j.v, ':', 2), ''),
           'doc', CASE WHEN j.n = 1 THEN j.tumbler END,
           'title', CASE WHEN j.n = 1 THEN j.title END,
           'pos', j.pos,
           'chunk_title', NULLIF(j.meta->>'title', ''),
           'ls', CASE WHEN j.meta->>'line_start' ~ '^[0-9]{1,9}$' THEN (j.meta->>'line_start')::integer END,
           'le', CASE WHEN j.meta->>'line_end' ~ '^[0-9]{1,9}$' THEN (j.meta->>'line_end')::integer END,
           'cs', CASE WHEN j.meta->>'chunk_start_char' ~ '^[0-9]{1,9}$' THEN (j.meta->>'chunk_start_char')::integer END,
           'ce', CASE WHEN j.meta->>'chunk_end_char' ~ '^[0-9]{1,9}$' THEN (j.meta->>'chunk_end_char')::integer END
       ) ORDER BY j.chash), '[]'::jsonb)
  FROM judged j;
$function$;

CREATE OR REPLACE FUNCTION nexus.quarantine_restore_chunks(p_tenant_id text, p_origin_collection text, p_quarantine_collection text, p_chashes text[], p_actor text, p_source_audit_id bigint, p_dry_run boolean, p_reattach boolean)
 RETURNS TABLE(r_chash text, r_outcome text, r_audit_id bigint, r_no_manifest boolean, r_reapable_after timestamp with time zone, r_reattach text, r_attached boolean, r_owner text, r_owner_title text, r_position integer, r_chunk_title text, r_reason text, r_owner_rows integer, r_owner_chunks integer)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-083): read once, at the top of the call; from gate 3 a quarantined chunk is the origin's by the origin's id
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    -- The default grace of the reapable predicate (vectors-021-2), for the report only; see the header.
    v_default_grace  CONSTANT interval := interval '30 days';
    v_now            timestamptz := now();
    v_requested      text[];
    v_class          jsonb;
    v_plan           jsonb := '[]'::jsonb;
    v_cand           text[];
    v_attachable     text[];
    v_fwd            text[] := '{}'::text[];
    v_kept           text[] := '{}'::text[];
    v_dropped        jsonb := '[]'::jsonb;
    v_doc            text;
    v_restored       text[] := '{}'::text[];
    v_present        text[];
    v_dim_conflict   text[];
    v_missing        text[];
    v_no_manifest    text[];
    v_attached       text[] := '{}'::text[];
    v_superseded     text[];
    v_no_owner       text[];
    v_no_position    text[];
    v_audit_chashes  text[];
    v_audit_id       bigint;
    v_actor          text;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;
    IF p_chashes IS NULL OR cardinality(p_chashes) = 0 THEN
        RAISE EXCEPTION 'quarantine_restore_chunks: at least one chash is required'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF cardinality(p_chashes) > 5000 THEN
        RAISE EXCEPTION 'quarantine_restore_chunks: at most 5000 chashes per call, got %', cardinality(p_chashes)
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(p_chashes) h WHERE h IS NULL OR h !~ '^[0-9a-f]{64}$') THEN
        RAISE EXCEPTION 'quarantine_restore_chunks: every chash must be 64 lowercase hex characters'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_origin_collection IS NULL OR p_origin_collection = '' THEN
        RAISE EXCEPTION 'quarantine_restore_chunks: the origin collection must be a non-quarantine collection, got %',
            p_origin_collection
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM nexus.catalog_collections cc
                    WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection
                      AND cc.lifecycle_state = 'live') THEN
        RAISE EXCEPTION 'quarantine_restore_chunks: origin collection % is not a registered live collection for tenant % -- a chunk is restored into a registered live collection, never into a name',
            p_origin_collection, p_tenant_id
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM nexus.catalog_collections cc
                    WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection
                      AND cc.lifecycle_state = 'quarantine') THEN
        RAISE EXCEPTION 'quarantine_restore_chunks: % is not a registered quarantine collection for tenant %',
            p_quarantine_collection, p_tenant_id
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- The distinct requested chashes in first-seen order: the result carries one row per chash.
    SELECT array_agg(x.h ORDER BY x.ord)
      INTO v_requested
      FROM (SELECT u.h, min(u.ord) AS ord
              FROM unnest(p_chashes) WITH ORDINALITY AS u(h, ord)
             GROUP BY u.h) x;

    IF p_dry_run THEN
        SELECT jsonb_agg(jsonb_build_object('h', x.h, 'outcome', x.outcome) ORDER BY x.ord)
          INTO v_class
          FROM (
            SELECT r.h, r.ord,
                   CASE
                       WHEN o.chash IS NOT NULL AND q.chash IS NOT NULL
                            AND (CASE WHEN o.embedding_384 IS NOT NULL THEN 384
                                      WHEN o.embedding_768 IS NOT NULL THEN 768
                                      WHEN o.embedding_1024 IS NOT NULL THEN 1024 END)
                                IS DISTINCT FROM
                                (CASE WHEN q.embedding_384 IS NOT NULL THEN 384
                                      WHEN q.embedding_768 IS NOT NULL THEN 768
                                      WHEN q.embedding_1024 IS NOT NULL THEN 1024 END) THEN 'dim_conflict'
                       WHEN o.chash IS NOT NULL THEN 'present'
                       WHEN q.chash IS NOT NULL THEN 'would_restore'
                       ELSE 'missing'
                   END AS outcome
              FROM unnest(v_requested) WITH ORDINALITY AS r(h, ord)
              LEFT JOIN nexus.chunks o
                ON o.tenant_id = p_tenant_id AND (o.collection_id = v_origin_id) AND o.chash = decode(r.h, 'hex')
              LEFT JOIN nexus.chunks q
                ON q.tenant_id = p_tenant_id AND (q.collection_id = v_quar_id) AND q.chash = decode(r.h, 'hex')
               AND CASE WHEN v_latched THEN q.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(q.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
          ) x;
        v_plan := nexus.quarantine_reattach_plan(p_tenant_id, p_origin_collection, p_quarantine_collection,
            ARRAY(SELECT t.j->>'h' FROM jsonb_array_elements(v_class) AS t(j)
                   WHERE t.j->>'outcome' IN ('would_restore', 'present')), true);
        -- nexus-l003p: a chunk the plan refuses as rival is not moved (see below); the dry run predicts it as kept.
        v_kept := ARRAY(
            SELECT t.j->>'h'
              FROM jsonb_array_elements(v_class) AS t(j)
              JOIN jsonb_to_recordset(v_plan) AS pl(chash text, verdict text, why text) ON pl.chash = t.j->>'h'
             WHERE t.j->>'outcome' = 'would_restore' AND pl.verdict = 'superseded' AND pl.why IN ('rival', 'indexing', 'failed'));
        -- nexus-l003p: the chunks a real call would restore bytes-only and whose owner link the strip would lose.
        v_fwd := ARRAY(
            SELECT pl.chash
              FROM jsonb_to_recordset(v_plan) AS pl(chash text, verdict text, doc text)
              JOIN nexus.chunks q
                ON q.tenant_id = p_tenant_id AND (q.collection_id = v_quar_id)
               AND q.chash = decode(pl.chash, 'hex')
             WHERE pl.verdict = 'attach' AND pl.doc IS NOT NULL
               AND pl.doc = NULLIF(COALESCE(NULLIF(q.metadata->>'catalog_doc_id', ''),
                                            NULLIF(q.metadata->>'doc_id', '')), ''));
        RETURN QUERY
        SELECT t.j->>'h', CASE WHEN (t.j->>'h') = ANY (v_kept) THEN 'kept' ELSE t.j->>'outcome' END,
               NULL::bigint, NULL::boolean, NULL::timestamptz,
               pl.verdict, false, pl.doc, pl.title, pl.pos, pl.chunk_title,
               CASE WHEN NOT p_reattach AND t.j->>'outcome' = 'would_restore' AND pl.verdict = 'attach'
                         AND (t.j->>'h') = ANY (v_fwd) THEN 'owner_link_dropped'
                    ELSE pl.why END,
               oc.n_rows, oc.n_chunks
          FROM jsonb_array_elements(v_class) WITH ORDINALITY AS t(j, ord)
          LEFT JOIN jsonb_to_recordset(v_plan)
                    AS pl(chash text, verdict text, why text, doc text, title text, pos integer, chunk_title text)
            ON pl.chash = t.j->>'h'
          LEFT JOIN LATERAL (
                SELECT (SELECT count(*) FROM nexus.catalog_document_chunks m
                         WHERE m.tenant_id = p_tenant_id AND m.doc_id = pl.doc
                           AND (m.collection_id = v_origin_id))::integer AS n_rows,
                       (SELECT d.chunk_count FROM nexus.catalog_documents d
                         WHERE d.tenant_id = p_tenant_id AND d.tumbler = pl.doc) AS n_chunks) oc
            ON pl.doc IS NOT NULL
         ORDER BY t.ord;
        RETURN;
    END IF;

    PERFORM set_config('lock_timeout', '2000', true);
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('sweepgate:' || p_tenant_id || '/' || p_origin_collection));
    EXCEPTION
        WHEN lock_not_available THEN
            RAISE EXCEPTION
                'quarantine_restore_chunks: timed out acquiring the RDR-191 sweep gate for tenant=%, collection=% -- a manifest writer holds it; retry',
                p_tenant_id, p_origin_collection
                USING ERRCODE = 'lock_not_available';
    END;

    -- THE PLAN IS JUDGED BEFORE THE MOVE (nexus-l003p). The restored row now carries the CHUNK keys only (below), so
    -- the document keys the reattach plan reads (catalog_doc_id/doc_id, chunk_index, content_hash, the span keys) exist
    -- only on the quarantine copy, and the move deletes it. The plan is therefore computed from the quarantine copy
    -- (p_from_quarantine true, as the dry run does) over the chashes the move will restore plus the ones already
    -- present, in the same classification the dry run makes; the manifest rows written after the move are the ones
    -- judged here. Every document the plan names is locked in tumbler order BEFORE the move, and the plan is judged
    -- again under the locks, so what is written is what was judged under them; a lock that cannot be had rolls the
    -- whole call back with nothing moved, as before.
    SELECT jsonb_agg(jsonb_build_object('h', x.h, 'outcome', x.outcome) ORDER BY x.ord)
      INTO v_class
      FROM (
        SELECT r.h, r.ord,
               CASE
                   WHEN o.chash IS NOT NULL AND q.chash IS NOT NULL
                        AND (CASE WHEN o.embedding_384 IS NOT NULL THEN 384
                                  WHEN o.embedding_768 IS NOT NULL THEN 768
                                  WHEN o.embedding_1024 IS NOT NULL THEN 1024 END)
                            IS DISTINCT FROM
                            (CASE WHEN q.embedding_384 IS NOT NULL THEN 384
                                  WHEN q.embedding_768 IS NOT NULL THEN 768
                                  WHEN q.embedding_1024 IS NOT NULL THEN 1024 END) THEN 'dim_conflict'
                   WHEN o.chash IS NOT NULL THEN 'present'
                   WHEN q.chash IS NOT NULL THEN 'would_restore'
                   ELSE 'missing'
               END AS outcome
          FROM unnest(v_requested) WITH ORDINALITY AS r(h, ord)
          LEFT JOIN nexus.chunks o
            ON o.tenant_id = p_tenant_id AND (o.collection_id = v_origin_id) AND o.chash = decode(r.h, 'hex')
          LEFT JOIN nexus.chunks q
            ON q.tenant_id = p_tenant_id AND (q.collection_id = v_quar_id) AND q.chash = decode(r.h, 'hex')
           AND CASE WHEN v_latched THEN q.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(q.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
      ) x;
    v_cand := ARRAY(SELECT t.j->>'h' FROM jsonb_array_elements(v_class) AS t(j)
                     WHERE t.j->>'outcome' IN ('would_restore', 'present'));
    IF cardinality(v_cand) > 0 THEN
        v_plan := nexus.quarantine_reattach_plan(p_tenant_id, p_origin_collection, p_quarantine_collection, v_cand, true);
        IF p_reattach THEN
            -- The per-document index-run lock manifest writers take, in tumbler order so two restores cannot
            -- deadlock, then the plan again under it.
            FOR v_doc IN
                SELECT DISTINCT pl.doc
                  FROM jsonb_to_recordset(v_plan) AS pl(chash text, verdict text, doc text)
                 WHERE pl.doc IS NOT NULL
                 ORDER BY pl.doc
            LOOP
                PERFORM pg_advisory_xact_lock(hashtext('indexrun:' || p_tenant_id || ':' || v_doc));
            END LOOP;
            v_plan := nexus.quarantine_reattach_plan(p_tenant_id, p_origin_collection, p_quarantine_collection, v_cand, true);
        END IF;
        -- A RIVAL IS KEPT IN QUARANTINE (nexus-l003p). The refusal to attach one of two versions of a document position
        -- needs the other version to name that position, and a restored row no longer does (it holds the CHUNK keys
        -- only). Moving a chunk the plan refuses as rival would therefore end the refusal: the next call, page or retry
        -- would see no rival and attach the other version alone, which is a guess. A chunk the plan judged rival stays
        -- in quarantine with its keys, whatever p_reattach says, so both versions keep refusing each other in every order.
        v_kept := ARRAY(
            SELECT t.j->>'h'
              FROM jsonb_array_elements(v_class) AS t(j)
              JOIN jsonb_to_recordset(v_plan) AS pl(chash text, verdict text, why text) ON pl.chash = t.j->>'h'
             WHERE t.j->>'outcome' = 'would_restore' AND pl.verdict = 'superseded' AND pl.why IN ('rival', 'indexing', 'failed'));
        -- The chunks whose owner the plan found through the quarantine copy's own forward key. Restored with reattach
        -- off, their keys are gone and a later call cannot reattach them: the verdict row says so (owner_link_dropped).
        v_fwd := ARRAY(
            SELECT pl.chash
              FROM jsonb_to_recordset(v_plan) AS pl(chash text, verdict text, doc text)
              JOIN nexus.chunks q
                ON q.tenant_id = p_tenant_id AND (q.collection_id = v_quar_id)
               AND q.chash = decode(pl.chash, 'hex')
             WHERE pl.verdict = 'attach' AND pl.doc IS NOT NULL
               AND pl.doc = NULLIF(COALESCE(NULLIF(q.metadata->>'catalog_doc_id', ''),
                                            NULLIF(q.metadata->>'doc_id', '')), ''));
    END IF;

    -- THE MOVE: one statement, vectors-024's reaper_quarantine_chunks in reverse. The DELETE's WHERE skips a chash
    -- the origin already has (it is not deleted, so it stays in quarantine); a chash kept as a rival is not in req at
    -- all; the INSERT takes last_written_at = now() (see the header) and the carried created_at; ON CONFLICT DO NOTHING
    -- is the single-statement race's backstop.
    WITH req AS (
        SELECT decode(r.h, 'hex') AS chash FROM unnest(v_requested) AS r(h) WHERE NOT (r.h = ANY (v_kept))
    ),
    del AS (
        DELETE FROM nexus.chunks q
         USING req
         WHERE q.tenant_id  = p_tenant_id
           AND (q.collection_id = v_quar_id)
           AND q.chash      = req.chash
           AND CASE WHEN v_latched THEN q.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(q.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
           AND NOT EXISTS (SELECT 1 FROM nexus.chunks o
                            WHERE o.tenant_id  = p_tenant_id
                              AND (o.collection_id = v_origin_id)
                              AND o.chash      = q.chash)
        RETURNING q.chash, q.chunk_text, q.embedding_384, q.embedding_768, q.embedding_1024,
                  q.metadata, q.created_at, q.embedding_model
    ),
    ins AS (
        -- RDR-225: the chunk's own embedding_model rides with the move (an origin registered under another
        -- model refuses it at the composite foreign key); the arbiter is the four-column primary key.
        INSERT INTO nexus.chunks (tenant_id, chash, chunk_text,
                                   embedding_384, embedding_768, embedding_1024,
                                   metadata, created_at, last_written_at, embedding_model, collection_id)
        SELECT p_tenant_id, d.chash, d.chunk_text,
               d.embedding_384, d.embedding_768, d.embedding_1024,
               -- nexus-l003p, RDR-236 Phase 3: the CHUNK keys of the key table (src/nexus/tables/chunk-metadata-keys.toml,
               -- class CHUNK), derived from the columns as vectors-050 does for the gc restores: the four quarantine keys
               -- are the physical row's and every other key is a document or position key whose home is the catalog.
               jsonb_build_object('chunk_text_hash', encode(d.chash, 'hex'), 'embedding_model', d.embedding_model),
               d.created_at, v_now, d.embedding_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)
          FROM del d
        -- target-less: absorbs the name key and the id twin alike (RDR-229 P3.5b, two unique keys until P4.1)
        ON CONFLICT DO NOTHING
        RETURNING chash
    )
    SELECT COALESCE(array_agg(encode(i.chash, 'hex') ORDER BY i.chash), '{}'::text[])
      INTO v_restored
      FROM ins i;

    -- Everything not restored is already in the origin (present, or dim_conflict when the quarantine copy is still
    -- there and holds a different width) or nowhere (missing).
    SELECT COALESCE(array_agg(c.h ORDER BY c.ord) FILTER (WHERE c.has_o AND NOT c.dim_differs), '{}'::text[]),
           COALESCE(array_agg(c.h ORDER BY c.ord) FILTER (WHERE c.has_o AND c.dim_differs), '{}'::text[]),
           COALESCE(array_agg(c.h ORDER BY c.ord) FILTER (WHERE NOT c.has_o), '{}'::text[])
      INTO v_present, v_dim_conflict, v_missing
      FROM (
        SELECT r.h, r.ord,
               o.chash IS NOT NULL AS has_o,
               (o.chash IS NOT NULL AND q.chash IS NOT NULL
                AND (CASE WHEN o.embedding_384 IS NOT NULL THEN 384
                          WHEN o.embedding_768 IS NOT NULL THEN 768
                          WHEN o.embedding_1024 IS NOT NULL THEN 1024 END)
                    IS DISTINCT FROM
                    (CASE WHEN q.embedding_384 IS NOT NULL THEN 384
                          WHEN q.embedding_768 IS NOT NULL THEN 768
                          WHEN q.embedding_1024 IS NOT NULL THEN 1024 END)) AS dim_differs
          FROM unnest(v_requested) WITH ORDINALITY AS r(h, ord)
          LEFT JOIN nexus.chunks o
            ON o.tenant_id = p_tenant_id AND (o.collection_id = v_origin_id) AND o.chash = decode(r.h, 'hex')
          LEFT JOIN nexus.chunks q
            ON q.tenant_id = p_tenant_id AND (q.collection_id = v_quar_id) AND q.chash = decode(r.h, 'hex')
           AND CASE WHEN v_latched THEN q.metadata->'origin_collection_id' = to_jsonb(v_origin_id)
            ELSE COALESCE(q.metadata->>'origin_collection', p_origin_collection) = p_origin_collection END
         WHERE NOT (r.h = ANY (v_restored)) AND NOT (r.h = ANY (v_kept))
      ) c;

    -- REATTACH. The plan was judged before the move (above), from the quarantine copy. The chunks to write are the ones
    -- it judged attach that are now in the origin: the ones this call restored and the ones that were already there
    -- (not a width conflict, and not a chash the move lost to a client write of a different width).
    v_attachable := v_restored || v_present;
    IF p_reattach AND cardinality(v_attachable) > 0 THEN
        WITH ins AS (
            -- RDR-225: the manifest row carries the origin collection's embedding_model, the model its
            -- chunk rows carry (one model per collection), so the four-column chunk foreign key holds.
            INSERT INTO nexus.catalog_document_chunks
                (tenant_id, doc_id, position, chash, chunk_index, line_start, line_end, char_start, char_end,
                 embedding_model, collection_id)
            SELECT p_tenant_id, pl.doc, pl.pos, decode(pl.chash, 'hex'), pl.pos, pl.ls, pl.le, pl.cs, pl.ce,
                   (SELECT oc.embedding_model FROM nexus.catalog_collections oc
                     WHERE oc.tenant_id = p_tenant_id AND oc.name = p_origin_collection),
                   (SELECT oc.collection_id FROM nexus.catalog_collections oc
                     WHERE oc.tenant_id = p_tenant_id AND oc.name = p_origin_collection)
              FROM jsonb_to_recordset(v_plan)
                   AS pl(chash text, verdict text, doc text, pos integer, ls integer, le integer,
                         cs integer, ce integer)
             WHERE pl.verdict = 'attach' AND pl.chash = ANY (v_attachable)
            ON CONFLICT (tenant_id, doc_id, position) DO NOTHING
            RETURNING chash
        )
        SELECT COALESCE(array_agg(encode(i.chash, 'hex') ORDER BY i.chash), '{}'::text[])
          INTO v_attached
          FROM ins i;
    END IF;

    -- What reattach left alone, by reason; a chunk the plan would have attached but whose insert lost a race
    -- (cannot happen under the gate and the document lock, but the report must not claim it) reads superseded.
    SELECT COALESCE(array_agg(pl.chash ORDER BY pl.chash) FILTER
                        (WHERE pl.verdict = 'superseded' OR (pl.verdict = 'attach' AND p_reattach
                                                              AND NOT (pl.chash = ANY (v_attached)))),
                    '{}'::text[]),
           COALESCE(array_agg(pl.chash ORDER BY pl.chash) FILTER (WHERE pl.verdict = 'no_live_owner'), '{}'::text[]),
           COALESCE(array_agg(pl.chash ORDER BY pl.chash) FILTER (WHERE pl.verdict = 'no_position'), '{}'::text[])
      INTO v_superseded, v_no_owner, v_no_position
      FROM jsonb_to_recordset(v_plan) AS pl(chash text, verdict text);

    -- Restored chunks with no own-collection manifest row AFTER the attach: hidden, and reapable again at
    -- v_now + the default grace.
    SELECT COALESCE(array_agg(r.h ORDER BY r.h), '{}'::text[])
      INTO v_no_manifest
      FROM unnest(v_restored) AS r(h)
     WHERE NOT EXISTS (SELECT 1 FROM nexus.catalog_document_chunks m
                        WHERE m.tenant_id  = p_tenant_id
                          AND (m.collection_id = v_origin_id)
                          AND m.chash      = decode(r.h, 'hex'));

    -- nexus-l003p: the owner links a bytes-only restore dropped, with the owner and position each named, so the audit row
    -- says what the strip cost (the verdict rows say it to the caller, and only for this call).
    IF NOT p_reattach THEN
        v_dropped := COALESCE((SELECT jsonb_agg(jsonb_build_object('chash', pl.chash, 'owner', pl.doc, 'position', pl.pos)
                                                 ORDER BY pl.chash)
                                  FROM jsonb_to_recordset(v_plan) AS pl(chash text, verdict text, doc text, pos integer)
                                 WHERE pl.verdict = 'attach' AND pl.chash = ANY (v_restored) AND pl.chash = ANY (v_fwd)),
                              '[]'::jsonb);
    END IF;

    v_actor := COALESCE(NULLIF(left(btrim(p_actor), 256), ''), 'operator');
    v_audit_chashes := ARRAY(SELECT x FROM unnest(v_restored || v_attached) AS x GROUP BY x ORDER BY x);

    IF cardinality(v_audit_chashes) > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
        VALUES (
            p_tenant_id, 'quarantine_restore', p_origin_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), v_actor, false,
            cardinality(v_audit_chashes), to_jsonb(v_audit_chashes),
            jsonb_build_object(
                'quarantine_collection', p_quarantine_collection,
                'source_audit_id', p_source_audit_id,
                'requested', cardinality(v_requested),
                'restored', cardinality(v_restored),
                'present', cardinality(v_present),
                'dim_conflict', cardinality(v_dim_conflict),
                'missing', cardinality(v_missing),
                'present_chashes', to_jsonb(v_present),
                'dim_conflict_chashes', to_jsonb(v_dim_conflict),
                'missing_chashes', to_jsonb(v_missing),
                'no_manifest', cardinality(v_no_manifest),
                'reattach', p_reattach,
                'attached', cardinality(v_attached),
                'attached_chashes', to_jsonb(v_attached),
                'superseded', cardinality(v_superseded),
                'superseded_chashes', to_jsonb(v_superseded),
                'no_live_owner', cardinality(v_no_owner),
                'no_live_owner_chashes', to_jsonb(v_no_owner),
                'no_position', cardinality(v_no_position),
                'no_position_chashes', to_jsonb(v_no_position),
                'kept', cardinality(v_kept),
                'kept_chashes', to_jsonb(v_kept),
                'owner_link_dropped', jsonb_array_length(v_dropped),
                'owner_link_dropped_chashes', v_dropped,
                'reapable_again_after',
                    to_char((v_now + v_default_grace) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')))
        RETURNING id INTO v_audit_id;
    END IF;

    RETURN QUERY
    SELECT r.h,
           CASE WHEN r.h = ANY (v_restored)      THEN 'restored'
                WHEN r.h = ANY (v_kept)          THEN 'kept'
                WHEN r.h = ANY (v_dim_conflict)  THEN 'dim_conflict'
                WHEN r.h = ANY (v_present)       THEN 'present'
                ELSE 'missing' END,
           CASE WHEN r.h = ANY (v_audit_chashes) THEN v_audit_id END,
           CASE WHEN r.h = ANY (v_restored) THEN r.h = ANY (v_no_manifest) END,
           CASE WHEN r.h = ANY (v_no_manifest) THEN v_now + v_default_grace END,
           CASE WHEN pl.verdict = 'attach' AND p_reattach AND NOT (r.h = ANY (v_attached)) THEN 'superseded'
                ELSE pl.verdict END,
           (r.h = ANY (v_attached)),
           pl.doc, pl.title, pl.pos, pl.chunk_title,
           CASE WHEN pl.verdict = 'attach' AND p_reattach AND NOT (r.h = ANY (v_attached)) THEN 'race'
                -- nexus-l003p: restored bytes-only, the chunk's forward owner link was on the quarantine copy and is gone.
                WHEN pl.verdict = 'attach' AND NOT p_reattach AND r.h = ANY (v_restored) AND r.h = ANY (v_fwd)
                     THEN 'owner_link_dropped'
                ELSE pl.why END,
           oc.n_rows, oc.n_chunks
      FROM unnest(v_requested) WITH ORDINALITY AS r(h, ord)
      LEFT JOIN jsonb_to_recordset(v_plan)
                AS pl(chash text, verdict text, why text, doc text, title text, pos integer, chunk_title text)
        ON pl.chash = r.h
      LEFT JOIN LATERAL (
            SELECT (SELECT count(*) FROM nexus.catalog_document_chunks m
                     WHERE m.tenant_id = p_tenant_id AND m.doc_id = pl.doc
                       AND (m.collection_id = v_origin_id))::integer AS n_rows,
                   (SELECT d.chunk_count FROM nexus.catalog_documents d
                     WHERE d.tenant_id = p_tenant_id AND d.tumbler = pl.doc) AS n_chunks) oc
        ON pl.doc IS NOT NULL
     ORDER BY r.ord;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.reaper_expire_client_quarantine(p_tenant_id text, p_quarantine_collection text, p_origin_collection text, p_cutoff text, p_row_limit integer)
 RETURNS TABLE(expired bigint, protected_count bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-086): read once, at the top of the call, as vectors-083-5 reads it; from gate 3 a row with no
    -- origin_collection_id key is never deleted (it leaks), and a row's own origin id protects it whatever label the caller passed
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    -- RDR-229 P3.7 (vectors-083): true when the origin label is not a live registered knowledge collection; the call then expires marker rows only
    v_marker boolean;
    v_chashes    bytea[];
    v_protected  bigint;
    v_deleted    bytea[];
    v_expired    bigint;
    v_now        text;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    v_marker := NOT EXISTS (SELECT 1 FROM nexus.catalog_collections o
                             WHERE o.tenant_id       = p_tenant_id
                               AND o.collection_id   = v_origin_id
                               AND o.content_type    = 'knowledge'
                               AND o.lifecycle_state = 'live');
    IF COALESCE(p_row_limit, 0) <= 0 THEN
        RAISE EXCEPTION
            'reaper_expire_client_quarantine: p_row_limit must be positive, got %', p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- The cutoff is compared with the rows' text stamps, so it must be the same fixed-width UTC shape: any other
    -- shape could sort before a stamp by accident (an offset, fractional seconds), and the caller's own bug must
    -- not become a mass delete.
    IF p_cutoff IS NULL
       OR p_cutoff !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$' THEN
        RAISE EXCEPTION
            'reaper_expire_client_quarantine: p_cutoff must be yyyy-MM-ddTHH:mm:ssZ, got %', p_cutoff
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- nexus-alsq3: the client's own retention, stamped on the row at move time as an absolute instant
    -- (quarantine_expires_at, the same fixed-width UTC shape). A row expires at the LATER of the engine's
    -- retention (the cutoff above) and the stamp: both must have passed. A row with no stamp (moved before the
    -- stamp existed, or by a client that does not send one) keeps the engine's retention alone. A stamp that is
    -- present but not that shape is no stamp: the row is judged by the engine's retention alone, so a hand-written
    -- bad value can never hold a row past the engine's default (quarantine-* collections are bypass collections, a
    -- client can write any metadata there). It cannot expire a row earlier than p_cutoff either. 'Now' is the database's transaction time, so the stamp and the clock that
    -- judges it are one clock.
    v_now := to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"');

    -- The scope, here and not only in the Java caller, every part a registry row of this tenant: the sibling is a
    -- registered quarantine knowledge collection, the origin a registered live knowledge collection (restore,
    -- vectors-025, requires a live origin too). The row's lifecycle_state is the fact; the sibling's name is not read
    -- (RDR-229 P2.6: a prefix test here refused a quarantine row under any other label, and trusted a prefixed label
    -- over a row that says live). Code, docs and rdr quarantine belongs to the client's own sweep and
    -- its NX_GC_QUARANTINE_DAYS.
    IF NOT COALESCE(
            EXISTS (SELECT 1 FROM nexus.catalog_collections q
                         WHERE q.tenant_id       = p_tenant_id
                           AND q.collection_id   = v_quar_id
                           AND q.content_type    = 'knowledge'
                           AND q.lifecycle_state = 'quarantine'),
            false) THEN
        RETURN QUERY SELECT 0::bigint, 0::bigint;
        RETURN;
    END IF;

    PERFORM set_config('lock_timeout', '2000', true);

    -- Past the cutoff, client-moved rows (the reaper does not own them) of this origin that a manifest row of the
    -- origin still names: never deleted, counted so the caller can label them.
    SELECT count(*)
      INTO v_protected
      FROM nexus.chunks c
     WHERE c.tenant_id  = p_tenant_id
       AND (c.collection_id = v_quar_id)
       AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
       AND c.metadata->>'origin_collection' = p_origin_collection
       AND (NOT v_latched OR c.metadata->'origin_collection_id' IS NOT NULL)
       AND (NOT v_marker OR jsonb_typeof(c.metadata->'origin_collection_id') = 'null')
       AND c.metadata->>'quarantined_at' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
       AND c.metadata->>'quarantined_at' <= p_cutoff
       AND (c.metadata->>'quarantine_expires_at' IS NULL
            OR c.metadata->>'quarantine_expires_at' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
            OR c.metadata->>'quarantine_expires_at' <= v_now)
       AND EXISTS (
             SELECT 1 FROM nexus.catalog_document_chunks m
              WHERE m.tenant_id  = c.tenant_id
                AND (m.collection_id = v_origin_id)
                AND m.chash      = c.chash);

    SELECT COALESCE(array_agg(s.chash ORDER BY s.chash), '{}'::bytea[])
      INTO v_chashes
      FROM (
        SELECT c.chash
          FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
           AND c.metadata->>'origin_collection' = p_origin_collection
           AND (NOT v_latched OR c.metadata->'origin_collection_id' IS NOT NULL)
       AND (NOT v_marker OR jsonb_typeof(c.metadata->'origin_collection_id') = 'null')
           AND c.metadata->>'quarantined_at' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
           AND c.metadata->>'quarantined_at' <= p_cutoff
           AND (c.metadata->>'quarantine_expires_at' IS NULL
                OR c.metadata->>'quarantine_expires_at' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
                OR c.metadata->>'quarantine_expires_at' <= v_now)
           AND NOT EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash)
         ORDER BY c.chash
         LIMIT p_row_limit) s;

    IF COALESCE(array_length(v_chashes, 1), 0) = 0 THEN
        RETURN QUERY SELECT 0::bigint, v_protected;
        RETURN;
    END IF;

    -- The delete re-checks every condition, so a chunk a writer re-referenced, the reaper re-moved (a fresh tag)
    -- or the client's own expiry already took since the read above survives or is absent, and the count returned
    -- is what this statement really deleted.
    WITH del AS (
        DELETE FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND c.chash      = ANY(v_chashes)
           AND nexus.reaper_owns_quarantined_row(c.metadata) IS NOT TRUE
           AND c.metadata->>'origin_collection' = p_origin_collection
           AND (NOT v_latched OR c.metadata->'origin_collection_id' IS NOT NULL)
       AND (NOT v_marker OR jsonb_typeof(c.metadata->'origin_collection_id') = 'null')
           AND c.metadata->>'quarantined_at' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
           AND c.metadata->>'quarantined_at' <= p_cutoff
           AND (c.metadata->>'quarantine_expires_at' IS NULL
                OR c.metadata->>'quarantine_expires_at' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
                OR c.metadata->>'quarantine_expires_at' <= v_now)
           AND NOT EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash)
        RETURNING c.chash
    )
    SELECT COALESCE(array_agg(d.chash ORDER BY d.chash), '{}'::bytea[]) INTO v_deleted FROM del d;

    v_expired := COALESCE(array_length(v_deleted, 1), 0);

    IF v_expired > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
        VALUES (
            p_tenant_id, 'reaper_expire_client_quarantine', p_quarantine_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine-reaper', false,
            v_expired,
            COALESCE(
                (SELECT jsonb_agg(encode(x, 'hex'))
                   FROM unnest(v_deleted[1:LEAST(v_expired, 5000)]) x),
                '[]'::jsonb),
            jsonb_build_object('origin_collection', p_origin_collection, 'cutoff', p_cutoff,
                               'protected', v_protected, 'row_limit', p_row_limit,
                               'population', 'client_moved')
                || CASE WHEN v_expired > 5000
                        THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                        ELSE '{}'::jsonb END);
    END IF;

    RETURN QUERY SELECT v_expired, v_protected;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.reaper_expire_quarantine(p_tenant_id text, p_quarantine_collection text, p_origin_collection text, p_cutoff text, p_row_limit integer)
 RETURNS TABLE(expired bigint, protected_count bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_origin_id bigint;
    v_quar_id bigint;
    -- RDR-229 P3.7 (vectors-086): read once, at the top of the call, as vectors-083-5 reads it; from gate 3 a row with no
    -- origin_collection_id key is never deleted (it leaks), and a row's own origin id protects it whatever label the caller passed
    v_latched boolean := EXISTS (SELECT 1 FROM nexus.rdr229_gate_latch WHERE gate = 'gate3');
    v_chashes    bytea[];
    v_protected  bigint;
    v_deleted    bytea[];
    v_expired    bigint;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_origin_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1;
    IF COALESCE(p_row_limit, 0) <= 0 THEN
        RAISE EXCEPTION
            'reaper_expire_quarantine: p_row_limit must be positive, got %', p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    PERFORM set_config('lock_timeout', '2000', true);

    -- Past the cutoff, the engine's own rows (tagged by the move, tag still valid, from this origin) that a
    -- manifest row of the origin still names: never deleted, counted so the caller can label them.
    SELECT count(*)
      INTO v_protected
      FROM nexus.chunks c
     WHERE c.tenant_id  = p_tenant_id
       AND (c.collection_id = v_quar_id)
       AND nexus.reaper_owns_quarantined_row(c.metadata)
       AND c.metadata->>'origin_collection'     = p_origin_collection
       AND (NOT v_latched OR c.metadata->'origin_collection_id' IS NOT NULL)
       AND c.metadata->>'quarantined_at'       <= p_cutoff
       AND EXISTS (
             SELECT 1 FROM nexus.catalog_document_chunks m
              WHERE m.tenant_id  = c.tenant_id
                AND (m.collection_id = v_origin_id)
                AND m.chash      = c.chash);

    SELECT COALESCE(array_agg(s.chash ORDER BY s.chash), '{}'::bytea[])
      INTO v_chashes
      FROM (
        SELECT c.chash
          FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND nexus.reaper_owns_quarantined_row(c.metadata)
           AND c.metadata->>'origin_collection'     = p_origin_collection
           AND (NOT v_latched OR c.metadata->'origin_collection_id' IS NOT NULL)
           AND c.metadata->>'quarantined_at'       <= p_cutoff
           AND NOT EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash)
         ORDER BY c.chash
         LIMIT p_row_limit) s;

    IF COALESCE(array_length(v_chashes, 1), 0) = 0 THEN
        RETURN QUERY SELECT 0::bigint, v_protected;
        RETURN;
    END IF;

    -- The delete re-checks every condition, so a chunk a writer re-referenced or re-moved since the read above
    -- survives, and the count returned is what this statement really deleted.
    WITH del AS (
        DELETE FROM nexus.chunks c
         WHERE c.tenant_id  = p_tenant_id
           AND (c.collection_id = v_quar_id)
           AND c.chash      = ANY(v_chashes)
           AND nexus.reaper_owns_quarantined_row(c.metadata)
           AND c.metadata->>'origin_collection'     = p_origin_collection
           AND (NOT v_latched OR c.metadata->'origin_collection_id' IS NOT NULL)
           AND c.metadata->>'quarantined_at'       <= p_cutoff
           AND NOT EXISTS (
                 SELECT 1 FROM nexus.catalog_document_chunks m
                  WHERE m.tenant_id  = c.tenant_id
                    AND (m.collection_id = v_origin_id)
                    AND m.chash      = c.chash)
        RETURNING c.chash
    )
    SELECT COALESCE(array_agg(d.chash ORDER BY d.chash), '{}'::bytea[]) INTO v_deleted FROM del d;

    v_expired := COALESCE(array_length(v_deleted, 1), 0);

    IF v_expired > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
        VALUES (
            p_tenant_id, 'reaper_expire_quarantine', p_quarantine_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine-reaper', false, v_expired,
            COALESCE(
                (SELECT jsonb_agg(encode(x, 'hex'))
                   FROM unnest(v_deleted[1:LEAST(v_expired, 5000)]) x),
                '[]'::jsonb),
            jsonb_build_object('origin_collection', p_origin_collection, 'cutoff', p_cutoff,
                               'protected', v_protected, 'row_limit', p_row_limit)
                || CASE WHEN v_expired > 5000
                        THEN jsonb_build_object('chashes_truncated', true, 'chashes_stored', 5000)
                        ELSE '{}'::jsonb END);
    END IF;

    RETURN QUERY SELECT v_expired, v_protected;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.reaper_quarantine_chunks(p_tenant_id text, p_collection text, p_quarantine_collection text, p_quarantined_at text, p_row_limit integer, p_grace interval, p_floor_fraction double precision, p_floor_min_chunks integer, p_dry_run boolean)
 RETURNS TABLE(moved bigint, reapable_count bigint, total_count bigint, refused boolean, remaining bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p35b_con text;  -- the constraint of a unique_violation, for the retry on the id twin
    v_origin_id bigint;
    v_quar_id bigint;
    v_moved                   bigint;
    v_chashes                 jsonb;
    v_reapable                bigint;
    v_total                   bigint;
    v_row_limit               int;
    v_collision_count         bigint;
    v_collision_sample        text[];
    v_origin_content_type     text;
    v_origin_owner_id         text;
    v_origin_embedding_model  text;
    v_origin_model_version    text;
    v_origin_dimension        int;
BEGIN
    SELECT cc.collection_id INTO v_origin_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection;
    SELECT cc.collection_id INTO v_quar_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection;
    IF COALESCE(p_row_limit, 0) <= 0 THEN
        RAISE EXCEPTION
            'reaper_quarantine_chunks: p_row_limit must be positive, got %', p_row_limit
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_floor_fraction IS NULL OR p_floor_fraction < 0 OR p_floor_fraction > 1
       OR p_floor_min_chunks IS NULL OR p_floor_min_chunks < 0 THEN
        RAISE EXCEPTION
            'reaper_quarantine_chunks: the floor must be a fraction in [0, 1] and a non-negative minimum, got % / %',
            p_floor_fraction, p_floor_min_chunks
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_row_limit := LEAST(p_row_limit, 5000);

    IF p_dry_run THEN
        SELECT count(*),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                     p_tenant_id, p_collection, c.chash, c.last_written_at, p_grace)))
          INTO v_total, v_reapable
          FROM nexus.chunks c
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id);
        RETURN QUERY SELECT 0::bigint, v_reapable, v_total, false, v_reapable;
        RETURN;
    END IF;

    PERFORM set_config('lock_timeout', '2000', true);
    PERFORM set_config('statement_timeout', '25000', true);
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('sweepgate:' || p_tenant_id || '/' || p_collection));
    EXCEPTION
        WHEN lock_not_available THEN
            RAISE EXCEPTION
                'reaper_quarantine_chunks: timed out acquiring the RDR-191 sweep gate for tenant=%, collection=% -- a manifest writer holds it; the reaper skips this collection until its next pass',
                p_tenant_id, p_collection
                USING ERRCODE = 'lock_not_available';
    END;

    -- Counted again UNDER the gate: the dry run's snapshot may be a pass old, and the floor must be judged
    -- on what is true while no manifest writer can move the ground.
    SELECT count(*),
           count(*) FILTER (WHERE EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, p_grace)))
      INTO v_total, v_reapable
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id);

    IF v_reapable = 0 THEN
        RETURN QUERY SELECT 0::bigint, 0::bigint, v_total, false, 0::bigint;
        RETURN;
    END IF;

    -- The floor on the move (see the header). Same shape as gc_expire_quarantine's: at least the minimum, and
    -- strictly more than the fraction.
    IF v_reapable >= p_floor_min_chunks AND v_reapable::float8 / v_total::float8 > p_floor_fraction THEN
        RETURN QUERY SELECT 0::bigint, v_reapable, v_total, true, v_reapable;
        RETURN;
    END IF;

    -- THE VICTIM SET, chosen once and ordered for deterministic progress.
    CREATE TEMP TABLE IF NOT EXISTS _x9_victim(chash bytea PRIMARY KEY) ON COMMIT DROP;
    DELETE FROM _x9_victim;
    INSERT INTO _x9_victim(chash)
    SELECT c.chash
      FROM nexus.chunks c
     WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
       AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                 p_tenant_id, p_collection, c.chash, c.last_written_at, p_grace))
     ORDER BY c.chash
     LIMIT v_row_limit;

    -- Cross-dim collision guard (vectors-004's N7 guard): the unified PK cannot hold two different-dim rows.
    SELECT count(*),
           COALESCE(array_agg(encode(x.chash, 'hex') ORDER BY x.chash), '{}'::text[])
      INTO v_collision_count, v_collision_sample
      FROM (
        SELECT c.chash,
               CASE WHEN c.embedding_384  IS NOT NULL THEN 384
                    WHEN c.embedding_768  IS NOT NULL THEN 768
                    WHEN c.embedding_1024 IS NOT NULL THEN 1024 END AS src_dim,
               CASE WHEN e.embedding_384  IS NOT NULL THEN 384
                    WHEN e.embedding_768  IS NOT NULL THEN 768
                    WHEN e.embedding_1024 IS NOT NULL THEN 1024 END AS existing_dim
          FROM nexus.chunks c
          JOIN _x9_victim v ON v.chash = c.chash
          JOIN nexus.chunks e
            ON e.tenant_id  = p_tenant_id
           AND (e.collection_id = v_quar_id)
           AND e.chash      = c.chash
         WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
      ) x
     WHERE x.src_dim IS DISTINCT FROM x.existing_dim;

    IF v_collision_count > 0 THEN
        RAISE EXCEPTION
            'reaper_quarantine_chunks: % cross-dim (tenant_id, collection, chash) collision(s) at quarantine target % for tenant=%, origin collection=%. Sample chashes: %. Refusing to overwrite.',
            v_collision_count, p_quarantine_collection, p_tenant_id, p_collection, v_collision_sample
            USING ERRCODE = 'unique_violation';
    END IF;

    -- The sibling's attributes come from the ORIGIN's registered row, never from a name (RDR-204,
    -- hygiene-005-1). An unregistered origin is a fail-loud precondition.
    SELECT content_type, owner_id, embedding_model, model_version, dimension
      INTO v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
           v_origin_model_version, v_origin_dimension
      FROM nexus.catalog_collections
     WHERE tenant_id = p_tenant_id AND name = p_collection;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'reaper_quarantine_chunks: origin collection % is not registered for tenant % -- attributes for the quarantine sibling are copied from the origin row, never parsed from a name; register the origin before quarantining chunks',
            p_collection, p_tenant_id;
    END IF;

    INSERT INTO nexus.catalog_collections AS cc0
        (tenant_id, name, content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    VALUES (
        p_tenant_id, p_quarantine_collection,
        v_origin_content_type, v_origin_owner_id, v_origin_embedding_model,
        v_origin_model_version, v_origin_dimension, 'quarantine'
    )
    ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS NULL DO UPDATE
      SET content_type    = EXCLUDED.content_type,
          owner_id        = EXCLUDED.owner_id,
          embedding_model = EXCLUDED.embedding_model,
          model_version   = EXCLUDED.model_version,
          dimension       = EXCLUDED.dimension
      WHERE cc0.lifecycle_state = 'quarantine'
         OR to_regclass('nexus.catalog_collections_live_tuple_uq') IS NULL
         OR NOT EXISTS (SELECT 1 FROM nexus.catalog_collections h
                         WHERE h.tenant_id       = cc0.tenant_id
                           AND h.collection_id  <> cc0.collection_id
                           AND h.superseded_by_id IS NULL
                           AND h.lifecycle_state <> 'quarantine'
                           AND h.content_type    = EXCLUDED.content_type
                           AND h.owner_id        = EXCLUDED.owner_id
                           AND h.embedding_model = EXCLUDED.embedding_model
                           AND h.model_version   = EXCLUDED.model_version);

    -- nexus-p2m1x.28 (linda 2026-11-25): the refresh above copies the ORIGIN's tuple onto a row that bears the sibling's name. For a quarantine row
    -- that is the designed heal and the row is outside catalog_collections_live_tuple_uq. A row of any other lifecycle that bears the name
    -- is inside the index, so, where the index is in force, the copy is skipped by the WHERE when another live row (the origin, as a rule) already holds that
    -- tuple, and the call refuses here by name: nothing moved, no second live holder, never a bare 23505. A non-quarantine row with no live twin of the tuple,
    -- and every row where the index does not exist yet (it waits for the re-own move), is refreshed as before.
    IF NOT FOUND THEN
        RAISE EXCEPTION
            'reaper_quarantine_chunks: the row named % is not a quarantine collection and another live collection already holds the tuple of origin % that the quarantine sibling would copy onto it; nothing moved (the live tuple index allows one live holder of a tuple)',
            p_quarantine_collection, p_collection
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    -- two unique keys on nexus.chunks until P4.1 (the name primary key and P3.3b's id twin on (tenant_id, collection_id, chash, embedding_model)): the ON CONFLICT
    -- arbiter absorbs a race on itself only, so a racing writer's row trips the twin as a plain 23505. Retry once when the
    -- 23505 is that twin (a unique index whose partition root is nexus.chunks, on the id key's columns); the retry sees the committed row on the arbiter. Any other 23505, or a second one, is raised (linda 2026-11-22).
    FOR v_p35b_try IN 1 .. 2 LOOP
        BEGIN
            -- The move: DELETE with the predicate in its own WHERE, copy through RETURNING, one statement. A chunk a
        -- client refreshed after the victim set was chosen fails the recheck, is not deleted, and is not copied.
        WITH del AS (
            DELETE FROM nexus.chunks c
             USING _x9_victim v
             WHERE c.tenant_id = p_tenant_id AND (c.collection_id = v_origin_id)
               AND c.chash = v.chash
               AND EXISTS (SELECT 1 FROM nexus.chunk_is_reapable(
                     p_tenant_id, p_collection, c.chash, c.last_written_at, p_grace))
            RETURNING c.chash, c.chunk_text, c.embedding_384, c.embedding_768, c.embedding_1024,
                      c.metadata, c.created_at, c.embedding_model
        ),
        copied AS (
            -- RDR-225: the moved row keeps its embedding_model (the quarantine sibling is registered under the
            -- origin's model above); the arbiter is the four-column primary key.
            INSERT INTO nexus.chunks (tenant_id, chash, chunk_text,
                                       embedding_384, embedding_768, embedding_1024,
                                       metadata, created_at, embedding_model, collection_id)
            SELECT p_tenant_id, d.chash, d.chunk_text,
                   d.embedding_384, d.embedding_768, d.embedding_1024,
                   COALESCE(d.metadata, '{}'::jsonb)
                     || jsonb_build_object('quarantined_at', p_quarantined_at,
                                            'origin_collection', p_collection,
                                            'quarantined_by', 'engine-reaper',
                                            'reaper_quarantined_at', p_quarantined_at)
                     || jsonb_strip_nulls(jsonb_build_object('origin_collection_id',
                     (SELECT oc.collection_id FROM nexus.catalog_collections oc
                       WHERE oc.tenant_id = p_tenant_id AND oc.name = p_collection))),
                   d.created_at, d.embedding_model, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_quarantine_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1)
              FROM del d
            ON CONFLICT (tenant_id, collection_id, chash, embedding_model) DO UPDATE
              SET chunk_text     = EXCLUDED.chunk_text,
                  embedding_384  = EXCLUDED.embedding_384,
                  embedding_768  = EXCLUDED.embedding_768,
                  embedding_1024 = EXCLUDED.embedding_1024,
                  metadata       = EXCLUDED.metadata,
                  created_at     = EXCLUDED.created_at,
                  collection_id  = EXCLUDED.collection_id
            RETURNING 1
        )
        SELECT count(*), COALESCE(jsonb_agg(encode(d.chash, 'hex')), '[]'::jsonb)
          INTO v_moved, v_chashes
          FROM del d;
            EXIT;
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS v_p35b_con = CONSTRAINT_NAME;
            IF v_p35b_try = 2 OR NOT EXISTS (
                    SELECT 1
                      FROM pg_catalog.pg_class ic
                      JOIN pg_catalog.pg_namespace ns ON ns.oid = ic.relnamespace
                      JOIN pg_catalog.pg_index ix ON ix.indexrelid = ic.oid
                     WHERE ns.nspname = 'nexus' AND ic.relname = v_p35b_con AND ix.indisunique
                       AND coalesce(pg_catalog.pg_partition_root(ix.indrelid), ix.indrelid) = 'nexus.chunks'::regclass
                       AND (SELECT pg_catalog.array_agg(a.attname::text ORDER BY a.attname)
                              FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = ix.indrelid AND a.attnum = ANY (ix.indkey))
                           = ARRAY['chash', 'collection_id', 'embedding_model', 'tenant_id']) THEN
                RAISE;
            END IF;
        END;
    END LOOP;

    IF v_moved > 0 THEN
        INSERT INTO nexus.gc_audit
            (tenant_id, operation, collection, collection_id, actor, dry_run, chash_count, chashes, details)
        VALUES (
            p_tenant_id, 'reaper_quarantine', p_collection, (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = p_tenant_id AND cc.name = p_collection ORDER BY (cc.superseded_by_id IS NULL) DESC, cc.collection_id DESC LIMIT 1), 'engine-reaper', false, v_moved, v_chashes,
            jsonb_build_object(
                'quarantine_collection', p_quarantine_collection,
                'row_limit', v_row_limit,
                'grace', COALESCE(p_grace::text, 'default'),
                'floor_fraction', p_floor_fraction,
                'floor_min_chunks', p_floor_min_chunks,
                'reapable_before', v_reapable,
                'total_before', v_total,
                'remaining_after', GREATEST(v_reapable - v_moved, 0)));
    END IF;

    RETURN QUERY SELECT v_moved, v_reapable, v_total, false, GREATEST(v_reapable - v_moved, 0);
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.stamp_chunks_on_manifest_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p35b_con text;  -- the constraint of a unique_violation, for the retry on the id twin
BEGIN
    -- Lock the chunk rows first, in key order: two writers that drop the last two owners of a shared
    -- chunk serialize here (the second blocks until the first commits, then reads its committed
    -- orphaned_at), and writers that share several chunks take their locks in the same order, so two
    -- of these triggers cannot deadlock on chunk rows. The key list is the same as the upsert's.
    PERFORM 1
       FROM nexus.chunks c
       JOIN (SELECT tenant_id, collection_id, chash, embedding_model
               FROM old_rows
              GROUP BY tenant_id, collection_id, chash, embedding_model) o
         ON o.tenant_id = c.tenant_id AND (o.collection_id = c.collection_id) AND o.chash = c.chash
        AND o.embedding_model = c.embedding_model
      ORDER BY c.tenant_id, c.collection_id, c.chash
        FOR NO KEY UPDATE OF c;

    -- two unique keys on nexus.chunk_orphaned_at once P3.4 builds its id twin (idx_chunk_orphaned_at_id_chash_uq): the ON
    -- CONFLICT arbiter absorbs a race on itself only, so a racing writer's row can trip the twin as a plain 23505. Retry once
    -- when the 23505 is that twin (a unique index on chunk_orphaned_at over the id key's columns); anything else is raised.
    FOR v_p35b_try IN 1 .. 2 LOOP
        BEGIN
            -- Record the orphaning of EVERY dropped key (nexus-z0o2p.29: no last_written_at filter). A chunk already recorded within the hour is
        -- skipped by the DO UPDATE's WHERE. Driven from the chunk rows, so a key with no chunk (the
        -- foreign key would refuse it) records nothing. A key the same transaction inserts again is cleared by
        -- the INSERT trigger.
        -- RDR-225: the orphaned-at row carries the chunk's embedding_model (the four-column chunk foreign key);
        -- its own primary key, and so this arbiter, stays (tenant_id, collection_id, chash).
        INSERT INTO nexus.chunk_orphaned_at AS q (tenant_id, collection_id, chash, orphaned_at, embedding_model)
        SELECT c.tenant_id, c.collection_id, c.chash, now(), c.embedding_model
          FROM nexus.chunks c
          JOIN (SELECT tenant_id, collection_id, chash, embedding_model
                   FROM old_rows
                  GROUP BY tenant_id, collection_id, chash, embedding_model) o
            ON o.tenant_id = c.tenant_id AND (o.collection_id = c.collection_id) AND o.chash = c.chash
           AND o.embedding_model = c.embedding_model
         ORDER BY c.tenant_id, c.collection_id, c.chash
        ON CONFLICT (tenant_id, collection_id, chash) DO UPDATE
           SET orphaned_at = EXCLUDED.orphaned_at
         WHERE q.orphaned_at < now() - interval '1 hour';
            EXIT;
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS v_p35b_con = CONSTRAINT_NAME;
            IF v_p35b_try = 2 OR NOT EXISTS (
                    SELECT 1
                      FROM pg_catalog.pg_class ic
                      JOIN pg_catalog.pg_namespace ns ON ns.oid = ic.relnamespace
                      JOIN pg_catalog.pg_index ix ON ix.indexrelid = ic.oid
                     WHERE ns.nspname = 'nexus' AND ic.relname = v_p35b_con AND ix.indisunique
                       AND coalesce(pg_catalog.pg_partition_root(ix.indrelid), ix.indrelid) = 'nexus.chunk_orphaned_at'::regclass
                       AND (SELECT pg_catalog.array_agg(a.attname::text ORDER BY a.attname)
                              FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = ix.indrelid AND a.attnum = ANY (ix.indkey))
                           = ARRAY['chash', 'collection_id', 'tenant_id']) THEN
                RAISE;
            END IF;
        END;
    END LOOP;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.stamp_chunks_on_manifest_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_p35b_con text;  -- the constraint of a unique_violation, for the retry on the id twin
BEGIN
    -- The keys the statement dropped are the old keys minus the new keys: a row that keeps its
    -- (tenant, collection_id, chash), whatever else changed, drops nothing; one that moves position and
    -- chash together drops the old chash. Same lock, same upsert, same guard as the DELETE trigger.
    PERFORM 1
       FROM nexus.chunks c
       JOIN (SELECT o0.tenant_id, o0.collection_id, o0.chash, o0.embedding_model
               FROM old_rows o0
              WHERE NOT EXISTS (SELECT 1 FROM new_rows n0
                                 WHERE n0.tenant_id = o0.tenant_id AND n0.chash = o0.chash
                                   AND n0.embedding_model = o0.embedding_model AND (n0.collection_id = o0.collection_id))
              GROUP BY o0.tenant_id, o0.collection_id, o0.chash, o0.embedding_model) o
         ON o.tenant_id = c.tenant_id AND (o.collection_id = c.collection_id) AND o.chash = c.chash
        AND o.embedding_model = c.embedding_model
      ORDER BY c.tenant_id, c.collection_id, c.chash
        FOR NO KEY UPDATE OF c;

    -- The record rows of every key this statement touches, the dropped keys (upserted below) and the added keys
    -- (deleted below), locked in ONE key-ordered pass before either, so two UPDATE statements that swap keys
    -- take their record rows in the same total order. The chunk rows come first, as in the DELETE trigger.
    PERFORM 1
       FROM nexus.chunk_orphaned_at q
       JOIN (SELECT o0.tenant_id, o0.collection_id, o0.chash
                   FROM old_rows o0
                  WHERE NOT EXISTS (SELECT 1 FROM new_rows n0
                                     WHERE n0.tenant_id = o0.tenant_id AND n0.chash = o0.chash AND (n0.collection_id = o0.collection_id))
                  GROUP BY o0.tenant_id, o0.collection_id, o0.chash
              UNION
              SELECT n1.tenant_id, n1.collection_id, n1.chash
                   FROM new_rows n1
                  WHERE NOT EXISTS (SELECT 1 FROM old_rows o1
                                     WHERE o1.tenant_id = n1.tenant_id AND o1.chash = n1.chash AND (o1.collection_id = n1.collection_id))
                  GROUP BY n1.tenant_id, n1.collection_id, n1.chash) k
         ON k.tenant_id = q.tenant_id AND (k.collection_id = q.collection_id) AND k.chash = q.chash
      ORDER BY q.tenant_id, q.collection_id, q.chash
        FOR UPDATE OF q;

    -- two unique keys on nexus.chunk_orphaned_at once P3.4 builds its id twin (idx_chunk_orphaned_at_id_chash_uq): the ON
    -- CONFLICT arbiter absorbs a race on itself only, so a racing writer's row can trip the twin as a plain 23505. Retry once
    -- when the 23505 is that twin (a unique index on chunk_orphaned_at over the id key's columns); anything else is raised.
    FOR v_p35b_try IN 1 .. 2 LOOP
        BEGIN
            -- RDR-225: carries the chunk's embedding_model; the arbiter stays the table's own three-column key.
        INSERT INTO nexus.chunk_orphaned_at AS q (tenant_id, collection_id, chash, orphaned_at, embedding_model)
        SELECT c.tenant_id, c.collection_id, c.chash, now(), c.embedding_model
          FROM nexus.chunks c
          JOIN (SELECT o0.tenant_id, o0.collection_id, o0.chash, o0.embedding_model
                   FROM old_rows o0
                  WHERE NOT EXISTS (SELECT 1 FROM new_rows n0
                                     WHERE n0.tenant_id = o0.tenant_id AND n0.chash = o0.chash
                                       AND n0.embedding_model = o0.embedding_model AND (n0.collection_id = o0.collection_id))
                  GROUP BY o0.tenant_id, o0.collection_id, o0.chash, o0.embedding_model) o
            ON o.tenant_id = c.tenant_id AND (o.collection_id = c.collection_id) AND o.chash = c.chash
           AND o.embedding_model = c.embedding_model
         ORDER BY c.tenant_id, c.collection_id, c.chash
        ON CONFLICT (tenant_id, collection_id, chash) DO UPDATE
           SET orphaned_at = EXCLUDED.orphaned_at
         WHERE q.orphaned_at < now() - interval '1 hour';
            EXIT;
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS v_p35b_con = CONSTRAINT_NAME;
            IF v_p35b_try = 2 OR NOT EXISTS (
                    SELECT 1
                      FROM pg_catalog.pg_class ic
                      JOIN pg_catalog.pg_namespace ns ON ns.oid = ic.relnamespace
                      JOIN pg_catalog.pg_index ix ON ix.indexrelid = ic.oid
                     WHERE ns.nspname = 'nexus' AND ic.relname = v_p35b_con AND ix.indisunique
                       AND coalesce(pg_catalog.pg_partition_root(ix.indrelid), ix.indrelid) = 'nexus.chunk_orphaned_at'::regclass
                       AND (SELECT pg_catalog.array_agg(a.attname::text ORDER BY a.attname)
                              FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = ix.indrelid AND a.attnum = ANY (ix.indkey))
                           = ARRAY['chash', 'collection_id', 'tenant_id']) THEN
                RAISE;
            END IF;
        END;
    END LOOP;

    -- A chunk this statement gave an owner (a key of new_rows not in old_rows) carries no record.
    DELETE FROM nexus.chunk_orphaned_at q
     USING (SELECT n1.tenant_id, n1.collection_id, n1.chash
                   FROM new_rows n1
                  WHERE NOT EXISTS (SELECT 1 FROM old_rows o1
                                     WHERE o1.tenant_id = n1.tenant_id AND o1.chash = n1.chash AND (o1.collection_id = n1.collection_id))
                  GROUP BY n1.tenant_id, n1.collection_id, n1.chash) n
     WHERE n.tenant_id = q.tenant_id AND (n.collection_id = q.collection_id) AND n.chash = q.chash;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.taxonomy_coverage_counts_1024(p_collection text)
 RETURNS TABLE(has_taxonomy boolean, chunks bigint, unassigned bigint)
 LANGUAGE sql
 STABLE
AS $function$
    WITH reg AS (
        -- RDR-229 P3.5b: the registry id of the label passed in, read once (label-kept registry read)
        SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection) AS id
    ),
    has_tax AS (
        SELECT EXISTS (
            SELECT 1 FROM nexus.taxonomy_centroids ct
             WHERE (ct.collection_id = (SELECT reg.id FROM reg))
               AND ct.embedding_1024 IS NOT NULL
        ) AS v
    ),
    keyed AS (
        -- the collection's chunks at this dimension
        SELECT c.tenant_id, c.chash, 1 AS is_chunk, 0 AS is_owned, 0 AS is_assigned
          FROM nexus.chunks c
         WHERE (c.collection_id = (SELECT reg.id FROM reg))
           AND c.embedding_1024 IS NOT NULL
           AND (SELECT v FROM has_tax)
        UNION ALL
        -- chunk_live_owners' predicate (vectors-018), read once for the collection: a manifest row whose document
        -- is not tombstoned
        SELECT m.tenant_id, m.chash, 0, 1, 0
          FROM nexus.catalog_document_chunks m
          JOIN nexus.catalog_documents d ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
         WHERE (m.collection_id = (SELECT reg.id FROM reg))
           AND d.deleted_at IS NULL
           AND (SELECT v FROM has_tax)
        UNION ALL
        -- an assignment to a topic of this collection (projection rows onto other collections' topics do not count)
        SELECT ta.tenant_id, ta.doc_id, 0, 0, 1
          FROM nexus.topic_assignments ta
          JOIN nexus.topics t ON t.tenant_id = ta.tenant_id AND t.id = ta.topic_id
         WHERE (t.collection_id = (SELECT reg.id FROM reg))
           AND (SELECT v FROM has_tax)
    ),
    per_chash AS (
        SELECT max(is_chunk) = 1 AS is_chunk, max(is_owned) = 1 AS is_owned, max(is_assigned) = 1 AS is_assigned
          FROM keyed
         GROUP BY tenant_id, chash
    )
    SELECT (SELECT v FROM has_tax),
           count(*) FILTER (WHERE is_chunk AND is_owned),
           count(*) FILTER (WHERE is_chunk AND is_owned AND NOT is_assigned)
      FROM per_chash
$function$;

CREATE OR REPLACE FUNCTION nexus.taxonomy_coverage_counts_384(p_collection text)
 RETURNS TABLE(has_taxonomy boolean, chunks bigint, unassigned bigint)
 LANGUAGE sql
 STABLE
AS $function$
    WITH reg AS (
        -- RDR-229 P3.5b: the registry id of the label passed in, read once (label-kept registry read)
        SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection) AS id
    ),
    has_tax AS (
        SELECT EXISTS (
            SELECT 1 FROM nexus.taxonomy_centroids ct
             WHERE (ct.collection_id = (SELECT reg.id FROM reg))
               AND ct.embedding_384 IS NOT NULL
        ) AS v
    ),
    keyed AS (
        -- the collection's chunks at this dimension
        SELECT c.tenant_id, c.chash, 1 AS is_chunk, 0 AS is_owned, 0 AS is_assigned
          FROM nexus.chunks c
         WHERE (c.collection_id = (SELECT reg.id FROM reg))
           AND c.embedding_384 IS NOT NULL
           AND (SELECT v FROM has_tax)
        UNION ALL
        -- chunk_live_owners' predicate (vectors-018), read once for the collection: a manifest row whose document
        -- is not tombstoned
        SELECT m.tenant_id, m.chash, 0, 1, 0
          FROM nexus.catalog_document_chunks m
          JOIN nexus.catalog_documents d ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
         WHERE (m.collection_id = (SELECT reg.id FROM reg))
           AND d.deleted_at IS NULL
           AND (SELECT v FROM has_tax)
        UNION ALL
        -- an assignment to a topic of this collection (projection rows onto other collections' topics do not count)
        SELECT ta.tenant_id, ta.doc_id, 0, 0, 1
          FROM nexus.topic_assignments ta
          JOIN nexus.topics t ON t.tenant_id = ta.tenant_id AND t.id = ta.topic_id
         WHERE (t.collection_id = (SELECT reg.id FROM reg))
           AND (SELECT v FROM has_tax)
    ),
    per_chash AS (
        SELECT max(is_chunk) = 1 AS is_chunk, max(is_owned) = 1 AS is_owned, max(is_assigned) = 1 AS is_assigned
          FROM keyed
         GROUP BY tenant_id, chash
    )
    SELECT (SELECT v FROM has_tax),
           count(*) FILTER (WHERE is_chunk AND is_owned),
           count(*) FILTER (WHERE is_chunk AND is_owned AND NOT is_assigned)
      FROM per_chash
$function$;

CREATE OR REPLACE FUNCTION nexus.taxonomy_coverage_counts_768(p_collection text)
 RETURNS TABLE(has_taxonomy boolean, chunks bigint, unassigned bigint)
 LANGUAGE sql
 STABLE
AS $function$
    WITH reg AS (
        -- RDR-229 P3.5b: the registry id of the label passed in, read once (label-kept registry read)
        SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection) AS id
    ),
    has_tax AS (
        SELECT EXISTS (
            SELECT 1 FROM nexus.taxonomy_centroids ct
             WHERE (ct.collection_id = (SELECT reg.id FROM reg))
               AND ct.embedding_768 IS NOT NULL
        ) AS v
    ),
    keyed AS (
        -- the collection's chunks at this dimension
        SELECT c.tenant_id, c.chash, 1 AS is_chunk, 0 AS is_owned, 0 AS is_assigned
          FROM nexus.chunks c
         WHERE (c.collection_id = (SELECT reg.id FROM reg))
           AND c.embedding_768 IS NOT NULL
           AND (SELECT v FROM has_tax)
        UNION ALL
        -- chunk_live_owners' predicate (vectors-018), read once for the collection: a manifest row whose document
        -- is not tombstoned
        SELECT m.tenant_id, m.chash, 0, 1, 0
          FROM nexus.catalog_document_chunks m
          JOIN nexus.catalog_documents d ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
         WHERE (m.collection_id = (SELECT reg.id FROM reg))
           AND d.deleted_at IS NULL
           AND (SELECT v FROM has_tax)
        UNION ALL
        -- an assignment to a topic of this collection (projection rows onto other collections' topics do not count)
        SELECT ta.tenant_id, ta.doc_id, 0, 0, 1
          FROM nexus.topic_assignments ta
          JOIN nexus.topics t ON t.tenant_id = ta.tenant_id AND t.id = ta.topic_id
         WHERE (t.collection_id = (SELECT reg.id FROM reg))
           AND (SELECT v FROM has_tax)
    ),
    per_chash AS (
        SELECT max(is_chunk) = 1 AS is_chunk, max(is_owned) = 1 AS is_owned, max(is_assigned) = 1 AS is_assigned
          FROM keyed
         GROUP BY tenant_id, chash
    )
    SELECT (SELECT v FROM has_tax),
           count(*) FILTER (WHERE is_chunk AND is_owned),
           count(*) FILTER (WHERE is_chunk AND is_owned AND NOT is_assigned)
      FROM per_chash
$function$;

CREATE OR REPLACE FUNCTION nexus.taxonomy_unassigned_chashes_1024(p_collection text, p_limit integer, p_after text)
 RETURNS TABLE(has_taxonomy boolean, chashes text[], next_after text)
 LANGUAGE sql
 STABLE
AS $function$
    WITH reg AS (
        -- RDR-229 P3.5b: the registry id of the label passed in, read once (label-kept registry read)
        SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection) AS id
    ),
    has_tax AS (
        SELECT EXISTS (
            SELECT 1 FROM nexus.taxonomy_centroids ct
             WHERE (ct.collection_id = (SELECT reg.id FROM reg))
               AND ct.embedding_1024 IS NOT NULL
        ) AS v
    ),
    unassigned AS (
        SELECT c.chash
          FROM nexus.chunks c
         WHERE (c.collection_id = (SELECT reg.id FROM reg))
           AND c.embedding_1024 IS NOT NULL
           AND (SELECT v FROM has_tax)
           AND (p_after IS NULL OR c.chash > decode(p_after, 'hex'))
           AND EXISTS (
               SELECT 1 FROM nexus.catalog_document_chunks mc
                WHERE (c.collection_id = mc.collection_id)
                  AND mc.chash = c.chash
           )
           AND NOT EXISTS (
               SELECT 1
                 FROM nexus.topic_assignments ta
                 JOIN nexus.topics t ON t.id = ta.topic_id
                WHERE ta.doc_id = c.chash
                  AND (t.collection_id = (SELECT reg.id FROM reg))
           )
         ORDER BY c.chash
         LIMIT p_limit
    ),
    agg AS (
        SELECT array_agg(encode(u.chash, 'hex') ORDER BY u.chash) AS hexes,
               count(*) AS n
          FROM unassigned u
    )
    SELECT (SELECT v FROM has_tax) AS has_taxonomy,
           COALESCE((SELECT hexes FROM agg), ARRAY[]::text[]) AS chashes,
           CASE WHEN (SELECT n FROM agg) >= p_limit
                THEN (SELECT hexes[array_length(hexes, 1)] FROM agg)
                ELSE NULL END AS next_after
$function$;

CREATE OR REPLACE FUNCTION nexus.taxonomy_unassigned_chashes_384(p_collection text, p_limit integer, p_after text)
 RETURNS TABLE(has_taxonomy boolean, chashes text[], next_after text)
 LANGUAGE sql
 STABLE
AS $function$
    WITH reg AS (
        -- RDR-229 P3.5b: the registry id of the label passed in, read once (label-kept registry read)
        SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection) AS id
    ),
    has_tax AS (
        SELECT EXISTS (
            SELECT 1 FROM nexus.taxonomy_centroids ct
             WHERE (ct.collection_id = (SELECT reg.id FROM reg))
               AND ct.embedding_384 IS NOT NULL
        ) AS v
    ),
    unassigned AS (
        SELECT c.chash
          FROM nexus.chunks c
         WHERE (c.collection_id = (SELECT reg.id FROM reg))
           AND c.embedding_384 IS NOT NULL
           AND (SELECT v FROM has_tax)
           AND (p_after IS NULL OR c.chash > decode(p_after, 'hex'))
           AND EXISTS (
               SELECT 1 FROM nexus.catalog_document_chunks mc
                WHERE (c.collection_id = mc.collection_id)
                  AND mc.chash = c.chash
           )
           AND NOT EXISTS (
               SELECT 1
                 FROM nexus.topic_assignments ta
                 JOIN nexus.topics t ON t.id = ta.topic_id
                WHERE ta.doc_id = c.chash
                  AND (t.collection_id = (SELECT reg.id FROM reg))
           )
         ORDER BY c.chash
         LIMIT p_limit
    ),
    agg AS (
        SELECT array_agg(encode(u.chash, 'hex') ORDER BY u.chash) AS hexes,
               count(*) AS n
          FROM unassigned u
    )
    SELECT (SELECT v FROM has_tax) AS has_taxonomy,
           COALESCE((SELECT hexes FROM agg), ARRAY[]::text[]) AS chashes,
           CASE WHEN (SELECT n FROM agg) >= p_limit
                THEN (SELECT hexes[array_length(hexes, 1)] FROM agg)
                ELSE NULL END AS next_after
$function$;

CREATE OR REPLACE FUNCTION nexus.taxonomy_unassigned_chashes_768(p_collection text, p_limit integer, p_after text)
 RETURNS TABLE(has_taxonomy boolean, chashes text[], next_after text)
 LANGUAGE sql
 STABLE
AS $function$
    WITH reg AS (
        -- RDR-229 P3.5b: the registry id of the label passed in, read once (label-kept registry read)
        SELECT (SELECT cc.collection_id FROM nexus.catalog_collections cc WHERE cc.tenant_id = current_setting('nexus.tenant', true) AND cc.name = p_collection) AS id
    ),
    has_tax AS (
        SELECT EXISTS (
            SELECT 1 FROM nexus.taxonomy_centroids ct
             WHERE (ct.collection_id = (SELECT reg.id FROM reg))
               AND ct.embedding_768 IS NOT NULL
        ) AS v
    ),
    unassigned AS (
        SELECT c.chash
          FROM nexus.chunks c
         WHERE (c.collection_id = (SELECT reg.id FROM reg))
           AND c.embedding_768 IS NOT NULL
           AND (SELECT v FROM has_tax)
           AND (p_after IS NULL OR c.chash > decode(p_after, 'hex'))
           AND EXISTS (
               SELECT 1 FROM nexus.catalog_document_chunks mc
                WHERE (c.collection_id = mc.collection_id)
                  AND mc.chash = c.chash
           )
           AND NOT EXISTS (
               SELECT 1
                 FROM nexus.topic_assignments ta
                 JOIN nexus.topics t ON t.id = ta.topic_id
                WHERE ta.doc_id = c.chash
                  AND (t.collection_id = (SELECT reg.id FROM reg))
           )
         ORDER BY c.chash
         LIMIT p_limit
    ),
    agg AS (
        SELECT array_agg(encode(u.chash, 'hex') ORDER BY u.chash) AS hexes,
               count(*) AS n
          FROM unassigned u
    )
    SELECT (SELECT v FROM has_tax) AS has_taxonomy,
           COALESCE((SELECT hexes FROM agg), ARRAY[]::text[]) AS chashes,
           CASE WHEN (SELECT n FROM agg) >= p_limit
                THEN (SELECT hexes[array_length(hexes, 1)] FROM agg)
                ELSE NULL END AS next_after
$function$;

CREATE OR REPLACE FUNCTION nexus.topics_doc_count_drift(p_tenant_id text)
 RETURNS TABLE(tenant_id text, topic_id bigint, label text, collection text, doc_count integer, actual_count bigint)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT t.tenant_id, t.id, t.label, (SELECT cc.name FROM nexus.catalog_collections cc WHERE cc.tenant_id = t.tenant_id AND cc.collection_id = t.collection_id), t.doc_count, COALESCE(a.cnt, 0)::bigint
      FROM nexus.topics t
      LEFT JOIN (
          SELECT tenant_id, topic_id, COUNT(*) AS cnt
            FROM nexus.topic_assignments
           GROUP BY tenant_id, topic_id
      ) a ON a.tenant_id = t.tenant_id AND a.topic_id = t.id
     WHERE (p_tenant_id IS NULL OR t.tenant_id = p_tenant_id)
       AND t.doc_count IS DISTINCT FROM COALESCE(a.cnt, 0)
     ORDER BY t.tenant_id, t.id
$function$;

CREATE OR REPLACE FUNCTION nexus.topics_doc_count_recount_del()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_tenant_ids  TEXT[];
    v_topic_ids   BIGINT[];
    v_i           INT;
    v_bad_tenants TEXT[];
BEGIN
    -- nexus-4a8pn taxonomy-017: POSTURE TRIPWIRE -- see
    -- topics_doc_count_recount_ins's identical guard / this changeset's own
    -- header for the full derivation. A DELETE-driven cascade under CORRECT
    -- posture (the GUC set to the tenant whose rows are actually being
    -- deleted) still passes this guard, and its UPDATE below legitimately
    -- matches zero rows for a topic whose last assignment was just removed
    -- -- the guard is on POSTURE, never on the UPDATE's row count. ROLE
    -- CHECK (2026-09-14 fix round): a superuser or BYPASSRLS role is EXEMPT
    -- -- see the INSERT-path function's identical comment above.
    SELECT array_agg(DISTINCT tenant_id ORDER BY tenant_id)
      INTO v_bad_tenants
      FROM old_rows
     WHERE tenant_id IS DISTINCT FROM current_setting('nexus.tenant', true)
       AND NOT EXISTS (
             SELECT 1 FROM pg_catalog.pg_roles
              WHERE rolname = current_user AND (rolsuper OR rolbypassrls)
           );
    IF v_bad_tenants IS NOT NULL THEN
        RAISE EXCEPTION
            'topics_doc_count_recount_del: nexus.tenant GUC (%) does not cover tenant_id(s) % '
            'present in this DELETE on topic_assignments -- under FORCE ROW LEVEL SECURITY on '
            'nexus.topics this trigger''s own UPDATE would be silently filtered to zero rows '
            'for those tenants, leaving doc_count stale (nexus-4a8pn case (f)). Remedy: set '
            'nexus.tenant for the writing session before this statement -- once per tenant if '
            'the batch spans more than one -- or call nexus.topics_recount_doc_count(...) '
            'afterwards to correct it explicitly.',
            COALESCE(current_setting('nexus.tenant', true), '<unset>'), v_bad_tenants;
    END IF;

    -- Materialize the distinct (tenant_id, topic_id) pairs FIRST, PRE-SORTED
    -- — same reasoning as the INSERT-path function above.
    SELECT array_agg(tenant_id ORDER BY tenant_id, topic_id),
           array_agg(topic_id  ORDER BY tenant_id, topic_id)
      INTO v_tenant_ids, v_topic_ids
      FROM (SELECT DISTINCT tenant_id, topic_id FROM old_rows) d;

    -- (1) CORRECTNESS: same single-row, join-free, PK-indexed lock loop as
    -- the INSERT-path function above (see its IMPLEMENTATION NOTE).
    FOR v_i IN 1 .. COALESCE(array_length(v_topic_ids, 1), 0) LOOP
        PERFORM 1 FROM nexus.topics
         WHERE tenant_id = v_tenant_ids[v_i] AND id = v_topic_ids[v_i]
           FOR NO KEY UPDATE;
    END LOOP;

    -- (2) PROBABILITY: single batched-aggregate recompute, LEFT JOINed so a
    -- topic whose LAST assignment was just deleted (zero remaining rows,
    -- absent from the aggregate's GROUP BY) still resets to 0 rather than
    -- being skipped.
    UPDATE nexus.topics t
       SET doc_count = COALESCE(c.cnt, 0)
      FROM (SELECT DISTINCT tenant_id, topic_id FROM old_rows) a
      LEFT JOIN (
          SELECT ta.tenant_id, ta.topic_id, COUNT(*) AS cnt
            FROM nexus.topic_assignments ta
            JOIN (SELECT DISTINCT tenant_id, topic_id FROM old_rows) a2
              ON a2.tenant_id = ta.tenant_id AND a2.topic_id = ta.topic_id
           GROUP BY ta.tenant_id, ta.topic_id
      ) c ON c.tenant_id = a.tenant_id AND c.topic_id = a.topic_id
     WHERE t.tenant_id = a.tenant_id AND t.id = a.topic_id;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.topics_doc_count_recount_ins()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
    v_tenant_ids  TEXT[];
    v_topic_ids   BIGINT[];
    v_i           INT;
    v_bad_tenants TEXT[];
BEGIN
    -- nexus-4a8pn taxonomy-017: POSTURE TRIPWIRE. See this changeset's own
    -- header for the full derivation (case (f), measured 2026-09-14 -- the
    -- cloud's confirmed over-count signature). Under FORCE ROW LEVEL
    -- SECURITY on nexus.topics, this function's own UPDATE below is
    -- filtered by the CALLING session's nexus.tenant GUC -- a caller whose
    -- GUC does not cover every tenant_id this INSERT just landed would
    -- leave doc_count silently stale. Refuse LOUD instead of recomputing
    -- wrong. IS DISTINCT FROM (not plain !=) is load-bearing: an entirely
    -- UNSET GUC makes current_setting(...,true) return NULL, and NULL =
    -- anything is never TRUE -- IS DISTINCT FROM correctly treats NULL as a
    -- comparable value, so an unset GUC flags every row as a mismatch too.
    -- ROLE CHECK (2026-09-14 fix round): a superuser or BYPASSRLS role is
    -- EXEMPT -- FORCE ROW LEVEL SECURITY never applies to either, so this
    -- UPDATE cannot be silently filtered for such a role regardless of the
    -- GUC, and the guard would protect nothing by firing there. Without
    -- this exemption every test fixture (and any real superuser-driven
    -- maintenance path) that seeds topic_assignments directly, with no GUC,
    -- was refused for a hazard that structurally could not apply to it.
    SELECT array_agg(DISTINCT tenant_id ORDER BY tenant_id)
      INTO v_bad_tenants
      FROM new_rows
     WHERE tenant_id IS DISTINCT FROM current_setting('nexus.tenant', true)
       AND NOT EXISTS (
             SELECT 1 FROM pg_catalog.pg_roles
              WHERE rolname = current_user AND (rolsuper OR rolbypassrls)
           );
    IF v_bad_tenants IS NOT NULL THEN
        RAISE EXCEPTION
            'topics_doc_count_recount_ins: nexus.tenant GUC (%) does not cover tenant_id(s) % '
            'present in this INSERT on topic_assignments -- under FORCE ROW LEVEL SECURITY on '
            'nexus.topics this trigger''s own UPDATE would be silently filtered to zero rows '
            'for those tenants, leaving doc_count stale (nexus-4a8pn case (f)). Remedy: set '
            'nexus.tenant for the writing session before this statement -- once per tenant if '
            'the batch spans more than one -- or call nexus.topics_recount_doc_count(...) '
            'afterwards to correct it explicitly.',
            COALESCE(current_setting('nexus.tenant', true), '<unset>'), v_bad_tenants;
    END IF;

    -- Materialize the distinct (tenant_id, topic_id) pairs FIRST, PRE-SORTED
    -- (ORDER BY inside array_agg itself — deterministic regardless of
    -- new_rows' own row order), in a statement carrying NO locking clause.
    SELECT array_agg(tenant_id ORDER BY tenant_id, topic_id),
           array_agg(topic_id  ORDER BY tenant_id, topic_id)
      INTO v_tenant_ids, v_topic_ids
      FROM (SELECT DISTINCT tenant_id, topic_id FROM new_rows) d;

    -- (1) CORRECTNESS: acquire every affected topics row lock up front, ONE
    -- ROW AT A TIME via a single-table, PK-indexed, join-free `FOR UPDATE`
    -- — see the IMPLEMENTATION NOTE above for why a JOIN-based `ORDER BY
    -- ... FOR UPDATE` does NOT reliably serialize this (PostgreSQL's
    -- LockRows node locks in JOIN order, not sorted order, once a join is
    -- involved). Iterating the PRE-SORTED arrays above one indexed
    -- single-row lock at a time is what actually guarantees every
    -- concurrent invocation acquires the shared topics in the same
    -- relative order.
    FOR v_i IN 1 .. COALESCE(array_length(v_topic_ids, 1), 0) LOOP
        PERFORM 1 FROM nexus.topics
         WHERE tenant_id = v_tenant_ids[v_i] AND id = v_topic_ids[v_i]
           FOR NO KEY UPDATE;
    END LOOP;

    -- (2) PROBABILITY: recompute doc_count for every affected topic via ONE
    -- batched GROUP BY aggregate (not a per-row correlated subquery
    -- re-evaluated once per topics row), narrowing the window the
    -- just-acquired locks above sit held while the scan work happens.
    UPDATE nexus.topics t
       SET doc_count = c.cnt
      FROM (
          SELECT ta.tenant_id, ta.topic_id, COUNT(*) AS cnt
            FROM nexus.topic_assignments ta
            JOIN (SELECT DISTINCT tenant_id, topic_id FROM new_rows) a
              ON a.tenant_id = ta.tenant_id AND a.topic_id = ta.topic_id
           GROUP BY ta.tenant_id, ta.topic_id
      ) c
     WHERE t.tenant_id = c.tenant_id AND t.id = c.topic_id;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION nexus.topics_recount_doc_count(p_tenant_id text, p_dry_run boolean DEFAULT false)
 RETURNS TABLE(tenant_id text, topic_id bigint, label text, collection text, doc_count integer, actual_count bigint)
 LANGUAGE plpgsql
AS $function$
DECLARE
    r           record;
    v_corrected integer := 0;
BEGIN
    FOR r IN SELECT * FROM nexus.topics_doc_count_drift(p_tenant_id)
    LOOP
        IF NOT p_dry_run THEN
            UPDATE nexus.topics t
               SET doc_count = r.actual_count
             WHERE t.tenant_id = r.tenant_id AND t.id = r.topic_id;
            v_corrected := v_corrected + 1;
            RAISE NOTICE 'topics_recount_doc_count: topic %.% doc_count corrected % -> %',
                r.tenant_id, r.topic_id, r.doc_count, r.actual_count;
        END IF;
        tenant_id     := r.tenant_id;
        topic_id      := r.topic_id;
        label         := r.label;
        collection    := r.collection;
        doc_count     := r.doc_count;
        actual_count  := r.actual_count;
        RETURN NEXT;
    END LOOP;
    IF NOT p_dry_run THEN
        RAISE NOTICE 'topics_recount_doc_count: % topic(s) corrected (tenant_id=%)',
            v_corrected, COALESCE(p_tenant_id, 'ALL');
    END IF;
END;
$function$;

-- ===== item 3: the two views without the name arm. `collection` is the registry label by id, collection_id is appended (a replaced view may
-- only append columns). WITH (security_invoker = true) is part of the statement: a CREATE OR REPLACE without it resets the option (RDR-154). =====
CREATE OR REPLACE VIEW nexus.live_chunks WITH (security_invoker = true) AS
SELECT c.tenant_id,
       r.name AS collection,
       c.chash,
       c.chunk_text,
       COALESCE(c.embedding_384, c.embedding_768, c.embedding_1024) AS embedding,
       c.chunk_tsv,
       c.metadata,
       c.created_at,
       CASE WHEN c.embedding_384 IS NOT NULL THEN 384
            WHEN c.embedding_768 IS NOT NULL THEN 768
            WHEN c.embedding_1024 IS NOT NULL THEN 1024
            ELSE NULL::integer END AS dim,
       c.collection_id
FROM nexus.chunks c
LEFT JOIN nexus.catalog_collections r ON r.tenant_id = c.tenant_id AND r.collection_id = c.collection_id
WHERE EXISTS (SELECT 1
              FROM nexus.catalog_document_chunks m
              JOIN nexus.catalog_documents d ON d.tenant_id = m.tenant_id AND d.tumbler = m.doc_id
              WHERE m.tenant_id = c.tenant_id AND m.chash = c.chash AND d.deleted_at IS NULL
                AND c.collection_id = m.collection_id);

CREATE OR REPLACE VIEW nexus.collection_vector_stats WITH (security_invoker = true) AS
SELECT tenant_id,
       collection,
       dim,
       count(DISTINCT chash) FILTER (WHERE live) AS chunk_count,
       max(created_at) FILTER (WHERE live) AS last_write,
       count(DISTINCT chash) AS stored_count,
       collection_id
FROM (SELECT c.tenant_id,
             r.name AS collection,
             c.collection_id,
             CASE WHEN c.embedding_384 IS NOT NULL THEN 384
                  WHEN c.embedding_768 IS NOT NULL THEN 768
                  WHEN c.embedding_1024 IS NOT NULL THEN 1024
                  ELSE NULL::integer END AS dim,
             c.chash,
             c.created_at,
             mi.chash IS NOT NULL AS live
      FROM nexus.chunks c
      LEFT JOIN nexus.catalog_collections r ON r.tenant_id = c.tenant_id AND r.collection_id = c.collection_id
      LEFT JOIN (nexus.catalog_document_chunks mi
                 JOIN nexus.catalog_documents di
                   ON di.tenant_id = mi.tenant_id AND di.tumbler = mi.doc_id AND di.deleted_at IS NULL)
             ON mi.tenant_id = c.tenant_id AND mi.collection_id = c.collection_id AND mi.chash = c.chash
      WHERE c.collection_id IS NOT NULL) s
GROUP BY tenant_id, collection_id, collection, dim;

-- ===== item 4: the chunk-family name foreign keys (RESTRICT: nothing may depend on them) =====
ALTER TABLE nexus.catalog_document_chunks DROP CONSTRAINT fk_catalog_chunks_chunk RESTRICT;
ALTER TABLE nexus.chunk_orphaned_at DROP CONSTRAINT chunk_orphaned_at_chunk_fk RESTRICT;
ALTER TABLE nexus.topic_assignments DROP CONSTRAINT topic_assignments_chunk_fk RESTRICT;

-- ===== item 5: the manifest's id key takes the name key's name and mode: purge_trash and CatalogRepository#deferManifestChunkFk reach it by name =====
ALTER TABLE nexus.catalog_document_chunks RENAME CONSTRAINT fk_catalog_chunks_chunk_id TO fk_catalog_chunks_chunk;
ALTER TABLE nexus.catalog_document_chunks ALTER CONSTRAINT fk_catalog_chunks_chunk DEFERRABLE INITIALLY IMMEDIATE;

-- ===== item 6: the name-fill triggers (vectors-079's three, and the W-B name-from-id four where they exist), then their functions =====
DROP TRIGGER IF EXISTS trg_catalog_document_chunks_name_from_chunk ON nexus.catalog_document_chunks;
DROP TRIGGER IF EXISTS trg_chunk_orphaned_at_name_from_chunk ON nexus.chunk_orphaned_at;
DROP TRIGGER IF EXISTS trg_topic_assignments_name_from_chunk ON nexus.topic_assignments;
DROP TRIGGER IF EXISTS trg_chunks_name_from_id ON nexus.chunks;
DROP TRIGGER IF EXISTS trg_catalog_document_chunks_name_from_id ON nexus.catalog_document_chunks;
DROP TRIGGER IF EXISTS trg_chunk_orphaned_at_name_from_id ON nexus.chunk_orphaned_at;
DROP TRIGGER IF EXISTS trg_topic_assignments_name_from_id ON nexus.topic_assignments;
DROP FUNCTION IF EXISTS nexus.catalog_document_chunks_name_from_chunk();
DROP FUNCTION IF EXISTS nexus.chunk_orphaned_at_name_from_chunk();
DROP FUNCTION IF EXISTS nexus.topic_assignments_name_from_chunk();
DROP FUNCTION IF EXISTS nexus.chunks_name_from_id();
DROP FUNCTION IF EXISTS nexus.catalog_document_chunks_name_from_id();
DROP FUNCTION IF EXISTS nexus.chunk_orphaned_at_name_from_id();
DROP FUNCTION IF EXISTS nexus.topic_assignments_name_from_id();

-- ===== item 7: the four name columns, RESTRICT. Each takes its indexes and name keys with it (chunks_pk, the name uniques, the pci_ name-predicate
-- indexes, which item 1 held to an id twin). =====
ALTER TABLE nexus.chunks DROP COLUMN collection RESTRICT;
ALTER TABLE nexus.catalog_document_chunks DROP COLUMN collection RESTRICT;
ALTER TABLE nexus.chunk_orphaned_at DROP COLUMN collection RESTRICT;
ALTER TABLE nexus.topic_assignments DROP COLUMN source_collection RESTRICT;

-- ===== items 8 and 9: the keys (Q1: chunks gets no primary key, its id UNIQUE chunks_cid_uq with the validated chunks_collection_id_not_null is the row key) =====
ALTER TABLE nexus.chunk_orphaned_at ADD CONSTRAINT idx_chunk_orphaned_at_id_chash_uq PRIMARY KEY USING INDEX idx_chunk_orphaned_at_id_chash_uq;
ALTER TABLE nexus.catalog_document_chunks ALTER COLUMN collection_id SET NOT NULL;

-- ===== item 10: post-conditions =====
DO $p41post$
DECLARE
    v_bad text;
BEGIN
    SELECT string_agg(k.tbl || '.' || k.col, ', ') INTO v_bad
      FROM (VALUES ('chunks', 'collection'), ('catalog_document_chunks', 'collection'), ('chunk_orphaned_at', 'collection'),
                   ('topic_assignments', 'source_collection')) AS k(tbl, col)
     WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                    WHERE a.attrelid = pg_catalog.format('nexus.%I', k.tbl)::pg_catalog.regclass AND a.attname = k.col AND NOT a.attisdropped);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop: name column(s) % remain', v_bad;
    END IF;
    SELECT string_agg(k.name, ', ' ORDER BY k.name) INTO v_bad
      FROM (VALUES ('catalog_document_chunks', 'fk_catalog_chunks_chunk'),
                   ('chunk_orphaned_at', 'chunk_orphaned_at_chunk_id_fk'),
                   ('topic_assignments', 'topic_assignments_chunk_id_fk')) AS k(tbl, name)
     WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                        WHERE c.conname = k.name AND c.contype = 'f' AND c.convalidated
                          AND c.conrelid = pg_catalog.format('nexus.%I', k.tbl)::pg_catalog.regclass);
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'rdr229 p41 drop: child id key(s) % missing or not validated', v_bad;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                    WHERE c.conname = 'fk_catalog_chunks_chunk' AND c.conrelid = 'nexus.catalog_document_chunks'::pg_catalog.regclass
                      AND c.condeferrable AND NOT c.condeferred) THEN
        RAISE EXCEPTION 'rdr229 p41 drop: the manifest key fk_catalog_chunks_chunk is not DEFERRABLE INITIALLY IMMEDIATE';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                    WHERE c.conname = 'chunks_collection_id_not_null' AND c.conrelid = 'nexus.chunks'::pg_catalog.regclass AND c.convalidated)
       OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                       WHERE c.conname = 'chunks_cid_uq' AND c.conrelid = 'nexus.chunks'::pg_catalog.regclass AND c.contype = 'u')
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c WHERE c.conrelid = 'nexus.chunks'::pg_catalog.regclass AND c.contype = 'p') THEN
        RAISE EXCEPTION 'rdr229 p41 drop: chunks must carry chunks_cid_uq and the validated chunks_collection_id_not_null and no primary key (Q1)';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c
                    WHERE c.conname = 'idx_chunk_orphaned_at_id_chash_uq' AND c.conrelid = 'nexus.chunk_orphaned_at'::pg_catalog.regclass
                      AND c.contype = 'p') THEN
        RAISE EXCEPTION 'rdr229 p41 drop: chunk_orphaned_at has no primary key on its id twin';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                    WHERE a.attrelid = 'nexus.catalog_document_chunks'::pg_catalog.regclass AND a.attname = 'collection_id' AND a.attnotnull) THEN
        RAISE EXCEPTION 'rdr229 p41 drop: catalog_document_chunks.collection_id is nullable';
    END IF;
END
$p41post$
