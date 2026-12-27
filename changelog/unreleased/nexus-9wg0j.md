### Fixed

- **`nx catalog prune-stale` no longer calls an entry stale when its tree is not on this machine.** It skips an entry whose owner's `repo_root` is not a directory here, or, for an owner with no root, whose absolute path's parent directory is absent, and reports those skips as their own count. A dry run from a cloud clone had called 53,834 of 55,498 entries stale. The entries of a checkout deleted on this machine are now skipped too (nexus-9wg0j).
