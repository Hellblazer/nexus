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
  Service CI may cancel on develop pushes too (Sam, 2026-12-15), behind the
  repository variable `NX_SERVICE_CI_DEVELOP_CANCEL`, which ships off: only `on`
  (any case) turns it on, and unset or anything else keeps develop's no-cancel.
  The reason is a cut's run that queued behind a superseded develop run for 48
  minutes. GitHub fires a `workflow_dispatch` only when the workflow file on the
  default branch (main) declares it, so the cut's immune run cannot exist until a
  release merges this change to main; turning the switch on is Sam's decision
  after that. This is the exception to the develop no-cancel rule, and only for
  `service-ci.yml`: its push trigger has a `service/**` paths filter, and `ci.yml`
  keeps its no-cancel develop slots (cancelling there livelocked under continuous
  pushes). A main or tag run is never cancelled. The cut dispatches Service CI on
  `TAG_SHA` (`workflow_dispatch`, group `service-ci-cut-<sha>`, never cancelled and
  never cancelled by a develop push) and accepts only that run's verdict; while
  main lacks the trigger it accepts the develop push run of `TAG_SHA`. A cancelled
  run is no verdict, neither red nor green. Livelock alarm, report mode, owner
  release: no completed develop Service CI verdict for 4 hours while runs wanted
  one, printed by stage-0 (`nexus.ci_service_verdict.livelock_line`).
- **Full matrix breadth only at merge boundaries.** PRs run the full
  matrix; interior branch pushes run the minimal representative.
- **Tag cadence is a cost decision.** Batch related work into one cut.
