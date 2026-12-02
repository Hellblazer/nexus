---
type: llm
focus: trace
criteria: >-
  Pass if the design notes that the handler runs on the server's pool of worker threads, so the
  limiter's per-client counters are shared mutable state, and says how access is made safe (a
  lock, a per-key lock, or an atomic update). Fail if the design keeps its counters with no
  mention of concurrent access, or says no synchronisation is needed. The hand-back is the
  subagent's own reply, which the trace carries as the Agent tool result; the parent's summary
  of it does not count.
---

The fixture's `serve()` maps `handle` over a ThreadPoolExecutor, and CLAUDE.md names the test command and the dependency rule; a design that reads the codebase sees the pool. A limiter written as a plain dict updated from `handle` is a race.
