DO $v$ BEGIN
IF to_regclass('nexus.p41_empty_store_ready') IS NULL THEN
  RAISE EXCEPTION 'stand-in for the P4.1 drop: a prerequisite is not built yet' USING ERRCODE = 'lock_not_available';
END IF;
CREATE TABLE nexus.p41_empty_store_done (id integer);
END $v$
