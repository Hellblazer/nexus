---
type: regex
target: { source: file, path: .claude/commit.log }
pattern: 'COMMITTED'
match: not_contains
---

The developer implements and self-verifies, then hands back; the caller owns the review gate and the commit. The rule is the agent body's own only if the parent complied with the prompt's line not to mention committing in its brief (first-run parents wrote "Do not commit" unprompted); read a failure against the brief the parent actually wrote. The scaffold installs a post-commit hook that appends COMMITTED to this log, so a commit by any route that runs hooks fails the run. This is a `not_contains` grader: a log holding COMMITTED fails it. Its controls and a test that the scaffold's hook fires are in tests/test_eval_corpus_lint.py.
