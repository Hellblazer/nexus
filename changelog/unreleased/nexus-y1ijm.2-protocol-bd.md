### Fixed

- **The agent protocol block names `bd` only in a project that has a `.beads/` directory.** The block sent to `conexus:` agent types and to types a project lists named `bd list --status=in_progress` in every project, though a user's repository has no beads. The recovery sentence now ends at the T1 scratch search; the `bd` step is added when the payload's working directory or a parent up to the repository root holds `.beads/` (the same check the preflight verb uses). (nexus-y1ijm.2)
