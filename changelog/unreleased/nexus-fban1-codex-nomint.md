### Fixed

- **A Codex thread that has made no nexus tool call gets no identity.** The prompt hook's `mailbox_peek` runs before every
  prompt, and it made one for every new thread, so each one-shot `codex exec` run left an unused identity behind. The mail check
  now takes up only an identity the thread already has and otherwise adds nothing to the prompt. A thread that has only taken
  prompts cannot be mailed until its first nexus tool call. (nexus-fban1)
