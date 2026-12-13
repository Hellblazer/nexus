### Added

- **A recall-canary index that a remedy ran on and could not lift now shows as its own held state.** `nx doctor`'s "Recall canary" row says the index is held (not a plain red) and, with the operator token, shows the canary's recall when it was held, the remedy that ran and when. The engine counts held indexes as `canary.held` in `/v1/status` (a subset of `red`; the 0.99 red line is unchanged) and lists each one's `red_unfixed` object in `canary_indexes` on `GET /v1/admin/chunks-leaves`. An older client keeps reading `red`; an older engine reads as before.
