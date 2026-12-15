### Added

- **A develop push is told when a release PR's CI is running.** `nx ci check-hold --release-pr-ci` prints one `PUSH_HOLD_REPORT release-pr-ci <run>` line for each queued or running CI run of an open `release/*` PR into main, read through `gh`; `scripts/git-push-develop.sh` passes the flag and shows the line in its push summary. Report mode, owner release: the push goes on. A read that fails is one `PUSH_GATE_UNCHECKED` line, and an installed nx without the flag is asked again without it (nexus-zzbtl.10).
