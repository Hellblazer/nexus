UPDATE <driving_table> SET n = t.n + (('[1]'::nexus.vector)::text IS NOT NULL)::int WHERE <chunking_clause>
