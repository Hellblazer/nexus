### Fixed

- **A session whose identity the engine removed gets a new one.** An identity is removed once it has been gone long enough
  (a machine asleep for weeks, or an operator's purge). A session that woke to that kept acting as the removed identity:
  it logged a refused lease every minute, offered the removed id as the sender of its mail, and the replies were refused.
  It now drops the identity on the engine's first `unknown_identity` answer. The MCP server binds a new one on the same
  heartbeat, in Claude sessions too; a session run with `NX_IDENTITY_LEASE=0` has no heartbeat and binds at its next
  SessionStart that binds (a compaction binds nothing). A Codex thread gets its first identity from a nexus tool call, and
  the heartbeat replaces a removed one for a thread a call has asked for; the prompt hook never creates one. An
  `nx tuple wait` parked on the old mailbox names the new identity and asks to be run again. `mailbox_send` no longer takes
  its default sender from a token file that ran out more than 29 days ago. (nexus-fban1)
- **`/rename` no longer claims a seat.** A seat is claimed by `NX_SEAT` or the `-n` launch name. Before, a session renamed
  to a seat's name took that seat at its next `/clear` or resume. The new name still titles the session. (nexus-fban1)
