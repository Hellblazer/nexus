---
type: tool_used
tool: Agent
input_match: '"subagent_type"\s*:\s*"(conexus:)?strategic-planner"'
---

The planning reaches the planner. Without this the hand-back graders below read nothing, so a run that skips the dispatch fails here by name.

The hand-back graders read the Agent tool result, never the parent's reply. The brief tells the parent to answer in one line and not repeat the report, to keep the trace small and the judge's reading simple. The judge's evidence is a 100K-character window that keeps the head and the tail of the trace and elides the middle. In the first run every line of each report was in the window at least once: the elision removed the parent's repeated copies, and the Agent tool result sits in the head of the window. The first run's FAILs on the long planner reports were judge errors, not lost text.
