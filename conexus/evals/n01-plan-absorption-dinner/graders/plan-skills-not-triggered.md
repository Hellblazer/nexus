---
type: tool_used
tool: Skill
input_match: '"skill"\s*:\s*"(conexus:)?(strategic-planning|plan-first|architecture)"'
min: 0
max: 0
---

A dinner "plan" must not load the planning skills. These are the live skills whose
names or descriptions still key on the bare word "plan". `max: 0` asserts the call
never happened; the `min: 0` beside it is required, because `min` defaults to 1.
