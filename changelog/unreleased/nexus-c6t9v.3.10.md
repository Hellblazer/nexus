### Fixed

- **A Codex prompt that meets an expired identity token can now get its mail on that same prompt (nexus-c6t9v.3.10).** When the engine refused a thread's token while the client still believed in it, that prompt showed "mail could not be checked" and only the next call rebound. The refused prompt now starts the identity again and reads once more with the new token, when that fits its 1.5 second read deadline. Where it does not fit, as is likely against a cloud engine, the notice shows as before, the rebind finishes in the background, and the next prompt delivers the mail.
