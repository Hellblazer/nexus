### Fixed

- **The release's Step 8 check reads the installed `nx`.** Run under `uv run`, `scripts/stage0_checks.py` found the worktree's own
  editable `nx`, which already prints the new version, and reported a red that was not one. It now searches `PATH` without the
  project's virtualenv. (nexus-wdst1)
- **The parallel upgrade rehearsal runs its hellmini part.** With the default `--class lab-m` that part was refused at once, because
  lab-remote does not run a linux class on macOS. It now runs as the matching mac class, and says so when the grant is smaller than
  the one asked. (nexus-wdst1)
- **A rehearsal seed rebaked under the same name reaches hosts that hold the old one.** A seed fetch replaces a host's copy when
  the store's was saved later, waiting for any restore that is reading it, and keeps the host's copy otherwise. (nexus-wdst1)
