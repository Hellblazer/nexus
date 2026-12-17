### Changed

- **The 6e upgrade rehearsal's `install-prev` step no longer waits on PyPI for torch.**
  `bake` now also keeps the uv wheel cache of its cold install of the previous release as a
  second shared-store entry, `<version>-install-<hash>` (key: version, platform, Python),
  with a digest of its files, and the parallel script's fetch relays it into each run host's
  install root before dispatch and checks the digest after the unpack. The step seeds the
  throwaway HOME's own uv cache from the entry (hardlinks for the wheels, copies for the
  rest; the entry is never written) and runs the same `uv tool install --python 3.12
  conexus==X.Y.Z`, so the judged `package-upgrade` step finds the same warm cache it did
  before. uv still resolves against PyPI and fetches whatever the entry lacks, so the old
  client is the published one either way. A host with no entry, an entry baked by another uv
  minor version, a failed digest check, or a cached attempt that failed twice installs from
  PyPI as before; only a named cache defect removes an entry (and tombstones the store's
  copy so it is not relayed again). `--no-install-cache` installs from PyPI on purpose (a
  non-default setting, like `--no-seed-cache`). Each start's table gets an `install (setup)`
  row saying which way it went and how many MB uv still fetched. A start with no usable
  install cache in the store is listed as `INSTALL CACHES MISSING` with
  `bake --install-only --from-version <starts>`, which adds it without a seed. (nexus-zzbtl)
