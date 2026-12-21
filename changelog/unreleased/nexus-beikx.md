### Fixed

- **Wide local searches can keep a reranked page on a slow CPU.** When per-collection search caps both vector and lexical candidates, the local reranker uses the first batch to estimate how many candidates it can score within the shared deadline. It can score fewer candidates from each list, which may change the ranking. Remaining rows follow in input order. If the deadline still expires, the engine discards all scores and reports the fallback. The default search route and cloud reranking stay unchanged.
