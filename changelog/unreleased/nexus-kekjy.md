### Fixed

- **The compaction checkpoint checks bead refs in a repository whose bead prefix has a capital letter**, such as `Luciferase-rfxk9`; its ids were skipped in the board check, the in-progress list, worktree matching and the resume line. The check also names what it could not read as written, such as `PR 366` or a bead id without its prefix (nexus-kekjy).
