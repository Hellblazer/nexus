### Added

- **A local `nx backup` writes a manifest beside the dump.** `<file>.manifest.json` records the dump's SHA-256, the
  time, the cluster's system identifier and PostgreSQL major, the engine version and every table's row count, taken
  in the same snapshot as the dump, and the command prints where it went. Keep the two files together.
  `nexus.backup.verify.verify_backup` restores such a dump into a throwaway cluster and checks it against the
  manifest. A backup now also needs the bundle's `psql`, and fails, leaving neither file, if the manifest cannot be
  made or one is already at the destination (nexus-3rc7t.38).
