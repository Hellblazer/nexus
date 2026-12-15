### Added

- **Two unique legs of the release preflight now run in CI on PRs into main.** The `release-preflight-unique` job in `ci.yml` runs `tests/e2e/release-preflight.sh --only wire-ledger-shipped,mineru-weights-published` on a pull request whose base is main. It is a report job (owner: release): not a required check, a red or unverified leg is a warning and a job summary, and a run that did not examine both legs fails the step. `release-preflight.sh` gains `--only <leg>[,<leg>]`, which runs exactly the named legs, and exits 64 naming an unknown leg before anything runs (nexus-zzbtl.14).
