### Changed

- **The release battery runs two legs, mvv and plugins.** It dropped lsg, pkgup, resolve, dual and the preflight leg, the HEAD-bound preflight verdict marker, and the `--skip-preflight` flag, which is now an unknown argument. The plugin-only lane keeps plugins, skew and lockstep and skips mvv; its full-tree coverage is PR CI plus the `release-preflight-unique` job (`docs/agents/plugin-only-fast-lane.md`, the battery's header). `--only` with a dropped leg name exits 2 (nexus-zzbtl.15).
- **The dual-embedder gate runs nightly.** `local-service-gate-nightly.yml` runs `tests/e2e/dual-embedder-gate.sh` as the last step of the `gate` job with the existing `VOYAGE_API_KEY` secret; it had no scheduled run before. The job timeout rises from 90 to 100 minutes for it (nexus-zzbtl.15).
