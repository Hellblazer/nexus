### Changed

- **From engine-service-v1.0.5 the signed PostgreSQL bundle inventory also binds `dict_snowball`, beside `plpgsql`.** A worker that updates `nexus.chunks` recomputes its English text column and loads the stemmer. A qualification run has to measure both (nexus-qouqu.1.20).
- **engine-service-v1.0.5 is registered as a held engine candidate.** A tag build of it does not publish until its qualification record and release decision are reviewed (nexus-qouqu.1.20).
- **A bundle or a module probe that lacks a module is refused with the module's name** (nexus-qouqu.1.20).
