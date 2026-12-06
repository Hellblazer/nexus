### Fixed

- **`nexus.rdr229_restamp` no longer raises 42703 on a table whose name column the P4.1 drop removed (RDR-229 P4.1 phase C, nexus-p2m1x.35).** `vectors-091-1` redefines the function so its orphan probe skips a row whose name column the live table does not have; when that leaves nothing to probe it answers `not registered: <table> has no name column left to probe (P4.1 dropped it), so there is nothing to stamp` and registers nothing. A table that still has its name column answers as before. Function definition only, no row read or written at boot.
