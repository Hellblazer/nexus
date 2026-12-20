# CI Cost Discipline, full text

Moved from AGENTS.md on 2026-10-14 (nexus-2ziaz); the short rules-only form is [`.claude/rules/ci-and-runners.md`](../../.claude/rules/ci-and-runners.md), which links here. A `§ <heading>` reference below names a section of AGENTS.md or of a sibling file; [README.md](README.md) maps each heading to its file.

## CI Cost Discipline

Project policy, cited by name from the workflows (nexus-jndz0 landed it here
so those citations resolve inside the repo; origin: the 2026-07-06 billing
incident — 24 CI runs + 4 engine tags in one day, macOS at ~10x rates, the
same tree tested four times en route to PyPI. Reference implementation:
PRs #1375/#1376):

- **Never test the same tree twice.** A tree that passed a PR's required
  checks does not re-run CI on the merge-push or at tag time. Tag/release
  workflows publish — they do not re-test.
- **Expensive jobs run only when their inputs changed.** Per-job path
  filters on native builds, from-source compiles, platform matrices.
  Required checks stay satisfied via job-level skip (skipped == success for
  branch protection) or always-run-report-skip WITH a non-vacuity assert.
- **Never rebuild deterministic artifacts.** Version-pinned compiles (PG
  bundles, models, toolchains) are cached or prebuilt, keyed on exact
  inputs; rebuild only on key miss.
- **BILLED macOS/premium runners only where the artifact requires the
  platform** (release/tag artifact builds), never in routine push/PR CI. The
  self-hosted runners on owned hardware carry no per-minute charge and are the
  exception; see § Self-hosted runners and fork PRs.
- **Every workflow has a concurrency group; superseded runs cancel.**
- **Service CI keeps develop's no-cancel and has its own cut protocol (Sam,
  2026-12-15).** A cut's run that queued behind a superseded develop run cost 48
  minutes on 0.1.212. `service-ci.yml` stays `cancel-in-progress` for pull requests
  only, so a later develop push can never cancel the run on the frozen `TAG_SHA`.
  At the freeze the cutter cancels Service CI's develop runs that are in progress or
  pending on a strict ancestor of `TAG_SHA` with a different `service/` tree
  (`python -m nexus.ci_service_verdict cancel <TAG_SHA>`, `--dry-run` first, from a
  clone with `TAG_SHA` fetched; a same-tree ancestor run is kept, a run over 24
  hours is reported stale, a clone that cannot answer exits 3), never `ci.yml`'s. A `TAG_SHA` that touches
  no `service/` file has no run of its own (the push trigger has a paths filter), so
  the cutter dispatches Service CI on a branch pinned to it (`workflow_dispatch`,
  group `service-ci-cut-<sha>`, never cancelled); whether GitHub fires a dispatch for
  a workflow file not yet on the default branch is unverified until a real dispatch
  runs. The verdict is `ci_service_verdict.java_green_for_tree`: green when a
  completed develop push or dispatched run on a commit with the same `service/` tree
  has a `Java tests + jOOQ codegen drift guard` job that concluded success; else
  pending (a same-tree run is in flight: wait), red, not-found (dispatch) or
  unreadable. A cancelled run is no verdict,
  neither red nor green. A pending run on `TAG_SHA` can still be replaced by a newer
  pending develop push, which delays the cut and never gives a wrong verdict.
  Livelock alarm, report mode, owner release: a develop push run waited 4 hours for
  a verdict (`ci_service_verdict.livelock_line`; `scripts/stage0_checks.py` prints
  it on every run as a `PUSH_STAGE0_ADVISORY SERVICE_CI_LIVELOCK` line, `fired=yes`
  when it fires, `unchecked` when GitHub cannot be read).
  A pull request into `main` skips the Java suite on either of two lookups, and any
  doubt runs it: `service/` is the pinned engine tag's tree with a green Java run on
  it and the pull request leaves `service-ci.yml` alone (nexus-jh1f2 cut 6); or the
  newest develop push run with a Java verdict on the same `service/` tree,
  `service-ci.yml` and maven-cache action is green (nexus-m6m69, Sam 2026-12-20). The
  `service change detection` job prints the commit, and for the second the run, it
  relied on. A changed `service-ci.yml` therefore needs one green develop run first.
  Neither lookup compares the other files the Java job reads (the `engine-java` list
  in `scripts/gate_equivalence.py`: `CHANGELOG.md`, `docs/rdr/`, some scripts and
  fixtures). The push paths filter does not either, so a change to only those files
  never runs the suite on develop.
- **Full matrix breadth only at merge boundaries.** PRs run the full
  matrix; interior branch pushes run the minimal representative.
- **Tag cadence is a cost decision.** Batch related work into one cut.
