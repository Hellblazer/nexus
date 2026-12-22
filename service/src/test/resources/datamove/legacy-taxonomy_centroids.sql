/* nexus:table-wide-only */
SELECT 1
  FROM pg_catalog.pg_partition_tree('nexus.taxonomy_centroids'::pg_catalog.regclass) pt
 WHERE $1 IS NULL
   AND pt.isleaf
   AND NOT EXISTS (SELECT 1
                     FROM pg_catalog.pg_index i
                    WHERE i.indrelid = pt.relid
                      AND i.indisunique
                      AND i.indisvalid
                      AND i.indpred IS NULL
                      AND i.indnatts = 4
                      AND (SELECT pg_catalog.array_agg(a.attname::pg_catalog.text ORDER BY a.attname)
                             FROM pg_catalog.pg_attribute a
                            WHERE a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey))
                          = ARRAY['collection_id', 'embedding_model', 'tenant_id', 'topic_id'])
