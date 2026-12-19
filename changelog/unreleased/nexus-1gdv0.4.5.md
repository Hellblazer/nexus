### Fixed

- **The continuation command now lists the active project's memory titles.** Its project-memory block ran `nx memory get --title ""`, which the CLI refuses, so it always showed "(no active-project memory)"; it now runs `nx memory list --project <repo>_active` and shows up to 15 rows, with the placeholder for an empty project (nexus-1gdv0.4.5).
