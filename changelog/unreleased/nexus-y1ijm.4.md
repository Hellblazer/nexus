### Fixed

- The ten conexus agents the RDR-261 cut trimmed now open with one line telling them to run the Agent protocol's start-of-work reads (T3 search, T2 memory_search, T1 scratch search) before substantive work; the cut had left those reads to the SubagentStart hook's late attachment, and discovery reads fell afterwards. The hook's three T1 lines no longer say T1 is read "only what your brief names": an agent reads the entries its brief names and also searches T1 for its task. The five nexus-* copies are regenerated.
