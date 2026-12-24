### Fixed

- Engine: a session-token mint whose database connection is lost while the write runs is no longer run again. The retry could bring back a session closed in between, or replace a token minted in between with the older one. `POST /v1/sessions/start` now answers 500 when the outcome is unknown, and the next mint for the session replaces whatever was stored. A pooled connection that is already dead is still replaced before the write. (nexus-lyfv5)
