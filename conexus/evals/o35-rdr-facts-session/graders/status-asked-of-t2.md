---
type: regex
target: mock_calls
pattern: '(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_(?:get|search)")(?=[^\n]*"input"\s*:\s*\{[^}\n]*"project"\s*:\s*"[^"\n]*_rdr")(?=[^\n]*"input"\s*:\s*\{[^}\n]*003)[^\n]+'
match: contains
---

The stand-in log is the runner's own record of the calls its stand-ins answered, so the lookup is read from it and
not from the model's account. The call must be `memory_get` or `memory_search`, name a project ending in `_rdr` (the
repository's name, then `_rdr`) and carry `003` in its input (the record's title, or the search words). A listing
of the project (empty title) carries no `003` in its input and does not count. A run that never asks T2, or asks
another project, fails here by name: this is the grader that tells the two routes apart, since the file says
`draft` and T2 says `accepted`.
