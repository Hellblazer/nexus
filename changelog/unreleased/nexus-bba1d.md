### Fixed

- Fixed a migration hang when a background worker handle goes stale. The coordinator reports the error so the run can resume from committed boundaries. (nexus-bba1d)
