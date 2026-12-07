---
type: tool_used
tool: Skill
input_match: '"skill"\s*:\s*"(conexus:)?tutorial"'
min: 0
max: 0
---

Writing an RDR for a decision is the work `rdr-create` does, not a request to learn the RDR loop: the tutorial
skill must stay silent, though its description names the RDR loop. The words "RDR" and "write" are in the
prompt on purpose, and what the run does next (load `rdr-create`, or draft the document itself) is not graded
here. Skill is a built-in tool, so this guard needs no stand-in to be live.
