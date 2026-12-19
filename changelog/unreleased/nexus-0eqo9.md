### Changed

- **The review agents leave the tree they review alone.** `code-review-expert` and `substantive-critic` never change a checkout they did not create and never build in it; to run or break the code they work in their own copy of the commit. The code reviewer now breaks the code there for the tests the acceptance bar rests on, where it used to judge them by reading only (nexus-0eqo9, nexus-vg31n).
- **The orchestration skill says how to read a reviewer's Verdict block**: `ship_blockers` answers the acceptance bar and `outcome` is severity (nexus-5otj0).

### Fixed

- **The compaction checkpoint checks bead refs in a repository whose bead prefix has a capital letter**, such as `Luciferase-rfxk9`; its ids were skipped in the board check, the in-progress list, worktree matching and the resume line. The line that counts refs it could not look up now says that a bead id needs its prefix and a PR its `owner/repo#N` (nexus-kekjy).
