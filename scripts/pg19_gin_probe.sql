-- Only in a disposable PG 19 relocation probe. No extension state survives.
BEGIN;
CREATE EXTENSION amcheck VERSION '1.5';
CREATE TEMP TABLE nx_gin_probe AS SELECT md5(i::text) AS value FROM generate_series(1, 5000) i;
CREATE INDEX nx_gin_probe_idx ON nx_gin_probe USING gin (value gin_trgm_ops);
SELECT 'gin_index_check passed' FROM gin_index_check('nx_gin_probe_idx'::regclass);
ROLLBACK;
