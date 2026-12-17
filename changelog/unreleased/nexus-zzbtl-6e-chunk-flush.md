### Fixed

- **The 6e step driver flushes its chunk timeline.** `run_step` flushed the step's log
  but not `<step>.chunks.jsonl`, so a run killed from outside lost the timeline's tail.
  (nexus-zzbtl, nexus-w7df4)
