UPDATE <driving_table> SET n = t.n + (('[1]'::public.vector)::text IS NOT NULL)::int WHERE <chunking_clause>
