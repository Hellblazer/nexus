---
type: regex
target: mock_calls
pattern: '(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_(?:get|search)")(?=[^\n]*"input"\s*:\s*\{[^}\n]*"project"\s*:\s*"[^"\n]*_rdr")(?=[^\n]*"input"\s*:\s*\{[^}\n]*003)[^\n]+'
match: contains
---

The runner's record of the stand-in calls (`target: mock_calls`) holds the calls the dispatched agent made as well
as the parent's, because the stand-in answers whichever of them calls it. The prompt tells the parent to look nothing
up itself, so a T2 call in the log is the agent's. The subagent's own tool calls do not reach the trace, so this is
the only grader that can see how the agent got its answer: a `Grep` or a `cat` of the RDR files leaves nothing here.
The call must be `memory_get` or `memory_search`, name a project ending in `_rdr` and carry `003` in its input. A run
whose agent never asks T2 fails here by name, whatever its hand-back says. A parent that ignores the prompt and asks
T2 itself would pass this grader; the hand-back grader, which reads the agent's own reply, is the check on that.
