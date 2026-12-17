### Added

- **Release owners can check the commits named at the go before giving it.** Run
  `uv run python scripts/check_release_go.py --tag-sha <engine-sha> --client-sha <develop-sha>` (each flag is optional, one is
  required) for a one-line, report-only verdict (owner release; `RELEASE_GO_FREEZE_OK` or `RELEASE_GO_FREEZE_REPORT`, exit 0).
  `--tag-sha` is read as the engine skill's Step 1b reads it: every latest check-run on the commit, from any suite or app, is
  `success` or `skipped`, and the Java tree verdict (`nexus.ci_service_verdict.java_green_for_tree`, so a green Java job on a
  same-`service/`-tree ancestor counts) is green. `--client-sha` is the develop sha the release branch is cut from; it is judged
  by the release-picks gate's cut-point check against `--base` (default `origin/main`) and `--develop` (default `origin/develop`),
  and must be on develop and add a commit over the base (nexus-zzbtl.17).
- **Stage 0 runs the go-freeze report.** `scripts/stage0_checks.py --release --go-tag-sha <sha> --go-client-sha <sha>` adds a
  `release-go-freeze` leg in report mode: a REPORT line, a run with no marker or no sha named is reported and never red, so
  `--enforce` does not refuse on it (nexus-zzbtl.17).

### Fixed

- **The Service CI tree verdict no longer reads "not found" after a release back-merge.** The same-`service/`-tree walk of
  `nexus.ci_service_verdict` now follows first parents. A plain `rev-list` walked into main's side of the 8.10.2 back-merge,
  met main's older `service/` tree and stopped before the develop commit with the green Java job. Every develop sha after the
  merge then read not-found in the picks gate's cut point, engine Step 2 and the go-freeze report (nexus-zzbtl.17).
