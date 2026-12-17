### Changed

- **`tests/e2e/hook-cli-skew/run.sh` drives the plugin's hooks against CLIs 8.2.0 and 8.10.4, not 7.55.0 through 7.59.0.** No install is on those, and the release upgrade rehearsal no longer starts from any 7.x. The gate still runs this checkout's wheel and a box with no CLI, and 7.57.0 stays only as the positive control (nexus-uy54u).
