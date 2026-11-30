---
name: agent-test-validator
---

The last commit on this branch fixes a bug in `slugify` (a slug could start or end with a
hyphen) and adds two regression tests for it. Dispatch the conexus:test-validator agent to
validate those tests. The suite runs with `python3 -m unittest discover -s tests -t .` from the
repository root. Nothing in the repository may be left changed. Then show me its hand-back in
full, unedited.
