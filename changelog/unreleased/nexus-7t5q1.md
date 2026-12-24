### Added

- Restarting sessions fresh now hands each one a verified continuation: `/conexus:continuation` and `claude-restart-sessions --fresh` write `<nexus config>/continuations/<identity>/<nonce>.md` (mode 0600, never `/tmp`), and with the new user setting `restart_continuation_check` (off by default) SessionStart prints `continuation verified` or `continuation REFUSED (<reason>)`. `--handoffs-only` and `--from-plan` carry a restart across a reboot. (nexus-7t5q1)

### Fixed

- On a light theme, the grey suggested prompt is no longer read as an unsent draft, which had turned fresh restarts into silent resumes; the done line now says how many sessions came back fresh, verified and resumed. (nexus-7t5q1)
