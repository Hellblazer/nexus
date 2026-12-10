### Added

- **A `session_state_post` user setting (RDR-265).** `session_state_post` in `.config/nexus/conexus.json` is a boolean, default `false`, user only: a project's `.nexus/project.json` that sets it is reported and ignored. It is the opt-in for the tmux state hook's post of each Claude session's state to your engine (`session/state`). `nx settings show` reports it with its source, and `docs/settings.md` has its row. The Windows profile-folder lookup that `_audience.py` carried moved into a sibling module, `_audience_profile.py` (nexus-9hs8z.6).
