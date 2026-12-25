### Added

- **A blocking ask on the threads board can reach your phone.** Set `ask_notify_url` in your `conexus.json` (an `ntfy://` or
  `https://` URL) and a session's write of a `threads` entry that holds an ask with `blocking: yes` and no `after:` line
  sends it, once per ask id and version, from a detached process. Off unless set; a failed send is logged in `hook.log` and
  tried again at the next write; the board write never waits on it. See `docs/settings.md`.
