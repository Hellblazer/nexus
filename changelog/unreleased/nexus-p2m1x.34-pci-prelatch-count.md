### Fixed

- **A store whose collection ids are not yet stamped builds its per-collection (`pci_`) indexes again.** The engine's index reconciler counts each collection's rows before it decides to build. A change in this release made that count look the collection up by id, and before the id-stamp moves finish no chunk carries an id, so every collection counted zero and no index was built (on a store without `pg_background`, never). The count reads the chunks' own collection name until gate 3 holds, as 0.1.207 did.
