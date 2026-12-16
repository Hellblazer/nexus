### Changed

- The RDR-260 soak report (`scripts/git_target_soak_report.py`) counts toward the under-10-denials-a-day bar only denials whose primary is a real checkout. A denial whose logged target is an RDR-268 harness repository, a path under `/private/tmp/rdr268.*` or `/tmp/rdr268.*`, is left out of the bar, the per-day counts and the 50-denial sample, and the report lists those denials on their own line with a count per path. A denial that logs no target, or one cut to its tail, still counts. RDR-260's soak bar says the same (nexus-h0krx.20).
