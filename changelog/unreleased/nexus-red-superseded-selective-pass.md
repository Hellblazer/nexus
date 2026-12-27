### Fixed

- **`scripts/git-push-develop.sh` no longer holds a push for a Service CI failure that a later commit already passed.**
  A red whose newest tip carries an old Service CI failure is now lifted when the same Java job succeeded on a commit
  after the failure and no newer than the commit being pushed onto. A skipped or cancelled job does not count, and a
  newer failure of the job still holds. The Java job also clears on a later push that ran it and passed.
