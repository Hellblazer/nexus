### Changed

- Pin the PostgreSQL test images and verify PostgreSQL and pgvector sources before building Unix bundles. Isolate qualification code generation from ordinary builds. Default new local installations of engine 1.0.1 to PostgreSQL 19.0 with pgvector 1.0.0. Existing local PostgreSQL 17 clusters retain their matching binaries and recovery archive. (nexus-qouqu.1.3)
