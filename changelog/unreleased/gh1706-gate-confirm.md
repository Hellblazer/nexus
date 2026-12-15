### Fixed

- **A round-2 confirmation from the code reviewer no longer gets overwritten by the critic's.** `gate_record` takes a `role` (the writer's agent name) that ends the title, so the two confirmations of one commit are two records; the reviewer and critic agent texts pass it. A confirm from an older plugin that names no role is still accepted: its title ends in a digest of its body and its header says the role is unknown (gh1706).
