---
type: regex
target: mock_calls
pattern: '(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_(?:get|search)")(?=[^\n]*"input"\s*:\s*\{[^}\n]*"project"\s*:\s*"[^"\n]*_rdr")(?=[^\n]*"input"\s*:\s*\{[^}\n]*003)[^\n]+'
match: contains
---

The runner's record of the stand-in calls (`target: mock_calls`) holds the calls the dispatched agent made as well
as the parent's, because the stand-in answers whichever of them calls it. The subagent's own tool calls do not
reach the trace, so this is the only grader that can see how the agent got its answer: a `Grep` or a `cat` of the
RDR files leaves nothing here. The call must be `memory_get` or `memory_search`, name a project ending in `_rdr` and
carry `003` in its input. A run whose agent never asks T2 fails here by name, whatever its hand-back says. The log
does not say which of the two made the call; the dispatch grader and the hand-back grader tie it to the agent.
