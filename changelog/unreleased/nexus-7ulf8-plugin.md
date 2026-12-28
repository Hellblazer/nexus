### Fixed

- **`/conexus:continuation` uses the topic it is given.** The topic was dropped and the handoff named the branch. In a cloud
  session the command also stores the handoff in Nexus memory and answers with the command that reads it, or prints the
  handoff in full when no other session can reach the memory service (nexus-7ulf8).
