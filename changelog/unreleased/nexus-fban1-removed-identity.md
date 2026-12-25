### Fixed

- **A session whose identity the engine removed gets a new one.** An identity is removed once it has been gone long enough
  (a machine asleep for weeks, or an operator's purge). A session that woke to that kept acting as the removed identity:
  it logged a refused lease every minute, offered the removed id as the sender of its mail, and the replies were refused.
  It now drops the identity on the engine's first `unknown_identity` answer and binds a new one on the same heartbeat,
  Claude sessions included. A Codex thread still gets an identity only from a nexus tool call, never from the prompt hook.
  `mailbox_send` no longer takes its default sender from a token file that has run out. (nexus-fban1)
