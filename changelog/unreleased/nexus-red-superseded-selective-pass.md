### Fixed

- **`scripts/git-push-develop.sh` no longer holds a push for a Service CI failure that a later commit already passed.**
  A red whose newest tip carries an old Service CI failure is now lifted when the same Java job succeeded on a commit
  after the failure and no newer than the commit being pushed onto. A skipped or cancelled job does not count, and a
  newer failure of the job still holds. The Java job also clears on a later push that ran it and passed.
  A pass also does not count when a board row of that commit or a later one is damaged or trimmed, when a newer run
  still in flight has not listed the job yet, or when GitHub's own list of develop push runs shows a newer run of the
  workflow that failed or has not finished and did so on that job. The last check covers board rows that have expired.
  A push after the red is held the same way by a damaged row, and a job list that stops before its total is unreadable.
