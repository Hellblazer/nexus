### Changed

- **The RDR-229 census `--check` modes ignore line numbers.** An edit above a census site used to turn develop red even though no site changed; `--check` now compares rows without their line fields, prints `CENSUS_LINES_STALE <n>` and exits 0 when only lines moved, and still exits 1 for an added, removed or changed row (nexus-zzbtl.2).
