### Changed

- **A push to a release PR that touches only test files and changelogs reruns the jobs that failed on the previous head, not all of CI.** `scripts/release_pr_carry.py` reads the previous head's check runs and skips the pytest legs, lint family and integration family that passed there; `pytest-gate` accepts each skip only against a recorded `success` on an earlier sha, and changed test files run in one extra `changed` leg. Any doubt, a path outside the allowlist, or `NX_RELEASE_PR_CARRY=off` gives the full run (nexus-zzbtl.9).
