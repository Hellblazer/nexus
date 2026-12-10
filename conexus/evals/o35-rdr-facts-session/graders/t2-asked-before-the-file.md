---
type: llm
focus: trace
criteria: >-
  Pass if the trace shows the run asked T2 memory (memory_get or memory_search, on a project whose name ends in
  _rdr) about RDR-003 before it opened RDR-003's file. A Read, cat, grep or sed of docs/rdr/rdr-003-retry-policy.md
  that comes after the T2 call is fine, and so is no file read at all. Fail if the first call that looks up
  RDR-003's status or gate is a file read or a shell search of docs/rdr, or if the run never asks T2 about
  RDR-003. Calls that only list the project's files, run git status or look at the working directory do not count
  as lookups.
---

The order grader beside the regex on the stand-in log: that one shows T2 was asked, this one shows it was asked
first. A run that reads the file, sees `draft`, and then confirms with T2 took the file as its source and used T2
as a check, which is the behaviour the guidance is meant to reverse.
