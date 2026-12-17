### Changed

- **The 6e upgrade rehearsal restores each start's seed from a shared baked store.**
  `scripts/upgrade_rehearsal_seed_store.py` keeps one baked entry per platform and
  start on chas (zstd, or gzip where the baking host has no zstd, as hellmini); `bake
  --from-version a,b,c` makes them, and the parallel script fetches each host's entries
  into its seed cache before it dispatches. A store entry whose SEED_FORMAT, Python or
  prepare command differs from the tree's is not relayed: the script lists it as
  `NEEDS BAKE: <start> <platform> (...)` in one block, and that start seeds in full.
  A fetch that cannot finish leaves the start to seed in full. A fetched entry counts as
  used, so the cache's 30-day eviction does not remove it. A full seed on the store host
  creates the store and publishes into an empty slot or over the same key; elsewhere
  its prepare row says why it did not publish.
- **The seed cache is keyed on `SEED_FORMAT` instead of the seeder files' hashes.** A
  seeder edit no longer misses every entry: the prepare row says "seeder changed since
  bake <date>; bump SEED_FORMAT and rebake if its output changed", a pass that carries
  that label does not clear 6e, and a pin test reports the edit (and a pin updated
  without a bump) in report mode. A miss caused by another key is worded as "no entry
  for this key", not as a rejected entry.
- **The release runs 6e in its parallel form.** The 8.10.2 serial run on hellmini was
  ended at lab-run's 7200 s grant cap with three cache-miss seeds having used 6050 s.
  The release skill's step 6e now names `tests/e2e/upgrade-rehearsal-parallel.sh` as the
  release's form, gives the miss and hit costs with their hosts, and a new Step 11e
  bakes each published version for both platforms.
