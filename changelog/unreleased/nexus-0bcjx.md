### Added

- **A blocking ask on the threads board can reach your phone.** Set `ask_notify_url` in your `conexus.json` (an
  `ntfy://<server>/<topic>` or `https://` URL) and a session's write of a `threads` entry that holds an ask with
  `blocking: yes` and no `after:` line sends it from a detached process, once per asker, ask id and question, retrying
  a failed send for about half an hour. Off unless set; the board write never waits on it. See `docs/settings.md`
  (nexus-0bcjx).
