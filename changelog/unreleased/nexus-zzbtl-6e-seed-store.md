### Changed

- **The 6e upgrade rehearsal restores each start's seed from a shared baked store.**
  `scripts/upgrade_rehearsal_seed_store.py` keeps one baked entry per platform and
  start on chas; the parallel script fetches each host's entries into its seed cache
  before it dispatches, and a fetch that cannot finish leaves the start to seed in
  full. The seed cache is now keyed on `SEED_FORMAT` instead of the seeder files'
  hashes, so a seeder edit no longer misses every entry: the prepare row says "seeder
  changed since bake <date>", and a pin test reports the change in report mode.
  (nexus-zzbtl)
