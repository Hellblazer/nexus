### Added

- **The `session/state` row names the session's identity.** When the tmux state hook posts a session's state it now adds `identity` (`i` and digits) and, for a seat, `seat` to the row body, so a reader can tell sessions apart when the session name is prompt text. The hook reads both from the process's identity token file with no engine call; a session with no token file posts the same row as before. The token file records the seat's name (`seat`), written at bind and by `nx identity claim` (RDR-265, nexus-9hs8z).
