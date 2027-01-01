### Performance

- **A filtered search of one collection no longer walks the whole HNSW index under a rare or absent filter** (nexus-qouqu.1.30). The engine walks the index's first `hnsw.ef_search` candidates only; if they do not fill the page, a collection of at most `NX_SEARCH_FILTERED_EXACT_MAX_ROWS` rows (50,000) is ranked exact, and a larger one is walked again as before. A page the first pass fills is unchanged. Searches over several collections and per-collection arms are unchanged.
