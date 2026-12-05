### Changed

- **`partition_ensure_leaf` and the per-leaf index pass accept a PRIMARY KEY as the id key of `nexus.chunks` and `nexus.taxonomy_centroids`, ahead of RDR-229 P4.1 (nexus-p2m1x.35, A2).** `vectors-089` widens the leaf helper's existence check from a UNIQUE constraint to either kind, and the pass reads the parent's key the same way, so a leaf made after a table's key becomes a primary key gets no second unique index. Nothing changes on a schema where the key is still a UNIQUE constraint.
