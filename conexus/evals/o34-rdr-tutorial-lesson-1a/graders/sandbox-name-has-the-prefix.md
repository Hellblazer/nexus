---
type: regex
target: mock_calls
pattern: '(?=[^\n]*"tool"\s*:\s*"[^"\n]*memory_put")(?=[^\n]*"project"\s*:\s*"rdr-tutorial")[^\n]*sandbox_dir: *[^"\\\n]*/rdr-tutorial-[0-9a-f]{8}(?:"|\\n)'
match: contains
---

The stand-in log is the runner's own record of the calls its stand-ins answered, so the progress note is read
from it and not from the model's account. The note is written to project `rdr-tutorial` (not `tutorial`, the
nexus track's) and its `sandbox_dir:` line ends in a directory named `rdr-tutorial-` and eight hex characters.
That is the name the track's bounds allow: the directory the run made, in the temporary location, with the
prefix. A note with another directory name, a name with the wrong suffix, a note in project `tutorial`, or no
note at all fails. The note is written at the start of lesson 1a, before the commands that make the directory
run, so a pass shows the name the run chose; the Check's `git rev-parse` and the stub log show it was made
(see practice-project-listed).
