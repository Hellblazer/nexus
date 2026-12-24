### Fixed

- Engine: a session-token mint whose database connection is lost while the write runs is no longer run again. The retry could bring back a session closed in between, or replace a token minted in between with the older one. `POST /v1/sessions/start` now answers 500 when the outcome is unknown. If a re-mint was applied but not acknowledged, the previous token is already dead; the next T1 401 recovers by minting again. A pooled connection that is already dead is still replaced before the write. (nexus-lyfv5)
- Engine: a tuple sweep that cannot stamp one tenant as swept logs `event=tuple_sweep_stamp_failed` and goes on to the next tenant; the run used to end there. (nexus-lyfv5)
