### Changed

- **`nx identity work --kind labrun` is now `--kind remote-run`.** The old value named a nexus-side lab scheduler in a command every user reads. `labrun` still works as a hidden alias: it is absent from `--help` and the error list and prints one deprecation line on stderr. The alias is removed in the second client release after the one that first ships `--kind remote-run`. The engine keeps storing the kind as `labrun`, so rows written before the rename read as before and no migration runs. Text output (`list`, `register`, `done`, `forget`, `owners`, `may-stop`) shows `remote-run`; `list --json` carries the stored `labrun` in `kind`, which `scripts/claude-restart-sessions` matches. The `orchestration` skill and `docs/cli-reference.md` use the new name (nexus-sby49).

- **The shipped skill-authoring skill is generic.** `writing-nx-skills` no longer tells every user to run `tests/test_plugin_structure.py` or edit `conexus/registry.yaml`; it says to run your project's plugin-structure checks. The steps that need a nexus checkout are the repository's own `.claude/skills/conexus-plugin-authoring` skill (nexus-sby49).

- **Review-gate wording.** The SessionStart line says each finding is "a blocker or a tracked follow-up" instead of "a blocker or a bead", for projects that do not track work in beads (nexus-sby49).
