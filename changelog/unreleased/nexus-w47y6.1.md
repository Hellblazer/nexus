### Changed

- **New per-collection HNSW (PCI) indexes are built at `ef_construction` 128, up from 64.** A bench of 192 builds found about 28% of m=16, ef_construction=64 builds produced a graph that missed near-orthogonal queries, and none of 48 at 128, for 5-12% more build time and the same bytes. The anchor's `build` field records the pair a new build was made at. Existing indexes are not rewritten, and a rollback of the red-canary remedy restores an index to the pair it was built at.
