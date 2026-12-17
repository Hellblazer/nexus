---
name: release
description: Use when cutting a client release (conexus on PyPI): version bump, release branch and PR, the gates before the tag, tag, publish. This skill IS the release checklist and its authority; AGENTS.md points here.
---

# Release Checklist

Follow every step, in the order of "Order: one gated sha" below. Do not skip or reorder.

**This file is the authority for cutting a release.** `.claude/rules/releases-and-engine.md` § Cutting a release and AGENTS.md point here; neither is a parallel copy. `docs/contributing.md#release-process` keeps rollback, break-glass and one-time setup. History, incident narrative and measurements that used to sit in this file are in [`docs/agents/release-gates-history.md`](../../../docs/agents/release-gates-history.md); every rule stays here. The plugin-only fast lane is in [`docs/agents/plugin-only-fast-lane.md`](../../../docs/agents/plugin-only-fast-lane.md).

## Order: one gated sha

Every gate judges one commit, the release commit, and the cut bead records it before the first gate runs. Step labels keep their old numbers; this is the order the steps run in:

| # | Steps | What happens |
|---|---|---|
| 1 | 7 | Cut the release worktree off `origin/develop` and merge `origin/main` into it |
| 2 | 0 | Engine freshness. A release that pairs with a new engine tag moves the engine pin and `tests/ddl_ceiling.toml`, once that tag is published |
| 3 | 2, 3, 4, 4a, 4b, 5 | Docs audit, the eight version targets, the changelog fold, the privacy date, the wire-ledger move to Shipped, `uv sync` and the constraints regen |
| 4 | 5a | One `chore(release)` commit holds all of it, the relay attestation included (Part 1 of the relay records it before this commit, Step 5a). Record `RELEASE_SHA` and its tree on the cut bead. A paired cut that opens its PR before the engine tag makes two commits instead, a prep commit without the pin and a pin commit after the tag, and `RELEASE_SHA` is the pin commit (rule 2 of "The go and the rules of a cut") |
| 5 | 8, 7b (push and open) | Stage 0 on the release commit (the version greps, the parity and constraints tests, the floor check, the first-run gate and the plugins static pass in one report), then push and open the release PR, so PR CI runs beside the gates and not after them. On an early-open paired cut the PR opens on the prep commit first, and stage 0 runs on the pin commit |
| 6 | 8b, 1 | The MinerU weights upload (only when the PR's `release-preflight-unique` job reports `mineru-weights-published` red; otherwise a no-op), the battery |
| 7 | 6e | Upgrade rehearsal; it carries the decisions for a release that ships a data migration. It is the one gate Part 2 of the relay (the deploy request) waits for |
| 8 | 7b (merge), 9 | Read `release-preflight-unique` and run the admin-token pins by hand, merge when the gates and PR CI are green, tag |
| 9 | 10, 11, 11b, 11c, 11d, 11e, 6f, 12, 12a | Publish, back-merge, published-bytes gates, meta-test manifest rebuild, the seed bake for the version just published, the cloud leg after the deploy, local install, curation report |

Before every gate run (stage 0, each battery leg, 6e) run this in the release worktree, and paste the sha with the gate's evidence on the bead:

```bash
: "${RELEASE_SHA:?set it from the cut bead}"
{ [ "$(git rev-parse HEAD)" = "$RELEASE_SHA" ] && [ -z "$(git status --porcelain)" ]; } || { echo "not the gated tree"; exit 1; }
```

Each Bash call starts without your variables, so read the sha from the cut bead and set it in the same call. `git status --porcelain` lists an untracked file that `.gitignore` does not cover, so such a file makes the check refuse: delete it, ignore it, or commit it (a commit voids gates, per the table below). `lab-remote` copies the worktree's HEAD and its uncommitted changes (as unstaged), so a gate that ran on a dirty tree judged bytes nobody will tag.

Why the release commit comes first. These are measured from the scripts, not guessed:

- The `wire-ledger-shipped` leg (the `release-preflight-unique` job on the PR, Step 8) is NOT-APPLICABLE until `pyproject.toml` is newer than the newest `v*` tag, so before the bump it passes over nothing; it only checks Step 4b's work on the bumped tree.
- `tests/test_engine_version.py::test_pinned_floor_is_current` reads the engine pairing from the newest released `CHANGELOG.md` section: a pin bump with no section yet is red at stage 0.
- Stage 0 (Step 8: the version greps, the parity and constraints tests, the floor check) and the PR's CI run on the release commit too, and they cost far less than a gate, so they go before the long gates: a red there is fixed like any gate red, under the table below, before 6e is started. Stage 0's `--paired-deploy` form reads the relay attestation, and Part 1 of the relay records it before the pin commit exists (Step 5a), so stage 0 never waits on 6e.
- 6e refuses a wheel whose version is already on PyPI (exit 2), so it needs the bump. 6f runs later, on the tag's tree, and reads the `## Shipped` ledger entries Step 4b writes.

The tag lands on the merge commit of the PR. When `origin/main` has no commit the branch lacks, that merge commit's tree equals the gated tree; Step 9 refuses to tag otherwise. When main has moved, merge it into the branch again and treat what it brought as a change class below.

## What a change voids

A commit made after a gate ran voids the gates its row marks. A voided gate reruns, whole, on the new `RELEASE_SHA` before the tag; the bead then names the new sha and the gates that reran. A commit that touches several classes voids the union. A partial run (`--only`, `--from-version`) is an iteration and voids nothing it did not judge, but it clears nothing either (see "Iterate, then gate").

The battery's other legs left the table with the legs (nexus-zzbtl.15): `lsg` and `dual` run in the nightly local-service workflow (a scheduled run executes from `main`, and `main`'s `local-service-gate-nightly.yml` has no `dual-embedder-gate` step until a release that carries the deep cut merges: on 2026-12-16 `origin/main` lacks it and `origin/develop` has it, so the first cut that carries it runs `tests/e2e/dual-embedder-gate.sh` by hand, which needs a Voyage key and fails without one, or dispatches the nightly from the release branch, `gh workflow run local-service-gate-nightly.yml --ref <branch>`; delete this clause once `main` has the step), `pkgup` runs at Step 11c on the published package, and the constraints resolve is PR CI's `constraints-resolve-gate`. The hand preflight left with them, and 6f runs once, after the deploy, on the tag's tree, so no commit can follow it before the tag. None of them is a column here; stage 0 and PR CI rerun on every new sha, and the column that says so is the first.

`V` = rerun. `-` = the gate does not read that input. `?` = judgment: rerun unless you can name, on the cut bead, why the changed lines are outside what the gate exercises.

| Change class | stage 0 and PR CI | mvv | plugins | 6e |
|---|---|---|---|---|
| Engine pin (`src/nexus/engine_version.py`) | V | V | V | V |
| Upgrade-path code (`src/nexus/upgrade*`, `upgrade_ladder`, `upgrade_data_move_wait`, daemon spawn env) | V | V | V | V |
| Other wheel code (`src/nexus`, and the wheel-shipped `conexus/plans`, `conexus/daemon`, `dt/scripts`) | V | V | V | ?(1) |
| `pyproject.toml` beyond the version lines, `uv.lock`, `constraints.txt`, `overrides.txt` | V | V | ?(2) | V |
| `service/` (engine source) (3) | V | - | - | - |
| `scripts/build-gate-jar.sh` | V | - | - | - |
| `scripts/check_wire_contract_pairing.py` (the ledger check; `tests/e2e/lib/cloud_leg.py` imports it) | V | - | - | - |
| `scripts/check_*.py` other than that one (the checks stage 0 and CI run; the row above is not covered by this glob) | V | - | - | - |
| Plugin surface (`conexus/` except `plans/` and `daemon/`, `sn/`, `tool-spill/`, `prose-edit/`, `marketplace.json`) | V | - | V | - |
| `tests/plugin-audience.yaml` | V | - | V | - |
| `mcpb/` | V | ?(4) | - | - |
| `.github/` (CI runs it on the PR) | V | - | - | - |
| Docs or changelog only | V | - | - | - |
| Tests only (other than the two rows above) | V | - | - | - |

A change class with no row here voids every gate. That includes any other file under `scripts/`, `tests/e2e/` aside from a gate's own files (below), and a new top-level directory.

Stage 0 and PR CI rerun on every new sha: their checks read the ledger, the changelog, the pin and the tests. Reading each column from the scripts:

- `mvv` and 6e install the tree's wheel and the pinned, published engine bytes, not the jar. `plugins` runs the four plugins' static checks and, for conexus, its hooks with the checkout's `nx` (`plugin-out-of-repo-gate.sh`'s behaviour pass), judged against `tests/plugin-audience.yaml`, so it reads the wheel's code as well as the plugin directories.
- The plugin-surface row is the plugin-only battery's own rule (`release-battery.sh --plugin-only` skips `mvv` for a diff that leaves the plugin surface; the battery has only `mvv` and `plugins`, nexus-zzbtl.15).

1. 6e reaches upgrade, init-convergence, doctor and search. `conexus/plans` and `conexus/daemon` are package data the wheel ships, not command modules (init seeds the plans; the daemon install reads its templates), so a change there is judgment on the same terms. A change to a command module they do not call is unlikely to change their verdict, but no script enforces that: name the module and the reason on the bead, or rerun.
2. The hooks run in the environment `uv run` resolves from `uv.lock`; a lock change that touches nothing the hooks import is judgment.
3. A release tree carries no engine source past the pinned tag (Step 7b), so on a release branch this class cannot stand: it means a new engine cut and the engine-pin row. The cells say what the gates read.
4. `mvv` drives the wheel and its install shapes, not `mcpb/`, but a parity test pins `mcpb/src/bootstrap.py` against its retry signature; a change under `mcpb/src` is judgment, a version-line change is not.

A change to a gate's own script, library or fixture voids that gate whatever its row says: `tests/e2e/*` and `tests/e2e/lib/*` for the leg, `scripts/upgrade_rehearsal*.py` and `scripts/upgrade_boot_writes.py` (the seeder; a change that alters what it writes bumps `SEED_FORMAT` in `scripts/upgrade_rehearsal_seed_format.py`, which is part of the seed-cache key) for 6e, `tests/fixtures/bft-to-smr.pdf` for `mvv`, `tests/e2e/plugin-out-of-repo-allowlist.txt` for `plugins`. The table covers commits. PyPI and package indexes change with time too (`mvv` reads them); a rerun for that reason is the releaser's call. The cells come from the scripts as of this commit: a gate that grows a new input changes its column, so update the row in the same change.

## Iterate, then gate

A gate run clears the tag only when it runs on the sha you mean to tag. Everything before that is iteration, and iteration is cheaper than the gate.

- While a leg or start is red, iterate on the failing part alone, on the fix branch. One battery leg: `tests/e2e/release-battery.sh --only <leg>` (its closing line reads `RELEASE BATTERY PASSED (PARTIAL: ... not a release verdict)`), or that leg's own command from Step 1. One 6e start: `lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh --from-version <start>` (it ends NOT THE RELEASE GATE). Neither clears anything.
- Start no gate run on a tree that still has a fix in review.
- Run each voided gate once, on the final sha, after the table has told you which they are.
- Battery rounds (Sam, 2026-09-06, T2 `nexus/qo7ie.36-census-feedback_test_runs_before_push`, after a day of one stale pin per hour-long gate): run the whole battery to completion and collect every red, fix once, then rerun only the reds. Each leg is its own background job, so a red at minute 25 is triaged while the rest run. A fix is a commit: the table decides which already-green legs it also voids, and those rerun with the reds in the one final run.
- Sam, 2026-12-14: "you run the rehearsal N times and another release is N + 1."

