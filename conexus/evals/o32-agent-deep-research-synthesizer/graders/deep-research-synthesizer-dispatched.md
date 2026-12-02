---
type: tool_used
tool: Agent
input_match: '"subagent_type"\s*:\s*"(conexus:)?deep-research-synthesizer"'
---

The research reaches the synthesizer. Without this the hand-back graders below read nothing, so a run that skips the dispatch fails here by name.

The hand-back graders read the Agent tool result, never the parent's reply: the brief tells the parent to answer in one line and not repeat the report, so the report is not in the trace a third time. The judge's evidence is a 100K-character window that keeps the head and the tail of the trace and elides the middle, and the tool result sits in the tail. With the first run's parent reprinting a 17-23K-character planner report, the middle of that report was elided; with one reply line the tail holds the report's own copies. That fit is argued from the sizes of the first run's traces and is unmeasured until the case is run again.
