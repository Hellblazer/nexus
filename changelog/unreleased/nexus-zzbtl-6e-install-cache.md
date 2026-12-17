### Changed

- **The 6e upgrade rehearsal's `install-prev` step no longer depends on PyPI download
  speed.** `bake` now also keeps the uv wheel cache of its cold install of the previous
  release as a second shared-store entry, `<version>-install-<hash>` (key: version,
  platform, Python), and the parallel script's fetch relays it into each run host's
  install root before dispatch. The step runs the same `uv tool install --python 3.12
  conexus==X.Y.Z` with `UV_CACHE_DIR` set to the entry: uv still resolves against PyPI and
  fetches whatever the entry lacks, so the old client is the published one either way.
  A host with no entry, a failed cached attempt (then the plain install runs and the
  entry is removed) install from PyPI as before, and `--no-install-cache` does it on purpose
  (a non-default setting, like `--no-seed-cache`). Each start's
  table gets an `install (setup)` row saying which way it went and how many MB uv still
  fetched. A start with no install cache in the store is listed as `INSTALL CACHES
  MISSING` with `bake --install-only --from-version <starts>`, which adds it in minutes
  without a seed. (nexus-zzbtl)
