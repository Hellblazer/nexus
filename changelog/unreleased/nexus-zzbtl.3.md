### Changed

- **`scripts/meta_tests.py` reports how stale `tests/meta_surfaces.json.gz` is, and the manifest is rebuilt.** `meta_tests.py staleness` (and the `select` and `run` reports, which stage-0 will print) names the manifest age and how many meta-tests fall to run-all, with alarm lines at more than 30 tests or 14 days; report mode, owner release, never fails a run. The manifest had gone unbuilt since 2026-11-18 and all 267 meta-tests fell to run-all. `build` now stamps `built_at` (nexus-zzbtl.3).
