### Added

- **Release owners can check both frozen commits before giving the go.** Run
  `uv run python scripts/check_release_go.py --tag-sha <engine-sha> --client-sha <client-sha>`
  with full commit IDs for a one-line, report-only CI and Service CI verdict (nexus-zzbtl.17).
