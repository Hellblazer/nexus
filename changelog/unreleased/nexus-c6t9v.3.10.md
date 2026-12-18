### Fixed

- **A Codex prompt that meets an expired identity token now gets its mail (nexus-c6t9v.3.10).** When the engine refused a thread's token while the client still believed in it, that prompt showed "mail could not be checked" and only the next call rebound. The refused prompt now starts the identity again and reads once more with the new token inside its read deadline. A rebind that does not fit the deadline still shows the notice and loses no mail.
