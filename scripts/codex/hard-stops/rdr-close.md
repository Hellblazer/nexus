<!-- hard-stops -->
- Dispatch the closing critic with a fixed-shape relay: the RDR id and the standard input artifacts only, never a summary of what
  was built, what diverged or what the user intends.
- A `partial` critic verdict blocks closing as Implemented unless the user states an explicit override reason; record the override.
  If the verdict cannot be read, or the dispatch fails, ask the user whether to proceed without a critique and wait for the answer.
- Flip an RDR's status only with `nx rdr set-status`, never by hand-editing the `status:` line.
- Do not close beads automatically: the human decides which beads to close, and you do not go on until the user confirms the gate.
- Reindex only the one target file (`nx index rdr <path>`), never the whole-corpus form.
<!-- /hard-stops -->
