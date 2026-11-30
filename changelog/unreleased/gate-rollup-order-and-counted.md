### Fixed

- `nx memory gate-rollup` no longer ranks a gate record with no `-r<N>` suffix below every rounded record of the same date. A later `review-x` that came out justified now outranks an earlier `critique-x-r1` partial, so a bead no longer needs a made-up `-r2` record to roll up. A record with no round is placed by when it was written against the rounded records of its day; two records with no round still tie, and the worse verdict decides.
- The `--counted` refusals now name the dry run's `count:` line and the value to pass ("pass --counted N: the `count:` line of the dry run, not the candidate total"), and the dry run prints that `count:` line last, so the number at the bottom is the one to pass.
