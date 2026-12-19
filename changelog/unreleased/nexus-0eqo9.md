### Changed

- **The review agents leave the tree they review alone.** `code-review-expert`, `substantive-critic` and `test-validator` never change a checkout they did not create and never build in it; to run or break the code they work in their own copy of the commit. The code reviewer now breaks the code there for the tests the acceptance bar rests on, where it used to judge them by reading only (nexus-0eqo9, nexus-vg31n).
- **The orchestration skill says how to read a reviewer's Verdict block**: `ship_blockers` answers the acceptance bar and `outcome` is severity (nexus-5otj0).
