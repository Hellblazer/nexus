### Fixed

- Migration retries now wait for previous workers to exit. The engine cancels stalled calls and checks committed chunk and row totals before advancing a migration. (nexus-qouqu.1.2)
- Migration recovery waits for prior workers before archiving a vanished partition or finishing an empty move. If a recovery call returns without completing an unpaused run, the engine stops for investigation. (nexus-qouqu.1.2)
