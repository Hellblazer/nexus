### Fixed

- **A PostgreSQL bundle recovery pair that could not be saved is saved by the next refresh, before a newer download is taken.** `nx upgrade` and `install-binary` now also find the archive when a later download has moved it aside in `service/pg-pending/`, and they keep the replaced bundle tree until the pair is saved. While a PostgreSQL major upgrade is not finalized, the pair is left as it is (nexus-c1r07, nexus-lyfv5).
- **`service/pg-previous/` only gets an archive that the replaced PostgreSQL bundle was made from.** An archive the old tree's marker does not name may belong to a bundle that never started, so the upgrade saves nothing there and says so (nexus-c1r07, nexus-lyfv5).
