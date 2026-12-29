UPDATE <driving_table> SET n = t.n + (SELECT count(*)::int FROM pg_catalog.pg_sleep(8)) WHERE <chunking_clause>
