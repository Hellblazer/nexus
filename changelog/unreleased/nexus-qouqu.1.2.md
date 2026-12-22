### Fixed

- Migration retries now wait for previous workers to exit. The engine cancels stalled calls and checks committed chunk and row totals before advancing a migration. (nexus-qouqu.1.2)
