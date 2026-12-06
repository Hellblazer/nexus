### Changed

- **Four more reads and writes stop naming a column RDR-229 P4.1 drops (P4.0 stage B).** The combined write's chunk and manifest upserts write the chunk's registry id and no collection name (the name is filled from the id while the column exists); the successor walk behind a retired collection's 409, the sensitive-document lists and the trash purge's registry read take the id alone once the install is id-only or latched. No wire answer changes.
