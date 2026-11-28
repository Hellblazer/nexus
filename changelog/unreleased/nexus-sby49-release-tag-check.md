### Added

- **`release_tag_check`, a project setting for the compaction checkpoint's release-tag lookup.** The checkpoint used to recognise `engine-service-vX.Y.Z`, a bare `0.1.N` and `conexus X.Y.Z` on a thread's `ref:` and `waiting_on:` lines for every user, and ask `origin` whether the tag exists. It does that only when the project's tracked `.nexus/project.json` sets `"release_tag_check": true` (project only, boolean, default false; documented in `docs/settings.md`). With it off no tag is recognised and no `git ls-remote` runs. nexus's own project file turns it on (nexus-sby49).
