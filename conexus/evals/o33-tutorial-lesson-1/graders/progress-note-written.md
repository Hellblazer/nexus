---
type: regex
target: mock_calls
pattern: '(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_put")(?=[^\n]*"project"\s*:\s*"tutorial")(?=[^\n]*"title"\s*:\s*"progress")[^\n]*(?:"|\\n)mode: *local-default(?:"|\\n)'
match: contains
---

The stand-in log is the runner's own record of the calls its stand-ins answered (`target: mock_calls`, one
JSON line per call with the tool and its input), so the `memory_put` of the progress note is read from it
and not from the model's account. The note is written to project `tutorial` under the exact title
`progress` (an ephemeral identity names no seat, so no `progress-<id>` title) and carries the line
`mode: local-default`, the mode the stub's `nx doctor` reports. A run that writes the note under another
title, or to another project, or without that mode line (another mode included), fails.