6e specifically. A gate run is every start on `RELEASE_SHA`, as the serial run or the parallel form (Sam's ruling, T2 `nexus/sam-ruling-parallel-6e-2026-12-14`; Step 6e). A red start is iterated alone: `--from-version 7.76.0` for the PCI start, `--from-version 8.2.0+engine-first` for the constructed bundle start, and so on; a start that passes that way is a trial and the gate still has to run. Do not start the gate run while any fix for a red start is in review, and finish the fixes before it, because a code change after it voids it (the table: upgrade-path code and other wheel code both mark 6e). An engine-time run of this gate is iteration (engine-release Step 5b.1 makes one only for an unpaired cut; a paired cut skips it because this run covers it); the client-time run on `RELEASE_SHA` is the gate. A development run with `--engine-jar` is iteration too. A hand `--from-version` run carries no run id and never merges, so it stays a trial; only the parts the parallel script launches under one run id clear the gate.

## The go and the rules of a cut

Sam, 2026-12-15, "approve all" (T2 `nexus/sam-ruling-release-deep-cut-approve-all-2026-12-15`, built from the design of record `nexus/release-process-deep-cut-analysis-2026-12-15`). On the 8.9.0 cut the go came about 4.4 hours before the last engine content and about 7 hours before the last client content reached develop, so the clock counted development; four release-PR CI restarts then cost two hours: a non-vacuity miss, a changelog-only commit that reran all 40 checks, a stdin race under CI load and a signal-fence failure that exists only on Linux. A run before the push is built to catch three of those four, and rule 6's carry covers the fourth only in the narrow case it states (the previous run completed green; it is off until `NX_RELEASE_PR_CARRY` is `on`, and a run cut off part way, as the 8.9.0 one was, is a full run). Eleven of the 24 release PRs since 2026-11-15 had a red first sha. The rules:

1. The go has two parts, and Sam's one go for the named release covers both; nobody asks him a second time. First, the freeze go opens the cut: the release owner reads it and records it, and both commits are frozen and green, each read on its own sha (no moving ref, no parent's verdict borrowed). The two shas are read differently: the engine `TAG_SHA` is green as the engine skill's Step 1b reads it: every latest check-run on it is `success` or `skipped`, and it has at least one check-run (`total_count` above 0, because a sha whose CI has not queued yet has none and is not green); a neutral or cancelled check-run on `TAG_SHA` refuses. Service CI is read as engine Step 2 reads it, and a `TAG_SHA` whose `service/` tree equals that of a commit with a green Service CI run counts as green. For the client side, the develop sha the release branch is cut from at Step 7 (the client has no PR head yet) is green when the picks gate's cut-point line (Step 7) reads `(green)`: the develop CI run on that sha concluded `success`, its `pytest-gate` check-run reads `success`, and, when the cut carries `service/` changes, Java is green as the engine skill reads it (a green Service CI run on an earlier commit with the same `service/` tree counts, because Service CI runs only on pushes that touch `service/`); a sha with no CI run of its own refuses, so cut at one that has one. A neutral, skipped or cancelled (superseded) check-run on it, or a report-mode leg, does not block, because such a run judged nothing. Read `TAG_SHA` by hand with `gh api --paginate "repos/Hellblazer/nexus/commits/<tag-sha>/check-runs?per_page=100&filter=latest" -q '.check_runs[] | select(.conclusion != "success" and .conclusion != "skipped") | .name + " " + (.conclusion // .status)'` (empty is green) and `gh api "repos/Hellblazer/nexus/commits/<tag-sha>/check-runs?per_page=100&filter=latest" -q .total_count` (0 is not green). Read the develop sha with the gate: `uv run python scripts/check_release_picks_green.py --release-ref <develop-sha> --base origin/main` prints the cut-point line, `(green)` or the refusal, and that line is the one reading. The check-run read it replaces is `gh api --paginate "repos/Hellblazer/nexus/commits/<develop-sha>/check-runs?per_page=100&filter=latest" -q '.check_runs[] | select(.name == "pytest-gate" or .name == "Java tests + jOOQ codegen drift guard") | .name + " " + (.conclusion // .status)'` (`pytest-gate success` must print; its Java line is absent on a commit whose push touched no `service/` file, so a missing Java line there is not a refusal, and the gate's same-`service/`-tree rule decides Java). Record both shas and the readings on the cut bead. A client-only cut has one commit, the develop sha. The script reads both shas the same way and prints one line: `uv run python scripts/check_release_go.py --tag-sha <tag-sha> --client-sha <develop-sha>` (a client-only cut names `--client-sha` alone; the develop sha must be in this clone, so fetch first). `RELEASE_GO_FREEZE_OK` means both read green; `RELEASE_GO_FREEZE_REPORT` names what did not. It is report mode (owner release, nexus-zzbtl.17): it always exits 0, so read the marker. Stage 0 runs it as the `release-go-freeze` leg when given `--release --go-tag-sha <tag-sha> --go-client-sha <develop-sha>`. The hand reading above stays valid after the script; record the line on the cut bead with the shas. Second, the tag-push go is the same go of Sam's for the named release (Step 9, `engine-release` skill Step 4): the owner pushes the client tag without asking again once the client PR head, `RELEASE_SHA`, is green on PR CI and the gates ran on it (Step 7b Part 2); that head does not exist at the freeze go, so it is never the freeze go's commit.
2. A cut is paired when a client release will pin this tag; when none will, the cut is unpaired. The owner decides which at the go and records it on the cut bead (engine-release Step 1b and Step 5b.1 read it); the client branch does not have to set the pin yet. If the client release slips (it no longer pins this tag, or it will not go out with this engine), the cut is unpaired: the engine skill then runs its unpaired-only items before the relay, the rehearsal of Step 5b.1 and the restart item of Step 3h, and it records and commits the relay attestation in the engine checkout (right after the single relay's DATA EFFECTS paste on an unpaired cut, at slip time on a slipped one, because its DATA EFFECTS paste was Part 1), before `--client-precondition` (engine-release Step 6); an attestation this branch recorded for Part 1 does not serve the engine checkout. A paired cut has no green release commit at the freeze go, because Step 0 moves the engine pin from a tag that is not published yet. It may open its PR early, on a prep commit. The prep commit is the Step 5a commit without the engine pin. It holds the eight version targets, the changelog fold, the privacy date, the ledger move to Shipped, `uv.lock` and the constraints, and the cleared `conexus/PENDING_RELEASE.md`. It lacks four things, all of which need the engine tag: the `REQUIRED_ENGINE_VERSION` move, the `tests/ddl_ceiling.toml` move from the new tag's bundle canary, the release section's pairing line for the new engine, and the relay attestation `docs/data-effect-relay/<engine-tag>.json`, which Part 1 of the relay records (Step 5a). The pairing line on the prep commit names the engine the tree still pins, because `test_pinned_floor_is_current` compares the first engine tag the newest released section names with the pin, and a section that names the new engine over the old pin is red (Step 4). What runs on the prep commit is PR CI only, beside the engine gates. Stage 0 and the battery wait: stage 0's `--paired-deploy` form cannot pass without the pin and the attestation, and a red in PR CI that only the missing pin explains waits for the pin commit (any other red is fixed on the release branch). After the engine tag is published, `--require-windows` exits 0 (Step 7b) and, when the engine range meets engine Step 5b's trigger, Part 1 of the relay has gone out and recorded the attestation in this tree (Step 5a), the pin commit adds the four things, and `RELEASE_SHA` is the pin commit, recorded on the bead when it is made. Only PR CI ran before it, so it voids no gate; it starts stage 0 and the battery, and the client half's green is judged on PR CI for the pin commit at Step 7b Part 2. A cut that opens no early PR (client-only, or a paired cut whose engine tag is already published) makes the single Step 5a commit and has no prep commit.
3. Service CI for the cut never queues behind an older develop run. At the freeze the engine cutter cancels the older develop runs and reads the verdict for `TAG_SHA` as `.claude/rules/ci-and-runners.md` (§ CI Cost Discipline, the Service CI bullet) says; the engine skill carries the steps.
4. A release fix lands on the release branch, as a commit under the table above; develop gets it from the back-merge (Step 11b). On 8.9.0 each fix went to develop first, so develop's CI ran beside the release PR's on one runner pool and half the unit shards queued about 14 minutes. A commit cherry-picked from develop (`git cherry-pick -x`) goes in only after its develop CI run is green: `uv run python scripts/check_release_picks_green.py` (Step 7) says so before every push to the release branch.
5. Develop pushes are told while release-PR CI runs. `nx ci check-hold --release-pr-ci` (the develop push script passes it) prints one `PUSH_HOLD_REPORT release-pr-ci` line for each queued or running CI run of an open `release/*` PR into main, then one `PUSH_HOLD_REPORT release-pr-ci-count` line ("release-PR CI: N release PRs, M runs examined, K in flight", so a quiet pass says it looked); the push record carries that line as `release_ci`, so a later decision to hold these pushes has data. The probe takes at most 5 s and no more than the push gate's bound leaves it, and the red hold's lines are printed before it runs. It is report mode: the push goes on, so say on the bus that release-PR CI is running and push only what cannot wait. To count what a hold would have done, list the push records and read each one's `release_ci`: `nx tuple rd board/ci/nexus-develop--push --pattern topic=nexus-develop--push --all --json | jq '[.[] | select(.dims.kind == "push") | (.body | fromjson? // {})] | {pushes: length, probed: (map(select(.release_ci != null)) | length), would_have_held: (map(select(.release_ci != null and ((.release_ci | capture("(?<k>[0-9]+) in flight").k | tonumber) > 0))) | length)}'`. A push "would have held" when its record's `release_ci` shows K in flight above 0; the denominator is the number of push records (`pushes`). A record with no `release_ci` was written by an older client or its probe was skipped (`probed` counts the rest), and a direct `git push` writes no record at all, so say that the count undercounts. The owner (colophon) brings these counts and rule 6's carry counts to halcyon, and Sam makes one enforce-or-drop decision on both; until then both stay report-only.
6. What a push to the release PR reruns. After a completed, fully green run, a changelog-only commit carries the pytest shard legs and the integration family while the repository variable `NX_RELEASE_PR_CARRY` is `on` (read it with `gh variable get NX_RELEASE_PR_CARRY`: "variable not found" means off; Sam sets it with `gh variable set NX_RELEASE_PR_CARRY --body on`, and it is unset today, so with the variable unset every push to the release PR is a full run). The lint family and the changelog readers rerun on every push. The carry needs the previous head's `pytest-gate` job to have ended `success`, with its verdict step and its whole-run step both `success`; any other previous state is a full run. A previous run that was cancelled, still running, red in any shard or lint group, or cut off part way (the 8.9.0 changelog push came 13 minutes into a run) is a full run, so a changelog push on a red or unfinished run is not cheaper. While the variable is off, every push to a release PR still records what the carry WOULD have done (shadow mode: the step summary and the artifact `carry-shadow-<head sha>`, one JSON line with `head`, `before`, `would_carry`, `carried`, `rerun`, `reason`, `run_id` and `run_attempt`; report only, nothing reads it, no job changes). To count the records: the denominator is every `pull_request` run of `ci.yml` on a `release/*` branch except the run that opened the PR (`gh api --paginate "repos/Hellblazer/nexus/actions/workflows/ci.yml/runs?event=pull_request&per_page=100" -q '.workflow_runs[] | select(.head_branch | startswith("release/")) | [.head_branch, .run_number, .id, .run_attempt] | @tsv'`; the run that opened a PR is the earliest run on each `head_branch`, the lowest `run_number`, and each later run is a `synchronize`), because a run with no record is a gap to report and not a miss to drop. The `carry-shadow-*` artifacts expire after 30 days, so count inside that window. List the records with `gh api --paginate "repos/Hellblazer/nexus/actions/artifacts?per_page=100" -q '.artifacts[] | select(.name | startswith("carry-shadow-")) | .name'` and read one with `gh run download <run id> -n carry-shadow-<head sha>`. For each record with `would_carry` true at head N, read head N's jobs through the record's own `run_id` and `run_attempt`, not its check runs: a check run has no `run_attempt`, and `filter=latest` hides a red that a rerun cleared. Use `gh api --paginate "repos/Hellblazer/nexus/actions/runs/<run_id>/attempts/<run_attempt>/jobs?per_page=100" -q '.jobs[] | select(.conclusion == "failure") | .name'`. Count a miss when a conclusion of `failure` is on any unit named in the record's `carried`, or on `pytest-gate` when the whole-run fan-in is the red step. That is a would-carry run that failed later, the count that matters. A red in the lint family or in the changelog readers (`pytest (carry: changelog readers, Python 3.12/3.13)`) is not a miss, because those rerun on a carry. A head N that the next push cancelled carries no information: its jobs judged nothing, so it is neither a miss nor a pass; report it apart. Report four numbers: runs in the denominator, records found, `would_carry` true, and would-carry runs that failed at N. Decision point: after 5 `synchronize` records or at the next client release, whichever comes first, the owner (colophon) brings the carry's counts and rule 5's hold counts to halcyon, and Sam makes one enforce-or-drop decision on both. Until then both stay report-only. Expect `would_carry` near zero: a note that comes after the gates never lands as a release-branch commit (below), so a green previous run followed by a changelog-only push is a case this process avoids. The paths the carry allows (`scripts/release_pr_carry.py`) are `changelog/unreleased/*.md`, `CHANGELOG.md` and `conexus/CHANGELOG.md`. Any other path, a `tests/` file included, gets the full run, because a changed test file moves the shard partition; a tests-only fix therefore costs a full CI run, which rules 7 and 8 exist to prevent. A note that comes after the gates (a release-note line, a caveat) goes in the GitHub release body and in the back-merge, never in a new release-branch commit. `gh release edit --notes-file` replaces the whole body, so build the file from the body the release has (`gh release view vX.Y.Z --json body -q .body > notes.md`, once Step 10 has created the release), add the note, then run `gh release edit vX.Y.Z --notes-file notes.md`.
7. Run the picks gate, then what the diff reaches, before every later push to the release branch: `git fetch origin develop main`, then `uv run python scripts/check_release_picks_green.py --release-ref HEAD --base origin/main --develop origin/develop` (exit 0 before the push; a refused pick waits for its develop CI run), then `lab-remote -- uv run python scripts/watched_pytest.py --stall 180 --status affected.json -- uv run pytest -n auto $(uv run python scripts/select_affected_tests.py --base origin/develop)`, the selection AGENTS.md's quick start gives, with the release branch's own diff over develop (the bump, the fold, the fix). The red first shas of the 24 were text pins of this skill, of changelog fragments and of hook floors, and load-timing flakes; the selection finds the first kind.
8. Stress a new or changed test file before it is pushed (nexus-zzbtl.8). Run each such `tests/**/test_*.py` file 25 times on a Linux lab host (`lab-remote --host chas! -c lab-4c8g`), under `-n`, with 16 busy loops loading the host and `NX_TEST_SIGNAL_FENCE=fail`; then once in the CI shape: the integration-marked files with their optional tool (codex) off `PATH`, their junit fed to `scripts/assert_integration_affected_ran.py`. The signal fence reads `/proc` and counts a test's own grandchild kill as foreign only on Linux, and `lab-remote` can place a class on hellmini (macOS), so pin the host. The 8.9.0 failures were of the kinds this run is built to catch: an integration test that was vacuous without its tool, a stderr race that failed 1 run in 25 under load, a stdin EOF under CI load and a Linux-only fence. The push gate's stress leg reports and never refuses a push (report mode); only the proof, produced before the push, shows the run happened.

The script is `scripts/stress_new_tests.py` (nexus-zzbtl.8). It needs a clean checkout at the tip, the lab copy warmed and the engine jar built in it, because its proof records the engine substrate and is refused when that was `NX_TEST_T2_SUBSTRATE=none`; the push gate's `PUSH_CHECK_REPORT stress-new-tests` line prints the three commands (warm the copy, build the jar, run the stress). The run:

```bash
lab-remote --host chas! -c lab-4c8g --fetch stress.json -- uv run python scripts/stress_new_tests.py --base origin/develop --tip HEAD --proof stress.json
```

When the range adds or changes a test file that carries integration tests, add `--max-minutes 60`:

```bash
lab-remote --host chas! -c lab-4c8g --fetch stress.json -- uv run python scripts/stress_new_tests.py --base origin/develop --tip HEAD --proof stress.json --max-minutes 60
```

The script's limit is 30 minutes for the whole loop, and an integration file adds about 80 s a run (the engine substrate boot under load), so 25 runs do not fit. A run that reaches the limit writes the state `partial`, which no gate accepts; the script raises the limit to 60 itself when a stressed file has integration tests, and the flag makes that visible on the command line. A `partial` proof names the file that took the most time: rerun with a higher `--max-minutes`, or stress fewer files.

A loaded run that executes no test is red whatever pytest exited, a range whose files collect nothing with no mark to say why is red, and a run on a host that is not Linux is a rehearsal no gate accepts. A file every selection leaves out because of a mark (lint, slow, quarantine) is named in the proof as not stressable. The push gate's `stress-new-tests` leg is report mode, owner release: a push that adds or changes tests with no proof for the tip's tree prints the report line and goes on, and an accepted proof prints `PUSH_PROOF_ACCEPTED`. A push that adds or changes no test file has nothing to stress. The stress run may be skipped only with a stated reason recorded on the cut bead (for example: the host pool stayed full and the push is a text change no test file reads); a skip with no reason is a missed step.

## Rulings this skill carries

The Sam rulings found that the steps rely on (T2 was searched for each row; "none found in T2" means the search found no record). "Standing" holds until Sam moves it; "one cut" was a decision for that cut. Entries cite the T2 project `nexus` unless noted.

| Ruling | T2 title or source | Date | Standing | Step |
|---|---|---|---|---|
| The pin is one engine identity, not a minimum (Sam; older records say Hal) | `engine-release` skill, `docs/agents/engine-service-release.md` | 2026-07-15 | standing | 0 |
| First-run UX gate: no cut with an untriaged first-run finding | `nexus/first-run-ux-triage` (the record) | 2026-11-10 | standing | 8 |
| Rehearse a change to the cut machinery in isolation; build the missing rehearsal, do not file it | memory `feedback_release_and_develop_ci` | 2026-08-30 | standing | 7 |
| A peer's held-back finished item goes to Sam in one line at the cut announcement | memory `feedback_release_and_develop_ci` | 2026-10-25 | standing | 7 |
| No lint bucket in the cut's hand checks; no hand unit suite and no integration family in the battery | `nexus/release-pipeline-audit-2026-11-10` (nexus-jh1f2 audit, cuts 3 to 5) | 2026-11-10 | standing | 8, 1 |
| Paired-acceptance rows are advisory | none found in T2 | 2026-09-04 | standing | 1 |
| Battery rounds: collect every red, fix once, rerun the reds | `nexus/qo7ie.36-census-feedback_test_runs_before_push` | 2026-09-06 | standing | 1, iterate |
| Formula-PDF check on the candidate wheel before the tag | `nexus/sam-ruling-855-go-2026-11-21` | 2026-11-21 | standing | 1, 11c |
| 6e is blocking; the seven limits (10 s silence, three `nx upgrade` ceilings, doctor, search, package upgrade) | nexus-f3yqd.5, relayed by halcyon (none found in T2) | 2026-11-10 | standing | 6e |
| The seed cache is on by default and a run that uses it is the gate | by dialog in halcyon's session; the work is recorded in `nexus/6e-seed-cache-proof-2026-11-16` | 2026-11-16 | standing | 6e |
| Pre-PCI rung line of 420 s, report only | nexus-518aj (none found in T2) | 2026-12-10 | standing | 6e |
| Count a stamp-wait red as passed (item 1); release note and a 600 s ceiling (item 2) | `nexus/sam-ruling-870-step6e-2026-12-07`; scope: `nexus/sam-ruling-870-stamp-wait-exemption-scope-2026-12-14` ("only") | 2026-12-07, 2026-12-14 | one cut (8.7.0); it does not carry to later cuts and the live 6e text no longer states it | 6e |
| PCI keep check judges from the stop (item 3); rerun the 7.76.0 start (item 1) and fix the search wait before 8.8.0 (item 2) | `nexus/sam-ruling-880-step6e-2026-12-14` | 2026-12-14 | item 3 standing; items 1 and 2 one cut (8.8.0) | 6e |
| 1200 s for every start's `nx upgrade` (item 1); the engine's autovacuum fix goes in the next engine cut (item 2) | `nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14` (supersedes `nexus/sam-ruling-880-776-ceiling-2026-12-14`) | 2026-12-14 | item 1 standing until moved; item 2 one cut | 6e |
| Local data-move pace near 0; a measured run before the tag | `nexus/sam-ruling-880-local-move-pacing-2026-12-14` | 2026-12-14 | pace standing; the measured run is the cut that ships it, and 6e records it | 6e |
| The 6e gate may be per-start runs on different hosts whose verdicts a merge combines | `nexus/sam-ruling-parallel-6e-2026-12-14` | 2026-12-14 | standing | 6e |
| Iteration: "you run the rehearsal N times and another release is N + 1" | halcyon's session (none found in T2) | 2026-12-14 | standing | iterate |
| Cloud leg in an announced window, test tenant only (run once, after the deploy, since 2026-12-15) | `nexus/sam-ruling-cloud-leg-and-test-seats-2026-11-19` | 2026-11-19 | standing | 6f |
| The plugin ledger check (pinned-tag freshness, `conexus/PENDING_RELEASE.md`) blocks a PR into main; `NX_LEDGER_MODE=block` rests on it | `nexus/sam-ruling-rdr258-plugin-ledger-release-gate-2026-11-27` | 2026-11-27 | standing | 7b |
| Plugin-only lane: no hand unit suite, PR opens before the battery | `nexus/sam-ruling-fast-lane-trim-2026-11-18` | 2026-11-18 | standing | fast lane |
| One version across sessions; a restart keeps names; ready replies are one-way; no `uv cache clean` | memory `feedback_release_and_develop_ci` § coordinated_upgrade_restart | 2026-10-22, 10-31, 11-19 | standing | 12 |
| The releaser is Sam; his go for a named release lets the AI push that release's tags | `engine-release` skill Step 4 | standing | standing | 9 |
| Release process deep cut: stage 0, no hand preflight, no source.sha PR, no pre-tag cloud leg, two battery legs, the canary at 11c, the migration branch step inside 6e, and the ruling's process rules 1 to 5, which are rules 6, 7 and 8, Step 8, rules 1 to 3 and rule 5 of "The go and the rules of a cut" in that order (rule 4 there is the design's release-branch rule) | `nexus/sam-ruling-release-deep-cut-approve-all-2026-12-15` (Sam's "Approve all" of `nexus/release-process-deep-cut-analysis-2026-12-15`) | 2026-12-15 | standing | the go, 8, 1, 6e, 6f, 11b, 11c |
| A paired cut with a schema change waits for 6e before its deploy relay goes out | `nexus/sam-ruling-engine-skill-legb-relay-2026-12-16` | 2026-12-16 | standing | 6e, 9 |
| The wider trigger (engine Step 5b's: a changeset or a data-shape change) and the split into Part 1 (the DATA EFFECTS table and its attestation, which does not wait for 6e) and Part 2 (the deploy request, which does) | halcyon (coordinator), under Sam's approve-all of the deep cut (`nexus/sam-ruling-release-deep-cut-approve-all-2026-12-15`); not in Sam's ruling above | 2026-12-16 | standing | 5a, 6e, 9 |
| The six-item package it folds in: stage 0 report-all, census rows without lines, gate equivalence, the meta-test manifest rebuilt and its staleness alarmed | `nexus/sam-ruling-release-process-cuts-2026-12-15` | 2026-12-15 | standing | 8, 11b, 11d |

## Steps

**Numbering note.** Cleanup step 11 (nexus-0r1uz) removed Step 1c, Step 6, Step 6b and Step 6c with the scripts they ran, and the 2026-12-15 deep cut removed three more steps and put the cheap checks of the old Step 8 and the old preflight into stage 0 (the history file names each and why); the numbers were left as they were, and Step 8 now names stage 0. The battery is two legs: the fresh-install MVV (mvv) and the plugin out-of-repo gate (plugins); it runs no preflight (nexus-zzbtl.15: lsg and dual run in the nightly local-service workflow, pkgup's published form at Step 11c, the constraints resolve in PR CI). Steps that remain, in the order they run (the Order table above is the same list, and a test keeps the two equal; 7b appears twice, its push-and-open half and its merge half): 7, 0, 2, 3, 4, 4a, 4b, 5, 5a, 8, 7b, 8b, 1, 6e, 7b, 9, 10, 11, 11b, 11c, 11d, 11e, 6f, 12, 12a.

**RDR-237 prerequisite (the release that first carries MinerU-only extraction).** That release (every PDF through MinerU, the old extractor removed, no default-on MinerU end-to-end check in PR CI) has one more prerequisite, checked before Step 1 and not discovered at Step 11c: the RDR-237 Minimum Viable Validation (nexus-tr1rj.6, real MinerU on the laptop and chas, numbers in T2 `nexus_rdr/237-mvv-<date>`) must be done and its bead closed before the tag. After the publish, Step 11c's formula-PDF check on the published bytes is required as well (default-on; a skip needs a recorded reason). Later releases need only Step 11c's check.

### Where to run the battery

In the release worktree, on the release branch, never in the shared primary checkout. `docs/agents/worktrees.md` (the reference copy of AGENTS.md § "Worktrees: one session, one worktree") rule 4 carries the reason and the incident: rule 9 fast-forwards the primary on every push to `develop`, and a tree that moves mid-battery changes what the remaining legs build and gate. Step 7 cuts that worktree first, so every gate builds and judges the tree that ships.

### 7. Cut the release branch (first; the PR and merge are Step 7b)

Per the marketplace-pinned-source playbook (also used by `Hellblazer/palinex`), release commits go through a PR: CI gates the bump before it lands on main, with no direct-to-main exception. Base the branch on DEVELOP, not main: a release PROMOTES develop's accumulated state to main (CLAUDE.md: "releases promote develop to main via merge"), and a branch off main would omit develop's unmerged fixes. The primary checkout keeps develop checked out and is never edited or switched (AGENTS.md worktree rules 2 and 3), so the branch lives in its own linked worktree cut off `origin/develop`, with no checkout of develop.

```bash
git fetch origin develop main
# Read develop's tip CI before cutting on it; a red is diagnosed first, never carried into the release PR (7.46.0: fix, rebase, force-push, second PR cycle).
gh api repos/Hellblazer/nexus/commits/$(git rev-parse origin/develop)/check-runs --jq '.check_runs[] | [.name, .conclusion] | @tsv'
# Run the next two lines FROM THE PRIMARY: the relative path ../nexus-wt is the
# primary's sibling directory and resolves nowhere else (from another worktree,
# spell the primary's absolute path):
git worktree add -b release/vX.Y.Z ../nexus-wt/<session>-release origin/develop
cd ../nexus-wt/<session>-release   # everything below runs here

# PRE-MERGE MAIN FIRST (added 2026-07-04, learned on v6.3.1): a release branch
# based on develop ALWAYS conflicts with main's release-only files (the eight
# bump targets from Step 3, both changelogs, the engine pin) because release
# bumps land on main and never merge back to develop. GitHub cannot build the
# PR merge ref while CONFLICTING, so PR checks silently never run ("no checks
# reported"): the conflict must be resolved BEFORE the bumps, or you resolve
# it under pressure post-PR. Resolve by construction:
git fetch origin main
git merge origin/main   # resolve: changelogs = union (fold main's released
                        # sections in, verbatim; verify with a diff of the
                        # section against origin/main, not by eye: a truncated
                        # fold is silent history loss); everything else will be
                        # re-bumped in Step 3 anyway. Then run `uv sync`.
```

Also expect develop's manifests and engine pin to be OLDER than the last release (they were never bumped on develop): Step 3 bumps from whatever is present, so bump by pattern, not by exact-previous-version string match.

**After any cherry-pick or merge into the release branch and before its first push, run the picks gate** (nexus-zzbtl; on 8.10.2 picks went in before develop CI had run on them, release-PR CI went red and the preflight and battery reran, 0.7 to 1.2 h). Fetch first and pick with `-x`, so each pick names its develop commit: `git fetch origin develop main`, `git cherry-pick -x <sha>`, then `uv run python scripts/check_release_picks_green.py --release-ref HEAD --base origin/main --develop origin/develop`. It judges the cut point once (the develop commit the branch was cut from needs a develop CI run of its own, green, with `pytest-gate` and, when the cut carries `service/` changes, Java read by `service/` tree as the engine skill reads it) and covers every commit behind it with that verdict. Each commit after the cut point is mapped to its develop twin and judged against the develop commit that covers it: a green develop CI run, and nothing in the release that CI at that commit did not test. It names each refused sha and why; exit 2 means gh or git could not be read, which is never a pass (a pick whose source sha this clone lacks says to fetch). A commit written on the release branch is listed as release-only and judged by release-PR CI. The remedy by reason:
- no covering run yet, or in progress: wait for the develop run, then run the gate again.
- red: rerun that develop run, or fix on develop and pick the fix.
- release carries content CI at D did not test (a develop revert, or a later commit that rewrote the pick): re-pick at a develop commit that has a green run, or wait for one.
- pick from a commit not on develop: land it on develop first.
- the cut point has no CI run of its own: cut at a commit that has one.
- Java job missing or not green: wait for, or fix, Service CI on that `service/` tree.

**When this release changes the cut or release machinery itself** (`release.yml`, the cut and floor scripts, the battery), rehearse the whole flow end to end in isolation before the real run: a fake target (bare origin, fork, container) with the real scripts and CI's real checkout shape (depth-1, explicit tag fetches, event payloads, `GITHUB_ACTIONS` set), with the source's uncommitted work committed into the sandbox so fixes are rehearsed before they land. A rehearsal that passed on a full clone has not rehearsed CI. When you find the gap, build the rehearsal now; do not file it (Sam, 2026-08-30, after the RDR-197 cut refused three times). Source: memory `feedback_release_and_develop_ci` § release_and_ci_mechanics.

**At the cut announcement, list every finished item a peer is holding back from this release, and ask Sam in one line whether each ships now (pulled in before the cut) or waits.** Never accept a hold silently: what ships is Sam's call, and a peer's caution about merge conflicts is a reason to sequence the work, not to drop it from the release. A plugin-only item that waits can still ship after the client tag through the Plugin-only fast lane below: offer that. The retired `plugin-vX.Y.Z-n` tags are not an option; do not revive them. Source: memory `feedback_release_and_develop_ci` § peer_holdouts_from_a_release_go_to_sam.

### 0. Engine-freshness gate (PREREQUISITE — the two-lifecycle check)

The Java **engine-service** is a SEPARATE release artifact from this PyPI release: its own `engine-service-vX.Y.Z` tag fires `engine-service-release.yml`, version is tag-stamped (no manifest bump), and it is **decoupled from the luxe6 / RDR-155-P4a develop release boundary**. This PyPI release pins ONE engine IDENTITY, `REQUIRED_ENGINE_VERSION` (`src/nexus/engine_version.py`) — the engine the release was built and gated with, installed on EVERY path (fresh init AND upgrade). It is NOT a compatibility minimum and NOT a range (Hal directive 2026-07-15). `PINNED_SERVICE_TAG` (`src/nexus/daemon/binary_install.py`, the exact tag a fresh local `nx init` install downloads) is DERIVED from it, not an independently hand-typed literal — there is no floor/exact split to reason about, bumping the one constant moves both together, by construction.

**This is a BLOCKING command, not a prose eyeball-check** (nexus-i5c2u):

```bash
uv run python scripts/check_engine_release_floor.py
```

If it exits non-zero, STOP — do not proceed with the PyPI release. The gate fails in TWO directions and the remedy differs:

- **cloud BEHIND the pinned identity** → EITHER conexus has not deployed it yet (surface the deploy relay and wait), OR this is a **PAIRED release** (Sam's directive 2026-08-02, older records say Hal: the floor bump rides the SAME release as the engine's deploy, and the deploy relay fires at client-tag push, parallel with the PyPI publish — see .claude/rules/releases-and-engine.md § Engine-service release). For a paired release, cloud-behind is the EXPECTED pre-tag state ONLY on the non-additive branch — when every wire-ledger entry this release ships leads with `[additive]` (Step 9 runs `--client-precondition ... --release vA.B.C` in the release tree, which also reads this release's Shipped entries), prefer deploying the engine BEFORE the client tag (nexus-1emxn; Step 9 carries the branch decision) and this state never arises. Otherwise mechanized via `--paired-deploy` (nexus-k1c08):
  ```bash
  uv run python scripts/check_engine_release_floor.py --paired-deploy engine-service-vX.Y.Z
  ```
  Name the EXACT tag this release pairs with — never a guess. The flag accepts a below-floor cloud solely where that tag independently verifies as (a) a published, non-draft GH release carrying the `nexus-service-linux-amd64` asset (`gh release view` — a missing/failing `gh` fails the gate, it does not pass it), (b) exactly equal to `REQUIRED_ENGINE_VERSION`, (c) the newest published `engine-service-v*` tag, and (d) authored within 72h (`--paired-tag-max-age-hours` to override); the wire-contract ledger and the DATA EFFECT relay must also pass. Any single miss stays red with a named reason — this is a stricter, mechanized check, not a looser one. A paired cut that slips past 72 h and still pins this tag needs `--paired-tag-max-age-hours <h>` (hours) on the command above, or the unpaired declaration (rule 2 of "The go and the rules of a cut"), which is for a client release that no longer pins this tag or will not go out with it. Stage 0 takes the same flag and forwards it to its `release-floor` leg: `uv run python scripts/stage0_checks.py --release --base "$(git merge-base origin/develop HEAD)" --paired-deploy engine-service-vX.Y.Z --paired-tag-max-age-hours <h>` (Step 8 has the rest of the command); without the flag that leg stays red on age. On acceptance it prints an explicit "PAIRED MODE" acknowledgment naming both versions and the POST-TAG VERIFY obligation. Do that verify: once the deploy lands, re-run the SAME command WITHOUT `--paired-deploy`. A still-behind cloud at that point is real drift, escalate loudly, do not re-arm the flag to silence it.
- **a gated engine tag was never pinned** (`REQUIRED_ENGINE_VERSION` behind the newest published tag) → bump `REQUIRED_ENGINE_VERSION` to that tag (this alone also moves `PINNED_SERVICE_TAG`). This is the local-install delivery failure: cloud users get the deployed engine regardless, local-mode users get ONLY what this constant names, so an unpinned tag reaches nobody. When the unpinned tag carries engine halves of features whose CLIENT halves ship in THIS release, the bump into this release is mandatory, not optional — floor-lag ships a client whose pinned engine lacks the engine halves of its own features (the 7.1.0/v0.1.62 inversion).
- **the release bumps `REQUIRED_ENGINE_VERSION`** (the bullet above, or any pin move) → read the `bundle-canary` job of that tag's engine release run (`gh run list --workflow=engine-service-release.yml --branch=<tag> --limit 1`, then `gh run view <id> --json jobs` and the job's summary; a call is a job of that run, and `gh run list --workflow=engine-bundle-canary.yml` shows only hand dispatches) and carry its measured count into `tests/ddl_ceiling.toml` `[python_unit] migration_ddl_per_worker` in the release commit, with the reason (the bundle's PostgreSQL or pgvector change, from the summary) in the commit message; a canary warning "changes migration DDL from P to T" names the new value T. No such job (the tag predates the canary): dispatch it by hand (`gh workflow run engine-bundle-canary.yml --ref develop -f tag=<tag>`), never while a `bundle-canary` job is running; the release PR's CI is otherwise the first to measure the new bundle (conexus 8.3.0, 2431 to 2578).

Re-run (without `--paired-deploy`) until it exits 0 — including the post-tag verify for a paired release.

`release.yml`'s own copy of this gate runs `--paired-deploy-auto` (nexus-gc9ir) instead of bare — it derives the candidate tag from `REQUIRED_ENGINE_VERSION` itself and only engages the paired-acceptance path when the cloud is actually below floor, so the workflow no longer red's during a paired release's expected parallel-deploy window. This pre-tag human invocation still uses the explicit `--paired-deploy <tag>` form above — name the tag deliberately here, where you already know it.

**The core tradeoff:** paired acceptance (either flag) proves the engine TAG is legitimate — it does not prove the deploy has actually landed. That's an accepted gap, and no automation backstops it: the only check that the deploy landed is the human POST-TAG VERIFY (re-run `check_engine_release_floor.py` bare once the deploy lands, as the acceptance message directs). See `check_engine_release_floor.py`'s module docstring for the full statement.

**Known CI-side failure mode, no bypass by design:** the workflow's `--paired-deploy-auto` invocation has no bypass flag, so a non-additive `docs/wire-contract-pending.md` `## Unshipped` entry fails that step CLOSED during a paired release, before the tag/cloud checks even run — correctly, do not ask for a CI-side bypass. **Re-running the SAME tag via `workflow_dispatch` does NOT fix this** (nexus-55r6o) — the checkout pins the tag's immutable tree, and the ledger check reads the ledger off that same frozen tree, so a same-tag retry re-reads the identical blocking entry and fails identically. Real remedy: (a) cut a FRESH client tag whose tree carries the ledger fix (a new release, not a retry of the failed one), or (b) implemented (nexus-55r6o): ci.yml's `release-ledger-gate` job runs the identical ledger-only check (`check_engine_release_floor.py --ledger-only`) on EVERY PR targeting main, before any tag exists — not narrowed to `release/*`-named branches, so a hand-named branch promoting to main is covered too. **This is mechanically MERGE-BLOCKING, not advisory:** the job is wired into `pytest-gate`'s `needs:`, and `pytest-gate` is main's actual required branch-protection check — a release PR with a blocking entry fails CI on Step 7 and cannot merge, no separate GitHub repo-settings change needed. Because the ledger this job reads is repo-GLOBAL, this is deliberately broad friction: a single non-additive `## Unshipped` entry blocks EVERY PR to main, not just the eventual release PR, until its client half ships or a human edits the ledger — intended, matching the ledger's own philosophy of surfacing an unshipped both-halves commit as a standing risk, not a tag-time surprise. `--ledger-only` judges `## Unshipped` only, on every tree. On a release tree Step 4b has moved this release's own entries to `## Shipped`, so its count line reads `0 Unshipped examined; N Shipped for vX.Y.Z, judged at Step 9`, and that 0 is a real answer: on the release PR a non-additive entry of this release is the client half shipping, which is the expected state, not a fault. Step 9's `--client-precondition` command with `--release` is the one check that judges those entries, from `RELEASE_SHA`, where the paired branch is chosen (halcyon (coordinator), 2026-12-16, under Sam's approve-all of the deep cut).

Supplementary context (useful when deciding whether recent `service/` work is cloud-relevant, but the script above is the actual gate):

```bash
git tag -l "engine-service-v*" | sort -V | tail -1          # last engine tag
git log --oneline <last-engine-tag>..HEAD -- service/        # cloud-relevant drift?
```

1. Confirm the pinned engine tag is (a) cloud-DEPLOYED and (b) cloud-GATED (recall + hybrid parity, xr7.8.9-style) — read the authoritative bead + conexus bus, **not memory** (cross-repo gate state goes stale fast: 2026-06-26 a `luxe6` condition had been cleared a week earlier than memory implied).
2. If `service/` has drifted with cloud-relevant changes (pooler/RLS, pgvector, catalog conformance, aspect queue, batch endpoints), cut a fresh engine FIRST — see **`docs/agents/engine-service-release.md`** — bump `REQUIRED_ENGINE_VERSION` to it IN THIS release (this alone also moves `PINNED_SERVICE_TAG` — nothing else to bump), gate the release battery against that engine, and arm the deploy relay to fire at client-tag push, parallel with the PyPI publish (paired-release choreography; send the relay to the conexus instance DIRECTLY — tuple mailbox or cross-session `SendMessage`, both reach it — and never frame the cross-instance deploy as autonomous: a relay carries the tag, the gate evidence and what changed, never authorization. The engine cut is NOT luxe6-gated, so refreshing it never blocks on the develop boundary, and it is never blocked by client-release preconditions either — those gate the DEPLOY, and pairing satisfies them the instant the client tag exists.
3. The engine cut itself: full `service/` suite green on the tagged commit (confirm the `service/` tree equals a green-`service-ci` commit — the Java CI `Java tests + jOOQ codegen drift guard` is a required check on `main` and `develop`, so a PR into either is gated on it, but a direct push to `develop` is not and a run can be cancelled or time out, so verify the tree), then Sam pushes `engine-service-vX.Y.Z`, or the AI does on Sam's go for the release (`engine-release` skill Step 4).

Run on the release branch (Step 7 has cut it). Whatever this step moves (`REQUIRED_ENGINE_VERSION`, `tests/ddl_ceiling.toml`) goes into the Step 5a release commit (into the pin commit, on a paired cut that opened its PR early), so stage 0 and the legs judge the pin they ship. The gate here reads the cloud and the tags, and is run again at Step 7b before the PR and after the tag.

### 2. Audit docs against changes since last tag

```bash
git log --oneline v<prev>..HEAD
```

Cross-walk against:

- `docs/cli-reference.md` (CLI flags added / changed / removed)
- `docs/architecture.md` (module map, post-store hook contracts, T2 schema)
- `README.md` (user-visible drift)

Update any drift before bumping version. Doc audit is what catches "we changed the wire format but forgot to document it."

### 3. Bump version in ALL EIGHT bump targets

CI enforces parity on all but one of these (`conexus/PENDING_RELEASE.md` is a drift ledger, not a version field — see `.claude/rules/releases-and-engine.md` § Release cadence policy rule 6 and Step 3 below for the exact enumeration these agree on, nexus-smsau 2026-09-27). Missing any one of the seven CI-enforced ones fails the marketplace-version-matches-pyproject test, the marketplace-source-ref-matches-pyproject test, the mcpb-manifest-version-matches-pyproject test, the every-plugins-own-plugin-json-version-matches-pyproject test (covers BOTH conexus and sn, plus any plugin added later — no longer sn-only), or the uv-lock-version-matches-pyproject test.

- `pyproject.toml`: `version = "X.Y.Z"` (canonical source of truth)
- `mcpb/pyproject.toml`: `version` **and** the `conexus>=X.Y.Z` dependency pin (bare `conexus`, no extra, the same distribution the plugin's `nx-mcp` runs from: the engine embeds T3, so the `[local]` extra the bundle once pinned only fetched a second bge copy; `tests/test_plugin_structure.py::test_mcpb_pins_bare_conexus` enforces the bare pin and that it tracks the version.)
- `mcpb/manifest.json`: `version`
- `.claude-plugin/marketplace.json`: **`plugins[].version` for every plugin the file lists** (today conexus, sn, conexus-tool-spill and conexus-prose-edit; a loop, not a fixed set)
- `.claude-plugin/marketplace.json`: **`plugins[].source.ref` for every plugin the file lists** — must be `"vX.Y.Z"` (the tag form). Easy to forget. This is what decouples installed users from main HEAD: plugin installs follow the pinned tag, not whatever main currently is. **CRITICAL: nexus-mkj6u 2026-05-23**
- `uv.lock`: `version` — pinned exact versions the release publishes from
- every plugin's own `<plugin>/.claude-plugin/plugin.json`: `version` (today `conexus/.claude-plugin/plugin.json`, `sn/.claude-plugin/plugin.json`, `tool-spill/.claude-plugin/plugin.json` **and** `prose-edit/.claude-plugin/plugin.json`; the directories are `tool-spill/` and `prose-edit/`, the plugins `conexus-tool-spill` and `conexus-prose-edit`; bump each file the marketplace lists; `test_every_plugins_own_plugin_json_version_matches_pyproject` loops over all of them, so a plugin added there is covered with no test edit)
- **Verify both plugin clients, and render the Codex marketplace for the new version.** After the version and Claude pins agree, run `uv run python scripts/build_codex_plugins.py`. This renders `.agents/plugins/marketplace.json` and the three `codex/` packages with every plugin's `ref` at `vX.Y.Z`. The file is tracked on develop and must land on main in the release PR with the new pins: the site tells users to run `codex plugin marketplace add https://github.com/Hellblazer/nexus.git`, which reads main's default branch, so a catalog left at the old tag installs the old release. Stage `.agents/plugins/marketplace.json`, `codex/conexus`, `codex/sn` and `codex/conexus-prose-edit` and run `uv run python tests/e2e/dual_host_delivery.py` with both CLIs installed. See [dual-host delivery](../../../docs/agents/plugin-release-channel.md). Order: before the tag exists, the build's ref check finds no `vX.Y.Z` in the clone, says so on stderr and renders (`--skip-ref-check` says the same without the note; use it only when a stale local `vX.Y.Z` tag from a failed cut exists). After the tag is pushed, the post-tag check in Step 9 is the proof that the tag carries `codex/`. `tests/test_codex_distribution.py::test_the_committed_codex_catalog_pins_the_release_version` fails the PR if the catalog's version, ref or path was left at the old release, and the byte comparison of a fresh render against `codex/` fails if a package file was not regenerated.
- **Codex install gate (BLOCKING, by hand, pre-tag).** CI hosts have no Codex CLI, so `tests/test_codex_install_gate.py` skip-passes there and nothing in CI runs the gate against a real Codex. Run it on the laptop in the release worktree before Step 7, with the ChatGPT app's bundled CLI: `PATH=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin:$PATH NX_CODEX_GATE_REQUIRED=1 uv run pytest -o addopts= -m integration tests/test_codex_install_gate.py` (`NX_CODEX_BIN=<path>` names a CLI that is not on PATH; `NX_CODEX_GATE_REQUIRED=1` turns an absent CLI into a failure instead of a skip). Paste the gate's counts (plugins installed, skills listed, servers started, tools measured) into the release record; a pass with a skipped test is not a pass. Installing Codex on a CI host is Sam's decision, not a release step.
- `conexus/PENDING_RELEASE.md`: **empty the pending list.** Not a version field (nothing here equals `X.Y.Z`) — a drift LEDGER. Advancing `source.ref` is exactly what makes those plugin changes live, so the ledger's entries stop being pending at this step. `tests/test_plugin_release_drift_ledger.py` FAILS on a stale entry, so a forgotten clear blocks the release rather than rotting silently. The list you are deleting is also the honest "what becomes active in this release" note for the CHANGELOG (nexus-mk3tw / the 2026-07-25 inert-guard incident: three guards were merged, closed as "mechanized", and protecting nothing because the pin had not moved).

Do not add `plugins[].source.sha`: the post-merge pin PR that carried it is deleted (2026-12-15, the history file says why), and the release commit's sha does not exist before the merge.

**Engine-service pin (conditional 9th target — nexus-3rq00).** The Python/Java boundary rides one more constant that sits OUTSIDE the seven-manifest parity gate: `PINNED_SERVICE_TAG` in `src/nexus/daemon/binary_install.py`, the `engine-service-vX.Y.Z` release this build auto-installs. It is DERIVED from `REQUIRED_ENGINE_VERSION`, so it is never hand-edited (it was, before the derivation): moving the engine identity moves the pin by construction. Two invariants the `TestEnginePinParity` test enforces: (1) `PINNED_SERVICE_TAG`'s numeric version must be `>= REQUIRED_ENGINE_VERSION` (`src/nexus/engine_version.py`) — never ship a client that auto-installs an engine it then refuses as too old; (2) at the 6.0 release boundary the pin must be non-None (it is intentionally `None` pre-6.0). A release that bumps pyproject to 6.x without setting a real pin trips CI. **The pin's VALUE is asserted in exactly one test** — `tests/test_engine_version.py::TestRequiredEngineVersion::test_pinned_floor_is_current` — and since nexus-9gggv (2026-09-08) it is DERIVED, not typed: the floor must equal the first `engine-service-vX.Y.Z` the newest released `CHANGELOG.md` section names. So a `REQUIRED_ENGINE_VERSION` bump needs no test edit; it needs the release's CHANGELOG section to name its engine pairing as the FIRST `engine-service-v` mention in that section (a `was engine-service-vX` aside goes after the pairing, never before it; every released section to date satisfies this, 358 checked), and a bump without that line, or that line without the bump, is the red. Add the bump's reason to the test's comment trail for provenance.

Semver: MAJOR for breaking, MINOR for new features, PATCH for bug fixes.

### 4. Update both changelogs

- Changelog fragments first: `python3 scripts/changelog_fold.py fold` moves every `changelog/unreleased/*.md` fragment under `CHANGELOG.md`'s `## [Unreleased]` (grouped by section, oldest first) and deletes the fragments; stage the deletions with `git add -- changelog/unreleased` (nexus-3ceda.2). On a release branch that cherry-picks rather than merges develop, fold only the fragments it carries.
- `CHANGELOG.md` (root): move `## [Unreleased]` content into a new `## [X.Y.Z] - YYYY-MM-DD` section. Leave a fresh empty `## [Unreleased]` at the top.
- The release section's pairing line. `tests/test_engine_version.py::TestRequiredEngineVersion::test_pinned_floor_is_current` reads the first `engine-service-vX.Y.Z` the newest released section names and compares it with the pin, so the section must open its pairing with the engine the tree pins. On a prep commit (a paired cut that opens its PR before the engine tag, rule 2 of "The go and the rules of a cut") the line names the engine the tree still pins, and the pin commit rewrites it to the new tag together with the pin; a fold that names the new engine over the old pin is red.
- `conexus/CHANGELOG.md` (plugin changelog): always update, even if no plugin changes (note: "Plugin version aligned with conexus X.Y.Z. No plugin-side changes." is acceptable).

**Resolving a `CHANGELOG.md` or `docs/wire-contract-pending.md` conflict (Step 7's merge of main, Step 11b, a landing's rebase): never keep both sides.** When one side EDITED an existing bullet, the conflict block holds the old and the new version of it, and concatenation ships both. Print each side's lines with a same-as marker (the leading `- **title**` or the cited sha), keep ONE copy of an entry present on both sides (the edited one), then check the result by bullet OPENING, because a line-level `uniq -d` passes on a rewritten bullet:

```bash
awk '/^## \[Unreleased\]/{f=1;next} /^## \[/{f=0} f && /^- \*\*/{k=substr($0,1,70); if (seen[k]++) {print "DUPLICATE OPENING: " k; bad=1}; n++} END{print n+0 " bullets examined"; exit bad}' CHANGELOG.md
```

When a pair shares an opening, keep the newest version (the one carrying the latest round's wording). `0 bullets examined` is a pass over nothing, not a clean Unreleased. Since changelog fragments (nexus-3ceda.2) develop's `## [Unreleased]` holds no bullets, so run this after `changelog_fold.py fold`, or on the release section, not on develop's tip.

For `docs/wire-contract-pending.md`, the same keep-both slip duplicates ledger entries and their cited shas. Check the entry lines after the resolution:

```bash
F=docs/wire-contract-pending.md
echo "$(grep -cE '^- `[0-9a-f]{7,40}`' $F) entries examined"
grep -E '^- `[0-9a-f]{7,40}`' $F | sort | uniq -d                                     # must print nothing: an exact duplicate entry
grep -oE '^- `[0-9a-f]{7,40}` -- bead [^ ]+' $F | sort | uniq -c | awk '$1>1'         # a rewritten entry shows here
```

One commit can carry several entries for one bead (a commit that adds four routes has four), so the last line is a list to compare with each side's counts, not a must-be-empty test; the one above it must be empty. Source: memory `feedback_release_and_develop_ci` § changelog_keep_both_duplicates.

### 4a. Set the privacy-policy effective date (nexus-5zv4j)

`docs/privacy-policy.md` line 3 carries the effective date. If it reads `_Effective: RELEASE-DATE (set when the release carrying nexus-5zv4j is cut)_` (or, on a later release, any line starting `_Effective: RELEASE-DATE`), replace it with `_Effective: <release date YYYY-MM-DD>_` using the SAME `YYYY-MM-DD` the CHANGELOG section above just used — the placeholder exists precisely because nexus-5zv4j's own bead landed with no known release date yet. If the line already carries a real date (a prior release already stamped it), leave it alone; this step is a no-op past the release that first stamps it. `tests/test_privacy_policy_release_date.py` fails a tagged release tree (pyproject version == the newest `v*` tag) that still carries the placeholder.

### 4b. Move this release's wire-ledger entries to Shipped (IN the release commit)

Every `docs/wire-contract-pending.md` `## Unshipped` entry whose commit this release carries moves to `## Shipped` in the release commit itself, in the Shipped form the lint enforces: `` - `<sha>` -- bead <id> -- shipped in `vX.Y.Z` -- engine half engine-service-vA.B.C (<when it deployed>) -- [additive] <note> ``. Keep the note and its direction-safety prose; rewrite only the head.

Do it here, not after the tag. `scripts/check_wire_contract_pairing.py` calls an Unshipped entry STALE as soon as a `v*` tag containing its commit exists, and the ledger lint (`test_live_repo_ledger_is_clean`) is in `-m lint`. An entry left in Unshipped therefore turns `develop` red the moment the tag is pushed. Moving them in the release commit means the tagged tree and the back-merge are both clean. Doing it before the tag is safe: "declared" accepts either section, so the commits are still declared. The engine deploy's additive or non-additive branch is read after this move, from the Shipped entries, with `--client-precondition ... --release vA.B.C` (Step 9).

List the entries this release carries:
```bash
git merge-base --is-ancestor <sha> HEAD   # for each ## Unshipped sha; true = it ships in this release
uv run python scripts/check_wire_contract_pairing.py   # must report clean after the move
```
The `wire-ledger-shipped` leg (the `release-preflight-unique` job of PR CI, Step 8) enforces this: its check (`check_wire_contract_pairing.py --release-tree`, nexus-mm3u5) fails a release tree (pyproject newer than the newest `v*` tag) that still carries an `## Unshipped` entry whose commit is an ancestor of HEAD, naming each sha and bead. It reports NOT-APPLICABLE on any other tree.

### 5. Refresh `uv.lock`

```bash
uv sync
```

The lock file MUST be committed. CI also checks this.

Then regenerate the constraints the wheel ships (nexus-2k66t.4.1) and commit them with the lock:

```bash
scripts/regen-install-constraints.sh   # rewrites src/nexus/_install/constraints.txt
```

Every install path hands `src/nexus/_install/constraints.txt` to `uv pip install --constraints`, so a stale file means users install versions the release did not lock. A bare version bump leaves it unchanged (the project itself is not constrained); a dependency change in the cycle does not. `tests/test_install_constraints_pin.py` fails the default suite, and so the release PR's unit shards, while the file and `uv.lock` disagree (the battery runs no unit suite).

### 5a. The release commit (record `RELEASE_SHA`)

Stage ALL EIGHT bump targets from Step 3 (`uv.lock` among them), both changelogs and the cleared `conexus/PENDING_RELEASE.md` ledger, plus what Steps 0, 2, 4a, 4b and 5 changed: the engine pin and `tests/ddl_ceiling.toml` when Step 0 moved them, the relay attestation `docs/data-effect-relay/<engine-tag>.json` when a paired release's engine range carries a data-effecting changeset (below), the doc drift fixes, the `docs/wire-contract-pending.md` move, `docs/privacy-policy.md`, `src/nexus/_install/constraints.txt` and the deleted changelog fragments. `mcpb/pyproject.toml` and `mcpb/manifest.json` are the easy-to-miss pair; omitting either fails CI's mcpb-manifest-version parity check.

**A paired release whose engine range carries a data-effecting changeset needs its relay attestation in THIS branch's tree, and Part 1 of the relay records it.** The engine skill sends the relay of a paired cut that meets its Step 5b's trigger (a changeset or a data-shape change) in two parts, so that no step waits on a later one. Part 1 is the DATA EFFECTS table. It goes out at the engine tag, before the pin commit (the client release's), and `list_data_effects.py ... --record-relay-attestation` runs right after the paste: `uv run python scripts/list_data_effects.py <prev-engine-tag> <engine-tag> --record-relay-attestation`, in this release worktree, writes `docs/data-effect-relay/<engine-tag>.json`, so stage 0 (`--paired-deploy`) finds it, and this commit stages it with the rest. Part 2 is the deploy relay itself, the request to deploy; it goes after 6e, and no step here waits on it. `release.yml` and its `workflow_dispatch` retry both check out the tagged tree and a tag is immutable, so a file landed on develop or after the tag can never satisfy the check for that tag (v7.83.0 was tagged without it and cost a whole new release, 7.83.1; v7.97.0 was refused the same way). The battery does not run this check; only the release workflow does, so stage 0 (`--paired-deploy`) and Step 7b re-run Step 0's `--paired-deploy engine-service-vX.Y.Z` form before the PR is handed over, and that form refuses without the file. The order is engine tag, Part 1 of the relay and its attestation, the pin commit, stage 0, the battery, 6e, Part 2 of the relay.

```bash
git add pyproject.toml uv.lock CHANGELOG.md conexus/CHANGELOG.md \
        mcpb/pyproject.toml mcpb/manifest.json \
        .claude-plugin/marketplace.json .agents/plugins/marketplace.json codex/conexus codex/sn codex/conexus-prose-edit \
        conexus/.claude-plugin/plugin.json \
        sn/.claude-plugin/plugin.json \
        tool-spill/.claude-plugin/plugin.json \
        prose-edit/.claude-plugin/plugin.json \
        conexus/PENDING_RELEASE.md
# then each other changed path by name (git add <path> ...); never `git add -A` or `git add .`
git commit -m "chore(release): conexus X.Y.Z"
git status --porcelain                                         # must print nothing
RELEASE_SHA=$(git rev-parse HEAD); git rev-parse HEAD^{tree}   # write both on the cut bead
```

A paired cut that opens its PR before the engine tag makes two commits, not one (rule 2 of "The go and the rules of a cut"). The prep commit is everything above except the engine pin, `tests/ddl_ceiling.toml`, the new engine's pairing line in the release section and the relay attestation; it is `chore(release): conexus X.Y.Z (prep)`. The pin commit adds those four after the engine tag is published, and `RELEASE_SHA` is the pin commit. Every other cut makes the one commit above.

Stage 0 (Step 8), the battery and 6e judge `RELEASE_SHA`. Stage 0 and the push that opens the PR (Step 7b, part 1) come next, before any long gate. A further commit voids gates per "What a change voids"; if one lands, record the new `RELEASE_SHA` on the bead with the gates it voided.


### 8. Stage 0 on the release commit (report mode, owner release)

Stage 0 is the old Step 8's version greps and the cheap half of the old hand preflight, run as one report by `scripts/stage0_checks.py` (the runner `scripts/git-push-develop.sh` runs first on a develop push). Run it on `RELEASE_SHA`, in the release worktree, on the laptop (two legs read `nx` and T2), right after Step 5a (after the pin commit, on a paired cut that opened its PR early) and before the push of that commit, so one run lists every red and a red costs seconds, not a CI cycle:

```bash
: "${RELEASE_SHA:?set it from the cut bead}"
{ [ "$(git rev-parse HEAD)" = "$RELEASE_SHA" ] && [ -z "$(git status --porcelain)" ]; } || { echo "not the gated tree"; exit 1; }
uv run python scripts/stage0_checks.py --release --base "$(git merge-base origin/develop HEAD)"
```

`--base` is the ref the outbound range is taken from, and the diff is two-dot, so the default `origin/develop` would list every commit develop gained since this branch was cut, and select checks (and the Java walkers, when `service/` shows up) for work that is not in the release. The merge-base is the commit the branch was cut from. On the plugin-only lane, which cuts off the last client tag, pass `--base vX.Y.Z` (the base tag; the lane document says so too).

A paired release adds `--paired-deploy engine-service-vX.Y.Z` (Step 0's paired form; a slipped cut adds `--paired-tag-max-age-hours <h>` after it, Step 0), and a release that pins a NEW engine tag also adds `--require-windows engine-service-vX.Y.Z`, the strict published check Step 7b asks for before the pin commit is pushed. A develop push already runs the five RDR-229 census `--check` scripts, the push gate's light legs, the meta-tests and, when `service/` is in the range, the Java source walkers; `--release` adds the six release legs:

- `release-floor` is Step 0's `check_engine_release_floor.py` (`release-floor-windows` is its `--require-windows` form);
- `release-step8-greps` checks that every version string the release carries equals `pyproject.toml`'s and every marketplace `source.ref` is `vX.Y.Z`, and fails when `nx --version` already prints X.Y.Z, because the reinstall comes after the tag (Step 12);
- `release-step8-pytest` runs the constraints and engine-pin parity tests and `TestMarketplaceVersion`;
- `release-first-run-triage` is the first-run gate below;
- `release-plugins-static` is `tests/e2e/plugin-out-of-repo-gate.sh --static-only`, the plugins' deterministic static pass.

Stage 0 runs every leg whatever an earlier one found and lists every red in one `PUSH_STAGE0_REPORT` block. This skill runs it in report mode, which exits 0 whatever the legs found, and `--enforce` is not used: promoting stage 0 to a refusal is the owner's later decision (the header of `scripts/stage0_checks.py`), and Sam's ruling made it report-all. Read the report, then act on it by leg. A red in a release leg blocks the tag, as the old Step 8 and the hand preflight did: `release-floor`, `release-floor-windows`, `release-step8-greps`, `release-step8-pytest`, `release-first-run-triage`, `release-plugins-static`. Fix it like any gate red, under the table above, and run stage 0 again on the new sha. A release leg whose tool is absent (no `nx`, no `uv`) reports UNVERIFIED, which is red: "could not check" is never "fine". A red in any other leg (the census checks, the push gate's light legs, the Java walkers) is read, recorded on the bead and fixed when the fix is cheap, but it does not block the tag: none of them blocked a tag before stage 0 existed. The meta-tests leg reports UNVERIFIED while the manifest is stale (Step 11d rebuilds it) and runs nothing: that is a report, not a block.

Where the old preflight's other checks run now:

- `wire-contract-ledger` is PR CI's `release-ledger-gate` job, merge-blocking on every PR into main. It also fails when `REQUIRED_ENGINE_VERSION` is below one of the four `*_MIN_ENGINE_VERSION` floors in `src/nexus/engine_version.py` (the note URI, sensitivity exclude, resolve-sensitive and catalog phase 2 routes), so a release pins an engine that carries the routes the client calls. It reads `## Unshipped` only, on every tree, because the release PR is the client half shipping: a non-additive paired cut's own `## Shipped` entries must not block its merge. On a release tree (`pyproject.toml` newer than the newest `v*` tag, the test the `wire-ledger-shipped` leg uses) it prints `N Unshipped examined; M Shipped for vX.Y.Z, judged at Step 9`, the version being pyproject's, not the branch name's. This release's tagged `## Shipped` entries are judged at Step 9, by `--client-precondition <tag> --release vX.Y.Z`.
- `wire-ledger-shipped` and `mineru-weights-published` are the two legs nothing else runs, now the `release-preflight-unique` job of PR CI on a PR into main. It is a report job, not a required check: read its job summary on the release PR, and by hand run `tests/e2e/release-preflight.sh --only wire-ledger-shipped,mineru-weights-published` (exit 1 a leg failed, 2 unverified). A red `wire-ledger-shipped` means Step 4b was missed; a red `mineru-weights-published` is Step 8b's trigger.
- `mandatory-pins` are the four GitHub-backed regression pins, one of which is the live branch-protection drift check `test_required_check_contexts_matches_live_branch_protection`. PR CI deselects them and they need an admin-scoped `gh` login, so they are a hand step in Step 7b Part 2, before the merge.
- The pin sweep is PR CI's unit shards and its `test-lint` job; `ruff check src` and the wire-ledger check are push gate legs that stage 0 runs when the range reaches them. The plugin ledger and the cloud-leg route ledger tests run with `NX_LEDGER_MODE=block` on a PR into main (RDR-258 Phase 4), and a hand run for a release sets it too. The changelog coverage check (`scripts/changelog_coverage.py`) is report mode on a release PR (`ci.yml`, Sam 2026-11-28): read its `LEDGER-FINDING` lines in the job log and fix or record each one on the bead before the merge.
- The engine-identity check is Step 0's `release-floor` leg, here and by hand.

**The header-class guard (report mode, owner release; every cut, and the only one a client-only cut has).** The public edge forwards only the request headers on its allowlist and drops any other silently, so a header the client starts sending reads as absent at the engine (8.5.0's `X-Nexus-Identity-Token`). Engine-release Step 3e greps for the headers a cut adds, but it runs inside an engine cut, which a client-only cut does not have, and on a paired cut it ran before this branch added its own changes. On `RELEASE_SHA`, before the tag, run the client-side grep that Step 3e names and write the reading on the cut bead:

```bash
git diff <last-client-tag>..HEAD -U0 -- src/nexus conexus | grep '^+' | grep -oE '"X-[A-Za-z0-9-]+"' | sort -u
```

`<last-client-tag>` is the newest client tag: `git tag -l 'v[0-9]*' --sort=-v:refname | head -1`. An empty result is the reading. A hit is a header name the client now sends. Check each name against the forward list in engine-release Step 3e (confirm it against the edge's policy, not the list). A forwarded name needs only a note on the bead. A name the edge does not forward needs a paired edge change with conexus, which is a cloud change and Sam's go; write its bead id on the cut bead. The guard never blocks the tag unless a hit is unexplained, a name that is neither forwarded nor under a raised edge change: then the owner does not tag and tells Sam.

**The first-run gate (Sam 2026-11-10, nexus-f3yqd.6): no cut while a known first-run or upgrade UX problem is untriaged.** Every finding lives in T2 `nexus/first-run-ux-triage`, one line each: `F<n> | <status> | <owner> | <reason>`. The cut may proceed only when every line reads `fixed <sha>` or `accepted (Sam <date>[, where he gave it])`. A `fix-<version>` line is open work for this release, and a `proposed-accept` line is waiting on Sam; either blocks. A record with no finding line, or one that cannot be read, is UNVERIFIED and blocks too. A first-run finding that turns up during the cut is added there before the cut goes on, never noted elsewhere. The `release-first-run-triage` leg reads the record with `nx memory get -p nexus -t first-run-ux-triage` and passes only on the two closed statuses, so a misspelt or new status blocks.

### 8b. Publish the MinerU weights assets (F35, nexus-7t3w1; BEFORE the tag, under the release's go)

The `mineru-weights-published` leg (the `release-preflight-unique` job of PR CI on the release PR, Step 8) fails on any tree that carries it until the tag serves every asset, because a client cut without the tag ships broken fresh installs. Run this step only when that leg is red or unverified (dry run, then the upload under the release's go), then run `tests/e2e/release-preflight.sh --only mineru-weights-published` by hand until it exits 0: the CI job is a report job and does not block the merge, so the tag does not go until the leg is green. Otherwise the tag already carries every asset, the leg passes and this step is a no-op. A plugin-only lane runs no hand preflight (its battery has none); the same job reports this leg on its PR into main, and a lane off a later tag finds the weights already published.

A fresh install fetches MinerU's pipeline weights (about 1.2 GB) from the release assets of the immutable tag `mineru-pipeline-ed6b654c` (`WEIGHTS_ASSET_TAG` in `src/nexus/mineru_weights.py`), never from Hugging Face. The wheel Step 9 publishes needs those assets to exist, so they go up first. Run it from the release commit; the pinned files and their digests are `MANIFEST` in that module, the one source the client, the gate and this script share:

```bash
STAGE="$(mktemp -d)"
uv run --extra pdf python scripts/publish-mineru-weights.py --stage-dir "$STAGE" --upload --dry-run   # stage, verify, print the plan and the tag target
uv run --extra pdf python scripts/publish-mineru-weights.py --stage-dir "$STAGE" --upload              # only under the release's go
```

The script stages the 20 files from the local Hugging Face cache (any revision whose bytes verify; otherwise a download at the pinned revision), verifies each against the manifest, writes `LICENSE-AGPL-3.0.txt`, `LICENSE-Apache-2.0.txt`, `THIRD-PARTY-NOTICES.md` and `MANIFEST.tsv`, and uploads to the tag only what is absent. It creates the release when it is absent, with the tag at `--target` (default `main`, printed in the dry run; not marked latest), and otherwise uploads only the missing assets, never overwriting. It is a no-op once the tag carries every asset. It refuses, with nothing uploaded and a one-line reason:

- a staged weight file or `MANIFEST.tsv` that does not match the manifest (delete it and stage again);
- an existing release asset whose sha256 differs for a weight file or `MANIFEST.tsv`;
- a release that exists only as a draft (publish or delete it by hand first);
- a release it cannot read through `gh`.

An existing license or notice asset that differs from the repo's text is not a refusal: the published copy stays and the script prints a warning, so a wording fix in `THIRD-PARTY-NOTICES.md` never makes a later cut fail. (A fix that must reach the release is a manual asset replacement the releaser decides.) Staging and the dry run need no go; the upload is a release-asset write, so it waits for the releaser's go for this release. A release that bumps the pin (new upstream revision) changes `WEIGHTS_REVISION`, `WEIGHTS_ASSET_TAG`, `MANIFEST` and the notice text together, and uses a new tag; never re-upload under the old one.

### 1. Run the release battery

```bash
NX_BATTERY_PLUGIN_GATE_LIVE=0 tests/e2e/release-battery.sh   # runs the two legs below (mvv, plugins) in ONE parallel run: per-leg logs, verdict table, exit 1 on any red; the plugins leg runs its static pass only, so the closing line reads RELEASE BATTERY PASSED (plugins leg static pass only: ...) and that is the expected line of a release
# The lines below are WHAT THE BATTERY RUNS, for reading and for rerunning one red leg alone. Do not run them as well.
# lsg, pkgup, dual and resolve left the battery (nexus-zzbtl.15): the nightly local-service workflow runs lsg and dual, Step 11c runs pkgup on the published bytes, PR CI's constraints-resolve-gate runs the resolve.
tests/e2e/fresh-install-mvv.sh       # leg mvv: VIRGIN-journey gate (nexus-nolqs), and the formula-PDF check through MinerU on the CANDIDATE wheel with an empty model cache (F34, nexus-7t3w1): its row in the verdict table names that check's status; a skip needs NX_MVV_FORMULA_PDF_CHECK=0 plus NX_MVV_FORMULA_PDF_SKIP_REASON and reads as SKIPPED there — see below
tests/e2e/plugin-out-of-repo-gate.sh --all   # leg plugins: the four plugin dirs run from a project outside any nexus checkout (nexus-z7ddd): the static pass, which stage 0 already ran on the same tree (`release-plugins-static`), plus a canary that the release runs at Step 11c instead (see below); with NX_BATTERY_PLUGIN_GATE_LIVE=0 the leg is --static-only; offline self-test tests/e2e/plugin_out_of_repo_gate_test.sh
tests/e2e/hook-cli-skew/run.sh       # every hooks.json entry vs every published CLI from 7.55.0 (nexus-rcoze); not a leg of the full battery, it is the `skew` leg only in `--plugin-only` mode (Plugin-only fast lane below)
```

All must pass. The battery is two legs. `plugins` repeats stage 0's static pass on the same tree and stays a leg because the plugin-only lane reads it. The canary (a fixture plugin with random nonces that measures what Claude Code substitutes, judged on events and not prose; six live `claude -p` runs) moved to Step 11c, where it runs against the plugins as the marketplace installed them: it had no recorded catch before a tag in the audit window, the static pass is the deterministic part, and a canary red after the publish is a plugin patch release. `NX_BATTERY_PLUGIN_GATE_LIVE=0` is how the battery leaves it out; a battery run without it on a laptop with `claude` runs the canary as well, which is not wrong, only slower.

**No hand unit suite, and no integration pytest family here** (nexus-jh1f2 cuts 4 and 5, Sam 2026-11-10). PR CI runs both on the release tree: the 12 unit shards (3.12 and 3.13) and, on a pull request into main, EVERY integration file (`pytest (integration, affected, shard k/3)`, about 1180 tests), with the same non-vacuity check as on develop. A hand unit suite on the same tree is the "never test the same tree twice" duplicate (nexus-fp7ez). The nightly local-service gate still runs the whole pytest family with the local-service gate's floor, skip budget and carve-out counts. What the move gives up: a run on the laptop's platform (PR CI is Linux) with the operator's substrates, and the `NX_GATE_SERVICE_EXPECTED` pin that turns `test_mcp_server_round_trip`'s no-service skip into a failure. On a release PR whose `service/` is byte-identical to the pinned engine tag, service-ci skips the Java suite (cut 6), but only when it finds a green `Java tests + jOOQ codegen drift guard` run on a commit with that tree; otherwise the suite runs. A change to `service-ci.yml` on the release branch also runs it.

**Reading the battery's table, which is where a vacuous pass hides.** The driver's long pole is mvv. Reds never stop it and it prints one table at the end, so the verdict you act on is the table, not the exit. **A leg with no verdict line is MISSING, never passed** — implemented in `release-battery.sh` (`LEG_STATUS[$leg]="MISSING"`), and it is the rule that stops a silently-empty leg reading as green. Each leg builds its own wheel or jar (the gate jar is cached on `service/` content), so a dirtied tree rebuilds.

Count the advisories too. A gate that passed on a fallback prints one `GATE PASSED-BY-DEFAULT: <gate> <reason>` line and still exits 0 (nexus-1c7oq; producers: the choreography rows marked `advisory`, which include the four paired-acceptance rows where a below-floor cloud passes on the paired tag rather than a live engine at floor (Sam, 2026-09-04), the evidence gate's borrowed-parent path, `local-service-gate.sh` under `NEXUS_GATE_NO_VOYAGE=1`). `grep -c 'GATE PASSED-BY-DEFAULT:'` over the battery output; a non-zero count is not a failure, it is the list of greens that rest on a default, and each one is named in the ship record. **Battery rounds:** collect every red, fix once, rerun the reds; see "Iterate, then gate" for the rule and what a fix voids.

**`fresh-install-mvv.sh` (leg mvv), the virgin-journey gate (nexus-nolqs).** Every other E2E gate starts from a POPULATED install, and no unit test covers the virgin journey. It builds the wheel under test, then on a scrubbed-env virgin HOME: local init (engine sha256+sig-verified, portable PG, bge-768), ladder converged at init, store put + index md with ENGINE-CATALOG registration asserted, semantic search returns both sentinels, doctor with zero crosses and warnings checked against the script's allowlist. Must end `FRESH-INSTALL MVV PASSED — ... (LOCAL WHEEL, release-battery layer)`. Before the tag it also runs the formula-PDF check on the candidate wheel (F34, nexus-7t3w1; Sam 2026-11-21, T2 `nexus/sam-ruling-855-go-2026-11-21`): the wheel is installed with the `pdf` extra, `tests/fixtures/bft-to-smr.pdf` is indexed through MinerU in the virgin HOME with an empty model cache, the index must fetch MinerU's pipeline weights as its own step before the first page, and the added chunk's extraction method must be `mineru`. The mvv row of the verdict table carries `formula-PDF check (MinerU, candidate wheel, local layer): ran` (the script prints `formula-PDF check (MinerU, $FORMULA_PDF_LAYER)`; the layer is `candidate wheel, local layer` for the battery's local wheel and `published bytes, uv-tool layer` for `--published`); anything else there (SKIPPED with its reason, or no status line) is not a release pass unless the skip was recorded on purpose with `NX_MVV_FORMULA_PDF_CHECK=0` and `NX_MVV_FORMULA_PDF_SKIP_REASON`. The check adds the MinerU stack install and the weight download (about 1.2 GB) to the leg, so its work tree is several GB larger than the 2.5 GB below. `FRESH_MVV_CACHE=/tmp/fresh-mvv-cache` reuses the 416MB model download across runs. The work tree (about 2.5 GB) is created under `$TMPDIR` and removed on exit. On failure the script prints `FAILURE EVIDENCE PRESERVED: <dir>`, a small `$TMPDIR/fresh-mvv-*-logs` dir holding the leg logs plus the engine and Postgres logs from the sandbox HOME (never config or credentials); `FRESH_MVV_KEEP_WORK=1` keeps the whole tree on failure instead (nexus-0tqr7). Every new fresh-box warning is a decision: fix it or allowlist it in the script WITH a rationale + bead reference. Its leg 9/10 (nexus-utpuw.19) installs a generation on the same virgin HOME: the only fresh-journey coverage of the `<tools>/gen-<stamp>` + shim path, and the only proof the built wheel ships `nexus/_install/*.sh`.

This invocation is the LOCAL WHEEL layer only: dependencies resolve from this checkout's `uv.lock` and wheel metadata, so it cannot reproduce a defect in dependency RESOLUTION at a fresh `uv tool install` (nexus-l2ku5). `tests/e2e/fresh-install-mvv.sh --published [X.Y.Z]` (nexus-796zn) installs the real PyPI artifact in the identical scrubbed sandbox and belongs to Step 11c, after the publish (T2 `nexus/shakedown-playbook` §2 S1).

**`--package-upgrade` — the fix-delivery gate (GH #1402, nexus-cfgo9).** Not a battery leg any more (nexus-zzbtl.15): Step 11c runs it on the published package, and it can be run by hand (`tests/e2e/migration-rehearsal/run.sh --package-upgrade`). Proves what 6.10.0 shipped without: that an EXISTING install upgrading the package actually receives this release's engine. It provisions a real previous-release box (PyPI + its own cold-acquired engine), upgrades ONLY the conexus package to the working tree, and asserts — with the harness forbidden from supplying or touching any engine binary (sha256-verified) — that the product converges the engine to `REQUIRED_ENGINE_VERSION`, the service boots, the chash probe answers via the view path, and T1 survives the cycle. Must end `PACKAGE-UPGRADE CONVERGENCE MVV PASSED`. `run.sh` derives the starting point from the git tags: `NEXUS_PREV_RELEASE` is the newest `vX.Y.Z` tag whose `REQUIRED_ENGINE_VERSION` is strictly older than this tree's (so a release that skipped an engine tag, or pinned the same engine as its predecessor, is walked past), and `NEXUS_PREV_ENGINE_TAG` is the engine that release pinned. There is no default to rotate. The staleness FATAL is reached through a hand-set override: when `NEXUS_PREV_RELEASE`/`NEXUS_PREV_ENGINE_TAG` names an engine equal to the current pin, unset it, or point it at a release that pinned an older engine. The scenario must always start from a genuinely older engine.

**Local-service gate (nightly; no longer a battery leg), self-provisioning** (nexus-edwlp, nexus-x81ks): `tests/e2e/local-service-gate.sh` provisions a throwaway PG and service (scratch NEXUS_CONFIG_DIR, isolated from ~/.config/nexus and prod) and rebuilds a stale dev jar. Its pytest family does not exercise that throwaway service: autouse conftest fixtures (`_isolate_service_endpoint_env`, `_isolate_config_dir`, `_pin_t2_substrate`) strip `NX_SERVICE_*` from every test body and route tests at substrates the suite provisions itself. Two proofs are kept separate:

- The pytest FLOOR/BUDGET family is the functional surface of local mode. The battery no longer runs it (`NX_GATE_SMOKE_ONLY=1`); the nightly gate runs it with a vacuity guard that asserts pinned passed and skipped FLOOR/BUDGET counts, and a release PR runs the same files in PR CI.
- The direct smoke leg (script-driven, outside pytest) proves the shipped-shape throwaway service boots and serves: health, version identity, catalog round-trip, the RUNFENCE index-run fence, one vector round trip, with exact-count non-vacuity (`SMOKE_EXPECTED`) and a fail on any mismatch or unreachable service.

The gate runs the local service keyless (nexus-w6h2m): no `NX_VOYAGE_API_KEY` reaches it, so it embeds with bge-768 and `keyed_voyage` tests are deselected. Only the dual-embedder gate (`tests/e2e/dual-embedder-gate.sh`, in the nightly local-service workflow and by hand, not in the battery) boots the local service keyed. Two markers carve tests out, each with an exact-count guard: `lived_in` (tests that dispatch real `claude -p` or need seeded lived-in corpora) and `keyed_voyage`. A guard trip or any new hard failure is real signal: compensate with live validation of the release's changed paths.

If a PR CI unit shard on Py3.13 (the release runs no hand unit suite) surfaces a nexus-9eaz-family flake (`test_stop_claiming_on_running_worker_causes_exit` is the one that remains; the `@_skip_on_gha_flake` skip helper was retired in RDR-120 P3b, so nothing skips it on main): that is signal, not noise. Investigate before proceeding.

### 6e. Upgrade rehearsal from the user's seat (BLOCKING, nexus-f3yqd.5)

Why (Sam, 2026-11-10): two upgrades to 8.0.0 each rewrote the local store for about 20 minutes at the first engine boot, with nothing on screen, and no gate looked at what a user sees. This one takes a real install of each of several previous releases with a sizeable local store, upgrades it the way a user does, and times what the user waits through.

Run it on `RELEASE_SHA`, in the release worktree, through `lab-remote`. It outruns a 10-minute foreground call, so start it as a background command with its output in a file, and read the file when the notice comes (never poll):

```bash
lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh > /tmp/upgrade-rehearsal-X.Y.Z.out 2>&1   # run_in_background
```

`--engine-jar PATH` is how to prove a fixed engine before its tag (`NEXUS_SERVICE_JAR` does the same); that run is not the release gate. `NEXUS_TARGET_RELEASE=X.Y.Z` uses the published wheel instead: a post-publish rerun, never the pre-tag gate. Iterating on a red start is in "Iterate, then gate".

**Which form the release runs.** The parallel form below (nexus-w7df4, 2026-12-16). Each part is its own `lab-remote` grant and lab-run ends a grant at 7200 s; the serial run holds every start in one grant, and the 8.10.2 serial run on hellmini was ended at that cap in the middle of its third start, its three cache-miss seeds having used 6050 s of the 7200. The script makes one part per host, so a grant holds the starts of one host and no more: name every pool host in `--hosts` rather than the two defaults when the starts do not fit. The serial command above is for iterating on one start.

**What a run takes.** A cache miss adds the seed to each start. The readings, with their hosts: the three cache-miss seeds of the 8.10.2 serial run on hellmini took 6050 s together, 7.76.0 alone 2721 s (hellmini, 2026-12-16, nexus-w7df4); this step has carried "about 13 minutes for an 86,000-row start and about 20 for the five-collection 7.76.0" since it was written, and the host those were taken on is not recorded. A hit replaces the seed with a copy, a PG start and a catalog rewrite, and the shared seed store (`scripts/upgrade_rehearsal_seed_store.py`) puts each host's entries in its cache before the parts are dispatched. The only wall times on record are from 2026-12-14 (8.8.0 tree, lab-m, T2 `nexus/6e-parallel-first-runs-2026-12-14`): all five starts in one part on qwent took 37 minutes with the seed cache restoring the stores; the first two-host run (chas and qwent) took 49 minutes wall, and the record does not say whether each part's cache held its starts, so it is not a hit-run figure. Measured wall time of a parallel run whose starts are all hits from the shared store: 1513 s (25 minutes) on chas and qwent, 2026-12-16, with a candidate bumped to 8.10.3 for the measurement. Each restore took 5 to 10 s. The bound is `nx upgrade` itself: about 500 s from 7.99.0, 8.2.0 and 8.2.0+engine-first, and 7 s from 8.10.2. In a kept 7.99.0 run on qwent, 608 of its 728 s were the `rdr229-stamp-chunks` data move (861 batches, every chunk), which every start from before RDR-229 pays. The 7.76.0 start never reached its restore in that run or a rerun: its install of conexus 7.76.0 ran past the 900 s setup ceiling while downloading torch (260 of 847 MB), so the figure has no 7.76.0 upgrade in it. Read each part's prepare rows before the wall time: a part whose starts all missed can pass 7200 s on its own host, and a run that did is ended by lab-run, not by a ceiling of the gate.

**The parallel form.** The gate may instead be parts, one per host, each running some of the starts, whose verdicts a merge combines (Sam, 2026-12-14, T2 `nexus/sam-ruling-parallel-6e-2026-12-14`), under the same requirements and exit codes as the serial run. Either form is the gate; run one, not both. From the release worktree, in the background with the output in a file:

```bash
tests/e2e/upgrade-rehearsal-parallel.sh --class chas=lab-m,qwent=lab-4c8g > /tmp/upgrade-rehearsal-X.Y.Z.out 2>&1   # run_in_background
```

The starts are split by time over chas and qwent (7.76.0, the longest, shares its host with one start and goes to the first host in `--hosts`, chas by default). The script starts one `lab-remote --host <host>! -c <class> --fetch <part>.json -- tests/e2e/upgrade-rehearsal.sh --from-version <starts> --json-out <part>.json --run-id <id>` per host, leaves each part's output in `part-N.out` and its lab-remote exit code in `part-N.rc`, and runs `scripts/upgrade_rehearsal_merge.py merge`, whose last line is the gate's own (`UPGRADE REHEARSAL GATE: <word> ...`) and whose exit code is the script's. A part alone ends NOT THE RELEASE GATE (a `--from-version` run never is the gate) and records in its verdict the tree sha, the uncommitted-change digest, the candidate, the wheel's content digest, the engine pin, the run id, the host and its starts. Everything lands in a new directory, `output/upgrade-rehearsal-parallel/<tree>-<time>`; an existing `--out` is refused. The merge is PASSED, exit 0, only when:

- every part ended with lab-remote exit 2 and a last gate line of NOT THE RELEASE GATE (the wrapper's own verdict: exit 1 or a FAILED line, for a surviving postmaster, a failed wheel build or a driver with no gate line, fails the gate whatever the part's verdict file says);
- every start the serial run would run for this candidate is present exactly once, and that list is the one the script planned;
- every part has the same tree sha, uncommitted changes, candidate, wheel contents, engine pin and run id;
- the merge is given the worktree the script ran from, and that worktree's HEAD and uncommitted changes are those every part ran. It voids on ANY new commit or tracked change, so it is stricter than the void table: a docs- or tests-only commit after the parts ran makes the merge refuse, though the table would let a merged verdict recorded before that commit stand. Record the merge's last line and `merged.json` on the bead when it prints (it prints the tree on each part line and a summary line);
- no part used a non-default option other than `--from-version`, and every start's state is PASSED.

A FAILED start, or a part that ended with exit 1 or a FAILED line (with or without a verdict), is FAILED (exit 1). A missing, duplicated, unexpected or unknown-state start, a pending ceiling, a mismatch, an unreadable verdict, or a part that ended with exit 75, 97, 98, 130 or 137, or with 255 (an ssh drop), is NOT RUN (exit 2) with the reason named. lab-remote returns the command's own exit code, so a failed fetch shows as the part's exit 2 with no verdict file, which the merge reports as "no verdict file ... its fetch failed", also NOT RUN. NOT RUN is an infrastructure outcome, not a judgement: rerun that part. A part under any other option is NOT THE RELEASE GATE. Only exit 0 clears 6e here too. A FAILED part is a FAILED gate: fix it and run the whole gate again on the new sha (iterate on the failing start alone first, as above); never rerun only the failed part, on any host, to turn the merge green.

To rerun a part that ended NOT RUN, run its line in `$OUT/commands.txt` (output to `part-N.out`, exit code to `part-N.rc`; it keeps the run id), then the merge line there. A failed part's `FAILURE EVIDENCE PRESERVED: <dir>` stays on that part's host, so read every `part-N.out` and copy each host's logs into the cut bead, with the merge's per-part lines (host, lab-remote exit, starts, wheel digest) and each start's step table. One part per host: lab-remote keeps one copy of a worktree per host and refuses a second run on it (exit 98), and the `!` pin (`--host chas!`) keeps a plain `--host chas` redirect from moving a part. Do not pass `--no-git`: a part without git records no tree sha. AGENTS.md rule 12 puts a qwent run at `lab-4c8g` or smaller while develop CI has shards queued, hence the command above; `--class lab-m` sets every part to lab-m. qwent's first readings of the 1200 s ceiling (2026-12-14, lab-m, one run each; T2 `nexus/6e-parallel-first-runs-2026-12-14`): `nx upgrade` 13 s from 8.7.1, 378 s from 7.99.0, 786 s from 7.76.0, 406 s from 8.2.0 and 434 s from 8.2.0+engine-first (chas, 8.8.0 gate: 18, 492, 1018, 497 and 485 s); `lab-4c8g` has no reading. The first two-host run (chas: 7.76.0 and 8.2.0; qwent: the other three) took 49 minutes wall and its merge was PASSED. `--hosts`, `--wait` and `--out` are the script's other options (`--help`); driver flags after `--` are non-default options.

**The five starts.** The gate runs up to five starts, one after another in the serial run and split over hosts in the parallel form, each in its own work dir with its own step table and its own `UPGRADE REHEARSAL START (from X)` line:

1. the newest published version below the candidate (8.0.0 for an 8.1.0 cut);
2. the last published 7.x (7.99.0). It is the same start as 1 when they are the same release (an 8.0.0 cut starts from 7.99.0 once);
3. 7.76.0, the last release before per-collection indexes (PCI), whose upgrade boot builds every `pci_` index. Left out when the candidate is not newer than it;
4. 8.2.0, the last release whose PostgreSQL bundle has no pg_background (nexus-f3yqd.2.23). A candidate above 8.2.0 starts from it;
5. `8.2.0+engine-first`, the same release where `install-binary <pin> --no-pg-bundle` puts the candidate's engine on the box first, so only the bundle leg of `nx upgrade` can fix it.

Each start whose old bundle lacks pg_background (4 and 5, and the 7.x starts, Sam 2026-11-21) must end with `pg_background.control` in `~/.config/nexus/pg-bundle`, `pg_background` in `pg_extension`, no blocked data move and no `PostgreSQL bundle` row in `nx doctor`; a start whose bundle already had it is a finding, not a pass. For each start the driver:

1. installs that release and builds its local store with the f3yqd.1 seeder (`scripts/upgrade_boot_writes.py --prepare-only`: 86,000 knowledge rows, about 2.4 GB; the 7.76.0 start seeds five large collections instead, about 140,000 rows), then starts its engine;
2. upgrades the package to the candidate wheel built from the worktree, and checks that `nx --version` names the candidate;
3. runs `nx upgrade`, `nx doctor` and `nx search` for the seeder's sentinel note, and checks that `nx doctor` reports the install converged on the engine the candidate wheel pins (`REQUIRED_ENGINE_VERSION`); the start's line ends with that engine.

Each of those steps runs under a pty and FAILS when it prints nothing for 10 s, runs past its ceiling, or exits non-zero. Seven limits are Sam's decision of record (Sam 2026-11-10, halcyon): the 10 s silence limit, the three `nx upgrade` ceilings below, `nx doctor`, `nx search` and the package upgrade. The 1800 s hang guard, the 900 s PCI end wait, the 50,000-row floor and the ten probe errors named below are the gate's own, not his. Ceilings, per start:

- `nx upgrade` from the newest release below the candidate: 1200 s.
- `nx upgrade` from the last 7.x: 1200 s.
- `nx upgrade` from 7.76.0: 1200 s.
- The 8.2.0 and 8.2.0+engine-first starts use the ceiling their kind maps to (the newest-below one: 1200 s).
- `nx doctor` 60 s (7.5 s), `nx search` 30 s (2.8 s), package upgrade 120 s (0.4 s).

The three `nx upgrade` ceilings are 1200 s for every start by Sam's ruling of 2026-12-14 (T2 `nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14`, item 1). The earlier values (120 s, 420 s, 600 s) and the measurements behind each are in [the history file](../../../docs/agents/release-gates-history.md). A start whose ceiling is ever unset again (a `None` entry) cannot pass: its `nx upgrade` runs under a 1800 s hang guard (not a ceiling: it kills a hung step and never makes a pass), the start is reported PENDING and the gate line says NOT RUN (exit 2). A release does not go past 6e on that; Sam decides.

- The pre-PCI rung of the 7.76.0 start, report only (nexus-518aj): the start also reads one step of its `nx upgrade`, "Run the upgrade ladder's data steps", from the step durations `nx upgrade` prints in its own summary, and records it in the table and in `verdict.json` (`pre_pci_rung`: `within`, `over` or `unreadable`) against the line of 420 s that Sam set on 2026-12-10. It adds no finding and fails no start; the whole-upgrade ceiling stays the only gate on `nx upgrade`'s time. The 420 s is twice the 209 to 211 s whole-upgrade measurement. The engine data-move wait runs inside that ladder step, and the reading takes it out: the rung is the step less the `data-move wait total` `nx upgrade` prints, and a wait longer than the step by more than the step's printed rounding, or one that opened and printed no total, reads `unreadable`. The rung stays report only: Sam's line is revisited after two releases of readings before any move out of report mode. Read the line `pre-PCI rung (report only): N s ...` and judge it yourself. Owner: halcyon (release conductor). Why it exists and what it measured: the history file.

Doctor and search sit at about 8 and 11 times their measurements (60 s against 7.5 s, 30 s against 2.8 s); only the package ceiling, 300 times its 0.4 s, is a pure floor against a hang, not a margin. The silence limit leaves a margin of about 2: the longest silent gap measured on the first real-store runs (2026-11-10) is 4.0 to 5.1 s (doctor showed 5.7 s on an older build). All of the limits bound this fixture's size and say nothing about a store many times larger, where a silent stretch grows with the data.

A run also fails when it checked nothing: PG's own row count (read through the install's psql) under 50,000 before or after `nx upgrade`, or fewer rows after than before; a step not run; a cross in doctor; the sentinel not found; a `DEFERRED` rung; or a PCI watcher whose PG probe failed more than ten times.

Around `nx upgrade` the driver reads the install's own PG (`pg_current_wal_lsn`, `pg_stat_wal`, `pg_stat_io`) and records the WAL bytes, seconds and MB/s per start, the second reading taken when `nx upgrade` returns (MB = 2**20 bytes), in each table and `verdict.json`. The bytes an upgrade writes scale with the store, so at the measured MB/s a store of S GB spends about S*1024*r/MBps seconds on that work, r being the run's WAL bytes over store bytes (also recorded); the 2.4 GB fixture bounds only itself.

**Local data-move pace (Sam 2026-12-14, T2 `nexus/sam-ruling-880-local-move-pacing-2026-12-14`).** The local supervisor starts the local engine with a short data-move pause (`NX_DATA_MOVE_SLEEP_MS` near 0; the engine's DataMoveWorker overrides every move's `sleep_ms` with it), because the registered pacing (20 s per 100-row chunk, 4 s per 1000-row table move) would take about 4.8 h on 86,000 rows and 7.8 h on 140,000. An operator's own value wins, and cloud and managed pacing are unchanged. `nx upgrade` waits for the moves, with progress, and for the boot floor, so `nx search` works when it returns. Sam accepted the cost: a WAL burst of about 2 GB during the upgrade, and a measured run before the tag. This gate is that measured run. Paste each start's WAL bytes and MB/s on the cut bead next to the 2 GB figure; a figure well above it, or a breached ceiling, goes back to Sam (the 1200 s ruling replaced only this ruling's "ceilings unchanged" clause).

The 7.76.0 start adds the PCI keep check, made DURING `nx upgrade` (which waits for every `pci_` build before it returns, so a restart after it proves nothing). A watcher polls from before the upgrade; on the first `pci_` build in flight while `nx upgrade` still runs, a second thread restarts the engine as a user in a second shell does (`nx daemon service stop`, then `start`, PG left running) and records the (index, pid, progress), the restart's outputs and exit codes, and what `nx upgrade` did afterwards (judged by its own step rules). Never seeing a build in flight during `nx upgrade` is a failure, not a pass. After the search step the driver waits (up to 900 s) for every `pci_` index to be valid and judges by backend pid, from the moment the `nx daemon service stop` step finished, not from the end of the restart (`judge_pci` in `scripts/upgrade_rehearsal.py`; Sam 2026-12-14, T2 `nexus/sam-ruling-880-step6e-2026-12-14`, item 3: a build that finishes while the start is running can never be seen after the restart, so the end of the restart fails a build that was kept). The in-flight build counts as kept only if the same pid is seen building after the stop finished AND the engine log carries a `pci_anchor_adopted` line with that index AND the index ends valid (a build also leaves the progress view when the next boot terminates it, so pid continuity alone proves nothing); each index is built by exactly one pid, every index ends valid, and the engine log carries no `pci_index_dropped` (failed_build), `pci_index_build_not_done` (CONNECTION_LOST) or `pci_ddl_failed` (57P01) after the restart. A rebuild under a new pid is the failure it catches.

The last line is the gate's own, `UPGRADE REHEARSAL GATE: <word> ...`, and the only one the wrapper reads (per-start lines say `UPGRADE REHEARSAL START`). The exit code says the same:

- exit 0, `PASSED`: every start passed and no non-default setting was used.
- exit 1, `FAILED`: a breach, a failed step, a non-vacuity finding, a postmaster that survived the run, or a wheel build that failed. A run that ends with no gate line is FAILED too.
- exit 2, `NOT RUN`: the harness could not start (no usable Python, an unreadable PyPI listing, or the candidate wheel's version already published on PyPI because the bump was skipped) or a start's ceiling is PENDING; each prints its own `GATE: NOT RUN` line. Or `NOT THE RELEASE GATE`: every start passed but some option was set to other than its default (any of them, for example `--standin`, a single `--from-version`, `--engine-jar` or `NEXUS_SERVICE_JAR`, any `--*-ceiling`); `--work`, the target, `--json-out` and `--keep-work` do not count.

Only exit 0 clears 6e. A FAILED is a release blocker, never waived here: a silent or slow step is what the user sees. The stamp-wait exemption of 2026-12-07 was 8.7.0's alone (rulings index); from 8.8.0 on every FAILED blocks the tag. NOT RUN and NOT THE RELEASE GATE are not passes either, and a release does not proceed on them.

A failure prints `FAILURE EVIDENCE PRESERVED: <dir>` on stderr: the step logs, verdicts and the engine and PG logs stay in that directory on the run host under its temp directory, and the multi-GB work tree is removed. Copy those logs into the cut bead promptly, and paste each start's step table there too.

A run that ends with no gate line and no verdict (`lab-remote` exit 98 because another run holds this worktree's copy, `lab-run` exit 137 over the class's memory cap, a dropped ssh) is an infrastructure outcome, not a judgement of the candidate: rerun it (`--wait` on 98), never run the script unwrapped on the host. A driver that dies without a gate line (a crash, a bad flag) makes the wrapper print its own `GATE: FAILED` and exit 1.

A setup failure is not a judged breach. When a start's install, prepare, engine start or version check fails (the network, PyPI, a stuck download), the start reports a `setup step ... failed` finding and every later step carries that reason; the gate line is FAILED (exit 1) but nothing about the candidate was judged. Rerun the gate; the same setup failure twice is a blocker to run down before the cut. A judged breach is a `package-upgrade`, `upgrade`, `doctor` or `search` step that says silent, ceiling or failed, or a non-vacuity or PCI finding: that is the candidate, and rerunning without a fix proves nothing.

Preparing a store (a cache miss; the readings and their hosts are under "What a run takes") takes about 13 minutes for each 86,000-row start and about 20 minutes for the five-collection 7.76.0 start; the PCI end wait adds up to 900 s; installs and the wheel build come on top. The `nx upgrade` times of the 8.8.0 runs are in the history file.

Seed cache (preparation only; no criterion, ceiling, limit, judgment or exit code changes). Once a start's store is prepared, the driver saves it on the run host under `~/.cache/lab-remote/upgrade-rehearsal-seeds/` (`$NEXUS_UPGRADE_REHEARSAL_SEED_CACHE` moves the root; never the work dir or the repo), keyed on the previous release, its engine tag, the platform, the Python, the prepare command and `SEED_FORMAT` (a seeder edit shows as `seeder changed since bake <date>` on the prepare row, not as a miss), and restores it in place of the seeder when the key matches and the entry checks out; any doubt seeds in full. An entry unused for 30 days is removed. The wall-time sentence above describes a cache miss. The prepare row of each table is a setup row that reads `store restored from cache <key> (saved <date>)` on a hit and `seeded (cache miss, saved <key>)` on a miss; say which in the relay. The cache is on by default, so a run that uses it is still the release gate (Sam, 2026-11-16, by dialog in halcyon's session: "On by default, counts as the gate"). `--no-seed-cache` seeds every start in full and, like any option set to other than its default, makes a pass NOT THE RELEASE GATE; a custom `--prepare-cmd` bypasses the cache. The shared seed store on chas (`scripts/upgrade_rehearsal_seed_store.py`, nexus-zzbtl) holds one baked entry per platform and start; the parallel script fetches each host's entries into its cache before dispatch (`--no-seed-fetch` turns it off, the single form is fetched by hand; chas, hellmini and qwent have default destinations, `--seed-dest` overrides). A store entry that cannot serve this tree (another `SEED_FORMAT`, Python or prepare command) is not relayed: the script lists it as `NEEDS BAKE: <start> <platform> (store holds SEED_FORMAT n, tree has m)` in one block before it dispatches, and those starts seed in full. The fetch changes no criterion: the restore checks what arrived, and a start with no entry seeds in full.

**First use of the store, and after a bump.** The store is empty until someone bakes into it. Bake the plain versions of the starts the plan names (no `+engine-first`; the variant shares its entry), comma-separated, on a host of each platform the run uses. chas (linux-x86_64; it creates the store): `lab-remote --host chas! -c lab-m -- uv run python scripts/upgrade_rehearsal_seed_store.py bake --from-version 7.76.0,7.99.0,<newest published below the candidate>,8.2.0 --platform linux-x86_64`. hellmini (darwin-arm64, only when a run uses it): the same command with `--host hellmini! -c lab-mac-m` and `--platform darwin-arm64`; hellmini cannot reach chas, so it ends with exit 3 (`SAVED ..., NOT PUBLISHED`), and from the laptop each entry is relayed: `uv run python scripts/upgrade_rehearsal_seed_store.py publish --from-version <start> --from hhildebrand@hellmini --to nxtest@chas`. Then `uv run python scripts/upgrade_rehearsal_seed_store.py fetch --from-version <starts> --to <user@host>` puts them in a host's cache (the parallel script does it for every part). A rebake after a `NEEDS BAKE` line is the same command with the starts it names. The same bake and fetch carry each start's install cache (nexus-zzbtl): the uv wheel cache of its cold `install-prev`, stored beside the seed as `<start>-install-<hash>` with a digest of its files, so the step does not wait on a PyPI download of torch (the 7.76.0 start passed its 900 s ceiling that way on chas, 2026-12-16). A run seeds the throwaway HOME's own uv cache from the entry and runs the same `uv tool install`; the entry is never written. Its table row, `install (setup)`, says whether the start installed from a baked wheel cache or from PyPI, how many MB uv still fetched and whether the files were linked or copied; a start with no usable entry (none baked, baked by another uv minor version, or a store copy whose unpacked tree failed its own digest on this host) installs from PyPI as before and the parallel script lists it as `INSTALL CACHES MISSING` with `bake --install-only --from-version <starts> --platform <platform>`, which adds the cache without a seed. The install relay from hellmini is `uv run python scripts/upgrade_rehearsal_seed_store.py publish --from-version <start> --kind install --from hhildebrand@hellmini --to nxtest@chas`. A rebake under the same key reaches the hosts at their next fetch. The relay ceiling for an install cache (1800 s) is a guess, not a measurement. The step's worst case is 2100 s (a cached attempt's 600 s, the retry's 600 s, the plain install's own 900 s ceiling) plus about 10 s of digest check and seeding; it is the hit that is fast, and a hit that fails twice costs the plain install on top. It is not a gate input; `--no-install-cache` installs from PyPI on purpose and, like `--no-seed-cache`, is a non-default setting; deleting the entry from the host's install root does the same install from PyPI and keeps the run the gate.

**A drift label is a finding.** A prepare row that reads `seeder changed since bake <date>; bump SEED_FORMAT and rebake if its output changed`, on any start, means the seeder files differ from the ones that made the entry. If the edit changed what the seeder writes, bump `SEED_FORMAT` (`scripts/upgrade_rehearsal_seed_format.py`), rebake and rerun 6e. If it did not, rebake all the same, which replaces the entry and clears the label. A pass that carries a drift label on any prepare row does not clear 6e: rebake, then run the gate again. `tests/test_upgrade_rehearsal_seed_format_pin.py` reports a seeder edit in the lint report, and says so when the pin was updated without a `SEED_FORMAT` bump. What a hit changes for the judged steps, and the restore conditions, are in the history file and in the header of `tests/e2e/upgrade-rehearsal.sh`.

**A release that ships a data migration.** The trigger is a schema or data migration in this release: a new `upgrade_ladder` rung (`src/nexus/upgrade_ladder/registry.py`), or any client-side change to a shape data already has to conform to (T2 [22511] gap 9). A release with none skips this paragraph. 6e is the representative-scale rehearsal such a release needs: it seeds above its 50,000-row floor, which the toy seed of the published-bytes `--package-upgrade` run at Step 11c (10 to 30 documents) does not reach, so 11c closes the loop on identity and not on scale. Name the floor and the actual seed counts in the release relay. If the rehearsal cannot be brought to a genuinely representative scale for this migration, say so before tagging rather than letting a toy-scale pass stand in for one; RDR-191's 385,484-row unify-chunks migration (T2 [22485]) is the only at-scale proof this project has produced for a comparable change, and it ran in production. Three decisions go with it:

1. The rollback decision, settled before the release branch is committed. Determine whether this migration can be rolled back on an already-upgraded install. When it cannot, write **IRREVERSIBLE** in the release notes and the relay verbatim, and have the substitute in hand: a written rollback and abort runbook with exact statements and named abort criteria (the RDR-191 `nexus-o8dil.22` pattern).
2. The freeze window, only when the migration is coupled to a server-side schema change (an engine tag deploying alongside this release). Do not re-derive the window math here: it lives in `.claude/skills/engine-release/SKILL.md` Step 5b. Confirm that step ran and its threshold and abort condition are recorded before this release's tag is pushed.
3. Data integrity after the deploy, beyond version identity. Once Step 11c's published-bytes rehearsal lands, verify exact row-count reconciliation, not `/version` naming X.Y.Z (the T2 [22485] pattern: "ROW INVARIANT EXACT: 385,484 pre == post ... ANALYZE fired").

Full rationale and evidence citations: `docs/contributing.md` § Schema/data-migration releases.

**A paired cut with a schema change waits for 6e before its deploy relay goes out** (Sam, 2026-12-16, T2 `nexus/sam-ruling-engine-skill-legb-relay-2026-12-16`). The coordinator widened that to engine Step 5b's trigger and split the relay in two (halcyon (coordinator), 2026-12-16, under Sam's approve-all of the deep cut). The trigger is a new Liquibase changeset in `service/` since the last engine tag, or a change to a data shape existing rows already have to conform to; this is wider than the client-side trigger above. On a paired cut that meets engine Step 5b's trigger (a changeset or a data-shape change), Part 2 of the relay waits for this 6e to pass on `RELEASE_SHA` (engine-release Step 6; Part 2 is the deploy request) and quotes the figures: the floor, the seed count, the row-count reconciliation, the `nx upgrade` time and WAL figure, the wall time of each start, and the engine named on each start line. Part 1 (the DATA EFFECTS table and its attestation) does not wait for 6e (Step 5a), so stage 0 and 6e never wait on the relay. A paired cut that does not meet the trigger, such as an additive one, does not wait and sends one relay. If this client release slips, the cut is unpaired (rule 2 of "The go and the rules of a cut") and the engine skill runs its own rehearsal.

The plugin-only fast lane does not run it: the wheel and engine that lane ships are the base tag's, apart from the version, so there is nothing new to rehearse.

### 7b. Push, open the release PR, merge (nexus-mkj6u: replaces direct-to-main)

Part 1 (push and open the PR) runs right after Step 8 and before the battery: `git rev-parse HEAD` equals `RELEASE_SHA` and stage 0 has run. A paired cut that opens early does it in two pushes (rule 2 of "The go and the rules of a cut"): the prep commit first, which opens the PR before the engine tag and runs PR CI only, then the pin commit, which is `RELEASE_SHA`, once the tag is published and stage 0 has run on it. Part 2 (merge) runs after the battery and 6e are green on `RELEASE_SHA` and PR CI is green. A commit made in between, for a gate red or a CI red, is a change class in "What a change voids"; push it and rerun what the table marks.

**When this release pins a NEW engine tag, the commit that moves the pin is pushed only after that tag is published** (draft=false, every asset attached). The PR itself may open earlier, on the prep commit (rule 2 of "The go and the rules of a cut"): PR CI then runs on the prep tree beside the engine gates, and the pin commit is one more commit on the open branch, judged by PR CI at this step:
```bash
uv run python scripts/check_engine_release_floor.py --require-windows engine-service-vA.B.C   # exit 0 before the pin commit is pushed, and before `gh pr create` when the PR opens on the pin head
```
`--require-windows` is the strict form of "published": it always requires the six Windows assets (36 in all, 27 for a tag cut before the POSIX engine archives), so a tag cut with `NX_WINDOWS_RELEASE_LEGS` off fails it even though it is published (30 assets). That is intended for a client that must carry Windows: the recovery is another engine cut with the switch on, never a pin on the Windows-less tag. A cut that deliberately ships without Windows is Sam's call; confirm it by hand (`gh release view <tag> --json isDraft,assets`: not a draft, the 30 assets) and say so on the cut bead. PR CI, the hellmini suite and the battery all boot the engine substrate, which downloads the PINNED tag's PG bundle. Before the tag is published every substrate-backed test fails at setup, and a refused or failed CI run is a wasted round: a head that pins an unpublished engine tag is never pushed. Opening a PR, or pushing to a branch that has one, IS a long run for this reason.

**A paired release's relay attestation is already in this branch's tree (Step 5a).** Before handing over the PR, in the release worktree, re-run Step 0's `--paired-deploy engine-service-vX.Y.Z` form (stage 0 runs it with `--paired-deploy`): it runs the same relay check as the workflow's `--paired-deploy-auto` whenever the cloud is still below the floor. The battery does not run this check; only the release workflow does.

**The release tree carries no engine source past the pinned tag.** The floor gate's source-ancestry arm refuses a tree whose `service/src/main` differs from the pinned engine tag. A release branch based on develop can carry such source, so before stacking beads on it run `git diff --stat engine-service-vX.Y.Z HEAD -- service/src/main`: anything non-empty waits until after the client tag. A patch release with no new code is based on main, not develop. The same arm runs in the post-tag bare verify (Steps 0 and 12), and a develop checkout after the release has engine source past the pin: run the post-tag verifies from a worktree at the client tag. A client that ships with engine source its pinned engine lacks has features its engine does not (the 7.1.0/v0.1.62 inversion).

```bash
git push -u origin release/vX.Y.Z
gh pr create --base main --title "release: conexus X.Y.Z" --body-file <body.md>
```

The body follows `docs/contributing.md` § Git Workflow: two or three plain sentences first (what this release changes for a user, and anything a reviewer must check), any `Closes #N` lines, then the full release notes inside `<details><summary>Details</summary> ... </details>`.

A PR body closes an issue only with `Closes #N`, `Fixes #N` or `Resolves #N`, one per line; a plain reference leaves the issue open (PR #254). If the release PR is meant to close issues, write the keyword lines in the opening lines of the body file.

PR CI now runs beside the gates, and develop pushes are told while it runs (rule 5 of "The go and the rules of a cut"). A CI red is fixed like any gate red, on the release branch: a fix commit, a new `RELEASE_SHA` on the bead, and the gates the table marks rerun. The rules for what a push reruns, and the runs before the push, are rules 6 to 8 there. For a paired cut this is where the client half's green is judged: PR CI on the head that carries the pin bump, after the engine tag.

Part 2. When the gates are green on the final `RELEASE_SHA` and CI is green on the same head, merge. Two reads come first. Neither is a required check, and a red found after the merge costs a PR cycle:

1. The `release-preflight-unique` job on the final head: read its job summary. Both legs must read `[PASS]`, and `wire-ledger-shipped` must be neither absent nor skipped (on a tree the job takes for a non-release tree it is NOT-APPLICABLE, which on a release PR means it did not see the bump: stop and find out why). The job is report-only in CI, so this read is what keeps the block the old hand preflight had.
2. The pins that need an admin token, by hand: `tests/e2e/release-preflight.sh --only mandatory-pins`. It runs the four regression pins, among them `test_required_check_contexts_matches_live_branch_protection` (the contexts the evidence gate requires equal the live branch protection). It needs an admin-scoped `gh` login, holds a zero skip budget and asserts exactly 4 pins collected, so a pin that skips fails the run; exit 0 is the pass. The plugin-only lane runs it too, on its release PR before the merge (`docs/agents/plugin-only-fast-lane.md`, item 6): PR CI deselects these pins and the lane's battery runs no preflight, so this hand run is the lane's only run of them before the merge. The `ci-evidence-contexts` leg runs the same test file but records PASS on pytest exit 0, so it passes when its pin skips, and it is not used here.

```bash
tests/e2e/release-preflight.sh --only mandatory-pins
```

Then merge:

```bash
: "${RELEASE_SHA:?set it from the cut bead}"
[ "$(gh pr view <N> --json headRefOid -q .headRefOid)" = "$RELEASE_SHA" ] || { echo "the PR head is not the gated sha"; exit 1; }
gh pr merge <N> --merge   # NOT --squash — preserves the chore(release) commit verbatim; NEVER --auto (see below)
git fetch origin main     # the merge commit is now origin/main; nothing checks out main
```

Never `gh pr merge --auto` on a release PR: it fires when the required checks pass, including while a non-required check is red, and squashes only the tip at that moment, orphaning later pushes (three times, 2026-05 to 2026-06). Merge by hand, after CI is green.

Why merge-not-squash: tag-push (Step 9) must reference the release commit by SHA. Squash rewrites the SHA; merge preserves it. A `source.sha` field in marketplace.json would have pointed at the original branch SHA, not the squashed one.

If you forgot something — say you missed the `source.ref` bump — push another commit to the release branch and re-CI. No rebase needed; CI re-runs.

### 9. Tag and push IMMEDIATELY after merge (triggers Release workflow + PyPI publish via OIDC)

**PAIRED-RELEASE DEPLOY ORDER (nexus-1emxn).** The "deploy fires at tag push" relay is human-mediated and PyPI publishes in about 90 s, so a refusal window can open on the releaser's own box. Before pushing the client tag of a PAIRED release, settle which branch applies.

Run the check from the release tree, the tree of `RELEASE_SHA` (the release worktree when its HEAD is `RELEASE_SHA`), never the develop tip: develop's ledger still lists this release's entries as `## Unshipped`, and without `--release` the check reads `## Unshipped`, so on develop it would judge them there; with `--release` in the release tree it reads this release's tagged `## Shipped` entries, which Step 4b moved.

```bash
uv run python scripts/check_engine_release_floor.py --client-precondition engine-service-vX.Y.Z --release vA.B.C
```

`engine-service-vX.Y.Z` is the engine tag this release pins (a tag in this checkout) and `vA.B.C` is this release's own version. Step 4b has moved this release's entries to `## Shipped`, tagged ``shipped in `vA.B.C` ``, so without `--release` the check reads `## Unshipped` only and judges nothing of this release's. With it the check judges `## Unshipped` and this release's tagged Shipped entries together, by the same `[additive]` token rule. It runs the DATA EFFECT relay check for the engine tag first, then prints `client-lag ledger: N entries examined (...)`. What the output and the exit mean, from `check_engine_release_floor.py`:

- Exit 0, every examined entry additive: the additive branch below. `0 entries examined` is printed as legitimate when this release has no tagged Shipped entry and `## Unshipped` is empty: the release carries no wire-contract entry, nothing blocks, and it takes the additive branch.
- Exit 1 with `PAIRED DEPLOY BLOCKED` listing the sha and bead of each entry without `[additive]` (or with `[not-additive]` anywhere on the line): the non-additive branch below.
- Exit 1 with `LEDGER READ REFUSED`: the text holds a line tagged ``shipped in `vA.B.C` `` that the parser dropped (a malformed bullet), so an entry went unjudged. That is neither branch: fix the line and rerun. Exit 1 from the relay check (a missing or stale attestation) is also neither branch.
- Exit 2, cannot verify (the engine tag is not in this checkout, git could not answer): `git fetch --tags` and rerun. It is neither branch.

The two branches:

- **Exit 0: every entry examined carries `[additive]`** (old client + new engine safe — `check_engine_release_floor.py --client-precondition` accepts this shape by name): have the engine DEPLOYED before this step. The client tag then cannot open a window at all. This is the preferred branch whenever the ledger allows it.
- **Exit 1 naming a non-additive entry**: the relay goes out with a named trigger before the client tag, and the deploy fires at the tag; do NOT push the tag until the redeploy is staged with conexus — image built, a named trigger ("fires when vX.Y.Z appears on origin") — and that is CONFIRMED back, so the client tag waits for conexus to confirm the redeploy is staged. An unstaged non-additive pairing does not tag; "I'll send the relay right after" is the exact shape that opened both measured windows. This is a human confirmation; no script checks it.

Authority for the protocol: `docs/agents/engine-service-release.md` (nexus-1emxn refinement paragraph) — this step carries the operational form; on any wording conflict, that file wins.

The releaser pushes the tag: Sam, or the AI on Sam's go for the named release (`engine-release` skill Step 4). After Step 7b's PR merges, fetch and tag `origin/main`, with no checkout of main. On a paired cut the engine's deploy gates 3h and 3j are green before the client tag (engine-release Step 4 says so: they block the deploy and the client tag, not the engine tag), so read their records on the cut bead first.

```bash
git fetch origin main
TAG_TARGET=$(git rev-parse origin/main)  # the merge commit you mean to tag; write it on the bead
: "${RELEASE_SHA:?set it from the cut bead}"
[ "$(git rev-parse "$TAG_TARGET^{tree}")" = "$(git rev-parse "$RELEASE_SHA^{tree}")" ] || { echo "main's tree is not the gated tree: name what differs and run the gates the table marks"; exit 1; }
git tag -a vX.Y.Z -m "conexus X.Y.Z" "$TAG_TARGET"
git push origin vX.Y.Z
```

**Post-tag check for the Codex marketplace (right after the push).** The tag must carry the Codex packages and the catalog on main must pin it:

```bash
git fetch origin main --tags
git ls-tree -r --name-only vX.Y.Z -- codex/conexus/plugin.json codex/sn/plugin.json codex/conexus-prose-edit/plugin.json   # three lines
git show vX.Y.Z:.agents/plugins/marketplace.json | python3 -c 'import json,sys; [print(p["name"], p["source"]["ref"]) for p in json.load(sys.stdin)["plugins"]]'   # every ref is vX.Y.Z
git show origin/main:.agents/plugins/marketplace.json | cmp - <(git show vX.Y.Z:.agents/plugins/marketplace.json)   # main serves the tagged catalog
uv run python scripts/build_codex_plugins.py --output "$(mktemp -d)"   # now the ref exists, so the build's ref check runs and refuses a tag without codex/
```

A red here means users who add the marketplace get a catalog that cannot install: stop and tell Sam before anything else (a tag is not moved, `docs/contributing.md` § Break-glass).

Tag-push must follow the commit on origin in tight succession (seconds). marketplace.json's `source.ref` points at `vX.Y.Z`; if any user runs `/plugin install` between commit-push and tag-push, the install would fail.

Tag-immediately is safe even though the merge commit's own check-runs have not arrived yet at that point (main has no push CI; the merge commit only gets its own `pytest-gate` check-run from the develop-push CI fired by step 11b's back-merge, ~15 min later). The nexus-jvhsw evidence gate (`scripts/check_release_ci_evidence.py`) accepts evidence from the merge commit's second parent — the PR head, whose checks already ran and completed at PR-merge time — when the merge commit's own evidence is still missing (nexus-au8zz). It only does this after confirming, via GitHub's own PR-association record, that the parent is genuinely the head of a merged PR whose `merge_commit_sha` is the tagged commit — never on the two-parent shape alone. A publish run that reds citing "no check-run named 'pytest-gate'" on a genuinely fresh tag now indicates a real problem (e.g. a broken/renamed required check, or a merge commit with no PR-head parent), not this race — investigate it rather than assuming a retry will clear it. A run that instead prints `CANNOT VERIFY` (exit 2, distinct from the red `BLOCKED` exit 1) means the gate could not reach the GitHub API to resolve the parent, its check-runs, or its PR association — a transient network/API issue, not evidence the release is broken; retry once connectivity is confirmed.

Do NOT use `gh release create`: the Release workflow at `.github/workflows/release.yml` creates the GitHub release automatically from the tag and extracts notes from CHANGELOG.md. Running `gh release create` produces a duplicate.

Do NOT run `uv publish` or `twine upload` manually: the Release workflow handles this via OIDC trusted publisher.

### 10. Watch and verify the Release workflow

```bash
gh api repos/Hellblazer/nexus/commits/<merge-sha>/check-runs --jq '.check_runs[] | [.name, .status, .conclusion] | @tsv'   # read once; re-read later, never `gh run watch` or a polling loop (AGENTS.md worktree rule 7)
```

Read completion from the check-run `conclusion` (or the run's own status). The jobs API and `statusCheckRollup` can show a job in progress forever on a completed run, and a wait on them never fires (7.6.0, 2026-08-11). A run that sits at `waiting` is a deployment-environment approval, a person's click, never runner backlog: find the pending environment and tell Sam (`.claude/rules/ci-and-runners.md` § GitHub Actions traps).

One job must complete: `Build and publish to PyPI`. There is no tag-time pytest matrix: the tag points at a main merge commit whose identical tree just passed the release PR's required checks. The publish job verifies tag == pyproject version before building.

**A burned tag means the local battery has a shape gap.** Do not move the tag yourself (`docs/contributing.md` § Break-glass: a failure in the pipeline retries through `workflow_dispatch`; a failure in the tagged tree is fixed by the next version; re-pointing a tag is an admin decision). Before cutting that next version, reproduce the failed job's exact commands locally, fix everything that shape surfaces, not only the visible line, then cut once ("It's ALWAYS just one more thing", Sam, 2026-09-05). Then build the shape into a rehearsal leg (nexus-xihsm) rather than filing it. Source: memory `feedback_release_and_develop_ci` § release_and_ci_mechanics.

### 11. Verify release landed

```bash
gh release view vX.Y.Z
curl -s "https://pypi.org/pypi/conexus/json" | \
    python3 -c "import sys,json; print(json.load(sys.stdin)['info']['version'])"
```

Both must report `vX.Y.Z` / `X.Y.Z`. **Do not declare done before this check passes.** PyPI publish is skipped when a gate before it in the Release workflow fails (the tagged commit's check-run evidence, the tag-matches-pyproject check, the engine-floor check, the relay attestation); the workflow runs no pytest at tag time. The tag alone does not guarantee publication.

The aggregate JSON above lags the simple index (7.48.0 and 7.49.0 both): a still-old `info.version` is not a pass, and not yet a failure. Re-read after a few minutes; once `https://pypi.org/simple/conexus/` serves the wheel, rerun any check that read the aggregate (`tests/e2e/fresh-install-mvv.sh --published X.Y.Z` is the usual candidate) rather than treating the first red as a publish failure.

### 11b. Back-merge main into develop (MANDATORY — ends the stale-develop class)

Run it from a linked worktree on a branch cut off `origin/develop`, never from the primary (it keeps `develop` checked out and is not edited: AGENTS.md worktree rules 2 and 3, so `checkout develop` is refused in a worktree and forbidden in the primary). Cut a fresh worktree for it and leave the release worktree alone: Steps 11c and 12 run from a worktree at the client tag (in the release worktree, `git switch --detach vX.Y.Z`), and a back-merge branch there would be in their way.

```bash
# From the primary (the relative path is the primary's sibling directory):
git fetch origin develop main
git worktree add -b backmerge/vX.Y.Z ../nexus-wt/<session>-backmerge origin/develop
cd ../nexus-wt/<session>-backmerge    # everything below runs here
git merge origin/main --no-edit    # conflict-free right after a release (the release
                                   # branch just CONTAINED develop), but clean is
                                   # NOT correct: check CHANGELOG.md below first
```

**Check the CHANGELOG section before the push.** Git can auto-merge `CHANGELOG.md` with no conflict while every entry develop added after the cut lands under the release heading, so the release section claims code the tag does not carry. Diff develop's `## [X.Y.Z]` section against the tag's:

```bash
diff <(git show vX.Y.Z:CHANGELOG.md | sed -n '/^## \[X.Y.Z\]/,/^## \[[0-9]/p') \
     <(sed -n '/^## \[X.Y.Z\]/,/^## \[[0-9]/p' CHANGELOG.md)   # must be empty
```

A post-gate note (rule 6) is the one difference allowed: the diff must show that note and nothing else, and the note stays under the release heading. Move every other extra entry (with its `###` heading) back under `## [Unreleased]` in this same merge commit. The fast lane below hand-resolves this merge, but its CHANGELOG order carries the same risk: run this check there too.

Push from that worktree with `--source HEAD`, which pushes the worktree's commits and leaves the local `develop` (the primary's) alone:

```bash
M=$(git rev-parse HEAD)    # the merge commit, the one sha you vouch for
scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range "$M"
# step 1 prints the files and a digest and pushes nothing (exit 7); read the list
# (it should be the release's bump files and main's release commits), then:
scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range=<digest> "$M"
# the merge commit vouches for what it merged in (nexus-9wxu6)
```

Three things stand between the merge and `PUSH_OK`, none of them optional:

- **The check gate runs against the pushed tree.** Beyond the always-on checks, this merge carries `pyproject.toml`, `uv.lock`, docs and plugin files, so it needs BOTH heavy proofs: the docs-readers selection and the write-seam gate, each a `scripts/watched_pytest.py --status` file made on this merge's own tree sha and passed with `--proof <file>` (repeatable). Step 1 stops at the scope audit (exit 7, the list and the digest) before the check gate runs, so it shows no proof refusal. The refusal comes on step 2: a missing proof refuses (`PUSH_REFUSED_DOCS_READERS` / `PUSH_REFUSED_WRITE_SEAM`, exit 14) and prints the three-step chas recipe and the whole re-push line with `--proof` added. To avoid the extra round, make both proofs on the merge commit `M` before step 2 (the tree must be clean at `M`; a later commit changes the tree and voids them). A proof may also be taken by gate equivalence (Sam, 2026-12-15): a leg (docs-readers, write-seam) whose inputs this merge leaves unchanged since a complete green run of the same leg needs no new run. The comparison covers Git inputs only: the green run must be of the same leg with the same external inputs. Until the comparison command lands (nexus-zzbtl.16: `--leg <name> <green> HEAD`, printing EQUIVALENT, DIFFERS or UNVERIFIED; read the word, not the exit status), judge it by hand: list the paths the merge brings with `git diff --name-only <green-sha> HEAD` and compare them with what the leg reads (`scripts/push_check_gate.py` names the selectors: `write_seam_path` for the write-seam, and `scripts/select_docs_reader_tests.py` for the docs-readers). When the diff misses every input of that leg, the proof stands. Today you say so with `--skip-docs-readers '<equivalence evidence>'` and `--skip-write-seam '<equivalence evidence>'`: the reason goes on stdout and into the push record, so it names the leg, the green run's sha and the comparison. When you cannot list the leg's inputs, or the diff touches one, it is not equivalent: make the proof (step 2 prints the recipe), or skip only with the real reason, what the same files already passed in and which run, written on the cut bead. An unverified equivalence is no proof. After the command lands, the green run's status file goes in with `--proof`. The other way is `--skip-docs-readers '<reason>' --skip-write-seam '<reason>'`; each reason goes on stdout and into the push record, so write the real one (what the same files already passed in, with the run) and never a placeholder.
- **The develop-red hold.** While a red is open on `board/ci/nexus-develop--owner`, a push from anyone but the red's owner or a suspect's pusher is refused (`PUSH_REFUSED_DEVELOP_RED`, exit 13). The back-merge is not a fix for it, so say so on the bus and wait for the red to clear when you can; `--red-fix '<reason>'` pushes past the hold, on the record, and is for a merge that touches nothing the red names (state that in the reason). A develop red that the merge could worsen is Sam's call.
- **The primary follows.** Once the push lands, fast-forward the primary in the same breath (`git -C <primary> merge --ff-only origin/develop`, worktree rule 9), and read the pushed sha's develop CI before cutting anything else on it (rule 7).

Why mandatory: from 6.12.0 through 6.17.0 no release was merged back, develop's seven manifests froze together at 6.11.0, and every parity test stayed green on a coherent lie. Do it every release, zero-change releases included; the incident text is in the history file.

A note that came after the gates (rule 6: a release-note line, a caveat) goes in this merge too, under the release heading, in the same commit that carries it into develop's CHANGELOG, and in the GitHub release body. Build the notes file from the body the release has (`gh release view vX.Y.Z --json body -q .body > notes.md`), add the note, then `gh release edit vX.Y.Z --notes-file notes.md`: that command replaces the whole body (rule 6 of "The go and the rules of a cut"), so a file written from scratch overwrites the release notes. The release body is where users read it. The diff check above then shows that note and nothing else, and it is the only difference between the tag's section and develop's the check accepts.

### 11c. Post-publish: published-bytes UPGRADE journey (nexus-86mx2, 2026-08-14)

The first two commands below drive the just-published PyPI bytes, not the working tree — "identical tree" is an argument that the pre-tag battery already ran this; it is not a run of the actual published artifact. The third drives the published plugins as the marketplace installed them, and it is where the plugin canary lives since 2026-12-15: the battery's `plugins` leg is the static pass only, so on a full cut this is the canary's first and only run for the release. The lane differs: the plugin-only lane's battery runs the live canary before the tag (`release-battery.sh --plugin-only`), so on the lane this is the second run. Run them once Step 11 confirms PyPI shows the new version.

```bash
tests/e2e/fresh-install-mvv.sh --published X.Y.Z    # FRESH-install axis, published bytes
NEXUS_TARGET_RELEASE=X.Y.Z tests/e2e/migration-rehearsal/run.sh --package-upgrade   # UPGRADE axis, published bytes
tests/e2e/plugin-out-of-repo-gate.sh --installed X.Y.Z --sweep   # PLUGIN axis, installed marketplace copies: static pass over the installed copies + the fixture canary (it does not load them) + the advisory per-target sweep (laptop: needs claude)
```

The first (nexus-796zn) is the post-publish shakedown for a box that has never run conexus before, see Step 1's `mvv` entry. The second (nexus-86mx2) closes the loop the pre-tag `--package-upgrade` run cannot: that run always upgrades to the WORKING-TREE wheel, which proves the code but not the bytes PyPI now serves (a difference in wheel packaging, MANIFEST.in or dependency resolution at the real `uv tool install` layer, the nexus-l2ku5 shape, is invisible to a worktree-wheel run). `NEXUS_TARGET_RELEASE=X.Y.Z` makes `run.sh` download the real published wheel from PyPI (sha256-verified against PyPI's own JSON API) and upgrade to THAT, with the same GH #1402 convergence assertions. Must end `PACKAGE-UPGRADE CONVERGENCE MVV PASSED — ... -> published conexus X.Y.Z -> ...`; the verdict line always names which target ran, and a plain `-> working tree` on a post-publish run means `NEXUS_TARGET_RELEASE` was not set and the loop was NOT closed.

**Formula-PDF / MinerU coverage (default-on, required; nexus-gqrg0 GH #1533, nexus-tr1rj.20 RDR-237).** PR CI's resolver-bound pin test (`tests/test_install_source_wiring_pins.py`; the battery does not run it) covers the LOCAL wheel's dependency resolution only. The `--published` invocation above also proves that the PUBLISHED dependency resolution indexes a real formula PDF through MinerU (`tests/fixtures/bft-to-smr.pdf`, `--extractor mineru`) and that the added chunk's `extraction_method` is literally `mineru`. It installs `conexus[pdf]` for that, so the plain command above runs it; the summary block above the PASSED sentinel (two lines up, with the leg 9b line between) reads `formula-PDF check (MinerU, published bytes, uv-tool layer): ran`.

Since RDR-237 every PDF goes to MinerU and PR CI carries no MinerU end-to-end check by decision. This run is the release's only MinerU end-to-end coverage, so a release is not closed out without it. It runs against the published bytes, after the tag and publish, so a red result cannot stop the ship: it means yank or fix forward, and it goes to Sam. It pays a MinerU pipeline model download (~2-3 GB) on a cold cache.

A skip is allowed only with a recorded reason, the way a skipped slim leg is named in the summary and a pass-by-default gate is named in the ship record:

```bash
NX_MVV_FORMULA_PDF_CHECK=0 NX_MVV_FORMULA_PDF_SKIP_REASON='<why>' \
    tests/e2e/fresh-install-mvv.sh --published X.Y.Z
```

Without the reason the script refuses (exit 2) before it does anything. With it, the summary line reads `formula-PDF check (MinerU, published bytes, uv-tool layer): SKIPPED (reason: <why>)`; copy that line and the reason into the ship record. A skip is a release decision: take it to Sam. The first release that carries RDR-237 also needs the Minimum Viable Validation done before the tag (see the prerequisite near the top of this file).

**Plugin out-of-repo gate (nexus-z7ddd).** A user's project has no nexus checkout, so a relative `../resources` link, `conexus/registry.yaml` or a repo script that opens inside the checkout fails there. Two runs, with different standing:

- **The pre-tag battery's `plugins` leg is the static pass, which stage 0 runs too (`release-plugins-static`).** It runs `--all` with `NX_BATTERY_PLUGIN_GATE_LIVE=0`: the static pass over the four plugin directories of the checkout (every file reference classified; the allowlist and its stale check; deterministic) and no canary. The canary runs here, once, after publish: a fixture plugin the gate builds with random nonces, six short `claude -p` runs judged on the Read events, the text Claude Code delivered and each run's init event. The model's prose is not consulted, except that a session has to print its nonce. The canary loads its own fixture through `--plugin-dir`; it does not measure the plugins as the marketplace installed them, and whether the two substitute alike is not measured. It measures what the static classes assume (the plugin-root variable is substituted in an agent, a skill's SKILL.md and a command, and is NOT substituted in a file the model Reads, in an agent's frontmatter description, or when written without braces; a skill's base directory is announced and a relative link resolves against it) and fails when Claude Code says otherwise. A model that skips a step leaves a measurement missing: that session is retried twice with a pause, and then the run is UNVERIFIED. UNVERIFIED is red: rerun it (an API error, a rate limit or an outage looks the same), never waive it. On chas or in CI (no `claude`) a run is static only, and its row says so: run it again on the laptop. A canary red after publish is a plugin defect in the shipped copy: a plugin-only patch release, and it goes to Sam.
- **`--installed X.Y.Z --sweep` after publish is the release's plugin check; only its sweep is advisory.** It runs the static pass over what the marketplace delivered, `~/.claude/plugins/cache/nexus-plugins/<plugin>/X.Y.Z` for `conexus`, `sn`, `conexus-tool-spill` and `conexus-prose-edit`, plus the same fixture canary (the canary does not load the installed copies), then the sweep: one `claude -p` per agent and loadable skill, the model quoting and Reading each reference; a canary or static red fails the run, and the per-target sweep reports UNPROBED targets without failing. Update the marketplace first (`/plugin marketplace update nexus-plugins`, then update each of the four) so all four directories exist at X.Y.Z, with a `plugin.json` that names that plugin and that version; a plugin missing there, mislabelled or hollow fails the run, it is never skipped.

Read the verdict as follows:

- Expected shape: `conexus` and `conexus-prose-edit` passed, `sn` (hook-injected sections only) and `conexus-tool-spill` NOT-APPLICABLE. The gate pins this: a `conexus` that is NOT-APPLICABLE, or an `sn` with no hook markdown, is a hollow plugin and a failure.
- The sweep fails only on definite evidence from events (a Read error on a path that exists, a Read given the literal variable or a relative path from an agent, a path opened from a nexus checkout, an init event that shows another plugin, an MCP server, other tools or a non-default permission mode). What the model only quotes is not evidence. A target it could not probe is UNPROBED: counted and named, retried twice, never red. Below its coverage floor (at least one opened reference per mechanism) it is UNVERIFIED, exit 2.
- Exit 2 (`UNVERIFIED`) is not a pass. `(static pass only)` in a verdict means `claude` was absent.
- The live runs are isolated from the real install, as far as the gate observes: the plugin under test runs from a scratch copy with its hooks emptied and its agents narrowed to Read, `NX_UPGRADE_AUTO=0`, scratch tool, cache and config directories and an empty plugin registry, and every run's init event is checked for any other plugin, MCP server or tool. The sign-in is read from the real HOME, and `~/.claude.json`, the plugin cache and the model's own context (`~/.claude/CLAUDE.md`, rules) are not observed. Claude Code files a project directory under `~/.claude/projects` for each run; the gate removes its own (only that one, only when it holds nothing but subagent meta files), and `plugin-out-of-repo-gate.sh --clean-residue` lists and removes earlier runs'. If a gate run ever leaves a `gen-*` directory under `~/.local/share/nexus/tools`, that is a gate defect.
- A red result is a plugin defect in the published copy: fix forward as a plugin-only patch release and take it to Sam. A reference that must stay as written goes in `tests/e2e/plugin-out-of-repo-allowlist.txt` with a written reason; that file ships empty, and a stale entry fails the gate.

Logs for a run you want to keep: add `--out <dir>` (one subdirectory per plugin holds the stream-json events and `gate.log`).

### 11d. Rebuild the meta-test manifest (Sam, 2026-12-15; owner release; never blocks)

The release owner rebuilds `tests/meta_surfaces.json.gz` after the 11b back-merge has landed, on a clean worktree off `origin/develop`. The file maps each meta-test to the surfaces it reads, and a push runs a meta-test when its surface changed; an entry made stale by a release's changes makes that meta-test run on every push until someone rebuilds. Pushers never rebuild between cuts: one rebuild per release is the whole cost.

```bash
# from the primary checkout (the relative path is the primary's sibling directory, as in Step 11b)
git fetch origin develop
git worktree add -b meta-manifest/vX.Y.Z ../nexus-wt/<session>-meta origin/develop   # clean: the build refuses a dirty tree
cd ../nexus-wt/<session>-meta    # everything below runs here
lab-remote --host chas! -c lab-m --fetch tests/meta_surfaces.json.gz -- uv run python scripts/meta_tests.py build   # background run, output to a file; about 16 minutes
uv run python scripts/meta_tests.py staleness --repo .   # expect 0 stale, with 2 run-all by design
git add tests/meta_surfaces.json.gz
git commit -m "chore: rebuild the meta-test manifest after vX.Y.Z"
scripts/git-push-develop.sh --source HEAD
```

The build refuses a host that is not Linux (`scripts/meta_tests.py` says so), and `lab-remote` with no `--host` can place a `lab-m` run on hellmini (macOS), so the host is pinned to chas (`chas!` runs it there whatever its room, with a warning line, and never on hellmini). The staleness line reads 0 stale and 2 run-all: `test_docs_reference_rot` skips without `bd` on the lab host, and `test_e2e_bash32_brace_expansion_lint` skips on bash 5, so both run on every push by design. More than 30 run-all or an entry older than 14 days is the alarm; it is report mode. The commit holds that file alone, and the push is an ordinary develop push from that worktree. The step never blocks the release: if the build fails or the host is busy, say so on the cut bead and run it before the next cut. It runs after every client release, the plugin-only lane included.

### 11e. Bake the seed store for the version just published (owner release; never blocks)

Once Step 11 shows X.Y.Z on PyPI, bake it on both platforms. The next cut's 6e starts from "the newest published version below the candidate", which is this one, and an entry nobody baked makes that start a cold seed (the 8.10.2 gate's start from 8.10.1 seeded in 1680 s). From a worktree at `develop` after the back-merge, each as a background command with its output in a file (about 13 minutes each; `bake` installs `conexus==X.Y.Z` from PyPI, so it waits for the publish):

```bash
lab-remote --host chas! -c lab-m -- uv run python scripts/upgrade_rehearsal_seed_store.py bake --from-version X.Y.Z --platform linux-x86_64
lab-remote --host hellmini! -c lab-mac-m -- uv run python scripts/upgrade_rehearsal_seed_store.py bake --from-version X.Y.Z --platform darwin-arm64   # exit 3 is expected: hellmini cannot reach chas
uv run python scripts/upgrade_rehearsal_seed_store.py publish --from-version X.Y.Z --from hhildebrand@hellmini --to nxtest@chas   # relays hellmini's entry
```

`SEED BAKE: PUBLISHED <key>` (chas) and `SEED PUBLISH: published <key>` (the relay) are the proof, and the same bake prints `INSTALL BAKE: PUBLISHED <key>` for the install cache (hellmini: `INSTALL BAKE: SAVED ..., NOT PUBLISHED`, relayed with `publish --from-version X.Y.Z --kind install --from hhildebrand@hellmini --to nxtest@chas`); a failure does not block the release and is rebaked before the next cut's 6e. Skip the hellmini pair when no run uses hellmini. The key is tied to the tree's `SEED_FORMAT`: a bake from a tree whose `SEED_FORMAT` differs from the next cut's makes an entry that cut cannot use, which is why the bake runs from `develop`, the tree the next cut branches from, and not from the release worktree.

### 6f. Cloud leg, once, after the deploy (off the tag path; the cloud test tenant only)

Sam, 2026-11-19: 8.5.0 shipped two faults only cloud mode showed (the CDN stripped `X-Nexus-Identity-Token`, so identity-line board writes answered 403; the laptop's data credential could not create seats), and every gate ran against a local engine. Sam, 2026-12-15: the leg runs once, after the deploy lands, and never blocks the tag. The pre-tag run reached only the local half of its routes whenever a paired release held the deploy for the client tag, and the pre-tag header-class guard is engine-release Step 3e. Run it from a worktree at the client tag (`git switch --detach vX.Y.Z` in the release worktree) once the bare `uv run python scripts/check_engine_release_floor.py` exits 0, which says the cloud serves the pinned engine, inside an announced cloud window and against the cloud test tenant only (run `scripts/build-gate-jar.sh` first: the local slot boots the gate jar):

```bash
scripts/build-gate-jar.sh
rm -rf output/candidate-wheel && uv build --wheel -o output/candidate-wheel/   # output/ is git-ignored
tests/e2e/cloud-leg.sh --wheel output/candidate-wheel/conexus-X.Y.Z-py3-none-any.whl --window <window-id> --release vX.Y.Z --require-deployed
```

It installs the wheel into a scratch HOME, drives the core write paths (identity-line T2 write, seat and identity, mailbox send and claim, T1, T3 round trip) and each route of THIS release's `## Shipped` wire-ledger entries (`docs/wire-contract-pending.md`, selected by `--release`) through the real client, once on a local engine and once through the public edge, and FAILS on any 4xx or 5xx the cloud run returns that the local run does not. It also fails on an unmapped ledger route (map it in `ROUTE_MAP`, or `--accept-skip "<route>:<reason>"`) and on zero ledger entries (a release with none says `--no-ledger-entries-ok "<reason>"`). A route whose engine half the cloud does not run yet (read from `GET /version`) is SKIPPED, not driven, and the verdict reads `NOT A RELEASE PASS` (nexus-h4hge); `--require-deployed` fails on any such skip, so the run that closes the release is this one, after the deploy. The tag stands whatever it reads, so a red is a release fault: roll forward or escalate to Sam. The leg refuses without the window marker (`~/.config/nexus-cloud-windows/<id>.window`, mode 0600, at most 4 h, written by the releaser after announcing the window: it records an announcement and does not verify one), on any credential but the `release-test` tenant's (1Password item `nexus cloud test tenant (release-test)`, read with `op-auto`), and on any edge but `api.conexus-nexus.com`. `--local-vs-local` proves the plumbing with no cloud. Run no other cloud walk outside a window. Paste the report, from the `examined` line to the verdict line (counts, `ledger entries driven`, window id, run id, `PASSED`), onto the cut bead.

### 12. Reinstall local tool and verify

**After a release the sessions hold, then move together** (Sam, 2026-10-22: he wants every session on one version). While other sessions are live, nobody runs `nx upgrade`, `scripts/reinstall-tool.sh` or `claude plugin update`, and no session restarts itself, this one included: mixed nx and plugin versions across sessions hit hook and verb skew, and a floor-bumped client spawned before the cloud engine is deployed gets the managed service refused (GH #1402). One run does all of it, so hand Sam that command instead of reinstalling only this session's nx:

```bash
~/.local/bin/claude-restart-sessions --ask-ready      # asks every idle session whether it can restart; read the replies with --status
~/.local/bin/claude-restart-sessions --nx X.Y.Z --dry-run   # read it, then the same line without --dry-run
```

`~/.local/bin/claude-restart-sessions` is a symlink to `scripts/claude-restart-sessions`; its docstring is the reference for every mode (`--nx`, `--fresh`, `--ask-ready`, `--status`, `--revive`). `--fresh` has a cost: the peer-name lease stays held by both session ids for up to 300 s after each restart, so `mailbox_send` by name is refused while by id works, and anything keyed on the old id (its mailbox, its T1 board subscriptions, unflagged scratch) is orphaned; the log names each old id for `claude --resume <id>` back-out. With `--nx` it runs the engine gate (re-reading `/version` every 30 s up to `--engine-wait`, default 1800 s, so a paired release's redeploy can land; `--skip-engine-gate` on a local-mode box), then `reinstall-tool.sh conexus==X.Y.Z`, then the marketplace and plugin update, and restarts nothing unless every step holds. The exact pin exists because a bare `conexus` spec can resolve from uv's cached index just after a publish: read `nx --version`, never the "built generation" line. The script does not run `uv cache clean` (Sam, 2026-11-19): it waits on `~/.cache/uv/.lock`, which every live session's MCP server holds. The pin, the `nx --version` check and the plugin version check turn a stale index into an abort, never a silent wrong install. Before handing Sam the command:

- Before `--ask-ready`, post the upgrade hold on the board and message every live peer. The hold is a one-way announcement: it asks for no reply, and no peer answers READY to it (Sam, 2026-11-19; two ready rounds cost every session two turns). The script's file reply is the only readiness answer. The ask the script sends names each session's own background tasks and tells it to stop them with TaskStop, finished ones included, before it answers ready. A session with the channel gets the ask as mail whatever its status; one without it is typed to only when idle, so a session pinned at `shell` is not typed to and is skipped after `--wait`. A later `--ask-ready` round within `--ready-max-age` asks again only the sessions whose last answer was not ready, missing, unreadable or stale, or who have since gone busy or opened a shell, and keeps the others' fresh ready answers; `--status` names the sessions it re-asked and the answers it kept. Re-run it until `--status` shows every target ready. A session `--status` lists as not asked (no channel, and not at its prompt) never sees the ask: message it directly to stop its background shells and agents with TaskStop, finished ones included, then re-run `--ask-ready`. Start the restart soon after the round: a kept answer can be close to `--ready-max-age` old, and the go gate and each session's guard refuse an answer past it (nothing restarts; ask again). If the `--nx` install aborts because the new version does not resolve yet (PyPI's index can lag a publish by minutes), nothing was restarted: wait and run the same command again.

- Read the dry run's `-n` values against ListAgents. A restart keeps each session's CURRENT name (Sam, 2026-10-31); before the script dropped the launch `-n`, every `/rename`d session would have come back as `nexus_7ff`.
- A session pinned at status `shell` is not restarted (the script waits for idle and skips it after `--wait`, 600 s). Live background shells keep that status even when the prompt is idle, finished background agents' shells included (footer "N shells"): stop stale agents' shells (TaskStop) and check every pane footer for "shells". `--force` restarts such a session anyway.
- Afterwards read `~/.claude/restart-sessions.log` for `N of N resumed`, and `nx --version` must print X.Y.Z. After a reboot the restart mode finds nothing (it needs live pids); `claude-restart-sessions --revive [--dry-run]` resumes the sessions whose transcripts were written in the 30 minutes before boot.
- A restart that misbehaved (a session not resumed, a pane closed, a missing wake, a busy session exited) is read from `~/.claude/restart-sessions.log` and understood before the next restart. There is no sandbox run for it: the restart sandbox and its pass record were removed (Sam, 2026-11-19), and the script no longer checks for one.
- Read the `SKIP` lines in the log and the "(M skipped: not on this tmux server)" note on the script's last line and on the log's `=== done` line. A skipped session was not restarted: the run reaches one tmux server and restarts only the sessions that server hosts (a pane it has, with the session's process under it). A run that reaches a server holding none of the sessions refuses (exit 6) before anything is sent; with `TMUX` unset tmux used the default server, and the message says so.

Source: memory `feedback_release_and_develop_ci` § coordinated_upgrade_restart. The rest of this step is what that run does to this box, and the manual form for a box with no live sessions.

**CLOUD-MODE BOX GATE (nexus-1emxn (c)):** on a cloud-mode box, run the post-tag floor verify FIRST (the bare form):

```bash
uv run python scripts/check_engine_release_floor.py
```

Exit codes, precisely:
- **0** — cloud current; go ahead with the run above (or the reinstall below, with no other session live).
- **1** — cloud still BEHIND the new floor: new spawns after this reinstall would REFUSE the managed service (the GH #1402 class, on your own box). Wait for the deploy to land, re-verify, then reinstall.
- **2** — cannot verify (network/API): fix connectivity and re-run; not evidence either way.

Local-mode boxes skip this gate — their engine converges from `PINNED_SERVICE_TAG` at reinstall.

Run this verify from a worktree at the client tag, not a develop checkout: the source-ancestry arm compares `service/src/main` with the pinned engine tag, and develop has engine source past it.

The manual form, for a box with no other live session (the coordinated run does exactly this install):

```bash
scripts/reinstall-tool.sh    # preserves [local] and other extras; the PDF stack (mineru, torch) is the on-demand [pdf] extra: NX_REINSTALL_EXTRAS=pdf scripts/reinstall-tool.sh keeps it
nx --version                 # must print X.Y.Z
```

`pyproject.toml` bumps the project version, but the local `nx` shim does not point at a wheel: it resolves `<tools>/current` at spawn time and execs the generation that pointer names, so until this step flips `current` every new spawn still lands in the old generation (and existing holders keep running from theirs afterwards). Caught on v4.9.11: `nx --version` reported 4.9.10 even after PyPI showed 4.9.11.

### 12a. Memory curation report (RDR-238; report only, never blocks)

Once Step 12's restart has every session on the new version, run the curation report in one session, with the reinstalled `nx`. With no other session live, run it as soon as `nx --version` prints X.Y.Z. If Sam defers the restart, skip the step and say so in the ship record: a long run would hold a session at `shell` through the restart round.

Start the command with the Bash tool's `run_in_background`, with the redirect around the whole group so the `|| echo` line lands in the file too, and read the file after the completion notice. Do not run it in the foreground: a foreground Bash call is cut at 10 minutes (2 by default) and the run takes about 5, so the tool would end it or hold the session.

```bash
{ nx memory curate --files --t2 --agents --cold || echo "curation step skipped (exit $?); the release goes on"; } > /tmp/curation-report.txt 2>&1
```

It prints the report and stores it in T2 as `<repo>/curation-report-<date>-files-t2-agents-cold` (90-day TTL; the `-cold` title keeps a later default run from replacing it): memory files that are unindexed, oversized or dangling, T2 rows and reviewer memory to look at, and (`--cold`) memory files, T2 namespaces, MCP tools, CLI verbs and nested CLAUDE.md files with no write and no use in 30 days. With `--files` and `--cold` together it reads every transcript of the window four times (`--files` once for read counts, `--cold` three times), so it takes a while: 305 s on the laptop on 2026-11-09, over a 30-day window. If the notice has not come after 30 minutes, stop it (kill the one pid you started and checked with `ps`, never by pattern), say so in the ship record and finish the release.

This step never blocks the release. The command exits 0 whatever it finds, and a section that cannot run prints a "not available" line (`--cold` prints one per kind) while the others still run. A last line "report not stored" means the T2 write failed: there is nothing to link, so say that in the ship record. A non-zero exit or "No such command" (in the plugin-only lane the local `nx` can predate the verb) is reported in the ship record, and the release is still done. The report changes nothing: retiring what it lists is a person's decision and rides its own change, so link the report from the ship record and leave the list to Sam.

## Plugin-only fast lane

A patch release that ships plugin-surface content (`conexus/`, `sn/`, `tool-spill/`, `prose-edit/`, the three Codex packages, and both marketplaces) while `develop` carries `src/` work that must not ship yet. Same tag form, same `release.yml` publish, same version surfaces; cut off the last client tag with the plugin commits cherry-picked, gated by `scripts/check_plugin_only_eligibility.py` and `tests/e2e/release-battery.sh --plugin-only vX.Y.Z`. The procedure and its decisions of record are in [`docs/agents/plugin-only-fast-lane.md`](../../../docs/agents/plugin-only-fast-lane.md); it points back at Steps 4, 7, 8 (with `--base vX.Y.Z`), 9, 10, 11, 11b, 11c, 11d, 11e, 12 and 12a of this file, which run as written.


## Common Mistakes

- **Holding a release on the curation report (Step 12a).** The report never blocks: a red section, a non-zero exit or a missing verb goes in the ship record and the release is done. Acting on what it lists is Sam's decision, not a release step.
- **Freehanding a version surface or a tag from memory of AGENTS.md instead of invoking this skill.** It skips the pre-push and post-publish verification that catches a failed publish (v4.32.13: the tag's workflow failed, PyPI was skipped, and the release was declared done anyway). Invoke `release` (or `engine-release`) before touching either.
- **Bumping only `pyproject.toml` and missing the four plugin manifests.** CI parity check catches this late. Run stage 0 (Step 8) before the push.
- **Running a gate before the release commit exists, or on a tree that has moved since** ("Order: one gated sha"). Stage 0, the battery and 6e judge `RELEASE_SHA` (6f judges the tag's tree after the deploy); a commit after them voids what "What a change voids" marks.
- **Starting a gate run while a fix for one of its reds is in review** ("Iterate, then gate"). Iterate on the failing leg or start alone, then run each voided gate once on the final sha.
- **Merging a release PR whose integration shards did not all run.** On a pull request into main, CI runs every integration file in three shards (nexus-jh1f2 cut 4); `pytest-gate` needs all three green. A release PR CI where `pytest (integration, affected, shard k/3)` is missing or skipped is not evidence: re-run it.
- **Running the full unit suite CONCURRENTLY with the E2E gates** (neither the full release path nor the plugin-only lane runs one by hand any more: nexus-jh1f2 cut 5, and Sam's 2026-11-18 ruling for the lane; the lane's battery runs beside the PR's CI, which runs on the CI runners, not on the box the battery runs on). (2026-08-17, 7.9.0 battery.) The E2E gates parallelize safely among THEMSELVES, but their teardown phases (`nx daemon service stop --with-pg`, gate cleanup, the engine-substrate orphan sweep) share a machine-wide blast radius with the unit suite's self-provisioned engine substrates — the suite ran clean to ~75% then block-failed the moment a sandbox teardown fired. Sequence: E2E gates in parallel, the unit suite SERIAL (before or after). A block-shaped mass failure under concurrency is contention-shaped, but the quiet re-run of the failed set is mandatory evidence either way.
- **Using `gh release create` after `git push origin vX.Y.Z`.** Duplicate release. The Release workflow already creates one.
- **Forgetting `uv sync`.** `uv.lock` not updated; CI fails or local install resolves differently.
- **Forgetting the coordinated install after tag-push (Step 12).** Local `nx` stays on the old version; the post-merge "verify locally" step lies. The opposite slip is also a mistake: running `scripts/reinstall-tool.sh` or `nx upgrade` in one session while others are live.
- **Pushing the tag before the version-bump commit.** Tag points at the wrong commit; the Release workflow's version-match step fails (`tag != pyproject.toml version`).
- **Running `uv publish` or `twine upload` manually.** The Release workflow handles PyPI via OIDC; manual publish either duplicates or fights the workflow.
- **Pushing new or changed tests, or a release fix, without running what they reach.** Three of 8.9.0's four release-PR CI restarts came from test files nobody had stressed or run in the CI shape (rule 8 of "The go and the rules of a cut"). A tests-only fix gets a full CI run.
- **Declaring "release done" after `git push origin vX.Y.Z`.** Step 11 (PyPI + GitHub release verification) is what closes the loop. The tag-push only TRIGGERS the workflow; if one of its gates refuses (check-run evidence, engine floor, relay attestation), publish is skipped.
- **Closing follow-on beads as "done" before Step 11 confirms PyPI publication.** Bead-close before publish-verified == the publish-was-skipped class of failure goes undetected.

## See also

- `.claude/rules/releases-and-engine.md` § Cutting a release (a pointer to this file; this file is canonical for the procedure)
- `docs/agents/release-gates-history.md` (history, incident narrative and measurements moved out of this file) and `docs/agents/plugin-only-fast-lane.md`
- `docs/contributing.md#release-process` (long form: the Break-glass subsection for retry / yank / revert / tag-retraction procedures, and the Schema/data-migration releases subsection Step 6e's migration paragraph draws its rationale from)
- `feedback_release_and_develop_ci` (memory entry, merged 2026-10-29: the release and CI mechanics, engine-cut, develop-CI and restart rules cited above, plus the parts that stay Sam's)
- `.claude/rules/ci-and-runners.md` § GitHub Actions traps and `docs/agents/worktrees.md` rules 7 and 8 (develop CI reads and push batching)
