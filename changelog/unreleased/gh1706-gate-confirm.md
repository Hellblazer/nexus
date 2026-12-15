### Fixed

- **A round-2 confirmation from the code reviewer no longer gets overwritten by the critic's.** `gate_record` now takes a `role` (the writer's agent name), requires it for `kind="confirm"` and ends the title with it, so the two confirmations of one commit are two records; the reviewer and critic agent texts pass it (gh1706).
