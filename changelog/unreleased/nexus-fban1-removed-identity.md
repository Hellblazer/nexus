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
- **`/rename` no longer claims a seat.** A seat is claimed by `NX_SEAT` or the `-n` launch name. Before, a session with no
  identity yet (or resuming a session the engine had not indexed) took a seat by its renamed name; the new name titles
  identities created after it. (nexus-fban1)
- **A session with no identity is told why.** The mailbox line at session start gave one reason for every case and said
  the MCP server would bind the session. It now gives the reason it has, and names the server's bind only where the hook
  left a pending file for it. When the engine is down and the process already holds an identity (a `/clear`), the line
  names that identity instead of saying no mail reaches the session. (nexus-fban1)
