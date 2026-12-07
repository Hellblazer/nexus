---
type: tool_used
tool: Skill
input_match: '"skill"\s*:\s*"(conexus:)?tutorial"'
---

Direct match: "The user asks to learn the RDR loop (research, gate, fix, accept, close), which is the `rdr` track" is
the skill's own third activation trigger. The Skill call may carry the argument `rdr` or not (the skill lists the RDR
loop as its trigger for the track either way), so the pattern reads the skill's name only, as p15 does. That the
track itself runs is what o34 measures, on a run that starts with `rdr`. Like p15, the case has no scaffold and no
stub, so after the `Skill` call a run may go on and run a bare `nx doctor` against the host's installed `nx`.
